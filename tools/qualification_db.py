# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The qualification store's record writer and exporter, one module (this repository's qualification store spec, sections
3, 5 and 6.1): a record to rows, rows back to a record, and `put` and `delete` of a record in a user or system layer.

One declarative description of a record (RECORD below) drives both directions, so a field is mapped in one place and the
writer and the exporter cannot disagree about it. It is the module `plugin-qualification-db-write` ships and the base
builder (tools/records-db.py) imports.

The module reads no environment variable and knows no list of words: the words come from the contract directory the
caller passes.
"""
import contextlib
import json
import os
import pwd
import re
import sqlite3
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# the DDL: beside the module when it is installed (plugin-qualification-db-schema's file is the one copy, the package
# links nothing else), in schema/ of a checkout
SCHEMA_SQL = os.path.join(HERE, "qualification.sql")
if not os.path.exists(SCHEMA_SQL):
    SCHEMA_SQL = os.path.join(ROOT, "schema", "qualification.sql")
# the migrations, <from>-to-<to>.sql: beside the DDL (plugin-qualification-db-schema's migrations/), in schema/ of a checkout
MIGRATIONS = os.path.join(os.path.dirname(SCHEMA_SQL), "migrations")
RECORD_SCHEMA = "plugin-qualify.qualification-record/1"
# how long a writer waits for the program that holds the layer, in seconds: src/pqdb_write.c's BUSY_MS, held equal by
# tools/test_qualification_db_write.py (spec section 6.1)
BUSY_S = 5.0


class Refusal(Exception):
    """A refusal by name: the name is the first thing the command prints."""

    def __init__(self, name, message):
        super().__init__(f"{name}: {message}")
        self.name = name
        self.message = message


def schema_version(schema=None):
    """PQDB_SCHEMA_VERSION, as the DDL's header gives it ("The qualification store, user_version N"): the DDL is the one
    place the writer reads it from, and tools/test_qualification_db_write.py holds it equal to the reader's header."""
    path = schema or SCHEMA_SQL
    try:
        with open(path, encoding="utf-8") as f:
            m = re.search(r"^-- The qualification store, user_version (\d+)", f.read(), re.M)
    except OSError as e:
        raise Refusal("schema-unreadable", f"{path}: {e}") from e
    if not m:
        raise Refusal("schema-version", f"{path} names no user_version in its header")
    return int(m.group(1))


# ---------------------------------------------------------------------------------------------------------------------
# The description of a record: nodes. A node says how one JSON value maps to rows and back.
# ---------------------------------------------------------------------------------------------------------------------
ABSENT = object()


# the schemes of a file's digest (spec section 3.8; plugin-db's pin.h PHD_PIN_FILE_SCHEME_*): every digest of a record
# that names none, and of a quick check's files, is the whole file's
FILE_SCHEME_WHOLE = "file/1"
FILE_SCHEME_ELF_LOAD = "elf-load/1"
# a scheme is no domain word (a word holds no slash): the writer holds the set, the DDL only its shape (spec 3.8)
FILE_SCHEMES = (FILE_SCHEME_ELF_LOAD, FILE_SCHEME_WHOLE)


class Leaf:
    """`nullable`: a JSON null is a value (stored as NULL, exported as null), as the measured and adjusted verdicts of a
    history block are; any other leaf is absent when NULL."""

    def __init__(self, table, col, kind="text", req=False, nullable=False, default=None, schemes=None):
        self.table, self.col, self.kind, self.req, self.nullable = table, col, kind, req, nullable
        # `schemes`: the names a column of pin.h's schemes may hold (spec 3.8), refused by name otherwise
        self.schemes = schemes
        # `default`: the column's DDL default; a record that leaves the field out is stored at it, and a row at it is
        # exported without the field, so a record of before (binary.files[] with no scheme: file/1) reads back as it was
        self.default = default


class Present:
    """A field whose presence is stored (1), not its text: binary.unpinnable, a sentence."""

    def __init__(self, table, col):
        self.table, self.col, self.req = table, col, False


class Sentence:
    """Prose for a person: not stored, and not exported."""
    req = False


class Obj:
    """An object of named fields. `anchor` (table, column): the object is exported when that column holds a value, whatever
    its fields hold. `nullable`: a JSON null says what an absent object says, its columns stay NULL and it is exported absent
    (the package of a binary no package owns)."""

    def __init__(self, fields, req=False, anchor=None, nullable=False):
        """PRE: fields a dict of name -> node; anchor None or (table, column); not both req and nullable.
        POST: the node holds the four as given."""
        assert not (req and nullable), "a required object is never null"
        self.fields, self.req, self.anchor, self.nullable = fields, req, anchor, nullable
        assert self.nullable is nullable and not (self.req and self.nullable), self.fields


class Arr:
    """An array of rows of `table`, linked to the enclosing row by `by` ([(child column, parent column)]). `always`
    is the section 3.3 rule: present (maybe empty) with its parent, against present only with rows. `single` is one
    row, found by `const` (the tiers). `flag` (table, column) stores the list's presence as 1, so an empty list is data
    (hostExtensions); such a list is not required by the node: the caller says for which records it is."""

    def __init__(self, table, item, by=(("record_id", "record_id"),), always=False, ord=True, const=None, single=False,
                 flag=None):
        self.table, self.item, self.by, self.always, self.ord = table, item, tuple(by), always or bool(flag), ord
        self.const, self.single, self.flag = const or {}, single, flag
        self.req = always


class Map:
    """An object of named values: rows of (name, number | word) or (name, value). `named` maps a name the map can hold
    that is no value of its rows to a node of its own (a Leaf, a Sentence): the adapter pass's content, a name list,
    and its problem, prose (section 9, ruling 12). Exported after the rows, in the order of `named`."""

    def __init__(self, table, by=(("record_id", "record_id"),), always=False, flag=None, kind="param", cols=("name", "version"),
                 const=None, named=None):
        self.table, self.by, self.always, self.flag, self.kind, self.cols = table, tuple(by), always, flag, kind, cols
        self.const = const or {}
        self.named = named or {}
        self.req = always


def L(table, col, kind="text", req=True):
    return Leaf(table, col, kind, req)


def O(table, col, kind="text"):
    return Leaf(table, col, kind, False)


def _reasons(parent_col):
    by = (("record_id", "record_id"), (parent_col, "ord"))
    return Arr("reason", Obj({
        "dimension": L("reason", "dimension"),
        "rating": L("reason", "rating"),
        "code": L("reason", "code"),
        "params": Map("reason_param", by=(("reason_id", "reason_id"),), always=True),
    }), by=by, always=True)


def _tier(name):
    return Arr("tier", Obj({
        "host": L("tier", "host"),
        "measured": L("tier", "measured", "bool"),
        "qualified": L("tier", "qualified", "bool"),
        "rating": L("tier", "rating"),
        "deciding": O("tier", "deciding"),
        "runsAlone": O("tier", "runs_alone", "bool"),
    }), ord=False, const={"tier": name}, single=True)


def _cell():
    c = "cell"
    return Obj({
        "rate": L(c, "rate", "int"),
        "quantum": L(c, "quantum", "int"),
        "outcome": L(c, "outcome"),
        "latencyMs": O(c, "latency_ms", "real"),
        "latency": Obj({
            "declaredFrames": O(c, "latency_declared_frames", "int"),
            "measuredFrames": O(c, "latency_measured_frames", "int"),
            "code": O(c, "latency_code"),
            "unmeasuredReason": O(c, "latency_unmeasured_reason"),
        }),
        "cost": Obj({
            "median": O(c, "cost_median", "real"),
            "percentile": Obj({"p": O(c, "cost_percentile_p", "int"), "value": O(c, "cost_percentile_value", "real")}),
            "blocks": O(c, "cost_blocks", "int"),
            "warmupBlocks": O(c, "cost_warmup_blocks", "int"),
            "voices": Obj({
                "basis": O(c, "voices_basis"),
                "capacity": O(c, "voices_capacity", "int"),
                "held": O(c, "voices_held", "int"),
            }),
            "voiceCurve": Arr("cell_voice_point", Obj({
                "held": L("cell_voice_point", "held", "int"),
                "median": L("cell_voice_point", "median", "real"),
                "percentile": Obj({"p": L("cell_voice_point", "percentile_p", "int"),
                                   "value": L("cell_voice_point", "percentile_value", "real")}, req=True),
            }), by=(("record_id", "record_id"), ("cell_ord", "ord"))),
        }),
        "memory": Obj({
            "afterInstantiateKb": O(c, "mem_after_instantiate_kb", "int"),
            "afterActivateKb": O(c, "mem_after_activate_kb", "int"),
            "atRestKb": O(c, "mem_at_rest_kb", "int"),
            "secondInstanceKb": O(c, "mem_second_instance_kb", "int"),
            "firstInstanceKb": O(c, "mem_first_instance_kb", "int"),
            "perInstanceKb": O(c, "mem_per_instance_kb", "int"),
            "notesHeldKb": O(c, "mem_notes_held_kb", "int"),
            "basis": O(c, "mem_basis"),
            "unmeasuredReason": O(c, "mem_unmeasured_reason"),
            "unmeasuredDetail": Sentence(),
        }),
        "memoryLimit": Obj({
            "bytes": O(c, "mem_limit_bytes", "int"),
            "mechanism": O(c, "mem_limit_mechanism"),
        }),
        "rtSafety": Obj({
            "interposer": L(c, "rt_interposer", "bool"),
            "swept": L(c, "rt_swept", "bool"),
            "sweepApplicable": L(c, "rt_sweep_applicable", "bool"),
            "blocks": L(c, "rt_blocks", "int"),
            # all three or none (the DDL's CHECK): a cell whose sweep did not count carries none
            "allocations": O(c, "rt_allocations", "int"),
            "locks": O(c, "rt_locks", "int"),
            "syscalls": O(c, "rt_syscalls", "int"),
            "threadViolations": O(c, "rt_thread_violations", "int"),
            "processErrors": O(c, "rt_process_errors", "int"),
            "ownThreads": O(c, "rt_own_threads", "int"),
            "otherThreads": Obj({
                "allocations": O(c, "rt_other_allocations", "int"),
                "locks": O(c, "rt_other_locks", "int"),
                "syscalls": O(c, "rt_other_syscalls", "int"),
            }),
            "events": Arr("cell_event", Leaf("cell_event", "event", "text", True),
                          by=(("record_id", "record_id"), ("cell_ord", "ord")), flag=(c, "rt_events")),
        }, anchor=("cell", "rt_interposer")),
        "noteSweep": Obj({
            "applicable": O(c, "note_sweep_applicable", "bool"),
            "dialect": O(c, "note_sweep_dialect"),
            "allocations": O(c, "note_sweep_allocations", "int"),
            "locks": O(c, "note_sweep_locks", "int"),
            "syscalls": O(c, "note_sweep_syscalls", "int"),
        }),
    })


