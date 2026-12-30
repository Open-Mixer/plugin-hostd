<!-- SPDX-License-Identifier: GPL-3.0-or-later
     Copyright (C) 2026 Pau Aliagas -->

Threat model
============

What it is and where it runs
----------------------------

plugin-hostd is a supervisor. It speaks mod-host's line protocol on a TCP command port (default 5555) and a feedback
port (the command port plus one), and runs every plugin in a worker process it starts: `omx-clap-host` for CLAP and,
by default, LV2, or `mod-host` when `lv2_worker mod-host` is set. The daemon itself never `dlopen`s plugin code; audio
and MIDI never pass through it, every worker is a JACK client (`README.md`, `doc/plugin-hostd.1`).

- Sockets: IPv4 TCP, both ports bound to `bind_address`, default `127.0.0.1` (`src/main.c`, `src/relay.c`,
  `src/conf.c`). One controller is served at a time. Workers listen on ephemeral ports on `127.0.0.1` (`proc_spawn` in
  `src/proc.c`).
- Who is served: on a loopback `bind_address` the daemon's own user, root and the users of `client_users`, none by
  default. `socket_accept` of plugin-hostd-protocol asks the kernel (`sock_diag`) which user made the other end's socket
  and closes any other connection before a byte is read, and one the kernel does not tell of; the journal says so once
  per user. omx-clap-host accepts by the same function. mod-host has an accept of its own that asks nobody: its port is
  open to every local user from its start until the daemon has connected, some milliseconds, and takes one controller.
  On an address that is not loopback nobody is refused.
- User: whatever user starts it. The packages install two systemd units (`packaging/systemd/`) and create no service
  user. The daemon of a session's PipeWire runs as the session's user. The daemon of the machine's JACK service runs as
  root, as that service does by default, with its directories under `/var/lib/omx/...`: it serves root and the users of
  `client_users`, and each of those can have it load plugin code as root. Where the JACK service has a `User=`, give
  the daemon's the same (`man plugin-hostd`, SERVICES).
- Threads: the command loop, the relay thread (`src/relay.c`) and the writer thread (`src/writer.c`). The daemon sets
  no real-time priority; it only sets CPU affinity (`src/supervisor.c`, `src/proc.c`). A worker's audio thread gets
  its priority from the JACK client library.
