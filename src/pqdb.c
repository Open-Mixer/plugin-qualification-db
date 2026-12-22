/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/* The qualification store's reader (this repository's qualification store spec, sections 2, 3, 4 and 6).
 * It reads no environment variable: the command and the tests do. Never called from a real-time path. */
#define _GNU_SOURCE
#include <plugin-hostd/pqdb.h>
#include "pqdb_internal.h"
#include "pqdb_record.h"
#include "pqdb_sql.h"   /* PQDB_DDL and the migrations, generated from schema/ by the Makefile */

#include "pqdb_check.h"   /* OMXC_PRE, OMXC_POST: the checked conditions of every function touched */
#include <omx-contract/domain.h>
#include <sqlite3.h>
#include <plugin-db/pin.h>   /* the digest of a file, elf-load/1 and file/1: the rehash of 3 to 4 */

#include <ctype.h>
#include <dirent.h>
#include <fcntl.h>
#include <errno.h>
#include <math.h>
#include <pwd.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define BASE_PATH "/usr/share/omx/qualification/qualification.sqlite"
#define SYSTEM_PATH "/var/lib/omx/qualification/qualification.sqlite"
#define USER_SUFFIX "/.local/share/omx/qualification/qualification.sqlite"
#define BUSY_MS 250

/* the statuses: negative, named by pqdb_code(); a callback of pqdb_each returns a positive value of its own */
enum { S_OK = 0, S_UNREADABLE = -1, S_NOT_A_STORE = -2, S_SCHEMA_MISMATCH = -3, S_SCHEMA_OTHER = -4,
       S_DOMAIN_TOO_OLD = -5, S_WORD_UNKNOWN = -6, S_HOT_JOURNAL = -7, S_BUSY = -8, S_CONTRACT = -9, S_LAYER = -10 };
/* the exit of a function whose POST is S_OK or a refusal: never a positive status (checked) */
#define RET_POST_STATUS(expr) do { int st_ = (expr); OMXC_POST(st_ <= S_OK); return st_; } while (0)
/* the exit of a walk: 0, a callback's own positive value, or a status of this reader (checked) */
#define RET_POST_WALK(expr) do { int st_ = (expr); OMXC_POST(st_ >= S_LAYER); return st_; } while (0)
static const char *const CODES[] = {
    NULL, "qualification-db.unreadable", "qualification-db.not-a-store",
    "qualification-db.schema-mismatch", "qualification-db.schema-other", "qualification-db.domain-too-old",
    "qualification-db.word-unknown", "qualification-db.hot-journal", "qualification-db.busy", NULL,
    "qualification-db.layer-unknown" };

/* what a layer's file (or its -wal) was when the handle opened it, so pqdb_changed can tell it is another */
typedef struct { int present; dev_t dev; ino_t ino; off_t size; struct timespec mtime; } stamp;

struct pqdb {
    sqlite3 *base, *user;           /* base NULL: no base file, an empty base layer (pqdb_base_absent) */
    char *base_path, *user_path;    /* the layers' places, as opened; user NULL: no user layer asked for */
    stamp seen[4];                  /* base, base -wal, user, user -wal at the open */
    char groupable[16][96];         /* QUALIFICATION_GROUPABLE_CONDITIONAL_CODES of the installed qualification domain */
    int ngroupable;
    char verdict_rating[64], verdict_deciding[64], no_figures_reason[64];
    char msg[256];                  /* what the last refusal of pqdb_each said */
};

const char *pqdb_message(const pqdb *db)
{
    return db->msg[0] ? db->msg : NULL;
}

/** The name of a status (pqdb.h).
 * PRE: none: any int is a status or not one.
 * POST: NULL for 0, a positive value, a status below S_LAYER (the writer's refusals, named in err->code) and S_CONTRACT
 *       (the loader's own code is in the error's code); otherwise the status's "qualification-db.<name>" (checked). */
const char *pqdb_code(int status)
{
    const char *code = status >= 0 || status < S_LAYER ? NULL : CODES[-status];
    OMXC_POST(!code || strncmp(code, "qualification-db.", 17) == 0);
    return code;
}

static int fail(pqdb_error *err, int status, const char *fmt, ...)
{
    va_list ap;
    if (err) {
        err->code = pqdb_code(status);
        va_start(ap, fmt);
        vsnprintf(err->message, sizeof err->message, fmt, ap);
        va_end(ap);
    }
    return status;
}

/* the status of a SQLite failure, by its extended code */
static int status_of(sqlite3 *db)
{
    switch (sqlite3_extended_errcode(db)) {
    case SQLITE_READONLY_ROLLBACK: return S_HOT_JOURNAL;
    case SQLITE_BUSY: case SQLITE_BUSY_RECOVERY: case SQLITE_BUSY_SNAPSHOT: case SQLITE_LOCKED: return S_BUSY;
    default: return S_UNREADABLE;
    }
}
static int fail_sql(pqdb_error *err, sqlite3 *db, const char *path, const char *what)
{
    int st = status_of(db);
    if (st == S_HOT_JOURNAL)
        return fail(err, st, "%s: the layer has a hot journal (%s-journal): its writer stopped inside a transaction; "
                    "a read-only reader cannot roll it back, so nothing was changed", path, path);
    if (st == S_BUSY)
        return fail(err, st, "%s: locked by its writer for more than %d ms", path, BUSY_MS);
    return fail(err, st, "%s: %s: %s", path, what, sqlite3_errmsg(db));
}

static int exists(const char *path, int *err_no)
{
    struct stat st;
    if (stat(path, &st) == 0)
        return 1;
    *err_no = errno;
    return 0;
}

static char *uri_of(const char *path, const char *query)
{
    size_t n = strlen(path) * 3 + strlen(query) + 16;
    char *u = malloc(n), *o;
    if (!u)
        return NULL;
    o = u + sprintf(u, "file:");
    for (const char *p = path; *p; p++) {
        if (*p == '%' || *p == '?' || *p == '#')
            o += sprintf(o, "%%%02X", (unsigned char)*p);
        else
            *o++ = *p;
    }
    sprintf(o, "?%s", query);
    return u;
}

static int one_int(sqlite3 *db, const char *sql, int *val, int *got)
{
    sqlite3_stmt *st;
    int rc = sqlite3_prepare_v2(db, sql, -1, &st, NULL);
    if (rc != SQLITE_OK)
        return rc;
    rc = sqlite3_step(st);
    *got = rc == SQLITE_ROW;
    if (rc == SQLITE_ROW) { *val = sqlite3_column_int(st, 0); rc = SQLITE_OK; }
    else if (rc == SQLITE_DONE) rc = SQLITE_OK;
    sqlite3_finalize(st);
    return rc;
}

/* open one layer and read its user_version */
static int open_layer(const char *path, int user, sqlite3 **out, int *version, pqdb_error *err)
{
    char *uri = uri_of(path, user ? "mode=ro" : "mode=ro&immutable=1");
    sqlite3 *db = NULL;
    int rc, got, st;
    if (!uri)
        return fail(err, S_UNREADABLE, "%s: out of memory", path);
    rc = sqlite3_open_v2(uri, &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI, NULL);
    free(uri);
    if (rc != SQLITE_OK) {
        st = fail(err, S_UNREADABLE, "%s: SQLite cannot open it: %s", path, db ? sqlite3_errmsg(db) : "out of memory");
        sqlite3_close(db);
        return st;
    }
    sqlite3_extended_result_codes(db, 1);
    if (user)
        sqlite3_busy_timeout(db, BUSY_MS);
    rc = one_int(db, "PRAGMA user_version", version, &got);
    if (rc != SQLITE_OK) {
        st = fail_sql(err, db, path, "cannot read it");
        sqlite3_close(db);
        return st;
    }
    *out = db;
    return S_OK;
}

/* the layer's store_info: user_layer must be what the file's place says */
static int check_store(sqlite3 *db, const char *path, int want_user, pqdb_error *err)
{
    sqlite3_stmt *st;
    int rc = sqlite3_prepare_v2(db, "SELECT user_layer FROM store_info WHERE one = 1", -1, &st, NULL), have = -1;
    if (rc != SQLITE_OK) {
        if (status_of(db) != S_UNREADABLE)
            return fail_sql(err, db, path, "cannot read it");
        return fail(err, S_NOT_A_STORE, "%s: no store_info table: not a qualification store", path);
    }
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW)
        have = sqlite3_column_int(st, 0);
    sqlite3_finalize(st);
    if (rc != SQLITE_ROW && rc != SQLITE_DONE)
        return fail_sql(err, db, path, "cannot read store_info");
    if (have < 0)
        return fail(err, S_NOT_A_STORE, "%s: no store_info row: not a qualification store", path);
    if (have != want_user)
        return fail(err, S_NOT_A_STORE, "%s: it is a %s layer, opened as the %s", path, have ? "user" : "base",
                    want_user ? "user layer" : "base");
    return S_OK;
}

/* ---- the word check ---- */
typedef struct { omx_domain *d[16]; char name[16][64]; int n; } domains;

static omx_domain *domain_named(const domains *ds, const char *name)
{
    for (int i = 0; i < ds->n; i++)
        if (strcmp(ds->name[i], name) == 0)
            return ds->d[i];
    return NULL;
}
static void domains_close(domains *ds)
{
    for (int i = 0; i < ds->n; i++)
        omx_domain_close(ds->d[i]);
    ds->n = 0;
}

/** Open every domain the store was checked against (store_domain), at the version it records.
 * PRE: db is an open store, path names it, ds is the caller's (checked); cdir NULL means the installed contract.
 * POST: S_OK with ds holding one open domain per store_domain row; otherwise ds holds none and err names the refusal,
 *       its words copied before the row they come from is released (checked). */
static int open_domains(sqlite3 *db, const char *path, const char *cdir, domains *ds, pqdb_error *err)
{
    int status;
    OMXC_PRE(db && path && ds);
    sqlite3_stmt *st;
    int rc = sqlite3_prepare_v2(db, "SELECT domain, version FROM store_domain ORDER BY domain", -1, &st, NULL);
    if (rc != SQLITE_OK)
        return fail_sql(err, db, path, "cannot read store_domain");
    ds->n = 0;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        const char *name = (const char *)sqlite3_column_text(st, 0), *ver = (const char *)sqlite3_column_text(st, 1);
        omx_domain_error e;
        int lrc;
        if (ds->n >= 16 || strlen(name) >= 64) {
            domains_close(ds); sqlite3_finalize(st);
            return fail(err, S_NOT_A_STORE, "%s: store_domain holds too many or too long domains", path);
        }
        lrc = cdir ? omx_domain_open_at(cdir, name, ver, &ds->d[ds->n], &e) : omx_domain_open(name, ver, &ds->d[ds->n], &e);
        if (lrc != 0) {
            if (lrc == OMX_CONTRACT_CODE_PACKAGE_TOO_OLD)       /* name and ver live in st: written before it goes */
                status = fail(err, S_DOMAIN_TOO_OLD, "%s was checked against the domain %s at %s: %s", path, name, ver, e.message);
            else {
                status = S_CONTRACT;
                if (err) {
                    err->code = e.code;
                    snprintf(err->message, sizeof err->message, "%s: %s", path, e.message);
                }
            }
            domains_close(ds); sqlite3_finalize(st);
            OMXC_POST(ds->n == 0);
            return status;
        }
        snprintf(ds->name[ds->n], 64, "%s", name);
        ds->n++;
    }
    sqlite3_finalize(st);
    if (rc != SQLITE_DONE) { domains_close(ds); return fail_sql(err, db, path, "cannot read store_domain"); }
    OMXC_POST(ds->n >= 0 && ds->n <= 16);
    return S_OK;
}

