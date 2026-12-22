#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""One-shot: convert records/rpi5/zynthian-vangelis, whose records each hold several cells, to one set per cell, per
plugin (owner 2026-11-30: "keep the qualifications until we have new ones").

    tools/rpi5/split-cells.py convert <old set dir> <class dir> <new set base>
    tools/rpi5/split-cells.py verify  <old set dir> <class dir> <new set base>

convert writes <class dir>/<new set base>-<rate>-<quantum>/ for every cell any record of <old set dir> measured. A record
goes into the set of each cell of its measurements.grid, identical except that its grid holds that cell alone, in the
text form the device wrote (its indent and its last newline); its probe output is copied byte for byte; the provenance is the old one with its set, package name and grid naming the cell.
Nothing is re-measured and no value is changed.

Every record is written in the store form (tools/store_form.py, issue #17), which the base loads under user_version 7:
`run` and `notMeasured` derived as plugin-qualify's storedForm and judge derive them where the device wrote none, a null
`package` left out, and `package` and `resourceHints` (which the store holds no column for yet) moved, as the device
wrote them, into <name>.pending.json beside the record. The provenance's settings keep their note and the words of
QUALIFICATION_SYNC_SETTINGS; every other key is dropped and printed ("settings.tool dropped: ...").

A record's cell is RETIRED, not converted, only where another set of the class holds a record of the same plugin (format
and id) and offer at that cell, measured later (provenance `measured`): the re-measure is its replacement, and the
store's claim rule gives it the cell anyway. Every other plugin keeps its old record at every cell. Each retired cell is
printed with the record that replaces it.

The new set base is not the old set's name: <set>-<rate>-<quantum> of the old name is taken at 48000/256 and 96000/256 by
the re-measure of 2026-11-08 (zynthian-vangelis-48000-256, -96000-256), whose provenance names another package.

verify reads the old set and the new sets and compares exactly: every identity field and every other field of every
record (in the store, or in its side file as the device wrote it; run and notMeasured the only fields added, each the
one the store form derives), the one grid entry of each cell, every probe output's bytes, every provenance field but
the three that name the set and the settings the store takes no row for; every old record's cell is either in its new set or retired beside a later record of the same plugin, offer and
cell; no new record without an old one. It prints one proof line and exits 1 on a difference.
"""
import copy
import json
import os
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import store_form as sf  # noqa: E402

RECORD = ".qualification.json"
PY_EXPONENT = re.compile(r"([0-9])e([+-])0([0-9])")


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def canon(obj):
    return json.dumps(obj, sort_keys=True)


def TIER_NOTES():
    """The tiers tools/set-tier.py writes and the note of each (its NOTES), read from it: one list, not a copy.
    PRE: none. POST: a dict of tier word to its note, non-empty."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("set_tier", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "set-tier.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert isinstance(mod.NOTES, dict) and mod.NOTES
    return mod.NOTES


def cell_key(g):
    return (g["rate"], g["quantum"])


def cells_of(rec):
    return [cell_key(g) for g in rec["measurements"]["grid"]]


def offer_of(name):
    return name[: -len(RECORD)].rpartition(".")[2]


def plugin_of(rec, name):
    return (rec["plugin"]["format"], rec["plugin"]["id"], offer_of(name))


def set_name(base, cell):
    return f"{base}-{cell[0]}-{cell[1]}"


def old_records(old):
    return sorted(n for n in os.listdir(old) if n.endswith(RECORD))


def replacements(old, dest, base, measured):
    """{(format, id, offer, cell): "<set>/<file>"} of the records of the other sets of the class measured after <measured>:
    the re-measures that retire an old record's cell."""
    out = {}
    for s in sorted(os.listdir(dest)):
        sdir = os.path.join(dest, s)
        if (not os.path.isdir(sdir) or os.path.samefile(sdir, old) or s.startswith(base + "-")
                or not os.path.isfile(os.path.join(sdir, "provenance.json"))):
            continue
        if not load(os.path.join(sdir, "provenance.json")).get("measured", "") > measured:
            continue
        for n in old_records(sdir):
            rec = load(os.path.join(sdir, n))
            for c in cells_of(rec):
                out.setdefault(plugin_of(rec, n) + (c,), f"{s}/{n}")
    return out


def split(rec, cell):
    new = copy.deepcopy(rec)
    new["measurements"]["grid"] = [g for g in rec["measurements"]["grid"] if cell_key(g) == cell]
    return new


def provenance(prov, name, cell, words):
    """The provenance of one cell's set split from a whole set's.
    PRE: prov is a set's provenance (with package and hostClass), name the cell's set name, cell its (rate, quantum),
    words those of QUALIFICATION_SYNC_SETTINGS.
    POST: a new provenance, prov untouched: its set and package name the cell's set, its grid the cell, its settings the
    ones the store takes (store_form.provenance_form)."""
    assert "package" in prov and "hostClass" in prov and len(cell) == 2, "a set's provenance and a (rate, quantum) cell"
    new, _ = sf.provenance_form(prov, words)
    new["set"] = name
    new["package"]["name"] = f"plugin-qualification-db-{prov['hostClass']}-{name}"
    new["grid"] = f"{cell[0]}/{cell[1]}"
    assert new["package"]["name"] != prov["package"]["name"] or name == prov.get("set"), "the copy names the cell's set, prov untouched"
    return new


