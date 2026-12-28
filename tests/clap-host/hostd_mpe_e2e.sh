#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# MPE through the daemon (#460): the Zynthian path, plugin-hostd with omx-clap-host as its CLAP worker, under a private
# JACK2 server on the dummy driver (Zynthian runs jack2, never PipeWire). The worker runs omx-clap-core's one translation
# layer; what this proves is that an instrument the DAEMON hosts gets an MPE stream as the layer says, on the right
# notes, at 48, 96 and 192 kHz. jack_mpe_probe (omx-clap-host-tests) plays a lower zone of 15 (the MPE configuration
# message, as Zynthian's channel-ALL switch sends it), A3 on member channel 2 and F4 on member channel 3, bends them a
# semitone apart, then controller 74 on channel 2 and pressure on channel 3. The worker's note trace
# (OMX_CLAP_NOTE_TRACE, which the daemon's environment hands its workers) says what each plugin was handed:
#
#   1 synth-poly (CLAP dialect): TUNING -1.001953 on A3's note id, +1.001953 on F4's, BRIGHTNESS and PRESSURE 0.787402
#     on theirs: two ids, never the same
#   2 synth-midi (MIDI only, no MPE declared): the downgrade, both note ons and both bends on channel 1
#   3 synth-mpe (MIDI MPE declared): the zone raw, each member on its own channel
#   4 Surge XT (CLAP; MPE_SURGE, default /usr/lib64/clap/Surge_XT.clap, skipped when absent): the same expressions on the
#     right ids, and the two pitches it plays move apart, 220.00 -> 207.65 Hz and 349.23 -> 369.99 Hz (0.3 %)
#   5 Pianoteq 9 (LV2 through the adapter, when MPE_PIANOTEQ_LV2 names the directory holding its bundle): no MPE
#     declared, so the merged channel; its pitches only with MPE_PIANOTEQ_SOUNDS=1, a build known to play
#
# PLUGIN_HOSTD:        the daemon (required)
# OMX_CLAP_HOST:       the worker (default the installed omx-clap-host); it must carry the note trace and the MIDI
#                      downgrade (omx-clap#322)
# OMX_CLAP_HOST_TESTS: the fixtures and jack_mpe_probe (default /usr/libexec/omx-clap-host/tests)
# MPE_RATES:           default "48000 96000 192000"; JACK_E2E_PORT the daemon's port (default 5586)
# PHD_READY_LINE:      what plugin-hostd-protocol declares, read from its headers by make test-clap-host-mpe

set -u

lib=$(cd "$(dirname "$0")/../lib" && pwd)
. "$lib/protocol.sh"
here=${OMX_CLAP_HOST_TESTS:-/usr/libexec/omx-clap-host/tests}
daemon=${PLUGIN_HOSTD:-}
host=${OMX_CLAP_HOST:-$(command -v omx-clap-host)}
port=${JACK_E2E_PORT:-5586}
probe=$here/jack_mpe_probe
synth=$here/fake_synth.clap
surge=${MPE_SURGE:-/usr/lib64/clap/Surge_XT.clap}
surge_id=${MPE_SURGE_ID:-org.surge-synth-team.surge-xt}
pianoteq=${MPE_PIANOTEQ_LV2:-}
rates=${MPE_RATES:-48000 96000 192000}

: "${PHD_READY_LINE:?}"
for f in "$daemon" "$host" "$probe" "$synth"; do
    [ -e "$f" ] || { echo "missing '$f'" >&2; exit 2; }
done
command -v jackd >/dev/null || { echo "no jackd (JACK2): the Zynthian path runs on its dummy driver" >&2; exit 2; }

failures=0
step() {
    if [ "$1" -eq 0 ]; then
        echo "ok   $2"
    else
        echo "FAIL $2"
        failures=$((failures + 1))
        tail -3 "$runtime/daemon.log" 2>/dev/null | sed 's/^/     daemon: /'
    fi
}
near() { awk -v a="$1" -v b="$2" -v t="$3" 'BEGIN { d = a - b; if (d < 0) d = -d; exit !(d <= t) }'; }
rel() { awk -v a="$1" -v b="$2" -v t="$3" 'BEGIN { if (b == 0) exit 1; d = (a - b) / b; if (d < 0) d = -d; exit !(d <= t) }'; }
id_of() { awk -v i="$2" -v c="$3" -v k="$4" '$1 == i && $3 == "on" && $7 == c && $9 == k { id = $5 } END { print id }' "$1"; }
expr_of() { awk -v i="$2" -v n="$3" -v id="$4" '$1 == i && $3 == "expr" && $4 == n && $6 == id { v = $12 } END { print v }' "$1"; }
midi_has() { grep -q -E "^$2 [0-9]+ midi $3\$" "$1"; }

