#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The writer of a layer (this repository's qualification store spec, section 6.1): `put` and `delete` of
tools/qualification_db.py into the user or the system layer file, the command plugin-qualification-db-write, and every
refusal by its exact name.

    python3 -m unittest tools/test_qualification_db_write.py

The words come from the owners' contract documents as their packages install them (TEST ONLY, the writer reads no
variable for it): tools/installed_contract.py assembles a contract directory from OMX_CONTRACT_PATH, else the installed
contract directory (plugin-qualification-contract, plugin-hostd-protocol-contract, plugin-db-contract, omx-clap-contract);
a domain not installed skips the tests that need the words, naming its package, and a CI run that skips is red. The
fixture records are records of records/, in the section 3.7 form the rewrite of records/ gives them (a CLAP record's
relative binary.path and its hostExtensions).
"""
import contextlib
import copy
import errno
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import qualification_db as q  # noqa: E402
from installed_contract import contract_dir, remove  # noqa: E402

RECORDS = os.path.join(REPO, "records")
# the header is plugin-hostd's (<plugin-hostd/pqdb.h>, plugin-hostd#26): the Makefile exports PQDB_H, the installed one otherwise
HEADER = os.environ.get("PQDB_H", "/usr/include/plugin-hostd/pqdb.h")
X86 = ("x86-64", "fedora44-48000-512")
# the rpi5 measurement of 2026-11-06, one set per cell since 2026-11-30 (tools/rpi5/split-cells.py), in the grid order its
# records held before the split
RPI5_CELLS = ("zynthian-vangelis-grid-48000-256", "zynthian-vangelis-grid-96000-256",
              "zynthian-vangelis-grid-48000-128")
LV2 = ("rpi5", RPI5_CELLS[0])


def tearDownModule():
    remove()


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def first_difference(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}: only in the {'record' if k in a else 'database'}"
            d = first_difference(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} elements in the record, {len(b)} in the database"
        for i, (x, y) in enumerate(zip(a, b)):
            d = first_difference(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    if isinstance(a, bool) != isinstance(b, bool) or a != b:
        return f"{path}: {a!r} in the record, {b!r} in the database"
    return None


def without_sentences(rec):
    """The record as the database gives it back: its sentences are not stored (section 3.5)."""
    rec = copy.deepcopy(rec)
    rec["binary"].pop("unpinnable", None)
    rec["tiers"].pop("dimmed", None)
    for s in rec["run"]["steps"]:
        s.pop("detail", None)
    for c in rec["measurements"]["grid"]:
        c.get("memory", {}).pop("unmeasuredDetail", None)
    for u in rec["measurements"].get("unmeasured", []):
        u.pop("detail", None)
    return rec


def first_record(src=X86, predicate=lambda r: True, published=False):
    """(record, offer, host class) of the first record of a real set that satisfies the predicate, in the form of section
    3.7: a CLAP record's binary.path is its file's own name and its hostExtensions are the probe output's list (a
    crashed or timed-out probe offered none, and the record gets none). The record is as plugin-qualify writes it,
    without the published sets' pinDigest (section 3.9), unless `published`."""
    cls, set_ = src
    d = os.path.join(RECORDS, cls, set_)
    for f in sorted(os.listdir(d), key=os.fsencode):
        if not f.endswith(".qualification.json"):
            continue
        rec = load(os.path.join(d, f))
        if not published:
            for e in rec["binary"]["files"]:
                e.pop("pinDigest", None)
        if rec["plugin"]["format"] == "clap":
            rec["binary"]["path"] = rec["binary"]["files"][0]["path"]
            offer = load(os.path.join(d, rec["probe"]["file"]))["offer"]
            rec.pop("hostExtensions", None)
            if "clapExtensions" in offer:
                rec["hostExtensions"] = offer["clapExtensions"]
        if predicate(rec):
            return rec, f.rsplit(".", 3)[-3], cls
    raise AssertionError(f"no record of {src} satisfies the predicate")


def multi_cell(rec):
    """The record as a plugin-qualify run writes it to a user layer, every cell it measured in one record: its cells of
    the rpi5 per-cell sets joined back in their old grid order."""
    name = rec["probe"]["file"][: -len(".probe.json")] + ".qualification.json"
    rec, grid = copy.deepcopy(rec), []
    for s in RPI5_CELLS:
        p = os.path.join(RECORDS, "rpi5", s, name)
        if os.path.isfile(p):
            grid += load(p)["measurements"]["grid"]
    rec["measurements"]["grid"] = grid
    return rec


class Layer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pdq-layer-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "qualification")
        self.db = os.path.join(self.root, "qualification.sqlite")
        self.rec, self.offer, self.cls = first_record(
            LV2, lambda r: r["plugin"]["format"] == "clap" and len(multi_cell(r)["measurements"]["grid"]) > 1)
        self.rec = multi_cell(self.rec)

    def put(self, rec=None, scope="user", offer=None, cls=None, root=None):
        return q.put(rec if rec is not None else self.rec, scope=scope, offer=offer or self.offer, host_class=cls or self.cls,
                     depth="full", under_load=0, contract_dir=contract_dir(), root=root or self.root)

    def rows(self, sql, *args):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql, args).fetchall()

    def refused(self, name, *words, rec=None):
        with self.assertRaises(q.Refusal) as cm:
            self.put(rec)
        self.assertEqual(cm.exception.name, name, str(cm.exception))
        for w in words:
            self.assertIn(w, str(cm.exception))
        self.assertFalse(os.path.exists(self.db), "a refusal created the layer")

    def edited(self, fn, rec=None):
        r = copy.deepcopy(rec or self.rec)
        fn(r)
        return r

    def other_offer(self):
        """The record and the word of the other offer: the probe file's name carries the offer."""
        other = "custom" if self.offer == "default" else "default"
        return self.edited(lambda r: r["probe"].update(file=r["probe"]["file"].replace(f".{self.offer}.", f".{other}."))), other

    def export(self):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            return q.Exporter(db).export_record(1)


