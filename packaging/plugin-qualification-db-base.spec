# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# The RPM side of the records: one package, plugin-qualification-db-base, per architecture, the same package the
# Debian side builds from debian/. It carries every set of the machine classes packaging/arch-classes gives its
# architecture, at /usr/share/omx/qualification/<class>/<set>/; plugin-qualify-sync chooses the set of the machine's
# class and cell. A set is per machine class, per sample rate and per quantum (fedora44-48000-512). The version is
# 0.MAJOR.MINOR, the one the tag (v<version>) and debian/changelog carry; the date stamp YYYYMMDDXX is the Release
# (owner 2026-11-24, #81): it orders builds, the version says what is compatible.
#
# x86_64 carries the x86-64 class (the fedora44 sets). aarch64 carries the rpi5 class, the same sets the arm64 deb
# carries: a package that depends on the records installs on Fedora aarch64 too, and a record applies only where the
# installed plugin's bytes are the measured ones.
#
# No OpenMixer package is named with a version written by hand: the build installs the lower levels' published
# packages, the library's runtime dependencies are rpm's generated soname dependencies and the devel package's are the
# ones rpm generates from plugin-qualification-db.pc; between subpackages of this spec, = %%{version}-%%{release}. The
# one floor kept is third-party: sqlite 3.37.0, the first with STRICT tables.

%global debug_package %{nil}
%global qual_dir %{_datadir}/omx/qualification

Name: plugin-qualification-db-base
Version: 0.2.3
Release: %{?omx_build}%{!?omx_build:1}%{?dist}
Summary: The qualification layer of plugin-db: records of OpenMixer plugin sets
# the upgrade path from plugin-qualification-records (omx-contract docs/naming.md, rule 6): the bound is above every
# version records ever had (0.1.x and the date versions up to 2026111001), which sort above this package's own
Obsoletes: plugin-qualification-records < 2026111002
Provides: plugin-qualification-records = %{version}-%{release}
License: GPL-3.0-or-later
URL: https://github.com/Open-Mixer/plugin-qualification-db
Source0: %{name}-%{version}.tar.gz
ExclusiveArch: x86_64 aarch64

# tools/sets.py in %%install and the record check in %%check
BuildRequires: python3
# the reader (the Makefile): sqlite 3.37.0 is the first with STRICT tables; libomx-contract-domain is the contract loader
BuildRequires: gcc make pkgconfig binutils
BuildRequires: sqlite-devel >= 3.37.0
BuildRequires: libomx-contract-domain-devel
# <omx-contract/check.h> (OMXC_PRE, OMXC_POST): the channel's omx-contract-devel, never a floor
BuildRequires: omx-contract-devel
# <plugin-db/pin.h>: the rehash of a user layer from 3 to 4 (spec section 3.8)
BuildRequires: plugin-db-devel
# <plugin-hostd-protocol/surface.h>: phd_utf8_valid, the one check of UTF-8, which the writer reads a record's text with
BuildRequires: plugin-hostd-protocol-devel
# <plugin-hostd/pqdb.h>, the interface the reader implements: plugin-hostd's, its consumer's (owner ruling 2026-12-17,
# plugin-hostd#26, #10 here), so plugin-hostd builds on no package of this source and the release cycle between them is gone
BuildRequires: plugin-hostd-devel
BuildRequires: pkgconfig(libcrypto)
# tools/records-db.py: the base database, its words checked against the owners' domains at the releases that publish them
BuildRequires: python3-jsonschema
# the words of the records: qualification and machine are plugin-qualification's domains, probe plugin-hostd-protocol's
BuildRequires: plugin-qualification-contract
BuildRequires: plugin-hostd-protocol-contract
BuildRequires: plugin-db-contract
BuildRequires: omx-clap-contract

# the sync that reads the records, a weak dependency: the records are inert data without it, and plugin-qualify builds
# on plugin-hostd, which builds on this source's reader, so a hard one would make the records uninstallable until a
# later layer of the wave is published (the staged install check of a merge to devel)
Recommends: plugin-qualification