runtime=$(mktemp -d "${TMPDIR:-/tmp}/omx-hostd-mpe.XXXXXX")
export JACK_DEFAULT_SERVER=omx-hostd-mpe-$$ JACK_NO_AUDIO_RESERVATION=1
# the daemon's sound server is this script's own (tests/harness.py, private_server)
export PLUGIN_HOSTD_TEST_SERVER=$JACK_DEFAULT_SERVER
pids=()
cleanup() {
    exec 3>&- 4>&- 2>/dev/null
    for p in "${pids[@]}"; do kill "$p" 2>/dev/null; done
    wait 2>/dev/null
    rm -rf "${runtime:?}"
}
trap cleanup EXIT

member=$(awk 'BEGIN { printf "%.6f", 171 / 8192 * 48 }')
press=$(awk 'BEGIN { printf "%.6f", 100 / 127 }')

for rate in $rates; do
    echo "== $rate Hz"
    trace=$runtime/trace-$rate.log
    : >"$trace"
    jackd -r -d dummy -r "$rate" -p 256 >"$runtime/jackd-$rate.log" 2>&1 &
    jack_pid=$!
    for _ in $(seq 50); do jack_lsp >/dev/null 2>&1 && break; sleep 0.1; done
    jack_lsp | grep -qx 'system:playback_1'; step $? "$rate: a private jackd on the dummy driver ($JACK_DEFAULT_SERVER)"
    mkdir -p "$runtime/state-$rate"
    cat >"$runtime/plugin-hostd-$rate.conf" <<EOF
