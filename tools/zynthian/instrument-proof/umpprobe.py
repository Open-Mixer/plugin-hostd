#!/zynthian/venv/bin/python3
"""A MIDI 2.0 keyboard that is a script: it plays timed UMP packets into a hosted plugin's sequencer port and measures
what comes back at the plugin's JACK outputs, window by window, as zynprobe.py does for MIDI 1.0.

    umpprobe.py --scenario <name> --to <client:port> --outs <l>,<r> --out <dir> [--tag <text>]

The packets are MIDI 2.0 channel voice messages (UMP message type 4), played by tool/ump_play (a virtual UMP device
on the ALSA sequencer) through a queue; the recorder is zynprobe's. The two clocks are tied by CLOCK_MONOTONIC against
JACK's frame time, so an onset is good to about a period, not to the frame.

Scenarios: basic2 (16-bit velocity, 32-bit channel bend, sustain, all notes off), pc2 (program changes), pernote
(two notes on ONE channel: per-note pitch bend, poly pressure and per-note controller 74 on one, the other must stay
put: what MPE needs a channel per note for), load2 (16 held notes), onset2 (one note, the delay to the first sample).
"""
import argparse
import importlib.util
import json
import os
import subprocess
import time

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ph = _load("phprobe")
zp = _load("zynprobe")
Sc = ph.Sc


def u4(st, ch, a, b, w1):
    return (0x40000000 | st << 20 | ch << 16 | a << 8 | b, w1 & 0xFFFFFFFF)


def on(ch, k, v16=0xC000):
    return u4(0x9, ch, k, 0, v16 << 16)


def off(ch, k):
    return u4(0x8, ch, k, 0, 0x8000 << 16)


def cc(ch, n, v32):
    return u4(0xB, ch, n, 0, v32)


def bend(ch, v32):
    return u4(0xE, ch, 0, 0, v32)


def pc(ch, p):
    return u4(0xC, ch, 0, 0, p << 24)


def nbend(ch, k, v32):
    return u4(0x6, ch, k, 0, v32)


def npress(ch, k, v32):
    return u4(0xA, ch, k, 0, v32)


def ncc(ch, k, n, v32):
    return u4(0x0, ch, k, n, v32)


C = 0x80000000


def sc_basic2(ch):
    s = Sc()
    for label, v in (("vel_0x2800", 0x2800), ("vel_0x8000", 0x8000), ("vel_0xffff", 0xFFFF)):
        s.send(on(ch, 60, v))
        s.wait(0.3)
        s.window(label, 1.0)
        s.send(off(ch, 60))
        s.wait(1.0)
    s.send(on(ch, 69))
    s.wait(0.4)
    s.window("a4_centre", 1.0)
    s.send(bend(ch, 0xFFFFFFFF))
    s.wait(0.3)
    s.window("a4_bend_full_up", 1.0)
    s.send(bend(ch, 0))
    s.wait(0.3)
    s.window("a4_bend_full_down", 1.0)
    s.send(bend(ch, C + 1))  # one 32-bit step above the centre: no MIDI 1.0 keyboard can send it
    s.wait(0.3)
    s.window("a4_bend_one_lsb", 1.0)
    s.send(bend(ch, C), off(ch, 69))
    s.wait(1.5)
    s.send(cc(ch, 64, 0xFFFFFFFF), on(ch, 60))
    s.wait(0.3)
    s.send(off(ch, 60))
    s.wait(0.5)
    s.window("sustain_held_after_off", 1.0)
    s.send(cc(ch, 64, 0))
    s.wait(1.5)
    s.window("sustain_released", 0.5)
    s.send(on(ch, 60), on(ch, 64), on(ch, 67))
    s.wait(0.5)
    s.window("chord", 1.0)
    s.send(cc(ch, 123, 0))
    s.wait(1.5)
    s.window("after_cc123", 0.5)
    s.send(off(ch, 60), off(ch, 64), off(ch, 67))
    s.wait(0.5)
    return s


def sc_pc2(ch):
    s = Sc()
    for p in (0, 1, 2):
        s.send(pc(ch, p))
        s.wait(1.5)
        s.send(on(ch, 60))
        s.wait(0.4)
        s.window("prog%d_c4" % p, 1.0)
        s.send(off(ch, 60))
        s.wait(1.0)
    return s


def sc_pernote(ch):
    s = Sc()
    ka, kb = 69, 57  # A4 + A3 on one channel
    s.send(on(ch, ka), on(ch, kb))
    s.wait(0.6)
    s.window("two_notes_centre", 1.0)
    s.send(nbend(ch, ka, C + 0x20000000))  # a quarter of 48 semitones up: +12
    s.wait(0.3)
    s.window("a_bent_up12_b_put", 1.0)
    s.send(nbend(ch, ka, C), nbend(ch, kb, C - 0x10000000))  # b down 6
    s.wait(0.3)
    s.window("b_bent_down6_a_back", 1.0)
    s.send(nbend(ch, kb, C))
    s.wait(0.3)
    s.send(npress(ch, ka, 0xFFFFFFFF))
    s.wait(0.4)
    s.window("a_pressure_full", 1.0)
    s.send(npress(ch, ka, 0), ncc(ch, ka, 74, 0xFFFFFFFF))
    s.wait(0.4)
    s.window("a_cc74_full", 1.0)
    s.send(ncc(ch, ka, 74, 0))
    s.wait(0.4)
    s.window("a_cc74_0", 1.0)
    s.send(off(ch, ka), off(ch, kb))
    s.wait(1.5)
    s.window("released", 0.5)
    return s


