#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# tools/zynthian/pi-chain-job.sh <zynthian-ui> <engine-patch> <workdir>
# What the zynthian-chain job runs on the Zynthian while this run's debs are installed (pi-chain-on-debs.sh runs it
# between the install and the restore): the channel's packages are what the round trip needs, libjack is PipeWire's, and
# the round trip passes with every sabotage red on its own check.
set -euo pipefail
ZUI=${1:?zynthian-ui checkout}; PATCH=${2:?engine patch}; WORK=${3:?work dir}

# the daemon names its verbs in plugin-hostd-protocol's JSON from 0.16.0
for json in /usr/share/plugin-hostd-protocol/plugin-hostd.json /usr/share/plugin-hostd/protocol.json; do
  [ ! -e "$json" ] || break
done
grep -q '"chain_get"' "$json" || { echo "::error::this run's plugin-hostd has no chain_get (#162)"; exit 1; }
delay=$(dpkg -L omx-plugins-lv2 | grep '/omx-delay\.lv2/manifest\.ttl$' || true)
for f in /usr/libexec/omx-clap-host/tests/fault-14.clap /usr/libexec/omx-clap-host/tests/jack_identity \
         /usr/lib/clap/omx-strip.clap /usr/lib/clap/omx-limiter.clap "$delay"; do
  test -n "$f" && test -e "$f" || { echo "::error::the channel's packages lack ${f:-omx-delay.lv2/manifest.ttl}"; exit 1; }
done
# libjack belongs to PipeWire, never to JACK2
for b in /usr/bin/omx-clap-host /usr/bin/plugin-hostd /usr/libexec/omx-clap-host/tests/jack_identity; do
  lib=$(ldd "$b" | sed -n 's/^\s*libjack\.so\.0 => \(\S*\) .*/\1/p')
  test -z "$lib" || dpkg -S "$(readlink -f "$lib")" | grep -q '^pipewire-jack:' || {
    echo "::error::$b loads $lib of $(dpkg -S "$(readlink -f "$lib")"), not PipeWire's libjack"; exit 1; }
done
ldconfig -p | grep -q 'liblilv-0\.so\.0 ' || { echo "::error::no liblilv-0.so.0 for omx-clap-host's LV2 adds"; exit 1; }

export PLUGIN_HOSTD=/usr/bin/plugin-hostd CLAP_HOST=/usr/bin/omx-clap-host
export JACK_IDENTITY=/usr/libexec/omx-clap-host/tests/jack_identity
export FAULT_CLAP_URI='clap:/usr/libexec/omx-clap-host/tests/fault-14.clap#org.openmixer.fault.14'
export CHAIN_FAULT_PARAM='param_set %d 0 0.95'
export SPIKE_ENGINE_PATCH=$PATCH
if ! unshare --user --map-root-user --net --pid --fork --mount-proc true; then
  echo "::error::the round trip did not run: this host refuses a private user and pid namespace with its own /proc"
  exit 1
fi
log="$WORK.log"
tools/zynthian/chain-e2e.sh --round-trip "$ZUI" "$WORK" 2>&1 | tee "$log"
grep -qx 'ROUND TRIP PASS: 0 failed' "$log" || { echo "the round trip did not pass"; exit 1; }
