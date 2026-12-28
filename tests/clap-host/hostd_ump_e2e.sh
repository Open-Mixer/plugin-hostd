#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# MIDI 2.0 input on Zynthian's stack, through this daemon (plugin-hostd#363): jackd with the dummy driver under a server
# name of its own (the JACK Zynthian runs), plugin-hostd started with OMX_CLAP_UMP_INPUT=alsa in its environment and
# omx-clap-host its CLAP worker, which inherits it. Three instances of omx-clap-host-tests' fake_event_log.clap (the
# CLAP, MIDI and MIDI 2.0 dialects) are added through the daemon; note_input, asked of the daemon, names each one's port
# on the worker's ALSA sequencer client; ump_seq_send, a virtual UMP MIDI 2.0 device, plays nine packets into them; what
# each plugin was handed is read back by ump_log_check.py: a per-note pitch bend as TUNING of the right note id at its
# frame, 16-bit velocity and 32-bit values uncut, the MIDI dialect downgraded, MIDI 2.0 word for word.
#
# Needs /dev/snd/seq on a kernel whose sequencer takes UMP clients (6.5 or later), jackd (jack2), an omx-clap-host with
# --ump-input and the omx-clap-host-tests that carry the MIDI 2.0 fixtures. The sequencer is the machine's: the
# device and the worker's client are seen there while the test runs, and connect to nothing else.
#
# PLUGIN_HOSTD          the daemon
# OMX_CLAP_HOST         omx-clap-host (default the one on PATH)
# OMX_CLAP_HOST_TESTS   omx-clap-host-tests' directory (default /usr/libexec/omx-clap-host/tests)
# PHD_READY_LINE        the daemon's ready line (plugin-hostd-protocol/surface.h; the Makefile passes it)
# JACK2_LIBDIR          a directory put first on LD_LIBRARY_PATH holding links to jack2's libjack.so.0 and libjackserver.so.0 alone, where the default
#                       libjack is PipeWire's; never /usr/lib64 itself, which would put every installed library before the worker's own
# JACK_E2E_PORT         the command port (default 5576); the feedback port is the next one

set -u

lib=$(cd "$(dirname "$0")/../lib" && pwd)
. "$lib/protocol.sh"
here=${OMX_CLAP_HOST_TESTS:-/usr/libexec/omx-clap-host/tests}
daemon=${PLUGIN_HOSTD:-}
host=${OMX_CLAP_HOST:-$(command -v omx-clap-host)}
port=${JACK_E2E_PORT:-5576}
fbport=$((port + 1))
fixture=$here/fake_event_log.clap
sender=$here/ump_seq_send
check=$here/ump_log_check.py

: "${PHD_READY_LINE:?}"
for f in "$daemon" "$host" "$fixture" "$sender" "$check"; do
    [ -e "$f" ] || { echo "missing '$f' (omx-clap-host-tests with the MIDI 2.0 fixtures, plugin-hostd#363)" >&2; exit 2; }
done
"$host" --help 2>/dev/null | grep -q -- '--ump-input' || { echo "$host has no --ump-input (plugin-hostd#363)" >&2; exit 2; }
[ -c /dev/snd/seq ] || { echo "NOT RUN: no /dev/snd/seq" >&2; exit 2; }
command -v jackd >/dev/null || { echo "NOT RUN: no jackd (jack2)" >&2; exit 2; }

failures=0
step() {
    if [ "$1" -eq 0 ]; then
        echo "ok   $2"
    else
        echo "FAIL $2"
        failures=$((failures + 1))
        tail -5 "$runtime/daemon.log" 2>/dev/null | sed 's/^/     daemon: /'
    fi
}

runtime=$(mktemp -d /tmp/plugin-hostd-ump-e2e.XXXXXX)
server=phd-ump-e2e-$$
pids=()
cleanup() {
    exec 3>&- 4>&- 2>/dev/null
    for p in "${pids[@]}"; do kill "$p" 2>/dev/null; done
    wait 2>/dev/null
    rm -rf "${runtime:?}"
}
trap cleanup EXIT
export JACK_DEFAULT_SERVER=$server JACK_NO_AUDIO_RESERVATION=1 XDG_RUNTIME_DIR=$runtime
# the daemon's sound server is this script's own (tests/harness.py, private_server)
export PLUGIN_HOSTD_TEST_SERVER=$server
[ -n "${JACK2_LIBDIR:-}" ] && export LD_LIBRARY_PATH=$JACK2_LIBDIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
mkdir -p "$runtime/log"

