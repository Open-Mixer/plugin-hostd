#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# an add whose pin comes from a records base OLDER than the store's reader starts a worker and a JACK client
# (plugin-hostd#373, plugin-qualification-db#122): on the Zynthian Pi, records 0.1.4 left the base at user_version 2
# under reader 0.1.7, which reads 4. The store was refused, no plugin had a verdict, and under first-use every add answered
# its id and went bypassed (R-112): no worker, no JACK client, and Zynthian's add failed. Here the store is that base, one
# record of fake.clap at its whole-file (file/1) digest with its layout pin and an omx-clap-host verdict of suitable, and
# the daemon runs first-use with require_pins 1, as the Pi's settings do. Exit 0 only when the add is placed in a worker
# that comes up, its JACK client is in the graph, the plugin processes, and the base file is byte for byte as it was.
#
# The script re-runs itself in a private user, net, pid and mount namespace with its own /proc and starts pipewire on a
# private runtime dir, as hostd_pin_e2e.sh does; nothing here touches the PipeWire of the session that runs it.
#
# PLUGIN_HOSTD:        the daemon's test build (required: it reads the store PLUGIN_HOSTD_TEST_QUALIFICATION_STORE names)
# OMX_CLAP_HOST:       the worker (default the installed omx-clap-host)
# OMX_CLAP_HOST_TESTS: the fixtures (default /usr/libexec/omx-clap-host/tests)
# JACK_E2E_PORT:       the daemon's socket port (default 5570); the feedback port is the next one
# PHD_*, OMX_*:        what plugin-hostd-protocol's headers declare, read from them by make test-clap-host-store

set -u

lib=$(cd "$(dirname "$0")/../lib" && pwd)
. "$lib/protocol.sh"
tests=$(cd "$(dirname "$0")/.." && pwd)
here=${OMX_CLAP_HOST_TESTS:-/usr/libexec/omx-clap-host/tests}
daemon=${PLUGIN_HOSTD:-}
host=${OMX_CLAP_HOST:-$(command -v omx-clap-host)}
port=${JACK_E2E_PORT:-5570}
fbport=$((port + 1))
layout_pin=$here/clap_layout_pin
id=org.omx-clap-host.test.passthrough

: "${PHD_READY_LINE:?}" "${PHD_PIN_MODE_FIRST_USE:?}" "${OMX_VERB_WORKER_LIST:?}"

if [ -z "${JACK_E2E_INSIDE:-}" ]; then
    for f in "$daemon" "$host" "$here/fake.clap" "$layout_pin"; do
        [ -e "$f" ] || { echo "missing '$f'" >&2; exit 2; }
    done
    JACK_E2E_INSIDE=1 PLUGIN_HOSTD=$(readlink -f "$daemon") OMX_CLAP_HOST=$(readlink -f "$host") JACK_E2E_PORT=$port \
        OMX_CLAP_HOST_TESTS=$(readlink -f "$here") exec unshare --user --map-root-user --net --pid --fork --mount-proc "$0" "$@"
fi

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

runtime=$(mktemp -d /tmp/omx-clap-host-store-e2e.XXXXXX)
export XDG_RUNTIME_DIR=$runtime PIPEWIRE_RUNTIME_DIR=$runtime PULSE_RUNTIME_PATH=$runtime/pulse
# the daemon's sound server is this script's own (tests/harness.py, private_server)
export PLUGIN_HOSTD_TEST_SERVER=$runtime
unset DBUS_SESSION_BUS_ADDRESS FAKE_LAYOUT_DEFAULT
pids=()
cleanup() {
    exec 3>&- 4>&- 2>/dev/null
    for p in "${pids[@]}"; do kill "$p" 2>/dev/null; done
    kill -TERM -- -1 2>/dev/null
    wait 2>/dev/null
    rm -rf "${runtime:?}"
}
trap cleanup EXIT
[ "$$" = 1 ]; step $? "pid 1 of a private pid namespace"

ip link set lo up

pipewire >"$runtime/pw.log" 2>&1 &
pids+=($!)
for _ in $(seq 50); do [ -S "$runtime/pipewire-0" ] && break; sleep 0.1; done
[ -S "$runtime/pipewire-0" ] || { echo "pipewire did not come up" >&2; cat "$runtime/pw.log" >&2; exit 2; }
step 0 "private pipewire on $runtime"