typedef struct { omx_domain *d; char item[96]; } item_ref;
/* a column's items: the hosting pattern alone expands to every HOSTING_<group>_CODES item (19 today, section 3.4) */
#define MAX_ITEMS 64
typedef struct { item_ref it[MAX_ITEMS]; int n; } item_set;

static int in_items(const item_set *s, const char *word, const char *suffix)
{
    omx_domain_word_info wi;
    for (int i = 0; i < s->n; i++) {
        size_t l = strlen(s->it[i].item), m = suffix ? strlen(suffix) : 0;
        if (suffix && (l < m || strcmp(s->it[i].item + l - m, suffix) != 0))
            continue;
        if (omx_domain_word(s->it[i].d, s->it[i].item, word, &wi) == 0)
            return 1;
    }
    return 0;
}
static int has_item(const item_set *s, const char *suffix)
{
    for (int i = 0; i < s->n; i++) {
        size_t l = strlen(s->it[i].item), m = strlen(suffix);
        if (l >= m && strcmp(s->it[i].item + l - m, suffix) == 0)
            return 1;
    }
    return 0;
}
static int all_digits(const char *s)
{
    if (!*s)
        return 0;
    for (; *s; s++)
        if (!isdigit((unsigned char)*s))
            return 0;
    return 1;
}

/* An adapter code is `<host>.<kind>` or `<host>.<kind>-<parameter>` (section 3.4): the host a word of the host
 * profiles, the kind a word of the adapter code kinds, the parameter what the kind takes. */
static int adapter_code_ok(const item_set *s, const char *word)
{
    const char *dot = strchr(word, '.');
    char host[96];
    if (!dot || (size_t)(dot - word) >= sizeof host || !has_item(s, "ADAPTER_CODE_KINDS"))
        return 0;
    snprintf(host, sizeof host, "%.*s", (int)(dot - word), word);
    if (!in_items(s, host, "ADAPTER_HOSTS"))
        return 0;
    for (int i = 0; i < s->n; i++) {
        size_t l = strlen(s->it[i].item);
        int count;
        if (l < 18 || strcmp(s->it[i].item + l - 18, "ADAPTER_CODE_KINDS") != 0)
            continue;
        count = omx_domain_word_count(s->it[i].d, s->it[i].item);
        for (int k = 0; k < count; k++) {
            omx_domain_word_info wi;
            const char *rest = dot + 1;
            size_t kl;
            if (omx_domain_word_at(s->it[i].d, s->it[i].item, k, &wi) != 0)
                continue;
            kl = strlen(wi.word);
            if (strncmp(rest, wi.word, kl) != 0)
                continue;
            if (rest[kl] == 0)
                return strcmp(wi.word, "resp") != 0 && strcmp(wi.word, "exit") != 0 && strcmp(wi.word, "signal") != 0;
            if (rest[kl] != '-')
                continue;
            if (strcmp(wi.word, "resp") == 0 || strcmp(wi.word, "exit") == 0) {
                if (all_digits(rest + kl + 1))
                    return 1;
            } else if (strcmp(wi.word, "signal") == 0) {
                if (in_items(s, rest + kl + 1, "PROBE_SIGNALS"))
                    return 1;
            }
        }
    }
    return 0;
}

static int ident_ok(const char *s)
{
    if (!*s)
        return 0;
    for (; *s; s++)
        if (!isalnum((unsigned char)*s) && *s != '_')
            return 0;
    return 1;
}

/* the distinct words of one column, each looked up in the column's items */
static int check_column(sqlite3 *db, const char *path, const char *tbl, const char *col, const item_set *set, pqdb_error *err)
{
    sqlite3_stmt *words;
    char sql[300];
    int wrc, status = S_OK;
    snprintf(sql, sizeof sql, "SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL", col, tbl, col);
    if (sqlite3_prepare_v2(db, sql, -1, &words, NULL) != SQLITE_OK)
        return fail(err, S_NOT_A_STORE, "%s: word_check names %s.%s, which is no column of the store", path, tbl, col);
    while ((wrc = sqlite3_step(words)) == SQLITE_ROW) {
        const char *w = (const char *)sqlite3_column_text(words, 0);
        if (!in_items(set, w, NULL) && !adapter_code_ok(set, w)) {
            status = fail(err, S_WORD_UNKNOWN, "%s: %s.%s holds the word %s, which none of its items in the "
                          "installed domains holds", path, tbl, col, w);
            break;
        }
    }
    if (status == S_OK && wrc != SQLITE_DONE)
        status = fail_sql(err, db, path, "cannot read the words");
    sqlite3_finalize(words);
    return status;
}

static int check_words(sqlite3 *db, const char *path, const domains *ds, pqdb_error *err)
{
    sqlite3_stmt *wc;
    int rc = sqlite3_prepare_v2(db, "SELECT tbl, col, domain, item FROM word_check ORDER BY tbl, col, domain, item", -1, &wc, NULL);
    int pending = 0, status = S_OK;
    char tbl[64] = "", col[64] = "";
    item_set set;
    if (rc != SQLITE_OK)
        return fail_sql(err, db, path, "cannot read word_check");
    set.n = 0;
    for (;;) {
        const char *t = NULL, *c = NULL;
        rc = sqlite3_step(wc);
        if (rc == SQLITE_ROW) {
            t = (const char *)sqlite3_column_text(wc, 0);
            c = (const char *)sqlite3_column_text(wc, 1);
        } else if (rc != SQLITE_DONE) {
            status = fail_sql(err, db, path, "cannot read word_check");
            break;
        }
        if (pending && (rc == SQLITE_DONE || strcmp(t, tbl) != 0 || strcmp(c, col) != 0)) {
            status = check_column(db, path, tbl, col, &set, err);
            if (status != S_OK)
                break;
            set.n = 0;
            pending = 0;
        }
        if (rc == SQLITE_DONE)
            break;
        if (!ident_ok(t) || !ident_ok(c) || strlen(t) >= 64 || strlen(c) >= 64) {
            status = fail(err, S_NOT_A_STORE, "%s: word_check names a table or column that is no identifier", path);
            break;
        }
        {
            omx_domain *d = domain_named(ds, (const char *)sqlite3_column_text(wc, 2));
            if (!d) {
                status = fail(err, S_NOT_A_STORE, "%s: word_check names the domain %s, which store_domain does not list",
                              path, sqlite3_column_text(wc, 2));
                break;
            }
            if (set.n >= MAX_ITEMS) {
                status = fail(err, S_NOT_A_STORE, "%s: %s.%s has too many items", path, t, c);
                break;
            }
            snprintf(tbl, sizeof tbl, "%s", t);
            snprintf(col, sizeof col, "%s", c);
            set.it[set.n].d = d;
            snprintf(set.it[set.n].item, sizeof set.it[set.n].item, "%s", sqlite3_column_text(wc, 3));
            set.n++;
            pending = 1;
        }
    }
    sqlite3_finalize(wc);
    return status;
}

/* ---- the migration of a user layer (spec section 3.6) ---- */
#define MAX_TABLES 64

static int exec_sql(sqlite3 *db, const char *sql, const char *path, const char *what, pqdb_error *err)
{
    char *msg = NULL;
    if (sqlite3_exec(db, sql, NULL, NULL, &msg) == SQLITE_OK)
        return S_OK;
    int st = fail(err, S_SCHEMA_OTHER, "%s: %s: %s", path, what, msg ? msg : sqlite3_errmsg(db));
    sqlite3_free(msg);
    return st;
}
/* an exec of sqlite3_mprintf's string, freed */
static int exec_fmt(sqlite3 *db, const char *path, pqdb_error *err, const char *fmt, ...)
{
    va_list ap;
    char *sql;
    int st;
    va_start(ap, fmt);
    sql = sqlite3_vmprintf(fmt, ap);
    va_end(ap);
    if (!sql)
        return fail(err, S_UNREADABLE, "out of memory");
    st = exec_sql(db, sql, path, "the migration", err);
    sqlite3_free(sql);
    return st;
}

typedef struct { char name[MAX_TABLES][64]; int n; } names;
/* the first column of every row of a query, up to MAX_TABLES */
static int names_of(sqlite3 *db, const char *sql, names *out)
{
    sqlite3_stmt *st;
    int rc;
    out->n = 0;
    if (sqlite3_prepare_v2(db, sql, -1, &st, NULL) != SQLITE_OK)
        return -1;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW && out->n < MAX_TABLES)
        snprintf(out->name[out->n++], 64, "%s", (const char *)sqlite3_column_text(st, 0));
    sqlite3_finalize(st);
    return rc == SQLITE_DONE || rc == SQLITE_ROW ? 0 : -1;
}
static int in_names(const names *n, const char *s)
{
    for (int i = 0; i < n->n; i++)
        if (strcmp(n->name[i], s) == 0)
            return 1;
    return 0;
}

/* ---- 3 to 4: the rehash of a record whose files are installed (spec section 3.8) ---- */

/* a pin's name of a file (percent-encoded where the name needs it, section 3.7) decoded into `out`; -1 when it does not fit
 * or holds a bad escape */
static int decode_name(const char *in, char *out, size_t size)
{
    size_t n = 0;
    for (; *in; in++) {
        int c = (unsigned char)*in;
        if (c == '%') {
            if (!isxdigit((unsigned char)in[1]) || !isxdigit((unsigned char)in[2]))
                return -1;
            c = (int)strtol((char[]){ in[1], in[2], 0 }, NULL, 16);
            in += 2;
        }
        if (n + 1 >= size)
            return -1;
        out[n++] = (char)c;
    }
    out[n] = '\0';
    return 0;
}

/* the digests one rehash has taken, by full path and scheme: an LV2 record's files are looked for in every bundle of the
 * search path, so one manifest.ttl would be hashed once per record of the layer (a base of 5,328 records took 9 s on a
 * desk); within one migration a file is taken as it was the first time it was read (#122) */
typedef struct { char *full; int whole, rc, elf; char hex[PHD_SHA256_HEX_LEN + 1]; } digest_seen;
typedef struct { digest_seen *slot; size_t cap, n; } digest_cache;

static uint64_t fnv(const char *s, int whole)
{
    uint64_t h = 1469598103934665603ULL ^ (uint64_t)whole;
    for (; *s; s++)
        h = (h ^ (unsigned char)*s) * 1099511628211ULL;
    return h;
}

/* the slot of `full` in `scheme`, an empty one where it would go; NULL when the table cannot grow */
static digest_seen *cache_slot(digest_cache *c, const char *full, int whole)
{
    if (c->n * 2 >= c->cap) {
        size_t cap = c->cap ? c->cap * 2 : 1024;
        digest_seen *slot = calloc(cap, sizeof *slot);
        if (!slot)
            return NULL;
        for (size_t i = 0; i < c->cap; i++)
            if (c->slot[i].full) {
                size_t k = fnv(c->slot[i].full, c->slot[i].whole) & (cap - 1);
                while (slot[k].full)
                    k = (k + 1) & (cap - 1);
                slot[k] = c->slot[i];
            }
        free(c->slot);
        c->slot = slot;
        c->cap = cap;
    }
    for (size_t k = fnv(full, whole) & (c->cap - 1);; k = (k + 1) & (c->cap - 1))
        if (!c->slot[k].full || (c->slot[k].whole == whole && !strcmp(c->slot[k].full, full)))
            return &c->slot[k];
}

static void cache_free(digest_cache *c)
{
    for (size_t i = 0; i < c->cap; i++)
        free(c->slot[i].full);
    free(c->slot);
    memset(c, 0, sizeof *c);
}

