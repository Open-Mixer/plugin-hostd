# compiler
CC ?= gcc

# program names
PROG = plugin-hostd
VERSION = $(shell sed -n "s/^Version: *//p" packaging/plugin-hostd.spec)
FAKE = tests/fake-host
# LD_PRELOAD into the daemon under test: fsync as slow as a disk under contention (tests/slow_fsync.c)
SLOW_FSYNC = tests/slow-fsync.so
SLOW_JOIN = tests/slow-join.so
# LD_PRELOAD into the daemon under test: every waitid counted by its idtype (tests/waitid_count.c)
WAITID_COUNT = tests/waitid-count.so
# LD_PRELOAD into the daemon under test: scandir lists in the order the bundle rule's test sets (tests/scandir_listing.c)
SCANDIR_LISTING = tests/scandir-listing.so
# LD_PRELOAD into the daemon under test: every file it opens under a root written to a log (tests/open_count.c)
OPEN_COUNT = tests/open-count.so
FORMAT_TEST = tests/format-test
HISTORY_TEST = tests/history-test
PROC_TEST = tests/proc-test
PROC_TERM_TEST = tests/proc-term-test
CONF_TEST = tests/conf-test
MULTIARCH_TEST = tests/multiarch-test
PLANNER_TEST = tests/planner-test
PLACEMENT_TEST = tests/placement-test
QUALCOST_TEST = tests/qualcost-test
# the test counts the queries src/qualcost.c asks of the reader, refuses one, makes one fail, and reads the store as a reader older than the
# optional pqdb_own_chain_of does (tests/qualcost_test.c). -fno-lto: with a package's link-time optimisation the calls
# between the files of one link are resolved before ld wraps them, and the test counts nothing
QUALCOST_WRAP = -fno-lto -Wl,--wrap=pqdb_each -Wl,--wrap=pqdb_pin_of -Wl,--wrap=pqdb_own_chain_of -Wl,--wrap=pqdb_verdict_of -Wl,--wrap=dlsym
RELAY_TEST = tests/relay-test
CLAIM_TEST = tests/claim-test
GESTURE_ALLOC_TEST = tests/gesture-alloc-test
LV2_ALLOC_TEST = tests/lv2-alloc-test
VERBS_ALLOC_TEST = tests/verbs-alloc-test
RELAY_SEQ_TEST = tests/relay-seq-test
TRANSFORMS_TEST = tests/transforms-test
PROBE = plugin-hostd-probe
PROBE_LOCK = plugin-hostd-probe-lock.so

PKG_CONFIG ?= pkg-config
# the organisation the workflows name (tests/no_pins.py, tests/sabotage.py): CI sets it, a box or a desk gets it here
export GITHUB_REPOSITORY_OWNER ?= Open-Mixer

# a plugin-hostd-protocol checkout, used when pkg-config finds no installed plugin-hostd-protocol
PROTOCOL_DIR ?= ../plugin-hostd-protocol

# the protocol library, plugin-hostd-protocol: pkg-config when it is installed, a checkout of it otherwise. Beside the
# library: the scenario corpus and the source of its runner (the jack test), and the protocol page the verb table is
# read from
ifeq ($(shell $(PKG_CONFIG) --exists plugin-hostd-protocol && echo true), true)
PROTOCOL_CFLAGS = $(shell $(PKG_CONFIG) --cflags plugin-hostd-protocol)
PROTOCOL_LIBS = $(shell $(PKG_CONFIG) --libs plugin-hostd-protocol)
PROTOCOL_SCENARIOS = $(shell $(PKG_CONFIG) --variable=scenarios plugin-hostd-protocol)
PROTOCOL_RUNNER = $(shell $(PKG_CONFIG) --variable=runner plugin-hostd-protocol)
PROTOCOL_PAGE = $(shell $(PKG_CONFIG) --variable=protocoldoc plugin-hostd-protocol)
PROTOCOL_JSON = $(shell $(PKG_CONFIG) --variable=protocoljson plugin-hostd-protocol)
MODHOST_JSON = $(shell $(PKG_CONFIG) --variable=modhostjson plugin-hostd-protocol)
IDENTITY_RATCHET ?= $(shell $(PKG_CONFIG) --variable=identityratchet plugin-hostd-protocol)
else
PROTOCOL_LIB = $(PROTOCOL_DIR)/libplugin-hostd-protocol.so
PROTOCOL_CFLAGS = -I$(PROTOCOL_DIR)/include
# the checkout's library is not installed: the binary finds it there through its rpath
PROTOCOL_LIBS = -L$(PROTOCOL_DIR) -lplugin-hostd-protocol -Wl,-rpath,$(abspath $(PROTOCOL_DIR))
PROTOCOL_SCENARIOS = $(PROTOCOL_DIR)/tests/host-scenarios.txt
PROTOCOL_RUNNER = $(PROTOCOL_DIR)/tests/host_scenarios.c
PROTOCOL_PAGE = $(PROTOCOL_DIR)/doc/protocol.md
PROTOCOL_JSON = $(PROTOCOL_DIR)/protocol/plugin-hostd.json
MODHOST_JSON = $(PROTOCOL_DIR)/protocol/mod-host.json
IDENTITY_RATCHET ?= $(PROTOCOL_DIR)/tools/identity-ratchet.py
endif

