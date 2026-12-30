/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/* The writer of the qualification store (this repository's qualification store spec, sections 3, 5 and 6.1): a record to
 * rows, and put, delete and no-figures in a user or system layer, plus the records of one set into a base being built.
 *
 * The same writer as tools/qualification_db.py, row for row: the same description of a record (RECORD, rendered from the module's by
 * tools/gen-record-map.py, field by field in its order, so the rows go in in the module's order and take the same ids), the same refusals by
 * the same names, the same word columns checked against the same items of the installed domains. The parity test
 * (test/test_writer_parity.py) feeds both the same record sets and compares the layers.
 *
 * Never called from a real-time path: it allocates, reads files and takes locks. */
#define _GNU_SOURCE
#include <plugin-hostd/pqdb.h>
#include "pqdb_internal.h"
#include "pqdb_check.h"   /* OMXC_PRE, OMXC_POST: the checked conditions of every function touched */

#include <omx-contract/domain.h>
#include <plugin-hostd-protocol/surface.h>   /* phd_utf8_valid */
#include <sqlite3.h>

#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <locale.h>
#include <math.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define W_REFUSED (-11)          /* a refusal of the writer: its name is in err->code, pqdb_code() gives NULL */
/* how long a writer waits for the program that holds the layer: a measurement is lost with its write, so a writer is in no
 * hurry (the reader gives up sooner: BUSY_MS of pqdb.c) */
#define BUSY_MS 5000
#define LAYER_FILE "qualification.sqlite"
#define RECORD_SCHEMA "plugin-qualify.qualification-record/1"
#define FILE_SCHEME_WHOLE "file/1"
#define FILE_SCHEME_ELF_LOAD "elf-load/1"

/** Every refusal goes through here, its message as the module words it.
 * PRE: name is given (checked) and a static string, for err keeps the pointer; fmt is given (checked).
 * POST: W_REFUSED, and err, when there is one, holds the name (checked) and the message. */
static int refuse(pqdb_error *err, const char *name, const char *fmt, ...)
{
    va_list ap;
    OMXC_PRE(name && *name && fmt);
    if (err) {
        err->code = name;
        va_start(ap, fmt);
        vsnprintf(err->message, sizeof err->message, fmt, ap);
        va_end(ap);
    }
    OMXC_POST(!err || err->code == name);
    return W_REFUSED;
}
/* A PRE of an exported function that the caller can break: refused by name, never an abort */
#define REFUSE_UNLESS_PRE(cond, err, name, ...) do { if (!(cond)) return refuse(err, name, __VA_ARGS__); } while (0)
/* the answer of a helper that refuses or succeeds: 0, or W_REFUSED (its name is in err->code) */
#define RET_BOOL_POST(expr) do { int b_ = (expr); OMXC_POST(b_ == 0 || b_ == 1); return b_; } while (0)
#define RET_POST_REFUSAL(expr) do { int rc_ = (expr); OMXC_POST(rc_ == 0 || rc_ == W_REFUSED); return rc_; } while (0)
/* the answer of a function of the library: 0 or a status below it, and a refusal of the writer names itself in err->code */
#define STATUS_OK(rc, err) ((rc) <= 0 && ((rc) != W_REFUSED || !(err) || (err)->code != NULL))
#define RET_POST_STATUS(expr, err) do { int rc_ = (expr); OMXC_POST(STATUS_OK(rc_, err)); return rc_; } while (0)

/* ===================================================================================================================
 * JSON: a document as Python's json.load reads it. Objects keep their keys in order, a repeated key keeps its first
 * place and its last value; a number with no fraction and no exponent is an integer, any other a real; NaN, Infinity
 * and -Infinity are reals, as Python reads them. A string is UTF-8; one that holds U+0000 or a lone surrogate is refused
 * (SQLite text cannot hold the one, Python cannot encode the other).
 * =================================================================================================================== */
typedef struct jv jv;
struct jv {
    char t;            /* n null, b boolean, i integer, r real, s string, a array, o object */
    long long i;       /* b: 0 or 1; i: the value */
    double r;
    char *s;
    int n, cap;        /* a, o: the number of elements */
    jv *a;             /* a, o: the elements, the values */
    char **k;          /* o: the keys */
};

typedef struct { const char *p, *end, *start; char why[160]; } jparse;

static void jfree(jv *v)
{
    if (!v)
        return;
    free(v->s);
    for (int i = 0; i < v->n; i++) {
        jfree(&v->a[i]);
        if (v->k)
            free(v->k[i]);
    }
    free(v->a);
    free(v->k);
    memset(v, 0, sizeof *v);
}

static int jerr(jparse *j, const char *what)
{
    snprintf(j->why, sizeof j->why, "%s at byte %ld", what, (long)(j->p - j->start));
    return -1;
}
static void jws(jparse *j)
{
    while (j->p < j->end && (*j->p == ' ' || *j->p == '\t' || *j->p == '\n' || *j->p == '\r'))
        j->p++;
}
/** Four hex digits.
 * PRE: p holds four readable bytes; out given.
 * POST: 0 and *out their value (at most 0xFFFF), or -1 and *out untouched (a byte that is no hex digit). */
static int hex4(const char *p, unsigned *out)
{
    unsigned v = 0;
    int ok = 1;
    OMXC_PRE(p && out);
    for (int i = 0; i < 4 && ok; i++) {
        char c = p[i];
        v <<= 4;
        if (c >= '0' && c <= '9') v |= (unsigned)(c - '0');
        else if (c >= 'a' && c <= 'f') v |= (unsigned)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') v |= (unsigned)(c - 'A' + 10);
        else ok = 0;
    }
    if (ok) {
        OMXC_POST(v <= 0xFFFFu);
        *out = v;
    }
    return ok ? 0 : -1;
}
/** The UTF-8 bytes of a code point.
 * PRE: o has room for four bytes; cp is a code point (at most U+10FFFF) and no surrogate.
 * POST: the count of bytes written, 1 to 4: one for an ASCII code point, and the shortest form for any other. */
static size_t put_utf8(char *o, unsigned cp)
{
    size_t n;
    OMXC_PRE(o && cp <= 0x10FFFFu && !(cp >= 0xD800u && cp <= 0xDFFFu));
    if (cp < 0x80) { o[0] = (char)cp; n = 1; }
    else if (cp < 0x800) { o[0] = (char)(0xC0 | (cp >> 6)); o[1] = (char)(0x80 | (cp & 0x3F)); n = 2; }
    else if (cp < 0x10000) { o[0] = (char)(0xE0 | (cp >> 12)); o[1] = (char)(0x80 | ((cp >> 6) & 0x3F)); o[2] = (char)(0x80 | (cp & 0x3F)); n = 3; }
    else {
        o[0] = (char)(0xF0 | (cp >> 18)); o[1] = (char)(0x80 | ((cp >> 12) & 0x3F)); o[2] = (char)(0x80 | ((cp >> 6) & 0x3F));
        o[3] = (char)(0x80 | (cp & 0x3F));
        n = 4;
    }
    OMXC_POST(n >= 1 && n <= 4 && (n == 1) == (cp < 0x80));
    return n;
}
/** The length of the UTF-8 sequence at p, by plugin-hostd-protocol's one check (phd_utf8_valid).
 * PRE: p < end, both in one text.
 * POST: 1 to 4, the bytes of the one sequence the text goes on with, none of them past end; 0 when it is no UTF-8 or a
 *       NUL, which no text column can hold. */
static size_t utf8_len(const char *p, const char *end)
{
    char head[5] = { 0 };
    size_t n = 1;
    OMXC_PRE(p && p < end);
    if (!*p) return 0;
    /* no proper head of a sequence is UTF-8 by itself, so the first head that is one is the sequence */
    for (; n < sizeof head && (size_t)(end - p) >= n; n++) {
        head[n - 1] = p[n - 1];
        if (!p[n - 1]) return 0;
        if (phd_utf8_valid(head)) {
            OMXC_POST(n <= (size_t)(end - p));
            return n;
        }
    }
    return 0;
}

/** Reads a string literal of a record.
 * PRE: j stands on the literal's opening quote; out given.
 * POST: 0, *out the text, the caller's to free, and j past the closing quote; or not 0, the error in j, and *out untouched. */
static int jstring(jparse *j, char **out)
{
    OMXC_PRE(j && out && j->p < j->end && *j->p == '"');
    const char *p = j->p + 1;
    size_t cap = 64, n = 0;
    char *s = malloc(cap);
    if (!s) return jerr(j, "out of memory");
    for (;;) {
        if (n + 8 > cap) {
            char *ns = realloc(s, cap *= 2);
            if (!ns) { free(s); return jerr(j, "out of memory"); }
            s = ns;
        }
        if (p >= j->end) { free(s); j->p = p; return jerr(j, "Unterminated string"); }
        unsigned char c = (unsigned char)*p;
        if (c == '"') { p++; break; }
        if (c < 0x20) { free(s); j->p = p; return jerr(j, "Invalid control character"); }
        if (c == '\\') {
            char e;
            if (p + 1 >= j->end) { free(s); j->p = p; return jerr(j, "Unterminated string"); }
            e = p[1];
            p += 2;
            switch (e) {
            case '"': s[n++] = '"'; break;
            case '\\': s[n++] = '\\'; break;
            case '/': s[n++] = '/'; break;
            case 'b': s[n++] = '\b'; break;
            case 'f': s[n++] = '\f'; break;
            case 'n': s[n++] = '\n'; break;
            case 'r': s[n++] = '\r'; break;
            case 't': s[n++] = '\t'; break;
            case 'u': {
                unsigned cp, lo;
                if (j->end - p < 4 || hex4(p, &cp) != 0) { free(s); j->p = p; return jerr(j, "Invalid \\uXXXX escape"); }
                p += 4;
                if (cp >= 0xD800 && cp <= 0xDBFF && j->end - p >= 6 && p[0] == '\\' && p[1] == 'u' && hex4(p + 2, &lo) == 0
                    && lo >= 0xDC00 && lo <= 0xDFFF) {
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    p += 6;
                }
                if (cp == 0 || (cp >= 0xD800 && cp <= 0xDFFF)) {
                    free(s); j->p = p;
                    return jerr(j, cp ? "a lone surrogate, which no text can hold" : "U+0000, which no text column can hold");
                }
                n += put_utf8(s + n, cp);
                break;
            }
            default: free(s); j->p = p - 1; return jerr(j, "Invalid \\escape");
            }
            continue;
        }
        {
            size_t l = utf8_len(p, j->end);
            if (!l) { free(s); j->p = p; return jerr(j, "invalid UTF-8"); }
            memcpy(s + n, p, l);
            n += l;
            p += l;
        }
    }
    s[n] = 0;
    j->p = p;
    *out = s;
    OMXC_POST(j->p <= j->end && j->p[-1] == '"');
    return 0;
}

static int jvalue(jparse *j, jv *v, int depth);

static int jpush(jparse *j, jv *v, char *key, jv *el)
{
    if (key) {   /* a key seen before keeps its place and takes the new value, as a Python dict does */
        for (int i = 0; i < v->n; i++)
            if (strcmp(v->k[i], key) == 0) {
                jfree(&v->a[i]);
                v->a[i] = *el;
                free(key);
                return 0;
            }
    }
    if (v->n == v->cap) {
        int cap = v->cap ? v->cap * 2 : 8;
        jv *na = realloc(v->a, (size_t)cap * sizeof *na);
        if (!na) return jerr(j, "out of memory");
        v->a = na;
        if (key || v->t == 'o') {
            char **nk = realloc(v->k, (size_t)cap * sizeof *nk);
            if (!nk) return jerr(j, "out of memory");
            v->k = nk;
        }
        v->cap = cap;
    }
    v->a[v->n] = *el;
    if (v->t == 'o')
        v->k[v->n] = key;
    v->n++;
    return 0;
}

static int jnumber(jparse *j, jv *v)
{
    const char *p = j->p, *s = p;
    int real = 0;
    char buf[400];
    if (*p == '-') p++;
    if (p < j->end && *p == '0') p++;
    else if (p < j->end && *p >= '1' && *p <= '9') { while (p < j->end && isdigit((unsigned char)*p)) p++; }
    else return jerr(j, "Expecting value");
    if (p < j->end && *p == '.' && p + 1 < j->end && isdigit((unsigned char)p[1])) {
        real = 1; p++;
        while (p < j->end && isdigit((unsigned char)*p)) p++;
    }
    if (p < j->end && (*p == 'e' || *p == 'E')) {
        const char *q = p + 1;
        if (q < j->end && (*q == '+' || *q == '-')) q++;
        if (q < j->end && isdigit((unsigned char)*q)) {
            real = 1; p = q;
            while (p < j->end && isdigit((unsigned char)*p)) p++;
        }
    }
    if ((size_t)(p - s) >= sizeof buf) return jerr(j, "a number too long");
    memcpy(buf, s, (size_t)(p - s));
    buf[p - s] = 0;
    errno = 0;
    if (real) {
        v->t = 'r';
        v->r = strtod(buf, NULL);
    } else {
        v->t = 'i';
        v->i = strtoll(buf, NULL, 10);
        if (errno == ERANGE) return jerr(j, "an integer no 64-bit column holds");
    }
    j->p = p;
    return 0;
}

static int jword(jparse *j, const char *w)
{
    size_t n = strlen(w);
    if ((size_t)(j->end - j->p) >= n && memcmp(j->p, w, n) == 0) { j->p += n; return 1; }
    return 0;
}

