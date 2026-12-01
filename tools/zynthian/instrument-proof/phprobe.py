#!/zynthian/venv/bin/python3
"""Spectral probe for an instrument served by plugin-hostd: plays timed MIDI into a note input, records the
outputs, and reports per window: peak/RMS dBFS, the strongest spectral peaks (Hz, dB), the spectral centroid and
the xruns the server reported while the window was open.

    phprobe.py --scenario <name> --notes <port> [--notes <port>] --outs <l>,<r> --out <dir>

Scenarios are defined below (cc, pc, mpe_lower, mpe_upper, mpe_both, mpe_two). The WAV and a JSON per scenario
land in <dir>. No host process is started here; the caller owns plugin-hostd.
"""
import argparse
import json
import os
import sys
import threading
import time

import jack
import numpy as np
import soundfile as sf


def on(ch, k, v=100):
    return bytes([0x90 | ch, k, v])


def off(ch, k):
    return bytes([0x80 | ch, k, 0])


def cc(ch, n, v):
    return bytes([0xB0 | ch, n, v])


def pc(ch, p):
    return bytes([0xC0 | ch, p])


def bend(ch, v14):
    return bytes([0xE0 | ch, v14 & 0x7F, (v14 >> 7) & 0x7F])


def pressure(ch, v):
    return bytes([0xD0 | ch, v])


def rpn6(ch, members):
    """the MPE configuration message: RPN 6 on the zone's manager channel"""
    return [cc(ch, 101, 0), cc(ch, 100, 6), cc(ch, 6, members), cc(ch, 101, 127), cc(ch, 100, 127)]


def bend_range(ch, semis):
    """RPN 0, pitch bend sensitivity"""
    return [cc(ch, 101, 0), cc(ch, 100, 0), cc(ch, 6, semis), cc(ch, 38, 0), cc(ch, 101, 127), cc(ch, 100, 127)]


class Sc:
    """a timeline of MIDI events and measured windows"""

    def __init__(self):
        self.t = 0.3
        self.ev = []
        self.win = []

    def send(self, *msgs):
        for m in msgs:
            if isinstance(m, list):
                self.send(*m)
            else:
                self.ev.append((self.t, m))
                self.t += 0.002

    def wait(self, s):
        self.t += s

    def window(self, label, s=1.0):
        self.win.append((label, self.t, self.t + s))
        self.t += s


def sc_cc(n=60):
    s = Sc()
    for num in (1, 74):
        s.send(cc(0, num, 0), on(0, 48))
        s.wait(0.8)
        s.window("cc%d_0" % num, 1.2)
        s.send(cc(0, num, 127))
        s.wait(0.4)
        s.window("cc%d_127" % num, 1.2)
        s.send(cc(0, num, 0))
        s.wait(0.4)
        s.window("cc%d_0_again" % num, 1.2)
        s.send(off(0, 48), cc(0, 123, 0))
        s.wait(1.5)
    return s


def sc_pc():
    s = Sc()
    for prog in (0, 1, 2, 0):
        s.send(pc(0, prog))
        s.wait(1.2)
        s.send(on(0, 57))
        s.wait(0.6)
        s.window("prog%d" % prog, 1.2)
        s.send(off(0, 57), cc(0, 123, 0))
        s.wait(1.5)
    return s


def sc_mpe(zone):
    """zone: lower (manager ch 1, members 2..16), upper (manager ch 16, members 15..1), both (7 + 7)"""
    s = Sc()
    if zone == "lower":
        s.send(rpn6(0, 15))
        a, b, mgr = 1, 2, 0
    elif zone == "upper":
        s.send(rpn6(15, 15))
        a, b, mgr = 14, 13, 15
    elif zone == "none":
        a, b, mgr = 1, 2, 0
    else:
        s.send(rpn6(0, 7), rpn6(15, 7))
        a, b, mgr = 1, 14, 0
    s.wait(0.3)
    # one note on member a, centre
    s.send(bend(a, 8192), bend(b, 8192), on(a, 69))
    s.wait(0.5)
    s.window("a_centre", 1.0)
    # per-note bend: a quarter of the range up on a's own channel (48 semitones => +12 = 880 Hz)
    s.send(bend(a, 8192 + 2048))
    s.wait(0.2)
    s.window("a_bent_quarter", 1.0)
    s.send(bend(a, 8192))
    s.wait(0.2)
    # a second note on member b, while a sounds: different bends on each
    s.send(on(b, 57))
    s.wait(0.4)
    s.window("two_notes_centre", 1.0)
    s.send(bend(a, 8192 + 2048), bend(b, 8192 - 1024))
    s.wait(0.3)
    s.window("two_notes_a_up12_b_down6", 1.2)
    s.send(bend(a, 8192), bend(b, 8192))
    s.wait(0.2)
    # pressure and CC74 on member a only
    s.send(pressure(a, 0), cc(a, 74, 0))
    s.wait(0.3)
    s.window("a_press0_cc74_0", 1.0)
    s.send(pressure(a, 127))
    s.wait(0.3)
    s.window("a_press127", 1.0)
    s.send(pressure(a, 0), cc(a, 74, 127))
    s.wait(0.3)
    s.window("a_cc74_127", 1.0)
    s.send(cc(a, 74, 0))
    s.send(off(a, 69), off(b, 57))
    s.wait(1.5)
    s.window("released", 0.5)
    if zone == "both":
        # one note in each zone, each bent by its own member channel
        s.send(on(1, 69), on(14, 57))
        s.wait(0.4)
        s.window("zones_centre", 1.0)
        s.send(bend(1, 8192 + 2048), bend(14, 8192 + 2048))
        s.wait(0.3)
        s.window("zones_both_up_quarter", 1.2)
        s.send(bend(1, 8192), bend(14, 8192), off(1, 69), off(14, 57))
        s.wait(1.5)
    # zone off again
    s.send(rpn6(0, 0), rpn6(15, 0), cc(mgr, 123, 0))
    s.wait(0.5)
    return s