# The declared protocol is plugin-hostd-protocol's (0.5.0 or later, before 0.6), never this tree's: <plugin-hostd-protocol/surface.h> and
# the headers it includes are found through PROTOCOL_CFLAGS, after this tree's -Iinclude (which holds the
# vocabulary of data/, and in a scratch tree of tests/sabotage.py a changed copy of the protocol headers); the JSON of
# protocol.h (PROTOCOL_JSON) and mod-host's (MODHOST_JSON) are its files. make check-no-protocol-copy fails when a copy
# of any of them is back in this tree.
# The installed package's includedir comes first: pkg-config's Cflags drop a system directory such as /usr/include,
# where the headers are since the naming standard, so the -I list alone names no directory there.
PROTOCOL_INCLUDEDIR = $(shell $(PKG_CONFIG) --variable=includedir plugin-hostd-protocol 2>/dev/null)
PROTOCOL_INCLUDE = $(firstword $(foreach d,$(PROTOCOL_INCLUDEDIR) $(patsubst -I%,%,$(filter -I%,$(PROTOCOL_CFLAGS))),$(if $(wildcard $(d)/plugin-hostd-protocol/surface.h),$(d))))
# what is built from them depends on them, and on a scratch copy of them in include/plugin-hostd/ where one is
PROTOCOL_HEADERS = $(wildcard include/plugin-hostd/*.h $(PROTOCOL_INCLUDE)/plugin-hostd/*.h)

# omx-contract's C header (omx-contract-devel, libomx-contract-dev): the protocol's
# parameter scales are read from it; CONTRACT_CFLAGS=-I<dir> for a header that is not installed
CONTRACT_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags omx-contract 2>/dev/null)
# omx-dsp's rendered definitions (omx-dsp-devel, libomxdsp-dev): the probe runner's default rates are its ORACLE_FLOOR_RATES
# (the oracle rates left omx-contract for omx-dsp); its include directory only, none of its floating-point flags
OMXDSP_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags-only-I omx-dsp 2>/dev/null)

# the qualification store's interface is this tree's own, <plugin-hostd/pqdb.h> (include/plugin-hostd/pqdb.h, shipped in
# plugin-hostd-devel; owner ruling 2026-12-17, plugin-hostd#26): plugin-qualification-db implements it, and neither this
# build nor its tests name a package of the reader. The daemon is NOT linked with the reader (plugin-hostd#454; owner
# 2026-12-06: the reader and the records are optional): src/pqdb_load.c loads PQDB_SONAME when the store is first asked
# for, and with no reader installed every plugin has no verdict from the store and is qualified when it is added.
# The test builds load PQDB_TEST_SONAME instead: the test double of the reader (tests/pqdb_double.c), which reads the
# fixtures of tests/qual_fixture.py. plugin-qualification-db's CI runs the same tests as the reader against the daemon:
# PQDB_TEST_SONAME=libplugin-qualification-db.so.0 and QUAL_FIXTURE_WRITER naming its own writer of a real store
PQDB_DOUBLE = tests/libpqdb-double.so
PQDB_TEST_SONAME ?= $(abspath $(PQDB_DOUBLE))
# the variable PQDB_TEST_SONAME names the reader at run time too (src/pqdb_load.c, PQDB_SONAME_ENV; test builds only,
# tests/no_test_seam.py holds the packaged daemon to none)
PQDB_TEST_DEF = -DPQDB_SONAME='"$(PQDB_TEST_SONAME)"' -DPQDB_SONAME_ENV='"PQDB_TEST_SONAME"'

$(PQDB_DOUBLE): tests/pqdb_double.c include/plugin-hostd/pqdb.h
	$(CC) -Iinclude $(CFLAGS) -Werror -shared -o $@ tests/pqdb_double.c $(CJSON_LIBS)

# the descriptions store's reader, omx-panel's libomx-panel-db (<omx-panel/db.h>, omx-panel-db-devel,
# libomx-panel-db-dev): the daemon reads a plugin's port groups and its key through it (src/descriptions.c). Required: a
# build with no store library has no description_get to answer. Its command, omx-panel-db, writes the tests' stores
PANEL_STORE_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags omx-panel-db)
PANEL_STORE_LIBS ?= $(shell $(PKG_CONFIG) --libs omx-panel-db)

# CLAP headers for the test plugin: pkg-config when clap-devel is installed, CLAP_CFLAGS=-I<dir> otherwise
CLAP_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags clap 2>/dev/null)

# cJSON (cjson-devel, libcjson-dev): what reads every JSON document here, the probe runner's child lines and the format tables
CJSON_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags libcjson)
CJSON_LIBS ?= $(shell $(PKG_CONFIG) --libs libcjson)

# default compiler and linker flags
CFLAGS += $(CJSON_CFLAGS)
CFLAGS += -O2 -Wall -Wextra -std=gnu99 -fPIC -D_GNU_SOURCE -pthread -Wno-format-truncation
CFLAGS += -Werror=implicit-function-declaration -Werror=return-type

ifeq ($(DEBUG), 1)
   CFLAGS += -O0 -g -DDEBUG
else
   CFLAGS += -fvisibility=hidden
   LDFLAGS += -s
endif

# <plugin-db/pin.h>: the pins, the layout digests, and what its SHA-256 links (plugin-db.pc requires libcrypto)
PIN_CFLAGS := $(shell $(PKG_CONFIG) --cflags plugin-db)
PIN_LIBS := $(shell $(PKG_CONFIG) --libs plugin-db)
INCS = -Iinclude $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) $(DOMAIN_CFLAGS) $(PANEL_STORE_CFLAGS)

# the machine domain and the qualification domain (plugin-qualification-contract's, installed) are read at start-up
# through omx-contract's C loader (libomx-contract-domain) (src/domain_words.c, src/machine.c,
# src/qualification_words.c); of the machine domain only the codes of the items marked x-c-codes (the band counts and the
# family ids of src/machine.h) are rendered, include/plugin-qualification/machine_codes.h (the domain's owner names the
# directory). The probe and the generator read OMX_CONTRACT_PATH (their test entry: a ':' list, the first
# directory holding the domain wins) and the daemon the installed contract directory only; the tests of this tree run the
# CLIs over this checkout's own documents, the installed contract directory after it
DOMAIN_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags omx-contract-domain 2>/dev/null)
DOMAIN_LIBS ?= $(shell $(PKG_CONFIG) --libs omx-contract-domain 2>/dev/null)
INSTALLED_CONTRACT_DIR := $(shell $(PKG_CONFIG) --variable=contractdir omx-contract 2>/dev/null)
# the caller's own OMX_CONTRACT_PATH, before this checkout's contract.d joins it: what a recipe that stages the package
# plugin-hostd itself reads beside its staging (the checkout's contract.d/plugin-hostd/ holds the nested domains and no
# MANIFEST.json, so as a contract directory it is a package with no manifest)
CALLER_CONTRACT_PATH := $(strip $(OMX_CONTRACT_PATH))
# the machine and qualification domains are plugin-qualification-contract's: each document as the loader finds it, in the
# caller's OMX_CONTRACT_PATH first, else the installed contract directory; this checkout holds no copy. need_doc is the
# recipe line that refuses by name when one is found in neither
domain_doc = $(firstword $(foreach d,$(subst :, ,$(CALLER_CONTRACT_PATH)) $(INSTALLED_CONTRACT_DIR),$(wildcard $(d)/$(1)/$(1).json)))
need_doc = @test -n "$(2)" || { echo "$@: no $(1)/$(1).json in OMX_CONTRACT_PATH or $(INSTALLED_CONTRACT_DIR): install plugin-qualification-contract" >&2; exit 1; }
MACHINE_DOC := $(call domain_doc,machine)
QUALIFICATION_DOC := $(call domain_doc,qualification)
export OMX_CONTRACT_PATH := $(strip $(OMX_CONTRACT_PATH)$(if $(strip $(OMX_CONTRACT_PATH)),:)$(CURDIR)/contract.d$(if $(INSTALLED_CONTRACT_DIR),:$(INSTALLED_CONTRACT_DIR)))

LDFLAGS += -Wl,--no-undefined

# source and object files
SRC = src/main.c src/conf.c src/proc.c src/confine.c src/supervisor.c src/verbs.c src/pins.c src/pin_words.c src/relay.c src/formats.c src/lv2.c \
      src/added.c src/descriptors.c src/descriptions.c src/proctree.c src/describe.c src/transforms.c src/json.c src/fsutil.c src/writer.c src/domain_words.c src/machine.c src/history.c src/planner.c src/qualcost.c src/pqdb_load.c src/placement.c src/session.c src/words.c src/qualify.c src/observe.c src/monitor.c src/floors.c src/claim.c src/server_env.c
OBJ = $(SRC:.c=.o)

# the C names of the words of this tree's domains plugin-hostd/grouping and plugin-hostd/history (contract.d/plugin-hostd/), rendered by omx-contract
# (render-verbs below); the daemon's verbs and reply codes are rendered in plugin-hostd-protocol, beside protocol.h
RENDERED = include/plugin-hostd/vocabulary.h
# the error words of the extension errors: every refusal number the protocol declares a code for, written at build time
# from plugin-hostd-protocol's JSON of the protocol (beside PROTOCOL_JSON) and never committed (src/session.c)
.DEFAULT_GOAL := all
REPLY_WORDS = src/reply_words.h
$(REPLY_WORDS): $(dir $(PROTOCOL_JSON))plugin-hostd-protocol.json tools/reply-words.py
	python3 tools/reply-words.py $< > $@.tmp && mv $@.tmp $@

# the packages the daemon runs against and the version it needs of each (src/floors.c): packaging/deps.txt's rows the
# spec's plugin-hostd package requires, written at build time and never committed
FLOOR_ROWS = src/floor_rows.h
$(FLOOR_ROWS): packaging/deps.txt packaging/plugin-hostd.spec tools/floor-rows.py
	python3 tools/floor-rows.py packaging/deps.txt packaging/plugin-hostd.spec > $@.tmp && mv $@.tmp $@

# default build
all: $(PROG) $(PROBE) $(PROBE_LOCK)

$(PROG): $(OBJ) $(PROTOCOL_LIB)
	$(CC) $(OBJ) $(PROTOCOL_LIBS) $(LDFLAGS) -pthread $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) -lm -o $@  # READER-LINK-MARK

# the test build of the daemon, never installed or packaged: src/main.c compiled with OMX_CONTRACTDIR, the one directory it
# reads the machine domain from (the packaged daemon reads the installed contract directory only, no path and no
# environment variable). TEST_CONTRACT_TREE holds the installed machine domain (MACHINE_DOC) and the installed
# qualification domain (QUALIFICATION_DOC, whose groupable codes the store's reader reads at open) beside it;
# tests/contract-empty holds no domain, for the refusal arm of tests/machine_domain.py
TEST_CONTRACT_TREE = $(CURDIR)/tests/contract-tree
TEST_CONTRACT_EMPTY = $(CURDIR)/tests/contract-empty
TEST_OBJ = $(filter-out src/main.o src/pqdb_load.o,$(OBJ)) src/main-test.o src/pqdb_load-test.o
TEST_OBJ_EMPTY = $(filter-out src/main.o src/pqdb_load.o,$(OBJ)) src/main-test-empty.o src/pqdb_load-test.o
PROG_TEST = tests/plugin-hostd-test
PROG_TEST_EMPTY = tests/plugin-hostd-test-empty

$(TEST_CONTRACT_TREE): $(MACHINE_DOC) $(QUALIFICATION_DOC)
	$(call need_doc,machine,$(MACHINE_DOC))
	$(call need_doc,qualification,$(QUALIFICATION_DOC))
	@test -f "$(CONTRACTDIR)/lv2/lv2.json" || { echo "$@: no $(CONTRACTDIR)/lv2/lv2.json: install plugin-db-contract (the LV2 unit ids a port's unit reads)" >&2; exit 1; }
	rm -rf $@
	mkdir -p $(TEST_CONTRACT_TREE)
	cp -r $(patsubst %/,%,$(dir $(MACHINE_DOC) $(QUALIFICATION_DOC))) $(TEST_CONTRACT_TREE)/
	# plugin-db's domain lv2 as installed, whose LV2_UNIT_IDS give a port's unit its standard id (src/lv2.c, #215 M5)
	mkdir -p $(TEST_CONTRACT_TREE)/lv2 && cp $(CONTRACTDIR)/lv2/lv2.json $(TEST_CONTRACT_TREE)/lv2/
	# plugin-db's domain plugin-db as installed: a records base older than the store's reader is migrated on open, and
	# the migration checks the words it adds against it (test-clap-host-store, #373)
	mkdir -p $(TEST_CONTRACT_TREE)/plugin-db && cp $(CONTRACTDIR)/plugin-db/plugin-db.json $(TEST_CONTRACT_TREE)/plugin-db/

$(TEST_CONTRACT_EMPTY):
	mkdir -p $@

# and with OMX_QUALIFICATION_TEST_STORE, the other seam of the test builds: the qualification store is read from the file
# PLUGIN_HOSTD_TEST_QUALIFICATION_STORE (pqdb_open_at) instead of the installed one, so each test has a
# store of its own (tests/qual_fixture.py). A packaged daemon is built with neither: it opens the store of its scope (pqdb_open)
# and reads no path and no environment variable
src/main-test.o: src/main.c $(TEST_CONTRACT_TREE)
	$(CC) $(INCS) $(CFLAGS) $(DEPFLAGS) -DOMX_CONTRACTDIR='"$(TEST_CONTRACT_TREE)"' -DOMX_QUALIFICATION_TEST_STORE -c -o $@ src/main.c

src/main-test-empty.o: src/main.c $(TEST_CONTRACT_EMPTY)
	$(CC) $(INCS) $(CFLAGS) $(DEPFLAGS) -DOMX_CONTRACTDIR='"$(TEST_CONTRACT_EMPTY)"' -DOMX_QUALIFICATION_TEST_STORE -c -o $@ src/main.c

# the reader of the test builds: the double (PQDB_TEST_SONAME), never the installed library
src/pqdb_load-test.o: src/pqdb_load.c
	$(CC) $(INCS) $(CFLAGS) $(DEPFLAGS) $(PQDB_TEST_DEF) -c -o $@ src/pqdb_load.c

$(PROG_TEST): $(TEST_OBJ) $(PROTOCOL_LIB) $(PQDB_DOUBLE)
	$(CC) $(TEST_OBJ) $(PROTOCOL_LIBS) $(LDFLAGS) -pthread $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) -lm -o $@

$(PROG_TEST_EMPTY): $(TEST_OBJ_EMPTY) $(PROTOCOL_LIB) $(PQDB_DOUBLE)
	$(CC) $(TEST_OBJ_EMPTY) $(PROTOCOL_LIBS) $(LDFLAGS) -pthread $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) -lm -o $@

# the probe runner: it loads no plugin and links nothing of the daemon or of the protocol library
# describe reads the installed table of a format by default (docs/formats.md)
PROBE_SRC = src/probe.c src/confine.c src/probe_cgroup.c src/json.c src/describe.c src/transforms.c src/machine.c src/probe_words.c src/scan_words.c src/domain_words.c src/qualification_words.c
$(PROBE): $(PROBE_SRC) $(wildcard src/*.h) $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) -Iinclude $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) -Isrc $(CONTRACT_CFLAGS) $(OMXDSP_CFLAGS) $(DOMAIN_CFLAGS) $(CFLAGS) -D_GNU_SOURCE -DPROBE_VERSION='"$(VERSION)"' \
	  -DPROBE_CONTRACTDIR='"$(CONTRACTDIR)"' \
	  -DPROBE_PROTOCOL_DOC='"$(DATADIR)/plugin-hostd/probe-protocol.json"' -DPROBE_LOCK_PRELOAD='"$(LIBEXECDIR)/plugin-hostd/probe-lock.so"' -o $@ $(PROBE_SRC) -lm $(PIN_LIBS) $(DOMAIN_LIBS) $(CJSON_LIBS)

# the probe's lock preload (src/probe_lock.c): preloaded into the measured child only, it locks the child's memory before
# its main; installed where the runner looks for it by default, $(LIBEXECDIR)/plugin-hostd/probe-lock.so
$(PROBE_LOCK): src/probe_lock.c src/probe_lock.h
	$(CC) $(CFLAGS) -shared -o $@ src/probe_lock.c $(LDFLAGS)

ifneq ($(PROTOCOL_LIB),)
$(PROTOCOL_LIB):
	$(MAKE) -C $(PROTOCOL_DIR) libplugin-hostd-protocol.so
endif

# the declared protocol is compiled into every object
$(OBJ) src/main-test.o src/main-test-empty.o: $(PROTOCOL_HEADERS) $(RENDERED) $(REPLY_WORDS) $(FLOOR_ROWS)

# the daemon's --version is the spec's Version: (VERSION above), passed in, never written in src/main.c; a raise
# rebuilds it. VERSION_DEF is the flag where a recipe runs it, VERSION_DEF_Q inside a double-quoted flag list a test script
# splits (as OMX_CONTRACTDIR is passed there): every compile of src/main.c takes one, the test daemons that compile each
# source in a loop and the sabotages that compile main.c again too
VERSION_DEF = -DVERSION='"$(VERSION)"'
VERSION_DEF_Q = -DVERSION='\"$(VERSION)\"'
src/main.o src/main-test.o src/main-test-empty.o: INCS += $(VERSION_DEF)
src/main.o src/main-test.o src/main-test-empty.o: packaging/plugin-hostd.spec

# the host class of the history is the probe's machine class: the machine domain's band words; the JSON string literals of the
# daemon and the probe are spelled by omx-contract's one writer, <omx-contract/json_write.h> (check-no-json-escape-loop)
src/machine.o src/json.o src/transforms.o: INCS += $(CONTRACT_CFLAGS)

# the headers an object is built from: the compiler writes them beside it (src/<name>.d), never a list by hand, so a changed
# header compiles every source that reads it, through other headers too (test-header-deps)
DEPFLAGS = -MMD -MP
HEADER_DEPS = $(wildcard src/*.d tests/installed/*.d)
-include $(HEADER_DEPS)

# meta-rule to generate the object files
%.o: %.c
	$(CC) $(INCS) $(CFLAGS) $(DEPFLAGS) -c -o $@ $<

# install rule
PREFIX = /usr/local
BINDIR = $(PREFIX)/bin

MANDIR = $(PREFIX)/share/man/man1

DATADIR = $(PREFIX)/share
INCLUDEDIR = $(PREFIX)/include
LIBEXECDIR = $(PREFIX)/libexec

install: $(PROG) $(PROBE) $(PROBE_LOCK) install_man install_units install_protocol install_vocabulary_domains install_tests
	install -d $(DESTDIR)$(BINDIR)
	install -m 755 $(PROG) $(DESTDIR)$(BINDIR)
	install -m 755 $(PROBE) $(DESTDIR)$(BINDIR)
	install -d $(DESTDIR)$(LIBEXECDIR)/plugin-hostd
	install -m 644 $(PROBE_LOCK) $(DESTDIR)$(LIBEXECDIR)/plugin-hostd/probe-lock.so

# what this tree declares beside the protocol (the protocol itself is plugin-hostd-protocol's): the schema of the probe
# output (the preset file's is omx-clap's domain omx-clap/preset since 0.26.0, owner ruling 2026-12-18), the pin header and the vocabulary of data/, their pkg-config file, and the pins_dir other
# packages drop their pins in
install_protocol:
	install -d $(DESTDIR)$(DATADIR)/plugin-hostd
	install -m 644 protocol/probe-output.schema.json $(DESTDIR)$(DATADIR)/plugin-hostd/probe-output.schema.json
	install -m 644 protocol/probe-protocol.json $(DESTDIR)$(DATADIR)/plugin-hostd/probe-protocol.json
	install -d $(DESTDIR)$(DATADIR)/plugin-hostd/pins.d
	install -d $(DESTDIR)$(INCLUDEDIR)/plugin-hostd
	install -m 644 $(RENDERED) $(DESTDIR)$(INCLUDEDIR)/plugin-hostd/
	install -m 644 include/plugin-hostd/pqdb.h $(DESTDIR)$(INCLUDEDIR)/plugin-hostd/
	install -d $(DESTDIR)$(DATADIR)/pkgconfig
	sed -e 's,@PREFIX@,$(PREFIX),g' -e 's,@VERSION@,$(VERSION),g' protocol/plugin-hostd.pc.in > $(DESTDIR)$(DATADIR)/pkgconfig/plugin-hostd.pc
	chmod 644 $(DESTDIR)$(DATADIR)/pkgconfig/plugin-hostd.pc

# the domains the vocabulary renders (VOCABULARY_DOMAINS: plugin-hostd/grouping, plugin-hostd/history), the only ones this
# tree declares, installed to <contractdir>/<domain>/ by the domain mode of omx-contract's installer and by nothing else,
# no copy of ours: plugin-hostd-contract ships them, and a reader of the words (plugin-hostd-protocol's clients) reads
# them there. INSTALL_CONTRACT_DIR (below) names the installer: omx-contract's own when installed, a checkout's otherwise.
# The machine and qualification domains are plugin-qualification-contract's; the format tables of docs/formats.md are
# omx-clap's domains omx-clap/clap and omx-clap/lv2 (owner ruling 2026-12-17), installed by omx-clap-contract: describe
# reads them there, never from this tree
.PHONY: install_vocabulary_domains
install_vocabulary_domains:
	@test -n "$(INSTALL_CONTRACT_DIR)" || { echo "install_vocabulary_domains: no install-contract-dir.sh: install omx-contract-devel 3.22.0 or later, or set INSTALL_CONTRACT_DIR or OMX_CONTRACT_DIR" >&2; exit 1; }
	for d in $(VOCABULARY_DOMAINS); do sh $(INSTALL_CONTRACT_DIR) --domain contract.d/$$d $(DESTDIR)$(CONTRACTDIR) $(PROG) || exit 1; done

# the package plugin-hostd of omx-contract's contract directory, <contractdir>/plugin-hostd/: a MANIFEST.json
# naming this version and no file (this tree's contract is domains alone: the install script's --owner form), which is
# also what tells omx-contract's reader that the directory <contractdir>/plugin-hostd/ holds the domains
# plugin-hostd/<name> and is no domain of its own. A manifest lists the owner's top-level domains and this tree has none
# (the reader takes a domain name of one segment there), so --owner is given no domain and its list is empty: the
# installer writes that only beside the nested domains, which install_vocabulary_domains puts there first.
# plugin-hostd-contract ships it with the domains, and install-contract installs them too (the vocabulary
# domains): it is the whole of plugin-hostd-contract, which is what the contract-bootstrap action
# (Open-Mixer/.github#230) builds alone from it for a sibling's build. contractdir and the
# install script are omx-contract-devel's; a checkout of omx-contract (OMX_CONTRACT_DIR) stands in for the script when
# it is not installed. The contract directory has no schema-major level: the package is <contractdir>/plugin-hostd/,
# the directory its nested domains sit in, and the format is stated by the documents (x-omx-contract).
CONTRACTDIR = $(or $(shell $(PKG_CONFIG) --variable=contractdir omx-contract 2>/dev/null),$(DATADIR)/omx-contract/contract.d)
INSTALL_CONTRACT_DIR = $(firstword $(wildcard $(shell $(PKG_CONFIG) --variable=datadir omx-contract 2>/dev/null)/install-contract-dir.sh) $(wildcard $(OMX_CONTRACT_DIR)/tools/install-contract-dir.sh))

.PHONY: install-contract
install-contract: install_vocabulary_domains
	@test -n "$(INSTALL_CONTRACT_DIR)" || { echo "install-contract: no install-contract-dir.sh: install omx-contract-devel, or set OMX_CONTRACT_DIR to a checkout" >&2; exit 1; }
	sh $(INSTALL_CONTRACT_DIR) --owner $(PROG) $(VERSION) $(DESTDIR)$(CONTRACTDIR)

# the contract directory as a reader of it sees it: install-contract (the domains and the manifest) into a staging directory, then omx-contract validate
# of the staged package and domains together with the installed contract directory (omx-contract's own tables, omx-clap-core's)
# and the caller's OMX_CONTRACT_PATH, never this checkout's contract.d (its plugin-hostd/ is a package with no manifest),
# red on any table the installed schema refuses (#165; tests/format_coverage.py walks the schema for the words, never
# for the row keys). An absent omx-contract command is red, never a skip
.PHONY: check-contract-dir
check-contract-dir:
	@command -v $(OMX_CONTRACT) >/dev/null || { echo "$@: no $(OMX_CONTRACT) command: install omx-contract 3.2.0 or later" >&2; exit 1; }
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; \
	$(MAKE) --no-print-directory install-contract DESTDIR=$$tmp >/dev/null; \
	OMX_CONTRACT_PATH=$$tmp$(CONTRACTDIR)$(if $(CALLER_CONTRACT_PATH),:$(CALLER_CONTRACT_PATH)):$(CONTRACTDIR) $(OMX_CONTRACT) validate --installed

# the words of this tree's domains (VOCABULARY_DOMAINS), rendered by omx-contract as the package installs them, beside the packages of
# OMX_CONTRACT_PATH and of the installed contract directory: the C names the planner and the history read
# (vocabulary.h). `make render-verbs` writes them and records the omx-contract that rendered them
# (RENDERED_WITH), `make check-rendered` fails on any drift. A package build sets RENDERED_COMPARE=recorded: with
# another omx-contract than the recorded one installed the render is not compared and the check says so, so a tag
# builds the same after the channel moves on (#120); the default compares always. The daemon's verbs are
# plugin-hostd-protocol's, rendered there.
OMX_CONTRACT ?= omx-contract
# the grouping words are the domain plugin-hostd/grouping (contract.d/plugin-hostd/grouping): the planner's reasons are its
# words in its order, the vocabulary header is its render byte for byte, a renamed word in a scratch domain is the
# render's and the planner's, and plugin-hostd-protocol's Python client holds the same words (tests/grouping_domain.py)
.PHONY: test-grouping-domain test-history-domain
# the history keys are the domain plugin-hostd/history the same way: history_line writes its words in its order, the
# header is its render, a renamed key in a scratch domain is history_line's (tests/history_domain.py)
test-history-domain:
	OMX_CONTRACT='$(OMX_CONTRACT)' INSTALL_CONTRACT_DIR='$(INSTALL_CONTRACT_DIR)' \
	  CC='$(CC)' CFLAGS='$(PROTOCOL_CFLAGS) $(PIN_CFLAGS) $(CONTRACT_CFLAGS) $(DOMAIN_CFLAGS) $(CFLAGS)' \
	  LIBS='$(PROTOCOL_LIBS) $(PIN_LIBS) $(DOMAIN_LIBS) -lm' python3 tests/history_domain.py
test-grouping-domain: tests/planner-test
	OMX_CONTRACT='$(OMX_CONTRACT)' INSTALL_CONTRACT_DIR='$(INSTALL_CONTRACT_DIR)' \
	  CC='$(CC)' CFLAGS='$(CFLAGS) $(INCS)' python3 tests/grouping_domain.py
# the format tables are omx-clap's domains omx-clap/clap and omx-clap/lv2 (omx-clap-contract), read by describe from
# <contractdir>/omx-clap/<format>/<format>.json; this tree installs none of them (tests/format_domains.py)
.PHONY: test-format-domains
test-format-domains: $(PROBE)
	PROBE=./$(PROBE) MAKE='$(MAKE)' python3 tests/format_domains.py
# the domains whose words the vocabulary renders (contract.d/<domain>, each item's x-file the data path it came from):
# omx-contract's render reads each with --with-domain (repeated), rebuilding its data files into the package this tree
# installs, so the vocabulary renders as its data form did, its banner naming each domain's document
VOCABULARY_DOMAINS = plugin-hostd/grouping plugin-hostd/history
RENDERED_WITH = $(RENDERED).rendered-with
RENDERED_COMPARE ?= always
.PHONY: render-verbs check-rendered
render-verbs check-rendered:
	@test -n "$(INSTALL_CONTRACT_DIR)" || { echo "$@: no install-contract-dir.sh: install omx-contract-devel, or set OMX_CONTRACT_DIR to a checkout" >&2; exit 1; }
	@renderer=$$($(PKG_CONFIG) --modversion omx-contract 2>/dev/null); recorded=$$(cat $(RENDERED_WITH) 2>/dev/null || true); \
	if [ $@ = check-rendered ] && [ "$(RENDERED_COMPARE)" = recorded ] && [ -n "$$recorded" ] && [ "$$renderer" != "$$recorded" ]; then \
	  echo "$(RENDERED) is rendered with omx-contract $$recorded; $$renderer is installed: not compared"; exit 0; fi; \
	set -e; tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; \
	$(MAKE) --no-print-directory install-contract DESTDIR=$$tmp >/dev/null; \
	OMX_CONTRACT_PATH=$$tmp$(CONTRACTDIR)$(if $(CALLER_CONTRACT_PATH),:$(CALLER_CONTRACT_PATH)):$(CONTRACTDIR) \
	  $(OMX_CONTRACT) render --target c --package $(PROG) --installed $(foreach d,$(VOCABULARY_DOMAINS),--with-domain contract.d/$(d)) --out include $(if $(filter check-rendered,$@),--check); \
	if [ $@ = render-verbs ]; then test -n "$$renderer" || { echo "$@: pkg-config names no omx-contract version" >&2; exit 1; }; \
	  echo "$$renderer" > $(RENDERED_WITH); fi

# the machine domain's codes header (include/plugin-qualification/machine_codes.h) is the render of the items marked
# x-c-codes (MACHINE_CORE_BANDS, MACHINE_CLOCK_BANDS, MACHINE_FAMILIES; src/machine.h takes its counts and ids from it) of
# the installed document: validate and render --check
.PHONY: check-machine-codes
# (the machine domain, staged alone (the probe domain is plugin-hostd-protocol's): the qualification domain names plugin-hostd-protocol's domain pin, which a
# directory read alone cannot see; it is validated with the installed contract directory by check-contract-dir and
# tests/qualification_pin_from.py)
check-machine-codes:
	$(call need_doc,machine,$(MACHINE_DOC))
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; cp -r $(patsubst %/,%,$(dir $(MACHINE_DOC))) $$tmp/; \
	$(OMX_CONTRACT) validate --contract-dir $$tmp; \
	$(OMX_CONTRACT) render --target c --package machine --contract-dir $$tmp --out include --check

# the machine domain is a valid document, the codes header is its render, and the installed tree opens through the
# loader (tests/machine_domain.py; DOMAIN_CFLAGS and DOMAIN_LIBS name a loader that pkg-config does not find)
.PHONY: test-machine-domain
test-machine-domain: $(PROBE) $(PROG_TEST) $(PROG_TEST_EMPTY) tools/protocol-gen tests/probe-child tests/stress.clap
	OMX_CONTRACT='$(OMX_CONTRACT)' INSTALL_CONTRACT_DIR='$(INSTALL_CONTRACT_DIR)' PROBE=./$(PROBE) GEN=./tools/protocol-gen DAEMON=$(abspath $(PROG_TEST)) DAEMON_EMPTY=$(abspath $(PROG_TEST_EMPTY)) \
	  DOMAIN_CFLAGS='$(DOMAIN_CFLAGS)' DOMAIN_LIBS='$(DOMAIN_LIBS)' CONTRACT_CFLAGS='$(CONTRACT_CFLAGS)' python3 tests/machine_domain.py

# the probe domain (plugin-hostd-protocol's, read from its contract package) holds exactly the words the probe writes, the
# probe and the generated schema write the domain's words, and a missing or short one is refused by name at start-up (tests/probe_domain.py)
.PHONY: test-probe-domain
test-probe-domain: $(PROBE) tools/protocol-gen tests/probe-child tests/stress.clap
	OMX_CONTRACT='$(OMX_CONTRACT)' INSTALL_CONTRACT_DIR='$(INSTALL_CONTRACT_DIR)' PROBE=./$(PROBE) GEN=./tools/protocol-gen \
	  PROTOCOL_HEADER='$(PROTOCOL_INCLUDE)/plugin-hostd-protocol/surface.h' DOMAIN_CFLAGS='$(DOMAIN_CFLAGS)' DOMAIN_LIBS='$(DOMAIN_LIBS)' python3 tests/probe_domain.py

# the probe words are plugin-hostd-protocol's domain and this tree reads them from there (tests/probe_owner_test.py)
.PHONY: test-probe-owner
test-probe-owner:
	PROTOCOL_HEADER='$(PROTOCOL_INCLUDE)/plugin-hostd-protocol/surface.h' DOMAIN_CFLAGS='$(DOMAIN_CFLAGS)' DOMAIN_LIBS='$(DOMAIN_LIBS)' python3 tests/probe_owner_test.py

# plugin-db's words are read from plugin-db's own headers, never plugin-hostd-protocol's copy (#250, plugin-db#34):
# tests/plugin_db_words_home.py, with its sabotage arms
.PHONY: test-plugin-db-words-home
test-plugin-db-words-home:
	python3 -I tests/plugin_db_words_home.py --self-test

# a release build is reproducible at its tag (#120): tests/rendered_at_tag.sh
.PHONY: test-rendered-at-tag
test-rendered-at-tag:
	bash tests/rendered_at_tag.sh

# the tables cover their format (tests/format_coverage.py, docs/formats.md#the-coverage-test): every TERM of the format's
# domain (plugin-db's lv2, omx-clap's clap) and every row with a from, once per format, each field one row; then its
# sabotage arms, each red naming its field, among them a scratch domain without a term a row maps
.PHONY: test-format-coverage
test-format-coverage:
	python3 tests/format_coverage.py --contract-dir $(CONTRACTDIR) clap
	python3 tests/format_coverage.py --contract-dir $(CONTRACTDIR) lv2
	python3 tests/format_coverage.py --contract-dir $(CONTRACTDIR) --self-test

# THE STORE TESTS plugin-hostd-tests SHIPS (owner ruling 2026-12-17, "ship prebuilt tests"; and its ruling 3b: the reader's
# own CI never checks out or compiles a sibling's source). The qualcost test and the test daemon are built here for their
# installed place: the reader is the one the variable PQDB_TEST_SONAME names at run time (src/pqdb_load.c,
# PQDB_SONAME_ENV), the installed double (tests/pqdb_double.c) when it is unset; the contract directory is the installed
# one (no OMX_CONTRACTDIR, TEST_CONTRACT_TREE NULL); the fixture writer is the installed tests/qual_fixture.py, or the
# module QUAL_FIXTURE_WRITER names. $(TESTSDIR)/plugin-hostd-store-tests (its --help) runs them, and the store
# tests of the daemon suite (PLUGIN_HOSTD_TESTS=store, derived by tests/store_tests.py), over the reader --reader names:
# plugin-qualification-db's CI points it at the reader it has just built
TESTSDIR = $(LIBEXECDIR)/plugin-hostd/tests
STORE_TESTS_BUILD = tests/installed
STORE_TESTS_DEF = -DPQDB_SONAME='"$(TESTSDIR)/libpqdb-double.so"' -DPQDB_SONAME_ENV='"PQDB_TEST_SONAME"'
STORE_TESTS_BIN = $(STORE_TESTS_BUILD)/qualcost-test $(STORE_TESTS_BUILD)/plugin-hostd-test $(STORE_TESTS_BUILD)/plugin-hostd-store-tests
# the files of the daemon suite its store tests read (bench/scenarios.json, the planner gates' table, is installed beside)
STORE_TESTS_PY = tests/daemon_test.py tests/harness.py tests/declared.py tests/qual_fixture.py tests/scan_fixture.py \
                 tests/format_tables.py tests/store_tests.py
STORE_TESTS_SHIMS = $(SLOW_FSYNC) $(WAITID_COUNT) $(OPEN_COUNT)
STORE_TESTS_OBJ = $(filter-out src/main.o src/pqdb_load.o,$(OBJ)) $(STORE_TESTS_BUILD)/main.o $(STORE_TESTS_BUILD)/pqdb_load.o

$(STORE_TESTS_BUILD)/main.o: src/main.c packaging/plugin-hostd.spec
	@mkdir -p $(@D)
	$(CC) $(INCS) $(VERSION_DEF) $(CFLAGS) $(DEPFLAGS) -DOMX_QUALIFICATION_TEST_STORE -c -o $@ src/main.c

$(STORE_TESTS_BUILD)/pqdb_load.o: src/pqdb_load.c
	@mkdir -p $(@D)
	$(CC) $(INCS) $(CFLAGS) $(DEPFLAGS) $(STORE_TESTS_DEF) -c -o $@ src/pqdb_load.c

$(STORE_TESTS_BUILD)/plugin-hostd-test: $(STORE_TESTS_OBJ) $(PROTOCOL_LIB)
	$(CC) $(STORE_TESTS_OBJ) $(PROTOCOL_LIBS) $(LDFLAGS) -pthread $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) -lm -o $@

$(STORE_TESTS_BUILD)/qualcost-test: tests/qualcost_test.c src/qualcost.c src/qualcost.h src/pqdb_load.c src/json.c src/json.h include/plugin-hostd/pqdb.h $(PROTOCOL_HEADERS) $(RENDERED)
	@mkdir -p $(@D)
	$(CC) -Iinclude -Isrc $(PROTOCOL_CFLAGS) $(CONTRACT_CFLAGS) $(CFLAGS) -Werror $(STORE_TESTS_DEF) \
	    -DQUAL_FIXTURE='"$(TESTSDIR)/qual_fixture.py"' -DTEST_CONTRACT_TREE=NULL \
	    -o $@ tests/qualcost_test.c src/qualcost.c src/pqdb_load.c src/json.c $(QUALCOST_WRAP) $(PIN_LIBS) $(CJSON_LIBS) -pthread -ldl -lm

$(STORE_TESTS_BUILD)/plugin-hostd-store-tests: tests/plugin-hostd-store-tests.in
	@mkdir -p $(@D)
	sed -e 's|@TESTSDIR@|$(TESTSDIR)|g' -e 's|@PQDB_H@|$(INCLUDEDIR)/plugin-hostd/pqdb.h|g' \
	    -e 's|@PROBE@|$(BINDIR)/plugin-hostd-probe|g' -e 's|@VERSION@|$(VERSION)|g' $< > $@
	chmod 755 $@

.PHONY: store-tests check-tests-package check-store-tests-as-packaged
store-tests: $(STORE_TESTS_BIN) $(STORE_TESTS_SHIMS) $(PQDB_DOUBLE) $(FAKE)

# (after STORE_TESTS_BIN and STORE_TESTS_SHIMS: make expands a rule's prerequisites as it reads it, so a rule above
# their definitions depends on nothing of them and install copies files never built)
# the fake worker and the shell protocol client (lib/protocol.sh), for a program that drives plugin-hostd: away from $(BINDIR), where nothing runs it by chance.
# The Python client is the protocol's, python3-plugin-hostd-client (plugin-hostd-protocol issue 45): no copy here
install_tests: $(FAKE) $(STORE_TESTS_BIN) $(STORE_TESTS_SHIMS) $(PQDB_DOUBLE)
	install -d $(DESTDIR)$(TESTSDIR)
	install -m 755 $(FAKE) $(DESTDIR)$(TESTSDIR)/fake-host
	install -d $(DESTDIR)$(TESTSDIR)/lib
	install -m 644 tests/lib/protocol.sh $(DESTDIR)$(TESTSDIR)/lib
	# the store tests (STORE_TESTS_BIN below): the runner, the two test builds, the double, the shims and the suite's files
	install -m 755 $(STORE_TESTS_BIN) $(DESTDIR)$(TESTSDIR)
	install -m 755 $(PQDB_DOUBLE) $(STORE_TESTS_SHIMS) $(DESTDIR)$(TESTSDIR)
	install -m 644 $(STORE_TESTS_PY) $(DESTDIR)$(TESTSDIR)
	install -d $(DESTDIR)$(LIBEXECDIR)/plugin-hostd/bench
	install -m 644 bench/scenarios.json $(DESTDIR)$(LIBEXECDIR)/plugin-hostd/bench

# every file install_tests installs has one owner in the spec and in debian, the runner among them
# (tests/tests_package_files.py), and the store tests are derived from the daemon suite (tests/store_tests.py)
check-tests-package: store-tests
	python3 tests/store_tests.py --self-test
	python3 tests/store_tests.py tests/daemon_test.py > /dev/null
	python3 tests/tests_package_files.py --self-test
	@set -e; t=$$(mktemp -d); trap 'rm -rf $$t' EXIT; $(MAKE) -s install_tests DESTDIR=$$t PREFIX=/usr >/dev/null; \
	  python3 tests/tests_package_files.py $$t

# the store tests as a package builds and runs them: the tree built with the package's flags (rpm's, dpkg's elsewhere) and
# link-time optimisation, whether the distribution asks for it or not, installed under a directory of its own, and
# plugin-hostd-store-tests run from there over the double. A build without those flags cannot see a test they break
PACKAGE_FLAGS = $(shell rpm --eval '%{?build_$(1)}' 2>/dev/null || dpkg-buildflags --get $(2) 2>/dev/null)
check-store-tests-as-packaged:
	@set -e; t=$$(mktemp -d); trap 'rm -rf $$t' EXIT; mkdir $$t/tree; tar c --exclude=./.git . | tar x -C $$t/tree; \
	  $(MAKE) -s -C $$t/tree clean; \
	  CFLAGS='$(call PACKAGE_FLAGS,cflags,CFLAGS) -flto=auto -ffat-lto-objects' LDFLAGS='$(call PACKAGE_FLAGS,ldflags,LDFLAGS)' \
	    $(MAKE) -s -C $$t/tree install PREFIX=$$t/usr > $$t/build.log 2>&1 || { cat $$t/build.log; exit 1; }; \
	  $$t/usr/libexec/plugin-hostd/tests/plugin-hostd-store-tests
TEST_ALL += check-store-tests-as-packaged

# the man pages carry @VERSION@ in their .TH line: the spec's Version: is written in at install and in the published
# reference, never kept by hand (MAN_SUBST)
# plugin-hostd-jalv starts a daemon of its own for one plugin, and a sound server has one daemon (src/claim.h): it is not
# installed, nor its page. Its source and its tests stay for the program that takes a plugin to the daemon that is there
MAN_PAGES = $(filter-out doc/plugin-hostd-jalv.1,$(wildcard doc/*.1))
MAN_SUBST = sed -e 's,@VERSION@,$(VERSION),g'
# the units that start the daemon with its sound server, a session's and the machine's, and the presets that enable them
UNITDIR = $(PREFIX)/lib/systemd
.PHONY: install_units
install_units:
	for k in user system; do \
	    install -d $(DESTDIR)$(UNITDIR)/$$k $(DESTDIR)$(UNITDIR)/$$k-preset && \
	    sed 's,^ExecStart=/usr/bin/,ExecStart=$(BINDIR)/,' packaging/systemd/$$k/plugin-hostd.service > $(DESTDIR)$(UNITDIR)/$$k/plugin-hostd.service && \
	    chmod 644 $(DESTDIR)$(UNITDIR)/$$k/plugin-hostd.service && \
	    install -m 644 packaging/systemd/$$k/80-plugin-hostd.preset $(DESTDIR)$(UNITDIR)/$$k-preset || exit 1; done

install_man:
	install -d $(DESTDIR)$(MANDIR)
	for f in $(MAN_PAGES); do $(MAN_SUBST) $$f > $(DESTDIR)$(MANDIR)/$${f##*/} && chmod 644 $(DESTDIR)$(MANDIR)/$${f##*/} || exit 1; done

# The declared protocol is plugin-hostd-protocol's: no copy of its tables, its JSON, its headers or their generators is
# back in this tree, and no header here declares what protocol.h declares (tests/no_protocol_copy.py, with its
# --self-test, which plants each kind of copy in a scratch tree and must see it red)
check-no-protocol-copy:
	python3 tests/no_protocol_copy.py
	python3 tests/no_protocol_copy.py --self-test

# The JSON string literals of the daemon and the probe are spelled by omx-contract's one writer,
# <omx-contract/json_write.h>: no C file of this tree carries an escape loop of its own (tests/no_json_escape_loop.py,
# with its --self-test, which plants each shape of loop in a scratch tree and must see it red)
check-no-json-escape-loop:
	python3 tests/no_json_escape_loop.py
	python3 tests/no_json_escape_loop.py --self-test

# $HOME and $XDG_STATE_HOME are read in src/home.h alone: no other C file of the daemon or its tools reads either, tests a
# "~" folder by hand or spells the per-user state folder (tests/no_home_read.py, with its --self-test, which plants each
# shape of copy in a scratch tree and must see it red)
check-no-home-read:
	python3 tests/no_home_read.py
	python3 tests/no_home_read.py --self-test

# An item's x-since is the version of its domain document that added it, never a release of a package or of omx-contract
# (tests/domain_x_since.py, with its --self-test, which plants each wrong x-since in a scratch copy and must see it red)
check-domain-x-since:
	python3 tests/domain_x_since.py
	python3 tests/domain_x_since.py --self-test

# No tracked file points into a private repository, issue, branch or path: Open-Mixer/.github's private-refs check, from a
# checkout of it (OPENMIXER_DOTGITHUB, else the cache clone, $(HOME)/.cache/omx/openmixer-dotgithub); CI runs it through the public-sources-check workflow.
OPENMIXER_DOTGITHUB ?= $(HOME)/.cache/omx/openmixer-dotgithub
.PHONY: private-refs check-no-protocol-copy check-no-json-escape-loop check-no-home-read check-domain-x-since
private-refs:
	$(OPENMIXER_DOTGITHUB)/.github/actions/private-refs-check/check.sh .

# libFuzzer harnesses (fuzz/README.md): the command parser and dispatcher, src/verbs.c with the mod-host side replaced by
# a recorder, and the reply stream, src/relay.c with its sockets answered by the harness; clang with libFuzzer,
# AddressSanitizer and UndefinedBehaviorSanitizer, into build/fuzz/. Nothing of the ordinary build is touched.
#   make fuzz                  build every harness
#   make fuzz-run FUZZ_TIME=60 fuzz each one from its seed corpus; red on any crash
#   make fuzz-sabotage         each mutant of fuzz/sabotage/ must make its harness abort on a seed, in its own property
#   make fuzz-records          each check's mutant: record must make that check abort on its input: seed
#   make fuzz-coverage         the coverage witness: llvm-cov over the corpus, held to fuzz/coverage-floor.txt
#   make fuzz-corpus           write fuzz/corpus/ again from the declared protocol and the guide's examples
FUZZ_CC        ?= clang
FUZZ_TIME      ?= 60
FUZZ_BUILD     := build/fuzz
FUZZ_HARNESSES := command reply
FUZZ_SAN       := -fsanitize=address,undefined -fno-sanitize-recover=all
FUZZ_CFLAGS    := -O1 -g -std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -fno-omit-frame-pointer
FUZZ_INCS      := -Iinclude -Isrc -Ifuzz $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) $(CONTRACT_CFLAGS)
# what each harness is built from beside its own file: the command harness links the parser and the recorder, the
# reply harness includes src/relay.c itself
FUZZ_SRC_command := src/verbs.c src/session.c src/words.c src/pin_words.c src/writer.c src/fsutil.c fuzz/recorder.c
FUZZ_SRC_reply   :=
FUZZ_DEPS        := src/pin_words.c fuzz/fuzz.h fuzz/syntax.h fuzz/recorder.h src/relay.c src/verbs.h src/session.h $(REPLY_WORDS) $(PROTOCOL_HEADERS) $(RENDERED)

