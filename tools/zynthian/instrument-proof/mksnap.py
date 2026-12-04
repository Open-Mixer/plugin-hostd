#!/usr/bin/env python3
"""mksnap.py <base.zss> <out.zss> <title>=<midi chan 1..16|all>=<engine code> ... [--cc 1,7,74] [--preset '<key>|<name>']

A Zynthian snapshot with one synth chain per argument, made from a device's own last state (its MIDI profile, mixer
and devices kept). The first chain is the active one. --cc adds controller numbers to the chain's native CC route
(Zynthian's default routes the pedals only: 64, 66, 67, 69). --preset is the first chain's factory preset, by the key the
engine lists it under."""
import json, sys
args = [a for a in sys.argv[3:] if not a.startswith("--")]
cc = []
if "--cc" in sys.argv:
    cc = [int(x) for x in sys.argv[sys.argv.index("--cc") + 1].split(",")]
    args.remove(sys.argv[sys.argv.index("--cc") + 1])
profile = {}
while "--profile" in sys.argv:  # --profile KEY=VALUE: a line of the snapshot's MIDI profile (PROG_CHANGE_ZS3=0)
    i = sys.argv.index("--profile")
    k, v = sys.argv[i + 1].split("=", 1)
    profile[k] = v
    args.remove(sys.argv[i + 1])
    del sys.argv[i:i + 2]
preset = None
if "--preset" in sys.argv:
    v = sys.argv[sys.argv.index("--preset") + 1]
    args.remove(v)
    preset = v.split("|", 1)
d = json.load(open(sys.argv[1]))
d["midi_profile_state"].update(profile)
z = d["zs3"]["zs3-0"]
for i, spec in enumerate(args, start=1):
    title, chan, code = spec.split("=", 2)
    pid = 10 + i
    chain = {"title": title, "midi_chan": 0xFFFF if chan == "all" else int(chan) - 1, "midi_thru": False,
             "audio_thru": False, "zmop_index": i - 1, "slots": [{str(pid): code}], "zctrls": []}
    if cc:
        chain["cc_route"] = sorted(set(cc + [64, 66, 67, 69]))
    d["chains"][str(i)] = chain
    z["chains"][str(i)] = {"audio_in": [], "audio_out": [0]}
    z["processors"][str(pid)] = {"bank_info": None, "bank_subdir_info": None, "preset_info": None,
                                 "preset_subdir_info": None, "controllers": {}}
    if preset and i == 1:
        z["processors"][str(pid)]["bank_info"] = ["factory", None, "Factory", None]
        z["processors"][str(pid)]["preset_info"] = [preset[0], None, preset[1], "factory"]
z["active_chain"] = 1
json.dump(d, open(sys.argv[2], "w"), indent=1)
