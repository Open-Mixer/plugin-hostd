#!/bin/bash
# The bridged UMP device into a chain, wired by hand: PipeWire shows the software sequencer client omx-ump-keyboard as
# "Midi-Bridge:omx-ump-keyboardout (capture)" WITHOUT the physical flag, and Zynthian wires physical ports only.
# usage: midi2-bridge-byhand.sh <scenario> <outs> <out dir>
cd "$(dirname "$0")"
( for i in $(seq 1 40); do jack_connect "Midi-Bridge:omx-ump-keyboardout (capture)" ZynMidiRouter:dev4_in 2>/dev/null && { echo "wired by hand at try $i"; break; }; sleep 0.5; done ) &
echo "## umpprobe.py --scenario $1 --to - --settle 8 --outs $2 (wired by hand to ZynMidiRouter:dev4_in), $(date -u +%H:%M:%SZ)"
/zynthian/venv/bin/python3 umpprobe.py --scenario "$1" --chan 1 --to - --settle 8 --outs "$2" --out "$3"
wait
