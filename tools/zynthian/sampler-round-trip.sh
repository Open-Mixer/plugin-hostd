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
pipewire >"$out/pipewire.log" 2>&1 &
for _ in $(seq 50); do [ -S "$runtime/pipewire-0" ] && break; sleep 0.1; done
[ -S "$runtime/pipewire-0" ] || { echo "pipewire did not come up" >&2; exit 2; }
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