SCEN = {"cc": sc_cc, "pc": sc_pc, "mpe_lower": lambda: sc_mpe("lower"), "mpe_upper": lambda: sc_mpe("upper"),
        "mpe_both": lambda: sc_mpe("both"), "mpe_none": lambda: sc_mpe("none")}


class Rec:
    def __init__(self, name, sc):
        self.c = jack.Client(name, no_start_server=True)
        self.sr = self.c.samplerate
        self.mo = self.c.midi_outports.register("midi_out")
        self.ins = [self.c.inports.register("in_1"), self.c.inports.register("in_2")]
        self.n = int((sc.t + 0.5) * self.sr)
        self.buf = np.zeros((2, self.n + self.c.blocksize), np.float32)
        self.ev = sorted(((int(t * self.sr), m) for t, m in sc.ev), key=lambda e: e[0])
        self.ei = 0
        self.pos = 0
        self.running = False
        self.xruns = []
        self.loads = []
        self.c.set_process_callback(self.process)
        self.c.set_xrun_callback(self.xrun)

    def xrun(self, delay):
        self.xruns.append(self.pos)

    def process(self, frames):
        self.mo.clear_buffer()
        if not self.running or self.pos >= self.n:
            return
        end = self.pos + frames
        while self.ei < len(self.ev) and self.ev[self.ei][0] < end:
            at, m = self.ev[self.ei]
            self.mo.write_midi_event(max(0, at - self.pos), m)
            self.ei += 1
        self.buf[0, self.pos:end] = self.ins[0].get_array()
        self.buf[1, self.pos:end] = self.ins[1].get_array()
        self.pos = end


def analyse(x, sr):
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) if len(x) else 0.0
    db = lambda v: round(20 * np.log10(v), 1) if v > 0 else -999.0
    n = 1 << int(np.ceil(np.log2(max(len(x), 2)))) * 1
    w = np.hanning(len(x))
    spec = np.abs(np.fft.rfft(x * w, n * 2))
    f = np.fft.rfftfreq(n * 2, 1.0 / sr)
    mag = 20 * np.log10(spec + 1e-12)
    top = mag.max()
    peaks = []
    band = (f > 25) & (f < 8000)
    idx = np.where(band)[0]
    for i in idx[1:-1]:
        if mag[i] > mag[i - 1] and mag[i] >= mag[i + 1] and mag[i] > top - 40:
            a, b, c = mag[i - 1], mag[i], mag[i + 1]
            p = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
            peaks.append((float(f[i] + p * (f[1] - f[0])), float(b - top)))
    peaks.sort(key=lambda e: -e[1])
    cen = float(np.sum(f * spec) / np.sum(spec)) if np.sum(spec) > 0 else 0.0
    return {"peak_db": db(peak), "rms_db": db(rms), "peaks": [[round(a, 1), round(b, 1)] for a, b in peaks[:6]],
            "centroid_hz": round(cen, 0)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--notes", action="append", required=True)
    ap.add_argument("--outs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    sc = SCEN[a.scenario]()
    r = Rec("ph_probe", sc)
    r.c.activate()
    for p in a.notes:
        r.c.connect("ph_probe:midi_out", p)
    for src, dst in zip(a.outs.split(","), ("ph_probe:in_1", "ph_probe:in_2")):
        r.c.connect(src, dst)
    time.sleep(0.3)
    loads = []
    r.running = True
    while r.pos < r.n:
        loads.append((r.pos, r.c.cpu_load()))
        time.sleep(0.1)
    r.running = False
    r.c.deactivate()
    r.c.close()
    sr = r.sr
    base = os.path.join(a.out, "%s%s" % (a.scenario, a.tag))
    sf.write(base + ".wav", r.buf[:, :r.n].T, sr)
    res = {"scenario": a.scenario, "rate": sr, "notes": a.notes, "outs": a.outs, "windows": []}
    for label, t0, t1 in sc.win:
        f0, f1 = int(t0 * sr), int(t1 * sr)
        x = r.buf[0, f0:f1]
        row = {"label": label}
        row.update(analyse(x, sr))
        row["xruns"] = sum(1 for p in r.xruns if f0 <= p < f1)
        ld = [l for p, l in loads if f0 <= p < f1]
        row["dsp_max"] = round(max(ld), 1) if ld else None
        res["windows"].append(row)
        print("%-28s peak %6.1f rms %6.1f cen %6.0f xr %d dsp %s  peaks %s" % (
            label, row["peak_db"], row["rms_db"], row["centroid_hz"], row["xruns"], row["dsp_max"],
            " ".join("%.1f(%.0f)" % (p[0], p[1]) for p in row["peaks"][:4])), flush=True)
    res["xruns_total"] = len(r.xruns)
    json.dump(res, open(base + ".json", "w"), indent=1)


if __name__ == "__main__":
    main()