class Columns(Layer):
    """Case 24: the columns of the row judge (record_extension, record.host_extensions, cell.rt_own_threads and
    rt_other_*) are written and read back, and the DDL's own checks hold."""

    def named(self, rec):
        return f"{rec['probe']['file'][: -len('.' + self.offer + '.probe.json')]}"

    def put_back(self, rec):
        self.put(rec)
        got = self.export()
        self.assertIsNone(first_difference(without_sentences(rec), got))
        return got

    def test_24_host_extensions_of_a_clap_record_round_trip(self):
        rec = self.edited(lambda r: r.update(hostExtensions=["clap.log", "clap.params"]))
        self.assertEqual(self.put_back(rec)["hostExtensions"], ["clap.log", "clap.params"])
        self.assertEqual(self.rows("SELECT host_extensions FROM record"), [(1,)])
        self.assertEqual(self.rows("SELECT ord, extension FROM record_extension ORDER BY ord"),
                         [(0, "clap.log"), (1, "clap.params")])

    def test_24_an_empty_list_of_host_extensions_is_data(self):
        self.assertEqual(self.put_back(self.edited(lambda r: r.update(hostExtensions=[])))["hostExtensions"], [])
        self.assertEqual(self.rows("SELECT host_extensions FROM record"), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM record_extension"), [(0,)])

    def test_24_a_clap_record_without_the_list_is_stored_without_it(self):
        """A probe that crashed or timed out offered no list (254 records of records/): nothing is guessed, the column
        stays NULL, and the row judge owes figures-unreadable (section 6.2)."""
        self.assertNotIn("hostExtensions", self.put_back(self.edited(lambda r: r.pop("hostExtensions", None))))
        self.assertEqual(self.rows("SELECT host_extensions FROM record"), [(None,)])

    PACKAGE = {"format": "rpm", "name": "lsp-plugins-clap", "version": "1.2.23", "release": "1.fc45", "distro": "fc45", "arch": "x86_64"}
    PACKAGE_ROW = "SELECT pkg_format, pkg_name, pkg_version, pkg_release, pkg_distro, pkg_arch FROM record"

    def test_the_package_of_a_record_round_trips(self):
        self.assertEqual(self.put_back(self.edited(lambda r: r.update(package=self.PACKAGE)))["package"], self.PACKAGE)
        self.assertEqual(self.rows(self.PACKAGE_ROW), [tuple(self.PACKAGE.values())])

    def test_a_part_the_package_manager_does_not_state_stays_null(self):
        package = {**self.PACKAGE, "release": None, "distro": None, "arch": None}
        self.assertEqual(self.put_back(self.edited(lambda r: r.update(package=package)))["package"], package)

    def test_a_binary_no_package_owns_is_stored_without_one(self):
        self.put(self.edited(lambda r: r.update(package=None)))
        self.assertNotIn("package", self.export())
        self.assertEqual(self.rows(self.PACKAGE_ROW), [(None,) * 6])

    def test_a_package_that_is_not_whole_is_refused(self):
        short = {k: v for k, v in self.PACKAGE.items() if k != "arch"}
        self.refused("field-absent", "package", "arch", rec=self.edited(lambda r: r.update(package=short)))
        self.refused("field-unmapped", "package", "epoch", rec=self.edited(lambda r: r.update(package={**self.PACKAGE, "epoch": "1"})))
        for name, bad in (("name", {**self.PACKAGE, "name": None}), ("package", "lsp-plugins")):
            with self.assertRaises(q.Refusal, msg=name):
                self.put(self.edited(lambda r: r.update(package=bad)))

    def test_24_an_lv2_record_has_none(self):
        rec, offer, cls = first_record(LV2, lambda r: r["plugin"]["format"] == "lv2")
        self.put(rec, offer=offer, cls=cls)
        self.assertEqual(self.rows("SELECT host_extensions FROM record"), [(None,)])
        self.assertNotIn("hostExtensions", self.export())

    def test_24_an_lv2_record_with_host_extensions_is_refused(self):
        rec, offer, cls = first_record(LV2, lambda r: r["plugin"]["format"] == "lv2")
        rec["hostExtensions"] = ["clap.log"]
        with self.assertRaises(q.Refusal) as cm:
            self.put(rec, offer=offer, cls=cls)
        self.assertEqual(cm.exception.name, "field-unmapped")
        self.assertIn("hostExtensions", str(cm.exception))

    def test_24_own_threads_and_other_threads_round_trip(self):
        def put(r):
            rt = r["measurements"]["grid"][0]["rtSafety"]
            rt["ownThreads"] = 2
            rt["otherThreads"] = {"allocations": 5, "locks": 0, "syscalls": 7}
        got = self.put_back(self.edited(put))
        rt = got["measurements"]["grid"][0]["rtSafety"]
        self.assertEqual((rt["ownThreads"], rt["otherThreads"]), (2, {"allocations": 5, "locks": 0, "syscalls": 7}))
        self.assertEqual(self.rows("SELECT rt_own_threads, rt_other_allocations, rt_other_locks, rt_other_syscalls FROM cell "
                                   "WHERE rt_own_threads IS NOT NULL"), [(2, 5, 0, 7)])

    def test_24_other_threads_with_the_inrun_names_is_refused_by_name(self):
        """The record format has no such fields (plugin-qualify spreads the probe point's names): not an alias."""
        def put(r):
            r["measurements"]["grid"][0]["rtSafety"]["otherThreads"] = {"allocationsInRun": 5, "locksInRun": 0, "syscallsInRun": 7}
        with self.assertRaises(q.Refusal) as cm:
            self.put(self.edited(put))
        self.assertEqual(cm.exception.name, "field-unmapped")
        self.assertIn("otherThreads.allocationsInRun", str(cm.exception))

    def test_24_records_of_today_hold_none(self):
        got = self.put_back(self.rec)
        for c in got["measurements"]["grid"]:
            self.assertNotIn("ownThreads", c.get("rtSafety", {}))
            self.assertNotIn("otherThreads", c.get("rtSafety", {}))
        self.assertEqual(self.rows("SELECT count(*) FROM cell WHERE rt_own_threads IS NOT NULL OR rt_other_locks IS NOT NULL"), [(0,)])

    def test_24_other_threads_with_one_count_only_is_refused_by_the_schema(self):
        def put(r):
            r["measurements"]["grid"][0]["rtSafety"]["otherThreads"] = {"locks": 1}
        self.refused("schema-refused", rec=self.edited(put))


class LatencyAndRules(Layer):
    """Latency and rules (spec section 3.5): latencyLineMs, rules and a cell's latencyMs, NULL when absent, and the
    adapter's hosts (QUALIFICATION_ADAPTER_HOSTS), not the judge's profiles."""

    def with_fields(self, r):
        r["latencyLineMs"] = 12.5
        r["rules"] = "plugin-qualify-rules/1.2"
        for i, c in enumerate(r["measurements"]["grid"]):
            c["latencyMs"] = [5.333333333333333, 10.666666666666666, 3][i % 3]

    def test_the_three_fields_are_stored_and_exported_as_written(self):
        rec = self.edited(self.with_fields)
        self.put(rec)
        self.assertEqual(self.rows("SELECT latency_line_ms, rules FROM record"), [(12.5, "plugin-qualify-rules/1.2")])
        self.assertEqual([v for (v,) in self.rows("SELECT latency_ms FROM cell ORDER BY ord")][:2], [5.333333333333333, 10.666666666666666])
        got = self.export()
        self.assertIsNone(first_difference(without_sentences(rec), got))
        # the shortest decimal that gives the same double, as JSON.stringify writes it
        self.assertEqual([repr(c["latencyMs"]) for c in got["measurements"]["grid"]][:2], ["5.333333333333333", "10.666666666666666"])
        self.assertEqual((got["latencyLineMs"], got["rules"]), (12.5, "plugin-qualify-rules/1.2"))

    def test_absent_they_are_null_and_read_back_absent(self):
        self.put()
        self.assertEqual(self.rows("SELECT latency_line_ms, rules FROM record"), [(None, None)])
        self.assertEqual(self.rows("SELECT count(*) FROM cell WHERE latency_ms IS NOT NULL"), [(0,)])
        got = self.export()
        self.assertNotIn("latencyLineMs", got)
        self.assertNotIn("rules", got)
        self.assertTrue(all("latencyMs" not in c for c in got["measurements"]["grid"]))

    def test_rules_is_a_name_of_the_rules_family(self):
        self.refused("schema-refused", rec=self.edited(lambda r: r.update(rules="v1")))
        self.refused("schema-refused", rec=self.edited(lambda r: r.update(rules="plugin-qualify-rules/x")))

    def test_the_adapter_host_is_a_word_of_the_adapter_hosts(self):
        rec, offer, cls = first_record(LV2, lambda r: "adapter" in r)
        rec["adapter"]["host"] = "mod-host"
        self.put(rec, offer=offer, cls=cls)
        self.assertEqual(self.rows("SELECT adapter_host FROM record"), [("mod-host",)])
        self.assertEqual(self.export()["adapter"]["host"], "mod-host")

    def test_an_adapter_code_of_an_adapter_host(self):
        rec, offer, cls = first_record(LV2, lambda r: "adapter" in r)
        rec["adapter"]["host"] = "jalv"
        rec["adapter"]["code"] = "jalv.no-jack-client"
        self.put(rec, offer=offer, cls=cls)
        self.assertEqual(self.rows("SELECT adapter_code FROM record"), [("jalv.no-jack-client",)])

    def test_a_judge_profile_is_no_adapter_host(self):
        profiles = q.Domains(contract_dir()).items[("qualification", "QUALIFICATION_HOST_PROFILES")]
        other = [p for p in profiles if p not in ("omx-clap-host", "mod-host", "jalv")]
        self.assertTrue(other, "the fixture has a profile that is no adapter host")
        rec, offer, cls = first_record(LV2, lambda r: "adapter" in r)
        rec["adapter"]["host"] = other[0]
        with self.assertRaises(q.Refusal) as cm:
            self.put(rec, offer=offer, cls=cls)
        self.assertEqual(cm.exception.name, "word-unknown")
        self.assertIn("adapter.host", str(cm.exception))

    def test_39_a_published_record_with_a_pin_digest_is_stored_in_its_elf_load_digest_and_the_key_follows(self):
        """spec 3.9: the writer takes a published record as it is, pinDigest beside file/1 (test_pool_round_trip.sh puts
        one), and holds the entry in its elf-load/1 digest, as records-db does; the key is the binary entry's"""
        rec, offer, cls = first_record(LV2, lambda r: any(
            "pinDigest" in e and e["path"] == r["binary"]["path"] for e in r["binary"]["files"]), published=True)
        self.put(rec, offer=offer, cls=cls)
        want = [(e["path"], e["pinDigest"]["scheme"], e["pinDigest"]["sha256"]) if "pinDigest" in e
                else (e["path"], q.FILE_SCHEME_WHOLE, e["sha256"]) for e in rec["binary"]["files"]]
        self.assertEqual(self.rows("SELECT path, scheme, sha256 FROM record_file ORDER BY ord"), want)
        key = next(e["pinDigest"]["sha256"] for e in rec["binary"]["files"] if e["path"] == rec["binary"]["path"])
        self.assertNotEqual(key, rec["binary"]["sha256"])
        self.assertEqual(self.rows("SELECT sha256 FROM plugin"), [(key,)])

    def test_a_file_scheme_is_one_of_pin_h_and_another_is_refused_by_name(self):
        """spec 3.8: the DDL holds a scheme's shape only (no word list), so the writer is what refuses a scheme pin.h
        does not name"""
        rec, offer, cls = first_record(LV2, lambda r: r.get("binary", {}).get("files"))
        rec["binary"]["files"][0]["scheme"] = q.FILE_SCHEME_ELF_LOAD
        self.put(rec, offer=offer, cls=cls)
        self.assertIn((q.FILE_SCHEME_ELF_LOAD,), self.rows("SELECT scheme FROM record_file"))
        rec["binary"]["files"][0]["scheme"] = "md5/1"
        with self.assertRaises(q.Refusal) as cm:
            self.put(rec, offer=offer, cls=cls)
        self.assertEqual(cm.exception.name, "file-scheme-unknown")
        self.assertIn("files[0].scheme", str(cm.exception))


class MemoryRunLimit(Layer):
    """memoryRun.cells[].memoryLimit (spec section 3.3, issue #133): a memory-only cell that ended at the memory bound
    carries the bound as a grid cell does, {bytes, mechanism}; it is stored in memory_run_cell.mem_limit_bytes and
    .mem_limit_mechanism (NULL when absent) and read back as written, and its mechanism is a word of
    QUALIFICATION_MEMORY_LIMIT_MECHANISMS."""

    def with_run(self, limit):
        def fn(r):
            cells = [{"rate": 48000, "quantum": 256, "outcome": "probe.ok"},
                     {"rate": 96000, "quantum": 256, "outcome": "probe.memory-limit"}]
            if limit is not None:
                cells[1]["memoryLimit"] = limit
            r["memoryRun"] = {"tool": {"runner": "plugin-qualify 0.23.6", "child": "clap-qualify"},
                              "measuredAt": "2026-12-05T06:00:00+00:00", "runId": "20261205T060000Z-0-0", "cells": cells}
        return fn

    def test_133_a_memory_run_cell_at_the_bound_is_stored_and_read_back(self):
        rec = self.edited(self.with_run({"bytes": 2 ** 31, "mechanism": "rlimit-data"}))
        self.put(rec)
        self.assertEqual(self.rows("SELECT ord, mem_limit_bytes, mem_limit_mechanism FROM memory_run_cell ORDER BY ord"),
                         [(0, None, None), (1, 2 ** 31, "rlimit-data")])
        got = self.export()
        self.assertIsNone(first_difference(without_sentences(rec), got))
        self.assertEqual(got["memoryRun"]["cells"][1]["memoryLimit"], {"bytes": 2 ** 31, "mechanism": "rlimit-data"})
        self.assertNotIn("memoryLimit", got["memoryRun"]["cells"][0])

    def test_133_a_mechanism_no_item_holds_is_refused_by_name(self):
        self.refused("word-unknown", "memoryRun.cells[1].memoryLimit.mechanism",
                     rec=self.edited(self.with_run({"bytes": 1, "mechanism": "no-such-mechanism"})))


class ReasonParamMechanism(Layer):
    """A reason's memoryLimitMechanism param (plugin-qualify's probe-judge.ts, on the cost reason of a cell that ended
    at the memory bound; plugin-hostd#423): its word is a word of QUALIFICATION_MEMORY_LIMIT_MECHANISMS, which the
    param word columns read beside the param words and the unmeasured reasons (spec section 3.4)."""

    def with_params(self, mechanism):
        def fn(r):
            r["cost"][0]["reasons"].append({"dimension": "memory", "rating": "unknown", "code": "probe.memory-limit",
                                            "params": {"rate": 48000, "quantum": 256, "memoryLimitBytes": 2 ** 31,
                                                       "memoryLimitMechanism": mechanism}})
        return fn

    def test_423_a_memory_limit_mechanism_is_a_param_word(self):
        rec = self.edited(self.with_params("rlimit-data"))
        self.put(rec)
        self.assertEqual(self.rows("SELECT word FROM reason_param WHERE name = 'memoryLimitMechanism'"), [("rlimit-data",)])
        self.assertIsNone(first_difference(without_sentences(rec), self.export()))

    def test_423_a_word_of_no_item_is_still_refused(self):
        self.refused("word-unknown", "'no-such-mechanism'", rec=self.edited(self.with_params("no-such-mechanism")))


class CrashRecord(Layer):
    """Spec section 3.12, test 28: a crash record verifies itself. A record whose probe crashed carries its crash block
    (the step it died in, its rates and quantum, the signal, the reproducer, the log) and its reason names the step and
    the signal; the store keeps it and gives it back. A record that cannot be verified is refused by name."""

    CRASH = {"step": "reactivate", "rate": 44100, "fromRate": 192000, "quantum": 512, "signal": "SIGSEGV",
             "detail": "deactivate, then activate(44100, 512, 512) after 192000 Hz",
             "reproducer": "plugin-hostd-probe run --rates 192000,44100 --quantum 512 --blocks 512 --wall-s 120 "
                           "--out repro.probe.json --log repro.stderr.log lib64/clap/lsp-plugins.clap in.lsp-plug.x",
             "log": {"file": "x.stderr.0123456789ab.log", "sha256": "ab" * 32}}

    def crashed(self, crash=CRASH, outcome="probe.crashed"):
        def fn(r):
            r["probe"]["outcome"] = outcome
            if crash is not None:
                r["crash"] = copy.deepcopy(crash)
            r["verdicts"][0].update(measured=True, rating="unsuitable", qualified=False, deciding="probe.crashed")
            r["verdicts"][0]["reasons"].append(
                {"dimension": "stability", "rating": "unsuitable", "code": "probe.crashed",
                 "params": {"step": "reactivate", "rate": 44100, "fromRate": 192000, "quantum": 512, "signal": "SIGSEGV"}})
        return fn

    def test_28_a_crash_record_is_stored_and_read_back_field_for_field(self):
        rec = self.edited(self.crashed())
        self.put(rec)
        self.assertEqual(self.rows("SELECT crash_step, crash_rate, crash_from_rate, crash_quantum, crash_signal, crash_log_file, "
                                   "crash_log_sha256 FROM record"),
                         [("reactivate", 44100, 192000, 512, "SIGSEGV", "x.stderr.0123456789ab.log", "ab" * 32)])
        got = self.export()
        want = without_sentences(rec)
        want["crash"].pop("detail")
        self.assertIsNone(first_difference(want, got))
        self.assertEqual(got["crash"]["reproducer"], self.CRASH["reproducer"])

    def test_28_a_crash_record_without_its_block_is_refused(self):
        self.refused("field-absent", "crash", rec=self.edited(self.crashed(crash=None)))

    def test_28_a_crash_record_without_its_reproducer_is_refused(self):
        crash = {k: v for k, v in self.CRASH.items() if k != "reproducer"}
        self.refused("field-absent", "crash.reproducer", rec=self.edited(self.crashed(crash=crash)))

    def test_28_a_crash_block_on_a_run_that_did_not_crash_is_refused(self):
        self.refused("crash-not-crashed", "crash", rec=self.edited(self.crashed(outcome="probe.ok")))

    def test_28_a_record_without_the_versions_that_measured_it_is_refused(self):
        for tool in ("runner", "child"):
            with self.subTest(tool=tool):
                self.refused("field-absent", f"tool.{tool}", rec=self.edited(lambda r: r["tool"].pop(tool)))

    def test_28_a_record_of_the_law_before_a_crash_judged_unknown_is_taken_as_it_is(self):
        # 823 published records (787 x86-64, 36 rpi5) crashed and were judged unknown, unmeasured; they claim no crash
        # verdict, and are taken until plugin-qualify's --rejudge writes their block
        def old(r):
            r["probe"]["outcome"] = "probe.crashed"
            r["verdicts"][0].update(measured=False, rating="unknown", qualified=False, deciding="probe.crashed")
        self.put(self.edited(old))
        self.assertEqual(self.rows("SELECT crash_step FROM record"), [(None,)])

    def test_28_a_step_or_signal_no_probe_item_holds_is_refused(self):
        self.refused("word-unknown", "crash.step", rec=self.edited(self.crashed(crash={**self.CRASH, "step": "no-such-step"})))

    def test_28_sabotage_a_writer_that_skips_the_crash_check_takes_a_record_with_no_reproducer(self):
        crash = {k: v for k, v in self.CRASH.items() if k != "reproducer"}
        saved = q.check_crash
        q.check_crash = lambda em, rec: None
        try:
            self.put(self.edited(self.crashed(crash=crash)))
        finally:
            q.check_crash = saved
        self.assertEqual(self.rows("SELECT crash_step, crash_reproducer FROM record"), [("reactivate", None)])


class FieldAudit(Layer):
    """The seven fields today's records carry that the first writer refused (spec section 3.5): plugin.name, the pool step's
    dspLoadOff/On and xrunsOff/On, and history[] with its unknownKeys and blockedBy; provenance stays refused."""

    def history(self):
        host = "omx-clap-host"
        return [
            {"hostClass": "x86_64/8/3000", "file": "history.tsv", "at": "2026-11-19T10:00:00.000Z",
             "key": {"uri": "clap:example", "digest": "ab" * 32}, "found": True, "windows": {"solo": 3, "grouped": 2},
             "summary": {"crashed": False, "raisesXruns": True}, "unknownKeys": {"zz": "1", "extra": "x y"},
             "verdicts": [
                 {"host": host, "measured": "isolated", "adjusted": "isolated", "move": "none", "reason": "history.not-liftable",
                  "blockedBy": ["refused", "hosting.rt-safety.violations-in-run"]},
                 {"host": host, "measured": None, "adjusted": None, "move": "none", "reason": "history.no-record"},
                 {"host": host, "measured": "in-process", "adjusted": "isolated", "move": "demote", "reason": "history.crashed",
                  "blockedBy": []}]},
            {"hostClass": "aarch64/4/2400", "file": "other.tsv", "at": "2026-11-19T11:00:00.000Z", "found": False,
             "unknownKeys": {}, "verdicts": [{"host": host, "measured": "isolated", "adjusted": "in-process", "move": "promote",
                                              "reason": "history.steady"}]}]

    def full(self, r):
        r["plugin"]["name"] = "Example Synth"
        step = r["run"]["steps"][0]
        step["pool"] = {"allocationsOn": 1, "dspLoadOff": 0.125, "dspLoadOn": 0.375, "xrunsOff": 0, "xrunsOn": 2}
        r["history"] = self.history()

    def test_a_record_with_all_of_them_is_stored_and_read_back(self):
        rec = self.edited(self.full)
        self.put(rec)
        got = self.export()
        self.assertIsNone(first_difference(without_sentences(rec), got))
        self.assertEqual(json.dumps(got["history"]), json.dumps(rec["history"]))   # plugin-qualify's key order
        self.assertEqual(got["plugin"]["name"], "Example Synth")
        self.assertEqual(self.rows("SELECT plugin_name FROM record"), [("Example Synth",)])
        self.assertEqual(self.rows("SELECT pool_dsp_load_off, pool_dsp_load_on, pool_xruns_off, pool_xruns_on FROM run_step "
                                   "WHERE pool_dsp_load_on IS NOT NULL"), [(0.125, 0.375, 0, 2)])

    def test_the_history_rows(self):
        self.put(self.edited(self.full))
        self.assertEqual(self.rows("SELECT ord, host_class, found, windows_solo, summary_raises_xruns, unknown_keys FROM record_history ORDER BY ord"),
                         [(0, "x86_64/8/3000", 1, 3, 1, 1), (1, "aarch64/4/2400", 0, None, None, 1)])
        self.assertEqual(self.rows("SELECT name, value FROM history_unknown_key ORDER BY name"), [("extra", "x y"), ("zz", "1")])
        self.assertEqual(self.rows("SELECT history_ord, ord, measured, adjusted, blocked_by FROM history_verdict ORDER BY history_ord, ord"),
                         [(0, 0, "isolated", "isolated", 1), (0, 1, None, None, None), (0, 2, "in-process", "isolated", 1),
                          (1, 0, "isolated", "in-process", None)])
        self.assertEqual(self.rows("SELECT verdict_ord, ord, code FROM history_blocked ORDER BY ord"),
                         [(0, 0, "refused"), (0, 1, "hosting.rt-safety.violations-in-run")])

    def test_absent_they_are_null_and_read_back_absent(self):
        self.put()
        self.assertEqual(self.rows("SELECT plugin_name FROM record"), [(None,)])
        self.assertEqual(self.rows("SELECT count(*) FROM record_history"), [(0,)])
        got = self.export()
        self.assertNotIn("name", got["plugin"])
        self.assertNotIn("history", got)

    def test_provenance_is_still_refused(self):
        rec = self.edited(lambda r: r.update(provenance={"set": "x"}))
        self.refused("field-unmapped", "provenance", rec=rec)

    def test_a_history_word_outside_its_item_is_refused(self):
        for path, fn in (("measured", lambda v: v.update(measured="running")), ("move", lambda v: v.update(move="sideways")),
                         ("reason", lambda v: v.update(reason="history.because")), ("host", lambda v: v.update(host="no-such-host"))):
            def f(r, fn=fn):
                self.full(r)
                fn(r["history"][0]["verdicts"][0])
            with self.subTest(path):
                with self.assertRaises(q.Refusal) as cm:
                    self.put(self.edited(f))
                self.assertEqual(cm.exception.name, "word-unknown")
                self.assertIn(f"history[0].verdicts[0].{path}", str(cm.exception))

    def test_a_blocked_code_is_a_pin_verdict_or_a_reason_code(self):
        def f(r):
            self.full(r)
            r["history"][0]["verdicts"][0]["blockedBy"] = ["not-a-code"]
        with self.assertRaises(q.Refusal) as cm:
            self.put(self.edited(f))
        self.assertEqual(cm.exception.name, "word-unknown")
        self.assertIn("not-a-code", str(cm.exception))

    def test_the_blockers_of_the_history_are_words_of_their_own_item(self):
        """blockers() of history-adjust.ts: refused, unknown, no-deciding-reason (QUALIFICATION_HISTORY_BLOCKERS)."""
        def f(r):
            self.full(r)
            r["history"][0]["verdicts"][0]["blockedBy"] = ["unknown", "no-deciding-reason", "refused", "hosting.stability.unsoaked"]
        rec = self.edited(f)
        self.put(rec)
        self.assertEqual(json.dumps(self.export()["history"]), json.dumps(rec["history"]))

    def test_a_pin_verdict_that_is_no_blocker_is_refused(self):
        def f(r):
            self.full(r)
            r["history"][0]["verdicts"][0]["blockedBy"] = ["isolated"]
        with self.assertRaises(q.Refusal) as cm:
            self.put(self.edited(f))
        self.assertEqual(cm.exception.name, "word-unknown")

    def test_an_empty_history_is_refused(self):
        self.refused("array-empty", "history", rec=self.edited(lambda r: r.update(history=[])))


class Put(Layer):
    def test_a_missing_layer_is_created_from_the_ddl_and_holds_the_record(self):
        self.put()
        self.assertEqual(self.rows("PRAGMA user_version"), [(q.schema_version(),)])
        self.assertEqual(self.rows("SELECT user_layer, record_schema, built_from FROM store_info"),
                         [(1, q.RECORD_SCHEMA, None)])
        self.assertEqual(self.rows("SELECT set_id, host_class, offer FROM record"), [(None, self.cls, self.offer)])
        self.assertEqual(self.rows("SELECT count(*) FROM record_set"), [(0,)])
        self.assertEqual(sorted(d for (d,) in self.rows("SELECT domain FROM store_domain")), sorted(q.DOMAINS))
        self.assertGreater(self.rows("SELECT count(*) FROM word_check")[0][0], 50)

    def test_a_layer_is_written_with_no_base_anywhere(self):
        """An absent base is a valid empty base layer (store spec, section 6): the writer never looks for one, and
        writes the user and the system layer whether or not a base exists."""
        for scope in ("user", "system"):
            root = os.path.join(self.tmp, scope)
            os.makedirs(root)
            self.assertEqual(os.listdir(root), [])
            self.put(scope=scope, root=root)
            found = [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs if f.endswith(".sqlite")]
            self.assertEqual(len(found), 1, found)
            with contextlib.closing(sqlite3.connect(found[0])) as db:
                self.assertEqual(db.execute("SELECT user_layer FROM store_info").fetchall(), [(1,)])
                self.assertEqual(db.execute("SELECT count(*) FROM record").fetchone(), (1,))
            self.assertFalse([f for f in found if "base" in os.path.basename(f)])

    def test_the_record_reads_back_equal(self):
        self.put()
        got = self.export()
        want = without_sentences(self.rec)
        self.assertIsNone(first_difference(want, got))

    def test_the_name_comes_from_the_probe_file_and_the_offer(self):
        self.put()
        stem = self.rec["probe"]["file"][: -len(f".{self.offer}.probe.json")]
        self.assertEqual(self.rows("SELECT name FROM record"), [(stem,)])

    def test_a_second_put_of_the_same_shadow_key_replaces_the_whole_record(self):
        self.put()
        cells = len(self.rec["measurements"]["grid"])
        again = self.edited(lambda r: r["measurements"].update(grid=r["measurements"]["grid"][:1]))
        self.assertGreater(cells, 1)
        self.put(again)
        self.assertEqual(self.rows("SELECT count(*) FROM record"), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM cell"), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM claim"), [(1,)])
        # the rows of a fresh layer with the second record alone are the rows of the replaced one
        fresh = os.path.join(self.tmp, "fresh")
        self.put(again, root=fresh)
        with contextlib.closing(sqlite3.connect(self.db)) as a, contextlib.closing(sqlite3.connect(os.path.join(fresh, "qualification.sqlite"))) as b:
            self.assertEqual(sorted(a.iterdump()), sorted(b.iterdump()))

    def test_another_offer_or_class_is_another_shadow_key(self):
        self.put()
        rec, other = self.other_offer()
        self.put(rec, offer=other)
        self.put(cls="x86-64")
        self.assertEqual(self.rows("SELECT count(*) FROM record"), [(3,)])
        self.assertEqual(self.rows("SELECT count(*) FROM plugin"), [(1,)])

    def test_the_system_scope_has_its_own_root(self):
        self.put(scope="system", root=os.path.join(self.tmp, "system"))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "system", "qualification.sqlite")))
        self.assertFalse(os.path.exists(self.db))

    def test_the_layer_places_are_the_spec_ones(self):
        self.assertEqual(q.layer_path("system"), "/var/lib/omx/qualification/qualification.sqlite")
        self.assertTrue(q.layer_path("user").endswith("/.local/share/omx/qualification/qualification.sqlite"))
        self.assertEqual(q.layer_path("user", "/x"), "/x/qualification.sqlite")

    def test_a_layer_of_another_version_is_refused(self):
        self.put()
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute(f"PRAGMA user_version = {q.schema_version() + 1}")
        with self.assertRaises(q.Refusal) as cm:
            self.put()
        self.assertEqual(cm.exception.name, "schema-other")


