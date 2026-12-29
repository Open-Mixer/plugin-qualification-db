# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""TEST ONLY: the contract directory the writer and the base build are tested against, assembled from the INSTALLED
contract packages (owner ruling 2026-12-17: the words come from the installed contracts, never a source checkout of
their owners, so this repository's CI waits on no owner's tree and builds no release cycle with them).

Each domain is `<domain>/<domain>.json` of the first directory that holds it: OMX_CONTRACT_PATH (a ':' list), else the
contract directory omx-contract-domain names (pkg-config --variable=contractdir omx-contract-domain), else
/usr/share/omx-contract/contract.d. The packages that ship them are DOMAIN_PACKAGE's and HOSTING_PACKAGE, the
BuildRequires of packaging/plugin-qualification-db-base.spec. A domain found nowhere skips the test, naming the package
to install. The writer and the base build read no variable of this module.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

# the package that ships each domain: the one a skip asks for, and the one both builds require (tools/test_records_db.py
# holds them to this map); CI installs each domain by its file (check.yml)
DOMAIN_PACKAGE = {"qualification": "plugin-qualification-contract", "machine": "plugin-qualification-contract",
                  "probe": "plugin-hostd-protocol-contract", "plugin-db": "plugin-db-contract"}
HOSTING, HOSTING_PACKAGE = "hosting", "omx-clap-contract"
INSTALLED_CONTRACT_DIR = "/usr/share/omx-contract/contract.d"
PATH = [d for d in os.environ.get("OMX_CONTRACT_PATH", "").split(":") if d]
_contract = {}


def search_dirs():
    """OMX_CONTRACT_PATH, then the directory omx-contract-domain names, then the installed default: each once, in order.

    PRE: none (pkg-config may be absent or fail; neither raises).
    POST: a non-empty list of distinct paths whose last element is INSTALLED_CONTRACT_DIR unless named earlier."""
    dirs = list(PATH)
    try:
        r = subprocess.run(["pkg-config", "--variable=contractdir", "omx-contract-domain"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            dirs.append(r.stdout.strip())
    except OSError:
        pass
    dirs.append(INSTALLED_CONTRACT_DIR)
    out = list(dict.fromkeys(dirs))
    assert out and len(set(out)) == len(out) and INSTALLED_CONTRACT_DIR in out, out
    return out


def domain_document(dom, package):
    """The bytes of <dom>/<dom>.json from the first search directory holding it; skips the test when none does.

    PRE: dom is a domain name, package the package that ships it.
    POST: the file's bytes, read unchanged; or unittest.SkipTest naming every directory searched and the package."""
    dirs = search_dirs()
    for d in dirs:
        p = os.path.join(d, dom, dom + ".json")
        if os.path.isfile(p):
            with open(p, "rb") as f:
                raw = f.read()
            assert isinstance(raw, bytes), p
            return raw
    raise unittest.SkipTest(f"no {dom}/{dom}.json in {':'.join(dirs)}: install {package}")


def _qualification_items(doc):
    """Adds to the qualification domain document the items plugin-qualify names but its domain does not publish yet.

    PRE: doc is the parsed qualification domain, with components.schemas.
    POST: every QUALIFICATION_* schema below is in doc's schemas; one the domain already published is left unchanged."""
    # plugin-qualify names the hosts an adapter runs a plugin under (QUALIFICATION_ADAPTER_HOSTS, spec section 3.4)
    # in its line 3, and the words of the pin verdicts and the history (QUALIFICATION_PIN_VERDICTS, _HISTORY_MOVES, _HISTORY_REASONS,
    # from plugin-qualify's pins-file.ts and history-adjust.ts); until its domain publishes the items the fixture adds them
    assert isinstance(doc.get("components", {}).get("schemas"), dict), "the qualification domain has no components.schemas"
    schemas = doc["components"]["schemas"]
    schemas.setdefault("QUALIFICATION_ADAPTER_HOSTS", {"oneOf": [{"const": h} for h in ("omx-clap-host", "mod-host", "jalv")]})
    schemas.setdefault("QUALIFICATION_PIN_VERDICTS", {"oneOf": [{"const": w} for w in ("in-process", "isolated", "refused")]})
    schemas.setdefault("QUALIFICATION_HISTORY_BLOCKERS",
                       {"oneOf": [{"const": w} for w in ("refused", "unknown", "no-deciding-reason")]})
    schemas.setdefault("QUALIFICATION_HISTORY_MOVES", {"oneOf": [{"const": w} for w in ("demote", "promote", "none")]})
    schemas.setdefault("QUALIFICATION_HISTORY_REASONS", {
        "oneOf": [{"const": "history." + w} for w in ("crashed", "xruns-grouped", "crashed-alone", "steady", "no-record",
                                                      "no-change", "not-liftable")]})
    assert all(k in schemas for k in ("QUALIFICATION_ADAPTER_HOSTS", "QUALIFICATION_PIN_VERDICTS",
                                      "QUALIFICATION_HISTORY_BLOCKERS", "QUALIFICATION_HISTORY_MOVES",
                                      "QUALIFICATION_HISTORY_REASONS")), sorted(schemas)


def contract_dir():
    """The contract directory assembled from the installed domains, once, in a temporary copy (the fixture adds the
    qualification items its domain does not publish yet); skips the test when a domain is not installed.

    PRE: none.
    POST: a temporary directory holding <dom>/<dom>.json for every DOMAIN_PACKAGE domain and HOSTING, the same path on
    every later call until remove(); or unittest.SkipTest, and nothing is created."""
    if "dir" in _contract:
        return _contract["dir"]
    docs = {dom: domain_document(dom, pkg) for dom, pkg in [*DOMAIN_PACKAGE.items(), (HOSTING, HOSTING_PACKAGE)]}
    root = tempfile.mkdtemp(prefix="pdq-contract-")
    for dom, raw in docs.items():
        os.makedirs(os.path.join(root, dom))
        if dom == "qualification":
            doc = json.loads(raw)
            _qualification_items(doc)
            raw = json.dumps(doc).encode()
        with open(os.path.join(root, dom, dom + ".json"), "wb") as f:
            f.write(raw)
    _contract["dir"] = root
    assert all(os.path.isfile(os.path.join(root, d, d + ".json")) for d in docs), root
    return root


def remove():
    """Deletes the directory contract_dir() made, if any.

    PRE: none.
    POST: no directory is cached; the next contract_dir() assembles a new one."""
    if "dir" in _contract:
        shutil.rmtree(_contract.pop("dir"), ignore_errors=True)
    assert "dir" not in _contract