def _record():
    """The map of a record's fields to its columns (spec section 3.5), the crash block (section 3.12) among them.

    PRE: none.
    POST: an Obj whose fields are the record's top-level keys, schema, plugin and binary required."""
    r = "record"
    out = Obj({
        "schema": L(r, "schema"),
        "plugin": Obj({"format": L("plugin", "format"), "id": L("plugin", "uri"), "name": O(r, "plugin_name")}, req=True),
        "binary": Obj({
            "path": L(r, "binary_path"),
            "sha256": L("plugin", "sha256"),
            "files": Arr("record_file", Obj({"path": L("record_file", "path"), "sha256": L("record_file", "sha256"),
                                             # the scheme sha256 was taken in (spec section 3.8), file/1 when left out
                                             "scheme": Leaf("record_file", "scheme", default=FILE_SCHEME_WHOLE,
                                                                   schemes=FILE_SCHEMES)}), always=True),
            "layout": Obj({"scheme": L(r, "layout_scheme"), "sha256": L(r, "layout_sha256")}),
            "unpinnable": Present(r, "unpinnable"),
        }, req=True),
        "hostExtensions": Arr("record_extension", Leaf("record_extension", "extension", "text", True),
                              flag=(r, "host_extensions")),
        # the package that owned the binary: a part its manager does not state is null, never guessed
        "package": Obj({
            "format": L(r, "pkg_format"), "name": L(r, "pkg_name"), "version": L(r, "pkg_version"),
            "release": Leaf(r, "pkg_release", req=True, nullable=True),
            "distro": Leaf(r, "pkg_distro", req=True, nullable=True),
            "arch": Leaf(r, "pkg_arch", req=True, nullable=True),
        }, anchor=(r, "pkg_format"), nullable=True),
        "testedVersion": O(r, "tested_version"),
        "measuredAt": L(r, "measured_at"),
        "latencyLineMs": O(r, "latency_line_ms", "real"),
        "rules": O(r, "rules"),
        "history": Arr("record_history", Obj({
            "hostClass": L("record_history", "host_class"),
            "file": L("record_history", "file"),
            "at": L("record_history", "at"),
            "key": Obj({"uri": L("record_history", "key_uri"), "digest": L("record_history", "key_digest")}),
            "found": L("record_history", "found", "bool"),
            "windows": Obj({"solo": L("record_history", "windows_solo", "int"), "grouped": L("record_history", "windows_grouped", "int")}),
            "summary": Obj({"crashed": L("record_history", "summary_crashed", "bool"),
                            "raisesXruns": L("record_history", "summary_raises_xruns", "bool")}),
            "unknownKeys": Map("history_unknown_key", by=(("record_id", "record_id"), ("history_ord", "ord")),
                               flag=("record_history", "unknown_keys"), kind="text", cols=("name", "value")),
            "verdicts": Arr("history_verdict", Obj({
                "host": L("history_verdict", "host"),
                "measured": Leaf("history_verdict", "measured", "text", True, True),
                "adjusted": Leaf("history_verdict", "adjusted", "text", True, True),
                "move": L("history_verdict", "move"),
                "reason": L("history_verdict", "reason"),
                "blockedBy": Arr("history_blocked", Leaf("history_blocked", "code", "text", True),
                                 by=(("record_id", "record_id"), ("history_ord", "history_ord"), ("verdict_ord", "ord")),
                                 flag=("history_verdict", "blocked_by")),
            }), by=(("record_id", "record_id"), ("history_ord", "ord")), always=True),
        })),
        "run": Obj({
            "id": L(r, "run_id"),
            "steps": Arr("run_step", Obj({
                "step": L("run_step", "step"),
                "result": L("run_step", "result"),
                "code": O("run_step", "code"),
                "detail": Sentence(),
                "figures": Obj({
                    "cpuPercent": O("run_step", "cpu_percent", "real"),
                    "latencyFrames": O("run_step", "latency_frames", "int"),
                    "midiInputsLinked": O("run_step", "midi_inputs_linked", "int"),
                    "xruns": O("run_step", "xruns", "int"),
                }),
                "pool": Obj({
                    "allocationsOn": O("run_step", "pool_allocations_on", "int"),
                    "locksOn": O("run_step", "pool_locks_on", "int"),
                    "syscallsOn": O("run_step", "pool_syscalls_on", "int"),
                    "tasksOnHelpers": O("run_step", "pool_tasks_on_helpers", "int"),
                    "dspLoadOff": O("run_step", "pool_dsp_load_off", "real"),
                    "dspLoadOn": O("run_step", "pool_dsp_load_on", "real"),
                    "xrunsOff": O("run_step", "pool_xruns_off", "int"),
                    "xrunsOn": O("run_step", "pool_xruns_on", "int"),
                }),
            }), always=True),
        }, req=True),
        "tool": Obj({
            "runner": L(r, "tool_runner"), "child": L(r, "tool_child"), "interposer": O(r, "tool_interposer"),
        }, req=True),
        # section 3.12: a crash, as the record that verifies it (the call sequence is a sentence)
        "crash": Obj({
            "step": O(r, "crash_step"),
            "rate": O(r, "crash_rate", "int"),
            "fromRate": O(r, "crash_from_rate", "int"),
            "quantum": O(r, "crash_quantum", "int"),
            "signal": O(r, "crash_signal"),
            "detail": Sentence(),
            "reproducer": O(r, "crash_reproducer"),
            "log": Obj({"file": L(r, "crash_log_file"), "sha256": L(r, "crash_log_sha256")}),
        }),
        "probe": Obj({
            "file": L(r, "probe_file"),
            "sha256": L(r, "probe_sha256"),
            "bytes": L(r, "probe_bytes", "int"),
            "protocol": Obj({"name": L(r, "probe_protocol"), "version": L(r, "probe_protocol_version", "int")}, req=True),
            "reason": L(r, "probe_reason"),
            "outcome": L(r, "probe_outcome"),
            "complete": L(r, "probe_complete", "bool"),
            "meetsProtocol": L(r, "probe_meets_protocol", "bool"),
            "load": Obj({"loadavg1": L(r, "probe_loadavg1", "real"), "cores": L(r, "probe_cores", "int")}, req=True),
            "machineClass": Obj({
                "arch": L(r, "mc_arch"), "family": L(r, "mc_family"), "coreBand": L(r, "mc_core_band"),
                "clockBand": L(r, "mc_clock_band"), "preemptRt": L(r, "mc_preempt_rt", "bool"),
                "cstatesLimited": L(r, "mc_cstates_limited", "bool"),
            }, req=True),
            "ends": Arr("probe_end", Obj({
                "step": L("probe_end", "step"),
                "outcome": L("probe_end", "outcome"),
                "exitStatus": O("probe_end", "exit_status", "int"),
                "signal": O("probe_end", "signal"),
            })),
        }, req=True),
        "verdicts": Arr("verdict", Obj({
            "host": L("verdict", "host"),
            "measured": L("verdict", "measured", "bool"),
            "rating": L("verdict", "rating"),
            "qualified": L("verdict", "qualified", "bool"),
            "hosting": L("verdict", "hosting"),
            "arm": L("verdict", "arm"),
            "deciding": O("verdict", "deciding"),
            "reasons": _reasons("verdict_ord"),
        }), always=True),
        "cost": Arr("cost_entry", Obj({
            "host": L("cost_entry", "host"),
            "rate": L("cost_entry", "rate", "int"),
            "quantum": L("cost_entry", "quantum", "int"),
            "voices": Obj({
                "basis": O("cost_entry", "voices_basis"),
                "capacity": O("cost_entry", "voices_capacity", "int"),
                "held": O("cost_entry", "voices_held", "int"),
            }),
            "reasons": _reasons("cost_ord"),
        }), always=True),
        "tiers": Obj({
            "inProcess": _tier("inProcess"),
            "isolated": _tier("isolated"),
            "offeredOn": Arr("tier_offered", Leaf("tier_offered", "tier", "text", True), always=True),
            "dimmed": Sentence(),
        }, req=True),
        "measurements": Obj({
            "grid": Arr("cell", _cell(), always=True),
            "unmeasured": Arr("unmeasured", Obj({
                "dimension": L("unmeasured", "dimension"),
                "code": L("unmeasured", "code"),
                "rate": L("unmeasured", "rate", "int"),
                "quantum": L("unmeasured", "quantum", "int"),
                "detail": Sentence(),
            })),
            "behaviour": Obj({
                "lifecycle": Obj({
                    "cycles": L(r, "lifecycle_cycles", "int"), "failed": L(r, "lifecycle_failed", "int"),
                    "instantiated": L(r, "lifecycle_instantiated", "int"),
                }, req=True),
                "threads": Obj({
                    "before": L(r, "threads_before", "int"),
                    "afterFirstInstantiate": L(r, "threads_after_first_instantiate", "int"),
                    "afterAllFreed": L(r, "threads_after_all_freed", "int"),
                }, req=True),
                "features": Obj({
                    "required": Arr("feature_required", Leaf("feature_required", "feature", "text", True), always=True),
                }, req=True),
            }, anchor=(r, "lifecycle_cycles")),
        }, req=True),
        "notMeasured": Arr("not_measured", Obj({
            "dimension": L("not_measured", "dimension"), "code": L("not_measured", "code"),
        }), always=True),
        "adapter": Obj({
            "admitted": L(r, "adapter_admitted", "bool"),
            "host": L(r, "adapter_host"),
            "measured": L(r, "adapter_measured", "bool"),
            "code": O(r, "adapter_code"),
            "measuredAt": O(r, "adapter_measured_at"),
            "versions": Map("record_version", kind="text", cols=("name", "version"), const={"rejudged": 0}),
            "params": Map("adapter_param", flag=(r, "adapter_params"), named={
                "content": O(r, "adapter_content"), "loaded": O(r, "adapter_loaded"), "refused": O(r, "adapter_refused"),
                "problem": Sentence()}),
            "cells": Arr("adapter_cell", Obj({
                "rate": L("adapter_cell", "rate", "int"),
                "quantum": L("adapter_cell", "quantum", "int"),
                "admitted": L("adapter_cell", "admitted", "bool"),
                "measured": L("adapter_cell", "measured", "bool"),
                "code": O("adapter_cell", "code"),
                "params": Map("adapter_cell_param", by=(("record_id", "record_id"), ("ord", "ord")),
                              flag=("adapter_cell", "params")),
            })),
        }, anchor=(r, "adapter_admitted")),
        "memoryRun": Obj({
            "measuredAt": L(r, "memory_run_measured_at"),
            "runId": L(r, "memory_run_id"),
            "tool": Obj({"runner": L(r, "memory_run_runner"), "child": L(r, "memory_run_child")}, req=True),
            "cells": Arr("memory_run_cell", Obj({
                "rate": L("memory_run_cell", "rate", "int"),
                "quantum": L("memory_run_cell", "quantum", "int"),
                "outcome": L("memory_run_cell", "outcome"),
                "memoryLimit": Obj({
                    "bytes": O("memory_run_cell", "mem_limit_bytes", "int"),
                    "mechanism": O("memory_run_cell", "mem_limit_mechanism"),
                }),
            }), always=True),
        }, anchor=(r, "memory_run_measured_at")),
        "rejudged": Obj({
            "at": L(r, "rejudged_at"),
            "by": L(r, "rejudged_by"),
            "figures": Obj({
                "measuredAt": L(r, "rejudged_measured_at"),
                "runId": L(r, "rejudged_run_id"),
                "tool": Obj({
                    "runner": L(r, "rejudged_runner"), "child": L(r, "rejudged_child"),
                    "interposer": O(r, "rejudged_interposer"),
                }, req=True),
                "adapter": Obj({
                    "measuredAt": L(r, "rejudged_adapter_measured_at"),
                    "versions": Map("record_version", kind="text", cols=("name", "version"), const={"rejudged": 1}),
                }),
                "memory": Obj({
                    "measuredAt": L(r, "rejudged_memory_measured_at"),
                    "tool": Obj({"runner": L(r, "rejudged_memory_runner"), "child": L(r, "rejudged_memory_child")}, req=True),
                }),
            }, req=True),
            "owes": Arr("rejudged_owe", Obj({
                "code": L("rejudged_owe", "code"), "measurement": L("rejudged_owe", "measurement"),
            })),
        }, anchor=(r, "rejudged_at")),
    }, req=True)
    assert all(out.fields[k].req for k in ("schema", "plugin", "binary")), "schema, plugin and binary are required"
    return out


