%bcond_without check

Name: plugin-hostd
Version: 0.31.0
Release: %{?omx_build}%{!?omx_build:1}%{?dist}
License: GPL-3.0-or-later
Summary: Run LV2 and CLAP plugins in a live rig without one crash taking down the show
URL: https://github.com/Open-Mixer/plugin-hostd

Source0: %{url}/archive/v%{version}/%{name}-%{version}.tar.gz

BuildRequires: gcc
BuildRequires: make
BuildRequires: diffutils
BuildRequires: python3
BuildRequires: systemd-rpm-macros
# <plugin-db/pin.h>, and through it libcrypto
BuildRequires: plugin-db-devel
BuildRequires: cjson-devel
# the LV2 vocabulary the daemon reads a bundle's properties with: <lv2/patch/patch.h> and its siblings, headers only
BuildRequires: lv2-devel
# <jack/jack.h> for the daemon's own JACK client, the observer of the live graph (src/observe.c): libjack is loaded with
# dlopen, so the package does not require it; with none the daemon plans from the descriptors alone
BuildRequires: pkgconfig(jack)
# the protocol library and the declared protocol: <plugin-hostd-protocol/surface.h> and the headers it includes, the protocol's
# JSON and mod-host's, whose words and texts the docs are generated from
BuildRequires: plugin-hostd-protocol-devel
# the probe runner's default rates, the protocol's parameter scales and the probe output's shared words are read from
# omx-contract's C headers, its JSON string literals are spelled by omx-contract's one writer
# (<omx-contract/json_write.h>), and the format tables are items of its schema (the %%{omx_contract_dir} macro
# this spec names its files by)
BuildRequires: omx-contract-devel
# the C loader of the contract's domains: the probe runner, the daemon and the schema generator read the machine and the
# qualification domain, plugin-qualification's, through it
BuildRequires: libomx-contract-domain-devel
# omx-dsp's rendered definitions: the probe runner's default rates are its ORACLE_FLOOR_RATES, and tests/curve_reply.c
# draws with omx-dsp/curve.h the curve the real worker must answer with
BuildRequires: omx-dsp-devel
# the qualification store's interface is this package's own, <plugin-hostd/pqdb.h> (shipped in -devel; owner ruling
# 2026-12-17, plugin-hostd#26): the daemon loads the reader that implements it at run time (src/pqdb_load.c,
# plugin-hostd#454) and works without it, and %check reads a test double of it (tests/pqdb_double.c), so no package of
# plugin-qualification-db is a BuildRequires (that one made the release cycle plugin-hostd <-> plugin-qualification-db).
# The descriptions store's library asks pkg-config for sqlite3
BuildRequires: sqlite-devel >= 3.37.0
Requires: sqlite-libs >= 3.37.0
# the reader of the descriptions store, <omx-panel/db.h> (src/descriptions.c): a plugin's port groups and the
# key description_get answers (rules 4, the source a get takes). Its package also holds the command omx-panel-db,
# which writes the stores of make test-description
BuildRequires: omx-panel-db-devel
# the shared libraries the daemon links are required through rpm's automatic soname dependencies. The two below are
# required at a version as well: a soname does not say how old the library is, and the daemon does not start beside one
# older than it needs (src/floors.c, plugin-hostd#508). The floors are packaging/deps.txt's, rendered by deps-render
Requires: plugin-hostd-protocol >= 0.29.0
Requires: omx-panel-db >= 0.19.0
# omx-clap-core is a build dependency of the check stage only: the CLAP worker and the fixtures the real-worker
# tests drive. A build with `--without check` needs nothing of omx-clap-core, so plugin-hostd and omx-clap-core
# do not build-depend on each other.
%if %{with check}
# the tests import the protocol's Python client, plugin_hostd_client (plugin-hostd-protocol issue 45)
BuildRequires: python3-plugin-hostd-client
# the panel plugin and the curve plugin (fake_panel.clap, fake_curve.clap), the fixtures of test-panel-wire and of the
# curve test in test-jack (Open-Mixer/omx-clap#9), are the published package's; named with no version (tests/no_pins.py)
BuildRequires: omx-clap-host-tests
# the reader that holds the committed render of data/ (make check-rendered)
BuildRequires: omx-contract
# the daemon's verbs (plugin-hostd-protocol's package of the contract directory) and the shared verbs and the
# reply.host.* codes they refer to (make test-verbs-declared)
BuildRequires: plugin-hostd-protocol-contract
# the machine and the qualification domain, which %check's tests read installed (the test contract tree, the probe): this
# tree holds no copy of either
BuildRequires: plugin-qualification-contract
BuildRequires: omx-clap-contract
# the LV2 terms the format table and the qualification domain name: plugin-db's domain lv2 (0.5.0 the release that ships it),
# and its unit and designation mappings the unit-id and designation-meaning rows read, units:coef's coef 0.5.1's
BuildRequires: plugin-db-contract
# the one Python codec: the daemon test and the grouping domain read the daemon's replies with plugin-hostd-protocol's
# package, and this tree keeps no codec (make test-daemon)
BuildRequires: python3-plugin-hostd-protocol
# lilv's own Python module, for src/plugin-hostd-jalv, which is tested here and not installed (make test-jalv-front)
BuildRequires: python3-lilv
BuildRequires: lilv-devel
%endif
# the words of its contract directory (the history and grouping domains), which it reads at run time
Requires: %{name}-contract = %{version}-%{release}
# the format tables describe maps a scan through: omx-clap's domains omx-clap/clap and omx-clap/lv2 (owner ruling
# 2026-12-17), <contractdir>/omx-clap/<format>/<format>.json, read at run time; the floor is packaging/deps.txt's
Requires: omx-clap-contract >= 0.42.0
# the domains qualification (what a qualification measures and records) and machine (the words of a machine: its core and
# clock bands, its CPU families), which the daemon and the probe read from the installed contract directory at start-up:
# plugin-qualification-contract ships both, and this package's contract package shipped them before. The floor is
# packaging/deps.txt's, rendered by deps-render
Requires: plugin-qualification-contract >= 0.27.0

# the workers: a format whose worker is not installed refuses its adds (-502, no-backend), the other formats are
# unaffected. omx-clap-host runs CLAP plugins and, through its LV2 adapter, LV2 plugins.
Recommends: omx-clap-host
# the qualification store's reader and its base store, OPTIONAL (plugin-hostd#454; owner 2026-12-06): the daemon loads the
# reader when it first reads the store (src/pqdb_load.c) and links none of it, so it carries no soname Requires on it;
# with neither installed no plugin has a verdict from the store and each is qualified when it is added. Neither may hold
# plugin-hostd's promotion, release or install
Recommends: libplugin-qualification-db
Recommends: plugin-qualification-db-base
# mod-host runs an LV2 plugin only when lv2_worker or lv2_worker_set names it, and it is the reference host H3 of the
# benchmark (bench/run.sh), measured when it is installed. Nothing else uses it, so it is only suggested; a machine that
# runs a published benchmark installs mod-host (and jalv) itself.
Suggests: mod-host
# it started a daemon of its own beside the one of its sound server, where a second one no longer starts (src/claim.h)
Obsoletes: %{name}-jalv < 0.28.0
%{?systemd_requires}

%description
plugin-hostd keeps your effects and instruments running when one of them
misbehaves. It gives a controller one mod-host socket and starts each plugin, or
each named group of plugins, in a worker process of its own: omx-clap-host for
CLAP and, through its LV2 adapter, for LV2. mod-host runs LV2 plugins only when
you ask for it. If a plugin crashes, only its worker goes down and the daemon
brings it back. Audio never passes through the daemon, so it adds no
latency: every worker is a JACK client.
Its documentation is on openmixer.org.

%package devel
Summary: Talk to plugin-hostd from your own controller without retyping its protocol
BuildArch: noarch
Requires: %{name}-contract = %{version}-%{release}
# the declared protocol, <plugin-hostd-protocol/surface.h>, which plugin-hostd.pc requires
Requires: plugin-hostd-protocol-devel
# <plugin-db/pin.h>, which plugin-hostd.pc requires
Requires: plugin-db-devel

%description devel
The pin header, the words of the grouping planner and the running history,
the interface the qualification store's reader implements (pqdb.h),
and the schema of the probe output (a preset file's schema is in
plugin-hostd-contract). The protocol a
controller speaks (the verbs, error codes, feedback events and settings) is
declared in plugin-hostd-protocol-devel, which this package requires:
pkg-config plugin-hostd gives the flags for both.
Its documentation is on openmixer.org.

%package -n plugin-hostd-contract
Summary: plugin-hostd's words in the contract directory, for programs that read them at run time
BuildArch: noarch
# the daemon's verbs are plugin-hostd-protocol's package of the contract directory since 0.2.0 (they were this
# package's before): a reader of this package reads that one too
Requires: plugin-hostd-protocol-contract
# the CLAP terms the qualification domain names (omx-clap's domain clap: CLAP_EXT_LATENCY_TERMS, CLAP_EXT_VOICE_INFO_TERMS)
Requires: omx-clap-contract
# the LV2 terms the qualification domain names (plugin-db's domain lv2: LV2_CORE_TERMS)
Requires: plugin-db-contract
# the domains live in omx-contract's contract directory and are read against its schema
Requires: omx-contract

