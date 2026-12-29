# The planner: plugin-hostd schedules the plugin graph like an OS

Status: RULED by the owner 2026-12-08 (16:00-17:15) for sections 1 to 6 and 8, the rulings of 2026-12-08 and 2026-12-09
folded in where they are cited; PROPOSED for the parts of sections 7 and 9 that no slice has built yet, which are marked
`design` there. Settled: this page is law for how plugin-hostd decides which plugins share a client and which clients
share a worker, and for how a controller may and may not take part. It is the one owner of the planner's design in this
repository; the design note it grew from (planner design v2.1, superseding v1, the openmixer-www technical note
"the grouping planner") is folded here, and the arrangements, the placement command and the parallelism measurement
stay in [groupings.md](groupings.md), which this page links and does not repeat. Umbrella Open-Mixer/plugin-hostd#473;
slices #476 (a), #477 (b), #478 (c), #479 (d), #480 (e), #481 (send racks); the two readers are the console placement
spec (ruled 2026-12-09, in the console's design tree) and Zynthian's placement view (zynthian-ui#230).

The owner's centre (2026-12-08, ~16:00): "hostd analyses the graph and makes the changes and plans depending on the
configuration, unless set manually; start one way and migrate dynamically, like any OS scheduler". The planner is a
scheduler's problem and a dataflow problem (ruled 2026-12-08): serial-edge clustering, a synchronous dataflow graph,
min-cut, the critical path, measured costs and deadline admission. The daemon partitions; the audio server dispatches.

## 1. What exists, and what each fact fixes (checked 2026-12-08, design v2.1, at the paths it gives)

- **omx-clap-host already runs several chains per worker**, each in its head's JACK client (`omx-clap-core/src/effects.c`
  `CHAINS_MAX 64`; `chain_expect` joins a member with no client of its own). Only plugin-hostd kept it to one chain per
  worker. Several chains per worker is a plugin-hostd change, and slice (b) made it.
- **A move was break-before-make from a stale checkpoint**: `sup_place()` evicted, re-added, loaded the worker's last
  periodic `state_save`, replayed the parameters and the links it had relayed, and answered `restart`. The pieces of a
  migration exist; the order gives a gap and old state. Section 5 orders them.
- **State is complete per instance** (`state_save/state_load <dir>`, the same bytes as the blob the console's in-process
  slots save with the show, ruled 2026-12-08). JACK link control lives in the host; plugin-hostd had no JACK client and saw only the links it relayed.
- **The console runs plugin-hostd and its workers on pipewire-jack, on the console's clock**; Zynthian and the benchmark run
  JACK2 (our 1.9.22, owner 2026-12-07). Two servers, one design: section 6.
- **The console placed by itself** (`own | pool:omx-lv2 | pool:omx-clap` by suitability, no rack) and its `add` carried no
  rack. omx-strip runs in-process in the engine; plugin-hostd hosts the console's external inserts only. Section 8.
- **Zynthian** sent bare adds and then the topology as `plan <chain> <members>`, its plan being the rack, effects inside
  each chain, no sends.
- **The benchmark's one rack was a default** (`strips` = 1) while eight MIDI channels were fed in parallel: a scenario
  field, not daemon code. The re-modelled benchmark of section 7 fixes it.
- **plugin-hostd#400** (`auto` with no rack → `pool:bin<fnv64>`, reason `shared-binary`) becomes a soft preference, 2.2.
- **The history is the observer's store**, per plugin, binary digest and host class (`src/history.h`): `cpu_p95_solo`,
  `pss_mb_solo`, the windows, `crashes_solo`, `crashes_grouped`, `restarts_grouped`, `quarantines`, `last_crash*`, within
  `history_keep_days`. Missing: the rate, the quantum and the server on the window (section 6).
- **The benchmark records `rss_mb_total` and `pss_mb_total`**; the published 271 against 1347 MB (fluidsynth ×8 pooled
  against own) is RSS. Co-location savings for small effects are unmeasured until a row prints both.

## 2. The model (the scheduler's objects) — RULED 2026-12-08

**Rack = channel = one serial chain = one JACK client (one thread).** The kinds have one shape to the planner: an
instrument channel (MIDI → instrument → effects), an audio channel (input → effects), an FX channel (the sum of sends →
effects: a join, run after its feeders), a bus or master (a join). Between racks the graph is parallel except at the
joins; the critical path is the slowest channel, then its FX return, then the master. **The audio server is the
dispatcher**: it orders clients by their links and wakes the ready ones in parallel on the cores it has. plugin-hostd
never dispatches, pins no core of its own choosing ([placement.md](placement.md) is about cores), orders no wake-up.

**A worker (process) holds several clients; a client is a chain of 1..k plugins.** The planner decides two things only.

### 2.1 Chain cuts, inside a rack, along serial edges

A rack is one chain unless cut by a safety reason (`refused`, `verdict-isolated`, `no-verdict`, `format-world` → `own`;
a verdict that is isolated for real-time faults only cuts nothing, 2.2 rule 2b), by `format-mixed`, by the host's
`chain_members` (plugin-hostd#398, `chain:<rack>.<k>`), or by the deadline on the serial sum: the member
that takes the rack past it runs `own`, told, never refused (section 7(e), #197), and the rest of the chain stays whole. A **sibling**, a source by its descriptor or a member the
live graph shows taking no rack member's output, never joins the open chain: it gets a client of its own in the rack. An
instrument heading its effects is the chain's first member, not a sibling: `[I F F]` is one chain, Zynthian's today. A
**layer** (omx-clap#303) and a **parallel branch** are siblings. The words are the domain `plugin-hostd/grouping`
([contract.d](../contract.d/plugin-hostd/grouping/grouping.json)); `sibling` is 0.2.0's.

### 2.2 Worker packing: which clients share a process

Bin-packing under hard constraints, then soft preferences, never changing what a client computes.

Hard, in order:

1. **A manual placement is pinned.** An explicit `own`, `chain`, `pool:<name>` from a person or a controller's policy,
   or a rack's `placement=`, is never moved; the planner packs around it. `auto` is the only movable word.
2. **An isolated verdict**, by what it is for (ruled 2026-12-25):
   - **a. A crash, or a check that did not end** (every isolated verdict but b's, a quarantine, crash history) → a
     worker of its own, always. A `pool=cores` grant is no such pin: the plugin's chain then runs in a worker with the
     thread pool (plugin-hostd#355), and it joins no pool.
   - **b. Real-time faults only** (inside its audio call it asked for memory, waited or locked, and nothing else is held
     against it) → the worker of its OWN chain. It shares with the members of its chain and with nobody else: no other
     chain joins that worker, and it joins no pool. What it risks is a late block, and JACK makes the whole chain wait
     for it wherever it runs; in the chain's worker the chain loads faster and holds one process (Raspberry Pi 5, a
     chain of 8 with two such plugins: 629 ms against 727 to add, 2.75 % against 3.30 % of the period, 53 MB in 1
     process against 104 MB in 5). A crash there restarts the chain, not the plugin alone (0.6 to 0.7 s against 0.31 s),
     and from then on a names it and it runs alone, until a person clears its quarantine, as any plugin.

   The store says which of the two it is, from the codes the qualification domain names
   (`QUALIFICATION_OWN_CHAIN_CONDITIONAL_CODES`, `pqdb_own_chain_of`). A pin written by hand (`verdict=isolated` in a
   pin file or a `pin_set`), a store or a reader that does not say it, and any other fault beside the real-time ones are
   a.
3. **A named pool** → that pool's workers and cap only.
4. **One format per worker.**
5. **The per-worker deadline and the live RAM** (`MemAvailable` or the cgroup; no static budget, owner 2026-12-05). The
   deadline says which worker a client joins, never whether it loads: where no open worker admits it, a new one is
   started.
6. **The blast radius is derived per show from the crash history** (ruled 2026-12-08, 16:45), under a declared ceiling.
   A plugin with crash history on this host class and server (`crashes_solo + crashes_grouped + quarantines > 0` within
   `history_keep_days`) gets a worker of its own and no chain holding it is packed. Chains whose plugins have no crash
   history pack up to `PHD_WORKER_CHAINS_CEILING` (a contract declaration in plugin-hostd-protocol, `worker_chains_ceiling`,
   8: the console's pool cap, so a crash re-racks one channel group and 128 channels take at least 16 workers). A plugin
   with `restarts_grouped > 0` (collateral deaths) counts against packing it with many. No retired-settings list, no
   configured radius: derive, don't configure (ruled 2026-12-08).

Soft:

- **Homogeneous workers**: chains with the same type set pack together (section 4). Built in (b) as the head plugin.
- **Binary affinity, soft** (ruled 2026-12-08), weighted by the type's measured `pss_mb_solo`: large for sample-based
  instruments (Pianoteq, fluidsynth, sfizz: plugin-hostd#400's win, one load, one sample set when the plugin shares it
  in-process, measured), near zero for small effects whose code pages the page cache shares anyway. So omx-strip on 128
  channels is 128 clients over at least 16 workers. Not built yet: (b) defers it, 7(b).
- Equal otherwise: first-fit decreasing by cost into open workers of the same type set; a new worker only when none admits.

| case (`auto`, nothing pinned) | clients | worker |
|---|---|---|
| instrument channel I→F1→F2 | one chain `[I F1 F2]` | packed with same-type-set chains, at most the ceiling per worker |
| the same instrument on 3 channels | 3 chains (parallel: cost = max) | one worker when its pss is large and the deadline admits; else spread |
| audio channel in→F1→F2 | one chain `[F1 F2]` | packed as above |
| FX channel fed by 4 sends | one chain, a join after its feeders | packed; its cost sits on the critical path after the feeders' max |
| a layer I2 after head I1 | `[I1 F…]` + `[I2]` sibling client | the rack's worker (one failure domain per channel) |
| a parallel branch | its own client, `sibling` | the rack's worker |
| an isolated verdict (2.2 rule 2a), or a plugin with crash history | its own client | its own worker, always |
| a verdict isolated for real-time faults only (2.2 rule 2b) | in its chain, as any member | its chain's worker, which no other chain joins |
| a named pool `pool:fx` | one client per member, as today | that pool's workers only, its cap, `#2` past it; never moved |
| a rare type (cost unknown) | its chain | its own worker until measured (section 4), then packed |

**Invariants, held by tests** (`tests/planner_test.c`, a 10 000-seed property): two members share a chain only along an
unbroken serial run in one rack; two chains share a worker only under every hard constraint; a pinned placement is where
the person put it; a plan of serial members with every edge 1 is byte for byte the plan before this design; a worker's
client costs sum to at most D·period; chains per worker at most the ceiling; no worker holds a plugin with crash history
or with an isolated verdict of either kind beside another chain; a plugin isolated for anything but real-time faults has
no worker mate at all.

## 3. The loop: place fast, observe, re-plan on events, migrate — RULED 2026-12-08

1. **Initial placement at add, never waiting for planning.** A new member goes to its rack's chain (serial) or, as a
   sibling, to a client of its own; the chain's worker is the rack's current one, else the first open worker of its type
   set with room under the hard limits, else a new one (or the pre-warmed spare, section 4). Cost unknown →
   `cost-assumed`, admitted provisionally. The add answers in the time one `replay_add` took before. Built in (b).
2. **Observe, with no new polling.** The events the daemon already receives: adds and removes, the workers' `xruns` and
   death lines, the controller's connect and disconnect lines. New: the daemon opens one JACK client and takes the
   port-connect and graph-order callbacks (the live edges, sends, joins): callbacks, not polls. Measurement windows (CPU
   and Pss per worker) ride on the supervision tick the watchdog has; a window closing is the event; no new timer. The
   vocabulary (section 4) is derived at every such event from the live racks and the history, never read from a setting.
3. **Re-plan on events only**: a link change; an add or a remove; an xrun attributed to a worker; a measured cost drifting
   past the prediction by the history's tolerance; a worker over its deadline or RAM; a quarantine or a crash (the blast
   radius changes); a type's cost becoming known. The planner is pure (`src/planner.c`: the same inputs give the same
   plan, byte for byte); its output is a diff against the running placement: moves, each with a predicted gain (DSP on
   the critical path, RAM, radius) and a cost (one move). `plan_get` with no argument is THE host-wide plan (owner
   2026-12-08): one record `<chain>:<planned>:<running>` per chain the planner placed, and where the two differ the
   daemon would move members. Built in (a) and (b) ([the guide](guide.md#verbs-the-daemon-adds)).
4. **Dynamic migration with hysteresis** (section 5): a move is applied only when its gain is at least
   `PHD_MIGRATE_MIN_GAIN` (a declared fraction of the period), the plugin's `PHD_MIGRATE_COOLDOWN` has passed, and at most
   `PHD_MIGRATES_IN_FLIGHT` (recommended 1) moves run, since a move is a second live instance's RAM and CPU for the fade.
   A plugin that crashes while moving is quarantined `own`. Declarations, never settings. `design`, slice (c).
5. **Pinned stays pinned**: never in the diff; `rack_get` shows the request, so a reload sends what it sent.

**Who writes the plan: nobody but the planner (ruled 2026-12-08, "the planner is a scheduler").** There is no `plan_put`
and the console sends no `plan` or `chain` line (the console placement spec §1; zynthian-ui#230 "it writes no plan"). A controller
takes part in placement in exactly two ways: it names the rack on the add, in signal order (`add <uri> <n> to <rack>`,
the add goes to the end of the rack), and it may ask for a MODE, `place=<mode>` on the add or `place <instance> <mode>`
later, which the daemon takes as a pinned request (2.2.1) or refuses by name when the qualification forbids it
(`-546`, [groupings.md](groupings.md#placement-one-add-command-owner-ruling-2026-11-30)). Everything else the controller
READS: `worker_list`, the host-wide `plan_get`, `rack_get <rack>`, and the reply of its own add, refreshed by the daemon's
events, never polled. `plan` and `chain` are aliases for one release (`PHD_PLACEMENT_ALIASES`) and then gone. `pack:<k>` is a
RESULT word, the place a packed worker shows in `worker_list`; it is not in the placement modes and no controller can
request it (2026-12-09, plugin-hostd-protocol#262).

**What the controllers show, derived, never stored** (ruled 2026-12-07 for the assistant's status row, applied here):
the reply's placement and reasons (`placed <mode>: sibling, measured-cost…`) are a read-only fact on the rack's row,
re-read from `rack_get` or the add reply. An explicit mode chosen in a UI is a pinned request, sent with the add and the
only placement the show saves; `auto` is the default and saves nothing.

## 4. Learning the show's vocabulary — RULED 2026-12-08, `design` until slice (d)

V is the multiset of (binary digest, plugin id) over the live racks plus the history rows of this host class and server
with at least two windows.

1. **Exact costs per type at the running rate.** `cpu_p95_solo` exists; the window must record the rate, the quantum and
   the server, so a 48 kHz JACK2 row never prices a 96 kHz PipeWire show; the deadline (7(e)) prefers the measured figure
   once two windows agree.
2. **Homogeneous workers.** The packer's soft key is the chain's type set ⊆ V; a worker's set is the union of its chains';
   the smaller union wins. Slice (b) built the first form of it, the head plugin.
3. **Pre-warm (ruled):** ONE spare worker per (format, type set) in use, with the vocabulary's binaries loaded and nothing
   instantiated, so a usual add is spawn- and dlopen-free. The host's idle hold (`omx-clap-core/src/idle_hold.c`) keeps
   an empty worker alive today; missing is a "load <file>…" verb with no instance. Sized by V (0 when V is empty),
   counted by the live-RAM admission, dropped first under pressure.
4. **Outliers.** A chain holding a type outside V, or with fewer than two windows, is packed alone (`measure-first`, a
   new reason word for the owner), measured, and migrated into a homogeneous worker (3.4) when known. Nothing is refused
   for being rare.

Missing in plugin-hostd: the rate, quantum and server on the window, the pure derivation of V, the type-set key, the
pre-warm verb and the spare's accounting, `measure-first`.

## 5. Make-before-break migration: the swap is a host crossfade — RULED 2026-12-08, `design` until slice (c)

| step | today | missing | size |
|---|---|---|---|
| 1. fresh state of the ONE instance | `state_save <dir>` per worker, periodic; `ckpt_alone()` picks one instance | send `state_save` right before the move (one RPC the daemon already sends) | plugin-hostd, small |
| 2. instantiate in the TARGET while the old runs | `replay_add` re-sends the add line; the host names the client `effect_<id>` and the old one is alive | a worker-local instance number: the daemon keeps the public id and maps it to (worker, local id) for the move; the controller never sees the local one | plugin-hostd: the id map in `instance_t` and every forward (medium); omx-clap-host: nothing |
| 3. restore state, params, INPUTS | `state_load`, `replay_tail`, `replay_conns` exist | connect the new instance's inputs only (MIDI, audio in), outputs unlinked: it runs warm beside the old | plugin-hostd: split `replay_conns` (small) |
| 4. the output swap | `jack_connect/disconnect`, each at a period boundary: a pure JACK swap gives one period doubled or silent | **a crossfade in the host (ruled)**: an output gain ramp per instance, RT-safe, no allocation (the chain already crossfades bounces); verbs `fade_in <inst> <frames>` and `fade_out <inst> <frames>`; both instances connected to the same destination while the ramps run, the server's input summing being the crossfade; then disconnect and remove the old | omx-clap-host: the ramp and two verbs (small, RT); plugin-hostd: the sequence (medium) |
| 5. destroy the old, keep the id | `evict` and remove exist | after the fade; a failure at any step aborts and leaves the old running | plugin-hostd, small |
| 6. stateful tails | not in `clap.state` | the crossfade covers them; a plugin whose state save is refused is not migratable, `no-move:state`, and stays | the rule only |

The cost of a move is one instance's RAM and CPU twice for `PHD_MIGRATE_FADE_FRAMES` (declared; one period for effects)
plus the blob; hence one move in flight. The sequence is server-independent (section 6): only connect, disconnect and the
host's ramp.

**Who links, and how a move is followed (checked 2026-12-08).** In the console the links are the console's, not the
daemon's: the strip lays its hosted plugin's edges through the PipeWire link factory (connect-new, then
disconnect-stale), and the daemon's link ledger records only `connect` verbs relayed through it, which the console never
sends; today's restore already works that way, the daemon emitting `instance_restored` and the console re-resolving the
ports and re-laying. Zynthian's zynautoconnect owns its links the same way. Names DO change on a move: the console asks
a client name per slot and two live clients cannot share it (JACK uniquifies to `name-01`; no rename exists), so the new
instance gets the move's temporary name and its port names with it. The accepted design, one path to audio and nothing
stored: the daemon owns the LIFECYCLE and the FADE, the controller owns the LINKS, and a move is a three-beat protocol
(ruled 2026-12-08). `instance_moving <id> <worker> <client>`: the controller lays the new instance's edges beside the
old. The daemon's own JACK client (slice (a)) sees the new ports linked, the derived trigger with no ack verb, and runs the
crossfade. `instance_restored <id> <worker> <client>`: the controller re-resolves and drops the stale edges. No links land
within `PHD_MIGRATE_LINK_TIMEOUT` (declared) → the move aborts and the old keeps running. The daemon re-linking from its
ledger is rejected: the ledger is empty for these plugins, and it would make a second link owner.

## 6. PipeWire too: two servers, one design, two cost models — RULED 2026-12-08

1. **Server-independent**: the planner and the packer (pure functions over racks, edges, costs, pins, history); the chain
   (one client, an in-process walk); the host crossfade and the migration sequence; the vocabulary; the state round trip;
   the refusal and reason words. Nothing in them names a server.
2. **Proven on pipewire-jack before the console relies on it**, measure first (ruled). The question above all was
   parallelism: whether separate pipewire-jack clients run in parallel as JACK2 clients do. Slice (a) measured it on
   2026-12-08 on two machines and both servers: eight separate clients cost one to two instances' time and a chain the
   sum of eight, on both servers alike, so "parallel = max" holds on the console's server and the model needs no
   chains-only fallback there ([groupings.md, Parallel clients by server](groupings.md#parallel-clients-by-server), with
   what is not yet measured: linked clients and joins, the console's node group and quantum, real instruments, the Pi).
   Still to prove there: (a) the port-connect and graph-order callbacks fire, with what latency, and whether a connect
   made by one client is seen by the daemon's client in the same period; (b) a connect and a disconnect each take effect
   at a quantum boundary, with no duplicate or dropped period, under the fade.
3. **The cost model is keyed by server** (name and version) beside the host class: the history record and the
   qualification store's figures gain a `server` field, and the planner never prices a PipeWire show from JACK2 windows.
   `design`: the window does not carry it yet.
4. **The fair benchmark runs on both servers**: every re-modelled row twice, the server in the row, the Groupings page
   and the Zynthian book showing both; a row that exists on one server only is marked, never generalised.

## 7. The slices, in dependency order, each with its proof

Each slice's proof is its gate; a slice is done when the proof is observed, not when the code is merged.

**The benchmark re-model, used from (a), on both servers**: 8 channels = 8 racks (`strips: 8`), the same instrument on
several racks (fluidsynth ×8, sfizz ×7 on the VPO SFZs, Pianoteq ×3), each rack `[I, fx-gx3]`; two FX returns (reverb,
delay) fed by sends from all eight; the vocabulary show: 16-24 channels of omx-strip plus the same reverb, the same delay
and one outlier. Rows print the server, DSP %, rss AND pss, workers, clients, wake-ups per block, xruns; the gate is
`auto ≤ min(chain, pool)` on every row within tolerance, fx-gx3 unchanged. Lane C's fairness (notes per member, 1/N at
analysis, clipping fails) is the precondition.

**The fast bench and the compare-then-replace (ruled 2026-12-09).** After slice (b) merges and the Pi's daemon is that
version, the Pi runs the planner rows once (`omx-when pkg-in-channel plugin-hostd <version> devel/rolling -- pi-bench`,
honouring `/root/pi-busy`) against the 12-08 grouped baseline, and a comparer judges the run by declared criteria:
`bench/planner-fast.criteria.json` and `pi/planner-compare.py`, which live with the bench step in the ops repository, not
here. EXPECTED opens a PR that replaces the planner rows on the bench pages, the guide (#351), the Zynthian proposal and
the book; DIFFERS sends a note to the coordinator and replaces nothing. A row is never replaced by hand.

### (a) Observe and plan, no moves — BUILT (plugin-hostd#483, plugin-hostd-protocol#254, merging)

The sibling rule and `plan_get` with no argument; the pure planner; the `grouping` setting retired with no read-and-warn
release (ruled 2026-12-08: a retired setting is refused at once, `--check` over every shipped conf, `tools/check-confs.sh`,
[the guide](guide.md#running)); a plan applies only to members not yet running (a new add, a replay after a crash or a
restart), so "a plan is always applied" moves nothing until (c); the parallelism row of section 6 published. Proof: unit
tests (series, parallel, diamond, `[I F F]`, `[I] [I]`); the 10 000-seed property; the no-move-of-running sabotage; the
shipped-config check red on a conf naming `grouping`. Still open from (a): the daemon's own JACK client with the two
callbacks and the rate, quantum and server on the history window, which (c) and 6.3 need.

### (b) Apply to NEW adds, several chains per worker — BUILT (plugin-hostd#484, plugin-hostd-protocol#258 and #262)

`planner_pack` is pure, `planner_pack_admits` the single copy of the hard rules (a client that is pinned, or holds an
isolated or a crashed plugin → alone; one class per worker; at most the ceiling; cost within the limit when set); a
worker runs several chains, one client each, keyed `pack:<k>`; an `auto` rack chain starts in the first packed worker
that admits it, one with the same head plugin first, else a new one; a person's placement is never packed; running
members never move. Crash attribution per worker: an attributed crash quarantines its culprit and the pack's other
chains come back in order, and the culprit's next chain runs alone (`history_crashed`). The demo of 2026-12-09 (a
container, real omx-clap-host workers, a JACK2 dummy driver) found and #484 fixed: `plan_get` with no argument now lists
every rack an `auto` add placed, packs included (it answered `resp 0`); a pack that dies with no culprit (a kill from
outside, no verb in flight) starts again as the same pack, one process, nobody quarantined, the log saying `pack:<k>
w<k> died with no culprit: its members … start again together`, and only a second such death within `storm_window_ms`
splits it so the next death names its culprit (it had dissolved into nine `own` workers for good); `pack:<k>` entered
the `worker_list` reply shape and the codec fixtures as a result word, not a mode. Proof: 65 planner tests, 0 failed;
`make test-pack` with real workers and the in-tree stress plugin (a SIGKILL gives the same pack back; a crash-parameter
write gives `signal:6`, `instance_quarantined`, the culprit `own` and the other two in one `pack:1`); 24 strip chains
take 3 workers, never 1; 9 racks give packs of 8 and 1. Deferred from (b), `design`: the host's `CHAINS_MAX` read
through `--capabilities` (the declared 8 is under the host's 64), and the pss-weighted binary affinity (the soft key is
the head plugin).

### (c) Make-before-break migration and the event loop — `design` (plugin-hostd#478)

Sections 5 and 3.3-3.5. Proof, the owner's: a running channel moved between workers under load with zero xruns, no gap
or level step in the capture (sample-exact continuity outside the bounded fade), and `state_save` before equal to after,
byte for byte, on both servers; `no-move:state` reported for a plugin that cannot save; sabotage: the ramp off → the
capture shows the one-period artefact, red; a move storm (10 edge changes a second) → one in flight, the cooldown
honoured. Until (c) lands, `place <instance> <mode>` restarts the moved plugin and says `restart`: a gap in that rack's
audio, which a UI warns about before it sends the move.

### (d) Vocabulary, pre-warm, outliers — `design` (plugin-hostd#479)

Section 4. Proof: the 16-24-channel show; after two windows every omx-strip, reverb and delay add is spawn-free (no
`W_SPAWN` in the log, the add latency measured); workers homogeneous (`worker_list` type sets); the outlier alone until
measured, then migrated in by (c); the spare dropped first under RAM pressure (a sabotage arm).

### (e) Deadline admission and live RAM — the serial half BUILT (plugin-hostd#163), the rest `design` (plugin-hostd#81)

Built, 2026-12-26 (#163): **cost cuts no chain** of a plan. A plan never says `cost-over`, `group-cost` or `group-full` for a
cost; the only count limit of a segment is what its worker program holds in one chain (`chain_members` of its
`--capabilities`, said as `group-full`). Cost answers one question: whether the rack's serial chain, with the member in it,
fits the deadline. The serial chain is every member that takes the rack's signal: all its segments, and a member
that runs own among them, since each waits for the one before it in the same period. **The deadline** is `PHD_DEADLINE_MAX_PERCENT` of the period, a declaration of plugin-hostd-protocol
(60), never a setting. **The figure of a serial chain** is read at the rate and quantum of the running server (the
daemon's own JACK client; with no server, `group_rate` and `group_quantum`, which stay until the workers carry the
server's): the medians of its members add, and their peaks (the 95th percentile less the median, each) add as rare
independent events do, by the square root of the sum of their squares. The sum of the 95th percentiles would count every
peak in every block and refuses chains that run clean (the 24 LV2 plugins of #163 at 48000/256: 0.43 of the period by
that sum, 12.3 % measured); the medians plus one peak counts them never together. A member with no record counts the
median of its chain's known medians and no peak (`cost-assumed`); a chain with no record at all has the figure 0 and
is admitted. **A predicted figure refuses nothing** (#197, the owner's ruling of 2026-12-28: every plugin another host runs, this one
runs): the plugin loads, and the reply's reasons say `deadline-over:<percent>`, what the rack would take of the period
with it, rounded up. Under `auto` the member that takes the run past the deadline, and one that is past it alone, runs in
a worker of its own, where its cost is seen alone. That does not keep a late block there: members in series wait for
each other, so one late member can make the whole graph late. The members after it join the chain as any other, since a
client each would only add to the run. A mode a person names is placed as named, and told the same. What acts on a plugin
is what was measured of it: a crash, a hang, the memory the host has left. A sibling is never added to the chain's
figure. **A plugin that is being replaced is counted once**: a controller that reloads a scene adds the new plugins
before it removes the old ones, so while no plugin is in the rack more than twice, and from the first one that is there
again on every one is, the figure is that of the members before it. The order of the second set is not looked at. A chain
that names plugins twice on purpose (A B A, or A B A B) is the same list; its figure lacks the second ones until another
plugin follows them. A reload into a scene of other plugins counts both sets, and only the
reasons show it. The same figure, over every member of a worker, caps a packed worker (`worker_cost_max` of `planner_pack`).
`group_cost_max` and `group_max` are retired: unknown to the daemon, refused at once (`--check`, `tools/check-confs.sh`).
Proof: `tests/planner_test.c` (the figure's three rules, a segment over the deadline is one segment and says so, the
capacity cut, a figure of more members than one plan), `tests/daemon_test.py` (the member over the
deadline placed `own` and told the rack's percent, the ones after it in the chain; a scene of 4 racks of 6 loaded over
itself with no `deadline-over`; every segment and a member that runs own counted, a member placed again counted once, a sibling never;
a person's `chain` placed and told; two chains whose figures pass the deadline together never share a worker; the retired
settings refused), `tests/jack_e2e.py` (the figures read at the running server's quantum), the sabotage rows of each.
Open from the built half: the running chain's own measured block time, which the worker does not report yet (it writes
`xruns <n>` only): when it does, the measured figure replaces the estimated one for the members that run.

Still `design` (#81): the critical path including joins; a HEFT prediction on the live cores; live RAM admission
(`MemAvailable` or the cgroup); retiring `group_rate`, `group_quantum`, `ram_budget_mb` and `pool_max`. Fix A (siblings
to the pool) came before fix B (deadline admission), as ruled 2026-12-08. Proof: v1's makespan tests; a ninth 25 % instrument on P = 3 says `deadline-over`
iff D < 75 %; on the Pi the add that would pass D says so before an xrun.

## 8. The console and Zynthian send racks — `design` (plugin-hostd#481), amended by the 12-08 and 12-09 rulings

Beside (a) and (b). openmixer: `encodeAdd` gains `to <rack> place=auto` (rack = strip id; `addressOf` returns it;
`placementOf` keeps `own` for unproven or quarantined plugins and the two format pools as NAMED, pinned placements for
proven ones); the declarations raised to the protocol carrying #354's words; FX channels send `to <aux-rack>`.
zynthian-ui: `add <uri> <n> to <chain_id> place=auto`, `declare_whole_chain` kept for old daemons.

The console side in full, as the console placement spec (ruled 2026-12-09) now states it: one rack per
channel and per aux FX channel, its members added in SIGNAL ORDER as the strip's chain holds them, so the rack's order
IS the add order; the console sends no `plan` line (v2.1's "sent as `plan <rack> <members…>`, re-sent on every chain
edit" is superseded by the no-plan-writing ruling of 2026-12-08: a reorder is a remove and an add in the new order,
which the daemon re-plans; slice (c) migrates). An explicit placement chosen in the UI is a pinned request, sent with the
add and the only placement the show saves (in the chain item, beside the plugin and its state); `auto` is the default and
saves nothing. The reply's placement and reasons are shown as a read-only fact (section 3). Plugin loading itself does not
change: the same `add`, the same client name per slot, the same descriptor and pin path; what changes is that the add
names the rack and the console stops choosing the worker. Proof: a REST add on strip 12 → `rack_get 12` lists it in the
strip's order; two strips never share a chain; a saved show restores pinned requests and nothing else; the 7-sfizz
snapshot replay. Zynthian's placement view (zynthian-ui#230) reads the same three answers.

## 9. The words, for the owner, and what is declared where

- Reason words (`plugin-hostd/grouping`, read by controllers, retyped by none): `sibling` (ruled), `measure-first`
  (section 4, `design`), `no-move:state` (section 5, `design`), `deadline-over` (built, 7(e): a member whose segment
  passes the deadline with it; the add's reply carries the percent). `reply.plugin-hostd.deadline-over` (-547) is said by
  no daemon after 0.29.0 and stays declared for readers of older ones. `cost-over`, `group-cost` and the protocol's placement reason `cost-over` are said by no daemon from 0.28 on and
  stay declared for readers of older daemons; `group-full` now means the worker program's chain is full. There is no
  `after=` word (#473).
- Declarations, in plugin-hostd-protocol, never settings (derive, don't configure): `PHD_WORKER_CHAINS_CEILING` (built,
  8), `PHD_PLACE_PACK_PREFIX` (built, `pack:`), `PHD_DEADLINE_MAX_PERCENT` (built, 60), `PHD_MIGRATE_MIN_GAIN`,
  `PHD_MIGRATE_COOLDOWN`, `PHD_MIGRATES_IN_FLIGHT`, `PHD_MIGRATE_FADE_FRAMES`, `PHD_MIGRATE_LINK_TIMEOUT` (section 5,
  `design`).
- Settings this design retires, refused at once when their slice lands: `grouping` (done in (a)); `group_cost_max` and
  `group_max` (done in 7(e)'s serial half); `group_rate`, `group_quantum`, `ram_budget_mb`, `pool_max` (7(e), the rest).
- Events: `instance_moving` (section 5, `design`), `instance_restored` (exists), `plan_reason` (exists).
