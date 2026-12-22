-- SPDX-License-Identifier: GPL-3.0-or-later
-- Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
-- The qualification store from user_version 5 to 6 (this repository's qualification store spec, sections 3.6 and 3.11):
-- 6 adds record.depth and record.under_load, the marks of the run that measured a record: how deep it went, a word of
-- QUALIFICATION_DEPTHS, and whether the machine was under load. No column of 5 is gone or renamed, and no word moves.
-- A layer below 5 reaches 6 through 5: its own step to 5 runs first, then this one.

-- 5 to 6 (section 3.11): every record of 5 was a full run on a machine under no load (the prequalifier's sets, and the
-- sync's records, which wrote nothing under load), so each is marked so; and the word_check row of the new word column.
UPDATE v1_record SET depth = 'full', under_load = 0;
INSERT OR IGNORE INTO v1_word_check (tbl, col, domain, item) VALUES
  ('record', 'depth', 'qualification', 'QUALIFICATION_DEPTHS');
