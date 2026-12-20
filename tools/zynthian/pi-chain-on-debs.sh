#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# tools/zynthian/pi-chain-on-debs.sh [--dry-run] <debs-dir> -- <command...>
#
# The zynthian-chain job runs ON the Zynthian (the Raspberry Pi 5 at pi.0cs.lan, Debian trixie aarch64), in host mode on
# the runner labelled host-rpi (plugin-hostd#11). This script is what puts this run's debs there and takes them away:
#   1. the packages are checked by name against the channel the host's apt reads: one missing fails the job naming it
#      (no other distribution, no container to fall back on);
#   2. the versions installed NOW are recorded, unprivileged, into a state file (pkg=version, pkg=- for absent);
#   3. the restore trap is armed BEFORE the install, so a half-finished install is put back too;
#   4. the one privileged helper the ops lane ships installs the debs: $OMX_ZYNTHIAN_HELPER (default
#      `sudo -n /usr/local/sbin/omx-zynthian-debs`), the only command this job may run as root, with the verbs
#         install <state-file> <package-spec>...   (debs by path, channel packages by name)
#         restore <state-file>
#      it exits 75 when a bench holds the Pi's lock (/root/pi-busy): the job fails naming the bench, and never removes
#      the lock (the runner yields while a bench holds it; the lock is the bench's, not the job's);
#   5. the installed daemon is proved to be THIS run's: its version and the bytes of its binary are the deb's, an answer
#      only the new build gives, where a health check would answer for the old one too;
#   6. <command...> runs (the chain round trip), and then, on success, failure or a signal, the previous versions are
#      restored and read back. A restore that does not read back equal fails the job even when the command passed.
# --dry-run prints every helper call and runs none (the helper is not executed, nothing is recorded as installed).
set -uo pipefail

PKGS_CHANNEL=(omx-clap-host omx-clap-host-tests omx-plugins-clap omx-plugins-lv2 libplugin-hostd-protocol-dev pipewire-jack liblilv-0-0)
PKGS_RECORDED=(plugin-hostd plugin-hostd-contract "${PKGS_CHANNEL[@]}")
HELPER=${OMX_ZYNTHIAN_HELPER:-sudo -n /usr/local/sbin/omx-zynthian-debs}
DAEMON_BIN=${OMX_DAEMON_BIN:-/usr/bin/plugin-hostd}
DRY=0
if [ "${1:-}" = --dry-run ]; then DRY=1; shift; fi
DEBS=${1:?usage: pi-chain-on-debs.sh [--dry-run] <debs-dir> -- <command...>}; shift
[ "${1:-}" = -- ] && shift
[ "$#" -gt 0 ] || { echo "::error::no command to run between the install and the restore"; exit 2; }

STATE=$(mktemp "${TMPDIR:-/tmp}/pi-chain-state.XXXXXX")
ARMED=0

helper() {
  if [ "$DRY" = 1 ]; then echo "DRY-RUN helper: $*"; return 0; fi
  # shellcheck disable=SC2086
  $HELPER "$@"
}

versions() { # pkg=version, pkg=- when not installed
  local p v
  for p in "${PKGS_RECORDED[@]}"; do
    v=$(dpkg-query -W -f='${Version}' "$p" 2>/dev/null) || v=
    echo "$p=${v:--}"
  done
}

restore() {
  local rc=0
  trap - EXIT INT TERM HUP
  [ "$ARMED" = 1 ] || return 0
  ARMED=0
  echo "restoring the previous versions"
  helper restore "$STATE" || { echo "::error::the helper's restore failed: the Zynthian is NOT back on its previous versions"; rc=1; }
  if [ "$DRY" != 1 ] && [ "$rc" = 0 ]; then
    if ! diff <(sort "$STATE") <(versions | sort) >/dev/null; then
      echo "::error::after the restore the Zynthian differs from what it had before:"
      diff <(sort "$STATE") <(versions | sort) || true
      rc=1
    fi
  fi
  return "$rc"
}

finish() { # EXIT: the command's own status, unless the restore failed
  local cmd=$? r
  restore; r=$?
  rm -f "$STATE"
  [ "$cmd" != 0 ] && exit "$cmd"
  exit "$r"
}

# 1. every package named, from the channel the host reads
missing=0
for p in "${PKGS_CHANNEL[@]}"; do
  cand=$(apt-cache policy "$p" 2>/dev/null | sed -n 's/^  Candidate: //p')
  if [ -z "$cand" ] || [ "$cand" = "(none)" ]; then
    echo "::error::the Open-Mixer channel has no Debian package $p for trixie"; missing=1
  fi
done
[ "$missing" = 0 ] || exit 1
shopt -s nullglob
DAEMON_DEB=("$DEBS"/plugin-hostd_*.deb); CONTRACT_DEB=("$DEBS"/plugin-hostd-contract_*.deb)
[ "${#DAEMON_DEB[@]}" = 1 ] && [ "${#CONTRACT_DEB[@]}" = 1 ] || {
  echo "::error::$DEBS holds ${#DAEMON_DEB[@]} plugin-hostd and ${#CONTRACT_DEB[@]} plugin-hostd-contract debs, one of each wanted"; exit 1; }
test "$(dpkg --print-architecture)" = arm64 || { echo "::error::this host is $(dpkg --print-architecture), the Zynthian is arm64"; exit 1; }

# 2 and 3. record, then arm the restore before anything is installed
versions > "$STATE"
echo "previous versions:"; sed 's/^/  /' "$STATE"
trap finish EXIT
CHILD=
# a signal reaches the script while its command runs: the command is stopped and the EXIT trap restores
trap '[ -z "$CHILD" ] || kill "$CHILD" 2>/dev/null; exit 143' INT TERM HUP
ARMED=1

# 4. install
helper install "$STATE" "$(readlink -f "${DAEMON_DEB[0]}")" "$(readlink -f "${CONTRACT_DEB[0]}")" "${PKGS_CHANNEL[@]}"
rc=$?
if [ "$rc" = 75 ]; then
  echo "::error::a bench holds the Pi's lock: this job yields and leaves the lock alone"; exit 75
fi
[ "$rc" = 0 ] || { echo "::error::the helper's install failed (status $rc)"; exit "$rc"; }

# 5. THIS run's daemon, by version and by bytes
if [ "$DRY" != 1 ]; then
  built=$(dpkg-deb -f "${DAEMON_DEB[0]}" Version)
  have=$(dpkg-query -W -f='${Version}' plugin-hostd)
  [ "$have" = "$built" ] || { echo "::error::the installed plugin-hostd is $have, not this run's $built"; exit 1; }
  [ "$(sha256sum < "$DAEMON_BIN")" = "$(dpkg-deb --fsys-tarfile "${DAEMON_DEB[0]}" | tar -xOf - ./usr/bin/plugin-hostd | sha256sum)" ] || {
    echo "::error::$DAEMON_BIN is not the binary of this run's deb"; exit 1; }
fi

# 6. the command (in the background and waited for, so that a signal is handled at once), then the trap restores
"$@" &
CHILD=$!
wait "$CHILD"
