/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/* OMXC_PRE and OMXC_POST, the checked conditions of every function this repository's C touches. omx-contract's -devel
 * installs <omxcontract/omx_check.h> up to 0.27.0, <omx_check.h> in 0.28.0 (the flat include root) and
 * <omx-contract/check.h> from 0.29.0: any of these channels builds this tree, the newest layout first. */
#ifndef PQDB_CHECK_H
#define PQDB_CHECK_H
#if defined(__has_include)
#  if __has_include(<omx-contract/check.h>)
#    include <omx-contract/check.h>
#  elif __has_include(<omx_check.h>)
#    include <omx_check.h>
#  else
#    include <omxcontract/omx_check.h>
#  endif
#else
#  include <omxcontract/omx_check.h>
#endif
#endif