%description
The qualification layer of the plugin database: the plugin-qualify records of
the plugin sets measured on a reference machine of a host class.
plugin-qualify-sync takes a plugin from them instead of measuring it, and only
when every file of the installed plugin hashes as the measured one did; any
other plugin is measured on the machine as before. The sync chooses the set of
the machine's class and cell.

On x86_64: the x86-64 class, the fedora44 sets (the OpenMixer worker image's
plugins on Fedora 44), one per sample rate and quantum. Provisional records:
measured on JACK's dummy driver without real-time priority; the crash, hang
and unmeasured verdicts hold, the cost, latency and xrun figures are not
reference figures. An x86_64 machine has no device tree to name its class: the
sync reads these records once /etc/omx/qualify.conf says "host_class x86-64",
and finds the CLAP plugins of /usr/lib64/clap once it says
"clap_extra /usr/lib64/clap".

%package -n libplugin-qualification-db
Summary: Reader of the OpenMixer qualification store
Requires: sqlite-libs >= 3.37.0
# every open checks the store's words against the qualification and the machine domain, both plugin-qualification's
Requires: plugin-qualification-contract
# the probe words of the store and the pin verdicts it answers with (PIN_VERDICTS, read at open) are plugin-hostd-protocol's
Requires: plugin-hostd-protocol-contract

%description -n libplugin-qualification-db
The C library that reads the qualification store: the base database of
plugin-qualification-db-base and a user layer, merged by whole record, with
every word column checked against the contract domains that own its words.
It reads figures at start-up, never in a real-time path. It is also the
store's writer: pqdb_put, pqdb_put_no_figures and pqdb_delete, one
transaction each.

%package -n libplugin-qualification-db-devel
Summary: Reader of the OpenMixer qualification store, development files
Requires: libplugin-qualification-db%{?_isa} = %{version}-%{release}
Requires: plugin-qualification-db-schema = %{version}-%{release}
Requires: sqlite-devel >= 3.37.0
# the interface, <plugin-hostd/pqdb.h>, is plugin-hostd's (plugin-hostd#26)
Requires: plugin-hostd-devel

%description -n libplugin-qualification-db-devel
The shared library link and plugin-qualification-db.pc, whose variable
schema names the DDL of plugin-qualification-db-schema. The header the
library implements, <plugin-hostd/pqdb.h>, is plugin-hostd-devel's.

%package -n plugin-qualification-db
Summary: Command to query the OpenMixer qualification store
Requires: libplugin-qualification-db%{?_isa} = %{version}-%{release}

%description -n plugin-qualification-db
plugin-qualification-db query --json prints the results of the base database
and the user layer, one JSON object per line; check opens both layers and the
words they hold. put, delete and no-figures write the user or the system layer
through the library, every word checked against the installed contract
domains; put --base writes the records of a set into a base being built.

%package -n plugin-qualification-db-schema
Summary: DDL of the OpenMixer qualification store
BuildArch: noarch

%description -n plugin-qualification-db-schema
The SQL that creates the qualification store, one copy, at
/usr/share/plugin-qualification-db/qualification.sql. The writer creates a user
layer from it, and test fixtures read it with no checkout.

# the Python writer stays one more release beside the C writer (plugin-qualification-db put, delete, no-figures, the same
# inputs and refusals); the next release Obsoletes it by plugin-qualification-db and drops it
%package -n plugin-qualification-db-write
Summary: Writer of the OpenMixer qualification store's user and system layers
BuildArch: noarch
Requires: python3
Requires: python3-jsonschema
Requires: sqlite-libs >= 3.37.0
Requires: plugin-qualification-db-schema = %{version}-%{release}
# put requires --depth and --under-load since 0.2.0, and these pass them from 0.26.2 on (tools/sets.py WRITER_CALLERS)
Conflicts: plugin-qualify < 0.26.2
Conflicts: plugin-qualification < 0.26.2

%description -n plugin-qualification-db-write
plugin-qualification-db-write put reads one qualification record on standard
input and replaces the record of its key in the layer of the scope; delete
removes one. Every word is checked against the installed contract domains and
the binary's path, file list and key against the rules of the store; a refusal
is named on standard error and writes nothing.

