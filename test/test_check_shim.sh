#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# src/pqdb_check.h finds OMXC_PRE and OMXC_POST under every include layout omx-contract's -devel has shipped. Here: an
# include root holding only the 0.29 layout's header (<omx-contract/check.h>, a stub that marks itself) is the one the
# shim takes, ahead of whatever the host has installed, and its checks compile into a translation unit.
# Usage: test_check_shim.sh [cc]
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
cc=${1:-${CC:-cc}}
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail=0
ok() { echo "ok     $1"; }
bad() { echo "not ok $1"; fail=1; }

mkdir -p "$work/root/omx-contract"
cat > "$work/root/omx-contract/check.h" <<'EOF'
#define PQDB_TEST_CHECK_LAYOUT 29
#define OMXC_PRE(cond) ((void)(cond))
#define OMXC_POST(cond) ((void)(cond))
EOF
cat > "$work/tu.c" <<'EOF'
#include "pqdb_check.h"
#if !defined(PQDB_TEST_CHECK_LAYOUT) || PQDB_TEST_CHECK_LAYOUT != 29
#error "pqdb_check.h did not take <omx-contract/check.h>"
#endif
int main(void) { OMXC_PRE(1); OMXC_POST(1); return 0; }
EOF
if "$cc" -I"$here/src" -I"$work/root" -c "$work/tu.c" -o "$work/tu.o" 2>"$work/err"; then
    ok "the 0.29 layout <omx-contract/check.h> is the header the shim takes, and OMXC_PRE/OMXC_POST compile"
else
    bad "the shim does not take <omx-contract/check.h>: $(head -3 "$work/err")"
fi
exit $fail
