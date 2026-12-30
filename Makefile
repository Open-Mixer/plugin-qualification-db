# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# The reader and writer of the qualification store: libplugin-qualification-db.so.0, its command plugin-qualification-db
# and plugin-qualification-db.pc (this repository's qualification store spec, sections 6, 6.1 and 7). `make check` builds
# them, runs the reader's tests against fixture stores built from schema/qualification.sql, and the writer's tests: its
# pre and post conditions, and the parity of the C writer with tools/qualification_db.py over a record set of each class.
#
# SQLITE_* and DOMAIN_* are the compile and link flags of sqlite3 (3.37.0 or later) and libomx-contract-domain; they default
# to what pkg-config says.

CC       ?= cc
CFLAGS   ?= -O2 -g
# messages are bounded by pqdb_error.message: a long path truncates, by design
WARN     := -Wall -Wextra -Werror -Wno-format-truncation -std=c11
PREFIX   ?= /usr
LIBDIR   ?= $(PREFIX)/lib
BINDIR   ?= $(PREFIX)/bin
INCLUDEDIR ?= $(PREFIX)/include
DATADIR  ?= $(PREFIX)/share
MANDIR   ?= $(DATADIR)/man
DESTDIR  ?=
SQLITE_CFLAGS ?= $(shell pkg-config --cflags sqlite3)
SQLITE_LIBS   ?= $(shell pkg-config --libs sqlite3)
DOMAIN_CFLAGS ?= $(shell pkg-config --cflags omx-contract-domain)
DOMAIN_LIBS   ?= $(shell pkg-config --libs omx-contract-domain)
# <omx-contract/check.h>: OMXC_PRE and OMXC_POST, the checked conditions of every touched function (omx-contract's
# -devel, the channel's; docs/contract-ratchet.md there)
OMXC_CFLAGS   ?= $(shell pkg-config --cflags omx-contract)
# <plugin-db/pin.h>: the digest of a file, which the migration from 3 to 4 rehashes installed files with (spec 3.8)
PIN_CFLAGS    ?= $(shell pkg-config --cflags plugin-db)
PIN_LIBS      ?= $(shell pkg-config --libs libcrypto)
# <plugin-hostd-protocol/surface.h>: phd_utf8_valid, the one check of UTF-8 (header only)
PHD_CFLAGS    ?= $(shell pkg-config --cflags plugin-hostd-protocol)
# the contract directory libomx-contract-domain was built for: omx_domain_open() reads it, and the scope tests redirect it
CONTRACTDIR   ?= $(shell pkg-config --variable=contractdir omx-contract-domain)
VERSION  ?= $(shell sed -n '1s/^[^(]*(\([^)]*\)).*/\1/p' debian/changelog)

SONAME  := libplugin-qualification-db.so.0
BUILD   := build
# the interface this library implements is plugin-hostd's, <plugin-hostd/pqdb.h> in plugin-hostd-devel (owner ruling
# 2026-12-17, plugin-hostd#26 and #10 here: the consumer owns it, so plugin-hostd builds on no package of this one and
# the release cycle plugin-hostd <-> plugin-qualification-db is gone). HOSTD_INCLUDEDIR is the directory that holds
# plugin-hostd/pqdb.h: pkg-config's (plugin-hostd.pc), else $(PREFIX)/include; a checkout: HOSTD_INCLUDEDIR=<plugin-hostd>/include
HOSTD_INCLUDEDIR ?= $(or $(shell pkg-config --variable=includedir plugin-hostd 2>/dev/null),$(PREFIX)/include)
PQDB_H  := $(HOSTD_INCLUDEDIR)/plugin-hostd/pqdb.h
INC     := $(if $(filter /usr/include,$(HOSTD_INCLUDEDIR)),,-I$(HOSTD_INCLUDEDIR))
export PQDB_H

lib: $(BUILD)/$(SONAME)
cmd: $(BUILD)/plugin-qualification-db
all: lib cmd

$(BUILD):
	mkdir -p $(BUILD)

# the DDL and the migration of a user layer, as C strings: the reader migrates a user layer with the same files the writer
# runs (spec section 3.6), and links no file of the schema package
MIGRATION := schema/migrations/1-to-5.sql schema/migrations/2-to-5.sql schema/migrations/3-to-5.sql schema/migrations/4-to-5.sql \
             schema/migrations/5-to-6.sql schema/migrations/6-to-7.sql
