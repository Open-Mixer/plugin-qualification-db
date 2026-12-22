#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""A device's plugins against this tree's records of its host class, per cell.

    tools/rpi5/coverage-gap.py <inventory.json> <records dir> [--class rpi5] [--cells 48000/128,48000/256,96000/256]
                               [--list]

<inventory.json> is what tools/rpi5/device-inventory.py wrote on the device: every LV2 bundle (its files' SHA-256,
relative to the bundle, and the plugins its manifest names) and every CLAP file (its SHA-256). Per cell each plugin is

  matched  a record of the cell names it and every file the record lists is on the device with the recorded SHA-256;
  stale    a record of the cell names it, and a file it lists is absent or has other bytes (it is measured again);
  missing  no record of the cell names it.

An LV2 plugin is named by its URI. A CLAP file is named by its file name, and matched when a record of the cell names
that file with its bytes (a CLAP file may hold several plugins; each record of it counts once, under the file). A record
of a plugin the device does not hold covers nothing and is not counted. One line per cell gives the counts; --list adds
one line per stale or missing plugin. Exit 0 when every plugin of every cell is matched, 1 when one is not.

The plain SHA-256 of every file is compared. plugin-qualify-sync also takes a record whose ELF binary's loaded segments
hash alike (elf-load/1), so a plugin counted stale here may still be taken by it; `plugin-qualify-sync --queue` on the
device is its own answer.
"""
import argparse
import json
import os
import sys

RECORD = ".qualification.json"


def records(root, cls):
    """{(rate, quantum): {(format, name): [{path: sha256}, ...]}} of every record under <root>/<cls>/.
    PRE: root and cls are strings; a missing <root>/<cls> is no record.
    POST: every record file read once; an LV2 record keyed by its URI, a CLAP record by its binary's file name; one
    entry per cell of its measurements.grid."""
    assert isinstance(root, str) and isinstance(cls, str), "root and cls are strings"
    out = {}
    base = os.path.join(root, cls)
    for d, _, files in os.walk(base):
        for f in files:
            if not f.endswith(RECORD):
                continue
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                r = json.load(fh)
            p = r.get("plugin") or {}
            b = r.get("binary") or {}
            if p.get("format") == "clap":
                key = ("clap", os.path.basename(b.get("path") or ""))
            else:
                key = (p.get("format"), p.get("id"))
            files_ = {x["path"]: x["sha256"] for x in b.get("files") or [] if "path" in x and "sha256" in x}
            for g in (r.get("measurements") or {}).get("grid") or []:
                if isinstance(g, dict):
                    out.setdefault((g.get("rate"), g.get("quantum")), {}).setdefault(key, []).append(files_)
    assert all(len(c) == 2 and isinstance(v, dict) for c, v in out.items()), "one entry per (rate, quantum) cell"
    return out


def device_plugins(inv):
    """The plugins the device holds.
    PRE: inv is an inventory document of device-inventory.py.
    POST: [((format, name), {path: sha256})]: one per LV2 URI with its bundle's files, one per CLAP file with itself."""
    assert isinstance(inv, dict), "inv is an inventory document"
    out = []
    for bundle in sorted(inv.get("lv2") or {}):
        e = inv["lv2"][bundle]
        for uri in e.get("plugins") or []:
            out.append((("lv2", uri), e.get("files") or {}))
    for name in sorted(inv.get("clap") or {}):
        out.append((("clap", name), {name: inv["clap"][name]}))
    assert all(len(k) == 2 and isinstance(f, dict) for k, f in out), "((format, name), {path: sha256}) per plugin"
    return out


def compare(inv, recs, cell):
    """The device's plugins at one cell.
    PRE: inv an inventory document, recs what records() returns, cell a (rate, quantum).
    POST: {"matched", "stale", "missing"}: each device plugin named "<format> <name>" in exactly one list."""
    assert isinstance(inv, dict) and isinstance(recs, dict) and len(cell) == 2, "inv, recs and a (rate, quantum)"
    have = recs.get(tuple(cell), {})
    r = {"matched": [], "stale": [], "missing": []}
    plugins = device_plugins(inv)
    for key, files in plugins:
        name = f"{key[0]} {key[1]}"
        cands = have.get(key)
        if not cands:
            r["missing"].append(name)
        elif any(all(files.get(p) == h for p, h in c.items()) and c for c in cands):
            r["matched"].append(name)
        else:
            r["stale"].append(name)
    assert sum(len(v) for v in r.values()) == len(plugins), "each device plugin in exactly one list"
    return r


def main(argv):
    """The command.
    PRE: argv the arguments after the program name.
    POST: one counts line per cell printed (and the gap lines with --list); 0 when nothing is missing or stale, else 1."""
    assert isinstance(argv, list), "argv is a list"
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inventory")
    ap.add_argument("records")
    ap.add_argument("--class", dest="cls", default="rpi5")
    ap.add_argument("--cells", default="48000/128,48000/256,96000/256")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    with open(a.inventory, encoding="utf-8") as fh:
        inv = json.load(fh)
    recs = records(a.records, a.cls)
    gap = False
    cells = a.cells.split(",")
    printed = 0
    for c in cells:
        rate, q = (int(x) for x in c.split("/"))
        r = compare(inv, recs, (rate, q))
        n = sum(len(v) for v in r.values())
        print(f"{rate}/{q}: plugins {n} matched {len(r['matched'])} missing {len(r['missing'])} stale {len(r['stale'])}")
        printed += 1
        if a.list:
            for k in ("stale", "missing"):
                for name in r[k]:
                    print(f"  {k}\t{rate}/{q}\t{name}")
        gap = gap or bool(r["missing"] or r["stale"])
    assert printed == len(cells), "one counts line per cell"
    return 1 if gap else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
