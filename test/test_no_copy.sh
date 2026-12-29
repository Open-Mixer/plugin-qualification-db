#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# The codes of the pin's rule are the qualification domain's (QUALIFICATION_GROUPABLE_CONDITIONAL_CODES and
# QUALIFICATION_OWN_CHAIN_CONDITIONAL_CODES), and the pin verdicts the pin domain's, all read at open: no source
# file of the reader holds a copy of one. It proves it sees a planted copy before it trusts a clean tree.
# The same for two loops that have one owner each: the escape of a JSON string is <omx-contract/json_write.h>'s, and the
# check of UTF-8 is plugin-hostd-protocol's phd_utf8_valid.
# Usage: test_no_copy.sh <src dir>
src=${1:-src}
scan() { grep -rlE '"hosting\.rt-safety\.[a-z-]+"' "$1" 2>/dev/null; }
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
printf 'static const char *const G[] = { "hosting.rt-safety.own-threads", NULL };\n' > "$work/planted.c"
[ -n "$(scan "$work")" ] || { echo "not ok the scan cannot see a planted copy"; exit 1; }
found=$(scan "$src")
if [ -n "$found" ]; then echo "not ok a copy of a code of the pin's rule is in: $found"; exit 1; fi
echo "ok     no copy of the codes of the pin's rule in the reader's source"
# the pin verdicts are the pin domain's (PIN_VERDICTS, read at open): in-process is no word of any other
# item, so no source file of the library spells it
pscan() { grep -rlE '"in-process"' "$1" 2>/dev/null; }
printf 'static const char *const W[] = { "in-process", "isolated", "refused" };\n' > "$work/planted-pin.c"
[ -n "$(pscan "$work")" ] || { echo "not ok the pin scan cannot see a planted copy"; exit 1; }
found=$(pscan "$src")
if [ -n "$found" ]; then echo "not ok a copy of the pin verdict words is in: $found"; exit 1; fi
echo "ok     no copy of the pin verdict words in the library's source"

# one owner's loop, by the marks only a copy of it holds: <what> <extended regular expression>, then the planted copies
one_owner() {
    what=$1 marks=$2; shift 2
    for plant; do
        rm -f "$work"/*.c; printf '%s\n' "$plant" > "$work/planted.c"
        grep -rqE "$marks" "$work" || { echo "not ok the scan cannot see a planted copy of $what: $plant"; exit 1; }
    done
    if found=$(grep -rnE "$marks" "$src"); then echo "not ok a copy of $what: $found"; exit 1; fi
    echo "ok     no copy of $what in the source"
}
one_owner "the JSON escape (omx-contract/json_write.h)" '\\\\u(%0?[0-9]*[xX]|00)|case '"'\"'"':.*\\\\' \
    'printf("\\u%04x", c);' "case '\"': bs(b, \"\\\\\\\"\"); break;"
one_owner "the check of UTF-8 (phd_utf8_valid)" '& *0x[cC]0\) *[!=]= *0x80|>= *0x[cC]2 *&&' \
    'if ((p[i] & 0xC0) != 0x80) return 0;' 'if (c >= 0xc2 && c <= 0xdf) n = 2;'