%description -n plugin-hostd-contract
plugin-hostd's package of omx-contract's contract directory: the keys of the
running history and the reasons a plan gives for a plugin it leaves alone (the
domains plugin-hostd/history and plugin-hostd/grouping), under
%{omx_contract_dir}/plugin-hostd. A program that reads them at run
time requires this package, never the development one.
Its documentation is on openmixer.org.

%package tests
Summary: A stand-in plugin worker, and plugin-hostd's store tests to run over a reader
Requires: %{name}%{?_isa} = %{version}-%{release}
# plugin-hostd-store-tests: the fixtures are written at the schema version of <plugin-hostd/pqdb.h>, and the daemon
# suite reads the declared protocol through plugin-hostd.pc's plugin-hostd-protocol-devel
Requires: %{name}-devel = %{version}-%{release}
Requires: python3
# the daemon suite imports the protocol's Python client and codec (plugin-hostd-protocol's packages, never a copy here)
Requires: python3-plugin-hostd-client
Requires: python3-plugin-hostd-protocol

%description tests
A small worker that speaks the same protocol as mod-host and omx-clap-host and
can be made to die on cue, so a program that talks to plugin-hostd can be
tested against a real daemon without a plugin, a JACK server or any audio.
Run it with -L to print the layout it reports. It is installed in
%{_libexecdir}/plugin-hostd/tests, away from the directories programs run
from.

Beside it are plugin-hostd's store tests, built with the daemon: the cost
test and every test of the daemon suite that writes a qualification store.
plugin-hostd-store-tests runs them over the reader of <plugin-hostd/pqdb.h>
that --reader names, with the stores its --writer writes, so a reader is
tested against this daemon without building it; with neither, over the test
double installed beside them.
Its documentation is on openmixer.org.

%prep
%autosetup

sed -i 's,LDFLAGS += -s,LDFLAGS +=,g' Makefile

%build

%set_build_flags

# PREFIX at the build too: the probe compiles in where its lock preload is installed
%make_build PREFIX=%{_prefix}
%make_build PREFIX=%{_prefix} tests/fake-host store-tests

%install

%make_install PREFIX=%{_prefix}
# the words, as the package plugin-hostd of omx-contract's contract directory
%make_build install-contract DESTDIR=%{buildroot} PREFIX=%{_prefix}

# the verb table is checked against mod-host's README, which a build does not have
%check
%if %{with check}
make test-daemon test-jalv-front check-generated check-rendered check-store-tests-as-packaged RENDERED_COMPARE=recorded
%endif

# enabled by their presets, and started by their sound server from its next start on. An upgrade leaves the running daemon
# alone, for the plugins of a show would go silent with it: the new one runs from the next start
%post
%systemd_post %{name}.service
%systemd_user_post %{name}.service

%preun
%systemd_preun %{name}.service
%systemd_user_preun %{name}.service

%postun
%systemd_postun %{name}.service
%systemd_user_postun %{name}.service

# %%systemd_post applies the presets at a first install alone, and the versions up to 0.28.1 had no units
%triggerun -- %{name} <= 0.28.1-99
systemctl --no-reload preset %{name}.service >/dev/null 2>&1 || :
systemctl --global preset %{name}.service >/dev/null 2>&1 || :

%files
%license COPYING
%doc README.md
%{_bindir}/plugin-hostd
%{_bindir}/plugin-hostd-probe
# the probe's lock preload, which the runner preloads into the measured child
%dir %{_libexecdir}/plugin-hostd
%{_libexecdir}/plugin-hostd/probe-lock.so
# its data directory (plugin-hostd-contract owned it while it shipped the preset schema there)
%dir %{_datadir}/plugin-hostd
# the measurement protocol the runner takes with --protocol
%{_datadir}/plugin-hostd/probe-protocol.json
%{_mandir}/man1/plugin-hostd.1*
%{_mandir}/man1/plugin-hostd-probe.1*
# the units: a session's PipeWire, and the machine's JACK service
%{_userunitdir}/plugin-hostd.service
%{_unitdir}/plugin-hostd.service
%{_userpresetdir}/80-plugin-hostd.preset
%{_presetdir}/80-plugin-hostd.preset
# the read-only pins of packages: a package that ships pins co-owns it with %dir
%dir %{_datadir}/plugin-hostd/pins.d

%files tests
%license COPYING
%doc README.md
%dir %{_libexecdir}/plugin-hostd/tests
%{_libexecdir}/plugin-hostd/tests/fake-host
%dir %{_libexecdir}/plugin-hostd/tests/lib
%{_libexecdir}/plugin-hostd/tests/lib/protocol.sh
# the store tests (make store-tests): the runner, the two test builds, the reader's double, the shims and the suite's files
%{_libexecdir}/plugin-hostd/tests/plugin-hostd-store-tests
%{_libexecdir}/plugin-hostd/tests/qualcost-test
%{_libexecdir}/plugin-hostd/tests/plugin-hostd-test
%{_libexecdir}/plugin-hostd/tests/libpqdb-double.so
%{_libexecdir}/plugin-hostd/tests/slow-fsync.so
%{_libexecdir}/plugin-hostd/tests/waitid-count.so
%{_libexecdir}/plugin-hostd/tests/open-count.so
%{_libexecdir}/plugin-hostd/tests/daemon_test.py
%{_libexecdir}/plugin-hostd/tests/harness.py
%{_libexecdir}/plugin-hostd/tests/declared.py
%{_libexecdir}/plugin-hostd/tests/qual_fixture.py
%{_libexecdir}/plugin-hostd/tests/scan_fixture.py
%{_libexecdir}/plugin-hostd/tests/format_tables.py
%{_libexecdir}/plugin-hostd/tests/store_tests.py
%dir %{_libexecdir}/plugin-hostd/bench
%{_libexecdir}/plugin-hostd/bench/scenarios.json

%files devel
%license COPYING
%doc README.md
%{_includedir}/plugin-hostd/vocabulary.h
%{_includedir}/plugin-hostd/pqdb.h
%{_datadir}/pkgconfig/plugin-hostd.pc
%{_datadir}/plugin-hostd/probe-output.schema.json

%files -n plugin-hostd-contract
%license COPYING
%doc README.md
# the package plugin-hostd of the contract directory (its MANIFEST.json, which names the domains) and the domains
# nested under its name (contract.d/plugin-hostd: grouping, history: the words this tree renders its vocabulary from;
# the format tables are omx-clap-contract's since 0.26.0): one directory, <contractdir>/plugin-hostd/, since a package and what shares its
# name share it (omx-contract docs/contract-dir.md)
%{omx_contract_dir}/plugin-hostd/

%changelog
* Wed Dec 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.31.0-1
- The daemon has the JACK client mod-monitor, as mod-host does, so MOD UI
  finds its monitor ports.
- A first add starts its worker while the plugin's pin is checked, links go
  to their worker together, and a remove is answered without waiting for the
  process to end.
- An older record of the same plugin version is trusted. An upgraded or
  unchecked plugin plays alone until its check ends.
- No record of the store can stop the daemon, and no checkpoint is taken in
  the middle of a scene switch.
- The packaged system service works on a machine with its own JACK and MOD
  UI.
- A check that is stopped is a cancelled run, never a crash of the plugin.

* Tue Dec 29 2026 Pau Aliagas <linuxnow@gmail.com> - 0.30.0-1
- Plugins load in less time. Adds that wait share one open store and one
  source of each plugin, the digests of a pinned bundle are kept, and what
  the first add needs is read while no one waits.
- Presets sent together, a snapshot or a ZS3, go to the worker together and
  make one checkpoint.
- A predicted cost never refuses a plugin. A plugin whose run alone crashed
  is refused, and a reload counts it once.
- An add held for its check says on stderr when no worker runs it.
- The store tests run as the package builds them, with any version of
  plugin-qualification-db.

* Mon Dec 28 2026 Pau Aliagas <linuxnow@gmail.com> - 0.29.0-1
- The packages bring systemd units. The daemon starts with the sound server,
  in the session beside PipeWire and in the machine beside its JACK service,
  from the server's next start on. With no port named it takes the first
  free pair from 5555 and 5556.
- The ports serve only the daemon's own user and root. client_users in the
  configuration names more.
- A refused add says why. A plugin rated unsuitable is refused, also when a
  run of it alone went well.
- A plugin whose uri begins with lv2:// is found by its whole uri.
- plugin-hostd-jalv: a port that LV2 marks notOnGUI is numbered after the
  others; a preset sets and keeps it, and hidden prints it. omx-clap-host
  0.45.2 refuses a set of it by name.
- Asks for plugin-hostd-protocol 0.29.0 or newer.

* Sun Dec 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.28.1-1
- The daemon is that of 0.28.0. Its tests now pass where the arm64 packages
  are built under emulation, whose kernel serves no ptrace; there one
  check, of what a worker may not call, is skipped by name.

* Sun Dec 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.28.0-1
- One daemon for each sound server: a second one names the first one's
  process and port and ends with status 75. plugin-hostd-jalv is no longer
  installed or packaged, for it started a daemon of its own.
- A rack can be one JACK client whose members have ports of their own
  (rack_set ports=member): the links are its order, and a link follows its
  member to another worker and back.
- Plugins load quicker: the qualification store stays open, an add hashes
  each file of its plugin once, and an answer goes out when its write has
  landed.
- Cost never cuts a chain: an add that would take a rack over its deadline
  is refused by name (-547). group_max and group_cost_max are retired, and a
  settings file that names them is refused.
