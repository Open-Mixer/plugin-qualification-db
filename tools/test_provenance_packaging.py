#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The record check (tools/check-records.py) and the base database (tools/records-db.py) read the `qualification` and the
`machine` domain, both plugin-qualification's: the build requires plugin-qualification-contract by its bare name (no
OpenMixer version is written by hand: the build installs the lower level's published package), the reader requires it the
same way, and the packages the two domains left (plugin-qualify-contract, plugin-hostd-contract) are named nowhere: no
BuildRequires, no Requires, and no Breaks, Replaces, Conflicts or Provides stands for them.

    python3 -m unittest tools/test_provenance_packaging.py
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# the packages that shipped one of the two domains before plugin-qualification-contract
LEFT = ("plugin-qualify-contract", "plugin-hostd-contract")


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class Packaging(unittest.TestCase):
    def test_the_spec_builds_against_the_contract_of_both_domains_and_the_reader_requires_it(self):
        spec = read("packaging/plugin-qualification-db-base.spec").split("%changelog")[0]
        self.assertRegex(spec, re.compile(r"^BuildRequires: plugin-qualification-contract$", re.M))
        lib = spec.split("%package -n libplugin-qualification-db\n")[1].split("%description")[0]
        self.assertRegex(lib, re.compile(r"^Requires: plugin-qualification-contract$", re.M))
        for pkg in LEFT:
            self.assertNotIn(pkg, spec)

    def test_debian_builds_against_the_contract_of_both_domains_and_the_reader_depends_on_it(self):
        control = read("debian/control")
        source = control.split("\n\n")[0]
        self.assertRegex(source, r"(?m)[\s,]plugin-qualification-contract(,|$)")
        self.assertNotRegex(control, r"plugin-qualification-contract \(")
        lib = control.split("Package: libplugin-qualification-db0\n")[1].split("\nPackage:")[0]
        self.assertRegex(lib, r"(?m)^Depends: .*[\s,]plugin-qualification-contract(,|$)")
        for pkg in LEFT:
            self.assertNotIn(pkg, control)

    def test_no_relation_stands_for_the_packages_the_domains_left(self):
        for rel in ("packaging/plugin-qualification-db-base.spec", "debian/control", "debian/rules", "tools/sets.py"):
            for line in read(rel).splitlines():
                if re.match(r"^\s*(Breaks|Replaces|Conflicts|Provides|Obsoletes):", line):
                    for pkg in LEFT:
                        self.assertNotIn(pkg, line, rel)


if __name__ == "__main__":
    unittest.main()
