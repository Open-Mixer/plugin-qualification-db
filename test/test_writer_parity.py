#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The C writer and the Python writer give the same layer (this repository's qualification store spec, section 6.1).

    test_writer_parity.py <plugin-qualification-db> <contract-dir> [<class>/<set> ...]

Both writers are fed the same record sets, record by record into a user layer each: the command's put, delete and
no-figures, and tools/qualification_db.py's put, delete and put_no_figures. After the puts, and again after deletes and
records with no figures, the two layers must hold the same rows: sqldiff prints nothing (when it is installed) and the
dumps (every statement of iterdump, in order, and user_version) are equal. A refusal fed to both is refused by both by
the same name, and leaves both layers as they were; a crash record (section 3.12) is put alike, and one
that cannot be verified is refused by both by one name. So is what the layer itself refuses: another program that holds
it, an older one that cannot be migrated or copied, a file that is no layer. With no set named, one set of each class is
fed whole: the Pi 5 (rpi5) set and the x86-64 (fedora44) set below. Exit 0 when every set gives the same layer, 1 naming
the first difference.
"""
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "tools"))
sys.dont_write_bytecode = True
import qualification_db as q  # noqa: E402

SETS = ("rpi5/zynthian-vangelis-grid-48000-256", "x86-64/fedora44-48000-256")
SUFFIX = ".qualification.json"
AT = "2026-01-01T00:00:00Z"


def dump(path):
    with sqlite3.connect(path) as db:
        return [f"PRAGMA user_version = {db.execute('PRAGMA user_version').fetchone()[0]}"] + list(db.iterdump())


def same(a, b, what):
    """None when the layers hold the same rows, else the first difference"""
    if shutil.which("sqldiff"):
        r = subprocess.run(["sqldiff", a, b], capture_output=True, text=True)
        if r.returncode != 0 or r.stdout:
            return f"{what}: sqldiff: {(r.stdout or r.stderr).splitlines()[:3]}"
    da, db = dump(a), dump(b)
    for i, (x, y) in enumerate(zip(da, db)):
        if x != y:
            return f"{what}: statement {i} differs:\n  python: {x[:300]}\n  c:      {y[:300]}"
    if len(da) != len(db):
        return f"{what}: python {len(da)} statements, c {len(db)}"
    return None


def c_run(cmd, args, stdin=None):
    r = subprocess.run([cmd] + args, input=stdin, capture_output=True)
    return r.returncode, r.stderr.decode(errors="replace")


def py_refusal(fn):
    try:
        fn()
    except q.Refusal as e:
        return e.name
    return None


def c_refusal(rc, err):
    if rc == 0:
        return None
    pre = "plugin-qualification-db: refused: "
    line = err.strip().splitlines()[-1] if err.strip() else ""
    return line[len(pre):].split(":", 1)[0] if line.startswith(pre) else f"(exit {rc}: {line})"


def marks(i):
    """the marks of the i-th put (section 3.11): every third a quick record measured under load, the rest full"""
    return ("quick", 1) if i % 3 == 0 else ("full", 0)


PACKAGE = {"format": "rpm", "name": "lsp-plugins-lv2", "version": "1.2.23", "release": "1.fc45", "distro": "fc45", "arch": "x86_64"}
# what the i-th put says of the binary's package: nothing, no package owns it, a package, one whose manager states only its name
PACKAGES = ({}, {"package": None}, {"package": PACKAGE}, {"package": {**PACKAGE, "release": None, "distro": None, "arch": None}})
# a package both writers refuse: a part left out, a part unknown, a null where a name is owed, no object
BAD_PACKAGES = ({k: v for k, v in PACKAGE.items() if k != "arch"}, {**PACKAGE, "epoch": "1"}, {**PACKAGE, "name": None}, "lsp-plugins")


def feed(cmd, cdir, cls, setdir, work):
    files = sorted((f for f in os.listdir(setdir) if f.endswith(SUFFIX)), key=os.fsencode)
    pyroot, croot = os.path.join(work, "py"), os.path.join(work, "c")
    os.makedirs(pyroot)
    os.makedirs(croot)
    pylayer, clayer = os.path.join(pyroot, q.LAYER_FILE), os.path.join(croot, q.LAYER_FILE)
    keys = []
    for i, f in enumerate(files):
        depth, under_load = marks(i)
        offer = f[: -len(SUFFIX)].rpartition(".")[2]
        with open(os.path.join(setdir, f), "rb") as fh:
            rec = json.load(fh)
        put_args = ["put", "--scope", "user", "--offer", offer, "--host-class", cls, "--depth", depth, "--under-load", str(under_load),
                    "--root", croot, "--contract-dir", cdir]
        for bad in BAD_PACKAGES if i == 0 else ():
            br = {**rec, "package": bad}
            pr = py_refusal(lambda: q.put(br, scope="user", offer=offer, host_class=cls, depth=depth, under_load=under_load,
                                          contract_dir=cdir, root=pyroot))
            cr = c_refusal(*c_run(cmd, put_args, json.dumps(br).encode()))
            if pr is None or pr != cr:
                return f"{cls}/{f}: package {bad!r}: python refused {pr}, c {cr}"
        rec.update(PACKAGES[i % len(PACKAGES)])
        data = json.dumps(rec).encode()
        pr = py_refusal(lambda: q.put(rec, scope="user", offer=offer, host_class=cls, depth=depth, under_load=under_load,
                                      contract_dir=cdir, root=pyroot))
        cr = c_refusal(*c_run(cmd, put_args, data))
        if pr != cr:
            return f"{cls}/{f}: python refused {pr}, c {cr}"
        if pr is None:
            b = q.as_pinned(rec)["binary"]
            keys.append((b["sha256"], rec["plugin"]["format"], rec["plugin"]["id"], offer))
    if not keys:
        return f"{setdir}: no record was put"
    feed.puts, feed.refused = len(keys), len(files) - len(keys)
    d = same(pylayer, clayer, f"{cls}: {len(keys)} puts")
    if d:
        return d
    # a record put twice is one record
    f = files[0]
    with open(os.path.join(setdir, f), "rb") as fh:
        data = fh.read()
    offer = f[: -len(SUFFIX)].rpartition(".")[2]
    q.put(json.loads(data), scope="user", offer=offer, host_class=cls, depth="full", under_load=0, contract_dir=cdir, root=pyroot)
    rc, err = c_run(cmd, ["put", "--scope", "user", "--offer", offer, "--host-class", cls, "--depth", "full", "--under-load", "0",
                          "--root", croot, "--contract-dir", cdir], data)
    if rc != 0:
        return f"{cls}/{f}: the second put was refused: {err}"
    d = same(pylayer, clayer, f"{cls}: a record put again")
    if d:
        return d
    # deletes, a key the layer does not hold among them, and records with no figures
    for sha, fmt, uri, offer in keys[::7] + [("0" * 64, "lv2", "urn:absent", "default")]:
        q.delete(scope="user", sha256=sha, format=fmt, uri=uri, offer=offer, host_class=cls, root=pyroot, contract_dir=cdir)
        rc, err = c_run(cmd, ["delete", "--scope", "user", "--sha256", sha, "--format", fmt, "--uri", uri, "--offer", offer,
                              "--host-class", cls, "--root", croot, "--contract-dir", cdir])
        if rc != 0:
            return f"{cls}: delete {uri}: {err}"
    for i, (sha, fmt, uri, offer) in enumerate(keys[1:4]):
        reason = ("probe.crashed", "probe.timeout", "probe.memory-limit")[i]
        files_ = [("lib/a.so", sha), ("lib/b.so", "f" * 64)]
        q.put_no_figures(scope="user", format=fmt, uri=uri, host="omx-clap-host", reason=reason, files=files_, at=AT,
                         contract_dir=cdir, root=pyroot)
        rc, err = c_run(cmd, ["no-figures", "--scope", "user", "--format", fmt, "--uri", uri, "--host", "omx-clap-host",
                              "--reason", reason, "--at", AT, "--root", croot, "--contract-dir", cdir]
                        + [a for p, s in files_ for a in ("--file", f"{p}={s}")])
        if rc != 0:
            return f"{cls}: no-figures {uri}: {err}"
    d = same(pylayer, clayer, f"{cls}: after deletes and records with no figures")
    if d:
        return d
    # a refusal is refused by both by one name and writes nothing
    rec = json.loads(data)
    rec["verdicts"][0]["rating"] = "excellent"
    pr = py_refusal(lambda: q.put(rec, scope="user", offer=offer, host_class=cls, depth="full", under_load=0, contract_dir=cdir,
                                  root=pyroot))
    cr = c_refusal(*c_run(cmd, ["put", "--scope", "user", "--offer", offer, "--host-class", cls, "--depth", "full",
                                "--under-load", "0", "--root", croot, "--contract-dir", cdir], json.dumps(rec).encode()))
    if pr != "word-unknown" or cr != "word-unknown":
        return f"{cls}: a word outside its domain: python refused {pr}, c {cr}"
    # the marks are refused by both by one name: a depth no item holds, an under_load that is not 0 or 1
    for depth, under_load, name in (("deep", 0, "word-unknown"), ("full", 2, "field-type")):
        pr = py_refusal(lambda: q.put(json.loads(data), scope="user", offer=offer, host_class=cls, depth=depth,
                                      under_load=under_load, contract_dir=cdir, root=pyroot))
        cr = c_refusal(*c_run(cmd, ["put", "--scope", "user", "--offer", offer, "--host-class", cls, "--depth", depth,
                                    "--under-load", str(under_load), "--root", croot, "--contract-dir", cdir], data))
        if pr != name or cr != name:
            return f"{cls}: the marks {depth}/{under_load}: python refused {pr}, c {cr}, want {name}"
    d = same(pylayer, clayer, f"{cls}: after a refusal")
    if d:
        return d
    # section 3.12: a crash record is put by both alike; one that cannot be verified is refused by both by one name
    offer = f[: -len(SUFFIX)].rpartition(".")[2]
    block = {"step": "reactivate", "rate": 44100, "fromRate": 192000, "quantum": 512, "signal": "SIGSEGV",
             "detail": "deactivate, then activate(44100, 512, 512) after 192000 Hz",
             "reproducer": "plugin-hostd-probe run --rates 192000,44100 --quantum 512 --out repro.probe.json x.clap y",
             "log": {"file": "x.stderr.0123456789ab.log", "sha256": "ab" * 32}}

    def crashed(crash=block, outcome="probe.crashed"):
        r = json.loads(data)
        r["probe"]["outcome"] = outcome
        if crash is not None:
            r["crash"] = crash
        r["verdicts"][0].update(measured=True, rating="unsuitable", qualified=False, deciding="probe.crashed")
        r["verdicts"][0]["reasons"].append({"dimension": "stability", "rating": "unsuitable", "code": "probe.crashed",
                                            "params": {"step": "reactivate", "signal": "SIGSEGV"}})
        return r
    no_repro = {k: v for k, v in block.items() if k != "reproducer"}
    for what, rec, name in (("no block", crashed(None), "field-absent"), ("no reproducer", crashed(no_repro), "field-absent"),
                            ("a block on probe.ok", crashed(outcome="probe.ok"), "crash-not-crashed")):
        pr = py_refusal(lambda: q.put(rec, scope="user", offer=offer, host_class=cls, depth="full", under_load=0,
                                      contract_dir=cdir, root=pyroot))
        cr = c_refusal(*c_run(cmd, ["put", "--scope", "user", "--offer", offer, "--host-class", cls, "--depth", "full",
                                    "--under-load", "0", "--root", croot, "--contract-dir", cdir], json.dumps(rec).encode()))
        if pr != name or cr != name:
            return f"{cls}: a crash record with {what}: python refused {pr}, c {cr}, want {name}"
    rec = crashed()
    q.put(rec, scope="user", offer=offer, host_class=cls, depth="full", under_load=0, contract_dir=cdir, root=pyroot)
    rc, err = c_run(cmd, ["put", "--scope", "user", "--offer", offer, "--host-class", cls, "--depth", "full", "--under-load", "0",
                          "--root", croot, "--contract-dir", cdir], json.dumps(rec).encode())
    if rc != 0:
        return f"{cls}: the crash record was refused by the C writer: {err}"
    return same(pylayer, clayer, f"{cls}: after a crash record")


def layer_refusals(cmd, cdir, work):
    """What the layer itself refuses, by the same name from both writers: a delete into the same layer, held by another
    program or not. The differences, one line each."""
    root = os.path.join(work, "today")
    q.put_no_figures(scope="user", format="clap", uri="urn:some-plugin", host="omx-clap-host", reason="probe.crashed",
                     files=[("lib/a.so", "a" * 64)], at=AT, contract_dir=cdir, root=root)
    today = os.path.join(root, q.LAYER_FILE)
    with open(os.path.join(REPO, "tools", "testdata", "store-v1", "store.sql"), encoding="utf-8") as f:
        v1 = f.read()

    def layer(path, sql=v1, edit=""):
        """an older layer (tools/testdata/store-v1), or today's with an edit"""
        if sql is None:
            shutil.copy(today, path)
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.executescript((sql or "") + edit)
            db.commit()

    def no_store(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("not a database\n" * 100)

    def no_backup(path):
        layer(path)
        os.mkdir(path + ".user_version-1")

    bad = []
    renamed = "UPDATE reason SET code = 'hosting.memory.renamed-away' WHERE code = 'hosting.memory.unmeasured';"
    for i, (what, make, begin, name) in enumerate((
            ("a layer another program holds", lambda p: layer(p, None), "BEGIN EXCLUSIVE", "qualification-db.busy"),
            ("an older layer another program holds", layer, "BEGIN IMMEDIATE", "qualification-db.busy"),
            ("an older layer with a word no item holds", lambda p: layer(p, edit=renamed), None, "migration-word-unknown"),
            ("an older layer whose backup cannot be written", no_backup, None, "qualification-db.unreadable"),
            ("a file that is no database", no_store, None, "not-a-store"),
            ("a database that is no store", lambda p: layer(p, None, "PRAGMA user_version = 0;"), None, "not-a-store"),
            ("a layer of a later version", lambda p: layer(p, None, "PRAGMA user_version = 99;"), None, "schema-other"),
            ("a base", lambda p: layer(p, None, "UPDATE store_info SET user_layer = 0;"), None, "not-a-user-layer"))):
        said = []
        for who in ("python", "c"):
            root = os.path.join(work, f"{i}-{who}")
            os.makedirs(root)
            path = os.path.join(root, q.LAYER_FILE)
            make(path)
            with open(path, "rb") as f:
                before = f.read()
            with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as other:
                if begin:
                    other.execute(begin)
                if who == "python":
                    said.append(py_refusal(lambda: q.delete(scope="user", sha256="0" * 64, format="lv2", uri="urn:absent",
                                                            offer="default", host_class="rpi5", root=root, contract_dir=cdir)))
                else:
                    said.append(c_refusal(*c_run(cmd, ["delete", "--scope", "user", "--sha256", "0" * 64, "--format", "lv2",
                                                       "--uri", "urn:absent", "--offer", "default", "--host-class", "rpi5",
                                                       "--root", root, "--contract-dir", cdir])))
            with open(path, "rb") as f:
                if f.read() != before:
                    bad.append(f"{what}: the {who} writer's refusal changed the layer")
        if said != [name, name]:
            bad.append(f"{what}: python refused {said[0]}, c {said[1]}, want {name}")
    return bad


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, cdir, sets = os.path.abspath(argv[0]), argv[1], argv[2:] or list(SETS)
    bad = 0
    work = tempfile.mkdtemp(prefix="pqdb-parity-")
    try:
        differ = layer_refusals(cmd, cdir, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for d in differ or [None]:
        print(f"not ok refusals of a layer: {d}" if d else "ok     refusals of a layer: both writers give each one the same name")
    bad = 1 if differ else 0
    for s in sets:
        cls = s.split("/")[0]
        work = tempfile.mkdtemp(prefix="pqdb-parity-")
        try:
            d = feed(cmd, cdir, cls, os.path.join(REPO, "records", s), work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if d:
            print(f"not ok parity {s}: {d}")
            bad = 1
        else:
            print(f"ok     parity {s}: {feed.puts} records put ({feed.refused} refused by both), the C and the Python "
                  "writer give the same layer")
    return bad


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
