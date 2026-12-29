#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tools/sets.py: the one package, plugin-qualification-db-base, per architecture, held to packaging/arch-classes,
packaging/release-arches, debian/, the spec and records/; debian/rules' install step per architecture;
the workflows' outputs; and the install-and-sync proof (tools/prove-set.sh), installed once and run once per set.

    python3 -m unittest tools/test_sets.py

The tree is a copy of packaging/, debian/ and tools/sets.py with records/ made of small sets, starting from the rpi5
set alone and no x86-64 set, whatever sets this branch carries. debian/rules runs under make with a stand-in
dh_install; the proof runs against a PROVE_ROOT with stand-ins for apt-get, dpkg-query, dnf, rpm and
plugin-qualify-sync on PATH that log what they were asked.
"""
import contextlib
import filecmp
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("sets", os.path.join(HERE, "sets.py"))
sets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sets)


_gspec = importlib.util.spec_from_file_location("golden_domain", os.path.join(HERE, "golden_domain.py"))
golden = importlib.util.module_from_spec(_gspec)
_gspec.loader.exec_module(golden)
_DOMAIN = []


def setUpModule():
    """the golden domain, where the record check reads it (OMX_CONTRACT_PATH): the tests read no installed one"""
    tmp = tempfile.TemporaryDirectory()
    _DOMAIN.append(tmp)
    os.environ["OMX_CONTRACT_PATH"] = golden.write_domain(tmp.name)


def tearDownModule():
    os.environ.pop("OMX_CONTRACT_PATH", None)
    _DOMAIN.pop().cleanup()

PKG = "plugin-qualification-db-base"
# the reader's packages beside the records package (this repository's qualification store spec, section 7)
DEB_NAMES = [PKG, "libplugin-qualification-db0", "libplugin-qualification-db-dev", "plugin-qualification-db",
             "plugin-qualification-db-schema", "plugin-qualification-db-write"]
RPM_NAMES = [PKG, "libplugin-qualification-db", "libplugin-qualification-db-devel", "plugin-qualification-db",
             "plugin-qualification-db-schema", "plugin-qualification-db-write"]
SPEC = os.path.join("packaging", f"{PKG}.spec")
CELLS = ("fedora44-48000-512", "fedora44-96000-256")
with open(os.path.join(ROOT, "debian", "changelog"), encoding="utf-8") as _f:
    VERSION = re.match(r"^\S+ \(([^)]*)\)", _f.read()).group(1)
# the sync stand-in takes plugins from the set the settings file's grid names (fedora44-<rate>-<quantum>), or from
# zynthian-vangelis with no grid; WRONG_SET makes it take one from another set too, BAD_GRID makes that cell's differ
STUB = """#!/bin/bash
echo "$(basename "$0") $*" >> "$STUB_LOG"
case $(basename "$0") in
    dpkg-query) echo 0.20.1 ;;
    rpm) case "$*" in *omx-plugins*) echo "${STUB_OMX_VERSION:-0.18.0}" ;; *) echo 0.20.1 ;; esac ;;
    plugin-qualify-sync)
        conf=$PROVE_ROOT/etc/omx/qualify.conf
        cat "$conf" >> "$STUB_LOG"
        # plugin-qualify v0.20.7 refuses these four (src/qualify-sync.ts:88, MOVED_TO_HOSTD; the text is movedText, line 91)
        for key in lv2_path lv2_extra clap_path clap_extra; do
            n=$(grep -n -E "^$key( |$)" "$conf" | head -1 | cut -d: -f1)
            if [ -n "$n" ]; then
                echo "plugin-qualify-sync: $conf:$n: $key is plugin-hostd's setting now: write it in plugin-hostd's settings file (plugin-hostd.conf, named here by hostd_conf); the directories scanned are the ones plugin-hostd --search-path prints"
                exit 1
            fi
        done
        hconf=$(sed -n 's/^hostd_conf //p' "$conf")
        [ -z "$hconf" ] || cat "$hconf" >> "$STUB_LOG"
        grid=$(sed -n 's/^grid //p' "$conf")
        if [ -n "$grid" ]; then set_=${STUB_HOST:-fedora44}-${grid%/*}-${grid#*/}; else set_=zynthian-vangelis; fi
        # STUB_AT_<rate>_<quantum>: the set the sync takes that cell from, when it is not the one named for it
        if [ -n "$grid" ]; then at=STUB_AT_${grid%/*}_${grid#*/}; [ -z "${!at:-}" ] || set_=${!at}; fi
        if [ "$grid" = "${BAD_GRID:-none}" ]; then
            echo "plugin-qualify-sync: ${BAD_LINE:-distributed: urn:a: binary differs}"
            if [ -n "${STUB_NO_JACK:-}" ]; then
                # the real log's shape: a record of other bytes is measured, and with no JACK server left unmeasured
                echo "plugin-qualify-sync: urn:a: unmeasured (qualify.sync.not-measured): no JACK server: omx-clap-host could not open a JACK client (resp -201)"
                [ -z "${STUB_EXTRA_LINE:-}" ] || echo "plugin-qualify-sync: $STUB_EXTRA_LINE"
                echo "plugin-qualify-sync: plugin-db: 0 plugins stored in the system store, 0 already there, 1 without a pin, 0 without a judged layer, 0 refused"
                echo "plugin-qualify-sync: ${STUB_UNMEASURED:-1} plugins unmeasured by the machine (no JACK server); the first is listed above"
                echo "plugin-qualify-sync: every plugin this run measured was left unmeasured by the machine (no JACK server): the run failed"
                echo "qualified 0, skipped 0, refused 0, crashed ${STUB_CRASHED:-0}, hung 0, unmeasured ${STUB_UNMEASURED:-1}, distributed 0, 13.5 s"
                exit 1
            fi
        else
            echo "plugin-qualify-sync: distributed: urn:a: applied ($set_)"
            [ -z "${ALSO_DIFFERS:-}" ] || echo "plugin-qualify-sync: distributed: $ALSO_DIFFERS: binary differs"
            [ -z "${WRONG_SET:-}" ] || echo "plugin-qualify-sync: distributed: urn:b: applied ($WRONG_SET)"
        fi ;;