mod_host $host
clap_host $host
state_root $runtime/state-$rate
descriptor_dir $runtime/state-$rate/descriptors
require_pins 0
EOF
    # the fixtures' directory searched before the standard ones (CLAP's own rule): the daemon hands its workers that world
    CLAP_PATH=$here LV2_PATH=${pianoteq:-$runtime/none} OMX_CLAP_NOTE_TRACE=$trace \
        "$daemon" -n -p "$port" -f $((port + 1)) -c "$runtime/plugin-hostd-$rate.conf" >"$runtime/daemon.log" 2>&1 &
    daemon_pid=$!
    for _ in $(seq 100); do grep -q -x -F "$PHD_READY_LINE" "$runtime/daemon.log" && break; sleep 0.1; done
    grep -q -x -F "$PHD_READY_LINE" "$runtime/daemon.log"; step $? "$rate: plugin-hostd ready, omx-clap-host its CLAP worker, the trace in its environment"
    exec 3<>"/dev/tcp/127.0.0.1/$port"
    exec 4<>"/dev/tcp/127.0.0.1/$((port + 1))"   # the feedback port held open, as a controller holds it
    expect() { local r; r=$(protocol_send 3 60 "$1"); [ "$r" = "$2" ]; step $? "$rate: daemon: $1 -> $r"; }
    play() { timeout 30 "$probe" "$@" 2>>"$runtime/probe.log"; }
    flushed() { sleep 0.6; }
    wait_port() { for _ in $(seq 100); do jack_lsp | grep -qx "$1" && return 0; sleep 0.1; done; return 1; }

    # 1 the CLAP dialect through the daemon's worker
    expect "add clap:$synth#org.omx-clap-host.test.synth-poly 1" "resp 1"
    wait_port effect_1:midi_in; step $? "$rate: the daemon's worker registered effect_1:midi_in"
    line=$(play effect_1:midi_in effect_1:out_1 effect_1:out_2); flushed
    a=$(id_of "$trace" 1 1 57); b=$(id_of "$trace" 1 2 65)
    [ -n "$a" ] && [ -n "$b" ] && [ "$a" != "$b" ]; step $? "$rate synth-poly: two note ids ($a, $b) for A3 on channel 2 and F4 on channel 3"
    v=$(expr_of "$trace" 1 tuning "$a"); w=$(expr_of "$trace" 1 tuning "$b")
    near "${v:-9}" "-$member" 0.000001 && near "${w:-9}" "$member" 0.000001
    step $? "$rate synth-poly: TUNING $v on A3's id, $w on F4's"
    v=$(expr_of "$trace" 1 brightness "$a"); w=$(expr_of "$trace" 1 pressure "$b")
    near "${v:-9}" "$press" 0.000001 && near "${w:-9}" "$press" 0.000001
    step $? "$rate synth-poly: BRIGHTNESS $v on A3's id, PRESSURE $w on F4's"
    expect "remove 1" "resp 0"

    # 2 MIDI only: merged onto channel 1
    expect "add clap:$synth#org.omx-clap-host.test.synth-midi 2" "resp 2"
    wait_port effect_2:midi_in
    line=$(play effect_2:midi_in effect_2:out_1); flushed
    midi_has "$trace" 2 "90 39 64" && midi_has "$trace" 2 "90 41 64" && midi_has "$trace" 2 "e0 55 3e" && midi_has "$trace" 2 "e0 2b 41"
    step $? "$rate synth-midi: no MPE declared, both notes and both bends merged onto channel 1"
    expect "remove 2" "resp 0"

    # 3 MIDI MPE declared: raw
    expect "add clap:$synth#org.omx-clap-host.test.synth-mpe 3" "resp 3"
    wait_port effect_3:midi_in
    line=$(play effect_3:midi_in effect_3:out_1); flushed
    midi_has "$trace" 3 "91 39 64" && midi_has "$trace" 3 "92 41 64" && midi_has "$trace" 3 "e1 55 3e"
    step $? "$rate synth-mpe: MPE declared, the zone raw on channels 2 and 3"
    expect "remove 3" "resp 0"

    # 4 Surge XT
    if [ -e "$surge" ]; then
        expect "add clap:$surge#$surge_id 4" "resp 4"
        wait_port effect_4:out_2; sleep 1
        line=$(play effect_4:midi_in effect_4:out_1 effect_4:out_2); flushed
        echo "     probe: $line"
        read -r r a0 b0 a1 b1 lvl <<<"$line"
        a=$(id_of "$trace" 4 1 57); b=$(id_of "$trace" 4 2 65)
        v=$(expr_of "$trace" 4 tuning "$a"); w=$(expr_of "$trace" 4 tuning "$b")
        [ -n "$a" ] && [ "$a" != "$b" ] && near "${v:-9}" "-$member" 0.000001 && near "${w:-9}" "$member" 0.000001
        step $? "$rate Surge XT: TUNING $v on A3's id $a, $w on F4's id $b"
        rel "$a0" 220.00 0.003 && rel "$b0" 349.23 0.003 && rel "$a1" 207.65 0.003 && rel "$b1" 369.99 0.003 && [ "$r" = "$rate" ]
        step $? "$rate Surge XT: A3 $a0 -> $a1 Hz, F4 $b0 -> $b1 Hz, each bent on its own ($lvl RMS)"
        expect "remove 4" "resp 0"
    else
        echo "skip $rate Surge XT: no $surge"
    fi

    # 5 Pianoteq: the merged channel
    if [ -n "$pianoteq" ] && [ -d "$pianoteq" ]; then
        expect "add lv2:https://www.modartt.com/lv2/Pianoteq9 5" "resp 5"
        wait_port effect_5:midi_in; sleep 2
        line=$(play effect_5:midi_in effect_5:audio_out_1 effect_5:audio_out_2); flushed
        read -r r a0 b0 a1 b1 lvl <<<"$line"
        midi_has "$trace" 5 "90 39 64" && midi_has "$trace" 5 "90 41 64" && midi_has "$trace" 5 "e0 55 3e"
        step $? "$rate Pianoteq: no MPE declared, both notes and the bends on channel 1"
        if [ "${MPE_PIANOTEQ_SOUNDS:-0}" = 1 ]; then
            rel "$a0" 220.00 0.006 && rel "$b0" 349.23 0.006; step $? "$rate Pianoteq: both notes sound, $a0 and $b0 Hz"
        else
            echo "skip $rate Pianoteq's sound: MPE_PIANOTEQ_SOUNDS is not 1 ($lvl RMS)"
        fi
        expect "remove 5" "resp 0"
    fi

    exec 3>&- 4>&-
    kill "$daemon_pid" 2>/dev/null; wait "$daemon_pid" 2>/dev/null
    kill "$jack_pid" 2>/dev/null; wait "$jack_pid" 2>/dev/null
done

echo "hostd_mpe_e2e: $failures failure(s)"
[ "$failures" -eq 0 ]
