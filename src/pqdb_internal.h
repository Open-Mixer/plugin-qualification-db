/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/* What the reader (pqdb.c) lends the writer (pqdb_write.c). Internal: the names carry no pqdb_ prefix, so the version map
 * keeps them local. */
#ifndef PQDB_INTERNAL_H
#define PQDB_INTERNAL_H
#include <plugin-hostd/pqdb.h>

/** The DDL of schema/qualification.sql, the one the reader migrates with.
 * PRE: none.
 * POST: a NUL-terminated string of static storage. */
const char *pqdbi_ddl(void);
/** The user layer at `from` taken to PQDB_SCHEMA_VERSION in place, a backup beside it, as the reader migrates it on open.
 * PRE: wait_ms >= 0 (checked), how long the caller waits for another process that holds the layer. Nothing else (a layer
 *      at a version with no migration, or that cannot be opened, is refused by name).
 * POST: 0 and the layer at PQDB_SCHEMA_VERSION, or a refusal status with err filled (qualification-db.busy when another
 *       process kept the layer) and the layer as it was. */
int pqdbi_migrate_user(const char *path, int from, const char *contract_dir, int wait_ms, pqdb_error *err);
/** The layer file of a scope: SYSTEM_PATH, or the effective user's home and USER_SUFFIX.
 * PRE: none (an unknown scope, a user with no home or a path longer than `n` is -1).
 * POST: 0 and `out` the path, or -1. */
int pqdbi_scope_layer(pqdb_scope scope, char *out, size_t n);
#endif
