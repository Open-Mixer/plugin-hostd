#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""bench/lib/worker_profile.py: what each worker and each plugin of plugin-hostd costs, in memory and per audio block
(plugin-hostd#377). Run by bench/worker-profile.sh inside a private PipeWire at RATE and QUANTUM; never on its own.

One run is one SCENARIO under one PLACE (own, chain, pool, auto), added to the daemon PLUGIN_HOSTD with `add <uri> <id>
to <rack> place=<PLACE>` under require_pins 0 (the tpool scenario: require_pins 1, pins with pool=cores):

  strip16, strip96   16 or 96 omx-strip instances, one rack: own = one worker each, chain/pool = one worker for all
  grp16              16 racks of comp, drive, delay, drive, comp (the bench's grp16 strip, 80 instances)
  zyn                a Zynthian set: the instruments Pianoteq 9 (LV2 demo), Surge XT, Dexed, Odin2 (CLAP) and sfizz (LV2,
                     no .sfz loaded), each a rack of its own and played by bench/chords.c's chord, and one effect rack:
                     Calf Compressor, LSP Compressor Stereo, Guitarix gx_amp, Neural Amp Modeler, AIDA-X (LV2, no model
                     loaded), Dragonfly Hall Reverb (CLAP); beside the daemon ZynAddSubFX runs as a native JACK engine
                     on the same graph, played by the same chord, and is measured as a process of its own. A chain
                     refuses an instrument (a source member, -902): under place=chain the instruments read refused
  tpool              omx-clap-core's fake_pool (an effect: 16 tasks of 48 voices a block) then fake.clap, chain:1,
                     the pin granting the CLAP thread pool, so the chain's worker runs --thread-pool=on
  zsnap              the owner's Zynthian snapshot set of 2021 (plugin-hostd#400) as Zynthian adds it, each engine with no
                     rack (`add <uri> <id> place=<PLACE>`): 7 sfizz (LV2), each loading another .sfz of SFZ_DIR (the
                     Pi's zynthian-data: Pan Flute, SCC Expressive Strings, Steel Drums, Harp, Accordion, Choir,
                     Violins), and 3 setBfree (LV2 b_synth: upper, lower, pedals), all played by the chord. Under auto
                     the instances of one binary share a worker (shared-binary); under own each is a worker
  sb3                3 setBfree (LV2 b_synth) with no rack: under pool, one worker (pool:pool), what auto gives once
                     plugin-hostd resolves b_synth's binary (Fedora's bundle is b_synth/, not *.lv2, which the bundle
                     search skips); under own, three
  sfz1, sfz2same     1 or 2 sfizz loading the same .sfz (SCC Expressive Strings), no rack: what a second instance of
                     one sample set costs in the same worker (auto) and in a worker of its own (own), so whether sfizz
                     shares sample memory between its instances in one process is read, not assumed

After SETTLE seconds the threads of the daemon and every worker are sampled, SECONDS later again, while pw-profiler records
every cycle. Per process: smaps_rollup's Rss, Pss, Pss_Anon, Private_Dirty, and Pss by mapping (heap, anonymous, stacks,
each library). Per thread: CPU (schedstat's run time) and the times it was scheduled (schedstat's timeslices: one is one
wake-up and the hand-off that came with it), each per audio block. Per JACK node: its duration per block from
pw-profiler (active to finished, Timing5.plot's column). A bare omx-clap-host, started the same way the daemon starts a
worker but holding nothing, gives the fixed cost of a worker; a plugin's cost is its worker's less that.

Output: OUT/<scenario>-<place>-<rate>.json and one summary line on stdout and in OUT/summary.txt.
"""
import glob
import hashlib
import json
import os
import re
import signal
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bench  # noqa: E402  (Control, free_port, descendants: the bench's one copy of each)
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

PLACES = ("own", "chain", "pool", "auto")
STRIP_GRP = ("omx-comp", "omx-drive", "omx-delay", "omx-drive", "omx-comp")
CLAP_IDS = {"omx-strip": "org.openmixer.strip", "omx-comp": "org.openmixer.comp", "omx-drive": "org.openmixer.drive",
            "omx-delay": "org.openmixer.delay"}
ZYN_INSTRUMENTS = ("lv2:https://www.modartt.com/lv2/Pianoteq9", "clap:%(clap_dir)s/SurgeXT.clap#org.surge-synth-team.surge-xt",
                   "clap:/usr/lib64/clap/Dexed.clap#com.digital-suburban.dexed",
                   "clap:/usr/lib64/clap/Odin2.clap#com.thewavewarden.odin2", "lv2:http://sfztools.github.io/sfizz")
ZYN_EFFECTS = ("lv2:http://calf.sourceforge.net/plugins/Compressor",
               "clap:/usr/lib64/clap/lsp-plugins.clap#in.lsp-plug.compressor_stereo",
               "lv2:http://guitarix.sourceforge.net/plugins/gx_amp#GUITARIX",
               "lv2:http://github.com/mikeoliphant/neural-amp-modeler-lv2", "lv2:http://aidadsp.cc/plugins/aidadsp-bundle/rt-neural-loader",
               "clap:/usr/lib64/clap/DragonflyHallReverb.clap#michaelwillis.dragonfly.hall")
POOL_ID, GAIN_ID = "org.omx-clap-host.test.pool", "org.omx-clap-host.test.passthrough"
SFIZZ, SETBFREE = "lv2:http://sfztools.github.io/sfizz", "lv2:http://gareus.org/oss/lv2/b_synth"
# the .sfz of the zsnap set, relative to SFZ_DIR (zynthian-data's soundfonts/sfz), in the snapshot's order of layers
ZSNAP_SFZ = ("Ethnic/Pan Flute.sfz", "Strings/SCC Expressive Strings/Key Switch-CC1.sfz",
             "Percussion/SteelDrums/steeldrums.sfz", "Strings/Harp/harp.sfz", "Organs/Accordion/accordion.sfz",
             "Vocals/Choir/choir.sfz", "Strings/JgViolins/violins.sfz")


def env(name, default=None):
    v = os.environ.get(name, default)
    if v is None:
        sys.exit("worker_profile: %s is unset" % name)
    return v


def clap_id(path):
    """the plugin id of one of the omx-plugins CLAP files this script loads; pre: the file is one of CLAP_IDS"""
    base = os.path.basename(path)[:-5]
    if base not in CLAP_IDS:
        sys.exit("worker_profile: no plugin id known for %s" % path)
    return CLAP_IDS[base]


def scenario(name, clap_dir):
    """[(uri, rack)] of a scenario, in add order, rack None for an add with no rack; pre: name is a scenario of the
    module docstring"""
    clap = lambda b: clap_address(os.path.join(clap_dir, b + ".clap"), clap_id(os.path.join(clap_dir, b + ".clap")))
    if name in ("strip16", "strip96"):
        return [(clap("omx-strip"), 1)] * int(name[5:])
    if name == "grp16":
        return [(clap(p), r) for r in range(1, 17) for p in STRIP_GRP]
    if name == "zyn":
        return ([(u % {"clap_dir": clap_dir}, r) for r, u in enumerate(ZYN_INSTRUMENTS, 1)] +
                [(u, len(ZYN_INSTRUMENTS) + 1) for u in ZYN_EFFECTS])
    if name == "zsnap":
        return [(SFIZZ, None)] * len(ZSNAP_SFZ) + [(SETBFREE, None)] * 3
    if name in ("sfz1", "sfz2same"):
        return [(SFIZZ, None)] * int(name[3])
    if name == "sb3":
        return [(SETBFREE, None)] * 3
    if name == "tpool":
        return [(clap_address(os.path.join(clap_dir, "fake_pool.clap"), POOL_ID), 1),
                (clap_address(os.path.join(clap_dir, "fake.clap"), GAIN_ID), 1)]
    sys.exit("worker_profile: no scenario %s" % name)


# ---------------------------------------------------------------- /proc


def schedstat(pid):
    """{tid: (comm, run_ns, timeslices)} of every thread of pid; threads that ended between the reads are left out"""
    out = {}
    for d in glob.glob("/proc/%d/task/*" % pid):
        try:
            run, _wait, slices = open(d + "/schedstat").read().split()
            out[int(os.path.basename(d))] = (open(d + "/comm").read().strip(), int(run), int(slices))
        except (OSError, ValueError):
            pass
    return out


def mapping_class(name, path):
    """the bucket a mapping's Pss is counted in: heap, stack, anon, or the library's file name"""
    if name == "[heap]":
        return "heap"
    if name.startswith("[stack") or name == "[anon:stack]":
        return "stack"
    if not path:
        return "anon"
    base = os.path.basename(path)
    return re.sub(r"\.so[.0-9]*$", ".so", base) if ".so" in base or base.endswith(".clap") else base


def memory(pid):
    """smaps_rollup's totals (kB) and Pss by mapping class of one process; post: sum(by) == pss within rounding"""
    tot = {}
    for line in open("/proc/%d/smaps_rollup" % pid):
        k, _, v = line.partition(":")
        if v.strip().endswith("kB"):
            tot[k.strip()] = int(v.split()[0])
    by, cur = {}, None
    for line in open("/proc/%d/smaps" % pid):
        f = line.split()
        if re.match(r"^[0-9a-f]+-[0-9a-f]+ ", line):
            name = " ".join(f[5:]) if len(f) > 5 else ""
            cur = mapping_class(name, name if name.startswith("/") else "")
        elif f and f[0] == "Pss:" and cur is not None:
            by[cur] = by.get(cur, 0) + int(f[1])
    assert abs(sum(by.values()) - tot.get("Pss", 0)) <= len(by) + 8, (sum(by.values()), tot.get("Pss"))
    return {"rss_kb": tot.get("Rss", 0), "pss_kb": tot.get("Pss", 0), "pss_anon_kb": tot.get("Pss_Anon", 0),
            "private_dirty_kb": tot.get("Private_Dirty", 0),
            "pss_by": dict(sorted(by.items(), key=lambda kv: -kv[1]))}


def instructions(path):
    """{tid: user instructions} from perf stat -x, --per-thread (each PMU of a hybrid CPU its own line, summed)"""
    out = {}
    for line in open(path) if os.path.exists(path) else ():
        f = line.strip().split(",")
        if len(f) > 3 and "instructions" in f[3] and f[1].isdigit():
            tid = int(f[0].rsplit("-", 1)[1])
            out[tid] = out.get(tid, 0) + int(f[1])
    return out


def per_block(a, b, blocks, insn):
    """the threads of one process: CPU microseconds, wake-ups and user instructions (insn: {tid: count}) per block
    between samples a and b"""
    out = []
    for tid, (comm, run1, sl1) in sorted(b.items()):
        if tid in a:
            _, run0, sl0 = a[tid]
            out.append({"tid": tid, "comm": comm, "cpu_us_per_block": round((run1 - run0) / 1e3 / blocks, 3),
                        "wakes_per_block": round((sl1 - sl0) / blocks, 4),
                        "insn_per_block": round(insn.get(tid, 0) / blocks)})
    return out


# ---------------------------------------------------------------- PipeWire


def profiler(seconds, path):
    """pw-profiler for seconds; {node name: [busy us per cycle]} from its Timing5.plot columns, and the cycle count"""
    p = subprocess.Popen(["pw-profiler", "-o", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=os.path.dirname(path))
    time.sleep(seconds)
    p.send_signal(signal.SIGINT)
    p.wait(timeout=20)
    rows = [l.split() for l in open(path) if l.strip() and not l.startswith("#")]
    plot = os.path.join(os.path.dirname(path), "Timing5.plot")
    nodes = {}
    if os.path.exists(plot):
        for m in re.finditer(r'using (\d+) title "([^"]+)"', open(plot).read()):
            col = int(m.group(1)) - 1
            nodes[m.group(2).split("/")[0]] = [float(r[col]) for r in rows if len(r) > col and float(r[col]) > 0]
    return nodes, len(rows)


def node_pids():
    """{node name: pid} of every JACK client node of the graph (pw-dump's application.process.id)"""
    out = {}
    for o in json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True).stdout or "[]"):
        p = (o.get("info") or {}).get("props") or {}
        if o.get("type", "").endswith("Node") and "application.process.id" in p and "node.name" in p:
            out[p["node.name"]] = int(p["application.process.id"])
    return out


