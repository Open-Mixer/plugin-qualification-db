#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The rpi5 producer writes records the base loads (issue #17): a device's `plugin-qualify --out` records, packaged by
tools/rpi5/package-cells.sh and split per cell by tools/rpi5/split-cells.py convert, go into the base through the store's
own loader (tools/records-db.py, the C writer under it) with no refusal; tools/set-tier.py hardware names the
set's tier, as for every rpi5 set.

    PDQ_COMMAND=build/plugin-qualification-db python3 -m unittest tools/test_rpi5_store_form.py

The fixture, tools/testdata/rpi5-fill-1220, is two records of the 2026-12-20 fill run as the device wrote them (byte
copies, the three cells of the grid in one record) with their probe outputs, and the run's set provenance as it was
committed: the b_synth record carries `"package": null`, the balancer record `resourceHints` and a package object, the
provenance `settings.tool`, and neither record `run` or `notMeasured`. The words come from the installed contracts
(tools/installed_contract.py); without PDQ_COMMAND the tests that load a base are skipped, saying so.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "testdata", "rpi5-fill-1220")
SPLIT = os.path.join(HERE, "rpi5", "split-cells.py")
SET_TIER = os.path.join(HERE, "set-tier.py")
LOADER = os.path.join(HERE, "records-db.py")
BASE = "zynthian-vangelis-fill-1220"
CELLS = ("48000-128", "48000-256", "96000-256")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
CHECK = os.path.join(HERE, "check-records.py")
B_SYNTH = "http___gareus.org_oss_lv2_b_synth@2075.3-5717fe95263d.default.qualification.json"
B_SYNTH_PENDING = "http___gareus.org_oss_lv2_b_synth@2075.3-5717fe95263d.default.pending.json"
BALANCER = "org.openmixer.balancer@unversioned-42f2428efd51.custom.qualification.json"
BALANCER_PENDING = "org.openmixer.balancer@unversioned-42f2428efd51.custom.pending.json"
sys.path.insert(0, HERE)
from installed_contract import contract_dir, remove  # noqa: E402


def tearDownModule():
    remove()


def command():
    c = os.environ.get("PDQ_COMMAND")
    if not c:
        raise unittest.SkipTest("PDQ_COMMAND is not set: no plugin-qualification-db command to load the records with")
    return os.path.abspath(c)


