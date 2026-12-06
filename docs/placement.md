Core placement: the workers on the audio cores, the daemon off them
===================================================================

plugin-hostd runs each chain (and each plugin that may not share) in a worker process of its own. On a small machine,
a Raspberry Pi 5 with four cores, the kernel and the JACK server decide where those processes run unless someone pins
them. A plugin's own threads do not help: Surge XT 1.4.0 and the other plugins measured on the Pi 5 ignore CLAP's
thread-pool extension, so one instrument is one audio thread. Several instruments use several cores only when each
runs in a worker of its own on cores the daemon, the UI and the system are kept off.

The setting `placement` does that.

The policy
----------

- **Audio cores.** `audio_cores` is a cpu list (`1-3`, `2,3`). Empty, the default, is every cpu the daemon may run on
  when it starts (its affinity, so a `taskset` or a cgroup is honoured) except one: the cpu of least capacity, the
  lowest of a tie. A list that names a cpu outside that set refuses the start.
- **The reserved cores** are the daemon's cpus that are not audio cores: by default the one of least capacity
  (below). The daemon pins itself and all its threads there at start. The processes it starts that are not workers,
  the descriptor scans and probes, are forked from it and inherit that mask. The UI is the system's to pin there (`taskset -c <cpu>`, or
  `CPUAffinity=<cpu>` in its unit; stderr names the cpu at start). With no reserved core left (`audio_cores` names
  every cpu) the daemon is not pinned, and stderr says so.
- **Each new worker** is pinned (`sched_setaffinity`, in the child before it runs the worker program, so every thread
  it creates, its JACK or PipeWire thread included, inherits the mask) to all the audio cores, never to one core of
  them. The kernel then places the threads: workers that run side by side spread over the audio cores, and workers
  linked in series stay where the last one woke them. A respawned worker, and one made anew (a chain formed, a group
  split by a death, a quarantined member moved out), gets the same mask.
- **The reserved core is lent** while the workers' audio threads outnumber the audio cores (below, Lending the reserved
  core): every worker the policy pins is then pinned to the audio cores and the reserved ones, and goes back to the
  audio cores alone once the threads fit again. The daemon stays on the reserved core throughout.
- **Chains and isolated plugins.** A chain, whether declared by `chain` or a segment of a `plan`, is one worker. A
  plugin the planner leaves alone, an `isolated` verdict among them, gets a worker of its own, on the
  audio cores as every other. Zynthian still sees one chain.
- **`worker_env`.** A format whose workers were given a cpu list by `worker_env` keeps that list: the policy does not
  move those workers, and they report no core.
- **`placement none`** pins nothing. Nothing is pinned, the workers inherit the daemon's mask,
  and the reports say `-`.

The configuration
-----------------

In the settings file (`-c`, or `$XDG_CONFIG_HOME/plugin-hostd.conf`):

    placement spread        # or none
    audio_cores 1-3         # empty: every cpu the daemon may use but the one of least capacity

and on the command line, over the file: `plugin-hostd --placement=none`.

Why not one core per worker
---------------------------

The first `spread` pinned each new worker to one audio core of its own, the least loaded: by the sum of the
qualification costs of the workers on it, or by their count when a cost was unknown, so with no records the workers went
round the cores. That is what a series chain of workers cannot take. JACK wakes the clients of a chain one after the
other within each period; each worker on a core of its own is woken on a core that was idle, so every hop pays an
interrupt to another core and the exit from its idle state, and a 48-worker chain pays it 48 times a period.

The desk benchmark of plugin-hostd 0.16.0 (Intel Core Ultra 9 275HX, 24 cpus, governor performance, JACK2 at 96 kHz and
64 frames, 0.67 ms periods, three repeats; the `chains-vs-processes` scenarios, every plugin a worker of its own, linked
in series) measured it. Each row is the DSP load and xruns at 48 plugins with no other load, then with all cores kept
busy:

| 48 plugins in series | DSP, idle cores | xruns | DSP, busy cores | xruns |
|---|---|---|---|---|
| plugin-hostd, one worker each, one core each (CLAP) | 69.3 % | 491 | 41.1 % | 128 |
| jalv, one process each, no pinning (LV2) | 31.5 % | 0 | 39.0 % | 0 |
| omx-clap-host, one process (CLAP) | 25.3 % | 0 | 39.4 % | 0 |
| plugin-hostd, one worker for the chain (CLAP) | 13.6 % | 0 | 15.2 % | 0 |

plugin-hostd and jalv ran the same number of processes, JACK clients and context switches (820 000 to 880 000 a run); the
difference is the pinning. It is about 5 µs a hop with idle cores and disappears when every core is kept busy, which is
what a wakeup on a cold core costs. Over every chain length the one-core-per-worker rule had 1100
xruns, 967 of them at 48 plugins, 110 at 32 and 16 at 24; jalv had 3. On a Pi 5 with three audio cores and 16 plugins
or fewer the hops were too few to show.