class HostingWords(Layer):
    """The hosting.* words are the items HOSTING_<group>_CODES of omx-clap's domain hosting (<contractdir>/hosting/
    hosting.json, omx-clap-core's contract.d/hosting), read as every other domain is; the contract package omx-clap,
    which held them as codes before, is no source of words."""

    def hosting(self, c=None):
        return load(os.path.join(c or contract_dir(), "hosting", "hosting.json"))

    def test_the_domain_is_recorded_with_its_version(self):
        self.put()
        self.assertEqual(self.rows("SELECT version FROM store_domain WHERE domain = 'hosting'"), [(self.hosting()["info"]["version"],)])
        self.assertEqual(self.rows("SELECT count(*) FROM store_domain WHERE domain = 'omx-clap'"), [(0,)])
        self.assertGreater(self.rows("SELECT count(*) FROM word_check WHERE domain = 'hosting'")[0][0], 3)

    def test_a_hosting_word_of_the_domain_is_a_word(self):
        clap = [o["const"] for o in self.hosting()["components"]["schemas"]["HOSTING_CLAP_CODES"]["oneOf"]]
        self.assertIn("hosting.clap.extensions-not-covered", clap)
        dom = q.Domains(contract_dir())
        self.assertEqual(dom.items[("hosting", "HOSTING_CLAP_CODES")], clap)

    def test_a_hosting_code_that_is_none_is_refused(self):
        rec = self.edited(lambda r: r["verdicts"][0]["reasons"].append(
            {"dimension": r["verdicts"][0]["reasons"][0]["dimension"], "rating": r["verdicts"][0]["reasons"][0]["rating"],
             "code": "hosting.clap.not-a-code", "params": {}}))
        with self.assertRaises(q.Refusal) as cm:
            self.put(rec)
        self.assertEqual(cm.exception.name, "word-unknown")
        self.assertIn("hosting.clap.not-a-code", str(cm.exception))

    def test_a_memory_reason_of_plugin_qualify_0_21_3_carries_its_unmeasured_reason(self):
        # plugin-qualify 0.21.3 (hosting-suitability.ts) writes the memory reason it could not measure as
        # hosting.memory.unmeasured with params {rate, quantum, unmeasuredReason: <a measurement unmeasured reason>}; the
        # name is a QUALIFICATION_REASON_PARAMS word and the value a QUALIFICATION_MEASUREMENT_UNMEASURED_REASONS word, both of
        # the installed qualification domain
        def unmeasured(v):
            return [x for x in v["reasons"] if x["code"] == "hosting.memory.unmeasured"]

        rec, offer, cls = first_record(LV2, lambda r: any(unmeasured(v) for v in r["verdicts"]))
        reason = next(x for v in rec["verdicts"] for x in unmeasured(v))
        reason["params"]["unmeasuredReason"] = "voices-unknown"
        self.put(rec, offer=offer, cls=cls)
        self.assertIn(("unmeasuredReason", None, "voices-unknown"),
                      self.rows("SELECT name, number, word FROM reason_param WHERE name = 'unmeasuredReason'"))
        reason["params"]["unmeasuredReason"] = "not-a-reason"
        with self.assertRaises(q.Refusal) as cm:
            self.put(rec, offer=offer, cls=cls)
        self.assertEqual(cm.exception.name, "word-unknown")
        self.assertIn("not-a-reason", str(cm.exception))

    def test_a_contract_directory_without_the_domain_is_refused_by_name(self):
        c = os.path.join(self.tmp, "contract")
        shutil.copytree(contract_dir(), c)
        shutil.rmtree(os.path.join(c, "hosting"))
        with self.assertRaises(q.Refusal) as cm:
            q.put(self.rec, scope="user", offer=self.offer, host_class=self.cls, depth="full", under_load=0, contract_dir=c, root=self.root)
        self.assertEqual(cm.exception.name, "contract.domain.absent")
        self.assertIn("hosting/hosting.json", str(cm.exception))
        self.assertFalse(os.path.exists(self.db))

    def test_the_package_omx_clap_is_no_source_of_words(self):
        """The codes laid out as the package omx-clap held them (<contractdir>/omx-clap/hosting.json, items of kind
        codes) do not stand in for the domain: without hosting/hosting.json the directory is refused."""
        c = os.path.join(self.tmp, "contract")
        shutil.copytree(contract_dir(), c)
        items = self.hosting(c)["components"]["schemas"]
        shutil.rmtree(os.path.join(c, "hosting"))
        os.makedirs(os.path.join(c, "omx-clap"))
        with open(os.path.join(c, "omx-clap", "hosting.json"), "w") as f:
            json.dump({n: {"kind": "codes", "codes": {o["title"]: {"code": o["const"]} for o in it["oneOf"]}}
                       for n, it in items.items()}, f)
        with open(os.path.join(c, "omx-clap", "MANIFEST.json"), "w") as f:
            json.dump({"package": "omx-clap", "version": "0.35.0", "files": {}}, f)
        with self.assertRaises(q.Refusal) as cm:
            q.put(self.rec, scope="user", offer=self.offer, host_class=self.cls, depth="full", under_load=0, contract_dir=c, root=self.root)
        self.assertEqual(cm.exception.name, "contract.domain.absent")
        self.assertFalse(os.path.exists(self.db))