esac
"""


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "tree")
        for d in ("packaging", "debian"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(self.root, d))
        os.makedirs(self.path("tools"))
        shutil.copy2(os.path.join(HERE, "sets.py"), self.path("tools", "sets.py"))
        # the tree as a class's first release finds it: the arm64 deb alone, so a test adds the x86-64 sets and the
        # amd64/x86_64 formats itself, whatever this repo's own release-arches names today
        with open(self.path("packaging", "release-arches")) as f:
            head = [l for l in f if l.startswith("#")]
        with open(self.path("packaging", "release-arches"), "w") as f:
            f.write("".join(head) + "deb arm64\nrpm\n")
        self.add_set("rpi5", "zynthian-vangelis")

    def tearDown(self):
        self.tmp.cleanup()

    def path(self, *p):
        return os.path.join(self.root, *p)

    def add_set(self, cls, name, under=None, tier=None, measured=None, cells=()):
        d = os.path.join(under or self.root, *(["usr", "share", "omx", "qualification"] if under else ["records"]), cls, name)
        os.makedirs(d)
        prov = {"set": name, "packages": {"omx-plugins-clap": "0.18.0-1.fc44"}}
        if tier is not None:
            prov.update({"tier": tier, "measured": measured})
        with open(os.path.join(d, "provenance.json"), "w") as f:
            json.dump(prov, f)
        with open(os.path.join(d, "a.qualification.json"), "w") as f:
            f.write(json.dumps({"set": name, "measurements": {"grid": [{"rate": r, "quantum": q} for r, q in cells]}}))

    def with_two_cells(self):
        for s in CELLS:
            self.add_set("x86-64", s)

    def edit(self, rel, old, new):
        p = self.path(*rel.split("/"))
        with open(p) as f:
            text = f.read()
        self.assertIn(old, text)
        with open(p, "w") as f:
            f.write(text.replace(old, new))

    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = sets.main(list(argv), root=self.root)
        return rc, out.getvalue()

    def problems(self):
        return "\n".join(sets.problems(self.root))

    def read_file(self, rel):
        with open(self.path(*rel.split("/")), encoding="utf-8") as f:
            return f.read()


class Check(Tree):
    def test_this_tree_passes(self):
        self.assertEqual(sets.problems(ROOT), [])
        self.assertEqual(sets.problems(self.root), [])
        self.with_two_cells()
        self.assertEqual(sets.problems(self.root), [])

    def test_one_binary_name_on_every_format(self):
        self.assertEqual(self.run_main("names", "deb"), (0, " ".join(DEB_NAMES) + "\n"))
        self.assertEqual(self.run_main("names", "rpm"), (0, " ".join(RPM_NAMES) + "\n"))

    def test_each_architecture_lists_its_classes_sets(self):
        self.with_two_cells()
        self.assertEqual(self.run_main("list", "deb", "arm64"), (0, "rpi5 zynthian-vangelis -\n"))
        self.assertEqual(self.run_main("list", "rpm", "x86_64")[1].splitlines(),
                         ["x86-64 fedora44-48000-512 48000/512", "x86-64 fedora44-96000-256 96000/256"])
        self.assertEqual(self.run_main("list", "deb", "amd64")[1], self.run_main("list", "rpm", "x86_64")[1])

    def test_a_class_with_no_architecture_is_refused(self):
        self.add_set("pi4", "bullseye")
        self.assertIn("records/pi4/: class pi4 has no architecture in packaging/arch-classes", self.problems())
        self.assertEqual(self.run_main("check")[0], 1)

    def test_a_class_on_two_architectures_is_refused(self):
        with open(self.path("packaging", "arch-classes"), "a") as f:
            f.write("riscv64 riscv64 rpi5\n")
        self.assertIn("class rpi5 is on two lines", self.problems())

    def test_an_arch_classes_line_with_a_fourth_column_is_refused(self):
        """packaging/arch-classes names the architectures and the class, nothing else: the plugin-qualify floor it
        once carried is gone (devel wave 2026-11-24, no OpenMixer version written by hand)."""
        self.assertEqual(sorted(sets.arch_classes(self.root)[0]), ["class", "deb", "rpm"])
        self.edit("packaging/arch-classes", "arm64       aarch64   rpi5\n", "arm64       aarch64   rpi5    0.21.0\n")
        self.assertIn("is not <deb arch> <rpm arch> <class>", self.problems())

    def test_one_version_for_both_formats(self):
        self.edit(SPEC, "\nVersion: ", "\nVersion: 1")
        self.assertIn("a tag must equal both", self.problems())
        self.edit(SPEC, "\nVersion: 1", "\nVersion: ")
        self.assertEqual(sets.problems(self.root), [])
        self.edit("debian/changelog", f"({VERSION})", "(2026010101)")
        self.assertIn(f"debian/changelog is 2026010101 but the spec is {VERSION}", self.problems())

    def test_the_version_is_semver_and_the_date_is_the_release(self):
        """#81: a dated Version is refused by name; so is a Release that is not the standard form (owner 2026-12-21)."""
        self.edit(SPEC, f"\nVersion: {VERSION}\n", "\nVersion: 2026112401\n")
        self.edit("debian/changelog", f"({VERSION})", "(2026112401)")
        self.assertIn(f"{sets.SPEC}: Version 2026112401 is not 0.MAJOR.MINOR", self.problems())
        self.edit(SPEC, "\nVersion: 2026112401\n", f"\nVersion: {VERSION}\n")
        self.edit("debian/changelog", "(2026112401)", f"({VERSION})")
        self.assertEqual(sets.problems(self.root), [])
        rel = sets.spec_release(self.root)
        self.edit(SPEC, f"\nRelease: {rel}\n", "\nRelease: 1%{?dist}\n")
        self.assertIn(f"{sets.SPEC}: Release 1%{{?dist}} is not {sets.RELEASE_FORM}", self.problems())

    def test_the_release_reads_the_build_number(self):
        """Owner 2026-12-21: the Release is the house standard form, %{?omx_build}%{!?omx_build:1}%{?dist}, exactly as
        every OpenMixer spec has it: a republish's build number, else 1. The date stamp of #81 is gone."""
        self.assertEqual(sets.RELEASE_FORM, "%{?omx_build}%{!?omx_build:1}%{?dist}")
        rel = sets.spec_release(self.root)
        self.assertEqual(rel, sets.RELEASE_FORM)
        for bad in ("2026112803%{?dist}", "%{?omx_build}%{!?omx_build:2026112803}%{?dist}", "%{?omx_build}%{?dist}",
                    "1%{?dist}", "%{!?omx_build:1}%{?dist}", "%{?omx_build}%{!?omx_build:1}",
                    "%{?omx_build}%{!?omx_build:2}%{?dist}", "%{?omx_build}%{!?omx_build:01}%{?dist}"):
            self.edit(SPEC, f"\nRelease: {rel}\n", f"\nRelease: {bad}\n")
            self.assertIn(f"{sets.SPEC}: Release {bad} is not {sets.RELEASE_FORM}", self.problems(), bad)
            rel = bad

    def test_debian_control_is_one_package_for_the_mapped_architectures(self):
        self.edit("debian/control", "Architecture: amd64 arm64", "Architecture: all")
        self.assertIn("Architecture is 'all', not the Debian architectures of packaging/arch-classes: amd64 arm64", self.problems())
        self.edit("debian/control", "Architecture: all", "Architecture: amd64 arm64")

    def test_a_relation_in_debian_control_is_refused(self):
        """No package of this source Provides, Replaces, Breaks or Conflicts another: the old names are pruned from the channel."""
        for field in ("Provides", "Replaces", "Breaks", "Conflicts"):
            self.edit("debian/control", "Architecture: amd64 arm64\n", f"Architecture: amd64 arm64\n{field}: foo\n")
            self.assertIn(f"{field} is a relation", self.problems())
            self.edit("debian/control", f"{field}: foo\n", "")

    def test_a_relation_in_the_spec_is_refused(self):
        for field in ("Provides", "Obsoletes", "Conflicts"):
            self.edit(SPEC, "\n%description\n", f"\n{field}: foo = 1\n\n%description\n")
            self.assertIn(f"{field}: is a relation", self.problems())
            self.edit(SPEC, f"\n{field}: foo = 1\n", "")

    def test_the_upgrade_path_is_the_one_relation(self):
        """The renamed records package's upgrade path is the one relation; the same field in any other form is refused."""
        self.assertEqual([p for p in self.problems().split("\n") if "relation" in p], [])
        line = re.search(r"^Obsoletes: .*$", self.read_file(SPEC), re.M).group(0)
        self.edit(SPEC, line, line.split(" <")[0] + " < 1")
        self.assertIn("Obsoletes: is a relation", self.problems())
        self.edit(SPEC, line.split(" <")[0] + " < 1", line)
        line = re.search(r"^Breaks: .*$", self.read_file("debian/control"), re.M).group(0)
        self.edit("debian/control", line, "Breaks: foo")
        self.assertIn("Breaks is a relation", self.problems())
        self.edit("debian/control", "Breaks: foo", line)

    def test_the_writer_refuses_the_callers_older_than_its_command_line(self):
        """The writer's put requires --depth and --under-load, which its caller passes from 0.26.2 on: the relation is
        there on both formats, on the writer package alone, in the declared form alone, and it is not taken away."""
        deb = f"Breaks: {sets.OLD_CALLERS_DEB['Breaks'][0]}"
        self.edit("debian/control", deb + "\n", "")
        self.assertIn(f"{sets.WRITER}: no {deb}", self.problems())
        self.edit("debian/control", "Package: plugin-qualification-db-schema\n", f"Package: plugin-qualification-db-schema\n{deb}\n")
        self.assertIn("debian/control: plugin-qualification-db-schema: Breaks is a relation", self.problems())
        self.edit("debian/control", f"Package: plugin-qualification-db-schema\n{deb}\n", "Package: plugin-qualification-db-schema\n")
        control = "Description: writer of the OpenMixer qualification store"
        self.edit("debian/control", control, f"{deb.replace('0.26.2', '0.27.0')}\n{control}")
        self.assertIn(f"debian/control: {sets.WRITER}: Breaks is a relation", self.problems())
        self.edit("debian/control", f"{deb.replace('0.26.2', '0.27.0')}\n{control}", f"{deb}\n{control}")
        for value in sets.OLD_CALLERS_RPM["Conflicts"]:
            line = f"Conflicts: {value}\n"
            self.edit(SPEC, line, "")
            self.assertIn(f"{sets.WRITER}: no Conflicts: {value}", self.problems())
            self.edit(SPEC, "\n%description\n", f"\n{line}\n%description\n")
            self.assertIn("Conflicts: is a relation", self.problems())
            self.edit(SPEC, f"\n{line}\n%description\n", "\n%description\n")
            self.edit(SPEC, "\n%description -n plugin-qualification-db-write\n", f"{line}\n%description -n plugin-qualification-db-write\n")
        self.assertEqual([p for p in self.problems().split("\n") if "relation" in p or "Conflicts" in p or "Breaks" in p], [])

    def writer_words(self, program, verb):
        """The words a writer requires for a verb, as the program itself names them."""
        r = subprocess.run([sys.executable, program, verb], capture_output=True, text=True)
        self.assertIn("the following arguments are required: ", r.stderr)
        return re.search(r"the following arguments are required: (.*)", r.stderr).group(1).split(", ")

    def test_the_bound_moves_with_the_words_the_writer_requires(self):
        """A new required word needs a newer caller: the program's words are the declared ones, and one word more is seen.
        Whoever adds one sets sets.WRITER_CALLER_SINCE to the first plugin-qualification that sends it."""
        program = os.path.join(HERE, sets.WRITER)
        for verb, words in sets.WRITER_WORDS.items():
            self.assertEqual(self.writer_words(program, verb), words, f"{verb}: move sets.WRITER_WORDS and sets.WRITER_CALLER_SINCE together")
        copy = self.path("writer")
        shutil.copy(program, copy)
        self.edit("writer", 'MODULEDIR = "@MODULEDIR@"', f"MODULEDIR = {HERE!r}")
        self.edit("writer", 'sp.add_argument("--depth", required=True', 'sp.add_argument("--new-word", required=True); sp.add_argument("--depth", required=True')
        self.assertIn("--new-word", self.writer_words(copy, "put"))

    def test_the_upgrade_bound_sits_above_every_records_version(self):
        """QUAL-CEILING: a bound of this package's own version (0.2.x) sits below the date-versioned records 2026111001
        and leaves them installed; that form is refused on both formats, the bound is sets.RECORDS_ABOVE."""
        line = re.search(r"^Breaks: .*$", self.read_file("debian/control"), re.M).group(0)
        low = line.split(" (")[0] + " (<< ${binary:Version})"
        self.edit("debian/control", line, low)
        self.assertIn("Breaks is a relation", self.problems())
        self.edit("debian/control", low, line)
        line = re.search(r"^Obsoletes: .*$", self.read_file(SPEC), re.M).group(0)
        low = line.split(" <")[0] + " < %{version}-%{release}"
        self.edit(SPEC, line, low)
        self.assertIn("Obsoletes: is a relation", self.problems())
        self.edit(SPEC, low, line)
        self.assertEqual([p for p in self.problems().split("\n") if "relation" in p], [])

    def layout(self, deb=None, rpm=None):
        """The tree's debian/control and spec with the records package and the reader's three, or the given names. The
        writer package keeps its refusal of the older callers."""
        deb = DEB_NAMES[1:] if deb is None else deb
        rpm = RPM_NAMES[1:] if rpm is None else rpm
        control = self.read_file("debian/control")
        stanzas = control.strip().split("\n\n")
        keep = [x for x in stanzas if not re.search(r"^Package: ", x, re.M) or re.search(rf"^Package: {PKG}$", x, re.M)]
        extra = ["Package: %s\nArchitecture: any\nDepends: ${misc:Depends}\n%sDescription: the reader\n The reader."
                 % (n, f"Breaks: {sets.OLD_CALLERS_DEB['Breaks'][0]}\n" if n == sets.WRITER else "") for n in deb]
        with open(self.path("debian", "control"), "w") as f:
            f.write("\n\n".join(keep + extra) + "\n")
        text = re.sub(r"^(%package .*|Conflicts: .*)\n", "", self.read_file(SPEC), flags=re.M)
        refused = "".join(f"Conflicts: {v}\n" for v in sets.OLD_CALLERS_RPM["Conflicts"])
        with open(self.path(*SPEC.split(os.sep)), "w") as f:
            f.write(text.replace("\n%prep\n", "\n" + "".join(
                "%package -n " + n + "\n" + (refused if n == sets.WRITER else "") for n in rpm) + "\n%prep\n", 1))
        for n in DEB_NAMES[1:]:
            for ext in ("install", "symbols", "lintian-overrides"):
                if os.path.exists(self.path("debian", f"{n}.{ext}")):
                    os.remove(self.path("debian", f"{n}.{ext}"))

    def test_the_six_package_layout_passes(self):
        self.layout()
        self.assertEqual(sets.problems(self.root), [])
        for n in DEB_NAMES[1:]:
            for ext in ("install", "symbols", "lintian-overrides"):
                with open(self.path("debian", f"{n}.{ext}"), "w") as f:
                    f.write("x\n")
        self.assertEqual(sets.problems(self.root), [])

    def test_a_relation_outside_the_writers_section_is_named(self):
        """The writer's section is cut out by its place: with an empty one, a Conflicts of another package is still seen."""
        self.layout()
        for value in sets.OLD_CALLERS_RPM["Conflicts"]:
            self.edit(SPEC, f"Conflicts: {value}\n", "")
        self.edit(SPEC, "\n%prep\n", f"\n%description -n {sets.WRITER}\nx\n\n%package -n x\nConflicts: {value}\n\n%prep\n")
        self.assertIn("Conflicts: is a relation", self.problems())
        self.assertIn(f"{sets.WRITER}: no Conflicts: {value}", self.problems())

    def test_a_seventh_binary_package_is_refused(self):
        self.layout(deb=DEB_NAMES[1:] + ["libplugin-qualification-db-extra"])
        self.assertIn("debian/control: the binary packages are exactly", self.problems())

    def test_a_missing_binary_package_is_refused(self):
        self.layout(deb=DEB_NAMES[2:4])
        self.assertIn("debian/control: the binary packages are exactly", self.problems())

    def test_a_seventh_rpm_package_or_a_missing_one_is_refused(self):
        self.layout(rpm=RPM_NAMES[1:] + ["libplugin-qualification-db-extra"])
        self.assertIn("the %package lines are exactly", self.problems())
        self.layout(rpm=RPM_NAMES[2:5])
        self.assertIn("the %package lines are exactly", self.problems())

    def test_a_file_of_no_package_is_refused_for_every_kind(self):
        self.layout()
        for ext in ("install", "symbols", "lintian-overrides"):
            with open(self.path("debian", f"libplugin-qualification-db-other.{ext}"), "w") as f:
                f.write("x\n")
            self.assertIn(f"debian/libplugin-qualification-db-other.{ext}: a file of no package", self.problems())
            os.remove(self.path("debian", f"libplugin-qualification-db-other.{ext}"))

    def test_an_old_per_set_file_is_refused(self):
        with open(self.path("debian", "plugin-db-qualification-rpi5-zynthian-vangelis.install"), "w") as f:
            f.write("records/rpi5/zynthian-vangelis usr/share/omx/qualification/rpi5\n")
        self.assertIn("debian/plugin-db-qualification-rpi5-zynthian-vangelis.install: a file of no package", self.problems())

    def test_a_released_architecture_needs_sets(self):
        self.edit("packaging/release-arches", "\nrpm\n", "\nrpm x86_64\n")
        self.assertIn("release-arches: class x86-64 of rpm architecture x86_64 has no set under records/x86-64/", self.problems())
        self.with_two_cells()
        self.assertEqual(sets.problems(self.root), [])
        self.edit("packaging/release-arches", "\nrpm x86_64\n", "\nrpm riscv64\n")
        self.assertIn("rpm riscv64 is not an ExclusiveArch", self.problems())

    def test_github_output(self):
        out = os.path.join(self.tmp.name, "out")
        os.environ["GITHUB_OUTPUT"] = out
        try:
            self.assertEqual(self.run_main("github-output")[0], 0)
            with open(out) as f:
                self.assertEqual(f.read().splitlines(), [
                    'deb-arches=["arm64"]', "deb-run=true", f"deb-names={' '.join(DEB_NAMES)}", "deb-prove=true",
                    "rpm-arches=[]", "rpm-run=false", f"rpm-names={' '.join(RPM_NAMES)}", "rpm-prove=false"])
            os.remove(out)
            # the later version: the amd64 deb and the x86_64 rpm join
            self.with_two_cells()
            self.edit("packaging/release-arches", "deb arm64\nrpm\n", "deb arm64 amd64\nrpm x86_64\n")
            self.assertEqual(sets.problems(self.root), [])
            self.run_main("github-output")
            with open(out) as f:
                written = f.read().splitlines()
            self.assertIn('deb-arches=["arm64", "amd64"]', written)
            self.assertIn('rpm-arches=["x86_64"]', written)
            self.assertIn("rpm-run=true", written)
            self.assertIn("rpm-prove=true", written)
        finally:
            del os.environ["GITHUB_OUTPUT"]