# the fuzz harnesses and what they are built from need no OpenSSL: they link none, and OSS Verify's builder, which builds
# them for its enrolment (theorem-labs/oss-verify#183), has no OpenSSL headers. Each source is compiled with an
# openssl/evp.h that fails put before every other include directory
test-fuzz-no-openssl: $(REPLY_WORDS)
	@set -e; for f in $(FUZZ_HARNESSES:%=fuzz/fuzz_%.c) $(FUZZ_SRC_command); do \
	  $(CC) -std=c11 -D_GNU_SOURCE -Werror -fsyntax-only -Itests/no-openssl $(FUZZ_INCS) $$f; \
	done
	@echo "ok   the fuzz harnesses and their sources build with no OpenSSL header"

$(FUZZ_BUILD)/fuzz_%: fuzz/fuzz_%.c $(FUZZ_DEPS) $(FUZZ_SRC_command)
	@mkdir -p $(dir $@)
	$(FUZZ_CC) $(FUZZ_CFLAGS) $(FUZZ_SAN) -fsanitize=fuzzer $(FUZZ_INCS) $< $(FUZZ_SRC_$*) -pthread -o $@ $(PIN_LIBS) $(PROTOCOL_LIBS)

fuzz: $(FUZZ_HARNESSES:%=$(FUZZ_BUILD)/fuzz_%)

