#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The record check (tools/check-records.py) and the base database (tools/records-db.py) read the `qualification` domain,
plugin-qualification's since user_version 6 (QUALIFICATION_DEPTHS), and the `machine` domain, plugin-hostd's: the build
requires plugin-qualification-contract and plugin-hostd-contract by their bare names (no OpenMixer version is written by
hand: the build installs the lower level's published package), the reader requires plugin-qualification-contract the
same way, and no Breaks, Replaces, Conflicts or Provides stands for the package the domain left (plugin-qualify-contract).

    python3 -m unittest tools/test_provenance_packaging.py
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class Packaging(unittest.TestCase):
    def test_the_spec_builds_against_both_contracts_and_the_reader_requires_the_qualification_one(self):
        spec = read("packaging/plugin-qualification-db-base.spec").split("%changelog")[0]
        for pkg in ("plugin-qualification-contract", "plugin-hostd-contract"):
            self.assertRegex(spec, re.compile(rf"^BuildRequires: {pkg}$", re.M))
        lib = spec.split("%package -n libplugin-qualification-db\n")[1].split("%description")[0]
        self.assertRegex(lib, re.compile(r"^Requires: plugin-qualification-contract$", re.M))
        self.assertNotIn("plugin-qualify-contract", spec)

    def test_debian_builds_against_both_contracts_and_the_reader_depends_on_the_qualification_one(self):
        control = read("debian/control")
        for pkg in ("plugin-qualification-contract", "plugin-hostd-contract"):
            self.assertRegex(control, rf"(?m)[\s,]{pkg}(,|$)")
            self.assertNotRegex(control, rf"{pkg} \(")
        lib = control.split("Package: libplugin-qualification-db0\n")[1].split("\nPackage:")[0]
        self.assertRegex(lib, r"(?m)^Depends: .*[\s,]plugin-qualification-contract(,|$)")
        self.assertNotIn("plugin-qualify-contract", control)

    def test_no_relation_stands_for_the_old_package(self):
        for rel in ("packaging/plugin-qualification-db-base.spec", "debian/control", "debian/rules", "tools/sets.py"):
            for line in read(rel).splitlines():
                if re.match(r"^\s*(Breaks|Replaces|Conflicts|Provides|Obsoletes):", line):
                    self.assertNotIn("qualify-contract", line, rel)


if __name__ == "__main__":
    unittest.main()
