#!/bin/bash
# The functional series of one leg: each synth alone in a Zynthian chain, the same sends. $1 = output directory (A or B)
E=/root/ip2-2026-12-01; cd $E/tool; O=$E/$1; L=$1
P=/zynthian/venv/bin/python3
SU_OUT=effect_1000:out_1,effect_1000:out_2
run() { echo "## $*"; "$@" 2>&1 | cut -c1-150; }
./zynload.sh $E/snap/surge-brass.zss 1 $E/shots/$L-surge-brass.png
run $P zynprobe.py --scenario basic --chan 1 --outs $SU_OUT --out $O/zyn-surge-brass
run $P zynprobe.py --scenario pc --chan 1 --outs $SU_OUT --out $O/zyn-surge-brass
./zynload.sh $E/snap/surge.zss 1 $E/shots/$L-surge-init.png
run $P zynprobe.py --scenario basic --chan 1 --outs $SU_OUT --out $O/zyn-surge-init
./zynload.sh $E/snap/helm.zss 1 $E/shots/$L-helm.png
HO=$(jack_lsp | grep -E '^effect_1000:.*out' | grep -v midi | head -2 | paste -sd,)
run $P zynprobe.py --scenario basic --chan 1 --outs $HO --out $O/zyn-helm
run $P zynprobe.py --scenario pc --chan 1 --outs $HO --out $O/zyn-helm
./zynload.sh $E/snap/mpe.zss 1 $E/shots/$L-surge-mpe.png
run $P zynprobe.py --scenario mpe2 --outs $SU_OUT --out $O/zyn-surge-mpe
run $P zynprobe.py --scenario mpe_lower --outs $SU_OUT --out $O/zyn-surge-mpe
run $P zynprobe.py --scenario mpe_upper --outs $SU_OUT --out $O/zyn-surge-mpe
echo "## DONE"
