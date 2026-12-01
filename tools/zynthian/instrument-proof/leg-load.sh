#!/bin/bash
# The load series of one leg: each synth alone in a Zynthian chain, three single notes (onset delay) and 16 notes held
# for 20 s, at each rate/period of the list. $1 = output directory (A or B); $2.. = <rate>:<period>:<backend> where
# backend is "card" (the leg's own server on the audio interface, left as it is) or "dummy" (jackd's dummy backend:
# the card here is 48 kHz only). While the notes are held it writes the memory of the daemon, its workers and the UI.
E=/root/ip2-2026-12-01; cd $E/tool; L=$1; O=$E/$L; shift
P=/zynthian/venv/bin/python3
D=/etc/systemd/system/jack2.service.d/zz-ip2-proof.conf
run() { echo "## $*"; "$@" 2>&1 | cut -c1-170; }
mem() { # <file>: rss/pss kB, threads, cpu% of the daemon, each worker, the UI and jackd, sampled mid-hold
	{ for p in $(pgrep -x plugin-hostd) $(pgrep -P "$(pgrep -x plugin-hostd | head -1)") $(pgrep -f zynthian_main.py | head -1) $(pgrep -x jackd) $(pgrep -x pipewire) $(pgrep -f 'pianoteq/pianote[q] ' | head -1); do
		printf '%s pid %s rss_kb %s pss_kb %s threads %s cpu_pct %s\n' "$(cat /proc/$p/comm)" "$p" \
			"$(awk '/^Rss:/{print $2}' /proc/$p/smaps_rollup)" "$(awk '/^Pss:/{print $2}' /proc/$p/smaps_rollup)" \
			"$(awk '/^Threads:/{print $2}' /proc/$p/status)" "$(top -b -n 2 -d 3 -p $p | awk -v p=$p '$1==p{c=$9} END{print c}')"
	done; free -k | awk '/^Mem:/{print "host used_kb " $3 " available_kb " $7}'; uptime; } > "$1" 2>&1
}
one() { # <snapshot> <name> <tag> [<outs>]: outs default to the hosted instance's (effect_1000); Pianoteq has its own client
	n=1; [ -n "${4:-}" ] && n=0
	./zynload.sh $E/snap/$1.zss $n
	echo "real: card $(grep -h ^rate: /proc/asound/Dummy/pcm0p/sub0/hw_params /proc/asound/M2/pcm0p/sub0/hw_params 2>/dev/null | paste -sd\ ) ; graph $(PIPEWIRE_RUNTIME_DIR=/run/pipewire pw-top -b -n 2 2>/dev/null | awk '$1=="R" && $3>0{print $3"/"$4}' | tail -1)"
	outs=${4:-$(jack_lsp | grep -E '^effect_1000:.*out' | grep -v -E 'midi|events' | head -2 | paste -sd,)}
	if [ -z "$outs" ] || ! jack_lsp | grep -q -x "${outs%%,*}"; then echo "!! $2$3: the snapshot loaded without its synth (no ${outs:-effect_1000 outs}): row NOT measured"; FAILED=1; return; fi
	mkdir -p $O/load-$2
	( sleep 22; mem $O/load-$2/mem$3.txt ) &
	run $P zynprobe.py --scenario load --chan 1 --outs "$outs" --out $O/load-$2 --tag="$3" --voices 16 --hold 20
	wait; cut -c1-150 $O/load-$2/mem$3.txt
}
# SYNTHS="surge helm pianoteq" (default all): which rows to run. The quick-check spool is stopped for the run: its checks
# run at idle priority on cpu 0 but they would still be in the figures.
export XDG_RUNTIME_DIR=/run/user/0
systemctl --user stop plugin-qualify-spool 2>/dev/null; while pgrep -f 'plugin-qualify-syn[c] .*--plugin' >/dev/null; do sleep 2; done
for cfg in "$@"; do
	IFS=: read -r rate period backend <<<"$cfg"
	echo "# ---- $L $rate Hz / $period frames / $backend"
	if [ "$backend" = dummy ]; then
		if [ "$(/zynthian/zynthian-sys/sbin/zynthian_pipewire.sh status)" = pipewire ]; then
			# PipeWire takes its card, rate and period from JACKD_OPTIONS at each start: the ALSA Dummy card stands in
			printf '[Service]\nEnvironment="JACKD_OPTIONS=-P 70 -s -S -d alsa -d hw:Dummy -r %s -p %s -n 2"\n' "$rate" "$period" > $D
		else
			printf '[Service]\nExecStart=\nExecStart=/usr/bin/jackd -P 70 -s -S -d dummy -r %s -p %s -C 2 -P 2\n' "$rate" "$period" > $D
		fi
		systemctl daemon-reload; systemctl restart jack2; sleep 6
	fi
	run jack_samplerate; run jack_bufsize
	for syn in ${SYNTHS:-surge helm pianoteq}; do case $syn in
		surge) one surge-brass surge "-$rate-$period-$backend" ;;
		helm) one helm helm "-$rate-$period-$backend" ;;
		pianoteq) one pianoteq pianoteq "-$rate-$period-$backend" Pianoteq:out_1,Pianoteq:out_2 ;;
	esac; done
done
if [ -e $D ]; then rm -f $D; systemctl daemon-reload; systemctl restart jack2; sleep 6; echo "# jack2 back on the card: $(jack_samplerate) Hz"; fi
systemctl --user start plugin-qualify-spool 2>/dev/null
echo "## onsets"; $P onset.py $O/load-*/load-*.json
echo "## DONE${FAILED:+ WITH ROWS NOT MEASURED}"
