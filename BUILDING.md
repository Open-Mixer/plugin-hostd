Building plugin-hostd
=====================

    make [PROTOCOL_DIR=<plugin-hostd-protocol checkout>]

The protocol is `libplugin-hostd-protocol.so.0`, the plugin-hostd protocol as a
library of its own (Open-Mixer/plugin-hostd-protocol, 0.4.5 or later, before 0.5), with the
declared protocol beside it (`<plugin-hostd-protocol/surface.h>` and the headers it
includes, the protocol's JSON and mod-host's, the verb table), from
`pkg-config plugin-hostd-protocol` when it is installed (its `make install`, or
the plugin-hostd-protocol-devel and libplugin-hostd-protocol-dev packages),
otherwise from `PROTOCOL_DIR`, a plugin-hostd-protocol tree where the library is
built if missing. The scenario corpus and runner of `make test-jack` and the
protocol page the verb table is read from come with it: the `scenarios`,
`runner` and `protocoldoc` variables of its pkg-config file, or `tests/` and
`doc/protocol.md` of `PROTOCOL_DIR`. The daemon needs libc and that library and nothing else.

JSON is read with the system cJSON, from `pkg-config libcjson` (`cjson-devel`,
`libcjson-dev`).

The probe runner and the page generator also read omx-contract's C headers,
`<omx-contract/numbers.h>` and `<omx-contract/vocabulary.h>`, and the
daemon and the runner spell their JSON string literals through its one writer,
`<omx-contract/json_write.h>`, from `pkg-config omx-contract` (`omx-contract-devel`,
`libomx-contract-dev`, 3.9.0 or later; `CONTRACT_CFLAGS=-I<dir>` for one that is not
installed). The contract directory has no schema-major level: a package is
`<contractdir>/<package>/`, and a document states its format (`x-omx-contract`). The runner's
default rates are omx-dsp's `ORACLE_FLOOR_RATES` (its `omx-dsp/definitions.h`), and the generator refuses
to build or run when the protocol's parameter scales are not the contract's
`PARAM_SCALES`.

The words a probe run writes (`PROBE_REASONS`, `PROBE_OUTCOMES`, `PROBE_STEPS`, `PROBE_SIGNALS`) are the domain `probe`,
which is plugin-hostd-protocol's (`contract.d/probe/probe.json` there, shipped by
`plugin-hostd-protocol-contract`; read the same way, refused by name with 78 when absent; `make
test-probe-domain`, `make test-probe-owner`). The protocol header's lists give the probe the ids of reasons, outcomes and steps, and
the words are the domain's, which the test holds to the header's, word for word. `PROBE_SIGNALS` is marked `x-c-codes`: the
signal codes of `src/probe_words.h` come from `<plugin-hostd-protocol/probe_codes.h>`, the render protocol installs with its headers.

The scopes of a field dump that `describe` reads (`SCAN_FIELD_SCOPES`) are omx-clap's scan domain
(`contract.d/scan/scan.json` there, shipped by `omx-clap-contract`; no version is asked of it), read once at the start
of `describe` through
`scan_words_open` (`src/scan_words.c`); the parser keeps what each scope is, never its name, and a domain that is
absent or short of a scope ends the start with 78.