def sc_load2(ch, voices=16, hold=20.0):
    s = Sc()
    keys = [36 + 3 * k for k in range(voices)]  # zynprobe's load keys
    s.send(*[on(ch, k) for k in keys])
    s.wait(0.5)
    s.window("held%d" % voices, hold)
    s.send(cc(ch, 123, 0), *[off(ch, k) for k in keys])
    s.wait(1.5)
    return s


def sc_onset2(ch):
    s = Sc()
    for i in range(5):
        s.window("onset_%d" % i, 0.0)  # a mark: the note on is sent at its start
        s.send(on(ch, 69))
        s.wait(0.5)
        s.send(off(ch, 69))
        s.wait(1.5)
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--chan", type=int, default=1)
    ap.add_argument("--to", required=True, help="the sequencer port, client:port; - leaves the device to whoever "
                    "subscribes to it (PipeWire's bridge, then Zynthian's router)")
    ap.add_argument("--settle", type=float, default=0.0, help="seconds the device waits, its port made, before playing")
    ap.add_argument("--outs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", default="")
    ap.add_argument("--voices", type=int, default=16)
    ap.add_argument("--hold", type=float, default=20.0)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ch = a.chan - 1
    sc = {"basic2": lambda: sc_basic2(ch), "pc2": lambda: sc_pc2(ch), "pernote": lambda: sc_pernote(ch),
          "load2": lambda: sc_load2(ch, a.voices, a.hold), "onset2": lambda: sc_onset2(ch)}[a.scenario]()
    base = os.path.join(a.out, "%s%s" % (a.scenario, a.tag))
    with open(base + ".ump.txt", "w") as f:
        for t, (w0, w1) in sc.ev:
            f.write("%d %08x %08x\n" % (round(t * 1000), w0, w1))
    packets, sc.ev = sc.ev, []  # the recorder sends nothing itself
    r = zp.Rec("umpprobe", sc, None)
    r.n += int((0.5 + a.settle) * r.sr)  # the player's lead and start
    r.buf = np.zeros((2, r.n + r.c.blocksize), np.float32)
    r.c.activate()
    for src, dst in zip(a.outs.split(","), ("umpprobe:in_1", "umpprobe:in_2")):
        r.c.connect(src, dst)
    time.sleep(1.0)
    r.running = True
    while r.pos == 0:
        time.sleep(0.001)
    player = subprocess.Popen([os.path.join(HERE, "ump_play"), a.to, base + ".ump.txt"], stdout=subprocess.PIPE, text=True,
                              env=dict(os.environ, UMP_PLAY_WAIT_MS=str(int(a.settle * 1000))))
    line = player.stdout.readline().split()
    start = float(line[1]) if len(line) == 2 and line[0] == "start" else None
    # where the recorder is at a known CLOCK_MONOTONIC instant: pos counts whole periods, so this is good to a period
    pairs = []
    for _ in range(50):
        pairs.append((time.monotonic(), r.pos))
        time.sleep(0.011)
    loads = []
    while r.pos < r.n:
        loads.append((r.pos, r.c.cpu_load()))
        time.sleep(0.1)
    r.running = False
    out = player.communicate()[0].strip()
    sr, period = r.sr, r.c.blocksize
    r.c.deactivate()
    r.c.close()
    if start is None:
        raise SystemExit("umpprobe: the player did not start: %s" % out)
    # frame of the player's ms 0 in the recording: the smallest (pos - elapsed) over the readings is the truest, since
    # pos only ever lags the clock by up to a period
    shift = max(p - (m - start) * sr for m, p in pairs)
    sf.write(base + ".wav", r.buf[:, :r.n].T, sr)
    res = {"scenario": a.scenario, "chan": a.chan, "rate": sr, "period": period, "to": a.to, "outs": a.outs,
           "sent": len(packets), "player": out, "ms0_frame": round(shift), "windows": []}
    print("UMP to %s; %d packets at %d Hz / %d frames; player: %s; ms 0 at frame %d" % (
        a.to, len(packets), sr, period, out, shift), flush=True)
    for label, t0, t1 in sc.win:
        f0, f1 = int(t0 * sr + shift), int(t1 * sr + shift)
        row = {"label": label, "t0": round(t0, 3), "t1": round(t1, 3)}
        if label.startswith("onset"):
            seg = r.buf[0, f0:f0 + int(0.4 * sr)]
            over = np.nonzero(np.abs(seg) > 0.001)[0]
            row["onset_frames"] = int(over[0]) if len(over) else None
            row["onset_ms"] = round(over[0] * 1000.0 / sr, 2) if len(over) else None
            res["windows"].append(row)
            print("%-30s onset %s ms (%s frames; clocks tied to about one period, %.2f ms)" % (
                label, row["onset_ms"], row["onset_frames"], period * 1000.0 / sr), flush=True)
            continue
        row.update(ph.analyse(r.buf[0, f0:f1], sr))
        row["xruns"] = sum(1 for p in r.xruns if f0 <= p < f1)
        ld = [l for p, l in loads if f0 <= p < f1]
        row["dsp_max"] = round(max(ld), 1) if ld else None
        row["dsp_mean"] = round(sum(ld) / len(ld), 1) if ld else None
        res["windows"].append(row)
        print("%-30s peak %6.1f rms %6.1f cen %6.0f xr %d dsp %s/%s  peaks %s" % (
            label, row["peak_db"], row["rms_db"], row["centroid_hz"], row["xruns"], row["dsp_mean"], row["dsp_max"],
            " ".join("%.1f(%.0f)" % (p[0], p[1]) for p in row["peaks"][:4])), flush=True)
    res["xruns_total"] = len(r.xruns)
    json.dump(res, open(base + ".json", "w"), indent=1)


if __name__ == "__main__":
    main()