With the whole audio set the kernel may keep a series chain on the core that woke it, and still spreads workers that run
side by side. A chain declared as one worker is the cheapest of all and stays the way to run many plugins in series.

Lending the reserved core
-------------------------

A worker runs one audio thread for each JACK client it opens: one per instance in a worker of its own or a pool, one
for a whole chain (a `chain`, a segment of a `plan`) in a worker that runs a chain in one client (omx-clap-host), one per
member in one that does not (mod-host). JACK wakes the clients that do not feed each other at once, so
while the audio threads outnumber the audio cores two of them share a core in every period, and the period's critical
path is two plugins long where a core was left idle for the daemon. On a Pi 5 that is four instruments in workers of
their own on three audio cores. The Zynthian Pi bench of 2026-12-06 (plugin-hostd 0.23.12, JACK2 dummy driver, 256
frames, Surge XT, 8 notes over 4 instances, plugin-hostd#447) read JACK's DSP load at 4 instances as:

| rate | plugin-hostd, own, 3 audio cores | omx-clap-host, one process on 4 cores |
|---|---|---|
| 48000 | 4.4 % | 2.5 % |
| 96000 | 8.1 % | 4.6 % |
| 192000 | 16.4 % | 9.4 % |

and the same for both at 1 and 2 instances. On a build host held to four cpus (AMD Ryzen 7 PRO 8700GE, `taskset -c
4-7`, 192000 Hz and 256 frames, 4 instances of omx-test-pool-voice with 4 notes each) the doubling is exact: 77.7 %
under `spread`, 39.3 % for omx-clap-host and 39.3 % for plugin-hostd under `placement none`.

So the count decides. The audio threads are counted over the workers the policy pins (`worker_env` workers are not, they
run where their list says): one for a chain's worker that runs it in one client, one per instance for any other. While they are more than the audio
cores, every such worker is pinned to the audio cores and the reserved ones; as soon as they fit, back to the audio cores
alone. The count is taken when a worker is started, so it starts with the mask it needs, and at every tick of the daemon,
so an instance added to a pool or a worker gone moves the others within a tick. A thread whose mask is not the policy's
(a CLAP thread pool's helper, pinned to one core of its own) is left where it is. stderr says each change, with the
count, the audio cores and the reserved ones.

The daemon and the UI keep the reserved core to themselves while the audio fits beside them, and give up a share of it
only when an audio thread would otherwise wait for another: the kernel puts a woken real-time thread on the reserved
core when every audio core runs one, since the daemon and the UI run below it.

Where auto puts a rack's member whose cost is unknown
----------------------------------------------------

`add <uri> <n> to <rack>` with no `place=` (auto) puts a plugin that may share a worker into the rack's chain: one worker,
one JACK client, the members run one after the other in one thread. With the members' costs known it stops at
`group_cost_max` (`cost-over`). With no cost known it used to chain every member, and a chain of instruments is serial
by construction: four omx-test-pool-voice instances added so (plugin-hostd#452, a build host held to four cpus, 256
frames, the dummy driver) read 77.9 % DSP at 96000 Hz where each in a worker of its own read 25.2 %, and overloaded at
192000 Hz (2405 xruns over 3 runs) where own read 40.1 % and none.

A member is fed by the chain only when it has an audio input; a source (an instrument, a generator) after the chain's
head is a layer, which the chain's worker hands silence and runs after the others in the same thread. So, with no cost
known, auto chains a member only when:

- the rack's chain holds no member yet (it heads the chain), or
- the member has an audio input: an LV2 plugin whose Turtle declares an `lv2:AudioPort` that is an `lv2:InputPort`, a
  CLAP plugin whose descriptor in place (the scan of an earlier add of the same binary, by the digest its pin holds)
  lists an audio port `in`.

Any other member, a source or a plugin whose ports cannot be read before it runs (a CLAP plugin never scanned here),
goes into the rack's pool, `pool:rack<rack>`: one process for all of them, a JACK client each, so they run side by side
on the audio cores; a member whose pin grants the CLAP thread pool, which no pool gives, runs `own`. The reply says
`cost-unknown` as before. A member whose cost is known is placed as before. A rack of effects with no costs known stays
one chain once each member's ports are known; until then its members after the head share the pool.

Pinned LV2 plugins in a shared worker
-------------------------------------

An LV2 plugin's pin holds only in a world that holds its own files: a bundle elsewhere on the search path may extend
its description, so a worker that sees the whole path could load what nobody hashed. Up to plugin-hostd 0.23.12 that
kept every pinned LV2 plugin in a worker of its own while `require_pins` was on: `add ... to <rack> place=chain` and
`place=pool` were refused, and `auto` placed each one `own` (`not-qualified-shared`). On the Zynthian Pi
(plugin-hostd#421, 2026-12-04, 48000 Hz, 256 frames) a guitar rack of 7 LV2 plugins ran in 7 workers, 838 MB RSS and
8.92 % DSP, where mod-host ran it in one process, 143 MB and 8.14 %.

A worker's world is narrowed to the plugins it holds, so it may hold more than one:

- **own**: the world of its one plugin.
- **a chain or a pool of a row whose worker finds each plugin by walking its world at that plugin's add** (`world_grows`:
  the `lv2-clap` row, omx-clap-host, which walks `LV2_PATH` again at every add): the union of the bundles of the
  plugins it holds. The worker starts in the world of its first member; before each next member's add, or a member's
  replay into it, the daemon builds the union again with the member that joins, in the same directory, and the worker
  finds it at that add with no restart. A respawn starts in the union of the members it holds. A plugin whose bundle is
  not found is refused `-501`, and so is an LV2 plugin added to a shared worker of another row (a chain headed by a CLAP
  plugin), whose world is not narrowed.
- **a row whose worker loads its world once, at its start** (`lv2`, mod-host): a member added later would not be in it,
  so a pinned plugin of that row stays alone under `chain` and `pool` as before (`-501`, `auto` places it `own` with
  `not-qualified-shared`); the verb `chain` still forms a chain of them in a worker started in the union.

The qualification still decides who may share: under `pin_mode first-use` a plugin of the `lv2-clap` row joins a chain or
a pool only with an `in-process` verdict, as a CLAP plugin does; with none, or `isolated`, `add ... place=` refuses it
by name (`-546 <mode> own not-qualified-shared`, or `needs-isolation`).

The placement is decided on the store's verdict of the plugin's files as they are now: `add ... to <rack>` and
`add ... place=` look the plugin up in the qualification store (the lookup `pins_resolve`, section 4 of
pins-from-the-store.md) before they decide. Up to 0.23.12 only the add itself looked it up, after the decision, so the
first add of each plugin in a daemon's life was decided on no pin at all: `auto` placed it `own`
(`not-qualified-shared`) and `place=chain` or `place=pool` was refused, whatever its record said. On the Pi every rack
was loaded so.

What loading a rack costs
------------------------

A rack loads one `add` at a time, and each add is answered only when its plugin runs. On the Zynthian Pi
(plugin-hostd#422, 2026-12-05, against mod-host 0.10.11) a guitar rack of 7 LV2 plugins took 676 ms where mod-host
took 205. Most of it was a worker per plugin (above, Pinned LV2 plugins in a shared worker): a shared worker is started
once for the rack. Of the daemon's own part of each add (`tests/add_cost.py`, `make bench-add-cost`):

- **each file of the plugin is hashed once while it is unchanged.** The store's lookup, the placement, the pin's check and
  the descriptor's name each took the digest of the same files (four to five reads of the binary per add, and as many
  for every next instance of the plugin). A digest is kept by the identity of the file it was taken of (device, inode,
  size, modification and change time) and given again unread while that identity holds; a file written, renamed over
  or touched since is hashed again. `pins_loaded` trusts the same identity after the add.
- **a member that joins a shared worker is linked into its world alone**, beside the members' links, so no member's
  bundle is looked for again: the world was built whole at each join, and the n-th add of a rack read the others'
  manifests again.

Which core is reserved
----------------------

The daemon and the UI need little, so the core kept for them is the weakest one, and the audio keeps the strong ones.
The capacity of each cpu is read from `/sys/devices/system/cpu/cpu<n>/cpu_capacity`, which the kernel writes on hybrid
and big.LITTLE machines; where a cpu lacks it, from `cpufreq/cpuinfo_max_freq`; where both are missing, nothing is
known. The reserved core is the cpu of least capacity, the lowest of a tie, so a machine whose cpus are all alike (a
Raspberry Pi 5) keeps cpu 0 as before.

Reserving cpu 0 on a hybrid cpu takes a performance core from the audio. On the Intel Core Ultra 9 275HX of the desk
benchmark, cpus 0-7 are performance cores (`cpu_capacity` 1000) and 8-23 efficiency cores (765): with cpu 0 reserved,
48 workers had 7 performance cores where `placement none` gave them 8, and `none` had fewer xruns in three of four
cells at 96 kHz/64. Now the daemon sits on cpu 8 and the workers keep all eight performance cores.

What reports the core
---------------------

- `worker_list`: each record is `<worker>:<pid>:<format>:<state>:<core>:<pool>:<place>:<instances>`. `<core>` is
  always `-`: no worker is pinned to one core of its own. `<pool>` is `on` or `qualified` (below). The place still holds
  colons, so a record is read from both ends: six fields on the left, the instances on the right.
- `plan` answers `resp 0 <segments> <cores>` and `plan_get` `resp 0 <segments> <reasons> <cores>`: `<cores>` has the
  shape of `<segments>` with each member replaced by `-`, so `1,2;3` reads `-,-;-`.

The CLAP thread pool
--------------------

omx-clap-host's pool of helper threads (`--thread-pool=qualified|off|on`, omx-clap-core#395) sizes itself from the
worker's affinity mask: N cores, N - 1 helpers. Under `spread` that mask is the audio cores, so a Pi 5 with three audio
cores gives a pool two helpers. The pool is the plugin's qualification's to give, never a global switch,
and it travels in the plugin's pin as the word `pool=cores` (or `pool=off`) after the verdict:

    pin_set <uri> <files> <layout> verdict=isolated pool=cores

A CLAP or lv2-clap worker of a plugin whose pin says `pool=cores` (and is not a refusal) is started with
`--thread-pool=on`, after the cpus above are set, so the mask it sizes the pool from is the one the policy gave it. The
plugin runs in a worker of its own, or as a member of a chain (`chain`, `add ... chain:<chain>`, a plan's segment), whose
worker is then started with the option too (plugin-hostd#355, the owner's ruling of 2026-11-30): a rack keeps the cheap
chain and still uses the cores. A `pool:` placement is refused for it, and a pool's worker never gets the option: it
holds plugins that sit anywhere in the graph.

omx-clap-host's `on` serves every instance of the worker that asks for `clap.thread-pool`; it has no grant per instance
yet. So a chain's worker gets the option when a member's pin grants it and no member's pin says `pool=off`: a member
its qualification measured not faster or not safe with the pool keeps the option away from the whole chain. A member
that asks for the pool with no word in its pin runs its tasks on the helpers as the extension lets any host run them, in
parallel and at the audio thread's priority (omx-clap-core docs/thread-pool.md). A granting member that joins a running
chain whose worker was started without the option, or a `pool=off` member that joins one started with it, forms the
chain again in a worker started as its members now say, a restart of the chain; a respawn starts it with the option
again. Every other worker is started with no option, the host's `qualified`, which grants the pool to no plugin. The
pool's waits past the block are in the worker's `xruns` line, so they are attributed as any xrun is. Pins are read while
`require_pins` is on, so the pool is too.

Measured
--------

**The thread pool of a chain (plugin-hostd#355), a build host, 2026-11-30.** `bench/chain-thread-pool.sh`: a chain of two
members, omx-clap-core's pool fixture (`fake_pool`, 16 tasks a block of 48 sine voices each, made an effect by
`bench/fake_pool_effect.patch`) then a passthrough, added `chain:1` under `require_pins 1`, the workers on cpus 4-7
(`worker_env`), a private PipeWire at 48000 Hz and 256 frames (budget 5333.3 µs), 60 s each (11 249 blocks), the chain
node's duration per block from `pw-profiler`. The host (Intel Core Ultra 9 285K) was shared with other jobs, load 16 to 27 on
24 cores; omx-clap-host 0.36.0. Before, the devel daemon (0.23.2) refused the fixture's pin with `pool=cores` in the
chain (`resp -501`), and the chain ran with it pinned without the word, serial:

| daemon | pin | worker | mean µs | p50 µs | p99 µs | p99.9 µs | max µs | over budget |
|---|---|---|---|---|---|---|---|---|
| devel 0d7c3f54 (before) | `pool=cores` refused, then none | `qualified` | 564.7 | 554.5 | 647.1 | 666.5 | 1248.1 | 0 |
| this branch (after) | `pool=cores` | `on`, `--thread-pool=on` | 233.8 | 207.6 | 420.5 | 543.9 | 591.0 | 0 |
| this branch, control | none | `qualified` | 573.9 | 566.9 | 653.3 | 678.8 | 976.3 | 0 |

The chain's block takes 2.7 times less at the median with the pool, 1.5 times less at p99, on four cores (three
helpers); the control shows the difference is the pool and not the daemon. The Pi 5 figure the ruling cites (48 voices,
256 frames, the fixture alone in omx-clap-core's bench: 2086 µs serial, 537 µs pooled) is the same fixture on slower
cores; a chain under plugin-hostd on the Pi is not measured here.


On a Pi 5 (docs/evidence/placement-pi5-2026-10-29/): two and three LV2 instruments (Obxd, Monique) in
workers of their own, 60 s each, under the first `spread` (one core each). The workers sat on cores 1-3 and the daemon
on 0, and core 0 fell from 7-9 % busy to under 2 %; the sum over the cores was 2-3 points lower. Neither mode had an
xrun at that load: the instruments use a fraction of one core. Core 0 is the reserved core there still, since the Pi's
cores are all alike. The desk measurement of series chains is above, under Why not one core per worker.
