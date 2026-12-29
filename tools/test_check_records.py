#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tools/check-records.py on the comparison records: a set built in a temporary directory, then broken one way at a time.

    python3 -m unittest tools/test_check_records.py
"""
import copy
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("check_records", os.path.join(HERE, "check-records.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

_gspec = importlib.util.spec_from_file_location("golden_domain", os.path.join(HERE, "golden_domain.py"))
golden = importlib.util.module_from_spec(_gspec)
_gspec.loader.exec_module(golden)
HOST_PROFILES, HOST_CLASSES, write_domain = golden.HOST_PROFILES, golden.HOST_CLASSES, golden.write_domain
DOMAIN_ROOT = []


def setUpModule():
    """the golden domain, where the checker reads it (OMX_CONTRACT_PATH): the tests read no installed one"""
    tmp = tempfile.TemporaryDirectory()
    DOMAIN_ROOT.append(tmp)
    os.environ["OMX_CONTRACT_PATH"] = write_domain(tmp.name)


def tearDownModule():
    os.environ.pop("OMX_CONTRACT_PATH", None)
    DOMAIN_ROOT.pop().cleanup()


COND = {"rate": 48000, "quantum": 256, "cycles": 5, "soakS": 10, "windowMs": 2000, "timeoutMs": 10000, "jack": "jackd 1.9.22", "realtime": "rtprio 70"}
PASS = {k: {"result": "pass"} for k in ("loads", "instantiates", "output", "cycles", "soak", "rtSafe")}
FIG = {"cpu": {"result": "measured", "percent": 0.5}, "latency": {"result": "not-observable", "detail": "mod-host sets no JACK latency callback"}}
VERSIONS = {"omx-clap-host": "omx-clap-host 0.27.0", "plugin-hostd": "plugin-hostd 0.16.0", "mod-host": "mod-host 0.10.6", "jalv": "jalv 1.8.0"}


def row(host, clean=True):
    checks = {**copy.deepcopy(PASS), **copy.deepcopy(FIG)}
    if not clean:
        checks["soak"] = {"result": "fail", "detail": "the host ended during the soak (SIGSEGV)"}
    r = {"host": host, "version": VERSIONS[host], "status": "ran", "checks": checks, "runsClean": clean}
    if not clean:
        r["crash"] = {"step": "soak", "signal": "SIGSEGV"}
    return r


# the rows in the order plugin-qualify writes them (compare.ts COMPARE_HOSTS); held to the domain's hosts by a test below
ROWS = ("omx-clap-host", "plugin-hostd", "mod-host", "jalv")


def record(uri, dirty=()):
    return {
        "schema": "plugin-qualify.comparison-record/1",
        "plugin": {"format": "lv2", "id": uri},
        "stimulus": "tone",
        "conditions": COND,
        "measuredAt": "2026-11-04T10:00:00.000Z",
        "hosts": [row(h, h not in dirty) for h in ROWS],
    }


def summary(records):
    hosts = []
    for h in ROWS:
        rows = [r for rec in records for r in rec["hosts"] if r["host"] == h]
        n = len(rows)
        clean = sum(1 for r in rows if r["runsClean"])
        crashes = sum(1 for r in rows if r.get("crash"))
        hosts.append({"host": h, "version": VERSIONS[h], "status": "ran", "plugins": n, "loads": n, "instantiates": n, "output": n,
                      "runsClean": clean, "rtSafe": n, "rtObserved": n, "crashes": crashes, "cpuMedianPercent": 0.5,
                      "latencyObservable": h != "mod-host"})
    return {"schema": "plugin-qualify.comparison-summary/1", "hostClass": "x86-64", "set": "t", "measured": "2026-11-04",
            "publishable": True, "missing": [], "conditions": COND, "records": len(records), "common": len(records),
            "hosts": hosts, "beats": {}}


class ComparisonRecords(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.set = os.path.join(self.tmp.name, "x86-64", "t")
        os.makedirs(self.set)
        probe = b"{}"
        self.write("provenance.json", {"schema": check.PROVENANCE_SCHEMA, "set": "t", "hostClass": "x86-64",
                                       "package": {"name": "plugin-qualification-db-x86-64-t"}, "hostProfile": "omx-clap-host"})
        with open(os.path.join(self.set, "a.probe.json"), "wb") as f:
            f.write(probe)
        self.write("a.default.qualification.json", {
            "schema": check.RECORD_SCHEMA, "binary": {"path": "a.so", "files": [{"path": "a.so", "sha256": "0" * 64}]},
            "verdicts": [{"host": "omx-clap-host"}], "probe": {"file": "a.probe.json", "bytes": len(probe), "sha256": hashlib.sha256(probe).hexdigest()}})
        self.records = [record("urn:a"), record("urn:b", dirty=("mod-host",))]
        for i, r in enumerate(self.records):
            self.write(f"p{i}-lv2-000000000000.comparison.json", r)
        self.write(check.SUMMARY, summary(self.records))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, obj):
        with open(os.path.join(self.set, name), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def problems(self):
        return check.check_set(self.set)[0]

    def test_a_whole_set_passes(self):
        self.assertEqual(self.problems(), [])

    def test_an_absolute_binary_path_is_refused_by_name(self):
        """Section 3.7: a record names its binary relative to the item's install root; no record of the old form is added."""
        rec = json.load(open(os.path.join(self.set, "a.default.qualification.json")))
        rec["binary"]["path"] = "/usr/lib/clap/a.clap/Contents/x86_64-linux/a.so"
        self.write("a.default.qualification.json", rec)
        found = [p for p in self.problems() if "path-absolute" in p]
        self.assertEqual(len(found), 1, self.problems())
        self.assertIn("a.default.qualification.json", found[0])
        self.assertIn("/usr/lib/clap/a.clap/Contents/x86_64-linux/a.so", found[0])

    def pin_digest(self, entry):
        rec = json.load(open(os.path.join(self.set, "a.default.qualification.json")))
        rec["binary"]["files"][0].update(entry)
        self.write("a.default.qualification.json", rec)
        return [p for p in self.problems() if "pindigest" in p]

    def test_a_pin_digest_of_elf_load_on_a_file_entry_passes(self):
        """Section 3.9: an ELF entry keeps its file/1 sha256 and may hold its elf-load/1 digest beside it."""
        self.assertEqual(self.pin_digest({"pinDigest": {"scheme": "elf-load/1", "sha256": "1" * 64}}), [])
        self.assertEqual(self.problems(), [])

    def test_a_pin_digest_not_of_its_shape_is_refused_by_name(self):
        for pd in ({"scheme": "file/1", "sha256": "1" * 64}, {"scheme": "elf-load/1", "sha256": "1" * 63},
                   {"scheme": "elf-load/1"}, {"scheme": "elf-load/1", "sha256": "1" * 64, "more": 1}, "1" * 64):
            with self.subTest(pinDigest=pd):
                found = self.pin_digest({"pinDigest": pd})
                self.assertEqual(len(found), 1, self.problems())
                self.assertIn("pindigest-shape", found[0])
                self.assertIn("a.default.qualification.json", found[0])

    def test_a_pin_digest_on_an_entry_already_elf_load_is_refused_by_name(self):
        found = self.pin_digest({"scheme": "elf-load/1", "pinDigest": {"scheme": "elf-load/1", "sha256": "1" * 64}})
        self.assertEqual(len(found), 1, self.problems())
        self.assertIn("pindigest-shape", found[0])

    def test_comparison_records_need_their_summary(self):
        os.remove(os.path.join(self.set, check.SUMMARY))
        self.assertTrue(any("is missing, and the set holds 2 comparison records" in p for p in self.problems()))

    def test_an_unpublishable_summary_is_not_shipped(self):
        s = summary(self.records)
        s["publishable"] = False
        s["missing"] = [{"host": "jalv", "reason": "jalv is not installed (not on PATH)"}]
        self.write(check.SUMMARY, s)
        self.assertTrue(any("is not publishable (jalv: jalv is not installed" in p for p in self.problems()))

    def test_both_references_ran(self):
        s = summary(self.records)
        s["hosts"] = [h for h in s["hosts"] if h["host"] != "jalv"]
        self.write(check.SUMMARY, s)
        self.assertTrue(any("jalv did not run" in p for p in self.problems()))

    def test_the_summary_counts_are_its_records(self):
        s = summary(self.records)
        next(h for h in s["hosts"] if h["host"] == "mod-host")["runsClean"] = 2
        self.write(check.SUMMARY, s)
        self.assertTrue(any("mod-host: runsClean is 2, its records give 1" in p for p in self.problems()))

    def test_the_hosts_are_the_domains_adapter_hosts(self):
        self.assertEqual(sorted(ROWS), sorted(check.qualification_words(check.HOSTS_ITEM)))
        r = record("urn:a")
        r["hosts"][0]["host"] = "carla"
        self.write("p0-lv2-000000000000.comparison.json", r)
        self.assertTrue(any("a row of the unknown host 'carla'" in x for x in self.problems()))

    def test_a_row_without_its_checks_is_refused(self):
        r = record("urn:a")
        del r["hosts"][2]["checks"]["rtSafe"]
        r["hosts"][3] = {"host": "jalv", "version": None, "status": "skipped"}
        self.write("p0-lv2-000000000000.comparison.json", r)
        p = self.problems()
        self.assertTrue(any("mod-host: check rtSafe is None" in x for x in p))
        self.assertTrue(any("jalv: skipped with no reason" in x for x in p))

    def test_not_observable_is_a_result_not_a_failure(self):
        r = record("urn:a")
        r["hosts"][2]["checks"]["rtSafe"] = {"result": "not-observable", "detail": "no callback"}
        self.write("p0-lv2-000000000000.comparison.json", r)
        s = summary([r, self.records[1]])
        mod = next(h for h in s["hosts"] if h["host"] == "mod-host")
        mod["rtSafe"], mod["rtObserved"] = 1, 1
        self.write(check.SUMMARY, s)
        self.assertEqual(self.problems(), [])