class Refusals(Layer):
    """Every refusal by its exact name, naming the path, and nothing written."""

    def test_path_absolute(self):
        rec = self.edited(lambda r: r["binary"].update(path="/usr/lib/clap/" + r["binary"]["path"]))
        self.refused("path-absolute", "binary.path", "/usr/lib/clap/", rec=rec)

    def test_binary_not_in_files(self):
        rec = self.edited(lambda r: r["binary"].update(path="Other.clap"))
        self.refused("binary-not-in-files", "binary.path", "Other.clap", rec=rec)

    def test_key_not_the_binary(self):
        """Ruling 10: the key's SHA-256 is the binary entry's own."""
        rec = self.edited(lambda r: r["binary"].update(sha256="0" * 64))
        self.refused("key-not-the-binary", "binary.sha256", rec=rec)

    def test_key_not_the_binary_for_an_lv2_key_taken_from_the_first_entry(self):
        rec, offer, cls = first_record(LV2, lambda r: r["plugin"]["format"] == "lv2" and len(r["binary"]["files"]) > 2
                            and r["binary"]["files"][0]["path"] != r["binary"]["path"])
        first = rec["binary"]["files"][0]
        self.assertNotEqual(first["path"], rec["binary"]["path"])
        rec["binary"]["sha256"] = first["sha256"]
        with self.assertRaises(q.Refusal) as cm:
            q.put(rec, scope="user", offer=offer, host_class=cls, depth="full", under_load=0, contract_dir=contract_dir(), root=self.root)
        self.assertEqual(cm.exception.name, "key-not-the-binary")

    def lv2(self):
        return first_record(LV2, lambda r: r["plugin"]["format"] == "lv2" and len(r["binary"]["files"]) > 2
                            and r["binary"]["files"][0]["path"] != r["binary"]["path"])

    def put_lv2(self, rec, offer, cls):
        with self.assertRaises(q.Refusal) as cm:
            q.put(rec, scope="user", offer=offer, host_class=cls, depth="full", under_load=0, contract_dir=contract_dir(), root=self.root)
        self.assertFalse(os.path.exists(self.db))
        return cm.exception

    def test_files_unordered(self):
        rec, offer, cls = self.lv2()
        rec["binary"]["files"][0], rec["binary"]["files"][1] = rec["binary"]["files"][1], rec["binary"]["files"][0]
        e = self.put_lv2(rec, offer, cls)
        self.assertEqual(e.name, "files-unordered")
        self.assertIn("binary.files[1].path", str(e))

    def test_files_are_compared_as_bytes_and_not_by_locale(self):
        """`Z.so` sorts before `a.so`: the order is UTF-8 bytes."""
        rec = self.edited(lambda r: r["binary"].update(files=[
            {"path": "a.so", "sha256": r["binary"]["sha256"]}, {"path": "Z.so", "sha256": "1" * 64}]))
        self.refused("files-unordered", "Z.so", rec=rec)

    def test_files_duplicate(self):
        rec, offer, cls = self.lv2()
        rec["binary"]["files"].insert(1, dict(rec["binary"]["files"][0]))
        e = self.put_lv2(rec, offer, cls)
        self.assertEqual(e.name, "files-duplicate")
        self.assertIn(rec["binary"]["files"][0]["path"], str(e))

    def test_files_empty(self):
        rec = self.edited(lambda r: r["binary"].update(files=[]))
        self.refused("files-empty", "binary.files", rec=rec)

    def test_a_dot_dot_segment_is_refused_by_the_schema(self):
        def f(r):
            r["binary"]["path"] = "../" + r["binary"]["path"]
            r["binary"]["files"][0]["path"] = r["binary"]["path"]
        self.refused("schema-refused", rec=self.edited(f))

    def test_word_unknown(self):
        rec = self.edited(lambda r: r["verdicts"][0].update(rating="excellent"))
        self.refused("word-unknown", "verdicts[0].rating", "excellent", rec=rec)

    def test_a_word_of_the_call_is_checked_too(self):
        with self.assertRaises(q.Refusal) as cm:
            self.put(offer="gold")
        self.assertEqual(cm.exception.name, "word-unknown")
        self.assertIn("gold", str(cm.exception))
        with self.assertRaises(q.Refusal) as cm:
            self.put(cls="z80")
        self.assertEqual(cm.exception.name, "word-unknown")
        self.assertFalse(os.path.exists(self.db))

    def test_field_unmapped(self):
        rec = self.edited(lambda r: r["verdicts"][0].update(mood="calm"))
        self.refused("field-unmapped", "verdicts[0].mood", rec=rec)

    def test_a_probe_file_that_is_not_the_offers_is_refused(self):
        rec = self.edited(lambda r: r["probe"].update(file="x.json"))
        self.refused("file-name", "probe.file", rec=rec)

    def test_a_refusal_leaves_an_existing_layer_as_it_was(self):
        self.put()
        before = open(self.db, "rb").read()
        with self.assertRaises(q.Refusal):
            self.put(self.edited(lambda r: r["binary"].update(sha256="0" * 64)))
        self.assertEqual(open(self.db, "rb").read(), before)