def jload(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def produce(tmp, old=FIXTURE, tier=True):
    """The producer's per-cell sets of the device set <old>, under <tmp>/records/rpi5, as the fill run made them:
    split-cells.py convert, then set-tier.py hardware on each set (a Pi measures on its own audio interface)."""
    dest = os.path.join(tmp, "records", "rpi5")
    os.makedirs(dest)
    r = subprocess.run([sys.executable, "-B", SPLIT, "convert", old, dest, BASE], capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"split-cells.py convert failed: {r.stdout}{r.stderr}")
    if not tier:
        return dest
    sets = [os.path.join(dest, s) for s in sorted(os.listdir(dest))]
    r = subprocess.run([sys.executable, "-B", SET_TIER, "hardware", *sets], capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"set-tier.py failed: {r.stdout}{r.stderr}")
    return dest


def load(tmp):
    """The store's own loader over <tmp>/records: (exit status, stderr)."""
    with open(os.path.join(tmp, "BUILT_FROM"), "w", encoding="utf-8") as f:
        f.write(COMMIT + "\n")
    r = subprocess.run([sys.executable, "-B", LOADER, "--records", os.path.join(tmp, "records"),
                        "--out", os.path.join(tmp, "q.sqlite"), "--contract-dir", contract_dir(), "--command", command(),
                        "--built-from-file", os.path.join(tmp, "BUILT_FROM")], capture_output=True, text=True)
    return r.returncode, r.stderr


class FillRecordsLoad(unittest.TestCase):
    def setUp(self):
        self.cmd = command()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_the_fill_1220_device_records_load_through_the_producer(self):
        dest = produce(self.tmp.name)
        self.assertEqual(sorted(os.listdir(dest)), [f"{BASE}-{c}" for c in CELLS])
        rc, err = load(self.tmp.name)
        self.assertEqual(rc, 0, f"the store's loader refused the producer's records: {err}")
        import sqlite3
        db = sqlite3.connect(os.path.join(self.tmp.name, "q.sqlite"))
        try:
            got = db.execute("SELECT s.name, count(*) FROM record r JOIN record_set s USING (set_id) GROUP BY s.name "
                             "ORDER BY s.name").fetchall()
        finally:
            db.close()
        self.assertEqual(got, [(f"{BASE}-{c}", 2) for c in CELLS])


    def edit(self, dest, cell, name, change):
        path = os.path.join(dest, f"{BASE}-{cell}", name)
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        change(doc)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2)

    def refused(self, *words):
        rc, err = load(self.tmp.name)
        self.assertEqual(rc, 1, f"the loader took a record the store form had not made: {err}")
        for w in words:
            self.assertIn(w, err)

    # each arm of the store form, undone in its output alone: the loader refuses it by name, so every arm is load-bearing
    def test_arm_run_is_required(self):
        dest = produce(self.tmp.name)
        self.edit(dest, CELLS[0], B_SYNTH, lambda r: r.pop("run"))
        self.refused("field-absent", B_SYNTH, "run: a required field is absent")

    def test_arm_not_measured_is_required(self):
        dest = produce(self.tmp.name)
        self.edit(dest, CELLS[0], B_SYNTH, lambda r: r.pop("notMeasured"))
        self.refused("field-absent", B_SYNTH, "notMeasured: a required field is absent")

    def test_arm_settings_tool_is_no_word(self):
        dest = produce(self.tmp.name)
        self.edit(dest, CELLS[0], "provenance.json", lambda p: p["settings"].update(tool="plugin-qualify --out <dir>"))
        self.refused("word-unknown", "settings.tool", "QUALIFICATION_SYNC_SETTINGS")

    def test_arm_package_null_is_refused(self):
        dest = produce(self.tmp.name)
        self.edit(dest, CELLS[0], B_SYNTH, lambda r: r.update(package=None))
        self.refused("field-unmapped", B_SYNTH, "package")

    def test_arm_resource_hints_are_refused(self):
        dest = produce(self.tmp.name)
        hints = jload(os.path.join(dest, f"{BASE}-{CELLS[0]}", BALANCER_PENDING))["resourceHints"]
        self.edit(dest, CELLS[0], BALANCER, lambda r: r.update(resourceHints=hints))
        self.refused("field-unmapped", BALANCER, "resourceHints")

    def test_a_package_object_is_refused_too_so_it_waits_beside_the_record(self):
        dest = produce(self.tmp.name)
        pkg = jload(os.path.join(dest, f"{BASE}-{CELLS[0]}", BALANCER_PENDING))["package"]
        self.edit(dest, CELLS[0], BALANCER, lambda r: r.update(package=pkg))
        self.refused("field-unmapped", BALANCER, "package")