plugin-qualification-db put, delete and no-figures write the layers with the
same inputs and refusals through the C library; this package is kept for one
more release, and the next one replaces it with plugin-qualification-db.

%prep
%autosetup

%build
# the records are data; the reader is built with its Makefile
%make_build PREFIX=%{_prefix} LIBDIR=%{_libdir} all

%install
# the sets of this architecture's classes, byte for byte, and a %%files line per class
python3 tools/sets.py install rpm %{_target_cpu} %{buildroot}%{qual_dir}
for class in $(ls %{buildroot}%{qual_dir}); do
    echo "%{qual_dir}/$class/"
done > records.files
# the base database of the same sets, beside them: its words are checked against the contract directory's domains
# (the contract packages of BuildRequires) and its commit is BUILT_FROM's (git archive substituted it); its records go in
# through the command %%build made (plugin-qualification-db put --base, the C writer)
classes=$(python3 tools/sets.py list rpm %{_target_cpu} | cut -d' ' -f1 | sort -u | sed 's/^/--class /')
python3 tools/records-db.py --records records $classes --contract-dir "$(pkg-config --variable=contractdir omx-contract-domain)" \
    --command build/plugin-qualification-db --built-from-file BUILT_FROM --out %{buildroot}%{qual_dir}/qualification.sqlite
echo "%{qual_dir}/qualification.sqlite" >> records.files
%make_install PREFIX=%{_prefix} LIBDIR=%{_libdir}

%check
test -s %{buildroot}%{qual_dir}/qualification.sqlite
make PREFIX=%{_prefix} LIBDIR=%{_libdir} check
for dir in %{buildroot}%{qual_dir}/*/*/; do
    set=$(basename "$dir")
    class=$(basename "$(dirname "$dir")")
    python3 tools/check-records.py "$dir"
    # the package installs every file of the set, byte for byte
    (cd records/$class/$set && sha256sum *) | sort -k2 > in-tree.sha256
    (cd "$dir" && sha256sum *) | sort -k2 > installed.sha256
    cmp in-tree.sha256 installed.sha256
done

%files -f records.files
%license LICENSE
%dir %{_datadir}/omx
%dir %{qual_dir}

%files -n libplugin-qualification-db
%license LICENSE
%{_libdir}/libplugin-qualification-db.so.0

%files -n libplugin-qualification-db-devel
%{_libdir}/libplugin-qualification-db.so
%{_libdir}/pkgconfig/plugin-qualification-db.pc

%files -n plugin-qualification-db
%license LICENSE
%{_bindir}/plugin-qualification-db
%{_mandir}/man1/plugin-qualification-db.1*

%files -n plugin-qualification-db-schema
%license LICENSE
%dir %{_datadir}/plugin-qualification-db
%{_datadir}/plugin-qualification-db/qualification.sql
%{_datadir}/plugin-qualification-db/word-columns.tsv
%{_datadir}/plugin-qualification-db/migrations/
%{_datadir}/plugin-qualification-db/bench-plugins.json
%{_datadir}/plugin-qualification-db/bench-plugins.schema.json

%files -n plugin-qualification-db-write
%license LICENSE
%{_bindir}/plugin-qualification-db-write
%dir %{_datadir}/plugin-qualification-db
%{_datadir}/plugin-qualification-db/qualification_db.py
%{_mandir}/man1/plugin-qualification-db-write.1*

%changelog
* Wed Dec 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.2.3-1
- The store takes the package a record names (record.package): records of
  plugin-qualification 0.29 were refused with field-unmapped.

* Wed Dec 23 2026 Pau Aliagas <linuxnow@gmail.com> - 0.2.2-1
- The owner of the machine domain is plugin-qualification: no build needs
  plugin-hostd-contract.
- The contract ratchet runs in the one-command form of omx-contract 0.32.0;
  restated-words counts 30.
- The version is raised so the new build sorts above the served
  0.2.1-2026112803.
- plugin-qualification-db-write conflicts with plugin-qualify and
  plugin-qualification before 0.26.2: they do not pass the --depth and
  --under-load that put requires, so every scan beside it stored nothing.

