#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""Check the record sets under records/<host class>/<set>/ the way plugin-qualify-sync will read them.

    tools/check-records.py [<set dir> ...]

Without arguments every set under records/ is checked. A set passes when:

- its provenance.json is plugin-qualify.distributed-provenance/1, names the set and host class of its directory,
  and the package plugin-qualification-db-<host class>-<set>, and its hostProfile and host classes are words of the
  `qualification` domain (plugin-qualification's, read from OMX_CONTRACT_PATH, else the installed contract directory);
- every *.qualification.json is a plugin-qualify.qualification-record/1 with its binary's files and its probe output
  beside it, whose size and SHA-256 are the ones the record names (a record with no verdict for the provenance's
  hostProfile is counted and named, not refused: the sync only skips it under that host);
- every *.probe.json is the probe output of a record (nothing is shipped that no record judged);
- every *.comparison.json is a plugin-qualify.comparison-record/1 (plugin-qualify compare: one plugin through
  omx-clap-host, plugin-hostd, mod-host and jalv with the same checks), and a set that holds them holds their
  comparison-summary.json, a publishable plugin-qualify.comparison-summary/1 of exactly those records, in which mod-host
  and jalv ran: a comparison without its references is never shipped;
- every *.pending.json is the side file of a record beside it (<name>.pending.json of <name>.qualification.json): a
  non-empty object of the fields that wait beside the record (PENDING_FIELDS: package, and
  resourceHints, which the store holds no column for), moved out of the record as the device wrote them (issue #17);
- nothing else is in the directory (no *.unmeasured.json: an unmeasured record never applies);
- it is no dry run and not the console key (issue #5's ruling): a set named dry-*, a provenance source naming a
  records/*/dry-* branch, a clap_path or lv2_path setting under /work/dry/, or a record whose binary or a file of its
  list is under /work/dry/ is a dry run (tools/fedora44/measure.sh with DRY); a set measured for the
  openmixer-console profile (provenance hostProfile) is the console key, which waits for its desk run;
- every record holds one cell of measurements.grid: a record of several is refused by name ("multi-cell record: one
  set per cell since 2026-11-16"), never read as a second shape;
- a set of one cell, named <set>-<rate>-<quantum> (fedora44-48000-512), holds only records whose measurement grid
  holds that cell, and its provenance's grid names it: a set is per machine class, per sample rate and per quantum.

The exit code is 0 when every set passes and 1 otherwise; each problem is printed on its own line.
"""
import hashlib
import json
import os
import re
import sys


RECORD = ".qualification.json"
PROBE = ".probe.json"
# the side file of a record (tools/store_form.py, issue #17): <name>.pending.json beside <name>.qualification.json, the
# record fields that wait beside it, as the device wrote them; this list is the one store_form reads
PENDING = ".pending.json"
PENDING_FIELDS = ("package", "resourceHints")
PROVENANCE_SCHEMA = "plugin-qualify.distributed-provenance/1"
RECORD_SCHEMA = "plugin-qualify.qualification-record/1"
COMPARISON = ".comparison.json"
SUMMARY = "comparison-summary.json"
COMPARISON_SCHEMA = "plugin-qualify.comparison-record/1"
SUMMARY_SCHEMA = "plugin-qualify.comparison-summary/1"
# the hosts a comparison runs: QUALIFICATION_ADAPTER_HOSTS of the qualification domain, read where it is used
HOSTS_ITEM = "QUALIFICATION_ADAPTER_HOSTS"
REFERENCES = ("mod-host", "jalv")
CHECKS = {"loads", "instantiates", "output", "cycles", "soak", "rtSafe"}
FIGURES = {"cpu", "latency"}
CHECK_RESULTS = {"pass", "fail", "not-observable", "not-run"}
FIGURE_RESULTS = {"measured", "not-observable", "not-run"}
CELL_SET = re.compile(r"-([1-9][0-9]*)-([1-9][0-9]*)$")
# issue #5's ruling: what stays out of records/
DRY_DIR = "/work/dry/"
DRY_BRANCH = re.compile(r"records/[^ ]*/dry-")
CONSOLE_PROFILE = "openmixer-console"
INSTALLED_CONTRACT_DIR = "/usr/share/omx-contract/contract.d"
COUNTS = ("loads", "instantiates", "output", "runsClean", "rtSafe", "rtObserved", "crashes")

# section 3.9: an ELF entry of a published record keeps its file/1 sha256 and may hold pin.h's elf-load/1 digest beside it
ELF_LOAD, FILE_WHOLE = "elf-load/1", "file/1"


def pin_digest_ok(entry):
    pd = entry.get("pinDigest")
    return (entry.get("scheme", FILE_WHOLE) == FILE_WHOLE and isinstance(pd, dict) and set(pd) == {"scheme", "sha256"}
            and pd["scheme"] == ELF_LOAD and isinstance(pd["sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", pd["sha256"]) is not None)


def qualification_words(item):
    """The words of an item of the `qualification` domain (plugin-qualification-contract's): the first directory of
    OMX_CONTRACT_PATH (a ':' list) that holds the domain, else the installed contract directory. A domain that is absent,
    or without the item, ends the run naming it.

    PRE: item is the name of an item, a non-empty string (checked: the run ends naming it).
    POST: the item's words in the domain's order; or the run ends (SystemExit) naming the domain or the item."""
    if not isinstance(item, str) or not item:
        raise SystemExit("check-records: %r is no item name" % (item,))
    dirs = [d for d in os.environ.get("OMX_CONTRACT_PATH", "").split(":") if d] + [INSTALLED_CONTRACT_DIR]
    for d in dirs:
        path = os.path.join(d, "qualification", "qualification.json")
        if os.path.isfile(path):
            break
    else:
        raise SystemExit("check-records: the qualification domain is in none of %s (plugin-qualification-contract installs it)" % ", ".join(dirs))
    try:
        with open(path, encoding="utf-8") as f:
            return [e["const"] for e in json.load(f)["components"]["schemas"][item]["oneOf"]]
    except (OSError, ValueError, KeyError) as e:
        raise SystemExit("check-records: %s: %s is not readable: %s" % (path, item, e))


def set_cell(set_name):
    """The (rate, quantum) a set of one cell is named for (fedora44-48000-512), or None for a set that names none."""
    m = CELL_SET.search(set_name)
    return (int(m.group(1)), int(m.group(2))) if m else None


def grid_cells(grid):
    """The cells a provenance's grid names: "48000/512", "48000/256,96000/256", or a list of those or of {rate, quantum}."""
    if isinstance(grid, str):
        return {(int(r), int(q)) for r, q in re.findall(r"([0-9]+)/([0-9]+)", grid)}
    cells = set()
    for g in grid if isinstance(grid, list) else []:
        if isinstance(g, dict) and isinstance(g.get("rate"), int) and isinstance(g.get("quantum"), int):
            cells.add((g["rate"], g["quantum"]))
        elif isinstance(g, str):
            cells |= grid_cells(g)
    return cells


def record_cells(rec):
    """The cells a qualification record measured (measurements.grid)."""
    return {(g.get("rate"), g.get("quantum")) for g in ((rec.get("measurements") or {}).get("grid") or []) if isinstance(g, dict)}


def comparison_problems(rec):
    """What makes a comparison record not one; the rules of plugin-qualify's comparisonRecordProblems, and the checks'.
    A host row names a word of QUALIFICATION_ADAPTER_HOSTS, read from the qualification domain.

    PRE: rec is a parsed comparison record, a dict (checked).
    POST: a list of the problems, each a string naming what is wrong; empty when the record is one."""
    if not isinstance(rec, dict):
        raise ValueError(f"comparison_problems: a record is a JSON object, not {type(rec).__name__}")
    out = []
    if rec.get("schema") != COMPARISON_SCHEMA:
        out.append(f"schema is {rec.get('schema')!r}")
    plugin = rec.get("plugin") or {}
    if not isinstance(plugin.get("id"), str) or not isinstance(plugin.get("format"), str):
        out.append("names no plugin")
    cond = rec.get("conditions") or {}
    if not all(isinstance(cond.get(k), int) and cond.get(k) > 0 for k in ("rate", "quantum", "cycles", "soakS", "timeoutMs")):
        out.append("its conditions name no rate, quantum, cycles, soak or timeout")
    rows = rec.get("hosts")
    if not isinstance(rows, list) or not rows:
        out.append("holds no host row")
        return out
    seen = set()
    for h in rows:
        host = h.get("host")
        if host not in qualification_words(HOSTS_ITEM):
            out.append(f"a row of the unknown host {host!r}")
            continue
        if host in seen:
            out.append(f"{host}: two rows")
        seen.add(host)
        status = h.get("status")
        if status in ("skipped", "not-applicable"):
            if not h.get("reason"):
                out.append(f"{host}: {status} with no reason")
            continue
        if status != "ran":
            out.append(f"{host}: status {status!r}")
            continue
        checks = h.get("checks") or {}
        if not isinstance(h.get("runsClean"), bool):
            out.append(f"{host}: ran with no runsClean")
        for k in sorted(CHECKS | FIGURES):
            c = checks.get(k)
            allowed = CHECK_RESULTS if k in CHECKS else FIGURE_RESULTS
            if not isinstance(c, dict) or c.get("result") not in allowed:
                out.append(f"{host}: check {k} is {c.get('result') if isinstance(c, dict) else c!r}")
    assert all(isinstance(x, str) for x in out), out
    return out


def summary_problems(summary, set_name, host_class, records):
    """A shipped summary: publishable, of this set, of exactly these records, with both references run."""
    out = []
    if summary.get("schema") != SUMMARY_SCHEMA:
        out.append(f"schema is {summary.get('schema')!r}")
    if summary.get("set") != set_name or summary.get("hostClass") != host_class:
        out.append(f"names set {summary.get('set')!r} and host class {summary.get('hostClass')!r}, not its directory's")
    if summary.get("publishable") is not True:
        out.append(f"is not publishable ({'; '.join(m.get('host', '?') + ': ' + m.get('reason', '') for m in summary.get('missing') or []) or 'no --publish'})")
    if summary.get("records") != len(records):
        out.append(f"counts {summary.get('records')!r} records, the directory holds {len(records)}")
    hosts = {h.get("host"): h for h in summary.get("hosts") or []}
    for ref in REFERENCES:
        if (hosts.get(ref) or {}).get("status") != "ran":
            out.append(f"{ref} did not run: a comparison is measured against mod-host and jalv")
    for name, h in hosts.items():
        if h.get("status") == "ran" and not h.get("version"):
            out.append(f"{name}: ran with no version")
        plugins = h.get("plugins")
        for k in COUNTS:
            v = h.get(k)
            if not isinstance(v, int) or not isinstance(plugins, int) or v < 0 or v > plugins:
                out.append(f"{name}: {k} is {v!r} of {plugins!r} plugins")
        # the counts are the records': recount them, so a summary never says what its records do not
        rows = [r for rec in records for r in rec.get("hosts") or [] if r.get("host") == name and r.get("status") == "ran"]
        recount = {
            "plugins": len(rows),
            "runsClean": sum(1 for r in rows if r.get("runsClean") is True),
            "rtSafe": sum(1 for r in rows if ((r.get("checks") or {}).get("rtSafe") or {}).get("result") == "pass"),
            "crashes": sum(1 for r in rows if r.get("crash")),
        }
        for k, v in recount.items():
            if h.get(k) != v:
                out.append(f"{name}: {k} is {h.get(k)!r}, its records give {v}")
    return out


def check_set(path):
    """The problems of the record set at path, as plugin-qualify-sync reads it, and its number of records.
    PRE: path is a records/<host class>/<set>/ directory (a missing provenance is a problem, not a raise).
    POST: (problems, records): every problem one line naming the file and why, an empty list a set that passes; records
    the number of records the set holds (0 when its provenance cannot be read)."""
    assert isinstance(path, str) and path, "path names a set's directory"
    problems = []
    path = os.path.normpath(path)
    set_name = os.path.basename(path)
    host_class = os.path.basename(os.path.dirname(path))

    def bad(name, why):
        problems.append(f"{path}/{name}: {why}")

    try:
        with open(os.path.join(path, "provenance.json"), encoding="utf-8") as f:
            prov = json.load(f)
    except (OSError, ValueError) as e:
        bad("provenance.json", f"does not read ({e})")
        return problems, 0
    if prov.get("schema") != PROVENANCE_SCHEMA:
        bad("provenance.json", f"schema is {prov.get('schema')!r}, not {PROVENANCE_SCHEMA}")
    if prov.get("set") != set_name or prov.get("hostClass") != host_class:
        bad("provenance.json", f"names set {prov.get('set')!r} and host class {prov.get('hostClass')!r}, not its directory's")
    want = f"plugin-qualification-db-{host_class}-{set_name}"
    if (prov.get("package") or {}).get("name") != want:
        bad("provenance.json", f"names the package {(prov.get('package') or {}).get('name')!r}, not {want}")
    host = prov.get("hostProfile")
    if not isinstance(host, str) or not host:
        bad("provenance.json", "names no hostProfile")
    if host == CONSOLE_PROFILE:
        bad("provenance.json", f"is of the {CONSOLE_PROFILE} profile: the console key stays out until its desk run")
    if set_name.startswith("dry-"):
        bad("provenance.json", f"the set {set_name} is a dry run (dry-*): a dry run stays out")
    for src in (prov.get("sources") or {}):
        if DRY_BRANCH.search(str(src)):
            bad("provenance.json", f"its source {src!r} is a dry run's records branch: a dry run stays out")
    for key in ("clap_path", "lv2_path"):
        v = (prov.get("settings") or {}).get(key) if isinstance(prov.get("settings"), dict) else None
        if isinstance(v, str) and v.startswith(DRY_DIR):
            bad("provenance.json", f"its setting {key} {v} is a dry run's: a dry run stays out")
    if isinstance(host, str) and host and host not in qualification_words("QUALIFICATION_HOST_PROFILES"):
        bad("provenance.json", f"hostProfile {host!r} is not a word of QUALIFICATION_HOST_PROFILES")
    classes = qualification_words("QUALIFICATION_HOST_CLASSES")
    if host_class not in classes:
        bad("provenance.json", f"its host class {host_class!r} (the directory) is not a word of QUALIFICATION_HOST_CLASSES")
    set_class = (prov.get("settings") or {}).get("host_class")
    if set_class is not None and set_class not in classes:
        bad("provenance.json", f"settings.host_class {set_class!r} is not a word of QUALIFICATION_HOST_CLASSES")
    cell = set_cell(set_name)
    if cell is not None and cell not in grid_cells(prov.get("grid")):
        bad("provenance.json", f"its grid {prov.get('grid')!r} does not name {cell[0]}/{cell[1]}, the cell of the set's name")

    names = sorted(os.listdir(path))
    judged = set()
    records = 0
    without_verdict = 0
    comparisons = []
    for name in names:
        if name == "provenance.json" or name.endswith(PROBE):
            continue
        if name.endswith(PENDING):
            if name[: -len(PENDING)] + RECORD not in names:
                bad(name, "is the side file of no record beside it")
                continue
            try:
                with open(os.path.join(path, name), encoding="utf-8") as f:
                    side = json.load(f)
            except (OSError, ValueError) as e:
                bad(name, f"does not read ({e})")
                continue
            if not isinstance(side, dict) or not side or not set(side) <= set(PENDING_FIELDS):
                bad(name, f"is not an object of {', '.join(PENDING_FIELDS)} alone, the fields the store takes no column for yet")
            continue
        if name.endswith(COMPARISON):
            try:
                with open(os.path.join(path, name), encoding="utf-8") as f:
                    rec = json.load(f)
            except (OSError, ValueError) as e:
                bad(name, f"does not read ({e})")
                continue
            for why in comparison_problems(rec):
                bad(name, why)
            comparisons.append(rec)
            continue
        if name == SUMMARY:
            continue
        if not name.endswith(RECORD):
            bad(name, "is neither a record, a probe output nor the provenance")
            continue
        records += 1
        try:
            with open(os.path.join(path, name), encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError) as e:
            bad(name, f"does not read ({e})")
            continue
        if rec.get("schema") != RECORD_SCHEMA:
            bad(name, f"schema is {rec.get('schema')!r}")
        measured = sorted(record_cells(rec), key=str)
        if len(measured) > 1:
            bad(name, "multi-cell record: one set per cell since 2026-11-16 "
                      f"(it measured {', '.join(f'{r}/{q}' for r, q in measured)})")
        if cell is not None and cell not in record_cells(rec):
            cells = ", ".join(f"{r}/{q}" for r, q in sorted(record_cells(rec), key=str)) or "no cell"
            bad(name, f"measured {cells}, not {cell[0]}/{cell[1]}, the cell of the set's name")
        binary = rec.get("binary") or {}
        files = binary.get("files")
        if not isinstance(binary.get("path"), str) or not isinstance(files, list) or not files:
            bad(name, "names no binary with its files")
        elif any(isinstance(p, str) and p.startswith(DRY_DIR)
                 for p in [binary["path"]] + [x.get("path") for x in files if isinstance(x, dict)]):
            # before path-absolute: a dry run's record is refused as one, whatever form its path has
            bad(name, f"its binary is under {DRY_DIR}: a record of a dry run stays out")
        elif binary["path"].startswith("/"):
            bad(name, f"path-absolute: binary.path {binary['path']!r} is not relative to the item's install root (section 3.7)")
        elif any(not isinstance(x.get("path"), str) or len(str(x.get("sha256", ""))) != 64 for x in files):
            bad(name, "a file of its binary has no path or no SHA-256")
        else:
            for i, x in enumerate(files):
                if "pinDigest" in x and not pin_digest_ok(x):
                    bad(name, f"pindigest-shape: binary.files[{i}] ({x.get('path')!r}): a pinDigest is "
                              f'{{"scheme": "{ELF_LOAD}", "sha256": <64 hex>}} on a {FILE_WHOLE} entry (section 3.9)')
        if isinstance(host, str) and not any(v.get("host") == host for v in rec.get("verdicts") or []):
            without_verdict += 1
        probe = rec.get("probe") or {}
        pname = probe.get("file")
        if not isinstance(pname, str) or not pname.endswith(PROBE) or os.path.basename(pname) != pname:
            bad(name, f"names no probe output beside it ({pname!r})")
            continue
        judged.add(pname)
        try:
            with open(os.path.join(path, pname), "rb") as f:
                data = f.read()
        except OSError:
            bad(name, f"its probe output {pname} is missing")
            continue
        if probe.get("bytes") is not None and probe.get("bytes") != len(data):
            bad(pname, f"is {len(data)} bytes, the record says {probe.get('bytes')}")
        if hashlib.sha256(data).hexdigest() != probe.get("sha256"):
            bad(pname, "does not hash as its record says")
    for name in names:
        if name.endswith(PROBE) and name not in judged:
            bad(name, "is the probe output of no record")
    if SUMMARY in names:
        try:
            with open(os.path.join(path, SUMMARY), encoding="utf-8") as f:
                summary = json.load(f)
        except (OSError, ValueError) as e:
            bad(SUMMARY, f"does not read ({e})")
        else:
            for why in summary_problems(summary, set_name, host_class, comparisons):
                bad(SUMMARY, why)
    elif comparisons:
        bad(SUMMARY, f"is missing, and the set holds {len(comparisons)} comparison records")
    if comparisons:
        print(f"{path}: {len(comparisons)} comparison records")
    if records == 0:
        problems.append(f"{path}: holds no record")
    if without_verdict:
        print(f"{path}: {without_verdict} records hold no verdict for {host} and never apply under it")
    assert all(isinstance(p, str) for p in problems) and records >= 0, "problems are lines, records a count"
    return problems, records


def main(argv):
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "records")
    sets = argv or sorted(
        os.path.join(root, c, s)
        for c in os.listdir(root)
        for s in os.listdir(os.path.join(root, c))
        if os.path.isdir(os.path.join(root, c, s))
    )
    failed = False
    for s in sets:
        problems, records = check_set(s)
        for p in problems:
            print(p)
        failed = failed or bool(problems)
        print(f"{os.path.normpath(s)}: {records} records, {'FAILED' if problems else 'ok'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
