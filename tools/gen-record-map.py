#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""gen-record-map.py [OUT]: the description of a record (tools/qualification_db.py's RECORD, this repository's
qualification store spec, section 3.5) rendered as the C initializer the C writer walks, src/pqdb_record_map.h.

RECORD is the one place a field is mapped: the C writer (src/pqdb_write.c) does not hold a second mapping, it includes
this rendering of the first. `make check` renders it again and compares it with the committed header
(test/test_record_map.sh), so a field changed on one side only is red before any layer is written. With no OUT the header
goes to standard output.

Pre: tools/qualification_db.py importable beside this file. Post: OUT holds the header, byte for byte the same for the
same RECORD (no time, no path)."""
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qualification_db as q  # noqa: E402

KIND_CHARS = {"text": "t", "int": "i", "real": "r", "bool": "b"}
PAD = "    "


def c_str(s):
    """A C string literal of s.

    PRE: s a str.
    POST: s between double quotes with its backslashes and quotes escaped."""
    assert isinstance(s, str), s
    lit = '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    assert lit.startswith('"') and lit.endswith('"') and len(lit) >= len(s) + 2, lit
    return lit


def by_list(by):
    """The links of an array's or a map's rows to the row they belong to, as the C writer's BY(...).

    PRE: by a tuple of (child column, parent key) pairs.
    POST: the text of a BY(...) of the pairs, in order."""
    assert all(len(p) == 2 for p in by), by
    out = "BY(" + ", ".join(f"{c_str(a)}, {c_str(b)}" for a, b in by) + ")"
    assert out.count('"') == 4 * len(by), out
    return out


def leaf(n):
    """A leaf: L(...) and O(...) where they say it, a literal node for a nullable one or one that holds schemes.

    PRE: n a qualification_db.Leaf of a kind the C writer knows.
    POST: the text of one node expression."""
    assert isinstance(n, q.Leaf) and n.kind in KIND_CHARS, n
    vk = f"'{KIND_CHARS[n.kind]}'"
    if not n.nullable and not n.schemes:
        out = f"{'L' if n.req else 'O'}({c_str(n.table)}, {c_str(n.col)}, {vk})"
    else:
        extra = (", .nullable = 1" if n.nullable else "") + (", .schemes = 1" if n.schemes else "")
        out = (f"(&(const node){{ .kind = N_LEAF, .req = {int(bool(n.req))}, .table = {c_str(n.table)}, "
               f".col = {c_str(n.col)}, .vk = {vk}{extra} }})")
    assert out.endswith(")"), out
    return out


def const_attrs(c):
    """The constant column of an array's or map's rows, as designated initializers.

    PRE: c a dict of at most one column whose value is a text or an integer.
    POST: the list of initializers: empty for none, .ccol and .ctext for a text, .ccol and .cint for an integer."""
    if not c:
        return []
    if len(c) != 1:
        raise SystemExit("gen-record-map: a node with more than one constant column")
    (col, v), = c.items()
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        raise SystemExit(f"gen-record-map: the constant {col} is neither text nor an integer")
    out = [f".ccol = {c_str(col)}", f".ctext = {c_str(v)}" if isinstance(v, str) else f".cint = {v}"]
    assert len(out) == 2, out
    return out


def fields(named, depth):
    """An object's fields, or a map's named values, as FIELDS(...)'s arguments.

    PRE: named a dict of name -> node; depth the nesting level of the text.
    POST: the text of the fields, one per line, in the dict's order."""
    assert isinstance(named, dict) and depth >= 0, named
    ind = PAD * (depth + 1)
    out = ",\n".join(f"{ind}{{ {c_str(k)}, {node(v, depth + 1)} }}" for k, v in named.items())
    assert out.startswith(ind + "{ ") and out.endswith(" }"), out
    return out


def node(n, depth):
    """A node and its subtree as one C expression of the writer's node macros.

    PRE: n a node of qualification_db's RECORD; depth the nesting level of the text.
    POST: the text of the expression, its lines indented from depth; SystemExit for a node the C writer does not walk."""
    ind = PAD * (depth + 1)
    if isinstance(n, q.Leaf):
        out = leaf(n)
    elif isinstance(n, q.Present):
        out = f"(&(const node){{ .kind = N_PRESENT, .table = {c_str(n.table)}, .col = {c_str(n.col)} }})"
    elif isinstance(n, q.Sentence):
        out = "SENTENCE"
    elif isinstance(n, q.Obj):
        head = "OBJ_OR_NULL(" if n.nullable else f"OBJ({int(bool(n.req))},"
        out = f"{head}\n{fields(n.fields, depth)})"
    elif isinstance(n, q.Arr):
        a = [f".table = {c_str(n.table)}", f".by = {by_list(n.by)}"]
        a += [f".{k} = 1" for k, on in (("always", n.always), ("req", n.req), ("noord", not n.ord), ("single", n.single)) if on]
        a += const_attrs(n.const)
        if n.flag:
            a += [f".ftab = {c_str(n.flag[0])}", f".fcol = {c_str(n.flag[1])}"]
        a.append(f".item = {node(n.item, depth + 1)}")
        out = "ARRAY(" + (",\n" + ind).join(a) + ")"
    elif isinstance(n, q.Map):
        if n.kind not in ("param", "text"):
            raise SystemExit(f"gen-record-map: a map of kind {n.kind!r} is no map the C writer walks")
        a = [f".table = {c_str(n.table)}", f".by = {by_list(n.by)}"]
        a += [f".{k} = 1" for k, on in (("always", n.always), ("req", n.req)) if on]
        a += const_attrs(n.const)
        if n.flag:
            a += [f".ftab = {c_str(n.flag[0])}", f".fcol = {c_str(n.flag[1])}"]
        if n.kind == "text":
            a += [".text = 1", f".ca = {c_str(n.cols[0])}", f".cb = {c_str(n.cols[1])}"]
        if n.named:
            a.append(f".fields = FIELDS(\n{fields(n.named, depth + 1)})")
        out = "MAP(" + (",\n" + ind).join(a) + ")"
    else:
        raise SystemExit(f"gen-record-map: {type(n).__name__} is no node the C writer walks")
    assert out, n
    return out


def render():
    """The header's text.

    PRE: q.RECORD the description of a record.
    POST: the C header: RECORD as `static const node *const`, newline-terminated, written with the node macros of
    src/pqdb_write.c (its node type, BY, FIELDS, L, O, SENTENCE, OBJ, ARRAY, MAP), which must be defined before it."""
    assert isinstance(q.RECORD, q.Obj), q.RECORD
    out = ["/* SPDX-License-Identifier: GPL-3.0-or-later */",
           "/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */",
           "/* GENERATED by tools/gen-record-map.py from tools/qualification_db.py's RECORD: do not edit. The description of",
           " * a record (spec section 3.5) the C writer walks; test/test_record_map.sh holds it equal to RECORD. Included by",
           " * src/pqdb_write.c after its node type and node macros. */",
           "static const node *const RECORD = " + node(q.RECORD, 0) + ";", ""]
    text = "\n".join(out)
    assert text.endswith(";\n") and "RECORD = OBJ(1," in text, text[:200]
    return text


def main(argv):
    """The command.

    PRE: argv the arguments after the program's name: [] or [OUT].
    POST: 0, the header written to OUT (or standard output)."""
    if len(argv) > 1:
        raise SystemExit("usage: gen-record-map.py [OUT]")
    text = render()
    if argv:
        with open(argv[0], "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    assert text.startswith("/* SPDX-License-Identifier")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