class Import(Tree):
    """`tools/sets.py import <class> <set> <out-dir> [--provenance <file>]`: a plugin-qualify --out directory into
    records/<class>/<set>/, by name, refusing what is not a record or has no pair."""
    SRC = os.path.join(ROOT, "records", "x86-64", "fedora44-48000-512")

    def setUp(self):
        super().setUp()
        shutil.copy2(os.path.join(HERE, "check-records.py"), self.path("tools", "check-records.py"))
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.out)
        names = sorted(f for f in os.listdir(self.SRC) if f.endswith(".qualification.json"))[:2]
        for n in names:
            shutil.copy2(os.path.join(self.SRC, n), self.out)
            with open(os.path.join(self.SRC, n)) as f:
                shutil.copy2(os.path.join(self.SRC, json.load(f)["probe"]["file"]), self.out)
        self.prov = os.path.join(self.tmp.name, "provenance.json")
        self.write_prov("fedora45-48000-512")

    def write_prov(self, set_, **over):
        prov = {"schema": "plugin-qualify.distributed-provenance/1", "set": set_, "hostClass": "x86-64",
                "package": {"name": f"plugin-qualification-db-x86-64-{set_}"}, "hostProfile": "omx-clap-host", "grid": "48000/512"}
        prov.update(over)
        with open(self.prov, "w") as f:
            json.dump(prov, f)

    def snapshot(self):
        return sorted((os.path.relpath(d, self.root), f) for d, _, fs in os.walk(self.root) for f in fs)

    def imp(self, cls="x86-64", set_="fedora45-48000-512", out=None, prov=True):
        argv = ["import", cls, set_, out or self.out] + (["--provenance", self.prov] if prov else [])
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf), contextlib.redirect_stdout(io.StringIO()):
            rc = sets.main(argv, root=self.root)
        return rc, buf.getvalue()

    def refused(self, name, **kw):
        before = self.snapshot()
        rc, err = self.imp(**kw)
        self.assertEqual(rc, 1, err)
        self.assertIn(f"import: {name}:", err)
        self.assertEqual(self.snapshot(), before, "a refusal changed the tree")
        return err

    def test_the_records_and_probes_are_copied_and_the_check_passes(self):
        before = self.snapshot()
        rc, err = self.imp()
        self.assertEqual(rc, 0, err)
        dest = self.path("records", "x86-64", "fedora45-48000-512")
        self.assertEqual(sorted(os.listdir(dest)), sorted(os.listdir(self.out) + ["provenance.json"]))
        for f in os.listdir(self.out):
            self.assertTrue(filecmp.cmp(os.path.join(self.out, f), os.path.join(dest, f), shallow=False), f)
        added = [x for x in self.snapshot() if x not in before]
        self.assertTrue(all(d == os.path.join("records", "x86-64", "fedora45-48000-512") for d, _ in added), added)
        self.assertEqual([x for x in before if x not in self.snapshot()], [])

    def test_any_other_file_is_refused(self):
        with open(os.path.join(self.out, "notes.txt"), "w") as f:
            f.write("x")
        self.assertIn("notes.txt", self.refused("file-other"))

    def test_an_unmeasured_record_is_left_out_by_name(self):
        # plugin-qualification#141, ruled 2026-11-23: an unmeasured record never applies; the import leaves it out and says so,
        # as plugin-qualify-records-package does (records.left.unmeasured), and the set is imported without it
        with open(os.path.join(self.out, "x.unmeasured.json"), "w") as f:
            f.write("{}")
        buf = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(buf):
            rc = sets.main(["import", "x86-64", "fedora45-48000-512", self.out, "--provenance", self.prov], root=self.root)
        self.assertEqual(rc, 0, err.getvalue())
        dest = self.path("records", "x86-64", "fedora45-48000-512")
        self.assertNotIn("x.unmeasured.json", os.listdir(dest))
        self.assertEqual(sorted(os.listdir(dest)), sorted([f for f in os.listdir(self.out) if f != "x.unmeasured.json"] + ["provenance.json"]))
        self.assertIn("x.unmeasured.json: left out, an unmeasured record never applies", buf.getvalue())

    def test_a_directory_in_the_out_dir_is_refused(self):
        os.makedirs(os.path.join(self.out, "sub"))
        self.refused("file-other")

    def test_an_unknown_class_is_refused(self):
        self.assertIn("pi4", self.refused("class-unknown", cls="pi4"))

    def test_a_set_that_exists_is_refused(self):
        self.imp()
        self.refused("set-exists")

    def test_an_empty_directory_is_refused(self):
        empty = os.path.join(self.tmp.name, "empty")
        os.makedirs(empty)
        self.refused("dir-empty", out=empty)

    def test_a_missing_directory_is_refused(self):
        self.refused("dir-absent", out=os.path.join(self.tmp.name, "nope"))

    def test_a_record_without_its_probe_is_refused(self):
        probe = next(f for f in os.listdir(self.out) if f.endswith(".probe.json"))
        os.remove(os.path.join(self.out, probe))
        self.assertIn(probe, self.refused("probe-missing"))

    def test_a_probe_without_its_record_is_refused(self):
        rec = next(f for f in os.listdir(self.out) if f.endswith(".qualification.json"))
        os.remove(os.path.join(self.out, rec))
        self.assertIn(rec.replace(".qualification.json", ".probe.json"), self.refused("qualification-missing"))

    def test_a_set_that_fails_the_records_check_is_refused_and_leaves_nothing(self):
        self.write_prov("another-set")
        err = self.refused("set-check-failed")
        self.assertIn("provenance.json", err)
        self.assertFalse(os.path.exists(self.path("records", "x86-64", "fedora45-48000-512")))

    def test_without_a_provenance_the_check_refuses(self):
        self.refused("set-check-failed", prov=False)

    def test_the_usage_names_it(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            sets.main([], root=self.root)
        self.assertIn("tools/sets.py import", buf.getvalue())


class ReleaseArches(unittest.TestCase):
    """What this repository's own packaging/release-arches offers: no amd64 deb."""

    def test_the_deb_is_arm64_and_amd64_and_the_rpm_is_x86_64_and_aarch64(self):
        self.assertEqual(sets.release_arches(ROOT), {"deb": ["arm64", "amd64"], "rpm": ["x86_64", "aarch64"]})

    def test_every_consumer_still_passes(self):
        self.assertEqual(sets.problems(ROOT), [])
        out = os.path.join(tempfile.mkdtemp(prefix="pdq-gho-"), "out")
        os.environ["GITHUB_OUTPUT"] = out
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sets.main(["github-output"], root=ROOT), 0)
        finally:
            del os.environ["GITHUB_OUTPUT"]
        with open(out) as f:
            written = f.read().splitlines()
        self.assertIn('deb-arches=["arm64", "amd64"]', written)
        self.assertIn('rpm-arches=["x86_64", "aarch64"]', written)
        self.assertIn("deb-prove=true", written)
        self.assertIn("rpm-prove=true", written)