class Delete(Layer):
    def key(self, **kw):
        k = dict(sha256=self.rec["binary"]["sha256"], format=self.rec["plugin"]["format"], uri=self.rec["plugin"]["id"],
                 offer=self.offer, host_class=self.cls)
        k.update(kw)
        return k

    def test_delete_removes_the_record_and_its_rows(self):
        self.put()
        q.delete(scope="user", root=self.root, **self.key())
        for t in ("record", "plugin", "cell", "claim", "verdict", "record_file", "record_extension"):
            self.assertEqual(self.rows(f"SELECT count(*) FROM {t}"), [(0,)], t)

    def test_delete_keeps_the_other_offer(self):
        self.put()
        rec, other = self.other_offer()
        self.put(rec, offer=other)
        q.delete(scope="user", root=self.root, **self.key())
        self.assertEqual(self.rows("SELECT offer FROM record"), [(other,)])
        self.assertEqual(self.rows("SELECT count(*) FROM plugin"), [(1,)])

    def test_a_key_the_layer_does_not_hold_is_not_an_error(self):
        self.put()
        q.delete(scope="user", root=self.root, **self.key(offer="custom" if self.offer == "default" else "default"))
        self.assertEqual(self.rows("SELECT count(*) FROM record"), [(1,)])

    def test_delete_in_a_missing_layer_is_not_an_error_and_creates_nothing(self):
        q.delete(scope="user", root=self.root, **self.key())
        self.assertFalse(os.path.exists(self.root))

    def test_a_sha256_that_is_not_one_is_refused(self):
        with self.assertRaises(q.Refusal) as cm:
            q.delete(scope="user", root=self.root, **self.key(sha256="abc"))
        self.assertEqual(cm.exception.name, "field-type")


class TwoWriters(Layer):
    """Two writers that both find no layer (section 6.1): the one that comes second writes into the layer the first one
    placed, and no record of either is lost. The other writer runs whole inside the first one's call, at the one moment
    that matters, so nothing here depends on chance."""

    @contextlib.contextmanager
    def beside(self, other):
        """`other`, the whole write of another writer, runs once the writer under test has found no layer, before it makes
        its own"""
        real, ran = tempfile.mkstemp, []

        def mkstemp(*args, **kw):
            if not ran:
                ran.append(True)
                other()
            return real(*args, **kw)

        with mock.patch.object(q.tempfile, "mkstemp", mkstemp):
            yield
        self.assertTrue(ran, "the other writer never ran: the case proves nothing")

    @staticmethod
    def no_hard_links():
        """a file system that has none, as FAT refuses them"""
        return mock.patch.object(q.os, "link", side_effect=PermissionError(errno.EPERM, "Operation not permitted"))

    def put_other(self):
        rec, offer = self.other_offer()
        self.put(rec, offer=offer)

    def no_figures(self, uri="urn:another-plugin"):
        q.put_no_figures(scope="user", format="clap", uri=uri, host="omx-clap-host", reason="probe.crashed",
                         files=[("lib/a.so", "a" * 64)], at="2026-01-01T00:00:00Z", contract_dir=contract_dir(), root=self.root)

    def holds(self, records, figureless):
        self.assertEqual(self.rows("SELECT (SELECT count(*) FROM record), (SELECT count(*) FROM no_figures)"),
                         [(records, figureless)], "a record a writer called written is lost")
        self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(os.listdir(self.root), [q.LAYER_FILE], "a file of a writer was left behind")

    def test_two_puts_keep_both_records(self):
        with self.beside(self.put_other):
            self.put()
        self.holds(2, 0)

    def test_a_put_and_a_check_with_no_figures_keep_both(self):
        for first, second in ((self.put, self.no_figures), (self.no_figures, self.put)):
            with self.subTest(second.__name__):
                with self.beside(first):
                    second()
                self.holds(1, 1)
                shutil.rmtree(self.root)

    def test_a_refused_put_leaves_the_layer_made_meanwhile(self):
        with self.beside(self.put_other):
            with self.assertRaises(q.Refusal) as cm:
                self.put(self.edited(Command.dot_dot))
        self.assertEqual(cm.exception.name, "schema-refused")
        self.holds(1, 0)

    def test_without_hard_links_the_layer_is_made_and_one_made_meanwhile_kept(self):
        with self.no_hard_links():
            self.put()
            self.holds(1, 0)
            shutil.rmtree(self.root)
            with self.beside(self.put_other):
                self.put()
        self.holds(2, 0)


