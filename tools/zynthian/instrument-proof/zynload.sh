#!/bin/bash
# zynload.sh <snapshot.zss> <n hosted instances expected> [<shot.png>]: Zynthian restarted on that snapshot as its last
# state; waits for the instances' JACK clients, prints them, and takes a picture of the screen.
set -u
systemctl stop zynthian
cp "$1" /zynthian/zynthian-my-data/snapshots/last_state.zss
t0=$(date +%s)
systemctl start zynthian
for _ in $(seq 150); do
	n=$(jack_lsp 2>/dev/null | grep -E '^effect_[0-9]+:' | cut -d: -f1 | sort -u | wc -l)
	[ "$n" -ge "$2" ] && break
	sleep 1
done
sleep 12
echo "zynthian up with $n hosted instance(s) after $(($(date +%s) - t0)) s"
journalctl -u zynthian --since "@$t0" --no-pager -o cat | grep -E '^ERROR' | cut -c1-250 | head -5
jack_lsp -c | grep -A1 -E '^effect_[0-9]+:(midi_in|out_1|lv2_audio_out_1|midi_out|events_out)' | grep -v '^--'
[ -n "${3:-}" ] && DISPLAY=:0 XAUTHORITY=$(ls /tmp/serverauth.* | head -1) import -window root "$3" && echo "shot $3"
exit 0