/* the digest of `root`/`name` in `scheme` (PHD_PIN_FILE_SCHEME_ELF_LOAD: the file's own, phd_pin_fd_digest; FILE: all its
 * bytes), and whether it is an ELF file; -1 when it is no regular file or cannot be read. Each file once per `cache` */
static int digest_at(digest_cache *cache, const char *root, const char *name, int whole, char hex[PHD_SHA256_HEX_LEN + 1],
                     int *elf)
{
    char rel[4096], full[8400];
    struct stat st;
    digest_seen *seen;
    int fd, rc = -1;
    if (decode_name(name, rel, sizeof rel) != 0 || snprintf(full, sizeof full, "%s/%s", root, rel) >= (int)sizeof full)
        return -1;
    seen = cache ? cache_slot(cache, full, whole) : NULL;
    if (seen && seen->full) {
        memcpy(hex, seen->hex, PHD_SHA256_HEX_LEN + 1);
        *elf = seen->elf;
        return seen->rc;
    }
    hex[0] = '\0';
    *elf = 0;
    if ((fd = open(full, O_RDONLY | O_CLOEXEC)) >= 0) {
        if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode)) {
            *elf = phd_pin_fd_is_elf(fd) == 1;
            rc = whole ? phd_pin_fd_digest_file(fd, hex) : phd_pin_fd_digest(fd, hex);
        }
        close(fd);
    }
    if (seen && (seen->full = strdup(full))) {
        seen->whole = whole;
        seen->rc = rc;
        seen->elf = *elf;
        memcpy(seen->hex, hex, PHD_SHA256_HEX_LEN + 1);
        cache->n++;
    }
    return rc;
}

/* the search path of a format, as plugin-qualify-sync searches it (section 3.8): the caller's CLAP or LV2 path
 * (pqdb_open_at_search), else the defaults, a leading ~ the caller's home, else getpwuid(geteuid())'s; into `dirs`,
 * ':'-separated. No environment: the command reads it and passes it */
static void search_path(const pqdb_search *search, const char *format, char *dirs, size_t size)
{
    const char *home = search ? search->home : NULL;
    const char *env = search ? (strcmp(format, "clap") ? search->lv2_path : search->clap_path) : NULL;
    const char *def = strcmp(format, "clap") ? "~/.lv2:/usr/local/lib/lv2:/usr/lib/lv2:/usr/lib64/lv2"
                                             : "~/.clap:/usr/lib/clap:/usr/lib64/clap:/usr/local/lib/clap";
    if (!home || !*home) {
        struct passwd *pw = getpwuid(geteuid());
        home = pw && pw->pw_dir && *pw->pw_dir ? pw->pw_dir : NULL;
    }
    const char *p = env && *env ? env : def;
    size_t n = 0;
    for (; *p && n + 1 < size; p++) {
        if (*p == '~' && (p == (env && *env ? env : def) || p[-1] == ':') && home) {
            n += (size_t)snprintf(dirs + n, size - n, "%s", home);
            if (n >= size) n = size - 1;
            continue;
        }
        dirs[n++] = *p;
    }
    dirs[n] = '\0';
}

typedef struct { int n; char path[64][1024]; char sha[64][PHD_SHA256_HEX_LEN + 1]; } file_list;

/* whether every file of `fl` is under `root` and its whole digest is the stored one */
static int holds_all(digest_cache *cache, const char *root, const file_list *fl)
{
    for (int i = 0; i < fl->n; i++) {
        char hex[PHD_SHA256_HEX_LEN + 1];
        int elf = 0;
        if (digest_at(cache, root, fl->path[i], 1, hex, &elf) != 0 || strcmp(hex, fl->sha[i]))
            return 0;
    }
    return 1;
}

static int by_name(const void *a, const void *b)
{
    return strcmp(*(char *const *)a, *(char *const *)b);
}

/* the installed root of a record's files: for a .clap the first directory of the search path holding `binary`, for an
 * LV2 plugin the first bundle of it (its bundles in byte order of their names) holding every file of `fl`; and those
 * files the very ones (every whole digest the stored one). 1 with the root in `out`, 0 when none */
static int installed_root(digest_cache *cache, const pqdb_search *search, const char *format, const char *binary, const file_list *fl, char *out, size_t size)
{
    char dirs[8192], *save = NULL, *dir;
    search_path(search, format, dirs, sizeof dirs);
    for (dir = strtok_r(dirs, ":", &save); dir; dir = strtok_r(NULL, ":", &save)) {
        if (!strcmp(format, "clap")) {
            char hex[PHD_SHA256_HEX_LEN + 1];
            int elf = 0;
            if (digest_at(cache, dir, binary, 1, hex, &elf) == 0 && holds_all(cache, dir, fl))
                return snprintf(out, size, "%s", dir) < (int)size;
            continue;
        }
        DIR *d = opendir(dir);
        struct dirent *e;
        char **names = NULL;
        int n = 0, found = 0;
        if (!d)
            continue;
        while ((e = readdir(d))) {
            char **more;
            if (e->d_name[0] == '.' || !(more = realloc(names, (size_t)(n + 1) * sizeof *names)))
                continue;
            names = more;
            if ((names[n] = strdup(e->d_name)))
                n++;
        }
        closedir(d);
        qsort(names, (size_t)n, sizeof *names, by_name);
        for (int i = 0; i < n && !found; i++) {
            char bundle[8400];
            if (snprintf(bundle, sizeof bundle, "%s/%s", dir, names[i]) < (int)sizeof bundle && holds_all(cache, bundle, fl))
                found = snprintf(out, size, "%s", bundle) < (int)size;
        }
        for (int i = 0; i < n; i++)
            free(names[i]);
        free(names);
        if (found)
            return 1;
    }
    return 0;
}

/* every record of the v1_ tables whose files are installed and are the ones it was measured on: each ELF entry's
 * sha256 its elf-load/1 digest and its scheme elf-load/1, the key the binary entry's new digest; every other record kept
 * file/1, as the step left it. The counts on stderr. Runs inside the migration's transaction */
static int rehash(sqlite3 *db, const char *path, const pqdb_search *search, pqdb_error *err)
{
    sqlite3_stmt *rs = NULL, *fs = NULL;
    int st = S_OK, rehashed = 0, kept = 0;
    digest_cache cache = { NULL, 0, 0 };
    if (sqlite3_prepare_v2(db, "SELECT r.record_id, r.plugin_id, r.binary_path, p.format, p.uri FROM v1_record r "
                               "JOIN v1_plugin p ON p.plugin_id = r.plugin_id ORDER BY r.record_id", -1, &rs, NULL) != SQLITE_OK ||
        sqlite3_prepare_v2(db, "SELECT path, sha256 FROM v1_record_file WHERE record_id = ?1 AND scheme = 'file/1' ORDER BY ord",
                           -1, &fs, NULL) != SQLITE_OK) {
        st = fail_sql(err, db, path, "cannot read its records to rehash them");
        goto out;
    }
    while (st == S_OK && sqlite3_step(rs) == SQLITE_ROW) {
        sqlite3_int64 rid = sqlite3_column_int64(rs, 0), pid = sqlite3_column_int64(rs, 1);
        const char *binary = (const char *)sqlite3_column_text(rs, 2), *format = (const char *)sqlite3_column_text(rs, 3);
        char uri[2048], root[8400], key[PHD_SHA256_HEX_LEN + 1] = "";
        file_list *fl = calloc(1, sizeof *fl);   /* 70 KB: never on the stack of a caller's thread */
        if (!fl) {
            st = fail(err, S_UNREADABLE, "%s: out of memory", path);
            break;
        }
        snprintf(uri, sizeof uri, "%s", (const char *)sqlite3_column_text(rs, 4));
        sqlite3_reset(fs);
        sqlite3_bind_int64(fs, 1, rid);
        while (sqlite3_step(fs) == SQLITE_ROW && fl->n < 64) {
            snprintf(fl->path[fl->n], sizeof fl->path[0], "%s", (const char *)sqlite3_column_text(fs, 0));
            snprintf(fl->sha[fl->n], sizeof fl->sha[0], "%s", (const char *)sqlite3_column_text(fs, 1));
            fl->n++;
        }
        if (!fl->n || !binary || !format || !installed_root(&cache, search, format, binary, fl, root, sizeof root)) {
            free(fl);
            kept++;
            continue;
        }
        for (int i = 0; i < fl->n && st == S_OK; i++) {
            char hex[PHD_SHA256_HEX_LEN + 1];
            int elf = 0;
            if (digest_at(&cache, root, fl->path[i], 0, hex, &elf) != 0) {
                st = fail(err, S_UNREADABLE, "%s: the rehash cannot read %s/%s", path, root, fl->path[i]);
                break;
            }
            if (!elf)
                continue;
            st = exec_fmt(db, path, err, "UPDATE v1_record_file SET sha256 = %Q, scheme = 'elf-load/1' "
                                         "WHERE record_id = %lld AND path = %Q", hex, (long long)rid, fl->path[i]);
            if (!strcmp(fl->path[i], binary))
                memcpy(key, hex, sizeof key);
        }
        free(fl);
        if (st == S_OK && key[0]) {
            /* the key follows the binary entry: the plugin row of these files, or the row of that key the other records of
             * the same files already moved to */
            sqlite3_stmt *k;
            sqlite3_int64 other = 0;
            if (sqlite3_prepare_v2(db, "SELECT plugin_id FROM v1_plugin WHERE sha256 = ?1 AND format = ?2 AND uri = ?3", -1, &k,
                                   NULL) == SQLITE_OK) {
                sqlite3_bind_text(k, 1, key, -1, SQLITE_STATIC);
                sqlite3_bind_text(k, 2, format, -1, SQLITE_TRANSIENT);
                sqlite3_bind_text(k, 3, uri, -1, SQLITE_STATIC);
                if (sqlite3_step(k) == SQLITE_ROW)
                    other = sqlite3_column_int64(k, 0);
                sqlite3_finalize(k);
            }
            if (other && other != pid)
                st = exec_fmt(db, path, err, "UPDATE v1_record SET plugin_id = %lld WHERE record_id = %lld", (long long)other,
                              (long long)rid);
            else if (!other)
                st = exec_fmt(db, path, err, "UPDATE v1_plugin SET sha256 = %Q WHERE plugin_id = %lld", key, (long long)pid);
        }
        if (st == S_OK)
            rehashed++;
    }
    if (st == S_OK)
        fprintf(stderr, "plugin-qualification-db: %s: 3 to 4: %d records rehashed from their installed files (elf-load/1), "
                        "%d kept file/1 (their files absent or other)\n", path, rehashed, kept);
out:
    sqlite3_finalize(rs);
    sqlite3_finalize(fs);
    cache_free(&cache);
    return st;
}

/* the steps the store has, schema/migrations/<from>-to-<to>.sql, one from each version: a layer reaches
 * PQDB_SCHEMA_VERSION by them in order (1, 2, 3 and 4 through 5, then 5 to 6, then 6 to 7; spec
 * section 3.6) */
static const struct { int from, to; const char *sql; } STEPS[] = {
    { 1, 5, PQDB_MIGRATION_1_TO_5 }, { 2, 5, PQDB_MIGRATION_2_TO_5 }, { 3, 5, PQDB_MIGRATION_3_TO_5 },
    { 4, 5, PQDB_MIGRATION_4_TO_5 }, { 5, 6, PQDB_MIGRATION_5_TO_6 }, { 6, 7, PQDB_MIGRATION_6_TO_7 },
};
#define MAX_STEPS 4