@contextlib.contextmanager
def held(path, begin, seconds=None):
    """`path` held by another program: a connection of its own with the transaction `begin` open, for the whole block or
    for `seconds`. A test reads the file's bytes before and after the block, never within: closing the descriptor would
    drop the lock (POSIX)."""
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    timer = threading.Timer(seconds, other.rollback) if seconds else None
    try:
        other.execute(begin)
        if timer:
            timer.start()
        yield
    finally:
        if timer:
            timer.join()
        other.close()


def content(path):
    with open(path, "rb") as f:
        return f.read()


class LockedLayer(Layer):
    """A layer another program holds (section 6.1): a writer waits for it, BUSY_S and no longer, and then refuses by the
    name the reader and the C writer have for it, qualification-db.busy; the layer is as it was. A layer of an older
    version is copied and migrated first, and a lock met there has the same name."""

    LOCKS = ("BEGIN IMMEDIATE", "BEGIN EXCLUSIVE")

    def writes(self):
        """every write of the writer, by its name"""
        rec, offer = self.other_offer()
        return {"put": lambda: self.put(rec, offer=offer), "put_no_figures": lambda: TwoWriters.no_figures(self),
                "delete": lambda: q.delete(scope="user", root=self.root, contract_dir=contract_dir(), **Delete.key(self))}

    def test_a_layer_that_stays_locked_is_refused_by_that_name(self):
        self.put()
        for version in (q.schema_version(), 1):
            with contextlib.closing(sqlite3.connect(self.db)) as db:
                db.execute(f"PRAGMA user_version = {version}")
            before = content(self.db)
            for begin in self.LOCKS:
                for name, write in self.writes().items():
                    with self.subTest(version=version, lock=begin, write=name):
                        with mock.patch.object(q, "BUSY_S", 0.1, create=True), held(self.db, begin):
                            with self.assertRaises(q.Refusal) as cm:
                                write()
                        self.assertEqual(cm.exception.name, "qualification-db.busy", str(cm.exception))
                        self.assertIn(self.db, str(cm.exception))
                        self.assertEqual(content(self.db), before, "a refused write changed the layer")
                        self.assertLessEqual(set(os.listdir(self.root)), {q.LAYER_FILE, q.LAYER_FILE + ".user_version-1"})

    def test_a_write_waits_for_the_writer_that_holds_the_layer(self):
        self.put()
        for begin in self.LOCKS:
            for name, write in self.writes().items():
                with self.subTest(lock=begin, write=name):
                    with mock.patch.object(q, "BUSY_S", 30.0, create=True), held(self.db, begin, 0.3):
                        write()
        self.assertEqual(self.rows("SELECT count(*) FROM record"), [(1,)])      # the other offer's; the first is deleted
        self.assertEqual(self.rows("SELECT count(*) FROM no_figures"), [(1,)])

    def test_a_layer_that_lacks_its_tables_is_unreadable_by_name(self):
        self.put()
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name <> 'store_info'").fetchall():
                db.execute(f'DROP TABLE "{t}"')
            db.commit()
        for name, write in self.writes().items():
            with self.subTest(name):
                with self.assertRaises(q.Refusal) as cm:
                    write()
                self.assertEqual(cm.exception.name, "qualification-db.unreadable", str(cm.exception))
                self.assertIn(self.db, str(cm.exception))

    def test_a_directory_that_cannot_be_made_is_refused_by_name(self):
        with open(os.path.join(self.tmp, "file"), "w", encoding="utf-8"):
            pass
        self.root = os.path.join(self.tmp, "file", "qualification")
        for name, write in self.writes().items():
            if name == "delete":    # a layer that is not there holds no record of the key
                continue
            with self.subTest(name):
                with self.assertRaises(q.Refusal) as cm:
                    write()
                self.assertEqual(cm.exception.name, "file-unwritable", str(cm.exception))
                self.assertIn(self.root, str(cm.exception))


COMMAND = os.path.join(HERE, "plugin-qualification-db-write")


