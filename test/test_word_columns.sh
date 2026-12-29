#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# The word columns (schema/word-columns.tsv, spec section 3.4) are one declaration two writers read: the module loads it
# (qualification_db.WORDS) and the Makefile renders it as build/pqdb_words.h for the C writer. Here: the module's table is
# the file's, line for line; the rendered header has one row per column; a malformed file is refused by both (the module by
# name, the rule with a non-zero exit and no header), checked on a sabotaged copy.
# Usage: test_word_columns.sh
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail=0
ok() { echo "ok     $1"; }
bad() { echo "not ok $1"; fail=1; }
tsv=$here/schema/word-columns.tsv
want=$(grep -vc '^#\|^$' "$tsv")

got=$(python3 -I -c "
import sys; sys.dont_write_bytecode = True; sys.path.insert(0, '$here/tools')
import qualification_db as q
print(len(q.WORDS), len(q.load_word_columns('$tsv')), int(list(q.WORDS) == list(q.load_word_columns('$tsv'))))")
[ "$got" = "$want $want 1" ] && ok "the module's WORDS is the file's $want columns, in its order" || bad "the module's WORDS is not the file: $got (want $want $want 1)"

make -s -C "$here" BUILD="$work/b" "$work/b/pqdb_words.h" >/dev/null 2>"$work/err" || { bad "the rule did not render the header: $(cat "$work/err")"; exit 1; }
rows=$(grep -c '^    { "' "$work/b/pqdb_words.h")
[ "$rows" = "$want" ] && ok "build/pqdb_words.h has one row per column ($want)" || bad "build/pqdb_words.h has $rows rows, the file $want"
grep -q '{ "hosting", "HOSTING_\*CODES" }' "$work/b/pqdb_words.h" && ok "a wildcard item is carried verbatim" || bad "the wildcard item HOSTING_*CODES is not in the header"

# one list of domains: the C writer's domains are the file's, rendered, as the module derives its DOMAINS
want_doms=$(python3 -I -c "
import sys; sys.dont_write_bytecode = True; sys.path.insert(0, '$here/tools')
import qualification_db as q; print(' '.join(q.DOMAINS))")
got_doms=$(sed -n 's/^static const char \*const DOMAINS\[\] = { \(.*\) };$/\1/p' "$work/b/pqdb_words.h" | tr -d '",')
[ -n "$got_doms" ] && [ "$got_doms" = "$want_doms" ] && ok "build/pqdb_words.h's DOMAINS is the module's ($want_doms)" \
  || bad "build/pqdb_words.h's DOMAINS is '$got_doms', the module's '$want_doms'"
grep -q 'DOMAINS\[\] = {' "$here/src/pqdb_write.c" && bad "src/pqdb_write.c declares its own DOMAINS list" || ok "src/pqdb_write.c holds no list of domains of its own"

# sabotage: a line with two fields only, in a copy of the file
mkdir -p "$work/bad/schema"; cp "$here/Makefile" "$work/bad/"
{ cat "$tsv"; printf 'plugin\tformat\n'; } > "$work/bad/schema/word-columns.tsv"
if make -s -C "$work/bad" "$work/bad/pqdb_words.h" >/dev/null 2>&1 || [ -s "$work/bad/pqdb_words.h" ]; then
  bad "sabotage: a two-field line was rendered"
else ok "sabotage: a two-field line is refused by the rule and leaves no header"; fi
python3 -I -c "
import sys; sys.dont_write_bytecode = True; sys.path.insert(0, '$here/tools')
import qualification_db as q
try: q.load_word_columns('$work/bad/schema/word-columns.tsv')
except q.Refusal as e: sys.exit(0 if e.name == 'schema-unreadable' else 3)
sys.exit(4)" && ok "sabotage: the module refuses it as schema-unreadable" || bad "sabotage: the module accepted or misnamed it"
exit $fail
