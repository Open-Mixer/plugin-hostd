How plugins are grouped
=======================

The same plugins can be packed into processes in different ways. Each way trades CPU and memory against safety: how
much else stops when one plugin crashes. This page names the pieces, draws the six arrangements the benchmark measures,
and says what each benchmark row measures. The exact rules are in the [guide](guide.md); the benchmark itself is
[bench/README.md](../bench/README.md). How the daemon decides which plugins share a client and which clients share a
worker, and how a controller may take part, is the planner's spec, [planner.md](planner.md).

The words
---------

![A dashed grey JACK graph holds a teal worker, which holds an amber chain, which holds three plugins in series](img/grouping-nesting.svg)

The pieces always nest in the same order, and every drawing on this page uses the same colours: the JACK graph dashed
grey, a process blue, a worker teal, a chain amber, a pool violet, a worker of an isolated plugin red, a plugin a white
chip.

- **JACK graph.** The audio server that moves sound between programs, one block of samples at a time, at one sample
  rate (48000, 96000) and one block size, the quantum (64, 128, 256 frames). Every program on it is a JACK client with
  ports of its own, and every block JACK wakes the clients in the order of the links. A block that is not done in time
  is an xrun, an audible click.
- **Plugin.** One effect or instrument: a compressor, a delay, a synth. It is a library in the CLAP or LV2 format, not
  a program, so it runs only inside a host.
- **Process.** A running program with memory of its own. A plugin that crashes kills its process, and every other
  plugin in that process with it. More processes give more isolation, and cost more memory and more switching between
  them every block.