- A rack is heard in its order when a member runs in a worker of its own.
- A plugin isolated for real-time faults only runs in the worker of its own
  chain, and a learned pin follows its LV2 plugin when only the text beside
  its code changed.
- A slow state, preset or window no longer costs a plugin its worker, and a
  mistyped name in a plugin's description no longer stops the daemon.
- Plugins with no stored description are qualified and described one at a
  time, however many are added at once, and one that takes too long or too
  much memory is stopped with every process it started.
- Asks for plugin-hostd-protocol 0.28.0 or newer.

* Thu Dec 24 2026 Pau Aliagas <linuxnow@gmail.com> - 0.27.1-1
- A slow, gone or half connected controller no longer stops the daemon: it
  never waits for the reader of its feedback port, and a crashed plugin comes
  back while no controller is connected.
- An add is answered before the files of its plugin are read.
- plugin-hostd-jalv starts quicker, for it reads the bundles of its plugin
  alone, and it goes on after it has saved a preset.

* Wed Dec 23 2026 Pau Aliagas <linuxnow@gmail.com> - 0.27.0-1
- plugin-qualification-contract ships the domain machine (the words of a
  machine's cores, clock and CPU family): plugin-hostd-contract no longer
  does, and the daemon asks for plugin-qualification-contract 0.27.0 or newer.
- The lowest clock band is 0-1.5GHz (it was <1.5GHz, which is no word of a
  contract); its number is the same.
- The contracts of the settings, the LV2 table and the transforms are
  checked.
- make contract-ratchet is one run over the whole tree (omx-contract
  0.32.0).

* Tue Dec 22 2026 Pau Aliagas <linuxnow@gmail.com> - 0.26.3-1
- pin_accept answers the code of the add it made when that add is refused, and
  the log says it; it answered resp 0 while the insert stayed bypassed.
- The bench table names the omx plugins by their package's names (omx-comp,
  omx-delay, omx-drive, omx-strip).

* Tue Dec 22 2026 Pau Aliagas <linuxnow@gmail.com> - 0.26.2-1
- The tests read STANDARD_QUANTA from omx-dsp, its one home, and the texts
  of the probe protocol name it there.

* Sun Dec 20 2026 Pau Aliagas <linuxnow@gmail.com> - 0.26.1-1
- The installed protocol headers are found under its includedir, the tests
  package installs after the variables its prerequisites name, and the
  qualification domain is plugin-qualification-contract's to hold; 0.26.0 was
  tagged before these fixes.

* Mon Dec 14 2026 Pau Aliagas <linuxnow@gmail.com> - 0.26.0-1
- The naming standard, an incompatible change: the rendered vocabulary
  header is vocabulary.h under plugin-hostd/, the machine codes header is
  guarded by its path, and the headers, pc files, libraries and packages of
  the lower layers are spelled by their standard names; omx-contract's
  headers are read under <omx-contract/> (omx-contract 0.29.0).
- plugin-hostd-tests ships the store tests, built with the daemon: the
  cost test, the test daemon and the daemon suite's tests that write a
  qualification store, with plugin-hostd-store-tests to run them over the
  reader --reader names and the stores its --writer writes. A test build
  reads its reader's name from PQDB_TEST_SONAME; the packaged daemon reads
  no variable for it.
- The CLAP and LV2 format tables leave plugin-hostd-contract (owner ruling
  2026-12-17): they are omx-clap's domains omx-clap/clap and omx-clap/lv2,
  installed by omx-clap-contract 0.42.0. describe reads them at
  <contractdir>/omx-clap/<format>/<format>.json and plugin-hostd requires
  omx-clap-contract; plugin-hostd-contract no longer ships
  contract.d/plugin-hostd/clap or contract.d/plugin-hostd/lv2.
- The schema of the org.openmixer.preset file leaves too (owner ruling
  2026-12-18): it is omx-clap's domain omx-clap/preset, in omx-clap-contract
  0.42.0, with its test and fixtures; /usr/share/plugin-hostd/
  preset.schema.json is no longer installed. The daemon's own refusal of a
  malformed preset file (PRESET_INVALID) is unchanged.
- plugin-hostd-contract no longer ships the domain qualification: plugin-
  qualification-contract owns it (qualification recut W2), and plugin-hostd
  requires it (packaging/deps.txt)

* Thu Dec 10 2026 Pau Aliagas <linuxnow@gmail.com> - 0.25.0-1
- identity: every CLAP address is read and written through
  plugin-hostd-protocol's codec; the identity ratchet holds the tree.
- plugin-hostd-probe keeps a step record's fromRate: a crash on reactivation
  is named by the rates it died between (probe output 2.1)
- A ~ folder of lv2_path is put under $HOME when the settings are merged, so
  lilv's ~/.lv2, now in the declared default list (plugin-hostd-protocol's domain
  search-paths), is searched; a bundle only in a multiarch LV2 folder or in
  ~/.lv2 is found by the default search (tests/multiarch_test.c, CSD-02).
