"""How long a scene of plugins takes to load, to load again over the running one and to switch a ZS3, and the memory it
holds, in each host (plugin-hostd#198). Every host runs the same scene on the same private JACK server, driven with the
calls Zynthian makes: an add, its ports and values, its preset, the values of the snapshot, the connections. The table names
every cell where plugin-hostd is not the best. bench.py starts the server and the hosts and reads the processes."""

import argparse
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench  # noqa: E402

HOSTS = {"base": "plugin-hostd (base)", "H2": "plugin-hostd", "H3": "mod-host", "H4": "jalv"}
OURS = "H2"
VALUES_A_LINE = 64  # param_set_many takes no more
SETTLE_S = 2.0
LISTING = "list"  # a JACK client of the bench's own (jack_lsp) opened, asked and closed, which no cell counts
CELLS = (("load", "load ms"), ("reload", "reload ms"), ("zs3", "ZS3 ms"), ("mb", "MB"), ("mb_all", "MB with the server's"), ("dsp", "DSP %"))


def scene_chains(scene):
    """the chains of one scene of scenes.json, its `repeat` applied. Pre: at least one chain with one plugin"""
    chains = scene["chains"] * scene.get("repeat", 1)
    if not chains or not all(chains):
        raise ValueError("a scene needs at least one chain and one plugin in each")
    return chains


def control_inputs(text):
    """[(symbol, minimum, maximum, default)] of the control inputs lv2info prints that a controller may set. A port with no
    range, one that is notOnGUI (plugin-hostd refuses it) and one that is no number are left out"""
    out = []
    for block in text.split("\tPort ")[1:]:
        f = {}
        for line in block.splitlines()[1:]:
            k, sep, v = line.strip().partition(":")
            if sep and v.startswith(" "):
                f[k] = v.strip()
        if "ControlPort" not in block or "#InputPort" not in block or "notOnGUI" in block:
            continue
        try:
            lo, hi, dflt = (float(f[k]) for k in ("Minimum", "Maximum", "Default"))
        except (KeyError, ValueError):
            continue
        if lo < hi and f.get("Symbol"):
            out.append((f["Symbol"], lo, hi, dflt, "#integer" in block or "#toggled" in block or "#enumeration" in block))
    return out


def values(ports, k):
    """{symbol: text} of snapshot `k`: the default moved a k-th of the way to the farther end of its range, whole for a
    port that takes whole numbers. Pre: k >= 1. Post: every value lies in its port's range"""
    if k < 1:
        raise ValueError("values: k is 1 or more, not %r" % (k,))
    out = {}
    for sym, lo, hi, dflt, whole in ports:
        far = hi if hi - dflt >= dflt - lo else lo
        v = dflt + (far - dflt) / (k + 3.0)
        v = min(max(round(v) if whole else v, lo), hi)
        out[sym] = "%.6g" % v
    return out


def set_lines(host, inst, vals):
    """the lines that set `vals` in one instance: plugin-hostd takes many in a line, mod-host one"""
    pairs = list(vals.items())
    if host == "H3":
        return ["param_set %d %s %s" % (inst, s, v) for s, v in pairs]
    return ["param_set_many %d %s" % (inst, " ".join("%s %s" % p for p in pairs[i:i + VALUES_A_LINE]))
            for i in range(0, len(pairs), VALUES_A_LINE)]


def best_misses(rows):
    """[(scene, cell, ours, best host, its value)] of every cell where plugin-hostd is not the best: `rows` is {(scene,
    host): {cell: number or None}}. A cell a host did not measure is no rival; one plugin-hostd did not measure is a miss"""
    out = []
    for (scene, host), row in rows.items():
        if host != OURS:
            continue
        for cell, _ in CELLS:
            rivals = [(r[cell], h) for (s, h), r in rows.items()
                      if s == scene and h not in (OURS, "base") and r.get(cell) is not None]
            if rivals and (row.get(cell) is None or min(rivals)[0] < row[cell]):
                out.append((scene, cell, row.get(cell), min(rivals)[1], min(rivals)[0]))
    return out