static int jvalue(jparse *j, jv *v, int depth)
{
    memset(v, 0, sizeof *v);
    if (depth > 200) return jerr(j, "nested too deep");
    jws(j);
    if (j->p >= j->end) return jerr(j, "Expecting value");
    switch (*j->p) {
    case '{': case '[': {
        char close = *j->p == '{' ? '}' : ']';
        v->t = *j->p == '{' ? 'o' : 'a';
        j->p++;
        jws(j);
        if (j->p < j->end && *j->p == close) { j->p++; return 0; }
        for (;;) {
            char *key = NULL;
            jv el;
            jws(j);
            if (v->t == 'o') {
                if (j->p >= j->end || *j->p != '"') return jerr(j, "Expecting property name enclosed in double quotes");
                if (jstring(j, &key) != 0) return -1;
                jws(j);
                if (j->p >= j->end || *j->p != ':') { free(key); return jerr(j, "Expecting ':' delimiter"); }
                j->p++;
            }
            if (jvalue(j, &el, depth + 1) != 0) { free(key); jfree(&el); return -1; }
            if (jpush(j, v, key, &el) != 0) { free(key); jfree(&el); return -1; }
            jws(j);
            if (j->p < j->end && *j->p == ',') { j->p++; continue; }
            if (j->p < j->end && *j->p == close) { j->p++; return 0; }
            return jerr(j, "Expecting ',' delimiter");
        }
    }
    case '"':
        v->t = 's';
        return jstring(j, &v->s);
    default:
        if (jword(j, "null")) { v->t = 'n'; return 0; }
        if (jword(j, "true")) { v->t = 'b'; v->i = 1; return 0; }
        if (jword(j, "false")) { v->t = 'b'; v->i = 0; return 0; }
        if (jword(j, "NaN")) { v->t = 'r'; v->r = NAN; return 0; }
        if (jword(j, "Infinity")) { v->t = 'r'; v->r = INFINITY; return 0; }
        if (jword(j, "-Infinity")) { v->t = 'r'; v->r = -INFINITY; return 0; }
        return jnumber(j, v);
    }
}

static jv *jget(const jv *o, const char *key)
{
    if (!o || o->t != 'o')
        return NULL;
    for (int i = 0; i < o->n; i++)
        if (strcmp(o->k[i], key) == 0)
            return &o->a[i];
    return NULL;
}
static int jeq(const jv *a, const jv *b)
{
    if (!a || !b) return a == b;
    if (a->t != b->t) {
        if ((a->t == 'i' || a->t == 'r') && (b->t == 'i' || b->t == 'r'))
            return (a->t == 'i' ? (double)a->i : a->r) == (b->t == 'i' ? (double)b->i : b->r);
        return 0;
    }
    switch (a->t) {
    case 'n': return 1;
    case 'b': case 'i': return a->i == b->i;
    case 'r': return a->r == b->r;
    case 's': return strcmp(a->s, b->s) == 0;
    default:
        if (a->n != b->n) return 0;
        for (int i = 0; i < a->n; i++) {
            if (a->t == 'o') {
                const jv *o = jget(b, a->k[i]);
                if (!jeq(&a->a[i], o)) return 0;
            } else if (!jeq(&a->a[i], &b->a[i])) {
                return 0;
            }
        }
        return 1;
    }
}
/* o[key] = *val (moved): an existing key keeps its place, a new one goes last */
static int jset(jv *o, const char *key, jv *val)
{
    for (int i = 0; i < o->n; i++)
        if (strcmp(o->k[i], key) == 0) {
            jfree(&o->a[i]);
            o->a[i] = *val;
            return 0;
        }
    {
        jparse j = { 0 };
        char *k = strdup(key);
        if (!k || jpush(&j, o, k, val) != 0) { free(k); return -1; }
    }
    return 0;
}
static void jdel(jv *o, const char *key)
{
    for (int i = 0; i < o->n; i++)
        if (strcmp(o->k[i], key) == 0) {
            jfree(&o->a[i]);
            free(o->k[i]);
            memmove(&o->a[i], &o->a[i + 1], (size_t)(o->n - i - 1) * sizeof *o->a);
            memmove(&o->k[i], &o->k[i + 1], (size_t)(o->n - i - 1) * sizeof *o->k);
            o->n--;
            return;
        }
}
static int jcopy(const jv *src, jv *dst)
{
    memset(dst, 0, sizeof *dst);
    dst->t = src->t; dst->i = src->i; dst->r = src->r;
    if (src->s && !(dst->s = strdup(src->s))) return -1;
    if (src->n) {
        dst->a = calloc((size_t)src->n, sizeof *dst->a);
        if (!dst->a) return -1;
        dst->cap = src->n;
        if (src->k && !(dst->k = calloc((size_t)src->n, sizeof *dst->k))) return -1;
        for (int i = 0; i < src->n; i++) {
            dst->n = i + 1;
            if (jcopy(&src->a[i], &dst->a[i]) != 0) return -1;
            if (src->k && !(dst->k[i] = strdup(src->k[i]))) return -1;
        }
    }
    return 0;
}

/* a value as the module's json.dumps writes it in a message: a scalar as written, a container named */
static const char *jshow(const jv *v, char *buf, size_t n)
{
    switch (v->t) {
    case 'n': return "null";
    case 'b': return v->i ? "true" : "false";
    case 'i': snprintf(buf, n, "%lld", v->i); return buf;
    case 'r':
        if (isnan(v->r)) return "NaN";
        if (isinf(v->r)) return v->r > 0 ? "Infinity" : "-Infinity";
        snprintf(buf, n, "%.17g", v->r);
        return buf;
    case 's': snprintf(buf, n, "\"%s\"", v->s); return buf;
    case 'a': return "an array";
    default: return "an object";
    }
}

/* ===================================================================================================================
 * The description of a record: tools/qualification_db.py RECORD, node for node, field for field, in its order.
 * =================================================================================================================== */
enum { N_LEAF = 1, N_PRESENT, N_SENTENCE, N_OBJ, N_ARR, N_MAP };
typedef struct node node;
typedef struct { const char *key; const node *n; } field;
struct node {
    int kind, req;
    const char *table, *col;       /* a leaf's (or a Present's) column */
    char vk;                       /* a leaf's kind: t text, i int, r real, b bool */
    int nullable;                  /* a leaf: a JSON null is a value, stored NULL; an object: null is absent */
    int schemes;                   /* the column holds a scheme of plugin-db's pin.h */
    const field *fields;           /* an object's fields; a map's named values */
    const node *item;              /* an array's element */
    const char *const *by;         /* an array's or a map's links: child column, parent key, ..., NULL */
    int always, noord, single;
    const char *ccol, *ctext;      /* the constant column of an array's or map's rows: a text or (ctext NULL) cint */
    int cint;
    const char *ftab, *fcol;       /* the flag that stores the list's presence */
    int text;                      /* a map of (name, value) texts, else of (name, number | word) */
    const char *ca, *cb;           /* a text map's columns */
};

#define BY(...) ((const char *const[]){ __VA_ARGS__, NULL })
#define BY_RECORD BY("record_id", "record_id")
#define FIELDS(...) ((const field[]){ __VA_ARGS__, { NULL, NULL } })
#define L(t, c, k) (&(const node){ .kind = N_LEAF, .req = 1, .table = t, .col = c, .vk = k })
#define O(t, c, k) (&(const node){ .kind = N_LEAF, .req = 0, .table = t, .col = c, .vk = k })
#define SENTENCE (&(const node){ .kind = N_SENTENCE })
#define OBJ(r, ...) (&(const node){ .kind = N_OBJ, .req = r, .fields = FIELDS(__VA_ARGS__) })
#define OBJ_OR_NULL(...) (&(const node){ .kind = N_OBJ, .req = 0, .nullable = 1, .fields = FIELDS(__VA_ARGS__) })
#define ARRAY(...) (&(const node){ .kind = N_ARR, __VA_ARGS__ })
#define MAP(...) (&(const node){ .kind = N_MAP, __VA_ARGS__ })

/* RECORD itself: tools/gen-record-map.py renders tools/qualification_db.py's RECORD with the macros above; the header is
 * generated and test/test_record_map.sh holds it equal to the module's, so a field is mapped in one place only */
#include "pqdb_record_map.h"

/* ===================================================================================================================
 * Words: the owner items of each word column (tools/qualification_db.py WORDS), resolved against the domains.
 * =================================================================================================================== */
typedef struct { const char *dom, *item; } item_name;
#define ITEMS(...) ((const item_name[]){ __VA_ARGS__, { NULL, NULL } })
typedef struct { const char *table, *col; const item_name *items; } word_col;
/* WORDS: schema/word-columns.tsv as a C table, rendered by the Makefile (build/pqdb_words.h); the module reads the same file */
#include "pqdb_words.h"
#define NWORDS ((int)(sizeof WORDS / sizeof *WORDS))
/* DOMAINS and NDOMAINS, the domains the writer reads its words from (each a document <contractdir>/<domain>/<domain>.json),
 * come with WORDS: the domains its items name, rendered from the same file */

typedef struct { omx_domain *d; const char *dom, *item; } ref;   /* item: the handle's own string */
typedef struct { ref *it; int n; int adapter; } colset;
typedef struct {
    omx_domain *d[NDOMAINS];
    colset set[NWORDS];
} checker;

static void checker_close(checker *c)
{
    for (int i = 0; i < NWORDS; i++)
        free(c->set[i].it);
    for (int i = 0; i < NDOMAINS; i++)
        omx_domain_close(c->d[i]);
    memset(c, 0, sizeof *c);
}

static int item_cmp(const void *a, const void *b)
{
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}

/* the domains of `cdir` (NULL: the installed contract directory), every word column's items resolved: the hosting
 * pattern to every item of the hosting domain whose name it matches, in sorted order. Refused as Domains and
 * Checker refuse: contract.dir.absent, contract.domain.absent, contract.domain.invalid, contract.item.absent */
static int checker_open(const char *cdir, checker *c, pqdb_error *err)
{
    struct stat st;
    memset(c, 0, sizeof *c);
    if (cdir && (stat(cdir, &st) != 0 || !S_ISDIR(st.st_mode)))
        return refuse(err, "contract.dir.absent", "%s: no such contract directory", cdir);
    for (int i = 0; i < NDOMAINS; i++) {
        omx_domain_error e;
        int rc;
        if (cdir) {
            char path[4096];
            snprintf(path, sizeof path, "%s/%s/%s.json", cdir, DOMAINS[i], DOMAINS[i]);
            if (stat(path, &st) != 0 || !S_ISREG(st.st_mode)) {
                checker_close(c);
                return refuse(err, "contract.domain.absent", "%s: the %s domain is not in the contract directory", path, DOMAINS[i]);
            }
        }
        rc = cdir ? omx_domain_open_at(cdir, DOMAINS[i], NULL, &c->d[i], &e) : omx_domain_open(DOMAINS[i], NULL, &c->d[i], &e);
        if (rc != 0) {
            checker_close(c);
            return refuse(err, cdir ? "contract.domain.invalid" : e.code, "%s", e.message);
        }
    }
    for (int w = 0; w < NWORDS; w++) {
        colset *s = &c->set[w];
        int cap = 0, has_hosts = 0, has_kinds = 0;
        for (const item_name *it = WORDS[w].items; it->dom; it++) {
            omx_domain *d = NULL;
            for (int i = 0; i < NDOMAINS; i++)
                if (strcmp(DOMAINS[i], it->dom) == 0)
                    d = c->d[i];
            const char *found[256];
            int nf = 0, count = omx_domain_item_count(d);
            const char *star = strchr(it->item, '*');
            for (int k = 0; k < count && nf < 256; k++) {
                const char *name = omx_domain_item_at(d, k);
                size_t pre, post, l;
                if (!star) {
                    if (strcmp(name, it->item) == 0) found[nf++] = name;
                    continue;
                }
                pre = (size_t)(star - it->item); post = strlen(star + 1); l = strlen(name);
                if (l >= pre + post && strncmp(name, it->item, pre) == 0 && strcmp(name + l - post, star + 1) == 0)
                    found[nf++] = name;
            }
            if (!nf) {
                checker_close(c);
                return refuse(err, "contract.item.absent", "the %s domain holds no item %s", it->dom, it->item);
            }
            qsort(found, (size_t)nf, sizeof *found, item_cmp);
            for (int k = 0; k < nf; k++) {
                int dup = 0;
                for (int m = 0; m < s->n; m++)
                    if (s->it[m].d == d && strcmp(s->it[m].item, found[k]) == 0)
                        dup = 1;
                if (dup)
                    continue;
                if (s->n == cap) {
                    ref *nr = realloc(s->it, (size_t)(cap = cap ? cap * 2 : 8) * sizeof *nr);
                    if (!nr) { checker_close(c); return refuse(err, "out-of-memory", "out of memory"); }
                    s->it = nr;
                }
                s->it[s->n++] = (ref){ d, it->dom, found[k] };
                if (strcmp(found[k], "QUALIFICATION_ADAPTER_HOSTS") == 0) has_hosts = 1;
                if (strcmp(found[k], "QUALIFICATION_ADAPTER_CODE_KINDS") == 0) has_kinds = 1;
            }
        }
        s->adapter = has_hosts && has_kinds;
    }
    return 0;
}

