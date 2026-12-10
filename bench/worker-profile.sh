#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# bench/worker-profile.sh: the memory of every worker and plugin, and the wake-ups and CPU of every thread per audio
# block, of plugin-hostd running a scenario under one placement (plugin-hostd#377); bench/lib/worker_profile.py says what
# is measured. A measurement, not a test: it starts its own PipeWire on a private runtime dir (dummy driver) at RATE and
# QUANTUM, as bench/chain-thread-pool.sh did, and stops only what it started. Synthetic load: a build host, never a console.
#
#   PLUGIN_HOSTD=<daemon> OMX_CLAP_HOST=<omx-clap-host> CLAP_DIR=<dir> [LV2_DIR=<dir>] BIN=<dir holding chords> \
#   SCENARIO=strip16|strip96|grp16|zyn|tpool|zsnap|sb3|sfz1|sfz2same PLACE=own|chain|pool|auto OUT=<dir> \
#   [RATE=48000] [QUANTUM=128] [SECONDS=20] [SETTLE=4] [POOL_WORD=cores|none] [SFZ_DIR=<dir>] bench/worker-profile.sh
#
# CLAP_DIR holds the CLAPs a scenario names by that directory: omx-strip, omx-comp, omx-drive, omx-delay (omx-plugins),
# SurgeXT.clap (Surge XT.clap renamed: an add line is split at spaces), fake_pool.clap (bench/chain-thread-pool.sh says
# how it is built) and fake.clap; LV2_DIR the Pianoteq 9 bundle. The zyn scenario's other plugins are found in
# /usr/lib64/clap and /usr/lib64/lv2 (Fedora and audinux packages), and zynaddsubfx on the PATH. zsnap, sb3, sfz1 and sfz2same
# take sfizz and setBfree (lv2-sfizz-ui, lv2-setBfree-plugins) from /usr/lib64/lv2 and the .sfz files from SFZ_DIR, a copy
# of zynthian-data's soundfonts/sfz (bench/lib/worker_profile.py names the files). BIN holds bench/chords.c built:
#   cc -O2 -o chords bench/chords.c $(pkg-config --cflags --libs jack)
# Run it in a container of its own (rootless podman is fine): the PipeWire is private to its runtime dir.

set -u
here=$(cd "$(dirname "$0")" && pwd)
for v in PLUGIN_HOSTD OMX_CLAP_HOST CLAP_DIR BIN SCENARIO PLACE OUT; do
    [ -n "${!v:-}" ] || { echo "worker-profile: $v is unset" >&2; exit 2; }
done
export RATE=${RATE:-48000} QUANTUM=${QUANTUM:-128}
mkdir -p "$OUT"
OUT=$(readlink -f "$OUT")
export OUT

runtime=$(mktemp -d /tmp/worker-profile.XXXXXX)
export XDG_RUNTIME_DIR=$runtime PIPEWIRE_RUNTIME_DIR=$runtime PULSE_RUNTIME_PATH=$runtime/pulse
unset DBUS_SESSION_BUS_ADDRESS
pw=
cleanup() {
    [ -z "$pw" ] || kill -TERM "$pw" 2>/dev/null
    wait 2>/dev/null
    rm -rf "${runtime:?}"
}
trap cleanup EXIT
mkdir -p "$runtime/config/pipewire/pipewire.conf.d"
cat >"$runtime/config/pipewire/pipewire.conf.d/clock.conf" <<CONF
context.properties = {
    default.clock.rate = $RATE
    default.clock.allowed-rates = [ $RATE ]
    default.clock.quantum = $QUANTUM
    default.clock.min-quantum = $QUANTUM
    default.clock.max-quantum = $QUANTUM
    default.clock.force-quantum = $QUANTUM
}
context.objects = [ { factory = metadata args = { metadata.name = default } } ]
CONF
XDG_CONFIG_HOME=$runtime/config pipewire >"$runtime/pw.log" 2>&1 &
pw=$!
for _ in $(seq 50); do [ -S "$runtime/pipewire-0" ] && break; sleep 0.1; done
[ -S "$runtime/pipewire-0" ] || { echo "pipewire did not come up" >&2; cat "$runtime/pw.log" >&2; exit 2; }
pw-metadata -n settings 0 clock.force-rate "$RATE" >/dev/null
pw-metadata -n settings 0 clock.force-quantum "$QUANTUM" >/dev/null
# the clients take pipewire's own libjack, whatever libjack the system links by default
pw-jack python3 "$here/lib/worker_profile.py"
