#!/bin/bash
# Leg B preparation, resumed after dh_shlibdeps refused Zynthian's own lilv in /usr/local (no package owns it):
# the remaining packages' dpkg-shlibdeps ignores missing info, the build goes on without a clean, then the
# recipe's own install step. Run detached; ends with "## DONE rc=<n>".
W=/root/ip2-2026-12-01
exec >>"$W/logs/31-legB-pipewire-resume.log" 2>&1
echo "# $(date -u +%FT%TZ) start"
export APT_CONFIG="$W/apt-nohook.conf" DEBIAN_FRONTEND=noninteractive
if apt-config dump | grep -i modgui; then echo "## DONE rc=90 (the hook is still configured)"; exit 90; fi
rc=0
cd /zynthian/zynthian-sw/pipewire-jack-build/pipewire-1.4.2 || { echo "## DONE rc=91"; exit 91; }
grep -q ignore-missing-info debian/rules ||
	sed -i 's/^\t\t--remaining-packages \\$/\t\t--remaining-packages --dpkg-shlibdeps-params=--ignore-missing-info \\/' debian/rules
grep -n -A3 "remaining-packages" debian/rules
DEB_BUILD_OPTIONS="nocheck nodoc parallel=$(nproc)" dpkg-buildpackage -b -uc -us -nc || rc=$?
if [ $rc = 0 ]; then
	cd ..
	debs=()
	for deb in ./*.deb; do
		pkg=$(dpkg-deb -f "$deb" Package)
		dpkg-query -W -f '${Status}' "$pkg" 2>/dev/null | grep -q "ok installed" && debs+=("$deb")
	done
	echo "installing: ${debs[*]}"
	apt-get install -y "${debs[@]}" || rc=$?
fi
dpkg-query -W -f '${Package} ${Version}\n' >"$W/logs/30-dpkg-after.txt"
/zynthian/zynthian-sys/sbin/zynthian_pipewire.sh jack-fix; echo "jack-fix rc=$?"
echo "# $(date -u +%FT%TZ) end"
echo "## DONE rc=$rc"