def text_form(obj, like=None):
    """<obj> as JSON text, in the form of <like> (the old record's text: its indent and whether it ends in a newline),
    else indent 2 and a newline."""
    indent, end = 2, "\n"
    if like is not None:
        m = re.match(r"\{\n( +)", like)
        indent, end = (len(m.group(1)) if m else 2), ("\n" if like.endswith("\n") else "")
    out = json.dumps(obj, indent=indent, ensure_ascii=False) + end
    # the device's numbers are JavaScript's (1.58348556e-7), where Python writes 1.58348556e-07; a text with Python's
    # exponents keeps them
    if like is not None and not PY_EXPONENT.search(like):
        out = PY_EXPONENT.sub(r"\1e\2\3", out)
    return out


def dump(path, obj, like=None):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text_form(obj, like))


def convert(old, dest, base):
    """The old set's records into one set per cell under <dest>, each in the store form (tools/store_form.py).
    PRE: old is a set directory with provenance.json; dest an existing class directory; base the new set base.
    POST: (cells, lines): the cells written, sorted, each a new <dest>/<base>-<rate>-<quantum>; lines the dropped settings
    and the retired record cells, one line each."""
    assert os.path.isdir(old) and os.path.isdir(dest) and isinstance(base, str) and base, (old, dest, base)
    prov = load(os.path.join(old, "provenance.json"))
    words = sf.sync_settings_words()
    repl = replacements(old, dest, base, prov["measured"])
    cells = sorted({c for n in old_records(old) for c in cells_of(load(os.path.join(old, n)))})
    for cell in cells:
        out = os.path.join(dest, set_name(base, cell))
        os.makedirs(out)
        dump(os.path.join(out, "provenance.json"), provenance(prov, set_name(base, cell), cell, words))
    retired = [f"settings.{k} dropped: not a word of {sf.SETTINGS_ITEM}" for k in sf.provenance_form(prov, words)[1]]
    for n in old_records(old):
        with open(os.path.join(old, n), encoding="utf-8") as f:
            text = f.read()
        rec = json.loads(text)
        probe = rec["probe"]["file"]
        with open(os.path.join(old, probe), "rb") as f:
            data = f.read()
        stored, pending = sf.store_form(rec, json.loads(data))
        for cell in cells_of(rec):
            by = repl.get(plugin_of(rec, n) + (cell,))
            if by:
                retired.append(f"retired {n} at {cell[0]}/{cell[1]}: replaced by {by}")
                continue
            out = os.path.join(dest, set_name(base, cell))
            dump(os.path.join(out, n), split(stored, cell), like=text)
            if pending:
                dump(os.path.join(out, sf.pending_name(n)), pending, like=text)
            with open(os.path.join(out, probe), "wb") as f:
                f.write(data)
    assert cells == sorted(cells) and all(os.path.isdir(os.path.join(dest, set_name(base, c))) for c in cells)
    return cells, retired


def without_grid(rec):
    out = {k: v for k, v in rec.items() if k != "measurements"}
    out["measurements"] = {k: v for k, v in rec["measurements"].items() if k != "grid"}
    return out


