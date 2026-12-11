#!/usr/bin/env python3
"""MIDI 2.0 into real instruments through plugin-hostd, beside the MIDI 1.0 path, measured at their outputs (#363).

    ump-instrument-proof.py --out <dir> --rate <hz> --plugin <name>=<add uri> [--plugin ...] [--port 5593]

The JACK server (jackd, the dummy driver at --rate) is the caller's. For each plugin, twice:

- ump: plugin-hostd started with OMX_CLAP_UMP_INPUT=alsa, so its omx-clap-host worker reads the instance's notes from a
  port of its own on the ALSA sequencer (note_input answers alsa-seq:<client>:<port>). omx-clap-host-tests' ump_seq_send,
  a virtual MIDI 2.0 device, plays the scenario below as UMP into that port.
- midi1: plugin-hostd without it; jack-instrument-probe plays the same scenario as the MIDI 1.0 bytes the UMP
  specification's default translation makes of it into the instance's JACK midi_in.

jack-instrument-probe (beside this file, built next to it) records the instrument's first two outputs from the start of
the scenario, and the windows are measured on that take, placed on the first note's onset (the first sample above
-80 dBFS is the scenario's 300 ms) so the two paths' different start latencies do not move them: level (peak and RMS
dBFS of both channels) and pitch (the fundamental of channel 1, by the YIN difference function on the take decimated
to 48 kHz, which a piano's strong second partial does not fool as it fools a zero-crossing count). Every window is one
line of <out>/windows.tsv: rate, plugin, mode, window, peak, rms, hz, and the server's xruns over the whole take. The
takes are measured once every instance is gone, never beside one that plays. The judgement is the caller's
(ump-instrument-check.py).

The scenario, key 69 (A4, 440 Hz) on channel 1, each window 150 ms after the event before it, 300 ms long:
  v8000       note on, velocity 0x8000 (MIDI 1.0: 64)
  v81ff       note on, velocity 0x81ff (MIDI 1.0: 64 too: the two differ below the 7 bits MIDI 1.0 keeps)
  bend_other  key 69 held, a per-note pitch bend of +12 semitones on key 70, which is not playing
  bend_own    the same bend on key 69 (MIDI 1.0 has no form for it: nothing is sent)
  chan_bend   a channel pitch bend to the top (MIDI 1.0: e0 7f 7f), then key 69
"""
import argparse
import array
import importlib.util
import math
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("instrument_proof", os.path.join(HERE, "instrument-proof.py"))
proof = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(proof)

PROBE = proof.PROBE
SENDER = os.environ.get("UMP_SEQ_SEND", "/usr/libexec/omx-clap-host/tests/ump_seq_send")
KEY, OTHER = 69, 70


def ump4(status, index, lo, w1):
    """a MIDI 2.0 channel voice packet, group 0, channel 1: its two words

    PRE: status is 0 to 15, index and lo 0 to 255, w1 a 32-bit word.
    POST: (word 0, w1); nothing is written.
    """
    assert 0 <= status <= 15 and 0 <= index <= 255 and 0 <= lo <= 255 and 0 <= w1 <= 0xffffffff
    return (0x40000000 | status << 20 | index << 8 | lo, w1)


# (ms, UMP packet or None, MIDI 1.0 bytes or None): the one scenario both paths play
EVENTS = [
    (300, ump4(0x9, KEY, 0, 0x80000000), "90 45 40"),
    (800, ump4(0x8, KEY, 0, 0x00000000), "80 45 00"),
    (1000, ump4(0x9, KEY, 0, 0x81ff0000), "90 45 40"),
    (1500, ump4(0x8, KEY, 0, 0x00000000), "80 45 00"),
    (1700, ump4(0x9, KEY, 0, 0x80000000), "90 45 40"),
    (1850, ump4(0x6, OTHER, 0, 0xa0000000), None),      # per-note pitch bend, +12 of 48 semitones
    (2350, ump4(0x6, KEY, 0, 0xa0000000), None),
    (2850, ump4(0x8, KEY, 0, 0x00000000), "80 45 00"),
    (3050, ump4(0xe, 0, 0, 0xffffffff), "e0 7f 7f"),     # channel pitch bend, the top
    (3100, ump4(0x9, KEY, 0, 0x80000000), "90 45 40"),
    (3600, ump4(0x8, KEY, 0, 0x00000000), "80 45 00"),
    (3650, ump4(0xe, 0, 0, 0x80000000), "e0 00 40"),     # the centre again
]
WINDOWS = [("v8000", 450), ("v81ff", 1150), ("bend_other", 2000), ("bend_own", 2500), ("chan_bend", 3250)]
WINDOW_MS, END_MS = 300, 3900