static int col_index(const char *table, const char *col)
{
    for (int i = 0; i < NWORDS; i++)
        if (strcmp(WORDS[i].table, table) == 0 && strcmp(WORDS[i].col, col) == 0)
            return i;
    return -1;
}

static int in_item(const colset *s, const char *item, const char *word)
{
    omx_domain_word_info wi;
    for (int i = 0; i < s->n; i++)
        if ((!item || strcmp(s->it[i].item, item) == 0) && omx_domain_word(s->it[i].d, s->it[i].item, word, &wi) == 0)
            return 1;
    return 0;
}

/** `<host>.<kind>` or `<host>.<kind>-<parameter>`: Checker._adapter_code, the parameter what the kind's x-param states (W4).
 * PRE: s and word are not NULL.
 * POST: 1 when word is such a code, else 0. */
static int adapter_code(const colset *s, const char *word)
{
    OMXC_PRE(s != NULL && word != NULL);
    const char *dot = strchr(word, '.');
    char host[256];
    if (!dot || (size_t)(dot - word) >= sizeof host)
        RET_BOOL_POST(0);
    snprintf(host, sizeof host, "%.*s", (int)(dot - word), word);
    if (!in_item(s, "QUALIFICATION_ADAPTER_HOSTS", host))
        RET_BOOL_POST(0);
    for (int i = 0; i < s->n; i++) {
        if (strcmp(s->it[i].item, "QUALIFICATION_ADAPTER_CODE_KINDS") != 0)
            continue;
        int count = omx_domain_word_count(s->it[i].d, s->it[i].item);
        for (int k = 0; k < count; k++) {
            omx_domain_word_info wi;
            const char *rest = dot + 1, *param;
            size_t kl;
            if (omx_domain_word_at(s->it[i].d, s->it[i].item, k, &wi) != 0)
                continue;
            omx_domain_param_info pi;
            kl = strlen(wi.word);
            /* what the kind takes is its x-param (W4, owner ruling 2026-12-21), never a list of kinds here */
            if (omx_domain_word_param(s->it[i].d, s->it[i].item, wi.word, &pi) != 0)
                continue;
            if (strcmp(rest, wi.word) == 0)
                RET_BOOL_POST(pi.kind == OMX_DOMAIN_PARAM_NONE);
            if (strncmp(rest, wi.word, kl) != 0 || rest[kl] != '-')
                continue;
            param = rest + kl + 1;
            if (pi.kind == OMX_DOMAIN_PARAM_INTEGER) {
                int digits = *param != 0;
                for (const char *p = param; *p; p++)
                    if (*p < '0' || *p > '9')
                        digits = 0;
                if (digits)
                    RET_BOOL_POST(1);
            }
            if (pi.kind == OMX_DOMAIN_PARAM_WORDS && in_item(s, pi.item, param))
                RET_BOOL_POST(1);
        }
    }
    RET_BOOL_POST(0);
}

/** Whether a word is one of a word column's.
 * PRE: c an open checker; w the index of a word column (0 to NWORDS - 1); word given.
 * POST: 1 when the word is an item of the column (or an adapter code of one that takes them), else 0. */
static int word_ok(const checker *c, int w, const char *word)
{
    const colset *s;
    int ok;
    OMXC_PRE(c && w >= 0 && w < NWORDS && word);
    s = &c->set[w];
    ok = in_item(s, NULL, word) || (s->adapter && adapter_code(s, word));
    OMXC_POST(ok == 0 || ok == 1);
    return ok;
}

/* the sorted item names of a column, comma-separated (Checker.describe) */
/** The items of a word column, for a refusal's message.
 * PRE: c an open checker; w the index of a word column; buf has room for n >= 1 bytes.
 * POST: buf, NUL-terminated within n bytes, holding the column's item names sorted and comma-separated (cut at n). */
static const char *describe(const checker *c, int w, char *buf, size_t n)
{
    const colset *s;
    const char *names[256];
    size_t o = 0;
    int k = 0;
    OMXC_PRE(c && w >= 0 && w < NWORDS && buf && n >= 1);
    s = &c->set[w];
    for (int i = 0; i < s->n && k < 256; i++)
        names[k++] = s->it[i].item;
    qsort(names, (size_t)k, sizeof *names, item_cmp);
    buf[0] = 0;
    for (int i = 0; i < k && o < n; i++)
        o += (size_t)snprintf(buf + o, n - o, "%s%s", i ? ", " : "", names[i]);
    OMXC_POST(memchr(buf, 0, n) != NULL);
    return buf;
}

/* ===================================================================================================================
 * Rows
 * =================================================================================================================== */
typedef struct { const char *name; char t; long long i; double r; const char *s; } colv;   /* t: n i r s */
typedef struct row row;
typedef struct { row **v; int n, cap; } rows;
struct row {
    const char *table;
    colv *c;
    int nc, cc;
    const char *const *by;
    rows kids;
};
typedef struct { row *tab[2]; int ntab; rows kids; } rscope;

static void rows_free(rows *rs);
static void row_free(row *r)
{
    if (!r)
        return;
    free(r->c);
    rows_free(&r->kids);
    free(r);
}
static void rows_free(rows *rs)
{
    for (int i = 0; i < rs->n; i++)
        row_free(rs->v[i]);
    free(rs->v);
    memset(rs, 0, sizeof *rs);
}
static int rows_push(rows *rs, row *r)
{
    if (rs->n == rs->cap) {
        row **nv = realloc(rs->v, (size_t)(rs->cap = rs->cap ? rs->cap * 2 : 8) * sizeof *nv);
        if (!nv) return -1;
        rs->v = nv;
    }
    rs->v[rs->n++] = r;
    return 0;
}
static row *row_new(const char *table, const char *const *by)
{
    row *r = calloc(1, sizeof *r);
    if (r) { r->table = table; r->by = by; }
    return r;
}
/* cols[name] = v: an existing column keeps its place */
static int row_set(row *r, colv v)
{
    for (int i = 0; i < r->nc; i++)
        if (strcmp(r->c[i].name, v.name) == 0) { r->c[i] = v; return 0; }
    if (r->nc == r->cc) {
        colv *nc = realloc(r->c, (size_t)(r->cc = r->cc ? r->cc * 2 : 16) * sizeof *nc);
        if (!nc) return -1;
        r->c = nc;
    }
    r->c[r->nc++] = v;
    return 0;
}
static const colv *row_get(const row *r, const char *name)
{
    for (int i = 0; i < r->nc; i++)
        if (strcmp(r->c[i].name, name) == 0)
            return &r->c[i];
    return NULL;
}
#define CI(n, v) ((colv){ .name = (n), .t = 'i', .i = (v) })
#define CS(n, v) ((colv){ .name = (n), .t = (v) ? 's' : 'n', .s = (v) })
#define CN(n) ((colv){ .name = (n), .t = 'n' })

/* ===================================================================================================================
 * The emitter: a JSON value to rows, refusing by name (tools/qualification_db.py Emitter)
 * =================================================================================================================== */
typedef struct { const checker *ck; const char *label; pqdb_error *err; int oom; } emitter;

static int em_refuse(emitter *em, const char *name, const char *path, const char *fmt, ...)
{
    char msg[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    return refuse(em->err, name, "%s: %s: %s", em->label, path && *path ? path : "(root)", msg);
}
static int em_oom(emitter *em)
{
    em->oom = 1;
    return refuse(em->err, "out-of-memory", "%s: out of memory", em->label);
}
static row *scope_row(rscope *s, const char *table)
{
    for (int i = 0; i < s->ntab; i++)
        if (strcmp(s->tab[i]->table, table) == 0)
            return s->tab[i];
    return NULL;
}
/** A column of the row of a table in scope.
 * PRE: em and s given; table the name of a table; v a column value.
 * POST: 0 and the column set in the table's row, or W_REFUSED (internal: no such row in scope, or out-of-memory). */
static int scope_set(emitter *em, rscope *s, colv v, const char *table)
{
    row *r;
    OMXC_PRE(em && s && table);
    r = scope_row(s, table);
    if (!r)
        RET_POST_REFUSAL(refuse(em->err, "internal", "%s: no row of %s in scope for %s", em->label, table, v.name));
    RET_POST_REFUSAL(row_set(r, v) == 0 ? 0 : em_oom(em));
}
static void sub(char *out, size_t n, const char *path, const char *key)
{
    if (path && *path) snprintf(out, n, "%s.%s", path, key);
    else snprintf(out, n, "%s", key);
}

static int type_ok(char k, const jv *v)
{
    switch (k) {
    case 'b': return v->t == 'b';
    case 'i': return v->t == 'i';
    case 'r': return v->t == 'i' || v->t == 'r';
    default: return v->t == 's';
    }
}
/** The name of a leaf's kind, as the module's messages say it.
 * PRE: none: k is a kind letter (b, i, r, t) or any other, which is text.
 * POST: "bool", "int", "real" or "text", never NULL. */
static const char *kind_name(char k)
{
    const char *name = k == 'b' ? "bool" : k == 'i' ? "int" : k == 'r' ? "real" : "text";
    OMXC_POST(name && name[0]);
    return name;
}

static int emit(emitter *em, const node *n, const jv *v, rscope *s, const char *path);
static int em_obj(emitter *em, const node *n, const jv *v, rscope *s, const char *path);

static int em_leaf(emitter *em, const node *n, const jv *v, rscope *s, const char *path)
{
    char buf[200], d[1024];
    int w;
    if (n->kind == N_SENTENCE)
        return 0;
    if (n->kind == N_PRESENT) {
        if (v->t != 's' || !*v->s)
            return em_refuse(em, "field-type", path, "expected non-empty text");
        return scope_set(em, s, CI(n->col, 1), n->table);
    }
    if (v->t == 'n' && n->nullable)
        return scope_set(em, s, CN(n->col), n->table);
    if (!type_ok(n->vk, v))
        return em_refuse(em, "field-type", path, "expected %s, got %s", kind_name(n->vk), jshow(v, buf, sizeof buf));
    if (n->schemes && strcmp(v->s, FILE_SCHEME_ELF_LOAD) != 0 && strcmp(v->s, FILE_SCHEME_WHOLE) != 0)
        return em_refuse(em, "file-scheme-unknown", path, "'%s' is no scheme of plugin-db's pin.h: %s, %s", v->s,
                         FILE_SCHEME_ELF_LOAD, FILE_SCHEME_WHOLE);
    if ((w = col_index(n->table, n->col)) >= 0 && !word_ok(em->ck, w, v->s))
        return em_refuse(em, "word-unknown", path, "'%s' is no word of %s", v->s, describe(em->ck, w, d, sizeof d));
    switch (v->t) {
    case 'b': case 'i': return scope_set(em, s, CI(n->col, v->i), n->table);
    case 'r': return scope_set(em, s, ((colv){ .name = n->col, .t = 'r', .r = v->r }), n->table);
    default: return scope_set(em, s, CS(n->col, v->s), n->table);
    }
}

static int em_row(emitter *em, const node *n, const jv *el, rscope *s, const char *path, int ord)
{
    const node *item = n->item;
    row *r = row_new(n->table, n->by);
    rscope child = { { r }, 1, { 0 } };
    int rc;
    if (!r)
        return em_oom(em);
    if (n->ccol && row_set(r, n->ctext ? CS(n->ccol, n->ctext) : CI(n->ccol, n->cint)) != 0) { row_free(r); return em_oom(em); }
    if (!n->noord && !n->single && row_set(r, CI("ord", ord)) != 0) { row_free(r); return em_oom(em); }
    rc = item->kind == N_OBJ ? em_obj(em, item, el, &child, path) : em_leaf(em, item, el, &child, path);
    r->kids = child.kids;
    if (rows_push(&s->kids, r) != 0) { row_free(r); return em_oom(em); }
    return rc;
}

static int em_arr(emitter *em, const node *n, const jv *v, rscope *s, const char *path)
{
    char p[512];
    if (n->single)
        return em_row(em, n, v, s, path, 0);
    if (v->t != 'a')
        return em_refuse(em, "field-type", path, "expected an array");
    if (n->ftab && scope_set(em, s, CI(n->fcol, 1), n->ftab) != 0)
        return W_REFUSED;
    if (!v->n && !n->always && !n->ftab)
        return em_refuse(em, "array-empty", path, "a present empty array is refused: this array is present only with rows");
    for (int i = 0; i < v->n; i++) {
        snprintf(p, sizeof p, "%s[%d]", path, i);
        if (em_row(em, n, &v->a[i], s, p, i) != 0)
            return W_REFUSED;
    }
    return 0;
}

static int em_map(emitter *em, const node *n, const jv *v, rscope *s, const char *path)
{
    char p[512], d[1024];
    int wn = col_index(n->table, "name"), ww = col_index(n->table, "word"), wa = n->text ? col_index(n->table, n->ca) : -1;
    if (v->t != 'o')
        return em_refuse(em, "field-type", path, "expected an object");
    if (!v->n && !n->always && !n->ftab)
        return em_refuse(em, "empty-object", path, "an empty object is refused");
    if (n->ftab && scope_set(em, s, CI(n->fcol, 1), n->ftab) != 0)
        return W_REFUSED;
    for (int i = 0; i < v->n; i++) {
        const char *name = v->k[i];
        const jv *val = &v->a[i];
        const field *named = NULL;
        row *r;
        snprintf(p, sizeof p, "%s.%s", path, name);
        for (const field *f = n->fields; f && f->key; f++)
            if (strcmp(f->key, name) == 0)
                named = f;
        if (named) {
            if (emit(em, named->n, val, s, p) != 0)
                return W_REFUSED;
            continue;
        }
        if (!(r = row_new(n->table, n->by)))
            return em_oom(em);
        if (n->ccol && row_set(r, n->ctext ? CS(n->ccol, n->ctext) : CI(n->ccol, n->cint)) != 0) { row_free(r); return em_oom(em); }
        if (!n->text) {
            if (row_set(r, CS("name", name)) != 0) { row_free(r); return em_oom(em); }
            if (wn >= 0 && !word_ok(em->ck, wn, name)) {
                row_free(r);
                return em_refuse(em, "word-unknown", p, "'%s' is no word of %s", name, describe(em->ck, wn, d, sizeof d));
            }
            if (val->t == 'i') {
                if (row_set(r, CI("number", val->i)) != 0) { row_free(r); return em_oom(em); }
            } else if (val->t == 'r') {
                if (row_set(r, ((colv){ .name = "number", .t = 'r', .r = val->r })) != 0) { row_free(r); return em_oom(em); }
            } else if (val->t == 's') {
                if (ww < 0 || !word_ok(em->ck, ww, val->s)) {
                    row_free(r);
                    return em_refuse(em, "word-unknown", p, "'%s' is no word of %s", val->s,
                                     ww < 0 ? "(none)" : describe(em->ck, ww, d, sizeof d));
                }
                if (row_set(r, CS("word", val->s)) != 0) { row_free(r); return em_oom(em); }
            } else {
                row_free(r);
                return em_refuse(em, "field-type", p, "a param is a number or a word");
            }
        } else {
            if (val->t != 's') { row_free(r); return em_refuse(em, "field-type", p, "expected text"); }
            if (row_set(r, CS(n->ca, name)) != 0 || row_set(r, CS(n->cb, val->s)) != 0) { row_free(r); return em_oom(em); }
            if (wa >= 0 && !word_ok(em->ck, wa, name)) {
                row_free(r);
                return em_refuse(em, "word-unknown", p, "'%s' is no word of %s", name, describe(em->ck, wa, d, sizeof d));
            }
        }
        if (rows_push(&s->kids, r) != 0) { row_free(r); return em_oom(em); }
    }
    return 0;
}

/** One object of named fields into the rows of its scope.
 * PRE: em, the object node n with its fields, the value v, the scope s and the object's place path are given (checked).
 * POST: 0 after every field of v is stored (checked: v has fields and em memory), or, no row changed, for a null v of a
 *       nullable n; W_REFUSED with the refusal's word and place: field-type, empty-object, field-unmapped, field-absent, a
 *       field's own, or out-of-memory. */
static int em_obj(emitter *em, const node *n, const jv *v, rscope *s, const char *path)
{
    OMXC_PRE(em && n && n->fields && v && s && path);
    char p[512];
    if (v->t == 'n' && n->nullable)
        return 0;
    if (v->t != 'o')
        return em_refuse(em, "field-type", path, "expected an object");
    if (!v->n)
        return em_refuse(em, "empty-object", path, "an empty object is refused");
    for (int i = 0; i < v->n; i++) {
        int known = 0;
        for (const field *f = n->fields; f->key; f++)
            if (strcmp(f->key, v->k[i]) == 0)
                known = 1;
        if (!known) {
            sub(p, sizeof p, path, v->k[i]);
            return em_refuse(em, "field-unmapped", p, "no column holds this field");
        }
    }
    for (const field *f = n->fields; f->key; f++) {
        const jv *c = jget(v, f->key);
        sub(p, sizeof p, path, f->key);
        if (c) {
            if (emit(em, f->n, c, s, p) != 0)
                return W_REFUSED;
        } else {
            if (f->n->req)
                return em_refuse(em, "field-absent", p, "a required field is absent");
            if (f->n->kind == N_MAP && f->n->ftab && scope_set(em, s, CI(f->n->fcol, 0), f->n->ftab) != 0)
                return W_REFUSED;
        }
    }
    OMXC_POST(v->n > 0 && !em->oom);
    return 0;
}

static int emit(emitter *em, const node *n, const jv *v, rscope *s, const char *path)
{
    switch (n->kind) {
    case N_OBJ: return em_obj(em, n, v, s, path);
    case N_ARR: return em_arr(em, n, v, s, path);
    case N_MAP: return em_map(em, n, v, s, path);
    default: return em_leaf(em, n, v, s, path);
    }
}

/* the answer of as_pinned: 0, or -1 for memory; on 0 no entry of binary.files holds a pinDigest object */
#define RET_POST_PINNED(expr) do { int rc_ = (expr); OMXC_POST(rc_ == 0 || rc_ == -1); \
    if (rc_ == 0) { const jv *b_ = jget(rec, "binary"), *f_ = b_ ? jget(b_, "files") : NULL; \
        for (int i_ = 0; f_ && f_->t == 'a' && i_ < f_->n; i_++) { const jv *pd_ = jget(&f_->a[i_], "pinDigest"); \
            OMXC_POST(!(f_->a[i_].t == 'o' && pd_ && pd_->t == 'o')); } } \
    return rc_; } while (0)