def verify(old, dest, base):
    """The round trip of convert: every old record against its per-cell records and side files, in the store form.
    PRE: old is the set convert read; dest the class directory it wrote into; base the new set base.
    POST: 0 when nothing differs (one proof line printed), 1 otherwise (each difference, up to 20, then a count)."""
    assert os.path.isdir(old) and os.path.isdir(dest) and isinstance(base, str) and base, (old, dest, base)
    prov = load(os.path.join(old, "provenance.json"))
    words = sf.sync_settings_words()
    repl = replacements(old, dest, base, prov["measured"])
    bad = []
    seen = {}
    pairs = probes = records = retired = 0
    for n in old_records(old):
        with open(os.path.join(old, n), encoding="utf-8") as f:
            text = f.read()
        rec = json.loads(text)
        records += 1
        pname = rec["probe"]["file"]
        with open(os.path.join(old, pname), "rb") as f:
            probe_bytes = f.read()
        stored, pending = sf.store_form(rec, json.loads(probe_bytes))
        for cell in cells_of(rec):
            sdir = os.path.join(dest, set_name(base, cell))
            seen.setdefault(cell, set())
            if plugin_of(rec, n) + (cell,) in repl:
                retired += 1
                if os.path.exists(os.path.join(sdir, n)):
                    bad.append(f"{sdir}/{n}: kept beside its re-measure {repl[plugin_of(rec, n) + (cell,)]}")
                continue
            seen[cell].add(n)
            try:
                with open(os.path.join(sdir, n), encoding="utf-8") as f:
                    new_text = f.read()
                new = json.loads(new_text)
            except OSError:
                bad.append(f"{sdir}/{n}: missing, and no later record of the plugin, offer and cell replaces it")
                continue
            pairs += 1
            entry = [g for g in rec["measurements"]["grid"] if cell_key(g) == cell]
            if new["measurements"]["grid"] != entry or canon(new["measurements"]["grid"]) != canon(entry):
                bad.append(f"{sdir}/{n}: the cell {cell} differs")
            # every field of the old record is the new one's or its side file's, as the device wrote it; the store form
            # adds run and notMeasured alone, each the one it derives, and leaves out a null package
            side = os.path.join(sdir, sf.pending_name(n))
            got_pending = load(side) if os.path.exists(side) else {}
            whole = dict(without_grid(new), **got_pending)
            if canon({k: v for k, v in without_grid(rec).items() if not (k == "package" and v is None)}) != canon(
                    {k: v for k, v in whole.items() if k not in sf.DERIVED or k in rec}):
                bad.append(f"{sdir}/{n}: a field outside the grid differs, in the record or its side file")
            if (list(new) != list(stored) or canon(without_grid(new)) != canon(without_grid(stored))
                    or set(new) - set(rec) - set(sf.DERIVED)):
                bad.append(f"{sdir}/{n}: not the store form of the old record")
            if canon(got_pending) != canon(pending) or list(got_pending) != list(pending):
                bad.append(f"{sdir}/{sf.pending_name(n)}: not the fields the store form moves, as the device wrote them")
            if text_form(rec, text) != text:
                bad.append(f"{old}/{n}: its text is not in a form the conversion keeps")
            elif new_text != text_form(new, text):
                bad.append(f"{sdir}/{n}: not in the old record's text form")
            elif got_pending:
                with open(side, encoding="utf-8") as f:
                    if f.read() != text_form(got_pending, text):
                        bad.append(f"{side}: not in the old record's text form")
            try:
                with open(os.path.join(sdir, pname), "rb") as f:
                    if f.read() != probe_bytes:
                        bad.append(f"{sdir}/{pname}: bytes differ")
                    probes += 1
            except OSError:
                bad.append(f"{sdir}/{pname}: missing")
    for cell, names in sorted(seen.items()):
        sdir = os.path.join(dest, set_name(base, cell))
        have = {x for x in os.listdir(sdir) if x.endswith(RECORD)}
        if have != names:
            bad.append(f"{sdir}: holds {len(have)} records, the old set keeps {len(names)} for the cell")
        sides = {x for x in os.listdir(sdir) if x.endswith(sf.PENDING)}
        if not sides <= {sf.pending_name(x) for x in names}:
            bad.append(f"{sdir}: a side file of no record: {sorted(sides - {sf.pending_name(x) for x in names})[:3]}")
        np = load(os.path.join(sdir, "provenance.json"))
        if np.get("settings") != sf.provenance_form(prov, words)[0].get("settings"):
            bad.append(f"{sdir}/provenance.json: its settings are not the old ones the store takes")
        named = ("set", "grid", "package", "settings")
        # tools/set-tier.py, the step after the split, adds tier and its note: those two, as it writes them, and no more
        tiered = {k: v for k, v in np.items() if k not in prov and k in ("tier", "tierNote")}
        if tiered and (set(tiered) != {"tier", "tierNote"} or TIER_NOTES().get(tiered["tier"]) != tiered["tierNote"]):
            bad.append(f"{sdir}/provenance.json: a tier set-tier.py does not write: {tiered}")
        np = {k: v for k, v in np.items() if k not in tiered}
        if canon({k: v for k, v in np.items() if k not in named}) != canon({k: v for k, v in prov.items() if k not in named}) or list(np) != list(sf.provenance_form(prov, words)[0]):
            bad.append(f"{sdir}/provenance.json: a field beyond set, package and grid differs")
        if (np["set"] != set_name(base, cell) or np["grid"] != f"{cell[0]}/{cell[1]}"
                or canon({k: v for k, v in np["package"].items() if k != "name"}) != canon({k: v for k, v in prov["package"].items() if k != "name"})):
            bad.append(f"{sdir}/provenance.json: set, grid or package version wrong")
    for s in sorted(os.listdir(dest)):
        if s.startswith(base + "-") and s not in {set_name(base, c) for c in seen}:
            bad.append(f"{dest}/{s}: a set of no old cell")
    for b in bad[:20]:
        print(b)
    if bad:
        print(f"round trip FAILED: {len(bad)} differences")
        return 1
    print(f"round trip ok: {records} old records, {len(seen)} cells, {pairs} per-cell records and {probes} probe outputs "
          f"equal to the old ones, every field exact and in its text form (in the record or its side file), no value changed, "
          f"run and notMeasured the store form's; {retired} record cells retired, each beside a "
          "later record of the same plugin, offer and cell")
    return 0


def main(argv):
    if len(argv) != 4 or argv[0] not in ("convert", "verify"):
        print(__doc__)
        return 2
    if argv[0] == "convert":
        cells, retired = convert(argv[1], argv[2], argv[3])
        for c in cells:
            print(set_name(argv[3], c))
        for r in retired:
            print(r)
        return 0
    return verify(argv[1], argv[2], argv[3])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
