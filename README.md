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

A program that starts `jalv` can start `plugin-hostd-jalv` instead: the same options and commands, the same lines, with the
plugin in a worker process. It is a package of its own, `plugin-hostd-jalv`; `man plugin-hostd-jalv` has the details.

Start
-----

Start the daemon, with pin checking off for a first try (it says when both ports accept):

    echo 'require_pins 0' > plugin-hostd.conf
    plugin-hostd -n -p 5555 -c plugin-hostd.conf

Then drive it on port 5555 as you would mod-host: `add`, `param_set`, `connect`. `man plugin-hostd`
has the options.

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
