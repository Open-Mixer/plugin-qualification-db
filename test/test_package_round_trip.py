#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The package of a record through the C reader's export (query --json --records): whole, with the parts its manager does not
state as null, and absent for a binary no package owns.

Usage: test_package_round_trip.py <plugin-qualification-db> <contract dir>
"""
import json
import os
import subprocess
import sys
import tempfile

REC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "records", "x86-64", "fedora44-192000-128",
                   "co.midilab.JC303@unversioned-8e3a7b84c86d.custom.qualification.json")
WHOLE = {"format": "deb", "name": "jc303", "version": "0.12.3", "release": "2", "distro": "trixie", "arch": "arm64"}


def exported(cmd, cdir, rec):
    """the record as the reader exports it from a layer the C writer put it into"""
    with tempfile.TemporaryDirectory() as root:
        subprocess.run([cmd, "put", "--scope", "user", "--offer", "custom", "--host-class", "x86-64", "--depth", "full", "--under-load",
                        "0", "--root", root, "--contract-dir", cdir], input=json.dumps(rec).encode(), check=True)
        out = subprocess.run([cmd, "query", "--json", "--records", "--base", "", "--user", os.path.join(root, "qualification.sqlite"),
                              "--contract-dir", cdir], check=True, capture_output=True, text=True).stdout
    return json.loads(out.splitlines()[0])["record"]


def main(cmd, cdir):
    with open(REC, encoding="utf-8") as f:
        rec = json.load(f)
    bad = 0
    for package in (WHOLE, {**WHOLE, "release": None, "distro": None, "arch": None}, None):
        got = exported(cmd, cdir, {**rec, "package": package}).get("package", "absent")
        ok = got == ("absent" if package is None else package)
        bad += not ok
        print(f"{'ok    ' if ok else 'not ok'} package {package}: exported {got}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