fuzz-run: fuzz
	FUZZ_BUILD=$(FUZZ_BUILD) FUZZ_TIME=$(FUZZ_TIME) fuzz/run.sh $(FUZZ_HARNESSES)

fuzz-sabotage:
	FUZZ_BUILD=$(FUZZ_BUILD) MAKE="$(MAKE)" fuzz/sabotage.sh

# every check's comment names a one-line change and the seed on which that check aborts, or why it is not a property;
# each change is applied alone to the plain harness (fuzz/records.sh)
fuzz-records: $(REPLY_WORDS) $(RENDERED)
	FUZZ_BUILD=$(FUZZ_BUILD) FUZZ_CC=$(FUZZ_CC) FUZZ_SRC_command="$(FUZZ_SRC_command)" PROTOCOL_CFLAGS="$(PROTOCOL_CFLAGS)" PROTOCOL_LIBS="$(PROTOCOL_LIBS)" PIN_CFLAGS="$(PIN_CFLAGS) $(CONTRACT_CFLAGS)" PIN_LIBS="$(PIN_LIBS)" fuzz/records.sh

# every record's text is once on the line it names (fuzz/record-lines.sh): no compiler, so make test holds it, and a
# change to src/ that moves a recorded line is red in its own pull request, not first at the tag's make fuzz-records
# (46 of 49 records had gone stale by v0.26.1, fuzz-records red on five tags with nobody reading it)
test-fuzz-record-lines:
	sh fuzz/record-lines.sh

# the one list of what the command harness is built from, for a build outside this Makefile (OSS Verify's build.sh)
print-fuzz-src-command:
	@echo $(FUZZ_SRC_command)

# every harness links and exits 0 on every seed of its corpus in the ordinary build: $(CC), no libFuzzer, no sanitizer,
# fuzz/seed-driver.c as its main(). This is what a pull request's make test runs. A call of src/verbs.c the recorder
# does not answer is a link error here, not first at the tag's fuzz workflow and at OSS Verify's build
# (theorem-labs/oss-verify#183: sup_add_placed, sup_place, sup_rack_set, sup_rack_get, sup_pins_applied, every tag from
# v0.22.1 to v0.26.1 red in fuzz.yml with nobody reading it); a seed on which a check fires is red here too. The
# sanitizers and the mutants stay with make fuzz-run, fuzz-records and fuzz-sabotage.
FUZZ_SEED_BUILD := build/fuzz-seeds
test-fuzz-seeds: $(REPLY_WORDS) $(RENDERED)
	@set -e; mkdir -p $(FUZZ_SEED_BUILD); $(foreach h,$(FUZZ_HARNESSES), \
	  $(CC) -O1 -g -std=c11 -D_GNU_SOURCE -Werror=implicit-function-declaration $(FUZZ_INCS) -o $(FUZZ_SEED_BUILD)/fuzz_$(h) \
	      fuzz/fuzz_$(h).c fuzz/seed-driver.c $(FUZZ_SRC_$(h)) -pthread $(PIN_LIBS) $(PROTOCOL_LIBS); \
	  seeds=$$(find $(CURDIR)/fuzz/corpus/$(h) -type f | sort); \
	  [ -n "$$seeds" ] || { echo "test-fuzz-seeds: RED -- fuzz_$(h) has no seed"; exit 1; }; \
	  (cd $(FUZZ_SEED_BUILD) && ./fuzz_$(h) $$seeds) >$(FUZZ_SEED_BUILD)/$(h).log 2>&1 || \
	      { cat $(FUZZ_SEED_BUILD)/$(h).log; echo "test-fuzz-seeds: RED -- fuzz_$(h) did not exit 0 on every seed"; exit 1; }; \
	  echo "fuzz_$(h): $$(tail -1 $(FUZZ_SEED_BUILD)/$(h).log)";)
	@echo "ok   every fuzz harness links and exits 0 on every seed of its corpus"

# the coverage witness: the same harnesses without sanitizers, instrumented for llvm-cov, each run once over its seed
# corpus (-runs=0 executes the corpus and nothing else); the llvm-cov and llvm-profdata of FUZZ_CC's own LLVM
FUZZ_COV_BUILD := $(FUZZ_BUILD)/cov
FUZZ_COV_FLAGS := -O0 -g -std=c11 -D_GNU_SOURCE -fprofile-instr-generate -fcoverage-mapping
LLVM_COV       ?= llvm-cov
LLVM_PROFDATA  ?= llvm-profdata

$(FUZZ_COV_BUILD)/fuzz_%: fuzz/fuzz_%.c $(FUZZ_DEPS) $(FUZZ_SRC_command)
	@mkdir -p $(dir $@)
	$(FUZZ_CC) $(FUZZ_COV_FLAGS) -fsanitize=fuzzer $(FUZZ_INCS) $< $(FUZZ_SRC_$*) -pthread -o $@ $(PIN_LIBS) $(PROTOCOL_LIBS)

fuzz-coverage: $(FUZZ_HARNESSES:%=$(FUZZ_COV_BUILD)/fuzz_%)
	@set -e; for h in $(FUZZ_HARNESSES); do \
	  rm -f $(FUZZ_COV_BUILD)/$$h.profraw; \
	  LLVM_PROFILE_FILE=$(FUZZ_COV_BUILD)/$$h.profraw $(FUZZ_COV_BUILD)/fuzz_$$h -runs=0 fuzz/corpus/$$h/ \
	      >$(FUZZ_COV_BUILD)/$$h.log 2>&1 || \
	    { cat $(FUZZ_COV_BUILD)/$$h.log; echo "fuzz-coverage: fuzz_$$h failed on its own corpus"; exit 1; }; \
	  $(LLVM_PROFDATA) merge -sparse $(FUZZ_COV_BUILD)/$$h.profraw -o $(FUZZ_COV_BUILD)/$$h.profdata; \
	done
	@LLVM_COV=$(LLVM_COV) fuzz/coverage.sh $(FUZZ_COV_BUILD) $(FUZZ_HARNESSES)

# the seed corpus is written from plugin-hostd-protocol's JSON of the protocol and of mod-host's (PROTOCOL_JSON,
# MODHOST_JSON) and the send lines of docs/guide.md and docs/own-host.md, never from a network, and committed;
# fuzz-corpus-check fails when it is not what they give
fuzz-corpus:
	PROTOCOL_JSON=$(PROTOCOL_JSON) MODHOST_JSON=$(MODHOST_JSON) python3 fuzz/gen_corpus.py fuzz/corpus

fuzz-corpus-check:
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; \
	PROTOCOL_JSON=$(PROTOCOL_JSON) MODHOST_JSON=$(MODHOST_JSON) python3 fuzz/gen_corpus.py $$tmp; diff -r $$tmp fuzz/corpus; echo "the seed corpus is current"

.PHONY: fuzz fuzz-run fuzz-sabotage fuzz-records fuzz-coverage fuzz-corpus fuzz-corpus-check print-fuzz-src-command test-fuzz-seeds test-fuzz-record-lines