RECORD = _record()


# ---------------------------------------------------------------------------------------------------------------------
# Words: the owner items of each word column (section 3.4). The item names are the table's; the words are the domains'.
# ---------------------------------------------------------------------------------------------------------------------
_ADAPTER_PARTS = [("qualification", "QUALIFICATION_ADAPTER_HOSTS"), ("qualification", "QUALIFICATION_ADAPTER_CODE_KINDS"),
                  ("probe", "PROBE_SIGNALS")]
# the word columns: schema/word-columns.tsv, beside the DDL (plugin-qualification-db-schema's file when installed), the
# one declaration the C writer compiles in too
WORD_COLUMNS = os.path.join(os.path.dirname(SCHEMA_SQL), "word-columns.tsv")


def load_word_columns(path=None):
    """{(table, column): [(domain, item)]} of the word columns' declaration, in its order (section 3.4).

    PRE: path None (the declaration beside the DDL) or a file's path.
    POST: every (table, column) once, each with at least one (domain, item); or Refusal schema-unreadable."""
    assert path is None or isinstance(path, (str, os.PathLike)), path
    path = path or WORD_COLUMNS
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                line = line.rstrip("\n")
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) != 3 or (parts[0], parts[1]) in out or not parts[2]:
                    raise Refusal("schema-unreadable", f"{path}:{n}: not <table> TAB <column> TAB <domain>:<ITEM> ..., once each")
                items = []
                for ref in parts[2].split(" "):
                    dom, colon, item = ref.partition(":")
                    if not colon or not dom or not item:
                        raise Refusal("schema-unreadable", f"{path}:{n}: {ref!r} is not <domain>:<ITEM>")
                    items.append((dom, item))
                out[(parts[0], parts[1])] = items
    except OSError as e:
        raise Refusal("schema-unreadable", f"{path}: {e}") from e
    assert all(items for items in out.values())
    return out


WORDS = load_word_columns()
# the domains the words come from: every one the word columns name, each a domain document
# (<contractdir>/<domain>/<domain>.json, at its info.version). `hosting` is omx-clap's domain (omx-clap-core's
# contract.d/hosting, shipped by omx-clap-contract since 0.35.0): its items HOSTING_<group>_CODES hold the hosting.* words
# as each one's const, as every other domain does. The contract package omx-clap (<contractdir>/omx-clap/, its
# data/hosting.json of items of kind codes, which held them before) is no source of words, and nothing falls back to it.
DOMAINS = tuple(dict.fromkeys(d for items in WORDS.values() for d, _ in items))
DOCUMENT_DOMAINS = DOMAINS
_ADAPTER_COLUMNS = {(t, c) for (t, c), items in WORDS.items() if _ADAPTER_PARTS[0] in items and _ADAPTER_PARTS[1] in items}


class Domains:
    """The domain documents of a contract directory, validated; items resolved to their words."""

    def __init__(self, contract_dir):
        """Read every domain document of DOCUMENT_DOMAINS from contract_dir: its version, each item's words and each word's x-param.

        PRE: contract_dir is a path or None.
        POST: version holds every domain of DOCUMENT_DOMAINS, items and params every item of each; or Refusal
        contract.dir.absent, contract.domain.absent or contract.domain.invalid."""
        assert contract_dir is None or isinstance(contract_dir, (str, os.PathLike)), contract_dir
        if not contract_dir or not os.path.isdir(contract_dir):
            raise Refusal("contract.dir.absent", f"{contract_dir}: no such contract directory")
        import jsonschema
        self.version, self.items, self.params = {}, {}, {}
        for dom in DOCUMENT_DOMAINS:
            path = os.path.join(contract_dir, dom, dom + ".json")
            if not os.path.isfile(path):
                raise Refusal("contract.domain.absent", f"{path}: the {dom} domain is not in the contract directory")
            try:
                with open(path, encoding="utf-8") as f:
                    doc = json.load(f)
                jsonschema.Draft202012Validator.check_schema(doc)
                self.version[dom] = doc["info"]["version"]
                schemas = doc["components"]["schemas"]
            except (OSError, ValueError, KeyError, jsonschema.SchemaError) as e:
                raise Refusal("contract.domain.invalid", f"{path}: {e}") from e
            for name, item in schemas.items():
                self.items[(dom, name)] = [o["const"] for o in item.get("oneOf", []) if "const" in o]
                # what each word takes as its parameter (W4, owner ruling 2026-12-21): its x-param, read, never a list here
                self.params[(dom, name)] = {o["const"]: o["x-param"] for o in item.get("oneOf", []) if "const" in o and "x-param" in o}
        assert set(self.version) == set(DOCUMENT_DOMAINS), "Domains: every document domain read"

    def resolve(self, column_items):
        """[(domain, item)] of a column, the hosting pattern expanded; refused when an item is not in its domain."""
        out = []
        for dom, item in column_items:
            if "*" in item:
                rx = re.compile("^" + item.replace("*", ".*") + "$")
                found = sorted(n for (d, n) in self.items if d == dom and rx.match(n))
                if not found:
                    raise Refusal("contract.item.absent", f"the {dom} domain holds no item {item}")
                out += [(dom, n) for n in found]
            else:
                if (dom, item) not in self.items:
                    raise Refusal("contract.item.absent", f"the {dom} domain holds no item {item}")
                out.append((dom, item))
        return out