/** as_pinned: an entry of binary.files that holds pinDigest (an object) is held in its digest and scheme, and the key is
 * the binary entry's. Applied to the parsed document in place, as the module applies it to its copy.
 * PRE: rec a parsed JSON value.
 * POST: 0 and no entry of binary.files holds a pinDigest object, or -1 (out of memory: rec is then unfit to use). */
static int as_pinned(jv *rec)
{
    jv *binary, *files;
    int any = 0;
    OMXC_PRE(rec);
    binary = jget(rec, "binary");
    if (!binary || binary->t != 'o' || !(files = jget(binary, "files")) || files->t != 'a')
        RET_POST_PINNED(0);
    for (int i = 0; i < files->n; i++) {
        jv *pd = jget(&files->a[i], "pinDigest");
        if (files->a[i].t == 'o' && pd && pd->t == 'o')
            any = 1;
    }
    if (!any)
        RET_POST_PINNED(0);
    for (int i = 0; i < files->n; i++) {
        jv *e = &files->a[i], *pdp = jget(e, "pinDigest"), pd, sha, scheme, null = { .t = 'n' };
        if (e->t != 'o' || !pdp || pdp->t != 'o')
            continue;
        pd = *pdp;                              /* moved out before the key goes */
        memset(pdp, 0, sizeof *pdp);
        jdel(e, "pinDigest");
        if (jget(&pd, "sha256") ? jcopy(jget(&pd, "sha256"), &sha) != 0 : (sha = null, 0)) { jfree(&pd); RET_POST_PINNED(-1); }
        if (jget(&pd, "scheme") ? jcopy(jget(&pd, "scheme"), &scheme) != 0 : (scheme = null, 0)) { jfree(&pd); jfree(&sha); RET_POST_PINNED(-1); }
        jfree(&pd);
        if (jset(e, "sha256", &sha) != 0 || jset(e, "scheme", &scheme) != 0)
            RET_POST_PINNED(-1);
        if (jeq(jget(e, "path"), jget(binary, "path"))) {
            jv copy;
            if (jcopy(jget(e, "sha256"), &copy) != 0 || jset(binary, "sha256", &copy) != 0)
                RET_POST_PINNED(-1);
        }
    }
    RET_POST_PINNED(0);
}

/** check_binary (section 3.7): the path relative, the list ordered, unique and not empty, the binary one of its entries,
 * and the key the SHA-256 of that entry.
 * PRE: em given; binary the binary object of a record whose fields were mapped: path and sha256 texts, files an array
 *      of objects with a path and a sha256 text each.
 * POST: 0, or W_REFUSED (path-absolute, files-empty, files-duplicate, files-unordered, binary-not-in-files,
 *       key-not-the-binary). */
static int check_binary(emitter *em, const jv *binary)
{
    const char *path, *key;
    const jv *files, *entry = NULL;
    char p[64];
    OMXC_PRE(em && binary && jget(binary, "path") && jget(binary, "sha256") && jget(binary, "files"));
    path = jget(binary, "path")->s;
    key = jget(binary, "sha256")->s;
    files = jget(binary, "files");
    OMXC_PRE(path && key && files->t == 'a');
    if (path[0] == '/')
        RET_POST_REFUSAL(em_refuse(em, "path-absolute", "binary.path", "'%s' is not relative to the item's install root", path));
    if (!files->n)
        RET_POST_REFUSAL(em_refuse(em, "files-empty", "binary.files", "the list holds no file"));
    for (int i = 0; i < files->n; i++)
        for (int k = 0; k < i; k++)
            if (strcmp(jget(&files->a[k], "path")->s, jget(&files->a[i], "path")->s) == 0) {
                snprintf(p, sizeof p, "binary.files[%d].path", i);
                RET_POST_REFUSAL(em_refuse(em, "files-duplicate", p, "'%s' is in the list twice", jget(&files->a[i], "path")->s));
            }
    for (int i = 1; i < files->n; i++) {
        const char *a = jget(&files->a[i - 1], "path")->s, *b = jget(&files->a[i], "path")->s;
        if (strcmp(a, b) > 0) {
            snprintf(p, sizeof p, "binary.files[%d].path", i);
            RET_POST_REFUSAL(em_refuse(em, "files-unordered", p, "'%s' comes after '%s': the list is ascending by path, as bytes", b, a));
        }
    }
    for (int i = 0; i < files->n && !entry; i++)
        if (strcmp(jget(&files->a[i], "path")->s, path) == 0)
            entry = &files->a[i];
    if (!entry)
        RET_POST_REFUSAL(em_refuse(em, "binary-not-in-files", "binary.path", "'%s' is no entry of binary.files", path));
    if (strcmp(jget(entry, "sha256")->s, key) != 0)
        RET_POST_REFUSAL(em_refuse(em, "key-not-the-binary", "binary.sha256", "%s is not the SHA-256 of the entry '%s' (%s)", key, path,
                         jget(entry, "sha256")->s));
    RET_POST_REFUSAL(0);
}

/** Whether a member of `o` holds a text: present, a string, not empty.
 * PRE: key given; o an object or NULL (no member).
 * POST: 1 when o's member `key` is a non-empty string, else 0. */
static int has_text(const jv *o, const char *key)
{
    OMXC_PRE(key && (!o || o->t == 'o'));
    const jv *v = o ? jget(o, key) : NULL;
    int yes = v && v->t == 's' && v->s && *v->s;
    OMXC_POST(yes == 0 || yes == 1);
    return yes;
}

/** check_crash (section 3.12): a verdict that says a crash made the plugin unsuitable (deciding probe.crashed) is
 * verified by the record's crash block, which names the step it died in and the command that replays it; only a record
 * whose probe crashed has one. A record of the law before (a crash judged unknown) claims no crash verdict and is taken.
 * The same rules, in the same order and by the same names, as tools/qualification_db.py's check_crash.
 * PRE: em given; rec a record object whose fields were mapped.
 * POST: 0, or W_REFUSED (crash-not-crashed naming crash; field-absent naming crash, crash.step or crash.reproducer). */
static int check_crash(emitter *em, const jv *rec)
{
    static const char CRASHED[] = "probe.crashed";
    const jv *probe, *outcome, *crash, *verdicts;
    int claims = 0, crashed;
    OMXC_PRE(em && rec && rec->t == 'o');
    probe = jget(rec, "probe");
    outcome = probe && probe->t == 'o' ? jget(probe, "outcome") : NULL;
    crashed = outcome && outcome->t == 's' && strcmp(outcome->s, CRASHED) == 0;
    crash = jget(rec, "crash");
    if (crash && crash->t == 'n')
        crash = NULL;
    verdicts = jget(rec, "verdicts");
    for (int i = 0; verdicts && verdicts->t == 'a' && i < verdicts->n && !claims; i++) {
        const jv *d = jget(&verdicts->a[i], "deciding"), *r = jget(&verdicts->a[i], "rating");
        claims = d && d->t == 's' && strcmp(d->s, CRASHED) == 0 && r && r->t == 's' && strcmp(r->s, "unsuitable") == 0;
    }
    if (crash && !crashed)
        RET_POST_REFUSAL(em_refuse(em, "crash-not-crashed", "crash", "a crash block on a record whose probe ended %s",
                                   outcome && outcome->t == 's' ? outcome->s : "None"));
    if (claims && !(crash && crash->t == 'o'))
        RET_POST_REFUSAL(em_refuse(em, "field-absent", "crash", "a verdict decided by probe.crashed is verified by the record's crash block"));
    if (crash && crash->t == 'o') {
        if (!has_text(crash, "step"))
            RET_POST_REFUSAL(em_refuse(em, "field-absent", "crash.step", "a crash names the step it died in and the command that replays it"));
        if (!has_text(crash, "reproducer"))
            RET_POST_REFUSAL(em_refuse(em, "field-absent", "crash.reproducer", "a crash names the step it died in and the command that replays it"));
    }
    RET_POST_REFUSAL(0);
}

/** parse_record: a record's value to its rows, refusing by name: section 3.5 (words, fields), section 3.7 (the binary)
 * and section 3.12 (a crash record verifies itself), as tools/qualification_db.py's parse_record.
 * PRE: em, rec and s given; s holds the record and plugin rows (tab[0], tab[1]) and the kids.
 * POST: 0 with s holding the record's rows, or W_REFUSED with em's error naming the rule (out-of-memory among them). */