# clean rule
clean:
	@rm -f $(CLAIM_TEST) src/*.o src/*.d $(REPLY_WORDS) $(FLOOR_ROWS) $(PROG) $(PROG_TEST) $(PROG_TEST_EMPTY) $(PROBE) $(PROBE_LOCK) tests/probe-child tests/lv2-probe-child tests/rt_interpose.so tests/sched-refuse.so tests/plugin-hostd-plan-refused tests/plan-refused.out $(FAKE) $(SLOW_FSYNC) $(SLOW_JOIN) $(WAITID_COUNT) $(SCANDIR_LISTING) $(OPEN_COUNT) $(HISTORY_TEST) $(PROC_TEST) $(PROC_TERM_TEST) $(CONF_TEST) $(MULTIARCH_TEST) $(PLANNER_TEST) $(QUALCOST_TEST) $(RELAY_TEST) $(RELAY_SEQ_TEST) tests/relay-test-relay.o $(FORMAT_TEST) tests/plugin-hostd-alloc-fail $(GESTURE_ALLOC_TEST) $(LV2_ALLOC_TEST) tests/lv2-alloc-lv2.o $(VERBS_ALLOC_TEST) $(TRANSFORMS_TEST) $(GEN) tests/stress.clap tests/order.clap tests/jack_levels tests/host_scenarios $(LV2_FIXTURE) $(PLACEMENT_TEST) $(PQDB_DOUBLE)
	@rm -rf build tests/service-units $(TEST_CONTRACT_TREE) $(TEST_CONTRACT_EMPTY) tests/alloc-fail-objs tests/plan-refused-objs $(STORE_TESTS_BUILD)

# the daemon against workers that are not plugin hosts at all (tests/fake-host speaks the same protocol and can be
# made to die on cue): placement, forwarding, ledger, replay, attribution, the storm bound; no jack, no plugin
# SHA-256 is libcrypto's (plugin-db's pin.h, EVP_Digest): no tracked C source or header carries one of its own, found by the first
# of FIPS 180-4's round constants; the sabotage arm runs the same search over a planted copy, which must find it
SHA256_K0 = 0x428a2f98
.PHONY: test-no-sha256-copy
test-no-sha256-copy:
	@if git grep -nIi -e $(SHA256_K0) -- '*.c' '*.h' '*.S'; then echo "FAIL a SHA-256 of the tree's own; the digest is libcrypto's"; exit 1; fi
	@set -e; t=$$(mktemp -d); trap 'rm -rf $$t' EXIT; git init -q $$t; printf 'static const unsigned k[] = { 0x428A2F98 };\n' > $$t/sha.h; \
	git -C $$t add sha.h; if git -C $$t grep -qIi -e $(SHA256_K0) -- '*.c' '*.h' '*.S'; then :; else \
	  echo "FAIL the sabotage arm: a planted SHA-256 is not found"; exit 1; fi
	@echo "ok   SHA-256 is libcrypto's, and a planted copy is found"

# make test's prerequisites, and the groups CI runs as suites of their own (CI protocol rule 2):
# ci.yml runs `make $$(make -s print-test-words)`, `... print-test-soak` and `... print-test-rest`, and the three together are
# every prerequisite of test (print-test-rest is TEST_ALL less the other two, read when it runs, so a rule's `TEST_ALL +=`
# further down is in it). The order of test is TEST_ALL's, as it was. .omx/test-select maps paths to these suites.
# TEST_WORDS: the vocabulary, contract, domain and descriptor words, and the generated files that carry them
TEST_WORDS = test-plugin-db-words-home test-format-coverage test-verbs-declared check-rendered test-rendered-at-tag test-grouping-domain test-format-domains check-generated check-no-protocol-copy check-domain-x-since test-probe-schema test-vocabulary test-machine-domain test-probe-domain check-machine-codes test-probe-owner test-qualification-domain test-qualification-domain-owned test-qualification-pin-from test-contract test-perturb-contract test-consumer test-consumer-errors test-perturbation check-schema-ids test-install-schemas
# TEST_SOAK: the socket soak, the allocation sweeps and the timing under load
TEST_SOAK = test-socket test-alloc test-alloc-sweep test-timing-load
TEST_ALL = test-plugin-db-words-home test-bounded-install test-pi-chain-on-debs test-bundle-rule test-header-deps test-description test-no-sha256-copy test-fuzz-no-openssl test-fuzz-seeds test-fuzz-record-lines test-protocol-lib test-plan-refused test-sabotage-pool test-harness-ports test-history test-proc test-proc-term test-conf test-own-host-probe-teardown test-voices-cores-diag test-jalv-cwd test-jalv-front test-planner test-placement test-transforms test-format-coverage test-describe test-describe-pages test-relay test-alloc test-alloc-sweep test-format test-ready-connect test-ready-connect-sabotage test-bind test-bind-sabotage test-property-ledger test-property-ledger-sabotage test-daemon test-timing-load test-verbs-declared check-rendered test-rendered-at-tag test-grouping-domain test-format-domains check-generated check-no-protocol-copy check-no-json-escape-loop check-no-home-read check-domain-x-since test-probe-schema test-vocabulary test-machine-domain test-probe-domain check-machine-codes test-probe-owner test-qualification-domain test-qualification-domain-owned test-qualification-pin-from test-probe test-contract test-perturb-contract test-consumer test-consumer-errors test-perturbation check-readme check-own-host-page check-no-pins check-no-test-seam check-no-reader-build-dep check-tests-package check-ci-guards check-sabotage-fixtures check-sabotage-texts test-socket check-schema-ids test-install-schemas check-readme-facts test-pin-files test-search-path test-check-conf check-no-moved-packages test-no-backcompat check-identity test-verbs-contract test-claim
test: $(TEST_ALL)
.PHONY: test-verbs-contract print-test-words print-test-soak print-test-rest
test-verbs-contract:
	PROTOCOL_DIR=$(PROTOCOL_DIR) PROTOCOL_PAGE=$(PROTOCOL_PAGE) python3 tests/verbs_contract.py
print-test-words:
	@echo $(TEST_WORDS)
print-test-soak:
	@echo $(TEST_SOAK)
print-test-rest:
	@echo $(filter-out $(TEST_WORDS) $(TEST_SOAK),$(TEST_ALL))

# the protocol clients plugin-hostd-tests ships (tests/lib/), against a peer that frames by NUL, and their sabotage
# every package manager step in CI bounded: a hung mirror is a fast red naming it, never a hang to the job's timeout
.PHONY: test-bounded-install
test-bounded-install:
	python3 tests/bounded_install_test.py

.PHONY: test-pi-chain-on-debs
test-pi-chain-on-debs:
	python3 tests/pi_chain_on_debs_test.py

# the spike engine's patch comes from this repository's history, never a forge URL (the zynthian-chain job's fetch step)
.PHONY: test-spike-engine
test-spike-engine:
	python3 tests/spike_engine_test.py
TEST_ALL += test-spike-engine

# ci.yml's rpm job reads what the spec declares: the devel file list is %files devel, the clean root's rpms hold every
# same-build sibling a subpackage Requires (twice on 2026-12-17 the spec moved and the job's lists did not)
.PHONY: test-rpm-job-lists
test-rpm-job-lists:
	python3 tests/rpm_job_lists.py --self-test
	python3 tests/rpm_job_lists.py
TEST_ALL += test-rpm-job-lists

# systemd takes the units as they are installed, and they do not start the daemon again beside another one
.PHONY: test-service-units
test-service-units: $(PROG)
	rm -rf tests/service-units && $(MAKE) --no-print-directory install_units DESTDIR=tests/service-units PREFIX=/usr >/dev/null
	python3 tests/service_units.py tests/service-units $(PROG)
TEST_ALL += test-service-units

# the benchmark harness and the report writer, over documents and stand-ins: no host and no JACK server, half a minute
# together. bench.yml's dispatch run has the rest: the tests over a real server, the sabotage arms, one scenario per host
.PHONY: test-bench
test-bench:
	python3 -I -m unittest discover -s bench/report
	python3 -I bench/tests/test_bench.py
	python3 -I bench/tests/test_native.py
	python3 -I bench/tests/test_matrix.py
	python3 -I bench/tests/test_worker_profile.py
	python3 -I bench/tests/test_scene_load.py
	python3 -I tools/zynthian/test_matrix.py
TEST_ALL += test-bench

.PHONY: test-protocol-lib
test-protocol-lib:
	python3 tests/protocol_lib.py

# the pool tests/sabotage.py runs its arms in: their order, their trees, their ports, and one run side by side against one after the other
.PHONY: test-sabotage-pool
test-sabotage-pool:
	python3 tests/sabotage_pool_test.py

# the first connect after the ready line, many starts, no retry (issue 238)
test-ready-connect: $(PROG_TEST) $(FAKE)
	PLUGIN_HOSTD=./$(PROG_TEST) FAKE_HOST=./$(FAKE) python3 tests/ready_connect_test.py

# the same test against a daemon whose ready line goes out before its sockets exist: it must fail (issue 238)
.PHONY: test-ready-connect test-ready-connect-sabotage
test-ready-connect-sabotage: $(PROG_TEST) $(FAKE) $(TEST_CONTRACT_TREE)
	python3 tests/ready_connect_sabotage.py ./$(PROG_TEST) $(FAKE) "$(CC)" "$(CFLAGS) $(INCS) $(VERSION_DEF_Q) -DOMX_CONTRACTDIR='\"$(TEST_CONTRACT_TREE)\"' -DOMX_QUALIFICATION_TEST_STORE" "$(OBJ)" "$(PROTOCOL_LIBS) $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) $(LDFLAGS)"

# who reaches the ports: 127.0.0.1 by default and there the served users, other addresses only when asked
# (tests/bind_test.py; a second user needs root, a container's is enough), and the same test
# against a daemon built with each guard taken out, which must fail
.PHONY: test-bind test-bind-sabotage
test-bind: $(PROG_TEST) $(FAKE)
	PLUGIN_HOSTD=./$(PROG_TEST) FAKE_HOST=./$(FAKE) python3 tests/bind_test.py
test-bind-sabotage: $(PROG_TEST) $(FAKE) $(TEST_CONTRACT_TREE) $(OBJ)
	python3 tests/bind_sabotage.py ./$(PROG_TEST) $(FAKE) "$(CC)" "$(CFLAGS) $(INCS) $(VERSION_DEF_Q) -DOMX_CONTRACTDIR='\"$(TEST_CONTRACT_TREE)\"' -DOMX_QUALIFICATION_TEST_STORE" "$(OBJ)" "$(PROTOCOL_LIBS) $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) $(LDFLAGS)"

# the property ledger keyed per instance and symbol (tests/property_ledger_test.py, omx-clap#15), and the same test
# against a daemon built with the key losing the symbol, losing the instance, appending, or keeping nothing: each must fail
.PHONY: test-property-ledger test-property-ledger-sabotage
test-property-ledger: $(PROG_TEST) $(FAKE)
	PLUGIN_HOSTD=./$(PROG_TEST) FAKE_HOST=./$(FAKE) python3 tests/property_ledger_test.py
test-property-ledger-sabotage: $(PROG_TEST) $(FAKE) $(TEST_CONTRACT_TREE)
	python3 tests/property_ledger_sabotage.py ./$(PROG_TEST) $(FAKE) "$(CC)" "$(CFLAGS) $(INCS) $(VERSION_DEF_Q) -DOMX_CONTRACTDIR='\"$(TEST_CONTRACT_TREE)\"' -DOMX_QUALIFICATION_TEST_STORE" "$(TEST_OBJ)" "$(PROTOCOL_LIBS) $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) $(LDFLAGS)"

# the same without the verb table, which is read from the protocol page (PROTOCOL_PAGE)
test-daemon: $(PROG_TEST) $(FAKE) $(SLOW_FSYNC) $(WAITID_COUNT) $(OPEN_COUNT)
	PLUGIN_HOSTD=./$(PROG_TEST) FAKE_HOST=./$(FAKE) python3 tests/daemon_test.py

# the descriptions store (omx-panel docs/descriptions-store.md, section 7): groups from the store, description_get, the
# ask and description_changed, over a store of each test's own written with the installed omx-panel-db command
# (tests/description_test.py). Required here: a build host with no omx-panel-db fails it rather than skipping it
test-description: $(PROG_TEST) $(FAKE) $(OPEN_COUNT) $(PROBE) $(PROBE_LOCK) tests/probe-child tests/stress.clap
	DESCRIPTION_TEST_REQUIRED=1 PLUGIN_HOSTD=./$(PROG_TEST) FAKE_HOST=./$(FAKE) python3 tests/description_test.py

# a timing proof reads the load (ruling 2026-11-11): on a node loaded past its cores a missed bound warns, naming the
# load, for the gate to rerun on a quiet node; on a quiet node it fails (tests/timing_load_test.py, with a fake load)
test-timing-load:
	python3 tests/timing_load_test.py

# the ports the harness hands out are held until what it starts on them listens (tests/harness_ports_test.py)
test-harness-ports:
	python3 tests/harness_ports_test.py

# the declared verbs on the daemon's socket (tests/verbs_declared.py): each answers its declared reply and codes, the
# daemon answers no undeclared word itself, and a verb both hosts owe answers in one shape from both; omx-clap-core's
# declarations come from OMX_CONTRACT_PATH or the installed contract directory
test-verbs-declared: $(PROG_TEST) $(PROBE) $(FAKE)
	PLUGIN_HOSTD=./$(PROG_TEST) PROBE=./$(PROBE) FAKE_HOST=./$(FAKE) python3 tests/verbs_declared.py

# panel_get on the wire against the installed omx-clap-scan and omx-clap-host-tests' fixture plugins (OMX_CLAP_HOST_TESTS,
# below): its curve plugin publishes a panel and a parameter contract, its fake compressor no panel. A test lives in the
# repo of what it checks (owner ruling 2026-12-17): never on a product's plugins
test-panel-wire: $(PROG_TEST) $(PROBE) $(FAKE)
	OMX_CLAP_HOST_TESTS=$(OMX_CLAP_HOST_TESTS) PLUGIN_HOSTD=./$(PROG_TEST) PROBE=./$(PROBE) FAKE_HOST=./$(FAKE) python3 tests/panel_wire.py

$(FAKE): tests/fake_host.c src/verbs.h $(PROTOCOL_LIB)
	$(CC) $(INCS) $(CFLAGS) -Werror -o $@ $< $(PROTOCOL_LIBS) $(PIN_LIBS) -lm

$(SLOW_JOIN): tests/slow_join.c
	$(CC) -O2 -Wall -Wextra -fPIC -shared -o $@ $< -ldl

$(SLOW_FSYNC): tests/slow_fsync.c
	$(CC) $(CFLAGS) -Werror -shared -o $@ $< -ldl

$(WAITID_COUNT): tests/waitid_count.c
	$(CC) $(CFLAGS) -Werror -shared -o $@ $< -ldl

$(SCANDIR_LISTING): tests/scandir_listing.c
	$(CC) $(CFLAGS) -Werror -shared -o $@ $<

$(OPEN_COUNT): tests/open_count.c
	$(CC) $(CFLAGS) -Werror -shared -o $@ $< -ldl

# where the time of one add goes (plugin-hostd#422): a rack of LV2 plugins added under five settings, each changing one
# thing, and what one add opens; a measurement, never a verdict (tests/add_cost.py)
bench-add-cost: $(PROG_TEST) $(FAKE) $(OPEN_COUNT)
	PLUGIN_HOSTD=./$(PROG_TEST) FAKE_HOST=./$(FAKE) OPEN_COUNT_SHIM=./$(OPEN_COUNT) python3 tests/add_cost.py

# the command socket's framing, by omx-clap-core's socket_conformance.py. Which copy runs, in this order: the one
# SOCKET_CONFORMANCE names; ../omx-clap-core/tests/socket_conformance.py when an omx-clap-core checkout sits beside
# this one (a developer working on both runs the script being changed); else the one omx-clap-host-tests installs.
# The run prints the path it used.
SOCKET_CONFORMANCE ?= $(firstword $(wildcard ../omx-clap-core/tests/socket_conformance.py) /usr/libexec/omx-clap-host/tests/socket_conformance.py)
test-socket: $(PROG_TEST)
	PLUGIN_HOSTD=./$(PROG_TEST) SOCKET_CONFORMANCE=$(SOCKET_CONFORMANCE) ./tests/socket_e2e.sh

# a format registered only by the test goes through add, param, pin and remove; a row with a capability missing is refused
test-format: $(FORMAT_TEST) $(FAKE)
	PLUGIN_HOSTD_FORMAT_TEST_DIR=$${TMPDIR:-$${XDG_RUNTIME_DIR:-.}} ./$(FORMAT_TEST) ./$(FAKE)

# the daemon's parts without its main and its verbs: format_test calls the supervisor as the verbs do
FORMAT_OBJ = $(filter-out src/main.o src/verbs.o,$(OBJ))

$(FORMAT_TEST): tests/format_test.c $(FORMAT_OBJ) $(PROTOCOL_LIB)
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -o $@ tests/format_test.c $(FORMAT_OBJ) $(PROTOCOL_LIBS) -pthread $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) -lm


# the running history (src/history.c, the grouping-planner design note): its line grammar, its file, what its
# counts and its summary come to, against records written out by hand; and the host class it is kept under (src/machine.c)
test-history: $(HISTORY_TEST)
	./$(HISTORY_TEST)

$(HISTORY_TEST): tests/history_test.c src/history.c src/words.c src/words.h src/history.h src/fsutil.c src/fsutil.h src/writer.c src/writer.h src/machine.c src/machine.h src/domain_words.c src/domain_words.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) -Iinclude $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) -Isrc $(CONTRACT_CFLAGS) $(DOMAIN_CFLAGS) $(CFLAGS) -Werror -o $@ tests/history_test.c src/history.c src/words.c src/fsutil.c src/writer.c src/machine.c src/domain_words.c $(PROTOCOL_LIBS) $(PIN_LIBS) $(DOMAIN_LIBS) -lm

# tests/own_host_lv2_probe.py closes its JACK client on every exit path: run against a fake libjack whose realtime thread
# keeps firing the callback, a probe that skips the close dies with SIGSEGV at interpreter teardown
.PHONY: test-own-host-probe-teardown
test-own-host-probe-teardown:
	python3 tests/own_host_lv2_probe_teardown_test.py

# a jalv the bench and the Zynthian tools start, killed, leaves no jalvXXXXXX state directory where the caller stands
.PHONY: test-jalv-cwd
test-jalv-cwd:
	python3 tests/jalv_cwd_test.py

# tools/zynthian/voices-cores.py says why a run failed: the server's or the host's exit status and last log lines (#8)
.PHONY: test-voices-cores-diag
test-voices-cores-diag:
	python3 tests/voices_cores_diag.py

# src/proc.c's readers of /proc: the text the kernel writes, and this process's own files
test-proc: $(PROC_TEST)
	./$(PROC_TEST)

$(PROC_TEST): tests/proc_test.c src/proc.c src/proctree.c src/confine.c src/proc.h src/proctree.h src/confine.h src/conf.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -o $@ tests/proc_test.c src/proc.c src/proctree.c src/confine.c -pthread $(PIN_LIBS) $(DOMAIN_LIBS) -lm

# a worker the daemon gives up on is sent SIGTERM and has two seconds to leave before SIGKILL (src/proc.c)
.PHONY: test-proc-term
test-proc-term: $(PROC_TERM_TEST)
	./$(PROC_TERM_TEST)

$(PROC_TERM_TEST): tests/proc_term_test.c src/proc.c src/confine.c src/conf.c src/proc.h src/confine.h src/conf.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -o $@ tests/proc_term_test.c src/proc.c src/confine.c src/conf.c -pthread $(PIN_LIBS) $(CJSON_LIBS) -lm

# a plugin only in a multiarch LV2 folder (or ~/.lv2) is found by the default search: the settings' default list into proc.c's bundle search
$(MULTIARCH_TEST): tests/multiarch_test.c src/proc.c src/confine.c src/conf.c src/proc.h src/confine.h src/conf.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -o $@ tests/multiarch_test.c src/proc.c src/confine.c src/conf.c -pthread $(PIN_LIBS) $(CJSON_LIBS) -lm

# the search settings (src/conf.c, plugin-hostd-protocol's plugin-hostd-protocol/search_paths.h): the default lists, $LV2_PATH, lv2_extra, $CLAP_PATH
test-conf: $(CONF_TEST) $(MULTIARCH_TEST)
	./$(CONF_TEST)
	./$(MULTIARCH_TEST)
	python3 tests/search_paths_once.py

$(CONF_TEST): tests/conf_test.c src/conf.c src/conf.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -o $@ tests/conf_test.c src/conf.c $(PIN_LIBS)

# the grouping planner (src/planner.c, the grouping-planner design note), on its own: each reason it gives, the order its
# rules decide in, the text of a plan, and that the same members give the same bytes
test-planner: $(PLANNER_TEST) $(QUALCOST_TEST)
	./$(PLANNER_TEST)
	./$(QUALCOST_TEST)

# the fixtures are tests/qual_fixture.py's, read by the reader of the test builds (PQDB_TEST_SONAME: the double, or the
# real reader in plugin-qualification-db's CI) through src/pqdb_load.c, as the daemon reads the store; the word check of
# the unknown-word arm reads the installed domains, as the test contract tree holds them
$(QUALCOST_TEST): tests/qualcost_test.c tests/qual_fixture.py src/qualcost.c src/qualcost.h src/pqdb_load.c src/json.c src/json.h include/plugin-hostd/pqdb.h $(PQDB_DOUBLE) $(PROTOCOL_HEADERS) $(RENDERED) $(TEST_CONTRACT_TREE)
	$(CC) -Iinclude -Isrc $(PROTOCOL_CFLAGS) $(CONTRACT_CFLAGS) $(CFLAGS) -Werror $(PQDB_TEST_DEF) \
	    -DQUAL_FIXTURE='"$(abspath tests/qual_fixture.py)"' \
	    -DQUALCOST_SOURCE='"$(abspath src/qualcost.c)"' -DTEST_CONTRACT_TREE='"$(TEST_CONTRACT_TREE)"' \
	    -o $@ tests/qualcost_test.c src/qualcost.c src/pqdb_load.c src/json.c $(QUALCOST_WRAP) $(PIN_LIBS) $(CJSON_LIBS) -pthread -ldl -lm

$(PLANNER_TEST): tests/planner_test.c src/planner.c src/planner.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) -Iinclude $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) $(CONTRACT_CFLAGS) -Isrc $(CFLAGS) -Werror -o $@ tests/planner_test.c src/planner.c $(PIN_LIBS) -lm

# the core placement (src/placement.c, docs/placement.md), on its own: the cpu lists and the audio and reserved cores of
# a mask
test-placement: $(PLACEMENT_TEST)
	./$(PLACEMENT_TEST)

$(PLACEMENT_TEST): tests/placement_test.c src/placement.c src/placement.h
	$(CC) -Isrc $(CFLAGS) -Werror -o $@ tests/placement_test.c src/placement.c $(PIN_LIBS)

# the transforms the format tables name (src/transforms.c, docs/formats.md): every one and its inverse over its vectors,
# and a lookup that is not one to one refused
test-transforms: $(TRANSFORMS_TEST)
	./$(TRANSFORMS_TEST)

$(TRANSFORMS_TEST): tests/transforms_test.c src/transforms.c src/transforms.h
	$(CC) -Isrc $(CONTRACT_CFLAGS) $(CFLAGS) -Werror -o $@ tests/transforms_test.c src/transforms.c $(PIN_LIBS) -lm

# src/relay.c when memory runs out: built here with its realloc calls renamed, so the test picks the one that fails
test-relay: $(RELAY_TEST) $(RELAY_SEQ_TEST)
	./$(RELAY_TEST)
	./$(RELAY_SEQ_TEST)

# the relay under the seq extension, and with a controller that reads nothing, is gone or is late: built into the test itself
$(RELAY_SEQ_TEST): tests/relay_seq_test.c src/relay.c src/relay.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) -Iinclude -Isrc $(PROTOCOL_CFLAGS) $(CONTRACT_CFLAGS) $(CFLAGS) -Werror -o $@ tests/relay_seq_test.c -pthread $(PROTOCOL_LIBS) $(PIN_LIBS)

# the claim of a sound server (src/claim.c, built into the test): the names of one server, and who holds it
.PHONY: test-claim
test-claim: $(CLAIM_TEST)
	./$(CLAIM_TEST)
$(CLAIM_TEST): tests/claim_test.c src/claim.c src/claim.h
	$(CC) -Isrc $(CONTRACT_CFLAGS) $(CFLAGS) -Werror -o $@ tests/claim_test.c -ldl

$(RELAY_TEST): tests/relay_test.c src/relay.c src/relay.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) -Iinclude $(PROTOCOL_CFLAGS) $(CONTRACT_CFLAGS) $(CFLAGS) -Werror -Drealloc=relay_test_realloc -c -o tests/relay-test-relay.o src/relay.c
	$(CC) -Iinclude -Isrc $(PROTOCOL_CFLAGS) $(CFLAGS) -Werror -o $@ tests/relay_test.c tests/relay-test-relay.o -pthread $(PROTOCOL_LIBS) $(PIN_LIBS)
# the whole daemon when memory runs out: built with every allocation of its own sources going through tests/alloc_fail.c,
# and the scenario of tests/alloc_sweep.py run with each allocation refused in turn
ALLOC_SWEEP_DAEMON = tests/plugin-hostd-alloc-fail
$(ALLOC_SWEEP_DAEMON): $(TEST_CONTRACT_TREE) $(SRC) tests/alloc_fail.c tests/alloc_fail.h $(wildcard src/*.h) $(PROTOCOL_HEADERS) $(RENDERED) $(REPLY_WORDS) $(FLOOR_ROWS) $(PROTOCOL_LIB)
	mkdir -p tests/alloc-fail-objs
	for f in $(SRC); do $(CC) $(CFLAGS) $(INCS) $(VERSION_DEF) $(CONTRACT_CFLAGS) -DOMX_CONTRACTDIR='"$(TEST_CONTRACT_TREE)"' -DOMX_QUALIFICATION_TEST_STORE $(PQDB_TEST_DEF) -include tests/alloc_fail.h -c -o tests/alloc-fail-objs/$$(basename $$f .c).o $$f || exit 1; done
	$(CC) $(CFLAGS) -c -o tests/alloc-fail-objs/alloc_fail.o tests/alloc_fail.c
	$(CC) tests/alloc-fail-objs/*.o $(PROTOCOL_LIBS) $(LDFLAGS) -pthread $(PIN_LIBS) $(DOMAIN_LIBS) $(PANEL_STORE_LIBS) $(CJSON_LIBS) -lm -ldl -o $@

# a refused plan over a longer one: the daemon's joint world cannot be built, and a pointer array ends against a guard page
PLAN_REFUSED_DAEMON = tests/plugin-hostd-plan-refused
$(PLAN_REFUSED_DAEMON): $(TEST_CONTRACT_TREE) $(SRC) tests/world_refuse.c tests/guard_calloc.c tests/guard_calloc.h $(wildcard src/*.h) $(PROTOCOL_HEADERS) $(RENDERED) $(REPLY_WORDS) $(FLOOR_ROWS) $(PROTOCOL_LIB)
	mkdir -p tests/plan-refused-objs
	for f in $(SRC); do $(CC) $(CFLAGS) $(INCS) $(VERSION_DEF) $(CONTRACT_CFLAGS) -DOMX_CONTRACTDIR='"$(TEST_CONTRACT_TREE)"' -DOMX_QUALIFICATION_TEST_STORE $(PQDB_TEST_DEF) -include tests/guard_calloc.h -c -o tests/plan-refused-objs/$$(basename $$f .c).o $$f || exit 1; done
	$(CC) $(CFLAGS) -c -o tests/plan-refused-objs/guard_calloc.o tests/guard_calloc.c
	$(CC) $(CFLAGS) -c -o tests/plan-refused-objs/world_refuse.o tests/world_refuse.c
	$(CC) tests/plan-refused-objs/*.o $(PROTOCOL_LIBS) $(LDFLAGS) -pthread $(PIN_LIBS) $(DOMAIN_LIBS) $(PANEL_STORE_LIBS) $(CJSON_LIBS) -lm -ldl -o $@

.PHONY: test-plan-refused
test-plan-refused: $(PLAN_REFUSED_DAEMON) $(FAKE)
	PLUGIN_HOSTD_WORLD_REFUSE=1 ONLY=a_refused_plan_shorter_than_the_one_before_it_keeps_every_segment \
	  PLUGIN_HOSTD=./$(PLAN_REFUSED_DAEMON) FAKE_HOST=./$(FAKE) python3 tests/daemon_test.py > tests/plan-refused.out 2>&1 || { cat tests/plan-refused.out; exit 1; }
	grep -q '^ok   a_refused_plan_shorter_than_the_one_before_it_keeps_every_segment' tests/plan-refused.out

.PHONY: test-alloc-sweep
test-alloc-sweep: $(ALLOC_SWEEP_DAEMON) $(FAKE)
	ALLOC_SWEEP_DAEMON=./$(ALLOC_SWEEP_DAEMON) FAKE_HOST=./$(FAKE) python3 tests/alloc_sweep.py
	FAKE_HOST=./$(FAKE) python3 tests/alloc_sweep_sabotage.py "$(CC)" "$(CFLAGS) $(INCS) $(VERSION_DEF_Q) $(CONTRACT_CFLAGS)" "$(PROTOCOL_LIBS) $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS) $(LDFLAGS)" tests/alloc-fail-objs

# the relay's gesture table, lv2.c's refusal and pick tables, and the verbs' copies and answer when memory runs out:
# each is built with its allocation calls renamed, so the test picks the one that fails
test-alloc: $(GESTURE_ALLOC_TEST) $(LV2_ALLOC_TEST) $(VERBS_ALLOC_TEST)
	./$(GESTURE_ALLOC_TEST)
	./$(LV2_ALLOC_TEST)
	./$(VERBS_ALLOC_TEST)

$(GESTURE_ALLOC_TEST): tests/gesture_alloc_test.c src/relay.c src/relay.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) -Iinclude $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) $(CONTRACT_CFLAGS) -Isrc $(CFLAGS) -Werror -Drealloc=alloc_test_realloc -o $@ tests/gesture_alloc_test.c -pthread $(PROTOCOL_LIBS) $(PIN_LIBS)

$(LV2_ALLOC_TEST): tests/lv2_alloc_test.c src/lv2.c src/formats.h src/domain_words.c src/domain_words.h
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -Drealloc=alloc_test_realloc -Dasprintf=alloc_test_asprintf -c -o tests/lv2-alloc-lv2.o src/lv2.c
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -o $@ tests/lv2_alloc_test.c tests/lv2-alloc-lv2.o src/domain_words.c $(PIN_LIBS) $(DOMAIN_LIBS)

$(VERBS_ALLOC_TEST): tests/verbs_alloc_test.c src/verbs.c src/verbs.h $(FORMAT_OBJ) $(PROTOCOL_LIB)
	$(CC) $(INCS) -Isrc $(CFLAGS) -Werror -Dstrndup=alloc_test_strndup -Dstrdup=alloc_test_strdup \
	  -Dcalloc=alloc_test_calloc -Dfree=alloc_test_free -o $@ tests/verbs_alloc_test.c $(FORMAT_OBJ) $(PROTOCOL_LIBS) -pthread -lm $(PIN_LIBS) $(DOMAIN_LIBS) -ldl $(PANEL_STORE_LIBS) $(CJSON_LIBS)

tests/stress.clap: tests/stress_plugin.c
	$(CC) $(CLAP_CFLAGS) $(CFLAGS) -Werror -shared -o $@ $<

# the plugin whose place in a rack is heard at the rack's end (tests/jack_e2e.py)
tests/order.clap: tests/order_plugin.c
	$(CC) $(CLAP_CFLAGS) $(CFLAGS) -Werror -shared -o $@ $<

# every guard broken on purpose, one at a time: its test must go red
# its prerequisites are SABOTAGE_FIXTURES, at the end of this file, below every variable they name
sabotage:
	PROTOCOL_DIR=$(PROTOCOL_DIR) FAKE_HOST=./$(FAKE) python3 tests/sabotage.py

# the jack server the real-worker tests run over: pipewire's own jack implementation (default) or JACK2's jackd
JACK_SERVER ?= pipewire

# the real workers over jack in a PipeWire of its own: omx-clap-host (OMX_CLAP_HOST) and, when MOD_HOST is
# given, mod-host with an LV2 bundle (LV2_DIR, LV2_URI, LV2_BUNDLE, LV2_PARAM name the plugin); with omx-clap-host's
# meter fixtures (FAKE_COMPRESSOR_CLAP, JACK_METER_SOURCE) the meters reach the controller through the daemon
# the reply curve_points must give, from omx-dsp's omx_curve_points_marked (header only) in the protocol's reply row (its
# PHD_WORD_NONE for no mark): the curves of omx-clap-host-tests' curve plugin (FAKE_CURVE_CLAP), real instances behind the
# real worker, are held to it in tests/jack_e2e.py
OMXDSP_TEST_CFLAGS = $(shell $(PKG_CONFIG) --cflags omx-dsp 2>/dev/null)
tests/curve_reply: tests/curve_reply.c
	@test -n "$(OMXDSP_TEST_CFLAGS)" || { echo "tests/curve_reply needs omx-dsp-devel" >&2; exit 1; }
	$(CC) -std=gnu99 -Wall -Wextra -Werror -O2 $(OMXDSP_TEST_CFLAGS) $(PROTOCOL_CFLAGS) -o $@ $< -lm

test-jack: $(PROG_TEST) $(PROBE) tests/stress.clap tests/order.clap tests/jack_levels tests/host_scenarios tests/curve_reply
	CURVE_REPLY=$(abspath tests/curve_reply) ORDER_CLAP=$(abspath tests/order.clap) PLUGIN_HOSTD_PROBE=$(abspath $(PROBE)) \
	JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=./$(PROG_TEST) STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) \
	HOST_SCENARIOS=$(abspath tests/host_scenarios) SCENARIOS=$(abspath $(PROTOCOL_SCENARIOS)) ./tests/jack_e2e.sh

# a preset an instance saved loads back after a factory patch of Surge XT (#27), through the daemon and a real
# omx-clap-host (OMX_CLAP_HOST, default the installed one) over jack in a PipeWire of its own. Surge XT is the
# distribution's (clap-surge-xt and surge-xt on Fedora): a Surge XT that is not installed stops the run, never a skip.
# The patch names its macros ("Sync"), so loading it renames the plugin's parameters: a patch whose macros are all
# unnamed (Attacky's) renames nothing and the test could not see #27. SURGE_CLAP and SURGE_FACTORY_PATCH name another
# install's files.
SURGE_CLAP ?= /usr/lib64/clap/Surge_XT.clap
SURGE_FACTORY_PATCH ?= /usr/share/surge-xt/patches_factory/Basses/Squared.fxp
OMX_CLAP_HOST ?= $(shell command -v omx-clap-host)

.PHONY: test-preset-identity
test-preset-identity: $(PROG_TEST) plugin-hostd-probe tests/stress.clap tests/jack_levels
	@for f in "$(SURGE_CLAP)" "$(SURGE_FACTORY_PATCH)" "$(OMX_CLAP_HOST)"; do \
	    [ -e "$$f" ] || { echo "test-preset-identity: missing '$$f' (Surge XT: clap-surge-xt and surge-xt; omx-clap-host)" >&2; exit 2; }; \
	done
	JACK_E2E_PY=preset_identity_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	SURGE_CLAP=$(SURGE_CLAP) SURGE_FACTORY_PATCH=$(SURGE_FACTORY_PATCH) PATH=$(abspath .):$$PATH \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

# an instrument's state saved by preset_save loads back (#446): a real LV2 instrument, mda Piano (mda-lv2), through
# omx-clap-host's LV2 adapter, and a real CLAP one, Surge XT, through the daemon over jack in a PipeWire of its own
# (JACK_SERVER=jackd for JACK2's dummy backend, as on the Pi). A plugin that is not installed stops the run, never a skip.
MDA_PIANO_URI ?= http://drobilla.net/plugins/mda/Piano

.PHONY: test-preset-round-trip
test-preset-round-trip: $(PROG_TEST) plugin-hostd-probe tests/stress.clap tests/jack_levels
	@for f in "$(SURGE_CLAP)" "$(OMX_CLAP_HOST)"; do \
	    [ -e "$$f" ] || { echo "test-preset-round-trip: missing '$$f' (Surge XT: clap-surge-xt and surge-xt; omx-clap-host)" >&2; exit 2; }; \
	done
	@lv2ls 2>/dev/null | grep -qx "$(MDA_PIANO_URI)" || { echo "test-preset-round-trip: no LV2 plugin $(MDA_PIANO_URI) (mda-lv2), or no lv2ls (lilv)" >&2; exit 2; }
	JACK_E2E_PY=preset_round_trip_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	PLUGIN_HOSTD_PROBE=$(abspath plugin-hostd-probe) SURGE_CLAP=$(SURGE_CLAP) MDA_PIANO_URI=$(MDA_PIANO_URI) PATH=$(abspath .):$$PATH \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

# test-jack against JACK2's jackd (the server Zynthian runs) instead of pipewire's own jack implementation
test-jack2:
	$(MAKE) test-jack JACK_SERVER=jackd

# the daemon's own JACK client, the observer of the grouping planner (design v2.1, slice (a); tests/observe_e2e.py): a
# branch wired live is logged as a sibling and no worker moves; on PipeWire's jack (default) or JACK2's jackd
test-observe: $(PROG_TEST) tests/stress.clap tests/jack_levels
	JACK_E2E_PY=observe_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

test-observe-jack2:
	$(MAKE) test-observe JACK_SERVER=jackd

# the client mod-monitor, which MOD UI and Zynthian end a pedalboard at (src/monitor.h; tests/monitor_e2e.py): what goes
# in comes out, on PipeWire's jack (default) or JACK2's jackd
.PHONY: test-monitor test-monitor-jack2
test-monitor: $(PROG_TEST) tests/stress.clap tests/jack_levels
	JACK_E2E_PY=monitor_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

test-monitor-jack2:
	$(MAKE) test-monitor JACK_SERVER=jackd

# the daemon beside a jackd that is a service of the machine, as on a Zynthian (tests/jack_service_e2e.py): the server's
# plugins, mod-host's ports, MOD UI's monitor and the daemon's end; JACK2's jackd only, the server such a box runs
.PHONY: test-jack-service
test-jack-service: $(PROG_TEST) $(SLOW_JOIN) tests/stress.clap tests/jack_levels
	JACK_E2E_PY=jack_service_e2e.py JACK_SERVER=jackd SLOW_JOIN=$(abspath $(SLOW_JOIN)) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

# crash attribution in a packed worker (the planner design v2.1 slice (b); tests/pack_e2e.py), real omx-clap-host workers
# and the stress plugin, scans by the built probe: a pack killed from outside starts again as the same pack; a member that
# aborts it in process runs alone and the others stay packed; on PipeWire's jack (default) or JACK2's jackd
test-pack: $(PROG_TEST) $(PROBE) tests/stress.clap tests/jack_levels
	JACK_E2E_PY=pack_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	PLUGIN_HOSTD_PROBE=$(abspath $(PROBE)) STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) \
	./tests/jack_e2e.sh

test-pack-jack2:
	$(MAKE) test-pack JACK_SERVER=jackd

# a rack whose members have ports of their own (rack_set ports=member; tests/member_ports_e2e.py), the real worker and
# omx-clap-host-tests' plugins: a member crashes, the controller names the next segment, and the samples are those of a
# chain that never crashed; the time it took is the CRASH-ROW line; on PipeWire's jack (default) or JACK2's jackd
test-member-ports: $(PROG_TEST) tests/stress.clap tests/jack_levels
	JACK_E2E_PY=member_ports_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	OMX_CLAP_HOST_TESTS=$(OMX_CLAP_HOST_TESTS) STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) \
	./tests/jack_e2e.sh

test-member-ports-jack2:
	$(MAKE) test-member-ports JACK_SERVER=jackd

# whether the jack server runs separate clients in parallel (the grouping planner, design v2.1 §5 2c; owner ruling Q6:
# measured first, published either way; docs/groupings.md, Parallel clients by server): PAR_N stress instances spinning
# PAR_HOG_US each, as own, pool and chain, the server's DSP load over the floor; prints PARALLELISM-ROW <json>
bench-parallelism: $(PROG_TEST) tests/stress.clap tests/jack_levels
	JACK_E2E_PY=parallelism_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

# omx-clap-host behind this daemon, the tests that came from omx-clap-core (omx-clap#277: a lower layer tests
# against nothing above it, so the tests that need this daemon live here): layout pinning with require_pins 1
# (tests/clap-host/hostd_pin_e2e.sh) and a chain's crash drill (tests/clap-host/hostd_chain_e2e.sh), each over jack in a
# PipeWire of its own, against the INSTALLED omx-clap-host (OMX_CLAP_HOST) and the fixtures omx-clap-host-tests installs
# (OMX_CLAP_HOST_TESTS): never an omx-clap-core checkout. What they read of the protocol is plugin-hostd-protocol's and
# plugin-db's headers, preprocessed here.
OMX_CLAP_HOST_TESTS ?= /usr/libexec/omx-clap-host/tests
HASH := \#
phd_declared = $(shell printf '$(HASH)include <plugin-hostd-protocol/surface.h>\n$(HASH)include <plugin-db/pin.h>\n%s\n' $(1) | $(CC) $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) -E -P - | tail -n 1 | sed -e 's/^[("]//' -e 's/[)"]$$//')
CLAP_HOST_PIN_DECLARED = $(foreach n,OMX_REPLY_HOST_PIN_ABSENT_RESP OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP OMX_REPLY_HOST_PIN_LAYOUT_MISMATCH_RESP OMX_VERB_PIN_EXPECT OMX_VERB_PIN_SET OMX_VERB_PIN_CLEAR PHD_PIN_LAYOUT_SCHEME PHD_READY_LINE OMX_REPLY_HOST_NO_PARAM_CONTRACT_RESP PHD_EVENT_REMOTE_PAGES_CHANGED PHD_PIN_MODE_STRICT,$(n)='$(call phd_declared,$(n))')
CLAP_HOST_CHAIN_DECLARED = $(foreach n,PHD_READY_LINE OMX_VERB_CHAIN PHD_EVENT_CHAIN_FORMED PHD_EVENT_INSTANCE_QUARANTINED OMX_VERB_WORKER_LIST PHD_PLACE_CHAIN_PREFIX,$(n)='$(call phd_declared,$(n))')

CLAP_HOST_STORE_DECLARED = $(foreach n,PHD_READY_LINE PHD_PIN_MODE_FIRST_USE OMX_VERB_WORKER_LIST,$(n)='$(call phd_declared,$(n))')
CLAP_HOST_MPE_DECLARED = $(foreach n,PHD_READY_LINE,$(n)='$(call phd_declared,$(n))')
CLAP_HOST_UMP_DECLARED = $(foreach n,PHD_READY_LINE,$(n)='$(call phd_declared,$(n))')

.PHONY: test-clap-host test-clap-host-pin test-clap-host-chain test-clap-host-store test-clap-host-mpe test-clap-host-ump
test-clap-host: test-clap-host-pin test-clap-host-chain
test-clap-host-pin: $(PROG_TEST)
	$(CLAP_HOST_PIN_DECLARED) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) OMX_CLAP_HOST_TESTS=$(OMX_CLAP_HOST_TESTS) \
	    ./tests/clap-host/hostd_pin_e2e.sh
test-clap-host-chain: $(PROG_TEST)
	$(CLAP_HOST_CHAIN_DECLARED) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) OMX_CLAP_HOST_TESTS=$(OMX_CLAP_HOST_TESTS) \
	    ./tests/clap-host/hostd_chain_e2e.sh
# MPE through the daemon's worker under a private JACK2 on the dummy driver, the Zynthian path (#460): an instrument the
# daemon hosts gets an MPE zone's bends, pressure and controller 74 as note expressions on the right note ids (the
# worker's note trace), merged for a MIDI plugin, raw for an MPE one, Surge XT's two pitches bent apart; 48, 96 and
# 192 kHz. Needs jackd and an omx-clap-host with the note trace (omx-clap#322): desk only until a released
# omx-clap-host carries them
test-clap-host-mpe: $(PROG_TEST)
	$(CLAP_HOST_MPE_DECLARED) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) OMX_CLAP_HOST_TESTS=$(OMX_CLAP_HOST_TESTS) \
	    ./tests/clap-host/hostd_mpe_e2e.sh

# an add whose pin comes from a records base older than the store's reader starts a worker and a JACK client (#373): the
# REAL reader's migration of a real records base against this daemon, so plugin-qualification-db's CI runs it (plugin-hostd#26),
# with PQDB_TEST_SONAME naming the reader and QUAL_FIXTURE_WRITER its writer of a real store; refused by name without them
test-clap-host-store: $(PROG_TEST)
	@test -n "$(QUAL_FIXTURE_WRITER)" -a "$(PQDB_TEST_SONAME)" != "$(abspath $(PQDB_DOUBLE))" || { echo "test-clap-host-store: the reader's migration against the daemon: needs PQDB_TEST_SONAME (the real reader) and QUAL_FIXTURE_WRITER (its writer of a real store); plugin-qualification-db's CI runs it" >&2; exit 2; }
	QUAL_FIXTURE_WRITER=$(QUAL_FIXTURE_WRITER) $(CLAP_HOST_STORE_DECLARED) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) OMX_CLAP_HOST_TESTS=$(OMX_CLAP_HOST_TESTS) \
	    ./tests/clap-host/hostd_store_base_e2e.sh

# MIDI 2.0 input on Zynthian's stack through this daemon (plugin-hostd#363): jackd's dummy driver, the daemon with
# OMX_CLAP_UMP_INPUT=alsa in its environment, which its omx-clap-host workers inherit, and a virtual UMP device on the
# machine's ALSA sequencer (tests/clap-host/hostd_ump_e2e.sh). A desk test: it needs /dev/snd/seq on a kernel that
# takes UMP clients, jackd, and an omx-clap-host and omx-clap-host-tests with the MIDI 2.0 input (omx-clap-core's
# lane/363-midi2-ump); JACK2_LIBDIR where the default libjack is PipeWire's
test-clap-host-ump: $(PROG_TEST)
	$(CLAP_HOST_UMP_DECLARED) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) OMX_CLAP_HOST_TESTS=$(OMX_CLAP_HOST_TESTS) \
	    ./tests/clap-host/hostd_ump_e2e.sh

# the LV2 adapter of a real omx-clap-host behind the daemon, with the real mod-host (MOD_HOST, default the one on PATH),
# over jack in a PipeWire of its own: omx-clap-host and its fixture bundles are built in an omx-clap-core checkout
# (OMX_CLAP_HOST_SRC) against this tree's headers; without OMX_CLAP_HOST_SRC the target says it skipped
OMX_CLAP_HOST_SRC ?=
LV2_FIXTURE = tests/plugin-hostd-fixture.lv2/plugin-hostd-fixture.so

test-lv2-adapter:
	@if [ -z "$(OMX_CLAP_HOST_SRC)" ]; then \
	    echo "skip test-lv2-adapter: OMX_CLAP_HOST_SRC is not set (an omx-clap-core checkout to build omx-clap-host from)"; \
	else \
	    $(MAKE) lv2-adapter-e2e; \
	fi

lv2-adapter-e2e: $(PROG_TEST) tests/stress.clap tests/jack_levels $(LV2_FIXTURE)
	@set -e; src=$$(cd $(OMX_CLAP_HOST_SRC) && pwd); \
	$(MAKE) -C $$src PLUGIN_HOSTD_DIR=$(abspath .) omx-clap-host build/lv2/omx-host-fixture.lv2/omx-host-fixture.so; \
	JACK_E2E_PY=lv2_adapter_e2e.py JACK_SERVER=pipewire PLUGIN_HOSTD=./$(PROG_TEST) OMX_CLAP_HOST=$$src/omx-clap-host \
	ADAPTER_BUNDLES=$$src/build/lv2 LV2_FIXTURE=$(abspath tests) MOD_HOST=$${MOD_HOST:-$$(command -v mod-host)} \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

$(LV2_FIXTURE): tests/lv2_fixture.c
	$(CC) $(shell $(PKG_CONFIG) --cflags lv2) $(CFLAGS) -Werror -shared -o $@ $<

# plugin-hostd-jalv against jalv's options, commands and lines, over the test daemon and the stand-in worker: no JACK
# server. It needs python3-lilv, as the program does
.PHONY: test-jalv-front test-jalv-front-jack
test-jalv-front: $(PROG_TEST) $(FAKE) $(LV2_FIXTURE)
	PLUGIN_HOSTD=./$(PROG_TEST) FAKE_HOST=./$(FAKE) python3 tests/jalv_front_test.py

# the presets plugin-hostd-jalv saves and loads, with a real omx-clap-host (OMX_CLAP_HOST) over jack in a PipeWire of its
# own: read back by itself, by another run of it, by lilv and, where it is installed, by jalv
test-jalv-front-jack: $(PROG_TEST) tests/stress.clap tests/jack_levels $(LV2_FIXTURE)
	JACK_E2E_PY=jalv_front_e2e.py JACK_SERVER=$(JACK_SERVER) PLUGIN_HOSTD=$(abspath $(PROG_TEST)) OMX_CLAP_HOST=$(OMX_CLAP_HOST) \
	STRESS_CLAP=$(abspath tests/stress.clap) JACK_LEVELS=$(abspath tests/jack_levels) ./tests/jack_e2e.sh

# the protocol's scenario corpus, the runner every host is tested with
tests/host_scenarios: $(PROTOCOL_RUNNER) $(PROTOCOL_LIB)
	$(CC) $(INCS) $(CFLAGS) -Werror -o $@ $< $(PROTOCOL_LIBS) -lpthread $(PIN_LIBS)

tests/jack_levels: tests/jack_levels.c
	$(CC) $(shell $(PKG_CONFIG) --cflags jack) $(CFLAGS) -Werror -o $@ $< $(shell $(PKG_CONFIG) --libs jack) $(PIN_LIBS) -lm

# what <plugin-hostd-protocol/surface.h> (plugin-hostd-protocol's) declares, written out in this tree's pages: docs/guide.md and the
# man page between their markers, and the probe output's schema. The JSON of the protocol and mod-host's are
# plugin-hostd-protocol's (PROTOCOL_JSON, MODHOST_JSON)
GEN = tools/protocol-gen
GENERATED = docs/guide.md doc/plugin-hostd.1 protocol/probe-output.schema.json protocol/probe-protocol.json

$(GEN): tools/protocol-gen.c src/domain_words.c src/domain_words.h src/machine.h src/probe_words.h src/qualification_words.c src/qualification_words.h $(PROTOCOL_HEADERS) $(RENDERED)
	$(CC) -Wall -Wextra -Werror -std=gnu99 -Iinclude -Isrc $(PROTOCOL_CFLAGS) $(CONTRACT_CFLAGS) $(OMXDSP_CFLAGS) $(DOMAIN_CFLAGS) -o $@ tools/protocol-gen.c src/domain_words.c src/qualification_words.c $(PIN_LIBS) $(DOMAIN_LIBS)

gen: $(GEN)
	$(GEN) probe-schema protocol/probe-output.schema.in > protocol/probe-output.schema.json.new && mv protocol/probe-output.schema.json.new protocol/probe-output.schema.json
	$(GEN) probe-protocol protocol/probe-protocol.json.in > protocol/probe-protocol.json.new && mv protocol/probe-protocol.json.new protocol/probe-protocol.json
	for f in docs/guide.md doc/plugin-hostd.1; do $(GEN) splice $$f > $$f.new && mv $$f.new $$f || exit 1; done

# fails on any drift: every generated output must be byte-identical to a fresh generation, every region the generator
# knows must be in a file. They are written against the plugin-hostd-protocol installed, the published lower level this
# tree builds on: there is no floor release to compare against instead
check-generated: $(GEN)
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; \
	$(GEN) probe-schema protocol/probe-output.schema.in > $$tmp/probe; cmp $$tmp/probe protocol/probe-output.schema.json; \
	$(GEN) probe-protocol protocol/probe-protocol.json.in > $$tmp/protocol; cmp $$tmp/protocol protocol/probe-protocol.json; \
	for f in docs/guide.md doc/plugin-hostd.1; do $(GEN) splice $$f > $$tmp/out; cmp $$tmp/out $$f; done; \
	$(GEN) regions > $$tmp/regions; test -s $$tmp/regions; \
	while read r; do grep -q "BEGIN GENERATED protocol:$$r\( .*\)\?$$" docs/guide.md doc/plugin-hostd.1 || { echo "region $$r is in no file"; exit 1; }; done < $$tmp/regions; \
	echo "generated files are current"

# the README and the guide sell the packages: no build command on them, and BUILDING.md carries the build
check-readme:
	python3 tests/readme_build.py

# the prose beside the generated protocol tables: still the daemon's and its workers' verified behavior today
check-readme-facts:
	python3 tests/readme_facts.py

# the own-host page: its commands are few, and the reader that CI runs them with stops on any wrong reply
check-own-host-page:
	python3 tests/own_host_page.py selftest

# no pin: a dependency is declared in the spec and debian/control by name, with no version, nowhere else
check-no-pins:
	python3 tests/no_pins.py

# the packaged daemon carries no test seam for the qualification store: the binary built here is the one the packages hold;
# BIN names an installed one instead
BIN ?= $(PROG)
.PHONY: check-no-test-seam
check-no-test-seam: $(BIN)
	python3 tests/no_test_seam.py $(BIN)

# the build and the tests name no package of plugin-qualification-db (owner ruling 2026-12-17, plugin-hostd#26): the
# store's interface is <plugin-hostd/pqdb.h>, the tests read its double, and a BuildRequires of the reader would make
# the release cycle plugin-hostd <-> plugin-qualification-db again
.PHONY: check-no-reader-build-dep
check-no-reader-build-dep:
	python3 tests/no_reader_build_dep.py

# a dependency's version is declared once, in packaging/deps.txt: a package the daemon must not run beside an older one of
# (src/floors.c refuses to start) or a third party's API fact. Every other relation names the package only, or is
# generated (soname dependencies, ${shlibs:Depends}, = %{version}-%{release} between this spec's own packages).
# Open-Mixer/.github's deps-render holds the spec and debian/control to that file and refuses any ceiling (CI runs it as that action): locally name a checkout of it,
# make deps-check DOTGITHUB=<dir>
DOTGITHUB ?=
.PHONY: deps-check
deps-check:
	@test -n "$(DOTGITHUB)" || { echo "$@: name a checkout of Open-Mixer/.github: make $@ DOTGITHUB=<dir>" >&2; exit 2; }
	$(DOTGITHUB)/.github/actions/deps-render/render.sh --check .

# plugin-hostd builds neither package that moved out: plugin-hostd-full is Open-Mixer/plugin-hostd-full's (#84), the
# Python codec python3-plugin-hostd-protocol is plugin-hostd-protocol's, named with no epoch (tests/no_moved_packages.py)
check-no-moved-packages:
	python3 tests/no_moved_packages.py

# the words of the protocol are read from the domain plugin-hostd-protocol (tests/declared_domain.py)
# a plugin's key (urn:clap:<id>) and address (clap:<path>#<id>) are plugin-hostd-protocol's grammar, formatted and read
# by its codec only (C phd_clap_*, Python clap_*): the protocol's identity ratchet over this whole tree, sources, tests,
# tools and benches, with no allow-list, after its own sabotage arms. No ratchet installed is red by name.
.PHONY: check-identity
check-identity:
	@test -n "$(IDENTITY_RATCHET)" && test -f "$(IDENTITY_RATCHET)" || { echo "check-identity: no identity ratchet ($(IDENTITY_RATCHET)): install plugin-hostd-protocol-devel >= 0.23.0, or set IDENTITY_RATCHET" >&2; exit 1; }
	python3 $(IDENTITY_RATCHET) --self-test
	python3 $(IDENTITY_RATCHET) .

test: check-declared-domain
TEST_ALL += check-declared-domain
check-declared-domain:
	python3 tests/declared_domain.py

# a workflow step the runner may be unable to run fails where it cannot run it (#107)

# every committed schema names its $$id under https://openmixer.org/schema/plugin-hostd/ (omx-contract#106)
check-schema-ids:
	python3 tests/schema_ids.py

# make install into a scratch DESTDIR carries the schema the development package ships (#145) and not the preset file's,
# which is omx-clap's domain omx-clap/preset (owner ruling 2026-12-18); the protocol's is plugin-hostd-protocol's
test-install-schemas: all
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; \
	$(MAKE) --no-print-directory install DESTDIR=$$tmp PREFIX=/usr >/dev/null; \
	test -s $$tmp/usr/share/plugin-hostd/probe-output.schema.json || { echo "not installed: usr/share/plugin-hostd/probe-output.schema.json"; exit 1; }; \
	! find $$tmp -name 'preset.schema.json' -o -path '*/omx-clap/preset/*' | grep . || { echo "installed: a preset schema, which is omx-clap-contract's alone"; exit 1; }; \
	echo "install carries the probe's schema and no preset schema"

# The contract ratchet (omx-contract's omx-contract-ratchet, docs/contract-ratchet.md there; never a copy here): every
# function of the tree a change touches, in C and Python, internal ones too, carries a doc comment or docstring with PRE: and
# POST: lines and checks both (<omx-contract/check.h>'s OMXC_PRE and OMXC_POST; the OMXC_RT_ forms on the audio thread,
# compiled out under NDEBUG), and a struct that keeps state its @invariant. Judged against the merge base with origin/devel
# (CONTRACT_BASE names another); only what a change touches, never old code.
OMX_CONTRACT_RATCHET ?= omx-contract-ratchet
.PHONY: contract-ratchet
contract-ratchet:
	$(OMX_CONTRACT_RATCHET) --self-test
	$(OMX_CONTRACT_RATCHET) .

# the C documentation gate is doxygen (tools/Doxyfile over the headers): a warning that tools/doxygen.baseline does not
# list fails, and so does a listed one that is gone; the baseline only shrinks. Needs doxygen.
.PHONY: check-doxygen
check-doxygen:
	sh tools/doxygen_gate.sh

# The published reference: Open-Mixer/.github's docs-publish.yml runs this with DOCS_OUT, an empty absolute directory,
# then renders the Markdown and the man pages and, at a release tag, publishes the tree under
# https://www.openmixer.org/reference/plugin-hostd/<version>/. The base-free doc check runs first (check-doxygen: every
# documented symbol of src/ is documented or in the shrink-only baseline), then only what the tree generates or keeps:
# doxygen's html (api/), the man pages, README, BUILDING, COPYING and docs/.
.PHONY: docs-site
docs-site: check-doxygen
	@case "$(DOCS_OUT)" in /*) ;; *) echo "docs-site: FAIL - DOCS_OUT '$(DOCS_OUT)' is not an absolute directory: name the directory the reference is written to" >&2; exit 1;; esac
	rm -rf build/doxygen && mkdir -p build/doxygen
	DOXYGEN_LOG=build/doxygen/warnings.log DOXYGEN_OUT=build/doxygen doxygen tools/Doxyfile >/dev/null
	@test -f build/doxygen/html/index.html || { echo "docs-site: FAIL - doxygen wrote no build/doxygen/html/index.html" >&2; exit 1; }
	mkdir -p $(DOCS_OUT)/api $(DOCS_OUT)/doc $(DOCS_OUT)/docs
	cp -a build/doxygen/html/. $(DOCS_OUT)/api/
	cp README.md BUILDING.md COPYING $(DOCS_OUT)/
	for f in $(MAN_PAGES); do $(MAN_SUBST) $$f > $(DOCS_OUT)/doc/$${f##*/} || exit 1; done
	cp -a docs/. $(DOCS_OUT)/docs/

