#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tools/build-package.sh puts a run of two cells into records/ as two sets, and the one package follows them.

    python3 -m unittest tools/test_build_package.py

The script runs on a copy of this tree (tools, packaging, debian) with records/ holding the rpi5 set alone and no
x86-64 set, whatever sets this branch carries, and the stand-in tools/testdata/plugin-qualify-records-package first on
PATH: it writes a real .deb of what it was given, so the script's own unpacking (ar, tar) is what is tested. The run
is tools/testdata/run, the layout of tools/fedora44/measure.sh: b48000-512/qualification and
b96000-256/qualification, one record and one unmeasured plugin each.
"""
import filecmp
import importlib.util
import json
import re
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# the version the spec carries today: a build at it changes nothing the test does not expect
with open(os.path.join(ROOT, "packaging", "plugin-qualification-db-base.spec")) as _f:
    _spec = _f.read().splitlines()
VERSION = next(l.split()[1] for l in _spec if l.startswith("Version:"))
# owner 2026-12-21: the house standard Release, a republish's build number, else 1 (tools/sets.py RELEASE_FORM)
RELEASE_LINE = "Release: %{?omx_build}%{!?omx_build:1}%{?dist}"
DATA = os.path.join(HERE, "testdata")
RUN = os.path.join(DATA, "run")
CELLS = {"48000-512": "48000/512", "96000-256": "96000/256"}
SPEC = ("packaging", "plugin-qualification-db-base.spec")

spec = importlib.util.spec_from_file_location("check_records", os.path.join(HERE, "check-records.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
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


class BuildPackage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tree = os.path.join(self.tmp.name, "tree")
        for d in ("packaging", "debian"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(self.tree, d))
        os.makedirs(os.path.join(self.tree, "tools"))
        for f in ("build-package.sh", "check-records.py", "sets.py"):
            shutil.copy2(os.path.join(HERE, f), os.path.join(self.tree, "tools", f))
        # another class's set, which no run of these tests may touch
        self.other = os.path.join(self.tree, "records", "rpi5", "zynthian-vangelis")
        os.makedirs(self.other)
        with open(os.path.join(self.other, "provenance.json"), "w") as f:
            f.write("{}\n")
        # the tree as it starts: no x86-64 set and the arm64 deb the only format released
        ra = os.path.join(self.tree, "packaging", "release-arches")
        with open(ra) as f:
            head = [l for l in f if l.startswith("#")]
        with open(ra, "w") as f:
            f.write("".join(head) + "deb arm64\nrpm\n")
        self.debian = self.snapshot("debian")

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, *args, version=VERSION, rc=0):
        env = dict(os.environ, PATH=DATA + os.pathsep + os.environ["PATH"])
        r = subprocess.run(["bash", os.path.join(self.tree, "tools", "build-package.sh"), *args,
                            "--provenance", os.path.join(DATA, "provenance.json"), "--version", version],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
        return r

    def snapshot(self, d):
        """{relative path: bytes} of a directory of the tree"""
        base = os.path.join(self.tree, d)
        out = {}
        for top, _, files in os.walk(base):
            for f in files:
                with open(os.path.join(top, f), "rb") as fh:
                    out[os.path.relpath(os.path.join(top, f), base)] = fh.read()
        return out

    def spec_text(self):
        return self.read(*SPEC)

    def assert_folded_by_the_rpm(self, names):
        text = self.spec_text()
        for n in names:
            self.assertNotIn(n, text)
        # the relations are the renamed records package's upgrade path and the writer's older callers (tools/sets.py)
        self.assertEqual([l for l in text.split("\n") if re.match(r"(Provides|Obsoletes|Conflicts):", l)
                          and not sets.upgrade_path(sets.UPGRADE_PATH_RPM, l.split(":", 1)[0], l.split(":", 1)[1])
                          and not sets.refuses_old_callers(sets.OLD_CALLERS_RPM, l.split(":", 1)[0], l.split(":", 1)[1])], [])

    def read(self, *path):
        with open(os.path.join(self.tree, *path), encoding="utf-8") as f:
            return f.read()

    def assert_cell_set(self, cls, name, cell, base):
        d = os.path.join(self.tree, "records", cls, name)
        prov = json.loads(self.read("records", cls, name, "provenance.json"))
        self.assertEqual(prov["set"], name)
        self.assertEqual(prov["hostClass"], cls)
        self.assertEqual(prov["package"], {"name": f"plugin-qualification-db-{cls}-{name}", "version": VERSION})
        self.assertEqual(prov["grid"], cell)
        self.assertEqual(prov["hostProfile"], "omx-clap-host")
        # the records are the device's bytes, the unmeasured plugin stays out
        q = os.path.join(RUN, base, "qualification")
        shipped = sorted(f for f in os.listdir(d) if f != "provenance.json")
        self.assertEqual(shipped, sorted(f for f in os.listdir(q) if not f.endswith(".unmeasured.json")))
        for f in shipped:
            self.assertTrue(filecmp.cmp(os.path.join(d, f), os.path.join(q, f), shallow=False), f)
        problems, records = check.check_set(d)
        self.assertEqual((problems, records), ([], 1))

    def test_a_run_gives_one_set_per_cell_and_the_package_follows(self):
        r = self.build("--from-run", RUN, "--set", "fedora44", "--host-class", "x86-64")
        self.assertIn("2 sets from", r.stdout)
        self.assertEqual(sorted(os.listdir(os.path.join(self.tree, "records", "x86-64"))),
                         ["fedora44-48000-512", "fedora44-96000-256"])
        for suffix, cell in CELLS.items():
            self.assert_cell_set("x86-64", f"fedora44-{suffix}", cell, f"b{suffix}")
        self.assertIn(f"\nVersion: {VERSION}\n", self.spec_text())
        # the package carries no relation to the older names (they are pruned from the channel); nothing in debian/ is per set
        self.assert_folded_by_the_rpm(["plugin-db-qualification-x86-64-fedora44", "omx-qualification-x86-64-fedora44",
                                       "plugin-db-qualification-x86-64-fedora44-48000-512",
                                       "plugin-db-qualification-x86-64-fedora44-96000-256"])
        self.assertEqual(self.snapshot("debian"), self.debian)
        self.assertEqual(os.listdir(self.other), ["provenance.json"])
        self.assertEqual(sets.problems(self.tree), [])
        if shutil.which("rpmspec"):
            names = subprocess.run(["rpmspec", "-q", "--target", "x86_64", "--qf", "%{name}\n", os.path.join(self.tree, *SPEC)],
                                   capture_output=True, text=True, check=True).stdout.split()
            self.assertEqual(names, ["plugin-qualification-db-base", "libplugin-qualification-db",
                                     "libplugin-qualification-db-devel", "plugin-qualification-db",
                                     "plugin-qualification-db-schema", "plugin-qualification-db-write"])

    def test_an_rpi5_run_adds_sets_and_no_packaging(self):
        spec_before = self.spec_text()
        self.build("--from-run", RUN, "--set", "zynthian-vangelis", "--host-class", "rpi5")
        self.assertEqual(sorted(os.listdir(os.path.join(self.tree, "records", "rpi5"))),
                         ["zynthian-vangelis", "zynthian-vangelis-48000-512", "zynthian-vangelis-96000-256"])
        for suffix, cell in CELLS.items():
            self.assert_cell_set("rpi5", f"zynthian-vangelis-{suffix}", cell, f"b{suffix}")
        # no stanza and no install file: the arm64 package carries records/rpi5/ whole, and the spec does not move
        self.assertEqual(self.snapshot("debian"), self.debian)
        spec = self.spec_text()
        self.assert_folded_by_the_rpm([])
        self.assertEqual(spec, spec_before)
        self.assertEqual(os.listdir(self.other), ["provenance.json"])
        self.assertEqual(sets.problems(self.tree), [])

    def test_the_version_goes_where_it_lives(self):
        # a version the tree does not hold yet, so that the changelog gets a new top entry (0.2.0 was one until the tree
        # itself went to 0.2.0)
        r = self.build("--from-run", RUN, "--set", "fedora44", "--host-class", "x86-64", version="0.99.0")
        self.assertIn(f"\nVersion: 0.99.0\n{RELEASE_LINE}\n", self.spec_text())
        self.assertTrue(self.read("debian", "changelog").startswith("plugin-qualification-db (0.99.0) unstable"))
        self.assertIn("debian/changelog: the top entry now names 0.99.0", r.stderr)
        self.assertEqual(sets.problems(self.tree), [])

    def test_a_dated_version_or_a_release_stamp_is_refused(self):
        """#81: a date is never --version; owner 2026-12-21: the Release is the standard form, so --release, the date
        stamp it once took, is refused by name. Nothing is written on a refusal."""
        spec_before = self.spec_text()
        r = self.build("--from-run", RUN, "--set", "fedora44", "--host-class", "x86-64", version="2026120101", rc=2)
        self.assertIn("--version 2026120101 is not 0.MAJOR.MINOR", r.stderr)
        r = self.build("--from-run", RUN, "--set", "fedora44", "--host-class", "x86-64", "--release", "2026120101", rc=2)
        self.assertIn("--release: the Release is %{?omx_build}%{!?omx_build:1}%{?dist}", r.stderr)
        self.assertEqual(self.spec_text(), spec_before)

    def test_a_class_with_no_architecture_is_refused(self):
        r = self.build("--from-run", RUN, "--set", "bullseye", "--host-class", "pi4", rc=2)
        self.assertIn("class pi4 has no architecture in packaging/arch-classes", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tree, "records", "pi4")))

    def test_one_cell_with_from_and_cell_keeps_the_other_cells(self):
        self.build("--from", os.path.join(RUN, "b48000-512", "qualification"), "--cell", "48000/512",
                   "--set", "fedora44", "--host-class", "x86-64")
        self.build("--from", os.path.join(RUN, "b96000-256", "qualification"), "--cell", "96000/256",
                   "--set", "fedora44", "--host-class", "x86-64")
        for suffix, cell in CELLS.items():
            self.assert_cell_set("x86-64", f"fedora44-{suffix}", cell, f"b{suffix}")
        # building one again replaces it alone
        self.build("--from", os.path.join(RUN, "b48000-512", "qualification"), "--cell", "48000/512",
                   "--set", "fedora44", "--host-class", "x86-64")
        self.assertEqual(sorted(os.listdir(os.path.join(self.tree, "records", "x86-64"))),
                         ["fedora44-48000-512", "fedora44-96000-256"])
        self.assertEqual(sets.problems(self.tree), [])

    def test_a_single_from_still_names_the_set_as_given(self):
        self.build("--from", os.path.join(RUN, "b48000-512", "qualification"), "--set", "fedora44", "--host-class", "x86-64")
        prov = json.loads(self.read("records", "x86-64", "fedora44", "provenance.json"))
        self.assertEqual((prov["set"], prov["grid"]), ("fedora44", "48000/512 96000/256"))
        self.assertEqual(sets.problems(self.tree), [])

    def test_a_cell_that_is_not_the_records_is_refused_by_the_check(self):
        # the 96000/256 records packaged as the 48000/512 set: the package builds, check-records refuses it
        self.build("--from", os.path.join(RUN, "b96000-256", "qualification"), "--cell", "48000/512",
                   "--set", "fedora44", "--host-class", "x86-64")
        problems, _ = check.check_set(os.path.join(self.tree, "records", "x86-64", "fedora44-48000-512"))
        self.assertTrue(any("measured 96000/256, not 48000/512" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
