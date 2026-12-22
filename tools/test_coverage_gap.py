#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tools/rpi5/coverage-gap.py: a device's plugins against the records of one host class, per cell. A device inventory
(what tools/rpi5/device-inventory.py writes on the device) and a records tree are built in a temporary directory, and
each plugin must come out matched, missing or stale.

    python3 -m unittest tools/test_coverage_gap.py
"""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GAP = os.path.join(HERE, "rpi5", "coverage-gap.py")
INV = os.path.join(HERE, "rpi5", "device-inventory.py")
spec = importlib.util.spec_from_file_location("coverage_gap", GAP)
gap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gap)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def record(fmt, pid, main, files, cell):
    return {"schema": "plugin-qualify.qualification-record/1", "plugin": {"format": fmt, "id": pid},
            "binary": {"path": main, "sha256": files[main], "files": [{"path": p, "sha256": h} for p, h in files.items()]},
            "measurements": {"grid": [{"rate": cell[0], "quantum": cell[1]}]}}


class Gap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        a = {"a.so": sha(b"a"), "manifest.ttl": sha(b"ma")}
        # the device: lv2 a (as recorded), lv2 b (its binary rebuilt), lv2 c (no record), clap d (as recorded), clap e
        self.inv = {"schema": "rpi5-device-inventory/1",
                    "lv2": {"a.lv2": {"files": a, "plugins": ["urn:a"]},
                            "b.lv2": {"files": {"b.so": sha(b"b2"), "manifest.ttl": sha(b"mb")}, "plugins": ["urn:b"]},
                            "c.lv2": {"files": {"c.so": sha(b"c")}, "plugins": ["urn:c1", "urn:c2"]}},
                    "clap": {"d.clap": sha(b"d"), "e.clap": sha(b"e")}}
        for cell in ((48000, 128), (48000, 256)):
            d = os.path.join(self.root, "records", "rpi5", f"s-{cell[0]}-{cell[1]}")
            os.makedirs(d)
            self.put(d, "a", record("lv2", "urn:a", "a.so", a, cell))
            self.put(d, "b", record("lv2", "urn:b", "b.so", {"b.so": sha(b"b1"), "manifest.ttl": sha(b"mb")}, cell))
            self.put(d, "d", record("clap", "d.one", "d.clap", {"d.clap": sha(b"d")}, cell))
        # 48000/256 alone also holds c1, and a record of a plugin the device does not hold
        d = os.path.join(self.root, "records", "rpi5", "s-48000-256")
        self.put(d, "c1", record("lv2", "urn:c1", "c.so", {"c.so": sha(b"c")}, (48000, 256)))
        self.put(d, "z", record("lv2", "urn:z", "z.so", {"z.so": sha(b"z")}, (48000, 256)))
        self.inv_path = os.path.join(self.root, "inv.json")
        with open(self.inv_path, "w", encoding="utf-8") as fh:
            json.dump(self.inv, fh)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, d, name, rec):
        with open(os.path.join(d, f"{name}.default.qualification.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh)

    def test_each_plugin_is_matched_missing_or_stale(self):
        recs = gap.records(os.path.join(self.root, "records"), "rpi5")
        r = gap.compare(self.inv, recs, (48000, 128))
        self.assertEqual(sorted(r["matched"]), ["clap d.clap", "lv2 urn:a"])
        self.assertEqual(sorted(r["stale"]), ["lv2 urn:b"])
        self.assertEqual(sorted(r["missing"]), ["clap e.clap", "lv2 urn:c1", "lv2 urn:c2"])

    def test_a_cell_counts_its_own_records_only(self):
        recs = gap.records(os.path.join(self.root, "records"), "rpi5")
        r = gap.compare(self.inv, recs, (48000, 256))
        self.assertEqual(sorted(r["matched"]), ["clap d.clap", "lv2 urn:a", "lv2 urn:c1"])
        self.assertEqual(sorted(r["missing"]), ["clap e.clap", "lv2 urn:c2"])
        # a record of a plugin the device does not hold is no coverage of the device
        self.assertNotIn("lv2 urn:z", r["matched"] + r["missing"] + r["stale"])

    def test_a_cell_with_no_record_has_every_plugin_missing(self):
        recs = gap.records(os.path.join(self.root, "records"), "rpi5")
        r = gap.compare(self.inv, recs, (96000, 256))
        self.assertEqual(len(r["missing"]), 6)
        self.assertEqual(r["matched"] + r["stale"], [])

    def test_command_prints_counts_and_exits_1_on_a_gap(self):
        out = subprocess.run([sys.executable, "-I", GAP, self.inv_path, os.path.join(self.root, "records"),
                              "--cells", "48000/128,48000/256"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("48000/128: plugins 6 matched 2 missing 3 stale 1", out.stdout)
        self.assertIn("48000/256: plugins 6 matched 3 missing 2 stale 1", out.stdout)

    def test_inventory_reads_bundles_and_clap_files(self):
        lv2 = os.path.join(self.root, "dev", "lv2")
        clap = os.path.join(self.root, "dev", "clap")
        os.makedirs(os.path.join(lv2, "x.lv2"))
        os.makedirs(clap)
        with open(os.path.join(lv2, "x.lv2", "manifest.ttl"), "w", encoding="utf-8") as fh:
            fh.write("@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n<urn:x>\n    a lv2:Plugin ;\n"
                     "    lv2:binary <x.so> .\n<urn:x#ui> a <http://lv2plug.in/ns/extensions/ui#X11UI> .\n")
        with open(os.path.join(lv2, "x.lv2", "x.so"), "wb") as fh:
            fh.write(b"x")
        with open(os.path.join(clap, "y.clap"), "wb") as fh:
            fh.write(b"y")
        out = subprocess.run([sys.executable, "-I", INV, "--no-lilv", lv2, clap], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        inv = json.loads(out.stdout)
        self.assertEqual(inv["lv2"]["x.lv2"]["plugins"], ["urn:x"])
        self.assertEqual(inv["lv2"]["x.lv2"]["files"]["x.so"], sha(b"x"))
        self.assertEqual(inv["clap"], {"y.clap": sha(b"y")})


if __name__ == "__main__":
    unittest.main()