# ruff's own ratchet on the Python plugin-hostd-tests ships (tests/lib): D and the default rules (ruff.toml), findings
# carried by `# noqa` comments, so a new one is a plain ruff failure and fixing one deletes its noqa. Needs ruff. The
# Python client is plugin-hostd-protocol's (python3-plugin-hostd-client, its issue 45) and ratcheted there.
.PHONY: check-ruff
check-ruff:
	ruff check tests/lib

# the two gates only shrink, by mechanism (tools/doc_shrink.sh against the base branch: DOC_GATE_BASE, origin/main by
# default); tests/doc_gate_test.sh proves it, and that doxygen_gate.sh --update only lowers the baseline
.PHONY: check-doc-shrink test-doc-gates
check-doc-shrink:
	sh tools/doc_shrink.sh
test-doc-gates:
	sh tests/doc_gate_test.sh

check-ci-guards:
	python3 tests/ci_guards.py

# make sabotage builds every fixture of the targets that run its arms' tests (tests/sabotage_fixtures.py): a shard cell of
# CI runs it with no test before it
.PHONY: check-sabotage-fixtures
check-sabotage-fixtures:
	python3 tests/sabotage_fixtures.py

# every arm of make sabotage still finds the text it breaks, without a build (tests/sabotage_texts.py): the arms themselves
# run in the release CI only
.PHONY: check-sabotage-texts
check-sabotage-texts:
	python3 tests/sabotage_texts.py

