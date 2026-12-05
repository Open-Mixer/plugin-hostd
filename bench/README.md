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
for an instrument, wired through the plugins in series into the playback ports.

| Id | What runs |
|----|-----------|
| `idle` | the host with no plugin |
| `clap1` | omx-comp as CLAP |
| `lv2-1` | Calf Compressor (LV2) |
| `chain3` | omx-comp, Calf Compressor, omx-delay; a chain under H2, three instances in series elsewhere |
| `clap16` | 16 instances of omx-comp |
| `pianoteq` | Pianoteq 9 playing chords |
| `kill1` | omx-comp, then `kill -9` of the process that holds it |
| `cvp3`, `cvp8`, `cvp16`, `cvp24`, `cvp32`, `cvp48` | chains vs processes: N plugins cycling omx-comp, Calf Compressor, omx-delay, omx-drive |
| `cvc3` to `cvc48` | the same with CLAP plugins only: omx-comp, omx-delay, omx-drive. Under plugin-hostd's chain they share one JACK client, which a chain with an LV2 member does not |
| `cvl3` to `cvl48` | the same with the LV2 builds on every host: plugin-hostd and omx-clap-host through its LV2 adapter, mod-host and jalv, like for like. Every `cvcN` has its `cvlN`: on H1 and on H2 the pair is the same host, the same plugins and the same DSP code in two wrappers, the only clean read of the format. `table.sh` prints it as "CLAP against LV2"; across hosts (H1 CLAP against H3 LV2) the host and the format are mixed and the table does not compare them |
| `cvp24-lv2` | `cvp24` with the LV2 builds on every host, plugin-hostd and omx-clap-host through the LV2 adapter |
| `tp10` | chains vs processes: ten third-party LV2 effects in series, the set of `tools/zynthian/matrix/plugins.json` |
| `grp8`, `grp16` | grouping vs processes: N CLAP plugins cycling omx-comp, omx-drive, omx-delay, omx-drive, omx-comp, where omx-drive is pinned `isolated` |

H1 and H2 take our plugins as CLAP and Calf through the LV2 adapter. H3 and H4 take the LV2 builds of our plugins,
and the row's note says so.

Chains vs processes runs the same N plugins in each of these modes, one row per mode for each N, rate and frame count:

| Mode | Host | Processes |
|------|------|-----------|
| `individual` | H2, no chain declared | the daemon and N workers |
| `chain` | H2, `chain 1 <ids>` | the daemon and one worker |
| `chain-add` | H2, each plugin added with `add <uri> <id> chain:1` (plugin-hostd#143): no worker per plugin and no move; a plugin the chain refuses (a width its head does not take) is added `own`, as Zynthian adds it, and the row says how many | the daemon and one worker, plus one per plugin added own |
| `shared-process` | H1 | one omx-clap-host |
| `shared-process` | H3 | one mod-host |
| `individual` | H4 | N jalv processes |

Grouping vs processes (`grp8`, `grp16`) runs one strip four ways under H2 only:

| Mode | How plugin-hostd runs the strip | Processes |
|------|---------------------------------|-----------|
| `individual` | no chain declared, `require_pins 0` | the daemon and N workers |
| `chain` | `chain 1 <ids>`, `require_pins 0`: the case where every plugin may share | the daemon and one worker |
| `plan` | `grouping on`, `require_pins 1`, a verdict per plugin; `plan 1 <ids>` | the daemon and one worker per segment |
| `pool` | the same plan, then the members it left alone that the pins let share leave for `pool:g1` | the daemon, the chain workers, the isolated ones, one pool worker |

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
| `xruns` | JACK's xrun callbacks over the window, counted by a client of the run's private server (`libjack` through ctypes, no port and no process callback, so it adds no work to the cycle). That callback is the driver's overrun of the period, sent to every client; a client that missed its cycle is an xrun the server logs and tells that client alone, so the server's own log is read too, one event per burst of XRun lines. The row's count is the larger of the two, and when they differ by more than 2 or a tenth of the larger, the note carries both numbers |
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

`xruns`, `latency_frames`, `jack_clients`, `stress`, `repeats` and `spread`, and the modes `plan` and `pool`, are additions to
`omx-bench/1`: a document without them is valid, and a reader that ignores them reads the document as before.

`qualification` is written with `--qualify`: the CLAP plugins on the machine, the seconds `plugin-qualify` took, and how
many it rated suitable.

The DSP load of class `ci` comes from a container on a shared machine and tells nothing about a device; it is there to
show the format. Compare rows of one document, or of documents of one class.

The thread pool of a chain
--------------------------

`bench/chain-thread-pool.sh` is a measurement of its own, outside the matrix: one chain of omx-clap-core's pool fixture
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

Tests
-----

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