# the plugin where both look for it by default: ~/.clap of this namespace's root, a tmpfs over /root in this private mount
# namespace. The daemon pins only what its search path holds, and the store's reader rehashes a record at 2 from its
# installed files (elf-load/1), searching the defaults; the machine's /root is never touched
mount -t tmpfs tmpfs /root && mkdir /root/.clap
step $? "a private /root with an empty ~/.clap"
export HOME=/root
cp "$here/fake.clap" /root/.clap/fake.clap
clap=/root/.clap/fake.clap
uri="clap:$clap#$id"
whole=$(sha256sum "$clap" | cut -d' ' -f1)
pin=$("$layout_pin" "$clap" "$id")
[ -n "$pin" ]; step $? "the layout pin of fake.clap: $pin"

# the records base at 2: one record of these very files, at their whole-file digest, the verdict suitable
store=$runtime/qualification.sqlite
# (the reader's own writer of a real store, QUAL_FIXTURE_WRITER: plugin-qualification-db's CI runs this, plugin-hostd#26)
python3 "${QUAL_FIXTURE_WRITER:?the writer of a real store: plugin-qualification-db's CI runs this test}" \
    "$store" --pin "clap,$id,fake.clap,$whole,$pin,suitable" --records-at-2
[ "$(python3 -c 'import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute("PRAGMA user_version").fetchone()[0])' "$store")" = 2 ]
step $? "the store is a records base at user_version 2 with one record of fake.clap"
sum_before=$(sha256sum "$store" | cut -d' ' -f1)

cat >"$runtime/plugin-hostd.conf" <<EOF
mod_host $OMX_CLAP_HOST
clap_host $OMX_CLAP_HOST
state_root $runtime
descriptor_dir $runtime/descriptors
require_pins 1
pin_mode $PHD_PIN_MODE_FIRST_USE
pins_dir
pin_store $runtime/pins
probe $runtime/no-probe
EOF

PROTOCOL_TIMEOUT=10
logged() { grep -c -x "$id $1" "$runtime/fake.log"; }
in_graph() { timeout 10 pw-link -o 2>/dev/null | grep -q "^effect_$1:"; }

: >"$runtime/fake.log"
PLUGIN_HOSTD_TEST_QUALIFICATION_STORE=$store FAKE_LOG=$runtime/fake.log \
    "$PLUGIN_HOSTD" -n -p "$port" -f "$fbport" -c "$runtime/plugin-hostd.conf" >"$runtime/daemon.log" 2>&1 &
pids+=($!)
for _ in $(seq 50); do grep -q -x -F "$PHD_READY_LINE" "$runtime/daemon.log" && break; sleep 0.1; done
grep -q -x -F "$PHD_READY_LINE" "$runtime/daemon.log"
step $? "plugin-hostd ready on port $port, require_pins 1, pin_mode first-use"
exec 3<>"/dev/tcp/127.0.0.1/$port"
exec 4<>"/dev/tcp/127.0.0.1/$fbport"

! grep -q "qualification store is not read" "$runtime/daemon.log"
step $? "the store is read ($(grep -o 'qualification store is not read.*' "$runtime/daemon.log" | head -1))"

reply=$(send "add $uri 7")
[ "$reply" = "resp 7" ]; step $? "add $uri 7 -> $reply"
for _ in $(seq 50); do [ "$(logged process)" -ge 1 ] && break; sleep 0.1; done
workers=$(send "$OMX_VERB_WORKER_LIST")
case "$workers" in *":up:"*":7"*) up=0 ;; *) up=1 ;; esac
step $up "a worker holds instance 7 and is up: $workers"
in_graph 7; step $? "its JACK client effect_7 is in the graph"
[ "$(logged process)" -ge 1 ]; step $? "the plugin was activated and processes ($(logged activate) activate, $(logged process) process)"
[ "$(sha256sum "$store" | cut -d' ' -f1)" = "$sum_before" ]
step $? "the records base is byte for byte as it was, still at user_version 2"

echo "$failures failed"
[ "$failures" -eq 0 ]