class Migration(unittest.TestCase):
    """A user layer at user_version 1 (the dated writer's, tools/testdata/store-v1) is migrated in place on open
    (spec section 3.6): every row kept, every record read back as it was put, the DDL that of a new layer, a backup
    beside it; a second open changes nothing; a word no item holds is refused by name and the layer left as it was; a
    word a step renames is renamed, and without the step's line it is refused."""

    FIXTURE = os.path.join(REPO, "tools", "testdata", "store-v1")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pdq-migration-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "qualification")
        os.makedirs(self.root)
        self.db = os.path.join(self.root, "qualification.sqlite")
        with open(os.path.join(self.FIXTURE, "store.sql"), encoding="utf-8") as f:
            self.v1 = f.read()
        self.records = load(os.path.join(self.FIXTURE, "records.json"))

    def layer(self, edit=None):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.executescript(self.v1)
            if edit:
                db.executescript(edit)
                db.commit()

    def dump(self, path=None):
        with contextlib.closing(sqlite3.connect(path or self.db)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0], list(db.iterdump())

    def dump_of(self, sql):
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.executescript(sql)
            return db.execute("PRAGMA user_version").fetchone()[0], list(db.iterdump())

    def counts(self, path=None):
        with contextlib.closing(sqlite3.connect(path or self.db)) as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
            return {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in names}

    def ddl(self, path):
        with contextlib.closing(sqlite3.connect(path)) as db:
            return sorted((t, n, sql.replace(f'"{n}"', n)) for t, n, sql in
                          db.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL"))

    def open_it(self):
        """the writer opens the layer: a delete of a key it does not hold, which changes no row"""
        q.delete(scope="user", root=self.root, sha256="0" * 64, format="lv2", uri="urn:none", offer="default",
                 host_class="rpi5", contract_dir=contract_dir())

    def test_a_layer_at_1_is_migrated_with_every_row_and_record(self):
        self.layer()
        before = self.counts()
        self.open_it()
        after = self.counts()
        self.assertEqual(after.pop("cell_voice_point"), 0)
        self.assertEqual(after.pop("no_figures"), 0)        # 3's tables, created empty
        self.assertEqual(after.pop("no_figures_file"), 0)
        # word_check is the installed domains' items of every word column (migrate's POST), not the old layer's plus a
        # count of the columns each step added: a contract that grows an item (omx-clap-contract 0.42.2) grows it too
        checker = q.Checker(q.Domains(contract_dir()))
        self.assertEqual(after.pop("word_check"), len(checker.rows()))
        before.pop("word_check")
        self.assertEqual(after, before)
        before = self.counts(self.db + ".user_version-1")
        self.assertEqual(self.dump()[0], q.schema_version())
        fresh = os.path.join(self.tmp, "fresh", "qualification.sqlite")
        rec = self.records[0]
        q.put(rec["record"], scope="user", offer=rec["offer"], host_class=rec["hostClass"], depth="full", under_load=0, contract_dir=contract_dir(),
              root=os.path.dirname(fresh))
        self.assertEqual(self.ddl(self.db), self.ddl(fresh), "the migrated layer's DDL is not that of a new layer")
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            ex = q.Exporter(db)
            for i, r in enumerate(self.records, 1):
                self.assertIsNone(first_difference(without_sentences(r["record"]), ex.export_record(i)), r["file"])
            # the installed domains' versions (migrate's POST), not a version pinned when the test was written
            self.assertEqual(sorted(tuple(r) for r in db.execute("SELECT domain, version FROM store_domain")),
                             sorted(checker.domains.version.items()))
            self.assertEqual(tuple(db.execute("SELECT count(*) FROM cell WHERE (rt_events IS NULL) <> (rt_allocations IS NULL)").fetchone()), (0,))
        self.assertEqual(self.dump(self.db + ".user_version-1"), self.dump_of(self.v1), "the backup is not the layer at 1")

    def test_a_layer_at_1_in_the_later_dated_shape_keeps_every_new_column(self):
        # the later dated builds wrote the columns of 2 at user_version 1 (the Pi's layer): nothing of them is lost
        r = copy.deepcopy(self.records[2])
        rec = r["record"]
        rec["cost"][0]["voices"] = {"held": 16, "basis": "probe"}
        rec["measurements"]["grid"][0]["cost"]["voiceCurve"] = [
            {"held": 1, "median": 11.5752, "percentile": {"p": 95, "value": 11.7705}},
            {"held": 16, "median": 11.8682, "percentile": {"p": 95, "value": 12.3027}}]
        q.put(rec, scope="user", offer=r["offer"], host_class=r["hostClass"], depth="full", under_load=0, contract_dir=contract_dir(), root=self.root)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA user_version = 1")
        before = self.counts()
        self.open_it()
        self.assertEqual(self.dump()[0], q.schema_version())
        self.assertEqual(self.counts(), before)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(first_difference(without_sentences(rec), q.Exporter(db).export_record(1)))

    def test_the_migrated_word_check_is_the_writers(self):
        self.layer()
        self.open_it()
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            got = sorted(db.execute("SELECT tbl, col, domain, item FROM word_check").fetchall())
        self.assertEqual(got, sorted(tuple(r) for r in q.Checker(q.Domains(contract_dir())).rows()))

    def test_a_record_of_plugin_qualify_0_21_3_is_then_accepted(self):
        self.layer()
        r = copy.deepcopy(self.records[2])
        reason = next(x for v in r["record"]["verdicts"] for x in v["reasons"] if x["code"] == "hosting.memory.unmeasured")
        reason["params"]["unmeasuredReason"] = "voices-unknown"
        q.put(r["record"], scope="user", offer=r["offer"], host_class=r["hostClass"], depth="full", under_load=0, contract_dir=contract_dir(), root=self.root)
        self.assertEqual(self.counts()["record"], len(self.records))
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT word FROM reason_param WHERE name = 'unmeasuredReason'").fetchall(), [("voices-unknown",)])

    def test_a_second_open_changes_nothing(self):
        self.layer()
        self.open_it()
        once = self.dump()
        self.open_it()
        self.assertEqual(self.dump(), once)

    def test_a_word_no_item_holds_is_refused_by_name_and_the_layer_kept(self):
        self.layer("UPDATE reason SET code = 'hosting.memory.renamed-away' WHERE code = 'hosting.memory.unmeasured';")
        before = self.dump()
        with self.assertRaises(q.Refusal) as cm:
            self.open_it()
        self.assertEqual(cm.exception.name, "migration-word-unknown")
        self.assertIn("reason.code holds the word 'hosting.memory.renamed-away'", str(cm.exception))
        self.assertEqual(self.dump(), before)

    def migrate(self):
        """the migration as the writer calls it once it has read the layer's version"""
        q.migrate(self.db, 1, q.schema_version(), q.Checker(q.Domains(contract_dir())))

    def files(self):
        return sorted(os.listdir(self.root))

    BACKUP = q.LAYER_FILE + ".user_version-1"

    def test_a_layer_another_process_migrates_meanwhile_keeps_its_backup(self):
        """Another process takes the layer to today's version after this one read the old one: before this one's copy, and
        between its copy and its own migration. The backup is the older layer, whole, and the layer is as that process
        left it."""
        self.layer()
        old = self.dump()
        self.open_it()                              # the other process, whole
        done = self.dump()
        self.migrate()
        self.assertEqual(self.dump(os.path.join(self.root, self.BACKUP)), old, "the backup is not the older layer")
        self.assertEqual(self.dump(), done)
        self.assertEqual(self.files(), [q.LAYER_FILE, self.BACKUP])
        for f in self.files():
            os.unlink(os.path.join(self.root, f))
        self.layer()
        real, ran = os.replace, []

        def replace(*args, **kw):
            real(*args, **kw)
            if not ran:
                ran.append(True)
                self.open_it()

        with mock.patch.object(q.os, "replace", replace):
            self.migrate()
        self.assertTrue(ran, "the other process never ran: the case proves nothing")
        self.assertEqual(self.dump(os.path.join(self.root, self.BACKUP)), old, "the backup is not the older layer")
        self.assertEqual(self.dump(), done)
        self.assertEqual(self.files(), [q.LAYER_FILE, self.BACKUP])

    def test_a_layer_of_another_user_is_refused_and_left_alone(self):
        """SQLite opens a file this user may not write for reading, without a word: the refusal says that this is the
        reason, and no copy of the layer is made for a migration that cannot follow."""
        self.layer()
        before = self.dump()
        with mock.patch.object(q.os, "access", lambda path, mode, **kw: not (path == self.db and mode & os.W_OK)):
            with self.assertRaises(q.Refusal) as cm:
                self.open_it()
        self.assertEqual(cm.exception.name, "schema-other", str(cm.exception))
        self.assertIn("not writable", str(cm.exception))
        self.assertEqual(self.files(), [q.LAYER_FILE])
        self.assertEqual(self.dump(), before)

    def test_a_backup_cut_short_is_no_backup(self):
        """A full disk in the middle of the copy: refused by name, the layer as it was, and no file that looks like its
        backup."""
        class Full(sqlite3.Connection):
            def backup(self, target, **kw):
                target.execute("CREATE TABLE half (a)")
                target.commit()
                raise sqlite3.OperationalError("database or disk is full")

        self.layer()
        before = self.dump()
        with mock.patch.object(q.sqlite3, "connect", lambda *a, _real=sqlite3.connect, **kw: _real(*a, factory=Full, **kw)):
            with self.assertRaises(q.Refusal) as cm:
                self.migrate()
        self.assertEqual(self.files(), [q.LAYER_FILE])
        self.assertEqual(cm.exception.name, "qualification-db.unreadable", str(cm.exception))
        self.assertIn("database or disk is full", str(cm.exception))
        self.assertEqual(self.dump(), before)

    def test_a_backup_another_process_holds_is_not_waited_for(self):
        """A backup is a whole file that takes its name at once: another process that has the one before it open is no
        obstacle."""
        self.layer()
        before = self.dump()
        backup = os.path.join(self.root, self.BACKUP)
        shutil.copy(self.db, backup)
        with held(backup, "BEGIN EXCLUSIVE", 3):
            start = time.monotonic()
            self.migrate()
            took = time.monotonic() - start
        self.assertLess(took, 3, "the migration waited for the backup's other user")
        self.assertEqual(self.dump()[0], q.schema_version())
        self.assertEqual(self.dump(backup), before)
        self.assertEqual(self.files(), [q.LAYER_FILE, self.BACKUP])

    def test_the_journal_of_a_backup_cut_short_does_not_undo_the_next_one(self):
        """A process killed in the middle of its copy (a version that copied under the backup's own name) left a part of it
        and its journal: SQLite plays that journal back into the file it finds beside it, so it goes with the part."""
        self.layer()
        before = self.dump()
        backup = os.path.join(self.root, self.BACKUP)
        part = os.path.join(self.tmp, "part")
        with contextlib.closing(sqlite3.connect(backup, isolation_level=None)) as db:
            db.execute("PRAGMA cache_size = 2")
            db.execute("BEGIN")
            db.execute("CREATE TABLE half (a)")
            db.executemany("INSERT INTO half VALUES (?)", [("x" * 1000,)] * 200)
            shutil.copy(backup, part)
            shutil.copy(backup + "-journal", part + "-journal")
            db.execute("ROLLBACK")
        for end in ("", "-journal"):
            shutil.copy(part + end, backup + end)
        self.assertGreater(os.path.getsize(backup), 0)
        self.migrate()
        self.assertEqual(self.dump(backup), before, "the backup is not the older layer")
        self.assertEqual(self.files(), [q.LAYER_FILE, self.BACKUP])

    def test_a_word_the_step_renames_is_renamed_and_without_the_line_refused(self):
        old = "hosting.memory.renamed-away"
        self.layer(f"UPDATE reason SET code = '{old}' WHERE code = 'hosting.memory.unmeasured';")
        steps = os.path.join(self.tmp, "migrations")
        os.makedirs(steps)
        with open(os.path.join(REPO, "schema", "migrations", "1-to-5.sql"), encoding="utf-8") as f:
            script = f.read()
        line = f"UPDATE v1_reason SET code = 'hosting.memory.unmeasured' WHERE code = '{old}';\n"
        mark = "-- the words renamed from 1 to 2, one UPDATE a word: none (see the header)\n"
        self.assertIn(mark, script)
        checker = q.Checker(q.Domains(contract_dir()))
        with open(os.path.join(steps, "1-to-5.sql"), "w", encoding="utf-8") as f:
            f.write(script.replace(mark, mark + line))
        for n in os.listdir(os.path.join(REPO, "schema", "migrations")):   # 1 reaches the store's version through 5
            if not n.startswith("1-to-"):
                shutil.copy(os.path.join(REPO, "schema", "migrations", n), steps)
        q.migrate(self.db, 1, q.schema_version(), checker, migrations=steps)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM reason WHERE code = ?", (old,)).fetchone(), (0,))
        os.unlink(self.db)
        self.layer(f"UPDATE reason SET code = '{old}' WHERE code = 'hosting.memory.unmeasured';")
        with open(os.path.join(steps, "1-to-5.sql"), "w", encoding="utf-8") as f:
            f.write(script)
        with self.assertRaises(q.Refusal) as cm:
            q.migrate(self.db, 1, q.schema_version(), checker, migrations=steps)
        self.assertEqual(cm.exception.name, "migration-word-unknown")
        self.assertIn(old, str(cm.exception))

    def test_a_layer_at_1_reaches_6_through_5_marked_full_and_not_under_load(self):
        self.layer()
        self.open_it()
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT DISTINCT depth, under_load FROM record").fetchall(), [("full", 0)])
        self.assertEqual([os.path.basename(p) for p in q.migration(1, 6)], ["1-to-5.sql", "5-to-6.sql"])
        self.assertEqual([os.path.basename(p) for p in q.migration(4, 6)], ["4-to-5.sql", "5-to-6.sql"])
        self.assertEqual([os.path.basename(p) for p in q.migration(5, 6)], ["5-to-6.sql"])

    def test_a_layer_at_6_reaches_7_with_no_crash_block(self):
        # a layer at 6: the fixture taken to 6 by the DDL without the crash block and the steps without 6-to-7
        with open(q.SCHEMA_SQL, encoding="utf-8") as f:
            ddl = f.read()
        v6 = "".join(line for line in ddl.splitlines(True) if not line.lstrip().startswith(("crash_", "-- the crash block")))
        v6 = v6.replace("The qualification store, user_version 7", "The qualification store, user_version 6", 1)
        self.assertNotIn("crash_", v6)
        schema6 = os.path.join(self.tmp, "qualification-6.sql")
        with open(schema6, "w", encoding="utf-8") as f:
            f.write(v6)
        steps = os.path.join(self.tmp, "migrations")
        shutil.copytree(os.path.join(REPO, "schema", "migrations"), steps)
        os.unlink(os.path.join(steps, "6-to-7.sql"))
        self.layer()
        checker = q.Checker(q.Domains(contract_dir()))
        q.migrate(self.db, 1, 6, checker, schema=schema6, migrations=steps)
        os.unlink(self.db + ".user_version-1")
        before = self.counts()
        with contextlib.closing(sqlite3.connect(self.db)) as db:   # the word columns the layer at 6 holds
            held6 = {(t, c) for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
                     for (c,) in db.execute(f'SELECT name FROM pragma_table_info("{t}")').fetchall()}
        self.open_it()
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (7,))
            self.assertEqual(db.execute("SELECT DISTINCT crash_step, crash_reproducer FROM record").fetchall(), [(None, None)])
        after = self.counts()
        # at 6 the layer holds the installed items of its own word columns only; 7 adds those of the crash block
        rows = checker.rows()
        self.assertEqual(before.pop("word_check"), len([r for r in rows if (r[0], r[1]) in held6]))
        self.assertEqual(after.pop("word_check"), len(rows))
        self.assertGreater(len(rows), len([r for r in rows if (r[0], r[1]) in held6]), "7 added no word column")
        self.assertEqual(after, before)
        self.assertTrue(os.path.isfile(self.db + ".user_version-6"))
        self.assertEqual([os.path.basename(p) for p in q.migration(1, 7)], ["1-to-5.sql", "5-to-6.sql", "6-to-7.sql"])
        self.assertEqual([os.path.basename(p) for p in q.migration(6, 7)], ["6-to-7.sql"])

    def test_without_the_step_of_5_to_6_no_layer_below_6_is_migrated(self):
        steps = os.path.join(self.tmp, "migrations")
        shutil.copytree(os.path.join(REPO, "schema", "migrations"), steps)
        os.unlink(os.path.join(steps, "5-to-6.sql"))
        for got in (1, 4, 5):
            self.assertIsNone(q.migration(got, 6, steps), got)

    def test_a_layer_of_a_version_no_step_reaches_is_refused(self):
        self.layer("PRAGMA user_version = 8;")
        with self.assertRaises(q.Refusal) as cm:
            self.open_it()
        self.assertEqual(cm.exception.name, "schema-other")


