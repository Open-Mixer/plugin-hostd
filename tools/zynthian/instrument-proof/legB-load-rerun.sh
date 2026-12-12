#!/bin/bash
# Leg B, the 96 and 192 kHz rows again: snd-dummy in its default model stops at 48 kHz, PipeWire then runs the graph at
# the card rate (48000) whatever force-rate says (logs/54: those rows are 48 kHz rows). Model ca0106 does 48/96/192 kHz.
E=/root/ip2-2026-12-01; cd $E/tool
{
echo "# $(date -u +%H:%M:%SZ) snd-dummy -> model ca0106"
systemctl stop zynthian jack2; sleep 3
modprobe -r snd_dummy && modprobe snd-dummy model=ca0106; echo "modprobe rc=$? model=$(cut -d, -f1 /sys/module/snd_dummy/parameters/model)"
./leg-load.sh B 96000:512:dummy 96000:256:dummy 192000:1024:dummy
echo "# $(date -u +%H:%M:%SZ) snd-dummy back to its default model"
systemctl stop zynthian jack2; sleep 3
modprobe -r snd_dummy && modprobe snd-dummy; echo "modprobe rc=$?"
systemctl start jack2; sleep 6; systemctl start zynthian
echo "# $(date -u +%H:%M:%SZ) server: $(/zynthian/zynthian-sys/sbin/zynthian_pipewire.sh status) $(jack_samplerate)/$(jack_bufsize)"
echo "## RERUN DONE"
} > $E/logs/55-legB-load-rerun.log 2>&1
