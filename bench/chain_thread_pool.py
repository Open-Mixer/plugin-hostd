#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""bench/chain_thread_pool.py: what one block of a chain that holds a plugin using clap.thread-pool costs, its worker
started with the CLAP thread pool or without it (plugin-hostd#355). Run by bench/chain-thread-pool.sh inside a private
PipeWire; never on its own.

The chain is two members, POOL_CLAP (omx-clap-core's tests/fake_pool.clap: FAKE_POOL_TASKS tasks a block, each
rendering FAKE_POOL_VOICES sine voices) and GAIN_CLAP (omx-clap-host-tests' fake.clap, its passthrough), added with chain:1 to the
daemon PLUGIN_HOSTD under require_pins 1, pin_mode strict, the pins set by pin_set with verdict=in-process and, when
POOL_WORD is cores, pool=cores on the pool plugin. Their layouts are read first from a worker of their own
(omx-clap-host's pin_layout). The workers run on the cpus CPUS (worker_env). pw-profiler records SECONDS of cycles; the
chain's node's duration per block (active to finished, the column its Timing5.plot names) is summarised:

  mode=<MODE> daemon=<version> pool_word=<w> add=<reply>,<reply> worker_pool=<on|qualified|-> thread_pool_arg=<0|1>
  blocks=<n> budget_us=<q/rate> mean_us p50_us p99_us p999_us max_us over=<blocks over the budget>

A chain the daemon refuses (resp -501, the rule before #355) is measured as it ran then: the pins set again without
pool=cores, the reply of the refused add kept in add=.
"""
import os
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import hashlib
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

POOL_ID = "org.omx-clap-host.test.pool"
GAIN_ID = "org.omx-clap-host.test.passthrough"


def env(name, default=None):
    v = os.environ.get(name, default)
    if v is None:
        sys.exit("chain_thread_pool: %s is unset" % name)
    return v


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Line:
    """a NUL-framed command socket"""

    def __init__(self, port, timeout=30):
        end = time.monotonic() + timeout
        while True:
            try:
                self.s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)
        self.buf = b""

    def send(self, line):
        self.s.sendall(line.encode() + b"\0")
        while b"\0" not in self.buf:
            chunk = self.s.recv(65536)
            if not chunk:
                raise RuntimeError("closed on %r" % line)
            self.buf += chunk
        r, self.buf = self.buf.split(b"\0", 1)
        return r.decode().strip()


def wait_line(proc, path, marker, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            break
        if os.path.exists(path) and marker in open(path, errors="replace").read():
            return
        time.sleep(0.1)
    sys.exit("chain_thread_pool: %s never said %r: %s" % (path, marker, open(path, errors="replace").read()[-2000:]))


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def layouts(host, uris, tmp):
    """the layout pin of each uri, as omx-clap-host computes it, from a worker of their own"""
    port = free_port()
    log = os.path.join(tmp, "layouts.log")
    p = subprocess.Popen([host, "-n", "-p", str(port), "-f", str(port + 1)], stdout=open(log, "w"), stderr=subprocess.STDOUT)
    try:
        wait_line(p, log, "ready!")
        c = Line(port)
        # mod-host's server takes its feedback client too before it answers
        fb = socket.create_connection(("127.0.0.1", port + 1), timeout=30)
        out = []
        for k, uri in enumerate(uris):
            r = c.send("add %s %d" % (uri, k))
            if r != "resp %d" % k:
                sys.exit("chain_thread_pool: omx-clap-host add %s -> %r" % (uri, r))
            r = c.send("pin_layout %d" % k).split()
            if len(r) != 3 or r[1] != "0":
                sys.exit("chain_thread_pool: pin_layout of %s -> %r" % (uri, r))
            out.append(r[2])
        fb.close()
        return out
    finally:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=10)


def profile(seconds, path):
    """pw-profiler for seconds, run in the directory of path, where it writes its gnuplot files too; its data rows"""
    p = subprocess.Popen(["pw-profiler", "-o", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=os.path.dirname(path))
    time.sleep(seconds)
    p.send_signal(signal.SIGINT)
    p.wait(timeout=10)
    return [l.split() for l in open(path) if l.strip() and not l.startswith("#")]


def busy_of(rows, plot, node):
    """the duration of node per cycle, active to finished, in microseconds: the column pw-profiler's Timing5.plot (Clients
    duration) names for it"""
    col = None
    for m in re.finditer(r'using (\d+) title "([^"]+)"', open(plot).read()):
        if m.group(2).split("/")[0] == node:
            col = int(m.group(1)) - 1
    if col is None:
        sys.exit("chain_thread_pool: %s is not in %s" % (node, plot))
    return [float(r[col]) for r in rows if len(r) > col and float(r[col]) > 0]


def pct(v, q):
    s = sorted(v)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def main():
    daemon, host = env("PLUGIN_HOSTD"), env("OMX_CLAP_HOST")
    pool_clap, gain_clap = os.path.abspath(env("POOL_CLAP")), os.path.abspath(env("GAIN_CLAP"))
    mode, pool_word = env("MODE"), env("POOL_WORD", "cores")
    seconds, rate, quantum = float(env("SECONDS", "60")), int(env("RATE", "48000")), int(env("QUANTUM", "256"))
    cpus, out = env("CPUS", "4-7"), env("OUT")
    tmp = tempfile.mkdtemp(prefix="chain-thread-pool.")
    clap_dir = os.path.join(tmp, "clap")
    os.makedirs(clap_dir)
    for f in (pool_clap, gain_clap):
        os.symlink(f, os.path.join(clap_dir, os.path.basename(f)))
    pool_uri = clap_address(os.path.join(clap_dir, os.path.basename(pool_clap)), POOL_ID)
    gain_uri = clap_address(os.path.join(clap_dir, os.path.basename(gain_clap)), GAIN_ID)
    lay = layouts(host, (pool_uri, gain_uri), tmp)

    conf = os.path.join(tmp, "ph.conf")
    with open(conf, "w") as f:
        f.write("require_pins 1\npin_mode strict\nclap_path %s\npin_store %s\npins_dir %s\nclap_host %s\n" %
                (clap_dir, os.path.join(tmp, "pins"), os.path.join(tmp, "pins.d"), host))
    port = free_port()
    log = os.path.join(tmp, "daemon.log")
    d = subprocess.Popen([daemon, "-c", conf, "-p", str(port), "-n"], stdout=open(log, "w"), stderr=subprocess.STDOUT,
                         env=dict(os.environ, HOME=tmp))
    try:
        wait_line(d, log, "plugin-hostd ready!")
        c = Line(port)
        version = (subprocess.run([daemon, "-V"], capture_output=True, text=True).stdout.split() or ["-"])[-1]

        def pins(word):
            for uri, path, layout, pool in ((pool_uri, pool_clap, lay[0], word), (gain_uri, gain_clap, lay[1], None)):
                line = "pin_set %s %s=%s %s verdict=in-process%s" % (uri, os.path.basename(path), sha(path), layout,
                                                                     " pool=" + pool if pool else "")
                r = c.send(line)
                if r != "resp 0":
                    sys.exit("chain_thread_pool: %s -> %r" % (line, r))

        pins(pool_word if pool_word != "none" else None)
        r = c.send("worker_env clap %s -" % cpus)
        if r != "resp 0":
            sys.exit("chain_thread_pool: worker_env -> %r" % r)
        replies = [c.send("add %s 1 chain:1" % pool_uri)]
        if replies[0] != "resp 1":
            # the rule before #355: a plugin whose pin grants the pool is refused in a chain; measure the chain as it ran
            pins(None)
            replies.append(c.send("add %s 1 chain:1" % pool_uri))
        replies.append(c.send("add %s 2 chain:1" % gain_uri))
        if replies[-1] != "resp 2" or replies[-2] != "resp 1":
            sys.exit("chain_thread_pool: the chain was not built: %s; %s" % (replies, open(log).read()[-2000:]))
        rec = next((w for w in c.send("worker_list").split()[2:] if w.endswith(":1,2")), None)
        if not rec:
            sys.exit("chain_thread_pool: no worker holds 1,2: %s" % c.send("worker_list"))
        fields = rec.split(":")
        pid, worker_pool = int(fields[1]), fields[5]
        args = open("/proc/%d/cmdline" % pid, "rb").read().decode().split("\0")
        time.sleep(2)  # the graph settles, the pool's helpers are made at activate
        rundir = os.path.join(out, mode)
        os.makedirs(rundir, exist_ok=True)
        rows = profile(seconds, os.path.join(rundir, "profiler.log"))
        busy = busy_of(rows, os.path.join(rundir, "Timing5.plot"), "effect_1")
        if len(busy) < 100:
            sys.exit("chain_thread_pool: %d blocks of %s measured" % (len(busy), node))
        budget = quantum * 1e6 / rate
        line = ("mode=%s daemon=%s pool_word=%s add=%s worker_pool=%s thread_pool_arg=%d blocks=%d budget_us=%.1f "
                "mean_us=%.1f p50_us=%.1f p99_us=%.1f p999_us=%.1f max_us=%.1f over=%d tasks=%s voices=%s cpus=%s" % (
                    mode, version.replace(" ", "_"), pool_word, ",".join(r.replace(" ", "_") for r in replies), worker_pool,
                    "--thread-pool=on" in args, len(busy), budget, statistics.fmean(busy), pct(busy, 0.5), pct(busy, 0.99),
                    pct(busy, 0.999), max(busy), sum(b > budget for b in busy), os.environ.get("FAKE_POOL_TASKS", "-"),
                    os.environ.get("FAKE_POOL_VOICES", "-"), cpus))
        print(line, flush=True)
        with open(os.path.join(out, "summary.txt"), "a") as f:
            f.write(line + "\n")
    finally:
        d.send_signal(signal.SIGTERM)
        try:
            d.wait(timeout=20)
        except subprocess.TimeoutExpired:
            d.kill()


if __name__ == "__main__":
    main()