class Dependencies(Tree):
    """The records package recommends plugin-qualify, the sync that reads it, by its bare name (devel wave 2026-11-24:
    the box installs the published plugin-qualify; no OpenMixer version is written by hand). A weak dependency: the
    records are inert data without the sync, and plugin-qualify builds on plugin-hostd, which builds on this source's
    reader, so a hard one left the records uninstallable in the staged install check until a later layer published."""

    def test_both_formats_recommend_plugin_qualification_by_its_bare_name(self):
        control = self.read_file("debian/control")
        stanza = next(t for t in control.split("\n\n") if t.startswith(f"Package: {PKG}\n"))
        self.assertRegex(stanza, r"(?m)^Recommends: plugin-qualification$")
        self.assertNotRegex(stanza, r"(?m)^Depends: .*\bplugin-qualification(?![-\w])")
        self.assertNotIn("${qualify:Depends}", control)
        spec = self.read_file(SPEC)
        self.assertEqual(re.findall(r"(?m)^Recommends: plugin-qualification(?![-\w]).*$", spec), ["Recommends: plugin-qualification"])
        self.assertEqual(re.findall(r"(?m)^Requires: plugin-qualification(?![-\w]).*$", spec), [])
        if shutil.which("rpmspec"):
            def q(*what):
                return subprocess.run(["rpmspec", "-q", "--target", "x86_64", *what, self.path(SPEC)],
                                      capture_output=True, text=True, check=True).stdout
            self.assertIn("plugin-qualification\n", q("--recommends"))
            self.assertNotRegex(q("--recommends"), r"plugin-qualification [<>=]")
            self.assertNotRegex(q("--requires"), r"(?m)^plugin-qualification(?![-\w])")
            # the one Obsoletes is the renamed records package's upgrade path, the older name below this version
            old = sets.upgrade_path(sets.UPGRADE_PATH_RPM, "Obsoletes",
                                    re.search(r"(?m)^Obsoletes: *(.*)$", self.read_file(SPEC)).group(1))
            self.assertEqual(q("--obsoletes").split()[:2], [old, "<"])
            self.assertEqual(len(q("--obsoletes").split()), 3)
            self.assertEqual(q("--qf", "%{name}\n").split(), RPM_NAMES)

    def test_no_openmixer_relation_carries_a_hand_written_version(self):
        """The only versioned relations are = between this source's own packages, debhelper's compat level and the
        third-party sqlite floor. Sabotage: an OpenMixer floor put back is named."""
        for rel in ("debian/control", SPEC):
            self.assertEqual(hand_written_versions(self.read_file(rel)), [], rel)
        self.edit(SPEC, "Recommends: plugin-qualification\n", "Recommends: plugin-qualification >= 0.21.0\n")
        self.assertEqual(hand_written_versions(self.read_file(SPEC)), ["plugin-qualification >= 0.21.0"])
        # Build-Depends and the -dev package's Depends both name libomx-contract-domain-dev: both floors are named
        self.edit("debian/control", "libomx-contract-domain-dev,", "libomx-contract-domain-dev (>= 3.20.0),")
        self.assertEqual(hand_written_versions(self.read_file("debian/control")), ["libomx-contract-domain-dev (>= 3.20.0)"] * 2)


