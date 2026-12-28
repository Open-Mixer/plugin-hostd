plugin-hostd
============

plugin-hostd runs your LV2 and CLAP audio plugins, each in a worker process of its own, and
puts back any worker that dies. A plugin that crashes takes down its own worker and nothing
else. It speaks mod-host's socket protocol, same ports, same replies, so a mod-host controller
works unchanged; audio never passes through the daemon, every worker is a JACK client. It is for
anyone who runs plugins live on Linux, on a mixing console, a stage rig or a Raspberry Pi.

**New here? Read [How plugins are grouped](docs/groupings.md) first.** It draws what a worker, a chain, a plan and a
pool are, and how the benchmark compares them.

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

plugin-hostd-full ([its own repository](https://github.com/Open-Mixer/plugin-hostd-full), released last in each
wave) is the whole plugin host stack: the daemon, omx-clap-host, the OpenMixer plugins, plugin-qualify and
the qualification records of your machine's class, with omx-panel. On a machine with no screen, leave the panel out:
`sudo apt install --no-install-recommends plugin-hostd-full`, or
`sudo dnf install --setopt=install_weak_deps=False plugin-hostd-full`. `plugin-hostd omx-clap-host` alone is the
smallest install.

omx-clap-host runs both CLAP and LV2 plugins. A plugin it cannot run is refused with a code that says why, and is
never handed to another host. mod-host runs LV2 plugins only when you choose it (`lv2_worker mod-host`).

A sound server has one plugin-hostd, and every program on it uses that one. A second daemon on the same server does not
start: it says which process has the server and on which port, and ends with status 75. The server is the one a JACK client
started in the same place would open (`JACK_DEFAULT_SERVER`, or the PipeWire socket), so two servers have a daemon each.

Start
-----

The packages install it as a service of the sound server, and there is nothing to set:

- **PipeWire in your session.** The daemon starts with PipeWire, as you, at every login.
- **JACK as a service of the machine** (`jack2`, `jackd` or `jack`). The daemon starts after it, as root.

It comes back when it dies and follows its sound server through a restart. An install does not touch what is playing: the
daemon starts at your next login, or now with

    systemctl --user daemon-reload
    systemctl --user start plugin-hostd

Then drive it on port 5555 as you would mod-host: `add`, `param_set`, `connect`. Pin checking is on: a plugin with no
verdict runs once you say so, with `pin_accept`. `man plugin-hostd` has the options and, under SERVICES, how to change
the service.

Documentation
-------------

- <https://www.openmixer.org/projects/plugin-hostd>, and the documentation at <https://www.openmixer.org/docs>.
- In the source tree: how plugins are grouped into workers, drawn, in [docs/groupings.md](docs/groupings.md); how the
  daemon decides that grouping, the planner's spec, in [docs/planner.md](docs/planner.md); the whole
  guide, with the protocol, placement, grouping, pins and formats, in [docs/guide.md](docs/guide.md); using it from your own host in [docs/own-host.md](docs/own-host.md); which plugins run and why, the verdicts
  of the qualification store and `pin_accept`, in [docs/verdicts.md](docs/verdicts.md).

Building from source: see [BUILDING.md](BUILDING.md).

Licence
-------

GPL-3.0-or-later. See [COPYING](COPYING).
