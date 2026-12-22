# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The store form of a record a device wrote with `plugin-qualify --out` (issue #17): what the base loads under
user_version 7, with nothing invented and nothing lost.

A `--out` record (plugin-qualify 0.25's buildQualificationRecord) is not the record the store takes. plugin-qualify's own
storedForm and its judge command make the store's record from it: `notMeasured` always present (`[]` when the run left
nothing out; `--out` writes it only when it is not empty) and `run` = {id: the probe output's run.id, steps: baseSteps}
(qualify-judge; qualify-isolated.ts baseSteps: scan ok, describe ok, probe <its outcome>, and rt-safety safe, unsafe or
not-measured when the probe ended ok). This module makes the same two, from the record and its probe output alone. A
record that already holds `run` or `notMeasured` keeps its own.

Three more things in a `--out` record the store refuses:
- `"package": null`: packageOwnerOf answers null for a binary no package owns, and the builder tests for undefined
  only. Null means absent: the field is left out.
- `package` (an object) and `resourceHints`: the store's record map holds no column for either today (the record
  table's pkg_* columns exist at user_version 7 and the writer does not fill them; the resource-hint words are not
  published). Each is moved, as the device wrote it, into <name>.pending.json beside the record, a JSON object of those
  fields alone, in the record's own text form; it waits there for the store to take it. Nothing else moves.

And in a set's provenance: `settings` holds only the words of QUALIFICATION_SYNC_SETTINGS (plugin-qualify-sync's setting
keys, the qualification domain's) and its `note`, a sentence. Any other key (the command line a run took as `tool`, a
`budget_s`) is no setting the store has a row for: it is dropped and named, never mapped to a word that means something
else.
"""
import copy
import importlib.util
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def _check_records():
    """tools/check-records.py as a module: the side file's name and fields, and the qualification domain's reader, are
    its (the one check every set passes), never a second list here.
    PRE: none. POST: the module, loaded once."""
    global _CR
    if _CR is None:
        spec = importlib.util.spec_from_file_location("check_records", os.path.join(HERE, "check-records.py"))
        _CR = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_CR)
    assert _CR is not None and hasattr(_CR, "PENDING_FIELDS")
    return _CR


_CR = None
RECORD = _check_records().RECORD
PENDING = _check_records().PENDING
# the record fields the store's record map holds no column for yet, in the order they are written to the side file
PENDING_FIELDS = _check_records().PENDING_FIELDS
# fields the store form adds to a --out record, derived from the record and its probe output
DERIVED = ("run", "notMeasured")
SETTINGS_ITEM = "QUALIFICATION_SYNC_SETTINGS"
NOTE = "note"
PROBE_OK = "probe.ok"
CONDITIONAL = "conditional"


def pending_name(record_name):
    """<name>.pending.json of the record file <name>.qualification.json.

    PRE: record_name ends in .qualification.json.
    POST: the side file's name, beside the record, ending in .pending.json."""
    assert isinstance(record_name, str) and record_name.endswith(RECORD), record_name
    out = record_name[: -len(RECORD)] + PENDING
    assert out.endswith(PENDING) and out != record_name
    return out


def run_steps(rec):
    """The steps plugin-qualify's baseSteps gives a record judged from its probe output (qualify-isolated.ts).

    PRE: rec is a record with measurements.grid, probe.outcome and verdicts.
    POST: a new list of {step, result}: scan, describe, probe and, when the probe ended ok, rt-safety."""
    assert isinstance(rec, dict) and isinstance(rec["measurements"]["grid"], list) and isinstance(rec["probe"]["outcome"], str)
    measured = any("rtSafety" in p for p in rec["measurements"]["grid"])
    steps = [{"step": "scan", "result": "ok"}, {"step": "describe", "result": "ok"},
             {"step": "probe", "result": rec["probe"]["outcome"]}]
    if rec["probe"]["outcome"] == PROBE_OK:
        unsafe = any(v.get("rating") == CONDITIONAL for v in rec["verdicts"])
        steps.append({"step": "rt-safety", "result": "not-measured" if not measured else "unsafe" if unsafe else "safe"})
    assert [s["step"] for s in steps[:3]] == ["scan", "describe", "probe"] and len(steps) in (3, 4)
    return steps


def store_form(rec, probe_output):
    """The record the store loads, and the fields that wait beside it.

    PRE: rec is a decoded record; probe_output the decoded probe output its probe.file names (its run.id is text).
    POST: (stored, pending), rec untouched: stored holds every field of rec but a null package and the PENDING_FIELDS,
    in rec's order, then run and notMeasured where rec had none; pending holds the PENDING_FIELDS rec carried, equal to
    rec's (an empty dict when it carried none)."""
    assert isinstance(rec, dict) and isinstance(probe_output, dict), "a record and its probe output"
    run_id = probe_output["run"]["id"]
    assert isinstance(run_id, str) and run_id, "the probe output names its run"
    pending = {k: copy.deepcopy(rec[k]) for k in PENDING_FIELDS if k in rec and rec[k] is not None}
    stored = {k: copy.deepcopy(v) for k, v in rec.items() if k not in PENDING_FIELDS}
    if "run" not in stored:
        stored["run"] = {"id": run_id, "steps": run_steps(rec)}
    if "notMeasured" not in stored:
        stored["notMeasured"] = []
    assert all(k not in stored for k in PENDING_FIELDS) and all(pending[k] == rec[k] for k in pending)
    assert all(stored[k] == rec[k] for k in rec if k not in PENDING_FIELDS) and set(stored) - set(rec) <= set(DERIVED)
    return stored, pending


def settings_of(settings, words):
    """A provenance's settings as the store takes them: its note and the keys that are words of the item.

    PRE: settings is a dict (a provenance's settings); words the words of QUALIFICATION_SYNC_SETTINGS.
    POST: (kept, dropped): kept a new dict of the note and the word keys, in settings' order; dropped the other keys,
    in order. settings untouched."""
    assert isinstance(settings, dict) and all(isinstance(w, str) for w in words)
    kept = {k: v for k, v in settings.items() if k == NOTE or k in words}
    dropped = [k for k in settings if k not in kept]
    assert len(kept) + len(dropped) == len(settings) and all(k == NOTE or k in words for k in kept)
    return kept, dropped


def provenance_form(prov, words):
    """A set's provenance with its settings as the store takes them (settings_of); no settings left: none at all.

    PRE: prov is a set's provenance (a dict); words those of QUALIFICATION_SYNC_SETTINGS.
    POST: (new, dropped): new a copy of prov whose settings, when any key is left, are the kept ones (else it has
    none), every other field prov's, in prov's order; dropped the keys left out. prov untouched."""
    assert isinstance(prov, dict)
    new = copy.deepcopy(prov)
    if "settings" not in prov:
        return new, []
    kept, dropped = settings_of(prov["settings"], words)
    if kept:
        new["settings"] = kept
    else:
        del new["settings"]
    assert all(new[k] == prov[k] for k in prov if k != "settings")
    return new, dropped


def sync_settings_words():
    """The words of QUALIFICATION_SYNC_SETTINGS, from the qualification domain as tools/check-records.py reads it
    (OMX_CONTRACT_PATH, then the installed contract directory): one reader of the domain, not a second.

    PRE: none.
    POST: a list of words; or the run ends (SystemExit) naming the domain or the item, as check-records does."""
    words = _check_records().qualification_words(SETTINGS_ITEM)
    assert isinstance(words, list) and all(isinstance(w, str) for w in words)
    return words