/** The steps of a layer at `from`, in the order they run, into step[].
 * PRE: step is given (checked).
 * POST: n >= 1 and step[0..n-1] the steps from `from` whose last ends at PQDB_SCHEMA_VERSION, each starting where the one
 *       before ended (checked as it is built); or 0 when no chain of steps takes `from` there (the layer is refused);
 *       never more than MAX_STEPS (checked). */
static int steps_of(int from, const char *step[MAX_STEPS])
{
    int n = 0, at = from, ok = 1;
    OMXC_PRE(step != NULL);
    while (ok && at < PQDB_SCHEMA_VERSION) {
        int next = -1;
        for (size_t i = 0; i < sizeof STEPS / sizeof *STEPS; i++)
            if (STEPS[i].from == at) {
                if (n == MAX_STEPS || STEPS[i].to <= at) {
                    ok = 0;
                    break;
                }
                step[n++] = STEPS[i].sql;
                next = STEPS[i].to;
                break;
            }
        if (next < 0)
            ok = 0;
        else
            at = next;
    }
    n = ok && at == PQDB_SCHEMA_VERSION ? n : 0;
    OMXC_POST(n >= 0 && n <= MAX_STEPS);
    return n;
}

/** A layer at `from` taken to PQDB_SCHEMA_VERSION over the open handle `db`, as tools/qualification_db.py migrate does
 * it: in one transaction every table T moved aside to v1_T and given the columns of the new T it lacks, the steps of
 * steps_of run over the v1_ tables in order (the rehash of 3 to 4 after the first, for a layer below 4), the DDL run,
 * every row copied column by column, the v1_ tables dropped, and the foreign keys, the store (a `user` layer's or the
 * base's) and every word checked against the installed domains before COMMIT. `path` names the layer in what is said.
 * PRE: db and path are given (checked); `from` is the layer's user_version as read.
 * POST: S_OK and the layer at PQDB_SCHEMA_VERSION (or left to the process that migrated it meanwhile); or a refusal with
 *       err filled and the layer as it was (any failure rolls back); never a positive status (checked). */
