#!/usr/bin/env python3
"""addcheck.py <conf-lines-file> <add line>...: a private plugin-hostd, each add line sent, then what exists: workers, JACK clients."""
import os, socket, subprocess, sys, tempfile, time
conf_src, adds = sys.argv[1], sys.argv[2:]
d = tempfile.mkdtemp(prefix="addcheck-")
conf = os.path.join(d, "ph.conf")
open(conf, "w").write(open(conf_src).read() + "state_root %s/state\n" % d)
log = open(os.path.join(d, "phd.log"), "w+")
p = subprocess.Popen(["plugin-hostd", "-n", "-p", "5599", "-c", conf], stdout=log, stderr=subprocess.STDOUT)
try:
    for _ in range(100):
        time.sleep(0.1)
        try:
            s = socket.create_connection(("127.0.0.1", 5599)); break
        except OSError:
            pass
    buf = b""
    def cmd(c):
        global buf
        s.settimeout(60); t0 = time.time(); s.sendall(c.encode() + b"\0")
        while b"\0" not in buf: buf += s.recv(65536)
        r, _, buf = buf.partition(b"\0")
        print("  %-60s => %s (%.0f ms)" % (c[:60], r.decode()[:200], (time.time() - t0) * 1000)); return r.decode()
    for a in adds:
        cmd(a)
        time.sleep(3)
        cmd("worker_list")
        w = subprocess.run("pgrep -c omx-clap-host; jack_lsp | grep -cE '^(effect|omx|ph)'", shell=True, capture_output=True, text=True).stdout.split()
        print("  workers running: %s, hosted JACK ports: %s" % (w[0], w[1] if len(w) > 1 else "?"))
finally:
    p.terminate(); p.wait()
    log.seek(0); print("  daemon log: " + log.read().replace("\n", " | ")[:700])
    for root, _, files in os.walk(os.path.join(d, "state")):
        for f in files:
            if f.endswith(".log"):
                print("  " + f + ": " + open(os.path.join(root, f)).read()[-500:].replace("\n", " | "))
