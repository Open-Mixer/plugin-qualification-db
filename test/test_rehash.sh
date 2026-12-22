#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# The migration of a user layer from 3 to the store's version, by the steps in order (spec sections 3.8 and 3.11): opened by the reader, a layer at 3 is marked file/1 and
# rehashed from its installed files. A record whose .clap is installed and is the very file it was measured on gets the
# file's elf-load/1 digest, scheme elf-load/1, and its key follows; a record whose file is absent, and one whose file is
# installed but other bytes (a debug-only rebuild), are kept file/1 with their digests; the layer at 3 is kept beside it.
# Usage: test_rehash.sh <test_reader> <contract dir> <pin_digest>
set -u
reader=$1; cdir=$2; digest=$3
here=$(cd "$(dirname "$0")/.." && pwd)
V=$(sed -n 's/^-- The qualification store, user_version \([0-9]*\).*/\1/p' "$here/schema/qualification.sql")   # the store's version
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail=0
ok() { echo "ok     $1"; }
bad() { echo "not ok $1"; fail=1; }
CC=${CC:-cc}
sql() { python3 -c 'import sqlite3,sys
c=sqlite3.connect(sys.argv[1]); r=c.execute(sys.argv[2]).fetchall(); c.commit(); print("\n".join("|".join(str(x) for x in row) for row in r))' "$@"; }
build() { mkdir -p "$2"; printf 'int fx_answer(void) { return 42; }\n' > "$2/fx.c"; (cd "$2" && $CC -shared -fPIC -O2 -g -o "$1" fx.c); }
build "$work/one.clap" "$work/src/one/build"
build "$work/two.clap" "$work/src/two/deeper/build"
whole_one=$(sha256sum "$work/one.clap" | cut -d' ' -f1)
pin_one=$("$digest" "$work/one.clap" | cut -d' ' -f2)
[ "$("$digest" "$work/two.clap" | cut -d' ' -f2)" = "$pin_one" ] && [ "$(sha256sum "$work/two.clap" | cut -d' ' -f1)" != "$whole_one" ] \
  && ok "the injection landed: a debug-only rebuild, other bytes, one elf-load/1 digest" || bad "the fixtures are not a debug-only rebuild"
d=$work/layer; mkdir -p "$d"
recs=$here/records/x86-64/fedora44-192000-128
for r in co.midilab.JC303@unversioned-8e3a7b84c86d.custom.qualification.json com.ArthurBenilov.Aeolus@unversioned-71c7dad3506e.custom.qualification.json; do
  python3 "$here/tools/plugin-qualification-db-write" put --scope user --offer custom --host-class x86-64 --depth full --under-load 0 --root "$d" \
    --schema "$here/schema/qualification.sql" --contract-dir "$cdir" < "$recs/$r" || bad "the put of $r"
done
layer=$(find "$d" -name '*.sqlite' | head -1)
# the JC303 record as one measured on our ELF file, then the layer as version 3 wrote it: no scheme, every digest whole
sql "$layer" "UPDATE record_file SET path = 'Fx.clap', sha256 = '$whole_one' WHERE record_id IN (SELECT r.record_id FROM record r JOIN plugin p USING (plugin_id) WHERE p.uri = 'co.midilab.JC303')" >/dev/null
sql "$layer" "UPDATE record SET binary_path = 'Fx.clap' WHERE plugin_id IN (SELECT plugin_id FROM plugin WHERE uri = 'co.midilab.JC303')" >/dev/null
sql "$layer" "UPDATE plugin SET sha256 = '$whole_one' WHERE uri = 'co.midilab.JC303'" >/dev/null
aeolus=$(sql "$layer" "SELECT f.sha256 FROM record_file f JOIN record r USING (record_id) JOIN plugin p USING (plugin_id) WHERE p.uri LIKE '%Aeolus%'")
python3 -c 'import sqlite3,sys
c=sqlite3.connect(sys.argv[1]); c.execute("ALTER TABLE record_file DROP COLUMN scheme"); c.execute("ALTER TABLE no_figures_file DROP COLUMN scheme")
c.execute("ALTER TABLE record DROP COLUMN depth"); c.execute("ALTER TABLE record DROP COLUMN under_load")
c.execute("DELETE FROM word_check WHERE tbl = \x27record\x27 AND col = \x27depth\x27")
c.execute("PRAGMA user_version = 3"); c.commit()' "$layer"
cp "$layer" "$work/layer-3.sqlite"
mkdir -p "$work/clap" "$work/home"
open_layer() { HOME=$work/home CLAP_PATH=$work/clap LV2_PATH=$work/nolv2 "$reader" pins "$layer" "$cdir" omx-clap-host >/dev/null 2>"$work/err"; }
# 1: the file installed is a debug-only rebuild: other bytes than the record's, so it is kept file/1
cp "$work/two.clap" "$work/clap/Fx.clap"
open_layer
got=$(sql "$layer" "SELECT f.scheme || ' ' || f.sha256 FROM record_file f WHERE f.path = 'Fx.clap' LIMIT 1")
[ "$got" = "file/1 $whole_one" ] && ok "a record whose installed file is other bytes is kept file/1" || bad "the other bytes: '$got'"
grep -q '0 records rehashed from their installed files (elf-load/1), 2 kept file/1' "$work/err" && ok "stderr names 0 rehashed, 2 kept" || bad "stderr: $(cat "$work/err")"
[ "$(sql "$layer" "PRAGMA user_version")" = "$V" ] && ok "the layer is at $V" || bad "the layer is at $(sql "$layer" "PRAGMA user_version")"
[ "$(sql "$layer" "SELECT count(*) FROM record WHERE depth = 'full' AND under_load = 0")" = "$(sql "$layer" "SELECT count(*) FROM record")" ] \
  && [ "$(sql "$layer" "SELECT count(*) FROM word_check WHERE tbl = 'record' AND col = 'depth'")" = 1 ] \
  && ok "the layer from 3 reached $V through 5: every record full, not under load, and the depth word checked" \
  || bad "the marks of the layer from 3: $(sql "$layer" "SELECT depth, under_load, count(*) FROM record GROUP BY 1, 2")"
[ -f "$layer.user_version-3" ] && ok "the layer at 3 is kept beside it" || bad "no backup of the layer at 3"
# 2: the very file installed: rehashed, the key follows; the absent one kept
cp "$work/layer-3.sqlite" "$layer"; rm -f "$layer.user_version-3"
cp "$work/one.clap" "$work/clap/Fx.clap"
open_layer
got=$(sql "$layer" "SELECT DISTINCT f.scheme || ' ' || f.sha256 FROM record_file f WHERE f.path = 'Fx.clap'")
[ "$got" = "elf-load/1 $pin_one" ] && ok "the very file installed: its elf-load/1 digest, scheme elf-load/1 (${pin_one%"${pin_one#????????????}"})" || bad "the very file: '$got', want elf-load/1 $pin_one"
got=$(sql "$layer" "SELECT sha256 FROM plugin WHERE uri = 'co.midilab.JC303'")
[ "$got" = "$pin_one" ] && ok "its key follows the binary entry" || bad "its key is $got"
got=$(sql "$layer" "SELECT f.scheme || ' ' || f.sha256 FROM record_file f JOIN record r USING (record_id) JOIN plugin p USING (plugin_id) WHERE p.uri LIKE '%Aeolus%'")
[ "$got" = "file/1 $aeolus" ] && ok "a record whose file is absent is kept file/1 with its digest" || bad "the absent one: '$got'"
grep -q '1 records rehashed from their installed files (elf-load/1), 1 kept file/1' "$work/err" && ok "stderr names 1 rehashed, 1 kept" || bad "stderr: $(cat "$work/err")"
n=$(sql "$layer" "SELECT count(*) FROM record")
[ "$n" = "$(sql "$work/layer-3.sqlite" "SELECT count(*) FROM record")" ] && ok "no record is dropped ($n)" || bad "records: $n"
# a second open changes nothing
cp "$layer" "$work/after"
open_layer
cmp -s "$layer" "$work/after" && ok "a layer at $V is not touched again" || bad "a second open changed the layer"
exit "$fail"
