#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tools/rpi5/package-cells.sh: a device grid run becomes one set per finished cell, under the set name asked for, at
the version given, and no other set is touched. The tree is a copy of tools/, packaging/ and
debian/ in a temporary directory; plugin-qualify-records-package is a stub on PATH that packages the qualification
directory it is given as its own .deb would (./usr/share/omx/qualification/<class>/<set>-<rate>-<quantum>/).

    python3 -m unittest tools/test_package_cells.py
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

STUB = r"""#!/bin/bash
# plugin-qualify-records-package <qdir> --host-class c --set s --provenance p --version v --out o
set -euo pipefail
q=$1; shift
while [ $# -gt 0 ]; do case $1 in --host-class) c=$2;; --set) s=$2;; --provenance) p=$2;; --out) o=$2;; esac; shift 2; done
g=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["grid"].replace("/", "-"))' "$p")
w=$(mktemp -d); d=$w/usr/share/omx/qualification/$c/$s-$g; mkdir -p "$d"
cp "$q"/*.json "$d"/; cp "$p" "$d/provenance.json"
(cd "$w" && tar -cJf data.tar.xz ./usr && echo 2.0 > debian-binary && tar -cJf control.tar.xz debian-binary \
  && ar rc "$o/stub.deb" debian-binary control.tar.xz data.tar.xz)
rm -rf "$w"
"""


class PackageCells(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.root = os.path.join(t, "tree")
        for d in ("tools", "packaging", "debian"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(self.root, d),
                            ignore=shutil.ignore_patterns("__pycache__", "testdata"))
        # a set the run must not touch
        self.keep = os.path.join(self.root, "records", "rpi5", "zynthian-vangelis-grid-48000-256")
        os.makedirs(self.keep)
        with open(os.path.join(self.keep, "kept.json"), "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        self.bin = os.path.join(t, "bin")
        os.makedirs(self.bin)
        stub = os.path.join(self.bin, "plugin-qualify-records-package")
        with open(stub, "w", encoding="utf-8") as fh:
            fh.write(STUB)
        os.chmod(stub, 0o755)
        self.grid = os.path.join(t, "grid")
        for cell, done in (("b48000-128", True), ("b96000-256", True), ("b48000-512", False)):
            q = os.path.join(self.grid, cell, "qualification")
            os.makedirs(q)
            with open(os.path.join(q, "a.default.qualification.json"), "w", encoding="utf-8") as fh:
                json.dump({"plugin": {"format": "lv2", "id": "urn:a"}, "verdicts": []}, fh)
            if done:
                open(os.path.join(self.grid, cell, "done"), "w").close()
        meta = os.path.join(self.grid, "meta")
        os.makedirs(meta)
        for n, v in (("model", "Raspberry Pi 5 Model B Rev 1.0"), ("kernel", "6.12.0"),
                     ("packages.tsv", "plugin-qualify\t0.25.0"), ("sources.tsv", "zynthian-ui\tabc"),
                     ("image", "ZynthianOS on the plugin-hostd branch")):
            with open(os.path.join(meta, n), "w", encoding="utf-8") as fh:
                fh.write(v + "\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cells(self, *args):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"])
        return subprocess.run(["bash", os.path.join(self.root, "tools", "rpi5", "package-cells.sh"), self.grid, *args],
                              capture_output=True, text=True, env=env)

    def test_each_finished_cell_is_a_set_of_the_name_asked_for(self):
        out = self.run_cells("0.2.2", "zynthian-vangelis-1220")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        sets = sorted(os.listdir(os.path.join(self.root, "records", "rpi5")))
        self.assertEqual(sets, ["zynthian-vangelis-1220-48000-128", "zynthian-vangelis-1220-96000-256",
                                "zynthian-vangelis-grid-48000-256"])
        self.assertTrue(os.path.exists(os.path.join(self.keep, "kept.json")))
        with open(os.path.join(self.root, "records", "rpi5", "zynthian-vangelis-1220-96000-256", "provenance.json"),
                  encoding="utf-8") as fh:
            prov = json.load(fh)
        self.assertEqual(prov["grid"], "96000/256")
        self.assertEqual(prov["image"], "ZynthianOS on the plugin-hostd branch")
        self.assertEqual(prov["packages"], {"plugin-qualify": "0.25.0"})
        self.assertIn("48000-512: not finished; not packaged", out.stdout)
        with open(os.path.join(self.root, "packaging", "plugin-qualification-db-base.spec"), encoding="utf-8") as fh:
            self.assertIn("\nRelease: %{?omx_build}%{!?omx_build:1}%{?dist}\n", fh.read())

    def test_the_runs_own_provenance_is_laid_over_the_template(self):
        with open(os.path.join(self.grid, "meta", "provenance.json"), "w", encoding="utf-8") as fh:
            json.dump({"realtime": "plugin-qualify --isolate beside the device's jack2", "settings": {"note": "one run a bundle"},
                       "kernel": "not the device's"}, fh)
        out = self.run_cells("0.2.2", "zynthian-vangelis-1220")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        with open(os.path.join(self.root, "records", "rpi5", "zynthian-vangelis-1220-48000-128", "provenance.json"),
                  encoding="utf-8") as fh:
            prov = json.load(fh)
        self.assertEqual(prov["realtime"], "plugin-qualify --isolate beside the device's jack2")
        self.assertEqual(prov["settings"], {"note": "one run a bundle"})
        # the device's own meta stands over the overlay
        self.assertEqual(prov["kernel"], "6.12.0")
        self.assertEqual(prov["image"], "ZynthianOS on the plugin-hostd branch")

    def test_a_release_stamp_is_refused(self):
        """Owner 2026-12-21: no release stamp is taken; one in the set's place (the old <grid> <version> <release>
        [<set>] call) is refused by name, never packaged as a set named for a date."""
        out = self.run_cells("0.2.2", "2026122001", "zynthian-vangelis-1220")
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("2026122001 is a release stamp", out.stderr)
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, "records", "rpi5"))),
                         ["zynthian-vangelis-grid-48000-256"])


if __name__ == "__main__":
    unittest.main()
