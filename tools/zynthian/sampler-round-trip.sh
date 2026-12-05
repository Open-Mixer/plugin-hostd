#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# sampler-round-trip.py in a PipeWire of its own: the script re-runs itself in a private user, net, pid and mount
# namespace (as omx-clap-core's tests/chain_instrument_e2e.sh does), so nothing of the caller's graph is touched or
# heard, and runs every sampler and placement named, one round trip each:
#
#   sampler-round-trip.sh <out dir> [<sampler>:<place> ...]      default sfizz:own sfizz:chain fluida:own fluida:chain
#
# SRT_GRAPH=jack: the graph is a JACK2 dummy server of the run's own (jackd -d dummy, SRT_RATE, default 48000, period
# SRT_PERIOD, default 256) instead of a PipeWire: the Zynthian Pi has JACK2 and no PipeWire. Stop the Pi's own jackd
# first: a JACK2 server in another PID namespace cannot see the outer server's processes and would take its shared
# memory for a dead server's. SRT_JACK_DRIVER=alsa:<device> (hw:CODEC on the Pi) runs that server on the sound card's
# clock instead of the dummy's (periods SRT_PERIODS, default 3); the takes are still read digitally, inside the graph.
#
# Instruments (pianoteq, zynaddsubfx) load no file: their round trip is their sound and their state (sampler-round-trip.py).
#
# SRT_HOSTD, SRT_CLAP_HOST, SRT_PROBE: the plugin-hostd, omx-clap-host and jack-instrument-probe to run (default: on
# PATH, and the probe built from jack-instrument-probe.c beside this script into <out>). Exit 1 when any row is FAIL;
# every row is in <out>/rows.tsv. Needs python3 with numpy, pipewire, pw-link, and the samplers' LV2 bundles installed
# (Fedora: lv2-sfizz-ui, fluida).
set -u
here=$(cd "$(dirname "$0")" && pwd)
if [ -z "${SRT_INSIDE:-}" ]; then
    [ $# -ge 1 ] || { echo "usage: $0 <out dir> [<sampler>:<place> ...]" >&2; exit 2; }
    SRT_INSIDE=1 exec unshare --user --map-root-user --net --pid --fork --mount-proc "$0" "$@"
fi
out=$(mkdir -p "$1" && cd "$1" && pwd)
shift
[ $# -gt 0 ] || set -- sfizz:own sfizz:chain fluida:own fluida:chain
runtime=$(mktemp -d /tmp/omx-sampler-rt.XXXXXX)
export XDG_RUNTIME_DIR=$runtime PIPEWIRE_RUNTIME_DIR=$runtime PULSE_RUNTIME_PATH=$runtime/pulse
unset DBUS_SESSION_BUS_ADDRESS
# shellcheck disable=SC2329 # the EXIT trap calls it
cleanup() { kill -TERM -- -1 2>/dev/null; wait 2>/dev/null; rm -rf "${runtime:?}"; }
trap cleanup EXIT
ip link set lo up
if [ "${SRT_GRAPH:-}" = jack ]; then
    export JACK_DEFAULT_SERVER=srt JACK_NO_AUDIO_RESERVATION=1
    driver=${SRT_JACK_DRIVER:-dummy}
    case $driver in
    dummy) drv=(-d dummy) ;;
    alsa:?*) drv=(-d alsa -d "${driver#alsa:}" -n "${SRT_PERIODS:-3}") ;;
    *) echo "SRT_JACK_DRIVER: dummy or alsa:<device>, not $driver" >&2; exit 2 ;;
    esac
    jackd --no-realtime -n srt "${drv[@]}" -r "${SRT_RATE:-48000}" -p "${SRT_PERIOD:-256}" >"$out/jackd.log" 2>&1 &
    for _ in $(seq 50); do jack_lsp >/dev/null 2>&1 && break; sleep 0.1; done
    jack_lsp >/dev/null 2>&1 || { echo "jackd did not come up" >&2; exit 2; }
else
    pipewire >"$out/pipewire.log" 2>&1 &
    for _ in $(seq 50); do [ -S "$runtime/pipewire-0" ] && break; sleep 0.1; done
    [ -S "$runtime/pipewire-0" ] || { echo "pipewire did not come up" >&2; exit 2; }
fi
probe=${SRT_PROBE:-$out/jack-instrument-probe}
if [ ! -x "$probe" ]; then
    # shellcheck disable=SC2046 # pkg-config's words are the compiler's arguments
    cc -O2 -Wall -Wextra -o "$probe" "$here/jack-instrument-probe.c" $(pkg-config --cflags --libs jack) -lm || exit 2
fi
python3 "$here/sampler-round-trip.py" --self-test || exit 1
rc=0
: >"$out/rows.tsv"
for job in "$@"; do
    sampler=${job%%:*} place=${job#*:}
    python3 "$here/sampler-round-trip.py" --out "$out/$sampler-$place" --sampler "$sampler" --place "$place" \
        --hostd "${SRT_HOSTD:-plugin-hostd}" --clap-host "${SRT_CLAP_HOST:-omx-clap-host}" \
        --probe "$probe" || rc=1
    cat "$out/$sampler-$place/rows.tsv" >>"$out/rows.tsv" 2>/dev/null || { echo "$sampler	$place	run	FAIL" >>"$out/rows.tsv"; rc=1; }
done
cat "$out/rows.tsv"
exit $rc
