/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/* The reader's tests (this repository's qualification store spec, section 8, change 3). The numbers are the spec's;
 * 17 and 18 are the adapter code's parts and the verdict lookup. 11's symbol check and 14, the command, are in
 * test_nm.sh and test_command.sh.
 *   test_reader <fixture dir> <contract fixtures dir>           every test but the scopes
 *   test_reader <fixture dir> <contract fixtures dir> scopes    11 (no environment) and 15, under test/shim.so */
#define _GNU_SOURCE
#include <plugin-hostd/pqdb.h>

#include <dirent.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <locale.h>
#include <math.h>
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static const char *FX, *CT;
static const char *skip_reason;
static int checks, failures;

#define CHECK(cond, ...) do { checks++; if (!(cond)) { failures++; \
    printf("  FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); printf("       " __VA_ARGS__); printf("\n"); } } while (0)

static char *fx(const char *name)
{
    static char b[8][1024];
    static int n;
    char *p = b[n++ & 7];
    snprintf(p, 1024, "%s/%s", FX, name);
    return p;
}
static char *contract(const char *name)
{
    static char b[4][1024];
    static int n;
    char *p = b[n++ & 3];
    snprintf(p, 1024, "%s/%s", CT, name);
    return p;
}
#define GOOD contract("contract-good")

static const char *sha_of(char c)
{
    static char b[4][65];
    static int n;
    char *p = b[n++ & 3];
    memset(p, c, 64);
    p[64] = 0;
    return p;
}
#define SHA(c) sha_of(c)

/* Pre: path names a regular file or nothing. Post: the file's bytes and *len their count, NUL-terminated (trace_hit
 * runs strstr over them: an unterminated buffer read past its end and crashed the scopes arm); NULL and *len 0 when
 * the file cannot be opened. */
static char *slurp(const char *path, size_t *len)
{
    FILE *f = fopen(path, "rb");
    char *b;
    long n;
    if (!f) { *len = 0; return NULL; }
    fseek(f, 0, SEEK_END); n = ftell(f); fseek(f, 0, SEEK_SET);
    b = malloc((size_t)n + 1);
    if (!b) { fclose(f); *len = 0; return NULL; }
    *len = fread(b, 1, (size_t)n, f);
    b[*len] = '\0';
    fclose(f);
    return b;
}
static void copy(const char *from, const char *to)
{
    size_t n;
    char *b = slurp(from, &n);
    FILE *f = fopen(to, "wb");
    if (b && f) fwrite(b, 1, n, f);
    if (f) fclose(f);
    free(b);
}
static int same_file(const char *a, const char *b)
{
    size_t na, nb;
    char *x = slurp(a, &na), *y = slurp(b, &nb);
    int eq = x && y && na == nb && memcmp(x, y, na) == 0;
    free(x); free(y);
    return eq;
}
static char tmp_made[64][256];
static int tmp_n;
static char *tmpdir(void)
{
    const char *base = getenv("TMPDIR");
    char *p = tmp_made[tmp_n++];
    snprintf(p, 256, "%s/pqdb-test-XXXXXX", base && *base ? base : "/tmp");
    if (!mkdtemp(p)) { perror("mkdtemp"); exit(2); }
    return p;
}
static void tmp_clean(void)
{
    char cmd[300];
    for (int i = 0; i < tmp_n; i++) {
        snprintf(cmd, sizeof cmd, "rm -rf '%s'", tmp_made[i]);
        if (system(cmd)) perror("rm");
    }
}
static char *under(const char *dir, const char *name)
{
    static char b[8][512];
    static int n;
    char *p = b[n++ & 7];
    snprintf(p, 512, "%s/%s", dir, name);
    return p;
}
static void mkdirs(const char *path)
{
    char cmd[1200];
    snprintf(cmd, sizeof cmd, "mkdir -p '%s'", path);
    if (system(cmd)) exit(2);
}

/* the rows a walk gives */
typedef struct {
    char layer[8], sha[65], format[8], uri[64], offer[16], cls[16], set[64], outcome[32];
    char pkg[6][32];
    char bpath[64], layout_scheme[32], layout_sha[65], tested[32], depth[16];
    int unpinnable, under_load;
    int rate, quantum, cost_p, has_cost, has_latency, has_memory;
    double median, p_ns;
    long latency, mem_first, mem_per;
} row;
typedef struct { row r[64]; int n; } rows;

static void cp(char *d, size_t n, const char *s) { if (s) snprintf(d, n, "%s", s); else d[0] = 0; }
static int collect(const pqdb_result *x, void *ctx)
{
    rows *o = ctx;
    row *r = &o->r[o->n++];
    const char *const *pk[6] = { &x->pkg_format, &x->pkg_name, &x->pkg_version, &x->pkg_release, &x->pkg_distro, &x->pkg_arch };
    cp(r->layer, 8, x->layer); cp(r->sha, 65, x->sha256); cp(r->format, 8, x->format); cp(r->uri, 64, x->uri);
    cp(r->offer, 16, x->offer); cp(r->cls, 16, x->host_class); cp(r->set, 64, x->set); cp(r->outcome, 32, x->outcome);
    for (int i = 0; i < 6; i++) { if (*pk[i]) cp(r->pkg[i], 32, *pk[i]); else strcpy(r->pkg[i], "(null)"); }
    cp(r->bpath, 64, x->binary_path);
    if (x->layout_scheme) cp(r->layout_scheme, 32, x->layout_scheme); else strcpy(r->layout_scheme, "(null)");
    if (x->layout_sha256) cp(r->layout_sha, 65, x->layout_sha256); else strcpy(r->layout_sha, "(null)");
    if (x->tested_version) cp(r->tested, 32, x->tested_version); else strcpy(r->tested, "(null)");
    r->unpinnable = x->unpinnable;
    if (x->depth) cp(r->depth, 16, x->depth); else strcpy(r->depth, "(null)");
    r->under_load = x->under_load;
    r->rate = x->rate; r->quantum = x->quantum; r->cost_p = x->cost_p; r->has_cost = x->has_cost;
    r->has_latency = x->has_latency; r->has_memory = x->has_memory; r->median = x->cost_median_ns; r->p_ns = x->cost_p_ns;
    r->latency = x->latency_frames; r->mem_first = x->mem_first_kb; r->mem_per = x->mem_per_instance_kb;
    return 0;
}
static pqdb_query any(void)
{
    pqdb_query q = PQDB_QUERY_ANY;
    return q;
}
static int walk(pqdb *db, const pqdb_query *q, rows *o)
{
    o->n = 0;
    return pqdb_each(db, q, collect, o);
}
static int open_ok(const char *base, const char *user, const char *cdir, pqdb **db)
{
    pqdb_error e;
    int rc = pqdb_open_at(base, user, cdir, db, &e);
    if (rc) printf("  open_at(%s) refused %s: %s\n", base, e.code, e.message);
    return rc;
}
static int expect_refusal(const char *base, const char *user, const char *cdir, const char *code, pqdb_error *e)
{
    pqdb *db = (pqdb *)1;
    int rc;
    memset(e, 0, sizeof *e);
    rc = pqdb_open_at(base, user, cdir, &db, e);
    CHECK(rc != 0, "open succeeded, wanted %s", code);
    CHECK(e->code && strcmp(e->code, code) == 0, "code %s, wanted %s (%s)", e->code ? e->code : "(null)", code, e->message);
    if (strncmp(code, "qualification-db.", 17) == 0)
        CHECK(pqdb_code(rc) && strcmp(pqdb_code(rc), code) == 0, "pqdb_code(%d) is not %s", rc, code);
    if (rc) { CHECK(db == NULL, "out not cleared"); }
    else pqdb_close(db);
    return rc;
}

/* the reference rows of make-fixtures.py */
static int matches_expect(const rows *o, const char *file)
{
    FILE *f = fopen(file, "r");
    char line[1024];
    int i = 0, ok = 1;
    if (!f) { printf("  no %s\n", file); return 0; }
    while (fgets(line, sizeof line, f)) {
        char sha[80], fmt[16], uri[64], offer[16], cls[16], layer[8], set[64], out[32];
        int rate, quantum, p, hc, hl, hm;
        double med, pn;
        long lat, mf, mp;
        const row *r = &o->r[i];
        if (sscanf(line, "%79s %15s %63s %15s %15s %d %d %7s %63s %31s %lf %lf %d %d %ld %d %ld %ld %d",
                   sha, fmt, uri, offer, cls, &rate, &quantum, layer, set, out, &med, &pn, &p, &hc, &lat, &hl, &mf, &mp, &hm) != 19)
            { printf("  bad expect line %s", line); ok = 0; break; }
        if (i >= o->n) { printf("  fewer rows than expected at %d\n", i); ok = 0; break; }
        if (strcmp(r->sha, sha) || strcmp(r->format, fmt) || strcmp(r->uri, uri) || strcmp(r->offer, offer) ||
            strcmp(r->cls, cls) || r->rate != rate || r->quantum != quantum || strcmp(r->layer, layer) ||
            strcmp(r->set, strcmp(set, "-") ? set : "") || strcmp(r->outcome, out) || r->median != med || r->p_ns != pn ||
            r->cost_p != p || r->has_cost != hc || r->latency != lat || r->has_latency != hl || r->mem_first != mf ||
            r->mem_per != mp || r->has_memory != hm) {
            printf("  row %d differs: got %s %s %s %d/%d %s median %g p_ns %g p %d has_cost %d lat %ld/%d mem %ld,%ld/%d; want line %s",
                   i, r->layer, r->offer, r->cls, r->rate, r->quantum, r->uri, r->median, r->p_ns, r->cost_p, r->has_cost,
                   r->latency, r->has_latency, r->mem_first, r->mem_per, r->has_memory, line);
            ok = 0;
        }
        i++;
    }
    fclose(f);
    if (i != o->n) { printf("  %d rows, expected %d\n", o->n, i); ok = 0; }
    return ok;
}

static int count_formats(const char *format, long plugins, long offered, long not_offered, void *ctx)
{
    (void)format; (void)plugins; (void)offered; (void)not_offered;
    ++*(int *)ctx;
    return 0;
}
static void write_file(const char *path, const char *bytes, size_t n)
{
    FILE *f = fopen(path, "wb");
    if (!f) { perror(path); exit(2); }
    if (n) fwrite(bytes, 1, n, f);
    fclose(f);
}

/* ruling 2026-11-20: an absent base is a valid empty base layer; the answer says so, the user layer answers alone */
static void t01_absent_base(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    int n = 0;
    if (open_ok(fx("missing.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(pqdb_base_absent(db) == 1, "the handle does not say the base is absent");
    CHECK(walk(db, &q, &o) == 0 && o.n > 0, "walk");
    CHECK(matches_expect(&o, fx("expect-user.tsv")), "results are not the user layer's alone");
    q.layer = "base";
    CHECK(walk(db, &q, &o) == 0 && o.n == 0, "the absent base gave %d rows", o.n);
    CHECK(pqdb_counts(db, "base", count_formats, &n) == 0 && n == 0, "counts of the absent base: %d formats", n);
    pqdb_close(db);
    CHECK(access(fx("missing.sqlite"), F_OK) != 0, "the absent base was created");
    if (open_ok(fx("missing.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open with no user layer"); return; }
    CHECK(pqdb_base_absent(db) == 1, "no user layer: base not said absent");
    q = any();
    CHECK(walk(db, &q, &o) == 0 && o.n == 0, "no layer at all gave %d rows", o.n);
    pqdb_close(db);
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(pqdb_base_absent(db) == 0, "a present base is said absent");
    pqdb_close(db);
}
/* a base path that exists but cannot be used is still refused by name, one arm each */
static void t01_base_is_a_directory(void)
{
    pqdb_error e;
    char *root = tmpdir();
    mkdirs(under(root, "base.sqlite"));
    expect_refusal(under(root, "base.sqlite"), NULL, GOOD, "qualification-db.unreadable", &e);
    CHECK(strstr(e.message, "base.sqlite") != NULL, "%s", e.message);
}
static void t01_base_is_junk(void)
{
    pqdb_error e;
    char *root = tmpdir();
    write_file(under(root, "short.sqlite"), "not sqlite", 10);
    expect_refusal(under(root, "short.sqlite"), NULL, GOOD, "qualification-db.unreadable", &e);
    CHECK(strstr(e.message, "short.sqlite") != NULL, "%s", e.message);
    write_file(under(root, "empty.sqlite"), "", 0);
    expect_refusal(under(root, "empty.sqlite"), NULL, GOOD, "qualification-db.not-a-store", &e);
}
static void t01_base_wrong_version(void)
{
    pqdb_error e;
    expect_refusal(fx("base-next.sqlite"), fx("user.sqlite"), GOOD, "qualification-db.schema-mismatch", &e);
    expect_refusal(fx("base-next.sqlite"), NULL, GOOD, "qualification-db.schema-other", &e);
    CHECK(strstr(e.message, "base-next.sqlite") != NULL, "%s", e.message);
}
static void t01_base_not_readable(void)
{
    pqdb_error e;
    char *root = tmpdir();
    if (geteuid() == 0) { skip_reason = "running as root: a mode 000 file is readable"; return; }
    copy(fx("base.sqlite"), under(root, "denied.sqlite"));
    CHECK(chmod(under(root, "denied.sqlite"), 0) == 0, "chmod");
    expect_refusal(under(root, "denied.sqlite"), NULL, GOOD, "qualification-db.unreadable", &e);
    CHECK(strstr(e.message, "denied.sqlite") != NULL, "%s", e.message);
}
/* only ENOENT is absent: a path through a file (ENOTDIR) is a wrong path, refused */
static void t01_base_under_a_file(void)
{
    pqdb_error e;
    char *root = tmpdir();
    write_file(under(root, "afile"), "x", 1);
    expect_refusal(under(root, "afile/qualification.sqlite"), NULL, GOOD, "qualification-db.unreadable", &e);
    CHECK(strstr(e.message, "afile") != NULL, "%s", e.message);
}
static void t02_absent_user(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    if (open_ok(fx("base.sqlite"), fx("no-such-user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0, "walk");
    CHECK(matches_expect(&o, fx("expect-base.tsv")), "results are not the base's");
    pqdb_close(db);
    CHECK(access(fx("no-such-user.sqlite"), F_OK) != 0, "the absent user layer was created");
}
static void t03_versions(void)
{
    pqdb_error e;
    expect_refusal(fx("base-next.sqlite"), NULL, GOOD, "qualification-db.schema-other", &e);
    {
        char next[16], mine[16];
        snprintf(next, sizeof next, "%d", PQDB_SCHEMA_VERSION + 1);
        snprintf(mine, sizeof mine, "%d", PQDB_SCHEMA_VERSION);
        CHECK(strstr(e.message, "base-next.sqlite") && strstr(e.message, next) && strstr(e.message, mine), "%s", e.message);
    }
    expect_refusal(fx("base.sqlite"), fx("user-next.sqlite"), GOOD, "qualification-db.schema-mismatch", &e);
    CHECK(strstr(e.message, "base.sqlite") && strstr(e.message, "user-next.sqlite"), "%s", e.message);
    expect_refusal(fx("base-next.sqlite"), fx("user.sqlite"), GOOD, "qualification-db.schema-mismatch", &e);  /* checked first */
    expect_refusal(fx("base-v0.sqlite"), NULL, GOOD, "qualification-db.not-a-store", &e);
    CHECK(strstr(e.message, "base-v0.sqlite") != NULL, "%s", e.message);
    expect_refusal(fx("user.sqlite"), NULL, GOOD, "qualification-db.not-a-store", &e);
}
static void t04_word_unknown(void)
{
    pqdb_error e;
    expect_refusal(fx("base.sqlite"), NULL, contract("contract-no-conditional"), "qualification-db.word-unknown", &e);
    CHECK(strstr(e.message, "verdict.rating") && strstr(e.message, "conditional"), "%s", e.message);
}
static void t05_domain_too_old(void)
{
    pqdb_error e;
    sqlite3 *h = NULL;
    sqlite3_stmt *st = NULL;
    char named[128] = "";
    if (sqlite3_open_v2(fx("base.sqlite"), &h, SQLITE_OPEN_READONLY, NULL) == SQLITE_OK &&
        sqlite3_prepare_v2(h, "SELECT version FROM store_domain WHERE domain = 'qualification'", -1, &st, NULL) == SQLITE_OK &&
        sqlite3_step(st) == SQLITE_ROW)
        snprintf(named, sizeof named, "the domain qualification at %s:", (const char *)sqlite3_column_text(st, 0));
    sqlite3_finalize(st);
    sqlite3_close(h);
    CHECK(named[0] != '\0', "base.sqlite records no qualification version");
    expect_refusal(fx("base.sqlite"), NULL, contract("contract-old"), "qualification-db.domain-too-old", &e);
    CHECK(strstr(e.message, named) != NULL, "%s (wanted: %s)", e.message, named);
    expect_refusal(fx("base.sqlite"), NULL, contract("no-such-contract-dir"), "contract.dir.absent", &e);
}
static void t06_whole_record_merge(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    q.sha256 = SHA('a'); q.offer = "default"; q.host_class = "x86-64";
    q.rate = 48000; q.quantum = 256;
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0 && o.n == 1, "%d results", o.n);
    CHECK(o.n == 1 && strcmp(o.r[0].layer, "user") == 0, "layer %s", o.n ? o.r[0].layer : "-");
    CHECK(o.n == 1 && o.r[0].has_memory == 0, "memory taken from the base");
    pqdb_close(db);
}
static void t07_shadows_whole(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    q.sha256 = SHA('a'); q.format = "clap"; q.uri = "urn:p1";
    q.offer = "default"; q.host_class = "x86-64";
    char *tmp = tmpdir();
    copy(fx("base.sqlite"), under(tmp, "base.sqlite"));
    if (open_ok(under(tmp, "base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0 && o.n == 1, "%d results", o.n);
    CHECK(o.n == 1 && o.r[0].rate == 48000 && o.r[0].quantum == 256 && strcmp(o.r[0].layer, "user") == 0, "wrong result");
    q.rate = 96000; q.quantum = 256;
    CHECK(walk(db, &q, &o) == 0 && o.n == 0, "the base's 96000/256 shows through: %d", o.n);
    pqdb_close(db);
    CHECK(same_file(fx("base.sqlite"), under(tmp, "base.sqlite")), "the base changed");
}
static void t08_other_key_not_shadowed(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    q.sha256 = SHA('c'); q.offer = "default"; q.host_class = "x86-64";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].layer, "base") == 0, "other offer or class shadowed: %d", o.n);
    q = any();
    q.sha256 = SHA('a'); q.offer = "custom";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].layer, "base") == 0, "offer in the key: %d", o.n);
    q.offer = "default"; q.host_class = "rpi5";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].layer, "base") == 0, "class in the key: %d", o.n);
    q = any();
    q.sha256 = SHA('b');
    CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].layer, "user") == 0, "user record of other bytes");
    q = any();
    q.uri = "urn:p1"; q.offer = "default"; q.host_class = "x86-64";
    CHECK(walk(db, &q, &o) == 0 && o.n == 2, "the user's other bytes shadow the base: %d", o.n);
    pqdb_close(db);
}
static void t09_package_lookup(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    q.pkg_format = "rpm"; q.pkg_name = "clap-dexed"; q.pkg_version = "1.1.0"; q.pkg_release = "4.fc44";
    q.pkg_distro = "fc44"; q.pkg_arch = "x86_64";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].layer, "user") == 0, "package not found: %d", o.n);
    CHECK(o.n == 1 && strcmp(o.r[0].pkg[1], "clap-dexed") == 0 && strcmp(o.r[0].pkg[3], "4.fc44") == 0, "package fields");
    q = any();
    q.pkg_arch = "x86_64";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1, "NULL package fields matched a package query: %d", o.n);
    q = any();
    q.pkg_format = "deb";
    CHECK(walk(db, &q, &o) == 0 && o.n == 0, "deb: %d", o.n);
    q = any();
    CHECK(walk(db, &q, &o) == 0 && o.n > 0, "walk");
    for (int i = 0; i < o.n; i++)
        if (strcmp(o.r[i].layer, "base") == 0) CHECK(strcmp(o.r[i].pkg[0], "(null)") == 0, "base package not NULL");
    pqdb_close(db);
}