class LeftOut(unittest.TestCase):
    """Issue #5's ruling: the two dry runs and every record of the openmixer-console profile (the console key, which
    waits for its desk run) stay out of records/. A set that carries either turns the check red, by name."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.make("t")

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, name, prov=None, binary=None):
        self.set = os.path.join(self.tmp.name, "x86-64", name)
        os.makedirs(self.set, exist_ok=True)
        probe = b"{}"
        self.write("provenance.json", {"schema": check.PROVENANCE_SCHEMA, "set": name, "hostClass": "x86-64",
                                       "package": {"name": f"plugin-qualification-db-x86-64-{name}"},
                                       "hostProfile": "omx-clap-host", "settings": {"host_class": "x86-64", "clap_extra": "/usr/lib64/clap"},
                                       "sources": {f"plugin-qualification-db tools/fedora44 (Job), records branch records/fedora44/{name}": "0" * 40},
                                       **(prov or {})})
        with open(os.path.join(self.set, "a.probe.json"), "wb") as f:
            f.write(probe)
        self.write("a.default.qualification.json", {
            "schema": check.RECORD_SCHEMA, "binary": binary or {"path": "a.clap", "files": [{"path": "a.clap", "sha256": "0" * 64}]},
            "verdicts": [{"host": "omx-clap-host"}, {"host": "openmixer-console"}],
            "probe": {"file": "a.probe.json", "bytes": len(probe), "sha256": hashlib.sha256(probe).hexdigest()}})

    def write(self, name, obj):
        with open(os.path.join(self.set, name), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def problems(self):
        return check.check_set(self.set)[0]

    def assert_refused(self, words):
        p = self.problems()
        self.assertTrue(any(words in x for x in p), p)

    def test_a_set_of_the_device_profile_passes(self):
        # a record of the omx-clap-host profile may judge the console too: a verdict for openmixer-console is no console key
        self.assertEqual(self.problems(), [])

    def test_a_set_of_the_console_profile_is_the_console_key(self):
        self.make("t", prov={"hostProfile": "openmixer-console"})
        self.assert_refused("the console key")

    def test_a_dry_run_set_name(self):
        self.make("dry-rt-dry-1")
        self.assert_refused("a dry run")

    def test_a_dry_run_records_branch(self):
        self.make("t", prov={"sources": {"plugin-qualification-db tools/fedora44 (Job), records branch records/fedora44/dry-rt-dry-1": "0" * 40}})
        self.assert_refused("a dry run")

    def test_a_dry_run_plugin_path_in_the_settings(self):
        for key, value in (("clap_path", "/work/dry/clap"), ("lv2_path", "/work/dry/lv2")):
            with self.subTest(setting=key):
                self.make("t", prov={"settings": {"host_class": "x86-64", key: value}})
                self.assert_refused("a dry run")

    def test_a_record_of_a_dry_run_binary(self):
        for binary in ({"path": "/work/dry/clap/a.clap", "files": [{"path": "a.clap", "sha256": "0" * 64}]},
                       {"path": "a.clap", "files": [{"path": "/work/dry/clap/a.clap", "sha256": "0" * 64}]}):
            with self.subTest(binary=binary):
                self.make("t", binary=binary)
                self.assert_refused("a dry run")


class ProvenanceWords(unittest.TestCase):
    """The words a provenance holds are the `qualification` domain's (QUALIFICATION_HOST_PROFILES, _HOST_CLASSES; owner
    plugin-qualification), read from the first directory of OMX_CONTRACT_PATH that holds it, else the installed contract
    directory. Golden: the two templates' words, accepted. Sabotage: a scratch domain without one of them rejects it."""

    HERE = os.path.dirname(os.path.abspath(__file__))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = os.environ.get("OMX_CONTRACT_PATH")
        self.addCleanup(self.restore)

    def restore(self):
        if self.saved is None:
            os.environ.pop("OMX_CONTRACT_PATH", None)
        else:
            os.environ["OMX_CONTRACT_PATH"] = self.saved

    def make_set(self, template, host_class):
        with open(os.path.join(self.HERE, template, "provenance-template.json"), encoding="utf-8") as f:
            prov = json.load(f)
        path = os.path.join(self.tmp.name, "records", host_class, "t")
        os.makedirs(path)
        prov.update({"schema": check.PROVENANCE_SCHEMA, "set": "t", "hostClass": host_class,
                     "package": {"name": f"plugin-qualification-db-{host_class}-t"}})
        with open(os.path.join(path, "provenance.json"), "w", encoding="utf-8") as f:
            json.dump(prov, f)
        return path

    def word_problems(self, path):
        return [p for p in check.check_set(path)[0] if "hostProfile" in p or "host class" in p or "host_class" in p]

    def test_the_templates_words_are_accepted(self):
        self.assertEqual(self.word_problems(self.make_set("fedora44", "x86-64")), [])
        self.assertEqual(self.word_problems(self.make_set("rpi5", "rpi5")), [])

    def test_sabotage_a_domain_without_the_profile_rejects_it(self):
        os.environ["OMX_CONTRACT_PATH"] = write_domain(os.path.join(self.tmp.name, "d"), profiles=("openmixer-console",))
        got = self.word_problems(self.make_set("fedora44", "x86-64"))
        self.assertTrue(any("omx-clap-host" in p and "hostProfile" in p for p in got), got)

    def test_sabotage_a_domain_without_the_class_rejects_it(self):
        os.environ["OMX_CONTRACT_PATH"] = write_domain(os.path.join(self.tmp.name, "d"), classes=("rpi5",))
        got = self.word_problems(self.make_set("fedora44", "x86-64"))
        self.assertTrue(any("x86-64" in p for p in got), got)

    def test_a_directory_without_the_domain_is_refused_by_name(self):
        os.environ["OMX_CONTRACT_PATH"] = os.path.join(self.tmp.name, "nowhere")
        with unittest.mock.patch.object(check, "INSTALLED_CONTRACT_DIR", os.path.join(self.tmp.name, "nowhere")):
            with self.assertRaises(SystemExit) as raised:
                check.check_set(self.make_set("fedora44", "x86-64"))
        self.assertIn("qualification", str(raised.exception))