# kept: third-party. sqlite 3.37.0 is the first with STRICT tables, an API fact of sqlite, not an OpenMixer release
THIRD_PARTY_FLOORS = re.compile(r"^(libsqlite3-dev|libsqlite3-0) \(>= 3\.37\.0\)$|^sqlite-(devel|libs) >= 3\.37\.0$")


def hand_written_versions(text):
    """The relations of a spec or control text that carry a version, other than = between this source's own packages
    (= %{version}-%{release}, = ${binary:Version}, = ${source:Version}), debhelper-compat (= 13) and the third-party
    floors, the renamed records package's upgrade path (sets.upgrade_path) and the writer's refusal of its older callers
    (sets.refuses_old_callers)."""
    text = "\n".join(l for l in text.split("\n") if not (":" in l and (
        sets.upgrade_path(sets.UPGRADE_PATH_DEB, l.split(":", 1)[0], l.split(":", 1)[1])
        or sets.upgrade_path(sets.UPGRADE_PATH_RPM, l.split(":", 1)[0], l.split(":", 1)[1])
        or sets.refuses_old_callers(sets.OLD_CALLERS_DEB, l.split(":", 1)[0], l.split(":", 1)[1])
        or sets.refuses_old_callers(sets.OLD_CALLERS_RPM, l.split(":", 1)[0], l.split(":", 1)[1]))))
    deb = re.findall(r"[A-Za-z0-9.+_:-]+ *\([<>=]+ *[^)]*\)", text)
    rpm = [v.strip() for v in re.findall(r"(?m)^(?:(?:Build)?Requires|Recommends|Suggests): *(.*)$", text) if re.search(r"[<>=]", v)]
    own = re.compile(r"\(= \$\{(binary|source):Version\}\)$|^debhelper-compat \(= 13\)$|= %\{version\}-%\{release\}$")
    return [f for f in deb + rpm if not own.search(f) and not THIRD_PARTY_FLOORS.match(f)]