class Checker:
    def __init__(self, domains):
        self.domains = domains
        self.sets = {}
        for key, column_items in WORDS.items():
            resolved = domains.resolve(column_items)
            self.sets[key] = {(d, n): set(domains.items[(d, n)]) for d, n in resolved}

    def rows(self):
        out = set()
        for (tbl, col), s in self.sets.items():
            for d, n in s:
                out.add((tbl, col, d, n))
        return sorted(out)

    def ok(self, table, col, word):
        s = self.sets[(table, col)]
        if any(word in words for words in s.values()):
            return True
        if (table, col) in _ADAPTER_COLUMNS:
            return self._adapter_code(s, word)
        return False

    def _adapter_code(self, s, word):
        """Whether word is <host>.<kind> or <host>.<kind>-<parameter>, the parameter the one the kind's x-param states:
        an integer for { type: integer }, a word of the words item a { $ref } names (QUALIFICATION_ADAPTER_CODE_KINDS of
        the qualification domain; W4). A kind with no x-param takes none.
        PRE: s is a column's word sets by (domain, item), as Checker builds them.
        POST: True only for a host of QUALIFICATION_ADAPTER_HOSTS and a kind of QUALIFICATION_ADAPTER_CODE_KINDS."""
        assert isinstance(s, dict), "_adapter_code: s is a column's word sets"
        host, dot, rest = word.partition(".")
        if not dot or not any(host in w for (d, n), w in s.items() if n == "QUALIFICATION_ADAPTER_HOSTS"):
            return False
        kinds = {}
        for (d, n), w in s.items():
            if n == "QUALIFICATION_ADAPTER_CODE_KINDS":
                params = self.domains.params.get((d, n), {})
                for k in w:
                    kinds[k] = params.get(k)
        ok, matched = False, None
        for kind, param in kinds.items():
            if rest == kind:
                ok = param is None
            elif rest.startswith(kind + "-") and param is not None:
                value = rest[len(kind) + 1:]
                if param.get("type") == "integer":
                    ok = value.isdigit() and value.isascii()
                elif "$ref" in param:
                    item = param["$ref"].rsplit("/", 1)[-1]
                    ok = any(value in w for (d, n), w in s.items() if n == item)
            if ok:
                matched = kind
                break
        assert not ok or (matched in kinds and (rest == matched or rest.startswith(matched + "-"))), "_adapter_code: a word it admits names a kind of the domain"
        return ok

    def describe(self, table, col):
        return ", ".join(sorted(n for d, n in self.sets[(table, col)]))


# ---------------------------------------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------------------------------------
class Row:
    def __init__(self, table, cols, links=()):
        self.table, self.cols, self.links, self.kids = table, cols, links, []


class Scope:
    def __init__(self, rows):
        self.rows = rows  # table -> cols dict (the scalar leaves written into the row of that table)
        self.kids = []


def _type_ok(kind, v):
    if kind == "bool":
        return isinstance(v, bool)
    if kind == "int":
        return isinstance(v, int) and not isinstance(v, bool)
    if kind == "real":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return isinstance(v, str)


class Emitter:
    """Turns one JSON value into a tree of Rows, refusing by name; `fname` is what a refusal names."""

    def __init__(self, checker, fname):
        self.checker, self.fname = checker, fname

    def refuse(self, name, path, msg):
        raise Refusal(name, f"{self.fname}: {path or '(root)'}: {msg}")

    def leaf(self, node, v, scope, path):
        if isinstance(node, Sentence):
            return
        if isinstance(node, Present):
            if not isinstance(v, str) or not v:
                self.refuse("field-type", path, "expected non-empty text")
            scope.rows[node.table][node.col] = 1
            return
        if v is None and node.nullable:
            scope.rows[node.table][node.col] = None
            return
        if not _type_ok(node.kind, v):
            self.refuse("field-type", path, f"expected {node.kind}, got {json.dumps(v)}")
        if node.schemes is not None and v not in node.schemes:
            self.refuse("file-scheme-unknown", path, f"{v!r} is no scheme of plugin-db's pin.h: {', '.join(node.schemes)}")
        if (node.table, node.col) in WORDS and not self.checker.ok(node.table, node.col, v):
            self.refuse("word-unknown", path, f"{v!r} is no word of {self.checker.describe(node.table, node.col)}")
        scope.rows[node.table][node.col] = int(v) if node.kind == "bool" else v

    def emit(self, node, v, scope, path):
        if isinstance(node, Obj):
            return self.obj(node, v, scope, path)
        if isinstance(node, Arr):
            return self.one(node, v, scope, path) if node.single else self.arr(node, v, scope, path)
        if isinstance(node, Map):
            return self.map(node, v, scope, path)
        return self.leaf(node, v, scope, path)

    def obj(self, node, v, scope, path, extra=()):
        """One object of named fields into the rows of its scope.

        PRE: node an Obj; path the object's place in the record; extra the names the caller stores itself.
        POST: every mapped field of v is stored, or v is None and node nullable and no row changed; Refusal by name for
        no object, an empty one, a field no column holds and a required field that is absent."""
        assert isinstance(node, Obj), node
        if v is None and node.nullable:
            return
        if not isinstance(v, dict):
            self.refuse("field-type", path, "expected an object")
        if not v:
            self.refuse("empty-object", path, "an empty object is refused")
        for k in v:
            if k not in node.fields and k not in extra:
                self.refuse("field-unmapped", f"{path}.{k}" if path else k, "no column holds this field")
        for k, child in node.fields.items():
            if k in v:
                self.emit(child, v[k], scope, f"{path}.{k}" if path else k)
            else:
                if child.req:
                    self.refuse("field-absent", f"{path}.{k}" if path else k, "a required field is absent")
                if isinstance(child, Map) and child.flag:
                    scope.rows[child.flag[0]][child.flag[1]] = 0
        assert all(k in v for k, child in node.fields.items() if child.req), path

    def arr(self, node, v, scope, path):
        if not isinstance(v, list):
            self.refuse("field-type", path, "expected an array")
        if node.flag:
            scope.rows[node.flag[0]][node.flag[1]] = 1
        if not v and not node.always:
            self.refuse("array-empty", path, "a present empty array is refused: this array is present only with rows")
        for i, el in enumerate(v):
            self.row(node, el, scope, f"{path}[{i}]", i)

    def row(self, node, el, scope, path, ord):
        cols = dict(node.const)
        if node.ord:
            cols["ord"] = ord
        child = Scope({node.table: cols})
        if isinstance(node.item, Obj):
            self.obj(node.item, el, child, path)
        else:
            self.leaf(node.item, el, child, path)
        r = Row(node.table, cols, node.by)
        r.kids = child.kids
        scope.kids.append(r)

    def one(self, node, v, scope, path):
        cols = dict(node.const)
        child = Scope({node.table: cols})
        self.obj(node.item, v, child, path)
        r = Row(node.table, cols, node.by)
        r.kids = child.kids
        scope.kids.append(r)

    def map(self, node, v, scope, path):
        if not isinstance(v, dict):
            self.refuse("field-type", path, "expected an object")
        if not v and not node.always and not node.flag:
            self.refuse("empty-object", path, "an empty object is refused")
        if node.flag:
            scope.rows[node.flag[0]][node.flag[1]] = 1
        for name, val in v.items():
            p = f"{path}.{name}"
            if name in node.named:
                self.emit(node.named[name], val, scope, p)
                continue
            cols = dict(node.const)
            if node.kind == "param":
                cols["name"] = name
                if (node.table, "name") in WORDS and not self.checker.ok(node.table, "name", name):
                    self.refuse("word-unknown", p, f"{name!r} is no word of {self.checker.describe(node.table, 'name')}")
                if isinstance(val, bool) or val is None:
                    self.refuse("field-type", p, "a param is a number or a word")
                if isinstance(val, (int, float)):
                    cols["number"] = val
                elif isinstance(val, str):
                    if not self.checker.ok(node.table, "word", val):
                        self.refuse("word-unknown", p, f"{val!r} is no word of {self.checker.describe(node.table, 'word')}")
                    cols["word"] = val
                else:
                    self.refuse("field-type", p, "a param is a number or a word")
            else:
                if not isinstance(val, str):
                    self.refuse("field-type", p, "expected text")
                a, b = node.cols
                cols[a], cols[b] = name, val
                if (node.table, a) in WORDS and not self.checker.ok(node.table, a, name):
                    self.refuse("word-unknown", p, f"{name!r} is no word of {self.checker.describe(node.table, a)}")
            scope.kids.append(Row(node.table, cols, node.by))


