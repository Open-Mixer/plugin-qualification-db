#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The plugins a device holds, for tools/rpi5/coverage-gap.py. Run on the device; it reads and writes nothing else.

    device-inventory.py [--no-lilv] <dir>...      (the dirs `plugin-hostd --search-path` prints)

Prints one JSON document: every LV2 bundle (<name>.lv2 directly under a dir) with the SHA-256 of each of its files,
relative to the bundle, and the URIs of the plugins it holds (a bundle holding no plugin, a preset or a
widget bundle, is listed with no files); and every CLAP file (*.clap under a dir) with its SHA-256.
A bundle's plugins are read with lilv when python3-lilv is installed (the URIs the host itself sees), else from the
bundle's .ttl files: each subject typed lv2:Plugin. --no-lilv takes the .ttl reading always. A bundle named twice (the
same name in two dirs) is taken from the first dir, as the hosts' search order does.
"""
import hashlib
import json
import os
import re
import sys
import urllib.parse

LV2_PLUGIN = re.compile(r"<([^>]+)>\s+(?:a|rdf:type)\s+(?:lv2:Plugin|<http://lv2plug\.in/ns/lv2core#Plugin>)")


def sha(path):
    """The SHA-256 of a file's bytes.
    PRE: path names a readable file.
    POST: its hex digest."""
    assert os.path.isfile(path), "path names a file"
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    d = h.hexdigest()
    assert len(d) == 64, "a SHA-256 hex digest"
    return d


def files_of(bundle):
    """Every file of a bundle and its SHA-256.
    PRE: bundle names a directory.
    POST: {path relative to the bundle, "/"-separated: sha256}, symlinks followed."""
    assert os.path.isdir(bundle), "bundle names a directory"
    out = {}
    for d, _, files in os.walk(bundle, followlinks=True):
        for f in files:
            p = os.path.join(d, f)
            if os.path.isfile(p):
                out[os.path.relpath(p, bundle).replace(os.sep, "/")] = sha(p)
    assert all(not k.startswith("/") and ".." not in k.split("/") for k in out), "paths relative to the bundle"
    return out


def ttl_plugins(bundle):
    """The URIs of the plugins a bundle's .ttl files name.
    PRE: bundle names a directory.
    POST: each subject typed lv2:Plugin, in file order, once."""
    assert os.path.isdir(bundle), "bundle names a directory"
    uris = []
    for f in sorted(os.listdir(bundle)):
        if f.endswith(".ttl"):
            with open(os.path.join(bundle, f), encoding="utf-8", errors="replace") as fh:
                for m in LV2_PLUGIN.finditer(fh.read()):
                    if m.group(1) not in uris:
                        uris.append(m.group(1))
    assert len(uris) == len(set(uris)), "each URI once"
    return uris


def lilv_plugins(dirs):
    """The plugins of the dirs as lilv reads them.
    PRE: dirs a list of directories.
    POST: {real path of a bundle: [uri]}, or None when python3-lilv is not installed."""
    assert isinstance(dirs, list), "dirs is a list"
    try:
        import lilv
    except ImportError:
        return None
    # only the dirs that hold LV2 bundles: lilv reads every entry of LV2_PATH as a bundle, a CLAP file too
    lv2_dirs = [d for d in dirs if os.path.isdir(d) and any(n.endswith(".lv2") for n in os.listdir(d))]
    os.environ["LV2_PATH"] = os.pathsep.join(lv2_dirs)
    w = lilv.World()
    w.load_all()
    out = {}
    for p in w.get_all_plugins():
        b = urllib.parse.unquote(urllib.parse.urlparse(str(p.get_bundle_uri())).path).rstrip("/")
        out.setdefault(os.path.realpath(b), []).append(str(p.get_uri()))
    assert all(os.path.isabs(b) and isinstance(u, list) for b, u in out.items()), "{real path of a bundle: [uri]}"
    return out


def main(argv):
    """The command.
    PRE: argv the dirs, and --no-lilv.
    POST: the inventory document printed; 0."""
    assert isinstance(argv, list), "argv is a list"
    no_lilv = "--no-lilv" in argv
    dirs = [d for d in argv if d != "--no-lilv"]
    by_lilv = None if no_lilv else lilv_plugins(dirs)
    inv = {"schema": "rpi5-device-inventory/1", "dirs": dirs, "plugins_from": "ttl" if by_lilv is None else "lilv",
           "lv2": {}, "clap": {}}
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            p = os.path.join(d, name)
            if name.endswith(".lv2") and os.path.isdir(p) and name not in inv["lv2"]:
                plugins = (by_lilv.get(os.path.realpath(p), []) if by_lilv is not None else ttl_plugins(p))
                inv["lv2"][name] = {"dir": d, "files": files_of(p) if plugins else {}, "plugins": sorted(plugins)}
        for r, _, files in os.walk(d, followlinks=True):
            if r.endswith(".lv2") or ".lv2" + os.sep in r:
                continue
            for f in files:
                if f.endswith(".clap") and f not in inv["clap"] and os.path.isfile(os.path.join(r, f)):
                    inv["clap"][f] = sha(os.path.join(r, f))
    assert all(len(h) == 64 for h in inv["clap"].values()), "every CLAP file with its SHA-256"
    json.dump(inv, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
