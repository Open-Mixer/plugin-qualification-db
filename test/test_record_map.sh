#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# The C writer's record map (src/pqdb_record_map.h, included by src/pqdb_write.c) is tools/qualification_db.py's RECORD rendered, and nothing else: it
# is rendered again here and must be the committed header byte for byte, so a field mapped on one side only is red
# before any layer is written. Then the guard is sabotaged (one column renamed in a copy of the header) and must go red.
# Usage: test_record_map.sh
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail=0
ok() { echo "ok     $1"; }
bad() { echo "not ok $1"; fail=1; }
python3 -I "$here/tools/gen-record-map.py" "$work/map.h" || { echo "not ok gen-record-map.py failed"; exit 1; }
if cmp -s "$work/map.h" "$here/src/pqdb_record_map.h"; then ok "src/pqdb_record_map.h is RECORD rendered"
else bad "src/pqdb_record_map.h is not RECORD rendered: run tools/gen-record-map.py src/pqdb_record_map.h"
     diff "$here/src/pqdb_record_map.h" "$work/map.h" | head -5; fi
sed 's/"probe_cores"/"probe_bytes"/' "$here/src/pqdb_record_map.h" > "$work/sabotaged.h"
if cmp -s "$work/map.h" "$work/sabotaged.h"; then bad "sabotage: a header with one column renamed still compares equal"
else ok "sabotage: a header with one column renamed is told apart"; fi
exit $fail