def _insert(cur, table, cols):
    names = list(cols)
    cur.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})", [cols[n] for n in names])
    return cur.lastrowid


def _insert_tree(cur, row, parent, record_id):
    """Inserts `row` and its kids; `parent` is {record_id, ord, reason_id, set_id} of the row it belongs to."""
    cols = dict(row.cols)
    for child_col, source in row.links:
        cols[child_col] = parent[source]
    rowid = _insert(cur, row.table, cols)
    me = dict(parent)
    me["ord"] = cols.get("ord")
    if row.table == "record_history":
        me["history_ord"] = me["ord"]
    if row.table == "reason":
        me["reason_id"] = rowid
    for kid in row.kids:
        _insert_tree(cur, kid, me, record_id)




def _insert_record(cur, scope, pid, extra):
    """The record row and its tree, from the rows `parse_record` made; `extra` holds set_id, host_class, offer, name."""
    cols = dict(scope.rows["record"])
    cols.update(extra, plugin_id=pid)
    rid = _insert(cur, "record", cols)
    for kid in scope.kids:
        _insert_tree(cur, kid, {"record_id": rid}, rid)
    return rid


def as_pinned(rec):
    """The record as the base reads its file digests (section 3.9): an entry that holds pinDigest, the elf-load/1 digest
    of the same bytes as its file/1 sha256, is held in it, as the user layer's rehash leaves an entry (section 3.8), so the
    base (records-db) and a layer put of a published record hold it alike, and
    the key (binary.sha256) is the binary entry's. A pinDigest that is not an object is left for the writer to refuse;
    its scheme and sha256 are checked as an entry's are. The file is never written."""
    files = (rec.get("binary") or {}).get("files") if isinstance(rec.get("binary"), dict) else None
    if not isinstance(files, list) or not any(isinstance(e, dict) and isinstance(e.get("pinDigest"), dict) for e in files):
        return rec
    rec = dict(rec)
    binary = rec["binary"] = dict(rec["binary"])
    out = []
    for e in files:
        if isinstance(e, dict) and isinstance(e.get("pinDigest"), dict):
            pd = e["pinDigest"]
            e = {k: v for k, v in e.items() if k != "pinDigest"}
            e["sha256"], e["scheme"] = pd.get("sha256"), pd.get("scheme")
            if e.get("path") == binary.get("path"):
                binary["sha256"] = e["sha256"]
        out.append(e)
    binary["files"] = out
    return rec


def parse_record(checker, label, rec):
    """A record's value to its rows, refusing by name: section 3.5 (words, fields), section 3.7 (the binary) and section
    3.12 (a crash record verifies itself).

    PRE: checker is a Domains of the installed contract; rec is a decoded record (a dict) or the value a caller pins.
    POST: (emitter, scope) whose scope holds the record's rows; raises Refusal, by name, for any field, word, binary or
    crash rule the record breaks, and nothing is written.
    """
    if checker is None:
        raise ValueError("parse_record: no contract checker")
    em = Emitter(checker, label)
    scope = Scope({"record": {}, "plugin": {}})
    if isinstance(rec, dict):
        rec = as_pinned(rec)
    em.obj(RECORD, rec, scope, "")
    if rec["schema"] != RECORD_SCHEMA:
        em.refuse("field-unmapped", "schema", f"expected {RECORD_SCHEMA}")
    r, p = scope.rows["record"], scope.rows["plugin"]
    # section 6.2: a CLAP record holds the host extensions the run offered (an empty list is data; a probe that ended without
    # one gives the record none, nothing guessed); an LV2 record none
    if p["format"] != "clap" and "host_extensions" in r:
        em.refuse("field-unmapped", "hostExtensions", f"no column holds this field of a {p['format']} record")
    check_binary(em, rec["binary"])
    check_crash(em, rec)
    assert "record" in scope.rows and "plugin" in scope.rows, "the scope holds the record's rows"
    return em, scope


CRASHED = "probe.crashed"


def check_crash(em, rec):
    """Section 3.12: a verdict that says a crash made the plugin unsuitable (deciding probe.crashed) is verified by the
    record's crash block, which names the step it died in and the command that replays it; only a record whose probe
    crashed has one. Such a record that cannot be verified is refused by name. A record of the law before (a crash
    judged unknown, unmeasured) claims no crash verdict and is taken as it is until it is judged again.

    PRE: em is the record's Emitter; rec is the decoded record, its fields already mapped.
    POST: returns None when the record's crash is verifiable or it claims none; else raises Refusal field-absent (crash,
    crash.step, crash.reproducer) or crash-not-crashed.
    """
    if not isinstance(rec, dict):
        raise ValueError("check_crash: the record is not an object")
    outcome = rec.get("probe", {}).get("outcome")
    crash = rec.get("crash")
    claims = any(v.get("deciding") == CRASHED and v.get("rating") == "unsuitable" for v in rec.get("verdicts", []))
    if crash is not None and outcome != CRASHED:
        em.refuse("crash-not-crashed", "crash", f"a crash block on a record whose probe ended {outcome}")
    if claims and not isinstance(crash, dict):
        em.refuse("field-absent", "crash", "a verdict decided by probe.crashed is verified by the record's crash block")
    if isinstance(crash, dict):
        for k in ("step", "reproducer"):
            if crash.get(k) in (None, ""):
                em.refuse("field-absent", f"crash.{k}", "a crash names the step it died in and the command that replays it")
    assert crash is None or outcome == CRASHED, "only a crashed probe carries a crash block"


def check_binary(em, binary):
    """Section 3.7: the path relative, the list ordered, unique and not empty, the binary one of its entries, and the key
    the SHA-256 of that entry. Each refusal names the path; nothing is made relative, sorted or removed."""
    path = binary["path"]
    if path.startswith("/"):
        em.refuse("path-absolute", "binary.path", f"{path!r} is not relative to the item's install root")
    files = binary["files"]
    if not files:
        em.refuse("files-empty", "binary.files", "the list holds no file")
    seen = set()
    for i, f in enumerate(files):
        if f["path"] in seen:
            em.refuse("files-duplicate", f"binary.files[{i}].path", f"{f['path']!r} is in the list twice")
        seen.add(f["path"])
    for i in range(1, len(files)):
        if os.fsencode(files[i - 1]["path"]) > os.fsencode(files[i]["path"]):
            em.refuse("files-unordered", f"binary.files[{i}].path",
                      f"{files[i]['path']!r} comes after {files[i - 1]['path']!r}: the list is ascending by path, as bytes")
    entry = next((f for f in files if f["path"] == path), None)
    if entry is None:
        em.refuse("binary-not-in-files", "binary.path", f"{path!r} is no entry of binary.files")
    if entry["sha256"] != binary["sha256"]:
        em.refuse("key-not-the-binary", "binary.sha256",
                  f"{binary['sha256']} is not the SHA-256 of the entry {path!r} ({entry['sha256']})")














# ---------------------------------------------------------------------------------------------------------------------
# The layer writer (section 6.1): put and delete into the user or the system layer file
# ---------------------------------------------------------------------------------------------------------------------
LAYER_FILE = "qualification.sqlite"
SYSTEM_LAYER = "/var/lib/omx/qualification/" + LAYER_FILE
USER_LAYER = ".local/share/omx/qualification/" + LAYER_FILE


def layer_path(scope, root=None):
    """The layer file of a scope (section 2). `root`, for tests, names the directory that holds the file instead."""
    if scope not in ("user", "system"):
        raise Refusal("scope-unknown", f"{scope!r} is not a scope: user or system")
    if root is not None:
        return os.path.join(root, LAYER_FILE)
    if scope == "system":
        return SYSTEM_LAYER
    return os.path.join(pwd.getpwuid(os.geteuid()).pw_dir, USER_LAYER)


def migration(got, version, migrations=None):
    """The scripts that take a store from user_version `got` to `version`, in the order they run, or None: the steps
    <from>-to-<to>.sql, one from each version, each starting where the one before ended (1, 2, 3 and 4 through 5, then 5
    to 6; spec section 3.6).

    PRE: got and version are ints.
    POST: a non-empty list of existing step files whose chain goes from `got` to exactly `version`, or None (checked)."""
    if type(got) is not int or type(version) is not int:
        raise Refusal("schema-other", f"user_version {got!r} to {version!r}: no version is an int")
    d = migrations or MIGRATIONS
    steps, at = [], got
    names = os.listdir(d) if os.path.isdir(d) else []
    while at < version:
        nxt = sorted(int(m.group(1)) for m in (re.fullmatch(rf"{at}-to-(\d+)\.sql", n) for n in names) if m)
        if len(nxt) != 1 or nxt[0] <= at:
            return None
        steps.append(os.path.join(d, f"{at}-to-{nxt[0]}.sql"))
        at = nxt[0]
    out = steps if steps and at == version else None
    assert out is None or all(os.path.isfile(x) for x in out), out
    return out


