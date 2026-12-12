#!/bin/bash
# The second functional series of a leg: MPE on a clean patch (with and without the sender's configuration message),
# program change with Zynthian set to select presets, MIDI out of a plugin. $1 = A or B
E=/root/ip2-2026-12-01; cd $E/tool; O=$E/$1; L=$1; B=$E/logs/last_state.before.zss
P=/zynthian/venv/bin/python3
SU="PH/clap:/usr/local/lib/clap/Surge XT.clap#org.surge-synth-team.surge-xt"; F=file:/usr/local/share/surge-xt/patches_factory
SU_OUT=effect_1000:out_1,effect_1000:out_2
run() { echo "## $*"; "$@" 2>&1 | cut -c1-150; }
./mksnap.py $B $E/snap/mpe-init.zss "Surge XT MPE=all=$SU" --cc 1,7,74
./mksnap.py $B $E/snap/surge-ch1.zss "Surge XT=1=$SU" --cc 1,7,74
./mksnap.py $B $E/snap/surge-brass-pc.zss "Surge XT=1=$SU" --cc 1,7,74 --preset "$F/Brass/JX-10%20Double%20Brass.fxp#|JX-10 Double Brass" --profile PROG_CHANGE_ZS3=0
./mksnap.py $B $E/snap/helm-pc.zss "Helm=1=PH/Helm" --cc 1,7,74 --profile PROG_CHANGE_ZS3=0
./zynload.sh $E/snap/mpe-init.zss 1 $E/shots/$L-surge-mpe-init.png
run $P zynprobe.py --scenario mpe_noconf --outs $SU_OUT --out $O/zyn-surge-mpe-init
run $P zynprobe.py --scenario mpe2 --outs $SU_OUT --out $O/zyn-surge-mpe-init
./zynload.sh $E/snap/surge-ch1.zss 1
run $P zynprobe.py --scenario mpe_noconf --outs $SU_OUT --out $O/zyn-surge-ch1-nozone
./zynload.sh $E/snap/surge-brass-pc.zss 1
run $P zynprobe.py --scenario pc --chan 1 --outs $SU_OUT --out $O/zyn-surge-brass-pcpreset
./zynload.sh $E/snap/helm-pc.zss 1
HO=$(jack_lsp | grep -E '^effect_1000:.*out' | grep -v midi | head -2 | paste -sd,)
run $P zynprobe.py --scenario pc --chan 1 --outs $HO --out $O/zyn-helm-pcpreset
grep -E "ZYNTHIAN_MIDI_PROG_CHANGE_ZS3" /zynthian/config/zynthian_envars.sh
run $P midiout.py --out $O/midiout-notecho --uri "clap:/usr/libexec/omx-plugins/test/omx-test-note-echo.clap#org.openmixer.test-note-echo"
run $P midiout.py --out $O/midiout-midichord --uri "http://gareus.org/oss/lv2/midifilter#midichord"
echo "## DONE"
