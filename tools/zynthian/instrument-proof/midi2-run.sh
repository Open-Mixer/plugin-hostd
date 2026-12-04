#!/bin/bash
# MIDI 2.0 on the Pi (plugin-hostd#363, omx-clap-core PR #294 at b1e6c096), under PipeWire. Run detached after leg B.
#  1. what the kernel and the sequencer give;
#  2. the lane's own end-to-end tests on its fixtures (a private jackd on the dummy driver; a private PipeWire);
#  3. the real chains: Zynthian restarted with the lane's omx-clap-host and OMX_CLAP_UMP_INPUT=alsa, a virtual UMP
#     MIDI 2.0 device playing into the hosted synth's sequencer port, measured at the synth's JACK outs;
#  4. the same device left to PipeWire's sequencer bridge: a MIDI 2.0 keyboard as Zynthian's router sees it, into
#     Pianoteq and into a hosted synth with the option off (the MIDI 1.0 downgrade);
#  5. everything put back.
# logs/60-midi2-run.log says where it is and ends with "## DONE"; parts 61..65.
E=/root/ip2-2026-12-01; cd $E/tool
P=/zynthian/venv/bin/python3
M=$E/midi2/omx-clap-core
CONF=/zynthian/config/plugin-hostd.conf
DROP=/etc/systemd/system/zynthian.service.d/zz-ip2-ump.conf
O=$E/M2
exec >>$E/logs/60-midi2-run.log 2>&1
say() { echo "# $(date -u +%TZ) $*"; }
run() { echo "## $*"; "$@" 2>&1 | cut -c1-170; }
seqport() { # <port name>: client:port of the sequencer port of that name, as aconnect lists it
	aconnect -l | awk -v want="$1" '/^client /{c=$2; sub(":","",c)} $0 ~ "^ +[0-9]+ \x27" want " *\x27"{print c ":" $1; exit}'
}
outs() { jack_lsp | grep -E '^effect_1000:.*out' | grep -v -E 'midi|events' | head -2 | paste -sd,; }
mkdir -p $O
export XDG_RUNTIME_DIR=/run/user/0

say "1 kernel and sequencer"
{
	uname -r; lsmod | grep -E '^snd_(ump|seq|rawmidi|dummy)'; cat /proc/asound/version
	zcat /proc/config.gz 2>/dev/null | grep -E 'SND_(SEQ_UMP|UMP)' || echo "no /proc/config.gz: asked of the sequencer itself below"
	dpkg-query -W libasound2t64 pipewire pipewire-jack 2>&1
	aconnect -l
	gcc -O2 -Wall -o ump_play ump_play.c -lasound && echo "ump_play built"
	echo "## DONE"
} >$E/logs/61-midi2-kernel.log 2>&1

say "2 the lane's end-to-end tests"
{
	J=$E/midi2/jack2-libs; mkdir -p $J
	ln -sf /usr/lib/aarch64-linux-gnu/libjack.so.0 /usr/lib/aarch64-linux-gnu/libjackserver.so.0 $J/
	echo "## jack_ump_alsa_e2e.sh (private jackd, dummy, 48000/256; jack2's libraries from $J)"
	( cd $M && JACK2_LIBDIR=$J UMP_E2E_PORT=5591 timeout 120 bash tests/jack_ump_alsa_e2e.sh ); echo "rc=$?"
	echo "## jack_ump_pw_e2e.sh (a PipeWire of its own, --ump-input=jack)"
	( cd $M && { [ -x tests/jack_ump_probe ] || make tests/jack_ump_probe >/dev/null 2>&1; }; UMP_E2E_PORT=5593 timeout 120 bash tests/jack_ump_pw_e2e.sh ); echo "rc=$?"
	echo "## DONE"
} >$E/logs/62-midi2-e2e.log 2>&1

say "3 the real chains, option on"
cp $CONF $E/logs/plugin-hostd.conf.before
sed -i "s|^clap_host .*|clap_host $M/omx-clap-host|" $CONF
mkdir -p $(dirname $DROP); printf '[Service]\nEnvironment=OMX_CLAP_UMP_INPUT=alsa\n' >$DROP; systemctl daemon-reload
{
	grep -n '^clap_host' $CONF; cat $DROP
	chain() { # <snapshot> <name> <scenario>...
		snap=$1; name=$2; shift 2
		./zynload.sh $E/snap/$snap.zss 1 $E/shots/M2-$name.png
		pgrep -af 'omx-clap-hos[t]' | cut -c1-160; tr '\0' '\n' </proc/$(pgrep -f 'omx-clap-hos[t]' | head -1)/environ | grep OMX_CLAP_UMP
		to=$(seqport effect_1000); o=$(outs)
		echo "sequencer port of effect_1000: ${to:-NONE}; JACK ports of the instance: $(jack_lsp | grep -c '^effect_1000:') ($(jack_lsp | grep '^effect_1000:' | paste -sd' '))"
		aconnect -l | grep -B3 -A3 effect_1000
		if [ -z "$to" ] || [ -z "$o" ]; then echo "!! $name: no sequencer port or no outs: NOT MEASURED"; return; fi
		for sc in "$@"; do run $P umpprobe.py --scenario $sc --chan 1 --to "$to" --outs "$o" --out $O/ump-$name; done
		# the same keyboard as a JACK MIDI one: does the router still reach the synth? (it has no midi_in in this mode)
		run timeout 90 $P zynprobe.py --scenario basic --chan 1 --outs "$o" --out $O/ump-$name --tag=-jackmidi
	}
	chain surge surge-init basic2 pernote onset2
	chain surge-brass surge-brass basic2 pc2 load2
	chain helm helm basic2 pernote
	echo "## DONE"
} >$E/logs/63-midi2-chains.log 2>&1

say "4 option off again; the device through PipeWire's bridge"
cp $E/logs/plugin-hostd.conf.before $CONF; rm -f $DROP; rmdir $(dirname $DROP) 2>/dev/null; systemctl daemon-reload
{
	grep -n '^clap_host' $CONF
	./zynload.sh $E/snap/pianoteq.zss 0 $E/shots/M2-pianoteq.png
	run $P umpprobe.py --scenario basic2 --chan 1 --to - --settle 8 --outs Pianoteq:out_1,Pianoteq:out_2 --out $O/bridge-pianoteq
	run $P umpprobe.py --scenario onset2 --chan 1 --to - --settle 8 --outs Pianoteq:out_1,Pianoteq:out_2 --out $O/bridge-pianoteq
	run $P umpprobe.py --scenario load2 --chan 1 --to - --settle 8 --outs Pianoteq:out_1,Pianoteq:out_2 --out $O/bridge-pianoteq
	./zynload.sh $E/snap/surge-brass.zss 1 $E/shots/M2-bridge-surge-brass.png
	jack_lsp -t | grep -B1 -i 'midi' | grep -i -E 'ump|keyboard|Midi-Bridge' | head
	run $P umpprobe.py --scenario basic2 --chan 1 --to - --settle 8 --outs "$(outs)" --out $O/bridge-surge-brass
	run $P umpprobe.py --scenario pernote --chan 1 --to - --settle 8 --outs "$(outs)" --out $O/bridge-surge-brass
	echo "## DONE"
} >$E/logs/64-midi2-bridge.log 2>&1

say "end; clap_host: $(grep '^clap_host' $CONF); drop-in: $(ls $DROP 2>&1 | cut -c1-60)"
echo "## DONE"
