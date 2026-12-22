#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# The scheme of a file's digest survives a round trip (spec section 3.8, issue #120): a record whose binary entry is
# elf-load/1 is put by the writer, exported by the reader (query --json --records, pqdb_record_json) and put again by
# the writer into another layer, which is what carrying a base record into a user layer does. The second layer must
# hold the entry elf-load/1 (a C export without `scheme` stored it file/1 with an elf-load digest), and an entry that
# is file/1 is exported without the field, as the Python writer's export does.
# Usage: test_scheme_round_trip.sh <plugin-qualification-db> <contract dir>
set -u
cmd=$1; cdir=$2
here=$(cd "$(dirname "$0")/.." && pwd)
rec=$here/records/x86-64/fedora44-192000-128/co.midilab.JC303@unversioned-8e3a7b84c86d.custom.qualification.json
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail=0
put() { python3 "$here/tools/plugin-qualification-db-write" put --scope user --offer custom --host-class x86-64 --depth full --under-load 0 --root "$1" \
          --schema "$here/schema/qualification.sql" --contract-dir "$cdir" < "$2"; }
# the record's binary entry elf-load/1, every other entry as it is
python3 -I -c 'import json,sys
r=json.load(open(sys.argv[1]))
b=r["binary"]
for e in b["files"]:
    e.pop("scheme", None)
    if e["path"] == b["path"]: e["scheme"] = "elf-load/1"
json.dump(r, open(sys.argv[2], "w"))' "$rec" "$work/elf.json"
mkdir -p "$work/a" "$work/b"
put "$work/a" "$work/elf.json" 2> "$work/err" || { echo "not ok the writer refused the elf-load/1 record: $(cat "$work/err")"; exit 1; }
la=$(find "$work/a" -name '*.sqlite' | head -1)
"$cmd" query --json --records --base '' --user "$la" --contract-dir "$cdir" > "$work/export.out" 2> "$work/export.err" || { echo "not ok export: $(cat "$work/export.err")"; exit 1; }
python3 -I -c 'import json,sys
ls=[l for l in open(sys.argv[1]) if l.strip()]
assert ls and all(l == ls[0] for l in ls), len(ls)   # a line a claimant: one record
json.dump(json.loads(ls[0])["record"], open(sys.argv[2], "w"))' "$work/export.out" "$work/carried.json" || { echo "not ok the export is not one record"; exit 1; }
put "$work/b" "$work/carried.json" 2> "$work/err" || { echo "not ok the writer refused the exported record: $(cat "$work/err")"; exit 1; }
lb=$(find "$work/b" -name '*.sqlite' | head -1)
got=$(python3 -I -c 'import sqlite3,sys
c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro", uri=True)
print(" ".join("%s=%s" % (p, s) for p, s in c.execute("SELECT path, scheme FROM record_file ORDER BY ord")))' "$lb")
want=$(python3 -I -c 'import json,sys
b=json.load(open(sys.argv[1]))["binary"]
print(" ".join("%s=%s" % (e["path"], "elf-load/1" if e["path"] == b["path"] else "file/1") for e in b["files"]))' "$work/elf.json")
if [ "$got" = "$want" ]; then echo "ok     an elf-load/1 entry exported by the reader and put again is stored elf-load/1"
else echo "not ok the stored schemes are '$got', expected '$want'"; fail=1; fi
# the export of a file/1 entry carries no scheme: the record of before reads back as it was
if grep -q '"scheme":"file/1"' "$work/export.out"; then echo "not ok the export writes scheme file/1"; fail=1
else echo "ok     the export writes no scheme on a file/1 entry"; fi
python3 -I -c 'import json,sys
b=json.load(open(sys.argv[1]))["binary"]["files"]
sys.exit(0 if any(e.get("scheme") == "elf-load/1" for e in b) and all("scheme" not in e or e["scheme"] != "file/1" for e in b) else 1)' "$work/carried.json" \
  || { echo "not ok the export's binary.files[] do not carry the elf-load/1 entry alone"; fail=1; }
exit $fail