class OneCellSets(unittest.TestCase):
    """A set named <set>-<rate>-<quantum> holds only that cell: its records measured it and its provenance names it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.set = os.path.join(self.tmp.name, "x86-64", "t-48000-512")
        os.makedirs(self.set)
        self.prov = {"schema": check.PROVENANCE_SCHEMA, "set": "t-48000-512", "hostClass": "x86-64", "grid": "48000/512",
                     "package": {"name": "plugin-qualification-db-x86-64-t-48000-512"}, "hostProfile": "omx-clap-host"}
        self.write("provenance.json", self.prov)
        self.add_record("a", [(48000, 512)])

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, obj):
        with open(os.path.join(self.set, name), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def add_record(self, name, cells):
        probe = name.encode()
        with open(os.path.join(self.set, f"{name}.probe.json"), "wb") as f:
            f.write(probe)
        self.write(f"{name}.default.qualification.json", {
            "schema": check.RECORD_SCHEMA, "binary": {"path": "a.so", "files": [{"path": "a.so", "sha256": "0" * 64}]},
            "verdicts": [{"host": "omx-clap-host"}],
            "measurements": {"grid": [{"rate": r, "quantum": q, "outcome": "probe.ok"} for r, q in cells]},
            "probe": {"file": f"{name}.probe.json", "bytes": len(probe), "sha256": hashlib.sha256(probe).hexdigest()}})

    def problems(self):
        return check.check_set(self.set)[0]

    def test_a_set_of_its_cell_passes(self):
        self.assertEqual(self.problems(), [])

    def test_a_record_of_another_cell_is_refused(self):
        self.add_record("b", [(96000, 256)])
        self.assertTrue(any("b.default.qualification.json: measured 96000/256, not 48000/512" in p for p in self.problems()))

    def test_a_record_with_no_grid_is_refused(self):
        self.add_record("c", [])
        self.assertTrue(any("c.default.qualification.json: measured no cell, not 48000/512" in p for p in self.problems()))

    def test_a_multi_cell_record_is_refused_by_name(self):
        self.add_record("d", [(48000, 256), (48000, 512)])
        self.assertIn(f"{self.set}/d.default.qualification.json: multi-cell record: one set per cell since 2026-11-16 "
                      "(it measured 48000/256, 48000/512)", self.problems())

    def test_a_multi_cell_record_is_refused_in_a_set_that_names_no_cell(self):
        # the shape of records/rpi5/zynthian-vangelis before its conversion: no cell in the name, several in each record
        old = os.path.join(self.tmp.name, "rpi5", "zynthian-vangelis")
        os.makedirs(old)
        for n in os.listdir(self.set):
            with open(os.path.join(self.set, n), "rb") as f, open(os.path.join(old, n), "wb") as g:
                g.write(f.read())
        with open(os.path.join(old, "provenance.json"), "w", encoding="utf-8") as f:
            json.dump({**self.prov, "set": "zynthian-vangelis", "hostClass": "rpi5", "grid": "48000/256,96000/256",
                       "package": {"name": "plugin-qualification-db-rpi5-zynthian-vangelis"}}, f)
        self.set = old
        self.add_record("e", [(48000, 256), (96000, 256)])
        self.assertTrue(any("e.default.qualification.json: multi-cell record: one set per cell since" in p for p in self.problems()))

    def test_the_provenance_names_the_cell(self):
        self.write("provenance.json", {**self.prov, "grid": "96000/256"})
        self.assertTrue(any("its grid '96000/256' does not name 48000/512" in p for p in self.problems()))
        self.write("provenance.json", {k: v for k, v in self.prov.items() if k != "grid"})
        self.assertTrue(any("its grid None does not name 48000/512" in p for p in self.problems()))

    def test_a_set_that_names_no_cell_is_not_held_to_one(self):
        self.assertIsNone(check.set_cell("zynthian-vangelis"))
        self.assertEqual(check.set_cell("zynthian-vangelis-48000-256"), (48000, 256))
        self.assertEqual(check.grid_cells("48000/256,96000/256; adapter passes at 48000/128"), {(48000, 256), (96000, 256), (48000, 128)})
        self.assertEqual(check.grid_cells([{"rate": 48000, "quantum": 512}, "96000/256"]), {(48000, 512), (96000, 256)})


if __name__ == "__main__":
    unittest.main()
