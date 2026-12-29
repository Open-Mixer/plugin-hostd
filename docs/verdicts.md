Which plugins run: the verdicts of the qualification store
==========================================================

plugin-hostd runs a plugin only once it knows two things about it: the files it loads (its pin) and how it may be
hosted (its verdict). Since plugin-hostd 0.23.0 both come from one place, the qualification store, the SQLite database
that plugin-qualify writes and that plugin-qualification-db ships and reads. There is no pin file any more and
nothing to configure: a default install reads the store and runs what qualified.

This page says what you see as an operator. The rules in full are in the [guide](guide.md#pins).

Where the verdict comes from
----------------------------

The daemon reads two layers of the store, through libplugin-qualification-db:

| layer | file |
| --- | --- |
| the base, the records we measured and ship (`plugin-qualification-db-base`) | `/usr/share/omx/qualification/qualification.sqlite` |
| what this machine measured, as a system service | `/var/lib/omx/qualification/qualification.sqlite` |
| what this machine measured, run as a user | `~/.local/share/omx/qualification/qualification.sqlite` |

A daemon run as root reads the system layer, otherwise the user's. On an `add` it hashes the files the plugin loads and
looks for a record of exactly those files. A record of other bytes (an upgraded plugin, a rebuilt one) is not its
record: the plugin is treated as never qualified until it is measured again.

The store is read again while the daemon runs, with no restart: when a check the daemon asked for has ended, before the
next `add` or plan, or at once on the command `pin_reload`. The daemon does not watch the store between them.

What each verdict does
----------------------

| the store says | what the daemon does | what you see |
| --- | --- | --- |
| `in-process` | the plugin may share a worker with others | `add` answers `resp 0`; the plugin plays |
| `isolated` | the plugin runs alone, in a worker of its own | `add` answers `resp 0`; `worker_list` shows a worker for it alone |
| `isolated`, for real-time faults only | the plugin runs in the worker of its own chain, which no other chain joins; after a crash, alone | `add` answers `resp 0`; `worker_list` shows it with the plugins of its chain |
| `refused`, because the plugin crashed | nothing is loaded, until you accept the plugin | `resp -516 <reason>` |
| `refused`, for its cost, time, memory or anything else | the plugin runs alone, in a worker of its own, and the log says what its check found | `add` answers `resp 0`; the plugin plays. Under `pin_mode strict`: `resp -516 <reason>`, and nothing is loaded |
| nothing yet | no worker loads it; a quick check is asked for | `add` answers `resp 0`, the event `qualify_requested <uri>`; the insert passes audio through until the check ends, so an instrument is silent and has no ports; the log and `instance_info` (`no-verdict`) say so |

A plugin with no verdict is never loaded on a guess. The daemon writes a request into its qualify spool and says
`qualify_requested <uri>`. plugin-qualify's runner, `plugin-qualify-spool`, answers the request: it checks the plugin
on the cores the audio does not use, at idle priority, and writes the result into the store. The package
`plugin-qualification` starts the runner as a user service, `plugin-qualify-spool.service`. For a daemon that runs as
root, enable `plugin-qualify-spool-system.service`. The insert goes live, in the worker its verdict places it in, as
soon as the check has ended; a plugin the check refused goes live too, alone, unless it crashed the check: then the insert
stays bypassed. Your `pin_accept` makes it live, with or without a check.

When the check crashed, ran out of memory or timed out
-------------------------------------------------------

A quick check can end with no figures at all: the plugin crashed the probe, the probe reached its memory limit, or it
ran past its time budget. The check is then answered, not left waiting. The store records the files that were checked and
the reason, one of:

| reason | what happened |
| --- | --- |
| `probe.crashed` | the plugin crashed the probe (killed by a signal) |
| `probe.memory-limit` | the probe reached its memory limit |
| `probe.timeout` | the check ran past its budget |

A plugin that crashed is refused. One that reached a limit runs all the same, alone in a worker of its own, and the
daemon's log names the reason:

```
plugin-hostd: <uri>: its pin carries verdict=refused: a check of its files ended with no figures (probe.timeout); it runs all the same, alone in a worker of its own
```

The `add` of a plugin that crashed, and under `pin_mode strict` of any of the three, answers `-516` and names it:

```
resp -516 its pin carries verdict=refused: a check of its files ended with no figures (probe.crashed)
```

A plugin whose check ended with figures and failed names the code that decided it:

```
resp -516 its pin carries verdict=refused: rated unsuitable (hosting.stability.crashed)
```

These codes say that the plugin crashed: one whose last word is `crashed` (`probe.crashed`,
`hosting.stability.crashed-live-on-this-rig`), the signal that killed its host (`omx-clap-host.signal-SIGABRT`), and a
host that died with no signal seen (`omx-clap-host.died`, `omx-clap-host.died-on-add`). Three crashes alone in a worker
on this class of machine count as one too. A plugin may be rated well by its probe and still be refused by the run of it
alone in a worker; the code of that run then decides:

| the run alone says | the plugin |
|---|---|
| `isolated.crashed` | is refused, as any that crashed |
| `isolated.silent-output`, `isolated.non-finite-output`, `isolated.not-added` | runs, alone in a worker of its own |

```
resp -516 its pin carries verdict=refused: rated suitable, refused by its run alone (isolated.crashed)
```

A refusal whose cause cannot be read is refused as a crash is, since it may be one:

```
resp -516 its pin carries verdict=refused: why its record in the qualification store refuses it could not be read
```

The verdict covers those exact files, and no other bytes of the plugin. A later run of plugin-qualify that takes real
figures for the plugin replaces it.

To see what was refused on this machine, and why:

```sh
sudo sqlite3 -readonly /var/lib/omx/qualification/qualification.sqlite \
  'SELECT format, uri, reason, at FROM no_figures'
```

When the plugin crashed: the record that lets you verify it
----------------------------------------------------------

A plugin that crashed its check is `refused` (unsuitable), never "unknown": a crash is a defect found, whatever step
it happened in (plugin-qualify's overview, "A crash is a verdict"). One later run alone that went well does not change it: the
rating of the record stands over its run alone. Its record says where and
how, so that you, or the plugin's authors, can see it happen again:

| field | what it says |
| --- | --- |
| `crash_step` | the step it died in, a word of the probe's steps: `reactivate` (one instance activated again at another rate, as the CLAP spec allows), `rt-safety`, `note-sweep`, `cost`, ... |
| `crash_rate`, `crash_from_rate` | the rate it ran at, and the rate it was activated at just before: a crash after a reactivation names both |
| `crash_quantum` | the block size |
| `crash_signal` | the signal that killed it, `SIGSEGV`, `SIGABRT`, ... |
| `crash_reproducer` | one command line that replays the run as it was asked (rates in their order, block, blocks); copy it and run it |
| `crash_log_file`, `crash_log_sha256` | the probe's log kept beside the record, with the backtrace (the plugin's own frames by address, by name where it has symbols) |

The record also names the plugin's files and package (name, version, release, distro, arch), the versions of the
runner and the prober that measured it, and the machine (arch, family, cores, clock, kernel). A record that claims a
crash without its reproducer is refused by the store: there is no crash verdict you cannot check.

To read the crashes recorded on this machine:

```sh
sudo sqlite3 -readonly /var/lib/omx/qualification/qualification.sqlite \
  'SELECT p.uri, r.crash_step, r.crash_from_rate, r.crash_rate, r.crash_signal, r.crash_reproducer
     FROM record r JOIN plugin p ON p.plugin_id = r.plugin_id WHERE r.crash_step IS NOT NULL'
```

What it looked like for the plugin that forced the ruling, lsp-plugins 1.2.26's Sidechain Multiband Dynamics (CLAP),
measured on 2026-12-10:

```
in.lsp-plug.sc_mb_dyna_processor_stereo|cost|192000|44100|SIGSEGV|plugin-hostd-probe run --rates 44100,48000,96000,192000 --quantum 512 --blocks 512 --wall-s 120 --out repro.probe.json --log repro.stderr.log <the build's lsp-plugins.clap> in.lsp-plug.sc_mb_dyna_processor_stereo
```

It ran at 192000 Hz, was deactivated and activated again at 44100 Hz, and died of SIGSEGV in its first `process()`
there. Run the reproducer in an empty directory: `repro.probe.json` says `probe.crashed` at the same step and rates, and
`repro.stderr.log` holds the backtrace. lsp-plugins 1.2.37 fixes it and passes.

Accepting a refused plugin: `pin_accept`
----------------------------------------

A verdict is our advice, not a wall. Under the default `pin_mode first-use` a plugin that crashed its check, or that a file
of `pins.d` or your own `pin_set` refuses, answers `-516` until you say otherwise; any other the store refuses runs
without a word from you:

```
pin_accept <uri>     # resp 0
```

lets the plugin load, alone in a worker of its own, so that if it crashes it takes only itself down; the daemon
starts that worker again if it dies. The log says so:

```
plugin-hostd: <uri>: its pin carries verdict=refused; the user chose to load it, alone in a worker of its own
```

Your choice is kept in `pins.accepted` beside the pin store (`$XDG_STATE_HOME/plugin-hostd/`), survives a restart and
a new refusal written into the store, and covers the files you accepted: if the plugin's library changes, its `add`
answers `-509` until you accept it again. A new description beside the same library (an LV2 bundle's Turtle, which
`omx-complement-sync` may replace) needs no new choice. `pin_clear <uri>` takes the choice back.

`pin_accept` is also how you run a plugin that has no verdict yet, without waiting for its check. Under
`pin_mode strict` it is refused (`-902`): strict runs only what qualified.

What no longer exists
---------------------

- `/var/lib/omx/qualified.pins`, and the step of plugin-qualify-sync that wrote it. An old file left on disk is read by
  nothing.
- The `pin_file` setting. A settings file that still names it stops the daemon at start with
  `bad setting 'pin_file'`: remove the line.

The packages' own pins (`pins_dir`, `/usr/share/plugin-hostd/pins.d`) and a controller's `pin_set` stay as they were.
