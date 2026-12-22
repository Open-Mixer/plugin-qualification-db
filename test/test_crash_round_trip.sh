#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# A crash record verifies itself through the reader too (spec section 3.12, section 8 test 28): a record whose probe
# crashed, with its crash block (the step it died in, the rates, the quantum, the signal, the reproducer, the log) and a
# reason naming the step and the signal, is put by the writer and exported by the reader (query --json --records,
# pqdb_record_json): the block comes back field for field, less the call sequence (a sentence, not stored). Sabotage: a
# reader whose export leaves the block out is told apart (the check is run over the export with the block removed).
# Usage: test_crash_round_trip.sh <plugin-qualification-db> <contract dir>
set -u
cmd=$1; cdir=$2
here=$(cd "$(dirname "$0")/.." && pwd)
rec=$here/records/x86-64/fedora44-192000-128/co.midilab.JC303@unversioned-8e3a7b84c86d.custom.qualification.json
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail=0
python3 -I -c 'import json,sys
r=json.load(open(sys.argv[1]))
r["probe"]["outcome"]="probe.crashed"
r["crash"]={"step":"reactivate","rate":44100,"fromRate":192000,"quantum":512,"signal":"SIGSEGV",
 "detail":"deactivate, then activate(44100, 512, 512) after 192000 Hz",
 "reproducer":"plugin-hostd-probe run --rates 192000,44100 --quantum 512 --out repro.probe.json --log repro.stderr.log x.clap co.midilab.JC303",
 "log":{"file":"x.stderr.0123456789ab.log","sha256":"ab"*32}}
r["verdicts"][0]["reasons"].append({"dimension":"stability","rating":"unsuitable","code":"probe.crashed",
 "params":{"step":"reactivate","rate":44100,"fromRate":192000,"quantum":512,"signal":"SIGSEGV"}})
json.dump(r, open(sys.argv[2],"w"))' "$rec" "$work/crash.json"
mkdir -p "$work/a"
python3 "$here/tools/plugin-qualification-db-write" put --scope user --offer custom --host-class x86-64 --depth full --under-load 0 --root "$work/a" \
  --schema "$here/schema/qualification.sql" --contract-dir "$cdir" < "$work/crash.json" 2> "$work/err" \
  || { echo "not ok the writer refused the crash record: $(cat "$work/err")"; exit 1; }
la=$(find "$work/a" -name '*.sqlite' | head -1)
"$cmd" query --json --records --base '' --user "$la" --contract-dir "$cdir" > "$work/export.out" 2> "$work/export.err" \
  || { echo "not ok export: $(cat "$work/export.err")"; exit 1; }
check='import json,sys
want=json.load(open(sys.argv[1]))["crash"]; want.pop("detail")
got=json.loads([l for l in open(sys.argv[2]) if l.strip()][0])["record"]
if len(sys.argv) > 3: got.pop("crash", None)   # the sabotage: an export without the block
sys.exit(0 if got.get("crash") == want else 1)'
if python3 -I -c "$check" "$work/crash.json" "$work/export.out"; then echo "ok     the reader exports the crash block field for field"
else echo "not ok the reader's crash block is $(python3 -I -c 'import json,sys; print(json.loads(open(sys.argv[1]).readline())["record"].get("crash"))' "$work/export.out")"; fail=1; fi
if python3 -I -c "$check" "$work/crash.json" "$work/export.out" sabotage; then echo "not ok the check passes an export without the block"; fail=1
else echo "ok     an export without the block is told apart"; fi
exit $fail