@unittest.skipUnless(shutil.which("make"), "make is not installed")
class Rules(Tree):
    """debian/rules' own steps, as dpkg-buildpackage runs them for one architecture."""

    def make(self, target, arch):
        bin_ = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_, exist_ok=True)
        # the reader's files are split by dh_install from the .install lists: not this test's concern
        with open(os.path.join(bin_, "dh_install"), "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(os.path.join(bin_, "dh_install"), 0o755)
        # the base database's builder and the contract directory's path: this test is about what the rules pass them
        with open(os.path.join(bin_, "pkg-config"), "w") as f:
            f.write("#!/bin/sh\necho /contract/dir\n")
        os.chmod(os.path.join(bin_, "pkg-config"), 0o755)
        with open(self.path("tools", "records-db.py"), "w") as f:
            f.write("import sys\nopen('records-db.args', 'w').write(' '.join(sys.argv[1:]))\n"
                    "open(sys.argv[sys.argv.index('--out') + 1], 'w').write('database')\n")
        env = dict(os.environ, PATH=bin_ + os.pathsep + os.environ["PATH"])
        r = subprocess.run(["make", "-f", "debian/rules", target, f"DEB_HOST_ARCH={arch}"], cwd=self.root,
                           capture_output=True, text=True, env=env)
        return r

    def read_args(self):
        with open(self.path("records-db.args")) as f:
            return f.read().split()

    def installed(self):
        base = self.path("debian", PKG, "usr", "share", "omx", "qualification")
        return sorted(os.path.relpath(os.path.join(d, f), base) for d, _, fs in os.walk(base) for f in fs)

    def test_arm64_installs_only_the_rpi5_sets(self):
        self.with_two_cells()
        r = self.make("override_dh_install", "arm64")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.installed(), ["qualification.sqlite", "rpi5/zynthian-vangelis/a.qualification.json",
                                            "rpi5/zynthian-vangelis/provenance.json"])
        self.assertEqual(self.read_args(), ["--records", "records", "--class", "rpi5", "--contract-dir", "/contract/dir",
                                            "--command", "build/plugin-qualification-db",
                                            "--built-from-file", "BUILT_FROM", "--out",
                                            f"debian/{PKG}/usr/share/omx/qualification/qualification.sqlite"])
        base = self.path("debian", PKG, "usr", "share", "omx", "qualification")
        self.assertTrue(filecmp.cmp(os.path.join(base, "rpi5", "zynthian-vangelis", "provenance.json"),
                                    self.path("records", "rpi5", "zynthian-vangelis", "provenance.json"), shallow=False))

    def test_amd64_installs_only_the_x86_64_sets(self):
        self.with_two_cells()
        r = self.make("override_dh_install", "amd64")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.installed(), ["qualification.sqlite"] + [f"x86-64/{s}/{f}" for s in CELLS
                                                                       for f in ("a.qualification.json", "provenance.json")])
        self.assertIn("--class x86-64 ", " ".join(self.read_args()) + " ")
        self.assertNotIn("rpi5", self.read_args())

    def test_an_architecture_with_no_class_or_no_set_fails_the_build(self):
        r = self.make("override_dh_install", "i386")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("deb architecture i386 has no class", r.stderr)
        r = self.make("override_dh_install", "amd64")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("class x86-64 of deb architecture amd64 has no set under records/x86-64/", r.stderr)