def pct(v, q):
    s = sorted(v)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))] if s else 0.0


# ---------------------------------------------------------------- the daemon


def wait_line(proc, path, marker, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end and proc.poll() is None:
        if os.path.exists(path) and marker in open(path, errors="replace").read():
            return
        time.sleep(0.1)
    sys.exit("worker_profile: %s never said %r: %s" % (path, marker, open(path, errors="replace").read()[-2000:]))


def bare_worker(host, tmp):
    """a bare omx-clap-host, as the daemon starts a worker (-n -p -f), holding nothing: (Popen, feedback socket)"""
    port = bench.free_port(21000)
    log = os.path.join(tmp, "bare.log")
    p = subprocess.Popen([host, "-n", "-p", str(port), "-f", str(port + 1)], stdout=open(log, "w"),
                         stderr=subprocess.STDOUT)
    wait_line(p, log, "ready!")
    c = bench.Control(port, p)
    fb = bench.Control(port + 1, p)
    return p, (c, fb)


def layout(host, uri, tmp):
    """the layout pin of uri from a bare worker (omx-clap-host's pin_layout)"""
    p, (c, fb) = bare_worker(host, tmp)
    try:
        if c.cmd("add %s 0" % uri) != "resp 0":
            sys.exit("worker_profile: omx-clap-host add %s refused" % uri)
        r = c.cmd("pin_layout 0").split()
        assert len(r) == 3 and r[1] == "0", r
        return r[2]
    finally:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=10)