typedef struct { char name[256]; long size; long long mtime; } ent;
static int snapshot(const char *dir, ent *e)
{
    DIR *d = opendir(dir);
    struct dirent *de;
    int n = 0;
    while (d && (de = readdir(d))) {
        struct stat st;
        if (strcmp(de->d_name, "..") == 0)      /* the parent is the shared temporary directory: not this store's */
            continue;
        char p[600];
        snprintf(p, sizeof p, "%s/%s", dir, de->d_name);
        stat(p, &st);
        snprintf(e[n].name, 256, "%s", de->d_name);
        e[n].size = st.st_size;
        e[n].mtime = st.st_mtim.tv_sec * 1000000000LL + st.st_mtim.tv_nsec;
        n++;
    }
    if (d) closedir(d);
    return n;
}
static int by_name(const void *a, const void *b) { return strcmp(((const ent *)a)->name, ((const ent *)b)->name); }
static void t10_read_only(void)
{
    char *t = tmpdir();
    ent a[32], b[32];
    int na, nb;
    pqdb *db;
    rows o;
    pqdb_query q = any();
    pqdb_verdict v;
    copy(fx("base.sqlite"), under(t, "base.sqlite"));
    copy(fx("user.sqlite"), under(t, "user.sqlite"));
    na = snapshot(t, a); qsort(a, (size_t)na, sizeof *a, by_name);
    if (open_ok(under(t, "base.sqlite"), under(t, "user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0 && o.n > 0, "walk");
    {
        pqdb_result r;
        memset(&r, 0, sizeof r);
        r.layer = o.r[0].layer; r.sha256 = o.r[0].sha; r.format = o.r[0].format; r.uri = o.r[0].uri;
        r.offer = o.r[0].offer; r.host_class = o.r[0].cls; r.rate = o.r[0].rate; r.quantum = o.r[0].quantum;
        pqdb_verdict_of(db, &r, "omx-clap-host", &v);
    }
    pqdb_close(db);
    nb = snapshot(t, b); qsort(b, (size_t)nb, sizeof *b, by_name);
    CHECK(na == nb, "directory listing changed: %d -> %d entries", na, nb);
    for (int i = 0; i < na && i < nb; i++)
        CHECK(strcmp(a[i].name, b[i].name) == 0 && a[i].size == b[i].size && a[i].mtime == b[i].mtime, "%s changed", a[i].name);
}

/* The read-only checks (10, spec 24) compare a snapshot of the directory a store sits in. The listing of a directory is
 * not changed by a neighbour: another process making or removing a file beside it, in the shared temporary directory,
 * must not fail them. */
static void snapshot_neighbours(void)
{
    char *t = tmpdir(), *other;
    ent a[32], b[32];
    int na, nb, same = 1;
    copy(fx("base.sqlite"), under(t, "base.sqlite"));
    na = snapshot(t, a); qsort(a, (size_t)na, sizeof *a, by_name);
    other = tmpdir();                       /* a neighbour: it changes the modification time of the temporary directory */
    (void)other;
    nb = snapshot(t, b); qsort(b, (size_t)nb, sizeof *b, by_name);
    CHECK(na == nb, "directory listing changed: %d -> %d entries", na, nb);
    for (int i = 0; i < na && i < nb; i++)
        if (strcmp(a[i].name, b[i].name) != 0 || a[i].size != b[i].size || a[i].mtime != b[i].mtime) {
            same = 0;
            printf("       %s changed with only a neighbour beside it\n", a[i].name);
        }
    CHECK(same, "a neighbour in the temporary directory changed the snapshot");
}
static void t12_busy(void)
{
    char *t = tmpdir();
    sqlite3 *w;
    pqdb_error e;
    pqdb *db = NULL;
    struct timespec t0, t1;
    long ms;
    copy(fx("user.sqlite"), under(t, "user.sqlite"));
    CHECK(sqlite3_open(under(t, "user.sqlite"), &w) == SQLITE_OK, "writer open");
    CHECK(sqlite3_exec(w, "BEGIN EXCLUSIVE", NULL, NULL, NULL) == SQLITE_OK, "writer lock");
    clock_gettime(CLOCK_MONOTONIC, &t0);
    int rc = pqdb_open_at(fx("base.sqlite"), under(t, "user.sqlite"), GOOD, &db, &e);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    ms = (t1.tv_sec - t0.tv_sec) * 1000 + (t1.tv_nsec - t0.tv_nsec) / 1000000;
    CHECK(rc != 0 && e.code && strcmp(e.code, "qualification-db.busy") == 0, "code %s (%s)", e.code ? e.code : "-", e.message);
    CHECK(ms < 1500, "open took %ld ms", ms);
    CHECK(strstr(e.message, "user.sqlite") != NULL, "%s", e.message);
    if (!rc) pqdb_close(db);
    sqlite3_exec(w, "ROLLBACK", NULL, NULL, NULL);
    sqlite3_close(w);
}
static void t13_figures(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    if (open_ok(fx("base.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0, "walk");
    CHECK(matches_expect(&o, fx("expect-base.tsv")), "base figures");
    pqdb_close(db);
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0, "walk");
    CHECK(matches_expect(&o, fx("expect-merged.tsv")), "merged figures");
    pqdb_close(db);
}
static void t16_hot_journal(void)
{
    char *t = tmpdir();
    pqdb_error e;
    char j1[1100], j2[1100];
    copy(fx("user-hot.sqlite"), under(t, "user.sqlite"));
    snprintf(j1, sizeof j1, "%s-journal", fx("user-hot.sqlite"));
    snprintf(j2, sizeof j2, "%s-journal", under(t, "user.sqlite"));
    copy(j1, j2);
    expect_refusal(fx("base.sqlite"), under(t, "user.sqlite"), GOOD, "qualification-db.hot-journal", &e);
    CHECK(strstr(e.message, "user.sqlite") && strstr(e.message, "journal"), "%s", e.message);
    CHECK(same_file(fx("user-hot.sqlite"), under(t, "user.sqlite")), "the layer changed");
    CHECK(same_file(j1, j2), "the journal changed or is gone");
}
static void t19_query_any(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = PQDB_QUERY_ANY, zero;
    memset(&zero, 0, sizeof zero);
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0, "walk");
    CHECK(matches_expect(&o, fx("expect-merged.tsv")), "PQDB_QUERY_ANY does not give every row");
    /* 0 keeps its meaning: a zeroed query asks for rate 0 and quantum 0, which no cell has */
    CHECK(walk(db, &zero, &o) == 0 && o.n == 0, "a zeroed query matched %d rows", o.n);
    pqdb_close(db);
}
static void t20_query_any_fields(void)
{
    pqdb_query q = PQDB_QUERY_ANY;
    const char *s[] = { q.sha256, q.format, q.uri, q.offer, q.host_class, q.pkg_format, q.pkg_name, q.pkg_version,
                        q.pkg_release, q.pkg_distro, q.pkg_arch, q.binary_path, q.layer };
    /* positional, in the field order of section 6: each position lands in its field (a struct's order is its contract) */
    pqdb_query p = { "s", "f", "u", "o", "h", 1, 2, "pf", "pn", "pv", "pr", "pd", "pa", "bp", "ly" };
    CHECK(strcmp(p.sha256, "s") == 0 && strcmp(p.host_class, "h") == 0 && p.rate == 1 && p.quantum == 2 &&
          strcmp(p.pkg_arch, "pa") == 0 && strcmp(p.binary_path, "bp") == 0 && strcmp(p.layer, "ly") == 0,
          "the positional order of pqdb_query is not the spec's");
    for (size_t i = 0; i < sizeof s / sizeof *s; i++)
        CHECK(s[i] == NULL, "string field %zu of PQDB_QUERY_ANY is not NULL", i);
    CHECK(q.rate == -1 && q.quantum == -1, "rate %d quantum %d", q.rate, q.quantum);
}
static void t17_adapter_code(void)
{
    pqdb_error e;
    pqdb *db;
    expect_refusal(fx("base-bad-adapter-code.sqlite"), NULL, GOOD, "qualification-db.word-unknown", &e);
    CHECK(strstr(e.message, "record.adapter_code") && strstr(e.message, "omx-clap-host.signal-SIGBUS"), "%s", e.message);
    CHECK(open_ok(fx("base.sqlite"), NULL, GOOD, &db) == 0, "a code that splits into words of the domains is refused");
    if (db) pqdb_close(db);
    /* what a kind takes is its x-param (W4), read from the domain, never a list of kinds in the reader: with the
     * parameters moved (no-jack-client takes an integer too), no-jack-client-7 is a code; under the good domain it is none */
    db = NULL;
    CHECK(open_ok(fx("base-param-moved-code.sqlite"), NULL, contract("contract-param-moved"), &db) == 0,
          "no-jack-client takes an integer in contract-param-moved, and the reader refused no-jack-client-7");
    if (db) pqdb_close(db);
    expect_refusal(fx("base-param-moved-code.sqlite"), NULL, GOOD, "qualification-db.word-unknown", &e);
    CHECK(strstr(e.message, "omx-clap-host.no-jack-client-7") != NULL, "%s", e.message);
}
static void t18_verdict(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    pqdb_result r;
    pqdb_verdict v;
    if (open_ok(fx("base.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    q.offer = "default"; q.host_class = "x86-64"; q.rate = 48000; q.uri = "urn:p1";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1, "walk");
    memset(&r, 0, sizeof r);
    r.layer = o.r[0].layer; r.sha256 = o.r[0].sha; r.format = o.r[0].format; r.uri = o.r[0].uri; r.offer = o.r[0].offer;
    r.host_class = o.r[0].cls; r.rate = o.r[0].rate; r.quantum = o.r[0].quantum;
    CHECK(pqdb_verdict_of(db, &r, "omx-clap-host", &v) == 0, "verdict");
    CHECK(strcmp(v.rating, "conditional") == 0 && v.measured == 1 && v.qualified == 1 && v.deciding == NULL, "verdict fields");
    CHECK(pqdb_verdict_of(db, &r, "openmixer-console", &v) == 0 && strcmp(v.deciding, "probe.crashed") == 0, "deciding");
    CHECK(pqdb_verdict_of(db, &r, "no-such-host", &v) != 0, "unknown host");
    pqdb_close(db);
}

/* ---- change 3, the cases 17 to 19 of section 8: identity, per-file lists, the filters ---- */
static const char *txt(sqlite3_stmt *st, int i)
{
    return sqlite3_column_type(st, i) == SQLITE_NULL ? "(null)" : (const char *)sqlite3_column_text(st, i);
}
static sqlite3 *raw(const char *path)
{
    sqlite3 *h = NULL;
    if (sqlite3_open_v2(path, &h, SQLITE_OPEN_READONLY, NULL) != SQLITE_OK) { fprintf(stderr, "cannot open %s\n", path); exit(2); }
    return h;
}
static void spec17_identity(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    sqlite3 *h[2] = { raw(fx("user.sqlite")), raw(fx("base.sqlite")) };
    int seen_layout = 0, seen_unpinnable = 0, seen_tested = 0, seen_quick = 0, seen_under_load = 0;
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    for (int pass = 0; pass < 2; pass++) {     /* the merged answer, then the base whole: the user layer shadows the one with a layout */
    q.layer = pass ? "base" : NULL;
    CHECK(walk(db, &q, &o) == 0 && o.n > 0, "walk");
    for (int i = 0; i < o.n; i++) {
        const row *r = &o.r[i];
        sqlite3_stmt *st;
        sqlite3 *l = strcmp(r->layer, "user") == 0 ? h[0] : h[1];
        CHECK(sqlite3_prepare_v2(l, "SELECT r.binary_path, r.layout_scheme, r.layout_sha256, r.tested_version, "
              "COALESCE(r.unpinnable, 0), r.depth, r.under_load FROM record r JOIN plugin p ON p.plugin_id = r.plugin_id WHERE p.sha256 = ?1 AND "
              "p.format = ?2 AND p.uri = ?3 AND r.offer = ?4 AND r.host_class = ?5", -1, &st, NULL) == SQLITE_OK, "prepare");
        sqlite3_bind_text(st, 1, r->sha, -1, SQLITE_STATIC); sqlite3_bind_text(st, 2, r->format, -1, SQLITE_STATIC);
        sqlite3_bind_text(st, 3, r->uri, -1, SQLITE_STATIC); sqlite3_bind_text(st, 4, r->offer, -1, SQLITE_STATIC);
        sqlite3_bind_text(st, 5, r->cls, -1, SQLITE_STATIC);
        CHECK(sqlite3_step(st) == SQLITE_ROW, "no record for result %d", i);
        CHECK(strcmp(r->bpath, txt(st, 0)) == 0, "binary_path %s, the record's %s", r->bpath, txt(st, 0));
        CHECK(strcmp(r->layout_scheme, txt(st, 1)) == 0, "layout_scheme %s, the record's %s", r->layout_scheme, txt(st, 1));
        CHECK(strcmp(r->layout_sha, txt(st, 2)) == 0, "layout_sha256 %s, the record's %s", r->layout_sha, txt(st, 2));
        CHECK(strcmp(r->tested, txt(st, 3)) == 0, "tested_version %s, the record's %s", r->tested, txt(st, 3));
        CHECK(r->unpinnable == sqlite3_column_int(st, 4), "unpinnable %d, the record's %d", r->unpinnable, sqlite3_column_int(st, 4));
        CHECK(strcmp(r->depth, txt(st, 5)) == 0, "depth %s, the record's %s", r->depth, txt(st, 5));
        CHECK(r->under_load == sqlite3_column_int(st, 6), "under_load %d, the record's %d", r->under_load, sqlite3_column_int(st, 6));
        seen_quick += strcmp(r->depth, "quick") == 0; seen_under_load += r->under_load;
        seen_layout += strcmp(r->layout_scheme, "(null)") != 0; seen_unpinnable += r->unpinnable; seen_tested += strcmp(r->tested, "(null)") != 0;
        if (strcmp(r->layout_scheme, "(null)") == 0) CHECK(strcmp(r->layout_sha, "(null)") == 0, "a record with no layout gives NULL for both");
        sqlite3_finalize(st);
    }
    }
    CHECK(seen_layout > 0 && seen_unpinnable > 0 && seen_tested > 0, "the fixtures hold no layout, no unpinnable record or no tested version to read");
    CHECK(seen_quick > 0 && seen_under_load > 0, "the fixtures hold no quick record or none measured under load to read");
    pqdb_close(db);
    sqlite3_close(h[0]); sqlite3_close(h[1]);
}

typedef struct { char path[8][64], sha[8][65]; int n, stop_at; } flist;
static int collect_file(const char *path, const char *sha, void *ctx)
{
    flist *f = ctx;
    if (f->n < 8) { snprintf(f->path[f->n], 64, "%s", path); snprintf(f->sha[f->n], 65, "%s", sha); }
    f->n++;
    return f->stop_at && f->n == f->stop_at ? 7 : 0;
}
typedef struct { pqdb *db; sqlite3 *h[2]; int results, lists, bad; flist first_of_record; char last_key[200]; } fwalk;
static int check_files(const pqdb_result *x, void *ctx)
{
    fwalk *w = ctx;
    flist f;
    char key[200];
    sqlite3_stmt *st;
    int i = 0;
    memset(&f, 0, sizeof f);
    w->results++;
    if (pqdb_files(w->db, x, collect_file, &f) != 0) { w->bad++; printf("  pqdb_files refused %s %s\n", x->uri, x->offer); return 0; }
    sqlite3_prepare_v2(w->h[strcmp(x->layer, "user") == 0 ? 0 : 1],
        "SELECT f.path, f.sha256 FROM record_file f JOIN record r ON r.record_id = f.record_id JOIN plugin p ON p.plugin_id = r.plugin_id "
        "WHERE p.sha256 = ?1 AND p.format = ?2 AND p.uri = ?3 AND r.offer = ?4 AND r.host_class = ?5 ORDER BY f.ord", -1, &st, NULL);
    sqlite3_bind_text(st, 1, x->sha256, -1, SQLITE_STATIC); sqlite3_bind_text(st, 2, x->format, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 3, x->uri, -1, SQLITE_STATIC); sqlite3_bind_text(st, 4, x->offer, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 5, x->host_class, -1, SQLITE_STATIC);
    while (sqlite3_step(st) == SQLITE_ROW) {
        if (i >= f.n || i >= 8 || strcmp(f.path[i], (const char *)sqlite3_column_text(st, 0)) || strcmp(f.sha[i], (const char *)sqlite3_column_text(st, 1))) {
            w->bad++; printf("  list of %s %s differs at %d: got %s\n", x->uri, x->offer, i, i < f.n && i < 8 ? f.path[i] : "(none)");
        }
        i++;
    }
    sqlite3_finalize(st);
    if (i != f.n) { w->bad++; printf("  list of %s %s has %d entries, the record %d\n", x->uri, x->offer, f.n, i); }
    if (i == 0) { w->bad++; printf("  list of %s is empty\n", x->uri); }
    w->lists++;
    /* the cells of one record give one list */
    snprintf(key, sizeof key, "%s/%s/%s/%s/%s", x->layer, x->sha256, x->uri, x->offer, x->host_class);
    if (strcmp(key, w->last_key) == 0) {
        if (f.n != w->first_of_record.n || (f.n > 0 && strcmp(f.path[0], w->first_of_record.path[0]))) { w->bad++; printf("  the cells of %s give other lists\n", key); }
    } else {
        w->first_of_record = f;
        snprintf(w->last_key, sizeof w->last_key, "%s", key);
    }
    return 0;
}
static void spec18_files(void)
{
    pqdb *db;
    pqdb_query q = any();
    fwalk w;
    flist f;
    pqdb_result lv2 = { 0 };
    memset(&w, 0, sizeof w);
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    w.db = db; w.h[0] = raw(fx("user.sqlite")); w.h[1] = raw(fx("base.sqlite"));
    CHECK(pqdb_each(db, &q, check_files, &w) == 0, "walk");
    CHECK(w.results > 0 && w.lists == w.results && w.bad == 0, "%d results, %d lists, %d wrong", w.results, w.lists, w.bad);
    /* the LV2 bundle: byte order puts a capital before a lower-case letter, which no case-folding order does */
    q.format = "lv2";
    memset(&f, 0, sizeof f);
    {
        rows o;
        CHECK(walk(db, &q, &o) == 0 && o.n == 1, "the lv2 result");
        if (o.n == 1) {
            lv2.layer = o.r[0].layer; lv2.sha256 = o.r[0].sha; lv2.format = o.r[0].format; lv2.uri = o.r[0].uri;
            lv2.offer = o.r[0].offer; lv2.host_class = o.r[0].cls; lv2.rate = o.r[0].rate; lv2.quantum = o.r[0].quantum;
            CHECK(pqdb_files(db, &lv2, collect_file, &f) == 0 && f.n == 4, "%d entries", f.n);
            CHECK(f.n == 4 && strcmp(f.path[0], "Z-extra.ttl") == 0 && strcmp(f.path[1], "manifest.ttl") == 0 &&
                  strcmp(f.path[2], "p3.so") == 0 && strcmp(f.path[3], "p3.ttl") == 0, "the list is not in the record's order");
            memset(&f, 0, sizeof f); f.stop_at = 2;
            CHECK(pqdb_files(db, &lv2, collect_file, &f) == 7 && f.n == 2, "a non-zero return does not stop the walk and come back: %d", f.n);
        }
    }
    pqdb_close(db);
    sqlite3_close(w.h[0]); sqlite3_close(w.h[1]);
}

typedef struct { char path[8][64], sha[8][65], scheme[8][16]; int n, stop_at; } slist;
static int collect_scheme(const char *path, const char *sha, const char *scheme, void *ctx)
{
    slist *f = ctx;
    if (f->n < 8) { snprintf(f->path[f->n], 64, "%s", path); snprintf(f->sha[f->n], 65, "%s", sha); snprintf(f->scheme[f->n], 16, "%s", scheme); }
    f->n++;
    return f->stop_at && f->n == f->stop_at ? 7 : 0;
}
/* section 3.8: the reader hands the scheme beside each entry, from record_file.scheme: one entry of each scheme */
static void spec18_files_scheme(void)
{
    pqdb *db;
    pqdb_query q = any();
    rows o;
    slist f;
    flist g;
    pqdb_result lv2 = { 0 };
    if (open_ok(fx("base-schemes.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    q.format = "lv2"; q.layer = "base";
    memset(&f, 0, sizeof f); memset(&g, 0, sizeof g);
    CHECK(walk(db, &q, &o) == 0 && o.n == 1, "the lv2 base result");
    if (o.n == 1) {
        lv2.layer = o.r[0].layer; lv2.sha256 = o.r[0].sha; lv2.format = o.r[0].format; lv2.uri = o.r[0].uri;
        lv2.offer = o.r[0].offer; lv2.host_class = o.r[0].cls; lv2.rate = o.r[0].rate; lv2.quantum = o.r[0].quantum;
        CHECK(pqdb_files_scheme(db, &lv2, collect_scheme, &f) == 0 && f.n == 4, "%d entries", f.n);
        CHECK(pqdb_files(db, &lv2, collect_file, &g) == 0 && g.n == f.n, "the list without the scheme is the same list");
        for (int i = 0; i < f.n && i < 4 && i < g.n; i++)
            CHECK(strcmp(f.path[i], g.path[i]) == 0 && strcmp(f.sha[i], g.sha[i]) == 0, "entry %d is not pqdb_files'", i);
        CHECK(f.n == 4 && strcmp(f.path[2], "p3.so") == 0 && strcmp(f.scheme[2], "elf-load/1") == 0,
              "the binary's entry is %s", f.n == 4 ? f.scheme[2] : "(none)");
        CHECK(f.n == 4 && strcmp(f.scheme[0], "file/1") == 0 && strcmp(f.scheme[1], "file/1") == 0 && strcmp(f.scheme[3], "file/1") == 0,
              "the other entries are not file/1: %s %s %s", f.scheme[0], f.scheme[1], f.scheme[3]);
        memset(&f, 0, sizeof f); f.stop_at = 2;
        CHECK(pqdb_files_scheme(db, &lv2, collect_scheme, &f) == 7 && f.n == 2, "a non-zero return stops the walk and is returned: %d", f.n);
    }
    pqdb_close(db);
}

static void spec19_filters(void)
{
    pqdb *db;
    rows o;
    pqdb_query q = any();
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    q.binary_path = "p1.clap";
    CHECK(walk(db, &q, &o) == 0 && o.n > 0, "p1.clap finds nothing");
    for (int i = 0; i < o.n; i++) CHECK(strcmp(o.r[i].bpath, "p1.clap") == 0, "binary_path %s is not p1.clap", o.r[i].bpath);
    q.binary_path = "Sub/p1.clap";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].uri, "urn:p4") == 0, "Sub/p1.clap: %d results", o.n);
    q.binary_path = "P1.clap";
    CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].uri, "urn:p5") == 0, "P1.clap: %d results", o.n);
    q.binary_path = "p1.CLAP";
    CHECK(walk(db, &q, &o) == 0 && o.n == 0, "another case matched: %d", o.n);
    q.binary_path = "1.clap";
    CHECK(walk(db, &q, &o) == 0 && o.n == 0, "a suffix matched: %d", o.n);

    q = any(); q.layer = "user";
    CHECK(walk(db, &q, &o) == 0 && matches_expect(&o, fx("expect-user.tsv")), "layer user is not every user record, unshadowed");
    q = any(); q.layer = "base";
    CHECK(walk(db, &q, &o) == 0 && matches_expect(&o, fx("expect-base.tsv")), "layer base is not the whole base, shadowed or not");
    q = any(); q.layer = "user"; q.uri = "urn:p1"; q.offer = "default"; q.host_class = "x86-64";
    CHECK(walk(db, &q, &o) == 0 && o.n == 2, "the user records that shadow the base: %d", o.n);
    q.layer = "base";
    CHECK(walk(db, &q, &o) == 0 && o.n == 2 && strcmp(o.r[0].layer, "base") == 0, "the base record the user one shadows: %d", o.n);
    q = any(); q.layer = NULL;
    CHECK(walk(db, &q, &o) == 0 && matches_expect(&o, fx("expect-merged.tsv")), "NULL is not the merged answer");
    q.layer = "system";
    CHECK(pqdb_each(db, &q, collect, &o) != 0, "an unknown layer name was accepted");
    pqdb_close(db);
    /* no user layer: layer user is empty, base is the base */
    if (open_ok(fx("base.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    q = any(); q.layer = "user";
    CHECK(walk(db, &q, &o) == 0 && o.n == 0, "an absent user layer gave %d results", o.n);
    pqdb_close(db);
}

/* ---- change 3, cases 20, 21 and 24 of section 8: counts, whole records, read only ---- */
typedef struct { char fmt[8][8]; long plugins[8], offered[8], not_offered[8]; int n; } tally;
static int collect_count(const char *format, long plugins, long offered, long not_offered, void *ctx)
{
    tally *t = ctx;
    if (t->n < 8) {
        snprintf(t->fmt[t->n], 8, "%s", format);
        t->plugins[t->n] = plugins; t->offered[t->n] = offered; t->not_offered[t->n] = not_offered;
    }
    t->n++;
    return 0;
}
/* the counts the fixtures' own model worked out (make-fixtures.py), one line a format */
static int counts_match(const tally *t, const char *file)
{
    FILE *f = fopen(file, "r");
    char line[128], fmt[16];
    long p, o, n;
    int i = 0, ok = 1;
    if (!f) { printf("  no %s\n", file); return 0; }
    while (fgets(line, sizeof line, f)) {
        if (sscanf(line, "%15s %ld %ld %ld", fmt, &p, &o, &n) != 4) { ok = 0; break; }
        if (i >= t->n || strcmp(t->fmt[i], fmt) || t->plugins[i] != p || t->offered[i] != o || t->not_offered[i] != n) {
            printf("  format %d: got %s %ld %ld %ld (of %d formats); want %s", i, i < t->n ? t->fmt[i] : "-",
                   i < t->n ? t->plugins[i] : -1, i < t->n ? t->offered[i] : -1, i < t->n ? t->not_offered[i] : -1, t->n, line);
            ok = 0;
        }
        i++;
    }
    fclose(f);
    return ok && i == t->n;
}
static void spec20_counts(void)
{
    pqdb *db;
    tally t;
    memset(&t, 0, sizeof t);
    /* the case of the spec: three plugins, two clap and one lv2 */
    if (open_ok(fx("base.sqlite"), fx("counts-user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(pqdb_counts(db, "user", collect_count, &t) == 0 && t.n == 2, "%d formats", t.n);
    CHECK(t.n == 2 && strcmp(t.fmt[0], "clap") == 0 && t.plugins[0] == 2 && t.offered[0] == 1 && t.not_offered[0] == 1,
          "clap: %ld plugins, %ld offered, %ld not (two records of one plugin count once, offered when either is)", t.plugins[0], t.offered[0], t.not_offered[0]);
    CHECK(t.n == 2 && strcmp(t.fmt[1], "lv2") == 0 && t.plugins[1] == 1 && t.offered[1] == 1 && t.not_offered[1] == 0,
          "lv2: %ld plugins, %ld offered, %ld not", t.plugins[1], t.offered[1], t.not_offered[1]);
    pqdb_close(db);
    /* a layer, the other layer and both merged count their own sets */
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    memset(&t, 0, sizeof t);
    CHECK(pqdb_counts(db, "user", collect_count, &t) == 0 && counts_match(&t, fx("expect-counts-user.tsv")), "layer user");
    memset(&t, 0, sizeof t);
    CHECK(pqdb_counts(db, "base", collect_count, &t) == 0 && counts_match(&t, fx("expect-counts-base.tsv")), "layer base");
    memset(&t, 0, sizeof t);
    CHECK(pqdb_counts(db, NULL, collect_count, &t) == 0 && counts_match(&t, fx("expect-counts-merged.tsv")), "merged");
    CHECK(pqdb_counts(db, "system", collect_count, &t) != 0, "an unknown layer name was accepted");
    pqdb_close(db);
}

/* ruling 2026-11-20: when the base holds one plugin at one cell from a set of the reference tier and from a set of
 * another tier, every read answers with the reference tier's record (the store spec, section 4). The fixtures hold the
 * provisional record and the reference one in both orders; neither the order of the sets nor of the records decides. */
static void tier_pick(void)
{
    static const char *const files[] = { "base-tiers-ref-last.sqlite", "base-tiers-ref-first.sqlite" };
    for (int i = 0; i < 2; i++) {
        pqdb *db;
        rows o;
        tally t;
        flist f;
        pqdb_verdict v;
        pqdb_result r;
        pqdb_query q = any();
        const char *in = files[i];
        memset(&v, 0, sizeof v);
        if (open_ok(fx(in), NULL, GOOD, &db)) { CHECK(0, "open %s", in); continue; }
        /* pqdb_each, as plugin-hostd reads: no filter, the cell's filter, the key's filter, the base layer by name */
        CHECK(walk(db, &q, &o) == 0 && o.n == 1, "%s: %d results for one plugin at one cell", in, o.n);
        CHECK(o.n >= 1 && strcmp(o.r[0].set, "fedora44-rt-48000-256") == 0 && o.r[0].median == 100.0 && o.r[0].p_ns == 110.0 &&
              o.r[0].latency == 128 && o.r[0].mem_first == 2048 && strcmp(o.r[0].bpath, "ref/p1.clap") == 0,
              "%s: the first result is set %s (median %g, binary %s), not the reference tier's", in, o.n ? o.r[0].set : "-",
              o.n ? o.r[0].median : 0.0, o.n ? o.r[0].bpath : "-");
        q.sha256 = SHA('a'); q.format = "clap"; q.uri = "urn:p1"; q.offer = "default"; q.host_class = "x86-64";
        q.rate = 48000; q.quantum = 256;
        CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].set, "fedora44-rt-48000-256") == 0,
              "%s: the key at its cell gives %d results, the first of set %s", in, o.n, o.n ? o.r[0].set : "-");
        q.layer = "base";
        CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].set, "fedora44-rt-48000-256") == 0,
              "%s: the base layer by name gives %d results", in, o.n);
        /* what a result leads to is the same record: its file list and its verdict */
        if (o.n >= 1) {
            memset(&r, 0, sizeof r);
            r.layer = o.r[0].layer; r.sha256 = o.r[0].sha; r.format = o.r[0].format; r.uri = o.r[0].uri;
            r.offer = o.r[0].offer; r.host_class = o.r[0].cls; r.rate = o.r[0].rate; r.quantum = o.r[0].quantum;
            memset(&f, 0, sizeof f);
            CHECK(pqdb_files(db, &r, collect_file, &f) == 0 && f.n == 1 && strcmp(f.path[0], "ref/p1.clap") == 0,
                  "%s: the file list is %s (%d entries), not the reference record's", in, f.n ? f.path[0] : "-", f.n);
            CHECK(pqdb_verdict_of(db, &r, "omx-clap-host", &v) == 0 && strcmp(v.rating, "qualified") == 0,
                  "%s: the verdict is %s, not the reference record's", in, v.rating ? v.rating : "-");
        }
        /* the counts: one plugin, offered only by the provisional record, which answers for no cell */
        memset(&t, 0, sizeof t);
        CHECK(pqdb_counts(db, "base", collect_count, &t) == 0 && t.n == 1 && strcmp(t.fmt[0], "clap") == 0 &&
              t.plugins[0] == 1 && t.offered[0] == 0 && t.not_offered[0] == 1,
              "%s: counts %d formats, clap %ld plugins, %ld offered, %ld not", in, t.n, t.plugins[0], t.offered[0], t.not_offered[0]);
        pqdb_close(db);
    }
}

/* ruling 2026-11-20: when the base holds one plugin at one cell from two sets of one tier, every read answers with the
 * record of the set measured later (record_set.measured; the store spec, section 4), in either order of the sets. */
static void newer_pick(void)
{
    static const char *const files[] = { "base-newer-new-last.sqlite", "base-newer-new-first.sqlite" };
    for (int i = 0; i < 2; i++) {
        pqdb *db;
        rows o;
        flist f;
        pqdb_verdict v;
        pqdb_result r;
        pqdb_query q = any();
        const char *in = files[i];
        memset(&v, 0, sizeof v);
        if (open_ok(fx(in), NULL, GOOD, &db)) { CHECK(0, "open %s", in); continue; }
        CHECK(walk(db, &q, &o) == 0 && o.n == 1, "%s: %d results for one plugin at one cell", in, o.n);
        CHECK(o.n >= 1 && strcmp(o.r[0].set, "zynthian-vangelis-48000-256") == 0 && o.r[0].median == 120.0 &&
              strcmp(o.r[0].bpath, "new/p1.clap") == 0,
              "%s: the result is set %s (median %g), not the newer set's", in, o.n ? o.r[0].set : "-", o.n ? o.r[0].median : 0.0);
        q.sha256 = SHA('a'); q.format = "clap"; q.uri = "urn:p1"; q.offer = "default"; q.host_class = "rpi5";
        q.rate = 48000; q.quantum = 256;
        CHECK(walk(db, &q, &o) == 0 && o.n == 1 && strcmp(o.r[0].set, "zynthian-vangelis-48000-256") == 0,
              "%s: the key at its cell gives %d results, the first of set %s", in, o.n, o.n ? o.r[0].set : "-");
        if (o.n >= 1) {
            memset(&r, 0, sizeof r);
            r.layer = o.r[0].layer; r.sha256 = o.r[0].sha; r.format = o.r[0].format; r.uri = o.r[0].uri;
            r.offer = o.r[0].offer; r.host_class = o.r[0].cls; r.rate = o.r[0].rate; r.quantum = o.r[0].quantum;
            memset(&f, 0, sizeof f);
            CHECK(pqdb_files(db, &r, collect_file, &f) == 0 && f.n == 1 && strcmp(f.path[0], "new/p1.clap") == 0,
                  "%s: the file list is %s, not the newer record's", in, f.n ? f.path[0] : "-");
            CHECK(pqdb_verdict_of(db, &r, "omx-clap-host", &v) == 0 && strcmp(v.rating, "qualified") == 0,
                  "%s: the verdict is %s, not the newer record's", in, v.rating ? v.rating : "-");
        }
        pqdb_close(db);
    }
}

/* The rows SQLite steps over in whole-table scans, summed over the statements the library ends: this program's
 * sqlite3_finalize stands before the library's own. */
static long scanned;
int sqlite3_finalize(sqlite3_stmt *st)
{
    static int (*real)(sqlite3_stmt *);
    if (!real)
        *(void **)&real = dlsym(RTLD_NEXT, "sqlite3_finalize");
    if (st)
        scanned += sqlite3_stmt_status(st, SQLITE_STMTSTATUS_FULLSCAN_STEP, 0);
    return real(st);
}
#define WIDE 60       /* make-fixtures.py's WIDE */
#define WIDE_CELLS 10
static int count_wide(const pqdb_result *x, void *ctx)
{
    (void)x;
    ++*(int *)ctx;
    return 0;
}
/* A read for one plugin costs that plugin's claims and at most a look at each plugin's name, never the layer's cells: a
 * host asks once for every plugin it holds, at every plugin it adds. */
static void one_plugin_read(void)
{
    pqdb *db;
    pqdb_query q = any();
    char sha[65];
    int n = 0;
    if (open_ok(fx("base-wide.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    scanned = 0;
    CHECK(pqdb_each(db, &q, count_wide, &n) == 0 && n == WIDE * WIDE_CELLS, "%d results, not %d", n, WIDE * WIDE_CELLS);
    CHECK(scanned > 0, "a walk of the whole layer counted no scanned row: the counter is not in the library's way");
    q.uri = "urn:wide-7"; q.format = "clap";
    scanned = 0; n = 0;
    CHECK(pqdb_each(db, &q, count_wide, &n) == 0 && n == WIDE_CELLS, "%d results by the id, not %d", n, WIDE_CELLS);
    CHECK(scanned <= WIDE, "the read by the id stepped over %ld rows of a layer of %d plugins and %d cells", scanned, WIDE, WIDE * WIDE_CELLS);
    snprintf(sha, sizeof sha, "%064x", 7);
    q.sha256 = sha; q.rate = 48000; q.quantum = 64;
    scanned = 0; n = 0;
    CHECK(pqdb_each(db, &q, count_wide, &n) == 0 && n == 1, "%d results by the key at one cell, not 1", n);
    CHECK(scanned <= WIDE, "the read by the key stepped over %ld rows of a layer of %d plugins and %d cells", scanned, WIDE, WIDE * WIDE_CELLS);
    pqdb_close(db);
}

typedef struct { pqdb *db; int docs, bad, last_n; char last_key[200]; char *last_doc; } jwalk;
static int check_json(const pqdb_result *x, void *ctx)
{
    jwalk *w = ctx;
    char name[300], path[400], key[200], *json = NULL, *want;
    const char *tail = strrchr(x->uri, ':');
    size_t n;
    pqdb_error e;
    snprintf(name, sizeof name, "records/%s-%s.%s.%s.json", x->format, tail ? tail + 1 : x->uri, x->offer, x->host_class);
    snprintf(path, sizeof path, "%s/%s", CT, name);
    want = slurp(path, &n);
    if (!want) { printf("  no expected document %s\n", path); w->bad++; return 0; }
    want[n] = 0;
    if (pqdb_record_json(w->db, x, &json, &e) != 0 || !json) {
        printf("  pqdb_record_json refused %s: %s\n", name, e.message); w->bad++; free(want); return 0;
    }
    if (strcmp(json, want) != 0) {
        size_t i = 0;
        while (json[i] && json[i] == want[i]) i++;
        printf("  %s differs at byte %zu: got ...%.60s\n                          want ...%.60s\n", name, i, json + (i > 20 ? i - 20 : 0), want + (i > 20 ? i - 20 : 0));
        w->bad++;
    }
    if (strstr(json, "\"detail\"") || strstr(json, "\"unmeasuredDetail\"") || strstr(json, "\"dimmed\"") || strstr(json, "\"unpinnable\"")) {
        printf("  %s holds a sentence path\n", name); w->bad++;
    }
    snprintf(key, sizeof key, "%s/%s/%s/%s", x->layer, x->sha256, x->offer, x->host_class);
    if (w->last_doc && strcmp(key, w->last_key) == 0 && strcmp(json, w->last_doc) != 0) {
        printf("  the cells of %s give other documents\n", key); w->bad++;
    }
    free(w->last_doc);
    w->last_doc = json;
    snprintf(w->last_key, sizeof w->last_key, "%s", key);
    w->docs++;
    free(want);
    return 0;
}
static void spec21_record_json(void)
{
    pqdb *db;
    jwalk w;
    pqdb_query q = any();
    pqdb_result none;
    pqdb_error e;
    char *json = (char *)1;
    memset(&w, 0, sizeof w);
    if (open_ok(fx("records.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    w.db = db;
    CHECK(pqdb_each(db, &q, check_json, &w) == 0, "walk");
    CHECK(w.docs >= 4 && w.bad == 0, "%d documents, %d wrong", w.docs, w.bad);
    free(w.last_doc);
    memset(&none, 0, sizeof none);
    none.layer = "base"; none.sha256 = SHA('0'); none.format = "clap"; none.uri = "urn:none"; none.offer = "default";
    none.host_class = "x86-64"; none.rate = 48000; none.quantum = 256;
    memset(&e, 0, sizeof e);
    CHECK(pqdb_record_json(db, &none, &json, &e) != 0 && e.code != NULL && e.message[0] != 0 && json == NULL, "a result of no record gave a document");
    pqdb_close(db);
}

static int touch_file(const char *path, const char *sha, void *ctx) { (void)path; (void)sha; (void)ctx; return 0; }
static int touch_count(const char *f, long a, long b, long c, void *ctx) { (void)f; (void)a; (void)b; (void)c; (void)ctx; return 0; }
static int touch_json(const pqdb_result *x, void *ctx)
{
    pqdb *db = ctx;
    char *json = NULL;
    pqdb_error e;
    pqdb_files(db, x, touch_file, NULL);
    if (pqdb_record_json(db, x, &json, &e) == 0) free(json);
    return 0;
}
static void spec24_read_only(void)
{
    char *t = tmpdir();
    ent a[32], b[32];
    int na, nb;
    pqdb *db;
    pqdb_query q = any();
    copy(fx("base.sqlite"), under(t, "base.sqlite"));
    copy(fx("user.sqlite"), under(t, "user.sqlite"));
    na = snapshot(t, a); qsort(a, (size_t)na, sizeof *a, by_name);
    if (open_ok(under(t, "base.sqlite"), under(t, "user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(pqdb_each(db, &q, touch_json, db) == 0, "walk");
    q.layer = "base";
    CHECK(pqdb_each(db, &q, touch_json, db) == 0, "walk base");
    CHECK(pqdb_counts(db, NULL, touch_count, NULL) == 0 && pqdb_counts(db, "user", touch_count, NULL) == 0, "counts");
    pqdb_close(db);
    nb = snapshot(t, b); qsort(b, (size_t)nb, sizeof *b, by_name);
    CHECK(na == nb, "directory listing changed: %d -> %d entries", na, nb);
    for (int i = 0; i < na && i < nb; i++)
        CHECK(strcmp(a[i].name, b[i].name) == 0 && a[i].size == b[i].size && a[i].mtime == b[i].mtime, "%s changed", a[i].name);
}

/* ---- the hosting columns (section 3.4, the exception ended): a hosting word is checked as any other word ---- */
static void hosting_columns(void)
{
    pqdb *db;
    pqdb_error e;
    const struct { const char *kind, *column; } cols[] = { { "verdict", "verdict.deciding" }, { "not-measured", "not_measured.code" },
                                                            { "tier", "tier.deciding" }, { "reason", "reason.code" } };
    /* the store names `hosting` in store_domain and the contract directory holds that domain: it opens */
    CHECK(open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db) == 0, "a store with a hosting row is refused");
    if (db) pqdb_close(db);
    for (size_t i = 0; i < sizeof cols / sizeof *cols; i++) {
        char f[80];
        /* a hosting word the hosting domain holds opens */
        snprintf(f, sizeof f, "base-ok-%s.sqlite", cols[i].kind);
        CHECK(open_ok(fx(f), NULL, GOOD, &db) == 0, "a hosting word was refused in %s", cols[i].column);
        if (db) pqdb_close(db);
        /* a hosting word no item of the domain holds is refused, naming the column and the word: never passed over */
        snprintf(f, sizeof f, "base-unknown-%s.sqlite", cols[i].kind);
        expect_refusal(fx(f), NULL, GOOD, "qualification-db.word-unknown", &e);
        CHECK(strstr(e.message, cols[i].column) && strstr(e.message, "hosting.held-by-no-package"), "%s", e.message);
        /* any other word that no non-hosting item holds is refused, naming the column and the word */
        snprintf(f, sizeof f, "base-bad-%s.sqlite", cols[i].kind);
        expect_refusal(fx(f), NULL, GOOD, "qualification-db.word-unknown", &e);
        CHECK(strstr(e.message, cols[i].column) && strstr(e.message, "probe.no-such-word"), "%s", e.message);
    }
    expect_refusal(fx("base-bad-rating.sqlite"), NULL, GOOD, "qualification-db.word-unknown", &e);
    CHECK(strstr(e.message, "verdict.rating") && strstr(e.message, "excellent"), "%s", e.message);
}
/* the hosting exception has ended (section 3.4): every contract directory the tests read holds omx-clap's hosting
 * domain, so the hosting columns above are checked against a domain document, as the installed reader checks them */
static void hosting_domain_read(void)
{
    const char *dirs[] = { "contract-good", "contract-no-conditional", "contract-old" };
    for (size_t i = 0; i < sizeof dirs / sizeof *dirs; i++) {
        char path[1100];
        snprintf(path, sizeof path, "%s/hosting/hosting.json", contract(dirs[i]));
        CHECK(access(path, F_OK) == 0, "%s is absent: the hosting columns would not be checked against the hosting domain", path);
    }
}

/* ---- numbers as JSON.stringify writes them (ECMAScript Number::toString): cell.latency_ms of numbers.sqlite ---- */
static void number_edges(void)
{
    static const char *const want[] = { "1e-7", "0.000001", "1.23e-18", "1e+21", "1.5e+300", "5e-324", "0", "100", "0.1",
                                        "0.6666666666666666" };
    pqdb *db;
    pqdb_query q = any();
    rows o;
    char *json = NULL;
    pqdb_error e;
    const char *at;
    if (open_ok(fx("numbers.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(walk(db, &q, &o) == 0 && o.n == 10, "%d cells", o.n);
    if (o.n == 10) {
        pqdb_result r;
        memset(&r, 0, sizeof r);
        r.layer = o.r[0].layer; r.sha256 = o.r[0].sha; r.format = o.r[0].format; r.uri = o.r[0].uri; r.offer = o.r[0].offer;
        r.host_class = o.r[0].cls; r.rate = o.r[0].rate; r.quantum = o.r[0].quantum;
        CHECK(pqdb_record_json(db, &r, &json, &e) == 0 && json, "%s", e.message);
    }
    at = json;
    for (size_t i = 0; json && i < sizeof want / sizeof *want; i++) {
        char got[64];
        size_t n;
        at = strstr(at, "\"latencyMs\":");
        CHECK(at != NULL, "no latencyMs for cell %zu", i);
        if (!at) break;
        at += strlen("\"latencyMs\":");
        n = strcspn(at, ",}");
        snprintf(got, sizeof got, "%.*s", (int)(n < 63 ? n : 63), at);
        CHECK(strcmp(got, want[i]) == 0, "cell %zu: got %s, JSON.stringify writes %s", i, got, want[i]);
    }
    free(json);
    pqdb_close(db);
}

/* ---- the document does not depend on the host's locale: a program that called setlocale(LC_ALL, "") under a comma
 * locale gets the same bytes ---- */
static void comma_locale(void)
{
    static const char *const cands[] = { "ca_ES.UTF-8", "ca_ES.utf8", "de_DE.UTF-8", "de_DE.utf8", "fr_FR.UTF-8", "fr_FR.utf8" };
    char old[128], probe[16];
    int set = 0;
    snprintf(old, sizeof old, "%s", setlocale(LC_NUMERIC, NULL));
    for (size_t i = 0; i < sizeof cands / sizeof *cands && !set; i++)
        set = setlocale(LC_NUMERIC, cands[i]) != NULL;
    if (!set) { skip_reason = "no comma locale (ca_ES, de_DE or fr_FR, UTF-8) is installed on this machine"; return; }
    snprintf(probe, sizeof probe, "%.1f", 2.5);
    if (probe[1] != ',') { setlocale(LC_NUMERIC, old); skip_reason = "the locale found has no decimal comma"; return; }
    spec21_record_json();
    number_edges();
    setlocale(LC_NUMERIC, old);
}

/* ---- a REAL that is not finite (SQLite keeps 1e999 as Infinity) is refused by name, never written and never a crash ---- */
static void non_finite(void)
{
    static const struct { const char *file, *column; } stores[] = { { "nonfinite-pos.sqlite", "latency_ms" },
        { "nonfinite-neg.sqlite", "latency_ms" }, { "nonfinite-line.sqlite", "latency_line_ms" }, { "nonfinite-cpu.sqlite", "cost_median" } };
    for (size_t i = 0; i < sizeof stores / sizeof *stores; i++) {
        pqdb *db;
        rows o;
        pqdb_query q = any();
        pqdb_result r;
        pqdb_error e;
        char *json = (char *)1;
        if (open_ok(fx(stores[i].file), NULL, GOOD, &db)) { CHECK(0, "open"); continue; }
        (void)q; (void)o;     /* the result by hand: pqdb_each itself refuses an infinite cost figure */
        memset(&r, 0, sizeof r);
        r.layer = "base"; r.sha256 = SHA('a'); r.format = "clap"; r.uri = "urn:p1"; r.offer = "default"; r.host_class = "x86-64";
        r.rate = 48000; r.quantum = 256;
        memset(&e, 0, sizeof e);
        CHECK(pqdb_record_json(db, &r, &json, &e) != 0 && json == NULL, "%s: a document was written", stores[i].file);
        CHECK(e.code && strcmp(e.code, "qualification-db.not-a-store") == 0 && strstr(e.message, stores[i].column), "%s: %s %s",
              stores[i].file, e.code ? e.code : "(no code)", e.message);
        pqdb_close(db);
    }
}

/* ---- pqdb_each refuses a non-finite figure, and pqdb_number writes one as JSON.stringify does ---- */
static int ignore_row(const pqdb_result *x, void *ctx) { (void)x; (void)ctx; return 0; }
/* pqdb_each on no handle is the caller's fault, refused by its precondition (pqdb.h): the walk aborts with the
 * contract's line on stderr, never reads through the NULL (Open-Mixer/plugin-qualification-db#8) */
static int count_one(const pqdb_result *x, void *ctx) { (void)x; (*(int *)ctx)++; return 0; }
static void each_null_handle(void)
{
    int fd[2], status = 0, n = 0;
    char said[512] = "";
    ssize_t got;
    pid_t pid;
    pqdb_query q = any();
    if (pipe(fd) != 0) { CHECK(0, "pipe"); return; }
    fflush(NULL);
    pid = fork();
    if (pid == 0) {
        dup2(fd[1], 2);
        close(fd[0]);
        pqdb_each(NULL, &q, count_one, &n);
        _exit(0);
    }
    close(fd[1]);
    got = read(fd[0], said, sizeof said - 1);
    said[got > 0 ? got : 0] = '\0';
    close(fd[0]);
    waitpid(pid, &status, 0);
    CHECK(WIFSIGNALED(status) && WTERMSIG(status) == SIGABRT, "pqdb_each(NULL) ended with status %d, not the contract's abort", status);
    CHECK(strstr(said, "contract: PRE failed") && strstr(said, "pqdb_each"), "stderr: %s", said);
}
static void each_non_finite(void)
{
    pqdb *db;
    pqdb_query q = any();
    int rc;
    if (open_ok(fx("nonfinite-cpu.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    rc = pqdb_each(db, &q, ignore_row, NULL);
    CHECK(rc != 0 && pqdb_code(rc) && strcmp(pqdb_code(rc), "qualification-db.not-a-store") == 0, "pqdb_each gave %d (%s)", rc, pqdb_code(rc) ? pqdb_code(rc) : "no code");
    CHECK(pqdb_message(db) != NULL && strstr(pqdb_message(db), "cost_median") != NULL, "message: %s", pqdb_message(db) ? pqdb_message(db) : "(none)");
    pqdb_close(db);
}
static void number_writer(void)
{
    char t[64];
    const struct { double v; const char *want; } c[] = { { 12.5, "12.5" }, { 2.0, "2" }, { 1e-7, "1e-7" }, { 0.1, "0.1" }, { -0.0, "0" } };
    for (size_t i = 0; i < sizeof c / sizeof *c; i++)
        CHECK(pqdb_number(c[i].v, t, sizeof t) == 0 && strcmp(t, c[i].want) == 0, "%g: got %s, want %s", c[i].v, t, c[i].want);
    CHECK(pqdb_number(INFINITY, t, sizeof t) != 0 && pqdb_number(-INFINITY, t, sizeof t) != 0, "a non-finite number was written");
    CHECK(pqdb_number(0.30000000000000004, t, 8) != 0, "a number too long for the buffer was written");
    {   /* under a comma locale, when one is installed */
        char old[128];
        snprintf(old, sizeof old, "%s", setlocale(LC_NUMERIC, NULL));
        if (setlocale(LC_NUMERIC, "ca_ES.UTF-8") || setlocale(LC_NUMERIC, "de_DE.UTF-8") || setlocale(LC_NUMERIC, "fr_FR.UTF-8")) {
            CHECK(pqdb_number(12.5, t, sizeof t) == 0 && strcmp(t, "12.5") == 0, "under a comma locale: %s", t);
            setlocale(LC_NUMERIC, old);
        } else skip_reason = "no comma locale is installed on this machine";
    }
}

/* ---- under test/shim.so ---- */
static int has_sha(const rows *o, const char *c)
{
    for (int i = 0; i < o->n; i++) if (o->r[i].sha[0] == c[0]) return 1;
    return 0;
}
/* the first traced line holding `needle`, or NULL: a refused path is named, never only counted */
static const char *trace_hit(const char *file, const char *needle)
{
    static char line[1024];
    size_t n;
    char *b = slurp(file, &n), *at = b ? strstr(b, needle) : NULL;
    const char *r = NULL;
    if (at) {
        char *s = at, *e = strchr(at, '\n');
        while (s > b && s[-1] != '\n') s--;
        snprintf(line, sizeof line, "%.*s", (int)(e ? e - s : (long)strlen(s)), s);
        r = line;
    }
    free(b);
    return r;
}
static int trace_has(const char *file, const char *needle)
{
    return trace_hit(file, needle) != NULL;
}
static void setup_root(const char *root, const char *compiled)
{
    char map[3000];
    mkdirs(under(root, "usr/share/omx/qualification")); mkdirs(under(root, "var/lib/omx/qualification"));
    mkdirs(under(root, "home/u/.local/share/omx/qualification")); mkdirs(under(root, "xdg/omx/qualification"));
    copy(fx("base.sqlite"), under(root, "usr/share/omx/qualification/qualification.sqlite"));
    copy(fx("scope-system.sqlite"), under(root, "var/lib/omx/qualification/qualification.sqlite"));
    copy(fx("scope-home.sqlite"), under(root, "home/u/.local/share/omx/qualification/qualification.sqlite"));
    copy(fx("scope-xdg.sqlite"), under(root, "xdg/omx/qualification/qualification.sqlite"));
    snprintf(map, sizeof map, "/usr/share/omx/qualification=%s:/var/lib/omx/qualification=%s:%s=%s",
             under(root, "usr/share/omx/qualification"), under(root, "var/lib/omx/qualification"), compiled, GOOD);
    setenv("PQDB_SHIM_MAP", map, 1);
    setenv("PQDB_SHIM_HOME", under(root, "home/u"), 1);
    setenv("XDG_DATA_HOME", under(root, "xdg"), 1);
    setenv("HOME", under(root, "xdg"), 1);
}
static void t11_no_environment(void)
{
    char *root = tmpdir();
    const char *compiled = getenv("PQDB_TEST_CONTRACTDIR");
    pqdb *db = NULL;
    pqdb_error e;
    char map[2000];
    /* the installed base is not there: an environment variable naming a fixture must not stand in for it */
    mkdirs(under(root, "empty"));
    snprintf(map, sizeof map, "/usr/share/omx/qualification=%s:%s=%s", under(root, "empty"), compiled, GOOD);
    setenv("PQDB_SHIM_MAP", map, 1);
    setenv("PQDB_SHIM_HOME", under(root, "empty"), 1);
    setenv("PLUGIN_QUALIFICATION_DB_BASE", fx("base.sqlite"), 1);
    setenv("PLUGIN_QUALIFICATION_DB_USER", fx("user.sqlite"), 1);
    setenv("OMX_CONTRACT_PATH", CT, 1);
    int rc = pqdb_open(PQDB_SCOPE_USER, &db, &e);
    CHECK(rc == 0, "open with a variable set: %s", rc ? e.code : "succeeded");
    if (rc) return;
    {
        rows o;
        pqdb_query q = any();
        CHECK(pqdb_base_absent(db) == 1, "the installed base is not there: the handle must say so");
        CHECK(walk(db, &q, &o) == 0 && o.n == 0, "a variable stood in for the installed places: %d rows", o.n);
    }
    pqdb_close(db);
    unsetenv("PLUGIN_QUALIFICATION_DB_BASE"); unsetenv("PLUGIN_QUALIFICATION_DB_USER"); unsetenv("OMX_CONTRACT_PATH");
}
static void t15_scopes(void)
{
    char *root = tmpdir();
    const char *compiled = getenv("PQDB_TEST_CONTRACTDIR");
    char trace[512];
    pqdb *db;
    pqdb_error e;
    rows o;
    pqdb_query q = any();
    setup_root(root, compiled);
    snprintf(trace, sizeof trace, "%s/trace.txt", root);
    setenv("PQDB_SHIM_TRACE", trace, 1);
    if (pqdb_open(PQDB_SCOPE_USER, &db, &e) != 0) { CHECK(0, "%s: %s", e.code, e.message); return; }
    CHECK(walk(db, &q, &o) == 0, "walk");
    CHECK(has_sha(&o, "2"), "the home's layer is not read");
    CHECK(!has_sha(&o, "3"), "XDG_DATA_HOME's layer was read");
    CHECK(!has_sha(&o, "1"), "the system layer was read by the user scope");
    CHECK(has_sha(&o, "a"), "the base is not read");
    pqdb_close(db);
    CHECK(!trace_has(trace, "/var/lib/omx/qualification"), "the user scope touched the system layer: %s", trace_hit(trace, "/var/lib/omx/qualification"));
    CHECK(trace_has(trace, "/.local/share/omx/qualification/qualification.sqlite"), "the home layer was not opened");
    unlink(trace);
    if (pqdb_open(PQDB_SCOPE_SYSTEM, &db, &e) != 0) { CHECK(0, "%s: %s", e.code, e.message); return; }
    CHECK(walk(db, &q, &o) == 0, "walk");
    CHECK(has_sha(&o, "1") && !has_sha(&o, "2") && !has_sha(&o, "3") && has_sha(&o, "a"), "system scope results");
    pqdb_close(db);
    CHECK(!trace_has(trace, "/.local/share"), "the system scope touched the home: %s", trace_hit(trace, "/.local/share"));
    CHECK(!trace_has(trace, "/xdg/"), "the system scope touched XDG_DATA_HOME: %s", trace_hit(trace, "/xdg/"));
}

/* a user layer at user_version 1 (the dated writer's DDL, make-fixtures.py at_version_1) is migrated on open (spec
 * section 3.6): a backup beside it, the layer at PQDB_SCHEMA_VERSION, the same counts as the layer it was made from, a
 * second open changes nothing; a word no item holds is refused by name and the layer is left at 1 */
static int int_of(const char *path, const char *sql)
{
    sqlite3 *h = NULL;
    sqlite3_stmt *st;
    int v = -1;
    if (sqlite3_open_v2(path, &h, SQLITE_OPEN_READONLY, NULL) == SQLITE_OK &&
        sqlite3_prepare_v2(h, sql, -1, &st, NULL) == SQLITE_OK) {
        if (sqlite3_step(st) == SQLITE_ROW) v = sqlite3_column_int(st, 0);
        sqlite3_finalize(st);
    }
    sqlite3_close(h);
    return v;
}
#define version_of(path) int_of(path, "PRAGMA user_version")
#define ROWS "SELECT (SELECT count(*) FROM record) * 1000 + (SELECT count(*) FROM cell)"
static int backfilled(const char *path);
static void t25_migrate_user_layer(void)
{
    pqdb *db;
    tally a, b;
    pqdb_error e;
    char *root = tmpdir(), *user = under(root, "user.sqlite"), bak[600], first[600];
    memset(&a, 0, sizeof a);
    memset(&b, 0, sizeof b);
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(pqdb_counts(db, "user", collect_count, &a) == 0, "counts of the layer at %d", PQDB_SCHEMA_VERSION);
    pqdb_close(db);
    copy(fx("user-v1.sqlite"), user);
    CHECK(version_of(user) == 1, "the fixture is at %d", version_of(user));
    if (open_ok(fx("base.sqlite"), user, GOOD, &db)) { CHECK(0, "open of the layer at 1"); return; }
    CHECK(pqdb_counts(db, "user", collect_count, &b) == 0, "counts of the migrated layer");
    pqdb_close(db);
    CHECK(version_of(user) == PQDB_SCHEMA_VERSION, "the migrated layer is at %d", version_of(user));
    CHECK(backfilled(user), "the layer from 1 holds records that are not full and not under load, or no depth word_check");
    snprintf(bak, sizeof bak, "%s.user_version-1", user);
    CHECK(version_of(bak) == 1 && int_of(bak, ROWS) == int_of(fx("user-v1.sqlite"), ROWS), "no backup of the layer at 1 beside it");
    CHECK(int_of(user, ROWS) == int_of(fx("user-v1.sqlite"), ROWS) && int_of(user, ROWS) > 0, "records and cells %d, at 1 %d",
          int_of(user, ROWS), int_of(fx("user-v1.sqlite"), ROWS));
    CHECK(a.n == b.n && a.n > 0, "%d formats, the layer it was made from %d", b.n, a.n);
    for (int i = 0; i < a.n && i < b.n; i++)
        CHECK(strcmp(a.fmt[i], b.fmt[i]) == 0 && a.plugins[i] == b.plugins[i] && a.offered[i] == b.offered[i] &&
              a.not_offered[i] == b.not_offered[i], "%s: %ld plugins, the layer it was made from %ld", b.fmt[i], b.plugins[i], a.plugins[i]);
    snprintf(first, sizeof first, "%s/once.sqlite", root);
    copy(user, first);
    if (open_ok(fx("base.sqlite"), user, GOOD, &db)) { CHECK(0, "second open"); return; }
    pqdb_close(db);
    CHECK(same_file(user, first), "a second open changed the migrated layer");
    copy(fx("user-v1-later.sqlite"), user);
    if (open_ok(fx("base.sqlite"), user, GOOD, &db)) { CHECK(0, "open of the later dated layer at 1"); return; }
    memset(&b, 0, sizeof b);
    CHECK(pqdb_counts(db, "user", collect_count, &b) == 0 && b.n == a.n, "counts of the migrated later layer");
    pqdb_close(db);
    CHECK(version_of(user) == PQDB_SCHEMA_VERSION && int_of(user, ROWS) == int_of(fx("user.sqlite"), ROWS),
          "the later dated layer at 1: version %d, rows %d", version_of(user), int_of(user, ROWS));
    CHECK(int_of(user, "SELECT count(*) FROM cell WHERE rt_events IS NOT NULL") ==
          int_of(fx("user.sqlite"), "SELECT count(*) FROM cell WHERE rt_events IS NOT NULL"), "rt_events of the later layer changed");
    copy(fx("user-v1-bad-rating.sqlite"), user);
    copy(fx("user-v1-bad-rating.sqlite"), first);
    expect_refusal(fx("base.sqlite"), user, GOOD, "qualification-db.word-unknown", &e);
    CHECK(strstr(e.message, "excellent") != NULL, "%s", e.message);
    CHECK(version_of(user) == 1 && same_file(user, first), "a refused migration changed the layer");
}

/* the marks of 6 (section 3.11) as the step of 5 to 6 fills them in a layer that held none: every record full, not under
 * load, and the word_check row of record.depth */
static int backfilled(const char *path)
{
    int n = int_of(path, "SELECT count(*) FROM record");
    return n > 0 && int_of(path, "SELECT count(*) FROM record WHERE depth = 'full' AND under_load = 0") == n &&
           int_of(path, "SELECT count(*) FROM word_check WHERE tbl = 'record' AND col = 'depth' AND domain = 'qualification' "
                        "AND item = 'QUALIFICATION_DEPTHS'") == 1;
}

/* a user layer at 4 and one at 5 under a reader at 6 (section 3.11): each reaches 6 by the steps in order, 4 through 5
 * (4-to-5.sql, then 5-to-6.sql); a backup at its own version beside it, every record and cell kept, the marks filled
 * in, the step of 4 to 5 run (its word_check rows); a second open changes nothing */
#define MLM "SELECT count(*) FROM word_check WHERE item = 'QUALIFICATION_MEMORY_LIMIT_MECHANISMS'"
static void chain_4_and_5(void)
{
    static const char *const old[] = { "user-v4.sqlite", "user-v5.sqlite" };
    pqdb *db;
    char *root = tmpdir(), *user = under(root, "user.sqlite"), *once = under(root, "once.sqlite"), bak[600];
    for (int k = 0; k < 2; k++) {
        int v = version_of(fx(old[k]));
        CHECK(v == 4 + k, "%s is at %d", old[k], v);
        CHECK(k || int_of(fx(old[k]), MLM) == 0, "%s holds %d word_check rows of the memory limit mechanisms", old[k],
              int_of(fx(old[k]), MLM));
        copy(fx(old[k]), user);
        snprintf(bak, sizeof bak, "%s.user_version-%d", user, v);
        unlink(bak);
        if (open_ok(fx("base.sqlite"), user, GOOD, &db)) { CHECK(0, "open of the layer at %d", v); continue; }
        pqdb_close(db);
        CHECK(version_of(user) == PQDB_SCHEMA_VERSION, "the layer at %d is now at %d", v, version_of(user));
        CHECK(version_of(bak) == v && int_of(bak, ROWS) == int_of(fx(old[k]), ROWS), "no backup of the layer at %d beside it", v);
        CHECK(int_of(user, ROWS) == int_of(fx(old[k]), ROWS) && int_of(user, ROWS) > 0, "records and cells %d, at %d %d",
              int_of(user, ROWS), v, int_of(fx(old[k]), ROWS));
        CHECK(backfilled(user), "the layer at %d holds records that are not full and not under load, or no depth word_check", v);
        if (!k)   /* 4 to 5 adds the four rows of the memory limit mechanisms; 5 to 6 adds none */
            CHECK(int_of(user, MLM) == 4, "the step of 4 to 5 did not run: %d word_check rows of the memory limit mechanisms",
                  int_of(user, MLM));
        else
            CHECK(int_of(user, MLM) == int_of(fx(old[k]), MLM), "the step of 5 to 6 changed the memory limit rows");
        copy(user, once);
        if (open_ok(fx("base.sqlite"), user, GOOD, &db)) { CHECK(0, "second open of the layer from %d", v); continue; }
        pqdb_close(db);
        CHECK(same_file(user, once), "a second open changed the layer migrated from %d", v);
    }
}

/* an older user layer that another process works on at the same moment (spec section 3.6; the first minute after an
 * upgrade, when every program opens the store): the backup of another migration, still being written, is no obstacle;
 * a layer that is held is busy by name, whichever lock holds it, and is left as it was with nothing beside it but the
 * backup */
static void migration_beside_another(void)
{
    static const char *const lock[] = { "BEGIN IMMEDIATE", "BEGIN EXCLUSIVE" };
    char *t = tmpdir(), *user = under(t, "user.sqlite"), bak[600];
    ent e[32];
    pqdb *db;
    pqdb_error err;
    sqlite3 *w;
    snprintf(bak, sizeof bak, "%s.user_version-5", user);
    copy(fx("user-v5.sqlite"), user);
    copy(fx("user-v5.sqlite"), bak);
    CHECK(sqlite3_open(bak, &w) == SQLITE_OK && sqlite3_exec(w, "BEGIN EXCLUSIVE", NULL, NULL, NULL) == SQLITE_OK, "the backup is not held");
    if (open_ok(fx("base.sqlite"), user, GOOD, &db)) CHECK(0, "open of a layer another process is taking a backup of");
    else pqdb_close(db);
    CHECK(version_of(user) == PQDB_SCHEMA_VERSION, "the layer is at %d", version_of(user));
    sqlite3_exec(w, "ROLLBACK", NULL, NULL, NULL);
    sqlite3_close(w);
    for (int k = 0; k < 2; k++) {
        copy(fx("user-v5.sqlite"), user);
        CHECK(sqlite3_open(user, &w) == SQLITE_OK && sqlite3_exec(w, lock[k], NULL, NULL, NULL) == SQLITE_OK, "the layer is not held");
        expect_refusal(fx("base.sqlite"), user, GOOD, "qualification-db.busy", &err);
        CHECK(strstr(err.message, user) != NULL, "%s: %s", lock[k], err.message);
        sqlite3_exec(w, "ROLLBACK", NULL, NULL, NULL);
        sqlite3_close(w);
        CHECK(same_file(user, fx("user-v5.sqlite")), "%s: a refused migration changed the layer", lock[k]);
    }
    CHECK(version_of(bak) == 5, "the backup of the layer at 5 is at %d", version_of(bak));
    CHECK(snapshot(t, e) == 3, "%d entries, not the directory's own, the layer and its backup", snapshot(t, e));
}

/* a base older than the reader (#122): the records package at 2 under a reader at 4. Opened with a user layer at the
 * reader's version, alone, and at 1 beside a user layer at 1, it answers every row it holds, as the same base at the
 * reader's version does, and its file is left byte for byte as it was, at its own version: migrated in memory, never
 * on disk */
static int rows_same(const rows *a, const rows *b)
{
    if (a->n != b->n)
        return 0;
    for (int i = 0; i < a->n; i++)
        if (strcmp(a->r[i].layer, b->r[i].layer) || strcmp(a->r[i].sha, b->r[i].sha) || strcmp(a->r[i].uri, b->r[i].uri) ||
            a->r[i].rate != b->r[i].rate || a->r[i].quantum != b->r[i].quantum || a->r[i].median != b->r[i].median)
            return 0;
    return 1;
}
static void t26_older_base(void)
{
    static const char *const old[] = { "base-v2.sqlite", "base-v1.sqlite", "base-v5.sqlite" };
    pqdb *db;
    rows want, got;
    pqdb_query q = any();
    char *root = tmpdir(), *base = under(root, "base.sqlite"), *user = under(root, "user.sqlite"), *was = under(root, "was.sqlite");
    if (open_ok(fx("base.sqlite"), fx("user.sqlite"), GOOD, &db)) { CHECK(0, "open of the base at %d", PQDB_SCHEMA_VERSION); return; }
    CHECK(walk(db, &q, &want) == 0 && want.n > 0, "the rows of the base at %d and the user layer", PQDB_SCHEMA_VERSION);
    pqdb_close(db);
    for (int k = 0; k < 3; k++) {
        int v = version_of(fx(old[k]));
        CHECK(v > 0 && v < PQDB_SCHEMA_VERSION, "%s is at %d", old[k], v);
        copy(fx(old[k]), base);
        copy(fx(old[k]), was);
        copy(fx(k == 1 ? "user-v1.sqlite" : "user.sqlite"), user);
        if (open_ok(base, user, GOOD, &db)) { CHECK(0, "open of the base at %d, user layer at %d", v, version_of(user)); continue; }
        CHECK(walk(db, &q, &got) == 0, "walk over the base at %d", v);
        CHECK(rows_same(&want, &got), "the base at %d with a user layer: %d rows, at %d %d", v, got.n, PQDB_SCHEMA_VERSION, want.n);
        CHECK(!pqdb_base_absent(db), "the base at %d reads as absent", v);
        pqdb_close(db);
        CHECK(same_file(base, was) && version_of(base) == v, "the base at %d was written (now at %d)", v, version_of(base));
        CHECK(version_of(user) == PQDB_SCHEMA_VERSION, "the user layer is at %d", version_of(user));
        if (open_ok(base, NULL, GOOD, &db)) { CHECK(0, "open of the base at %d alone", v); continue; }
        CHECK(walk(db, &q, &got) == 0 && matches_expect(&got, fx("expect-base.tsv")), "the base at %d alone is not the base's rows", v);
        pqdb_close(db);
        CHECK(same_file(base, was), "the base at %d alone was written", v);
    }
}

/* ---- the pin's words (section 3.7, pqdb_pin_of) and a changed store (pqdb_changed) ---- */
struct pin_case { const char *uri, *verdict, *pool; int status; };
static const struct pin_case PIN_CASES[] = {
    { "urn:pin-suitable", "in-process", NULL, 0 },
    { "urn:pin-conditional-groupable", "in-process", NULL, 0 },
    { "urn:pin-conditional-other", "isolated", NULL, 0 },
    { "urn:pin-conditional-none", "isolated", NULL, 0 },
    { "urn:pin-unsuitable", "refused", NULL, 0 },
    { "urn:pin-unknown", NULL, NULL, 0 },
    /* a step's isolated never stands over the verdict's in-process; a refused step stands (#131) */
    { "urn:pin-isolated-step", "in-process", "cores", 0 },
    { "urn:pin-refused-step", "refused", NULL, 0 },
    { "urn:pin-unknown-isolated-step", "isolated", NULL, 0 },
    { "urn:pin-not-run-step", NULL, NULL, 0 },
    { "urn:pin-pool-off", "in-process", "off", 0 },
    { "urn:pin-pool-not-asked", "in-process", NULL, 0 },
    { "urn:pin-unsuitable-pool", "refused", NULL, 0 },
    { "urn:pin-conditional-isolated-step", "isolated", NULL, 0 },
    { "urn:pin-not-measured", NULL, NULL, 0 },
    { "urn:pin-unpinnable", NULL, NULL, 1 },
    { "urn:pin-no-layout", NULL, NULL, 1 },
    /* the history adjustment as the store records it stands over the measured word */
    { "urn:pin-adjusted-demote", "isolated", NULL, 0 },
    { "urn:pin-adjusted-null", NULL, NULL, 0 },
    { "urn:pin-adjusted-other-class", "refused", NULL, 0 },
    { "urn:pin-adjusted-latest", "isolated", NULL, 0 },
    { "urn:pin-adjusted-other-host", "in-process", NULL, 0 },
};
struct pin_ask { pqdb *db; const char *host, *klass; pqdb_pin *pin; int status; };
static int pin_of_first(const pqdb_result *x, void *ctx)
{
    struct pin_ask *a = ctx;
    a->status = pqdb_pin_of(a->db, x, a->host, a->klass, a->pin);
    return 1;   /* one cell is enough: every cell of a record gives the same pin */
}
static int pin_of_class(pqdb *db, const char *uri, const char *host, const char *klass, pqdb_pin *pin)
{
    pqdb_query q = any();
    struct pin_ask a = { db, host, klass, pin, -99 };
    q.uri = uri;
    pin->verdict = pin->pool = "(unset)";
    pqdb_each(db, &q, pin_of_first, &a);
    return a.status;
}
static int pin_of(pqdb *db, const char *uri, const char *host, pqdb_pin *pin)
{
    return pin_of_class(db, uri, host, NULL, pin);
}
static int same_word(const char *a, const char *b) { return (!a && !b) || (a && b && strcmp(a, b) == 0); }

/* ---- the plugins that may share the worker of their own chain (section 6.0, pqdb_own_chain_of): what the pin says of
   each, and the answer ---- */
struct fault_case { const char *uri, *verdict; int own_chain; };
static const struct fault_case FAULT_CASES[] = {
    { "urn:pin-fault-run", "isolated", 1 },
    { "urn:pin-fault-both-and-groupable", "isolated", 1 },
    { "urn:pin-fault-and-other", "isolated", 0 },
    { "urn:pin-fault-and-unknown", "isolated", 0 },
    { "urn:pin-fault-and-unsuitable", "isolated", 0 },
    { "urn:pin-fault-refused-step", "refused", 0 },
    { "urn:pin-fault-unsuitable", "refused", 0 },
    { "urn:pin-fault-unknown-verdict", "isolated", 0 },
    { "urn:pin-fault-not-measured", "isolated", 0 },
    { "urn:pin-fault-history-crash", "isolated", 0 },          /* the history counts a crash */
    { "urn:pin-fault-history-moved", "isolated", 0 },          /* it moved the verdict */
    { "urn:pin-fault-history-nothing", "isolated", 1 },        /* it holds nothing against the plugin */
    { "urn:pin-fault-history-no-record", "isolated", 1 },      /* it has no line of the plugin */
    { "urn:pin-fault-history-crash-forgotten", "isolated", 1 }, /* the latest block counts none */
    { "urn:pin-fault-no-layout", NULL, 0 },            /* no whole pin */
    { "urn:pin-conditional-other", "isolated", 0 },
    { "urn:pin-conditional-none", "isolated", 0 },
    { "urn:pin-conditional-groupable", "in-process", 0 },
    { "urn:pin-suitable", "in-process", 0 },
    { "urn:pin-unsuitable", "refused", 0 },
};
struct own_chain_ask { pqdb *db; const char *host, *klass; int answer; };
/* the answer for the first cell of a walk: every cell of a record gives the same */
static int own_chain_of_first(const pqdb_result *x, void *ctx)
{
    struct own_chain_ask *a = ctx;
    a->answer = pqdb_own_chain_of(a->db, x, a->host, a->klass);
    return 1;
}
/* what pqdb_own_chain_of says of a plugin's record: 1, 0, a refusal's status, or -99 for no record of it */
static int own_chain_of(pqdb *db, const char *uri, const char *host, const char *klass)
{
    pqdb_query q = any();
    struct own_chain_ask a = { db, host, klass, -99 };
    q.uri = uri;
    pqdb_each(db, &q, own_chain_of_first, &a);
    return a.answer;
}
/* a plugin isolated for real-time faults only may share its own chain, and no other isolated plugin may */
static void spec_own_chain(void)
{
    pqdb *db;
    pqdb_pin pin;
    pqdb_error e = { 0 };
    if (open_ok(fx("pins.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    for (size_t i = 0; i < sizeof FAULT_CASES / sizeof *FAULT_CASES; i++) {
        const struct fault_case *c = &FAULT_CASES[i];
        int got = own_chain_of(db, c->uri, "omx-clap-host", NULL);
        pin_of(db, c->uri, "omx-clap-host", &pin);
        CHECK(got == c->own_chain && same_word(pin.verdict, c->verdict), "%s: %d under %s, wanted %d under %s", c->uri, got,
              pin.verdict ? pin.verdict : "(none)", c->own_chain, c->verdict ? c->verdict : "(none)");
    }
    CHECK(own_chain_of(db, "urn:pin-fault-run", "openmixer-pi-4gb", NULL) == 0, "a host with no verdict");
    /* a crash of another host class does not count, as in the pin's word */
    CHECK(own_chain_of(db, "urn:pin-fault-history-crash", "omx-clap-host", "aarch64/4/2-2.5GHz") == 1, "another class's history");
    CHECK(own_chain_of(db, "urn:pin-fault-history-crash", "omx-clap-host", "x86_64/5-8/2.5-3.5GHz") == 0, "its own class's history");
    pqdb_close(db);
    /* the same rows in a user layer, whose handle is another */
    if (open_ok("/nonexistent/base.sqlite", fx("pins-user.sqlite"), GOOD, &db)) { CHECK(0, "open the user layer"); return; }
    CHECK(own_chain_of(db, "urn:pin-fault-run", "omx-clap-host", NULL) == 1, "a record of the user layer");
    pqdb_close(db);
    /* the codes are the domain's: one that does not declare them leaves every isolated plugin alone, and opens */
    if (open_ok(fx("pins.sqlite"), NULL, contract("contract-no-own-chain"), &db)) { CHECK(0, "open no-own-chain"); return; }
    CHECK(own_chain_of(db, "urn:pin-fault-run", "omx-clap-host", NULL) == 0, "a domain without the item");
    CHECK(pin_of(db, "urn:pin-fault-run", "omx-clap-host", &pin) == 0 && same_word(pin.verdict, "isolated"), "its pin's word");
    pqdb_close(db);
    /* one with more codes than the reader holds is refused, never read in part */
    CHECK(pqdb_open_at(fx("pins.sqlite"), NULL, contract("contract-own-chain-17"), &db, &e) != 0 &&
          strstr(e.message, "QUALIFICATION_OWN_CHAIN_CONDITIONAL_CODES") != NULL, "17 codes: %s", e.message);
}
static void spec_pin_words(void)
{
    pqdb *db;
    pqdb_pin pin;
    if (open_ok(fx("pins.sqlite"), NULL, GOOD, &db)) { CHECK(0, "open"); return; }
    for (size_t i = 0; i < sizeof PIN_CASES / sizeof *PIN_CASES; i++) {
        const struct pin_case *c = &PIN_CASES[i];
        int status = pin_of(db, c->uri, "omx-clap-host", &pin);
        CHECK(status == c->status && same_word(pin.verdict, c->verdict) && same_word(pin.pool, c->pool),
              "%s: status %d verdict %s pool %s, wanted %d %s %s", c->uri, status, pin.verdict ? pin.verdict : "(none)",
              pin.pool ? pin.pool : "(none)", c->status, c->verdict ? c->verdict : "(none)", c->pool ? c->pool : "(none)");
    }
    /* a host the record holds no verdict of: no verdict word, and the record still gives a whole pin */
    CHECK(pin_of(db, "urn:pin-suitable", "openmixer-pi-4gb", &pin) == 0 && !pin.verdict && !pin.pool, "a host with no verdict");
    /* a history class names the blocks that count: another class's adjustment leaves the measured word */
    CHECK(pin_of_class(db, "urn:pin-adjusted-other-class", "omx-clap-host", "x86_64/5-8/2.5-3.5GHz", &pin) == 0 &&
          same_word(pin.verdict, "in-process"), "another class's adjustment: %s", pin.verdict ? pin.verdict : "(none)");
    CHECK(pin_of_class(db, "urn:pin-adjusted-other-class", "omx-clap-host", "aarch64/4/2-2.5GHz", &pin) == 0 &&
          same_word(pin.verdict, "refused"), "its own class's adjustment: %s", pin.verdict ? pin.verdict : "(none)");
    pqdb_close(db);
    /* the groupable codes are the domain's: a document that declares one more makes that reason groupable */
    if (open_ok(fx("pins.sqlite"), NULL, contract("contract-groupable-two"), &db)) { CHECK(0, "open groupable-two"); return; }
    CHECK(pin_of(db, "urn:pin-conditional-other", "omx-clap-host", &pin) == 0 && same_word(pin.verdict, "in-process"),
          "the rule follows the domain's item: %s", pin.verdict ? pin.verdict : "(none)");
    pqdb_close(db);
}
static void touch_later(const char *path)
{
    struct timespec t[2];
    struct stat st;
    stat(path, &st);
    t[0] = st.st_atim; t[1] = st.st_mtim;
    t[1].tv_sec += 2;
    utimensat(AT_FDCWD, path, t, 0);
}
static void spec_changed(void)
{
    char *d = tmpdir();
    char base[512], user[512], wal[512], next[512];
    pqdb *db;
    snprintf(base, sizeof base, "%s", under(d, "base.sqlite"));
    snprintf(user, sizeof user, "%s", under(d, "user.sqlite"));
    snprintf(wal, sizeof wal, "%s-wal", user);
    snprintf(next, sizeof next, "%s", under(d, "next.sqlite"));
    copy(fx("base.sqlite"), base);
    /* a user layer absent at the open, then there */
    if (open_ok(base, user, GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(pqdb_changed(db) == 0, "an untouched store is no change");
    CHECK(pqdb_changed(db) == 0, "asking twice changes nothing");
    copy(fx("user.sqlite"), user);
    CHECK(pqdb_changed(db) == 1, "a user layer that appeared is a change");
    pqdb_close(db);
    /* the base replaced by a rename over it */
    if (open_ok(base, user, GOOD, &db)) { CHECK(0, "open"); return; }
    CHECK(pqdb_changed(db) == 0, "the store as opened");
    copy(fx("base.sqlite"), next);
    CHECK(rename(next, base) == 0, "rename");
    CHECK(pqdb_changed(db) == 1, "a base renamed over is a change");
    pqdb_close(db);
    /* the user layer written in place: its modification time moves */
    if (open_ok(base, user, GOOD, &db)) { CHECK(0, "open"); return; }
    touch_later(user);
    CHECK(pqdb_changed(db) == 1, "a user layer written in place is a change");
    pqdb_close(db);
    /* a -wal beside the user layer */
    if (open_ok(base, user, GOOD, &db)) { CHECK(0, "open"); return; }
    copy(fx("user.sqlite"), wal);
    CHECK(pqdb_changed(db) == 1, "a -wal that appeared is a change");
    unlink(wal);
    pqdb_close(db);
    CHECK(pqdb_changed(NULL) == 0, "no handle, no change");
}

typedef struct { const char *name; void (*fn)(void); int scoped; } test;
static const test TESTS[] = {
    { "01 absent base is an empty base layer", t01_absent_base, 0 }, { "01 a base that is a directory", t01_base_is_a_directory, 0 },
    { "01 a base that is junk", t01_base_is_junk, 0 }, { "01 a base of another version", t01_base_wrong_version, 0 },
    { "01 a base that cannot be read", t01_base_not_readable, 0 }, { "01 a base path through a file", t01_base_under_a_file, 0 }, { "02 absent user layer", t02_absent_user, 0 },
    { "03 one schema version", t03_versions, 0 }, { "04 word not in the domain", t04_word_unknown, 0 },
    { "05 domain too old", t05_domain_too_old, 0 }, { "06 whole-record merge", t06_whole_record_merge, 0 },
    { "07 a user record shadows the whole base record", t07_shadows_whole, 0 },
    { "08 another key is not shadowed", t08_other_key_not_shadowed, 0 }, { "09 package lookup", t09_package_lookup, 0 },
    { "10 read only", t10_read_only, 0 }, { "10 snapshots ignore neighbours", snapshot_neighbours, 0 }, { "12 busy", t12_busy, 0 }, { "13 figures agree with qualcost", t13_figures, 0 },
    { "16 hot journal", t16_hot_journal, 0 }, { "17 adapter code in parts", t17_adapter_code, 0 },
    { "18 verdict of a result", t18_verdict, 0 }, { "26 a base older than the reader", t26_older_base, 0 },
    { "spec 17 the identity fields", spec17_identity, 0 }, { "spec 18 pqdb_files", spec18_files, 0 }, { "spec 18 pqdb_files_scheme", spec18_files_scheme, 0 },
    { "spec 19 binary_path and layer filters", spec19_filters, 0 },
    { "spec 20 pqdb_counts", spec20_counts, 0 }, { "spec 21 pqdb_record_json", spec21_record_json, 0 },
    { "spec 24 read only still", spec24_read_only, 0 },
    { "the words of a record's pin", spec_pin_words, 0 }, { "a plugin that may share its own chain", spec_own_chain, 0 }, { "a changed store", spec_changed, 0 },
    { "the reference tier answers where two tiers hold a cell", tier_pick, 0 },
    { "the newer set answers where two sets of one tier hold a cell", newer_pick, 0 },
    { "a read for one plugin steps over no other plugin's cells", one_plugin_read, 0 },
    { "hosting words checked as any", hosting_columns, 0 }, { "the hosting domain is read", hosting_domain_read, 0 }, { "numbers as JSON.stringify writes them", number_edges, 0 },
    { "the document under a comma locale", comma_locale, 0 }, { "a non-finite number is refused", non_finite, 0 },
    { "pqdb_each refuses a non-finite figure", each_non_finite, 0 }, { "pqdb_each refuses no handle by contract", each_null_handle, 0 }, { "pqdb_number", number_writer, 0 }, { "19 PQDB_QUERY_ANY", t19_query_any, 0 }, { "20 PQDB_QUERY_ANY fields", t20_query_any_fields, 0 },
    { "25 a user layer at 1 is migrated on open", t25_migrate_user_layer, 0 },
    { "a layer at 4 and one at 5 reach 6 by the steps in order", chain_4_and_5, 0 },
    { "a layer another process migrates or holds at the same moment", migration_beside_another, 0 },
    { "11 no environment in production", t11_no_environment, 1 }, { "15 scopes", t15_scopes, 1 },
};

/* test_reader pins <user layer> <contract dir> <host>: the pin words of every result of a store whose base is absent, one
   line a record ("<uri> <verdict|-> <pool|->"), for the round trip of test_pool_round_trip.sh */
static int print_one_pin(const pqdb_result *x, void *ctx)
{
    void **c = ctx;
    pqdb_pin pin;
    int rc = pqdb_pin_of(c[0], x, c[1], NULL, &pin);
    printf("%s %s %s %d\n", x->uri, pin.verdict ? pin.verdict : "-", pin.pool ? pin.pool : "-", rc);
    return 0;
}
static int print_pins(const char *user, const char *cdir, const char *host)
{
    pqdb *db;
    pqdb_error e;
    pqdb_query q = PQDB_QUERY_ANY;
    void *ctx[2];
    /* the rehash's search places, from the environment as the command reads them (spec section 3.8) */
    pqdb_search search = { getenv("HOME"), getenv("CLAP_PATH"), getenv("LV2_PATH") };
    if (pqdb_open_at_search("/nonexistent/base.sqlite", user, cdir, &search, &db, &e) != 0) { fprintf(stderr, "%s: %s\n", e.code, e.message); return 1; }
    ctx[0] = db; ctx[1] = (void *)host;
    pqdb_each(db, &q, print_one_pin, ctx);
    pqdb_close(db);
    return 0;
}

/* test_reader nofig <user layer> <contract dir> <format> <uri> <host> <path>=<sha256>...: "refused <reason>" when the
   store holds a figure-less record of exactly those files, else "none", for test_no_figures.sh */
static int print_no_figures(int argc, char **argv)
{
    pqdb *db;
    pqdb_error e;
    const char *path[32], *sha[32], *reason = NULL;
    char buf[32][512];
    int n = 0, rc;
    for (int i = 7; i < argc && n < 32; i++, n++) {
        char *eq;
        snprintf(buf[n], sizeof buf[n], "%s", argv[i]);
        eq = strrchr(buf[n], '=');
        if (!eq) return 2;
        *eq = 0;
        path[n] = buf[n];
        sha[n] = eq + 1;
    }
    if (pqdb_open_at("/nonexistent/base.sqlite", argv[2], argv[3], &db, &e) != 0) { fprintf(stderr, "%s: %s\n", e.code, e.message); return 1; }
    rc = pqdb_no_figures_of(db, argv[4], argv[5], argv[6], n, path, sha, &reason);
    if (rc == 1) printf("refused %s\n", reason); else if (rc == 0) printf("none\n"); else printf("refusal %d\n", rc);
    pqdb_close(db);
    return 0;
}

int main(int argc, char **argv)
{
    int scoped = argc > 3 && strcmp(argv[3], "scopes") == 0, ran = 0, bad = 0;
    if (argc >= 7 && strcmp(argv[1], "nofig") == 0)
        return print_no_figures(argc, argv);
    if (argc == 5 && strcmp(argv[1], "pins") == 0)
        return print_pins(argv[2], argv[3], argv[4]);
    if (argc < 3) { fprintf(stderr, "usage: test_reader <fixture dir> <contract fixtures dir> [scopes]\n"); return 2; }
    FX = argv[1]; CT = argv[2];
    for (size_t i = 0; i < sizeof TESTS / sizeof *TESTS; i++) {
        int before = failures;
        if (TESTS[i].scoped != scoped) continue;
        TESTS[i].fn();
        if (skip_reason) { printf("skip   %s: %s\n", TESTS[i].name, skip_reason); skip_reason = NULL; continue; }
        printf("%s %s\n", failures == before ? "ok    " : "not ok", TESTS[i].name);
        ran++; bad += failures != before;
    }
    tmp_clean();
    printf("%d tests, %d failed, %d checks\n", ran, bad, checks);
    return bad ? 1 : 0;
}
