plugin-hostd: the guide
=======================

plugin-hostd runs your LV2 and CLAP audio plugins, each in a worker process of its own, and
puts back any worker that dies. A plugin that crashes takes down its own worker and nothing
else. It is for anyone who runs plugins live on Linux, on a mixing console, a stage rig or a
Raspberry Pi, and cannot let one bad plugin stop the show.

- A crash stays small: only the plugin's worker is lost, and it is respawned with the links the daemon made itself.
- Nothing to change in your controller: it speaks mod-host's socket protocol, same ports, same replies.
- LV2 through omx-clap-host's adapter and CLAP through omx-clap-host, side by side. A plugin the host cannot run is refused with a code that says why, never handed to another host.
- Every worker is a JACK client, as in mod-host, and no plugin's audio passes through the daemon. As mod-host does, it has
  the client `mod-monitor`, where MOD UI and Zynthian end a pedalboard: `in_1` and `in_2` go to `out_1` and `out_2`, and
  those to the first two outputs of the sound card. It is opened when MOD UI connects (its first `feature_enable
  processing`), or at the first `connect` that names it; with any other controller there is no such client.
- A plugin that keeps crashing is singled out and given up on without touching its neighbours.

Three things it adds, each optional and taken or left on its own:

- Plugin hosting: the LV2 and CLAP plugins hosted in workers, with a qualification on the device saying which are safe
  to load and how.
- Grouping: a controller's chain stays as it is; when several of its plugins may share one process, by their records,
  they run in one worker, and the others alone. Only plugins in series share a chain: an instrument, or a plugin that
  takes no audio from the one before it, runs beside them in the rack's pool, so JACK runs it in parallel.
- Panels: a plugin's control pages and its MOD GUI drawn from its one description, with omx-panel; a plugin's own GUI
  is kept.

Install
-------

Fedora 45 (x86_64, aarch64):

    sudo dnf install https://www.openmixer.org/rpm/openmixer-release.noarch.rpm
    sudo dnf install plugin-hostd-full

Debian trixie (amd64, arm64), also Raspberry Pi OS and Zynthian:

    curl -fsSL -o /tmp/openmixer-release.deb https://www.openmixer.org/deb/openmixer-release.deb
    sudo apt install /tmp/openmixer-release.deb
    sudo apt update
    sudo apt install plugin-hostd-full

plugin-hostd-full is the whole plugin host stack: the daemon, omx-clap-host, the OpenMixer plugins, plugin-qualify and
the qualification records of your machine's class, with omx-panel. On a machine with no screen, leave the panel out:
`sudo apt install --no-install-recommends plugin-hostd-full`, or
`sudo dnf install --setopt=install_weak_deps=False plugin-hostd-full`. `plugin-hostd omx-clap-host` alone is the
smallest install.

omx-clap-host runs CLAP and LV2 plugins. mod-host, which Debian does not package, runs LV2 plugins only when you choose it.

A sound server has one plugin-hostd, and every program on it uses that one. A second daemon on the same server does not
start: it says which process has the server and on which port, and ends with status 75. One started while the first is
ending waits for its end, ten seconds at most, and then starts. The server is the one a JACK client started in the same
place would open (`JACK_DEFAULT_SERVER`, or the PipeWire socket), so two servers have a daemon each.

The packages start that one daemon, as a systemd service of the sound server:

| Sound server | Service | Runs as | Starts and stops with |
|---|---|---|---|
| PipeWire in a user's session | `systemctl --user status plugin-hostd` | that user | `pipewire.service` |
| JACK as a service of the machine | `systemctl status plugin-hostd` | root | `jack2.service`, `jackd.service` or `jack.service` |

- The session's takes ports 5555 and 5556, or the next free pair where another program has them. The machine's takes the
  first free pair from 5570 on (`-p 0`) and leaves 5555 to a mod-host, which stops when it does not get it. The journal
  (`journalctl --user -u plugin-hostd`, or `journalctl -u plugin-hostd`) says which pair it is when it is not 5555.
- A program finds the daemon of its sound server in the claim file, whose first line is `<process> <command port>`:
  `/dev/shm/plugin-hostd.<uid>.jack:<server name>` for a JACK server (`default` where `JACK_DEFAULT_SERVER` is not set).
- The machine's plays the plugins its JACK service plays: an `LV2_PATH` or `CLAP_PATH` it is not given is read from the
  environment of the running `jackd` or `jackdbus` of its own user, and the journal says so.
- It comes back when it dies, and after `quit`: stop it with `systemctl`. Beside a daemon started by hand it ends with
  status 75 and does not try again.
- An install starts nothing, so nothing that is playing is touched: the daemon starts with the sound server's next start,
  on Debian from the next login. An upgrade does not restart a running daemon; it runs the new version from its next
  start. Removing the package stops it.
- A `jackd` started by hand has no service: start plugin-hostd by hand too, after it.

`man plugin-hostd`, under SERVICES, has how to change a service. Started by hand, plugin-hostd goes after its sound server:
before a PipeWire that is not up, it takes the first socket it would try.
Two containers see each other's daemon only when they share `/dev/shm`, as they must to share a JACK server. With a
`/dev/shm` each, nothing stops a second daemon on one PipeWire socket.

Status
------

What the continuous integration runs on every push:

- The daemon against stand-in workers that die on cue: placement, forwarding, the ledger, replay,
  attribution and the bound on a respawn storm. No JACK and no plugin are needed for this.
- The generated protocol files, the guide's tables and man page checked against `protocol.h`, and
  every guard broken on purpose to see its test go red.
- The daemon with a real CLAP worker (omx-clap-host) over PipeWire's JACK and over JACK2's `jackd`,
  including meters reaching the controller.
- RPMs (Fedora 45, x86_64 and aarch64) and DEBs (trixie, amd64 and arm64) built and installed in a clean environment.

The LV2 worker (mod-host) is not run in CI; those steps stay in the Makefile for a machine that has
mod-host and an LV2 bundle.

Try it
------

After the install, start the daemon in your session (from the next login PipeWire does it):

    systemctl --user daemon-reload
    systemctl --user start plugin-hostd

Add an LV2 plugin, accept it, since nothing has qualified it on this machine, set its gain and ask where it runs
(messages end in a NUL byte, which `printf` adds):

    send() { printf '%s\0' "$1" | nc -w3 127.0.0.1 5555 | tr '\0' '\n'; }
    send "add http://plugin.org.uk/swh-plugins/amp 0"      # resp 0
    send "pin_accept lv2:http://plugin.org.uk/swh-plugins/amp" # resp 0
    send "param_set 0 gain 6"                              # resp 0
    send "param_get 0 gain"                                # resp 0 6.0000
    send "worker_list"                                     # resp 1 w1:<pid>:lv2-clap:up:-:qualified:own:0

The plugin now runs as JACK client `effect_0` in its own process. Link it in your graph as
you would a mod-host plugin. `man plugin-hostd` has the options; the full protocol is below.

Using it from your own host (Zynthian, a Raspberry Pi, any Debian): [docs/own-host.md](own-host.md), ten commands from
nothing to a plugin running.

How plugins are grouped into workers, chains, plans and pools, drawn, with what the benchmark measures of each:
[docs/groupings.md](groupings.md). How the daemon decides that grouping and migrates it, the planner's spec:
[docs/planner.md](planner.md).

Which plugins run and why, as an operator sees it: the verdicts of the qualification store, the refusal of a check
that crashed, ran out of memory or timed out, and `pin_accept`, in [docs/verdicts.md](verdicts.md).

Under Zynthian on a Raspberry Pi 5: <https://openmixer.org/docs/zynthian> says what it changes, how to install and use
it and where it stands; the measurements are at <https://openmixer.org/benchmarks>, and how they were taken, with the
design of pins, chains and grouping, in the technical notes at <https://openmixer.org/notes>.

Building from source: see [BUILDING.md](../BUILDING.md). More about OpenMixer at <https://www.openmixer.org>.

Protocol
--------

The protocol is the plugin-hostd protocol, a superset of mod-host's text protocol: any mod-host client works unchanged.
It is declared once, in [plugin-hostd-protocol](https://github.com/Open-Mixer/plugin-hostd-protocol), the library the daemon answers its controllers with; the wire
protocol for a reader of another host, mod-host's verbs on plugin-hostd and the verbs mod-host does not have, is its
[doc/protocol.md](https://github.com/Open-Mixer/plugin-hostd-protocol/blob/main/doc/protocol.md).

What it declares is installed with that library's development package (`plugin-hostd-protocol-devel`,
`libplugin-hostd-protocol-dev`): the header `<plugin-hostd-protocol/surface.h>` with the placement syntax, the error codes, the
feedback events, the settings and the verbs (`pkg-config --cflags plugin-hostd-protocol`); the one verb table, its
grammar, and the protocol and mod-host's as JSON (`pkg-config --variable=table`, `grammar`, `protocoljson` and
`modhostjson` of `plugin-hostd-protocol`). The verbs the daemon adds are its package of omx-contract's contract
directory (`plugin-hostd-protocol-contract`). A refusal number omx-clap-host answers too carries omx-clap's
`reply.host.*` code (package `omx-clap-contract`), the others plugin-hostd's `reply.plugin-hostd.*`: one name per
number. The tables here and the man page's key list are generated from that header; this tree keeps no copy of it.

This tree's development package installs what it declares beside the protocol: the schema `probe-output.schema.json`
for the probe's document (`protocoldir` in the pkg-config file of `plugin-hostd` is that directory). The schema of the
org.openmixer.preset file is omx-clap's domain `omx-clap/preset` (omx-clap-contract,
`<contractdir>/omx-clap/preset/preset.json`, the sheet `OMX_CLAP_PRESET_SCHEMA`). `<plugin-db/pin.h>` is plugin-db's, which that pkg-config file requires.

Sessions: hello, tags, error words, sequence numbers
-----------------------------------------------------