def probe_steps(midi):
    """the probe's scenario: with midi the MIDI 1.0 bytes in time order, then the scenario's end

    PRE: none.
    POST: the steps, "mark take" first and "end" last; nothing is written.
    """
    steps, now = ["mark take"], 0
    for t, _, b in (EVENTS if midi else []):
        if b is None:
            continue
        if t > now:
            steps.append("wait %d" % (t - now))
            now = t
        steps.append("midi " + b)
    # the UMP run starts later than the probe (ump_seq_send's 50 ms, a period): the take runs on past the end
    steps += ["wait %d" % (END_MS + 500 - now), "end"]
    return steps


def take_read(path):
    """the probe's take: channel 1 and channel 2, float32 interleaved

    PRE: path names a readable file.
    POST: the two channels; nothing is written.
    """
    assert os.path.isfile(path), path
    a = array.array("f")
    with open(path, "rb") as f:
        a.frombytes(f.read())
    return a[0::2], a[1::2]


def pitch(x, rate):
    """the fundamental of x (one channel) in Hz by YIN: decimated to 48 kHz by block means, the cumulative mean
    normalised difference of 2048 samples over the lags of 2000 Hz to 200 Hz, its first dip under 0.15 refined by a
    parabola; nan when none dips

    PRE: rate > 0.
    POST: the pitch in Hz, or nan; nothing is written.
    """
    assert rate > 0
    step = max(1, int(rate) // 48000)
    y = [sum(x[i:i + step]) / step for i in range(0, len(x) - step + 1, step)]
    n, lo, hi = 2048, 24, 240
    if len(y) < n + hi:
        return float("nan")
    mid = (len(y) - n - hi) // 2
    y = y[mid:mid + n + hi]
    d = [0.0] * (hi + 1)
    for tau in range(1, hi + 1):
        d[tau] = sum((y[i] - y[i + tau]) ** 2 for i in range(n))
    cm, run = [1.0] * (hi + 1), 0.0
    for tau in range(1, hi + 1):
        run += d[tau]
        cm[tau] = d[tau] * tau / run if run > 0 else 1.0
    for tau in range(lo, hi):
        if cm[tau] < 0.15:
            while tau + 1 < hi and cm[tau + 1] < cm[tau]:
                tau += 1
            a, b, c = cm[tau - 1], cm[tau], cm[tau + 1]
            den = a - 2 * b + c
            shift = 0.5 * (a - c) / den if den else 0.0
            return 48000.0 / (tau + shift)
    return float("nan")


def windows(path, rate):
    """each window's peak and RMS dBFS (both channels) and channel 1's pitch, placed on the first note's onset

    PRE: path names a readable take; rate > 0.
    POST: a dict of the windows that fit in the take, empty when it is silent; nothing is written.
    """
    assert int(rate) > 0
    l, r = take_read(path)
    rate = int(rate)
    onset = next((i for i in range(len(l)) if abs(l[i]) > 1e-4 or abs(r[i]) > 1e-4), None)
    out = {}
    if onset is None:
        return out
    t0 = onset - EVENTS[0][0] * rate // 1000
    for name, start in WINDOWS:
        a, b = t0 + start * rate // 1000, t0 + (start + WINDOW_MS) * rate // 1000
        if a < 0 or b > len(l):
            continue
        both = list(l[a:b]) + list(r[a:b])
        peak = max(abs(v) for v in both)
        rms = math.sqrt(sum(v * v for v in both) / len(both))
        db = lambda v: 20 * math.log10(v) if v > 0 else float("-inf")
        out[name] = {"peak": "%.2f" % db(peak), "rms": "%.2f" % db(rms), "hz": "%.1f" % pitch(l[a:b], rate)}
    return out


def play(host, client, out_ports, note, mode, out, label, rate):
    """one take of the scenario through the probe, by MIDI 1.0 bytes (mode midi1) or by UMP packets (mode ump).

    PRE: mode is ump or midi1; out is a directory.
    POST: (the take's file, the server's xruns in it); SystemExit when the probe or the sender fails.
    """
    assert mode in ("ump", "midi1") and os.path.isdir(out)
    path = os.path.join(out, "probe-%s.txt" % label)
    with open(path, "w") as f:
        f.write("\n".join(probe_steps(mode == "midi1")) + "\n")
    take = os.path.join(out, "take-%s.f32" % label)
    p = subprocess.Popen([PROBE, path, "ump_probe", take], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if p.stdout.readline().strip() != "ready":
        raise SystemExit("the probe did not start")
    for src, dst in zip(out_ports, ("ump_probe:in_1", "ump_probe:in_2")):
        subprocess.run(["jack_connect", src, dst], check=True)
    sender = None
    if mode == "midi1":
        subprocess.run(["jack_connect", "ump_probe:midi_out", note], check=True)
    else:
        scen = os.path.join(out, "ump-%s.txt" % label)
        with open(scen, "w") as f:
            for t, (w0, w1), _ in EVENTS:
                f.write("%d %08x %08x\n" % (t, w0, w1))
    p.stdin.write("go\n")
    p.stdin.flush()
    if mode == "ump":
        # ump_seq_send schedules its first packet 50 ms after its queue starts: the windows are 150 ms after the events
        sender = subprocess.Popen([SENDER, "-f", scen, note], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    xruns = "nan"
    for line in p.stdout:
        w = line.split()
        if w[:2] == ["window", "take"]:
            xruns = dict(zip(w[2::2], w[3::2])).get("xruns", "nan")
        if w[:1] == ["done"]:
            break
    p.wait(10)
    if sender:
        err = sender.communicate(timeout=20)[1]
        if sender.returncode != 0:
            raise SystemExit("ump_seq_send failed: " + err)
    return take, xruns


def main():
    """the proof: each plugin played by UMP and by MIDI 1.0 through the daemon, its windows appended to windows.tsv.

    PRE: none (the arguments are argparse's).
    POST: windows.tsv under --out holds a row per window of every take.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rate", required=True)
    ap.add_argument("--plugin", action="append", required=True, help="<name>=<add uri>")
    ap.add_argument("--port", type=int, default=5593)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rows = open(os.path.join(a.out, "windows.tsv"), "a")
    takes = []
    for mode in ("ump", "midi1"):
        if mode == "ump":
            os.environ["OMX_CLAP_UMP_INPUT"] = "alsa"
        else:
            os.environ.pop("OMX_CLAP_UMP_INPUT", None)
        run_dir = os.path.join(a.out, "%s-%s" % (a.rate, mode))
        os.makedirs(run_dir, exist_ok=True)
        host = proof.hostd(run_dir, a.port, {})
        try:
            for n, spec in enumerate(a.plugin):
                name, uri = spec.split("=", 1)
                reply = host.cmd("add %s %d" % (uri, n), timeout=120)
                if reply != "resp %d" % n:
                    raise SystemExit("%s: add refused: %s" % (name, reply))
                client = "effect_%d" % n
                end = time.monotonic() + 30
                while time.monotonic() < end:
                    outs = [p for p in proof.jack_ports(client, ["output"]) if "audio" in proof.jack_types(p)]
                    if len(outs) >= 2:
                        break
                    time.sleep(0.05)
                else:
                    raise SystemExit("%s has no audio outputs" % client)
                note = host.cmd("note_input %d" % n).split()
                if len(note) != 3 or note[:2] != ["resp", "0"]:
                    raise SystemExit("%s: note_input answered %s" % (name, " ".join(note)))
                port = note[2]
                if mode == "ump" and not port.startswith("alsa-seq:"):
                    raise SystemExit("%s: note_input %s with OMX_CLAP_UMP_INPUT=alsa" % (name, port))
                port = port[len("alsa-seq:"):] if mode == "ump" else "%s:%s" % (client, port)
                print("ump-instrument-proof: %s %s %s: notes into %s" % (a.rate, name, mode, port), flush=True)
                time.sleep(1.0)
                take, xruns = play(host, client, outs[:2], port, mode, run_dir, name, a.rate)
                takes.append((name, mode, take, xruns))
                host.cmd("remove %d" % n)
        finally:
            host.close()
    # measured once nothing plays: a measurement beside a running take would take the server's time and make it xrun
    for name, mode, take, xruns in takes:
        res = windows(take, a.rate)
        for win, _ in WINDOWS:
            kv = res.get(win, {})
            row = [a.rate, name, mode, win, kv.get("peak", "nan"), kv.get("rms", "nan"), kv.get("hz", "nan"), xruns]
            rows.write("\t".join(row) + "\n")
            print("ump-instrument-proof: " + " ".join(row), flush=True)
    rows.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
