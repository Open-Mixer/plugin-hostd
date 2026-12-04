#!/zynthian/venv/bin/python3
"""A keyboard that is a script, plugged into a running Zynthian: it plays timed MIDI and measures what comes back.

    zynprobe.py --scenario <name> --chan <1..16> --outs <l>,<r> --out <dir> [--to <midi input port>]
                [--midi-from <midi output port>] [--tag <text>]

The probe is a JACK client whose MIDI output is marked physical, so Zynthian's autoconnect takes it as a keyboard and
gives it a ZynMidiRouter input of its own (as a USB keyboard gets one); nothing is connected to the plugin by hand
unless --to names a port. What it records (the chain's processor outputs, or any two ports) is analysed per window:
peak and RMS dBFS, the strongest spectral peaks, the spectral centroid, the xruns of the window. With --midi-from it
also records every MIDI event a port sends, with its frame. The WAV, a JSON and (when asked) the MIDI log land in
<dir>. The same sends are used for every engine and every server, so two runs compare line by line.

Scenarios: basic (velocity, pitch bend, CC 7, CC 1, sustain, all notes off), pc (program changes), mpe2 (two zones,
lower and upper: per-note bend, pressure, CC 74 on one member of each zone), mpe_lower, midiout (a held chord and
single notes, for a plugin that sends MIDI).
"""
import argparse
import importlib.util
import json
import os
import time

import jack
import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("phprobe", os.path.join(HERE, "phprobe.py"))
ph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ph)
on, off, cc, pc, bend, pressure, rpn6, bend_range, Sc = (ph.on, ph.off, ph.cc, ph.pc, ph.bend, ph.pressure, ph.rpn6,
                                                         ph.bend_range, ph.Sc)


def sc_basic(ch):
    s = Sc()
    s.send(cc(ch, 7, 100), cc(ch, 1, 0), cc(ch, 64, 0), bend(ch, 8192))
    s.wait(0.3)
    for vel in (20, 64, 127):  # C4
        s.send(on(ch, 60, vel))
        s.wait(0.25)
        s.window("vel%d" % vel, 0.8)
        s.send(off(ch, 60))
        s.wait(1.2)
    s.send(on(ch, 69, 100))  # A4, bent
    s.wait(0.4)
    s.window("bend_centre", 0.8)
    for label, v in (("bend_up", 16383), ("bend_down", 0), ("bend_back", 8192)):
        s.send(bend(ch, v))
        s.wait(0.3)
        s.window(label, 0.8)
    for label, v in (("cc7_127", 127), ("cc7_32", 32), ("cc7_100", 100)):  # channel volume
        s.send(cc(ch, 7, v))
        s.wait(0.3)
        s.window(label, 0.8)
    for label, v in (("cc1_0", 0), ("cc1_127", 127), ("cc1_0_again", 0)):  # mod wheel
        s.send(cc(ch, 1, v))
        s.wait(0.4)
        s.window(label, 0.8)
    s.send(off(ch, 69))
    s.wait(1.5)
    s.send(on(ch, 60, 100))  # sustain pedal
    s.wait(0.3)
    s.send(cc(ch, 64, 127))
    s.wait(0.1)
    s.send(off(ch, 60))
    s.wait(0.5)
    s.window("sustain_held_after_note_off", 0.6)
    s.send(cc(ch, 64, 0))
    s.wait(1.5)
    s.window("sustain_pedal_up", 0.5)
    s.send(on(ch, 60, 100), on(ch, 64, 100), on(ch, 67, 100))  # all notes off
    s.wait(0.4)
    s.window("chord_held", 0.6)
    s.send(cc(ch, 123, 0))
    s.wait(1.5)
    s.window("after_cc123", 0.5)
    return s


def sc_pc(ch):
    s = Sc()
    for prog in (0, 1, 2, 0):
        s.send(pc(ch, prog))
        s.wait(2.0)
        s.send(on(ch, 57, 100))
        s.wait(0.5)
        s.window("prog%d" % prog, 1.0)
        s.send(off(ch, 57), cc(ch, 123, 0))
        s.wait(1.5)
    return s


