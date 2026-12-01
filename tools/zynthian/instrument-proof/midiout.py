#!/zynthian/venv/bin/python3
"""midiout.py --out <dir> --uri <plugin> [--conf <settings file>]: a plugin that sends MIDI, in a plugin-hostd of this
run's own (Zynthian's settings by default): notes go into its note input, and what its MIDI output port sends is
recorded event by event (zynprobe.py --midi-from)."""
import argparse, os, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True); ap.add_argument("--uri", required=True)
ap.add_argument("--conf", default="/zynthian/config/plugin-hostd.conf"); ap.add_argument("--port", type=int, default=5597)
a = ap.parse_args()
os.makedirs(a.out, exist_ok=True)
conf = os.path.join(a.out, "plugin-hostd.conf")
lines = [l for l in open(a.conf) if l.strip() and not l.startswith("#") and not l.startswith("state_root")]
open(conf, "w").write("".join(lines) + "state_root %s/state\n" % a.out)
log = open(os.path.join(a.out, "plugin-hostd.log"), "w")
p = subprocess.Popen(["plugin-hostd", "-n", "-p", str(a.port), "-c", conf], stdout=log, stderr=subprocess.STDOUT)
try:
    for _ in range(100):
        time.sleep(0.1)
        try:
            s = socket.create_connection(("127.0.0.1", a.port)); break
        except OSError:
            pass
    buf = b""
    def cmd(c):
        global buf
        s.settimeout(60); s.sendall(c.encode() + b"\0")
        while b"\0" not in buf: buf += s.recv(65536)
        r, _, buf = buf.partition(b"\0")
        print("%s => %s" % (c, r.decode()), flush=True)
        open(os.path.join(a.out, "protocol.log"), "a").write("> %s\n< %s\n" % (c, r.decode()))
        return r.decode()
    cmd("add %s 1" % a.uri)
    time.sleep(float(os.environ.get("MIDIOUT_WAIT", "3")))
    cmd("worker_list")
    ports = subprocess.run(["jack_lsp", "-t", "-p"], capture_output=True, text=True).stdout.split("\n")
    mine = {}
    for i, l in enumerate(ports):
        if l.startswith("effect_1:"):
            mine[l.strip()] = (ports[i + 1].strip(), ports[i + 2].strip())
    for k, v in mine.items(): print("  port %s  %s  %s" % (k, v[0], v[1]), flush=True)
    midi_in = [k for k, v in mine.items() if "input" in v[0] and "midi" in v[1]]
    midi_out = [k for k, v in mine.items() if "output" in v[0] and "midi" in v[1]]
    if not midi_in or not midi_out:
        raise SystemExit("midiout: the instance has no MIDI input or no MIDI output port: in %s out %s" % (midi_in, midi_out))
    subprocess.run([sys.executable, os.path.join(HERE, "zynprobe.py"), "--scenario", "midiout", "--chan", "1", "--to", midi_in[0],
                    "--midi-from", midi_out[0], "--outs", "system:capture_1,system:capture_2", "--out", a.out, "--settle", "1"])
finally:
    p.terminate(); p.wait()
