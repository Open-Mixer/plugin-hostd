Benchmarks
==========

`bench/run.sh` runs the same plugins under four hosts on one machine and writes one JSON document per run, in the
`omx-bench/1` format of `schema/omx-bench.v1.schema.json`.

| Host | Program | How it runs the plugins |
|------|---------|-------------------------|
| H1 | `omx-clap-host -n -p P` | every plugin in the one host process, driven over the mod-host protocol |
| H2 | `plugin-hostd -n -p P -c <conf>` | each plugin in a worker of its own, or a chain in one worker; omx-clap-host is the worker; the conf says `require_pins 0` |
| H3 | `mod-host -n -p P` | every plugin in the one host process; LV2 only |
| H4 | `jalv -i -n <name> <uri>` | one process per plugin; LV2 only |
| H0 | openmixer's `strip-native-bench --lanes N --rate R --frames F --seconds S` (`--native-strip-bench PATH`) | the console's native strips (gate, EQ8, compressor, HPF/LPF) on the engine's own walk, no plugin host: the yardstick of the strips family. Its rows come from the program's stdout, one omx-bench/1 row per line, checked against the schema; without the option the row is `unsupported` (`lib/native.py`) |
| H5 | the engine's own command, as Zynthian starts it | a Zynthian native engine (ZynAddSubFX, FluidSynth, setBfree, LinuxSampler, Aeolus): chords from `jack_midiseq` into its MIDI input, measured as the engine and its descendants. Only the scenarios whose family names H5 run it (`lib/native.py`) |

Run it
------

It needs the OpenMixer channel's `plugin-hostd`, `omx-clap-host`, `omx-plugins-clap` and `omx-plugins-lv2`, plus
`jackd2`, `jack-example-tools`, `jalv`, `calf-plugins` and `python3` (on Fedora: `jack-audio-connection-kit`,
`jack-examples`, `jack-tools`, `jalv`, `lv2-calf-plugins`). `mod-host` runs H3 where it is installed. plugin-hostd only suggests mod-host, so a machine that runs a benchmark you
publish installs `mod-host` and `jalv` explicitly; without them H3 and H4 read `unsupported`, never a failure.

    bench/run.sh --class rpi5 --out results/ --rates 48000,96000 --frames 128,256

