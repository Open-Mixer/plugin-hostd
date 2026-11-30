#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# bench/chain-thread-pool.sh: a chain of a plugin that renders its voices as clap.thread-pool tasks and a plain one, its
# worker started with the CLAP thread pool or without it, per-block cost from PipeWire's profiler (plugin-hostd#355).
# A measurement, not a test. The script re-runs itself in a private user, net, pid and mount namespace and starts
# pipewire on a private runtime dir at RATE and QUANTUM (dummy driver), as tests/jack_e2e.sh does; nothing touches the
# PipeWire of the session that runs it. Synthetic load: run it on a build host, never on a console.
#
#   PLUGIN_HOSTD=<daemon> OMX_CLAP_HOST=<omx-clap-host> POOL_CLAP=<fake_pool.clap> GAIN_CLAP=<fake.clap> \
#   MODE=<label> POOL_WORD=cores|none OUT=<dir> [SECONDS=60] [RATE=48000] [QUANTUM=256] [CPUS=4-7] \
#   [FAKE_POOL_TASKS=16] [FAKE_POOL_VOICES=48] bench/chain-thread-pool.sh
#
# POOL_CLAP is omx-clap-core's tests/fake_pool.c (the tag of the omx-clap-host that runs) with bench/fake_pool_effect.patch
# applied, a stereo input beside its output, since a chain takes an effect and refuses a source as a member (resp -902):
#   git -C <omx-clap-core> show v0.36.0:tests/fake_pool.c > fake_pool.c && patch fake_pool.c < bench/fake_pool_effect.patch
#   cc -O2 -fPIC -shared -o fake_pool.clap fake_pool.c -lm -lpthread
# One summary line per run is printed and appended to $OUT/summary.txt (bench/chain_thread_pool.py says its fields);
# the profiler's log is $OUT/profiler-<MODE>.log. CHAIN_POOL_IN_BOX=1 skips the private namespace, for a container of its
# own (a rootless podman box cannot mount /proc in a new pid namespace): the PipeWire is still private, on its own
# runtime dir, and only what the script started is stopped.

set -u
here=$(cd "$(dirname "$0")" && pwd)
export FAKE_POOL_TASKS=${FAKE_POOL_TASKS:-16} FAKE_POOL_VOICES=${FAKE_POOL_VOICES:-48}
export RATE=${RATE:-48000} QUANTUM=${QUANTUM:-256}

if [ -z "${CHAIN_POOL_INSIDE:-}" ]; then
    for v in PLUGIN_HOSTD OMX_CLAP_HOST POOL_CLAP GAIN_CLAP MODE OUT; do
        [ -n "${!v:-}" ] || { echo "chain-thread-pool: $v is unset" >&2; exit 2; }
    done
    mkdir -p "$OUT"
    export OUT=$(readlink -f "$OUT") PLUGIN_HOSTD=$(readlink -f "$PLUGIN_HOSTD") OMX_CLAP_HOST=$(readlink -f "$OMX_CLAP_HOST")
    [ "${CHAIN_POOL_IN_BOX:-}" = 1 ] || exec env CHAIN_POOL_INSIDE=1 unshare --user --map-root-user --net --pid --fork --mount-proc "$0" "$@"
fi

runtime=$(mktemp -d /tmp/chain-thread-pool.XXXXXX)
export XDG_RUNTIME_DIR=$runtime PIPEWIRE_RUNTIME_DIR=$runtime PULSE_RUNTIME_PATH=$runtime/pulse
unset DBUS_SESSION_BUS_ADDRESS
pw=
cleanup() {
    if [ "${CHAIN_POOL_IN_BOX:-}" = 1 ]; then
        [ -z "$pw" ] || kill -TERM "$pw" 2>/dev/null
    else
        kill -TERM -- -1 2>/dev/null
    fi
    wait 2>/dev/null
    rm -rf "${runtime:?}"
}
trap cleanup EXIT
if [ "${CHAIN_POOL_IN_BOX:-}" != 1 ]; then
    [ "$$" = 1 ] || { echo "not pid 1 of a private pid namespace" >&2; exit 2; }
    ip link set lo up
fi
mkdir -p "$runtime/config/pipewire/pipewire.conf.d"
cat >"$runtime/config/pipewire/pipewire.conf.d/clock.conf" <<CONF
context.properties = {
    default.clock.rate = $RATE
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
# the clients take pipewire's own libjack, whatever libjack the system links by default (JACK2's would look for jackd)
pw-jack python3 "$here/chain_thread_pool.py"