A controller that never sends `hello` is answered as mod-host answers it. The daemon answers `hello` itself, once per
controller connection, and grants the three extensions of protocol version 1 (the daemon is the controller's one
endpoint: its workers are always spoken to in mod-host's way, and no worker is sent a `hello` or a tagged line):

    hello 1 tags errors seq   ->  resp 0 1 tags errors seq

- `tags`: a request may start with `@<tag>` (letters, digits, `-`, `_`, `.`); its answer starts with the same tag.
  `@t1 param_get 0 gain` is answered `@t1 resp 0 0.2500`.
- `errors`: a refusal that is a number alone is followed by its stable word: `resp -3 reply.host.instance-non-exists`.
- `seq`: every line on the feedback port starts with `#<n> `, 1 for the first after the `hello` that granted it, one
  more for each, so a gap is a line missed. A line the daemon could not send keeps its number.

An extension asked for that the daemon does not know is not granted and is no error; each `hello` replaces the one before
it (`hello 1` alone is mod-host mode again), a version that is not a whole number of 1 or more is refused with -902, and a
new controller starts with nothing granted. The bulk verbs `param_get_many` and `param_set_many` need no `hello`: the
worker that holds the instance answers them, and a `param_set_many` is replayed after a respawn as `param_set` is.

Running
-------

    plugin-hostd -n -p <port> [-f <port>] [-c plugin-hostd.conf]

<!-- BEGIN GENERATED protocol:readiness -->
It prints `plugin-hostd ready!` once both ports accept.
<!-- END GENERATED protocol:readiness -->

No worker exists until the first `add`. `quit` or SIGTERM stops every worker and the daemon;
after a SIGKILL the workers notice the parent gone (`PR_SET_PDEATHSIG`) and exit.

A worker the daemon stops itself (one that does not answer within `rpc_timeout_ms`, or within `add_timeout_ms` a command
that loads, saves or opens a window: an add, a state, a preset, `show_external_ui`; or whose plugin a pin refuses) is sent SIGTERM so it closes its JACK client, and SIGKILL if it is still there two seconds
later. The daemon does not wait for it: the other workers are served meanwhile, the stopped one shows as `backoff` while
it leaves, and it is respawned only once it is gone.

Both ports listen on 127.0.0.1, so only programs on the same machine reach them. To control the daemon from
another machine, start it with `--bind-address <address>` or set `bind_address` in the settings; `0.0.0.0` is every
address of the machine. Nobody is refused there and a controller can load a plugin from any path, so do that only on a
network whose hosts you trust. A daemon that cannot listen on the address does not start. The workers it starts
listen on 127.0.0.1 whatever this says, and only the daemon talks to them.

On 127.0.0.1 the daemon serves the programs of its own user and of root. A connection of another user is closed before
anything is read from it, and the daemon says so on standard error, once per user. To serve more users, name them:

```
client_users ann,1002
```

A daemon that runs as root for a JACK service needs this for a client in a user's session. Whoever is named there can have
the daemon load any plugin file as the daemon's user, so for a daemon of root it is as good as giving them root; a
`User=` for both services is the better way (`man plugin-hostd`, SERVICES). A name that is no user of the machine stops
the daemon at its start.

What counts is the user the connecting program runs as, as the daemon's own system sees it:

- A container with the host's network and no user namespace of its own is seen as the user number it has inside.
- In a container with a user namespace (rootless podman, for one) root is the user who started it, and is served when
  that is the daemon's user. Another user in it is a number of that user's subuid range, and is refused until
  `client_users` names the number.
- A daemon in such a container sees every user who has no number in there as 65534, and refuses them: do not name that
  number in `client_users`.
- A container with a network of its own does not reach 127.0.0.1 of the host. Through a port forwarder or an SSH tunnel,
  the user is the one the forwarder runs as, whoever is behind it.

A web page cannot use the port through the browser of a served user: a connection that starts with an HTTP request is
closed and nothing in it is run.

The settings live in a file, `-c`, `$PLUGIN_HOSTD_CONF` or
`~/.config/plugin-hostd.conf`, one `key value` per line:

<!-- BEGIN GENERATED protocol:config -->
| key | default | meaning |
|---|---|---|
| `mod_host` | `mod-host` | worker for lv2 (a name on PATH or a path) |
| `clap_host` | `omx-clap-host` | worker for clap |
| `lv2_worker` | `omx-clap-host` | who runs an LV2 plugin: omx-clap-host (the clap_host program, through its LV2 adapter, a plugin it cannot run refused with a code), mod-host (the mod_host program, only when named here or by lv2_worker_set); a plugin the one in force refuses is never handed to the other; lv2_worker_set overrides it for one plugin |
| `lv2_path` | `$LV2_PATH`, else `~/.lv2:/usr/lib/lv2:/usr/lib/x86_64-linux-gnu/lv2:/usr/lib/aarch64-linux-gnu/lv2:/usr/lib/arm-linux-gnueabihf/lv2:/usr/local/lib/lv2:/usr/local/lib/x86_64-linux-gnu/lv2:/usr/local/lib/aarch64-linux-gnu/lv2:/usr/local/lib/arm-linux-gnueabihf/lv2:/usr/lib64/lv2:/usr/local/lib64/lv2` | where bundles are searched |
| `lv2_extra` | `` | the site's own bundle folders, searched after lv2_path: the one declaration of them, which plugin-qualify and omx-panel read too |
| `clap_path` | `~/.clap:/usr/lib/clap:/usr/local/lib/clap:/usr/lib64/clap:/usr/local/lib64/clap` | where .clap files are searched by whoever searches (plugin-qualify, omx-panel); an add names its file, so the daemon loads none by search; $CLAP_PATH is searched before it |
| `state_root` | `$XDG_RUNTIME_DIR`, else `/tmp` | the daemon's checkpoints and worker logs |
| `pin_mode` | `first-use` | strict or first-use, while require_pins is 1: first-use records the pin of a plugin on its first add, strict admits only a plugin the qualification store, a controller or pins_dir pinned |
| `bind_address` | `127.0.0.1` | the IPv4 address the command and feedback ports listen on: this machine alone by default; 0.0.0.0 is every address of the machine, and a controller is not authenticated, so widen it only on a network whose hosts are trusted; --bind-address overrides it |
| `client_users` | `` | the further users the two ports serve, names or numbers with commas between them ("ann,1002"): on a loopback bind_address only the daemon's own user, root and these are served, and a connection of anyone else is closed unread; empty names no other |
| `placement` | `spread` | spread or none (docs/placement.md): spread pins each new worker to all the audio cores, where the kernel places its threads, and keeps the daemon, its threads and the scans it forks on the reserved cores; a respawned worker gets the same cores, and one whose format worker_env gave a cpu list is not placed; none pins nothing; --placement overrides it |
| `audio_cores` | `` | the cpus the placement spreads the workers over, a cpu list inside the daemon's own affinity ("1-3"); empty is that affinity less its lowest cpu; the reserved cores are the rest of it |
| `pin_store` | `` | the file first-use pins are kept in; empty is $XDG_STATE_HOME/plugin-hostd/pins, else $HOME/.local/state/plugin-hostd/pins |
| `pins_dir` | `/usr/share/plugin-hostd/pins.d` | the read-only pins of packages: every file in it whose name ends in .pins, read at start in name order, under the qualification store and pin_set, except that a pin of verdict=refused there holds over them until the user's pin_accept; empty is none |
| `descriptor_dir` | `$OMX_DESCRIPTOR_DIR`, else `` | the scanned descriptors, one file per plugin binary (<id>@<version>-<hash>.json, the hash the binary's SHA-256), written by the scan of an add and read by descriptor_get; empty is $XDG_STATE_HOME/omx/descriptors, else /var/lib/omx/descriptors run as root (a system service), else $HOME/.local/state/omx/descriptors; its variable is for tests only |
| `probe` | `plugin-hostd-probe` | the scanner an add runs, as <probe> describe <target>, in a child of its own once per plugin binary; its stdout is the descriptor |
| `history_file` | `` | the running history: what each plugin did on this machine, kept per plugin, binary and host class; empty is $XDG_STATE_HOME/plugin-hostd/history, else $HOME/.local/state/plugin-hostd/history; local to this machine, mode 0600, written by the daemon alone, and deleted by history_clear |
| `host_class` | `` | the host class the history is kept under, as arch/cores/clock (x86_64/5-8/2.5-3.5GHz); empty is the class of this machine, as the probe writes it; no white space |
| `ask_unknown` | `auto` | auto, 1 or 0: whether an add of a plugin no layer of the descriptions store holds asks for its qualification and description (plugin-qualify-sync, then omx-panel describe and the generators, as children at idle priority, once per key while the daemon runs); auto asks when plugin-qualify-sync is on the path and does nothing when it is absent, 1 always asks, 0 never does; the add's last word, ask or no-ask, overrides it for that add |
| `ready_timeout_ms` | 5000 ms | a worker that does not accept in this long is a failed spawn |
| `rpc_timeout_ms` | 5000 ms | a silent worker gets SIGTERM after this long, SIGKILL 2 s later |
| `add_timeout_ms` | 30000 ms | an add, its replay on a respawn, a state or preset load or save, and show_external_ui may take this long before the worker counts as silent (rpc_timeout_ms is every other command's limit); the daemon answers nothing else meanwhile |
| `backoff_base_ms` | 250 ms | respawn backoff, doubling per death in the window |
| `backoff_max_ms` | 5000 ms | the most a respawn backoff grows to |
| `storm_deaths` | 5 deaths | deaths inside the window that end respawning of a placement |
| `storm_window_ms` | 60000 ms | the window storm_deaths are counted in |
| `suspect_window_ms` | 500 ms | a worker that dies this soon after a reply drops the verb it answered; 0 turns it off |
| `checkpoint_ms` | 5000 ms | a quiet interval with a changed ledger writes a checkpoint |
| `chain_form_timeout_ms` | 10000 ms | a chain or a plan's segment that has not formed in this long is said with chain_stalled; 0 turns it off |
| `idle_ms` | 25 ms | the period of the idle tick: reap, respawn, checkpoint |
| `pool_max` | 8 instances | instances in a pool before a sibling opens |
| `history_window_s` | 60 s | the length of one history window: a worker's CPU and memory are read and folded into the history of its plugins once per window, and a window the plugin was up less than half of is not counted; 0 keeps no history |
| `history_save_s` | 300 s | the history is written at most once this often when it changed, and at quit |
| `history_regroup_s` | 600 s | a plan whose group was split by a death that named no culprit is made again after this many seconds without another death of its members, by plan's rule: members that run are not moved, the plan is logged beside what runs; 0 never makes it again by itself |
| `ram_budget_mb` | 0 MiB | the memory this host gives its plugins, which estimate answers beside what they hold; 0 for no budget set |
| `group_rate` | 48000 Hz | the sample rate the cost of a member is read at when the daemon has no sound server of its own to read it from |
| `group_quantum` | 128 frames | the quantum the cost of a member is read at when the daemon has no sound server of its own to read it from |
| `require_pins` | 1  | 1: add admits only a plugin that has a pin (see pin_mode), its files hashed before any worker sees it, and a plugin of a format whose pin holds only in a world of its own gets a worker of its own, its world the plugin's files (a default that resolves to a pool is placed own); 0: no pin is checked |
<!-- END GENERATED protocol:config -->

A changed ledger that is `checkpoint_ms` old is written once no command came for `idle_ms`, so a write never falls between the
commands of a scene; a controller that never pauses gets it a second later at most.

Where plugins are searched is written once, in `include/plugin-hostd-protocol/search_paths.h`. The LV2 default is Zynthian's own
`LV2_PATH` order (`~/.lv2`, `/usr/lib/lv2`, `/usr/lib/<multiarch>/lv2`, `/usr/local/lib/lv2`, `/usr/local/lib/<multiarch>/lv2`)
and then the lib64 folders; the CLAP rule is CLAP's own, `$CLAP_PATH`, then `~/.clap`, then `/usr/lib/clap`. A site adds
its own folders in `lv2_extra` (a Zynthian image: `/zynthian/zynthian-plugins/lv2` and the like), searched after
`lv2_path`. A setting is taken from the settings file, else from its variable (`LV2_PATH`; `CLAP_PATH`, searched before
the CLAP default), else from the default: the file wins. Where the variable is not set and the JACK server's process has
it, the daemon takes the server's; `--search-path` prints what the daemon started in the same place would take.

`plugin-hostd --check=<file>` reads a settings file as the daemon reads it at start, checks it and exits: 0 (`<file>: ok`)
for a file it starts with, 1 for one it refuses, the line and the setting on stderr. A setting the daemon does not know
is refused, and so is a retired one: a setting is removed in one release, with no release that reads it and warns (the
grouping planner, design v2.1, ruled 2026-12-08). A release therefore runs `--check` over every settings file its
package set ships (`tools/check-confs.sh`), and every deployed file that names a removed setting is fixed before that
release.

`plugin-hostd --search-path [-c <file>]` prints what the daemon searches with those settings, from the code it searches
with, and exits: one `<key> TAB <source> TAB <value>` line each for `lv2_path` and `clap_path` (source `file`, `env` or
`default`) and `lv2_extra` (`file`, or `default` for none), then `lv2` and `clap` with the source `effective`, the lists
as searched (`lv2_path` then `lv2_extra`, `~` expanded under `$HOME`). plugin-qualify scans those lists and keeps none
of its own (plugin-qualification#9). A list whose source is `env` or `default` is what a daemon started from the same
environment searches; one written in the file is what every daemon reading that file searches. The benchmark and the
scripts of `tools/zynthian/` use `tools/search-paths.py lv2|clap [--existing] [--env]`, the defaults and the variables
without the file.

<!-- BEGIN GENERATED protocol:constants -->
| name | value | meaning |
|---|---|---|
| `protocol_version` | 1 version | the protocol version hello sends and answers on the socket; the table's version key is the same number |
| `default_command_port` | 5555 port | the command port without -p; the feedback port is the next one, unless -n is given |
| `connect_retry_ms` | 5000 ms | how long the idle tick asks again for a connect a respawned worker could not make yet |
| `line_max` | 4096 bytes | the protocol socket's buffer: the longest pin_set line the daemon takes |
| `line_words_max` | 64 words | the words of one command line the daemon reads, the verb included; a word past them is not read |
| `chain_members_min` | 1 instances | the fewest members of a chain: a chain of one is valid, so one isolated plugin is a chain like any other |
| `worker_chains_ceiling` | 8 chains | the most chains one worker runs when the planner packs chains with no crash history together; a plugin with crash history gets a worker of its own |
| `deadline_max_percent` | 60 percent of the period | the most of the audio period a serial chain, or the chains of one worker together, may take by their measured figures: the planner admits up to it and refuses past it (reply.plugin-hostd.deadline-over); a declaration, never a setting |
<!-- END GENERATED protocol:constants -->

Placement
---------

<!-- BEGIN GENERATED protocol:placement -->
The placement of an `add` is `own | pool:<name> | chain:<chain> | default`. `own` is a worker for that instance alone; `pool:<name>` is the pool's worker, opened on first use and capped by `pool_config`, and a full pool opens `<name>#2`, `<name>#3`, and so on; `default` is the policy of `policy_set`. A pool name matches `^[A-Za-z0-9_-]{1,32}$`.
<!-- END GENERATED protocol:placement -->

`<uri>` is `lv2:<uri>` or a bare URI (`lv2://host/name` is one) for an LV2 plugin, `clap:<path>#<id>`
for a CLAP one. The instance number is the controller's and reaches the
worker unchanged. A worker holds one format. An own LV2 worker sees one
bundle: `LV2_PATH` is a directory of the daemon's holding a link to the bundle
whose `manifest.ttl` names the URI.

A token after the instance that is not a placement is the fork's optional
jack client name, passed on. An instance that crashed in a pool is placed
`own` whatever the hint until `quarantine_clear`.

Grouped workers against one process per plugin
----------------------------------------------

A chain runs its plugins in one worker; the other way is one process per plugin ([docs/groupings.md](groupings.md) draws
both). One measurement of the two, with
16 plugins, with the numbers of the page at <https://www.openmixer.org/docs/grouped-vs-processes>:

| | grouped | one process per plugin | |
|---|---|---|---|
| resident memory (RSS), 48 kHz | 125.4 MB | 1764.6 MB | 14x smaller grouped |
| proportional memory (PSS), 48 kHz | 42.9 MB | 118.2 MB | 2.8x smaller grouped |

- RSS counts a shared library once for every process that maps it, so a design with many processes looks larger than
  it is. PSS divides shared pages between the processes that use them, so it is the honest figure. Do not read the RSS
  ratio as the saving in real memory.
- CPU: 1.2 to 1.9x less when grouped, across 3, 8 and 16 plugins at 48 and 96 kHz.
- Context switches: up to about 14x fewer when grouped, 13.9x at 48 kHz and 14.8x at 96 kHz with 16 plugins.
- Xruns over the 12 runs of each mode: 10 grouped against 41 with one process per plugin. Each run is one window of
  10 seconds and the xruns in it are few and unevenly spread, so the 10 against 41 is suggestive and not proof.

How: a Raspberry Pi 5 with 4 cores, CPU governor on performance during the runs, plugin-hostd 0.12.0 with
omx-clap-host 0.22.1 as the worker, N omx plugins in series, 256 frames, on a private JACK server.

Measured again with plugin-hostd 0.22.5 and omx-clap-host 0.36.0 (omx-plugins 0.22.5): the same Pi at Zynthian's setting,
48000 Hz, 256 frames, three periods, a private JACK server at SCHED_FIFO 70 on the device's ALSA interface (an Mbox 2),
16 plugins (omx-comp, Calf Compressor, omx-delay, omx-drive in turn), ten minutes a cell, the benchmark document
`rpi5-20261129-1` of the website's benchmarks:

| 16 plugins | one chain | one worker per plugin | |
|---|---|---|---|
| proportional memory (PSS) | 62.2 MB | 169.2 MB | 2.7x smaller grouped |
| resident memory (RSS) | 151.0 MB | 1880.6 MB | 12x smaller grouped (see the RSS note above) |
| DSP load, mean (highest one-second reading) | 6.97 % (8.73 %) | 9.18 % (10.69 %) | 1.3x less grouped |
| context switches in 600 s | 167 053 | 2 323 347 | 13.9x fewer grouped |
| xruns in 600 s | 0 | 0 | |

With 16 CLAP builds only (omx-comp, omx-delay, omx-drive) the chain read 6.56 % (8.49 %) and 0 xruns, one worker per
plugin 9.74 % (13.37 %) and 42 xruns, 252 an hour. The harness records JACK's DSP load and xruns, not a cycle-time
distribution, so no percentile of the cycle is claimed here.

Not measured: only 256 frames; only plugin-hostd, with omx plugins; the grouping planner is not part of the result and
no default has been changed because of the numbers; DSP load and xruns are those of the JACK dummy driver, so no claim
about real audio hardware is made.

Verbs the daemon adds
---------------------

<!-- BEGIN GENERATED protocol:verbs -->
| verb | arguments | reply | meaning |
|---|---|---|---|
| `add` | `<uri> <instance> [to <rack>[.<k>]] [place=auto \| own \| chain \| pool[:<name>]] [client_name] [ask \| no-ask]` | `resp <instance> [<placement> <reasons>]` | mod-host's add with a placement (the owner's ruling of 2026-11-30): to <rack> adds the instance at the end of the rack, a number the controller chooses, in signal order; .<k> names a segment, 0 to 999, of a rack whose members have ports of their own (rack_set), and is refused with -902 for any other; a client name, given or the default effect_<instance>, that meets such a rack's is refused with -902; place=<mode> says where it runs: auto (the default, or the rack's placement=) decides from the qualification store, its pin, isolation verdict and cost, at every add, so a new verdict or cost moves it the next time the rack is loaded; own a worker of its own; chain the rack's one chain worker (place chain:<rack>); pool the rack's pool (pool:rack<rack>), pool:<name> a named one. A line that names a rack or a place= is answered with the placement chosen and its reasons, words of PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS joined by ',', a value after ':' (needs-isolation:<date>, measured-cost:<cost>), under auto too. A mode the person names wins over a performance conflict, and the reasons note the measured cost; one the qualification forbids (a safety conflict: the verdict requires isolation, or the plugin is not qualified for a shared worker) is refused with -546, never placed elsewhere; under auto a plugin that would take the rack's serial chain over the deadline (PHD_DEADLINE_MAX_PERCENT of the period) is refused with -547 and nothing is started, and a mode the person names is placed with deadline-over in its reasons; chain with no rack is -501. The placement words own \| pool:<name> \| chain:<chain> \| default in place of place= are aliases for one release (PHD_PLACEMENT_ALIASES), answered resp <instance> alone; a token after the instance that is not a placement is the jack client name; a last word ask or no-ask asks, or does not ask, for that add, for the qualification and the description of a plugin no layer of the descriptions store holds, whatever ask_unknown says |
| `worker_list` | none | `resp <n> <worker>:<pid>:<format>:<state>:<core>:<pool>:<place>:<i>,<i>,...` | the workers, one record each; a packed worker's place is pack:<k> (the chains of several racks that auto placed, one client each, at most 8), and its instances are those of every chain it runs |
| `instance_info` | `<instance>` | `resp 0 <worker> <pid> <state> <crashes> <quarantined>` | where an instance lives and what it has cost; an instance no worker holds, held bypassed while the check of its plugin runs or because it refused it (R-112), or refused at its last replay, is answered with the worker -, the pid 0 and a state of PHD_INSTANCE_STATES, never -503 |
| `supervisor_reset` | `[<worker> \| all]` | `resp 0` | re-arm the storm bound and the backoff of a given-up placement |
| `quarantine_clear` | `<instance> \| all` | `resp 0` | let a quarantined instance go back where its placement says |
| `policy_set` | `<format \| *> own \| pool:<name>` | `resp 0` | the placement of an add that says default |
| `pool_config` | `<name> <max_instances>` | `resp 0` | the instances a pool holds before a sibling opens |
| `worker_env` | `<format \| *> <cpu-list\|-> <nice\|->` | `resp 0` | the cpu list and the nice value of the workers of a format, at spawn and on the ones running |
| `pin_set` | `<uri> <path>=<sha256>[,<path>=<sha256>...] <scheme>:<sha256> [verdict=<verdict>] [pool=<pool>]` | `resp 0` | the pin of one plugin: the SHA-256 of every file the host loads for it, a path relative to the bundle (the directory of a single-file format's file), its layout fingerprint and, when they are known, the verdict of its qualification and whether its worker gets the CLAP thread pool; it replaces an earlier pin of the uri; -516 for a plugin whose pins_dir pin carries verdict=refused, which only the user's pin_accept overrides. The pin store and a pins_dir file hold the same line, with or without the verb |
| `pin_clear` | `<uri> \| all` | `resp 0` | forget the pin of one plugin, or of every one; a pins_dir pin is read-only and holds again |
| `pin_reload` | none | `resp 0` | read the qualification store and the pins_dir files again and put the pins in at once, without a restart; the daemon also does this by itself before an add or a plan when one of them changed. Running instances keep running: one the new pins refuse is logged and its id in worker_list is followed by !. The pin_set pins of the controller are kept. -902 under pin_mode off |
| `pin_changed` | `[<uri>] [files \| layout]` | `resp 0` | a notice that the pins changed: the same as pin_reload, with or without the pin_changed event's words after it; more words than those are -902 |
| `lv2_worker_set` | `<uri> <mod-host \| omx-clap-host \| ->` | `resp 0` | the worker of one LV2 plugin, for its adds from now on: it overrides the lv2_worker setting, - takes the override back; -902 for a word that is none of these. Like policy_set it is the controller's, not in the ledger, gone with the daemon |
| `pin_accept` | `<uri>` | `resp 0` | pin_mode first-use only: take the plugin's files as they are now as its pin, after a pin_changed event; the layout is learned again by the next add and the verdict is dropped. Of a plugin whose pin carries verdict=refused (pins_dir or the qualification store) it is the user's choice to load it anyway: kept beside the pin store, it runs alone in a worker of its own, pin_clear takes the choice back; -508 when the plugin has no pin, -509 when its files cannot be collected, -902 under pin_mode strict |
| `pin_layout` | `<instance>` | `resp 0 <scheme>:<sha256>` | sent by the daemon to a worker of a format that checks layouts, after it accepted the add of a plugin whose layout pin is still unknown: the layout the worker found after init, which the daemon records in the pin |
| `pin_expect` | `<instance> <scheme>:<sha256>` | `resp 0` | sent by the daemon to a worker of a format that checks layouts, just before the instance's add: the layout pin that add checks after init and before activate; any other reply than resp 0 refuses the add with that code, and the add is never forwarded |
| `chain` | `<chain> <instance> [<instance> ...]` | `resp 0` | an alias for one release (PHD_PLACEMENT_ALIASES): the instances, in this order, are one chain, run in one worker of place chain:<chain>: each member's state is saved, it is removed from the worker it was in and replayed in the chain's. A chain already declared takes the new order, and a member left out of it goes back to a worker of its own; while its worker is up that worker is kept: a new member joins it (its add, the order, its state, its ledger, its connections) and no other member is restarted, unless the new member's format narrows the worker's world, which forms the chain again. Members of clap and lv2-clap form one chain. A worker that runs chains in one client (clap, lv2-clap) is sent this line, with the members it holds, after the adds of its replay; one that does not (mod-host) never is. A worker that refuses the line would not run the members as one: the chain is forgotten and each member runs in a worker of its own, the line answers -501, and the event chain_refused carries the worker's own code, also when the refusal comes later, on a respawn. Every instance verb still names one member by its own number. A member that crashes the worker is quarantined to a worker of its own and the chain goes on without it; quarantine_clear puts it back. -518 for an instance no add made, -519 for one named twice, -520 for one in another chain, -521 for members no one worker program runs together, -501 while require_pins is on for a plugin whose verdict keeps it alone (refused, or isolated for anything but real-time faults) and a CLAP plugin with none, and for an LV2 member whose bundle is not found, since a chain's worker sees its members' bundles only, -902 for a chain or an instance that is not a number, or fewer than chain_members_min (1) instances |
| `chain_clear` | `<chain>` | `resp 0` | forget the chain: each member goes to a worker of its own; -522 for a chain no chain declared |
| `chain_get` | `<chain>` | `resp 0 <worker> <instance>,... <instance>,...` | read a chain back: its worker (- when it has none), its members in the declared order, and the members its worker runs now in their order (- for none); a quarantined member is declared and not running; -522 for a chain no chain declared, -902 for a chain that is not a number |
| `plan` | `<chain> <instance> [<instance> ...]` | `resp 0 <instance>,...;<instance>,...;... <core>,...;<core>,...;...` | an alias for one release (PHD_PLACEMENT_ALIASES): the instances, in signal order, are planned (the grouping-planner design note): the daemon decides, from the pin and the cost of each, which runs of consecutive members share a worker. A run of two or more is declared as a chain of place chain:<chain>.<k>, k counting segments from 0; a member that shares with no neighbour is placed own. The plan is applied to the members that are not running (a worker of theirs is down: a replay after a crash or a restart); a member that runs is never moved, a segment that holds one is not formed and an old segment it runs in stays as it runs, and the daemon logs the plan beside what runs (planner design v2.1, slice (a): moving a running member is the migration of a later slice). The reply names the segments in order, the members of one joined by commas and the segments by semicolons, then the cores: the segments again with each member replaced by the audio core of the worker that runs it now, - for one the setting placement did not pin (docs/placement.md). A chain planned again keeps the running worker of every segment that did not change, and the daemon plans it again by itself when a member is quarantined and history_regroup_s after a death that split its group, by the same rule. The plan numbers are its own, apart from chain's. A member that takes no output of the one before it (an instrument or a source, by its descriptor) is a sibling: it starts a segment of its own and is never chained to the members before it. A segment that cannot be formed refuses the whole plan with its own code, moves nothing and is told by plan_get as plan-refused:<code>. A segment its worker refuses, which is known only once it has moved, refuses the plan with -501 too, and then every segment ends and each member runs in a worker of its own. -518 for an instance no add made, -519 for one named twice, -520 for one in a chain or in the plan of another chain, -501 for a segment no world can be built for or its worker refuses, -902 for a chain or an instance that is not a number, or fewer than chain_members_min (1) instances |
| `plan_get` | `[<chain>]` | `resp 0 <instance>,...;<instance>,...;... <instance>:<reason>,... <core>,...;<core>,...;...` | read the last plan of a chain back: its segments as plan answered them, then the members that have a reason, instance:reason joined by commas (- for none); the reasons are the words of PLUGIN_HOSTD_GROUPING_REASONS (domain plugin-hostd/grouping), then the cores of the members as plan answers them. A rack whose chain an add with auto placed (a packed worker's racks among them) is a chain the planner placed and answers the same way: its members in signal order joined where one chain holds them, the reasons the planner gives them, their cores. -532 for a chain no plan planned and no auto add placed, -902 for a chain that is not a number. With no chain, the host-wide plan: resp <n> and one record per chain the planner placed, in the order of their numbers, <chain>:<planned>:<running>, the segments the plan gives now (the live graph's when the daemon observes it, else the last plan's; a rack's as its adds placed it) and the segments that run, members one worker's chain runs joined by commas; where the two differ the daemon would move members and, until a later slice of the planner moves running members, does not (resp 0 for no plan) |
| `plan_clear` | `<chain>` | `resp 0` | forget the plan: each member goes to a worker of its own; -532 for a chain no plan planned |
| `place` | `<instance> auto \| own \| chain \| pool[:<name>] [to <rack>[.<k>]]` | `resp 0 <placement> <reasons> <restart>` | move a running plugin to the placement the mode gives, decided as add decides it, its state, ledger and links replayed where it lands. The reply names the placement, its reasons as add gives them, then restart when the plugin was restarted to move, a short gap in its audio, which a controller warns of before it sends the line, or unchanged when it already ran there. The mode is kept as the member's request in its rack (rack_get). to <rack>.<k> moves a member of a rack whose members have ports of their own to segment k of that rack, where auto and chain place it; -902 for another rack than its own. When that segment's worker refuses the plugin, chain is answered with the worker's code and auto with the reason chain-refused:<code>: the plugin then runs in a worker of its own, and after a refused chain a later place that names no segment means the one it was in before. -546 for a mode the qualification forbids, and nothing moves; -547 for auto into a rack's chain that would be over the deadline with it, and nothing moves; -501 for chain of an instance in no rack; -1 for an instance no add made; -902 for a line that is not an instance and a mode |
| `rack_set` | `<rack> placement=<mode> \| <rack> ports=member client=<name>` | `resp 0` | the rack's default placement, the mode of every later add to the rack that names no place= (reason rack-default); a member's own place= overrides it. A rack no line named has the default auto. ports=member gives each member of the rack its own ports in its chain, <name>:<member>:<port>, on one JACK client <name>, <name>_<k> for segment k: the links the controller makes between them are the order they run in, and the segment each is in is the one its add or place names; <k> is 0 to 999; a member in a worker of its own keeps the client <member>. Named again with the same client= it changes nothing. It holds until the last member is removed: the rack is then an ordinary one, and is named again before its next first member. -902 for a rack that is not a number, a mode that is not one, a name with ':' in it, longer than JACK takes with its _<k>, or that meets another rack's or a plugin's client name (the same, or one the other with _<k> after it), and for a rack that has members already |
| `rack_get` | `<rack>` | `resp 0 <placement> <instance>/<request>/<placed>,... [<instance>/<reason>,...]` | read a rack back: its default placement, then its members in signal order, each <instance>/<request>/<placed>, joined by ',' (- for none): the mode the add or place asked for, which is what persists in the rack (an explicit mode as it is, auto as auto, decided again when the rack is loaded), and the placement it runs in now. In a rack with ports=member a second list follows when a member runs own because no segment could hold it (its worker refused it, or its host gives members no ports of their own), each <instance>/chain-refused:<code>; it is left out when there is none. -902 for a rack that is not a number |
| `descriptor_get` | `<uri>` | `resp 0 "<path>"` | the scanned descriptor of the plugin, answered from descriptor_dir: the file named for its binary as it is now (<id>@<version>-<hash>.json), written by the scan the plugin's add ran. -529 when there is none, -530 while its scan runs, -531 when its last scan wrote nothing, -528 when the directory could not be written |
| `panel_get` | `<uri>` | `resp 0 "<path>"` | the panel the plugin publishes (org.openmixer.panel-description/1), answered from descriptor_dir: the file panels/<id>@<version>-<hash>.json, named as its descriptor, which the same scan writes once the descriptor is in place, {"plugin": {"format", "id"}, "panel": <the panel object omx-clap-scan --json prints for the plugin, null when it serves none>, "meters": [<the clap.meters/1 meters the panel's displays index, each a row of descriptor_get's meters[], same ids>]} (the keys of PHD_PANEL_FILE_KEYS; meters is optional, absent from a file written before it); an LV2 plugin's panel is null and its meters empty. The codes are descriptor_get's: -529 when there is none, -530 while its scan runs, -531 when its last scan wrote nothing, -528 when the directory could not be written |
| `description_get` | `<uri>` | `resp 0 <sha256> <format> <uri> <layer>` | the key a client reads the plugin's description by in the descriptions store (omx-panel docs/descriptions-store.md): the SHA-256 of its binary, its format (lv2 or clap), its uri and the layer that holds it (user, system or base, the first that does in that order, a stale entry absent); -529 when no layer holds it, -530 while its ask runs. The daemon answers the key, never the description: the client reads it from the store |
| `history_get` | `<uri>` | `resp 0 <history>` | what the daemon kept of the plugin on this host class, for the binary its pin holds now (the running history: the windows it ran alone and in a group, its crashes, restarts and quarantines): one word of comma-joined digest=<sha256>, class=<host class>, crashed=<0\|1>, raises_xruns=<0\|1> and then every key=value of the record (domain plugin-hostd/history, contract.d/plugin-hostd/history/history.json); - when the plugin has no pin or no record, unavailable while the history file is blocked or history_window_s is 0, -902 for a line that is not one word |
| `history_clear` | `<uri> \| all` | `resp 0` | delete the history of one plugin (every binary and host class of it), or all of it, from memory and from the file at once; -902 while the history is blocked or off, or for a line that is not one word |
| `estimate` | `<rate> <quantum> <uri> [<uri> ...]` | `resp 0 <latency_frames> <cpu_percent> <ram_bytes> <workers> <unknown_count> <member>:<code>,... <ram_used_bytes> <ram_added_bytes> <ram_budget_bytes> <ram_unknown_count> <verdict> <reason>` | what a chain of these plugins, in signal order and named as add names them, would cost at that rate and quantum, read from the qualification records; no plugin is loaded and nothing moves. latency_frames adds up each member's measured latency of the grid point, else its declared one; cpu_percent adds up each member's median nanoseconds per sample times the rate, percent of one core's cycle (a member's cost per block over the block's duration); ram_bytes adds up the Pss of the worker each member ran alone in, the history's pss_mb_solo of the binary its pin holds on this host class, - unless every member has one, since no qualification record carries a RAM figure; workers is how many workers plan would place the members in (an isolated one alone); unknown_count is how many members have no figure at that rate and quantum, and the latency and the CPU add up only the others. The last word names each of them as its position in the line, from 0, and its code, -533 for no record, -534 for no point of the grid at that rate and quantum, -535 for a uri that names no plugin installed here, joined by commas, - for none. Several records of one plugin (several versions) give the largest figure. Then the memory: ram_used_bytes, what the workers hold now (- when one cannot be read), ram_added_bytes, what the members would add, ram_budget_bytes, the host's ram_budget_mb in bytes (- when none is set), and ram_unknown_count, how many members have no such figure. Last the host's insert verdict on the last uri, the candidate, added to the chain the others make: a word of PHD_ESTIMATE_VERDICTS and the word of PHD_ESTIMATE_REASONS that gave it, the first that holds in this order: the candidate's -535 refuses, its -533 or -534 is not measured; the CPU over PHD_ESTIMATE_CPU_CEILING, used and added over the budget, another member's code, a memory figure missing each warns; else recommend, within. -902 for a rate or a quantum that is not a whole number above 0, or no uri |

A `<state>` is `up` (accepting commands), `starting` (spawned, not yet accepting), `backoff` (dead, waiting to be respawned), `given-up` (the storm bound is spent for its placement).
<!-- END GENERATED protocol:verbs -->

A record's place holds a colon (`pool:p`), so a `worker_list` record is read from both ends: six fields on the
left, the instance list on the right, the place in between. The fifth is the audio core the setting `placement` pinned
the worker to, `-` for none ([docs/placement.md](placement.md)). The sixth is the worker's thread pool: `on` for a
worker started with `--thread-pool=on`, which a CLAP or lv2-clap worker is when it holds a plugin whose pin carries
`pool=cores` alone, or as a member of a chain no member of which carries `pool=off` (plugin-hostd#355); `qualified` for
every other, a pool's worker always (the worker's default, which grants the pool to no plugin).

`panel_get` gives a host that draws a plugin's panel itself (Zynthian's engine, a console) the panel the plugin
publishes, as the scan of its add read it: sections, controls with their widget and visibility rule, roles, displays
and placement defaults. A renderer takes the panel for the structure, `param_info` for each control's unit and scale,
and `remote_page_get` for the pages of 8: [docs/panel.md](panel.md).

Verbs a worker answers, by instance
-----------------------------------

What a host knows of a strip and of a plugin's controls. For a CLAP instance the daemon routes them like mod-host's
instance verbs and passes the worker's reply through; the worker answers them from the plugin (`clap.track-info`,
`clap.remote-controls`, `clap.params`), except `param_info`: omx-clap-host answers it from the param contract (`org.openmixer.param-contract/1`), and
`-511` for a parameter the worker holds no checked contract for (and `-103` for a symbol that is no parameter). `-511`
is the stable answer to read as "no contract; fall back to the layout from `omx-clap-scan`"; the daemon passes it through
and drops nothing. For an LV2 instance on mod-host the daemon answers them itself, never forwarding them, so
mod-host learns none of them: `track_info` is kept and answered `resp 0`, and the other two come from the bundle's
Turtle, read when they are asked (the manifest and the files it names with `rdfs:seeAlso`). `remote_pages` and
`remote_page_get` make a page of each `pg:group`'s control inputs in port order (the group's `lv2:name`, else its
`rdfs:label`; a further page, "Name 2", for each 8 past the first), one page named Controls for the control inputs in
no group, the pages in the order their group first appears; outputs and `pprops:notOnGUI` ports are on no page, a slot
is the port's symbol, and the section is empty. `param_info` answers a control port from its own statements: its
`units:unit` as its standard unit id, a const of omx-contract's `PARAM_UNITS` (plugin-db's `LV2_UNIT_IDS`; `none` for a
port that states none), `stepped` for an integer, toggled or
enumeration port, `log` for a `pprops:logarithmic` port whose bounds are positive and `linear` otherwise, its
`lv2:minimum`, `lv2:maximum` and `lv2:default` (a toggled port's are 0, 1 and 0 when it states none), a step of 1 for
a stepped port and 0 for the others, and its symbol. `-511` stays the answer for a port with a unit the table has no
word for (a unit of the plugin's own) or no range, and `-103` for a symbol that is no control port. A bundle the
daemon cannot find or read has no pages, and `param_info` asks mod-host as it did. When a CLAP plugin changes its pages, its
worker writes `remote_pages_changed <instance>` on its feedback port and the daemon relays it.

The descriptions store
----------------------

The groups an LV2 plugin is paged by can also come from omx-panel's descriptions store (omx-panel
`docs/descriptions-store.md`): `panel.sqlite`, a base shipped built, a system layer and a user layer, read through
`libomx-panel-db`. After an add the daemon reads the entry of the plugin's key, the digest of its binary (the pin's, elf-load/1), its format and
its uri (the LV2 URI, the CLAP id), with its source as installed: the bundle's Turtle, or a CLAP plugin's scanned
descriptor. The add's reply does not wait for it: the entry is read when no command has come for `idle_ms`, when the
plugin's pages are asked for, or a second after the add when the commands never pause. An entry whose verdict is `grouped` gives the pages its groups (the group's name the page's), in place of
every `pg:group` the bundle declares; any other verdict, an entry made stale by a changed Turtle, no entry, or no store
installed (no base), and the plugin pages by its declared groups as above. The daemon infers no group. A daemon run as
root reads the system layer and the base, any other the user layer over them.