The machine words (`MACHINE_CORE_BANDS`, `MACHINE_CLOCK_BANDS`, `MACHINE_FAMILIES`) and the qualification words
(`QUALIFICATION_MEASUREMENT_LATENCY_METHODS`, `QUALIFICATION_MEASUREMENT_VOICE_BASES`,
`QUALIFICATION_RESOURCE_THREAD_SCHEDULING`, and the rest of the `QUALIFICATION_*` items) are plugin-qualification's
domains, `<contractdir>/machine/machine.json` and `<contractdir>/qualification/qualification.json`, shipped by
`plugin-qualification-contract` and read installed; this tree holds no copy of either
(`make test-qualification-domain-owned`). The three machine items are marked `x-c-codes`, so the band counts and the
family ids of `src/machine.h` come from the committed render `include/plugin-qualification/machine_codes.h`
(`make check-machine-codes` fails when it is not the installed domain's render); nothing of the qualification domain is
rendered. Both are read
through one function, `domain_words_open` (`src/domain_words.c`), over omx-contract's C loader (`libomx-contract-domain`,
`pkg-config omx-contract-domain`, `omx-contract-devel` / `libomx-contract-domain-devel`; no version is asked of either domain).
The probe runner opens both once at start-up and ends it with status 78 and the loader's code, naming the domain, when
one is absent or invalid. The probe and the schema generator read `OMX_CONTRACT_PATH` (a ':' list, the first
directory holding the domain wins: their test entry, which the Makefile points at this checkout's `contract.d`
followed by the installed contract directory); the daemon reads the installed contract directory only, where
`plugin-qualification-contract` installs both. The tests of this tree read the checkout's own `contract.d`, then the
installed contract directory, through `OMX_CONTRACT_PATH`. `protocol/probe-output.schema.in` names each shared
word list as a `@PROBE_<ITEM>@`, `@MACHINE_<ITEM>@` or `@QUALIFICATION_<ITEM>@` token and holds no list of its own. `make test-vocabulary`
holds every enum of the generated schema to its source, word for word and in order; `make test-machine-domain` and
`make test-qualification-domain` hold the probe's and the generator's words to a changed copy of each domain and its
refusals by name; `make test-contract` checks the contract's own items, against the installed contract and against a
copy of its header with the values changed.

Building without omx-clap
------------------------------

Nothing of omx-clap is needed to build the packages, only to run their checks: `omx-clap-host-tests` is a
`BuildRequires` inside `%if %{with check}` in the spec and a `Build-Depends` marked `<!nocheck>` in `debian/control`.

    rpmbuild -ba --without check packaging/plugin-hostd.spec
    dpkg-buildpackage -us -uc -b -Pnocheck

(`dnf builddep --without check` and `apt-get build-dep --build-profiles=nocheck` install the matching set.) `make
check-no-pins` fails if a build dependency on omx-clap appears outside the check stage.

Regenerating the protocol tables
--------------------------------

