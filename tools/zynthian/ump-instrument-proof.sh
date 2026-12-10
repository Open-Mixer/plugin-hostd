#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# MIDI 2.0 into real instruments through plugin-hostd, at each rate, judged (#363): for every rate of RATES (default
# 48000 96000 192000) a private jackd with the dummy driver at 256 frames, then ump-instrument-proof.py (the UMP run
# and the MIDI 1.0 run of one scenario, each instrument's take measured) and ump-instrument-check.py over all of it.
#
#   ump-instrument-proof.sh <out dir> <name>=<pernote|midi1>=<add uri> [...]
#
# e.g. on a Zynthian:
#   ump-instrument-proof.sh /root/ump-out \
#     'surge=pernote=clap:/root/clap/SurgeXT.clap#org.surge-synth-team.surge-xt' \
#     'pianoteq=midi1=lv2:https://www.modartt.com/lv2/Pianoteq9'
#
# plugin-hostd and an omx-clap-host with --ump-input come from PATH; UMP_SEQ_SEND names omx-clap-host-tests'
# ump_seq_send (default its installed place); LV2_PATH reaches the worker. The sequencer is the machine's: /dev/snd/seq on
# a kernel that takes UMP clients (6.5 or later), read and written by the caller. JACKD_REALTIME=1 runs the server
# realtime (a take it xruns in is refused as no measurement). jack-instrument-probe is built here
# from its source beside this file when it is missing. Exit 0 when every check passed.
set -u
set -o pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=${1:?out dir}
shift
[ $# -gt 0 ] || { echo "usage: $0 <out dir> <name>=<pernote|midi1>=<add uri> ..." >&2; exit 2; }
plugins=() kinds=()
for spec in "$@"; do
    name=${spec%%=*}
    rest=${spec#*=}
    kind=${rest%%=*}
    uri=${rest#*=}
    case $kind in pernote | midi1) ;; *) echo "$spec: the kind is pernote or midi1" >&2; exit 2 ;; esac
    plugins+=(--plugin "$name=$uri")
    kinds+=("$name=$kind")
done
[ -c /dev/snd/seq ] && [ -r /dev/snd/seq ] && [ -w /dev/snd/seq ] || { echo "NOT RUN: /dev/snd/seq is not this user's to open" >&2; exit 2; }
command -v jackd >/dev/null || { echo "NOT RUN: no jackd (jack2)" >&2; exit 2; }
omx-clap-host --help 2>&1 | grep -q -- --ump-input || { echo "NOT RUN: the omx-clap-host on PATH has no --ump-input" >&2; exit 2; }
probe=$here/jack-instrument-probe
[ -x "$probe" ] || cc -O2 -o "$probe" "$here/jack-instrument-probe.c" -ljack -lm || exit 2
export INSTRUMENT_PROBE=$probe JACK_NO_AUDIO_RESERVATION=1
rm -rf "$out"
mkdir -p "$out"
jpid=
trap '[ -n "$jpid" ] && kill "$jpid" 2>/dev/null; wait 2>/dev/null' EXIT
for rate in ${RATES:-48000 96000 192000}; do
    export JACK_DEFAULT_SERVER=ump-proof-$rate-$$
    # JACKD_REALTIME=1: the server's realtime scheduling (Zynthian's own), for a machine whose load would make it xrun
    rt=-r
    [ -n "${JACKD_REALTIME:-}" ] && rt="-R -P 70"
    # shellcheck disable=SC2086
    jackd $rt -n "$JACK_DEFAULT_SERVER" -d dummy -r "$rate" -p 256 >"$out/jackd-$rate.log" 2>&1 &
    jpid=$!
    sleep 2
    python3 -I "$here/ump-instrument-proof.py" --out "$out" --rate "$rate" "${plugins[@]}" 2>&1 | grep -v '^instrument-proof'
    rc=${PIPESTATUS[0]}
    kill "$jpid" 2>/dev/null
    wait "$jpid" 2>/dev/null
    jpid=
    [ "$rc" -eq 0 ] || { echo "FAIL the proof at $rate Hz stopped (rc $rc)"; exit 1; }
done
python3 -I "$here/ump-instrument-check.py" "$out/windows.tsv" "${kinds[@]}"
