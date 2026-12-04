#!/zynthian/venv/bin/python3
"""onset.py <load*.json>...: the delay from a note on to the first sound, read again from the recording.

The probe's own figure looked for the note on at or after the window's first frame, and the note on is sent 2 ms (one
send step) before it. Here the note on's frame is the window's start less that step, and the first sample over
-60 dBFS is looked for from that frame; a window whose 20 ms before the note on are not quiet (the last note's tail)
gives no figure. Each JSON is rewritten with onset_frames / onset_ms / onset_periods and a line is printed."""
import json
import sys

import numpy as np
import soundfile as sf

for path in sys.argv[1:]:
    d = json.load(open(path))
    x, sr = sf.read(path[:-5] + ".wav", dtype="float32")
    x = np.abs(x).max(axis=1)
    out = []
    for w in d["windows"]:
        if not w["label"].startswith("onset"):
            continue
        sent = int(round((w["t0"] - 0.002) * sr))
        quiet = float(x[max(0, sent - int(0.02 * sr)):sent].max()) <= 0.001
        over = np.nonzero(x[sent:int(w["t1"] * sr)] > 0.001)[0]
        ok = quiet and len(over)
        w["onset_frames"] = int(over[0]) if ok else None
        w["onset_ms"] = round(over[0] * 1000.0 / sr, 2) if ok else None
        w["onset_periods"] = round(over[0] / d["period"], 2) if ok else None
        out.append("%s ms (%s fr, %s periods)" % (w["onset_ms"], w["onset_frames"], w["onset_periods"]) if ok
                   else "none (%s)" % ("tail of the last note" if not quiet else "no sound"))
    held = [w for w in d["windows"] if w["label"].startswith("held")]
    json.dump(d, open(path, "w"), indent=1)
    print("%-58s %6d/%-5d onset %s | held dsp %s/%s xruns %s total %s" % (
        path[-58:], d["rate"], d["period"], "; ".join(out), held[0].get("dsp_mean") if held else None,
        held[0]["dsp_max"] if held else None, held[0]["xruns"] if held else None, d.get("xruns_total")))