class Prove(Tree):
    def prove(self, kind, arch, extra_classes=(), image=None, os_release=None, base=b"SQLite format 3\x00", **env_extra):
        bin_ = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_, exist_ok=True)
        for tool in ("apt-get", "dpkg", "dpkg-query", "dnf", "rpm", "plugin-qualify-sync"):
            with open(os.path.join(bin_, tool), "w") as f:
                f.write(STUB)
            os.chmod(os.path.join(bin_, tool), 0o755)
        fake = os.path.join(self.tmp.name, "root")
        # what the package installs: the sets of its architecture's classes
        for cls, s in sets.carried(self.root, kind, arch):
            self.add_set(cls, s, under=fake)
        for cls, s in extra_classes:
            self.add_set(cls, s, under=fake)
        # and the base database beside the classes, as the spec and debian/rules install it (None: a package without it)
        if base is not None:
            qual = os.path.join(fake, "usr", "share", "omx", "qualification")
            os.makedirs(qual, exist_ok=True)
            with open(os.path.join(qual, "qualification.sqlite"), "wb") as f:
                f.write(base)
        # the image's own identity: /etc/os-release under PROVE_ROOT (a Fedora 44 container, or Debian 13 for the deb)
        image = image or ("fedora", "44") if kind == "rpm" else image or ("debian", "13")
        os.makedirs(os.path.join(fake, "etc"), exist_ok=True)
        if os_release is not None:
            with open(os.path.join(fake, "etc", "os-release"), "w") as f:
                f.write(os_release)
        elif image != "none":
            with open(os.path.join(fake, "etc", "os-release"), "w") as f:
                f.write(f'NAME="Test"\nID={image[0]}\nVERSION_ID="{image[1]}"\n')
        os.makedirs(self.path("pkgs", "trixie"), exist_ok=True)
        log = os.path.join(self.tmp.name, "log")
        open(log, "w").close()
        env = {"PATH": bin_ + os.pathsep + os.environ["PATH"], "PROVE_ROOT": fake, "STUB_LOG": log, "PROVE_ARCH": arch,
               **env_extra}
        saved = dict(os.environ)
        os.environ.update(env)
        try:
            rc, out = self.run_main("prove", kind, "pkgs")
        finally:
            os.environ.clear()
            os.environ.update(saved)
        with open(log) as f:
            return rc, out, f.read()

    def steps(self, log):
        return [l for l in log.splitlines() if re.match(r"(apt-get|dnf|plugin-qualify-sync|grid|host_class)", l)]

    def test_the_rpm_is_installed_once_and_every_set_synced_in_turn(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64")
        self.assertEqual(rc, 0, out + log)
        self.assertIn("2 of 2 sets proven, 0 not proven (measured on another host class)", out)
        self.assertEqual(self.steps(log), [
            f"dnf install -y --setopt=install_weak_deps=False ./pkgs/{PKG}-[0-9]*.x86_64.rpm plugin-qualify",
            "dnf install -y --setopt=install_weak_deps=False omx-plugins-clap omx-plugins-lv2",
            "plugin-qualify-sync --system", "host_class x86-64", "grid 48000/512",
            "dnf remove -y omx-plugins-clap omx-plugins-lv2",
            "dnf install -y --setopt=install_weak_deps=False omx-plugins-clap omx-plugins-lv2",
            "plugin-qualify-sync --system", "host_class x86-64", "grid 96000/256",
            "dnf remove -y omx-plugins-clap omx-plugins-lv2",
            f"dnf remove -y {PKG}"])

    def test_the_base_database_beside_the_classes_is_no_class(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64")
        self.assertEqual(rc, 0, out + log)
        self.assertNotIn("installs the classes", out)

    def test_a_package_without_its_base_database_fails_the_proof(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", base=None)
        self.assertEqual(rc, 1)
        self.assertIn("installs no base database qualification.sqlite", out)

    def test_an_empty_base_database_fails_the_proof(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", base=b"")
        self.assertEqual(rc, 1)
        self.assertIn("installs no base database qualification.sqlite", out)

    def test_a_set_the_sync_does_not_take_fails_the_proof(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", BAD_GRID="96000/256")
        self.assertEqual(rc, 1)
        self.assertIn("1 of 2 sets proven, 0 not proven (measured on another host class); failed: fedora44-96000-256", out)

    def test_plugins_taken_from_another_set_too_are_a_wrong_winner_not_a_failure(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", WRONG_SET="fedora44-48000-512", PROVE_NOTES=os.path.join(self.tmp.name, "notes.md"))
        self.assertEqual(rc, 0, out + log)
        self.assertIn("plugin-qualify takes fedora44-48000-512,fedora44-96000-256; the store's rule's winner is fedora44-96000-256", self.notes())

    def two_tiers_at_a_cell(self):
        """x86-64 as the release carries it: the provisional set and the reference set of one cell."""
        self.add_set("x86-64", "fedora44-48000-64", tier="provisional", measured="2026-11-09", cells=[(48000, 64)])
        self.add_set("x86-64", "fedora44-rt-48000-64", tier="reference", measured="2026-11-09", cells=[(48000, 64)])

    def notes(self):
        with open(os.path.join(self.tmp.name, "notes.md")) as f:
            return f.read()

    def test_the_set_the_sync_takes_at_a_cell_is_recorded_beside_the_rules_winner(self):
        # plugin-qualify 0.20.7 takes the first set by name that holds the cell: the provisional set, not the reference one
        self.two_tiers_at_a_cell()
        rc, out, log = self.prove("rpm", "x86_64", PROVE_NOTES=os.path.join(self.tmp.name, "notes.md"))
        self.assertEqual(rc, 0, out + log)
        self.assertIn("1 of 2 sets proven, 0 not proven (measured on another host class), 1 UNPROVEN (never taken by the sync): fedora44-rt-48000-64", out)
        self.assertIn("::warning::1 cells where plugin-qualify takes another set than the store's rule gives them", out)
        notes = self.notes()
        self.assertIn("### WRONG WINNER", notes)
        self.assertIn("- x86-64 48000/64: plugin-qualify takes fedora44-48000-64; the store's rule's winner is fedora44-rt-48000-64", notes)
        self.assertIn("### UNPROVEN sets", notes)
        self.assertIn("- x86-64/fedora44-rt-48000-64: never taken by the sync at its cell (x86-64 48000/64: it takes fedora44-48000-64)", notes)
        self.assertNotIn("x86-64/fedora44-48000-64: never taken", notes)

    def test_a_sync_that_takes_the_rules_winner_is_no_wrong_winner_and_the_other_set_is_unproven(self):
        self.two_tiers_at_a_cell()
        rc, out, log = self.prove("rpm", "x86_64", STUB_AT_48000_64="fedora44-rt-48000-64", PROVE_NOTES=os.path.join(self.tmp.name, "notes.md"))
        self.assertEqual(rc, 0, out + log)
        notes = self.notes()
        self.assertNotIn("WRONG WINNER", notes)
        self.assertIn("### Cells where the sync takes the set the store's rule gives them\n\n- x86-64 48000/64: plugin-qualify takes fedora44-rt-48000-64, the store's rule's winner", notes)
        self.assertIn("- x86-64/fedora44-48000-64: never taken by the sync", notes)

    def test_the_pi_cell_sets_the_sync_does_not_take_are_unproven_and_their_cells_wrong_winners(self):
        # the dry run: all three sets hardware, the base measured earlier; 0.20.7 took the base at the cells
        shutil.rmtree(self.path("records", "rpi5", "zynthian-vangelis"))
        for name, measured, cells in (("zynthian-vangelis", "2026-11-06", [(48000, 128), (48000, 256), (96000, 256)]),
                                      ("zynthian-vangelis-48000-256", "2026-11-08", [(48000, 256)]),
                                      ("zynthian-vangelis-96000-256", "2026-11-08", [(96000, 256)])):
            self.add_set("rpi5", name, tier="hardware", measured=measured, cells=cells)
        rc, out, log = self.prove("deb", "arm64", STUB_AT_48000_256="zynthian-vangelis", STUB_AT_96000_256="zynthian-vangelis",
                                  STUB_HOST="zynthian-vangelis", PROVE_NOTES=os.path.join(self.tmp.name, "notes.md"))
        self.assertEqual(rc, 0, out + log)
        self.assertIn("1 of 3 sets proven, 0 not proven (measured on another host class), 2 UNPROVEN (never taken by the sync): "
                      "zynthian-vangelis-48000-256 zynthian-vangelis-96000-256", out)
        notes = self.notes()
        for cellname in ("48000/256", "96000/256"):
            self.assertIn(f"- rpi5 {cellname}: plugin-qualify takes zynthian-vangelis; the store's rule's winner is zynthian-vangelis-{cellname.replace('/', '-')}", notes)
        self.assertNotIn("WRONG WINNER: cells where the sync takes another set than the store's rule gives them\n\n- rpi5, the cells", notes)

    def test_a_sync_that_takes_nothing_still_fails_the_proof(self):
        self.two_tiers_at_a_cell()
        rc, out, log = self.prove("rpm", "x86_64", BAD_GRID="48000/64", PROVE_NOTES=os.path.join(self.tmp.name, "notes.md"))
        self.assertEqual(rc, 1)
        self.assertIn("failed: fedora44-48000-64 fedora44-rt-48000-64", out)

    def test_two_sets_of_one_tier_and_date_at_a_cell_fail_the_proof_by_the_rules_name(self):
        self.add_set("x86-64", "fedora44-48000-64", tier="provisional", measured="2026-11-09", cells=[(48000, 64)])
        self.add_set("x86-64", "fedora44-b-48000-64", tier="provisional", measured="2026-11-09", cells=[(48000, 64)])
        rc, out, log = self.prove("rpm", "x86_64")
        self.assertEqual(rc, 1)
        self.assertIn("claim-duplicate", out)
        self.assertNotIn("plugin-qualify-sync", log)

    def notes_path(self):
        return os.path.join(self.tmp.name, "notes.md")

    def test_a_channel_that_serves_another_omx_plugins_version_leaves_the_records_unproven_not_failed(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", STUB_OMX_VERSION="0.19.3-1.fc45", BAD_GRID="96000/256", PROVE_NOTES=self.notes_path())
        self.assertEqual(rc, 0, out + log)
        self.assertIn("1 of 2 sets proven, 0 not proven (measured on another host class), 1 UNPROVEN (never taken by the sync): fedora44-96000-256", out)
        with open(self.notes_path()) as f:
            notes = f.read()
        self.assertIn("### UNPROVEN records", notes)
        self.assertIn("- x86-64/fedora44-96000-256: urn:a (omx-plugins measured 0.18.0-1.fc44, the channel serves 0.19.3-1.fc45)", notes)
        self.assertIn("- x86-64/fedora44-96000-256: every record is of omx-plugins bytes the channel no longer serves", notes)
        # the channel's omx-plugins, whatever its version: never pinned to the one a set measured
        self.assertEqual(log.count("dnf install -y --setopt=install_weak_deps=False omx-plugins-clap omx-plugins-lv2"), 2)
        self.assertNotIn("omx-plugins-clap-0.", log)

    def test_one_unproven_record_beside_an_applied_one_leaves_the_set_proven_and_names_it(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", STUB_OMX_VERSION="0.19.3-1.fc45", ALSO_DIFFERS="urn:c", PROVE_NOTES=self.notes_path())
        self.assertEqual(rc, 0, out + log)
        self.assertIn("2 of 2 sets proven", out)
        self.assertIn("2 records UNPROVEN: binary differs", out)
        with open(self.notes_path()) as f:
            self.assertEqual(f.read().count("urn:c"), 2)

    def test_every_differing_record_left_unmeasured_for_want_of_a_jack_server_is_unproven_not_failed(self):
        # (a) the combined dry run's log: the sync measures what it refused and, with no JACK server, exits non-zero
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", STUB_OMX_VERSION="0.19.3-1.fc45", BAD_GRID="96000/256", STUB_NO_JACK="1", PROVE_NOTES=self.notes_path())
        self.assertEqual(rc, 0, out + log)
        self.assertIn("1 of 2 sets proven, 0 not proven (measured on another host class), 1 UNPROVEN (never taken by the sync): fedora44-96000-256", out)
        with open(self.notes_path()) as f:
            self.assertIn("- x86-64/fedora44-96000-256: urn:a (omx-plugins measured 0.18.0-1.fc44, the channel serves 0.19.3-1.fc45)", f.read())

    def test_an_unmeasured_plugin_the_sync_did_not_refuse_as_binary_differs_fails(self):
        # (b) one differs, one unrelated plugin is left unmeasured too
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", STUB_OMX_VERSION="0.19.3-1.fc45", BAD_GRID="96000/256", STUB_NO_JACK="1", STUB_UNMEASURED="2",
                                  STUB_EXTRA_LINE="urn:other: unmeasured (qualify.sync.not-measured): no JACK server", PROVE_NOTES=self.notes_path())
        self.assertEqual(rc, 1)
        self.assertIn("failed: fedora44-96000-256", out)

    def test_a_crash_beside_a_differing_record_fails(self):
        # (c) one differs, and a plugin crashed
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", STUB_OMX_VERSION="0.19.3-1.fc45", BAD_GRID="96000/256", STUB_NO_JACK="1", STUB_UNMEASURED="1",
                                  STUB_CRASHED="1", PROVE_NOTES=self.notes_path())
        self.assertEqual(rc, 1)
        self.assertIn("failed: fedora44-96000-256", out)

    def test_a_failing_sync_with_no_differing_record_fails(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", BAD_GRID="96000/256", BAD_LINE="distributed: urn:a: applied (fedora44-96000-256)", STUB_NO_JACK="1")
        self.assertEqual(rc, 1)

    def test_binary_differs_at_the_same_omx_plugins_version_still_fails(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", BAD_GRID="96000/256", PROVE_NOTES=self.notes_path())
        self.assertEqual(rc, 1)
        self.assertIn("failed: fedora44-96000-256", out)

    def test_any_other_refusal_still_fails_when_the_versions_differ(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", STUB_OMX_VERSION="0.19.3-1.fc45", BAD_GRID="96000/256",
                                  BAD_LINE="distributed: urn:a: measured here", PROVE_NOTES=self.notes_path())
        self.assertEqual(rc, 1)
        self.assertIn("failed: fedora44-96000-256", out)

    def test_the_arm64_deb_is_proven_with_no_grid(self):
        self.with_two_cells()
        rc, out, log = self.prove("deb", "arm64")
        self.assertEqual(rc, 0, out + log)
        self.assertIn("1 of 1 sets proven, 0 not proven (measured on another host class)", out)
        self.assertEqual(self.steps(log), [
            f"apt-get install -y --no-install-recommends ./pkgs/trixie/{PKG}_*_arm64.deb lv2vocoder plugin-qualify",
            "plugin-qualify-sync --system", "host_class rpi5",
            f"apt-get remove -y {PKG}"])
        hconf = os.path.join(self.tmp.name, "root", "etc", "omx", "plugin-hostd.conf")
        self.assertIn(f"host_class rpi5\nhostd_conf {hconf}\nhostd_port 0\n", log)
        self.assertNotIn("is plugin-hostd's setting now", out)

    def test_a_package_that_installs_another_class_fails_the_proof(self):
        self.with_two_cells()
        rc, out, log = self.prove("deb", "arm64", extra_classes=[("x86-64", "fedora44-48000-512")])
        self.assertEqual(rc, 1)
        self.assertNotIn("plugin-qualify-sync", log)
        self.assertIn(f"apt-get remove -y {PKG}", log)

    def with_an_rpi5_set(self):
        """x86_64's package carrying a set of the rpi5 class too (the proof names it, it does not prove it)."""
        real = sets.carried
        self.addCleanup(setattr, sets, "carried", real)
        sets.carried = lambda root, kind, arch: real(root, kind, arch) + [("rpi5", "zynthian-vangelis")]

    def test_a_fedora44_set_is_proven_on_a_fedora45_image(self):
        # qualification results are stable: x86-64 is a host class, not an operating system
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", image=("fedora", "45"))
        self.assertEqual(rc, 0, out + log)
        self.assertIn("2 of 2 sets proven, 0 not proven (measured on another host class)", out)
        self.assertEqual(log.count("plugin-qualify-sync --system"), 2)
        # plugin-hostd has no clap_extra: the lib64 folder goes in its clap_path
        self.assertEqual(log.count("clap_path /usr/lib64/clap\n"), 2)
        self.assertNotIn("is plugin-hostd's setting now", out)
        self.assertNotIn("::notice::", out)
        self.assertNotIn("::warning::", out)

    def test_a_set_of_another_host_class_is_named_and_not_proven_whatever_the_os(self):
        self.with_two_cells()
        self.with_an_rpi5_set()
        for image in (("fedora", "44"), ("fedora", "45")):
            shutil.rmtree(os.path.join(self.tmp.name, "root"), ignore_errors=True)
            rc, out, log = self.prove("rpm", "x86_64", image=image)
            self.assertEqual(rc, 0, out + log)
            self.assertIn("::notice::rpi5/zynthian-vangelis: a set of the rpi5 class, not proven on an x86-64 machine", out)
            self.assertIn("1 sets of another host class, not proven on an x86-64 machine", out)
            self.assertIn("2 of 3 sets proven, 1 not proven (measured on another host class)", out)
            self.assertEqual(log.count("plugin-qualify-sync --system"), 2)
            self.assertNotIn("::warning::", out)

    def test_a_set_measured_on_this_host_class_is_proven(self):
        self.with_two_cells()
        rc, out, log = self.prove("rpm", "x86_64", image=("fedora", "44"))
        self.assertEqual(rc, 0, out + log)
        self.assertIn("2 of 2 sets proven, 0 not proven (measured on another host class)", out)
        self.assertNotIn("::notice::", out)

    def test_no_set_of_this_host_class_warns_and_does_not_fail(self):
        self.with_two_cells()
        real = sets.carried
        self.addCleanup(setattr, sets, "carried", real)
        sets.carried = lambda root, kind, arch: [("rpi5", "zynthian-vangelis")]
        rc, out, log = self.prove("rpm", "x86_64", image=("fedora", "45"))
        self.assertEqual(rc, 0, out + log)
        self.assertIn("::warning::proved 0 of 1 sets: none is a set of the x86-64 class", out)
        self.assertIn("0 of 1 sets proven, 1 not proven (measured on another host class)", out)
        self.assertNotIn("plugin-qualify-sync", log)

    def test_a_set_without_a_host_class_in_its_name_is_always_proven(self):
        self.with_two_cells()
        rc, out, log = self.prove("deb", "arm64", image=("debian", "13"))
        self.assertEqual(rc, 0, out + log)
        self.assertIn("1 of 1 sets proven, 0 not proven (measured on another host class)", out)

    def test_a_package_that_carries_no_set_fails_the_proof(self):
        self.with_two_cells()
        saved = sets.carried
        sets.carried = lambda root, kind, arch: []
        try:
            rc, out, log = self.prove("rpm", "x86_64")
        finally:
            sets.carried = saved
        self.assertEqual(rc, 1, out)
        self.assertIn("::error::", out)
        self.assertIn("carries no set", out)

    def test_no_set_is_not_a_proof(self):
        os.environ["PROVE_ARCH"] = "x86_64"
        try:
            self.assertEqual(self.run_main("prove", "rpm", "pkgs")[0], 1)
        finally:
            del os.environ["PROVE_ARCH"]


if __name__ == "__main__":
    unittest.main()
