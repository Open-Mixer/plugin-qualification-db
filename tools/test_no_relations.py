#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""No relations between this source's packages, and none to the older per-set names.

    python3 -m unittest tools/test_no_relations.py

The packages of this source carry no Provides, Replaces, Breaks or Conflicts (Debian) and no Provides, Obsoletes or
Conflicts (RPM): not on each other, not on the names the records were published under before, one package per set
(plugin-qualification-db-<class>-<set>, omx-qualification-<class>-<set>). Those names are pruned from the channel, not
taken over in code. The one relation is the upgrade path of the records package the naming standard renamed
(tools/sets.py upgrade_path, omx-contract docs/naming.md rule 6), for one release; the writer package refuses the callers
older than its own command line (tools/sets.py refuses_old_callers). A package states its dependencies with no version written by hand (tools/test_sets.py,
Dependencies); debian/rules writes no substvar and the spec has no generated block.
"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from sets import (OLD_CALLERS_DEB, OLD_CALLERS_RPM, PACKAGE, UPGRADE_PATH_DEB, UPGRADE_PATH_RPM, WRITER,  # noqa: E402
                  refuses_old_callers, upgrade_path)
OLD_NAMES = re.compile(r"(plugin-qualification-db|omx-qualification)-(x86-64|rpi5)\b")
DEB_FIELDS = ("Provides", "Replaces", "Breaks", "Conflicts")
RPM_FIELDS = ("Provides", "Obsoletes", "Conflicts")


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


class NoRelations(unittest.TestCase):
    def test_debian_control_has_no_relation_field(self):
        found = []
        for stanza in read("debian", "control").strip().split("\n\n"):
            name = re.search(r"^Package: *(\S+)", stanza, re.M)
            for field in DEB_FIELDS:
                value = re.search(rf"^{field}: *(.*?) *$", stanza, re.M)
                if value and not (name and (name.group(1) == PACKAGE and upgrade_path(UPGRADE_PATH_DEB, field, value.group(1))
                                            or name.group(1) == WRITER and refuses_old_callers(OLD_CALLERS_DEB, field, value.group(1)))):
                    found.append(f"{name.group(1) if name else 'source'}: {field}")
        self.assertEqual(found, [])

    def test_the_spec_has_no_relation_line(self):
        found = [l for l in read("packaging", "plugin-qualification-db-base.spec").split("\n")
                 if re.match(rf"({'|'.join(RPM_FIELDS)}):", l)
                 and not upgrade_path(UPGRADE_PATH_RPM, l.split(":", 1)[0], l.split(":", 1)[1])
                 and not refuses_old_callers(OLD_CALLERS_RPM, l.split(":", 1)[0], l.split(":", 1)[1])]
        self.assertEqual(found, [])

    def test_no_old_per_set_name_is_named_in_the_packaging(self):
        for path in (("debian", "control"), ("packaging", "plugin-qualification-db-base.spec")):
            self.assertIsNone(OLD_NAMES.search(read(*path)), "/".join(path))

    def test_debian_rules_writes_no_substvar(self):
        self.assertNotIn("substvars", read("debian", "rules"))


if __name__ == "__main__":
    unittest.main()