# the probe output's words shared with omx-contract are the contract's: each enum the template takes from it matches the
# installed omx-vocabulary.schema.json, and the template types none of the contract's lists by hand
test-vocabulary:
	python3 tests/vocabulary_derived.py

# the qualification words are plugin-qualification-contract's domain, read by the probe through the C loader: no render of it here, the
# probe's words follow a changed copy, an absent or too old domain is refused by name
test-qualification-domain: $(PROBE) tests/probe-child tests/stress.clap
	PROBE=./$(PROBE) python3 tests/qualification_domain.py

# the domain is plugin-qualification's: this checkout holds no copy of it, and the packaging requires and builds against the installed one
.PHONY: test-qualification-domain-owned
test-qualification-domain-owned:
	python3 tests/qualification_domain_owned.py

# QUALIFICATION_PIN_VERDICTS names plugin-hostd-protocol's pin verdict words (its domain pin), it holds no list (V12)
.PHONY: test-qualification-pin-from
test-qualification-pin-from:
	OMX_CONTRACT='$(OMX_CONTRACT)' python3 tests/qualification_pin_from.py
	python3 tests/qualification_pin_stage_test.py

# the probe runner over the stress plugin: crash, hang and a process left behind each give the named outcome in a document
# that validates
test-probe: $(PROBE) $(PROBE_LOCK) $(FAKE) tests/probe-child tests/stress.clap tests/lv2-probe-child tests/rt_interpose.so tests/sched-refuse.so $(LV2_FIXTURE)
	python3 tests/probe_test.py