def sfz_load(c, name, adds, replies):
    """each sfizz instance of a zsnap, sfz1 or sfz2same run loads its .sfz of SFZ_DIR with property_set on its writable
    property whose symbol holds sfzfile (sfizz reads it on its worker thread and says nothing back: the property is not
    readable), then the run waits until the workers' memory has stopped growing, at most 90 s; [(instance, file, reply)]
    and the workers' Pss in kB before the sets and once settled. Pre: the adds were answered, replies in add order.
    Post: ([], None, None) for any other scenario"""
    if name not in ("zsnap", "sfz1", "sfz2same"):
        return [], None, None
    files = ZSNAP_SFZ if name == "zsnap" else (ZSNAP_SFZ[1],) * int(name[3])
    sfz_dir, done = env("SFZ_DIR"), []
    pids = lambda: [int(r.split(":")[1]) for r in c.cmd("worker_list").split()[2:]]
    # smaps_rollup alone: memory() also sums smaps, which a worker still loading samples moves between the two reads
    pss = lambda: sum(int(l.split()[1]) for p in pids() for l in open("/proc/%d/smaps_rollup" % p) if l.startswith("Pss:"))
    before = pss()
    for k, ((uri, _), reply, rel) in enumerate(zip(adds, replies, files), 1):
        if uri != SFIZZ or not reply.startswith("resp %d" % k):
            continue
        props = [c.cmd("property_info %d %d" % (k, i)).split() for i in range(int(c.cmd("property_list %d" % k).split()[1]))]
        sym = next((p[2] for p in props if len(p) > 2 and "sfzfile" in p[2]), None)
        assert sym, "instance %d has no sfzfile property: %s" % (k, props)
        path = os.path.join(sfz_dir, rel)
        assert os.path.exists(path), path
        done.append((k, rel, c.cmd('property_set %d %s "%s"' % (k, sym, path))))
    deadline, seen = time.monotonic() + 90, []
    while time.monotonic() < deadline and (len(seen) < 4 or max(seen[-4:]) - min(seen[-4:]) > max(seen[-1] // 200, 64)):
        time.sleep(1)
        seen.append(pss())
    return done, before, seen[-1] if seen else before


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def main():
    daemon, host = env("PLUGIN_HOSTD"), env("OMX_CLAP_HOST")
    name, place = env("SCENARIO"), env("PLACE")
    assert place in PLACES, place
    seconds, settle = float(env("SECONDS", "20")), float(env("SETTLE", "4"))
    rate, quantum, out = int(env("RATE", "48000")), int(env("QUANTUM", "128")), env("OUT")
    clap_dir, lv2_dir = env("CLAP_DIR"), env("LV2_DIR", "")
    tmp = tempfile.mkdtemp(prefix="worker-profile.")
    adds = scenario(name, clap_dir)
    tpool = name == "tpool"
    # the pool fixture renders nothing unless told how much: the load of bench/chain-thread-pool.sh (#355)
    os.environ.setdefault("FAKE_POOL_TASKS", "16")
    os.environ.setdefault("FAKE_POOL_VOICES", "48")
    label = name + ("-" + env("POOL_WORD", "cores") if tpool else "")

    conf = os.path.join(tmp, "ph.conf")
    with open(conf, "w") as f:
        f.write("require_pins %d\n%sclap_path %s:/usr/lib64/clap\nlv2_path %s:/usr/lib64/lv2\npin_store %s\npins_dir %s\nclap_host %s\nask_unknown 0\n"
                % (1 if tpool else 0, "pin_mode strict\n" if tpool else "", clap_dir, lv2_dir or "/nonexistent",
                   os.path.join(tmp, "pins"), os.path.join(tmp, "pins.d"), host))
    port = bench.free_port(20000)
    log = os.path.join(tmp, "daemon.log")
    d = subprocess.Popen([daemon, "-c", conf, "-p", str(port), "-n"], stdout=open(log, "w"), stderr=subprocess.STDOUT,
                         env=dict(os.environ, HOME=tmp))
    bare = chords = zyn = None
    linked = []
    try:
        wait_line(d, log, "plugin-hostd ready!")
        c = bench.Control(port, d)
        if tpool:
            for uri, _ in adds:
                path, = re.match(r"clap:(.*)#", uri).groups()
                line = "pin_set %s %s=%s %s verdict=in-process%s" % (
                    uri, os.path.basename(path), sha(path), layout(host, uri, tmp),
                    " pool=cores" if POOL_ID in uri and env("POOL_WORD", "cores") == "cores" else "")
                assert c.cmd(line) == "resp 0", line
        replies = []
        for k, (uri, rack) in enumerate(adds, 1):
            to = "" if rack is None else " to %d" % rack
            replies.append(c.cmd("add %s %d%s place=%s no-ask" % (uri, k, to, place)))
        refused = [r for r in replies if not r.startswith("resp ") or r.split()[1].startswith("-")]
        loaded, pss_before_sfz, pss_after_sfz = sfz_load(c, name, adds, replies)
        workers = []
        for rec in c.cmd("worker_list").split()[2:]:
            f = rec.split(":")
            workers.append({"worker": f[0], "pid": int(f[1]), "pool": f[5], "place": ":".join(f[6:-1]),
                            "members": f[-1]})
        if name in ("zyn", "zsnap", "sfz1", "sfz2same", "sb3"):
            if name == "zyn":
                zyn = subprocess.Popen(["zynaddsubfx", "-U", "-I", "jack", "-O", "jack", "-r", str(rate), "-b", str(quantum)],
                                       stdout=open(os.path.join(tmp, "zyn.log"), "w"), stderr=subprocess.STDOUT)
            chords = subprocess.Popen([os.path.join(env("BIN"), "chords"), "chords", "2", "1.5"],
                                      stdout=subprocess.PIPE, text=True)
            assert chords.stdout.readline().strip() == "chords ready"
            time.sleep(3)
            ins = [l for l in subprocess.run(["pw-link", "-i"], capture_output=True, text=True).stdout.splitlines()
                   if re.search(r"midi|events|in$", l.split(":", 1)[-1], re.I) and not l.startswith("chords")
                   and ("effect_" in l or "zynaddsubfx" in l.lower())]
            linked = [p for p in ins if subprocess.run(["pw-link", "chords:out", p], capture_output=True).returncode == 0]
        bare, _ = bare_worker(host, tmp)
        time.sleep(settle)
        pids = {"daemon": d.pid, "bare": bare.pid}
        if zyn:
            pids["zynaddsubfx"] = zyn.pid
        for w in workers:
            pids[w["worker"]] = w["pid"]
        a = {k: schedstat(p) for k, p in pids.items()}
        t0 = time.monotonic()
        rundir = os.path.join(out, "%s-%s-%d" % (label, place, rate))
        os.makedirs(rundir, exist_ok=True)
        perf = subprocess.Popen(["timeout", "-s", "INT", str(seconds), "perf", "stat", "-x,", "--per-thread", "-e",
                                 "instructions:u", "-p", ",".join(str(p) for p in pids.values()), "-o",
                                 os.path.join(rundir, "perf.csv")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        nodes, cycles = profiler(seconds, os.path.join(rundir, "profiler.log"))
        perf.wait(timeout=30)
        elapsed = time.monotonic() - t0
        b = {k: schedstat(p) for k, p in pids.items()}
        blocks = elapsed * rate / quantum
        npids = node_pids()
        insn = instructions(os.path.join(rundir, "perf.csv"))
        procs = {}
        for k, p in pids.items():
            m = memory(p)
            th = per_block(a[k], b[k], blocks, insn)
            procs[k] = dict(m, pid=p, threads=th,
                            cpu_us_per_block=round(sum(t["cpu_us_per_block"] for t in th), 2),
                            wakes_per_block=round(sum(t["wakes_per_block"] for t in th), 3),
                            insn_per_block=sum(t["insn_per_block"] for t in th),
                            nodes={n: {"mean_us": round(statistics.fmean(v), 1), "p99_us": round(pct(v, .99), 1)}
                                   for n, v in nodes.items() if npids.get(n) == p and v})
        wk = [procs[w["worker"]] for w in workers]
        base = procs["bare"]["pss_kb"]
        n = len(adds)
        doc = {"scenario": label, "place": place, "rate": rate, "quantum": quantum, "seconds": round(elapsed, 2),
               "blocks": round(blocks), "profiler_cycles": cycles, "instances": n, "refused": refused, "midi_linked": linked, "sfz_loaded": loaded, "workers_pss_kb_before_sfz": pss_before_sfz,
               "workers_pss_kb_after_sfz": pss_after_sfz,
               "replies": sorted(set(replies)), "workers": workers, "procs": procs,
               "daemon_version": subprocess.run([daemon, "-V"], capture_output=True, text=True).stdout.strip(),
               "host_version": subprocess.run([host, "-V"], capture_output=True, text=True).stdout.strip()}
        doc["summary"] = {
            "workers": len(workers),
            "worker_pss_mb": round(sum(p["pss_kb"] for p in wk) / 1024, 2),
            "worker_private_dirty_mb": round(sum(p["private_dirty_kb"] for p in wk) / 1024, 2),
            "bare_worker_pss_mb": round(base / 1024, 2),
            "per_instance_pss_kb": round((sum(p["pss_kb"] for p in wk) - base * len(wk)) / max(n, 1), 1),
            "daemon_pss_mb": round(procs["daemon"]["pss_kb"] / 1024, 2),
            "worker_cpu_us_per_block": round(sum(p["cpu_us_per_block"] for p in wk), 1),
            "worker_wakes_per_block": round(sum(p["wakes_per_block"] for p in wk), 2),
            "worker_insn_per_block": sum(p["insn_per_block"] for p in wk),
            "bare_insn_per_block": procs["bare"]["insn_per_block"],
            "daemon_wakes_per_block": procs["daemon"]["wakes_per_block"],
            "bare_wakes_per_block": procs["bare"]["wakes_per_block"],
        }
        with open(os.path.join(out, "%s-%s-%d.json" % (label, place, rate)), "w") as f:
            json.dump(doc, f, indent=1)
        s = doc["summary"]
        line = "%s place=%s rate=%d n=%d refused=%d %s" % (label, place, rate, n, len(refused),
                                                           " ".join("%s=%s" % kv for kv in s.items()))
        print(line, flush=True)
        with open(os.path.join(out, "summary.txt"), "a") as f:
            f.write(line + "\n")
    finally:
        for p in (chords, zyn, bare, d):
            if p and p.poll() is None:
                p.send_signal(signal.SIGTERM)
                try:
                    p.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    p.kill()


if __name__ == "__main__":
    main()