static int parse_record(emitter *em, jv *rec, rscope *s)
{
    const colv *hx, *fmt;
    OMXC_PRE(em && rec && s && s->ntab >= 2);
    if (rec->t == 'o' && as_pinned(rec) != 0)
        RET_POST_REFUSAL(em_oom(em));
    if (em_obj(em, RECORD, rec, s, "") != 0)
        RET_POST_REFUSAL(W_REFUSED);
    if (strcmp(jget(rec, "schema")->s, RECORD_SCHEMA) != 0)
        RET_POST_REFUSAL(em_refuse(em, "field-unmapped", "schema", "expected %s", RECORD_SCHEMA));
    fmt = row_get(s->tab[1], "format");
    hx = row_get(s->tab[0], "host_extensions");
    if (strcmp(fmt->s, "clap") != 0 && hx)
        RET_POST_REFUSAL(em_refuse(em, "field-unmapped", "hostExtensions", "no column holds this field of a %s record", fmt->s));
    if (check_binary(em, jget(rec, "binary")) != 0)
        RET_POST_REFUSAL(W_REFUSED);
    RET_POST_REFUSAL(check_crash(em, rec));
}

/* ===================================================================================================================
 * SQL
 * =================================================================================================================== */
#define CACHE 512
typedef struct { char *sql; sqlite3_stmt *st; } cached;
typedef struct { sqlite3 *db; cached c[CACHE]; } sqlw;

static void sqlw_close(sqlw *w)
{
    for (int i = 0; i < CACHE; i++) {
        sqlite3_finalize(w->c[i].st);
        free(w->c[i].sql);
    }
    sqlite3_close(w->db);
    memset(w, 0, sizeof *w);
}
static uint64_t fnv1a(const char *s)
{
    uint64_t h = 1469598103934665603ULL;
    for (; *s; s++) { h ^= (unsigned char)*s; h *= 1099511628211ULL; }
    return h;
}
/* a prepared statement of `sql`, kept: the rows of one table come in a few shapes, prepared once each */
static sqlite3_stmt *prep(sqlw *w, const char *sql)
{
    uint64_t h = fnv1a(sql);
    for (int k = 0; k < CACHE; k++) {
        cached *c = &w->c[(h + (uint64_t)k) % CACHE];
        if (c->sql && strcmp(c->sql, sql) == 0) {
            sqlite3_reset(c->st);
            sqlite3_clear_bindings(c->st);
            return c->st;
        }
        if (!c->sql) {
            sqlite3_stmt *st;
            if (sqlite3_prepare_v2(w->db, sql, -1, &st, NULL) != SQLITE_OK)
                return NULL;
            if (!(c->sql = strdup(sql))) { sqlite3_finalize(st); return NULL; }
            c->st = st;
            return st;
        }
    }
    return NULL;   /* the cache is full: more shapes than any record has */
}
static void bind(sqlite3_stmt *st, int i, const colv *v)
{
    switch (v->t) {
    case 'i': sqlite3_bind_int64(st, i, v->i); break;
    case 'r': sqlite3_bind_double(st, i, v->r); break;
    case 's': sqlite3_bind_text(st, i, v->s, -1, SQLITE_TRANSIENT); break;
    default: sqlite3_bind_null(st, i);
    }
}
/** What a call of SQLite that failed is refused by, the module's _sql_refusal: another program's lock is
 * qualification-db.busy, a constraint schema-refused, and anything else `otherwise`.
 * PRE: w->db is the handle whose last call failed; otherwise and label are given (checked).
 * POST: W_REFUSED with err filled, in words that begin with `label` (checked: the status). */
static int sql_refuse_as(sqlw *w, pqdb_error *err, const char *otherwise, const char *label)
{
    int code;
    OMXC_PRE(w && w->db && otherwise && label);
    code = sqlite3_errcode(w->db);
    if (code == SQLITE_BUSY || code == SQLITE_LOCKED)
        RET_POST_REFUSAL(refuse(err, "qualification-db.busy", "%s: locked by another writer: %s", label, sqlite3_errmsg(w->db)));
    RET_POST_REFUSAL(refuse(err, code == SQLITE_CONSTRAINT ? "schema-refused" : otherwise, "%s: %s", label, sqlite3_errmsg(w->db)));
}
/** A failed statement of a write: sql_refuse_as, any failure but a lock and a constraint qualification-db.unreadable.
 * PRE: w->db is the handle whose last call failed, and label is given (checked).
 * POST: W_REFUSED with err filled (checked: the status). */
static int sql_refuse(sqlw *w, pqdb_error *err, const char *label)
{
    OMXC_PRE(w && label);
    RET_POST_REFUSAL(sql_refuse_as(w, err, "qualification-db.unreadable", label));
}
static int insert(sqlw *w, const char *table, const colv *c, int nc, long long *rowid, pqdb_error *err, const char *label)
{
    char sql[4096];
    size_t o;
    sqlite3_stmt *st;
    o = (size_t)snprintf(sql, sizeof sql, "INSERT INTO %s (", table);
    for (int i = 0; i < nc && o < sizeof sql; i++)
        o += (size_t)snprintf(sql + o, sizeof sql - o, "%s%s", i ? ", " : "", c[i].name);
    if (o < sizeof sql) o += (size_t)snprintf(sql + o, sizeof sql - o, ") VALUES (");
    for (int i = 0; i < nc && o < sizeof sql; i++)
        o += (size_t)snprintf(sql + o, sizeof sql - o, "%s?", i ? ", " : "");
    if (o < sizeof sql) o += (size_t)snprintf(sql + o, sizeof sql - o, ")");
    if (o >= sizeof sql)
        return refuse(err, "internal", "%s: the insert into %s is too long", label, table);
    if (!(st = prep(w, sql)))
        return sql_refuse(w, err, label);
    for (int i = 0; i < nc; i++)
        bind(st, i + 1, &c[i]);
    if (sqlite3_step(st) != SQLITE_DONE) {
        int rc = sql_refuse(w, err, label);
        sqlite3_reset(st);
        return rc;
    }
    sqlite3_reset(st);
    if (rowid)
        *rowid = sqlite3_last_insert_rowid(w->db);
    return 0;
}
/* one statement with text and integer parameters: 'i' long long, 's' const char *, 'n' NULL */
static int run(sqlw *w, pqdb_error *err, const char *label, const char *sql, const char *types, ...)
{
    sqlite3_stmt *st = prep(w, sql);
    va_list ap;
    int rc;
    if (!st)
        return sql_refuse(w, err, label);
    va_start(ap, types);
    for (int i = 0; types[i]; i++) {
        if (types[i] == 'i') sqlite3_bind_int64(st, i + 1, va_arg(ap, long long));
        else if (types[i] == 's') sqlite3_bind_text(st, i + 1, va_arg(ap, const char *), -1, SQLITE_TRANSIENT);
        else sqlite3_bind_null(st, i + 1);
    }
    va_end(ap);
    rc = sqlite3_step(st);
    if (rc != SQLITE_DONE && rc != SQLITE_ROW) {
        rc = sql_refuse(w, err, label);
        sqlite3_reset(st);
        return rc;
    }
    sqlite3_reset(st);
    return 0;
}
/* the first integer of the first row of a query, *found 0 when there is none */
static int one(sqlw *w, pqdb_error *err, const char *label, long long *out, int *found, const char *sql, const char *types, ...)
{
    sqlite3_stmt *st = prep(w, sql);
    va_list ap;
    int rc;
    *found = 0;
    if (!st)
        return sql_refuse(w, err, label);
    va_start(ap, types);
    for (int i = 0; types[i]; i++) {
        if (types[i] == 'i') sqlite3_bind_int64(st, i + 1, va_arg(ap, long long));
        else sqlite3_bind_text(st, i + 1, va_arg(ap, const char *), -1, SQLITE_TRANSIENT);
    }
    va_end(ap);
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) { *found = 1; *out = sqlite3_column_int64(st, 0); }
    else if (rc != SQLITE_DONE) { rc = sql_refuse(w, err, label); sqlite3_reset(st); return rc; }
    sqlite3_reset(st);
    return 0;
}

/* the keys a row passes its kids: record_id, ord, history_ord, reason_id (_insert_tree's parent) */
typedef struct { long long v[4]; int has[4]; } parent;
static const char *const PKEYS[4] = { "record_id", "ord", "history_ord", "reason_id" };
static int pkey(const char *name)
{
    for (int i = 0; i < 4; i++)
        if (strcmp(PKEYS[i], name) == 0)
            return i;
    return -1;
}

/** A row and its kids, into the layer, linked to the row above.
 * PRE: w an open writer inside its transaction; r a row of a table; up the row above; label names the document.
 * POST: 0 and the row and every kid inserted, or W_REFUSED (a refusal in err, the transaction to roll back). */
static int insert_tree(sqlw *w, row *r, const parent *up, pqdb_error *err, const char *label)
{
    parent me;
    long long rowid;
    const colv *ord;
    OMXC_PRE(w && w->db && r && r->table && up && label);
    me = *up;
    for (const char *const *b = r->by; b && *b; b += 2) {
        int k = pkey(b[1]);
        if (k < 0)
            RET_POST_REFUSAL(refuse(err, "internal", "%s: %s links to no key %s", label, r->table, b[1]));
        if (row_set(r, up->has[k] ? CI(b[0], up->v[k]) : CN(b[0])) != 0)
            RET_POST_REFUSAL(refuse(err, "out-of-memory", "%s: out of memory", label));
    }
    if (insert(w, r->table, r->c, r->nc, &rowid, err, label) != 0)
        RET_POST_REFUSAL(W_REFUSED);
    ord = row_get(r, "ord");
    me.has[1] = ord && ord->t == 'i';
    me.v[1] = me.has[1] ? ord->i : 0;
    if (strcmp(r->table, "record_history") == 0) { me.has[2] = me.has[1]; me.v[2] = me.v[1]; }
    if (strcmp(r->table, "reason") == 0) { me.has[3] = 1; me.v[3] = rowid; }
    for (int i = 0; i < r->kids.n; i++)
        if (insert_tree(w, r->kids.v[i], &me, err, label) != 0)
            RET_POST_REFUSAL(W_REFUSED);
    RET_POST_REFUSAL(0);
}

/** _insert_record: the record row (its own columns, then the key's: set_id, host_class, offer, name, plugin_id, and the
 * marks of its run, depth and under_load) and its tree; *rid the record's id.
 * PRE: w, s (with its record row), set_id and rid are given, and the marks were checked (check_marks) (checked: a
 *      refusal otherwise).
 * POST: 0 and the record and its rows inserted, *rid its id; or W_REFUSED with err filled (checked: nothing else). */
static int insert_record(sqlw *w, rscope *s, long long pid, const colv *set_id, const char *host_class, const char *offer,
                         const char *name, const char *depth, int under_load, long long *rid, pqdb_error *err,
                         const char *label)
{
    row *r;
    parent up = { { 0 }, { 0 } };
    REFUSE_UNLESS_PRE(w && s && s->tab[0] && set_id && rid && depth && (under_load == 0 || under_load == 1), err,
                      "field-type", "%s: the record row or its marks were not given", label ? label : "record");
    r = s->tab[0];
    if (row_set(r, *set_id) != 0 || row_set(r, CS("host_class", host_class)) != 0 || row_set(r, CS("offer", offer)) != 0 ||
        row_set(r, CS("name", name)) != 0 || row_set(r, CI("plugin_id", pid)) != 0 || row_set(r, CS("depth", depth)) != 0 ||
        row_set(r, CI("under_load", under_load)) != 0)
        RET_POST_REFUSAL(refuse(err, "out-of-memory", "%s: out of memory", label));
    if (insert(w, "record", r->c, r->nc, rid, err, label) != 0)
        RET_POST_REFUSAL(W_REFUSED);
    up.v[0] = *rid; up.has[0] = 1;
    for (int i = 0; i < s->kids.n; i++)
        if (insert_tree(w, s->kids.v[i], &up, err, label) != 0)
            RET_POST_REFUSAL(W_REFUSED);
    RET_POST_REFUSAL(0);
}

/* _plugin, then the insert of a new one: *pid the plugin of the key, *had 1 when it was there */
static int plugin_of(sqlw *w, const row *p, long long *pid, int *had, pqdb_error *err, const char *label)
{
    const colv *sha = row_get(p, "sha256"), *fmt = row_get(p, "format"), *uri = row_get(p, "uri");
    if (one(w, err, label, pid, had, "SELECT plugin_id FROM plugin WHERE sha256 = ? AND format = ? AND uri = ?", "sss",
            sha->s, fmt->s, uri->s) != 0)
        return W_REFUSED;
    if (*had)
        return 0;
    return insert(w, "plugin", p->c, p->nc, pid, err, label);
}

/* _words: the domains the words were checked against, and the items of each word column, sorted */
typedef struct { const char *tbl, *col, *dom, *item; } wrow;
static int wrow_cmp(const void *a, const void *b)
{
    const wrow *x = a, *y = b;
    int c;
    if ((c = strcmp(x->tbl, y->tbl))) return c;
    if ((c = strcmp(x->col, y->col))) return c;
    if ((c = strcmp(x->dom, y->dom))) return c;
    return strcmp(x->item, y->item);
}
static int dom_cmp(const void *a, const void *b)
{
    return strcmp(DOMAINS[*(const int *)a], DOMAINS[*(const int *)b]);
}
/** The words of the store: the domains the words were checked against, and the items of each word column, sorted.
 * PRE: w an open writer inside its transaction; c a checker whose columns are resolved; label names the document.
 * POST: 0 and store_domain holds the NDOMAINS domains and word_check each distinct item of each column once, or
 *       W_REFUSED (a refusal in err). */