static int migrate_db(sqlite3 *db, const char *path, int from, int user, const char *cdir, const pqdb_search *search,
                      pqdb_error *err)
{
    const char *step[MAX_STEPS];
    int nsteps = steps_of(from, step);
    sqlite3 *mem = NULL;
    domains ds;
    names old, tables, drop;
    int st, v = 0, got = 0, rc;
    OMXC_PRE(db != NULL && path != NULL);
    if (nsteps == 0)
        RET_POST_STATUS(fail(err, S_SCHEMA_OTHER, "%s: user_version %d, this reader reads %d and has no migration from %d",
                             path, from, PQDB_SCHEMA_VERSION, from));
    if (sqlite3_open_v2(":memory:", &mem, SQLITE_OPEN_READWRITE, NULL) != SQLITE_OK ||
        sqlite3_exec(mem, PQDB_DDL, NULL, NULL, NULL) != SQLITE_OK ||
        names_of(mem, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY rowid", &tables)) {
        sqlite3_close(mem);
        RET_POST_STATUS(fail(err, S_UNREADABLE, "%s: the reader's DDL does not build", path));
    }
    if ((st = exec_sql(db, "PRAGMA foreign_keys = OFF; PRAGMA legacy_alter_table = ON; BEGIN EXCLUSIVE", path,
                       "cannot begin the migration", err)) != S_OK)
        goto out;
    if (one_int(db, "PRAGMA user_version", &v, &got) != SQLITE_OK || !got) {
        st = fail_sql(err, db, path, "cannot read it");
        goto rollback;
    }
    if (v != from) {   /* another process migrated it meanwhile */
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        st = S_OK;
        goto out;
    }
    if (names_of(db, "SELECT type || ' \"' || replace(name, '\"', '\"\"') || '\"' FROM sqlite_master "
                     "WHERE type IN ('index', 'trigger') AND sql IS NOT NULL", &drop) ||
        names_of(db, "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'", &old)) {
        st = fail_sql(err, db, path, "cannot read its schema");
        goto rollback;
    }
    for (int i = 0; i < drop.n; i++)
        if ((st = exec_fmt(db, path, err, "DROP %s", drop.name[i])) != S_OK)
            goto rollback;
    for (int i = 0; i < old.n; i++)
        if ((st = exec_fmt(db, path, err, "ALTER TABLE \"%w\" RENAME TO \"v1_%w\"", old.name[i], old.name[i])) != S_OK)
            goto rollback;
    for (int i = 0; i < tables.n; i++) {
        sqlite3_stmt *c;
        if (!in_names(&old, tables.name[i]))
            continue;
        if (sqlite3_prepare_v2(mem, "SELECT name, type FROM pragma_table_info(?)", -1, &c, NULL) != SQLITE_OK) {
            st = fail(err, S_UNREADABLE, "%s: cannot read the reader's DDL", path);
            goto rollback;
        }
        sqlite3_bind_text(c, 1, tables.name[i], -1, SQLITE_STATIC);
        while (sqlite3_step(c) == SQLITE_ROW) {
            const char *col = (const char *)sqlite3_column_text(c, 0), *ty = (const char *)sqlite3_column_text(c, 1);
            char *q = sqlite3_mprintf("SELECT count(*) FROM pragma_table_info('v1_%q') WHERE name = %Q", tables.name[i], col);
            int have = 0, g = 0;
            if (!q || one_int(db, q, &have, &g) != SQLITE_OK) {
                sqlite3_free(q);
                sqlite3_finalize(c);
                st = fail_sql(err, db, path, "cannot read its columns");
                goto rollback;
            }
            sqlite3_free(q);
            if (!have && (st = exec_fmt(db, path, err, "ALTER TABLE \"v1_%w\" ADD COLUMN \"%w\" %s", tables.name[i], col, ty)) != S_OK) {
                sqlite3_finalize(c);
                goto rollback;
            }
        }
        sqlite3_finalize(c);
    }
    for (int i = 0; i < nsteps; i++) {   /* the steps in order; the rehash belongs to the step of 3 to 4, inside the first */
        if ((st = exec_sql(db, step[i], path, "the migration's step", err)) != S_OK)
            goto rollback;
        if (i == 0 && from < 4 && (st = rehash(db, path, search, err)) != S_OK)
            goto rollback;
    }
    for (int i = 0; i < old.n; i++) {
        char *q;
        int left = 0, g = 0;
        if (in_names(&tables, old.name[i]))
            continue;
        q = sqlite3_mprintf("SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'v1_%q'", old.name[i]);
        if (!q || one_int(db, q, &left, &g) != SQLITE_OK) left = 1;
        sqlite3_free(q);
        if (left) {
            st = fail(err, S_NOT_A_STORE, "%s: the migration from %d has no place for the table %s", path, from, old.name[i]);
            goto rollback;
        }
    }
    if ((st = exec_sql(db, PQDB_DDL, path, "the DDL", err)) != S_OK)
        goto rollback;
    for (int i = 0; i < tables.n; i++) {
        char *q, *list;
        sqlite3_stmt *l;
        if (!in_names(&old, tables.name[i]))
            continue;
        q = sqlite3_mprintf("SELECT group_concat('\"' || replace(name, '\"', '\"\"') || '\"', ', ') FROM pragma_table_info(%Q)",
                            tables.name[i]);
        if (!q || sqlite3_prepare_v2(mem, q, -1, &l, NULL) != SQLITE_OK || sqlite3_step(l) != SQLITE_ROW) {
            sqlite3_free(q);
            st = fail(err, S_UNREADABLE, "%s: cannot read the reader's DDL", path);
            goto rollback;
        }
        sqlite3_free(q);
        list = sqlite3_mprintf("%s", (const char *)sqlite3_column_text(l, 0));
        sqlite3_finalize(l);
        st = list ? exec_fmt(db, path, err, "INSERT INTO \"%w\" (%s) SELECT %s FROM \"v1_%w\"", tables.name[i], list, list,
                             tables.name[i]) : fail(err, S_UNREADABLE, "out of memory");
        sqlite3_free(list);
        if (st != S_OK)
            goto rollback;
    }
    for (int i = 0; i < old.n; i++)
        if ((st = exec_fmt(db, path, err, "DROP TABLE IF EXISTS \"v1_%w\"", old.name[i])) != S_OK)
            goto rollback;
    {
        sqlite3_stmt *fk;
        if (sqlite3_prepare_v2(db, "PRAGMA foreign_key_check", -1, &fk, NULL) != SQLITE_OK) {
            st = fail_sql(err, db, path, "cannot check the foreign keys");
            goto rollback;
        }
        rc = sqlite3_step(fk);
        sqlite3_finalize(fk);
        if (rc != SQLITE_DONE) {
            st = fail(err, S_NOT_A_STORE, "%s: the migration from %d leaves foreign keys unmet", path, from);
            goto rollback;
        }
    }
    if ((st = check_store(db, path, user, err)) != S_OK || (st = open_domains(db, path, cdir, &ds, err)) != S_OK)
        goto rollback;
    st = check_words(db, path, &ds, err);
    domains_close(&ds);
    if (st != S_OK)
        goto rollback;
    if ((st = exec_fmt(db, path, err, "PRAGMA user_version = %d; COMMIT", PQDB_SCHEMA_VERSION)) != S_OK)
        goto rollback;
    goto out;
rollback:
    sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
out:
    sqlite3_close(mem);
    RET_POST_STATUS(st);
}

/** The user layer at `from`, taken to PQDB_SCHEMA_VERSION in place: a backup copy beside it (<layer>.user_version-<from>),
 * then migrate_db over the file.
 * PRE: none: a NULL path is refused (unreadable), and a `from` no chain of steps takes to PQDB_SCHEMA_VERSION is refused
 *      (schema-other), both before anything is written.
 * POST: S_OK, the backup beside the layer and the layer at PQDB_SCHEMA_VERSION; or a refusal and the layer as it was;
 *       never a positive status (checked). */
static int migrate_user(const char *path, int from, const char *cdir, const pqdb_search *search, pqdb_error *err)
{
    char bak[4200];
    sqlite3 *db = NULL, *copy = NULL;
    sqlite3_backup *b;
    const char *step[MAX_STEPS];
    int st, rc;
    if (!path)
        RET_POST_STATUS(fail(err, S_UNREADABLE, "the migration was given no layer"));
    if (!steps_of(from, step))
        RET_POST_STATUS(fail(err, S_SCHEMA_OTHER, "%s: user_version %d, this reader reads %d and has no migration from %d",
                             path, from, PQDB_SCHEMA_VERSION, from));
    if (snprintf(bak, sizeof bak, "%s.user_version-%d", path, from) >= (int)sizeof bak)
        RET_POST_STATUS(fail(err, S_UNREADABLE, "%s: the path is too long", path));
    if (sqlite3_open_v2(path, &db, SQLITE_OPEN_READWRITE, NULL) != SQLITE_OK) {
        st = fail(err, S_SCHEMA_OTHER, "%s: user_version %d, and this reader cannot open it to migrate it to %d: %s "
                  "(its writer migrates it)", path, from, PQDB_SCHEMA_VERSION, db ? sqlite3_errmsg(db) : "out of memory");
        sqlite3_close(db);
        RET_POST_STATUS(st);
    }
    sqlite3_extended_result_codes(db, 1);
    sqlite3_busy_timeout(db, BUSY_MS);
    if (sqlite3_open_v2(bak, &copy, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE, NULL) != SQLITE_OK ||
        !(b = sqlite3_backup_init(copy, "main", db, "main"))) {
        st = fail(err, S_UNREADABLE, "%s: cannot write the backup %s: %s", path, bak, sqlite3_errmsg(copy));
        sqlite3_close(copy);
        sqlite3_close(db);
        RET_POST_STATUS(st);
    }
    rc = sqlite3_backup_step(b, -1);
    sqlite3_backup_finish(b);
    if (rc != SQLITE_DONE) {
        st = fail(err, S_UNREADABLE, "%s: cannot write the backup %s: %s", path, bak, sqlite3_errmsg(copy));
        sqlite3_close(copy);
        sqlite3_close(db);
        RET_POST_STATUS(st);
    }
    sqlite3_close(copy);
    st = migrate_db(db, path, from, 1, cdir, search, err);
    sqlite3_close(db);
    RET_POST_STATUS(st);
}

const char *pqdbi_ddl(void)
{
    return PQDB_DDL;
}

int pqdbi_migrate_user(const char *path, int from, const char *contract_dir, pqdb_error *err)
{
    return migrate_user(path, from, contract_dir, NULL, err);
}

int pqdbi_scope_layer(pqdb_scope scope, char *out, size_t n)
{
    struct passwd *pw;
    if (scope == PQDB_SCOPE_SYSTEM)
        return snprintf(out, n, "%s", SYSTEM_PATH) < (int)n ? 0 : -1;
    pw = getpwuid(geteuid());
    if (scope != PQDB_SCOPE_USER || !pw || !pw->pw_dir || strlen(pw->pw_dir) + sizeof USER_SUFFIX > n)
        return -1;
    snprintf(out, n, "%s" USER_SUFFIX, pw->pw_dir);
    return 0;
}

/* a base at `from`, older than the reader (spec section 3.6, #122): its open handle `file` copied into an in-memory
 * database and migrated there, never on disk (the base is read-only, the records package's); *out the copy at
 * PQDB_SCHEMA_VERSION, which the open reads as the base */
static int migrate_base(sqlite3 *file, const char *path, int from, const char *cdir, const pqdb_search *search,
                        sqlite3 **out, pqdb_error *err)
{
    sqlite3 *mem = NULL;
    sqlite3_backup *b;
    int st, rc;
    *out = NULL;
    if (sqlite3_open_v2(":memory:", &mem, SQLITE_OPEN_READWRITE, NULL) != SQLITE_OK ||
        !(b = sqlite3_backup_init(mem, "main", file, "main"))) {
        st = fail(err, S_UNREADABLE, "%s: cannot copy it to migrate it from %d to %d: %s", path, from, PQDB_SCHEMA_VERSION,
                  mem ? sqlite3_errmsg(mem) : "out of memory");
        sqlite3_close(mem);
        return st;
    }
    rc = sqlite3_backup_step(b, -1);
    sqlite3_backup_finish(b);
    if (rc != SQLITE_DONE) {
        st = fail(err, S_UNREADABLE, "%s: cannot copy it to migrate it from %d to %d: %s", path, from, PQDB_SCHEMA_VERSION,
                  sqlite3_errmsg(mem));
        sqlite3_close(mem);
        return st;
    }
    sqlite3_extended_result_codes(mem, 1);
    if ((st = migrate_db(mem, path, from, 0, cdir, search, err)) != S_OK) {
        sqlite3_close(mem);
        return st;
    }
    *out = mem;
    return S_OK;
}

/* ---- the files as opened (pqdb_changed) ---- */
static void stamp_of(const char *path, const char *suffix, stamp *out)
{
    char full[4096];
    struct stat st;
    memset(out, 0, sizeof *out);
    if (!path || snprintf(full, sizeof full, "%s%s", path, suffix) >= (int)sizeof full || stat(full, &st) != 0)
        return;
    out->present = 1;
    out->dev = st.st_dev;
    out->ino = st.st_ino;
    out->size = st.st_size;
    out->mtime = st.st_mtim;
}

static void stamps_of(const pqdb *db, stamp out[4])
{
    stamp_of(db->base_path, "", &out[0]);
    stamp_of(db->base_path, "-wal", &out[1]);
    stamp_of(db->user_path, "", &out[2]);
    stamp_of(db->user_path, "-wal", &out[3]);
}

static int stamp_same(const stamp *a, const stamp *b)
{
    return a->present == b->present && (!a->present || (a->dev == b->dev && a->ino == b->ino && a->size == b->size &&
           a->mtime.tv_sec == b->mtime.tv_sec && a->mtime.tv_nsec == b->mtime.tv_nsec));
}

int pqdb_changed(const pqdb *db)
{
    stamp now[4];
    if (!db)
        return 0;
    stamps_of(db, now);
    for (int i = 0; i < 4; i++)
        if (!stamp_same(&now[i], &db->seen[i]))
            return 1;
    return 0;
}

/* the groupable codes (section 6.0): the qualification domain declares them, once, and the reader reads them at open */
#define GROUPABLE_ITEM "QUALIFICATION_GROUPABLE_CONDITIONAL_CODES"
#define GROUPABLE_SINCE "0.1.2"
static int read_groupable(pqdb *db, const char *cdir, pqdb_error *err)
{
    omx_domain *d;
    omx_domain_error e;
    int lrc = cdir ? omx_domain_open_at(cdir, "qualification", GROUPABLE_SINCE, &d, &e)
                   : omx_domain_open("qualification", GROUPABLE_SINCE, &d, &e);
    int count;
    if (lrc != 0) {
        if (lrc == OMX_CONTRACT_CODE_PACKAGE_TOO_OLD)
            return fail(err, S_DOMAIN_TOO_OLD, "the qualification domain is older than %s, which declares " GROUPABLE_ITEM ": %s",
                        GROUPABLE_SINCE, e.message);
        if (err) {
            err->code = e.code;
            snprintf(err->message, sizeof err->message, "the qualification domain: %s", e.message);
        }
        return S_CONTRACT;
    }
    count = omx_domain_word_count(d, GROUPABLE_ITEM);
    if (count < 0 || count > (int)(sizeof db->groupable / sizeof db->groupable[0])) {
        omx_domain_close(d);
        return fail(err, S_DOMAIN_TOO_OLD, "the qualification domain holds no item " GROUPABLE_ITEM " the reader can hold");
    }
    for (int k = 0; k < count; k++) {
        omx_domain_word_info wi;
        if (omx_domain_word_at(d, GROUPABLE_ITEM, k, &wi) == 0)
            snprintf(db->groupable[db->ngroupable++], sizeof db->groupable[0], "%s", wi.word);
    }
    omx_domain_close(d);
    return S_OK;
}

/* ---- open ---- */
static int open_internal(const char *base, const char *user, const char *cdir, const pqdb_search *search, pqdb **out,
                         pqdb_error *err)
{
    pqdb *db;
    int vb = 0, vu = 0, st, e, have_base;
    domains ds;
    *out = NULL;
    /* only ENOENT is an absent base, an empty layer; any other reason the file cannot be reached (ENOTDIR, EACCES, ...)
     * leaves it refused by name below */
    have_base = exists(base, &e);
    if (!have_base && e != ENOENT)
        return fail(err, S_UNREADABLE, "%s: the base database cannot be read: %s", base, strerror(e));
    db = calloc(1, sizeof *db);
    if (!db)
        return fail(err, S_UNREADABLE, "out of memory");
    /* the files as they are before any is opened: a change from here on is a change pqdb_changed answers */
    db->base_path = strdup(base);
    db->user_path = user ? strdup(user) : NULL;
    if (!db->base_path || (user && !db->user_path)) {
        st = fail(err, S_UNREADABLE, "out of memory");
        goto bad;
    }
    stamps_of(db, db->seen);
    if (have_base && (st = open_layer(base, 0, &db->base, &vb, err)) != S_OK)
        goto bad;
    if (db->base && vb > 0 && vb < PQDB_SCHEMA_VERSION) {   /* an older base is migrated in memory, its file untouched */
        sqlite3 *mem;
        if ((st = migrate_base(db->base, base, vb, cdir, search, &mem, err)) != S_OK)
            goto bad;
        sqlite3_close(db->base);
        db->base = mem;
        vb = PQDB_SCHEMA_VERSION;
    }
    if (user) {
        if (exists(user, &e)) {
            if ((st = open_layer(user, 1, &db->user, &vu, err)) != S_OK)
                goto bad;
            if (vu > 0 && vu < PQDB_SCHEMA_VERSION) {   /* an older user layer is migrated, then opened again */
                sqlite3_close(db->user);
                db->user = NULL;
                if ((st = migrate_user(user, vu, cdir, search, err)) != S_OK ||
                    (st = open_layer(user, 1, &db->user, &vu, err)) != S_OK)
                    goto bad;
                stamps_of(db, db->seen);   /* the migration is this open's own write, not a change */
            }
        } else if (e != ENOENT && e != ENOTDIR) {
            st = fail(err, S_UNREADABLE, "%s: %s", user, strerror(e));
            goto bad;
        }
    }
    if (db->base && db->user && vb != vu) {
        st = fail(err, S_SCHEMA_MISMATCH, "the base %s is at user_version %d and the user layer %s at %d", base, vb, user, vu);
        goto bad;
    }
    for (int i = 0; i < 2; i++) {
        int v = i ? vu : vb;
        const char *p = i ? user : base;
        if (!(i ? db->user : db->base))
            continue;
        if (v == 0) { st = fail(err, S_NOT_A_STORE, "%s: user_version 0: not a qualification store", p); goto bad; }
        if (v != PQDB_SCHEMA_VERSION) {
            st = fail(err, S_SCHEMA_OTHER, "%s: user_version %d, this reader reads %d", p, v, PQDB_SCHEMA_VERSION);
            goto bad;
        }
        if ((st = check_store(i ? db->user : db->base, p, i, err)) != S_OK)
            goto bad;
    }
    for (int i = 0; i < 2; i++) {
        sqlite3 *h = i ? db->user : db->base;
        if (!h)
            continue;
        if ((st = open_domains(h, i ? user : base, cdir, &ds, err)) != S_OK)
            goto bad;
        st = check_words(h, i ? user : base, &ds, err);
        domains_close(&ds);
        if (st != S_OK)
            goto bad;
    }
    if ((st = read_groupable(db, cdir, err)) != S_OK)
        goto bad;
    *out = db;
    return S_OK;
bad:
    pqdb_close(db);
    return st;
}

int pqdb_open_at(const char *base, const char *user, const char *contract_dir, pqdb **out, pqdb_error *err)
{
    return open_internal(base, user, contract_dir, NULL, out, err);
}

int pqdb_open_at_search(const char *base, const char *user, const char *contract_dir, const pqdb_search *search,
                        pqdb **out, pqdb_error *err)
{
    return open_internal(base, user, contract_dir, search, out, err);
}

int pqdb_open(pqdb_scope scope, pqdb **out, pqdb_error *err)
{
    char path[4096];
    const char *user = SYSTEM_PATH;
    *out = NULL;
    if (scope == PQDB_SCOPE_USER) {
        struct passwd *pw = getpwuid(geteuid());
        if (!pw || !pw->pw_dir || strlen(pw->pw_dir) + sizeof USER_SUFFIX > sizeof path)
            return fail(err, S_UNREADABLE, "no home directory in the password database for the effective user");
        snprintf(path, sizeof path, "%s" USER_SUFFIX, pw->pw_dir);
        user = path;
    } else if (scope != PQDB_SCOPE_SYSTEM) {
        return fail(err, S_UNREADABLE, "unknown scope %d", (int)scope);
    }
    return open_internal(BASE_PATH, user, NULL, NULL, out, err);
}

int pqdb_base_absent(const pqdb *db)
{
    return db && !db->base;
}

void pqdb_close(pqdb *db)
{
    if (!db)
        return;
    sqlite3_close(db->base);
    sqlite3_close(db->user);
    free(db->base_path);
    free(db->user_path);
    free(db);
}

/* ---- results ---- */
/* A layer answers for a cell with the record that claims it (section 4): a cell of a record without the claim is no
   result. In the base, when a set of the reference tier and a set of another tier both hold a key at a cell, the
   reference tier's record holds the claim; the join below reads it through claim's primary key. */
static const char *const SELECT =
    "SELECT p.sha256, p.format, p.uri, r.offer, r.host_class, s.name, "
    "r.pkg_format, r.pkg_name, r.pkg_version, r.pkg_release, r.pkg_distro, r.pkg_arch, "
    "c.rate, c.quantum, c.outcome, c.cost_median, c.cost_percentile_p, c.cost_percentile_value, "
    "c.latency_measured_frames, c.latency_declared_frames, c.mem_first_instance_kb, c.mem_per_instance_kb, "
    "r.binary_path, r.layout_scheme, r.layout_sha256, r.tested_version, r.unpinnable, r.depth, r.under_load "
    "FROM cell c JOIN record r ON r.record_id = c.record_id JOIN plugin p ON p.plugin_id = r.plugin_id "
    "JOIN claim cl ON cl.plugin_id = r.plugin_id AND cl.offer = r.offer AND cl.host_class = r.host_class "
    "AND cl.rate = c.rate AND cl.quantum = c.quantum AND cl.record_id = r.record_id "
    "LEFT JOIN record_set s ON s.set_id = r.set_id "
    "WHERE (?1 IS NULL OR p.sha256 = ?1) AND (?2 IS NULL OR p.format = ?2) AND (?3 IS NULL OR p.uri = ?3) "
    "AND (?4 IS NULL OR r.offer = ?4) AND (?5 IS NULL OR r.host_class = ?5) AND (?6 < 0 OR c.rate = ?6) "
    "AND (?7 < 0 OR c.quantum = ?7) AND (?8 IS NULL OR r.pkg_format = ?8) AND (?9 IS NULL OR r.pkg_name = ?9) "
    "AND (?10 IS NULL OR r.pkg_version = ?10) AND (?11 IS NULL OR r.pkg_release = ?11) "
    "AND (?12 IS NULL OR r.pkg_distro = ?12) AND (?13 IS NULL OR r.pkg_arch = ?13) "
    "AND (?14 IS NULL OR r.binary_path = ?14) "
    "ORDER BY p.sha256, p.format, p.uri, r.offer, r.host_class, c.rate, c.quantum";

static const char *const SHADOWED =
    "SELECT 1 FROM record r JOIN plugin p ON p.plugin_id = r.plugin_id "
    "WHERE p.sha256 = ?1 AND p.format = ?2 AND p.uri = ?3 AND r.offer = ?4 AND r.host_class = ?5 LIMIT 1";

/** The results of one layer for a query, each(result, ctx) in key order, a result `shadow_db` holds the key of skipped.
 * PRE: none: an owner, h, layer, q or each that is NULL is refused (unreadable).
 * POST: 0 after every result, each one's fields the claimed cell's and its record's (the marks of section 3.11 among
 *       them); the first non-zero return of each; or a refusal status (owner->msg says a figure that is not finite);
 *       never below this reader's statuses (checked). */
static int walk_layer(pqdb *owner, sqlite3 *h, const char *layer, sqlite3 *shadow_db, const pqdb_query *q,
                      int (*each)(const pqdb_result *, void *), void *ctx)
{
    sqlite3_stmt *st, *sh = NULL;
    if (!owner || !h || !layer || !q || !each)
        RET_POST_WALK(S_UNREADABLE);
    const char *qs[11] = { q->sha256, q->format, q->uri, q->offer, q->host_class, NULL, NULL, q->pkg_format, q->pkg_name,
                           q->pkg_version, q->pkg_release };
    const char *qs2[2] = { q->pkg_distro, q->pkg_arch };
    int rc, ret = 0;
    if (sqlite3_prepare_v2(h, SELECT, -1, &st, NULL) != SQLITE_OK)
        RET_POST_WALK(status_of(h));
    if (shadow_db && sqlite3_prepare_v2(shadow_db, SHADOWED, -1, &sh, NULL) != SQLITE_OK) {
        ret = status_of(shadow_db);
        sqlite3_finalize(st);
        RET_POST_WALK(ret);
    }
    for (int i = 0; i < 11; i++)
        if (i != 5 && i != 6 && qs[i])
            sqlite3_bind_text(st, i + 1, qs[i], -1, SQLITE_STATIC);
    sqlite3_bind_int(st, 6, q->rate);
    sqlite3_bind_int(st, 7, q->quantum);
    for (int i = 0; i < 2; i++)
        if (qs2[i])
            sqlite3_bind_text(st, 12 + i, qs2[i], -1, SQLITE_STATIC);
    if (q->binary_path)
        sqlite3_bind_text(st, 14, q->binary_path, -1, SQLITE_STATIC);
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        pqdb_result r;
        const char *t[6];
        memset(&r, 0, sizeof r);
        for (int i = 0; i < 5; i++)
            t[i] = (const char *)sqlite3_column_text(st, i);
        if (sh) {
            int hit;
            sqlite3_reset(sh);
            for (int i = 0; i < 5; i++)
                sqlite3_bind_text(sh, i + 1, t[i], -1, SQLITE_STATIC);
            hit = sqlite3_step(sh);
            if (hit == SQLITE_ROW)
                continue;
            if (hit != SQLITE_DONE) { ret = status_of(shadow_db); break; }
        }
        r.layer = layer;
        r.sha256 = t[0]; r.format = t[1]; r.uri = t[2]; r.offer = t[3]; r.host_class = t[4];
        r.set = (const char *)sqlite3_column_text(st, 5);
        r.pkg_format = (const char *)sqlite3_column_text(st, 6); r.pkg_name = (const char *)sqlite3_column_text(st, 7);
        r.pkg_version = (const char *)sqlite3_column_text(st, 8); r.pkg_release = (const char *)sqlite3_column_text(st, 9);
        r.pkg_distro = (const char *)sqlite3_column_text(st, 10); r.pkg_arch = (const char *)sqlite3_column_text(st, 11);
        r.rate = sqlite3_column_int(st, 12);
        r.quantum = sqlite3_column_int(st, 13);
        r.outcome = (const char *)sqlite3_column_text(st, 14);
        if (sqlite3_column_type(st, 15) != SQLITE_NULL && sqlite3_column_type(st, 17) != SQLITE_NULL) {
            r.has_cost = 1;
            r.cost_median_ns = sqlite3_column_double(st, 15);
            r.cost_p = sqlite3_column_type(st, 16) == SQLITE_NULL ? 0 : sqlite3_column_int(st, 16);
            r.cost_p_ns = sqlite3_column_double(st, 17);
            if (!isfinite(r.cost_median_ns) || !isfinite(r.cost_p_ns)) {     /* JSON has no Infinity: refused by name */
                snprintf(owner->msg, sizeof owner->msg, "%s layer, %s %s (offer %s, class %s): the column %s holds a number that is not finite",
                         layer, r.format, r.uri, r.offer, r.host_class, isfinite(r.cost_median_ns) ? "cost_percentile_value" : "cost_median");
                ret = S_NOT_A_STORE;
                break;
            }
        }
        if (sqlite3_column_type(st, 18) != SQLITE_NULL || sqlite3_column_type(st, 19) != SQLITE_NULL) {
            r.has_latency = 1;
            r.latency_frames = (long)sqlite3_column_int64(st, sqlite3_column_type(st, 18) != SQLITE_NULL ? 18 : 19);
        }
        if (sqlite3_column_type(st, 20) != SQLITE_NULL && sqlite3_column_type(st, 21) != SQLITE_NULL) {
            r.has_memory = 1;
            r.mem_first_kb = (long)sqlite3_column_int64(st, 20);
            r.mem_per_instance_kb = (long)sqlite3_column_int64(st, 21);
        }
        r.binary_path = (const char *)sqlite3_column_text(st, 22);
        r.layout_scheme = (const char *)sqlite3_column_text(st, 23);
        r.layout_sha256 = (const char *)sqlite3_column_text(st, 24);
        r.tested_version = (const char *)sqlite3_column_text(st, 25);
        r.unpinnable = sqlite3_column_int(st, 26) == 1;
        r.depth = (const char *)sqlite3_column_text(st, 27);
        r.under_load = sqlite3_column_int(st, 28) == 1;
        if ((ret = each(&r, ctx)) != 0)
            break;
    }
    if (ret == 0 && rc != SQLITE_DONE && rc != SQLITE_ROW)
        ret = status_of(h);
    sqlite3_finalize(sh);
    sqlite3_finalize(st);
    RET_POST_WALK(ret);
}

