# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The golden `qualification` domain of the tests: the items tools/check-records.py reads (a provenance's two, and a comparison's hosts), frozen from
plugin-qualify's domain 1.4.0 (2d6aefc) before the domain moved to plugin-hostd. A test that runs the record check takes
it as OMX_CONTRACT_PATH, where the check looks first, so no test reads an installed domain."""
import json
import os

HOST_PROFILES = ("omx-clap-host", "openmixer-console", "openmixer-pi-4gb", "openmixer-pi-8gb")  # QUALIFICATION_HOST_PROFILES
HOST_CLASSES = ("rpi5", "x86-64")  # QUALIFICATION_HOST_CLASSES
ADAPTER_HOSTS = ("omx-clap-host", "mod-host", "jalv", "plugin-hostd")  # QUALIFICATION_ADAPTER_HOSTS (domain 0.2.0), the comparison hosts


def write_domain(root, profiles=HOST_PROFILES, classes=HOST_CLASSES, hosts=ADAPTER_HOSTS):
    """A contract directory holding a qualification domain with these three items, as OMX_CONTRACT_PATH stands for one.

    PRE: root is a directory path (created when absent); profiles, classes and hosts are sequences of words (checked).
    POST: root holds qualification/qualification.json with the three items, their words in the order given; returns root."""
    if not all(isinstance(ws, (tuple, list)) and all(isinstance(w, str) for w in ws) for ws in (profiles, classes, hosts)):
        raise ValueError("write_domain: the items' words are sequences of strings")
    os.makedirs(os.path.join(root, "qualification"), exist_ok=True)
    doc = {"components": {"schemas": {
        "QUALIFICATION_HOST_PROFILES": {"oneOf": [{"const": w, "title": w} for w in profiles]},
        "QUALIFICATION_HOST_CLASSES": {"oneOf": [{"const": w, "title": w} for w in classes]},
        "QUALIFICATION_ADAPTER_HOSTS": {"oneOf": [{"const": w, "title": w} for w in hosts]}}}}
    with open(os.path.join(root, "qualification", "qualification.json"), "w", encoding="utf-8") as f:
        json.dump(doc, f)
    assert os.path.isfile(os.path.join(root, "qualification", "qualification.json")), root
    return root