class StoreForm(unittest.TestCase):
    """What the producer writes, with no loader: the side file as the device wrote it, the dropped setting named, the
    round trip of split-cells.py verify, and the set check of tools/check-records.py."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_the_side_file_holds_the_fields_as_the_device_wrote_them(self):
        dest = produce(self.tmp.name)
        with open(os.path.join(FIXTURE, BALANCER), encoding="utf-8") as f:
            device = json.load(f)
        for c in CELLS:
            d = os.path.join(dest, f"{BASE}-{c}")
            with open(os.path.join(d, BALANCER_PENDING), encoding="utf-8") as f:
                text = f.read()
            side = json.loads(text)
            self.assertEqual(list(side), ["package", "resourceHints"])
            self.assertEqual(side, {"package": device["package"], "resourceHints": device["resourceHints"]})
            # the record's own text form: indent 2, a last newline
            self.assertEqual(text, json.dumps(side, indent=2, ensure_ascii=False) + "\n")
            rec = jload(os.path.join(d, BALANCER))
            self.assertNotIn("package", rec)
            self.assertNotIn("resourceHints", rec)
            # a null package is absent, in the record and beside it
            self.assertNotIn("package", jload(os.path.join(d, B_SYNTH)))
            self.assertFalse(os.path.exists(os.path.join(d, B_SYNTH_PENDING)))

    def test_run_and_not_measured_are_the_store_forms(self):
        dest = produce(self.tmp.name)
        with open(os.path.join(FIXTURE, B_SYNTH.replace(".qualification.json", ".probe.json")), encoding="utf-8") as f:
            run_id = json.load(f)["run"]["id"]
        rec = jload(os.path.join(dest, f"{BASE}-{CELLS[0]}", B_SYNTH))
        self.assertEqual(rec["run"]["id"], run_id)
        self.assertEqual([s["step"] for s in rec["run"]["steps"]][:3], ["scan", "describe", "probe"])
        self.assertEqual(rec["run"]["steps"][2]["result"], rec["probe"]["outcome"])
        self.assertEqual(rec["notMeasured"], [])
        self.assertEqual(list(rec)[-2:], ["run", "notMeasured"])

    def test_a_setting_no_word_names_is_dropped_and_said(self):
        dest = os.path.join(self.tmp.name, "records", "rpi5")
        os.makedirs(dest)
        r = subprocess.run([sys.executable, "-B", SPLIT, "convert", FIXTURE, dest, BASE], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("settings.tool dropped: not a word of QUALIFICATION_SYNC_SETTINGS", r.stdout)
        prov = jload(os.path.join(dest, f"{BASE}-{CELLS[0]}", "provenance.json"))
        old = jload(os.path.join(FIXTURE, "provenance.json"))
        self.assertEqual(prov["settings"], {"note": old["settings"]["note"]})

    def test_the_round_trip_proves_no_value_changed(self):
        # the convert's own output, before set-tier.py adds the tier
        dest = produce(self.tmp.name, tier=False)
        r = subprocess.run([sys.executable, "-B", SPLIT, "verify", FIXTURE, dest, BASE], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("round trip ok: 2 old records, 3 cells, 6 per-cell records and 6 probe outputs", r.stdout)
        # sabotage: one value of a side file changed is a difference
        side = os.path.join(dest, f"{BASE}-{CELLS[1]}", BALANCER_PENDING)
        doc = jload(side)
        doc["package"]["version"] = "0.0.0"
        with open(side, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, indent=2) + "\n")
        r = subprocess.run([sys.executable, "-B", SPLIT, "verify", FIXTURE, dest, BASE], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("a field outside the grid differs, in the record or its side file", r.stdout)

    def test_the_round_trip_holds_after_set_tier_and_refuses_another_tier_note(self):
        dest = produce(self.tmp.name)
        r = subprocess.run([sys.executable, "-B", SPLIT, "verify", FIXTURE, dest, BASE], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        p = os.path.join(dest, f"{BASE}-{CELLS[2]}", "provenance.json")
        prov = jload(p)
        prov["tierNote"] = "a note set-tier.py never writes"
        with open(p, "w", encoding="utf-8") as f:
            json.dump(prov, f, indent=2)
        r = subprocess.run([sys.executable, "-B", SPLIT, "verify", FIXTURE, dest, BASE], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("a tier set-tier.py does not write", r.stdout)

    def test_check_records_takes_the_sets_and_refuses_a_stray_side_file(self):
        dest = produce(self.tmp.name)
        sets = [os.path.join(dest, s) for s in sorted(os.listdir(dest))]
        r = subprocess.run([sys.executable, "-B", CHECK, *sets], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        stray = os.path.join(sets[0], "urn_none@1-000000000000.default.pending.json")
        with open(stray, "w", encoding="utf-8") as f:
            f.write("{\"package\": {}}\n")
        with open(os.path.join(sets[1], BALANCER_PENDING), "w", encoding="utf-8") as f:
            f.write("{\"verdicts\": []}\n")
        r = subprocess.run([sys.executable, "-B", CHECK, *sets[:2]], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("is the side file of no record beside it", r.stdout)
        self.assertIn("is not an object of package, resourceHints alone", r.stdout)

if __name__ == "__main__":
    unittest.main()
