#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The pre and post conditions of the C writer, through its command (pqdb_put, pqdb_put_no_figures, pqdb_delete,
pqdb_put_base; this repository's qualification store spec, sections 6.1 and 3.11).

    test_writer.py <plugin-qualification-db> <contract-dir>

Each case states one condition: a refused word is refused by name and writes nothing (no file, no directory, an
existing layer unchanged); a record put twice is one record; a delete of a key the layer does not hold, or of a layer
that is not there, changes nothing; a record with no figures needs its reason; the records of a set go into a base in
their order and a refusal names the record's file; every record carries the marks of its run (depth, under_load), and
a call without them, or with a depth no item holds or an under_load that is not 0 or 1, is refused. The record is the
first of a real set of records/.
"""
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SET = ("x86-64", "fedora44-192000-128")
CMD = CDIR = None
NAME = "plugin-qualification-db: refused: "
with open(os.path.join(REPO, "schema", "qualification.sql"), encoding="utf-8") as _f:
    VERSION = int(re.search(r"^-- The qualification store, user_version (\d+)", _f.read(), re.M).group(1))


def records():
    d = os.path.join(REPO, "records", *SET)
    return d, sorted((f for f in os.listdir(d) if f.endswith(".qualification.json")), key=os.fsencode)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def rows(db, sql, *args):
    with contextlib.closing(sqlite3.connect(db)) as c:
        return c.execute(sql, args).fetchall()


def dump(db):
    with contextlib.closing(sqlite3.connect(db)) as c:
        return list(c.iterdump())


class Writer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pqdb-writer-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "layer")
        self.layer = os.path.join(self.root, "qualification.sqlite")
        d, files = records()
        self.file = files[0]
        with open(os.path.join(d, self.file), "rb") as f:
            self.data = f.read()
        self.rec = json.loads(self.data)
        self.offer = self.file[: -len(".qualification.json")].rpartition(".")[2]

    def cmd(self, *args, stdin=b""):
        return subprocess.run([CMD, *args, "--contract-dir", CDIR], input=stdin, capture_output=True)

    def put(self, data=None, offer=None, host_class=SET[0], depth="full", under_load="0"):
        marks = ([] if depth is None else ["--depth", depth]) + ([] if under_load is None else ["--under-load", under_load])
        return self.cmd("put", "--scope", "user", "--offer", offer or self.offer, "--host-class", host_class, *marks,
                        "--root", self.root, stdin=self.data if data is None else data)

    def refused(self, r, name):
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(f"{NAME}{name}:", r.stderr.decode())

    def key(self):
        # the key as the store holds it: the binary entry's elf-load/1 digest when the entry holds pinDigest (section 3.9)
        sha = self.rec["binary"]["sha256"]
        for e in self.rec["binary"]["files"]:
            if e["path"] == self.rec["binary"]["path"] and isinstance(e.get("pinDigest"), dict):
                sha = e["pinDigest"]["sha256"]
        return ["--sha256", sha, "--format", self.rec["plugin"]["format"],
                "--uri", self.rec["plugin"]["id"], "--offer", self.offer, "--host-class", SET[0]]

    # ---- put ----
    def test_put_writes_the_record_and_its_claims(self):
        r = self.put()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"")
        self.assertEqual(rows(self.layer, "SELECT count(*) FROM record"), [(1,)])
        self.assertEqual(rows(self.layer, "SELECT count(*) FROM claim"), [(len(self.rec["measurements"]["grid"]),)])
        self.assertEqual(rows(self.layer, "SELECT user_layer FROM store_info"), [(1,)])
        self.assertEqual(rows(self.layer, "PRAGMA user_version"), [(VERSION,)])
        self.assertEqual(rows(self.layer, "SELECT depth, under_load FROM record"), [("full", 0)])

    # ---- the marks of a run (section 3.11) ----
    def test_a_quick_record_under_load_carries_its_marks(self):
        r = self.put(depth="quick", under_load="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(rows(self.layer, "SELECT depth, under_load FROM record"), [("quick", 1)])
        self.assertIn(("record", "depth", "qualification", "QUALIFICATION_DEPTHS"),
                      rows(self.layer, "SELECT tbl, col, domain, item FROM word_check"))

    def test_a_full_record_replaces_the_quick_one_and_its_marks(self):
        self.assertEqual(self.put(depth="quick", under_load="1").returncode, 0)
        self.assertEqual(self.put(depth="full", under_load="0").returncode, 0)
        self.assertEqual(rows(self.layer, "SELECT depth, under_load FROM record"), [("full", 0)])

    def test_a_depth_no_item_holds_is_refused_and_writes_nothing(self):
        r = self.put(depth="deep")
        self.refused(r, "word-unknown")
        self.assertIn("depth", r.stderr.decode())
        self.assertFalse(os.path.exists(self.root), "a refusal made the layer's directory")

    def test_an_under_load_that_is_not_0_or_1_is_refused_and_writes_nothing(self):
        for v in ("2", "-1", "yes", ""):
            r = self.put(under_load=v)
            self.refused(r, "field-type")
            self.assertIn("under_load", r.stderr.decode())
        self.assertFalse(os.path.exists(self.root), "a refusal made the layer's directory")

    def test_a_put_without_the_marks_is_a_usage_error(self):
        for marks in ({"depth": None}, {"under_load": None}):
            r = self.put(**marks)
            self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_put_twice_is_one_record(self):
        self.assertEqual(self.put().returncode, 0)
        self.assertEqual(self.put().returncode, 0)
        self.assertEqual(rows(self.layer, "SELECT count(*) FROM record"), [(1,)])
        self.assertEqual(rows(self.layer, "SELECT count(*) FROM plugin"), [(1,)])
        self.assertEqual(rows(self.layer, "SELECT count(*) FROM claim"), [(len(self.rec["measurements"]["grid"]),)])

    def test_a_refused_word_writes_no_file_and_no_directory(self):
        rec = json.loads(self.data)
        rec["verdicts"][0]["rating"] = "excellent"
        r = self.put(json.dumps(rec).encode())
        self.refused(r, "word-unknown")
        self.assertIn("verdicts[0].rating", r.stderr.decode())
        self.assertFalse(os.path.exists(self.root), "a refusal made the layer's directory")

    def test_a_refused_word_leaves_a_layer_as_it_was(self):
        self.assertEqual(self.put().returncode, 0)
        before = dump(self.layer)
        rec = json.loads(self.data)
        rec["verdicts"][0]["rating"] = "excellent"
        self.refused(self.put(json.dumps(rec).encode()), "word-unknown")
        self.assertEqual(dump(self.layer), before)

    def test_an_offer_and_a_host_class_outside_their_domains_are_refused(self):
        self.refused(self.put(offer="bespoke"), "word-unknown")
        self.refused(self.put(host_class="mainframe"), "word-unknown")
        self.assertFalse(os.path.exists(self.root))

    def test_a_field_no_column_holds_is_refused(self):
        rec = json.loads(self.data)
        rec["verdicts"][0]["mood"] = "fine"
        r = self.put(json.dumps(rec).encode())
        self.refused(r, "field-unmapped")
        self.assertIn("verdicts[0].mood", r.stderr.decode())

    def test_a_document_that_is_no_json_is_refused(self):
        self.refused(self.put(b"{\"schema\": "), "file-unreadable")
        self.refused(self.put(self.data + b" {}"), "file-unreadable")
        self.assertFalse(os.path.exists(self.root))

    def test_a_record_with_figures_takes_the_place_of_the_plugins_no_figures(self):
        self.assertEqual(self.no_figures("probe.crashed").returncode, 0)
        self.assertEqual(rows(self.layer, "SELECT count(*) FROM no_figures"), [(1,)])
        self.assertEqual(self.put().returncode, 0)
        self.assertEqual(rows(self.layer, "SELECT count(*) FROM no_figures"), [(0,)])

    # ---- no-figures ----
    def no_figures(self, reason, *files):
        files = files or (f"lib/a.so={'a' * 64}",)
        args = ["no-figures", "--scope", "user", "--format", self.rec["plugin"]["format"], "--uri", self.rec["plugin"]["id"],
                "--host", "omx-clap-host", "--at", "2026-01-01T00:00:00Z", "--root", self.root]
        if reason is not None:
            args += ["--reason", reason]
        for f in files:
            args += ["--file", f]
        return self.cmd(*args)

    def test_no_figures_needs_a_reason_of_its_domain(self):
        self.refused(self.no_figures(None), "no-figures-reason")
        self.refused(self.no_figures("probe.bored"), "no-figures-reason")
        self.assertFalse(os.path.exists(self.layer))

    def test_no_figures_twice_is_one_and_takes_its_files(self):
        self.assertEqual(self.no_figures("probe.crashed").returncode, 0)
        self.assertEqual(self.no_figures("probe.timeout", f"lib/a.so={'b' * 64}", f"lib/b.so={'c' * 64}").returncode, 0)
        self.assertEqual(rows(self.layer, "SELECT reason FROM no_figures"), [("probe.timeout",)])
        self.assertEqual(rows(self.layer, "SELECT ord, path, sha256, scheme FROM no_figures_file ORDER BY ord"),
                         [(0, "lib/a.so", "b" * 64, "file/1"), (1, "lib/b.so", "c" * 64, "file/1")])

    def test_no_figures_files_in_byte_order(self):
        self.refused(self.no_figures("probe.crashed", f"lib/b.so={'b' * 64}", f"lib/a.so={'a' * 64}"), "files-unordered")
        self.refused(self.no_figures("probe.crashed", "lib/a.so"), "field-type")
        self.assertFalse(os.path.exists(self.layer))

    # ---- delete ----
    def test_delete_of_a_missing_key_changes_nothing(self):
        self.assertEqual(self.put().returncode, 0)
        before = dump(self.layer)
        r = self.cmd("delete", "--scope", "user", "--sha256", "0" * 64, "--format", "lv2", "--uri", "urn:absent",
                     "--offer", "default", "--host-class", SET[0], "--root", self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(dump(self.layer), before)

    def test_delete_of_an_absent_layer_creates_nothing(self):
        r = self.cmd("delete", "--scope", "user", *self.key(), "--root", self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_delete_removes_the_record_and_its_plugin(self):
        self.assertEqual(self.put().returncode, 0)
        r = self.cmd("delete", "--scope", "user", *self.key(), "--root", self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(rows(self.layer, "SELECT (SELECT count(*) FROM record), (SELECT count(*) FROM plugin), "
                                          "(SELECT count(*) FROM claim)"), [(0, 0, 0)])

    def test_delete_refuses_a_digest_that_is_no_sha256(self):
        key = self.key()
        key[1] = "ABC"
        self.refused(self.cmd("delete", "--scope", "user", *key, "--root", self.root), "field-type")

    # ---- the base ----
    def base(self):
        """a base being built, as tools/records-db.py makes it: the DDL, store_info, one set"""
        path = os.path.join(self.tmp, "base.sqlite")
        with open(os.path.join(REPO, "schema", "qualification.sql"), encoding="utf-8") as f:
            ddl = f.read()
        with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.executescript(ddl)
            db.execute("INSERT INTO store_info (one, user_layer, record_schema, built_from) VALUES (1, 0, ?, NULL)",
                       ("plugin-qualify.qualification-record/1",))
            db.execute("INSERT INTO record_set (host_class, name, schema, tier, host_profile, measured, date, package_name, "
                       "package_version) VALUES (?, ?, 's', 'reference', 'omx-clap-host', '2026-01-01', '2026-01-01', 'p', '1')",
                       SET)
        return path

    def put_base(self, base, names, docs, set_=None, marks=("--depth", "full", "--under-load", "0")):
        return self.cmd("put", "--base", base, "--set", set_ or "/".join(SET), *marks, *names, stdin=b"\n".join(docs))

    def test_the_records_of_a_set_go_into_the_base_in_their_order(self):
        base = self.base()
        d, files = records()
        names = files[:3]
        docs = [read(os.path.join(d, f)) for f in names]
        r = self.put_base(base, names, docs)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = rows(base, "SELECT name || '.' || offer || '.qualification.json', set_id, host_class FROM record ORDER BY record_id")
        self.assertEqual([g[0] for g in got], names)
        self.assertEqual({(g[1], g[2]) for g in got}, {(1, SET[0])})
        self.assertEqual(rows(base, "SELECT count(*) FROM claim"), [(0,)])
        self.assertEqual(rows(base, "SELECT DISTINCT depth, under_load FROM record"), [("full", 0)])

    def test_the_records_of_a_set_carry_the_marks_given(self):
        base = self.base()
        d, files = records()
        r = self.put_base(base, files[:2], [read(os.path.join(d, f)) for f in files[:2]],
                          marks=("--depth", "quick", "--under-load", "1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(rows(base, "SELECT depth, under_load FROM record"), [("quick", 1), ("quick", 1)])

    def test_a_set_without_the_marks_or_with_wrong_ones_writes_nothing(self):
        base = self.base()
        before = dump(base)
        self.assertEqual(self.put_base(base, [self.file], [self.data], marks=("--depth", "full")).returncode, 2)
        self.refused(self.put_base(base, [self.file], [self.data], marks=("--depth", "deep", "--under-load", "0")), "word-unknown")
        self.refused(self.put_base(base, [self.file], [self.data], marks=("--depth", "full", "--under-load", "2")), "field-type")
        self.assertEqual(dump(base), before)

    def test_a_refused_record_of_a_set_is_named_and_the_set_writes_nothing(self):
        base = self.base()
        d, files = records()
        names = files[:3]
        docs = [read(os.path.join(d, f)) for f in names]
        bad = json.loads(docs[2])
        bad["verdicts"][0]["rating"] = "excellent"
        docs[2] = json.dumps(bad).encode()
        before = dump(base)
        r = self.put_base(base, names, docs)
        self.refused(r, "word-unknown")
        self.assertIn(f"{SET[0]}/{SET[1]}/{names[2]}: verdicts[0].rating", r.stderr.decode())
        self.assertEqual(dump(base), before)

    def test_a_set_the_base_does_not_hold_is_refused(self):
        base = self.base()
        self.refused(self.put_base(base, [self.file], [self.data], "x86-64/no-such-set"), "set-absent")

    def test_a_user_layer_is_no_base(self):
        self.assertEqual(self.put().returncode, 0)
        self.refused(self.put_base(self.layer, [self.file], [self.data]), "not-a-base")


def main():
    global CMD, CDIR
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    CMD, CDIR = os.path.abspath(sys.argv[1]), sys.argv[2]
    prog = unittest.main(argv=[sys.argv[0], "-v"], exit=False)
    return 0 if prog.result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