class Clock:
    """the time of each step, summed over the plugins of one operation, in ms"""

    def __init__(self):
        self.ms = {}

    def run(self, step, fn, *args):
        t = time.monotonic()
        out = fn(*args)
        self.ms[step] = self.ms.get(step, 0.0) + (time.monotonic() - t) * 1000.0
        return out


class Scene:
    """one scene in one host: `host` is a started bench.Host, `chains` of scene_chains, `ports` {uri: control_inputs}"""

    def __init__(self, host, key, env, chains, ports):
        self.host, self.key, self.env, self.chains, self.ports = host, key, env, chains, ports
        self.next = 1  # Zynthian counts on: a new load takes ids of its own beside the old
        self.live = []
        self.refused = []

    def ask(self, line):
        """the reply to one line; a refusal fails the row, naming the line"""
        reply = self.host.ctl.cmd(line)
        words = reply.split()
        if len(words) < 2 or words[0] != "resp" or words[1].startswith("-"):
            raise bench.Failed("%s answered '%s' to: %s" % (HOSTS[self.key], reply, line[:120]))
        return words

    def send_all(self, lines):
        """every line sent at once and every reply read, as a controller that does not wait sets values: the refusals"""
        sock = self.host.ctl.sock
        if lines:
            sock.sendall(b"".join(x.encode() + b"\0" for x in lines))
        got = b""
        while got.count(b"\0") < len(lines):
            # the kernel turns this off by itself: without it a host with no TCP_NODELAY (mod-host) waits 40 ms for the
            # acknowledgement of its first reply, a cost of the controller's kernel and not of the host
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
            chunk = sock.recv(65536)
            if not chunk:
                raise bench.Failed("the host closed the connection")
            got += chunk
        for line, reply in zip(lines, got.split(b"\0")):
            if not reply.startswith(b"resp 0"):
                self.refused.append("%s: %s" % (line[:80], reply.decode(errors="replace")[:60]))

    def load_one(self, clock, rack, first, inst, p):
        uri, syms = p["uri"], [x[0] for x in self.ports[p["uri"]]]
        vals = values(self.ports[uri], 1)
        if self.key == "H4":
            clock.run("add", self.host.add, uri, inst, None, vals)
            return
        if self.key == "H3":
            clock.run("add", self.ask, "add %s %d" % (uri, inst))
        else:
            if first:
                clock.run("rack", self.ask, "rack_set %d ports=member client=chain-%d" % (rack, rack))
            clock.run("add", self.ask, "add %s %d to %d.0 place=auto p%d" % (uri, inst, rack, inst))
            clock.run("info", self.ask, "rack_get %d" % rack)
            clock.run("info", self.ask, "instance_info %d" % inst)
        if p.get("preset"):
            clock.run("preset", self.ask, "preset_load %d %s" % (inst, self.quoted(p["preset"])))
        clock.run("read", self.read, inst, syms)
        clock.run("values", self.send_all, set_lines(self.key, inst, vals))

    def quoted(self, uri):
        return uri if self.key == "H3" else '"%s"' % uri

    def read(self, inst, syms):
        """the value the host holds for every port"""
        if not syms:
            return []
        if self.key == "H3":
            return [self.ask("param_get %d %s" % (inst, s))[2] for s in syms]
        out = []
        for i in range(0, len(syms), VALUES_A_LINE):
            out += self.ask("param_get_many %d %s" % (inst, " ".join(syms[i:i + VALUES_A_LINE])))[2:]
        return out

    def client(self, rack, inst):
        """the JACK client of an instance: a rack's worker has the rack's client, any other its own"""
        return ("chain-%d" % rack, "effect_%d" % inst)

    def load(self, clock):
        """the whole scene added and connected; the instances of the scene that ran before stay. Post: self.live grew by
        every plugin of the scene, each connected to the one before it in its chain"""
        base, racks = self.next, []
        first_rack = 1 + max([r for r, _, _ in self.live], default=0)
        for c, chain in enumerate(self.chains):
            insts = []
            for k, p in enumerate(chain):
                self.load_one(clock, first_rack + c, k == 0, self.next, p)
                self.live.append((first_rack + c, self.next, p))
                insts.append(self.next)
                self.next += 1
            racks.append((first_rack + c, insts))
        clock.run("connect", self.connect, clock.run(LISTING, self.pairs, racks))
        return base

    def pairs(self, racks):
        """[(source, destination)] of the links of `racks`, by the ports the server names now"""
        graph = bench.ports(self.env)
        pairs = []
        for rack, insts in racks:
            found = [self.instance_ports(graph, rack, i) for i in insts]
            for a, b in zip(found, found[1:]):
                if a.get("audio_out") and b.get("audio_in"):
                    pairs += bench.fan(a["audio_out"], b["audio_in"])
            if found[-1].get("audio_out"):
                pairs += bench.fan(found[-1]["audio_out"], ["system:playback_1", "system:playback_2"])
        return pairs

    def connect(self, pairs):
        if self.key == "H4":
            for a, b in pairs:
                self.host.connect(a, b)
        else:
            self.send_all(["connect %s %s" % p for p in pairs])

    def instance_ports(self, graph, rack, inst):
        """the audio ports of one instance, in the client of its own or among those of its rack's (`<inst>/<port>` or
        `<inst>_<port>` or p<inst>...)"""
        own = graph.get("effect_%d" % inst) or graph.get("p%d" % inst)
        if own:
            return own
        name = "chain-%d:p%d" % (rack, inst)
        return {k: [x for x in ports if x.startswith(name) and not x[len(name):len(name) + 1].isdigit()]
                for k, ports in graph.get("chain-%d" % rack, {}).items()}

    def remove(self, clock, live):
        for _, inst, _ in live:
            if self.key == "H4":
                clock.run("remove", self.host.procs.stop, self.host.jalvs.pop(inst))
            else:
                clock.run("remove", self.ask, "remove %d" % inst)

    def reload(self, clock):
        """the scene loaded again beside the running one, which then leaves: what Zynthian does with a new snapshot"""
        old = list(self.live)
        self.load(clock)
        self.remove(clock, old)
        self.live = self.live[len(old):]

    def zs3(self, clock):
        """every plugin's preset and values changed, up to the last reply; the ports whose value read back is another"""
        presets, lines, want = [], [], []
        for _, inst, p in self.live:
            vals = values(self.ports[p["uri"]], 2)
            if p.get("next"):
                presets.append("preset_load %d %s" % (inst, self.quoted(p["next"])))
            lines += set_lines(self.key, inst, vals)
            want.append((inst, vals))
        clock.run("preset", self.send_all, presets)
        clock.run("values", self.send_all, lines)
        wrong = 0
        for inst, vals in want:
            got = self.read(inst, list(vals))
            wrong += sum(abs(float(g) - float(v)) > 1e-3 * max(1.0, abs(float(v))) for g, v in zip(got, vals.values()))
        return wrong