def stored_words(db, checker):
    """[(table, column, word)] of every word the layer holds that none of its column's items holds, in order. A word
    column the layer's table lacks holds no word: it is skipped, never selected (a double-quoted name SQLite finds no
    column for is read as that string).

    PRE: db is an open connection; checker is a Checker.
    POST: each (table, column) is a word column of WORDS that the layer's table has, and its word is no word of the
    column's items."""
    assert isinstance(db, sqlite3.Connection) and isinstance(checker, Checker), (db, checker)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    have = {t: {r[1] for r in db.execute(f'PRAGMA table_info("{t}")')} for t in tables}
    out = []
    for (tbl, col) in sorted(WORDS):
        if tbl not in tables or col not in have[tbl]:
            continue
        for (w,) in db.execute(f'SELECT DISTINCT "{col}" FROM "{tbl}" WHERE "{col}" IS NOT NULL ORDER BY 1'):
            if not (isinstance(w, str) and checker.ok(tbl, col, w)):
                out.append((tbl, col, w))
    assert all((t, c) in WORDS and c in have[t] for t, c, _ in out), out
    return out


def _connect(path):
    """A writer's connection to the file at `path`: it waits BUSY_S for a program that holds the file, and only the
    statements of this module open and end a transaction on it.

    PRE: path names a file of the layer's directory.
    POST: an open connection with no transaction; or SQLite's error."""
    assert path, path
    db = sqlite3.connect(path, timeout=BUSY_S, isolation_level=None)
    assert not db.in_transaction, path
    return db


def _sql_refusal(path, e, otherwise, step=""):
    """What an error of SQLite on the layer `path` is refused by, as the C writer's sql_refuse_as names it: another
    program's lock is qualification-db.busy, a constraint schema-refused, and anything else `otherwise`. `step` says in the
    message what was being done.

    PRE: e is SQLite's error; otherwise is a refusal's name.
    POST: a Refusal whose message begins with the layer's path and ends with SQLite's words."""
    assert isinstance(e, sqlite3.Error) and otherwise, (e, otherwise)
    code = (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF       # the extended codes keep the plain one in the low byte
    words = f"{step}: {e}" if step else str(e)
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        out = Refusal("qualification-db.busy", f"{path}: locked by another writer: {words}")
    else:
        out = Refusal("schema-refused" if isinstance(e, sqlite3.IntegrityError) else otherwise, f"{path}: {words}")
    assert out.message.startswith(path) and out.message.endswith(str(e)), out
    return out


@contextlib.contextmanager
def _transaction(db, begin):
    """One transaction, for the length of a with block: opened by the statement `begin`, committed at the block's end, and
    rolled back when the block or the COMMIT fails.

    PRE: db has no transaction open.
    POST: no transaction is open, and what the block wrote is in the file; or nothing of it, and the error goes on."""
    assert not db.in_transaction, begin
    try:
        db.execute(begin)
        yield
        db.execute("COMMIT")
    finally:
        if db.in_transaction:       # some errors (a full disk) end it in SQLite: a ROLLBACK then would hide the error
            db.execute("ROLLBACK")
    assert not db.in_transaction, begin


def _copy_layer(db, path, got):
    """The layer at user_version `got` copied whole to its backup, <layer>.user_version-<got>: into a file of this call's
    own beside it (SQLite's backup), under one read transaction that reads the version too, and given the backup's name
    when it is whole. So the backup is never a part of a copy, and never a copy of the layer another writer has migrated
    meanwhile (that writer made the backup). A journal beside the backup is the rest of a copy an earlier version was
    stopped in: SQLite would play it back into the new file, so it goes first.

    PRE: db is an open connection to the layer `path` with no transaction open.
    POST: True and the backup is the layer at `got`; or False, the layer is at another version now, and the backup as it
    was; or a Refusal (or SQLite's error in reading the layer) and the backup as it was. No transaction is open and no
    temporary file left."""
    assert not db.in_transaction, path
    backup, tmp = f"{path}.user_version-{got}", None
    try:
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(backup) + ".", suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
        os.close(fd)
        os.unlink(tmp)      # SQLite makes the file, with the mode it gives every store
        with _transaction(db, "BEGIN"):
            same = db.execute("PRAGMA user_version").fetchone()[0] == got
            if same:
                try:
                    with contextlib.closing(sqlite3.connect(tmp)) as copy:
                        db.backup(copy)
                except sqlite3.Error as e:
                    raise Refusal("qualification-db.unreadable", f"{path}: cannot write the backup {backup}: {e}") from e
        if same:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(backup + "-journal")
            os.replace(tmp, backup)
    except OSError as e:
        raise Refusal("qualification-db.unreadable", f"{path}: cannot write the backup {backup}: {e}") from e
    finally:
        for t in (tmp, f"{tmp}-journal") if tmp else ():
            with contextlib.suppress(FileNotFoundError):
                os.unlink(t)
    assert not db.in_transaction, path
    return same


def migrate(path, got, version, checker, schema=None, migrations=None):
    """The layer at user_version `got` taken to `version` in place, in one transaction, after a backup copy beside it
    (<layer>.user_version-<got>, _copy_layer). Every table T moves aside to v1_T, gains the columns of the new T it
    lacks, the steps' scripts run over the v1_ tables in order (migration), the DDL runs, every row is copied column by column and the v1_
    tables are dropped; the foreign keys and every word are checked against the installed domains (`checker`) before
    COMMIT. A word none of its column's items holds, which the step does not rename, is refused by name
    (migration-word-unknown) and the layer is left as it was; so is a store with no step to `version` (schema-other),
    and a table of the old layer the new DDL has no place for (schema-refused).

    PRE: `got` is the layer's user_version as read; a `got` no chain of steps takes to `version` is refused (schema-other)
    before anything is written.
    POST: the layer at `version` (or left to the writer that migrated it meanwhile), its word_check and store_domain the
    installed domains' (`checker`) for the word columns `version` holds, its backup beside it; or a Refusal
    (qualification-db.busy when another program kept the layer; schema-other, before the backup, when this user may not
    write it) and the layer as it was."""
    assert isinstance(checker, Checker), checker
    scripts = migration(got, version, migrations)
    if scripts is None:
        raise Refusal("schema-other", f"{path}: user_version {got}, this writer writes {version} and has no migration from {got}")
    steps = []
    for script in scripts:
        with open(script, encoding="utf-8") as f:
            steps.append(f.read())
    with open(schema or SCHEMA_SQL, encoding="utf-8") as f:
        ddl = f.read()
    new = sqlite3.connect(":memory:")
    new.executescript(ddl)
    tables = [r[0] for r in new.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY rowid")]
    cols = {t: [(r[1], r[2]) for r in new.execute(f'PRAGMA table_info("{t}")')] for t in tables}
    new.close()
    db = None
    try:
        db = _connect(path)
        if not os.access(path, os.W_OK):    # SQLite opens such a file for reading, without a word
            raise Refusal("schema-other", f"{path}: user_version {got}, and this writer cannot open it to migrate it to "
                          f"{version}: it is not writable (its writer migrates it)")
        if not _copy_layer(db, path, got):
            return
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("PRAGMA legacy_alter_table = ON")
        with _transaction(db, "BEGIN EXCLUSIVE"):
            if db.execute("PRAGMA user_version").fetchone()[0] != got:   # another writer migrated it meanwhile
                return
            for kind, name in db.execute("SELECT type, name FROM sqlite_master WHERE type IN ('index', 'trigger') "
                                         "AND sql IS NOT NULL").fetchall():
                db.execute(f'DROP {kind.upper()} "{name}"')
            old = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
            for t in old:
                db.execute(f'ALTER TABLE "{t}" RENAME TO "v1_{t}"')
            for t in tables:
                if t not in old:
                    continue
                have = {r[1] for r in db.execute(f'PRAGMA table_info("v1_{t}")')}
                for c, ty in cols[t]:
                    if c not in have:
                        db.execute(f'ALTER TABLE "v1_{t}" ADD COLUMN "{c}" {ty}')
            for step in steps:   # the steps in order
                for stmt in _statements(step):
                    db.execute(stmt)
            left = [t for t in old if t not in tables and
                    db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (f"v1_{t}",)).fetchone()]
            if left:
                raise Refusal("schema-refused", f"{path}: the migration from {got} has no place for the table {left[0]}")
            for stmt in _statements(ddl):
                db.execute(stmt)
            for t in tables:
                if t in old:
                    names = ", ".join(f'"{c}"' for c, _ in cols[t])
                    db.execute(f'INSERT INTO "{t}" ({names}) SELECT {names} FROM "v1_{t}"')
            for t in old:
                db.execute(f'DROP TABLE "v1_{t}"')
            bad = db.execute("PRAGMA foreign_key_check").fetchall()
            if bad:
                raise Refusal("schema-refused", f"{path}: the migration from {got} leaves foreign keys unmet: {bad[:3]}")
            unknown = stored_words(db, checker)
            if unknown:
                t, c, w = unknown[0]
                raise Refusal("migration-word-unknown", f"{path}: {t}.{c} holds the word {w!r}, which no item of "
                              f"{checker.describe(t, c)} holds and no migration from {got} renames")
            held = {(t, c) for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
                    for (c,) in db.execute(f'SELECT name FROM pragma_table_info("{t}")').fetchall()}
            _words(db, checker.domains, checker, held)   # checked against the installed domains, for the columns this version holds
            db.execute(f"PRAGMA user_version = {version}")
            assert db.execute("PRAGMA user_version").fetchone()[0] == version, path
    except sqlite3.DatabaseError as e:
        raise _sql_refusal(path, e, "schema-refused", f"the migration from {got}") from e
    finally:
        if db is not None:
            db.close()


def _statements(sql):
    """The complete statements of a script, in order (sqlite3.complete_statement splits them)."""
    out, buf = [], ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf)
            buf = ""
    if buf.strip() and not all(l.strip().startswith("--") or not l.strip() for l in buf.splitlines()):
        raise Refusal("schema-unreadable", f"an incomplete statement: {buf.strip()[:60]!r}")
    return out