def sc_mpe2(zones=("lower", "upper"), configure=True):
    """Two zones as the MPE specification lays them out: lower (manager channel 1, members 2 to 8) and upper (manager
    channel 16, members 15 to 9). In each zone two notes on two member channels; one is bent, pressed and brightened by
    its own channel while the other must stay put."""
    s = Sc()
    if "lower" in zones and configure:  # configure=False: the zone is whatever the host already set (Zynthian's switch)
        s.send(rpn6(0, 7 if len(zones) == 2 else 15))
    if "upper" in zones:
        s.send(rpn6(15, 7 if len(zones) == 2 else 15))
    s.wait(0.5)
    for zone in zones:
        a, b = (1, 2) if zone == "lower" else (14, 13)
        ka, kb = (69, 57) if zone == "lower" else (76, 64)  # A4 + A3, E5 + E4
        s.send(bend(a, 8192), bend(b, 8192), pressure(a, 0), cc(a, 74, 0), on(a, ka), on(b, kb))
        s.wait(0.6)
        s.window(zone + "_two_notes_centre", 1.0)
        s.send(bend(a, 8192 + 2048))  # a quarter of the member range (48 semitones): +12
        s.wait(0.3)
        s.window(zone + "_a_bent_up12_b_put", 1.0)
        s.send(bend(a, 8192), bend(b, 8192 - 1024))  # b down 6
        s.wait(0.3)
        s.window(zone + "_b_bent_down6_a_back", 1.0)
        s.send(bend(b, 8192))
        s.wait(0.3)
        s.send(pressure(a, 127))
        s.wait(0.4)
        s.window(zone + "_a_pressure127", 1.0)
        s.send(pressure(a, 0), cc(a, 74, 127))
        s.wait(0.4)
        s.window(zone + "_a_cc74_127", 1.0)
        s.send(cc(a, 74, 0))
        s.wait(0.4)
        s.window(zone + "_a_cc74_0", 1.0)
        s.send(off(a, ka), off(b, kb))
        s.wait(1.5)
        s.window(zone + "_released", 0.5)
    if len(zones) == 2:  # one note in each zone at once, each bent by its own member channel
        s.send(on(1, 69), on(14, 76))
        s.wait(0.5)
        s.window("both_zones_centre", 1.0)
        s.send(bend(1, 8192 + 2048))
        s.wait(0.3)
        s.window("both_zones_lower_up12", 1.0)
        s.send(bend(1, 8192), bend(14, 8192 - 2048))
        s.wait(0.3)
        s.window("both_zones_upper_down12", 1.0)
        s.send(bend(14, 8192), off(1, 69), off(14, 76))
        s.wait(1.5)
    if configure:
        s.send(rpn6(0, 0), rpn6(15, 0))
    s.wait(0.5)
    return s


def sc_midiout(ch):
    s = Sc()
    for k in (60, 64, 67):
        s.send(on(ch, k, 100))
        s.wait(0.4)
        s.send(off(ch, k))
        s.wait(0.4)
    s.send(on(ch, 60, 100), on(ch, 64, 100), on(ch, 67, 100))
    s.wait(2.0)
    s.window("chord_held", 1.0)
    s.send(off(ch, 60), off(ch, 64), off(ch, 67))
    s.wait(1.0)
    return s


def sc_load(ch, voices=16, hold=20.0):
    """Latency and load: three single notes (the delay from each note on to the first sound), then <voices> notes held
    for <hold> seconds in one window."""
    s = Sc()
    for i in range(3):
        s.send(on(ch, 69, 100))
        s.window("onset%d" % i, 0.5)
        s.send(off(ch, 69))
        s.wait(1.0)
    for k in range(voices):
        s.send(on(ch, 36 + 3 * k, 100))
    s.wait(0.5)
    s.window("held%d" % voices, hold)
    s.send(cc(ch, 123, 0))
    for k in range(voices):
        s.send(off(ch, 36 + 3 * k))
    s.wait(1.5)
    return s


