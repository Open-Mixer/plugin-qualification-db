#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The x86-64 sets of the reference tier, measured with real-time priority, beside the non-real-time sets: each is a
set of its own, named fedora44-rt-<rate>-<quantum>, and reads as plugin-qualify-sync reads it (tools/check-records.py).
The non-real-time sets keep their names and their tier. Where both tiers hold a cell, the reader answers with the
reference tier (the store spec, section 4; test/test_reader.c and test/test_command.sh).

    python3 -m unittest tools/test_reference_sets.py
"""
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
X86 = os.path.join(ROOT, "records", "x86-64")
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

# the 22 runs of the fedora44 Job with real-time priority, one set per cell
REFERENCE = sorted([f"fedora44-rt-{r}-{q}" for r in (44100, 48000, 88200, 96000) for q in (64, 128, 256, 512)]
                   + [f"fedora44-rt-{r}-{q}" for r in (176400, 192000) for q in (128, 256, 512)])
# the non-real-time sets: the ten main held before the reference tier joined, and the run at 192000/128
# (records/fedora44/20261109-c192000-128), which joins as a set of its own
PROVISIONAL = sorted([f"fedora44-{r}-{q}" for r in (48000, 96000) for q in (64, 128, 256, 512)]
                     + [f"fedora44-192000-{q}" for q in (128, 256, 512)])
RECORDS_PER_SET = 1109


def provenance(name):
    with open(os.path.join(X86, name, "provenance.json"), encoding="utf-8") as f:
        return json.load(f)


class ReferenceSets(unittest.TestCase):
    def test_the_sets(self):
        """The x86-64 class holds the 22 reference sets and the 11 non-real-time sets, and nothing else."""
        self.assertEqual(sorted(os.listdir(X86)), sorted(REFERENCE + PROVISIONAL))

    def test_tier_from_the_name(self):
        """A set named fedora44-rt-* is of the reference tier, measured with SCHED_FIFO granted; every other x86-64 set
        is provisional: the tier reads from the name."""
        for name in sorted(os.listdir(X86)):
            p = provenance(name)
            with self.subTest(set=name):
                if name in REFERENCE:
                    self.assertEqual(p.get("tier"), "reference")
                    self.assertTrue(p["realtime"].startswith("SCHED_FIFO granted"), p["realtime"])
                    self.assertIn("SCHED_FIFO", p["jack"])
                else:
                    self.assertEqual(p.get("tier"), "provisional")
                    self.assertNotIn("-rt-", name)

    def test_each_set_whole(self):
        """Each reference set: its own name and package in its provenance, its one cell, 1109 records each with its
        probe output, the provenance, and nothing else."""
        for name in REFERENCE:
            with self.subTest(set=name):
                p = provenance(name)
                rate, quantum = map(int, re.search(r"-([0-9]+)-([0-9]+)$", name).groups())
                self.assertEqual(p["set"], name)
                self.assertEqual(p["hostClass"], "x86-64")
                self.assertEqual(p["package"]["name"], f"plugin-qualification-db-x86-64-{name}")
                self.assertEqual(p["cell"], {"rate": rate, "quantum": quantum})
                files = os.listdir(os.path.join(X86, name))
                recs = [f for f in files if f.endswith(".qualification.json")]
                probes = [f for f in files if f.endswith(".probe.json")]
                self.assertEqual(len(recs), RECORDS_PER_SET)
                self.assertEqual(sorted(f[: -len(".qualification.json")] for f in recs),
                                 sorted(f[: -len(".probe.json")] for f in probes))
                self.assertEqual(len(files), 2 * RECORDS_PER_SET + 1)

    def test_the_non_real_time_run_at_192000_128(self):
        """The run without real-time priority at 192000/128 is a set of its own, tier provisional, 120 records with
        their probe outputs, beside the reference set of that cell; its provenance names its records branch."""
        name = "fedora44-192000-128"
        p = provenance(name)
        self.assertEqual(p.get("tier"), "provisional")
        self.assertTrue(p["realtime"].startswith("none"), p["realtime"])
        self.assertEqual(p["cell"], {"rate": 192000, "quantum": 128})
        self.assertEqual(p["package"]["name"], f"plugin-qualification-db-x86-64-{name}")
        self.assertIn("records/fedora44/20261109-c192000-128", " ".join(p["sources"]))
        files = os.listdir(os.path.join(X86, name))
        self.assertEqual(len([f for f in files if f.endswith(".qualification.json")]), 120)
        self.assertEqual(len([f for f in files if f.endswith(".probe.json")]), 120)
        self.assertEqual(len(files), 241)
        r = subprocess.run([sys.executable, "-B", os.path.join(HERE, "check-records.py"), os.path.join(X86, name)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-2000:])

    def test_the_raspberry_pi_re_measure(self):
        """Ruling 2026-11-20: samplv1 and drumkv1, measured again on the Raspberry Pi 5 on 2026-11-08
        (records/rpi5/20261109), are sets of their own, one per cell, tier hardware, beside the measurement of 2026-11-06,
        one set per cell since 2026-11-30 (zynthian-vangelis-grid-<rate>-<quantum>), whose samplv1 and drumkv1
        records at these cells are retired beside them (owner 2026-11-30, per plugin and cell)."""
        rpi5 = os.path.join(ROOT, "records", "rpi5")
        self.assertEqual(sorted(os.listdir(rpi5)),
                         ["zynthian-vangelis-48000-256", "zynthian-vangelis-96000-256",
                          # the Raspberry Pi fill of the plugins no record covered, one set per cell
                          "zynthian-vangelis-fill-1220-48000-128", "zynthian-vangelis-fill-1220-48000-256",
                          "zynthian-vangelis-fill-1220-96000-256",
                          "zynthian-vangelis-grid-48000-128", "zynthian-vangelis-grid-48000-256", "zynthian-vangelis-grid-96000-256"])
        for name, rate in (("zynthian-vangelis-48000-256", 48000), ("zynthian-vangelis-96000-256", 96000)):
            d = os.path.join(rpi5, name)
            with open(os.path.join(d, "provenance.json"), encoding="utf-8") as f:
                p = json.load(f)
            self.assertEqual((p["set"], p["hostClass"], p["tier"], p["measured"]), (name, "rpi5", "hardware", "2026-11-08"))
            self.assertEqual(p["cell"], {"rate": rate, "quantum": 256})
            self.assertIn("records/rpi5/20261109", " ".join(p["sources"]))
            files = sorted(os.listdir(d))
            self.assertEqual([f for f in files if f.endswith(".qualification.json")],
                             ["http___drumkv1.sourceforge.net_lv2@0.2-7d179bdcf9e5.default.qualification.json",
                              "http___samplv1.sourceforge.net_lv2@0.2-c9cd8fb3102f.default.qualification.json"])
            self.assertEqual(len(files), 5)
            r = subprocess.run([sys.executable, "-B", os.path.join(HERE, "check-records.py"), d],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-2000:])

    def test_the_sets_read(self):
        """tools/check-records.py reads every reference set with no refusal."""
        r = subprocess.run([sys.executable, "-B", os.path.join(HERE, "check-records.py")]
                           + [os.path.join(X86, n) for n in REFERENCE], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-4000:])

    def test_packaged(self):
        """The amd64 and x86_64 packages carry every x86-64 set, of either tier, each at the cell of its name."""
        for kind, arch in (("deb", "amd64"), ("rpm", "x86_64")):
            carried = {s for c, s in sets.carried(ROOT, kind, arch) if c == "x86-64"}
            self.assertTrue(set(REFERENCE + PROVISIONAL) <= carried, sorted(set(REFERENCE + PROVISIONAL) - carried))
        for name in REFERENCE + PROVISIONAL:
            rate, quantum = name.rsplit("-", 2)[1:]
            self.assertEqual(sets.cell(name), f"{rate}/{quantum}", name)
            if "cell" in provenance(name):
                self.assertEqual(provenance(name)["cell"], {"rate": int(rate), "quantum": int(quantum)}, name)


if __name__ == "__main__":
    unittest.main()