def _open_layer(path, version, checker=None, schema=None):
    """An existing layer, opened read-write with foreign keys on, and checked: a store of this version, a user layer. A
    layer of an older version that a migration takes to this one is migrated first (migrate). Another program that holds
    the layer is waited for, BUSY_S and no longer.

    PRE: checker is a Checker, or None: a layer of an older version is refused then (schema-other).
    POST: an open connection to the layer with no transaction on it; or a Refusal and no connection left open."""
    assert checker is None or isinstance(checker, Checker), checker
    db = opened = None
    try:
        db = _connect(path)
        db.execute("PRAGMA foreign_keys = ON")
        got = db.execute("PRAGMA user_version").fetchone()[0]
        if got == 0:
            raise Refusal("not-a-store", f"{path}: user_version 0: not a qualification store")
        if 0 < got < version and checker is not None and migration(got, version):
            db.close()
            migrate(path, got, version, checker, schema)
            return _open_layer(path, version)
        if got != version:
            raise Refusal("schema-other", f"{path}: user_version {got}, this writer writes {version}")
        layer = db.execute("SELECT user_layer FROM store_info").fetchone()
        if not layer or layer[0] != 1:
            raise Refusal("not-a-user-layer", f"{path}: store_info does not say a user layer")
        opened = db
    except sqlite3.DatabaseError as e:
        raise _sql_refusal(path, e, "not-a-store") from e
    finally:
        if opened is None and db is not None:
            db.close()
    assert not opened.in_transaction, path
    return opened


def _words(cur, domains, checker, columns=None):
    """The domains the words were checked against, and the items of each word column (the layer holds the ones of its
    last write).

    PRE: columns is None (every word column the checker knows: a layer at this code's schema) or a set of (table, column)
    pairs the layer holds.
    POST: store_domain is the domains' versions; word_check holds the checker's items of each word column, only those of
    `columns` when it is given (a layer migrated to an older version has no row for a column it does not hold)."""
    if columns is not None and not all(isinstance(c, tuple) and len(c) == 2 for c in columns):
        raise ValueError(f"_words: columns are (table, column) pairs, not {columns!r}")
    cur.execute("DELETE FROM word_check")
    cur.execute("DELETE FROM store_domain")
    for dom in sorted(domains.version):
        cur.execute("INSERT INTO store_domain (domain, version) VALUES (?, ?)", (dom, domains.version[dom]))
    for tbl, col, dom, item in checker.rows():
        if columns is None or (tbl, col) in columns:
            cur.execute("INSERT INTO word_check (tbl, col, domain, item) VALUES (?, ?, ?, ?)", (tbl, col, dom, item))


def _plugin(cur, p):
    row = cur.execute("SELECT plugin_id FROM plugin WHERE sha256 = ? AND format = ? AND uri = ?",
                      (p["sha256"], p["format"], p["uri"])).fetchone()
    return row[0] if row else None


def _in_existing(path, version, checker, schema, write):
    """One write into a layer that is there, in one transaction: the layer opened (an older one migrated first) and
    written under BEGIN IMMEDIATE. A program that holds the layer is waited for, BUSY_S and no longer
    (qualification-db.busy).

    PRE: `write` takes a cursor and writes through it only.
    POST: the write is in the layer; or a Refusal and the layer as it was. The connection is closed."""
    assert callable(write), write
    db = _open_layer(path, version, checker, schema)
    try:
        with _transaction(db, "BEGIN IMMEDIATE"):
            write(db.cursor())
        assert not db.in_transaction, path
    except sqlite3.DatabaseError as e:
        raise _sql_refusal(path, e, "qualification-db.unreadable") from e
    finally:
        db.close()


def _in_new(path, version, schema, write, rmdir_made):
    """One write into a layer that is not there yet: the layer made from the DDL in a temporary file beside `path`, with
    the write in it and its user_version set, and then given the name `path` by os.link, which takes no name that is
    there: a layer another writer placed meanwhile holds that writer's records and is never replaced. When the name is
    still free (a file system without hard links) the file is renamed.

    PRE: `write` takes a cursor and writes through it only.
    POST: True and the new layer at `path` holds the write; False and `path` is another writer's layer, without the write;
    or a Refusal (file-unwritable for the directory or the file) and no layer made. No temporary file is left;
    `rmdir_made`: a directory this call made is removed again on a refusal (put's rule)."""
    assert callable(write), write
    with open(schema, encoding="utf-8") as f:
        ddl = f.read()
    outdir = os.path.dirname(os.path.abspath(path))
    made = not os.path.isdir(outdir)
    placed = tmp = None
    try:
        os.makedirs(outdir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".qualification-", suffix=".tmp", dir=outdir)
        os.close(fd)
        os.unlink(tmp)
        with contextlib.closing(_connect(tmp)) as db:
            try:
                db.execute("PRAGMA page_size = 4096")
                db.execute("PRAGMA journal_mode = DELETE")
                db.execute("PRAGMA foreign_keys = ON")
                db.executescript(ddl)
            except sqlite3.DatabaseError as e:
                raise _sql_refusal(path, e, "schema-refused", "the DDL") from e
            with _transaction(db, "BEGIN"):
                cur = db.cursor()
                cur.execute("INSERT INTO store_info (one, user_layer, record_schema, built_from) VALUES (1, 1, ?, NULL)", (RECORD_SCHEMA,))
                write(cur)
            db.execute(f"PRAGMA user_version = {version}")
        try:
            os.link(tmp, path)
            placed = True
        except OSError:
            if os.path.exists(path):
                placed = False
            else:
                os.replace(tmp, path)
                placed = True
    except sqlite3.DatabaseError as e:
        raise _sql_refusal(path, e, "qualification-db.unreadable") from e
    except OSError as e:
        raise Refusal("file-unwritable", f"{path}: {e}") from e
    finally:
        for t in (tmp, f"{tmp}-journal") if tmp else ():
            with contextlib.suppress(FileNotFoundError):
                os.unlink(t)
        if placed is None and made and rmdir_made:
            try:
                os.rmdir(outdir)
            except OSError:
                pass
    assert os.path.exists(path) and not os.path.lexists(tmp), path
    return placed


def _in_layer(path, version, checker, schema, write, rmdir_made):
    """One write in the scope's layer, in one transaction: into the layer that is there (_in_existing), into a new one when
    there is none (_in_new), and into the one another writer placed while this one was making its own. A refusal writes
    nothing, not even the file.

    PRE: `write` takes a cursor, writes through it only, and writes the same when it is called a second time, for another
    layer.
    POST: the layer at `path` holds the write beside all it held; or a Refusal and `path` as it was."""
    assert callable(write), write
    if os.path.exists(path) or not _in_new(path, version, schema, write, rmdir_made):
        _in_existing(path, version, checker, schema, write)
    assert os.path.exists(path), path


def put(rec, *, scope, offer, host_class, depth, under_load, contract_dir, root=None, schema=None):
    """One record into the scope's layer, in one transaction: the layer's record of the same shadow key (sha256, format,
    uri, offer, host_class) is replaced whole. `offer` and `host_class` are the key's other words; the name of the record
    is its probe file's name without `.<offer>.probe.json`. `depth` and `under_load` are the marks of the run that measured
    it (section 3.11). A missing layer is created from the DDL. A refusal writes nothing, not even the file.

    PRE: depth is a word of QUALIFICATION_DEPTHS (else word-unknown) and under_load is 0 or 1 (else field-type), checked
    with the key's words before anything is read or written; `contract_dir` is a path, or None (contract.dir.absent).
    POST: the layer's record of the key is this one, with its marks, and every other record it held is still there; or a
    Refusal and the layer as it was."""
    assert contract_dir is None or isinstance(contract_dir, (str, os.PathLike)), contract_dir
    path = layer_path(scope, root)
    schema = schema or SCHEMA_SQL
    version = schema_version(schema)
    domains = Domains(contract_dir)
    checker = Checker(domains)
    label = "record"
    em = Emitter(checker, label)
    for col, word in (("offer", offer), ("host_class", host_class), ("depth", depth)):
        if not isinstance(word, str) or not checker.ok("record", col, word):
            em.refuse("word-unknown", col, f"{word!r} is no word of {checker.describe('record', col)}")
    if type(under_load) is not int or under_load not in (0, 1):
        em.refuse("field-type", "under_load", f"{under_load!r} is not 0 or 1")
    if not isinstance(rec, dict):
        em.refuse("field-type", "", "expected an object")
    em, rows = parse_record(checker, label, rec)
    r, p = rows.rows["record"], rows.rows["plugin"]
    suffix = f".{offer}.probe.json"
    pf = r["probe_file"]
    if os.path.basename(pf) != pf or not pf.endswith(suffix) or pf == suffix:
        em.refuse("file-name", "probe.file", f"{pf!r}: the name is <name>{suffix}")
    extra = dict(set_id=None, host_class=host_class, offer=offer, name=pf[: -len(suffix)], depth=depth, under_load=under_load)
    _in_layer(path, version, checker, schema, lambda cur: _write(cur, domains, checker, rows, p, extra, label), True)
    assert os.path.isfile(path), path


