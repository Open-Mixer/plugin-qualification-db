#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""plugin-hostd's store fixtures as REAL stores: the writer the reader-against-daemon tests hand plugin-hostd's tests.

plugin-hostd's tests read the store through a double of its own <plugin-hostd/pqdb.h> (plugin-hostd#26), from JSON
fixtures its tests/qual_fixture.py writes. Here, in the reader's repository, the same tests, as plugin-hostd-tests
installs them, run over THIS reader (make check-hostd: plugin-hostd-store-tests --reader
build/libplugin-qualification-db.so.0 --writer test/hostd_fixture.py), with this module as their QUAL_FIXTURE_WRITER:
build(out, cells, ...) and build_pins(out, records, ...) take plugin-hostd's arguments and write a store from this
repository's schema/qualification.sql. Moved from plugin-hostd's tests/qual_fixture.py, which wrote these
before the interface moved (#10 here).

Usage: hostd_fixture.py <out.sqlite> [options] [cell ...]

  --user-version N   PRAGMA user_version (default: PQDB_SCHEMA_VERSION of <plugin-hostd/pqdb.h>, the version the reader
                     reads; 0 is a file that is no store)
  --bad-word         a record whose mc_arch is in no item of the machine domain, with the word check of it recorded
  --pin F,URI,FILE,SHA256,LAYOUT,RATING
                     a record that gives a pin (build_pins) instead of cells: format, the CLAP id or LV2 URI, its one
                     file and that file's digest, its layout (scheme:sha256) and the omx-clap-host verdict's rating
  --records-at-2     the store as the records package 0.1.4 shipped it, at user_version 2 (as_records_at_2)
  cell               sha256,uri,rate,quantum,median,p95,declared,measured,firstkb,perkb  ("-" is NULL)
"""

import json
import os
import re
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import installed_contract  # noqa: E402  the installed domains, never a sibling's checkout

# build_pins writes the code that decided a verdict (plugin-hostd's tests/qual_fixture.py, writes_deciding)
DECIDING = True
PLACEHOLDER = {"TEXT": "x", "INTEGER": 0, "REAL": 0.0}


def schema_path():
    """The DDL of the store: this repository's schema/qualification.sql."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schema", "qualification.sql")


def header_path():
    """<plugin-hostd/pqdb.h>, the interface the reader implements: PQDB_H (plugin-hostd-store-tests exports the
    installed one), else the installed one."""
    return os.environ.get("PQDB_H", "/usr/include/plugin-hostd/pqdb.h")


def schema_version():
    """The user_version the library's reader reads: its header's PQDB_SCHEMA_VERSION, never a number kept here (a fixture at 1
    is refused as schema-other by a reader at 2, plugin-qualification-db 519c68e6c)."""
    with open(header_path(), encoding="utf-8") as f:
        m = re.search(r"^#define PQDB_SCHEMA_VERSION (\d+)\b", f.read(), re.M)
    if not m:
        raise SystemExit("%s declares no PQDB_SCHEMA_VERSION" % header_path())
    return int(m.group(1))


def sha(letter):
    """The 64-hex sha256 a plugin binary of this letter (or hex digits) has: it repeated up to 64 characters."""
    return (letter * 64)[:64]


def fill(db, table, given):
    """Insert a row of table: the given columns, and a placeholder for every NOT NULL column without a default."""
    row = dict(given)
    for _cid, name, kind, notnull, default, _pk in db.execute(f"PRAGMA table_info({table})"):
        if name not in row and notnull and default is None:
            row[name] = PLACEHOLDER[kind]
    cols = ",".join(row)
    cur = db.execute(f"INSERT INTO {table} ({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    return cur.lastrowid


def num(text):
    """A cell figure: "-" is NULL; a number stands for itself, a string is read."""
    text = str(text)
    return None if text == "-" else float(text) if "." in text else int(text)


def build(out, cells, user_version=None, bad_word=False, schema=None):
    """Write the store fixture out from the DDL of schema (this repository's); cells are sequences of the ten cell fields (strings)."""
    schema = schema or schema_path()
    if user_version is None:
        user_version = schema_version()
    if os.path.exists(out):
        os.unlink(out)
    db = sqlite3.connect(out)
    with open(schema, encoding="utf-8") as f:
        db.executescript(f.read())
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("INSERT INTO store_info (one, user_layer, record_schema, built_from) VALUES (1, 0, ?, ?)",
               ("plugin-qualify.qualification-record/1", "0" * 40))
    if bad_word:
        # the version of the machine domain the store says it was written under: the installed document's, the one the
        # reader checks the word against (tools/installed_contract.py finds it, and names the package that ships it)
        machine = json.loads(installed_contract.domain_document(
            "machine", installed_contract.DOMAIN_PACKAGE["machine"]))["info"]["version"]
        db.execute("INSERT INTO store_domain (domain, version) VALUES ('machine', ?)", (machine,))
        db.execute("INSERT INTO word_check (tbl, col, domain, item) VALUES ('record', 'mc_arch', 'machine', 'MACHINE_ARCHES')")
    set_id = fill(db, "record_set", {"host_class": "x86-64", "name": "fixture", "tier": "reference"})
    plugins, records, ords = {}, {}, {}
    for letter, uri, rate, quantum, median, p95, declared, measured, first, per in cells:
        key = (letter, uri)
        if key not in plugins:
            plugins[key] = fill(db, "plugin", {"sha256": sha(letter), "format": "clap", "uri": uri})
            given = {"plugin_id": plugins[key], "set_id": set_id, "host_class": "x86-64", "offer": "default",
                     "name": uri + "@1", "probe_sha256": sha("0")}
            if bad_word:
                given["mc_arch"] = "not-an-arch"
            records[key] = fill(db, "record", given)
            ords[key] = 0
        rid = records[key]
        fill(db, "cell", {"record_id": rid, "ord": ords[key], "rate": int(rate), "quantum": int(quantum),
                          "outcome": "probe.ok", "cost_median": num(median), "cost_percentile_p": 95,
                          "cost_percentile_value": num(p95), "latency_declared_frames": num(declared),
                          "latency_measured_frames": num(measured), "mem_first_instance_kb": num(first),
                          "mem_per_instance_kb": num(per)})
        ords[key] += 1
        fill(db, "claim", {"record_id": rid, "plugin_id": plugins[key], "offer": "default", "host_class": "x86-64",
                           "rate": int(rate), "quantum": int(quantum)})
    db.commit()
    db.execute(f"PRAGMA user_version = {user_version}")
    db.commit()
    db.close()


def build_pins(out, records, user_version=None, no_figures=(), schema=None):
    """Write a store fixture of records that give pins (docs/pins-from-the-store.md): each record a
    dict of format, uri (the CLAP id or the LV2 URI), files [(path, sha256)] in byte order of the path (the first is the
    binary), layout (scheme, sha256), rating (the omx-clap-host verdict's), and optionally measured (1), reasons
    [(rating, code)], steps [(step, result)], history [(history class, [(host, measured, adjusted)])] of a plugin that crashed, unpinnable,
    host_class (x86-64). One cell, 48000/256, claimed. Several records of one plugin (the same binary, format and uri) are
    of host classes of their own. Written to a temporary file renamed over out, as the store's writer replaces a layer"""
    schema = schema or schema_path()
    if user_version is None:
        user_version = schema_version()
    tmp = out + ".new"
    if os.path.exists(tmp):
        os.unlink(tmp)
    db = sqlite3.connect(tmp)
    with open(schema, encoding="utf-8") as f:
        db.executescript(f.read())
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("INSERT INTO store_info (one, user_layer, record_schema, built_from) VALUES (1, 0, ?, ?)",
               ("plugin-qualify.qualification-record/1", "0" * 40))
    set_id = fill(db, "record_set", {"host_class": "x86-64", "name": "fixture", "tier": "reference"})
    plugins = {}
    for n, r in enumerate(records):
        files = r["files"]
        cls = r.get("host_class", "x86-64")
        key = (files[0][1], r["format"], r["uri"])
        if key not in plugins:
            plugins[key] = fill(db, "plugin", dict(zip(("sha256", "format", "uri"), key)))
        pid = plugins[key]
        rid = fill(db, "record", {"plugin_id": pid, "set_id": set_id, "host_class": cls, "offer": "default",
                                  "name": "%s@%d" % (r["uri"], n), "probe_sha256": sha("0"), "binary_path": files[0][0],
                                  "layout_scheme": r["layout"][0], "layout_sha256": r["layout"][1],
                                  "unpinnable": r.get("unpinnable")})
        for o, (path, digest) in enumerate(sorted(files)):
            fill(db, "record_file", {"record_id": rid, "ord": o, "path": path, "sha256": digest})
        fill(db, "verdict", {"record_id": rid, "ord": 0, "host": "omx-clap-host", "measured": r.get("measured", 1),
                             "rating": r["rating"], "qualified": 1 if r["rating"] == "suitable" else 0,
                             "hosting": "isolated", "arm": "run",
                             "deciding": next((c for rating, c in r.get("reasons", ()) if rating == r["rating"]), None)})
        for o, (rating, code) in enumerate(r.get("reasons", ())):
            fill(db, "reason", {"record_id": rid, "verdict_ord": 0, "ord": o, "dimension": "rtSafety", "rating": rating,
                                "code": code})
        for o, (step, result) in enumerate(r.get("steps", ())):
            fill(db, "run_step", {"record_id": rid, "ord": o, "step": step, "result": result})
        for h, (klass, verdicts) in enumerate(r.get("history", ())):
            fill(db, "record_history", {"record_id": rid, "ord": h, "host_class": klass, "file": "history", "at": "x", "found": 1,
                                        "summary_crashed": 1, "summary_raises_xruns": 0})
            for o, (host, measured, adjusted) in enumerate(verdicts):
                fill(db, "history_verdict", {"record_id": rid, "history_ord": h, "ord": o, "host": host, "measured": measured,
                                             "adjusted": adjusted, "move": "demote", "reason": "history.crashed"})
        fill(db, "cell", {"record_id": rid, "ord": 0, "rate": 48000, "quantum": 256, "outcome": "probe.ok"})
        fill(db, "claim", {"record_id": rid, "plugin_id": pid, "offer": "default", "host_class": cls, "rate": 48000,
                           "quantum": 256})
    # a quick check that ran and ended with no figures: (format, uri, host, reason, [(path, sha256)])
    for fmt, uri, host, reason, files in no_figures:
        nf = fill(db, "no_figures", {"format": fmt, "uri": uri, "host": host, "reason": reason, "at": "2026-11-28T00:00:00Z"})
        for o, (path, digest) in enumerate(sorted(files)):
            fill(db, "no_figures_file", {"nf_id": nf, "ord": o, "path": path, "sha256": digest})
    db.commit()
    db.execute(f"PRAGMA user_version = {user_version}")
    db.commit()
    db.close()
    os.replace(tmp, out)


# the domains of a records base the migration of 2 to 4 needs: it adds word_check rows of plugin-db and qualification,
# which reference their store_domain rows (records-db.py names hosting, machine and probe too; the test build's contract
# tree holds these two)
RECORDS_DOMAINS = (("plugin-db", "0.1.0"), ("qualification", "0.1.2"))


def as_records_at_2(path):
    """The store at `path` as the records package 0.1.4 shipped it (plugin-qualification-db#122): its domains named, and
    the DDL of user_version 2, without what 3 and 4 added (the no_figures tables and their word_check rows,
    record_file.scheme); every digest the whole file's (file/1), as 2 knew no other"""
    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys = OFF")
    db.executemany("INSERT OR IGNORE INTO store_domain VALUES (?, ?)", RECORDS_DOMAINS)
    db.execute("DROP TABLE IF EXISTS no_figures_file")
    db.execute("DROP TABLE IF EXISTS no_figures")
    db.execute("DELETE FROM word_check WHERE tbl = 'no_figures'")
    db.execute("ALTER TABLE record_file DROP COLUMN scheme")
    db.commit()
    db.execute("PRAGMA user_version = 2")
    db.commit()
    db.close()


def main(argv):
    """Build the fixture the arguments name."""
    out, rest = argv[1], argv[2:]
    version, bad_word, cells, pins, at_2 = None, False, [], [], False
    while rest:
        arg = rest.pop(0)
        if arg == "--user-version":
            version = int(rest.pop(0))
        elif arg == "--bad-word":
            bad_word = True
        elif arg == "--pin":
            fmt, uri, path, digest, layout, rating = rest.pop(0).split(",")
            scheme, _, lsha = layout.partition(":")
            pins.append({"format": fmt, "uri": uri, "files": [(path, digest)], "layout": (scheme, lsha), "rating": rating})
        elif arg == "--records-at-2":
            at_2 = True
        else:
            cells.append(arg.split(","))
    if pins:
        build_pins(out, pins, version)
    else:
        build(out, cells, version, bad_word)
    if at_2:
        as_records_at_2(out)


if __name__ == "__main__":
    main(sys.argv)