def read_ports(uris, env):
    out = {}
    for u in uris:
        r = subprocess.run(["lv2info", u], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if r.returncode != 0 or not r.stdout.strip():
            raise SystemExit("scene-load: %s is not installed" % u)
        out[u] = control_inputs(r.stdout)
    return out


def server_share_kb(smaps):
    """the kB of `smaps` (the text of /proc/<pid>/smaps) that are the sound server's own segments: JACK2 makes them for its
    port table and they stay the same size with no host at all, yet PSS divides them among the processes that map them, so
    they fall on a host by the number of its processes. Shared port buffers are counted in: they are the server's too"""
    kb, server = 0, False
    for line in smaps.splitlines():
        w = line.split()
        if w and "-" in w[0] and not w[0].endswith(":"):
            server = len(w) > 5 and w[5].startswith("/dev/shm/jack")
        elif server and w[:1] == ["Pss:"]:
            kb += int(w[1])
    return kb


def server_share_mb(pids):
    kb = 0
    for pid in pids:
        with open("/proc/%d/smaps" % pid) as f:
            kb += server_share_kb(f.read())
    return kb / 1024.0


def timed(op):
    """(ms of `op`, its steps, what it returned): the bench's own listing is a step and no part of the ms"""
    clock, t = Clock(), time.monotonic()
    out = op(clock)
    return (time.monotonic() - t) * 1000.0 - clock.ms.get(LISTING, 0.0), clock.ms, out


def run_row(runner, key, chains, ports, args):
    """one run of one scene in one host, on a server of its own"""
    row = {"error": None}
    bench.graph_before_host(runner.env)
    runner.port = bench.free_port(runner.port + 2)
    wd = tempfile.mkdtemp(dir=runner.work)
    uris = [p["uri"] for c in chains for p in c]
    env = dict(runner.env)
    if key in (OURS, "base") and args.cold:
        env["XDG_STATE_HOME"] = os.path.join(wd, "state")
    if key == "base":
        env["PATH"] = os.path.dirname(args.base) + ":" + env["PATH"]
    host = bench.Host("H2" if key == "base" else key, runner.procs, env, wd, runner.port)
    try:
        if host.key == "H2":
            host.conf = runner.plan_conf(wd, uris, set(uris) if args.isolated else set())
            host.port = runner.port  # the run that learned the pins took one
        host.start()
        time.sleep(SETTLE_S)
        scene = Scene(host, key, runner.env, chains, ports)
        xruns = runner.probe.count()
        row["load"], row["load_steps"], _ = timed(scene.load)
        time.sleep(SETTLE_S)
        row["left"] = [bench.process_name(p) for p in host.wait_bookkeeping(20)]
        pids = host.pids()
        s = bench.samples(pids)
        row["mb_all"] = sum(x["pss"] or 0 for x in s.values()) / 1024.0
        row["mb"] = row["mb_all"] - server_share_mb(pids)
        row["daemon_mb"] = s[host.proc.pid]["pss"] / 1024.0 if host.proc else None
        row["processes"] = len(pids)
        row["dsp"] = statistics.median(runner.dsp_window(args.window))
        row["reload"], row["reload_steps"], _ = timed(scene.reload)
        time.sleep(SETTLE_S)
        if key != "H4":
            row["zs3"], row["zs3_steps"], row["wrong"] = timed(scene.zs3)
            row["zs3"] = sum(row["zs3_steps"].values())  # the values read back are the check, not the switch
        row["xruns"] = runner.probe.count() - xruns
        row["refused"] = scene.refused
    except (bench.Failed, bench.JackUnanswered, OSError) as e:
        row["error"] = str(e)
    finally:
        host.stop()
    return row


def medians(runs):
    """one row of the median of each number, None for one no run measured; the steps likewise"""
    good = [r for r in runs if not r["error"]]
    out = {"errors": [r["error"] for r in runs if r["error"]], "runs": len(good)}
    for cell in [c for c, _ in CELLS] + ["daemon_mb", "processes", "xruns", "wrong"]:
        got = [r[cell] for r in good if r.get(cell) is not None]
        out[cell] = statistics.median(got) if got else None
    for op in ("load_steps", "reload_steps", "zs3_steps"):
        steps = dict.fromkeys(s for r in good for s, ms in r.get(op, {}).items() if ms)
        out[op] = {s: statistics.median([r.get(op, {}).get(s, 0.0) for r in good]) for s in steps}
    out["refused"] = sorted({x for r in good for x in r.get("refused", [])})
    return out


def show(rows):
    def num(v, digits=0):
        return "-" if v is None else "%.*f" % (digits, v)
    lines = ["| scene | host | %s | processes | xruns | not as set |" % " | ".join(t for _, t in CELLS),
             "|---" * (len(CELLS) + 5) + "|"]
    for (scene, key), r in rows.items():
        lines.append("| %s | %s | %s | %s | %s | %s |%s" % (
            scene, HOSTS[key], " | ".join(num(r[c], 1 if c in ("dsp", "mb", "mb_all") else 0) for c, _ in CELLS),
            num(r["processes"]), num(r["xruns"]), num(r["wrong"]), " " + "; ".join(sorted(set(r["errors"]))) if r["errors"] else ""))
    lines += ["", "Steps, ms:"]
    for (scene, key), r in rows.items():
        for op in ("load", "reload", "zs3"):
            if r[op + "_steps"]:
                lines.append("%s %s %s: %s" % (scene, HOSTS[key], op,
                                               " ".join("%s %.0f" % kv for kv in r[op + "_steps"].items())))
    misses = best_misses(rows)
    lines += [""] + ["NOT THE BEST: %s %s: %s, %s %s" % (s, dict(CELLS)[c], num(ours, 1), HOSTS[h], num(v, 1))
                     for s, c, ours, h, v in misses]
    return lines + ([] if misses else ["plugin-hostd is the best of every cell"])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, help="directory of the document")
    ap.add_argument("--scenes", type=bench.csv_words, default=None, help="names of bench/scenes.json (default: all)")
    ap.add_argument("--hosts", type=bench.csv_words, default=[OURS, "H3", "H4"], help="H2 plugin-hostd, H3 mod-host, H4 jalv")
    ap.add_argument("--base", metavar="PROGRAM", help="a second plugin-hostd to compare with, in a directory of its own")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--rate", type=int, default=48000)
    ap.add_argument("--frames", type=int, default=256)
    ap.add_argument("--window", type=int, default=3, help="seconds of DSP load")
    ap.add_argument("--isolated", action="store_true", help="plugin-hostd gives every plugin a process of its own")
    ap.add_argument("--cold", action="store_true", help="plugin-hostd starts with an empty state directory")
    ap.add_argument("--jack-priority", type=int, default=bench.JACK_PRIORITY)
    ap.add_argument("--gate", action="store_true", help="exit 1 when a cell has a better host")
    args = ap.parse_args()
    if args.repeats < 1 or args.window < 1:
        ap.error("--repeats and --window take 1 or more")
    keys = list(args.hosts) + (["base"] if args.base else [])
    need = {"H2": "plugin-hostd", "H3": "mod-host", "H4": "jalv"}
    for prog in ["jackd", "jack_lsp", "jack_connect", "lv2info"] + [need[k] for k in args.hosts if k != "H4"]:
        if not shutil.which(prog):
            ap.error(prog + " is needed")
    if "H4" in keys and not shutil.which("jalv"):
        keys.remove("H4")
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scenes.json")) as f:
        table = {k: v for k, v in json.load(f).items() if not k.startswith("_")}
    names = args.scenes or list(table)
    if set(names) - set(table):
        ap.error("no such scene: %s" % ", ".join(sorted(set(names) - set(table))))
    os.makedirs(args.out, exist_ok=True)
    out = os.path.abspath(args.out)
    runner = bench.Runner(bench.parser().parse_args(
        ["--class", "desk", "--out", out, "--logs", os.path.join(out, "logs"), "--keep-governor",
         "--jack-priority", str(args.jack_priority)]), bench.load_table())
    rows, runs = {}, {}
    try:
        for name in names:
            chains = scene_chains(table[name])
            ports = read_ports({p["uri"] for c in chains for p in c}, runner.env)
            for k in range(args.repeats):
                for key in keys[k % len(keys):] + keys[:k % len(keys)]:  # no host always runs first
                    runner.jack_start(args.rate, args.frames)
                    row = run_row(runner, key, chains, ports, args)
                    runs.setdefault((name, key), []).append(row)
                    bench.log("%s %s %d: %s" % (name, HOSTS[key], k + 1, row["error"] or "load %.0f reload %.0f zs3 %.0f MB %.1f" % (
                        row["load"], row["reload"], row.get("zs3") or 0, row["mb"])))
            for key in keys:
                rows[name, key] = medians(runs[name, key])
    finally:
        runner.teardown()
    text = show(rows)
    with open(os.path.join(out, "scene-load.json"), "w") as f:
        json.dump([{"scene": s, "host": HOSTS[k], "median": rows[s, k], "runs": runs[s, k]} for s, k in rows], f, indent=1)
    with open(os.path.join(out, "scene-load.txt"), "w") as f:
        f.write("\n".join(text) + "\n")
    print("\n".join(text))
    return 1 if args.gate and best_misses(rows) else 0


if __name__ == "__main__":
    sys.exit(main())