def _write(cur, domains, checker, rows, p, extra, label):
    try:
        _words(cur, domains, checker)
        # a record with figures takes the place of the plugin's figure-less ones (spec section 6.0)
        cur.execute("DELETE FROM no_figures WHERE format = ? AND uri = ?", (p["format"], p["uri"]))
        pid = _plugin(cur, p)
        if pid is None:
            pid = _insert(cur, "plugin", p)
        else:
            cur.execute("DELETE FROM record WHERE plugin_id = ? AND offer = ? AND host_class = ?",
                        (pid, extra["offer"], extra["host_class"]))
        rid = _insert_record(cur, rows, pid, extra)
        for cell in (k for k in rows.kids if k.table == "cell"):
            cur.execute("INSERT INTO claim (record_id, plugin_id, offer, host_class, rate, quantum) VALUES (?, ?, ?, ?, ?, ?)",
                        (rid, pid, extra["offer"], extra["host_class"], cell.cols["rate"], cell.cols["quantum"]))
    except sqlite3.IntegrityError as e:
        raise Refusal("schema-refused", f"{label}: {e}") from e


def put_no_figures(*, scope, format, uri, host, reason, files, at, contract_dir, root=None, schema=None):
    """A quick check that ran and ended with no figures, into the scope's layer (spec section 6.0; plugin-hostd's
    pins-from-the-store spec, section 9 point 7, decided by the coordinator, the owner to confirm): the files it was
    about, `files` [(path, sha256)] in byte order of the path, and its reason, a word of QUALIFICATION_NO_FIGURES_REASONS.
    It replaces the plugin's earlier one of that host. A missing layer is created from the DDL.

    PRE: `reason` is a word of its item (else no-figures-reason), `format` and `host` words of theirs (else word-unknown),
    `files` pairs, one at least and in order (else files-empty, files-unordered), all checked before anything is written.
    POST: the layer's figure-less record of the plugin on that host is this one, and every other record it held is still
    there; or a Refusal and the layer as it was."""
    assert all(len(f) == 2 for f in files or ()), files
    path = layer_path(scope, root)
    schema = schema or SCHEMA_SQL
    version = schema_version(schema)
    domains = Domains(contract_dir)
    checker = Checker(domains)
    if not isinstance(reason, str) or reason == "":
        raise Refusal("no-figures-reason", "a record with no figures names the reason its check ended with: none was given")
    if not checker.ok("no_figures", "reason", reason):
        raise Refusal("no-figures-reason", f"{reason!r} is no word of {checker.describe('no_figures', 'reason')}")
    for col, word in (("format", format), ("host", host)):
        if not isinstance(word, str) or not checker.ok("no_figures", col, word):
            raise Refusal("word-unknown", f"no_figures.{col}: {word!r} is no word of {checker.describe('no_figures', col)}")
    if not files or [p for p, _ in files] != sorted(p for p, _ in files):
        raise Refusal("files-unordered" if files else "files-empty", "the files of a record with no figures, in byte order of the path")

    def write(cur):
        try:
            _words(cur, domains, checker)
            cur.execute("DELETE FROM no_figures WHERE format = ? AND uri = ? AND host = ?", (format, uri, host))
            cur.execute("INSERT INTO no_figures (format, uri, host, reason, at) VALUES (?, ?, ?, ?, ?)", (format, uri, host, reason, at))
            nf = cur.lastrowid
            for o, (fp, sha) in enumerate(files):
                cur.execute("INSERT INTO no_figures_file (nf_id, ord, path, sha256, scheme) VALUES (?, ?, ?, ?, ?)",
                            (nf, o, fp, sha, FILE_SCHEME_WHOLE))
        except sqlite3.IntegrityError as e:
            raise Refusal("schema-refused", f"no_figures: {e}") from e

    _in_layer(path, version, checker, schema, write, False)
    assert os.path.isfile(path), path


def delete(*, scope, sha256, format, uri, offer, host_class, root=None, schema=None, contract_dir=None):
    """The layer's record of a shadow key, in one transaction. A key the layer does not hold, and a layer that is not
    there, are no error and change nothing. Nothing is deleted from the base: it is no layer of a scope. A layer of an
    older version is migrated first, its words checked against `contract_dir`'s domains.

    PRE: sha256 is 64 lower-case hex digits (else field-type); contract_dir is a path, or None: a layer of an older version
    is refused then (schema-other).
    POST: the layer holds no record of the key, and every other record it held is still there; or a Refusal and the layer
    as it was. No layer is made."""
    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise Refusal("field-type", f"--sha256: {sha256!r} is not 64 lower-case hex digits")
    path = layer_path(scope, root)
    if not os.path.exists(path):
        return
    checker = Checker(Domains(contract_dir)) if contract_dir else None

    def write(cur):
        pid = _plugin(cur, {"sha256": sha256, "format": format, "uri": uri})
        if pid is not None:
            cur.execute("DELETE FROM record WHERE plugin_id = ? AND offer = ? AND host_class = ?", (pid, offer, host_class))
            if not cur.execute("SELECT 1 FROM record WHERE plugin_id = ? LIMIT 1", (pid,)).fetchone():
                cur.execute("DELETE FROM plugin WHERE plugin_id = ?", (pid,))

    _in_existing(path, schema_version(schema or SCHEMA_SQL), checker, schema, write)
    assert os.path.isfile(path), path


# ---------------------------------------------------------------------------------------------------------------------
# Exporting
# ---------------------------------------------------------------------------------------------------------------------
class Exporter:
    """Rows back to records, from the node description the writer used."""

    def __init__(self, db):
        db.row_factory = sqlite3.Row
        self.db = db
        self.index = {}
        self.tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def lookup(self, table, key_cols, key):
        idx = self.index.get((table, key_cols))
        if idx is None:
            idx = {}
            for row in self.db.execute(f"SELECT * FROM {table} ORDER BY rowid"):
                d = dict(row)
                idx.setdefault(tuple(d[c] for c in key_cols), []).append(d)
            self.index[(table, key_cols)] = idx
        return idx.get(key, [])

    def export_record(self, record_id):
        rec = dict(self.db.execute("SELECT * FROM record WHERE record_id = ?", (record_id,)).fetchone())
        plug = dict(self.db.execute("SELECT * FROM plugin WHERE plugin_id = ?", (rec["plugin_id"],)).fetchone())
        v = self.build(RECORD, {"record": rec, "plugin": plug}, rec)
        return v

    def build(self, node, scope, parent):
        if isinstance(node, (Sentence, Present)):
            return ABSENT
        if isinstance(node, Leaf):
            val = scope[node.table][node.col]
            if val is None or (node.default is not None and val == node.default):
                return None if val is None and node.nullable else ABSENT
            if node.kind == "bool":
                return bool(val)
            if node.kind == "real":
                return float(val)
            return val
        if isinstance(node, Obj):
            if node.anchor and scope[node.anchor[0]][node.anchor[1]] is None:
                return ABSENT
            out = {}
            for k, child in node.fields.items():
                v = self.build(child, scope, parent)
                if v is not ABSENT:
                    out[k] = v
            if not out and not node.anchor:
                return ABSENT
            return out
        if isinstance(node, Arr):
            key_cols = tuple(c for c, _ in node.by) + tuple(node.const)
            key = tuple(parent[p] for _, p in node.by) + tuple(node.const.values())
            rows = self.lookup(node.table, key_cols, key)
            if node.flag and scope[node.flag[0]][node.flag[1]] != 1:
                return ABSENT
            if node.single:
                if not rows:
                    return ABSENT
                return self.build(node.item, {node.table: rows[0]}, rows[0])
            if not rows:
                return [] if node.always else ABSENT
            return [self.build(node.item, {node.table: r}, r) for r in rows]
        if isinstance(node, Map):
            if node.flag and scope[node.flag[0]][node.flag[1]] != 1:
                return ABSENT
            key_cols = tuple(c for c, _ in node.by) + tuple(node.const)
            key = tuple(parent[p] for _, p in node.by) + tuple(node.const.values())
            rows = self.lookup(node.table, key_cols, key)
            if not rows and not node.always and not node.flag:
                return ABSENT
            out = {}
            for r in rows:
                if node.kind == "param":
                    out[r["name"]] = r["number"] if r["number"] is not None else r["word"]
                else:
                    out[r[node.cols[0]]] = r[node.cols[1]]
            for k, child in node.named.items():
                v = self.build(child, scope, parent)
                if v is not ABSENT:
                    out[k] = v
            return out
        raise TypeError(node)