`description_get <uri>` answers the key a client reads the description by: `resp 0 <sha256> <format> <uri> <layer>`,
the layer that holds it (`user`, `system` or `base`); `-529` when no layer holds it, `-530` while its ask waits or runs.

The ask. A plugin no layer holds is asked for, for that plugin only and once per key while the daemon runs: once the
scan of its add has ended, the daemon runs, one after the other, as children of its own at nice 19, `SCHED_IDLE` and the
idle I/O class, confined as the scan is:

1. `plugin-qualify-sync --plugin <target> --under-load` (and `--system` as root), plugin-qualify's single-plugin call:
   its figures are marked measured under load, since the engine plays meanwhile, and its measured child keeps the ask's
   `SCHED_IDLE`: the probe takes a real-time priority only from a caller that says the machine is quiet;
2. `omx-panel describe --plugin <target> --descriptor <the descriptor the scan wrote> --sha256 <hex> --store`, which
   derives the entry and writes the layer of its uid;
3. for an LV2 plugin, `omx-complement-sync`, `omx-modgui-sync` and `omx-lv2ui-sync`, each with `--only <bundle>`.

One plugin is asked for at a time, in the order of the adds, so a session of many unknown plugins starts one program and
not one for each; `description_get` answers -530 while a plugin's ask waits or runs. An ask that waits is dropped when
its plugin is removed, and the plugin's next add asks again; one that runs already goes on to its end, for the next add.
A program that fails, runs too long (30 minutes for `plugin-qualify-sync`, 10 for each of the others) or holds too much
memory with what it starts (five eighths of the machine's for `plugin-qualify-sync`, a quarter for the others; a page
several of its processes share counts once) is stopped with every process it started. The daemon logs `a program of the
ask failed: <reason>` and the ask goes on with its next program: a description that fails stops neither the check nor
the generators. The daemon's end stops the ask that runs the same way.
A program that is not installed is skipped; with `plugin-qualify-sync` absent no child runs at all and the add answers
as before. Meanwhile the plugin loads as it does without a store. When the ask ends, the daemon reads the entry again:
the next `remote_pages` answer from it, and `description_changed <uri>` on the feedback port tells the clients. A key
whose ask ended without an entry is not asked for again until the daemon restarts or its binary changes. The last word of
an `add`, `ask` or `no-ask`, asks or does not, for that add; with neither the daemon asks as the setting `ask_unknown`
says: `auto`, the default, asks when `plugin-qualify-sync` is installed and quietly does nothing when it is not; `1`
asks as the word `ask` does, so with `plugin-qualify-sync` absent it logs the reason once; `0` asks nothing. No systemd
unit is involved. The children's output is in `<state_root>/plugin-hostd/<pid>/ask-<format>-<sha256>.log`.

