#!/zynthian/venv/bin/python3
"""One instrument run through a private plugin-hostd: own, or chain head with an effect after it.

    session.py --out <dir> --uri <synth> [--fx <uri> --fx-param '<sym> <val>'] [--port 5591]
               [--only start,velocity,poly,bend,sustain,anoff,mpe] [--spectral cc,pc,mpe_lower,...]
               [--param '<sym> <val>'] [--conf key=value]

Uses instrument-proof.py's hostd and scenarios (C probe: level, pitch, xruns, DSP, per-thread CPU) and
phprobe.py (spectral windows, several notes at once). Everything it starts it stops.
"""
import argparse
import importlib.util
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ip", os.path.join(HERE, "instrument-proof.py"))
ip = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ip)


class R(ip.run):
    def start(self):
        a = self.a
        t0 = time.monotonic()
        extra = dict(kv.split("=", 1) for kv in a.conf)
        self.host = ip.hostd(self.out, a.port, extra)
        t_ready = time.monotonic()
        reply = self.host.cmd("add %s 1" % a.uri, timeout=120)
        t_add = time.monotonic()
        if not reply.startswith("resp 1"):
            raise SystemExit("add refused: " + reply)
        self.client = "effect_1"
        self.extra_notes = []
        if a.fx:
            r2 = self.host.cmd("add %s 2" % a.fx, timeout=120)
            ip.log("add fx -> %s" % r2)
            rc = self.host.cmd("chain 1 1 2", timeout=120)
            ip.log("chain 1 1 2 -> %s" % rc)
            self.row("chain", rc)
            time.sleep(2.0)
            for p in a.fx_param:
                ip.log("param_set 2 %s -> %s" % (p, self.host.cmd("param_set 2 %s" % p)))
        wl = self.host.cmd("worker_list")
        ip.log("worker_list -> %s" % wl)
        self.row("worker_list", wl)
        note = self.host.cmd("note_input 1")
        ip.log("note_input 1 -> %s" % note)
        self.note_port = None
        if note.startswith("resp 0 ") and note.split()[2] != "-":
            self.note_port = note.split()[2]
            if ":" not in self.note_port:
                self.note_port = "%s:%s" % (self.client, self.note_port)
        end = time.monotonic() + 60
        while time.monotonic() < end:
            self.outs = ip.jack_ports(self.client, ["output"])
            audio_outs = [p for p in self.outs if "audio" in ip.jack_types(p)]
            if len(audio_outs) >= 2:
                break
            time.sleep(0.05)
        else:
            raise SystemExit("no audio outputs on %s" % self.client)
        t_ports = time.monotonic()
        self.audio_outs = audio_outs[:2]
        if not self.note_port:
            ins = [p for p in ip.jack_ports(self.client, ["input"]) if "midi" in ip.jack_types(p)]
            self.note_port = ins[0] if ins else None
        if not self.note_port:
            raise SystemExit("the instrument has no note input")
        ip.log("ports of the run: all=%s" % ip.jack_ports(self.client, []))
        self.row("start", "add_ms", "%.0f" % ((t_add - t_ready) * 1000), "ports_ms", "%.0f" % ((t_ports - t0) * 1000),
                 "note_port", self.note_port, "outs", ",".join(self.audio_outs))
        ip.log("started: %s, notes into %s, out %s" % (self.client, self.note_port, self.audio_outs))
        time.sleep(1.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--uri", required=True)
    ap.add_argument("--fx")
    ap.add_argument("--fx-param", action="append", default=[])
    ap.add_argument("--port", type=int, default=5591)
    ap.add_argument("--only", default="start,velocity,poly,bend,sustain,anoff,mpe")
    ap.add_argument("--poly", default="1,8,16,32")
    ap.add_argument("--spectral", default="")
    ap.add_argument("--param", action="append", default=[])
    ap.add_argument("--conf", action="append", default=[])
    ap.add_argument("--preset-name", help="load the plugin's preset of this name (preset_list/preset_get)")
    ap.add_argument("--cmd", action="append", default=[], help="a protocol line sent after the start")
    a = ap.parse_args()
    a.host = "hostd"
    os.makedirs(a.out, exist_ok=True)
    r = R(a)
    only = a.only.split(",")
    try:
        r.start()
        for p in a.param:
            ip.log("param_set 1 %s -> %s" % (p, r.host.cmd("param_set 1 %s" % p)))
        if a.preset_name:
            n = r.host.cmd("preset_list 1", timeout=60)
            ip.log("preset_list 1 -> %s" % n)
            key = None
            if n.startswith("resp ") and int(n.split()[1]) > 0:
                lst = open(os.path.join(a.out, "presets.txt"), "w")
                for i in range(int(n.split()[1])):
                    g = r.host.cmd("preset_get 1 %d" % i)
                    lst.write(g + "\n")
                    w = g.split(" ", 3)
                    if len(w) == 4 and a.preset_name.lower() in w[3].lower():
                        key = w[2]
                        ip.log("preset %d: %s" % (i, g))
                        break
            if key:
                rl = r.host.cmd("preset_load 1 %s" % key, timeout=60)
                ip.log("preset_load 1 %s -> %s" % (key, rl))
                r.row("preset_load", key, rl)
                time.sleep(1.0)
            else:
                ip.log("preset %s not found" % a.preset_name)
        for c in a.cmd:
            ip.log("%s -> %s" % (c, r.host.cmd(c, timeout=30)))
        if "velocity" in only:
            r.play("velocity", ip.sc_velocity())
        if "poly" in only:
            r.play("poly", ip.sc_poly([int(x) for x in a.poly.split(",")]))
        if "bend" in only:
            r.play("bend", ip.sc_bend())
        if "sustain" in only:
            r.play("sustain", ip.sc_sustain())
        if "anoff" in only:
            r.play("anoff", ip.sc_anoff())
        if "mpe" in only:
            r.play("mpe", ip.sc_mpe())
        for s in [x for x in a.spectral.split(",") if x]:
            ip.log("spectral %s" % s)
            subprocess.run([sys.executable, os.path.join(HERE, "phprobe.py"), "--scenario", s, "--notes",
                            r.note_port, "--outs", ",".join(r.audio_outs), "--out", a.out], check=False)
        r.row("worker_list_end", r.host.cmd("worker_list"))
    finally:
        r.stop()
        import shutil
        shutil.rmtree(os.path.join(a.out, "state"), ignore_errors=True)


if __name__ == "__main__":
    main()