The tables in docs/guide.md marked `BEGIN GENERATED protocol:...`, the key list of the man page and the probe output's
schema are generated from `<plugin-hostd-protocol/surface.h>`, plugin-hostd-protocol's: `make gen` rewrites them and `make
check-generated` fails on any drift. The protocol's JSON, mod-host's, the verb table and the protocol page are
plugin-hostd-protocol's, generated and checked there; `make check-no-protocol-copy` fails when a copy of any of them,
or of its headers, is back in this tree.

The daemon's verbs
------------------

The verbs the daemon adds to mod-host's protocol, and the codes they answer, are declared in plugin-hostd-protocol's
domain `plugin-hostd-protocol` of omx-contract's contract directory
(`contract.d/plugin-hostd-protocol/plugin-hostd-protocol.json`, shipped by `plugin-hostd-protocol-contract`), and rendered there into the headers `protocol.h` includes.
A refusal number omx-clap-host answers too (mod-host's `-3` and `-902`, and the pin, parameter and note numbers) is
named once, by omx-clap's `reply.host.*` codes: `make test-verbs-declared` reads the daemon's verbs from that
domain and omx-clap's from its domains `omx-clap` and `host` of the contract directory (`omx-clap-contract`), or the
first directory of `OMX_CONTRACT_PATH` that holds each; its verbs, HOST_REPLY_CODES, HOST_TRACK_KINDS and HOST_EVENTS are read from those domains only (one in the package is refused, one missing from the domains fails).

The words of this tree's domains `plugin-hostd/grouping` and `plugin-hostd/history` (`contract.d/plugin-hostd/`) are rendered by `omx-contract render`
into `include/plugin-hostd/vocabulary.h`, which is committed: `make render-verbs` rewrites it and records
the omx-contract version that rendered it beside it (`vocabulary.h.rendered-with`), and `make
check-rendered` fails on any drift. The package builds run `make check-rendered RENDERED_COMPARE=recorded`: with
another omx-contract installed than the recorded one, the header is not compared and the check says so, so a release
tag builds the same after the channel serves a newer omx-contract. `make install` installs the domains of `contract.d/plugin-hostd/` (the format tables `clap` and `lv2`, `grouping`, `history`) and `make install-contract` the
package `plugin-hostd` of the contract directory (a `MANIFEST.json` with no file). The noarch package `plugin-hostd-contract` carries those files, and `plugin-hostd` and
`plugin-hostd-devel` (`plugin-hostd-dev`) require it at the same version.

Tests
-----

    make test

runs the daemon against `tests/fake-host`, a worker that speaks the same
protocol and dies, hangs or refuses on cue: placement, forwarding, the
ledger, replay to the byte, attribution, quarantine, the storm bound,
`worker_env`, pins, and the verb table against mod-host's README. No jack, no plugin.

The verbs are read from their declarations, never spelled: mod-host's from the
command formats of `mod-host.h`, the daemon's own from plugin-hostd-protocol's
domain `plugin-hostd-protocol` through the rendered header. `tests/verbs_contract.py` fails on a C string
that starts with one, and `tests/perturbation.py` renames a verb in a scratch
copy of that domain's document and of `mod-host.h` and requires the rebuilt daemon to answer the new name and
not the old.

The values plugin-hostd reads from omx-dsp (the probe's default rates, its `ORACLE_FLOOR_RATES`, and the probe
protocol's grid, those rates with its `STANDARD_QUANTA`) follow a moved declaration:

    make perturb-contract OMX_CONTRACT_INC=<dir>

builds the probe and the generator in a scratch copy of the tree with `<dir>` (holding `*.h` and
`omx-dsp/definitions.h`) before the installed headers, and requires what they write to carry that directory's
values; it says which of the two the directory moved. The console's nightly perturbation run calls it on the unmoved
and the moved render of its declaration rule table. `make test-perturb-contract`
(part of `make test`) runs it on this tree's own moved floor (`tests/contract_derived.py`).

    make test-jack OMX_CLAP_HOST=<omx-clap-host> [MOD_HOST=<mod-host> LV2_DIR=<lv2 path> LV2_URI=<a stereo effect> LV2_BUNDLE=<its bundle dir> LV2_PARAM=<a control taking 0.25>]

runs `tests/jack_e2e.sh`: the real workers behind the daemon, over jack inside
a PipeWire of its own (private user, net and pid namespace, torn down on
exit), with `tests/stress.clap` (a passthrough that crashes on a parameter
write, spins, keeps state). It kills workers and reads the graph and the audio
level of a neighbouring chain across the kill. Given omx-clap-host's meter fixtures
(`FAKE_COMPRESSOR_CLAP=/usr/libexec/omx-clap-host/tests/fake_compressor.clap JACK_METER_SOURCE=/usr/libexec/omx-clap-host/tests/jack_meter_source`,
installed by the omx-clap-host-tests package, which the spec and `debian/control` name as a build dependency of the check stage only, by name), it
also reads the meters of a CLAP compressor as `output_set` on the daemon's feedback port, before and after its
worker is killed.

Given `MOD_HOST` and a bundle, it also runs mod-host's scenario corpus against the daemon with an LV2 worker, and kills
an LV2 worker to read the graph and a parameter back. The CI job does this with the mod-host package of the OpenMixer
channel and this repository's fixture bundle: build `tests/plugin-hostd-fixture.lv2/plugin-hostd-fixture.so` and give
`MOD_HOST=/usr/bin/mod-host LV2_DIR=$PWD/tests LV2_URI=urn:plugin-hostd:test:stereo LV2_BUNDLE=plugin-hostd-fixture.lv2
LV2_PARAM=gain`. The world is the whole `tests/` directory on purpose: lilv warns about every entry that is no bundle
before mod-host says ready, and a worker must start behind that (#105).

    make test-jack2 OMX_CLAP_HOST=<omx-clap-host> [...]

is `test-jack` against JACK2's `jackd` (`-d dummy`) instead of pipewire's own jack implementation: the server
Zynthian runs. `JACK_SERVER=jackd` makes `tests/jack_e2e.sh` start a private `jackd` inside the same namespace,
wait for it with `jack_lsp`, and export `JACK_DEFAULT_SERVER` to it, before running the same `tests/jack_e2e.py`.
`JACK_SERVER=pipewire`, the default, is `test-jack` unchanged.

    make test-clap-host [OMX_CLAP_HOST=<omx-clap-host>] [OMX_CLAP_HOST_TESTS=<its fixtures>]

runs the tests of omx-clap-host behind this daemon that came from omx-clap, which tests against nothing above
it (omx-clap#277): `tests/clap-host/hostd_pin_e2e.sh` (`test-clap-host-pin`: `require_pins 1`, `pin_set` with
the true layout `clap_layout_pin` computes and with another, an unpinned plugin and a wrong binary digest) and
`tests/clap-host/hostd_chain_e2e.sh` (`test-clap-host-chain`: a chain of three is one node, its middle member aborts,
is quarantined into a worker of its own and the other two rejoin in order, bit for bit) and
`tests/clap-host/` MPE test (`make test-clap-host-mpe`: per-note expressions through the daemon's worker under a private JACK2
at 48, 96 and 192 kHz). Each runs over jack in a
PipeWire of its own against the installed omx-clap-host (default the one on `PATH`) and the fixtures
omx-clap-host-tests installs (default `/usr/libexec/omx-clap-host/tests`): never an omx-clap checkout. A fixture
that is not there stops the run by name (exit 2).

    make test-clap-host-ump [JACK2_LIBDIR=<libjack of JACK2>]

runs MIDI 2.0 input through this daemon on a desk (plugin-hostd#363, `tests/clap-host/hostd_ump_e2e.sh`): jackd's
dummy driver, the daemon with `OMX_CLAP_UMP_INPUT=alsa`, which its omx-clap-host workers inherit, and a virtual UMP
device on the machine's ALSA sequencer. It needs `/dev/snd/seq` on a kernel that takes UMP clients, jackd, and an
omx-clap-host and omx-clap-host-tests with the MIDI 2.0 input.

    make test-lv2-adapter OMX_CLAP_HOST_SRC=<omx-clap checkout> [MOD_HOST=<mod-host>]

runs `tests/lv2_adapter_e2e.py` in the same private namespace: the daemon in front of a real omx-clap-host and a real
mod-host (the one on `PATH` unless `MOD_HOST` names another). It builds `omx-clap-host` and its LV2 fixture bundle in
the checkout against this tree's headers, and `tests/lv2_fixture.c` into `tests/plugin-hostd-fixture.lv2`. It checks
that `lv2_worker omx-clap-host` runs an LV2 plugin through the adapter; that a plugin the adapter refuses answers
`-512`, with the event naming the `hosting.*` code from the reply to that add, also in a pool worker whose log several
plugins share; that a refused plugin answers `-512` on every add and mod-host is never started for it; and that a
plugin no bundle holds for the adapter, which it answers `-101`, is not found, with no event. It also checks that a tempo set before a kill is handed to the respawned omx-clap-host, and that the note
verbs reach it and come back as it answered them, and are answered `-514` by the daemon for a plugin on mod-host. Where
omx-clap-host does not take them yet (a tempo, Open-Mixer/omx-clap#88; the notes, Open-Mixer/omx-clap#122) the
case prints `PENDING` with the issue and checks what the worker answers today. Without `OMX_CLAP_HOST_SRC` the target
prints `skip test-lv2-adapter` and does nothing else.

`make test-probe` runs the probe runner over `tests/probe-child` and `tests/lv2-probe-child`, stand-ins that print the
lines of plugin-qualify's prober and `lv2_measure`. With `PLUGIN_QUALIFY_BUILD=<plugin-qualify checkout>/native/build`
(`make -C native all` there) it also runs the real ones over plugin-qualify's instrument fixtures: a CLAP synth timed
holding `--probe-notes` at every rate of omx-dsp's `ORACLE_FLOOR_RATES`, and an LV2 synth that allocates on a note
beside its clean twin. Without it those tests print `skip`.

`make sabotage` (`tests/sabotage.py`) breaks the daemon on purpose, one guard at a time, and
requires the named test to go red. The arms run side by side, `SABOTAGE_JOBS` at a time (default: the cores
the process may use, at most 8), each in a directory of its own with its own range of test ports, and print in the
order of the table; `SABOTAGE_JOBS=1` runs them one after the other. `SABOTAGE_KIND=<kind>` and `SABOTAGE_ONLY=<words>`
run some of them; filters that select no arm are red. `SABOTAGE_SHARD=<k>/<n>` runs shard k of n: the table is cut by its
arms' kinds alone, each kind dealt round the shards, so the n shards together are every arm once; CI runs the four shards
as four cells of its test job, and `SABOTAGE_LIST=1` prints the table's size and a shard's places without running anything.
`make check-sabotage-texts`, one of `make test`'s, builds nothing: it holds the text every arm breaks to its file, so a
change that moves such a text is red at once and not when the arms next run.

The last verb is a suspect
--------------------------

A plugin that aborts in a callback dies after it answered `resp 0`, so the verb that killed it is in the ledger and
the respawn would play it again until the storm bound ends it. For `suspect_window_ms` after a reply (a setting, above: the
test plugins die 30 ms after it, and the daemon sees the death 40 to 100 ms later) the last verb the ledger kept, of
the instances of a worker, is a suspect. A worker that dies inside the window, of a crash or an exit and not of a
SIGKILL or SIGTERM from outside, has that verb taken out of the ledger: the value it replaced comes back, or the
parameter goes to the plugin's own, and the event `instance_verb_dropped <instance> suspect:<ms> <command>` names it,
`<ms>` being the age of the reply when the death was seen. The instance that sent it is blamed like the one whose
command was in flight: its crash is counted, and in a pool it is quarantined and leaves the pool alone. A death
outside the window replays everything, as before.

Moving a data table to its owner domain
---------------------------------------

The history keys (V18) and the two format tables (V19) took the same steps, in one commit each, no copy of the old place left
(the format tables have since left this tree for omx-clap's domains `omx-clap/clap` and `omx-clap/lv2`, owner ruling
2026-12-17):

1. The item moves to `contract.d/<owner>/<name>/<name>.json`, the domain named by the item's prefix (`PLUGIN_HOSTD_HISTORY_KEYS`
   is in `plugin-hostd/history`): a header (`$id` `https://openmixer.org/contract/<owner>/<name>`, `info.version`,
   `x-owner`, `x-stability`) over the item, its old `kind` as `x-kind` (`words`, or `sheet` for a table whose `x-value` is
   the old value verbatim), its `doc` as `description`, `since` as `x-since`, and `x-file` the data path it came from.
   `git rm` the data file; `omx-contract validate --installed` and `fmt --check` over the staged domain must stay green.
2. Install it: add the domain to `VOCABULARY_DOMAINS` (its words render the vocabulary header, which must stay byte
   identical) or, for a table nothing renders, to a list of its own beside it; `install_vocabulary_domains` installs it.
3. Move every reader in the same commit: `git grep` the old path and the item name over `src`, `tests`, `docs`, `doc`,
   `packaging`, `debian` and `.github`; the tests reach the new file through one helper (`tests/format_tables.py`,
   `tests/domain_render.py`), never a path of their own. The spec, `debian/control` and the package-list checks of
   `ci.yml` name the new install path, and the spec and `debian/changelog` carry a line under the release.
4. A call-level test holds it: the content equals the old file's (its sha256, frozen at the commit before), the install lands at
   the domain path and nowhere under the old one, the old file is gone, and the reader refuses the old shape
   (`tests/history_domain.py`, `tests/format_domains.py`). Break the new document in a scratch copy and see the test red.
5. Prove the consumer on a copy of the stage box: the repo that reads it runs its own target against your installed domains.