jackd -r -n "$server" -d dummy -r 48000 -p 256 >"$runtime/jackd.log" 2>&1 &
pids+=($!)

# the fixture on the declared search path (~/.clap, HOME the run's own); pins are test-clap-host-pin's subject, not this
# one's
export HOME=$runtime
mkdir -p "$runtime/.clap"
cp "$fixture" "$runtime/.clap/fake_event_log.clap"
fixture=$runtime/.clap/fake_event_log.clap

cat >"$runtime/plugin-hostd.conf" <<EOF
clap_host $host
state_root $runtime
descriptor_dir $runtime/descriptors
probe $runtime/no-probe
require_pins 0
EOF

# the setting is the daemon's environment, which every worker it starts inherits (the unit's Environment= on a Zynthian)
OMX_CLAP_UMP_INPUT=alsa FAKE_EVENT_LOG=$runtime/log "$daemon" -n -p "$port" -f "$fbport" -c "$runtime/plugin-hostd.conf" \
    >"$runtime/daemon.log" 2>&1 &
pids+=($!)
for _ in $(seq 50); do grep -q -x -F "$PHD_READY_LINE" "$runtime/daemon.log" && break; sleep 0.1; done
grep -q -x -F "$PHD_READY_LINE" "$runtime/daemon.log"
step $? "plugin-hostd ready on port $port, OMX_CLAP_UMP_INPUT=alsa in its environment"
exec 3<>"/dev/tcp/127.0.0.1/$port"
# the daemon serves commands once its feedback port is connected too, as mod-host does
exec 4<>"/dev/tcp/127.0.0.1/$fbport"
PROTOCOL_TIMEOUT=10

n=0
for id in event-log event-log-midi event-log-midi2; do
    reply=
    # jackd may still be starting: the first add is asked again until it answers
    for _ in $(seq 30); do
        reply=$(send "add clap:$fixture#org.omx-clap-host.test.$id $n")
        [ "$reply" = "resp $n" ] && break
        sleep 0.2
    done
    [ "$reply" = "resp $n" ]; step $? "add $id as $n through the daemon ($reply)"
    n=$((n + 1))
done

addr=()
for n in 0 1 2; do
    reply=$(send "note_input $n")
    case $reply in
        "resp 0 alsa-seq:"[0-9]*:[0-9]*) addr[n]=${reply#resp 0 alsa-seq:}; step 0 "note_input $n, asked of the daemon, names the worker's sequencer port ($reply)" ;;
        *) step 1 "note_input $n, asked of the daemon, names the worker's sequencer port ($reply)" ;;
    esac
done
[ "${#addr[@]}" -eq 3 ] || { echo "FAIL no sequencer ports to play into"; exit 1; }

timeout 10 "$sender" "${addr[0]}" "${addr[1]}" "${addr[2]}"; step $? "the virtual UMP device played its sequence into the three ports"
sleep 0.3

for n in 0 1 2; do reply=$(send "remove $n"); [ "$reply" = "resp 0" ]; step $? "remove $n through the daemon ($reply)"; done
# the plugins write their logs as the worker destroys them
for _ in $(seq 30); do [ "$(ls "$runtime/log" | wc -l)" -ge 3 ] && break; sleep 0.1; done

# the device's schedule, in ms after its first packet, as frames at the server's 48 kHz; 8 frames of slack. The daemon
# relays no note_drops (a verb of omx-clap-host's own): the unmappable counts are omx-clap-core's test-jack-ump-alsa's
python3 -I "$check" "$runtime/log" 8 0,0,480,576,672,768,864,1440,1440 - - -
step $? "what each plugin was handed, value for value and frame for frame"

[ "$failures" -eq 0 ] && echo "hostd_ump_e2e: all passed" || echo "hostd_ump_e2e: $failures failure(s)"
[ "$failures" -eq 0 ]