/** Walk every result the query matches (pqdb.h).
 * PRE: db is an open handle, q a query and each a callback (checked: a NULL is the caller's fault, never a refusal).
 * POST: 0 when the walk ran to its end, S_LAYER for a layer name other than user or base, a refusal status, or the
 *       first non-zero return of each, which stopped the walk. Checked: a named layer walks that layer alone, no name
 *       walks both. */
int pqdb_each(const pqdb *db, const pqdb_query *q, int (*each)(const pqdb_result *, void *), void *ctx)
{
    int ret = 0, want_user = 1, want_base = 1;
    sqlite3 *shadow;
    OMXC_PRE(db && q && each);
    shadow = db->user;
    if (q->layer) {
        /* a named layer is that layer's records alone, none shadowed (section 8, change 3, case 19) */
        if (strcmp(q->layer, "user") == 0) want_base = 0;
        else if (strcmp(q->layer, "base") == 0) want_user = 0, shadow = NULL;
        else return S_LAYER;
    }
    OMXC_POST(want_user + want_base == (q->layer ? 1 : 2));
    if (want_user && db->user && (ret = walk_layer((pqdb *)db, db->user, "user", NULL, q, each, ctx)) != 0)
        return ret;
    return want_base && db->base ? walk_layer((pqdb *)db, db->base, "base", shadow, q, each, ctx) : 0;
}

/* the list of the record a result is a cell of: the record_file rows in ord order (section 3.7), with each entry's scheme
   (section 3.8); the caller of pqdb_files has no use for it */
typedef struct { int (*each)(const char *, const char *, void *); void *ctx; } files_plain;
static int files_plain_each(const char *path, const char *sha256, const char *scheme, void *ctx)
{
    const files_plain *p = ctx;
    (void)scheme;
    return p->each(path, sha256, p->ctx);
}