static int write_words(sqlw *w, const checker *c, pqdb_error *err, const char *label)
{
    int order[NDOMAINS], n = 0, rc = 0;
    wrow *all;
    OMXC_PRE(w && w->db && c && label);
    if (run(w, err, label, "DELETE FROM word_check", "") != 0 || run(w, err, label, "DELETE FROM store_domain", "") != 0)
        RET_POST_REFUSAL(W_REFUSED);
    for (int i = 0; i < NDOMAINS; i++)
        order[i] = i;
    qsort(order, NDOMAINS, sizeof *order, dom_cmp);
    for (int i = 0; i < NDOMAINS; i++)
        if (run(w, err, label, "INSERT INTO store_domain (domain, version) VALUES (?, ?)", "ss", DOMAINS[order[i]],
                omx_domain_version(c->d[order[i]])) != 0)
            RET_POST_REFUSAL(W_REFUSED);
    for (int i = 0; i < NWORDS; i++)
        n += c->set[i].n;
    if (!(all = malloc((size_t)n * sizeof *all)))
        RET_POST_REFUSAL(refuse(err, "out-of-memory", "out of memory"));
    n = 0;
    for (int i = 0; i < NWORDS; i++)
        for (int k = 0; k < c->set[i].n; k++)
            all[n++] = (wrow){ WORDS[i].table, WORDS[i].col, c->set[i].it[k].dom, c->set[i].it[k].item };
    qsort(all, (size_t)n, sizeof *all, wrow_cmp);
    for (int i = 0; i < n && rc == 0; i++) {
        if (i && wrow_cmp(&all[i - 1], &all[i]) == 0)
            continue;
        rc = run(w, err, label, "INSERT INTO word_check (tbl, col, domain, item) VALUES (?, ?, ?, ?)", "ssss",
                 all[i].tbl, all[i].col, all[i].dom, all[i].item);
    }
    free(all);
    RET_POST_REFUSAL(rc);
}

/* ===================================================================================================================
 * Layers
 * =================================================================================================================== */
static locale_t c_locale;
static pthread_once_t c_locale_once = PTHREAD_ONCE_INIT;
static void make_c_locale(void) { c_locale = newlocale(LC_ALL_MASK, "C", (locale_t)0); }

/* a whole document of `text` (one value, whitespace around it): 0, or a refusal file-unreadable naming `what` */
static int parse_one(const char *text, size_t len, jv *out, const char *what, pqdb_error *err)
{
    jparse j = { text, text + len, text, "" };
    locale_t old;
    int rc;
    memset(out, 0, sizeof *out);
    pthread_once(&c_locale_once, make_c_locale);
    if (!c_locale)
        return refuse(err, "out-of-memory", "cannot make the C locale");
    old = uselocale(c_locale);    /* strtod reads a decimal point whatever the program's locale */
    if (len >= 3 && memcmp(text, "\xEF\xBB\xBF", 3) == 0) { rc = -1; snprintf(j.why, sizeof j.why, "Unexpected UTF-8 BOM"); }
    else {
        rc = jvalue(&j, out, 0);
        if (rc == 0) {
            jws(&j);
            if (j.p != j.end) { rc = jerr(&j, "Extra data"); jfree(out); }
        }
    }
    uselocale(old);
    if (rc != 0) {
        jfree(out);
        return refuse(err, "file-unreadable", "%s: %s", what, j.why);
    }
    return 0;
}

/** The layer file of a scope, or `layer` when given.
 * PRE: out has room for n >= 1 bytes. A scope that is neither user nor system is a refusal, below, not a broken PRE.
 * POST: 0 and out holds the NUL-terminated path (layer itself when given), or W_REFUSED (scope-unknown, file-name,
 *       not-a-store). */
static int layer_of(pqdb_scope scope, const char *layer, char *out, size_t n, pqdb_error *err)
{
    OMXC_PRE(out && n >= 1);
    if (scope != PQDB_SCOPE_USER && scope != PQDB_SCOPE_SYSTEM)
        RET_POST_REFUSAL(refuse(err, "scope-unknown", "%d is not a scope: user or system", (int)scope));
    if (layer) {
        if (snprintf(out, n, "%s", layer) >= (int)n)
            RET_POST_REFUSAL(refuse(err, "file-name", "%s: the path is too long", layer));
        OMXC_POST(memchr(out, 0, n) != NULL);
        RET_POST_REFUSAL(0);
    }
    if (pqdbi_scope_layer(scope, out, n) != 0)
        RET_POST_REFUSAL(refuse(err, "not-a-store", "no home directory in the password database for the effective user"));
    OMXC_POST(memchr(out, 0, n) != NULL);
    RET_POST_REFUSAL(0);
}

static int user_version(sqlite3 *db, int *v)
{
    sqlite3_stmt *st;
    int rc = sqlite3_prepare_v2(db, "PRAGMA user_version", -1, &st, NULL);
    if (rc != SQLITE_OK) return rc;
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) { *v = sqlite3_column_int(st, 0); rc = SQLITE_OK; }
    sqlite3_finalize(st);
    return rc == SQLITE_DONE ? SQLITE_OK : rc;
}

/** The refusal of a layer that cannot be opened, and its handle closed: another program's lock by its name, anything else
 * not-a-store.
 * PRE: w->db is the handle whose last call failed, or NULL (no memory for one); no statement is open on it; path names the
 *      layer's file (w and path checked).
 * POST: W_REFUSED with err filled, and w holds nothing (checked). */
static int open_refuse(sqlw *w, const char *path, pqdb_error *err)
{
    int rc;
    OMXC_PRE(w && path);
    rc = w->db ? sql_refuse_as(w, err, "not-a-store", path) : refuse(err, "not-a-store", "%s: out of memory", path);
    sqlw_close(w);
    OMXC_POST(!w->db);
    RET_POST_REFUSAL(rc);
}

/** The writer's name for a migration the reader refused (`me`, pqdbi_migrate_user), as the module's migrate names it:
 * a layer another program holds and a backup that cannot be written keep the reader's name, a word no item holds is
 * migration-word-unknown (section 3.6), and anything else is schema-other.
 * PRE: me is such a refusal: it has its name (checked).
 * POST: W_REFUSED, err filled with the reader's words (checked: the status). */
static int migration_refuse(pqdb_error *err, const pqdb_error *me)
{
    const char *name = "schema-other";
    OMXC_PRE(me && me->code);
    if (strcmp(me->code, "qualification-db.busy") == 0)
        name = "qualification-db.busy";
    else if (strcmp(me->code, "qualification-db.unreadable") == 0)
        name = "qualification-db.unreadable";
    else if (strcmp(me->code, "qualification-db.word-unknown") == 0)
        name = "migration-word-unknown";
    RET_POST_REFUSAL(refuse(err, name, "%s", me->message));
}

/** _open_layer: an existing layer opened to be written, foreign keys on, and checked: a store of this version (an older
 * user layer is migrated first, as the reader migrates it), the layer `want_user` says (1 a user layer; 0 a base being
 * built, at user_version 0 or this one). Another program that holds the layer is waited for, BUSY_MS and no longer.
 * PRE: path names the layer's file and w is the caller's (checked).
 * POST: 0 and w->db the open layer with no transaction on it (checked), or W_REFUSED (a refusal in err: checked) and w
 *       holds nothing. */
static int open_layer(const char *path, int want_user, const char *cdir, sqlw *w, pqdb_error *err)
{
    int v = 0, layer = -1, again = 0, rc;
    sqlite3_stmt *st;
    OMXC_PRE(path && *path && w);
    for (;;) {
        memset(w, 0, sizeof *w);
        if (sqlite3_open_v2(path, &w->db, SQLITE_OPEN_READWRITE, NULL) != SQLITE_OK)
            RET_POST_REFUSAL(open_refuse(w, path, err));
        sqlite3_busy_timeout(w->db, BUSY_MS);
        if (sqlite3_exec(w->db, "PRAGMA foreign_keys = ON", NULL, NULL, NULL) != SQLITE_OK || user_version(w->db, &v) != SQLITE_OK)
            RET_POST_REFUSAL(open_refuse(w, path, err));
        if (!want_user && (v == 0 || v == PQDB_SCHEMA_VERSION))
            break;
        if (v == 0) {
            sqlw_close(w);
            RET_POST_REFUSAL(refuse(err, "not-a-store", "%s: user_version 0: not a qualification store", path));
        }
        if (want_user && v < PQDB_SCHEMA_VERSION && !again) {
            pqdb_error me;
            sqlw_close(w);
            if (pqdbi_migrate_user(path, v, cdir, BUSY_MS, &me) != 0)
                RET_POST_REFUSAL(migration_refuse(err, &me));
            again = 1;
            continue;
        }
        if (v != PQDB_SCHEMA_VERSION) {
            sqlw_close(w);
            RET_POST_REFUSAL(refuse(err, "schema-other", "%s: user_version %d, this writer writes %d", path, v, PQDB_SCHEMA_VERSION));
        }
        break;
    }
    if (sqlite3_prepare_v2(w->db, "SELECT user_layer FROM store_info", -1, &st, NULL) != SQLITE_OK)
        RET_POST_REFUSAL(open_refuse(w, path, err));
    if ((rc = sqlite3_step(st)) == SQLITE_ROW)
        layer = sqlite3_column_int(st, 0);
    sqlite3_finalize(st);       /* a failed step's error stays the handle's */
    if (rc != SQLITE_ROW && rc != SQLITE_DONE)
        RET_POST_REFUSAL(open_refuse(w, path, err));
    if (want_user && layer != 1) {
        sqlw_close(w);
        RET_POST_REFUSAL(refuse(err, "not-a-user-layer", "%s: store_info does not say a user layer", path));
    }
    if (!want_user && layer != 0) {
        sqlw_close(w);
        RET_POST_REFUSAL(refuse(err, "not-a-base", "%s: store_info does not say a base", path));
    }
    OMXC_POST(w->db && sqlite3_get_autocommit(w->db));
    RET_POST_REFUSAL(0);
}

typedef int (*writefn)(sqlw *w, void *ctx, pqdb_error *err);

/** One write into a layer that is there, in one transaction: the layer opened (an older one migrated first) and written
 * under BEGIN IMMEDIATE. A program that holds the layer is waited for, BUSY_MS and no longer (qualification-db.busy).
 * PRE: path names the layer's file; fn writes through the connection it is given only (path and fn checked).
 * POST: 0 and the write is in the layer, or W_REFUSED (a refusal in err) and the layer as it was; no transaction is left
 *       open (checked). */
