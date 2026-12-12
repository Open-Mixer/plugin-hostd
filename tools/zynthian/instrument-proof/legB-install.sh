#!/bin/bash
# Leg B preparation: PipeWire + the rebuilt pipewire-jack on the Pi, with the modgui apt hook left out.
# Run detached; ends with "## DONE rc=<n>".
W=/root/ip2-2026-12-01
exec >>"$W/logs/30-legB-pipewire-install.log" 2>&1
echo "# $(date -u +%FT%TZ) start"
dpkg-query -W -f '${Package} ${Version}\n' >"$W/logs/30-dpkg-before.txt"
rm -rf "$W/apt.conf.d-nohook"; cp -a /etc/apt/apt.conf.d "$W/apt.conf.d-nohook"
rm -f "$W/apt.conf.d-nohook/90omx-modgui-look" "$W/apt.conf.d-nohook/"*modgui*
echo "Dir::Etc::Parts \"$W/apt.conf.d-nohook\";" >"$W/apt-nohook.conf"
export APT_CONFIG="$W/apt-nohook.conf" DEBIAN_FRONTEND=noninteractive
if apt-config dump | grep -i modgui; then echo "## DONE rc=90 (the hook is still configured)"; exit 90; fi
echo "deb-src http://archive.raspberrypi.com/debian/ trixie main" >/etc/apt/sources.list.d/zz-ip2-raspi-src.list
rc=0
apt-get update || rc=$?
[ $rc = 0 ] && { apt-get install -y --no-install-recommends pipewire pipewire-jack wireplumber || rc=$?; }
[ $rc = 0 ] && { /zynthian/zynthian-sys/scripts/recipes/install_pipewire-jack.sh || rc=$?; }
dpkg-query -W -f '${Package} ${Version}\n' >"$W/logs/30-dpkg-after.txt"
/zynthian/zynthian-sys/sbin/zynthian_pipewire.sh jack-fix; echo "jack-fix rc=$?"
echo "# $(date -u +%FT%TZ) end"
echo "## DONE rc=$rc"