Notes are played the same way, by a controller that is not a jack client (a web console, a test, a MIDI surface on the
network): `note_input` says whether an instance takes notes, and `note_on`, `note_off` and `all_notes_off` reach its
worker unchanged once the daemon has checked their words. A worker answers them from the plugin's note input. mod-host
takes no notes on its socket, so for an LV2 instance on mod-host the daemon answers all four `-514`, and the plugin is
played through its jack MIDI input with `connect`. omx-clap-host does not answer them yet (Open-Mixer/omx-clap#122).

MPE reaches an instrument through its worker's jack MIDI input as it is played: no verb sets a zone. A controller (or
Zynthian's channel-ALL switch) sends MPE's configuration message, RPN 6 on channel 1 or 16, and omx-clap-host's one
translation layer reads it, the same layer the console's engine runs, so the two never disagree. What the plugin is
handed follows its note input's dialect: a CLAP-dialect plugin gets each member channel's pitch bend, channel pressure
and controller 74 as per-note `TUNING`, `PRESSURE` and `BRIGHTNESS` expressions on the note id sounding on that channel
(Surge XT); a plugin that declares MIDI MPE gets the stream raw and reads the zone itself; one that reads MIDI and
declares no MPE (every LV2 instrument through the adapter, Pianoteq's included) gets MIDI 1.0's downgrade, every member
channel merged onto the zone's master. The `test-clap-host-mpe` target (BUILDING.md) proves it through the daemon under a private JACK2 on
the dummy driver at 48, 96 and 192 kHz, reading the worker's note trace (`OMX_CLAP_NOTE_TRACE`, which the daemon's
environment hands its workers) and Surge XT's pitches; it needs an omx-clap-host that carries both (omx-clap#322).

MIDI 2.0 input (#363). JACK MIDI carries MIDI 1.0 bytes only, so on a JACK-only machine such as a Zynthian a MIDI 2.0
controller reaches a plugin cut to 7 bits, with no per-note pitch or controllers. omx-clap-host can read the
controller's ALSA sequencer port in UMP mode instead, beside JACK: set `OMX_CLAP_UMP_INPUT=alsa` in the daemon's
environment, which every worker it starts inherits; on a systemd install, a drop-in for the unit:

    # systemctl edit plugin-hostd
    [Service]
    Environment=OMX_CLAP_UMP_INPUT=alsa

Every CLAP worker then opens one sequencer client, `omx-clap-host`, in UMP MIDI 2.0 mode (kernel 6.5 or later, alsa-lib
1.2.10 or later), and each instance that takes notes reads them from a port of its own there and from nowhere else: it
has no jack `midi_in`, so a controller cannot play it twice. `note_input <instance>` says where:
`resp 0 alsa-seq:<client>:<port>`, which `aconnect <controller client>:<port> <client>:<port>` connects as it is
(`resp 0 midi_in` without the setting). A PipeWire that sends MIDI reaches the same port through its ALSA sequencer
bridge. Each message plays at its frame of the JACK cycle, one period late so their spacing is kept, and the plugin gets
it in the note dialect it asks for: per-note pitch, per-note controllers and per-note pressure as CLAP note expressions
on the right note, 16-bit velocity and 32-bit controllers whole; MIDI 2.0 unchanged to a plugin that reads MIDI 2.0;
the standard MIDI 1.0 downgrade to one that reads MIDI or MPE. Under PipeWire's JACK, `OMX_CLAP_UMP_INPUT=jack` makes
`midi_in` a port of PipeWire's raw UMP type instead. omx-clap's doc/reference.md has the details;
BUILDING.md names the desk test that runs it through this daemon. In a chain every instrument after the head hears the
head's packets, as with JACK MIDI it hears the head's `midi_in`. `tools/zynthian/ump-instrument-proof.sh` plays real
instruments through the daemon, one scenario as UMP into the sequencer port and as its MIDI 1.0 bytes into `midi_in`,
at 48, 96 and 192 kHz, and judges what comes out (`ump-instrument-check.py`): a per-note pitch bend moves only its note
on a plugin that takes CLAP notes and nothing on one that reads MIDI 1.0, and every other window of the UMP take reads
what the MIDI 1.0 take reads. A take the server xruns in is refused as no measurement (`JACKD_REALTIME=1` on a loaded
machine).

`preset_list` and `preset_get` list a plugin's presets the way `remote_pages` and `remote_page_get` list its pages; the
key `preset_get` gives is the one `preset_load` takes. mod-host cannot list presets, so for an LV2 instance on mod-host
the daemon answers both `-515`. omx-clap-host lists them with `preset_list` and `preset_get`.

The property verbs name a plugin's file and text properties (`org.openmixer.properties/1`). For an LV2 instance on
mod-host the daemon presents the properties omx-clap-host's LV2 adapter presents, read from the bundle's Turtle: each
`patch:writable` `lv2:Parameter` whose `rdfs:range` is `atom:Path` (kind `path`) or `atom:String` (kind `string`), in
the order of their URIs; its `lv2:symbol`, else the URI's text after the last `#` (else the last `/`) with every
character outside `[A-Za-z0-9_]` as `_` and a leading digit prefixed `_`; its `rdfs:label`, else its URI; `rw` when it
is also `patch:readable`, else `w`. `property_list` and `property_info` are answered from that, and mod-host never hears
them. `property_set` becomes mod-host's `patch_set <instance> <uri> "<value>"`. mod-host's reader has no escape for a
backslash, so a value holding a quote or a backslash is `-108` and mod-host hears nothing, as are a value that is not
UTF-8 and a relative path for a `path`; a ring with no room for the set is `-109`. The ledger keeps that `patch_set`
line, the latest per property, and a respawned mod-host gets each after the state. `property_get` becomes mod-host's
`patch_get`: the plugin answers with a `patch:Set`, which mod-host writes on its feedback port as `patch_set <instance>
<uri> <type> <value>` (relayed as written), and its value is the reply; a plugin that writes none within a second is
`-902`. A bundle the daemon cannot find or read has no properties.

A file a plugin's saved state names (a sampler's sample, a kit, an SFZ) is kept portable by the worker, never by the
daemon: `state_save <dir>` and `state_load <dir>` name the folder, and the daemon neither reads nor rewrites a state.
omx-clap-host's LV2 adapter stores a file under that folder relative to it, and a file under one of the data roots its
environment declares as `<name>/<path>`, resolved at the load under the root as it is then (omx-clap#349,
lv2-as-clap-adapter spec §6.5): `OMX_CLAP_PATH_ROOTS`, one `<name>=<absolute directory>` a line, set where the daemon is
started and inherited by every worker it starts, a respawned one included. A Zynthian's plugin-hostd engine sets it from
the same table its snapshots name files by (zynthian-ui's `zynthian_portable_path.py`), so a moved data root, or a USB
stick mounted under another label, gives the plugin the same sample. Old states that hold an absolute path load as
before. What stays absolute: an LV2 state on mod-host (lilv's own map, which knows no roots), and a CLAP plugin's
state, which is the plugin's own bytes (CLAP has no path map, and no parameter is typed as a file the host could map),
in a `.clapstate` and in an `org.openmixer.preset/2` state body alike. A file property the controller sets
(`patch_set`, `property_set`) is the controller's to keep portable: a Zynthian snapshot and a Zynthian user preset keep
it by the same token.

A plugin with a window or a surface of its own tells its host when the user takes hold of one of its knobs and lets go,
moves values by itself, and suggests a remote page. Its worker writes `param_gesture`, mod-host's `param_set` and
`remote_page_suggest` on its feedback port, and the daemon relays them as written, in order (events below). If the
worker dies, or the instance is removed, while a gesture is held, the daemon ends the gesture itself, so no control
stays held at the controller. omx-clap-host writes these lines from Open-Mixer/omx-clap#87 on.

<!-- BEGIN GENERATED protocol:instance-verbs -->
| verb | arguments | reply | meaning |
|---|---|---|---|
| `track_info` | `<instance> <name> <#RRGGBB \| -> [bus \| return \| master]` | `resp 0` | the strip's name ("" for none), colour and kind, absent for an input channel; a worker whose plugin format has a track-info extension passes them on; any other word is -902, and so is a name of 256 bytes or more, one that is not UTF-8 as RFC 3629 spells it (an overlong form, a surrogate, a code point past U+10FFFF, a lead byte without its tails) or one that holds a control character of Unicode's class Cc: U+0000 to U+001F, U+007F or U+0080 to U+009F |
| `node_label` | `<instance> [<label word> ...]` | `resp 0` | label the node for graph clients: the worker that holds the instance sets its pretty-name to the labelled form of PHD_NODE_METADATA, the label the words joined by one space; no words clears it, back to the plain form. -545 for a label over PHD_NODE_LABEL_MAX bytes or not UTF-8; the ledger keeps the latest, so a respawned worker is labelled again (plugin-hostd#35) |
| `remote_pages` | `<instance>` | `resp <count>` | the plugin's remote-control pages, from clap.remote-controls; 0 for an instance of a format whose worker has none |
| `remote_page_get` | `<instance> <page>` | `resp 0 <page_id> <section> <page_name> <s1> <s2> <s3> <s4> <s5> <s6> <s7> <s8>` | one page, 0 to count - 1: each slot the symbol param_set takes, - for an empty one; -902 for a page that is not one |
| `property_list` | `<instance>` | `resp <count>` | the plugin's file and text properties (org.openmixer.properties/1): how many; 0 for an instance of a worker that has none |
| `property_info` | `<instance> <index>` | `resp 0 <symbol> <kind> <access> <name>` | one property, 0 to count - 1: its symbol, its kind (path or string), its access (rw, w or r) and its name; (-106) for an index that is not one |
| `property_get` | `<instance> <symbol>` | `resp 0 <value>` | the value the plugin holds now, one quoted-escaped word; (-107) for a property that is not readable |
| `property_set` | `<instance> <symbol> <value>` | `resp 0` | set a property to a quoted-escaped value, which reaches the plugin at its next block; the ledger keeps the latest per symbol and replays each to a respawned worker. (-107) for one not writable, (-108) for a value too large, not UTF-8 or a path that is not absolute, (-109) to send again |
| `param_info` | `<instance> <symbol>` | `resp 0 <unit> <scale> <min> <max> <default> <step> <stable_symbol>` | what a parameter's value means: its unit, its scale, and the symbol it keeps across hosts and versions; -103 for a symbol that is not a parameter, the plugin's own bypass and :bypass included; -511 for a parameter whose unit and scale the worker holds no checked contract for |
| `preset_list` | `<instance>` | `resp <count>` | the plugin's presets, the ones its preset discovery or its bundle lists; (-515) for an instance of a worker that cannot list them |
| `preset_get` | `<instance> <index>` | `resp 0 <load_key> <name>` | one preset, 0 to count - 1: the key preset_load takes for it, and its name; -902 for an index that is not one |
| `note_input` | `<instance>` | `resp 0 <port \| ->` | whether the instance takes notes: the name of its note input on its worker's jack client, or alsa-seq:<client>:<port>, the port of its own on the worker's ALSA sequencer client, when the worker reads MIDI 2.0 from the sequencer (omx-clap-host --ump-input=alsa, which then makes no jack note input); - for a plugin that takes none; (-514) for an instance of a worker that cannot say |
| `note_on` | `<instance> <channel> <key> <velocity>` | `resp 0` | play a key: channel 0 to 15, key 0 to 127, velocity 1 to 127, a MIDI note on at the start of the worker's next cycle; (-513) for a plugin that takes no notes, (-514) for an instance of a worker that takes none on its socket, -902 for a word out of its range |
| `note_off` | `<instance> <channel> <key> <velocity>` | `resp 0` | release a key, velocity 0 to 127, a MIDI note off; answered as note_on is |
| `all_notes_off` | `<instance>` | `resp 0` | release every key of every channel, MIDI's all notes off (controller 123) on each; answered as note_on is |
| `show_external_ui` | `<instance>` | `resp 0` | put the plugin's own window on the display, as jalv and mod-host show one: the worker that holds the instance answers, and its resp comes back as it wrote it (omx-clap-host: -404 and a hosting.window code when no window shows); -902 for an instance whose worker has no window (mod-host's), and -902 hosting.window.no-display from a daemon with no display session. The ledger keeps the latest of this verb and hide_external_ui as one setting: a window shown is shown again after a respawn, after the state |
| `hide_external_ui` | `<instance>` | `resp 0` | take the plugin's own window off the display, kept for the next show_external_ui; answered as show_external_ui is, resp 0 also when no window is shown; in the ledger it takes back the show, so a respawn shows nothing |

The ledger keeps the latest `track_info`, `node_label`, `show_external_ui`, `hide_external_ui` of an instance and replays it after the add; the others are never replayed. A `<scale>` is `linear` (the value is linear in position), `log` (the value is geometric in position; both bounds are positive), `stepped` (the whole numbers from min to max, step 1). A string word is at most 255 bytes of UTF-8 with no control character.
<!-- END GENERATED protocol:instance-verbs -->

What each host profile owes every verb a controller sends: mod-host's commands, the two that Zynthian's mod-ui still
names, and the verbs the daemon adds. A verb has a row here before the daemon serves it. The daemon relays a worker's
verb, an instance verb to the worker that holds the instance and any other to every worker, and passes its answer
back: a required verb (presets and bundles for the CLAP worker and Zynthian) answers -902
only while the worker does. MIDI learn and CV addressing are policy of the surfaces: the host answers them only as the
mechanism, and they stay optional. The preset verbs and the preset file are [docs/presets.md](presets.md).

<!-- BEGIN GENERATED protocol:host-verbs -->
| verb | sent by | lv2-worker | clap-worker | console | zynthian |
|---|---|---|---|---|---|
| `add` | mod-ui | required | required | required | required |
| `remove` | mod-ui | required | required | required | required |
| `bypass` | mod-ui | required | required | required | required |
| `connect` | mod-ui | required | required | required | required |
| `param_set` | mod-ui | required | required | required | required |
| `state_load` | mod-ui | required | required | required | required |
| `state_save` | mod-ui | required | required | required | required |
| `state_tmpdir` | mod-ui | required | required | required | required |
| `feature_enable` | mod-ui | required | required | required | required |
| `bundle_add` | mod-ui | required | required | required | required |
| `bundle_remove` | mod-ui | required | required | required | required |
| `preset_load` | mod-ui | required | required | required | required |
| `preset_save` | mod-ui | required | required | required | required |
| `preset_show` | mod-ui | required | required | required | required |
| `transport` | mod-ui | required | required | required | required |
| `transport_sync` | mod-ui | required | required | required | required |
| `cpu_load` | mod-ui | required | required | required | required |
| `midi_learn` | mod-ui | optional | optional | optional | optional |
| `midi_map` | mod-ui | optional | optional | optional | optional |
| `midi_unmap` | mod-ui | optional | optional | optional | optional |
| `cv_map` | mod-ui | optional | optional | optional | optional |
| `cv_unmap` | mod-ui | optional | optional | optional | optional |
| `monitor_midi_program` | mod-ui | optional | optional | optional | optional |
| `monitor_output` | mod-ui | optional | optional | optional | optional |
| `output_data_ready` | mod-ui | optional | optional | optional | optional |
| `patch_get` | mod-ui | optional | optional | optional | optional |
| `patch_set` | mod-ui | optional | optional | optional | optional |
| `cc_map` | mod-ui | absent | absent | absent | absent |
| `cc_value_set` | mod-ui | absent | absent | absent | absent |
| `cc_unmap` | mod-ui | absent | absent | absent | absent |
| `hmi_map` | mod-ui | absent | absent | absent | absent |
| `hmi_unmap` | mod-ui | absent | absent | absent | absent |
| `show_external_ui` | mod-ui | optional | optional | optional | optional |
| `set_midi_program_change_pedalboard_bank_channel` | mod-ui | absent | absent | absent | absent |
| `set_midi_program_change_pedalboard_snapshot_channel` | mod-ui | absent | absent | absent | absent |
| `disconnect` | mod-host | required | required | required | required |
| `set_bpm` | mod-host | required | required | required | required |
| `set_bpb` | mod-host | required | required | required | required |
| `quit` | mod-host | required | required | required | required |
| `param_get` | mod-host | optional | optional | optional | optional |
| `param_monitor` | mod-host | optional | optional | optional | optional |
| `licensee` | mod-host | optional | optional | optional | optional |
| `monitor` | mod-host | optional | optional | optional | optional |
| `load` | mod-host | optional | optional | optional | optional |
| `save` | mod-host | optional | optional | optional | optional |
| `help` | mod-host | optional | optional | optional | optional |
| `track_info` | mod-host | optional | optional | optional | optional |
| `remote_pages` | mod-host | optional | optional | optional | optional |
| `remote_page_get` | mod-host | optional | optional | optional | optional |
| `param_info` | mod-host | optional | optional | optional | optional |
| `property_list` | daemon | optional | optional | optional | optional |
| `property_info` | daemon | optional | optional | optional | optional |
| `property_get` | daemon | optional | optional | optional | optional |
| `property_set` | daemon | optional | optional | optional | optional |
| `preset_list` | daemon | optional | optional | optional | optional |
| `preset_get` | daemon | optional | optional | optional | optional |
| `note_input` | daemon | optional | optional | optional | optional |
| `note_on` | daemon | optional | optional | optional | optional |
| `note_off` | daemon | optional | optional | optional | optional |
| `all_notes_off` | daemon | optional | optional | optional | optional |
| `hide_external_ui` | daemon | optional | optional | optional | optional |
| `worker_list` | daemon | required | required | required | required |
| `instance_info` | daemon | required | required | required | required |
| `supervisor_reset` | daemon | required | required | required | required |
| `quarantine_clear` | daemon | required | required | required | required |
| `policy_set` | daemon | required | required | required | required |
| `pool_config` | daemon | required | required | required | required |
| `worker_env` | daemon | required | required | required | required |
| `pin_set` | daemon | required | required | required | required |
| `pin_clear` | daemon | required | required | required | required |
| `pin_accept` | daemon | required | required | required | required |
| `pin_reload` | daemon | required | required | required | required |
| `pin_changed` | daemon | required | required | required | required |
| `lv2_worker_set` | daemon | required | required | required | required |
| `chain` | daemon | required | required | required | required |
| `chain_clear` | daemon | required | required | required | required |
| `chain_get` | daemon | required | required | required | required |
| `plan` | daemon | required | required | required | required |
| `plan_get` | daemon | required | required | required | required |
| `plan_clear` | daemon | required | required | required | required |
| `place` | daemon | required | required | required | required |
| `rack_set` | daemon | required | required | required | required |
| `rack_get` | daemon | required | required | required | required |
| `descriptor_get` | daemon | required | required | required | required |
| `panel_get` | daemon | required | required | required | required |
| `description_get` | daemon | required | required | required | required |
| `history_get` | daemon | required | required | required | required |
| `history_clear` | daemon | required | required | required | required |
| `estimate` | daemon | required | required | required | required |
| `node_label` | daemon | absent | optional | optional | optional |

The profiles: `lv2-worker`, an LV2 plugin's worker: mod-host, or omx-clap-host's LV2 adapter; `clap-worker`, a CLAP plugin's worker, omx-clap-host; `console`, the openmixer console as a controller of the daemon; `zynthian`, Zynthian's mod-ui and its plugind engine as a controller of the daemon. `required` is answered as its grammar says; `optional` is answered, or refused with -902, and never misread; `absent` is refused on purpose, and no client of the profile may need it.
<!-- END GENERATED protocol:host-verbs -->

Error codes the daemon adds to mod-host's:

<!-- BEGIN GENERATED protocol:errors -->
| code | name | meaning |
|---|---|---|
| `-501` | `OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP` | placement invalid: not a placement, or not valid here, as a pool:<name> for a plugin of a format whose pin holds only in a world of the plugin's own, while require_pins is on |
| `-502` | `OMX_REPLY_PLUGIN_HOSTD_NO_BACKEND_RESP` | no worker program for the scheme |
| `-503` | `OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP` | the worker is not up: the spawn failed, or it is in backoff; ask again after instance_restored |
| `-504` | `OMX_REPLY_PLUGIN_HOSTD_REPLAY_RESP` | the name of a refused replay, never a reply: a replayed add that its pin or the worker refuses is announced by the instance_replay_refused event with the refusal's own code, and written to stderr with this one and the step that refused it |
| `-505` | `OMX_REPLY_PLUGIN_HOSTD_GAVE_UP_RESP` | the storm bound is spent for that placement |
| `-506` | `OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_WORKER_RESP` | no such worker |
| `-507` | `OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP` | the worker died on this very command and the daemon dropped it: it is not replayed, and the instance_verb_dropped event names it; or it died on, or did not answer in rpc_timeout_ms, the pin_expect of an add, which is then never forwarded |
| `-508` | `OMX_REPLY_HOST_PIN_ABSENT_RESP` | pin_mode strict and the plugin has no pin, or its layout pin is in a scheme this version does not know: add is refused and no worker sees it |
| `-509` | `OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP` | a pinned file is missing or its SHA-256 differs, or the plugin's manifest names a file the pin does not hold: add is refused and no worker sees it |
| `-510` | `OMX_REPLY_HOST_PIN_LAYOUT_MISMATCH_RESP` | the worker found the parameter layout after init differs from the layout pin: the instance is destroyed before activate |
| `-511` | `OMX_REPLY_HOST_NO_PARAM_CONTRACT_RESP` | the host holds no checked unit and scale for this parameter: fall back to qualification |
| `-512` | `OMX_REPLY_PLUGIN_HOSTD_LV2_ADAPTER_REFUSED_RESP` | the lv2-clap worker's LV2 adapter cannot run this plugin (MIDI it does not feed, a required feature it lacks, a layout it does not take): the worker answered the add -102, the lv2_adapter_refused event carries the hosting.* code of that reply and what it names after it; the plugin is never handed to another host; a plugin no bundle of the worker's world holds is no refusal: the worker's -101 is answered |
| `-513` | `OMX_REPLY_HOST_NO_NOTE_INPUT_RESP` | the instance's plugin takes no notes (an effect): its worker answers note_on, note_off and all_notes_off with this code |
| `-514` | `OMX_REPLY_HOST_NOTES_BY_JACK_RESP` | the instance's worker takes no notes on its socket (mod-host): the daemon answers the note verbs and note_input with this code, and the plugin is played through its jack MIDI input with connect |
| `-515` | `OMX_REPLY_PLUGIN_HOSTD_NO_PRESET_LIST_RESP` | the instance's worker cannot list the plugin's presets (mod-host): the daemon answers preset_list and preset_get with this code; preset_load still takes a preset the controller knows |
| `-516` | `OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP` | the plugin's pin carries verdict=refused: its files are the ones that failed qualification, so add is refused and no worker sees it, and a replayed add is refused the same way; files that differ from the pin answer (-509) first. A pins_dir pin of that verdict is not overridden by the host's pins: pin_set of its plugin answers this code. Only the user's pin_accept under pin_mode first-use loads it, alone |
| `-517` | `OMX_REPLY_HOST_NOTE_QUEUE_FULL_RESP` | the instance's worker has no room for this note_on, note_off or all_notes_off before its next block: the line was not taken and nothing of it is kept; the controller may send it again |
| `-518` | `OMX_REPLY_PLUGIN_HOSTD_CHAIN_UNKNOWN_INSTANCE_RESP` | a member of chain is an instance no add made: the chain is not declared |
| `-519` | `OMX_REPLY_PLUGIN_HOSTD_CHAIN_DUPLICATE_RESP` | an instance is named twice in one chain: the chain is not declared |
| `-520` | `OMX_REPLY_PLUGIN_HOSTD_CHAIN_INSTANCE_BUSY_RESP` | a member of chain is already in another chain: the chain is not declared; chain_clear of the other chain frees it |
| `-521` | `OMX_REPLY_PLUGIN_HOSTD_CHAIN_MIXED_FORMAT_RESP` | the members of chain are not all run by one worker program, or are of two rows of one program and a row does not run chains in one client, so no one worker runs them: the chain is not declared |
| `-522` | `OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_CHAIN_RESP` | chain_clear or chain_get of a chain no chain declared |
| `-523` | `OMX_REPLY_PLUGIN_HOSTD_PRESET_NOT_OFFERED_RESP` | the worker: preset_load or preset_show of a stable name the plugin does not offer, or of a plugin with no preset system and no state |
| `-524` | `OMX_REPLY_PLUGIN_HOSTD_PRESET_INVALID_RESP` | preset_save with a file path that is not absolute or with no name, or preset_load or preset_show of a file that cannot be read, is no JSON, is of a format version other than org.openmixer.preset/1 and org.openmixer.preset/2, or breaks the format (docs/presets.md): the daemon answers it and no worker sees the file |
| `-525` | `OMX_REPLY_PLUGIN_HOSTD_PRESET_NEEDS_STATE_RESP` | the worker: a preset file that carries state for a worker that cannot take state yet |
| `-526` | `OMX_REPLY_PLUGIN_HOSTD_PRESET_PLUGIN_CHANGED_RESP` | the worker: the preset file's plugin id, version or fingerprint is not the instance's; nothing of it is applied |
| `-527` | `OMX_REPLY_PLUGIN_HOSTD_LOAD_REFUSED_RESP` | the worker: the plugin refused the preset or the state its file carries |
| `-544` | `OMX_REPLY_PLUGIN_HOSTD_PRESET_NOT_APPLIED_RESP` | the worker: the plugin took the preset and had not run once since when the host's wait for that ran out |
| `-528` | `OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP` | descriptor_dir cannot be made or written: the daemon does not start, and says which key and which path on stderr with this code; a directory that turns read-only later makes the scan of an add write nothing, and descriptor_get and panel_get of that plugin answer this code |
| `-529` | `OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP` | descriptor_get (panel_get) of a plugin that has no descriptor (panel) in descriptor_dir for its binary as it is now, and none being written: no add since it changed, or a binary that cannot be found; description_get of a plugin no layer of the descriptions store holds, and whose ask is not running |
| `-530` | `OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_PENDING_RESP` | descriptor_get (panel_get) of a plugin whose scan, started by its add, has not written its descriptor (panel) yet, or description_get of a plugin whose ask, started by its add, still runs: ask again |
| `-531` | `OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_SCAN_FAILED_RESP` | descriptor_get (panel_get) of a plugin whose last scan wrote no descriptor (panel): the scanner refused the plugin, made no dump or no panel, or is not installed; the add it ran for stands, and stderr and the scan's log say why. The next add scans again |
| `-532` | `OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_PLAN_RESP` | plan_get of a chain no plan planned and no auto add placed, or plan_clear of a chain no plan planned |
| `-533` | `OMX_REPLY_PLUGIN_HOSTD_NO_RECORD_RESP` | a member of estimate that no qualification record names: never a reply, the code of the member in the reply's list |
| `-534` | `OMX_REPLY_PLUGIN_HOSTD_NO_CELL_RESP` | a member of estimate whose qualification records hold no point of the grid at that rate and quantum with a cost and a latency: never a reply, the code of the member in the reply's list |
| `-535` | `OMX_REPLY_PLUGIN_HOSTD_UNKNOWN_PLUGIN_RESP` | a member of estimate whose uri names no plugin installed here (its format cannot tell the plugin's binary, or the binary is not there): never a reply, the code of the member in the reply's list |
| `-536` | `OMX_REPLY_PLUGIN_HOSTD_CURVE_KIND_UNKNOWN_RESP` | curve_bind of a family with no closed form for the display's kind, or curve_points of a binding whose values pick a band shape or a head filter slope with no closed form: no curve is drawn |
| `-537` | `OMX_REPLY_PLUGIN_HOSTD_CURVE_TERM_MISSING_RESP` | curve_points of a display with no binding, or of a binding that lacks a term the model needs (a band's frequency, shape or Q, a threshold, a ratio, a gate's range): no curve is drawn from a guess |
| `-538` | `OMX_REPLY_PLUGIN_HOSTD_CURVE_UNIT_REFUSED_RESP` | curve_bind of a term in a unit its role does not take: nothing of the line is kept |
| `-539` | `OMX_REPLY_PLUGIN_HOSTD_CURVE_POINTS_RANGE_RESP` | curve_points of fewer than 2 points or more than a curve carries, three anchors a drawn band counted, or of a band index past what fits |
| `-540` | `OMX_REPLY_PLUGIN_HOSTD_DURABLE_WRITE_FAILED_RESP` | the daemon's writer thread could not write the file the verb changes (history_clear, pin_clear, pin_accept): the change is not on disk, and stderr names the path and the error |
| `-541` | `OMX_REPLY_PLUGIN_HOSTD_WRITER_QUEUE_FULL_RESP` | the daemon's writer queue holds its most writes or bytes: the write the verb needs is refused and nothing of the verb changed; the controller may send it again |
| `-542` | `OMX_REPLY_PLUGIN_HOSTD_CURVE_VALUE_NOT_FINITE_RESP` | curve_points of a binding whose value, as the instance holds it, is not finite, or of an instance that runs at no rate: no curve is drawn |
| `-543` | `OMX_REPLY_PLUGIN_HOSTD_OUTPUT_NOT_MONITORED_RESP` | monitor_output_off of an output this connection did not monitor: a monitor ends with the connection that set it, and only that connection ends it earlier |
| `-545` | `OMX_REPLY_PLUGIN_HOSTD_LABEL_INVALID_RESP` | node_label of a label longer than PHD_NODE_LABEL_MAX bytes or not UTF-8: the node keeps the label it had |
| `-546` | `OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_REFUSED_RESP` | a placement a plugin's qualification forbids (a safety conflict): the verdict requires isolation, or the plugin is not qualified for a shared worker, and the add or the place named chain or pool. Answered resp <code> <mode> <required> <reason>, the mode asked for, the placement the qualification requires and the reason word that requires it; nothing is added and nothing moves |
| `-547` | `OMX_REPLY_PLUGIN_HOSTD_DEADLINE_OVER_RESP` | the serial chain of the rack, with this plugin in it, would take more of the audio period than the daemon admits (PHD_DEADLINE_MAX_PERCENT, by the measured figures of its members at the running rate and quantum): under auto the add is refused and nothing is started; a placement a person names is placed and the reply's reasons say deadline-over. Cost never cuts a chain. Answered resp <code> <rack> <percent> <deadline>, the rack, what the chain would take of the period with the plugin and the most admitted, both in percent; nothing is added and nothing moves |
<!-- END GENERATED protocol:errors -->

A refusal of a pin (`-508`, `-509`, `-516`) and of the LV2 adapter carries its reason after the code, as text for a person:
`resp -509 pinned.so differs from its pin`. A controller reads the code, the first word after `resp`, and may show the rest;
the words are no part of the protocol and may change. The daemon's log says a pin's refusal in the same words, with the plugin's uri.

A worker's own refusal is returned as it said it. An `add` that killed its worker answers mod-host's `-102`.

`worker_env` offers no real-time priority: a worker's audio thread is set by the jack client library (under a SCHED_FIFO 60
driver it ran at 55, unasked), and a FIFO priority given to the whole process puts the plugin's own threads above
it, where a busy thread starves the graph.

A daemon without privilege cannot give a worker a nice lower than the worker has (a new worker has the daemon's own). The
verb still answers `resp 0`, the worker keeps its nice, and the daemon logs `worker_env: worker <pid> keeps nice <n>, the
nice <m> was not applied` on stderr.

Like mod-host, the daemon serves one controller at a time, and `remove` of an instance it does not hold answers
`resp 0`. With `-n` and no `-f` there is no feedback port (mod-host's own rule), and a controller need not open
one; without `-n`, or with `-f`, the daemon waits for the controller to open both before it runs its first command. The
two connections come alone and nothing in them says whose they are: the oldest feedback connection that is still open is
the controller's, so a controller that goes away closes both of its own. With no controller connected, and while one has
not opened its feedback port yet, the daemon's own work goes on: a worker that died comes back and checkpoints are written
as under a controller. A command that finds its worker gone answers `PHD_ERR_WORKER_SPAWN`: the worker is not up, ask
again after `instance_restored`. A command that kills its worker answers `PHD_ERR_VERB_DROPPED`.

Events on the feedback port, one NUL-terminated line each:

<!-- BEGIN GENERATED protocol:events -->
| event | fields | meaning |
|---|---|---|
| `worker_died` | `<worker> <pid> <exit:N \| signal:N> <instance>,...` | a worker died; the instances it held, or - for none |
| `instance_verb_dropped` | `<instance> <the command as sent>` | the command a worker died on, dropped from the ledger; or the add it died on, the add as the worker was given it, which names the plugin, or the pin_expect of that add |
| `instance_verb_dropped` | `<instance> suspect:<ms> <the command as sent>` | the last verb a worker answered when it died inside suspect_window_ms, <ms> the age of the reply |
| `worker_backoff` | `<worker> <ms>` | the respawn waits this long |
| `worker_respawned` | `<worker> <pid> <replayed_count> <ms>` | a worker is back and its ledger replayed |
| `instance_restored` | `<instance> <worker>` | an instance is back in a worker |
| `instance_replay_refused` | `<instance> <code>` | a replayed add was refused, by its pin or by the worker, <code> the refusal's own: no worker holds the instance until the next replay |
| `instance_quarantined` | `<instance> <worker>` | the culprit of a pool or a chain death, placed own until cleared; a chain goes on without it |
| `chain_formed` | `<chain> <worker> <instance>,...` | a chain's worker is up with these members, in this order, after its declaration, a respawn or a member's quarantine; - for none. <chain> is the number chain declared, or <plan>.<k> for segment k of a plan |
| `chain_refused` | `<chain> <code>` | a chain's worker would not run the members as one chain, <code> its own answer, and its stderr says why: the chain is forgotten and each member runs in a worker of its own. <chain> as chain_formed names it |
| `chain_stalled` | `<chain> <instance \| -> <step> <code>` | a chain, or a plan's segment, has not formed within chain_form_timeout_ms of its declaration: the member and the step that held it (spawn, add, pin, state, memory) and the code it answered, 0 for none, - for no one member; said once each time it is declared or gathered again, and the daemon goes on trying |
| `plan_reason` | `<chain> <instance>:<reason>,...` | a plan of the chain changed: the reasons plan_get answers now, after the segments, - for none |
| `qualify_requested` | `<uri>` | a plugin with no verdict was added under require_pins with pin_mode first-use: its insert is bypassed, no worker holds it, and one request for its quick qualification is in the spool (qualify); said at most once for a plugin until a verdict lands |
| `supervisor_gave_up` | `<worker> <deaths> <window_ms>` | the storm bound is spent; respawning ends |
| `pin_changed` | `<uri> files \| layout` | an add or a replay of a plugin was refused because its files, or the layout the worker found, differ from its pin; the pin is as it was until pin_accept or pin_set |
| `description_changed` | `<uri>` | the ask of a plugin no layer of the descriptions store held has ended, and the daemon read the store's entry of it again: the next remote_page_get and panel_get answer from it, and description_get names its key; read them again |
| `lv2_adapter_refused` | `<uri> <reason> omx-clap-host` | the LV2 adapter of the lv2-clap worker refused a plugin: <reason> is the hosting.* code after -102 on the worker's reply to that add (- when it named none); the third word is the lv2_worker in force, omx-clap-host, and the add is answered (-512) |
| `lv2_adapter_refused` | `<uri> <reason> omx-clap-host <what the refusal names>` | a refusal whose reply names more after its code (hosting.features.missing: the URI of each required feature the adapter does not offer): the rest of that reply line, whole, after the lv2_worker |
| `remote_pages_changed` | `<instance>` | relayed from a worker: the plugin changed its remote pages; read them again |
| `remote_page_suggest` | `<instance> <page_id>` | relayed from a worker: the plugin suggests the remote page of that id (a page_id of remote_page_get); a surface may follow it |
| `param_gesture` | `<instance> <symbol> begin \| end` | relayed from a worker: the user took hold of a control of the plugin's own, or let it go; a controller writes no automation of that parameter in between. The values the plugin moves meanwhile, or at any time by itself, are mod-host's param_set feedback lines, relayed as written. A gesture whose worker died, or whose instance was removed, before its end is ended by the daemon, before the worker_died event |
| `xruns` | `<count>` | relayed from a worker, and read by the daemon: the JACK xruns the worker has counted since it started, written when the count changes and at most once a second; a worker that never writes it counted none. The daemon takes the first count of a worker as its baseline and, at the close of each history window, adds the window to xrun_windows_solo or xrun_windows_grouped of every member of the worker when the count rose in it; a line that is not the word and one whole number is not a count |
| `abi_clobber` | `<instance> <mask> <registers> <call> <block>` | relayed from an omx-clap-host worker, and read by the daemon: the plugin returned from a call with a callee-saved register changed, said once per instance. The worker put the registers back, so its own frame is whole; the other members' state in the same process is not covered, so the daemon quarantines the instance (instance_quarantined, and the history keeps it alone from then on) and, when it shares its worker or is in a chain, moves it to a worker of its own with its state saved; one already alone is only marked |
| `param_set` | `<instance> <symbol> <value>` | relayed from a worker: parameter feedback, a value the plugin moved by itself (its automation, an LFO, a preset load, a MIDI map, the user's knob of the plugin's own), as mod-host writes it; a controller updates its control to it. A worker never writes it for a value a controller's param_set gave it, and a worker that writes none changes nothing: the daemon adds no line of its own |
<!-- END GENERATED protocol:events -->

The workers' own feedback
-------------------------

What a worker reports on its feedback port (the `output_set` of a monitored output, the `param_set` of a parameter the
plugin moved, `data_finish`, the log lines) reaches the controller on the daemon's feedback port, among the events
above:

<!-- BEGIN GENERATED protocol:relay -->
Every worker is started as `<program> -n -p <command port> -f <feedback port>`.

- every line a worker writes on its feedback port goes out on the daemon's feedback port as the worker wrote it: output_set, param_set, data_finish and the rest of mod-host's feedback, and a line the daemon does not know.
- the instance number in a relayed line is already the controller's: add hands it to the worker unchanged, so nothing in a line is rewritten.
- a worker's lines go out in the order it wrote them, and what a worker wrote before it died goes out before its worker_died event; an instance lives in one worker at a time, so its lines keep their order across a respawn; the lines of different workers interleave.
- monitor_output is in the ledger, one line per output, until monitor_output_off or the end of the connection that set it takes the line out, and param_monitor as it was sent; a respawn replays them after the add, so a respawned instance reports the same outputs, each once, starting again from its first value.
- output_data_ready names no instance and goes to every worker; each worker's data_finish is relayed.
- show_external_ui and hide_external_ui go to the worker that holds the instance and its resp comes back unchanged; the window is the worker's, on the display session of the daemon's environment (WAYLAND_DISPLAY, else DISPLAY), which every worker inherits; a daemon with neither refuses both with -902 hosting.window.no-display and sends the worker nothing; the ledger keeps the latest of the two per instance, so a respawn shows again a window that was shown.
- with no feedback port, or no controller on it, a line is dropped, as mod-host drops it; the daemon reads every worker's feedback all the time, so no worker waits on it.
<!-- END GENERATED protocol:relay -->

A controller that reads its feedback port slowly, or not at all, holds up nobody: the daemon keeps two megabytes of lines
for it and sends them, in order, as soon as it reads. When they are full, lines are dropped whole, the workers' first and
the daemon's own events last, and stderr says how many. Under `seq` the numbers of the lost lines are missing, so a
controller knows that it must ask again for what it shows.

A synced delay or an arpeggiator comes back at the right tempo after a crash. What the daemon keeps of the commands
every worker shares:

<!-- BEGIN GENERATED protocol:host-settings -->
- the tempo, the metre and the transport a controller sets (mod-host's set_bpm, set_bpb, transport and transport_sync) are kept, the latest line of each as it was sent, in the order they were last sent.
- a worker is handed them before anything else: a respawned one before its first add, and a worker started later, of a new placement, as well; a worker's refusal of one is written to stderr and is no failure.
- a line whose words are not that command's grammar is passed on and not kept.
<!-- END GENERATED protocol:host-settings -->

Probing a plugin
----------------

`plugin-hostd-probe run` loads a plugin in a child process under limits and writes down what happened, as facts only: no
verdict. The child is clap-qualify for a CLAP plugin. For an LV2 plugin, named `lv2:<uri>`, the child is plugin-qualify's
`lv2_measure`, found at run time in `/usr/libexec/plugin-qualify` (plugin-qualify is not a dependency of this package).
The runner never loads plugin code itself.

    plugin-hostd-probe run --out probe.json --log probe.stderr.log /usr/lib64/clap/plate.clap org.example.plate
    plugin-hostd-probe run --out probe.json lv2:http://example.org/plate

A CLAP instrument is timed holding notes down: as many as the voice capacity it declares, or, when it declares none,
the count `--probe-notes N` gives; `--hold N` holds that count whatever it declares. Both are passed to clap-qualify.
Each rate's grid point carries the cost clap-qualify timed at that rate, in nanoseconds per sample, and for an instrument
`voices`, the notes it held and why that many (`declared` or `probe`). A rate it did not time has no cost. An instrument has
no input for the impulse, so its latency is measured from a note (`method: note-onset`), with `heard: false` at a rate
where the note did not sound.

clap-qualify runs under plugin-qualify's interposer, `rt_interpose.so` beside the child. A bare `--child` is found as execvp
finds it; name the child by path when PATH is unset or holds a directory of its name. The measured child gets the interposer
and nothing else: an `LD_PRELOAD` the runner was started with is dropped for the measurement, named in `run.tools.droppedPreload`
and in the `rt-safety` step, and put back in the runner's environment after the child. The first grid point carries what process() did under it, and an instrument's
note sweep carries what process() did while notes played. `run.tools.interposer` names it once the child says it counted
under it. With no interposer beside the child, or one that did not load, no count is written: rtSafety says
`interposer: false`, and the `rt-safety` and `note-sweep` steps are `probe.not-attempted` and say why.

clap-qualify and lv2_measure both take plugin-qualify's state check, and the step `state-restore` is what their line says
of it: every parameter set away from its default and the state saved, restored into a fresh instance at the same rate
and into one at another rate, every parameter and a short render compared. A state that did not come back is
`probe.state-lost` and ends the run by it, a death in the check `probe.crashed` with its signal, a child killed at its
bound `probe.timeout`; the detail names the stage that failed and the one-line reproducer
(`clap-qualify --state-restore ...`, `lv2_measure --state-restore ...`). A line with no state check, as a memory-only run
prints, is `probe.not-attempted`.

An LV2 plugin is measured the way plugin-qualify's LV2 hosting pass measures it, in two children under the same
limits and the same wall clock. The first child (`lv2_measure --pin`) pins the bundle's files without instantiating the
plugin. The second measures at the highest of `--rates`, in blocks of `--quantum`, with 30 instantiate and destroy cycles
and 3 swept rt-safety runs. It runs under plugin-qualify's interposer (`rt_interpose.so` beside the child, found and with any
other preload dropped as for clap-qualify) and the noise stimulus. The document's binary is the plugin's library, with every pinned file of the bundle listed. The rate's grid
point carries what run() did under the interposer and, for a plugin with a MIDI input, its note sweep (what run() did
while notes played), and `behaviour` carries the lifecycles, the threads and the features
the plugin requires. The point's latency is the impulse's onset, or for an instrument the onset of a note; when the
response never came (a note that did not sound), the point has no measured figure, and keeps the latency the plugin
declares on its port as `{"declaredFrames": N, "method": "declared-port"}`. A plugin no bundle holds exits 3 with no document. A plugin of which nothing could be pinned exits 2
with no document, because the document has no binary to name. Its refusal is a code on stderr: `<plugin>: <code>: <why>`,
`probe.unpinnable` for a bundle the pin cannot cover. Version 1 runs the quick measurement only: the deep lifecycle pass
and the soak stay plugin-qualify's until the probe protocol says which plugins get them and for how long.

The runner kills the whole process tree of the child at its wall clock, and again when the child is done, so a process a
plugin started in a session of its own does not outlive the run. It applies these limits on every Linux: the wall clock,
the CPU time, the memory, the open files, the file size, no core dump, the real-time priority it was granted and the
wall budget as its real-time CPU time, the memory it may lock, no new privileges, the child dying with the runner, and the
cpus the child may use (`--cpus`). `--list-limits` prints them as a run on this machine would apply them.

The caller says which kind of measurement it wants. With `--quiet-machine` (nothing plays here: a scan run on purpose) the
measured child runs as the host runs the plugin: SCHED_FIFO at the highest priority the runner may give it (all of it
with `CAP_SYS_NICE`, else the `RLIMIT_RTPRIO` hard limit the runner was started with, else none). Without it audio may be
playing, so the child takes no real-time class whatever the runner's rights are, root's too, gives up one it inherits, and
keeps the runner's nice and `SCHED_IDLE`. Either way its memory is locked
by the runner's lock preload (`<libexecdir>/plugin-hostd/probe-lock.so`, `/usr/libexec` in the packages, beside the interposer) when its `RLIMIT_MEMLOCK`
covers the memory limit. The runner itself and an LV2 plugin's pin pass stay SCHED_OTHER. `run.realtime` says what the
kernel reported for the child after the exec (class, priority, the priority requested, who granted it, and why none),
`capabilityBound` (whether the child, as the kernel reports it, holds no capability in its permitted or effective set, so it cannot raise `RLIMIT_RTPRIO`, `RLIMIT_RTTIME` or `RLIMIT_MEMLOCK` again: the probe drops every capability and the bounding set, which a runner without `CAP_SETPCAP` cannot, and then it says `false`),
`offer.realtime` is that class, and `run.memoryLock` says whether the lock held. A service that runs the probe passes the
grant with `LimitRTPRIO=` and `LimitMEMLOCK=` ([docs/own-host.md](own-host.md#measuring-plugins-at-real-time-priority)). A limit the set asks for and this version does not
apply (the number of tasks, namespaces, Landlock, seccomp) is listed in the document under `limits.unavailable` with its
code, and `--require tasks` makes the run refuse instead.

The memory limit (`--data-bytes`) is `memory.max` of a cgroup the measured child runs in, so the kernel counts what the
plugin really holds and kills its whole tree at the limit; that run ends `probe.memory-limit`, with the limit in the step's
detail and the document written as for any other outcome. The cgroup goes under the runner's own cgroup when that hands the
memory controller down, else beside it, else, when the runner is alone in a delegated cgroup, under it once the runner has
stepped into a leaf; it is removed after the run. A machine that gives none of these bounds the child with `RLIMIT_DATA`, and
`limits.unavailable` says so: `memory` with `probe.limit.cgroup-absent` (no cgroup v2 hierarchy) or
`probe.limit.controller-not-delegated`. Children other than the measured one always run under `RLIMIT_DATA`.

A plugin's footprint, when the child took one, is the point's `memory`: how far the resident set grew from before the plugin
loaded, in KB, after instantiate, after activate, at rest after processing, with notes held, and what a second instance
added. A figure the child could not take is absent, and `unmeasuredReason` says why when none could be.

A crash, a hang and a timeout are outcomes in the document, never a missing document: the steps the child finished before
dying stay in it. The exit status says whether there is one: 0 a complete run, 1 a document with some step that ended
otherwise, 2 no document, 3 no such plugin. The document is described by `probe-output.schema.json`, generated from the
codes in `protocol.h`, and installed with the protocol.

Pins
----

What an operator sees of the pins and verdicts is [docs/verdicts.md](verdicts.md); this section is the rules.

Why: a plugin is checked before the console trusts it. We measure one build of it for crashes, real-time safety and
its parameters. The pin makes sure the bytes that load are the bytes that were checked, so an update or a swapped
file cannot slip in unchecked. The layout pin also protects the controls: presets, surfaces and the REST rows are
mapped to the plugin's parameters, and a changed layout would send values to the wrong ones. It also leaves a record
you can audit: the exact plugin build that processed the audio.

With `require_pins` on, the default, `add` admits only a plugin that has a pin: the digest of
every file the host loads for it, and its parameter layout fingerprint. The digest is plugin-db's (`pin.h`, its README
"The digest of a file"): of an ELF file (a `.clap`, an LV2 binary) the SHA-256 of the segments the loader maps
(`elf-load/1`: the `PT_LOAD` segments, the section header fields and the GNU build id read as zeros), of every other
file (a `.ttl`) the SHA-256 of all its bytes (`file/1`). So a rebuild that changes only the debug info, the build id or
the `.gnu_debuglink` CRC keeps the pin, and with it the verdict; a byte of code or data does not. A pin line recorded
before the schemes holds the `file/1` digest of an ELF file: when that is the digest of the very file installed, the pin
holds (the daemon says so on stderr, naming both digests), and a pin of the store keeps the file's `elf-load/1` digest
from then on (the store is written again: its migration, never a new measurement); a pins_dir file is
never written, and its old digest holds for that file and no other. Before any worker is spawned or sees the
`add`, the daemon hashes each pinned file over one open descriptor (once in an `add`, whatever asks for its digest, while
its device, inode, size and change time stay the same; the next `add` hashes it again): for a CLAP the files beside the `.clap` that
`clap:<path>#<id>` names, the `.clap` itself among them; for an LV2 the files of the bundle whose `manifest.ttl` names
the URI, the manifest among them, and every file the manifest names with `lv2:binary` or `rdfs:seeAlso` for the plugin
must be held by the pin. No pin, or a layout pin in a scheme this version does not know, answers `PHD_ERR_PIN_ABSENT`;
a file missing, changed or not held answers `PHD_ERR_PIN_BINARY_MISMATCH`. The worker opens the files again by path,
so once it answers the `add` the daemon checks that each pinned path is still the file it hashed (device, inode, size
and change time) and that the worker maps the plugin's binary as that very inode (`/proc/<pid>/maps`); a file swapped in
between answers `PHD_ERR_PIN_BINARY_MISMATCH` too, and the worker that loaded it is stopped. For a CLAP the daemon then sends the worker
`pin_expect <instance> <layout pin>` and the `add` unchanged, and the worker answers `PHD_ERR_PIN_LAYOUT_MISMATCH`
when the layout after `init` is not the pinned one; a worker that refuses `pin_expect` gets no `add`, and its refusal
is the reply, and one that dies on it or does not answer it is dropped with `PHD_ERR_VERB_DROPPED`, the
`instance_verb_dropped` event naming the `pin_expect`. An LV2 worker gets no pin verb: its layout is its bundle's TTL,
which the hash covers, in a world of that one bundle; so a pinned LV2 plugin gets a worker of its own, a `default` that
resolves to a pool is placed `own` and an explicit `pool:<name>` answers `PHD_ERR_PLACEMENT_INVALID`.

Where the pin comes from is `pin_mode`. `strict` takes it from `pin_set`, from the qualification store's record of
the plugin's files or from a `pins_dir` pin, and a plugin with no pin is refused. `first-use`, the default, records it: the first `add` of a plugin with no pin hashes its
files and keeps the pin in the pin store (`$XDG_STATE_HOME/plugin-hostd/pins`). A plugin with no verdict is not
instantiated in any worker (R-112), unless the store holds an older record of it that can be used
([verdicts.md](verdicts.md)): the `add` answers, the instance exists and its insert passes dry, no worker holds it
and none loads its code, until its check has ended or the user chooses with `pin_accept`. A check that ends with no verdict, for whatever reason
(its program failed, was stopped at a limit, is not installed, or nobody answered in two minutes), makes the insert live
alone, in a worker of its own, and stderr says so; so is the plugin's every later `add` placed while the daemon runs,
until a verdict lands. The two minutes run from the `add`, also while the checks of other plugins run before its own; stderr then
says that it was not checked yet. Only a check that the plugin crashed keeps the insert bypassed, also when that answer
comes late: a live insert plays on, and the next `add` is held. The daemon writes one
request for its quick check into the qualify spool (`qualify/` in the directory of the pin store: one `*.request` file
per plugin, written whole by a temporary file renamed over its name, the lines `uri <uri>` and `file <path> <sha256>` for
each file hashed) and says `qualify_requested <uri>` once the file is on disk, at most once for a plugin until a verdict
lands. The daemon runs no check: the service that watches the spool does (plugin-qualify-spool, which qualifies the
plugin as plugin-qualify-sync does), and its verdict arrives as a record of the plugin's files in the qualification
store, never as a pin file. The daemon reads the store when that service's answer lands
beside the request, which the kernel tells it, at the next `add` or plan, `pin_reload` or `pin_changed`, never by the
idle tick. A verdict answers the request and makes the insert live in the worker the verdict places it in, with no restart;
`refused` places it alone, in a worker of its own, and stderr says what the check found, except after a crash: the insert
then stays bypassed, its `add` answering `-516`, until `pin_accept`. An instance that is live when its
verdict later turns `refused` keeps playing.

<!-- BEGIN GENERATED protocol:held-instance -->
While an instance is held, `instance_info` answers its true state, `resp 0 - 0 no-verdict 0 0` while its check runs and `resp 0 - 0 refused 0 0` once the check refused it (the protocol's `instance_states`), never a dead worker's `-503`: a controller that connects after `qualify_requested` asks and reads it.
<!-- END GENERATED protocol:held-instance -->

A verdict never overwrites the user's choice (`<pin_store>.accepted`, the
daemon's alone). The layout is asked of the worker after the add (`pin_layout`) and recorded too. First use learns only files whose path as listed, `..`
taken by its text and the file's own links not followed, is inside a directory of the declared search path: `clap_path`
for CLAP, `lv2_path` (with `lv2_extra`) for LV2. A bundle in the search path whose binary is a link out of it (Debian's
`calf.lv2/calf.so`) is learned, the pin holds the digest of the file the link resolves to and the log names both paths;
a link put outside the search path that points into it is not. A plugin anywhere else stays unpinned and its `add` answers `-508` (`PIN_ABSENT`), so a controller cannot have any
path it names trusted; such a plugin needs a `pin_set`, a store record of its files or a directory added to the search path. A host that pins by itself sets `pin_mode strict`.
The pin store, a `pins_dir` file and `pin_set` carry one line format, `pin_set <uri> <files> <layout> [verdict=<word>]` with the
verb optional in a file. In `first-use` only a pin with `verdict=in-process`, which the store gives a plugin
plugin-qualify judged fit to share, lets a plugin share a worker. A pin with `verdict=refused` names files that failed qualification. Under `first-use` a verdict of the qualification store refuses a plugin only
when its cause is a crash (docs/verdicts.md names the codes); any other runs, alone in a worker of its own.
For a crash, under `strict`, and for a pin a person wrote (`pins_dir`, `pin_set`), the `add` answers `-516` (`PIN_REFUSED`), no worker
sees it, and a replay is refused with the same code, until the user chooses to load the plugin anyway (`pin_accept`,
below). A pin that changes to `refused` while
the instance runs takes effect at its next replay. Files that differ from the pin answer `-509` first, because the
verdict was given for the pinned files only.

A pin the daemon learned follows its LV2 plugin when only the text beside its code changed. A bundle can be replaced by
one with the same library and other Turtle, a higher version of the plugin: `omx-complement-sync`, which the daemon
itself runs, writes such a bundle for a plugin whose own lacks the groups or the units of its ports, and may take it
away again. At the next `add` or replay the files are then not the pinned ones, but the code is: every file the plugin
names that is not Turtle by its name, and every ELF file by any name, has a digest the pin holds (its `elf-load/1`
digest, or the whole file's in a pin recorded before the schemes). The pin is learned again from the files there now,
from the very bytes that were compared, the log says `its code is the pinned one, only the text beside it changed`, and
the plugin loads as before: held for its check, or alone when the user accepted it. These pins do not follow, and their
`add` answers `-509`:

- a pin whose plugin names a library, or a file of another kind, that the pin does not hold, or names no library;
- a pin whose plugin names a file outside the declared search path;
- a pin with a verdict, a controller's `pin_set`, and any pin under `pin_mode strict`;
- a pin of a CLAP, which holds its library only.

The pins of what qualified come from the qualification store, which the daemon reads through libplugin-qualification-db
as it reads the costs (the system's store as root, the user's otherwise), so a default install chains what qualified
with no configuration and no pin file. On an `add` the daemon hashes the files the format loads for the plugin, and a
record of the plugin (its format, its CLAP id or LV2 URI) whose file list is exactly those files and digests is its pin:
the record's layout, and the verdict and pool word its rows give under the host profile `omx-clap-host` (its verdict,
then its isolated step, then the history adjustment the store records for this machine's history class, the `host_class`
setting or the class of the machine, then its pool step). An `isolated` verdict the store gives for real-time faults
only lets the plugin share the worker of its own chain and no other ([planner.md](planner.md), 2.2 rule 2); one written
by hand keeps it alone. A plugin that must run alone is in no chain, a CLAP or an LV2 one: `chain` answers `-501` and an
`add` with `place=chain` `-546`. Of several such records the worst verdict stands, and one isolated for real-time faults only is
the milder of two isolated ones. A record of other bytes pins nothing. The store's pin holds over a pin the daemon
learned; a controller's `pin_set` holds over it, and a `pins_dir` refusal over everything but the user's choice. A store
that cannot be opened is said once on stderr by its `qualification-db.*` name and pins nothing; a store that is not
there pins nothing. There is no pin file: a settings line `pin_file` is refused by name (`bad setting 'pin_file'`) and
the daemon does not start.

The pins are read again while the daemon runs, so a plugin upgrade never needs a restart (#255). Before every `add` and
every plan the daemon asks the qualification store whether a layer is another file than the one it opened, and stats the
`pins_dir` files, and reads them again when one changed (a rewrite in place or a rename over it); `pin_reload` does the
same at once. The idle tick reads neither. The costs are read the same way: the store stays open between two adds, plans
or estimates, and is opened again when its file is another one. A `pin_set` of a controller is not in any file and is kept. Running instances keep running: one whose files
the new pins refuse is logged on stderr, and its id in `worker_list` is followed by `!` until a pin holds it again. A plugin that changed since it was pinned is refused (-509, or -510 from the worker) unless its learned pin follows it (above), the
`pin_changed <uri> files|layout` event names what changed, and `pin_accept <uri>` takes the new pin.

Pins that ship with packages live in a read-only layer of their own, under the host's. At start the daemon reads
every `*.pins` file of `pins_dir` (`/usr/share/plugin-hostd/pins.d` by default; empty is none), in byte order of
their names, in the same line format. A package drops its own file there, so its plugins and their pins are replaced
in one transaction and removed together; plugin-hostd owns the directory and another package may co-own it. The
daemon never writes it. A pin from this layer is trusted as it is, in both pin modes. The rules:

- A pins.d pin with `verdict=refused` holds until the user chooses otherwise. The pin store, the qualification store
  and `pin_set` never override it: `pin_set` of its uri answers `-516` (`PIN_REFUSED`), and a line of the pin store for
  it is kept but has no effect, which stderr says at start.
- A failed qualification is our advice, not a wall: the user decides. Under `pin_mode first-use`, `pin_accept <uri>` of
  a plugin whose pin carries `verdict=refused`, or none (the plugin is bypassed, R-112), records the user's choice, kept beside the pin store in
  `<pin_store>.accepted`, one uri per line, and takes the plugin's files as they are now as its pin, in the store with no
  verdict: the user's choice, not a pass. The plugin then runs alone in a worker of its own, as any plugin not qualified
  for a shared one does, and an explicit `pool:<name>` answers `-501`. The choice holds across a restart and over a
  store record that a qualification writes again with the refusal, covers the
  files it was made for (files that change answer `-509` until `pin_accept` again, but for the text beside the same code,
  which the pin follows), and `pin_clear` of the uri (or
  `all`) takes it back. Under `pin_mode strict` it counts for nothing: strict admits what passed qualification and
  nothing else, and `pin_accept` answers `-902` there.
- Any other pins.d pin is under the host's layer. A pin of the same uri in the pin store, the qualification store or
  from `pin_set` holds over it, and `pin_accept` of a plugin whose files differ from its package pin records the new files
  in the store, which then hold. `pin_clear` forgets the host's pin only: the package pin holds again.
- When two pins.d files hold the same uri, a refusal wins; otherwise the file last in name order wins. Two lines of
  one file follow the same rule, the later line in place of the later file.
- A line outside the grammar, or longer than a pin line can be, is skipped and named on stderr; the rest of the file
  is read. A file that cannot be read is named on stderr and skipped. A directory that is missing or empty holds no
  pins and is no error.

What cannot be pinned:

<!-- BEGIN GENERATED protocol:pin-limits -->
- a path is pinned percent-encoded (%XX): ',', '=', whitespace, '%', a quote, a backslash and a control byte are escaped, so any file name is one word; a path holding one of them as it is, or a stray %, is refused by pin_set as a token outside its grammar.
- a pin_set line is at most line_max, 4096 bytes, the protocol socket's buffer; a longer one is refused as outside the grammar.
- a manifest that uses @base makes add answer OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP (-509): the daemon does not resolve it, so it cannot know the file the host would load. A file the manifest names by a percent-encoded IRI is pinned as written, one word, and opened decoded; a name with a stray % is refused the same way.
<!-- END GENERATED protocol:pin-limits -->

Pins are the controller's policy, like `policy_set`: not in the ledger, gone with the daemon, set again by a controller
that reconnects. A replayed `add` is checked again, so code swapped while a worker was down is refused on respawn:
the daemon emits `instance_replay_refused <instance> <code>` with the refusal's own code (the pin's, or the worker's
when it refuses the replayed `pin_expect` or `add`), writes `PHD_ERR_REPLAY`, the step and that code to stderr, and
the worker does not hold that instance until a later replay passes. The hashing and the layout serialisation are plugin-db's `<plugin-db/pin.h>`, for the hosts that check a layout.

The running history
-------------------

The daemon keeps what each plugin did on this machine, per plugin, per binary and per host class: the file named by
`history_file`, else `$XDG_STATE_HOME/plugin-hostd/history`, else `$HOME/.local/state/plugin-hostd/history`. It is
local: it holds URIs, digests and counters, no audio, no path, no user, session or preset name, the daemon sends it
nowhere and no verb writes it from outside; `history_clear <uri | all>` deletes it. Only the daemon writes it, mode
0600 in a directory of mode 0700, to a temporary file that is renamed over it, at most once per `history_save_s` and
at quit. `history_window_s` 0 keeps none.

The first line is `# plugin-hostd history/1`, then one line per key, `history <uri> <binary digest> <host class>
key=value ...`. The binary digest is the digest of the plugin's library, as its pin holds it (plugin-db's: elf-load/1 of
an ELF file): the first file of the pin that is not a bundle's Turtle. So a plugin with no pin has no history and
another library starts a record of its own, the old one kept and not read; another Turtle beside the same library does
not. The host class is `arch/cores/clock` as the probe writes it (`x86_64/5-8/2.5-3.5GHz`), or the `host_class` setting.
The keys are the words of `PLUGIN_HOSTD_HISTORY_KEYS` in
[the domain plugin-hostd/history](../contract.d/plugin-hostd/history/history.json): `first`, `last`, `windows_solo`,
`windows_grouped`, `cpu_p95_solo`, `cpu_max_solo`, `pss_mb_solo`, `xrun_windows_solo`, `xrun_windows_grouped`,
`crashes_solo`, `crashes_grouped`, `restarts_grouped`, `quarantines`, `last_crash`, `last_crash_grouped`.

A window is `history_window_s` seconds of one worker: its utime plus stime from `/proc/<pid>/stat` as percent of one
core, and the `Pss` of its `smaps_rollup`. A worker of its own gives a window to the plugin it holds; a worker of two
or more gives one to each member, counted in `windows_grouped` and nowhere else, because a group's CPU cannot be split
among its members. `cpu_p95_solo` is an estimate that needs no list of windows: each window above it moves it up
by 0.95 of 2 percent of itself and each one not above moves it down by 0.05 of that. A window in which the members of
the worker changed is dropped, and a worker that died is counted if it had been up for half the window. A crash is
counted when the daemon names a culprit (`crashes_solo` in a worker of its own, `crashes_grouped` in a group), the
members that went down with it and were not the culprit get `restarts_grouped`, and a quarantine counts in
`quarantines`. A worker writes `xruns <count>` on its feedback port, the JACK xruns it has counted since it started,
when the count changes. The daemon takes the first count of a process as its baseline, never as xruns of the window it
arrives in, and at the close of a window adds one to `xrun_windows_solo` or `xrun_windows_grouped` of every member of
the worker when the count rose in it, however many xruns it rose by. A worker that wrote no count counted none; a
restarted worker counts from zero and its first count is a baseline again; a line that is not the word and one whole
number is not a count.

A line this version cannot read, or with a key it does not know, is kept as it is by every save and is not read. A file
that cannot be read, or whose first line is another version, is neither read nor overwritten: stderr says why, and
`history_get` answers `unavailable` until the file is repaired or removed.

`history_get <uri>` answers the record of the binary the pin holds now, on this host class, as one word: `digest=`,
`class=`, `crashed=1` when a crash is within 30 days, `raises_xruns=1` when the share of xrun windows in a group
exceeds the share alone by 5 points (from 30 windows in a group), and then every key. `-` is no record.

The planner reads that summary. A plugin the history marks `crashed`, or the daemon has quarantined, is left alone by
the next plan with the reason `history-crashed`; one marked `raises_xruns` with `history-xruns`. Both are judged after
the pin's rules (a history makes a plan more careful than the pin, never less) and before the cost. A plugin's cost is
the larger of its qualification record's and its `cpu_p95_solo` (percent of one core, from the windows it ran alone). A
plugin with no history is judged by its pin and its cost alone. With the history blocked or `history_window_s` 0 the plan
is the pins' and the costs', and every member with nothing harder to say says `history-unavailable`.

The planner also reads the edge before each member: whether it takes the output of the member before it. A chain is
one JACK client, one thread, its members in series, so its cost is the sum of theirs; a pool is one client per member,
which JACK runs side by side, so its cost is the largest of theirs. A member that takes no output of the one before it
is a sibling and is never chained to it. The edge comes from the plugin's descriptor (`descriptor_get`): a descriptor
with the instrument block (the instrument feature; an LV2 instrument that also declares an audio input is one), or with
no audio input of the `main` role, is a source. A plugin whose scan has not written its descriptor yet is planned in
series, as before the edge was read. In a plan a sibling starts a segment of its own and says `sibling` (the first
member excepted: nothing is before it); serial members after it join it, so an instrument heads the chain of its
effects. Under `auto`, an add of a sibling to a rack that no safety or performance reason keeps `own` goes to the
rack's pool, `pool:rack<rack>`, one client of its own in one worker beside the chain, and the reply's reasons say
`sibling`; its cost is never added to the chain's, so eight instruments are eight pooled clients and none spills `own`
for the chain's sum. A person's `place=chain` stands: a layer is a chain of siblings someone asked for. A plan is
always applied; no setting keeps it to an answer.

A plan is made again by the daemon, never in the middle of a cycle of a worker, when a member of it is quarantined or
its quarantine is cleared, and `history_regroup_s` seconds after a death that named no culprit and split a group, if no
member of the plan has died since: the segments that did not change keep their workers, a group that was split is
gathered, and the member the history marks goes alone. The new reasons come as a `plan_reason` event and in `plan_get`.

`estimate <rate> <quantum> <uri> [<uri> ...]` answers what a chain of those plugins would cost before any of them is
added: a chain editor asks it before an insert. It loads nothing and moves nothing. The figures come from the
qualification store (read through libplugin-qualification-db: the system store as root, else the user's; no directory of
record files, no fallback to one), the grid point at that rate and quantum: the latency is the measured frames, else the
declared ones, added up; the CPU is the cost median in nanoseconds per sample times the rate, added up, as percent of
one core's cycle. No per-worker overhead is added: none is measured. The RAM is the history's `pss_mb_solo` of each
member, in bytes, and `-` unless every member has one. The workers are the segments `plan` would make of the members, so
an isolated plugin counts a worker of its own, unless it is isolated for real-time faults only. A member with no figure
at that rate and quantum is counted and named by its position in the line, from 0, with `-533` (no record names it),
`-534` (no point of the grid at that rate and quantum with a cost and a latency) or `-535` (the uri names no plugin
installed here, which `plan` would place nowhere); the latency and the CPU add up only the others, so a client says "not
measured" for those members and never reads their figure as 0.

Four more words answer whether the chain fits in memory. `ram_used_bytes` is what the plugins running now hold, the Pss of
every worker, `-` when one cannot be read. `ram_added_bytes` is what the members would add, from the memory of the
qualification records at that rate and quantum: what instances of one plugin share is counted once in a segment, since a
segment is one process, and again in another segment, which loads it again. `ram_budget_bytes` is the host's `ram_budget_mb`,
`-` when none is set. `ram_unknown_count` is how many members have no figure: they add nothing to the sum and are not 0, and
when no member has one `ram_added_bytes` is `-`.

The last two words are the host's insert verdict on the last uri, the candidate, added to the chain the others make: a
verdict word and the reason word that gave it, the words of plugin-hostd-protocol's domain `estimate`
(`PHD_ESTIMATE_VERDICTS`, `PHD_ESTIMATE_REASONS`). The host judges; a chain editor shows the two words and computes no
verdict of its own. The first reason that holds, in this order, gives the verdict:

| what the host finds | verdict | reason |
|---|---|---|
| the candidate's code is `-535` | `refuse` | `unknown-plugin` |
| the candidate's code is `-533` | `not-measured` | `no-record` |
| the candidate's code is `-534` | `not-measured` | `no-cell` |
| the CPU figure (not the word the reply rounds it to: 60.004 is over) is over `PHD_ESTIMATE_CPU_CEILING` (60 percent, the domain estimate's scalar ESTIMATE_CPU_CEILING), the real-time admission ceiling of one core | `warn` | `cpu-over-budget` |
| a budget is set, and what is held now plus what the members add is over it | `warn` | `ram-over-budget` |
| another member has a code | `warn` | that code's word: `unknown-plugin`, `no-record` or `no-cell` |
| a member has no memory figure, or what is held now cannot be read | `warn` | `ram-unknown` |
| none of these | `recommend` | `within` |

A warning never refuses: the add judges the write as it always does.

```
estimate 48000 128 clap:/usr/lib64/clap/a.clap#org.example.a clap:/usr/lib64/clap/a.clap#org.example.b
resp 0 64 9.60 - 1 1 1:-534 0 104857600 2147483648 1 not-measured no-cell
```

What a worker must do
---------------------

- answer mod-host's protocol on `-n -p <port> -f <port>`, the feedback port opened by the daemon right after the
  command port;
<!-- BEGIN GENERATED protocol:worker-ready -->
- print a line ending `ready!` on stdout once its socket accepts;
<!-- END GENERATED protocol:worker-ready -->
- write, for `state_save <dir>`, files whose names begin `effect_<instance>` and read them back on
  `state_load <dir>`, skipping an instance with no file.

`mod-host` and `omx-clap-host` do.

Formats
-------

The daemon holds its plugin formats in one table, `src/formats.c`, and nothing else in the daemon, the protocol or the
pins names a format. A row says how a uri reaches the format (`prefix`, `strip_prefix`, `fallback`), which program serves
it (`worker`), where its plugins are searched and how a worker's world is narrowed to one plugin (`search`, `world_env`,
`narrow_world`), which files a pin holds (`pin_collect`) and which of them are text a learned pin follows (`pin_text`),
whether the worker checks the layout (`layout_check`), whether
a pinned plugin must run in a worker of its own (`pinned_own_only`) and who answers the instance verbs
(`native_instance_verbs`, else `param_info`). Adding a format is a row and its worker; `formats_register` refuses a row
with a capability missing and says which. a test registers a third format in the test and takes it through
`add`, `param_set`, `pin_set` and `remove`.

Who runs an LV2 plugin
----------------------

`lv2_worker` chooses the program that runs LV2 plugins: `omx-clap-host` (the default: the `clap_host` program, through its
LV2 adapter, a plugin it cannot run refused with a code) or `mod-host` (the `mod_host` program). It is the user's choice,
and the daemon never makes it for them: a plugin the chosen program refuses is answered with its code and is never
handed to the other. What our host cannot run is a defect to fix, not a reason to run something else. mod-host runs a
plugin only when one of these names it, and the packages only suggest it: without it the daemon says once at its start that
it is not installed, and an add that asks for it answers `-502` (`NO_BACKEND`). `lv2_worker_set <uri> <mod-host|omx-clap-host|->` overrides it for one plugin from then on, and `-` takes
the override back. The word `auto`, which ran a refused plugin on mod-host, is gone: the daemon does not start with it
and `lv2_worker_set` answers it `-902`. The two programs are two rows of the table, `lv2` and `lv2-clap`, so `policy_set`, `worker_env` and
`worker_list` name them like any format. The adapter row differs from the mod-host row in these ways, each held by a test:

| capability | `lv2` (mod-host) | `lv2-clap` (omx-clap-host) |
|---|---|---|
| `worker` | `mod_host` | `clap_host`, given the uri with its `lv2:` prefix |
| `native_instance_verbs` | no: the daemon answers `track_info`, `remote_pages`, `remote_page_get` and `param_info` | yes: the worker answers them from the plugin, and `track_info` is replayed to it after a respawn |
| `layout_check` | no | no: an LV2 pin holds the layout of the plugin's ports, not of the CLAP parameters the adapter presents, so `pin_expect` would refuse every pin `plugin-qualify` wrote |
| `narrow_world` | one bundle, narrowed: `LV2_PATH` holds a link to the plugin's bundle | the same: the adapter opens bundles through the LV2 world |
| `pinned_own_only` | yes: a pinned plugin is placed `own` | the same, for the same reason |

An adapter handles a subset of LV2. When it refuses a plugin, the worker answers the add `resp -102 <hosting code>`
(for instance `hosting.features.midi-in-fed-empty`, `hosting.features.missing`, `hosting.topology.wider-than-strip` or
`hosting.no-realisation`). The add then answers `-512` (`LV2_ADAPTER_REFUSED`) and the `lv2_adapter_refused` event
carries that code, read from the reply to that add and never from the worker's log, which a pool worker shares with
other plugins (`-` when the reply named none). Nothing is remembered: every add of the plugin asks the adapter again and
answers its own code, so a fixed adapter takes the plugin at once. No other host is given it.

Some plugins abort in instantiate: drumkv1, samplv1 and synthv1 do on mod-host, through Qt, when no display is set.
Such a plugin takes down only its own worker. The add answers `-102`, and an `instance_verb_dropped` event names the add
with its uri.

A plugin that no bundle of the worker's world holds is not a refusal: the worker answers `resp -101` with no code, and
the add answers that `-101`, with no event. An `omx-clap-host` that is not installed answers every LV2 add `-502`
(`NO_BACKEND`); mod-host is never started in its place.