class Command(Layer):
    """Section 6.1's command: put reads one record on standard input; refusals are named on standard error, exit 1."""

    def run_cmd(self, *args, stdin=""):
        cmd = [sys.executable, "-B", COMMAND, *args]
        # a verb given no --contract-dir (delete) reads OMX_CONTRACT_PATH: the contract the test's puts were checked against
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, env={**os.environ, "OMX_CONTRACT_PATH": contract_dir()})

    def put_cmd(self, rec=None, *extra, offer=None, cls=None, scope="user"):
        return self.run_cmd("put", "--scope", scope, "--offer", offer or self.offer, "--host-class", cls or self.cls,
                            "--depth", "full", "--under-load", "0", "--root", self.root, "--contract-dir", contract_dir(), *extra,
                            stdin=json.dumps(rec if rec is not None else self.rec))

    def key_args(self, **kw):
        k = dict(sha256=self.rec["binary"]["sha256"], format=self.rec["plugin"]["format"], uri=self.rec["plugin"]["id"],
                 offer=self.offer, host_class=self.cls)
        k.update(kw)
        return ["--sha256", k["sha256"], "--format", k["format"], "--uri", k["uri"], "--offer", k["offer"],
                "--host-class", k["host_class"]]

    @staticmethod
    def dot_dot(r):
        r["binary"]["path"] = "../" + r["binary"]["path"]
        r["binary"]["files"][0]["path"] = r["binary"]["path"]

    def test_the_command_exists_and_is_executable(self):
        self.assertTrue(os.access(COMMAND, os.X_OK), COMMAND)

    def test_put_writes_the_record_and_prints_nothing(self):
        r = self.put_cmd()
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.rows("SELECT offer, host_class FROM record"), [(self.offer, self.cls)])

    def test_the_system_scope(self):
        r = self.put_cmd(scope="system")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(self.db))

    def test_delete_removes_the_record(self):
        self.assertEqual(self.put_cmd().returncode, 0)
        r = self.run_cmd("delete", "--scope", "user", "--root", self.root, *self.key_args())
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.rows("SELECT count(*) FROM record"), [(0,)])

    def test_delete_of_a_key_the_layer_lacks_exits_0(self):
        self.assertEqual(self.put_cmd().returncode, 0)
        r = self.run_cmd("delete", "--scope", "user", "--root", self.root, *self.key_args(host_class="x86-64"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows("SELECT count(*) FROM record"), [(1,)])

    def test_every_refusal_is_named_on_standard_error_with_exit_1_and_writes_nothing(self):
        lv2, loffer, lcls = first_record(LV2, lambda r: r["plugin"]["format"] == "lv2" and len(r["binary"]["files"]) > 2
                                         and r["binary"]["files"][0]["path"] != r["binary"]["path"])
        swapped = copy.deepcopy(lv2)
        swapped["binary"]["files"][0], swapped["binary"]["files"][1] = swapped["binary"]["files"][1], swapped["binary"]["files"][0]
        twice = copy.deepcopy(lv2)
        twice["binary"]["files"].insert(1, dict(twice["binary"]["files"][0]))
        cases = {
            "path-absolute": (self.edited(lambda r: r["binary"].update(path="/usr/lib/clap/" + r["binary"]["path"])), {}),
            "binary-not-in-files": (self.edited(lambda r: r["binary"].update(path="Other.clap")), {}),
            "key-not-the-binary": (self.edited(lambda r: r["binary"].update(sha256="0" * 64)), {}),
            "files-unordered": (swapped, {"offer": loffer, "cls": lcls}),
            "files-duplicate": (twice, {"offer": loffer, "cls": lcls}),
            "files-empty": (self.edited(lambda r: r["binary"].update(files=[])), {}),
            "word-unknown": (self.edited(lambda r: r["verdicts"][0].update(rating="excellent")), {}),
            "field-unmapped": (self.edited(lambda r: r["verdicts"][0].update(mood="calm")), {}),
            "schema-refused": (self.edited(self.dot_dot), {}),
        }
        for name, (rec, kw) in cases.items():
            with self.subTest(name):
                r = self.put_cmd(rec, **kw)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertTrue(r.stderr.startswith(f"plugin-qualification-db-write: refused: {name}: "), r.stderr)
                self.assertFalse(os.path.exists(self.db), "a refusal created the layer")

    def test_a_word_of_the_command_line_is_checked(self):
        r = self.put_cmd(offer="gold")
        self.assertEqual(r.returncode, 1)
        self.assertIn("refused: word-unknown:", r.stderr)

    def test_standard_input_that_is_no_json_is_refused(self):
        r = self.run_cmd("put", "--scope", "user", "--offer", self.offer, "--host-class", self.cls, "--depth", "full", "--under-load", "0",
                         "--root", self.root,
                         "--contract-dir", contract_dir(), stdin="{not json")
        self.assertEqual(r.returncode, 1)
        self.assertIn("refused: file-unreadable:", r.stderr)

    def test_an_absent_contract_directory_is_refused(self):
        r = self.run_cmd("put", "--scope", "user", "--offer", self.offer, "--host-class", self.cls, "--depth", "full", "--under-load", "0",
                         "--root", self.root,
                         "--contract-dir", os.path.join(self.tmp, "nope"), stdin=json.dumps(self.rec))
        self.assertEqual(r.returncode, 1)
        self.assertIn("refused: contract.dir.absent:", r.stderr)

    def test_the_marks_are_stored_and_a_put_without_them_is_a_usage_error(self):
        r = self.run_cmd("put", "--scope", "user", "--offer", self.offer, "--host-class", self.cls, "--depth", "quick",
                         "--under-load", "1", "--root", self.root, "--contract-dir", contract_dir(), stdin=json.dumps(self.rec))
        self.assertEqual(r.returncode, 0, r.stderr)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT depth, under_load FROM record").fetchall(), [("quick", 1)])
        for marks in (["--depth", "full"], ["--under-load", "0"]):
            r = self.run_cmd("put", "--scope", "user", "--offer", self.offer, "--host-class", self.cls, *marks, "--root",
                             self.root, "--contract-dir", contract_dir(), stdin=json.dumps(self.rec))
            self.assertEqual(r.returncode, 2, marks)
        r = self.run_cmd("put", "--scope", "user", "--offer", self.offer, "--host-class", self.cls, "--depth", "full",
                         "--under-load", "yes", "--root", self.root, "--contract-dir", contract_dir(), stdin=json.dumps(self.rec))
        self.assertEqual(r.returncode, 1)
        self.assertIn("refused: field-type:", r.stderr)

    def test_a_scope_that_is_none_is_a_usage_error(self):
        r = self.run_cmd("put", "--scope", "world", "--offer", "default", "--host-class", "x86-64")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.run_cmd().returncode, 2)

    def test_delete_with_a_missing_flag_is_a_usage_error(self):
        r = self.run_cmd("delete", "--scope", "user", "--sha256", "0" * 64)
        self.assertEqual(r.returncode, 2)


class Version(unittest.TestCase):
    def test_the_two_writers_wait_as_long_for_another(self):
        with open(os.path.join(REPO, "src", "pqdb_write.c"), encoding="utf-8") as f:
            ms = re.findall(r"^#define BUSY_MS (\d+)", f.read(), re.M)
        self.assertEqual([int(m) for m in ms], [q.BUSY_S * 1000])

    def test_the_writer_and_the_reader_name_one_version(self):
        with open(HEADER, encoding="utf-8") as f:
            self.assertIn(f"#define PQDB_SCHEMA_VERSION {q.schema_version()}\n", f.read())



class AdapterCodeParams(unittest.TestCase):
    """What a code kind takes is its x-param in the qualification domain (W4, owner ruling 2026-12-21), never a list of
    kinds in the writer: with no-jack-client given an x-param, no-jack-client-7 is a code; without, it is none."""

    def test_the_parameter_is_the_domains(self):
        src = contract_dir()
        tmp = tempfile.mkdtemp(prefix="pdq-param-")
        try:
            moved = os.path.join(tmp, "contract")
            shutil.copytree(src, moved)
            path = os.path.join(moved, "qualification", "qualification.json")
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
            kinds = doc["components"]["schemas"]["QUALIFICATION_ADAPTER_CODE_KINDS"]["oneOf"]
            self.assertTrue(any("x-param" in w for w in kinds), "positive control: the installed domain states x-param")
            for w in kinds:
                if w["const"] == "no-jack-client":
                    w["x-param"] = {"type": "integer"}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(doc, f)
            col = next(k for k in q.WORDS if k in q._ADAPTER_COLUMNS)
            good, moved_checker = q.Checker(q.Domains(src)), q.Checker(q.Domains(moved))
            self.assertTrue(good.ok(*col, "omx-clap-host.resp-3") and moved_checker.ok(*col, "omx-clap-host.resp-3"))
            self.assertFalse(good.ok(*col, "omx-clap-host.no-jack-client-7"), "no-jack-client takes no parameter as installed")
            self.assertTrue(moved_checker.ok(*col, "omx-clap-host.no-jack-client-7"), "the moved x-param is not read")
            self.assertTrue(good.ok(*col, "omx-clap-host.signal-SIGSEGV"))
            self.assertFalse(good.ok(*col, "omx-clap-host.signal-SIGNOPE"))
            self.assertFalse(good.ok(*col, "omx-clap-host.resp"), "a kind that takes a parameter is no code alone")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