# lv2_measure's arguments and lines, with no lilv and no interposer: the LV2 tests of the runner load the fixture with it
tests/lv2-probe-child: tests/lv2_probe_child.c
	$(CC) -Iinclude $(PROTOCOL_CFLAGS) $(PIN_CFLAGS) $(shell $(PKG_CONFIG) --cflags lv2) $(CFLAGS) -Wall -Wextra -Werror -o $@ $< -ldl $(PIN_LIBS)

tests/rt_interpose.so: tests/rt_interpose_stub.c
	$(CC) $(CFLAGS) -Werror -shared -o $@ $<

# a sched_setscheduler that refuses, preloaded into the runner: the record says the kernel refused, never the grant
tests/sched-refuse.so: tests/sched_refuse.c
	$(CC) $(CFLAGS) -Werror -shared -o $@ $<

tests/probe-child: tests/probe_child.c
	$(CC) $(CLAP_CFLAGS) $(CFLAGS) -Wall -Wextra -Werror -o $@ $< -ldl $(PIN_LIBS)

# describe over the recorded field dumps (tests/fixtures/fields/, docs/formats.md#the-field-dump): each gives its recorded
# descriptor, which validates; each refusal names what it refuses; a stand-in child gives the same descriptor
test-describe: $(PROBE)
	PROBE=./$(PROBE) python3 tests/describe_test.py
	python3 tests/describe_cli_only_test.py
	PROBE=./$(PROBE) python3 tests/describe_scopes_test.py
	PROBE=./$(PROBE) python3 tests/describe_clap_meters_test.py
	PROBE=./$(PROBE) python3 tests/describe_clap_toggle_test.py
	PROBE=./$(PROBE) python3 tests/describe_clap_kind_vectors_test.py
	PROBE=./$(PROBE) python3 tests/describe_twin_test.py
	PROBE=./$(PROBE) python3 tests/describe_loader_test.py

# describe --pages (docs/formats.md#the-pages-describe-pages-writes): a group's controls one page per 8, in declared
# order; several hundred ungrouped parameters still get pages, the same on every run
test-describe-pages: $(PROBE)
	PROBE=./$(PROBE) python3 tests/describe_pages_test.py

# what is omx-contract's is read from it: the runner's default rates, the protocol's parameter scales and the probe
# schema's latency methods follow a scratch copy of its headers with other values
test-contract: $(PROBE)
	PARAM_CONTRACT_PATH='$(CURDIR)/tests/fixtures/contract.d' PROBE=./$(PROBE) CJSON_CFLAGS='$(CJSON_CFLAGS)' CJSON_LIBS='$(CJSON_LIBS)' python3 tests/contract_derived.py

# Declaration perturbation everywhere (owner 2026-12-06): OMX_CONTRACT_INC names an include directory holding omx-contract's headers
# (omx-contract/*.h) and omx-dsp's definitions (omx-dsp/definitions.h) with declared values moved, written by the
# ONE mover, the console's declaration rule table (its nightly perturbation run calls this target on the
# unmoved and the moved directory). The probe and the generator are built in a scratch copy of this tree with that
# directory before the installed headers, and what they write must carry its ORACLE_FLOOR_RATES and STANDARD_QUANTA:
# a value typed here instead of read goes red. It says which of those two the directory moved (none: a green proves
# nothing here). The tree is never written.
perturb-contract:
	@test -n "$(OMX_CONTRACT_INC)" && test -f "$(OMX_CONTRACT_INC)/omx-contract/numbers.h" \
	  || { echo "perturb-contract: OMX_CONTRACT_INC must name an include directory holding omx-contract/numbers.h" >&2; exit 2; }
	@set -e; inc=$$(cd '$(OMX_CONTRACT_INC)' && pwd); tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	tar -C '$(CURDIR)' --exclude=.git -cf - . | tar -C "$$tmp" -xf -; rm -f "$$tmp/$(PROBE)" "$$tmp/$(GEN)"; \
	$(MAKE) -C "$$tmp" --no-print-directory CONTRACT_CFLAGS="-I$$inc $(CONTRACT_CFLAGS)" OMXDSP_CFLAGS="-I$$inc $(OMXDSP_CFLAGS)" $(PROBE) $(GEN); \
	cd "$$tmp" && PROBE=./$(PROBE) CJSON_CFLAGS='$(CJSON_CFLAGS)' CJSON_LIBS='$(CJSON_LIBS)' python3 tests/contract_derived.py --follows "$$inc" ./$(GEN)

# the target's own red-first arm, on this tree's existing move (tests/contract_derived.py moved_include: the floor
# moved to 32000,88200): the unmoved and the moved directory both pass, so a value typed in place of
# ORACLE_FLOOR_RATES goes red here on every PR, and a missing directory is refused with exit 2
test-perturb-contract:
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	CJSON_CFLAGS='$(CJSON_CFLAGS)' CJSON_LIBS='$(CJSON_LIBS)' python3 tests/contract_derived.py --moved-include "$$tmp/moved"; \
	CJSON_CFLAGS='$(CJSON_CFLAGS)' CJSON_LIBS='$(CJSON_LIBS)' python3 tests/contract_derived.py --unmoved-include "$$tmp/unmoved"; \
	$(MAKE) --no-print-directory perturb-contract OMX_CONTRACT_INC="$$tmp/unmoved"; \
	$(MAKE) --no-print-directory perturb-contract OMX_CONTRACT_INC="$$tmp/moved"; \
	rc=0; $(MAKE) --no-print-directory perturb-contract OMX_CONTRACT_INC="$$tmp/missing" >/dev/null 2>&1 || rc=$$?; \
	test "$$rc" = 2 || { echo "test-perturb-contract: a directory without omx-contract/numbers.h was not refused with exit 2 (rc $$rc)" >&2; exit 1; }; \
	echo "test-perturb-contract: ok"

# the probe output: its three fixtures validate and five broken copies of the first are refused
test-probe-schema:
	python3 tests/probe_schema.py

# the declaration is the one copy: change values in a scratch copy of it, regenerate, rebuild, and the daemon and the docs follow
test-perturbation: $(PROG_TEST) $(FAKE) $(GEN)
	PROTOCOL_DIR=$(PROTOCOL_DIR) FAKE_HOST=./$(FAKE) python3 tests/perturbation.py

# a consumer compiles against the installed header alone, through pkg-config, as plain C
# each step names itself when it fails; pkg-config prints its own reason (an unmet Requires: of plugin-hostd.pc)
test-consumer:
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; \
	$(MAKE) -s install_protocol PREFIX=$$tmp DESTDIR= \
	  || { echo "FAIL test-consumer: make install_protocol into a scratch prefix"; exit 1; }; \
	export PKG_CONFIG_PATH=$$tmp/share/pkgconfig$${PKG_CONFIG_PATH:+:$$PKG_CONFIG_PATH}; \
	$(PKG_CONFIG) --print-errors --exists plugin-hostd \
	  || { echo "FAIL test-consumer: pkg-config --exists plugin-hostd: the installed plugin-hostd.pc's Requires: are not met (pkg-config's reason above)"; exit 1; }; \
	$(CC) $$($(PKG_CONFIG) --cflags plugin-hostd) -std=c99 -Wall -Wextra -Werror \
	  -o $$tmp/consumer tests/consumer.c $$($(PKG_CONFIG) --libs plugin-hostd) \
	  || { echo "FAIL test-consumer: tests/consumer.c against the installed headers and library"; exit 1; }; \
	$$tmp/consumer || { echo "FAIL test-consumer: the consumer built against the installed package"; exit 1; }

# test-consumer's own failure names its step and pkg-config's reason (tests/consumer_errors_test.sh)
test-consumer-errors:
	MAKE="$(MAKE)" sh tests/consumer_errors_test.sh

# --pin-files: the files a pin holds as an add collects them, the list plugin-qualify takes (plugin-qualification#228)
test-pin-files: $(PROG_TEST)
	sh tests/pin_files_test.sh ./$(PROG_TEST)

# a changed header compiles every source that includes it (tests/header_deps_test.sh); its sabotage arm drops what the
# compiler wrote and must go red
.PHONY: test-header-deps
test-header-deps: $(PROG) $(PROG_TEST) $(PROBE)
	sh tests/header_deps_test.sh '$(MAKE)' $(PROG) $(PROG_TEST) $(PROBE)
	@if sh tests/header_deps_test.sh '$(MAKE) HEADER_DEPS=' $(PROG) $(PROG_TEST) $(PROBE) >/dev/null 2>&1; then \
	  echo "FAIL the sabotage arm: without the compiler's lists the test stays green"; exit 1; \
	else echo "ok   without the compiler's lists the test goes red"; fi

# which bundle an LV2 uri is when several name it: plugin-db's declared rule, newest version then search path and byte
# order (#57)
test-bundle-rule: $(PROG_TEST) $(SCANDIR_LISTING)
	sh tests/bundle_rule_test.sh ./$(PROG_TEST) ./$(SCANDIR_LISTING)

# --search-path: the LV2 and CLAP directories the daemon searches and their sources, the lists plugin-qualify scans
# (plugin-qualification#9)
test-search-path: $(PROG_TEST)
	sh tests/search_path_test.sh ./$(PROG_TEST)

# plugin-hostd --check=<file> and the release check of shipped settings files, tools/check-confs.sh (the grouping
# planner, design v2.1 §6): a file naming a retired setting is refused, and so is a set that ships one
test-check-conf: $(PROG_TEST)
	sh tests/check_conf_test.sh ./$(PROG_TEST)

# the backward-compatibility paths the owner rule removed stay gone (tests/no-backcompat.sh)
.PHONY: test-no-backcompat
test-no-backcompat:
	sh tests/no-backcompat.sh

# the reader is optional (plugin-hostd#454): the daemon names no libplugin-qualification-db among its NEEDED libraries, and
# with no reader installed an open refuses by name (qualification-db.absent), which the daemon reads as no store
test: test-reader-optional
TEST_ALL += test-reader-optional
test-reader-optional: $(PROG)
	! readelf -d $(PROG) | grep -q 'NEEDED.*libplugin-qualification-db' || { echo "$(PROG) links the qualification reader: it must load it (src/pqdb_load.c)"; exit 1; }
	$(CC) -Iinclude -Isrc $(PROTOCOL_CFLAGS) $(CONTRACT_CFLAGS) $(CFLAGS) -Werror -DPQDB_SONAME='"libplugin-qualification-db-absent.so.0"' \
	    -o tests/reader_absent_test tests/reader_absent_test.c src/qualcost.c src/pqdb_load.c src/json.c $(PIN_LIBS) $(PROTOCOL_LIBS) $(CJSON_LIBS) -pthread -ldl -lm
	./tests/reader_absent_test

# Every fixture the arms of make sabotage read from the checkout: what each target that runs one of their tests builds
# first (tests/sabotage_fixtures.py reads make's database and is red on one missing). Last in the file, because a rule's
# prerequisites are expanded where the rule stands: $(LV2_FIXTURE), named on the sabotage rule above its definition, was
# empty there, and the LV2 fixture was built only by the tests that ran before it in one job.
SABOTAGE_FIXTURES = $(PROG) $(PROG_TEST) $(FAKE) $(OPEN_COUNT) $(SLOW_FSYNC) $(WAITID_COUNT) $(PLAN_REFUSED_DAEMON) $(CONF_TEST) $(MULTIARCH_TEST) \
	$(PROBE) $(PROBE_LOCK) tests/probe-child tests/stress.clap tests/lv2-probe-child tests/rt_interpose.so tests/sched-refuse.so \
	$(LV2_FIXTURE) tests/jack_levels tests/host_scenarios tests/curve_reply tests/order.clap $(SLOW_JOIN)
sabotage: $(SABOTAGE_FIXTURES)
