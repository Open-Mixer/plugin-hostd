#!/bin/bash
# Leg B, all of it, under PipeWire: the two functional series, Pianoteq's, then the load series. Run detached.
# One log per part; logs/50-legB-run.log says where it is and ends with "## DONE".
E=/root/ip2-2026-12-01; cd $E/tool
P=/zynthian/venv/bin/python3
exec >>$E/logs/50-legB-run.log 2>&1
say() { echo "# $(date -u +%TZ) $*"; }
say "server: $(/zynthian/zynthian-sys/sbin/zynthian_pipewire.sh status) $(jack_samplerate)/$(jack_bufsize) $(dpkg-query -W -f '${Version}' pipewire-jack)"
say functional;  ./legA-functional.sh B  >$E/logs/51-legB-functional.log 2>&1
say functional2; ./legA-functional2.sh B >$E/logs/52-legB-functional2.log 2>&1
say pianoteq
{
	./zynload.sh $E/snap/pianoteq.zss 0 $E/shots/B-pianoteq.png
	for sc in basic pc; do
		echo "## zynprobe --scenario $sc"
		$P zynprobe.py --scenario $sc --chan 1 --outs Pianoteq:out_1,Pianoteq:out_2 --out $E/B/zyn-pianoteq 2>&1 | cut -c1-150
	done
	echo "## DONE"
} >$E/logs/53-legB-pianoteq.log 2>&1
say load
./leg-load.sh B 48000:256:card 48000:256:dummy 96000:512:dummy 96000:256:dummy 192000:1024:dummy >$E/logs/54-legB-load.log 2>&1
say "end; server: $(/zynthian/zynthian-sys/sbin/zynthian_pipewire.sh status) $(jack_samplerate)/$(jack_bufsize)"
echo "## DONE"
