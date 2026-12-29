#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""Writes the contract-directory fixtures of test/fixtures/: small domain documents in the layout omx-contract's
loader reads (<dir>/<domain>/<last segment>.json), holding the words the fixture stores use. They are committed;
this script is how they were made and how to change them. Three directories:

  contract-good              every domain (hosting too), the words the stores hold, qualification at 1.1.0
  contract-no-conditional    the same, but the rating word `conditional` is not in QUALIFICATION_MEASUREMENT_VERDICT_RATINGS
  contract-old               the same as good, but qualification at 1.0.0 (a store checked against 1.1.0 is too new for it)
  contract-groupable-two     the same as good, but QUALIFICATION_GROUPABLE_CONDITIONAL_CODES also holds
                             hosting.rt-safety.allocations: the reader's rule follows the document
  contract-param-moved       the same as good, but a code kind's parameter moved (W4): no-jack-client takes an
                             integer too; a reader that keeps its own list of kinds is red on it

A code kind's parameter is its word's x-param (W4, owner ruling 2026-12-21): resp an integer, signal a word of PROBE_SIGNALS.
"""
import json, os, re, sys

WORDS = {
    "plugin-db": ("1.0.0", {"PLUGIN_DB_ADDRESS_FORMATS": ["clap", "lv2"]}),
    # omx-clap's hosting domain (omx-clap-core's contract.d/hosting): the three of its HOSTING_<group>_CODES items the
    # fixture stores name, each holding words of the published item, at the published version
    "hosting": ("0.1.0", {
        "HOSTING_COST_CODES": ["hosting.cost.above-ceiling", "hosting.cost.within-ceiling"],
        "HOSTING_MEMORY_CODES": ["hosting.memory.above-ceiling", "hosting.memory.within-ceiling"],
        "HOSTING_LATENCY_CODES": ["hosting.latency.resolved", "hosting.latency.unmeasured"]}),
    "machine": ("1.0.0", {
        "MACHINE_ARCHES": ["aarch64", "x86_64"],
        "MACHINE_FAMILIES": ["cortex-a76", "zen4"],
        "MACHINE_CORE_BANDS": ["cores-4", "cores-8"],
        "MACHINE_CLOCK_BANDS": ["ghz-2", "ghz-3"]}),
    # plugin-hostd-protocol's pin domain: the pin verdicts, one owner, the words the reader reads at open
    "pin": ("1.0.0", {"PIN_VERDICTS": ["in-process", "isolated", "refused"]}),
    "probe": ("1.0.0", {
        "PROBE_REASONS": ["on-request"],
        "PROBE_OUTCOMES": ["probe.ok", "probe.crashed"],
        "PROBE_SIGNALS": ["SIGSEGV", "SIGABRT"]}),
    "qualification": ("1.1.0", {
        "QUALIFICATION_HOST_CLASSES": ["rpi5", "x86-64"],
        "QUALIFICATION_SET_TIERS": ["reference", "provisional", "hardware"],
        "QUALIFICATION_HOST_PROFILES": ["omx-clap-host", "openmixer-console"],
        "QUALIFICATION_ADAPTER_HOSTS": ["omx-clap-host", "mod-host", "jalv"],
        # the store's history_verdict columns still name this copy (until the store's next user_version moves them to
        # pin:PIN_VERDICTS); HISTORY_REASON and the blockers of blockers() (src/history-adjust.ts), and the moves
        "QUALIFICATION_PIN_VERDICTS": ["in-process", "isolated", "refused"],
        "QUALIFICATION_HISTORY_BLOCKERS": ["refused", "unknown", "no-deciding-reason"],
        "QUALIFICATION_HISTORY_MOVES": ["demote", "promote", "none"],
        "QUALIFICATION_HISTORY_REASONS": ["history.crashed", "history.xruns-grouped", "history.crashed-alone", "history.steady",
                                          "history.no-record", "history.no-change", "history.not-liftable"],
        "QUALIFICATION_OFFERS": ["default", "custom"],
        "QUALIFICATION_PACKAGE_FORMATS": ["deb", "rpm"],
        "QUALIFICATION_PACKAGE_DISTROS": ["trixie", "fc44", "fc45"],
        "QUALIFICATION_PACKAGE_ARCHES": ["arm64", "amd64", "all", "aarch64", "x86_64", "noarch"],
        "QUALIFICATION_MEASUREMENT_VERDICT_RATINGS": ["qualified", "conditional", "unqualified"],
        "QUALIFICATION_VERDICT_HOSTINGS": ["isolated", "in-process"],
        "QUALIFICATION_VERDICT_ARMS": ["declaration", "run"],
        "QUALIFICATION_ADAPTER_CODE_KINDS": ["resp", "signal", "no-jack-client"],
        "QUALIFICATION_MEMORY_BOUND_OUTCOMES": ["probe.oom"],
        # the two items a migrated user layer (schema/migrations/1-to-2.sql) adds to word_check
        "QUALIFICATION_MEASUREMENT_UNMEASURED_REASONS": ["voices-unknown", "not-attempted"],
        "QUALIFICATION_MEASUREMENT_VOICE_BASES": ["declared", "probe"],
        "QUALIFICATION_STEP_RESULTS": ["ok", "safe", "unsafe", "refused", "not-asked", "isolated", "not-run", "off", "cores"],
        "QUALIFICATION_GROUPABLE_CONDITIONAL_CODES": ["hosting.rt-safety.own-threads"],
        "QUALIFICATION_OWN_CHAIN_CONDITIONAL_CODES": ["hosting.rt-safety.violations-in-run",
                                                      "hosting.rt-safety.violations-under-notes"],
        # how deep a record's run went (record.depth, user_version 6): the words of the qualification domain's item
        "QUALIFICATION_DEPTHS": ["quick", "full"]}),
}

def camel(w):
    parts = re.split(r"[^A-Za-z0-9]+", w)
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])

# the x-param of each code kind that takes one, as plugin-qualification's domain declares it
SIGNALS = {"$ref": "https://openmixer.org/contract/probe#/components/schemas/PROBE_SIGNALS"}
X_PARAM = {"QUALIFICATION_ADAPTER_CODE_KINDS": {"resp": {"type": "integer"}, "signal": SIGNALS}}

def doc(domain, version, items, params=None):
    params = X_PARAM if params is None else params
    schemas = {}
    for item, words in items.items():
        schemas[item] = {
            "description": "The words of %s." % item,
            "x-since": "1.0.0",
            "oneOf": [dict({"const": w, "title": camel(w), "description": "The word %s." % w, "x-code": i},
                           **({"x-param": params[item][w]} if w in params.get(item, {}) else {}))
                      for i, w in enumerate(words)]}
    info = {"title": "The %s fixture" % domain, "version": version, "x-owner": "fixture", "x-stability": "experimental"}
    if domain == "qualification":
        info["x-requires"] = ["probe"]
    return {"$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "https://openmixer.org/contract/" + domain,
            "x-omx-contract": "0.23",
            "info": info,
            "components": {"schemas": schemas}}

def write(root, variant):
    # every domain the fixture stores name, hosting among them (the hosting exception of section 3.4 has ended)
    for domain, (version, items) in WORDS.items():
        items = {k: list(v) for k, v in items.items()}
        if variant == "no-conditional" and domain == "qualification":
            items["QUALIFICATION_MEASUREMENT_VERDICT_RATINGS"].remove("conditional")
        if variant == "old" and domain == "qualification":
            version = "1.0.0"
        if variant == "groupable-two" and domain == "qualification":
            items["QUALIFICATION_GROUPABLE_CONDITIONAL_CODES"].append("hosting.rt-safety.allocations")
        if variant == "no-own-chain" and domain == "qualification":
            del items["QUALIFICATION_OWN_CHAIN_CONDITIONAL_CODES"]
        if variant == "own-chain-17" and domain == "qualification":
            items["QUALIFICATION_OWN_CHAIN_CONDITIONAL_CODES"] = ["code-%02d" % i for i in range(17)]
        params = {"QUALIFICATION_ADAPTER_CODE_KINDS": dict(X_PARAM["QUALIFICATION_ADAPTER_CODE_KINDS"], **{"no-jack-client": {"type": "integer"}})} if variant == "param-moved" else None
        d = os.path.join(root, "contract-" + variant, domain)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, domain + ".json"), "w") as f:
            json.dump(doc(domain, version, items, params), f, indent=2)
            f.write("\n")

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "fixtures")
    for v in ("good", "no-conditional", "old", "groupable-two", "param-moved", "no-own-chain", "own-chain-17"):
        write(out, v)