static int in_existing(const char *path, const char *cdir, writefn fn, void *ctx, pqdb_error *err)
{
    sqlw w;
    int rc;
    OMXC_PRE(path && *path && fn);
    if ((rc = open_layer(path, 1, cdir, &w, err)) != 0)
        RET_POST_REFUSAL(rc);
    if (sqlite3_exec(w.db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK) {
        rc = sql_refuse(&w, err, path);
        sqlw_close(&w);
        RET_POST_REFUSAL(rc);
    }
    rc = fn(&w, ctx, err);
    if (rc == 0 && sqlite3_exec(w.db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK)
        rc = sql_refuse(&w, err, path);
    if (rc != 0)
        sqlite3_exec(w.db, "ROLLBACK", NULL, NULL, NULL);
    OMXC_POST(sqlite3_get_autocommit(w.db));
    sqlw_close(&w);
    RET_POST_REFUSAL(rc);
}

#define PLACED_MEANWHILE 1    /* in_new: another writer placed a layer first */

/** One write into a layer that is not there yet: the layer made from the DDL in a temporary file beside `path`, with the
 * write in it and its user_version set, and then given the name `path` by link(), which takes no name that is there: a
 * layer another writer placed meanwhile holds that writer's records and is never replaced. When the name is still free
 * (a file system without hard links) the file is renamed.
 * PRE: path names the layer's file; fn writes through the connection it is given only (path and fn checked).
 * POST: 0 and the new layer at `path` holds the write; PLACED_MEANWHILE and `path` is another writer's layer, without the
 *       write; or W_REFUSED (a refusal in err) and no layer made. One of the three (checked). No temporary file is left;
 *       `rmdir_made`: a directory this call made is removed again on a refusal (put's rule). */
static int in_new(const char *path, writefn fn, void *ctx, int rmdir_made, pqdb_error *err)
{
    sqlw w;
    struct stat st;
    char dir[4096], tmp[4200], journal[4300];
    int rc, made = 0, fd;
    OMXC_PRE(path && *path && fn);
    /* the directory of the file, made absolute as os.path.abspath makes it */
    {
        const char *slash = strrchr(path, '/');
        if (path[0] != '/') {
            char cwd[2048];
            if (!getcwd(cwd, sizeof cwd))
                RET_POST_REFUSAL(refuse(err, "file-name", "%s: the working directory cannot be read: %s", path, strerror(errno)));
            if (slash) snprintf(dir, sizeof dir, "%s/%.*s", cwd, (int)(slash - path), path);
            else snprintf(dir, sizeof dir, "%s", cwd);
        } else {
            snprintf(dir, sizeof dir, "%.*s", slash == path ? 1 : (int)(slash - path), path);
        }
    }
    if (stat(dir, &st) != 0) {
        /* os.makedirs: every missing level */
        char p[4096];
        made = 1;
        snprintf(p, sizeof p, "%s", dir);
        for (char *c = p + 1; ; c++) {
            if (*c == '/' || !*c) {
                char keep = *c;
                *c = 0;
                if (mkdir(p, 0777) != 0 && errno != EEXIST)
                    RET_POST_REFUSAL(refuse(err, "file-unwritable", "%s: %s", p, strerror(errno)));
                *c = keep;
                if (!keep) break;
            }
        }
    }
    snprintf(tmp, sizeof tmp, "%s/.qualification-XXXXXX.tmp", dir);
    if ((fd = mkstemps(tmp, 4)) < 0) {
        rc = refuse(err, "file-unwritable", "%s: %s", dir, strerror(errno));
        goto undo_dir;
    }
    close(fd);
    unlink(tmp);
    snprintf(journal, sizeof journal, "%s-journal", tmp);
    memset(&w, 0, sizeof w);
    if (sqlite3_open_v2(tmp, &w.db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE, NULL) != SQLITE_OK) {
        rc = refuse(err, "file-unwritable", "%s: %s", tmp, w.db ? sqlite3_errmsg(w.db) : "out of memory");
        goto undo;
    }
    if (sqlite3_exec(w.db, "PRAGMA page_size = 4096", NULL, NULL, NULL) != SQLITE_OK ||
        sqlite3_exec(w.db, "PRAGMA journal_mode = DELETE", NULL, NULL, NULL) != SQLITE_OK ||
        sqlite3_exec(w.db, "PRAGMA foreign_keys = ON", NULL, NULL, NULL) != SQLITE_OK ||
        sqlite3_exec(w.db, pqdbi_ddl(), NULL, NULL, NULL) != SQLITE_OK ||
        sqlite3_exec(w.db, "BEGIN", NULL, NULL, NULL) != SQLITE_OK) {
        rc = refuse(err, "schema-refused", "%s: the DDL: %s", tmp, sqlite3_errmsg(w.db));
        goto undo;
    }
    if ((rc = run(&w, err, path, "INSERT INTO store_info (one, user_layer, record_schema, built_from) VALUES (1, 1, ?, NULL)", "s",
                  RECORD_SCHEMA)) != 0 || (rc = fn(&w, ctx, err)) != 0)
        goto undo;
    if (sqlite3_exec(w.db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
        rc = sql_refuse(&w, err, path);
        goto undo;
    }
    {
        char pragma[64];
        snprintf(pragma, sizeof pragma, "PRAGMA user_version = %d", PQDB_SCHEMA_VERSION);
        if (sqlite3_exec(w.db, pragma, NULL, NULL, NULL) != SQLITE_OK) {
            rc = sql_refuse(&w, err, path);
            goto undo;
        }
    }
    sqlw_close(&w);
    if (link(tmp, path) == 0)
        rc = 0;
    else if (stat(path, &st) == 0)
        rc = PLACED_MEANWHILE;
    else if (rename(tmp, path) == 0)
        rc = 0;
    else
        rc = refuse(err, "file-unwritable", "%s: %s", path, strerror(errno));
undo:
    sqlw_close(&w);
    unlink(tmp);
    unlink(journal);
undo_dir:
    if (rc == W_REFUSED && made && rmdir_made)
        rmdir(dir);
    OMXC_POST(rc == 0 || rc == PLACED_MEANWHILE || rc == W_REFUSED);
    return rc;
}

/** One write in the scope's layer, in one transaction: into the layer that is there (in_existing), into a new one when
 * there is none (in_new), and into the one another writer placed while this one was making its own. A refusal writes
 * nothing, not even the file.
 * PRE: path names the layer's file; fn writes through the connection it is given only, and writes the same when it is
 *      called a second time, for another layer (path and fn checked).
 * POST: 0 and the layer at `path` holds the write beside all it held, or W_REFUSED (a refusal in err: checked) and `path`
 *       as it was. */
static int in_layer(const char *path, const char *cdir, writefn fn, void *ctx, int rmdir_made, pqdb_error *err)
{
    struct stat st;
    int rc = PLACED_MEANWHILE;
    OMXC_PRE(path && *path && fn);
    if (stat(path, &st) != 0)
        rc = in_new(path, fn, ctx, rmdir_made, err);
    if (rc == PLACED_MEANWHILE)
        rc = in_existing(path, cdir, fn, ctx, err);
    RET_POST_REFUSAL(rc);
}

/* ===================================================================================================================
 * put
 * =================================================================================================================== */
typedef struct { const checker *ck; rscope *rows; const char *offer, *host_class, *name, *depth; int under_load; } put_ctx;

/** The marks of a run (section 3.11), as a put and a set's put take them: `depth` a word of QUALIFICATION_DEPTHS, and
 * `under_load` 0 or 1.
 * PRE: ck and em are given (checked: a refusal otherwise).
 * POST: 0 when both are good; or a refusal by name, word-unknown (no depth, or no word of its item) or field-type (an
 *       under_load that is not 0 or 1), with em->err filled (checked: 0 or W_REFUSED). */
static int check_marks(const checker *ck, emitter *em, const char *depth, int under_load)
{
    char d[1024];
    int wd;
    REFUSE_UNLESS_PRE(ck && em, em ? em->err : NULL, "internal", "the marks were checked with no checker");
    wd = col_index("record", "depth");
    if (!depth || wd < 0 || !word_ok(ck, wd, depth))
        RET_POST_REFUSAL(em_refuse(em, "word-unknown", "depth", "'%s' is no word of %s", depth ? depth : "None",
                                   wd < 0 ? "QUALIFICATION_DEPTHS" : describe(ck, wd, d, sizeof d)));
    if (under_load != 0 && under_load != 1)
        RET_POST_REFUSAL(em_refuse(em, "field-type", "under_load", "%d is not 0 or 1", under_load));
    RET_POST_REFUSAL(0);
}

/** The writes of a put, inside the layer's transaction: the words, the plugin, the record and its tree, one claim per cell.
 * PRE: w an open writer inside its transaction; vctx a put_ctx whose rows hold the record and plugin rows (the plugin's
 *      format and uri set, as parse_record leaves them).
 * POST: 0 and the plugin's earlier record of the key replaced whole, or W_REFUSED (a refusal in err: the caller rolls back). */
static int put_write(sqlw *w, void *vctx, pqdb_error *err)
{
    put_ctx *c = vctx;
    row *p;
    long long pid, rid;
    int had;
    colv nullset = CN("set_id");
    const colv *fmt, *uri;
    OMXC_PRE(w && w->db && c && c->ck && c->rows && c->rows->ntab >= 2 && c->offer && c->host_class && c->name);
    p = c->rows->tab[1];
    fmt = row_get(p, "format");
    uri = row_get(p, "uri");
    OMXC_PRE(fmt && uri && fmt->s && uri->s);
    if (write_words(w, c->ck, err, "record") != 0)
        RET_POST_REFUSAL(W_REFUSED);
    /* a record with figures takes the place of the plugin's figure-less ones (spec section 6.0) */
    if (run(w, err, "record", "DELETE FROM no_figures WHERE format = ? AND uri = ?", "ss", fmt->s, uri->s) != 0)
        RET_POST_REFUSAL(W_REFUSED);
    if (plugin_of(w, p, &pid, &had, err, "record") != 0)
        RET_POST_REFUSAL(W_REFUSED);
    if (had && run(w, err, "record", "DELETE FROM record WHERE plugin_id = ? AND offer = ? AND host_class = ?", "iss",
                   pid, c->offer, c->host_class) != 0)
        RET_POST_REFUSAL(W_REFUSED);
    if (insert_record(w, c->rows, pid, &nullset, c->host_class, c->offer, c->name, c->depth, c->under_load, &rid, err, "record") != 0)
        RET_POST_REFUSAL(W_REFUSED);
    for (int i = 0; i < c->rows->kids.n; i++) {
        row *k = c->rows->kids.v[i];
        if (strcmp(k->table, "cell") != 0)
            continue;
        if (run(w, err, "record", "INSERT INTO claim (record_id, plugin_id, offer, host_class, rate, quantum) VALUES (?, ?, ?, ?, ?, ?)",
                "iissii", rid, pid, c->offer, c->host_class, row_get(k, "rate")->i, row_get(k, "quantum")->i) != 0)
            RET_POST_REFUSAL(W_REFUSED);
    }
    RET_POST_REFUSAL(0);
}

static void scope_free(rscope *s)
{
    for (int i = 0; i < s->ntab; i++)
        row_free(s->tab[i]);
    rows_free(&s->kids);
    memset(s, 0, sizeof *s);
}

/** One record into the user or system layer of a scope, in one transaction (the module's put, section 6.1), with the
 * marks of the run that measured it (section 3.11).
 *
 * PRE: record is one JSON document (none is the refusal field-type, checked); offer and host_class are words of
 *      QUALIFICATION_OFFERS and HOST_CLASSES (any other is the refusal word-unknown); depth is a word of
 *      QUALIFICATION_DEPTHS (any other is the refusal word-unknown) and under_load 0 or 1 (any other is the refusal
 *      field-type); a scope other than user and system is the refusal scope-unknown.
 * POST: 0 and the layer's record of the same shadow key replaced whole, with its marks, or a refusal and nothing written;
 *       the status is never above 0 and a refusal of the writer names itself in err->code (checked). */
int pqdb_put(pqdb_scope scope, const char *layer, const char *contract_dir, const char *record, const char *offer,
             const char *host_class, const char *depth, int under_load, pqdb_error *err)
{
    char path[4096], d[1024], suffix[512];
    checker ck;
    jv rec;
    rscope rows = { { NULL }, 0, { 0 } };
    emitter em;
    put_ctx ctx;
    const char *pf;
    size_t pl, sl;
    int rc, wo, wh;
    REFUSE_UNLESS_PRE(record != NULL, err, "field-type", "record: no record was given");
    /* the document first, as the module's command reads standard input before it opens anything */
    if ((rc = parse_one(record, strlen(record), &rec, "standard input", err)) != 0)
        RET_POST_STATUS(rc, err);
    if ((rc = layer_of(scope, layer, path, sizeof path, err)) != 0 || (rc = checker_open(contract_dir, &ck, err)) != 0) {
        jfree(&rec);
        RET_POST_STATUS(rc, err);
    }
    em = (emitter){ &ck, "record", err, 0 };
    wo = col_index("record", "offer");
    wh = col_index("record", "host_class");
    if (!offer || !word_ok(&ck, wo, offer)) {
        rc = em_refuse(&em, "word-unknown", "offer", "'%s' is no word of %s", offer ? offer : "None", describe(&ck, wo, d, sizeof d));
        goto out;
    }
    if (!host_class || !word_ok(&ck, wh, host_class)) {
        rc = em_refuse(&em, "word-unknown", "host_class", "'%s' is no word of %s", host_class ? host_class : "None",
                       describe(&ck, wh, d, sizeof d));
        goto out;
    }
    if ((rc = check_marks(&ck, &em, depth, under_load)) != 0)
        goto out;
    if (rec.t != 'o') {
        rc = em_refuse(&em, "field-type", "", "expected an object");
        goto out;
    }
    if (!(rows.tab[0] = row_new("record", NULL)) || !(rows.tab[1] = row_new("plugin", NULL))) {
        rc = em_oom(&em);
        goto out;
    }
    rows.ntab = 2;
    if ((rc = parse_record(&em, &rec, &rows)) != 0)
        goto out;
    pf = row_get(rows.tab[0], "probe_file")->s;
    snprintf(suffix, sizeof suffix, ".%s.probe.json", offer);
    pl = strlen(pf); sl = strlen(suffix);
    if (strchr(pf, '/') || pl < sl || strcmp(pf + pl - sl, suffix) != 0 || pl == sl) {
        rc = em_refuse(&em, "file-name", "probe.file", "'%s': the name is <name>%s", pf, suffix);
        goto out;
    }
    {
        char *name = strndup(pf, pl - sl);
        if (!name) { rc = em_oom(&em); goto out; }
        ctx = (put_ctx){ &ck, &rows, offer, host_class, name, depth, under_load };
        rc = in_layer(path, contract_dir, put_write, &ctx, 1, err);
        free(name);
    }
out:
    scope_free(&rows);
    jfree(&rec);
    checker_close(&ck);
    RET_POST_STATUS(rc, err);
}

/* ===================================================================================================================
 * no-figures
 * =================================================================================================================== */
typedef struct { const checker *ck; const char *format, *uri, *host, *reason, *at; int n; const char *const *path, *const *sha; } nf_ctx;

/** The writes of a no-figures record, inside the layer's transaction: the words, the record, its files.
 * PRE: w an open writer inside its transaction; vctx an nf_ctx whose format, uri, host, reason and at are given, and whose
 *      n files have a path and a sha256 each.
 * POST: 0 and the plugin's earlier one of that host replaced by this one with its n files, or W_REFUSED (a refusal in
 *       err: the caller rolls back). */
static int nf_write(sqlw *w, void *vctx, pqdb_error *err)
{
    nf_ctx *c = vctx;
    long long nf;
    OMXC_PRE(w && w->db && c && c->ck && c->format && c->uri && c->host && c->reason && c->at && c->n >= 0 &&
             (c->n == 0 || (c->path && c->sha)));
    if (write_words(w, c->ck, err, "no_figures") != 0)
        RET_POST_REFUSAL(W_REFUSED);
    if (run(w, err, "no_figures", "DELETE FROM no_figures WHERE format = ? AND uri = ? AND host = ?", "sss", c->format, c->uri, c->host) != 0)
        RET_POST_REFUSAL(W_REFUSED);
    {
        colv cols[5] = { CS("format", c->format), CS("uri", c->uri), CS("host", c->host), CS("reason", c->reason), CS("at", c->at) };
        if (insert(w, "no_figures", cols, 5, &nf, err, "no_figures") != 0)
            RET_POST_REFUSAL(W_REFUSED);
    }
    for (int i = 0; i < c->n; i++)
        if (run(w, err, "no_figures", "INSERT INTO no_figures_file (nf_id, ord, path, sha256, scheme) VALUES (?, ?, ?, ?, ?)", "iisss",
                nf, (long long)i, c->path[i], c->sha[i], FILE_SCHEME_WHOLE) != 0)
            RET_POST_REFUSAL(W_REFUSED);
    RET_POST_REFUSAL(0);
}

/** A quick check that ran and ended with no figures, into the layer of a scope (the module's put_no_figures, section 6.0).
 *
 * PRE: reason is a word of QUALIFICATION_NO_FIGURES_REASONS; format and host words of their items; n >= 1 files, path and
 *      sha256 each n strings, in byte order of the path; at the time it ended (NULL: now, UTC). A file list not given
 *      (n > 0 with no path or sha256) is the refusal field-type, checked; any other breach is a named refusal too.
 * POST: 0 and the plugin's earlier one of that host replaced, or a refusal and nothing written; the status is never above
 *       0 and a refusal of the writer names itself in err->code (checked). */
int pqdb_put_no_figures(pqdb_scope scope, const char *layer, const char *contract_dir, const char *format, const char *uri,
                        const char *host, const char *reason, int n, const char *const *path, const char *const *sha256,
                        const char *at, pqdb_error *err)
{
    char lpath[4096], d[1024], now[32];
    checker ck;
    nf_ctx ctx;
    int rc, w;
    REFUSE_UNLESS_PRE(n >= 0 && (n == 0 || (path && sha256)), err, "field-type", "no_figures: the file list is not given");
    if ((rc = layer_of(scope, layer, lpath, sizeof lpath, err)) != 0)
        RET_POST_STATUS(rc, err);
    if ((rc = checker_open(contract_dir, &ck, err)) != 0)
        RET_POST_STATUS(rc, err);
    if (!reason || !*reason) {
        rc = refuse(err, "no-figures-reason", "a record with no figures names the reason its check ended with: none was given");
        goto out;
    }
    w = col_index("no_figures", "reason");
    if (!word_ok(&ck, w, reason)) {
        rc = refuse(err, "no-figures-reason", "'%s' is no word of %s", reason, describe(&ck, w, d, sizeof d));
        goto out;
    }
    {
        const char *cols[2] = { "format", "host" }, *vals[2] = { format, host };
        for (int i = 0; i < 2; i++) {
            w = col_index("no_figures", cols[i]);
            if (!vals[i] || !word_ok(&ck, w, vals[i])) {
                rc = refuse(err, "word-unknown", "no_figures.%s: '%s' is no word of %s", cols[i], vals[i] ? vals[i] : "None",
                            describe(&ck, w, d, sizeof d));
                goto out;
            }
        }
    }
    for (int i = 0; i < n; i++)
        if (!path[i] || !sha256[i]) {
            rc = refuse(err, "field-type", "no_figures: file %d has no path or no sha256", i);
            goto out;
        }
    {
        int sorted = 1;
        for (int i = 1; i < n; i++)
            if (strcmp(path[i - 1], path[i]) > 0)
                sorted = 0;
        if (!n || !sorted) {
            rc = refuse(err, n ? "files-unordered" : "files-empty", "the files of a record with no figures, in byte order of the path");
            goto out;
        }
    }
    if (!uri) {
        rc = refuse(err, "field-type", "no_figures: no uri was given");
        goto out;
    }
    if (!at) {
        time_t t = time(NULL);
        struct tm tm;
        gmtime_r(&t, &tm);
        strftime(now, sizeof now, "%Y-%m-%dT%H:%M:%SZ", &tm);
        at = now;
    }
    ctx = (nf_ctx){ &ck, format, uri, host, reason, at, n, path, sha256 };
    rc = in_layer(lpath, contract_dir, nf_write, &ctx, 0, err);
out:
    checker_close(&ck);
    RET_POST_STATUS(rc, err);
}

/* ===================================================================================================================
 * delete
 * =================================================================================================================== */
typedef struct { const char *layer, *sha256, *format, *uri, *offer, *host_class; } del_ctx;

/** The writes of a delete, inside the layer's transaction: the record of the key, and its plugin's row when that was the
 * plugin's last record.
 * PRE: w an open writer inside its transaction; vctx a del_ctx whose six strings are given (checked).
 * POST: 0 and no record of the key in the layer, or W_REFUSED (a refusal in err: the caller rolls back) (checked). */
static int del_write(sqlw *w, void *vctx, pqdb_error *err)
{
    const del_ctx *c = vctx;
    long long pid, any;
    int rc, found;
    OMXC_PRE(w && w->db && c && c->layer && c->sha256 && c->format && c->uri && c->offer && c->host_class);
    rc = one(w, err, c->layer, &pid, &found, "SELECT plugin_id FROM plugin WHERE sha256 = ? AND format = ? AND uri = ?", "sss",
             c->sha256, c->format, c->uri);
    if (rc == 0 && found) {
        rc = run(w, err, c->layer, "DELETE FROM record WHERE plugin_id = ? AND offer = ? AND host_class = ?", "iss", pid,
                 c->offer, c->host_class);
        if (rc == 0)
            rc = one(w, err, c->layer, &any, &found, "SELECT 1 FROM record WHERE plugin_id = ? LIMIT 1", "i", pid);
        if (rc == 0 && !found)
            rc = run(w, err, c->layer, "DELETE FROM plugin WHERE plugin_id = ?", "i", pid);
    }
    RET_POST_REFUSAL(rc);
}

/** The layer's record of a shadow key, in one transaction (the module's delete). A key the layer does not hold, and a
 * layer that is not there, are no error and change nothing.
 *
 * PRE: sha256 is 64 lower-case hex digits; format, uri, offer and host_class are given (a breach is the refusal
 *      field-type, checked).
 * POST: 0 and no record of the key in the layer (its plugin row gone with its last record), or a refusal and nothing
 *       changed; the status is never above 0 and a refusal of the writer names itself in err->code (checked). */
int pqdb_delete(pqdb_scope scope, const char *layer, const char *contract_dir, const char *sha256, const char *format,
                const char *uri, const char *offer, const char *host_class, pqdb_error *err)
{
    char path[4096];
    struct stat st;
    del_ctx ctx;
    int rc, hex = sha256 && strlen(sha256) == 64;
    for (int i = 0; hex && i < 64; i++)
        if (!((sha256[i] >= '0' && sha256[i] <= '9') || (sha256[i] >= 'a' && sha256[i] <= 'f')))
            hex = 0;
    REFUSE_UNLESS_PRE(hex, err, "field-type", "--sha256: '%s' is not 64 lower-case hex digits", sha256 ? sha256 : "None");
    REFUSE_UNLESS_PRE(format && uri && offer && host_class, err, "field-type", "delete: the key is not given whole");
    if ((rc = layer_of(scope, layer, path, sizeof path, err)) != 0)
        RET_POST_STATUS(rc, err);
    if (stat(path, &st) != 0)
        RET_POST_STATUS(0, err);
    if (contract_dir) {   /* the module reads the domains of a contract directory it is given, for the migration */
        checker ck;
        if ((rc = checker_open(contract_dir, &ck, err)) != 0)
            RET_POST_STATUS(rc, err);
        checker_close(&ck);
    }
    ctx = (del_ctx){ path, sha256, format, uri, offer, host_class };
    rc = in_existing(path, contract_dir, del_write, &ctx, err);
    RET_POST_STATUS(rc, err);
}

/* ===================================================================================================================
 * The records of one set into a base being built (tools/records-db.py)
 * =================================================================================================================== */
/** BUILD ONLY: the records of one set into a base being built (tools/records-db.py builds the base through this), in one
 * transaction: each record as the base holds it, under the set (host_class, set name), its offer and name the ones its
 * file name gives (<name>.<offer>.qualification.json), the plugin row of a key shared. No record is replaced, no claim
 * written (the builder settles the claims between sets), and the words of the store (store_domain, word_check) are the
 * builder's. A refusal names the record as <class>/<set>/<file name>, sets *refused_at to its index and writes nothing
 * of the set.
 *
 * PRE: base is a base file made from the DDL (store_info.user_layer 0, user_version 0 or PQDB_SCHEMA_VERSION) that holds
 *      the set; n >= 0 records, names and offers, each n strings; depth is a word of QUALIFICATION_DEPTHS and under_load 0
 *      or 1, the marks of every record of the call (each checked, refused by name).
 * POST: 0 and the n records in the base in their order, each with the marks, or a refusal and the base as it was; the
 *       status is never above 0 and a refusal of the writer names itself in err->code (checked). */
int pqdb_put_base(const char *base, const char *set_class, const char *set_name, const char *contract_dir, int n,
                  const char *const *records, const char *const *names, const char *const *offers, const char *depth,
                  int under_load, int *refused_at, pqdb_error *err)
{
    checker ck;
    sqlw w;
    long long sid;
    int rc, found, wo;
    char label[1024], d[1024];
    colv set_id;
    if (refused_at)
        *refused_at = -1;
    REFUSE_UNLESS_PRE(base && set_class && set_name, err, "field-type", "put-base: no base or no set was given");
    REFUSE_UNLESS_PRE(n >= 0 && (n == 0 || (records && names && offers)), err, "field-type", "put-base: the records are not given");
    if ((rc = checker_open(contract_dir, &ck, err)) != 0)
        RET_POST_STATUS(rc, err);
    snprintf(label, sizeof label, "%s/%s", set_class, set_name);
    {
        emitter mk = { &ck, label, err, 0 };
        if ((rc = check_marks(&ck, &mk, depth, under_load)) != 0) {
            checker_close(&ck);
            RET_POST_STATUS(rc, err);
        }
    }
    if ((rc = open_layer(base, 0, contract_dir, &w, err)) != 0) {
        checker_close(&ck);
        RET_POST_STATUS(rc, err);
    }
    if ((rc = one(&w, err, base, &sid, &found, "SELECT set_id FROM record_set WHERE host_class = ? AND name = ?", "ss",
                  set_class, set_name)) != 0)
        goto out;
    if (!found) {
        rc = refuse(err, "set-absent", "%s: the base holds no set %s/%s", base, set_class, set_name);
        goto out;
    }
    set_id = CI("set_id", sid);
    wo = col_index("record", "offer");
    if (sqlite3_exec(w.db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK) {
        rc = sql_refuse(&w, err, base);
        goto out;
    }
    for (int i = 0; i < n && rc == 0; i++) {
        jv rec;
        rscope rows = { { NULL }, 0, { 0 } };
        emitter em;
        long long pid, rid;
        int had;
        snprintf(label, sizeof label, "%s/%s/%s.%s.qualification.json", set_class, set_name, names[i] ? names[i] : "",
                 offers[i] ? offers[i] : "");
        em = (emitter){ &ck, label, err, 0 };
        if (!records[i] || !names[i] || !offers[i] || !*names[i] || !*offers[i]) {
            rc = em_refuse(&em, "file-name", "(file name)", "the name is <name>.<offer>.qualification.json");
            goto rec_out_nojv;
        }
        if ((rc = parse_one(records[i], strlen(records[i]), &rec, label, err)) != 0)
            goto rec_out_nojv;
        if (rec.t != 'o') { rc = em_refuse(&em, "field-type", "", "expected an object"); goto rec_out; }
        if (!(rows.tab[0] = row_new("record", NULL)) || !(rows.tab[1] = row_new("plugin", NULL))) { rc = em_oom(&em); goto rec_out; }
        rows.ntab = 2;
        if ((rc = parse_record(&em, &rec, &rows)) != 0)
            goto rec_out;
        if (!word_ok(&ck, wo, offers[i])) {
            rc = em_refuse(&em, "word-unknown", "(file name)", "'%s' is no word of %s", offers[i], describe(&ck, wo, d, sizeof d));
            goto rec_out;
        }
        if ((rc = plugin_of(&w, rows.tab[1], &pid, &had, err, label)) != 0)
            goto rec_out;
        rc = insert_record(&w, &rows, pid, &set_id, set_class, offers[i], names[i], depth, under_load, &rid, err, label);
rec_out:
        jfree(&rec);
rec_out_nojv:
        scope_free(&rows);
        if (rc != 0 && refused_at)
            *refused_at = i;
    }
    if (rc == 0 && sqlite3_exec(w.db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK)
        rc = sql_refuse(&w, err, base);
    if (rc != 0)
        sqlite3_exec(w.db, "ROLLBACK", NULL, NULL, NULL);
out:
    sqlw_close(&w);
    checker_close(&ck);
    RET_POST_STATUS(rc, err);
}