class Rec(ph.Rec):
    def __init__(self, name, sc, midi_from):
        self.c = jack.Client(name, no_start_server=True)
        self.sr = self.c.samplerate
        self.mo = self.c.midi_outports.register("midi_out", is_physical=True, is_terminal=True)
        self.mi = self.c.midi_inports.register("midi_in") if midi_from else None
        self.ins = [self.c.inports.register("in_1"), self.c.inports.register("in_2")]
        self.n = int((sc.t + 0.5) * self.sr)
        self.buf = np.zeros((2, self.n + self.c.blocksize), np.float32)
        self.ev = sorted(((int(t * self.sr), m) for t, m in sc.ev), key=lambda e: e[0])
        self.ei = self.pos = 0
        self.running = False
        self.xruns, self.got = [], []
        self.c.set_process_callback(self.process)
        self.c.set_xrun_callback(self.xrun)

    def process(self, frames):
        if self.mi is not None and self.running:
            for offset, data in self.mi.incoming_midi_events():
                if len(self.got) < 100000:
                    self.got.append((self.pos + offset, bytes(data)))
        ph.Rec.process(self, frames)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--chan", type=int, default=1)
    ap.add_argument("--outs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--to", action="append", default=[])
    ap.add_argument("--midi-from")
    ap.add_argument("--tag", default="")
    ap.add_argument("--voices", type=int, default=16)
    ap.add_argument("--hold", type=float, default=20.0)
    ap.add_argument("--settle", type=float, default=4.0, help="seconds left to the autoconnect before playing")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ch = a.chan - 1
    sc = {"basic": lambda: sc_basic(ch), "pc": lambda: sc_pc(ch), "mpe2": sc_mpe2,
          "mpe_lower": lambda: sc_mpe2(("lower",)), "mpe_upper": lambda: sc_mpe2(("upper",)), "mpe_noconf": lambda: sc_mpe2(("lower",), configure=False),
          "midiout": lambda: sc_midiout(ch), "load": lambda: sc_load(ch, a.voices, a.hold)}[a.scenario]()
    r = Rec("zynprobe", sc, a.midi_from)
    r.c.activate()
    for p in a.to:
        r.c.connect("zynprobe:midi_out", p)
    if a.midi_from:
        r.c.connect(a.midi_from, "zynprobe:midi_in")
    for src, dst in zip(a.outs.split(","), ("zynprobe:in_1", "zynprobe:in_2")):
        r.c.connect(src, dst)
    end = time.monotonic() + 40
    while not a.to and not r.c.get_all_connections(r.mo) and time.monotonic() < end:
        time.sleep(0.2)  # the autoconnect takes the keyboard on its next pass
    time.sleep(a.settle)
    wired = [p.name for p in r.c.get_all_connections(r.mo)]
    if not wired:
        raise SystemExit("zynprobe: no MIDI input took the keyboard port in 40 s")
    loads = []
    r.running = True
    while r.pos < r.n:
        loads.append((r.pos, r.c.cpu_load()))
        time.sleep(0.1)
    r.running = False
    sr, period = r.sr, r.c.blocksize
    r.c.deactivate()
    r.c.close()
    base = os.path.join(a.out, "%s%s" % (a.scenario, a.tag))
    sf.write(base + ".wav", r.buf[:, :r.n].T, sr)
    res = {"scenario": a.scenario, "chan": a.chan, "rate": sr, "period": period, "keyboard_wired_to": wired,
           "outs": a.outs, "sent": len(sc.ev), "windows": []}
    print("keyboard wired to %s; %d events sent at %d Hz / %d frames" % (wired, len(sc.ev), sr, period), flush=True)
    for label, t0, t1 in sc.win:
        f0, f1 = int(t0 * sr), int(t1 * sr)
        row = {"label": label, "t0": round(t0, 3), "t1": round(t1, 3)}
        row.update(ph.analyse(r.buf[0, f0:f1], sr))
        if label.startswith("onset"):  # the first sample over -60 dBFS after the note on's frame
            over = np.nonzero(np.abs(r.buf[0, f0:f1]) > 0.001)[0]
            sent = min((at for at, m in r.ev if at >= f0 - 2 and m[0] & 0xF0 == 0x90), default=f0)
            row["onset_frames"] = int(f0 + over[0] - sent) if len(over) else None
            row["onset_ms"] = round(row["onset_frames"] * 1000.0 / sr, 2) if len(over) else None
        row["xruns"] = sum(1 for p in r.xruns if f0 <= p < f1)
        ld = [l for p, l in loads if f0 <= p < f1]
        row["dsp_max"] = round(max(ld), 1) if ld else None
        row["dsp_mean"] = round(sum(ld) / len(ld), 1) if ld else None
        res["windows"].append(row)
        print("%-30s peak %6.1f rms %6.1f cen %6.0f xr %d dsp %s/%s%s  peaks %s" % (
            label, row["peak_db"], row["rms_db"], row["centroid_hz"], row["xruns"], row["dsp_mean"], row["dsp_max"],
            " onset %s ms (%s frames)" % (row["onset_ms"], row["onset_frames"]) if "onset_ms" in row else "",
            " ".join("%.1f(%.0f)" % (p[0], p[1]) for p in row["peaks"][:4])), flush=True)
    res["xruns_total"] = len(r.xruns)
    if a.midi_from:
        res["midi_in_events"] = len(r.got)
        with open(base + ".midi.txt", "w") as f:
            for at, d in r.got:
                f.write("%d\t%.4f\t%s\n" % (at, at / sr, d.hex(" ")))
        print("MIDI received from %s: %d events" % (a.midi_from, len(r.got)), flush=True)
    json.dump(res, open(base + ".json", "w"), indent=1)


if __name__ == "__main__":
    main()