$(BUILD)/pqdb_sql.h: schema/qualification.sql $(MIGRATION) | $(BUILD)
	{ printf 'static const char PQDB_DDL[] =\n'; sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/^/"/' -e 's/$$/\\n"/' schema/qualification.sql; \
	  printf ';\nstatic const char PQDB_MIGRATION_1_TO_5[] =\n'; sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/^/"/' -e 's/$$/\\n"/' schema/migrations/1-to-5.sql; \
	  printf ';\nstatic const char PQDB_MIGRATION_2_TO_5[] =\n'; sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/^/"/' -e 's/$$/\\n"/' schema/migrations/2-to-5.sql; \
	  printf ';\nstatic const char PQDB_MIGRATION_3_TO_5[] =\n'; sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/^/"/' -e 's/$$/\\n"/' schema/migrations/3-to-5.sql; \
	  printf ';\nstatic const char PQDB_MIGRATION_4_TO_5[] =\n'; sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/^/"/' -e 's/$$/\\n"/' schema/migrations/4-to-5.sql; \
	  printf ';\nstatic const char PQDB_MIGRATION_5_TO_6[] =\n'; sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/^/"/' -e 's/$$/\\n"/' schema/migrations/5-to-6.sql; \
	  printf ';\nstatic const char PQDB_MIGRATION_6_TO_7[] =\n'; sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/^/"/' -e 's/$$/\\n"/' schema/migrations/6-to-7.sql; \
	  printf ';\n'; } > $@.tmp && mv $@.tmp $@

# the word columns (schema/word-columns.tsv, section 3.4) as a C table of item names: the one declaration the Python writer reads too
$(BUILD)/pqdb_words.h: schema/word-columns.tsv | $(BUILD)
	{ printf 'static const word_col WORDS[] = {\n'; \
	  awk -F '\t' '/^#/ || NF == 0 { next } NF != 3 || $$3 == "" { print "word-columns.tsv:" NR ": not <table> TAB <column> TAB items" > "/dev/stderr"; exit 1 } \
	    { n = split($$3, it, " "); s = ""; \
	      for (i = 1; i <= n; i++) { k = index(it[i], ":"); if (k < 2 || k == length(it[i])) { print "word-columns.tsv:" NR ": " it[i] " is not <domain>:<ITEM>" > "/dev/stderr"; exit 1 } \
	        s = s (i > 1 ? ", " : "") "{ \"" substr(it[i], 1, k - 1) "\", \"" substr(it[i], k + 1) "\" }" } \
	      printf "    { \"%s\", \"%s\", ITEMS(%s) },\n", $$1, $$2, s }' schema/word-columns.tsv || exit 1; \
	  printf '};\n'; \
	  awk -F '\t' '/^#/ || NF == 0 { next } { n = split($$3, it, " "); for (i = 1; i <= n; i++) { d = substr(it[i], 1, index(it[i], ":") - 1); \
	      if (!(d in seen)) { seen[d] = 1; s = s (c++ ? ", " : "") "\"" d "\"" } } } \
	    END { printf "/* the domains the words come from, in their first column'"'"'s order: tools/qualification_db.py DOMAINS */\n"; \
	      printf "static const char *const DOMAINS[] = { %s };\n#define NDOMAINS %d\n", s, c }' schema/word-columns.tsv || exit 1; \
	  } > $@.tmp && mv $@.tmp $@

# only pqdb_* is exported: src/pqdb.map names it and hides the rest
$(BUILD)/$(SONAME): src/pqdb.c src/pqdb_record.c src/pqdb_record.h src/pqdb_write.c src/pqdb_record_map.h src/pqdb_check.h src/pqdb_internal.h src/pqdb.map \
                    $(PQDB_H) $(BUILD)/pqdb_sql.h $(BUILD)/pqdb_words.h | $(BUILD)
	$(CC) $(WARN) $(CFLAGS) $(CPPFLAGS) -fPIC $(INC) -I$(BUILD) $(PIN_CFLAGS) $(PHD_CFLAGS) $(SQLITE_CFLAGS) $(DOMAIN_CFLAGS) $(OMXC_CFLAGS) -shared \
	  -Wl,-soname,$(SONAME) -Wl,--version-script=src/pqdb.map $(LDFLAGS) src/pqdb.c src/pqdb_record.c src/pqdb_write.c -o $@ $(SQLITE_LIBS) $(DOMAIN_LIBS) $(PIN_LIBS)
	ln -sf $(SONAME) $(BUILD)/libplugin-qualification-db.so

$(BUILD)/plugin-qualification-db: src/plugin-qualification-db.c src/pqdb_check.h $(BUILD)/$(SONAME)
	$(CC) $(WARN) $(CFLAGS) $(CPPFLAGS) $(INC) $(OMXC_CFLAGS) $(LDFLAGS) src/plugin-qualification-db.c -o $@ \
	  -L$(BUILD) -lplugin-qualification-db -Wl,-rpath,'$$ORIGIN'

# the .pc is made from the template at install time, with that install's own PREFIX, LIBDIR and DATADIR: no copy
# built earlier (a staged test install) can carry another prefix
# the DDL (plugin-qualification-db-schema) and the writer's module and command (-write) share one directory: the module
# finds the DDL beside itself
# the data of plugin-qualification-db-schema, which needs no build: the DDL, its migrations, and the bench plugin
# inventory with its schema (one inventory every bench reads its rows from)
install-data:
	install -d $(DESTDIR)$(DATADIR)/plugin-qualification-db/migrations
	install -m 0644 schema/qualification.sql schema/word-columns.tsv $(DESTDIR)$(DATADIR)/plugin-qualification-db/
	install -m 0644 $(MIGRATION) $(DESTDIR)$(DATADIR)/plugin-qualification-db/migrations/
	install -m 0644 inventory/bench-plugins.json schema/bench-plugins.schema.json $(DESTDIR)$(DATADIR)/plugin-qualification-db/

install: all install-data
	install -d $(DESTDIR)$(MANDIR)/man1 $(DESTDIR)$(LIBDIR)/pkgconfig $(DESTDIR)$(BINDIR)
	install -m 0755 $(BUILD)/$(SONAME) $(DESTDIR)$(LIBDIR)/
	ln -sf $(SONAME) $(DESTDIR)$(LIBDIR)/libplugin-qualification-db.so
	install -m 0755 $(BUILD)/plugin-qualification-db $(DESTDIR)$(BINDIR)/
	install -m 0644 man/plugin-qualification-db.1 $(DESTDIR)$(MANDIR)/man1/
	install -m 0644 tools/qualification_db.py $(DESTDIR)$(DATADIR)/plugin-qualification-db/
	sed -e 's|@MODULEDIR@|$(DATADIR)/plugin-qualification-db|' tools/plugin-qualification-db-write \
	  > $(DESTDIR)$(BINDIR)/plugin-qualification-db-write
	chmod 0755 $(DESTDIR)$(BINDIR)/plugin-qualification-db-write
	install -m 0644 man/plugin-qualification-db-write.1 $(DESTDIR)$(MANDIR)/man1/
	sed -e 's|@PREFIX@|$(PREFIX)|' -e 's|@LIBDIR@|$(LIBDIR)|' -e 's|@INCLUDEDIR@|$(INCLUDEDIR)|' \
	  -e 's|@DATADIR@|$(DATADIR)|' -e 's|@VERSION@|$(VERSION)|' plugin-qualification-db.pc.in \
	  > $(DESTDIR)$(LIBDIR)/pkgconfig/plugin-qualification-db.pc
	chmod 0644 $(DESTDIR)$(LIBDIR)/pkgconfig/plugin-qualification-db.pc

# ---- tests ----
$(BUILD)/test_reader: test/test_reader.c $(BUILD)/$(SONAME)
	$(CC) $(WARN) $(CFLAGS) $(INC) $(SQLITE_CFLAGS) $(LDFLAGS) test/test_reader.c -o $@ \
	  -L$(BUILD) -lplugin-qualification-db -Wl,-rpath,'$$ORIGIN' $(SQLITE_LIBS)

$(BUILD)/pin_digest: test/pin_digest.c | $(BUILD)
	$(CC) $(WARN) $(CFLAGS) $(PIN_CFLAGS) $(LDFLAGS) test/pin_digest.c -o $@ $(PIN_LIBS)

$(BUILD)/shim.so: test/shim.c | $(BUILD)
	$(CC) -Wall -Wextra -O1 -fPIC -shared test/shim.c -o $@ -ldl

check: $(BUILD)/test_reader $(BUILD)/plugin-qualification-db $(BUILD)/shim.so $(BUILD)/pin_digest
	rm -rf $(BUILD)/fixtures
	python3 test/make-fixtures.py $(BUILD)/fixtures
	$(BUILD)/test_reader $(BUILD)/fixtures test/fixtures
	LD_PRELOAD=$(abspath $(BUILD)/shim.so) PQDB_TEST_CONTRACTDIR=$(CONTRACTDIR) \
	  $(BUILD)/test_reader $(BUILD)/fixtures $(abspath test/fixtures) scopes
	sh tools/hosting-skip-ends.sh --self-test
	sh test/test_no_copy.sh src
	sh test/test_pool_round_trip.sh $(BUILD)/test_reader $(CONTRACTDIR)
	sh test/test_no_figures.sh $(BUILD)/test_reader $(CONTRACTDIR)
	sh test/test_scheme_round_trip.sh $(BUILD)/plugin-qualification-db $(CONTRACTDIR)
	sh test/test_crash_round_trip.sh $(BUILD)/plugin-qualification-db $(CONTRACTDIR)
	sh test/test_record_map.sh
	sh test/test_word_columns.sh
	sh test/test_check_shim.sh $(CC)
	python3 test/test_writer.py $(BUILD)/plugin-qualification-db $(CONTRACTDIR) $(abspath $(BUILD)/shim.so)
	python3 test/test_writer_parity.py $(BUILD)/plugin-qualification-db $(CONTRACTDIR)
	python3 test/test_package_round_trip.py $(BUILD)/plugin-qualification-db $(CONTRACTDIR)
	sh test/test_rehash.sh $(BUILD)/test_reader $(CONTRACTDIR) $(BUILD)/pin_digest
	PDQ_PIN_DIGEST=$(abspath $(BUILD)/pin_digest) python3 tools/test-elf-load-records.py
	sh test/test_nm.sh $(BUILD)/$(SONAME)
	sh test/test_cxx.sh $(BUILD)
	PQDB_TEST_CONTRACTDIR=$(CONTRACTDIR) sh test/test_command.sh $(BUILD)/plugin-qualification-db $(BUILD)/fixtures test/fixtures $(abspath $(BUILD)/shim.so)
	rm -rf $(BUILD)/stage
	$(MAKE) install DESTDIR=$(abspath $(BUILD)/stage) PREFIX=/usr
	sh test/test_install.sh $(abspath $(BUILD)/stage) $(LIBDIR)
	rm -rf $(BUILD)/stage2
	$(MAKE) install DESTDIR=$(abspath $(BUILD)/stage2) PREFIX=/usr/local LIBDIR=/usr/local/lib DATADIR=/usr/local/share
	sh test/test_prefix.sh $(abspath $(BUILD)/stage2)

clean:
	rm -rf $(BUILD)

.PHONY: lib cmd all install install-data check clean

# THE READER AGAINST THE DAEMON (owner rulings 2026-12-17, plugin-hostd#26 and #10 here; 3b: this repository never
# checks out or compiles a sibling's source): plugin-hostd's tests read a double of <plugin-hostd/pqdb.h>, so this reader
# is tested against the daemon here, with plugin-hostd's own store tests as plugin-hostd-tests installs them (built when
# plugin-hostd was): the qualcost test (the cost figures, the refusals by name) and every store test of the daemon suite
# (pins, no figures, reloads, placement, the planner gates), with this build's library as their reader and
# test/hostd_fixture.py as the writer of their stores. HOSTD_STORE_TESTS names another installed runner.
HOSTD_STORE_TESTS ?= /usr/libexec/plugin-hostd/tests/plugin-hostd-store-tests
.PHONY: check-hostd
check-hostd: $(BUILD)/$(SONAME)
	@test -x $(HOSTD_STORE_TESTS) || { echo "check-hostd: no $(HOSTD_STORE_TESTS): install plugin-hostd-tests" >&2; exit 2; }
	$(HOSTD_STORE_TESTS) --reader $(abspath $(BUILD)/$(SONAME)) --writer $(abspath test/hostd_fixture.py)

# The contract ratchet (omx-contract's omx-contract-ratchet, installed with omx-contract; never a copy here): every function
# a change touches, internal ones too, states PRE: and POST: (or doxygen's @pre and @post) in its doc comment and checks
# both, and a C struct that keeps state between calls says its invariant and checks it. Judged against the merge base with
# origin/devel (CONTRACT_BASE=<ref> names another), so only touched code is held to it. CI runs it on every pull request.
OMX_CONTRACT_RATCHET ?= omx-contract-ratchet
.PHONY: contract-ratchet
contract-ratchet:
	$(OMX_CONTRACT_RATCHET) --self-test
	$(OMX_CONTRACT_RATCHET) .