- **Worker.** A process plugin-hostd starts to run plugins: omx-clap-host for CLAP, and for LV2 through its adapter, or
  mod-host for LV2 when `lv2_worker` names it ([Who runs an LV2 plugin](guide.md#who-runs-an-lv2-plugin)). The daemon
  only takes commands and starts and restarts workers; audio never passes through it. The placement of each `add`, a
  `chain` or a `plan` says which plugins a worker holds.
  While no plugin is loaded and LV2 plugins run in omx-clap-host, the daemon keeps one such process started, which
  `status` does not list: the first LV2 plugin is served by it and does not wait for a process to start.
- **Chain.** Plugins in series inside one worker, declared by `chain` or by a segment of a `plan`. A worker that runs a
  chain in one JACK client (omx-clap-host) passes the sound from one plugin to the next in memory; one that does not
  (mod-host) keeps a client per plugin. One crash stops the whole chain. A chain in one client is one thread, so its
  block costs the sum of its members: only plugins in series belong in it.
- **Sibling.** A plugin that takes no output of the one before it: an instrument, or a plugin with no main audio input.
  Siblings run side by side, so the planner never chains them; under `auto` a sibling in a rack runs in the rack's pool,
  where JACK runs each client in parallel and the block costs the largest of them, not the sum.
- **Pool.** A shared worker named by the placement `pool:<name>`. It takes plugins that may share a worker wherever they
  sit in the signal path, so each does not need a worker of its own. A full pool, `pool_max` instances (8 by default),
  opens a sibling, `<name>#2`.

Two more words matter. A **host** is the program that loads the plugins; the benchmark compares four (below). A
**pin** is what plugin-hostd holds for each plugin: the SHA-256 of its files, its parameter layout and, once the
qualification has checked the plugin for crashes and real-time safety, a verdict ([Pins](guide.md#pins)). While pins
are checked, only a plugin whose pin says `verdict=in-process` may share a worker. `verdict=isolated` keeps it alone,
and so does a pin with no verdict yet; a plugin the qualification store isolates for real-time faults only (it asked for
memory, waited or locked while it played, and never crashed) shares the worker of its own chain and no other.
`verdict=refused` runs alone too; under `strict`, for a crash, or when a person wrote the pin, it is not loaded at all.

The four hosts
--------------

| In the bench | Host | What it is | Formats |
|---|---|---|---|
| H1 | omx-clap-host | OpenMixer's host: one process holding every plugin, driven over the mod-host protocol. | CLAP, and LV2 through its adapter |
| H2 | plugin-hostd | The daemon: plugins in workers it supervises, alone or grouped in chains, plans and pools. Its workers are omx-clap-host. | CLAP and LV2 |
| H3 | mod-host | The MOD project's host: one process holding every plugin. | LV2 |
| H4 | jalv | A minimal host: one process per plugin, always. | LV2 |

The six arrangements
--------------------

The first four drawings run the same three plugins, omx-comp, omx-delay and omx-drive, between the test signal (a sine,
or chords for an instrument) and the output. The plan and the pool are drawn on the eight plugins of the `grp8`
scenario, since a plan needs isolated plugins to cut it.

### Individual

H2 with placement `own`; H4 (jalv), always.

Every plugin gets a process of its own, and the sound goes out through JACK and back in between each plugin. Under
plugin-hostd the processes are workers and the daemon stands beside them; jalv runs one process per plugin with nothing
above them.

![Three teal workers, each holding one plugin, linked in series through JACK; the plugin-hostd daemon sits outside the graph and only sends commands](img/grouping-individual.svg)

- Processes: one per plugin (3), plus the daemon under plugin-hostd. JACK clients: 3.
- A crash: stops one plugin. plugin-hostd starts its worker again and puts back the links it made; a jalv that dies
  stays dead.
- The trade-off: the safest and the most expensive. Three programs in memory, and JACK switches between three
  processes every block.

### Shared process

H1 (omx-clap-host) and H3 (mod-host).

One host program holds every plugin. Each plugin is still a JACK client of its own inside that process, and the host
links them in series through JACK.

![One blue host process holding three plugins, each a JACK client, linked in series through JACK](img/grouping-shared.svg)

- Processes: 1. JACK clients: 3.
- A crash: stops all three, and nothing starts the host again. The `kill1` scenario ends `failed` with the note
  `host process lost` for H1, H3 and H4.
- The trade-off: the cheapest in memory and in switching. One faulty plugin takes the whole host down.

### Chain

H2, `chain 1 <instances>`.

plugin-hostd first adds each plugin in a worker of its own, then `chain` moves them all into one worker: each member's
state is saved, it is removed from its worker and replayed in the chain's. The daemon stays outside the sound path and
only gives orders.

![The plugin-hostd daemon above one teal worker holding an amber chain of three plugins in series](img/grouping-chain.svg)

- Processes: one worker, plus the daemon. JACK clients: 1 for a CLAP chain under omx-clap-host.
- A crash: stops the chain. The daemon starts the worker again, the member that crashed it is quarantined to a worker of
  its own, and the chain goes on without it until `quarantine_clear`.
- The trade-off: as cheap as a shared process, run by a supervisor that restarts it.

### Chain, added in place

H2, each plugin added with `add <uri> <instance> chain:1`.

The same result as a chain, built another way: each plugin is added straight into the chain's worker and never gets a
worker of its own first. This row measures what it costs to build the chain, not only to run it. A plugin the chain
refuses (a width its head does not take) is added `own` instead, as Zynthian adds it, and the row's note says how many.

![Three add commands ending in chain:1 lead to one teal worker holding an amber chain of three plugins](img/grouping-chain-add.svg)

- Processes: one worker, plus the daemon, plus one per plugin added `own`. Workers started and dropped on the way: 0.
- A crash: as for a chain.
- The trade-off: a chain's running cost, with no worker started and stopped while the strip is built.

### Plan

H2, pins checked, a verdict per plugin, then `plan 1 <instances>`.

plugin-hostd's planner reads each plugin's pin and cost, and its running history on this machine, and decides which
runs of consecutive plugins share a worker. A run of two or more becomes a chain of place `chain:1.<k>`, `k` counting
the segments from 0. A plugin that shares with no neighbour, an isolated one among them, is placed `own`. `plan_get`
says why each plugin was left alone ([the domain plugin-hostd/grouping](../contract.d/plugin-hostd/grouping/grouping.json) lists the reasons). A plan places
the plugins that are not running and never moves one that runs (the grouping planner, design v2.1, slice (a)); the plan
row adds its plugins before it plans them, so it runs them as the individual row does until a later slice moves running
plugins, and the daemon logs the plan beside what runs ([the guide](guide.md) gives the line). A sibling, a plugin that takes no output of the one before it by its descriptor, starts a segment of its own
and says `sibling`; the plugins in series after it join it, so an instrument heads the chain of its effects, and two
instruments are two segments, never one chain ([the guide](guide.md#the-running-history)).

`grp8` runs comp, drive, delay, drive, comp, comp, drive, delay, with every drive pinned isolated and the rest
in-process. By the rules above that is seven segments: the two comps that sit next to each other share a worker, each
drive is alone, and three plugins are alone because both their neighbours are isolated drives.

![The eight plugins of grp8 in seven workers: three red isolated drives, one teal worker holding a chain of two comps, and three teal workers each holding one plugin with no neighbour to share with](img/grouping-plan.svg)

- Processes: one worker per segment (7 for `grp8`), plus the daemon.
- A crash: stops the segment it happens in. An isolated plugin takes down only itself.
- The trade-off: the isolation the pins ask for, and sharing everywhere else. A plan that comes back as one segment
  is a `failed` row, since nothing was left for the pins to cut and it would repeat the chain row. The rows here give
  each drive a pin of the strip's own, `verdict=isolated`; one the store isolates for real-time faults only is not cut.

### Pool

H2, the same plan, then `pool:fx`.

Start from the plan. Every plugin the plan left in a worker of its own but whose pin lets it share is removed and added
again with the placement `pool:fx`, so they all move into one shared worker. The isolated plugins stay where they are:
no isolated plugin joins a pool, whatever it is isolated for. The row fails unless the daemon forms the pool from
exactly the plugins moved into it.

![The same eight plugins in five workers: one violet pool worker holding 0 comp, 2 delay and 7 delay, one teal worker holding the chain of 4 comp and 5 comp, and three red isolated drives](img/grouping-pool.svg)

- Processes: 5 workers for `grp8` instead of 7 for the plan and 8 one per plugin, plus the daemon.
- A crash: in the pool, stops every plugin it holds; in an isolated worker, only that plugin.
- The trade-off: the fewest processes that still respect every pin. The signal still flows through JACK in the
  strip's order; the pool only changes which worker holds each plugin. One strip is one chain, so the pool holds that
  strip's leftovers.

`grp16` repeats the same five-plugin cycle over 16 plugins: 13 segments in the plan (three chains of two comps, six
isolated drives, four plugins alone) and 10 workers once those four share the pool.

Placement: one add command, owner ruling 2026-11-30
---------------------------------------------------

Status: RULED by the owner 2026-11-30, accepted as proposed, and implemented (plugin-hostd#354, #355). This section is
law for how a plugin is placed; the arrangements above stay what they are, and become the values of one placement. On
the wire the add is `add <uri> <instance> to <rack> [place=<mode>]`, answered `resp <instance> <placement> <reasons>`;
a safety refusal is `resp -546 <mode> own <reason>`; `rack_set <rack> placement=<mode>` is the rack's default and
`rack_get <rack>` gives each member as `<instance>/<request>/<placed>`, the request being what persists. A rack's chain
is the chain of the rack's number. The issues:
plugin-hostd-protocol#216 (the words), plugin-hostd#354 (the command), plugin-hostd#355 (the thread pool of a chain),
zynthian-ui#187 (the plugin card).

**The ruling.** Today a placement takes five verbs (`add` with `own | pool:<name> | chain:<chain> | default`, `chain`,
`plan`, `policy_set` and the pool). plugin-hostd gets ONE add command with an optional placement:

    add <plugin> to <rack> [place=auto|own|chain|pool[:<name>]]

- **`auto` is the default.** plugin-hostd decides from the qualification store: the plugin's cost, its pin and its
  isolation verdict, as the planner does today. A sibling (owner ruling 2026-12-08: an instrument, or a plugin with no
  main audio input, by its descriptor) goes to the rack's pool, `pool:rack<rack>`, never its chain, and says `sibling`;
  its cost is never added to the chain's.
- **Every reply names the placement chosen and its reason**, under `auto` too, for example
  `placed own: pinned, needs isolation (verdict <date>)`.
- **A conflict decided by performance:** the person's choice wins, and the reply notes the measured cost.
- **A conflict decided by safety** (the verdict requires isolation, or the plugin is not qualified for shared workers):
  REFUSED by name, for example `REFUSED placement chain: plugin requires own (qualification verdict)`. Never silently
  overridden, never quietly placed somewhere else.
- **A placement the worker cannot run** (omx-clap#299, 2026-12-02): a chain's worker runs its members in series,
  so it refuses a member with no channel on a side of the walk, an instrument with no audio input, or one wider than
  the walk (`chain N: effect_M (0 in, 1 out) has no channel on a side`). That is neither a safety nor a performance
  conflict, and the add is never lost: under `chain` and under `auto` the plugin runs own, and the reply says so with
  the worker's own answer, `resp <instance> own person-choice,...,chain-refused:-902`. The request persists in the rack
  as it was asked (`rack_get` gives `<instance>/chain/own`), so a worker that can run it in the chain takes it there at
  the next load. The old `add ... chain:<chain>` alias still answers `-501` and leaves the fallback to the controller.
- **Persistence.** An explicit placement persists in the rack. `auto` is decided again at every load, so a new verdict
  or a new cost moves it. A rack has a default `placement=`, and a plugin may override it.
- **A rack longer than one chain** (plugin-hostd#390). A chain's worker holds as many members as its host says in
  `--capabilities` (`chain_members=64` for omx-clap-host, its `OMX_CLAP_CHAIN_MEMBERS_MAX`); plugin-hostd reads the
  number from the host it runs and keeps no copy of it. A member placed `chain` (by `auto` or by the person) whose
  rack's last chain is full opens the rack's next segment, a chain of its own that goes on in signal order, as a plan's
  segments do, its first member the head whose client the controller wires after the segment before it. The reply still
  says `chain`; `plan_get <rack>` shows the segments. Where `auto` opens it, the segment is one more client of the packed
  worker that runs the rack's other segments, as long as that worker runs fewer than `worker_chains_ceiling` chains;
  where the person does, segment `k` is a worker of its own, `chain:<rack>.<k>`, `k` from 1. A worker knows each chain by
  a number, the rack's for its first one and for each later segment one that no chain had before; the controller never
  sees it. A host that says no number of members is never asked for one: its refusal is the bound, as before.
- **A member that runs apart** (plugin-hostd#164). A chain is one client, so its members are consecutive in the rack. A
  member placed `chain` after one that runs outside the chain (isolated by its pin, too costly, placed `own` by the
  person, bypassed for want of a verdict) opens the rack's next segment too, and the controller wires the one between.
  A rack of A, B, C with B apart is three clients in order, A, B in its own worker, C; one chain of A and C would be
  heard as A, C, B. It costs no worker more where `auto` places A and C, for both segments run in one packed worker. The
  cost limit of a chain counts from 0 in each segment. An instrument takes no signal from the rack and cuts nothing.
- **A rack whose members have ports of their own.** `rack_set <rack> ports=member client=<name>`, before its first member,
  is for a controller that makes every link itself. The chain is one client, `<name>`, and each member has its own ports
  in it, `<name>:<member>:<port>`; the links between them are the order, so the daemon sends no order and never cuts the
  rack. The members between two plugins that run apart are a segment, and the controller names it: `add ... to
  <rack>.<k>` and `place <instance> <mode> to <rack>.<k>`, on the client `<name>_<k>`, all of them in the rack's one
  worker; no `.<k>` is the first, `<name>`. A link may name a port as the graph does or by the member's own client
  (`<member>:<port>`); the daemon keeps it by the member and makes it again under the name the port has where the member
  runs now.
  It holds until the last member is removed: the rack is then an ordinary one, and a controller that uses its number
  again names `ports=member` again before the first `add`. A plugin's client name and a rack's never meet: `rack_set`
  refuses the name of a plugin that is there, and `add` refuses with -902 a client name, given or the default
  `effect_<instance>`, that is a rack's or one of its segments'.
- **When a member of such a rack leaves its segment** (it crashed, a person placed it `own`), only that member moves, and
  its links are made again at once. The members before and after it are still one client, so what follows it hears its
  block of the cycle before, until the controller places the members behind it with `place <instance> auto to
  <rack>.<k>`. Then the rack is the same as one declared so from the start. An instrument is a member like any other.
- **A member no segment can hold** runs own: its worker refused it, or its host gives members no ports of their own (an
  omx-clap-host without the word `member_ports` in `--capabilities`, or mod-host, whose LV2 plugins run in no chain). The
  add's and the place's reply say `chain-refused:<code>`, and `rack_get` says it for as long as it holds, after the
  members: `resp 0 auto 1/auto/chain,2/auto/own 2/chain-refused:-902`. A `place` with the mode `chain` that the segment's
  worker refuses is answered with its code; the plugin has left its segment by then and runs own, and the segment it was
  last put in is still the one a later `place <instance> auto` puts it in.
- **Moving a running plugin:** `place <instance> <mode>`. It restarts that plugin, a short audio gap; the reply says so,
  and a UI warns before it sends the move. A member moved out of the middle of a chain leaves two: the members behind it
  go on in the rack's next segment, whose worker starts with them, a short gap for them too. A member moved into the
  chain joins the member before it and the one after it, and their two segments are one again: the members of the later
  one are restarted with their values and connections, in the worker of the first, also when they ran there already, for a
  host takes no chain line that names a member of another chain. The segments keep the numbers of the rack's order. A
  member that is removed leaves its two neighbours where they run.
- **A quarantine keeps the chain whole.** The chain goes on without the member that crashed it, and the member runs
  alone until `quarantine_clear`: a split would stop the members behind it a second time. Until then it is heard where
  the controller wires it, not between its neighbours.
- **The old verbs.** `own`, `chain`, `plan` and `pool` stay ONE release as aliases of add and place, then are removed
  (the rename rule: a renamed word is kept one release).
- **Contract words.** The `placement` enum and the reason words are contract words in plugin-hostd-protocol; a
  controller reads them from there and retypes none.
- **Controllers.** Zynthian's plugin card gets "Advanced → Placement": Auto (recommended) / Alone / In chain / Shared
  pool, showing plugin-hostd's reason line. The console's isolated trips keep sending `auto`.

**The thread pool of a chain (a separate issue, plugin-hostd#355).** Before it only a worker that held one plugin, `own`,
whose pin grants it, got the CLAP thread pool (`worker_start` in src/supervisor.c: a worker of a pool or a chain kept
the option away). The ruling grants it to chain workers too, and so it is now: a chain's worker is started with the pool
when a member's pin grants it and no member's pin says `pool=off` ([placement.md](placement.md#the-clap-thread-pool)). On a Pi 5, 48 voices at 256 frames, the pool takes the
mean process time from 2086 µs to 537 µs; a chain costs 62 MB and 167 k context switches where the same plugins `own`
cost 169 MB and 2.32 M (the benchmark index of 2026-11-29, rows 1, 4 and 7). With the pool a rack keeps the cheap chain
and still uses the Pi's cores.

**Instances of one binary share a worker (owner direction 2026-12-03, plugin-hostd#400).** omx-clap-host loads a plugin
file once per worker and makes every instance from that one load (omx-clap's `struct omx_clap_binary`: one
`dlopen`, one `entry.init`, one factory, the code and its relocations mapped once). Instances in separate workers share
only the kernel's read-only pages; each worker pays its own load, globals and init. So `auto` places a plugin that would
otherwise start a worker of its own, one added with no rack (Zynthian adds each engine `place=auto` with no rack, one
per MIDI channel), in the shared worker of its binary: the pool `bin<key>`, the key 16 hexadecimal digits of the FNV-1a
64 of the binary's resolved path (`PHD_BINARY_POOL_PREFIX`, `PHD_BINARY_POOL_KEY_DIGITS` in plugin-hostd-protocol). The
binary is the file the format resolves: the `.clap` file, an LV2 plugin's `lv2:binary`. Every plugin of one file shares
it, two plugin ids of one `.clap` too. The reply names `pool:bin<key>` and the reason `shared-binary`; `rack_get` and
`worker_list` show the pool. Beside the other rules:

- **The chain rule wins.** A member of a rack goes into the rack's chain in signal order, as before; only a plugin with
  no rack is placed by its binary. Rack heads of one binary in different racks stay in their racks' chains: sharing a
  worker between them needs one omx-clap-host running several racks' chains, each its own client (an open question for
  the owner).
- **Isolation.** Never across a safety reason: `needs-isolation` and `not-qualified-shared` (no verdict under pins, or
  a format pinned only in a world of its own) keep the plugin own, and so does the performance reason `history` (it
  crashed or raised xruns here). Its cost never does (docs/planner.md 7(e)). A member that crashes its binary's worker is quarantined `own`, as in
  any pool. A plugin whose pin grants the CLAP thread pool (`pool=cores`) runs own: a pool's worker never has it.
- **`pool_max`.** A binary's pool is a pool: past `pool_max` instances (8 by default) it opens its sibling
  `bin<key>#2`, which loads the file once more.
- **Only under `auto`.** `place=own`, `place=pool:<name>` and a rack's `placement=` stand as asked.
- **What it does not share.** Data a plugin keeps per instance is not shared by placement. Two sfizz instances in one
  worker share the code, and a sample file only if sfizz shares it inside its process; measured, not assumed.
- **The cost.** One worker is one failure domain and one scheduling unit: a crash stops every instance of that binary,
  and the daemon restarts them together. Each instance is still a JACK client of its own (a wake-up of its data loop per
  block, PipeWire's client memory), as in any pool.

Measured on omx (Pentium Gold 8505, Fedora 45, governor powersave), `bench/worker-profile.sh` at 48 kHz and 128
frames, omx-clap-host 0.38.0 running sfizz 1.2.3 (LV2) and setBfree 0.8.13 (LV2 `b_synth`), each played by one chord
every 2 s, no rack, the .sfz files from the Pi's zynthian-data. `before` is the daemon without the rule (auto ran each
own), `after` with it. Worker Pss is all workers together; wake-ups are the workers' threads per audio block; CPU moves
with the governor from run to run, so it is not compared.

| scenario | before: workers, Pss MB, wake-ups/block | after: workers, Pss MB, wake-ups/block |
|---|---|---|
| `zsnap`: 7 sfizz, 7 .sfz (Pan Flute, SCC Expressive Strings, Steel Drums, Harp, Accordion, Choir, Violins), and 3 setBfree | 10, 143.9, 36.68 | 4, 105.7, 35.86 |
| the 7 sfizz of it | 7, 128.2, 25.58 | 1, 87.9, 24.79 |
| `sb3`: 3 setBfree, one worker (`place=pool`) against own | 3, 18.5, 11.12 | 1, 13.5, 10.70 |
| `sfz2same`: 2 sfizz, the same .sfz | 2, 90.9, 7.36 | 1, 83.2, 7.22 |
| `sfz1`: 1 sfizz | 1, 48.4, 3.66 | 1, 48.5, 3.66 |

- **sfizz does not share sample memory between its instances in one process.** The second instance of the same .sfz
  costs 34.8 MB in the same worker (83.2 - 48.5) and 42.6 MB in a worker of its own: the placement saves the 7.8 MB of a
  worker, its load of sfizz and its JACK client memory, and each instance loads its samples again.
- **The wake-ups hardly move**: one control tick per worker less (#377 names it), since every instance stays a JACK
  client and every sfizz its LV2 worker thread.
- **setBfree is not grouped under auto yet.** Fedora installs its bundle as `/usr/lib64/lv2/b_synth/`, and the daemon's
  bundle search (`proc_find_lv2_bundle`) reads only directories named `*.lv2`, so `b_synth`'s binary is not resolved and
  auto keeps it own (`no-rack`). `sb3` above measures what auto gives once it is found.

The comparison
--------------

The benchmark compares five rows. Four hosts make five because omx-clap-host is measured on both of its formats, and
plugin-hostd both one plugin per worker and grouped. In the documents `bench/run.sh` writes, each of these is one row per
scenario, mode, sample rate, block size and load.

| Row | Host | Arrangement | Scenarios |
|---|---|---|---|
| 1. jalv | H4 | individual | `cvc3` to `cvc48` and `cvl3` to `cvl48`, both with the LV2 builds |
| 2. mod-host | H3 | shared process | `cvc3` to `cvc48` and `cvl3` to `cvl48`, both with the LV2 builds |
| 3. omx-clap-host, CLAP | H1 | shared process | `cvc3` to `cvc48` |
| 4. omx-clap-host, LV2 adapter | H1 | shared process | `cvl3` to `cvl48` |
| 5. plugin-hostd, single and grouped | H2 | individual, chain, chain added in place; plan and pool | `cvc` (CLAP) and `cvl` (LV2 through the adapter); `grp8`, `grp16` (CLAP) |

jalv and mod-host run LV2 only, so under the CLAP scenarios they take the LV2 builds of the same plugins and the row's
note says so. Every `cvcN` has its `cvlN`: under H1 and H2 the pair is the same host, the same plugins and the same
DSP code in two wrappers, the clean read of the format.

The two families, from the `modes` table of [bench/scenarios.json](../bench/scenarios.json):

- **Chains vs processes.** `cvc3` to `cvc48` (CLAP) and `cvl3` to `cvl48` (LV2): 3, 8, 16, 24, 32 and 48 plugins
  cycling omx-comp, omx-delay and omx-drive. Rows: plugin-hostd individual, chain and chain added in place;
  omx-clap-host and mod-host shared; jalv individual. It asks how much grouping saves, and how the hosts compare on the
  same plugins.
- **Grouping vs processes.** `grp8` and `grp16`: 8 and 16 CLAP plugins cycling omx-comp, omx-drive, omx-delay,
  omx-drive, omx-comp, every drive pinned isolated, under plugin-hostd only. Rows: individual, chain, plan and pool. It
  asks whether the planner keeps the isolation the pins ask for while costing close to a full chain.

A plan places only plugins that are not running (the grouping planner, design v2.1, slice (a)), so a grouped row must
plan BEFORE it adds: the fair benchmark declares the rack (`add … to <rack> place=auto`, or a plan made before the
adds) and its rows are measured that way; a row that adds its plugins and then plans them waits for slice (b), which
applies a plan to new adds, and until then runs them as the individual row does (owner ruling 2026-12-08). `plan_get`
with no chain answers each plan beside what runs, so a row can show that its plan was applied.

Packed workers (design v2.1, slice (b)). A rack's chain that `auto` placed is one JACK client, and the chains of
several racks share one worker process, `pack:<k>` in `worker_list`, up to `worker_chains_ceiling` (8) of them; the
ninth opens a second. A new chain prefers a packed worker whose chains have the same head plugin, else the first one
with room. A plugin with crash history on this host class (a crash within `history_keep_days`, or a quarantine now)
is never packed: its chain runs alone, and a packed worker still running an instance of it takes no new chain. A
person's placement (`place=chain`, `own`, a named pool, a rack's `placement=`) is never packed. Running chains are not
moved between workers; that is slice (c). A member that crashes a packed worker is quarantined to a worker of its own,
and the other chains come back in their packed worker, each told its own order. A packed worker that dies with no
culprit (a kill from outside, no verb in flight) starts again as the same pack, every chain in one new process, nobody
quarantined, and the log says `pack:<k> w<k> died with no culprit: its members ... start again together`; only a second
such death within `storm_window_ms` splits it, each member to a worker of its own, so that the next death names its
culprit. `plan_get` lists every rack `auto` placed beside the plans, and `plan_get <rack>` answers its plan
(`make test-pack`: real omx-clap-host workers, the stress plugin aborting one of them).

The individual and chain rows run with `require_pins 0`; the plan and pool rows with pins on, the daemon's own pin
store holding the verdicts and no package pins. Other scenarios (`cvp`, mixed CLAP and LV2; `tp10`, third-party LV2
effects) are listed in [bench/README.md](../bench/README.md#scenarios).

Parallel clients by server
--------------------------

A chain is one JACK client, one thread, its members in series: its cost is the sum of theirs. Separate clients are
woken by the server on as many cores as are ready, so their cost is the largest of theirs, when the server runs them in
parallel. The grouping planner prices them so (design v2.1 §5); the console runs its workers on PipeWire's jack
(`pipewire-jack`) and Zynthian and the benchmark on JACK2, so the premise is measured on both
(`make bench-parallelism [JACK_SERVER=jackd]`, [tests/parallelism_e2e.py](../tests/parallelism_e2e.py)): 8 instances of
the test plugin `tests/stress.clap`, each spinning 400 µs in every process call, at 48000 Hz and 256 frames (a
5333 µs period: one instance is 7.5 % of it, eight in series 60.0 %), as 8 workers (`own`), one worker of 8 clients
(`pool:p`) and one chain (`chain:1`), none linked, in a private server. The figure is the rise of the server's DSP load
(`jack_cpu_load`) over the same arrangement with the spin at 0, the median of 0.25 s readings over 6 s. The run proves
its injection: a chain that does not rise to half of the serial 60 % prints no row (sabotage: the spin written to
another parameter, a rise of -0.5 %, refused).

| Server | CPU, threads | own | pool | chain | Separate clients |
|---|---|---|---|---|---|
| PipeWire 1.6.12 | AMD Ryzen 7 PRO 8700GE, 16 (other jobs running) | 7.9, 8.7 % | 8.0, 8.2 % | 60.0, 60.1 % | in parallel |
| JACK2 1.9.22 | AMD Ryzen 7 PRO 8700GE, 16 (other jobs running) | 7.5, 7.7, 7.5 % | 7.7, 7.6, 7.6 % | 60.0, 60.0, 60.0 % | in parallel |
| PipeWire 1.6.12 | Intel Pentium Gold 8505, 6 (idle) | 14.1, 13.6 % | 13.7, 13.4 % | 59.2, 58.8 % | in parallel |
| JACK2 1.9.22 | Intel Pentium Gold 8505, 6 (idle) | 14.3, 14.3 % | 14.3, 14.3 % | 60.2, 60.1 % | in parallel |

Measured 2026-12-08, each figure one run. PipeWire runs separate pipewire-jack clients in parallel as JACK2 does: 8
clients cost one to two instances' time (two on 6 threads, one P-core and four E-cores), the chain the sum of eight, on
both servers alike. So the planner's "parallel = max" holds on the console's server too, and its cost model needs no
chains-only fallback there. Not measured: clients linked in series and joins (the order the graph imposes), the console's
own node group and quantum, real instruments (the fair benchmark's rows, on both servers, are a later slice), and the
Pi.

What each row measures
----------------------

The first four figures are the ones to compare first; the rest explain them. The field names are those of the
`omx-bench/1` document ([Reading the numbers](../bench/README.md#reading-the-numbers)).

| Figure | Field | Meaning |
|---|---|---|
| dsp % | `dsp_load_avg`, `dsp_load_max` | JACK's DSP load as the server computes it, read once a second over the window: how much of each block's time goes to processing. Higher means less room before clicks. |
| rss MB | `rss_mb_total` | resident memory of all the row's processes together, at the end of the window |
| add ms | `add_ms` | from the first `add` to the last reply; for a chain and a chain added in place, until the chain runs; for jalv, until the last client is in the graph. How long building the strip takes. |
| xruns | `xruns` | blocks that came too late in the window: JACK's xrun callbacks, counted by a client of the run's own server, and the server's own log; the larger of the two |
| latency | `latency_frames` | the capture latency JACK reports at `system:playback_1`, the longest of its range: the delay from the source to the output as the clients on the path declare it, in frames. Divide by the sample rate for time: 256 frames at 48000 Hz is 5.3 ms. It is declared, not a measured round trip; a host that declares none adds none. |
| processes, JACK clients | `processes`, `jack_clients` | how many programs the row runs (the host and every descendant; under plugin-hostd the daemon and its workers, not the scan and store-sync children it forks at an add), and how many clients it put on the JACK graph. This is where the arrangements differ most visibly. |
| rss, pss MB | `rss_mb`, `rss_mb_total`, `pss_mb_total` | rss counts a shared library once in every process that maps it, so many processes look larger than they are; pss shares those pages out between the processes, the honest figure for real memory |
| cpu % | `cpu_pct` | user and system time of the row's processes over the window, in percent of one core, beside JACK's own DSP load |
| context switches | `ctx_switches`, `ctx_involuntary`, `ctx_jackd`, `ctx_jackd_involuntary` | how often the row's threads were switched out, and how many of those switches were involuntary; then the same for the JACK server, since a graph of more clients costs it switches too |
| recover ms | `recover_ms` | in the `kill1` scenario: from `kill -9` of the process that holds the plugin until its client is back and wired as before. Only plugin-hostd recovers; the other hosts lose their process. |
| output level | `output` | one second of the strip's output recorded with `jack_rec`, its level in dB. A silent row is not a pass, and under H1 and H2 a row whose level differs by more than 1 dB from the same plugins run one per worker is marked unstable. |

Every row runs at each sample rate and block size of the run (48000 and 96000 Hz, 128 and 256 frames by default), and
the scenarios above run twice: on a quiet machine, and beside a stress load, one busy loop pinned to each core the host
may use and a process that keeps touching 256 MiB. Each row runs three times by default, with the hosts interleaved
(A B C A B C), and the document keeps the median and the spread. A row whose DSP load repeats span more than 10 % of
their median (and more than 0.3 points) is run once more on its own, and if it still does, it is marked unstable and no
ratio is made from it. The same holds for the other checks of [the soundness gate](../bench/README.md#the-soundness-gate):
twins, stress, scaling, machine state and output.

The private JACK server of a run uses the dummy driver unless `--alsa hw:X` names an audio interface, and it never
touches a JACK server already running on the machine.

What the daemon itself costs
----------------------------

Audio never passes through the daemon: the worker's process callback is the same code under plugin-hostd as in
omx-clap-host alone, and a worker spends the same instructions per block either way. What the daemon adds is its own
process, beside the audio cores: the idle tick every `idle_ms`, the relay of the controller's verbs, and its memory.
Measured on x86 (Core Ultra 9 285K, a fedora:45 container, a private PipeWire graph at 128 frames), plugin-hostd with
one chain of 12 CLAP plugins (8 omx-strip, LSP compressor, LSP parametric EQ x8, LSP limiter, omx-reverb) and the same
12 one per worker, `perf stat -e instructions:u` over 10 s, the median of three:

| | 48 kHz | 96 kHz | 192 kHz |
|---|---|---|---|
| chain worker and pad worker, instructions per block (omx-clap-host alone) | 157 788 (157 606) | 155 183 (155 094) | 154 040 (153 939) |
| daemon with the chain, instructions per block, before #367 | 31 776 | 15 928 | 7 984 |
| daemon with the chain, instructions per block, with #367 | 170 | 85 | 43 |
| daemon with 13 workers, instructions per block | 797 | 399 | 199 |

The daemon holds 9.0 to 9.3 MB resident at every rate, 2.1 MB of it its own (its heap and libcrypto's relocations).

Before #367 the tick walked the 10 000 slots of the chain and plan tables seven times while one chain or plan existed.
Before #368 it asked each worker for its death with a system call of its own on every tick: with 48 idle workers the
daemon's main thread spent 2752 us a second on a CPU, 1404 with one call for every child.

A verb the controller sends costs the daemon about 11 000 instructions to relay, a few microseconds; the reply waits
for the worker, which applies a `param_set` at its next block and answers then (2667 us at 48 kHz / 128, the same
through the daemon as to omx-clap-host directly).

What one worker per plugin costs is the worker's process, not the daemon: about 3 800 instructions a block of its own
client, and about 3.3 MB of proportional memory each, 0.43 MB of it libcrypto's relocations, which every worker maps.
That is what a chain saves.