int pqdb_files_scheme(const pqdb *db, const pqdb_result *r, int (*each)(const char *path, const char *sha256, const char *scheme, void *), void *ctx)
{
    sqlite3 *h = strcmp(r->layer, "user") == 0 ? db->user : db->base;
    sqlite3_stmt *st;
    int rc, ret = 0;
    if (!h)
        return 0;
    if (sqlite3_prepare_v2(h, "SELECT f.path, f.sha256, f.scheme FROM record_file f "
                           "JOIN claim cl ON cl.record_id = f.record_id JOIN plugin p ON p.plugin_id = cl.plugin_id "
                           "WHERE p.sha256 = ?1 AND p.format = ?2 AND p.uri = ?3 AND cl.offer = ?4 AND cl.host_class = ?5 "
                           "AND cl.rate = ?6 AND cl.quantum = ?7 ORDER BY f.ord", -1, &st, NULL) != SQLITE_OK)
        return status_of(h);
    sqlite3_bind_text(st, 1, r->sha256, -1, SQLITE_STATIC); sqlite3_bind_text(st, 2, r->format, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 3, r->uri, -1, SQLITE_STATIC); sqlite3_bind_text(st, 4, r->offer, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 5, r->host_class, -1, SQLITE_STATIC); sqlite3_bind_int(st, 6, r->rate);
    sqlite3_bind_int(st, 7, r->quantum);
    while ((rc = sqlite3_step(st)) == SQLITE_ROW)
        if ((ret = each((const char *)sqlite3_column_text(st, 0), (const char *)sqlite3_column_text(st, 1),
                        (const char *)sqlite3_column_text(st, 2), ctx)) != 0)
            break;
    if (ret == 0 && rc != SQLITE_DONE && rc != SQLITE_ROW)
        ret = status_of(h);
    sqlite3_finalize(st);
    return ret;
}

int pqdb_files(const pqdb *db, const pqdb_result *r, int (*each)(const char *path, const char *sha256, void *), void *ctx)
{
    files_plain p = { each, ctx };
    return pqdb_files_scheme(db, r, files_plain_each, &p);
}

int pqdb_verdicts(const pqdb *db, const pqdb_result *r, int (*each)(const char *host, const pqdb_verdict *, void *), void *ctx)
{
    sqlite3 *h = strcmp(r->layer, "user") == 0 ? db->user : db->base;
    sqlite3_stmt *st;
    int rc, ret = 0;
    if (!h)
        return 0;
    if (sqlite3_prepare_v2(h, "SELECT v.host, v.rating, v.deciding, v.measured, v.qualified FROM verdict v "
                           "JOIN claim cl ON cl.record_id = v.record_id JOIN plugin p ON p.plugin_id = cl.plugin_id "
                           "WHERE p.sha256 = ?1 AND p.format = ?2 AND p.uri = ?3 AND cl.offer = ?4 AND cl.host_class = ?5 "
                           "AND cl.rate = ?6 AND cl.quantum = ?7 ORDER BY v.ord", -1, &st, NULL) != SQLITE_OK)
        return status_of(h);
    sqlite3_bind_text(st, 1, r->sha256, -1, SQLITE_STATIC); sqlite3_bind_text(st, 2, r->format, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 3, r->uri, -1, SQLITE_STATIC); sqlite3_bind_text(st, 4, r->offer, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 5, r->host_class, -1, SQLITE_STATIC); sqlite3_bind_int(st, 6, r->rate);
    sqlite3_bind_int(st, 7, r->quantum);
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        pqdb_verdict v;
        v.rating = (const char *)sqlite3_column_text(st, 1);
        v.deciding = (const char *)sqlite3_column_text(st, 2);
        v.measured = sqlite3_column_int(st, 3);
        v.qualified = sqlite3_column_int(st, 4);
        if ((ret = each((const char *)sqlite3_column_text(st, 0), &v, ctx)) != 0)
            break;
    }
    if (ret == 0 && rc != SQLITE_DONE && rc != SQLITE_ROW)
        ret = status_of(h);
    sqlite3_finalize(st);
    return ret;
}

int pqdb_verdict_of(const pqdb *db, const pqdb_result *r, const char *host, pqdb_verdict *out)
{
    pqdb *w = (pqdb *)db;     /* the two text buffers are the handle's, valid until the next call */
    sqlite3 *h = strcmp(r->layer, "user") == 0 ? db->user : db->base;
    sqlite3_stmt *st;
    int rc;
    if (!h)
        return 1;
    if (sqlite3_prepare_v2(h, "SELECT v.rating, v.deciding, v.measured, v.qualified FROM verdict v "
                           "JOIN claim cl ON cl.record_id = v.record_id JOIN plugin p ON p.plugin_id = cl.plugin_id "
                           "WHERE p.sha256 = ?1 AND p.format = ?2 AND p.uri = ?3 AND cl.offer = ?4 AND cl.host_class = ?5 "
                           "AND cl.rate = ?6 AND cl.quantum = ?7 AND v.host = ?8", -1, &st, NULL) != SQLITE_OK)
        return status_of(h);
    sqlite3_bind_text(st, 1, r->sha256, -1, SQLITE_STATIC); sqlite3_bind_text(st, 2, r->format, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 3, r->uri, -1, SQLITE_STATIC); sqlite3_bind_text(st, 4, r->offer, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 5, r->host_class, -1, SQLITE_STATIC); sqlite3_bind_int(st, 6, r->rate);
    sqlite3_bind_int(st, 7, r->quantum); sqlite3_bind_text(st, 8, host, -1, SQLITE_STATIC);
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) {
        snprintf(w->verdict_rating, sizeof w->verdict_rating, "%s", sqlite3_column_text(st, 0));
        out->rating = w->verdict_rating;
        if (sqlite3_column_type(st, 1) == SQLITE_NULL) {
            out->deciding = NULL;
        } else {
            snprintf(w->verdict_deciding, sizeof w->verdict_deciding, "%s", sqlite3_column_text(st, 1));
            out->deciding = w->verdict_deciding;
        }
        out->measured = sqlite3_column_int(st, 2);
        out->qualified = sqlite3_column_int(st, 3);
        rc = 0;
    } else {
        rc = rc == SQLITE_DONE ? 1 : status_of(h);
    }
    sqlite3_finalize(st);
    return rc;
}

/* ---- the pin (section 3.7) ---- */
/* the conditional reasons that leave a plugin groupable: the words of the domain's item, read at open */
static int groupable(const pqdb *db, const char *code)
{
    for (int i = 0; i < db->ngroupable; i++)
        if (strcmp(db->groupable[i], code) == 0)
            return 1;
    return 0;
}

/* the record a result is a cell of, by its claim; 0 for none */
static long long record_of(sqlite3 *h, const pqdb_result *r, int *status)
{
    sqlite3_stmt *st;
    long long rid = 0;
    int rc;
    *status = 0;
    if (sqlite3_prepare_v2(h, "SELECT cl.record_id FROM claim cl JOIN plugin p ON p.plugin_id = cl.plugin_id "
                           "WHERE p.sha256 = ?1 AND p.format = ?2 AND p.uri = ?3 AND cl.offer = ?4 AND cl.host_class = ?5 "
                           "AND cl.rate = ?6 AND cl.quantum = ?7", -1, &st, NULL) != SQLITE_OK) {
        *status = status_of(h);
        return 0;
    }
    sqlite3_bind_text(st, 1, r->sha256, -1, SQLITE_STATIC); sqlite3_bind_text(st, 2, r->format, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 3, r->uri, -1, SQLITE_STATIC); sqlite3_bind_text(st, 4, r->offer, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 5, r->host_class, -1, SQLITE_STATIC); sqlite3_bind_int(st, 6, r->rate);
    sqlite3_bind_int(st, 7, r->quantum);
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW)
        rid = sqlite3_column_int64(st, 0);
    else if (rc != SQLITE_DONE)
        *status = status_of(h);
    sqlite3_finalize(st);
    return rid;
}

/* the word the host's verdict gives, before the steps: NULL for none */
static const char *verdict_word(const pqdb *db, sqlite3 *h, long long rid, const char *host, int *status)
{
    sqlite3_stmt *st;
    const char *word = NULL;
    int rc, ord, measured, conditional = 0, all_groupable = 1;
    char rating[32];
    *status = 0;
    if (sqlite3_prepare_v2(h, "SELECT ord, measured, rating FROM verdict WHERE record_id = ?1 AND host = ?2", -1, &st, NULL)
        != SQLITE_OK) {
        *status = status_of(h);
        return NULL;
    }
    sqlite3_bind_int64(st, 1, rid);
    sqlite3_bind_text(st, 2, host, -1, SQLITE_STATIC);
    rc = sqlite3_step(st);
    if (rc != SQLITE_ROW) {
        if (rc != SQLITE_DONE)
            *status = status_of(h);
        sqlite3_finalize(st);
        return NULL;
    }
    ord = sqlite3_column_int(st, 0);
    measured = sqlite3_column_int(st, 1);
    snprintf(rating, sizeof rating, "%s", sqlite3_column_text(st, 2));
    sqlite3_finalize(st);
    if (!measured)
        return NULL;
    if (strcmp(rating, "suitable") == 0)
        return "in-process";
    if (strcmp(rating, "unsuitable") == 0)
        return "refused";
    if (strcmp(rating, "conditional") != 0)
        return NULL;                                   /* unknown: no opinion */
    if (sqlite3_prepare_v2(h, "SELECT code FROM reason WHERE record_id = ?1 AND verdict_ord = ?2 AND rating = 'conditional'",
                           -1, &st, NULL) != SQLITE_OK) {
        *status = status_of(h);
        return NULL;
    }
    sqlite3_bind_int64(st, 1, rid);
    sqlite3_bind_int(st, 2, ord);
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        conditional++;
        if (!groupable(db, (const char *)sqlite3_column_text(st, 0)))
            all_groupable = 0;
    }
    if (rc != SQLITE_DONE)
        *status = status_of(h);
    sqlite3_finalize(st);
    word = conditional > 0 && all_groupable ? "in-process" : "isolated";
    return *status ? NULL : word;
}

/* the verdict the history adjustment of the record gives the host (record_history, history_verdict): the latest block of
   the class (any class for NULL) that holds a verdict of the host. 1 and *word set (NULL for an adjusted null) when there
   is one, 0 when there is none, a refusal status otherwise */
static int adjusted_word(sqlite3 *h, long long rid, const char *host, const char *klass, const char **word)
{
    sqlite3_stmt *st;
    int rc, found = 0;
    static const char *const WORDS[] = { "in-process", "isolated", "refused" };
    *word = NULL;
    if (sqlite3_prepare_v2(h, "SELECT hv.adjusted FROM history_verdict hv JOIN record_history rh ON rh.record_id = hv.record_id "
                           "AND rh.ord = hv.history_ord WHERE hv.record_id = ?1 AND hv.host = ?2 AND (?3 IS NULL OR rh.host_class = ?3) "
                           "ORDER BY hv.history_ord DESC LIMIT 1", -1, &st, NULL) != SQLITE_OK)
        return status_of(h);
    sqlite3_bind_int64(st, 1, rid);
    sqlite3_bind_text(st, 2, host, -1, SQLITE_STATIC);
    if (klass)
        sqlite3_bind_text(st, 3, klass, -1, SQLITE_STATIC);
    else
        sqlite3_bind_null(st, 3);
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) {
        found = 1;
        if (sqlite3_column_type(st, 0) != SQLITE_NULL)
            for (int i = 0; i < 3; i++)
                if (strcmp((const char *)sqlite3_column_text(st, 0), WORDS[i]) == 0)
                    *word = WORDS[i];
    } else if (rc != SQLITE_DONE) {
        found = status_of(h);
    }
    sqlite3_finalize(st);
    return found;
}

