-- SPDX-License-Identifier: GPL-3.0-or-later
-- Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
-- The qualification store from user_version 6 to 7 (this repository's qualification store spec, sections 3.6 and 3.12):
-- 7 adds the record's crash block, record.crash_step, .crash_rate, .crash_from_rate, .crash_quantum, .crash_signal,
-- .crash_reproducer, .crash_log_file and .crash_log_sha256. No column of 6 is gone or renamed, and no word moves.
-- A layer below 6 reaches 7 through 6: its own steps run first, then this one.

-- 6 to 7 (section 3.12): the eight columns are NULL in every row of 6 (no record of 6 held a crash block); the word_check
-- rows of the two new word columns, and the param word columns' rows of the probe's steps and signals (a crash reason's
-- step and signal params).
INSERT OR IGNORE INTO v1_word_check (tbl, col, domain, item) VALUES
  ('record', 'crash_step', 'probe', 'PROBE_STEPS'),
  ('record', 'crash_signal', 'probe', 'PROBE_SIGNALS'),
  ('reason_param', 'word', 'probe', 'PROBE_STEPS'),
  ('reason_param', 'word', 'probe', 'PROBE_SIGNALS'),
  ('adapter_param', 'word', 'probe', 'PROBE_STEPS'),
  ('adapter_param', 'word', 'probe', 'PROBE_SIGNALS'),
  ('adapter_cell_param', 'word', 'probe', 'PROBE_STEPS'),
  ('adapter_cell_param', 'word', 'probe', 'PROBE_SIGNALS');
