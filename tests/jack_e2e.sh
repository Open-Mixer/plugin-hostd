#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# plugin-hostd with real workers over jack, in a PipeWire of its own: the script re-runs itself in a private
# user, net, pid and mount namespace with its own /proc, starts pipewire on a private runtime dir (no session
# manager: nodes, ports, links and the dummy driver are the daemon's own), then tests/jack_e2e.py drives the
# daemon and reads the graph back. Nothing here touches the PipeWire of the session that runs it.
#
# PLUGIN_HOSTD   the daemon (default ./plugin-hostd)
# OMX_CLAP_HOST  omx-clap-host, the CLAP worker (required)
# STRESS_CLAP    tests/stress.clap
# ORDER_CLAP     tests/order.clap, for jack_e2e.py
# PLUGIN_HOSTD_PROBE  the probe that scans a plugin before an auto add (default ./plugin-hostd-probe)
# MOD_HOST       mod-host, the LV2 worker; with LV2_DIR, LV2_URI, LV2_BUNDLE and LV2_PARAM (a stereo effect of the path, its bundle, a control) it adds the LV2 steps
# JACK_LEVELS    tests/jack_levels
# FAKE_COMPRESSOR_CLAP, JACK_METER_SOURCE  omx-clap-host's tests/fake_compressor.clap and tests/jack_meter_source: with
#                both, the meters test runs, output_set through the daemon's feedback port
# FAKE_CURVE_CLAP, CURVE_REPLY  omx-clap-host's tests/fake_curve.clap and the oracle tests/curve_reply.c: with both, the
#                curve_bind / curve_points test runs on real instances, held bit for bit to omx_curve_points
# JACK_SERVER    pipewire (default) or jackd: the jack server the private namespace runs, pipewire's own jack
#                implementation or JACK2's jackd (dummy backend) -- the one Zynthian runs
# JACK_E2E_PY    the test the namespace runs, a file of tests/ (default jack_e2e.py; lv2_adapter_e2e.py for the adapter)

set -u

export JACK_SERVER=${JACK_SERVER:-pipewire}
case "$JACK_SERVER" in
    pipewire|jackd) ;;
    *) echo "JACK_SERVER must be 'pipewire' or 'jackd' (got '$JACK_SERVER')" >&2; exit 2 ;;
esac

here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
export PLUGIN_HOSTD=${PLUGIN_HOSTD:-$root/plugin-hostd}
export STRESS_CLAP=${STRESS_CLAP:-$here/stress.clap}
export ORDER_CLAP=${ORDER_CLAP:-$here/order.clap}
export PLUGIN_HOSTD_PROBE=${PLUGIN_HOSTD_PROBE:-$root/plugin-hostd-probe}
export JACK_LEVELS=${JACK_LEVELS:-$here/jack_levels}

if [ -z "${JACK_E2E_INSIDE:-}" ]; then
    for f in "${OMX_CLAP_HOST:-}" "$PLUGIN_HOSTD" "$STRESS_CLAP" "$JACK_LEVELS"; do
        [ -e "$f" ] || { echo "missing '$f'" >&2; exit 2; }
    done
    # the fixtures belong to omx-clap-host-tests, named in the spec with no version (the build takes the published
    # package, owner ruling 2026-11-24; tests/no_pins.py holds it): a fixture that is named and absent stops the run and
    # says which and what is installed, never a test that is skipped
    have=$(rpm -q --qf '%{VERSION}' omx-clap-host-tests 2>/dev/null || dpkg-query -W -f='${Version}' omx-clap-host-tests 2>/dev/null || echo "not installed")
    for f in "${FAKE_CLAP:-}" "${FAKE_COMPRESSOR_CLAP:-}" "${JACK_METER_SOURCE:-}" "${FAKE_CURVE_CLAP:-}"; do
        [ -z "$f" ] || [ -e "$f" ] || {
            echo "missing fixture '$f': the published omx-clap-host-tests installs it, installed: $have" >&2
            exit 2
        }
    done
    export OMX_CLAP_HOST=$(readlink -f "$OMX_CLAP_HOST")
    exec env JACK_E2E_INSIDE=1 unshare --user --map-root-user --net --pid --fork --kill-child --mount-proc "$0" "$@"
fi

runtime=$(mktemp -d /tmp/plugin-hostd-e2e.XXXXXX)
export XDG_RUNTIME_DIR=$runtime PIPEWIRE_RUNTIME_DIR=$runtime PULSE_RUNTIME_PATH=$runtime/pulse
# the daemons of these tests are for the server started here (tests/harness.py, private_server)
export PLUGIN_HOSTD_TEST_SERVER=$runtime
unset DBUS_SESSION_BUS_ADDRESS
# pid 1 of the namespace: every process in it dies with this script, the trap only makes it orderly
cleanup() {
    kill -TERM -- -1 2>/dev/null
    wait 2>/dev/null
    rm -rf "${runtime:?}"
}
trap cleanup EXIT
[ "$$" = 1 ] || { echo "not pid 1 of a private pid namespace" >&2; exit 2; }
echo "ok   pid 1 of a private pid namespace"

ip link set lo up

case "$JACK_SERVER" in
pipewire)
    # the default metadata a session manager creates (WirePlumber), where JACK metadata lives: a hosted node's name
    mkdir -p "$runtime/config/pipewire/pipewire.conf.d"
    echo 'context.objects = [ { factory = metadata args = { metadata.name = default } } ]' \
        >"$runtime/config/pipewire/pipewire.conf.d/default-metadata.conf"
    XDG_CONFIG_HOME=$runtime/config pipewire >"$runtime/pw.log" 2>&1 &
    for _ in $(seq 50); do [ -S "$runtime/pipewire-0" ] && break; sleep 0.1; done
    [ -S "$runtime/pipewire-0" ] || { echo "pipewire did not come up" >&2; cat "$runtime/pw.log" >&2; exit 2; }
    pw-metadata -n settings 0 clock.force-rate 48000 >/dev/null
    echo "ok   private pipewire on $runtime"
    ;;
jackd)
    name=plugin-hostd-e2e
    jackd -n "$name" -d dummy -r 48000 -p 256 >"$runtime/jackd.log" 2>&1 &
    export JACK_DEFAULT_SERVER=$name
    for _ in $(seq 50); do jack_lsp >/dev/null 2>&1 && break; sleep 0.1; done
    jack_lsp >/dev/null 2>&1 || { echo "jackd did not come up" >&2; cat "$runtime/jackd.log" >&2; exit 2; }
    # the server is jackd: its dummy backend's own ports, not a session reached by some other name
    jack_lsp | grep -qx 'system:playback_1' || {
        echo "the server is not the private jackd (jack_lsp sees no system:playback_1 from its dummy backend)" >&2
        jack_lsp >&2
        exit 2
    }
    echo "ok   private jackd ($name) on $runtime"
    ;;
esac

python3 "$here/${JACK_E2E_PY:-jack_e2e.py}"