int pqdb_pin_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class, pqdb_pin *out)
{
    sqlite3 *h = strcmp(r->layer, "user") == 0 ? db->user : db->base;
    sqlite3_stmt *st;
    long long rid;
    int status, rc, isolated_seen = 0, pool_seen = 0;
    const char *verdict, *pool = NULL;
    out->verdict = out->pool = NULL;
    if (!h)
        return 1;
    if (r->unpinnable || !r->layout_scheme || !r->layout_sha256)
        return 1;
    rid = record_of(h, r, &status);
    if (status)
        return status;
    if (!rid)
        return 1;
    verdict = verdict_word(db, h, rid, host, &status);
    if (status)
        return status;
    /* the steps, in the run's order; of a step named twice the first is the one plugin-qualify reads (steps.find) */
    if (sqlite3_prepare_v2(h, "SELECT step, result FROM run_step WHERE record_id = ?1 ORDER BY ord", -1, &st, NULL) != SQLITE_OK)
        return status_of(h);
    sqlite3_bind_int64(st, 1, rid);
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        const char *step = (const char *)sqlite3_column_text(st, 0), *result = (const char *)sqlite3_column_text(st, 1);
        if (strcmp(step, "isolated") == 0 && !isolated_seen) {
            isolated_seen = 1;
            /* refused stands whatever the verdict gave; isolated says the plugin ran alone, not that it must, so it
             * never stands over the verdict's in-process (spec section 3.7, #131) */
            if (strcmp(result, "refused") == 0)
                verdict = "refused";
            else if (strcmp(result, "isolated") == 0)
                verdict = verdict && strcmp(verdict, "in-process") == 0 ? verdict : "isolated";
            else
                verdict = NULL;
        } else if (strcmp(step, "pool") == 0 && !pool_seen) {
            pool_seen = 1;
            pool = strcmp(result, "cores") == 0 ? "cores" : strcmp(result, "off") == 0 ? "off" : NULL;
        }
    }
    if (rc != SQLITE_DONE) {
        sqlite3_finalize(st);
        return status_of(h);
    }
    sqlite3_finalize(st);
    /* the history adjustment, as the store records it, stands over the measured word */
    {
        const char *adjusted;
        int got = adjusted_word(h, rid, host, history_class, &adjusted);
        if (got < 0)
            return got;
        if (got == 1)
            verdict = adjusted;
    }
    out->verdict = verdict;
    out->pool = verdict && strcmp(verdict, "refused") == 0 ? NULL : pool;
    return 0;
}

/* ---- a quick check that ran with no figures (section 6.0) ---- */
static int no_figures_in(pqdb *db, sqlite3 *h, const char *format, const char *uri, const char *host, int n,
                         const char *const *path, const char *const *sha256)
{
    sqlite3_stmt *st, *fs;
    int rc, found = 0;
    if (!h)
        return 0;
    if (sqlite3_prepare_v2(h, "SELECT nf_id, reason FROM no_figures WHERE format = ?1 AND uri = ?2 AND host = ?3", -1, &st, NULL)
        != SQLITE_OK)
        return status_of(h);
    sqlite3_bind_text(st, 1, format, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 2, uri, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 3, host, -1, SQLITE_STATIC);
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) {
        long long nf = sqlite3_column_int64(st, 0);
        int k = 0, same = 1, frc;
        snprintf(db->no_figures_reason, sizeof db->no_figures_reason, "%s", sqlite3_column_text(st, 1));
        if (sqlite3_prepare_v2(h, "SELECT path, sha256 FROM no_figures_file WHERE nf_id = ?1 ORDER BY ord", -1, &fs, NULL) != SQLITE_OK) {
            sqlite3_finalize(st);
            return status_of(h);
        }
        sqlite3_bind_int64(fs, 1, nf);
        while ((frc = sqlite3_step(fs)) == SQLITE_ROW) {
            if (k >= n || strcmp((const char *)sqlite3_column_text(fs, 0), path[k]) ||
                strcmp((const char *)sqlite3_column_text(fs, 1), sha256[k]))
                same = 0;
            k++;
        }
        sqlite3_finalize(fs);
        if (frc != SQLITE_DONE) {
            sqlite3_finalize(st);
            return status_of(h);
        }
        found = same && k == n;
    } else if (rc != SQLITE_DONE) {
        found = status_of(h);
    }
    sqlite3_finalize(st);
    return found;
}

int pqdb_no_figures_of(const pqdb *db, const char *format, const char *uri, const char *host, int n,
                       const char *const *path, const char *const *sha256, const char **reason)
{
    pqdb *w = (pqdb *)db;
    int got;
    *reason = NULL;
    if (!db || !format || !uri || !host || n <= 0)
        return 0;
    /* the user layer first, then the base (section 4) */
    got = no_figures_in(w, db->user, format, uri, host, n, path, sha256);
    if (got == 0)
        got = no_figures_in(w, db->base, format, uri, host, n, path, sha256);
    if (got == 1)
        *reason = w->no_figures_reason;
    return got;
}

/* ---- whole records ---- */
int pqdb_record_json(const pqdb *db, const pqdb_result *r, char **json, pqdb_error *err)
{
    sqlite3 *h = strcmp(r->layer, "user") == 0 ? db->user : db->base;
    sqlite3_stmt *st;
    long long rid = 0;
    int rc, found = 0;
    char why[200];
    *json = NULL;
    if (!h)
        return fail(err, S_UNREADABLE, "the %s layer is not open: no record to read", r->layer);
    if (sqlite3_prepare_v2(h, "SELECT cl.record_id FROM claim cl JOIN plugin p ON p.plugin_id = cl.plugin_id "
                           "WHERE p.sha256 = ?1 AND p.format = ?2 AND p.uri = ?3 AND cl.offer = ?4 AND cl.host_class = ?5 "
                           "AND cl.rate = ?6 AND cl.quantum = ?7", -1, &st, NULL) != SQLITE_OK) {
        rc = status_of(h);
        return fail(err, rc, "cannot read the record of %s: %s", r->uri, sqlite3_errmsg(h));
    }
    sqlite3_bind_text(st, 1, r->sha256, -1, SQLITE_STATIC); sqlite3_bind_text(st, 2, r->format, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 3, r->uri, -1, SQLITE_STATIC); sqlite3_bind_text(st, 4, r->offer, -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 5, r->host_class, -1, SQLITE_STATIC); sqlite3_bind_int(st, 6, r->rate);
    sqlite3_bind_int(st, 7, r->quantum);
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) { found = 1; rid = sqlite3_column_int64(st, 0); }
    sqlite3_finalize(st);
    if (!found)
        return fail(err, S_UNREADABLE, "no record of %s %s (offer %s, class %s) at %d/%d in the %s layer", r->format, r->uri,
                    r->offer, r->host_class, r->rate, r->quantum, r->layer);
    rc = pqdb_record_document(h, rid, json, why, sizeof why);
    if (rc == -2)     /* a value no document can hold: the store is not what the writer writes */
        return fail(err, S_NOT_A_STORE, "%s layer: %s", r->layer, why);
    if (rc != 0)
        return fail(err, S_UNREADABLE, "%s", why);
    return S_OK;
}

/* ---- counts ---- */
typedef struct { char *format, *uri; int offered; } plug;
typedef struct { plug *p; size_t n, cap; } plugs;

static int plug_cmp(const void *a, const void *b)
{
    const plug *x = a, *y = b;
    int c = strcmp(x->format, y->format);
    return c ? c : strcmp(x->uri, y->uri);
}
static int collect_plugins(sqlite3 *h, sqlite3 *shadow_db, plugs *out)
{
    sqlite3_stmt *st, *sh = NULL;
    int rc, ret = S_OK;
    if (sqlite3_prepare_v2(h, "SELECT p.format, p.uri, r.offer, r.host_class, p.sha256, "
                           "EXISTS (SELECT 1 FROM tier_offered t WHERE t.record_id = r.record_id) "
                           "FROM record r JOIN plugin p ON p.plugin_id = r.plugin_id "
                           /* a record that claims no cell answers for nothing and is not counted (section 4) */
                           "WHERE EXISTS (SELECT 1 FROM claim cl WHERE cl.plugin_id = r.plugin_id AND cl.offer = r.offer "
                           "AND cl.host_class = r.host_class AND cl.record_id = r.record_id)", -1, &st, NULL) != SQLITE_OK)
        return status_of(h);
    if (shadow_db && sqlite3_prepare_v2(shadow_db, SHADOWED, -1, &sh, NULL) != SQLITE_OK) {
        ret = status_of(shadow_db);
        sqlite3_finalize(st);
        return ret;
    }
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        plug *p;
        if (sh) {     /* a base record the user layer has a record of the shadow key for is hidden (section 4) */
            int hit;
            sqlite3_reset(sh);
            sqlite3_bind_text(sh, 1, (const char *)sqlite3_column_text(st, 4), -1, SQLITE_STATIC);
            sqlite3_bind_text(sh, 2, (const char *)sqlite3_column_text(st, 0), -1, SQLITE_STATIC);
            sqlite3_bind_text(sh, 3, (const char *)sqlite3_column_text(st, 1), -1, SQLITE_STATIC);
            sqlite3_bind_text(sh, 4, (const char *)sqlite3_column_text(st, 2), -1, SQLITE_STATIC);
            sqlite3_bind_text(sh, 5, (const char *)sqlite3_column_text(st, 3), -1, SQLITE_STATIC);
            hit = sqlite3_step(sh);
            if (hit == SQLITE_ROW)
                continue;
            if (hit != SQLITE_DONE) { ret = status_of(shadow_db); break; }
        }
        if (out->n == out->cap) {
            size_t cap = out->cap ? out->cap * 2 : 256;
            plug *np = realloc(out->p, cap * sizeof *np);
            if (!np) { ret = S_UNREADABLE; break; }
            out->p = np; out->cap = cap;
        }
        p = &out->p[out->n];
        p->format = strdup((const char *)sqlite3_column_text(st, 0));
        p->uri = strdup((const char *)sqlite3_column_text(st, 1));
        p->offered = sqlite3_column_int(st, 5);
        if (!p->format || !p->uri) { free(p->format); free(p->uri); ret = S_UNREADABLE; break; }
        out->n++;
    }
    if (ret == S_OK && rc != SQLITE_DONE && rc != SQLITE_ROW)
        ret = status_of(h);
    sqlite3_finalize(sh);
    sqlite3_finalize(st);
    return ret;
}

int pqdb_counts(const pqdb *db, const char *layer, int (*each)(const char *format, long plugins, long offered, long not_offered, void *),
                void *ctx)
{
    plugs all = { NULL, 0, 0 };
    int ret = S_OK, want_user = 1, want_base = 1;
    sqlite3 *shadow = db->user;
    if (layer) {
        if (strcmp(layer, "user") == 0) want_base = 0;
        else if (strcmp(layer, "base") == 0) want_user = 0, shadow = NULL;
        else return S_LAYER;
    }
    if (want_user && db->user)
        ret = collect_plugins(db->user, NULL, &all);
    if (ret == S_OK && want_base && db->base)
        ret = collect_plugins(db->base, shadow, &all);
    if (ret == S_OK && all.n > 0) {
        size_t i = 0, w = 0;
        qsort(all.p, all.n, sizeof *all.p, plug_cmp);
        /* a plugin is a format and a uri: records of one count once, and it is offered when any of them is */
        for (i = 0; i < all.n; i++) {
            if (w > 0 && plug_cmp(&all.p[w - 1], &all.p[i]) == 0) {
                all.p[w - 1].offered |= all.p[i].offered;
                free(all.p[i].format); free(all.p[i].uri);
            } else {
                all.p[w++] = all.p[i];
            }
        }
        for (i = 0; i < w && ret == S_OK;) {
            long plugins = 0, offered = 0;
            size_t j = i;
            while (j < w && strcmp(all.p[j].format, all.p[i].format) == 0) {
                plugins++;
                offered += all.p[j].offered != 0;
                j++;
            }
            ret = each(all.p[i].format, plugins, offered, plugins - offered, ctx);
            i = j;
        }
        for (i = 0; i < w; i++) { free(all.p[i].format); free(all.p[i].uri); }
    }
    free(all.p);
    return ret;
}
