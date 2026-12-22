#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""TEST ONLY: this repository's CI never checks out or clones another repository's source (owner ruling 2026-12-17, 3b,
with no exception): what it needs of another component comes from that component's packages, plugin-hostd's tests
included (plugin-hostd-tests, run by make check-hostd over this build's reader).

Every workflow under .github/workflows and .forgejo/workflows is read as text: a checkout step that names a
`repository:`, or a `git clone` of anything but the run's own repository (`${{ github.repository }}`) or the CI's
operations tooling (`$OPS_REPO`, which the one shared Forgejo workflow runs and which is no component's source), fails
by file and line.
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW_DIRS = (os.path.join(ROOT, ".github", "workflows"), os.path.join(ROOT, ".forgejo", "workflows"))
# the run's own repository and the CI's tooling: the two clones a workflow may hold
OWN = (r"\$\{\{\s*github\.repository\s*\}\}", r"\$OPS_REPO\b")


def findings(name, text):
    """The lines of one workflow that fetch another repository's source.

    PRE: name labels the text; text is a workflow file's contents.
    POST: a list of "<name>:<line>: <why>" strings, empty when the workflow fetches no sibling."""
    assert isinstance(name, str) and isinstance(text, str), (name, type(text))
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        code = line.split("#", 1)[0]
        if re.search(r"(^|[\s{,])repository\s*:", code):
            out.append("%s:%d: a checkout names another repository: %s" % (name, n, line.strip()))
        if re.search(r"\bgit\s+clone\b", code) and not any(re.search(p, code) for p in OWN):
            out.append("%s:%d: a clone of another repository: %s" % (name, n, line.strip()))
    assert all(isinstance(f, str) for f in out), out
    return out


class NoSiblingSource(unittest.TestCase):
    def test_no_workflow_fetches_a_siblings_source(self):
        """the workflows of this tree check out and clone no other repository"""
        seen, found = 0, []
        for d in WORKFLOW_DIRS:
            if not os.path.isdir(d):
                continue
            for f in sorted(os.listdir(d)):
                if f.endswith((".yml", ".yaml")):
                    seen += 1
                    with open(os.path.join(d, f), encoding="utf-8") as fh:
                        found += findings(os.path.relpath(os.path.join(d, f), ROOT), fh.read())
        self.assertGreater(seen, 0, "no workflow was read: the check would pass on nothing")
        self.assertEqual(found, [], "\n".join(found))

    def test_a_planted_sibling_checkout_and_clone_are_found(self):
        """the sabotage arm: the two forms the CI used to fetch plugin-hostd are each found; the run's own and the
        tooling's clones are not"""
        planted = ("      - uses: actions/checkout@v4\n"
                   "        with: {repository: Open-Mixer/plugin-hostd, path: siblings/plugin-hostd}\n"
                   "      - run: git clone -q https://git.0cs.lan/Open-Mixer/plugin-hostd.git siblings/plugin-hostd\n")
        self.assertEqual(len(findings("planted.yml", planted)), 2, findings("planted.yml", planted))
        own = ('          git clone -q "https://git.0cs.lan/${{ github.repository }}.git" "$GITHUB_WORKSPACE"\n'
               '          git clone -q --depth 1 -b "$OPS_REF" "https://x@git.0cs.lan/$OPS_REPO.git" "$RUNNER_TEMP/ops"\n'
               '      # a comment naming repository: is no checkout\n')
        self.assertEqual(findings("own.yml", own), [])


if __name__ == "__main__":
    unittest.main()