| Option | Meaning |
|--------|---------|
| `--class rpi5\|desk\|ci` | the machine class; it starts the document id, `<class>-<yyyymmdd>-<seq>` |
| `--out DIR` | where the document goes: `<id>.json` when the run ends whole; after every cell the cells so far are in `<id>.json.partial`, which a run that breaks leaves behind (a valid `omx-bench/1` document of the cells it measured, never read as a whole set) and a whole run removes |
| `--rates`, `--frames` | the matrix; the default is 48000,96000 and 128,256 |
| `--scenarios a,b` | only these scenarios |
| `--hosts H1,H2` | only these hosts |
| `--window S` | seconds of measurement per row, 10 by default |
| `--repeats N` | runs of each row, 3 by default; the document holds the median and the spread. 1 is a quick look; a document that is to say anything needs 3 or more |
| `--stress none\|on\|both` | scenarios that declare stress run without it, with it, or both (the default) |
| `--stress-guard CMD` | run every stress process under this command prefix, for example a load guard (`load-guard.sh bench --`) that refuses synthetic load on a machine that runs a live console. A load that ends before the window (a guard that refused) fails the row, so no row says `stress` beside nothing; the document records the guard under `stress_guard` |
| `--pianoteq-dir DIR` | the directory of Pianoteq's LV2 bundle; the `pianoteq` scenario runs only with it |
| `--qualify` | also time `plugin-qualify --all --isolate` at the first rate and frame count |
| `--keep-governor` | leave the CPU governor alone |
| `--logs DIR` | keep every program's output there |
| `--jack-priority N` | the real-time priority asked of the private JACK server, 70 by default; after it starts, the priority its threads actually run at is read from `/proc`, and a difference is logged as a warning |
| `--periods N` | the periods of the alsa driver's buffer (`jackd -d alsa -n N`; 2 when not given, which is what every run had before), for a setting such as Zynthian's 48000/256 with 3 periods; the dummy driver has none, so it is refused without `--alsa`. The document's `jack` object records the driver, the priority asked and, for alsa, the device and the periods |
| `--stack pipewire` | the same graph on PipeWire instead of jackd: a private `pipewire` (its socket named as the JACK server would be, so `JACK_DEFAULT_SERVER` reaches it; the clock forced to the rate and frames; module-rt at `--jack-priority`) and `wireplumber` on it, every JACK client (hosts, probe, `jack_lsp`) on pipewire-jack's libjack, the default device's ports named `system:…` (`jack.default-as-system`). With `--alsa hw:X` that card alone is enabled, pro-audio profile, `--periods` periods; without it two null nodes on PipeWire's own timer stand for the dummy driver. Needs the packages pipewire, pipewire-jack and wireplumber. The document's `jack` object says `"server": "pipewire"` and `software.jack` names PipeWire's version; the xruns are the probe's alone (PipeWire keeps no per-client xrun log). `jack2` (jackd) is the default |
| `--native-strip-bench PATH` | the H0 rows of the strips scenarios: openmixer's `strip-native-bench.sh` |
| `--family NAME` | every scenario whose `set` or `family` is NAME, beside `--scenarios`; `--family zynthian` is the Zynthian engines family |
| `--modes a,b` | plugin-hostd's placements to run (below); the other hosts' rows run as their family declares them |
| `--pool-max 8,16` | the instances a pool holds before `<name>#2` opens (`pool_config`), one row each, for the pooled placements (`pool`, `pool-add`, `auto`); the row says `pool_max`, and the overflow workers are counted in `processes` |
| `--pool shared\|per-strip` | the strips of a row (`grp32`'s two) add into one pool `fx` (the default) or one each (`fx1`, `fx2`); the row says `pool_shape` |
| `--audio-cores '1;1-2;1-3'` | plugin-hostd's `audio_cores`, one row each (`;` between cpu lists): the worker-count axis |
| `--thread-pool pin,on,off` | the CLAP thread pool, one row each: `pin` as the installed pins give it, `on`/`off` the pins of the row with `pool=cores`/`pool=off` (and `--thread-pool=on\|off` for omx-clap-host) |
| `--polyphony 1,8,16` | the notes held by an instrument scenario, one row each; `pianoteq` and `surge` run 1, 8 and 16 by default |
| `--warmup S` | seconds dropped at the start of every window, 5 by default (it was one reading) |
| `--warmup-pass` | one unmeasured pass of every row at the first rate and frames before the first measured cell (page cache, scans, store syncs) |
| `--resume` | continue the newest document of the class in `--out`: the cells it holds (all but the failed ones) are not measured again and the new ones are appended. A stopped night continues where it was |
| `--matrix-step NAME`, `--channel NAME`, `--channel-url URL` | recorded in the document: the step of `matrix.json`, the package channel and its URL. A run with `--matrix-step` writing into `<pass>/<step>` takes an id no sibling step holds |
| `--allow-unpackaged` | run with software from no channel (a program no package owns, a package installed from a file): a local A/B, never published. Without it a `rpi5` or `desk` run refuses to start and names each one (class `ci` goes on) |
| `--cycle-probe on\|off` | the client at the end of the graph that records when each cycle ends (on by default) |
| `--alsa hw:X` | run the private JACK server on that ALSA device, paced by the card (`jackd -d alsa -d hw:X`), instead of the dummy driver; the rates and frame counts must be ones the card takes, or JACK does not start and the run says so |

By default the run sets the CPU governor to `performance` and puts the old one back at the end, which needs root or
`sudo`. Every rate and frame count gets a private JACK server, `jackd -P 70 -n bench<pid> -d dummy -r <rate> -p <frames>` (the dummy driver has no clock but the CPU's; `--alsa` replaces it), and
every program of the run talks to that server only, so a JACK server already running on the machine is never touched.
The run refuses to start while another JACK server runs above the asked priority, whose graph would preempt the rows (on Zynthian, stop `zynthian` and `jack2` first). An IRQ thread read at or above the asked priority does not refuse it: a `--jack-priority` below the IRQ threads (JACK's own default of 10, for an A/B against it) runs, logs a warning and records it in the document's `jack.warnings`. That is all it checks: kernel threads above the priority, and a user with no real-time permission (where JACK starts anyway, at the normal scheduler, and the run logs a warning), are not prevented.
Each row starts its host fresh on a port of its own and stops it after. The run ends by checking that no process it
started is left, whatever happened, and exits 3 if one was.

A server that stops answering costs one row. The xrun probe, the run's own JACK client, lives in a process of its own
with a 30 s limit on each call: past it the process is killed, the row fails with `JACK did not answer`, and the server
is started again for the next row.

`bench/validate.sh <file>...` checks documents against the schema; a problem prints the file, the row and the rule,
and the exit is 1. `bench/lib/send.sh <port> <line>...` sends protocol lines to a host by hand.
`bench/table.sh <file>...` writes the chains and grouping rows as markdown: the figures with their spread, the ratios of
one process per plugin to one chain, and the xruns summed per mode, with and without stress. A table of grouped against
one process per plugin is made by running the `cvp3,cvp8,cvp16` scenarios on the machine and handing the document to it.

`bench/matrix.sh [--json] <document-or-set-directory>...` reads a matrix run, one document per rate, frame count and
periods (a set directory `r<rate>-f<frames>-n<periods>` or a document), as one result. Rates compare at equal period
length, so it prints one markdown table per periods value (`n2`, `n3` for the alsa driver, `dummy` for the dummy
driver) with a row per period in milliseconds and a column per rate. A cell is the set's clean or xruns verdict, its
frames, and per host its clean cells over its ok cells with the xruns summed; a period under 1 ms is marked `sub-ms`,
and a set that ran no cell, or a set directory with no document, `not reachable`. Under each table, per rate, the
safe minimum: the shortest clean period with every longer period of that rate clean too. `--json` writes the same
result as JSON.

Scenarios
---------

The table is `scenarios.json`. The source is `jack_simple_client`'s sine, or `jack_midiseq` playing five-note chords
for an instrument, wired through the plugins in series into the playback ports as Zynthian routes a chain and as a
chain's worker runs one: a mono input after a stereo client takes both sides (JACK sums them, L+R), a stereo input
after a mono client takes it on both, and an input the plugin's LV2 bundle marks `lv2:isSideChain` (ZamComp's
`lv2_sidechain_in`) is left unwired. Wiring side to side alone left the mono members of `tp10` hearing L alone, and
the one-worker chain read 3 to 7 dB above the same set one process per plugin (Pi 5, 2026-12-02).

| Id | What runs |
|----|-----------|
| `idle` | the host with no plugin |
| `clap1` | omx-comp as CLAP |
| `lv2-1` | Calf Compressor (LV2) |
| `chain3` | omx-comp, Calf Compressor, omx-delay; a chain under H2, three instances in series elsewhere |
| `clap16` | 16 instances of omx-comp |
| `pianoteq` | Pianoteq 9 playing chords |
| `surge` | Surge XT playing chords: the CLAP build on H1 and H2; Surge XT has no LV2 build, so H3 and H4 read `unsupported`, and a machine without `SurgeXT.clap` on the CLAP path reads `unsupported` on all four |
| `kill1` | omx-comp, then `kill -9` of the process that holds it |
| `cvp3`, `cvp8`, `cvp16`, `cvp24`, `cvp32`, `cvp48` | chains vs processes: N plugins cycling omx-comp, Calf Compressor, omx-delay, omx-drive |
| `cvc3` to `cvc48` | the same with CLAP plugins only: omx-comp, omx-delay, omx-drive. Under plugin-hostd's chain they share one JACK client, which a chain with an LV2 member does not |
| `cvl3` to `cvl48` | the same with the LV2 builds on every host: plugin-hostd and omx-clap-host through its LV2 adapter, mod-host and jalv, like for like. Every `cvcN` has its `cvlN`: on H1 and on H2 the pair is the same host, the same plugins and the same DSP code in two wrappers, the only clean read of the format. `table.sh` prints it as "CLAP against LV2"; across hosts (H1 CLAP against H3 LV2) the host and the format are mixed and the table does not compare them |
| `cvp24-lv2` | `cvp24` with the LV2 builds on every host, plugin-hostd and omx-clap-host through the LV2 adapter |
| `tp10` | chains vs processes: ten third-party LV2 effects in series, the set of `tools/zynthian/matrix/plugins.json` |
| `pedal7` | a guitar pedalboard, every stomp on: x42 Instrument Tuner, then Hex Chain Input Trim (hum filter, 50 Hz), Drive, Wah, Modulation (Phaser), Delay and Reverb (guitaramp-suite.lv2), the chain of zynthian-sys's `003-Stomp pedalboard` example. LV2 on every host |
| `zy-*` | the Zynthian engines family (`--family zynthian`), generated into `scenarios.zynthian.json` by `tools/zynthian/engines-list.py` from https://zynthian.org/engines: every native engine as Zynthian starts it (`zy-<engine>-native`, H5) and its LV2 build hosted (`zy-<engine>-hosted`, or the build's absence with its evidence), every plugin synth, MIDI item and effect (one row per plugin of a collection), the racks `zy-rack-synth-*` and `zy-rack-nam-*` (a heavy item into three effects) and `zy-native-rack-*` (a native engine feeding three hosted effects, row field `upstream`). `engines-list.py --fetch --resolve` on the bench host reads the page again, diffs it against the list pinned on 2026-12-02 (new items get rows, removed ones stay flagged) and finds each build (`lv2ls`, `dpkg -S`); it prints the run document's `zynthian_engines`. An item it found no build of is `unsupported`, naming it |
| `grp8`, `grp16` | grouping vs processes: N CLAP plugins cycling omx-comp, omx-drive, omx-delay, omx-drive, omx-comp, where omx-drive is pinned `isolated` |

A plugin of the table may carry `params`, symbol to value: the controls it runs with. Guitarix Flanger runs its LFO
at 1 Hz (`freq`, 0.2 Hz by default), one whole sweep in the one second the output check captures: at 0.2 Hz the
second caught a fifth of the sweep at whatever phase the row's add time left it, and the level moved by dB between
rows of one set. jalv takes them at its start
(`-c symbol=value`, as Zynthian starts it); the other hosts get `param_set` right after the `add`, inside `add_ms`. A
control the host refuses fails the row, so a row never measures a plugin left at its defaults by mistake.

H1 and H2 take our plugins as CLAP and Calf through the LV2 adapter. H3 and H4 take the LV2 builds of our plugins,
and the row's note says so.

Chains vs processes runs the same N plugins in each of these modes, one row per mode for each N, rate and frame count:

| Mode | Host | Processes |
|------|------|-----------|
| `auto` | H2, each plugin added with the one add of plugin-hostd#354, `add <uri> <id> to <rack> place=auto`: what a user who does not choose gets. Every `placed <mode>: <reasons>` reply is kept in `placement_reply`; a daemon before #354 gets `add <uri> <id> default` and the row says so | as the daemon decides |
| `individual` | H2, each plugin added `own` | the daemon and N workers |
| `chain` | H2, `chain 1 <ids>` | the daemon and one worker |
| `plan` | H2, `grouping on`, the pins of the row, `plan 1 <ids>`: the shape Zynthian's engine builds a chain with. Here no pin isolates anything, so one segment is the planner's answer, not a failure | the daemon and one worker per segment |
| `pool` | H2, each plugin added `to <rack> place=pool:fx`, one pool shared by the strips of the row | the daemon and one pool worker per `pool_max` members |
| `pool-add` | H2, each plugin added with the alias word `pool:fx` | the same |
| `chain-add` | H2, each plugin added with `add <uri> <id> chain:1` (plugin-hostd#143): no worker per plugin and no move; a plugin the chain refuses (a width its head does not take) is added `own`, as Zynthian adds it, and the row says how many | the daemon and one worker, plus one per plugin added own |
| `shared-process` | H1 | one omx-clap-host |
| `shared-process` | H3 | one mod-host |
| `individual` | H4 | N jalv processes |

Grouping vs processes (`grp8`, `grp16`, and `grp32`: two strips of 16 that share one pool) runs one strip five ways
under H2 only:

| Mode | How plugin-hostd runs the strip | Processes |
|------|---------------------------------|-----------|
| `individual` | no chain declared, `require_pins 0` | the daemon and N workers |
| `chain` | `chain 1 <ids>`, `require_pins 0`: the case where every plugin may share | the daemon and one worker |
| `plan` | `grouping on`, `require_pins 1`, a verdict per plugin; `plan 1 <ids>` | the daemon and one worker per segment |
| `pool` | the same plan, then the members it left alone that the pins let share leave for `pool:fx`; the second strip of `grp32` plans as chain 2 and its leftovers join the same pool (`--pool shared`) | the daemon, the chain workers, the isolated ones, the pool's workers |
| `auto` | the same pins, each plugin added `place=auto`: the plan and pool decision the daemon takes itself | as the daemon decides |

The strips family (`strip16`, `strip96`: N omx strips, HPF, LPF, gate, an EQ of 8 bands and the compressor on) runs
`individual`, `chain`, `pool` and `auto` under H2, omx-clap-host as H1, and the console's native strips as H0: the
measurement the 2026-11-30 ruling ("strip stages stay native") waits for. The recovery family (`kill-chain`, 16
plugins; `kill-pool`, 8) kills the worker of the first member under `individual`, `chain` and `pool` and times its
audio back. `idle-worker` is the daemon and one empty worker (a plugin added to `pool:fx` and removed), what a rack
costs before its first plugin.

A row runs at each value of the axes that apply to it: `pool_max` to a pooled placement, `audio_cores` to every
plugin-hostd row, `thread_pool` to plugin-hostd and omx-clap-host rows, `polyphony` to an instrument; each is named in
the row, and the soundness gate never takes two values of one axis for twins.

Before the first row a preflight resolves every plugin and host program the planned rows need: a missing one stops a
`rpi5` or `desk` run with exit 2, naming its package (scenarios.json `package`), so no document of `not installed` rows
is written. A pairing that cannot exist (a plugin with no LV2 build under mod-host) is still an `unsupported` row.
Every program of the run has a `HOME` (a scratch one when the bench has none): without it Surge XT does not load, the
daemon's scan of it included (plugin-hostd#383).

`matrix.json` is the one matrix a full pass runs, read by the ops playbook (`ops/playbooks/bench-matrix.yml`): its hosts
(`rpi5`, `omx`), the fixed conditions (48000, 96000 and 192000 Hz; 128 and 256 frames; 3 repeats of 60 s; 5 s warm-up)
and its steps, each one `bench/run.sh --resume --matrix-step <step>` with the step's options. The unit tests parse every
step of it with the runner's own parser.

A row of `plan` or `pool` needs a plugin-hostd with the planner (plugin-hostd#101). Without it the daemon refuses the
`grouping` setting and the row says `unsupported`, with that as its note. The runner starts a daemon once to let it learn
each plugin's pin, then writes a verdict on each line of the daemon's own pin store: `isolated` for the plugins the
scenario names under `unshared`, `in-process` for the rest, and starts the row's daemon on that store with the package
pins off. A plan of one segment is a `failed` row (nothing was left for the pins to cut, so it is the `chain` row), and so
is a pool that the daemon did not form from exactly the members the runner moved into it. One strip is one chain, so the
pool holds that strip's leftovers; sharing a pool across chains is the planner's own later step.
Reading the numbers
-------------------

| Field | Meaning |
|-------|---------|
| `dsp_load_avg`, `dsp_load_max` | JACK's DSP load in percent as the server computes it, read from its shared memory by the probe client (`jack_cpu_load` of `libjack`) once a second over the window, the first reading dropped. A reading of 0.0 on every sample is noted |
| `samples` | how many readings |
| `xruns`, `xruns_driver`, `xruns_clients`, `xruns_log` | three counters over the window. `xruns_clients`: the xrun callbacks a client of the run's private server heard (`libjack` through ctypes, no port and no process callback). jack2 sends that callback to every client once for each overrun of the driver and once for each client that missed the cycle (`JackEngine::CheckXRun`), so 16 late clients of one cycle count 16. `xruns_log`: the events of the server's own log, a burst of `client ... was not finished` lines being one. `xruns_driver`: the driver's overruns, the callbacks less the late-client lines of the log. The row's `xruns` is the driver's; no rule takes the larger (review 2026-12-02, F12: "the probe counted 36, jackd logged 3"). A probe that heard fewer callbacks than the log has lines leaves the driver's count unknown (null) and the row counts the log's events. Under `--stack pipewire` (no such log) the callbacks alone. When the counters differ by more than 2 or a tenth of the larger the note carries them |
| `cycle_end_p50`, `cycle_end_p99`, `cycle_end_p999`, `cycle_end_max`, `period_us`, `misses_per_hour` | when each cycle ended, in µs from its start: a client (`omx-bench-cycle`) wired from the row's last output, so the graph runs it after every plugin, stores `jack_get_time()` less the cycle's start (`jack_get_cycle_times`) each cycle. A miss is a cycle that ended past its period. Its callback is one Python call a cycle in a process of its own (tens of µs on a Pi 5); `--cycle-probe off` leaves it out |
| `pss_split` | PSS in MB by class: the daemon, the workers that are no pool's, the pool workers, the JACK server |
| `sched_fifo` | every process that runs the plugins has a SCHED_FIFO (or RR) thread; false is a gate reason (`sched`); null when the JACK server itself has none (no real-time permission) |
| `placement_reply` | the daemon's answer to every add that named a rack or a place=, `<instance> <placement> <reasons>` |
| `latency_frames` | the capture latency JACK reports at `system:playback_1`, the longest of its range: what the clients on the path declared, not a measurement of the audio; a host that declares none contributes none |
| `jack_clients` | the JACK clients the host put on the graph: every client with ports there after the plugins are wired that was not there before the host started, the source excepted |
| `stress` | `none`, or `busy<cores>+mem<MiB>`: one busy loop pinned to each core the host may use, and a process that keeps touching 256 MiB, running beside the host for the whole window. The same name on the same machine is the same load. The same scenario with and without stress is two rows |
| `repeats`, `spread` | a row run `repeats` times holds the median of each measure, a count taking the higher middle run so it is never understated, and `spread`: `{measure: [min, max]}`. A repeat that fails fails the row and its note says which; a row that is `unsupported` is not repeated |
| `rss_mb`, `rss_mb_total` | resident memory summed over the host's processes at the end of the window |
| `pss_mb_total` | proportional memory (`Pss` of `smaps_rollup`) summed the same way: shared libraries counted once across the processes |
| `processes` | the host's processes: itself and every descendant; under plugin-hostd the daemon and its workers, never its bookkeeping children (the descriptor scan and store sync it forks for a plugin new to the run's state directory, waited out before the window) |
| `process_set` | those processes one by one at the end of the window: `name` (its comm), `pid`, `rss_mb` and `pss_mb` (null where `smaps_rollup` is not readable), sorted by name then pid. Under plugin-hostd it is what each worker holds: one entry per plugin in `individual`, one per chain in `chain`. Over repeats it is the set of the run whose `rss_mb_total` the row carries; `validate.sh` holds its length to `processes` |
| `cpu_pct` | utime plus stime of those processes over the window, in percent of one core |
| `cycles` | audio cycles in the window (window seconds x rate / frames). `table.sh` prints ctx, involuntary and jackd switches per cycle beside the DSP load, the figure that scales with the host's design and not with the frame count |
| `ctx_switches`, `ctx_involuntary` | context switches of all their threads over the window, and how many of them were involuntary |
| `ctx_jackd`, `ctx_jackd_involuntary` | the same for the private JACK server over the same window, since a graph of more clients costs the server switches too |
| `add_ms` | from the first `add` to the last reply; for H2 `chain` and `chain-add` until the chain runs; for H4 until the last client is in the graph |
| `recover_ms` | from `kill -9` of the worker until its client is back and wired as before |
| `status` | `ok`; `unsupported` when the host cannot run the scenario; `failed` when it ran and broke; the note says why |

Under H1, H3 and H4 the killed process is the host itself, so `kill1` ends `failed` with the note `host process lost`.

The document carries `harness` (the commit of the bench, or `OMX_BENCH_HARNESS_COMMIT` for an archive), `channel`,
`software_channel` (the apt origin or dnf repository of each package), `window_s`, `warmup_s` and `matrix_step`;
`software` names omx-clap, omx-dsp, plugin-qualify, the qualification store and the kernel beside the hosts.
`machine.model` never holds a DMI placeholder ("Default string", "To be filled by O.E.M."): the board's name, else the
hostname, and `machine.hostname` always.

`xruns`, `latency_frames`, `jack_clients`, `stress`, `repeats` and `spread`, and the modes `plan` and `pool`, are additions to
`omx-bench/1`: a document without them is valid, and a reader that ignores them reads the document as before.

`qualification` is written with `--qualify`: the CLAP plugins on the machine, the seconds `plugin-qualify` took, and how
many it rated suitable.

The DSP load of class `ci` comes from a container on a shared machine and tells nothing about a device; it is there to
show the format. Compare rows of one document, or of documents of one class.

The thread pool of a chain
--------------------------

`bench/chain-thread-pool.sh` is a measurement of its own, outside the matrix: one chain of omx-clap's pool fixture
(`fake_pool`, made an effect by `fake_pool_effect.patch`) and a passthrough under one daemon, its worker started with
the CLAP thread pool or without it, the chain node's duration per block from `pw-profiler` in a private PipeWire
(plugin-hostd#355). Its header says how to build the fixture; `MODE`, `POOL_WORD` (`cores` or `none`) and
`PLUGIN_HOSTD` choose the row, and one line per run goes to `$OUT/summary.txt`. The figures of 2026-11-30 are in
[docs/placement.md](../docs/placement.md#measured).

What each worker and plugin costs
---------------------------------

`bench/worker-profile.sh` is the profile of plugin-hostd#377, outside the matrix too: one scenario under one placement
(`PLACE`: `own`, `chain`, `pool`, `auto`, each an `add <uri> <id> to <rack> place=<PLACE>`) in a private PipeWire at
`RATE` and `QUANTUM` (dummy driver). The scenarios are 16 and 96 omx-strip instances in one rack (`strip16`,
`strip96`), the `grp16` strip of the matrix as 16 racks (`grp16`), a Zynthian set (`zyn`: Pianoteq 9, Surge XT, Dexed,
Odin2 and sfizz played by `bench/chords.c`, an effect rack of Calf Compressor, LSP Compressor Stereo, Guitarix gx_amp,
Neural Amp Modeler, AIDA-X and Dragonfly Hall Reverb, and ZynAddSubFX beside them as a native JACK engine), and the pool
fixture's chain with and without the CLAP thread pool (`tpool`, `POOL_WORD`). Per process it reads `smaps_rollup` and
the Pss of each mapping (heap, anonymous, each library), per thread the run time and the times scheduled
(`/proc/<pid>/task/<tid>/schedstat`) and the user instructions (`perf stat --per-thread`), each per audio block, and per
node the duration per block from `pw-profiler`. A bare omx-clap-host holding nothing, started as the daemon starts a
worker, is the fixed cost a plugin's figure is taken from. `bench/lib/worker_profile.py` says the fields; one JSON per
row and one line in `$OUT/summary.txt`. Wake-ups and Pss repeat within a few percent from run to run; the time per block
moves with the clock a governor picks, and on a hybrid CPU (omx's Pentium Gold 8505) the per-thread instruction count of
a thread that moves between core types is not reliable, so compare it only where it repeats.

Loading a scene
---------------

`bench/scene-load.sh --out DIR` times what a player waits for: loading a scene of plugins, loading its next snapshot over
the running one, and switching a ZS3 (plugin-hostd#198). The scenes of `bench/scenes.json` go from one plugin to 24 in four
chains. plugin-hostd, mod-host and, where it is installed, jalv run the same scene on a private JACK server each, driven
with the calls Zynthian makes: the add, the ports and their values, the preset, the values of the snapshot, the
connections. A ZS3 sends its presets and then its values without waiting between two lines, to every host alike. The hosts
take turns at running first, and a cell is the median of `--repeats` runs. The bench reads the ports to connect with
`jack_lsp`, a client opened and closed for it: the step `list`, some 30 ms that no cell counts. A host
with more JACK clients makes it a few milliseconds longer.

The table goes to `DIR/scene-load.txt` and every run with the time of each step to `DIR/scene-load.json`. Under the table
stand the cells where plugin-hostd is not the best; `--gate` makes them a failure. "MB" is the proportional memory of the
host's processes without JACK's own segments, whose size no host decides; "MB with the server's" counts them. `--isolated`
gives every plugin a process of its own, `--cold` starts from an empty state directory, and `--base PROGRAM` puts a second
build of plugin-hostd in the table.

Tests
-----

`python3 -I bench/tests/test_scene_load.py` checks the figures of the scene table on texts, with no server and no host.
`python3 -I bench/tests/test_bench.py` needs no JACK server and no host: the schema and validator rules, the xrun probe
against a stand-in `libjack`, the stress processes (pinned, resident) on the machine it runs on, the median and spread,
the plan and pool steps against a stand-in daemon on a socket, the pin verdicts, and the tables. `bench/tests/sabotage.sh`
breaks one line behind each of those guards in a copy and requires its test to go red; `--teardown` also runs the hosts.

## The soundness gate

A median of three back-to-back repeats hides a cell that was disturbed as a whole, and the repeats of one cell share
the machine state, so the spread inside a cell understates the error between cells. The gate compares cells with each
other (`lib/soundness.py`, thresholds at its top):

| check | a cell is unstable when |
|---|---|
| spread | its repeats span more than 10 % of the median (and more than 0.3 points) |
| twin | the same cell at another period count, or in another document, differs by more than 8 % (the work of a cycle does not depend on the periods) |
| stress | the cell without stress reads higher than the same cell with it |
| scaling | the cell reads higher than the same cell at fewer frames |
| state | a repeat ran with the firmware's throttle bits set; or a thermal throttle count (core or package) of a core the host's or JACK's threads ran on rose during a window; or, where the clock is the kernel's to set, the frequency of those cores moved more than 5 % across the repeats. Where the CPU picks its own clock (intel_pstate or amd-pstate active, under the performance governor) the frequencies are recorded and not judged: a core reads 800 MHz one moment and 5 GHz the next |
| output | the strip made no sound, or its level differs by more than 1 dB from the same set run one process per plugin (H1 and H2) |

`run.sh` interleaves the hosts across the repeats of a scenario (A B C A B C), records `repeat_state` (core
frequencies, temperature, `vcgencmd get_throttled`, the cores the host's threads and JACK last ran on, the core that
takes the USB interrupt) before and after each window, captures one second of the strip's output with `jack_rec`
(`output`), reruns a cell that breaks a check alone once, and writes `gate` on every row: `pass`, or `unstable` with its
reasons. `validate.sh` refuses a document with a cell that breaks a check and is not marked unstable; given several
documents it checks them together, which is where the period-count twins are seen. `table.sh` shows an unstable figure
as UNSTABLE and makes no ratio from it. `gate.sh <file>...` prints each failing cell with the `run.sh` arguments that
measure it alone and exits 1.