- With the n36 fixes GitHub devel took after 0.24.0 (never tagged), merged
  here: MIDI 2.0 input through the daemon (#363); the LV2 pin holds the
  lv2:binary a Turtle file the manifest names (#397); a rack longer than its
  worker's chain goes on in a next segment; under auto, a plugin with no rack
  runs in the shared worker of its binary, and a worker runs several chains
  (#400); instance_info answers the true state of an instance held bypassed;
  pins and the qualification store are read when loading, never by the idle
  tick; exported functions state and check their contract.

* Thu Dec 10 2026 Pau Aliagas <linuxnow@gmail.com> - 0.24.0-1
- Wave devel-wave-2026-12-07-n36, one train: Open-Mixer/plugin-hostd #371
  #391 #395 #408 #409 #413 #450 #455 #470 #482

* Wed Dec 09 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.13-1
- planner: a sibling grouping domain, the plugins one chain shares
  placed together (#483)
- MPE stage 2 (#467)
- perturbation contract (#466)
- omx-contract h (#330)
- preset round trip (#446)
- a reserved core is lent (#447)
- an optional reader (#454)
- the store step reads the linked record (#462)
- Zynthian native block (#430)
- a held bench row names its cause (#438)
- placement load fixes (#421, #422)

* Sat Dec 05 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.12-1
- probe: describe and panel give the scan the clap file's own name, decoded
  once; a confined child's HOME is set before its descriptors close (#414)
- qualification domain 0.1.3: the four words plugin-qualify writes are
  declared (#423)

* Fri Dec 04 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.11-1
- bench: what each worker and plugin costs, per audio block, under each
  placement (#377)
- lv2: the pin holds the lv2:binary a Turtle file the manifest names (#397)
- add to <rack>: a rack longer than its worker's chain goes on in a next
  segment (#390)
- supervisor: instance_info answers the true state of a held instance
  (plugin-hostd-protocol#221)
- pins: read only when loading, never by the idle tick (#405)
- tick: workers are asked for reports only when one waits (#377, #413)
- tools/zynthian: a sampler's round trip, LSP Sampler x1 on the Zynthian
  Pi's JACK2 (#396, #417)

* Fri Dec 04 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.10-1
- add_timeout_ms: an add and its replay wait for the plugin to instantiate
  (#392, #394)
- instance_info answers the true state of an instance held bypassed
  (plugin-hostd-protocol#221, #402)
- the guide's generated tables match plugin-hostd-protocol 0.22.4, which
  the 0.23.9 %check failed on

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.9-1
- bench/run.sh --stack pipewire, the same graph on PipeWire + WirePlumber
  (#372)

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.8-1
- the idle tick asks once whether any child exited, each worker only when
  one did (#368)

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.7-1
- the idle tick walks the chain and plan tables to the highest number in use
  (#367)

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.6-1
- probe-protocol.json and --protocol, the measurement protocol document
  (#322)

* Tue Dec 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.5-1
- an add whose pin a records base older than the store's reader holds starts
  a worker and a JACK client: make test-clap-host-store holds it over the
  real omx-clap-host (#373; the reader's fix is plugin-db-qualification#122)

* Mon Nov 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.4-1
- One add with a placement: add <uri> <instance> to <rack>
  [place=auto|own|chain|pool[:<name>]], answered with the placement and its
  reasons; place, rack_set and rack_get; own, pool:, chain:, default, chain
  and plan are aliases for one release (#354)

* Mon Nov 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.3-1
- A chain's worker gets the CLAP thread pool when a member's pin grants it
  and none says pool=off; a plugin whose pin grants the pool may join a
  chain (#355)
- tests: omx-clap-host's pin and chain tests behind this daemon came from
  omx-clap-core, which no longer tests against this layer
  (omx-clap-core#277); make test-clap-host runs them against the installed
  omx-clap-host and omx-clap-host-tests

* Mon Nov 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.2-1
- pins: an LV2 plugin's record is asked for in the store's byte order of its
  files, so a plugin whose files sort before manifest.ttl takes its pin from
  the store (#352)

* Sun Nov 29 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.1-1
- pins: a debug-only rebuild keeps the pin (plugin-db's elf-load/1 digest),
  and a pin of the whole file holds for that file alone; a learned one is
  migrated in the pin store
- ci: the workflows read the wave a devel merge and a dry run build in

* Sun Nov 29 2026 Pau Aliagas <linuxnow@gmail.com> - 0.23.0-1
- pins: the daemon reads every pin and verdict from the qualification store
  (pqdb_pin_of); no pin_file and no sync export
- pins: the store pin takes the history-adjusted verdict of this machine's
  class; a quick check that ended with no figures refuses its files
- qualification domain 0.1.2: cores, a pool step's result, the groupable
  reason codes and the reasons a quick check ended with no figures
- ci: a job reading the wave's devel channel reads its base wave too
- ci, docs: Debian is trixie only
- pins: an LV2 plugin whose files sort before its manifest.ttl finds its
  record in the store, which lists the files ascending by path (#352)

* Sun Nov 29 2026 Pau Aliagas <linuxnow@gmail.com> - 0.22.5-1
- the qualification domain 0.1.2 (plugin-hostd-contract):
  QUALIFICATION_STEP_RESULTS gains cores, and the new items
  QUALIFICATION_GROUPABLE_CONDITIONAL_CODES and
  QUALIFICATION_NO_FIGURES_REASONS, so plugin-qualification-db 0.1.5 builds
  before the pins come from the store
- pins: no pin file; pin_file is no setting of plugin-hostd-protocol 0.22.0,
  the pins come from pin_set, the pin store and pins_dir

* Sat Nov 28 2026 Pau Aliagas <linuxnow@gmail.com> - 0.22.4-1
- the tests' qualification store fixture is at the user_version the installed
  plugin-qualification-db header declares, so the cost and estimate tests read
  it under the 0.1.2 reader (user_version 2)
- a staged dispatch builds the full matrix of its arch-matrix (#326)

* Fri Nov 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.22.3-1
- settings that name no pin_file read /var/lib/omx/qualified.pins, the file
  the qualification sync writes (#316)

* Fri Nov 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.22.2-1
- The describe test runs its omx-contract arm only when OMX_CONTRACT_CLI and
  OMX_CONTRACT_DATA both name something (#292).
- Every committed schema names its $id under
  https://openmixer.org/schema/plugin-hostd/, held by make check-schema-ids
  (#308).
- LV2: the bundle and port reading say when memory ran out, and the page and
  param verbs answer ERR_MEMORY_ALLOCATION then (#267).
- CI: the development package's requires may carry the floor the build
  stamps, and the file-list check reads it (#307).

* Thu Nov 26 2026 Pau Aliagas <linuxnow@gmail.com> - 0.22.1-1
- The RPMs are built for Fedora aarch64 as well as x86_64: the release
  matrix is Open-Mixer/.github's shared releases and architectures, with no
  list of this repository's own.
- Published by the devel release of the full matrix, with every change
  merged to devel since 0.22.0.

* Tue Nov 24 2026 Pau Aliagas <linuxnow@gmail.com> - 0.22.0-1
- Chain 3, V16 as ruled 2026-11-23: the protocol's words are read from the
  domain plugin-hostd-protocol, contract.d/plugin-hostd-protocol/, which no
  longer shares <contractdir>/plugin-hostd/ with this package's nested domains.
- The qualification domain's reason-param words hold remove beside add: the
  figure of the remove step, a word a record already carries
  (Open-Mixer/plugin-qualify#169). Additive: no word or code moves.

* Tue Nov 24 2026 Pau Aliagas <linuxnow@gmail.com> - 0.21.1-1
- The build requires python3-plugin-hostd-protocol 0.8.0 or newer: the daemon
  test and the grouping domain read the daemon's replies with its Python codec,
  and 0.21.0 failed its %check without it (#264).
- The plugin-db-devel floor in packaging/deps.txt is 0.5.0, the one the spec
  and debian/control already state.
- The libplugin-qualification-db floor is 2026112001, the first release that
  opens an absent store as an empty base layer (pqdb_base_absent); the
  qualcost test asserts it (#234).

* Sun Nov 22 2026 Pau Aliagas <linuxnow@gmail.com> - 0.21.0-1
- Sorting pass: V5, V7, V8, V9, V12, V15, V17, V18, V19, V21, V24 and V25.
- V19: the format tables PLUGIN_HOSTD_CLAP_MAP and PLUGIN_HOSTD_LV2_MAP are the
  domains plugin-hostd/clap and plugin-hostd/lv2, each a sheet holding its map,
  installed to <contractdir>/plugin-hostd/<format>/<format>.json. The old place,
  3/plugin-hostd/formats/{clap,lv2}.json, is gone, and so is data/: the package
  plugin-hostd of the contract directory keeps its MANIFEST.json, with no file.
  plugin-hostd-probe describe reads the domain's document. omx-plugins >= its
  b76722d2 reads the tables there.

* Thu Nov 19 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.8-1
- Floors, at the releases this one is built and run against, floors only:
  plugin-hostd-protocol (and -devel, -contract) >= 0.7.0 (was 0.5.9),
  omx-clap-core-contract, omx-clap-host-tests and omx-clap-host >= 0.33.1
  (were 0.32.5). Since 0.20.7 the ceilings are gone from every dependency,
  omx-contract is >= 3.20.0 (was 3.18.0), and two dependencies are new:
  libomx-domain (and -devel) >= 3.20.0, the loader of the contract's domains,
  and plugin-qualify-contract >= 0.20.6, the data package that holds the
  qualification domain (#161, #166, #167).
- Conflicts dropped: plugin-hostd-contract no longer Breaks and Replaces
  plugin-hostd-dev (<< version) in debian/control; no relation between our own
  packages remains, and the package check in ci.yml asserts there is none. The
  spec carried no Conflicts.
- The machine domain, contract.d/machine, is plugin-hostd's: the daemon and
  the probe read the machine words through the loader, MACHINE_FAMILIES is the
  domain's, and x-since is the domain version that added an item (#166, #170,
  #176).
- The probe domain 1.0.0, contract.d/probe: the reasons, outcomes, steps and
  signals a probe run writes, read at start-up (#173).
- The qualification words are plugin-qualify's domain, read through the
  loader; no render here (#167).
- A worker the daemon stops is asked to leave before it is killed, so it
  closes its JACK client, and is stopped without the daemon waiting for it to
  leave (#148, #152).
- The vocabulary is rendered with omx-contract 3.19.1 (#154).
- Schema addresses: the descriptor writer, its fixtures and the probe-output
  schema name https://openmixer.org/schema/ (#158).
- Dependency floors are declared once, in packaging/deps.txt, floors only; the
  spec and debian/control are rendered from it (#161).
- Documentation gates: Doxygen for the C headers with a baseline that only
  shrinks, and ruff D1 on the Python clients; the daemon's core headers are
  documented (#135, #145, #147).
- tests: the bundle rule's one-directory arm can fail; test-consumer names its
  failing step and pkg-config's reason; the package jobs run a named smoke and
  the dead shard machinery is gone; an arm whose command fails is a named
  FAIL; the chain-refusal arm tells a refusal from a death again (#137, #141,
  #142, #159, #164).
- The daemon reads qualifications through libplugin-qualification-db
  (>= 2026111901, with sqlite >= 3.37.0 as a build and run floor), no record
  file is read any more, the qualification_dir key does nothing and the
  daemon makes no qualification directory (#180).
- The plugin address formats are read from plugin-db's domain, not typed in
  the probe-output template; plugin-db is >= 0.4.7 (#178, #180).
- A worker stopped twice leaves one entry in the stopped-worker list, and
  the list grows instead of dropping past 64 (#181, #153).
- The TypeScript client's codec command decides run or imported with
  isMain, also through a symlinked bin; omx-contract there is a floor only
  (#185).
- CI: Fedora 45 only, the contract rpm's file list holds the machine and
  probe domains, the deb jobs run on the arm64 runner from check-matrix and
  the deb smoke takes the OpenMixer channel (#178, #183).

* Sat Nov 14 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.7-1
- Built and run against the 3.18.0 pass's releases, every floor at the chain
  line's needs with its ceiling: omx-contract >= 3.18.0 and < 4,
  plugin-hostd-protocol >= 0.5.9 and < 0.6, omx-clap-host and omx-clap-core
  >= 0.32.5 and < 0.33, plugin-db >= 0.4.4 and < 0.5.
- Every child the daemon starts that runs plugin code runs confined: a daemon
  worker, the descriptor scan and the probe runner's child, by one
  proc_confine (src/confine.c): no_new_privs, no descriptor of its parent's past
  the ones it is given, and a seccomp filter that answers EPERM to ptrace,
  process_vm_readv/writev, mount, kexec, module loading and the like. A worker
  reads /dev/null on stdin. A qualification verdict describes the plugin as the
  console hosts it (#16, #61).
- The probe document carries the rt-safety arm's thread figures: ownThreads,
  the threads the plugin started, and otherThreads {allocations, locks,
  syscalls}, what other threads did while the audio thread was armed (a figure,
  never a verdict); both optional in the schema (D20, #63, #64).
- tests: a sabotage arm for the checkpoint of a value the plugin moved itself
  (#24, #60).
- node_label <instance> [<label word> ...]: a client's label joins its hosted
  node's pretty-name, and the daemon replays it after a respawn, so it outlives
  its worker; an LV2 instance answers -902 (#35, #46).
- The protocol clients read the grouping reasons as constants written from
  grouping.json, and each reason's retry from its declaration (#67, #69).
- proc_confine is the one setter of no_new_privs, checked: a worker, the
  descriptor scan or the probe child that cannot have it is not run. The
  sabotage arm for a nice the daemon cannot apply goes red on any host, through
  a daemon started under RLIMIT_NICE 0 (#68, #74).
- tests: make test-preset-identity, a Surge XT preset the instance saved loads
  back after a factory patch that renames its parameters (#27, #30).
- release: a catch-up dispatch input builds only the cells a served version
  lacks (#71).
- plugin-hostd builds no plugin-hostd-full and no
  python3-plugin-hostd-protocol: the metapackage is
  Open-Mixer/plugin-hostd-full's own, released after the layers it installs
  (#84), and the Python codec is plugin-hostd-protocol's package, at epoch 1.
  tests/no_moved_packages.py holds both out.

* Fri Nov 13 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.6-1
- An LV2 uri that several bundles of the search path name is the bundle
  plugin-db's declared rule gives, newest-version: of the bundles that realise
  the plugin, the highest lv2:minorVersion, then the highest lv2:microVersion;
  of equal versions the first in the search path, the bundles of one directory
  in byte order of their names, never in the order the directory lists them.
  The add, --pin-files and plugin-qualify's sync read the same bundle; make
  test-bundle-rule holds it (#57, #58).

* Fri Nov 13 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.5-1
- The clients read replies and feedback lines by the protocol table, with no
  layout of their own: a word as its declared type (read_word in Python,
  readWord in TypeScript) (#50).
- Floors: plugin-hostd-protocol >= 0.5.7 (< 0.6), the first whose table the
  clients read this way, plugin-db >= 0.4.1 (< 0.5) (#50, #54), and omx-clap-core
  >= 0.32.3 (< 0.33) for its contract, its host and the host's tests.
- pins.h takes the length of a digest from plugin-db's plugin_db_constants.h,
  which includes nothing, so the fuzz harnesses and their sources build with no
  OpenSSL header; make test-fuzz-no-openssl holds it (#54).
- describe --pages gives a plugin with several hundred parameters and no groups
  of its own a full set of pages in a stable order; Surge XT gets its parameter
  pages (#52).
- bench: a matrix run is read by period length and rate, one table per periods
  value, with each rate's safe minimum (#49).
- fuzz: each daemon verb is held to the call it must make, and quit is compared
  whole (#53).
- CI: make sabotage runs as parallel jobs (#51).

* Thu Nov 12 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.4-1
- Each hosted plugin's JACK client carries its name and instance in JACK
  metadata (plugin-hostd-protocol's node_metadata), set by omx-clap-host 0.32.1;
  the client stays effect_<instance>, and clients match a hosted node on the
  instance key (#33).
- The protocol clients: a Python package (python3-plugin-hostd-protocol) and a
  TypeScript one (@openmixer/plugin-hostd-client on npm), both written from the
  installed protocol table and held to each other on shared fixtures (#29).
- Floors: plugin-hostd-protocol >= 0.5.5 and omx-clap-host >= 0.32.1 (< 0.33),
  whose preset_save is mod-host's form, the table's (#38).
- The clients read the plan, plan_get and estimate replies: the segments and
  cores of a plan, the reasons a plan_get gives (instance, reason, its word, the
  reply code of a plan-refused and retry), and every estimate figure by its
  protocol name; a word of another shape is a ProtocolError, and counts above
  2^53-1 are refused in both clients (#39, #41).
- @openmixer/plugin-hostd-client ships a README, so its npm page says what the
  client is and what it reads (#40).
- The npm publish step logs the trusted-publishing token exchange, so a refused
  publisher names its reason (#37).

* Tue Nov 10 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.3-1
- describe writes a CLAP plugin's clap.meters/1 meters as the descriptor's
  meters[] (id, output symbol, kind, channels, display range; dB for a gain
  reduction, dBFS for a level) and refuses meters whose output symbols collide
  with each other or with a parameter's
- describe gives a CLAP parameter its param-contract symbol, unit, scale and
  step, and the contract's version and fingerprint in the extensions
- describe gives a CLAP control the meaning its declared panel's role plays,
  read from the role tables of the contract directory (--contract-dir, else
  $OMX_CONTRACT_PATH); a role no table declares leaves the meaning unknown
- the LV2 table reads the ratio unit omx-plugins' faces write
- omx-clap-host >= 0.31.2 (its scan writes the meter and contract records);
  plugin-hostd-full: omx-plugins >= 0.19.3 (it installs the role table)

* Mon Nov 09 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.2-1
- built and run against the inner layers' latest releases: plugin-hostd-protocol
  >= 0.5.2, plugin-db >= 0.3.1, omx-clap-core and omx-clap-host >= 0.31.1,
  omx-contract >= 3.12.0, each below the next minor (omx-contract below 4)
- plugin-hostd-full: omx-plugins >= 0.19.2, plugin-qualify >= 0.20.1 and the
  recommended omx-panel >= 0.13.0 and < 0.14
- tools/zynthian/pi-packages.sh lists plugin-qualification-records, the one
  records package, in place of a source name with no binary package
- the full install check counts a recommended records package as in the channel
  only when it is published for the architecture under test

* Mon Nov 09 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.1-1
- plugin-hostd-full: the whole plugin host stack in one install, with
  plugin-hostd at this version, omx-clap-host 0.31, omx-plugins 0.19 and
  plugin-qualify 0.20; omx-panel and plugin-qualification-records are weak
  dependencies (install_weak_deps=False leaves them out)

* Sun Nov 08 2026 Pau Aliagas <linuxnow@gmail.com> - 0.20.0-1
- curve_bind and curve_points reach the worker that holds the instance; the
  ledger keeps the binding for a respawn; a word that is no number is -902
- show_external_ui and hide_external_ui reach the worker that holds the
  instance; the ledger keeps the latest of the two
- monitor_output_off ends one monitor, and a monitor ends with its connection;
  an output this connection did not monitor is -543
- built against plugin-hostd-protocol 0.5, plugin-db 0.3, omx-clap-core-contract
  0.31 and omx-contract 3.11; tested against omx-clap-host 0.31

* Sat Nov 07 2026 Pau Aliagas <linuxnow@gmail.com> - 0.19.1-1
- The daemon writes its files on a thread of its own, so the command loop never waits on the disk: a
  history save, a pin store or a descriptor on a slow disk left every command unanswered until the
  write ended. The writer takes the bytes of the moment, in order; a periodic history save gives way
  to a later one. history_clear, pin_clear and pin_accept answer once their file is on disk, or -902
  when it could not be written; pin_reload, pin_changed, descriptor_get, panel_get and the pin poll
  read the files after the writes handed over before them; quit ends with every write done. A write
  the writer has no room for (64 waiting, or 64 MiB) refuses its command with -901. This also ends
  the history test that timed out now and then on a slow build machine
- Known: -902 for a write that failed and -901 for a full writer are codes of other meanings;
  plugin-hostd-protocol 0.5.0 names a code for each, and plugin-hostd 0.20.0 answers them
- Known: on a loaded build machine a test worker now and then missed rpc_timeout_ms (5 s) and was
  killed while the history was saved every second; it has not been reproduced elsewhere, and the
  line below now says where such a worker was
- A CLAP file whose name holds a space pins and loads, the uri written bare, quoted or
  percent-encoded: the pin holds the name as one percent-encoded word, and pin_set refuses a path
  with a stray escape. A pin's key is the path decoded, so two spellings of one path are one pin, in
  every lookup, in pin_set, pin_clear, pin_accept and the store
- An LV2 bundle whose directory holds a space matches its own file:// IRI: the IRI is decoded once
  before the match, so a binary named by its own IRI in "my amp.lv2" is no longer taken for a file
  outside it
- A worker with no display gives Qt offscreen: every process the daemon starts has
  QT_QPA_PLATFORM=offscreen when neither DISPLAY nor WAYLAND_DISPLAY is set and the user did not set
  it, so a Qt-linked plugin no longer aborts as it is instantiated
- The bench measures xruns in a process of its own with a hard timeout, so a JACK server that stops
  answering ends the cell instead of the run; a soundness gate marks a disturbed cell unstable or
  refuses it
- The panel test checks omx-delay's sections in order, so a later omx-delay with more sections
  passes
- A worker killed for not answering in rpc_timeout_ms is said first: the command, how long it waited,
  how much of it the worker had not read, and each thread of the worker and of the daemon with its
  state, wait channel and top kernel frame, so a slow machine and a stuck worker tell apart
- Requires plugin-hostd-protocol 0.4.4 or later and before 0.5: a second daemon on a busy port is
  refused instead of silently sharing it
* Fri Nov 06 2026 Pau Aliagas <linuxnow@gmail.com> - 0.19.0-1
- A plugin the LV2 adapter refuses is never handed to another host: every add answers -512
  and the lv2_adapter_refused event says why. lv2_worker auto, which ran such a plugin on
  mod-host, is gone: the daemon does not start with it and lv2_worker_set answers it -902.
  mod-host runs LV2 plugins only when the user names it (lv2_worker mod-host)
- A plugin whose pin carries verdict=refused (pins.d or the pin_file) can be loaded
  when the user chooses it: under pin_mode first-use, pin_accept records the choice
  (kept in <pin_store>.accepted) and the files as its pin with no verdict, and the
  plugin runs alone in a worker of its own. The choice outlives a pin_reload and a
  restart; pin_clear takes it back; under strict it counts for nothing
- Requires plugin-hostd-protocol 0.4.0 or later and before 0.5, the first without
  lv2_worker auto; plugin-db before 0.3, built and tested against 0.2.0; omx-clap-core's
  packages before 0.31, so 0.30 is taken
* Wed Nov 04 2026 Pau Aliagas <linuxnow@gmail.com> - 0.18.0-1
- The daemon answers hello itself, for each controller connection, and grants
  what the controller asks of tags, errors and seq as plugin-hostd-protocol 0.3.0
  defines them: a request tag comes back on its answer, a refusal that is a number
  alone is followed by its error word, every feedback line starts with #<n>. A
  controller that never sends hello is answered as before. No worker is sent hello
  or a tagged line (#386)
- A word in quotes is one word, as the protocol's grammar has it: add, pin_set and every other command, the pin
  files and the history read "clap:/p/My Plugins/x.clap#id" as one uri without its quotes, and the store and the
  history write a uri with a blank in it quoted. Before, such a path was cut at its space
- A worker is pinned to all the audio cores, not to one of them (#394)
- bench: the DSP load is read from the server and a window's xruns from both
  sources (#400); the private JACK server's priority is asked and read back, and
  --alsa hw:X runs it on a card instead of the dummy driver, --periods N sets that
  driver's periods, and the document records both (#407)
- param_get_many and param_set_many go to the worker that holds the instance;
  param_set_many is replayed after a respawn (#386)
- mod-host is suggested, not recommended; a worker program that is not installed
  is said at start and its adds answer -502 (#391)
- JSON is read with the system cJSON (#393), and its string literals are omx-contract's
  one writer: the build requires omx-contract 3.9.0 or later and before 4
- The pin header is plugin-db's (<plugin-db/pin.h>, 0.1.0 or later and before 0.2):
  plugin-hostd-devel requires plugin-db-devel and ships no pin.h of its own
- The probe: an LV2 instrument whose note did not sound keeps its declared
  latency; shipped in 0.17.0, missing from its notes (#390)
- bench: a JACK that stops answering fails its row, not the run (#396)
- Requires plugin-hostd-protocol 0.3.0 or later and before 0.4; recommends omx-clap-host
  0.29.0 or later and before 0.30; every dependency on our libraries has a floor and a ceiling
- The guide is generated from plugin-hostd-protocol 0.3.0 (#395); the packages
  install their licence and a short README and no other markdown

* Wed Nov 04 2026 Pau Aliagas <linuxnow@gmail.com> - 0.17.0-1
- An LV2 worker's world holds the plugin's preset bundles: every bundle on lv2_path
  whose manifest names the plugin and holds no binary (the user's presets, the ones
  Zynthian ships) is linked beside the plugin's own, and they are walked for once, not
  at every spawn (#387, #269).
- A plugin that gives itself its own lv2:symbol, as mda Piano does, is described
  instead of refused, so it gets a descriptor (#387, #269).
- The packages recommend omx-clap-host 0.28.0, which loads those preset bundles into
  its LV2 world and lists their presets.

* Tue Nov 03 2026 Pau Aliagas <linuxnow@gmail.com> - 0.16.0-1
- The protocol is plugin-hostd-protocol's (0.2.0 or later): protocol.h, the search
  lists, the verb tables and the JSON of the protocol and of mod-host's are read from
  the installed library, and this tree keeps no copy. plugin-hostd requires
  plugin-hostd-protocol, plugin-hostd-devel requires plugin-hostd-protocol-devel, and
  the JSON documents move to /usr/share/plugin-hostd-protocol/.
- preset_show <instance> <key> goes to the worker that holds the instance alone, and
  preset_show <uri> is answered as mod-host answers it, by the LV2 worker; a key or
  uri in quotes that holds a space is told apart by the words the worker reads.
- The shared checks of commit messages and private references run from
  FreeMixer/.github, and no copy of them is kept here.

* Mon Nov 02 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.9-1
- A worker that says abi_clobber (omx-clap-host 0.26.2: a plugin returned from a call
  with a callee-saved register changed) has that plugin quarantined: the history keeps
  it alone from then on, and when it shares its worker or sits in a chain it moves to a
  worker of its own with its state saved; the other members stay where they run (#366).
- The packages require omx-clap-core-contract 0.26.2 and recommend omx-clap-host 0.26.2.

* Sun Nov 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.8-1
- A chain that does not form within chain_form_timeout_ms (10 s) says why, once:
  chain_stalled <chain> <member> <step> <code>, the member, the step and the
  refusal code that held it (#365).
- add <uri> <instance> chain:<chain> adds the plugin into that chain's worker,
  at its end, with no worker of its own and no move. A plugin the chain cannot
  take (a width its head does not take, a format pinned to a world of its own)
  is refused with -501 and nothing is left, so the controller adds it own
  (#348, #357).
- A member after a chain's first is expected into the chain (chain_expect,
  omx-clap-host 0.26.0): it joins the walk with no JACK client of its own. A
  worker that does not answer chain_expect gets the add and the order line as
  before (#358). On a Pi 5, 24 plugins add in 435 ms grouped, against 749 ms
  under mod-host.
- A repeat lookup of a plugin's bundle reads its one manifest instead of
  walking the LV2 path, and its qualification records are read again only when
  they change: a later own add of an LV2 plugin on a Pi drops from about 69 ms
  to 59, and from 91 to 59 for one found late in the walk (#359).

* Sat Oct 31 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.7-1
- chain answers the worker's refusal. A worker that will not run the members
  as one (a member whose width differs from the head's, mono after stereo)
  made chain answer resp 0 and list every member as running, while each kept a
  client of its own. chain now answers -501, the refused chain ends as
  chain_clear ends it with each member in a worker of its own, and the
  chain_refused event carries the worker's code (#342, #343).

* Sat Oct 31 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.6-1
- formats/clap.json asks for contract schema 3.2.0, and the rendered headers
  follow omx-contract 3.5 (#350). 0.15.5 could not build its x86_64 RPM against
  omx-contract 3.5, so its RPMs were not published; this release carries what
  0.15.5 says for them.

* Sat Oct 31 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.5-1
- mod-host-protocol 0.10.6.f14a230-11.3 or newer is required. The workers this
  daemon starts, mod-host and omx-clap-host, listen on 127.0.0.1 with it, and
  are not reached from another machine whatever bind_address says (#333).
- The daemon gives the library its address and no longer replaces bind(). A
  daemon that cannot listen on either port still does not start (#333).
- An LV2 plugin's bundle is the one that holds its binary, not a GUI bundle
  that names it. fil4 and x42 dpl no longer answer -101 where a generated GUI
  bundle is listed first (#339).
- The probe test passes on a host with no memory lock limit (#340).

* Sat Oct 31 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.4-1
- An LV2 file named by a percent-encoded IRI, Surge XT's libSurge%20XT.so,
  is pinned as written and opened decoded (#329, #239).
- The worker of a CLAP row is given the decoded path, one quoted word: a
  CLAP file with a space in its name is added and replayed (#329, #240).
- A manifest that names its plugin by a prefixed name is found (#324): mda
  Piano no longer answers -509.
- Probe output 1.4: an instrument's cost at each count of notes held,
  voiceCurve (#326).
- The daemon listens on 127.0.0.1 unless told otherwise (#330). A controller
  on another machine needs --bind-address or bind_address.
- docs/zynthian: the digital proofs on the Pi 5, with what failed (#325).

* Fri Oct 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.3-1
- probe: the memory limit is memory.max of a cgroup the measured child runs
  in, and hitting it is probe.memory-limit; a machine that gives none falls
  back to RLIMIT_DATA and says why (plugin-qualify#114).
- probe output 1.3: a grid point carries the child's memory footprint.
- estimate answers RAM: what the workers hold now, what the members would
  add with what they share counted once, the host's ram_budget_mb, and how
  many members have no figure.
- probe: the measured child drops every capability and its bounding set
  (#253).
- A CLAP file whose name holds whitespace is addressed by its percent-
  encoded path (#240).

* Fri Oct 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.2-1
- describe: a travel with both lv2:integer and pprops:logarithmic is log, in
  either order (#142, #307).

* Fri Oct 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.1-1
- Remote pages and param_info read an LV2 bundle's ports (#152, #294).
- describe reads an LV2 port group's path through pg:subGroupOf (#223, #296).
- A percent-encoded LV2 IRI matches its qualification record (#239, #298).
- The Zynthian tools and the bench read worker_list with its pool field (#236, #285).
- describe: an LV2 toggle stays a toggle whatever order the dump lists its
  port's records in (#305).

* Thu Oct 29 2026 Pau Aliagas <linuxnow@gmail.com> - 0.15.0-1
- A pin line takes pool=cores|off; a CLAP or lv2-clap worker for a plugin
  whose pin says pool=cores starts with --thread-pool=on, in a worker of its
  own. worker_list records gain the pool after the core (#236, #280).
- The pin files are read again when they change, and on pin_reload or
  pin_changed, without a restart (#255, #268).
- plugin-hostd --pin-files <uri> prints the files a pin of a plugin holds,
  from the same collector an add checks (#278).
- The plugin search lists are written once and complete for a Zynthian Pi
  (#212, #281).
- Test and CI fixes: the solo-crash count (#271, #279), the Zynthian chain
  round trip plays again when its taps show no peak (#246, #264), and the
  probe's cap grant path runs under CAP_SYS_NICE (#265).

* Thu Oct 29 2026 Pau Aliagas <linuxnow@gmail.com> - 0.14.0-1
- estimate <rate> <quantum> <uri> ... answers what a chain of these plugins
  would cost at that rate and quantum, from the qualification records (#224).
- The setting placement pins each chain's worker to the audio core with the
  least load and the daemon to the reserved cores; worker_list and plan
  records gain the core, before the place in a worker_list record (#226).
- The Zynthian chain tools and docs, the wire protocol document generated and
  checked, the pages site, and the benchmarks, trade-offs, image, stress and
  instruments docs are in main (#228, #230, #229).
- The history and plan verbs answer -901 when there is no memory (#174); the
  planner reads the history (#208); plugin-hostd-contract requires
  omx-contract 3.2.0 (#165).
- The probe measures a plugin's cost on a SCHED_FIFO thread at the highest
  priority the sandbox allows, with user-namespace capability detection and
  a PREFIX-correct lock preload path (#225).

* Tue Oct 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.13.1-1
- The daemon reads the xruns line a worker writes (omx-clap-core 0.23.0,
  now the floor) and adds a window to xrun_windows_solo or
  xrun_windows_grouped of every member of the worker when the count rose
  in it; the first count of a worker is its baseline (#187).

* Tue Oct 27 2026 Pau Aliagas <linuxnow@gmail.com> - 0.13.0-1
- A configured state_root that does not exist is made at start, as the
  directories below it already were; an add no longer answers -503 over a
  missing directory (#180).
- plugin-hostd-tests ships one protocol client for shell and Python tests,
  lib/protocol.sh and lib/plugin_hostd_client.py, and the harness and the
  verbs test use it (#177).
- bench/: a harness that runs the same plugins under omx-clap-host, under
  plugin-hostd, under mod-host and under jalv, and writes omx-bench/1
  documents; plan and pool modes, xruns, latency, stress and repeats with
  their spread (#188).
- history_get and history_clear: what each plugin did on this machine, kept
  per plugin, binary and host class: the worker's CPU time and Pss read
  from /proc into windows, and its deaths. Settings history_file,
  history_window_s, history_save_s and host_class (#184).
- plan, plan_get and plan_clear: the grouping planner, a pure function over
  the pins and the history that gathers the members of a strip, applies the
  segments as chains (chain places are chain:<n>.<k>) and keeps the ones
  that did not change. The reason codes are declared in data/grouping.json
  and the plan_reason event says why a plan changed. Settings grouping
  (off by default), group_max, group_cost_max, group_rate and
  group_quantum (#185).
- The probe runner copies lv2_measure's latency and cost into the LV2 grid
  point (#200).
- README: grouped workers against one process per plugin, measured.
- CI: superseded pull request runs are cancelled, package and fuzz runs a
  pull request cannot change are skipped, and build and test has 60
  minutes (#198).
- plugin_hostd_vocabulary.h is rendered by omx-contract 3.4.0, which writes
  a reply code's number as an OMX_..._RESP define; the build needs
  omx-contract-devel 3.4.0 or newer and its check stage the omx-contract
  command.

* Mon Oct 26 2026 Pau Aliagas <linuxnow@gmail.com> - 0.12.0-1
- The verbs the daemon adds are declared in its package of omx-contract's
  contract directory, verbs.json beside the format tables: each verb's
  format, reply, refusal codes and what plugin-hostd, omx-clap-host and
  mod-host owe it. The C names come from plugin_hostd_host_verbs.h, which
  protocol.h includes, and plugin_hostd_vocabulary.h names the codes (#131).
- New noarch package plugin-hostd-contract: the contract directory's files,
  share/omx-contract/contract.d/3/plugin-hostd (MANIFEST.json,
  formats/clap.json, formats/lv2.json, verbs.json), which programs read at
  run time. plugin-hostd and plugin-hostd-devel require it; the files leave
  plugin-hostd-devel.
- The build needs omx-contract-devel 3.3.0 or newer, the first schema with
  the verbs kind, and its check stage the omx-contract command.
- A test holds the declared verbs to the daemon on its socket: replies,
  codes, the verbs it answers itself, and the shapes both hosts answer.

* Mon Oct 26 2026 Pau Aliagas <linuxnow@gmail.com> - 0.11.0-1
- chain_get <chain> reads a chain back: its worker, its members in the
  declared order and the members its worker runs now. A quarantined member
  is declared and not running; a chain no chain declared answers -522.
- A chain declared again while its worker is up keeps that worker: a new
  member joins it with its add, the order, its own checkpoint and its
  connections, a move sends the order alone, and no other member restarts
  or loses a value set after its checkpoint. A member left out goes to a
  worker of its own, and an LV2 joiner forms the chain again.
- CLAP members and LV2 members of the adapter row (lv2_worker omx-clap-host)
  form one chain in one omx-clap-host instead of answering -521; LV2 on
  mod-host with CLAP still answers -521.
- omx-clap-host 0.21.0 or newer is recommended, and the tests need
  omx-clap-host-tests 0.21.0 or newer: the first release whose worker runs
  such a chain.
- The fuzz harnesses check each word of a command, every broadcast verb's
  argument count, a reply against the call that answered it and that the
  relay loses no byte a worker wrote; make fuzz-records proves every check
  aborts on its own seed. The daemon does not change with them.
* Sun Oct 25 2026 Pau Aliagas <linuxnow@gmail.com> - 0.10.0-1
- panel_get <uri> answers the path of the panel the plugin publishes, filed
  by the scan of its add; docs/panel.md tells a renderer how to draw it.
- describe reads the six panel scopes of omx-clap-scan 0.20.0's dump as
  drops, so the add of a plugin scanned by omx-clap-core 0.20.0 no longer
  answers -531.
- plugin-hostd-probe panel prints the panel object the scan filed.
- Only a null panel means a plugin has no layout; every other code is a
  failure to show, and a new scan scope or field needs its format row first.
* Sat Oct 24 2026 Pau Aliagas <linuxnow@gmail.com> - 0.9.2-1
- worker_list, supervisor_reset and quit answer -902 to a word past
  their grammar instead of acting on it: worker_list x no longer lists,
  supervisor_reset all x no longer resets, and quit now no longer stops
  the daemon.
- A tab at the end of a command is trimmed like a space: a command
  ending in a carriage return and a tab no longer reaches the worker with
  both.
- The end of a held gesture longer than 1024 bytes reaches the controller
  whole, with its end word; before, it was cut short and the control stayed
  held.
- The build needs mod-host's protocol headers of mod-host-protocol-devel
  0.10.6.f14a230-11 or newer (libmod-host-protocol-dev 0.1.0-5 or newer), the
  first with param_info, remote_pages and track_info.
- Fuzz harnesses for the command parser and the reply stream (#144).

* Sat Oct 24 2026 Pau Aliagas <linuxnow@gmail.com> - 0.9.1-1
- The preset schema, protocol/preset.schema.json, is installed in
  /usr/share/plugin-hostd with the two other schemas, in the development
  package, and named in the man page and the README; a test holds the
  installed set (#145).

* Sat Oct 24 2026 Pau Aliagas <linuxnow@gmail.com> - 0.9.0-1
- The preset verbs preset_list, preset_load, preset_save and preset_show
  are relayed by the daemon and the worker's answer comes back. The preset
  file is org.openmixer.preset/1 (parameters) or /2 (with the state body),
  checked against protocol/preset.schema.json; the daemon refuses an
  unreadable or malformed file itself. Codes -523 to -527 name the
  refusals (#131).
- midi_learn, midi_map, midi_unmap, cv_map and cv_unmap are optional again
  on the clap-worker and zynthian profiles: the host answers them only as
  the mechanism, they are policy of the surfaces (#131).
- New keys descriptor_dir and qualification_dir, beside state_root. After
  an add is answered, a plugin with no descriptor is scanned by
  plugin-hostd-probe describe, selected by the probe key, and written once
  as <id>@<version>-<sha12>.json. The add never waits for the scan (#140).
- New verb descriptor_get answers the path of that file. Codes -528 to
  -531 name a directory that cannot be written, no descriptor, a scan still
  running and a scan that wrote nothing. The man page has a DIRECTORIES
  section (#140).

* Thu Oct 22 2026 Pau Aliagas <linuxnow@gmail.com> - 0.8.0-1
- The chain floor is 1, chain_members_min in the declared constants: a
  chain of one is valid, so one isolated plugin is a chain like any
  other (#131).
- The host verb table: 69 rows, a level per host profile (lv2-worker,
  clap-worker, console, zynthian), in protocol.h, rendered into
  protocol/plugin-hostd.json and the README, checked by
  tests/verb_table.py. midi_learn, midi_map, midi_unmap, cv_map and
  cv_unmap are required of the CLAP worker and of Zynthian (decided
  2026-10-22) (#131).
- An LV2 chain under require_pins states its requirement: the chain's
  worker needs a world narrowed to the union of its members' bundles,
  so each member's LV2 pin still holds (#131).
- lv2_worker defaults to auto: the lv2-clap adapter row first, mod-host
  for the plugins it refuses and when the adapter's worker is not
  installed (#101).

* Tue Oct 20 2026 Pau Aliagas <linuxnow@gmail.com> - 0.7.0-1
- New verbs chain <chain> <instance> <instance> ... and chain_clear: the
  instances, in order, run in one worker, and a worker that runs chains
  (omx-clap-host) is told the order. A member that crashes the worker is
  quarantined to a worker of its own and the chain goes on without it,
  announced by chain_formed. Codes -518 to -522 name the refusals (#101).
- New verb plugin-hostd-probe describe clap:<path>#<id> | lv2:<uri>: it
  writes what a plugin states about itself as a scanned descriptor
  (omx-contract 3). It runs omx-clap-scan --fields on the plugin under the
  runner's limits and reads each field through the format's table; a field
  the table has no row for is refused.
- The format tables PLUGIN_HOSTD_CLAP_MAP and PLUGIN_HOSTD_LV2_MAP: every
  CLAP and LV2 term of omx-contract and every field a scan reads, each
  mapped to a descriptor word, carried in the descriptor's extensions or
  dropped by the decision it names. plugin-hostd-devel ships them in
  omx-contract's contract directory (3/plugin-hostd/formats/), and make
  install-contract installs them.
- The build requires omx-contract-devel >= 3.0.0 (libomx-contract-dev
  >= 3.0.0 on Debian).

* Tue Oct 20 2026 Pau Aliagas <linuxnow@gmail.com> - 0.6.0-1
- The probe runner passes --probe-notes and --hold to the CLAP prober and
  carries what it measures: the cost with voices, the LV2 note sweep and the
  note-onset latency.
- The CLAP prober runs under the interposer beside it, and its child counts
  only under the interposer it finds. A preload the runner was started with is
  dropped for the measured child, named in run.tools.droppedPreload, and put
  back after the child; a bare --child is found as execvp finds it.
- The daemon finds a worker's ready line anywhere in its log, not in the first
  4 KB: a second worker no longer answers 503 when LV2_PATH holds many entries
  that are no bundle.
- The CI runs mod-host, so the LV2 worker path is proven there, and a runner
  that refuses unshare fails build-and-test and the JACK job, with a guard
  that holds it.
* Mon Oct 19 2026 Pau Aliagas <linuxnow@gmail.com> - 0.5.0-1
- plugin-hostd-probe runs LV2 plugins too: `run lv2:<uri>` measures a
  plugin through plugin-qualify's lv2_measure, the pin pass and then the
  measurement, each a child under the same limits and wall clock. The
  bundle's files become the document's binary. A plugin of which nothing
  can be pinned exits 2 with no document, and stderr starts with its
  outcome code (probe.unpinnable).
- A pin whose verdict is refused refuses the add with the new code
  PIN_REFUSED (-516), after the files are checked against the pin; an
  instance whose pin turns refused is refused at its next replay.
- Packages ship pins: the new key pins_dir (default
  /usr/share/plugin-hostd/pins.d, which the packages own) names a
  directory whose *.pins files the daemon reads at start, in name order,
  as a read-only layer under the host's pins. A refused pin there always
  holds, and pin_set and pin_accept of its plugin answer -516; any other
  package pin gives way to a host pin of the same plugin.
- New code NOTE_QUEUE_FULL (-517): the worker had no room for a note_on,
  note_off or all_notes_off before its next block, and nothing of the line
  was kept. The daemon passes it to the controller.
- Under lv2_worker auto, a plugin the LV2 adapter refused gets a worker of
  its own unless the add names a placement, so a plugin that aborts on
  mod-host no longer takes a pool's other instances with it. An add whose
  worker dies on it also sends instance_verb_dropped, which names it.
- A worker whose feedback the relay cannot follow is not started: the add
  answers -503. With no memory the relay closes a worker's socket instead
  of leaving it unread, and its poll set no longer crashes the daemon. A
  failed realloc no longer loses the relay's gesture table or the LV2
  adapter's refusal and pick tables: only the one entry is dropped.
- A worker_env nice the daemon cannot apply is logged on stderr; the reply
  stays resp 0.
- The probe runner's default rates and the protocol's parameter scales are
  read from omx-contract's C header (ORACLE_FLOOR_RATES, PARAM_SCALES), so
  the build now requires omx-contract-devel >= 2.16.0 (libomx-contract-dev
  >= 2.16.0 on Debian). Nothing is linked.
- plugin-hostd-tests requires plugin-hostd of the same build, and CI
  checks it. The packaging check refuses any ceiling on
  omx-clap-host-tests ('<=', '=' or '<').
- The own-host page gains an LV2 block run through omx-clap-host, and CI
  measures the audio through the plugin on Debian bookworm and trixie. The
  LV2 adapter tests' refusal arms use a fixture the adapter still refuses.

* Sun Oct 18 2026 Pau Aliagas <linuxnow@gmail.com> - 0.4.0-1
- New tool plugin-hostd-probe: it starts a program that loads a plugin
  (clap-qualify by default) under limits of CPU time, memory, open files,
  file size and real-time priority, kills the whole process tree on the
  deadline, and writes the facts of the run as a JSON document. Its manual
  page is installed, and plugin-hostd-devel ships the document's schema in
  /usr/share/plugin-hostd/probe-output.schema.json.
- Notes: the instance verbs note_input, note_on, note_off and
  all_notes_off pass notes to a worker that takes them; an effect answers
  -513, and an LV2 instance on mod-host answers -514 (play it through its
  JACK MIDI port).
- The tempo and transport (set_bpm, set_bpb, transport, transport_sync) are
  kept by the daemon and handed to every worker when it starts or restarts.
- Presets: preset_list and preset_get list an instance's presets by the key
  preset_load takes; an LV2 instance on mod-host answers -515.
- The events param_gesture and remote_page_suggest are relayed. When a
  worker dies or an instance is removed in the middle of a gesture, the
  daemon sends the gesture's end itself.
- Under lv2_worker auto, a plugin the adapter refused is asked again after
  lv2_worker_set, pin_set, pin_accept or pin_clear.
- param_info on a CLAP instance passes the worker's answer through; -511
  (no checked unit and scale) is documented.
- mod-host-protocol 0.10.6.f14a230-11.1 or newer is required: older builds
  hang on a command of exactly the socket's buffer size and run only the
  first of several commands that arrive in one read.
- A worker line too long to relay is now dropped whole; before, its tail
  reached the controller as a line of its own.
- Numbers are refused when written as -0, so zero has a single spelling.
- The package builds without omx-clap-core; omx-clap-host-tests is needed
  only to run the tests.

* Fri Oct 16 2026 Pau Aliagas <linuxnow@gmail.com> - 0.3.0-1
- You choose which program runs LV2 plugins: mod-host, omx-clap-host or auto
  (the setting lv2_worker, changed with the lv2_worker_set command). A host
  that cannot take LV2 plugins now answers with a new error (-512) and the
  daemon announces the refusal with the lv2_adapter_refused event.
- omx-clap-host 0.9.0 or newer is recommended: older versions do not load LV2
  plugins, so with the default auto choice everything would run on mod-host.
- A new page explains how to use plugin-hostd in your own host.
- Fixed a build failure of programs that include pin.h with gcc -O3 -Werror.

* Thu Oct 15 2026 Pau Aliagas <linuxnow@gmail.com> - 0.2.1-1
- New package plugin-hostd-tests ships the fake worker (fake-host) in
  /usr/libexec/plugin-hostd/tests/, so the CI of other repositories can run
  the pin-file test for real.

* Thu Oct 15 2026 Pau Aliagas <linuxnow@gmail.com> - 0.2.0-1
- Pins are learned on first use: the first time a plugin is added its pin is
  recorded in a pin store, and a later change of the plugin or its layout is
  announced instead of passing silently.
- pin_file names the pin store; saves are fsync'd so a crash never loses a
  pin, and a corrupt or overlong store line is refused rather than trusted.
- One format table holds a row per plugin format: the pins and the
  supervisor read the row, so a new format needs no changes elsewhere, and
  the protocol names capabilities instead of formats.
- The packages require omx-clap-host-tests as a floor only, with no ceiling.

* Thu Oct 15 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.7-1
- The build needs omx-clap-core 0.7.
- The packages require omx-clap-host-tests >= 0.7.0 and below 0.8 for the
  tests.

* Thu Oct 15 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.6-1
- The CLAP worker and its test fixtures now come from the installed
  omx-clap-core packages (omx-clap-host and omx-clap-host-tests) instead of a
  pinned checkout. There are no pins anywhere in the build.
- The packages require omx-clap-host-tests >= 0.6.0 and below 0.7 for the
  tests.

* Wed Oct 14 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.5-1
- The README gains a Status section drawn from the CI jobs, and spells out
  the apt lines for Debian and Ubuntu.
- The project keeps no changelog file: the git history is the changelog.

* Thu Oct 08 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.4-1
- When a plugin worker cannot get its network ports because another process
  took them first, the daemon now starts it again on fresh ports, up to three
  tries, instead of giving up. This fixes the occasional "-503" when adding a
  plugin.
- The JACK test now also runs on JACK2's jackd, and the continuous checks use
  pinned versions of the tools they build with.

* Thu Oct 08 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.3-1
- mod-host's own command vocabulary now ships as a JSON file,
  /usr/share/plugin-hostd/mod-host.json, beside protocol.json, so a controller
  that is not written in C can read both from the installed package.
- The package descriptions now say what plugin-hostd does for you: it keeps
  your effects and instruments running when one plugin crashes.

* Thu Oct 01 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.2-1
- Messages the plugin workers send back, such as meter and state feedback, now
  reach the controller.
- New commands to ask about a plugin: track_info, remote_pages,
  remote_page_get and param_info.

* Wed Sep 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.1-1
- A controller can pin the exact binary and layout of a plugin before adding
  it (pin_set, pin_clear, pin_expect), so a plugin that changed on disk is
  refused instead of loaded.
- Every command is now read from one declaration, so the daemon and its header
  cannot disagree.
- A pinned LV2 plugin gets a worker of its own, an add whose pin_expect goes
  unanswered fails, and a refused replay is announced.

* Wed Sep 30 2026 Pau Aliagas <linuxnow@gmail.com> - 0.1.0-1
- First package.
