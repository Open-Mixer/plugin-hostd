#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""A sampler's whole job through plugin-hostd, one round trip per sampler and placement: its file loaded, a note
played and measured, its state saved, the daemon stopped, the state folder moved, a new daemon, the state loaded, and
the SAME file named and the SAME sound played.

    sampler-round-trip.py --out <dir> --sampler sfizz|fluida|lspx1|lspms|pianoteq|zynaddsubfx --place own|chain
                          [--hostd plugin-hostd] [--clap-host omx-clap-host] [--probe jack-instrument-probe] [--port 5593]
    sampler-round-trip.py --self-test

Each run makes its content under the state's folder, <out>/snap1/state/samples: a two-second decaying tone of 440 Hz with its third partial
(1320 Hz) 10.5 dB below it, as a WAV with an .sfz naming it (Sfizz) and as an SF2 (Fluida). The file goes to the
plugin through its file property (patch_set), and patch_get must name it. The note (A4) is recorded by
jack-instrument-probe (in_1, in_2). `state_save <out>/snap1/state`, the daemon stopped, snap1 moved to snap2, a new
daemon, the plugin added at the same placement, `state_load <out>/snap2/state`, and the note recorded again; before
the move, the same from snap1 in place.

The verdict, one row each, in <out>/rows.tsv and on stdout:
  loaded    the sound is the sample, not the plugin's default: the 1320 Hz partial within 3 dB of -10.5 dB under 440 Hz
            (Sfizz plays a sine with no file, Fluida nothing), and a silent window before the note (the level moved)
  named     patch_get names the file after the set (the plugin's answer: Sfizz names it once loaded)
  restored  the daemon restarted and the state loaded where it was saved: patch_get names the file, and the note is
            within 0.5 dB of the one saved with a correlation of at least 0.99
  portable  no saved state file names the old folder (a file under the state's folder is stored relative to it), and
            the folder moved whole, the state loaded from its new place names the file there and plays the same note

An instrument (pianoteq, zynaddsubfx) loads no file: its round trip is its sound and its state. A note is taken at its
default, then its state is changed where the instrument has a control for it (Pianoteq's volume property, 0.4 for
0.727), and the rows are:
  plays     a silent window before the note and the note above -60 dBFS
  changed   (an instrument with a change) the note moved at least 2 dB from its default: the state saved is not the default
  restored  the daemon restarted and the state loaded: the note within 0.5 dB of the one saved, and its magnitude
            spectrum correlating at least 0.99 with it (a synth's phases are free, its spectrum is not)
  portable  as for a sampler: no saved state file names the old folder, and the moved folder restores the same note
  state-read  (ZynAddSubFX, which has no control for its state) the saved state edited, the master volume 20 dB lower
            in the XML the plugin stored, and loaded: the note 20 dB lower (within 1.5 dB), so the restore reads the state

The daemon runs with no pins, its own state root and descriptors under <out>. It must run where a JACK server is: the
caller makes a private PipeWire (tests/jack_e2e.sh's way, or `unshare` as tools/zynthian/sampler-round-trip.sh does).
"""
import argparse
import math
import os
import shutil
import signal
import socket
import re
import struct
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np

RATE_CONTENT = 48000
PARTIAL_DB = -10.5          # the content's 1320 Hz partial under its 440 Hz one
PARTIAL_TOL_DB = 3.0
LEVEL_TOL_DB = 0.5
CORR_MIN = 0.99
SILENCE_DB = -90.0

SAMPLERS = {
    "sfizz": {"uri": "http://sfztools.github.io/sfizz", "prop": "http://sfztools.github.io/sfizz:sfzfile",
              "file": "tone.sfz"},
    "fluida": {"uri": "https://github.com/brummer10/Fluida.lv2", "prop": "https://github.com/brummer10/Fluida.lv2#soundfont",
               "file": "tone.sf2"},
    # LSP Sampler x1 Stereo: its first sample's file, a path port of the plugin's own that its TTL does not list
    # (plugin-hostd#417; omx-clap-core's supplement bundle lists it). Its instrument plays one note, A3 (57) by default,
    # the sample at its own pitch
    "lspx1": {"uri": "http://lsp-plug.in/plugins/lv2/sampler_stereo",
              "prop": "http://lsp-plug.in/plugins/lv2/sampler_stereo/ports#sf_0", "file": "tone440.wav", "note": 57},
    # LSP Multi-Sampler x12 Stereo: instrument 0's first sample (sf_0_0), listed by the same supplement bundle; its
    # instruments play A3 (57) by default, as Sampler x1's does
    "lspms": {"uri": "http://lsp-plug.in/plugins/lv2/multisampler_x12",
              "prop": "http://lsp-plug.in/plugins/lv2/multisampler_x12/ports#sf_0_0", "file": "tone440.wav", "note": 57},
    # instruments: no file; their state is what the round trip carries
    "pianoteq": {"uri": "https://www.modartt.com/lv2/Pianoteq9", "kind": "instrument", "note": 60,
                 "change": "patch_set %d https://www.modartt.com/lv2/Pianoteq9:volume 0.4"},
    "zynaddsubfx": {"uri": "http://zynaddsubfx.sourceforge.net", "kind": "instrument", "note": 60, "edit_db": -20.0},
}

CHANGE_MIN_DB = 2.0         # an instrument's change moves its note at least this far from the default
EDIT_TOL_DB = 1.5           # the edited state's note within this of the edit

NOTE_DEFAULT = 69           # A4: the note a sampler plays its sample at its own pitch on, unless it names another

SCENARIO = """wait 300
mark before
wait 400
midi 90 {note:02x} 64
mark note
wait 1000
midi 80 {note:02x} 00
mark release
wait 400
end
"""


def log(msg):
    print("sampler-round-trip: " + msg, file=sys.stderr, flush=True)


def tone():
    """the content's samples, float: 440 Hz and its third partial 10.5 dB under it, decaying"""
    t = np.arange(int(RATE_CONTENT * 2.0)) / RATE_CONTENT
    third = 10 ** (PARTIAL_DB / 20.0)
    return (0.5 * np.sin(2 * np.pi * 440 * t) + 0.5 * third * np.sin(2 * np.pi * 1320 * t)) * np.exp(-t * 1.5)


def write_wav(path, x):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE_CONTENT)
        w.writeframes((x * 32767).astype("<i2").tobytes())


def chunk(cid, data):
    return cid + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")


def name20(s):
    return s.encode()[:19].ljust(20, b"\0")


def write_sf2(path, x):
    """a SoundFont 2.01 of one preset, one instrument and one mono sample, its root key 69 (A4), every key mapped"""
    pcm = (x * 32767).astype("<i2")
    smpl = pcm.tobytes() + b"\0" * (46 * 2)
    info = b"INFO" + chunk(b"ifil", struct.pack("<HH", 2, 1)) + chunk(b"isng", b"EMU8000\0") + chunk(b"INAM", b"tone\0\0")
    sdta = b"sdta" + chunk(b"smpl", smpl)
    phdr = name20("tone") + struct.pack("<HHHIII", 0, 0, 0, 0, 0, 0) + name20("EOP") + struct.pack("<HHHIII", 0, 0, 1, 0, 0, 0)
    pbag = struct.pack("<HH", 0, 0) + struct.pack("<HH", 1, 0)
    pmod = b"\0" * 10
    pgen = struct.pack("<Hh", 41, 0) + struct.pack("<HH", 0, 0)                 # instrument 0, then the terminal
    inst = name20("tone") + struct.pack("<H", 0) + name20("EOI") + struct.pack("<H", 1)
    ibag = struct.pack("<HH", 0, 0) + struct.pack("<HH", 4, 0)
    imod = b"\0" * 10
    igen = (struct.pack("<HBB", 43, 0, 127) + struct.pack("<Hh", 58, 69) + struct.pack("<Hh", 54, 0)
            + struct.pack("<Hh", 53, 0) + struct.pack("<HH", 0, 0))
    n = len(pcm)
    shdr = (name20("tone") + struct.pack("<IIIIIBbHH", 0, n, 8, n - 8, RATE_CONTENT, 69, 0, 0, 1)
            + name20("EOS") + struct.pack("<IIIIIBbHH", 0, 0, 0, 0, 0, 0, 0, 0, 0))
    pdta = b"pdta" + b"".join(chunk(k, v) for k, v in ((b"phdr", phdr), (b"pbag", pbag), (b"pmod", pmod), (b"pgen", pgen),
                                                      (b"inst", inst), (b"ibag", ibag), (b"imod", imod), (b"igen", igen),
                                                      (b"shdr", shdr)))
    body = b"sfbk" + chunk(b"LIST", info) + chunk(b"LIST", sdta) + chunk(b"LIST", pdta)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", len(body)) + body)


def make_content(d):
    os.makedirs(d, exist_ok=True)
    x = tone()
    write_wav(os.path.join(d, "tone440.wav"), x)
    with open(os.path.join(d, "tone.sfz"), "w") as f:
        f.write("<region> sample=tone440.wav pitch_keycenter=69 lokey=0 hikey=127 amp_veltrack=0\n")
    write_sf2(os.path.join(d, "tone.sf2"), x)


def goertzel_db(x, rate, hz):
    n = len(x)
    if n == 0:
        return -math.inf
    k = np.arange(n)
    v = abs(np.dot(x, np.exp(-2j * np.pi * hz * k / rate))) * 2 / n
    return 20 * math.log10(v) if v > 0 else -math.inf


def db(v):
    return 20 * math.log10(v) if v > 0 else -math.inf


def analyse(rec, rate):
    """the windows of a take (interleaved in_1, in_2): the silence before, the note's RMS dBFS, its partial ratio"""
    x = rec.reshape(-1, 2)
    b0, b1 = int(0.3 * rate), int(0.7 * rate)
    n0, n1 = int(0.7 * rate), int(1.7 * rate)
    before = x[b0:b1]
    note = x[n0:n1]
    mono = note.mean(axis=1)
    # the partial ratio over the note's first 300 ms after a 20 ms onset
    a, b = int(0.02 * rate), int(0.32 * rate)
    return {"before_db": db(np.sqrt(np.mean(before ** 2))) if len(before) else -math.inf,
            "note_db": db(np.sqrt(np.mean(note ** 2))) if len(note) else -math.inf,
            "partial_db": goertzel_db(mono[a:b], rate, 1320) - goertzel_db(mono[a:b], rate, 440),
            "note": mono}


def correlation(a, b):
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    a, b = a[:n], b[:n]
    den = math.sqrt(float(np.dot(a, a)) * float(np.dot(b, b)))
    return float(np.dot(a, b)) / den if den > 0 else 0.0


def spectrum_correlation(a, b):
    """the correlation of two takes' magnitude spectra: 1.0 for the same sound at any level and any phases"""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    return correlation(np.abs(np.fft.rfft(a[:n])), np.abs(np.fft.rfft(b[:n])))


def plays(m):
    return m["before_db"] < SILENCE_DB and m["note_db"] > -60


def is_sample(m):
    return m["before_db"] < SILENCE_DB and m["note_db"] > -60 and abs(m["partial_db"] - PARTIAL_DB) <= PARTIAL_TOL_DB


class Hostd:
    """a plugin-hostd of this run's own on a private port, spoken to over the mod-host protocol"""

    def __init__(self, a, out, tag):
        self.out = out
        conf = os.path.join(out, "plugin-hostd-%s.conf" % tag)
        settings = {"clap_host": a.clap_host, "lv2_worker": "omx-clap-host", "require_pins": 0,
                    "state_root": os.path.join(out, "hostd-state"), "descriptor_dir": os.path.join(out, "descriptors"),
                    "add_timeout_ms": os.environ.get("SRT_ADD_TIMEOUT_MS", "60000")}
        # SRT_ADD_TIMEOUT_MS empty: no add_timeout_ms line, for a plugin-hostd older than the setting (0.23.10)
        settings = {k: v for k, v in settings.items() if v != ""}
        with open(conf, "w") as f:
            for k, v in settings.items():
                f.write("%s %s\n" % (k, v))
        self.logf = open(os.path.join(out, "plugin-hostd-%s.log" % tag), "w+")
        self.proc = subprocess.Popen([a.hostd, "-n", "-p", str(a.port), "-c", conf], stdout=self.logf,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        end = time.monotonic() + 20
        while time.monotonic() < end:
            self.logf.seek(0)
            if "plugin-hostd ready!" in self.logf.read():
                break
            if self.proc.poll() is not None:
                break
            time.sleep(0.05)
        else:
            raise SystemExit("plugin-hostd never said ready, see %s" % self.logf.name)
        self.sock = socket.create_connection(("127.0.0.1", a.port), timeout=5)
        self.buf = b""

    def cmd(self, line, timeout=120):
        self.sock.settimeout(timeout)
        self.sock.sendall(line.encode() + b"\0")
        while b"\0" not in self.buf:
            chunk_ = self.sock.recv(65536)
            if not chunk_:
                raise SystemExit("plugin-hostd closed the connection on: " + line)
            self.buf += chunk_
        reply, _, self.buf = self.buf.partition(b"\0")
        reply = reply.decode(errors="replace")
        with open(os.path.join(self.out, "protocol.log"), "a") as f:
            f.write("> %s\n< %s\n" % (line, reply))
        return reply

    def close(self):
        try:
            self.cmd("quit", timeout=10)
        except (OSError, SystemExit):
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait()


# SRT_GRAPH=jack: the graph is a JACK2 server's (the Zynthian Pi has no PipeWire): ports listed by jack_lsp, linked
# by jack_connect, the rate read by jack_samplerate; else PipeWire's (pw-link, pw-metadata)
JACK = os.environ.get("SRT_GRAPH") == "jack"


def graph_ports(prefix, side):
    if JACK:
        lines = subprocess.run(["jack_lsp", "-p"], capture_output=True, text=True, timeout=10).stdout.split("\n")
        want = "output" if side == "-o" else "input"
        return [lines[i].strip() for i in range(len(lines) - 1)
                if lines[i].strip().startswith(prefix + ":") and want in lines[i + 1].split("properties:")[-1]]
    out = subprocess.run(["pw-link", side], capture_output=True, text=True, timeout=10).stdout.split("\n")
    return [p.strip() for p in out if p.strip().startswith(prefix + ":")]


def link(a, b):
    subprocess.run(["jack_connect" if JACK else "pw-link", a, b], check=True, timeout=10)


def graph_rate():
    if JACK:
        return int(subprocess.run(["jack_samplerate"], capture_output=True, text=True, timeout=10).stdout.strip() or 48000)
    return int(subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.rate"], capture_output=True,
                              text=True).stdout.split("value:'")[-1].split("'")[0] or 48000)


def audio_outputs(client):
    return [p for p in graph_ports(client, "-o") if "midi" not in p.split(":", 1)[1]]


def take(a, out, client, note_port, tag):
    """the scenario played into note_port and client's first two audio outputs recorded: the analysis of the take"""
    scen = os.path.join(out, "scenario.txt")
    with open(scen, "w") as f:
        f.write(SCENARIO.format(note=SAMPLERS[a.sampler].get("note", NOTE_DEFAULT)))
    rec = os.path.join(out, "take-%s.f32" % tag)
    name = "srt_probe"
    p = subprocess.Popen([a.probe, scen, name, rec], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if p.stdout.readline().strip() != "ready":
        raise SystemExit("the probe did not start")
    outs = []
    end = time.monotonic() + 30
    while time.monotonic() < end and len(outs) < 1:
        outs = audio_outputs(client)
        time.sleep(0.05)
    if not outs:
        p.kill()
        raise SystemExit("%s has no audio output" % client)
    link("%s:midi_out" % name, note_port)
    for i, port in enumerate((outs + outs)[:2]):
        link(port, "%s:in_%d" % (name, i + 1))
    time.sleep(0.2)
    p.stdin.write("go\n")
    p.stdin.flush()
    lines = p.stdout.read()
    p.wait(30)
    with open(os.path.join(out, "take-%s.log" % tag), "w") as f:
        f.write(lines)
    rate = graph_rate()
    m = analyse(np.fromfile(rec, dtype="<f4"), rate)
    m["outs"] = outs
    # the probe's count of the server's xruns in the note's window: a take that lost cycles is not the sound
    m["xruns"] = sum(int(ln.split("xruns")[-1].split()[0]) for ln in lines.splitlines()
                     if ln.startswith("window note") and "xruns" in ln)
    return m


def sounding(a, out, client, note, tag, tries=8):
    """takes until the note sounds (a plugin may load its file after it names it: Fluida does) in a take with no xrun
    (a server that lost cycles in the note shifts and breaks it: no level or correlation is read from such a take), at
    most `tries`: the last"""
    for k in range(tries):
        m = take(a, out, client, note, tag)
        if m["note_db"] > -60 and m["xruns"] == 0:
            break
    m["takes"] = k + 1
    return m


def add(h, a, inst):
    s = SAMPLERS[a.sampler]
    line = "add %s %d place=own" % (s["uri"], inst) if a.place == "own" else "add %s %d to 7 place=chain" % (s["uri"], inst)
    reply = h.cmd(line)
    if not reply.startswith("resp %d" % inst):
        raise SystemExit("%s refused: %s" % (line, reply))
    note = h.cmd("note_input %d" % inst)
    port = note.split()[2] if note.startswith("resp 0 ") else "midi_in"
    client = "effect_%d" % inst
    return client, port if ":" in port else "%s:%s" % (client, port)


def wait_named(h, inst, prop, want, seconds):
    """patch_get until it names `want`: the reply and the ms it took, or the last reply and None"""
    t0 = time.monotonic()
    reply = ""
    while time.monotonic() - t0 < seconds:
        reply = h.cmd("patch_get %d %s" % (inst, prop))
        if want in reply:
            return reply, int((time.monotonic() - t0) * 1000)
        time.sleep(0.05)
    return reply, None


def round_trip(a):
    s = SAMPLERS[a.sampler]
    out = os.path.abspath(a.out)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    snap1, snap2 = os.path.join(out, "snap1"), os.path.join(out, "snap2")
    # the content inside the state's folder: a file under it is stored relative (lv2-as-clap-adapter spec §6.5)
    make_content(os.path.join(snap1, "state", "samples"))
    file1 = os.path.join(snap1, "state", "samples", s["file"])
    file2 = os.path.join(snap2, "state", "samples", s["file"])
    inst = 1 if a.place == "own" else 2
    rows = []

    def row(*cols):
        rows.append("\t".join(str(c) for c in cols))
        print(rows[-1], flush=True)

    h = Hostd(a, out, "1")
    try:
        client, note = add(h, a, inst)
        set_reply = h.cmd('patch_set %d %s "%s"' % (inst, s["prop"], file1))
        named1, ms1 = wait_named(h, inst, s["prop"], file1, 30)
        m1 = sounding(a, out, client, note, "saved")
        row("loaded", "PASS" if is_sample(m1) else "FAIL", "set %s" % set_reply,
            "before %.1f dBFS note %.1f dBFS partial %.1f dB (want %.1f), take %d, xruns %d" % (
                m1["before_db"], m1["note_db"], m1["partial_db"], PARTIAL_DB, m1["takes"], m1["xruns"]))
        row("named", "PASS" if ms1 is not None else "FAIL", "after set %s (%s ms)" % (named1, ms1))
        save = h.cmd("state_save %s" % os.path.join(snap1, "state"))
    finally:
        h.close()

    def restore(tag, folder, want_file):
        """a new daemon, the plugin added at the same placement, the state loaded from `folder`: the row's figures"""
        h = Hostd(a, out, tag)
        try:
            client, note = add(h, a, inst)
            load = h.cmd("state_load %s" % os.path.join(folder, "state"))
            named, ms = wait_named(h, inst, s["prop"], want_file, 30)
            m = sounding(a, out, client, note, tag)
        finally:
            h.close()
        corr = correlation(m1["note"], m["note"])
        ok = ms is not None and is_sample(m) and abs(m["note_db"] - m1["note_db"]) <= LEVEL_TOL_DB and corr >= CORR_MIN
        return ok, "save %s load %s; names %s (%s ms); note %.1f -> %.1f dBFS (%.2f dB) correlation %.4f partial %.1f dB" % (
            save, load, named, ms, m1["note_db"], m["note_db"], m["note_db"] - m1["note_db"], corr, m["partial_db"])

    # restored: the daemon restarted, the state loaded where it was saved
    ok, figures = restore("restored", snap1, file1)
    row("restored", "PASS" if ok else "FAIL", figures)
    # portable: the folder moved whole, the state loaded from its new place; and no saved file names the old folder
    os.rename(snap1, snap2)
    stored = []
    for root, _dirs, files in os.walk(os.path.join(snap2, "state")):
        for f in files:
            if f.endswith(".clapstate") and snap1.encode() in open(os.path.join(root, f), "rb").read():
                stored.append(f)
    ok, figures = restore("moved", snap2, file2)
    row("portable", "PASS" if ok and not stored else "FAIL",
        "state files naming the old folder: %s; %s" % (", ".join(stored) or "none", figures))
    with open(os.path.join(out, "rows.tsv"), "w") as f:
        f.write("\n".join("%s\t%s\t%s" % (a.sampler, a.place, r) for r in rows) + "\n")
    return 0 if all(r.split("\t")[1] == "PASS" for r in rows) else 1


def state_files(folder):
    out = []
    for root, _dirs, files in os.walk(folder):
        out += [os.path.join(root, f) for f in files if f.endswith(".clapstate")]
    return out


ZYN_VOLUME = re.compile(rb'(name=\\?"volume\\?" value=\\?")(-?[0-9.]+)(\\?" exact_value=\\?")0x([0-9A-Fa-f]{8})')


def edit_zyn_volume(path, delta_db):
    """the master volume (dB, the first par_real named volume: MASTER's) of a ZynAddSubFX state moved by delta_db, its
    value and its exact_value (the float's bits, which the plugin reads first): the new dB, or None for no such field"""
    text = open(path, "rb").read()
    m = ZYN_VOLUME.search(text)
    if not m:
        return None
    new = struct.unpack(">f", bytes.fromhex(m.group(4).decode()))[0] + delta_db
    rep_ = m.group(1) + ("%.5f" % new).encode() + m.group(3) + b"0x" + struct.pack(">f", new).hex().upper().encode()
    with open(path, "wb") as f:
        f.write(text[:m.start()] + rep_ + text[m.end():])
    return new


def instrument_round_trip(a):
    s = SAMPLERS[a.sampler]
    out = os.path.abspath(a.out)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    snap1, snap2, snap3 = (os.path.join(out, k) for k in ("snap1", "snap2", "snap3"))
    os.makedirs(snap1)
    inst = 1 if a.place == "own" else 2
    rows = []

    def row(*cols):
        rows.append("\t".join(str(c) for c in cols))
        print(rows[-1], flush=True)

    h = Hostd(a, out, "1")
    try:
        client, note = add(h, a, inst)
        m0 = sounding(a, out, client, note, "default")
        if "change" in s:
            change = h.cmd(s["change"] % inst)
            m1 = sounding(a, out, client, note, "saved")
        else:
            m1 = m0
        row("plays", "PASS" if plays(m1) else "FAIL", "before %.1f dBFS note %.1f dBFS, take %d, xruns %d" % (
            m1["before_db"], m1["note_db"], m1["takes"], m1["xruns"]))
        if "change" in s:
            moved = m1["note_db"] - m0["note_db"]
            row("changed", "PASS" if abs(moved) >= CHANGE_MIN_DB else "FAIL",
                "%s: note %.1f -> %.1f dBFS (%.2f dB)" % (change, m0["note_db"], m1["note_db"], moved))
        save = h.cmd("state_save %s" % os.path.join(snap1, "state"))
    finally:
        h.close()

    def restore(tag, folder):
        h = Hostd(a, out, tag)
        try:
            client, note = add(h, a, inst)
            load = h.cmd("state_load %s" % os.path.join(folder, "state"))
            m = sounding(a, out, client, note, tag)
        finally:
            h.close()
        return m, load

    def same(tag, folder):
        m, load = restore(tag, folder)
        corr = spectrum_correlation(m1["note"], m["note"])
        ok = plays(m) and abs(m["note_db"] - m1["note_db"]) <= LEVEL_TOL_DB and corr >= CORR_MIN
        return ok, "save %s load %s; note %.1f -> %.1f dBFS (%.2f dB) spectrum correlation %.4f" % (
            save, load, m1["note_db"], m["note_db"], m["note_db"] - m1["note_db"], corr)

    ok, figures = same("restored", snap1)
    row("restored", "PASS" if ok else "FAIL", figures)
    os.rename(snap1, snap2)
    stored = [os.path.basename(f) for f in state_files(snap2) if snap1.encode() in open(f, "rb").read()]
    ok, figures = same("moved", snap2)
    row("portable", "PASS" if ok and not stored else "FAIL",
        "state files naming the old folder: %s; %s" % (", ".join(stored) or "none", figures))
    if "edit_db" in s:
        shutil.copytree(snap2, snap3)
        edited = [f for f in state_files(snap3) if edit_zyn_volume(f, s["edit_db"]) is not None]
        m, load = restore("edited", snap3)
        moved = m["note_db"] - m1["note_db"]
        row("state-read", "PASS" if edited and plays(m) and abs(moved - s["edit_db"]) <= EDIT_TOL_DB else "FAIL",
            "master volume %+.1f dB in %s; load %s; note %.1f -> %.1f dBFS (%.2f dB, want %+.1f)" % (
                s["edit_db"], ", ".join(os.path.basename(f) for f in edited) or "no state naming it", load,
                m1["note_db"], m["note_db"], moved, s["edit_db"]))
    with open(os.path.join(out, "rows.tsv"), "w") as f:
        f.write("\n".join("%s\t%s\t%s" % (a.sampler, a.place, r) for r in rows) + "\n")
    return 0 if all(r.split("\t")[1] == "PASS" for r in rows) else 1


def self_test():
    """the oracle reports absence: silence is no sample, a sine is not the sample, another take does not correlate"""
    rate = 48000
    fails = 0

    def check(cond, what):
        nonlocal fails
        print(("ok   " if cond else "FAIL ") + what)
        fails += not cond

    x = tone()
    take_ = np.zeros(int(2.1 * rate))
    take_[int(0.7 * rate):int(0.7 * rate) + len(x)] += x[:len(take_) - int(0.7 * rate)]
    rec = np.repeat(take_, 2).astype("<f4")
    m = analyse(rec, rate)
    check(is_sample(m), "the content's tone is the sample: note %.1f dBFS partial %.1f dB" % (m["note_db"], m["partial_db"]))
    check(not is_sample(analyse(np.zeros_like(rec), rate)), "silence is no sample")
    t = np.arange(len(take_)) / rate
    sine = np.where((t >= 0.7), 0.3 * np.sin(2 * np.pi * 440 * t), 0.0)
    ms = analyse(np.repeat(sine, 2).astype("<f4"), rate)
    check(not is_sample(ms), "a plain 440 Hz sine (Sfizz with no file) is not the sample: partial %.1f dB" % ms["partial_db"])
    loud = np.where((t >= 0.3), 0.3 * np.sin(2 * np.pi * 440 * t), 0.0)
    check(not is_sample(analyse(np.repeat(loud, 2).astype("<f4"), rate)), "a take that is not silent before the note fails")
    check(correlation(m["note"], m["note"]) > 0.9999, "a take correlates with itself")
    check(correlation(m["note"], ms["note"]) < CORR_MIN, "the sample does not correlate with the sine: %.3f" %
          correlation(m["note"], ms["note"]))
    check(abs(analyse(rec * 0.5, rate)["note_db"] - m["note_db"] + 6.02) < 0.05, "half the level reads 6.02 dB lower")
    # an instrument's oracle: its sound at another level and phases is the same spectrum, another sound is not
    shifted = np.repeat(np.where(t >= 0.7, 0.15 * np.sin(2 * np.pi * 440 * t + 1.0), 0.0), 2).astype("<f4")
    check(spectrum_correlation(ms["note"], analyse(shifted, rate)["note"]) >= CORR_MIN,
          "the same sine at half the level and another phase has the same spectrum: %.4f" %
          spectrum_correlation(ms["note"], analyse(shifted, rate)["note"]))
    check(spectrum_correlation(m["note"], ms["note"]) < CORR_MIN, "the sample's spectrum is not the sine's: %.4f" %
          spectrum_correlation(m["note"], ms["note"]))
    check(plays(m) and not plays(analyse(np.zeros_like(rec), rate)), "the tone plays, silence does not")
    zs = '<par_real name="volume" value="-6.66667" exact_value="0xC0D55556" />'.encode()
    with tempfile.NamedTemporaryFile(suffix=".clapstate", delete=False) as f:
        f.write(b"x " + zs + b" y")
    new = edit_zyn_volume(f.name, -20.0)
    text = open(f.name, "rb").read()
    os.unlink(f.name)
    check(new is not None and abs(new + 26.6667) < 1e-3 and b'value="-26.66667"' in text and
          struct.pack(">f", new).hex().upper().encode() in text, "the master volume edit moves the value and its bits: %s" % text)
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--sampler", choices=sorted(SAMPLERS))
    ap.add_argument("--place", choices=("own", "chain"))
    ap.add_argument("--hostd", default="plugin-hostd")
    ap.add_argument("--clap-host", default="omx-clap-host")
    ap.add_argument("--probe", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "jack-instrument-probe"))
    ap.add_argument("--port", type=int, default=5593)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not (a.out and a.sampler and a.place):
        ap.error("--out, --sampler and --place are required")
    if SAMPLERS[a.sampler].get("kind") == "instrument":
        return instrument_round_trip(a)
    return round_trip(a)


if __name__ == "__main__":
    sys.exit(main())