* Fri Dec 18 2026 Pau Aliagas <linuxnow@gmail.com> - 0.2.1-1
- Release of the wave merged on devel.
- The rpi5 zynthian-vangelis-fill-1220 records (48000/128, 48000/256,
  96000/256) are carried in store form: the rpi5 producer writes what
  the store of schema 7 loads, and the record.package and resourceHints
  objects stay beside each record in <name>.pending.json.

* Thu Dec 10 2026 Pau Aliagas <linuxnow@gmail.com> - 0.2.0-1
- user_version 7: a crash record verifies itself (the crash block: step,
  rates, signal, reproducer, log); a crash verdict without it is refused

* Sun Dec 06 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.14-1
- release proof: plugin-qualify installed by name; the records only
  recommend it (#146)

* Sun Dec 06 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.13-1
- release: fix forward of the failed v0.1.11 and v0.1.12 tag runs (#141)

* Sat Dec 05 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.12-1
- reader: a step's isolated never stands over the verdict's in-process (#131)
- store 5: a memory-only cell that ended at the memory bound keeps its
  bound; a reason's memoryLimitMechanism is a word of the mechanisms (#133)
- release: the proofs' findings are a release asset, never the body

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.11-1
- x86-64 Job measures the LV2 packages the console serves; build-package
  follows plugin-qualify 0.20's per-cell sets (#115)

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.10-1
- reader: pqdb_files_scheme hands each file entry's scheme beside it;
  query --json prints it on every file, the record export on an entry
  that is not file/1, so an elf-load/1 entry survives put (#120)

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.9-1
- reader: a records base older than the reader is migrated in memory on
  open, its file never written (#122)

* Mon Nov 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.8-1
- rebuilt against omx-clap 0.37.0 (ABI 23: the CLAP instance and stage
  layouts change, omx-clap-core#278), in the devel wave that builds it

* Mon Nov 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.7-1
- debian/control Build-Depends plugin-db-dev, plugin-db's deb of pin.h
  (libplugin-db-dev is no package: the trixie builds of 0.1.6 had unmet
  build dependencies, release run 46361966451)

* Sun Nov 29 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.6-1
- release: a push to devel inside a wave reads the wave's channel and its
  base
- spec 3.8: user_version 4, the scheme of every stored file digest, and the
  rehash of a user layer from its installed files
- spec 3.8: the rehash is the reader's; the writer's runner runs the SQL
  step alone, and the writer's rehash is owed
- store 4: every file digest names its scheme, and the reader rehashes a
  user layer's installed files from 3 to 4

* Sat Nov 28 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.5-2026112803
- the reader gives plugin-hostd a record's pin words (pqdb_pin_of) and says
  when the store changed (pqdb_changed)
- the pin's words read the groupable codes from the qualification domain,
  the history-adjusted verdict and the pool of cores
- store user_version 3: a quick check that ran with no figures is stored as
  a refusal of its files
- ci: a job reading the wave's devel channel reads its base wave too
- Debian is trixie only

* Sat Nov 28 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.4-2026112802
- The release's install-and-sync proof and the reader take their Fedora
  cells from check-matrix, no Fedora release written into a job (#7).

* Sat Nov 28 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.3-2026112801
- tools/sets.py import leaves an *.unmeasured.json beside the records out
  and names it: an unmeasured record never applies (#70).

* Fri Nov 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.2-2026112702
- The writer takes a reason param's word from QUALIFICATION_MEASUREMENT_
  UNMEASURED_REASONS too: plugin-qualify 0.21.3 writes the memory reason it
  could not measure with unmeasuredReason, which the writer refused.
- The store is user_version 2: the DDL changed after the dated release at
  the same number. A user layer at 1 is migrated in place by the writer and
  the reader on open (schema/migrations/1-to-2.sql), a backup beside it.
- The hosting exception has ended: omx-clap ships its hosting domain, so the
  reader opens it and checks the hosting columns as every other.

* Fri Nov 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.1-2026112701
- The amd64 Debian package joins packaging/release-arches: the full matrix
  serves every package in every cell (owner ruling 2026-11-26), and plugin-
  hostd's amd64 cells build against libplugin-qualification-db-dev.