- Isolation: one process per plugin, per pool or per chain, so a crash takes down its worker only. Workers run as
  the daemon's user with its environment, with `PR_SET_PDEATHSIG`. Before the exec (`proc_confine` in `src/proc.c`)
  each worker, the descriptor scan (`plugin-hostd-probe describe|panel`, a child of its own, `src/descriptors.c`), and
  each program of the descriptions store's ask (`plugin-qualify-sync --plugin`, `omx-panel describe --store`, the LV2
  generators with `--only`: children of their own at nice 19, `SCHED_IDLE` and the idle I/O class, `src/descriptions.c`;
  the plugin measured there keeps that scheduler, a daemon of root's too: the probe takes a real-time priority only with
  `--quiet-machine`),
  gets `PR_SET_NO_NEW_PRIVS`, a stdin of `/dev/null`, closes every descriptor past 0, 1 and 2 (so no plugin holds
  the command socket, a controller's, another worker's or the daemon's own stdin), and a seccomp filter that answers `EPERM` to `ptrace`,
  `process_vm_readv`/`writev`, `mount`, `umount2`, `pivot_root`, `kexec_*`, module loading, `reboot`, `swapon`/`swapoff`,
  `acct`, `open_by_handle_at`, `bpf`, `userfaultfd`, `iopl`/`ioperm`, and to any system call of another architecture.
  None of it touches scheduling, memory locking or the audio path. There is no namespace, cgroup or rlimit around a
  worker. A program of the ask is held by the daemon instead: one runs at a time, the kernel takes it first when memory
  runs out (`oom_score_adj` 1000), and past its limit of time or memory it is killed with every process it started
  (`src/proctree.c`; its memory is looked at once a second, so it may pass the limit for that long). Only `plugin-hostd-probe run` bounds its measured child (rlimits, memory cgroup, no new
  privileges, capabilities dropped; `src/probe.c`, `src/probe_cgroup.c`, `docs/guide.md`).

Inputs
------

| Input | Who can write it | Trusted? |
| --- | --- | --- |
| Commands on the command port (`add`, `pin_set`, `pin_accept`, `pin_clear`, `worker_env`, `preset_load/save`, ...) | the processes of the served users by default, any host once `bind_address` is widened | untrusted, authenticated by their user alone |
| Worker feedback lines (relayed to the controller) | the worker, which runs plugin code | untrusted |
| Plugin binaries (`.clap`, LV2 `.so`) | plugin author, packager, any user who can write the path named in `add` | untrusted code; run in a worker, never in the daemon |
| LV2 `manifest.ttl` and the files it names | plugin author / packager | untrusted; read by the daemon to collect pinned files |
| Descriptor and panel JSON from `plugin-hostd-probe` stdout | produced by scanning the plugin | partly plugin-derived; parsed by the daemon with cJSON |
| Preset files (`org.openmixer.preset`) named by `preset_load` / `preset_show` | whoever can write the path the controller names | untrusted; passed to the worker |
| Settings file (`-c`, `$PLUGIN_HOSTD_CONF`, `~/.config/plugin-hostd.conf`) | local user | trusted: `mod_host`, `clap_host` and `probe` name programs the daemon executes |
| The descriptions store (`panel.sqlite`: the base, the system layer, the user layer) | omx-panel's writers, a person's edits | read through `libomx-panel-db`, opened read-only; its groups name ports by symbol, and a symbol no port has is ignored |
| `PATH` | the daemon's environment | trusted: the ask runs `plugin-qualify-sync`, `omx-panel` and the LV2 generators found on it |
| Pin store, `<pin_store>.accepted`, history file | local user (and the daemon) | trusted |
| `pins_dir` (`/usr/share/plugin-hostd/pins.d/*.pins`) | packager | trusted as it is |
| Qualification store (read through libplugin-qualification-db, the system store as root, else the user's) | plugin-qualify, local user | trusted; opened read-only by the library, which refuses a store of another schema |
| Environment: `PATH`, `HOME`, `XDG_*`, `LV2_PATH`, `CLAP_PATH`, `OMX_DESCRIPTOR_DIR`, `DISPLAY`/`WAYLAND_DISPLAY` | local user | trusted; inherited by every worker |
| Audio and MIDI | any JACK client | never read by the daemon; reach the plugin inside its worker |

A loaded plugin is arbitrary code running as the daemon's user inside its worker. The code assumes nothing about it
beyond what a pin says: with `require_pins 1` (the default) the bytes it loads are the bytes that were hashed, and
with a `verdict=in-process` pin it may share a worker. A pin records which files were checked; it does not make a
plugin safe, and under `pin_mode first-use` (the default) the first `add` of a plugin inside the declared search path
records its pin without any qualification.

Trust boundary
--------------

The boundary is the command port. Whoever can connect to it can load a plugin from any path, set, accept and clear
pins (`pin_set`, `pin_accept`, `pin_clear`), and so run code as the daemon's user; there is no authentication, so the
default loopback bind is the only access control. Plugins, their bundles and what workers write back are on the far
side of the boundary. The settings file, the pin store and the environment are on the near side: they belong to the
user the daemon runs as.

What the code assumes and enforces
----------------------------------

- Command lines: at most `line_max`, 4096 bytes (`PHD_LINE_MAX`), read through a larger socket buffer (`SOCKET_MSG_BUFFER_SIZE` in
  `src/main.c`); words bounded by `PHD_LINE_WORDS_MAX` (`src/verbs.c`). A verb parsed by the daemon is checked against
  its declared arity; anything else is refused with `-902` or passed to the worker to refuse. Tagged (`@`) lines never
  reach a worker. The reply queue is capped (`OUTBOX_MAX` 256, `src/verbs.c`).
- Sessions: extensions granted by `hello` and monitors are reset when a controller disconnects (`session_reset` in
  `src/session.c`, `src/main.c`).
- Worker feedback: a line longer than 1 MiB (`LINE_LIMIT`, `src/relay.c`) is dropped and its buffer stays bounded.
- A controller that does not read: what its feedback socket does not take is kept up to a bound (`QUEUE_ROOM`,
  `src/relay.c`), then lines are dropped whole; no send to the feedback port waits, so such a client stops no worker and no
  respawn. A feedback connection closed before its turn is dropped, and while a client has none the daemon's own work goes on.
- Pins (`src/pins.c`): `pins_check` runs before any worker sees an `add`. Every file the format names must be held by
  the pin, and each pinned file is opened once, checked to be a regular file, and hashed on that descriptor
  (`hash_file`; plugin-db's digest: elf-load/1, the loaded segments, of an ELF file, file/1 of every other). What the
  elf-load/1 digest leaves out (section headers, sections that are not loaded, the build id) is never mapped, so the
  code a worker runs is all hashed; a pin of before (file/1 of an ELF file) holds only for the very file it was taken of. Missing pin: `-508`; changed, missing or unheld file: `-509`; `verdict=refused`: `-516` unless the
  user's `pin_accept`. While one `add` is answered a file is hashed once: a digest asked for again is the one taken in that
  `add` only when the descriptor's device, inode, size and change time are those it was taken of (`pins_fd_digest`), the
  rule below; no digest is kept from one `add` to the next. Pin paths are relative, without `..` or empty components, and percent-escaped (`path_valid`,
  `full_path`). A `pin_set` line that does not fit `line_max` is refused. The device, inode, size and change time of each
  hashed descriptor are kept; once the worker answers the `add` (and each replayed `add`), every pinned path must still
  be that file, unchanged, and the worker's `/proc/<pid>/maps` must map the plugin's binary as that very inode
  (`pins_loaded`). Otherwise the add answers `-509`, a `pin_changed` event is sent, and the worker, which ran what it
  loaded, is stopped; any other instance it held is replayed in a new one.
- First use (`record` in `src/pins.c`): a pin is learned only for files whose path as listed (`..` taken by its text,
  the file's own symbolic links not followed) is inside a directory of the format's declared search path (`clap_path`,
  or `lv2_path` with `lv2_extra`); anything else, a link placed outside the search path that points into it included,
  stays unpinned and its `add` answers `-508` before any worker sees it. Whoever can write into a declared directory
  still gets a first-use pin for what they put there, a link out of it included: the pin holds the digest of the file
  the link resolves to, the log names both paths, and a later change of that file is refused (`-509`).
- A learned pin that follows its plugin (`record` with the pin it had): a plugin of which only Turtle changed gets a new
  first-use pin without a question, under the same rule of the search path. What was code is judged by its bytes: every ELF
  file, by any name, and every file that is not named `.ttl` must have a digest the old pin holds, and the new pin is made of
  the digests that were compared. So whoever can write into a declared directory can change what a pinned LV2 plugin says
  of itself (its ports' names, ranges and groups, which of the pinned libraries it loads), never the code that runs. A pin
  with a verdict, a `pin_set` pin and every pin under `strict` holds the Turtle too.
- LV2 manifests (`src/lv2.c`): read only when a regular file of at most 4 MiB (`MANIFEST_MAX`); a name that climbs out
  of the bundle or is absolute is never matched by a pin; a manifest using `@base` is refused with `-509`.
- Pinned LV2 plugins get a worker of their own whose LV2 world is narrowed to the plugin's bundle (`src/lv2.c`,
  `src/supervisor.c`); this limits what the worker loads, not what the plugin can do.
- Settings: values longer than their field are refused; `bind_address` must parse as IPv4 (`src/conf.c`), and a
  name in `client_users` that is no user of the machine stops the daemon (`src/main.c`).
  `descriptor_dir` is created mode 0700 and an unwritable one stops the daemon (`-528`). Descriptor temp files are created
  `O_EXCL` mode 0600 (`src/descriptors.c`); the history file is mode 0600.
- Windows: `show_external_ui` is refused with `-902` when the daemon has neither `WAYLAND_DISPLAY` nor `DISPLAY`.

Not enforced:

- The worker opens the pinned files again, by path, after the daemon hashed them, and the check of what it loaded runs
  after its `add`: a swapped binary's load-time code (constructors, the CLAP entry's `init`) has already run in that
  worker by the time the worker is stopped. Loading from the descriptor the daemon hashed would close this, and needs
  the workers (omx-clap-host, mod-host) to take one. A swap inside a directory above the pin's root that is restored
  before the check is caught for the binary (by the mapping) but not for a file the worker reads without mapping it.
- `state_root` defaults to `$XDG_RUNTIME_DIR`, else `/tmp`. The daemon `mkdir`s `plugin-hostd/<pid>` there mode 0755
  without checking the result or the owner, and writes worker and scan logs with `O_TRUNC` and no `O_NOFOLLOW`
  (`proc_spawn` in `src/proc.c`, `src/supervisor.c`, `src/descriptors.c`).
- The probe's stdout is read into memory without a size cap before parsing (`src/descriptors.c`).
- mod-host's port accepts any local process until the daemon has connected; omx-clap-host's serves only the daemon's user
  and root (Who is served, above).
- One controller is served at a time and none is timed out: a client that stays connected, silent or without its feedback
  connection, keeps every other one waiting. The answers on the command port are sent whole before the next command is read,
  so a client that sends commands and reads no answer stops the daemon's own work too until it reads or closes.
- A worker still sees the daemon user's whole file system and network, and the filter is a denylist. Next steps that
  would need a measurement on each machine class before they ship: a mount namespace with the plugin paths and the
  JACK socket only, an allowlist filter, and an rlimit or cgroup on memory.
- With `require_pins 0` no file is checked at all.

Fuzz coverage
-------------

The harnesses are described in `fuzz/README.md` and run in CI on every push and pull request
(`.github/workflows/fuzz.yml`), under ASan and UBSan.

| Untrusted input | Harness |
| --- | --- |
| Commands on the command port | `fuzz/fuzz_command.c`: `verbs_receive` and the dispatcher in `src/verbs.c`, the pin line grammar in `src/pin_words.c` |
| Worker feedback lines | `fuzz/fuzz_reply.c`: the feedback reader of `src/relay.c` |

`fuzz_command` replaces everything below the dispatcher with `fuzz/recorder.c`, so the supervisor, the pin checks and
the format code are not driven by it.

Gaps (no fuzz target):

- LV2 Turtle reading in `src/lv2.c` (the hand-written scanner behind the pin's file list and the world narrowing).
- Pin file and pin store parsing beyond the `pin_set` grammar (`file_read`, `line_read` in `src/pins.c`).
- Descriptor and panel JSON from the probe (`src/descriptors.c`, `src/describe.c`) and qualification records
  (`src/qualcost.c`); these are parsed by cJSON, itself not fuzzed here.
- Preset files: no reader for them was found under `src/`; the path is passed to the worker, and their checks live
  there.
- CLAP descriptors are read by the worker and the scanner, not by the daemon; this tree does not fuzz them.
- The settings file (`src/conf.c`) and the history file (`src/history.c`).

Reporting
---------

Report a vulnerability privately through GitHub: the repository's Security tab, "Report a vulnerability".
The policy is the organisation's `SECURITY.md`.
