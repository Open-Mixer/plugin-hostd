"""The benchmark runner behind bench/run.sh: four plugin hosts, one private JACK server per rate and frame count,
one omx-bench/1 document per run. bench/README.md says what each scenario measures."""

import argparse
import ctypes
import datetime
import glob
import itertools
import json
import os
import re
import select
import shutil
import signal
import socket
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import soundness  # noqa: E402
import native  # noqa: E402
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address
BENCH = os.path.dirname(HERE)
CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024
HOSTS = ("H1", "H2", "H3", "H4")
# the hosts that are no plugin host: the console's native strips (H0) and a Zynthian native engine (H5), lib/native.py
ALL_HOSTS = native.NATIVE_HOSTS + HOSTS
HOST_PROGRAM = {"H1": "omx-clap-host", "H2": "plugin-hostd", "H3": "mod-host", "H4": "jalv"}
MARK = "OMX_BENCH_RUN"
TAG = "omx-bench-%d" % os.getpid()
RECOVER_LIMIT_S = 30.0
READY_LIMIT_S = 20.0
POOL_MAX = 8  # plugin-hostd's pool_max, the default of --pool-max: a full pool opens <name>#2, which a row counts
POOL_NAME = "fx"  # the pool every pooled row adds into (one pool shared by the strips of the row, --pool shared)
# the real-time priority asked of the private JACK server (jackd -P): the value Zynthian's jack2.service asks. It is
# only asked: whether jackd got it is read back from /proc after it starts (server_priority_note), and the run refuses
# to start when it could see a JACK server of someone else above it or an IRQ thread at or above it (priority_refusal).
# Nothing here says the rows cannot be preempted: kernel threads above it and a machine without real-time scheduling
# for this user are not checked.
JACK_PRIORITY = 70


def log(msg):
    print("bench: " + msg, file=sys.stderr, flush=True)


class Refused(Exception):
    """a row that cannot run here: status unsupported, the message is the note"""


class Failed(Exception):
    """a row that ran and broke: status failed, the message is the note"""


class JackUnanswered(Failed):
    """JACK did not answer one of its tools, or did not start: the row fails with that reason, and the server is
    started again for the next row, so a wedged server never ends the run"""


# ---------------------------------------------------------------- processes


class Procs:
    """every process the run starts: each in a session of its own, each marked with MARK so the last check finds
    any that outlives the teardown, whoever its parent is by then"""

    def __init__(self, logdir, server):
        self.logdir = logdir
        self.server = server
        self.live = []
        self.env = dict(os.environ)
        self.env[MARK] = TAG
        self.env["JACK_DEFAULT_SERVER"] = server
        self.env["JACK_NO_AUDIO_RESERVATION"] = "1"

    def spawn(self, argv, name, env=None, stdin=subprocess.DEVNULL):
        e = dict(self.env)
        e.update(env or {})
        out = open(os.path.join(self.logdir, name + ".log"), "ab")
        # a jalv stands in the scratch directory; every other program keeps the bench's
        cwd = _jalv_scratch().jalv_cwd() if os.path.basename(argv[0]) == "jalv" else None
        p = subprocess.Popen(argv, stdin=stdin, stdout=out, stderr=subprocess.STDOUT, env=e, start_new_session=True,
                             cwd=cwd)
        out.close()
        p.name = name
        self.live.append(p)
        return p

    def stop(self, p, grace=3.0):
        """SIGTERM to the process group and every descendant, SIGKILL to what is left after grace"""
        if p not in self.live:
            return
        self.live.remove(p)
        group = [p.pid] + descendants(p.pid)
        signal_all(p.pid, group, signal.SIGTERM)
        end = time.monotonic() + grace
        while time.monotonic() < end and any(alive(q) for q in group):
            reap()
            time.sleep(0.02)
        signal_all(p.pid, group, signal.SIGKILL)
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        reap()

    def stop_all(self):
        for p in list(reversed(self.live)):
            self.stop(p)


def signal_all(pgid, pids, sig):
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass
    for q in pids:
        try:
            os.kill(q, sig)
        except (ProcessLookupError, PermissionError):
            pass


def alive(pid):
    """running and not a zombie"""
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def reap():
    """collect exited children, orphans included: the runner is the subreaper of everything it starts"""
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def stop_strays(found):
    """SIGTERM first, so a JACK server takes its shared memory with it and the next one starts; SIGKILL after 3 s"""
    pids = [p for p, _ in found]
    for sig, grace in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 1.0)):
        for p in pids:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        end = time.monotonic() + grace
        while time.monotonic() < end and any(alive(p) for p in pids):
            reap()
            time.sleep(0.02)
    reap()


def ppid_map():
    m = {}
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open("/proc/%s/stat" % d) as f:
                    m[int(d)] = int(f.read().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                pass
    return m


def descendants(pid):
    m = ppid_map()
    out, todo = [], [pid]
    while todo:
        cur = todo.pop()
        kids = [c for c, pp in m.items() if pp == cur]
        out += kids
        todo += kids
    return out


def marked():
    """(pid, command) of every live process carrying this run's mark"""
    found = []
    needle = ("%s=%s" % (MARK, TAG)).encode()
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == os.getpid():
            continue
        try:
            with open("/proc/%s/environ" % d, "rb") as f:
                if needle not in f.read().split(b"\0"):
                    continue
            if not alive(int(d)):
                continue
            with open("/proc/%s/comm" % d) as f:
                found.append((int(d), f.read().strip()))
        except OSError:
            pass
    return found


# ---------------------------------------------------------------- /proc measurements


def proc_sample(pid, proc="/proc"):
    """utime+stime ticks, RSS kB, PSS kB, voluntary and involuntary context switches of one process. RSS and PSS
    are both smaps_rollup's, one walk of the mappings, so PSS never exceeds RSS; stat's RSS, a counter each thread
    caches and syncs lazily, only when smaps_rollup cannot be read (PSS is then None)"""
    with open("%s/%d/stat" % (proc, pid)) as f:
        fields = f.read().rsplit(")", 1)[1].split()
    ticks = int(fields[11]) + int(fields[12])
    rss = int(fields[21]) * PAGE_KB
    pss = 0
    try:
        with open("%s/%d/smaps_rollup" % (proc, pid)) as f:
            for line in f:
                if line.startswith("Rss:"):
                    rss = int(line.split()[1])
                elif line.startswith("Pss:"):
                    pss = int(line.split()[1])
    except OSError:
        pss = None
    # a process's status counts its main thread only: the switches are summed over its threads
    vol = invol = 0
    for status in glob.glob("%s/%d/task/*/status" % (proc, pid)):
        try:
            with open(status) as f:
                for line in f:
                    if line.startswith("voluntary_ctxt_switches:"):
                        vol += int(line.split()[1])
                    elif line.startswith("nonvoluntary_ctxt_switches:"):
                        invol += int(line.split()[1])
        except OSError:
            pass
    return {"ticks": ticks, "rss": rss, "pss": pss, "vol": vol, "invol": invol}


def samples(pids):
    out = {}
    for pid in pids:
        try:
            out[pid] = proc_sample(pid)
        except (OSError, IndexError, ValueError):
            pass
    return out


def process_name(pid):
    """the process's comm, or `?` once it is gone"""
    try:
        with open("/proc/%d/comm" % pid) as f:
            return f.read().strip() or "?"
    except OSError:
        return "?"


def process_set(pids, sampled=None):
    """[{name, pid, rss_mb, pss_mb}] of each process, from `sampled` (pid -> proc_sample) or sampled now: what each
    worker of a grouped run and each process of an individual one holds, beside the totals the row sums. Sorted by
    name then pid so two runs of the same shape read the same way"""
    sampled = sampled if sampled is not None else samples(pids)
    out = []
    for pid in pids:
        if pid not in sampled:
            continue
        m = sampled[pid]
        out.append({"name": process_name(pid), "pid": pid, "rss_mb": round(m["rss"] / 1024, 1),
                    "pss_mb": None if m["pss"] is None else round(m["pss"] / 1024, 1)})
    return sorted(out, key=lambda e: (e["name"], e["pid"]))


# ---------------------------------------------------------------- the machine state of a repeat


def thread_cores(pids, proc="/proc"):
    """the cores the threads of these processes last ran on, sorted"""
    cores = set()
    for pid in pids:
        for stat in glob.glob("%s/%d/task/*/stat" % (proc, pid)):
            try:
                with open(stat) as f:
                    cores.add(int(f.read().rsplit(")", 1)[1].split()[36]))
            except (OSError, IndexError, ValueError):
                pass
    return sorted(cores)


def usb_irq_core(proc="/proc"):
    """the core that has taken the most USB host controller interrupts, or None when the machine has none"""
    best = None
    try:
        with open(proc + "/interrupts") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    for line in lines[1:]:
        if not re.search(r"xhci|usb|dwc", line, re.I):
            continue
        counts = []
        for word in line.split(":", 1)[-1].split():
            if not word.isdigit():
                break
            counts.append(int(word))
        if counts and max(counts) > 0 and (best is None or max(counts) > best[0]):
            best = (max(counts), counts.index(max(counts)))
    return best[1] if best else None


def throttled_now():
    """vcgencmd get_throttled as the hex string, or None where the firmware does not say"""
    if not shutil.which("vcgencmd"):
        return None
    r = subprocess.run(["vcgencmd", "get_throttled"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", r.stdout)
    return m.group(1) if m else None


def machine_state(host_pids=(), jackd_pid=None, sysfs="/sys", proc="/proc"):
    """what the machine was doing at this moment: the frequency of each core (MHz), the temperature, the firmware's
    throttle bits, the cores the host's threads and the JACK server's last ran on, and the core taking the USB
    interrupt. Read before and after each window of each repeat, so a disturbance can be named from the document"""
    # each core's frequency in the order of the cores' numbers (cpu2 before cpu10), and those numbers beside it, so the
    # soundness gate can read the cores the threads ran on
    freqs, freq_cores = [], []
    paths = glob.glob(sysfs + "/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")
    for path in sorted(paths, key=lambda p: int(re.search(r"/cpu([0-9]+)/cpufreq/", p).group(1))):
        try:
            freqs.append(round(int(read(path)) / 1000.0, 1))
            freq_cores.append(int(re.search(r"/cpu([0-9]+)/cpufreq/", path).group(1)))
        except ValueError:
            pass
    temp = None
    try:
        temp = round(int(read(sysfs + "/class/thermal/thermal_zone0/temp")) / 1000.0, 1)
    except ValueError:
        pass
    # who sets the clock (a driver that hands it to the hardware makes a core's frequency its own choice from moment
    # to moment), and each core's thermal throttle counts, the x86 kernel's account of the clock cut by heat; both in
    # the order of freq_cores
    cpu = sysfs + "/devices/system/cpu/"
    driver = read(cpu + "cpu%d/cpufreq/scaling_driver" % freq_cores[0], None) if freq_cores else None
    governor = read(cpu + "cpu%d/cpufreq/scaling_governor" % freq_cores[0], None) if freq_cores else None
    pstate = read(cpu + "intel_pstate/status", None) or read(cpu + "amd_pstate/status", None)
    throttle = {"core": [], "package": []}
    for c in freq_cores:
        for kind in ("core", "package"):
            v = read(cpu + "cpu%d/thermal_throttle/%s_throttle_count" % (c, kind), None)
            throttle[kind].append(int(v) if v is not None and v.isdigit() else None)
    st = {"freq_mhz": freqs, "freq_cores": freq_cores, "temp_c": temp, "throttled": throttled_now(),
          "cpufreq_driver": driver, "pstate": pstate, "governor": governor,
          "throttle_core": throttle["core"] if any(v is not None for v in throttle["core"]) else None,
          "throttle_package": throttle["package"] if any(v is not None for v in throttle["package"]) else None,
          "host_cores": thread_cores(host_pids, proc), "jackd_cores": thread_cores([jackd_pid] if jackd_pid else [], proc),
          "usb_irq_core": usb_irq_core(proc)}
    return st


# ---------------------------------------------------------------- the output of a row


def wav_level(path):
    """{rms_db, peak_db, seconds} of a 16-bit wav; the levels are dB full scale, -200 for digital silence"""
    import array
    import math
    try:
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                raise Failed("the capture is %d-bit, 16-bit was asked" % (8 * w.getsampwidth()))
            data = array.array("h")
            data.frombytes(w.readframes(w.getnframes()))
            seconds = w.getnframes() / float(w.getframerate())
    except (EOFError, wave.Error) as e:
        # jack_rec lost its JACK client mid-capture and left a header-less file: that row failed, the pass goes on
        # (2026-11-08: one such file aborted a 3 h Pi pass with an EOFError)
        raise Failed("the capture is not a readable wav (%s): %s" % (type(e).__name__, e))
    if not data:
        raise Failed("the capture holds no sample")
    peak = max(abs(x) for x in data) / 32768.0
    rms = math.sqrt(sum(x * x for x in data) / len(data)) / 32768.0
    db = lambda v: round(20 * math.log10(v), 1) if v > 0 else -200.0
    return {"rms_db": db(rms), "peak_db": db(peak), "seconds": round(seconds, 2)}


CAPTURE_S = 1


# ---------------------------------------------------------------- repeats

MEASURED = ("dsp_load_avg", "dsp_load_max", "rss_mb", "add_ms", "recover_ms", "processes", "rss_mb_total",
            "pss_mb_total", "cpu_pct", "ctx_switches", "ctx_involuntary", "ctx_jackd", "ctx_jackd_involuntary", "xruns", "latency_frames", "jack_clients",
            "xruns_driver", "xruns_clients", "xruns_log", "cycle_end_p50", "cycle_end_p99", "cycle_end_p999", "cycle_end_max",
            "misses_per_hour")
COUNTS = ("processes", "ctx_switches", "ctx_involuntary", "ctx_jackd", "ctx_jackd_involuntary", "xruns", "latency_frames", "samples", "jack_clients",
          "xruns_driver", "xruns_clients", "xruns_log")


def aggregate(runs, wanted=None):
    """one row from the repeats of one row: the median of every measure and, for each, its [min, max] under
    `spread`. A count stays a count: with an even number of runs it takes the higher middle one, so a number of xruns
    is never understated. A run that is failed ends it: that run's row, naming the repeat of `wanted`, and no figures
    from the runs before it; one that is unsupported ends it as it is."""
    for n, run in enumerate(runs, 1):
        if run["status"] != "ok":
            row = dict(run)
            row.pop("state", None)
            if row["status"] == "failed" and (wanted or len(runs)) > 1:
                row["note"] = "repeat %d of %d: %s" % (n, wanted or len(runs), row["note"])
            return row
    row = dict(runs[0])
    row.pop("state", None)
    row["repeats"] = len(runs)
    states = [r["state"] for r in runs if r.get("state")]
    if states:
        row["repeat_state"] = states
    cycles = [r["cycles"] for r in runs if r.get("cycles")]
    if cycles:
        row["cycles"] = int(statistics.median_high(cycles))
    levels = [r["output"] for r in runs if r.get("output")]
    if levels:
        row["output"] = {k: round(statistics.median(o[k] for o in levels), 1) for k in ("rms_db", "peak_db")}
        row["output"]["seconds"] = levels[0]["seconds"]
    if len(runs) == 1:
        return row
    spread = {}
    for key in MEASURED + ("samples",):
        vals = [r[key] for r in runs if r.get(key) is not None]
        if len(vals) != len(runs):
            continue
        if key in COUNTS:
            row[key] = int(statistics.median_high(vals))
        else:
            row[key] = round(statistics.median(vals), 2)
        if key != "samples":
            spread[key] = [min(vals), max(vals)]
    row["spread"] = spread
    # the per-process set is one run's, the one whose memory total the row carries (the first of them)
    if "process_set" in row and "rss_mb_total" in row:
        for r in runs:
            if r.get("rss_mb_total") == row["rss_mb_total"] and "process_set" in r:
                row["process_set"] = r["process_set"]
                break
    notes = list(dict.fromkeys(r["note"] for r in runs if r["note"]))
    row["note"] = "; ".join(notes)
    return row


# ---------------------------------------------------------------- the stress load

STRESS_MEM_MB = 256
# one busy loop per core, each pinned to its core; one process that keeps touching a buffer of a fixed size
BUSY_CODE = "import os, sys\nos.sched_setaffinity(0, {int(sys.argv[1])})\nwhile True:\n    pass\n"
MEM_CODE = ("import sys, time\nbuf = bytearray(int(sys.argv[1]) << 20)\nwhile True:\n"
            "    for i in range(0, len(buf), 4096):\n        buf[i] = (buf[i] + 1) & 255\n    time.sleep(0.1)\n")


def stress_cores():
    """the cores the host may run on: the stress sits on every one of them"""
    return sorted(os.sched_getaffinity(0))


def stress_profile(cores):
    """the name a row carries: the same name on the same machine means the same load"""
    return "busy%d+mem%d" % (len(cores), STRESS_MEM_MB)


def stress_argvs(cores, mem_mb=STRESS_MEM_MB, guard=()):
    """[(process name, argv)] of the load: a busy loop pinned to each core, and the memory touch. `guard` is a command
    prefix every load process runs under (`--stress-guard`): a guard that refuses runs none of them, and the row says so"""
    out = [("stress-busy-%d" % c, list(guard) + [sys.executable, "-I", "-c", BUSY_CODE, str(c)]) for c in cores]
    out.append(("stress-mem", list(guard) + [sys.executable, "-I", "-c", MEM_CODE, str(mem_mb)]))
    return out


def stress_ended(procs):
    """the names of the load processes that are no longer running: a guard that refused, or a loop that died. A row
    measured beside them would say `stress` and carry none"""
    return [p.name for p in procs if p.poll() is not None]


# ---------------------------------------------------------------- JACK


# how long a JACK tool (jack_lsp, jack_connect, jack_disconnect) may take before the server counts as not answering
JACK_TOOL_TIMEOUT_S = 10
# how long the probe's process may take over one call. A libjack call has no timeout of its own and blocks for as long as
# the server does not answer, so it runs in a process that can be killed. Long, because a machine under the stress load
# schedules that process late and a late answer is still a good one
PROBE_TIMEOUT_S = 30


def run(argv, env, timeout=None):
    """the output of a JACK tool; JackUnanswered when it hangs past JACK_TOOL_TIMEOUT_S or cannot run"""
    timeout = JACK_TOOL_TIMEOUT_S if timeout is None else timeout
    try:
        return subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                              timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        raise JackUnanswered("JACK did not answer: %s timed out after %g s" % (argv[0], timeout))
    except OSError as e:
        raise JackUnanswered("JACK did not answer: %s could not run (%s)" % (argv[0], e.strerror))


# the states plugin-hostd's instance_info answers for an instance it holds bypassed with no worker (R-112): no verdict
# yet, or a refused one the person has not accepted (src/supervisor.c held_state)
HELD_STATES = ("no-verdict", "refused")


def missing_clients(host, added):
    """why the clients `added` (effect_<id>) are not in the graph after the add. Under plugin-hostd an instance held
    for qualification (R-112) has no worker by design: its row names it held, with the state instance_info answers,
    so a plugin whose store record is missing or refused reads as that, never as "no JACK client" (Dexed, 2026-12-04).
    Any other host, or an instance a worker holds: "no JACK client of ... is in the graph after the add".
    pre: host.key names the host; for H2, host.ctl is connected. post: one sentence, never empty"""
    held = []
    if host.key == "H2" and getattr(host, "ctl", None) is not None:
        for c in added:
            m = re.match(r"effect_(\d+)$", str(c))
            if not m:
                continue
            words = host.ctl.cmd("instance_info %s" % m.group(1)).split()
            # held: "resp 0 - 0 <state> <crashes> <quarantined>", no worker ("-", PHD_WORD_NONE) and a held state
            if words[:2] == ["resp", "0"] and len(words) > 4 and not words[2].startswith("w") and words[4] in HELD_STATES:
                held.append("%s %s" % (c, words[4]))
    if held:
        return "held for qualification (R-112), no worker by design: %s" % ", ".join(held)
    return "no JACK client of %s is in the graph after the add" % ", ".join(map(str, added))


def ports(env):
    """{client: {"audio_in": [...], "audio_out": [...], "midi_in": [...]}} from jack_lsp, in port order"""
    out, port = {}, None
    props = ""
    for line in run(["jack_lsp", "-p", "-t"], env).splitlines():
        if not line.startswith((" ", "\t")):
            port, props = line.strip(), ""
            continue
        text = line.strip()
        if text.startswith("properties:"):
            props = text
            continue
        if port is None:
            continue
        kind = "audio" if "audio" in text else "midi" if "midi" in text else None
        if kind:
            direction = "in" if "input" in props else "out"
            client = port.split(":", 1)[0]
            out.setdefault(client, {}).setdefault("%s_%s" % (kind, direction), []).append(port)
    return out


def graph_before_host(env, limit_s=READY_LIMIT_S, poll_s=0.05):
    """the clients on the graph once the last host's have left: its process is gone a moment before JACK drops its clients,
    and one still there would be counted out of this row's. Failed when one stays"""
    end = time.monotonic() + limit_s
    while True:
        graph = set(ports(env))
        left = sorted(c for c in graph if c.startswith("effect_"))
        if not left:
            return graph
        if time.monotonic() >= end:
            raise Failed("%s still on the graph %.0f s after the last host stopped" % (", ".join(left), limit_s))
        time.sleep(poll_s)


def connected(env, a, b):
    return b in run(["jack_lsp", "-c", a], env).split()


class JackProbe:
    """a JACK client of the private server that counts its xruns and reads the latency JACK reports. It registers no
    port and no process callback, so it adds nothing to the cycle it watches. `lib` is libjack, or a stand-in in the
    unit tests."""

    NO_START = 0x01  # JackNoStartServer
    SERVER_NAME = 0x04  # JackServerName
    CAPTURE = 0  # JackCaptureLatency

    class Range(ctypes.Structure):
        _fields_ = [("min", ctypes.c_uint32), ("max", ctypes.c_uint32)]

    def __init__(self, server, lib=None, name="omx-bench-probe"):
        if lib is None:
            for so in ("libjack.so.0", "libjack.so"):
                try:
                    lib = ctypes.CDLL(so, use_errno=True)
                    break
                except OSError:
                    pass
            else:
                raise SystemExit("bench: libjack is needed to count xruns (package jackd2)")
        self.lib = lib
        self.total = 0
        self.server_gone = False
        self._bind()
        status = ctypes.c_int(0)
        self.client = lib.jack_client_open(name.encode(), self.NO_START | self.SERVER_NAME, ctypes.byref(status),
                                           server.encode())
        if not self.client:
            raise SystemExit("bench: cannot open a JACK client on server %s (status %d)" % (server, status.value))
        self._callback = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)(self._on_xrun)
        if lib.jack_set_xrun_callback(self.client, self._callback, None) != 0:
            raise SystemExit("bench: cannot set the xrun callback on server %s" % server)
        self._shutdown = ctypes.CFUNCTYPE(None, ctypes.c_void_p)(self._on_shutdown)
        lib.jack_on_shutdown(self.client, self._shutdown, None)
        if lib.jack_activate(self.client) != 0:
            raise SystemExit("bench: cannot activate the xrun probe on server %s" % server)

    def _bind(self):
        lib = self.lib
        vp, ci = ctypes.c_void_p, ctypes.c_int
        for name, res, args in (
                ("jack_client_open", vp, [ctypes.c_char_p, ci, ctypes.POINTER(ci), ctypes.c_char_p]),
                ("jack_set_xrun_callback", ci, [vp, vp, vp]),
                ("jack_on_shutdown", None, [vp, vp, vp]),
                ("jack_activate", ci, [vp]),
                ("jack_deactivate", ci, [vp]),
                ("jack_client_close", ci, [vp]),
                ("jack_cpu_load", ctypes.c_float, [vp]),
                ("jack_port_by_name", vp, [vp, ctypes.c_char_p]),
                ("jack_recompute_total_latencies", ci, [vp]),
                ("jack_port_get_latency_range", None, [vp, ci, ctypes.POINTER(self.Range)])):
            fn = getattr(lib, name)
            try:
                fn.restype, fn.argtypes = res, args
            except AttributeError:
                pass  # a stand-in function, not a ctypes one

    def _on_xrun(self, _arg):
        self.total += 1
        return 0

    def _on_shutdown(self, _arg):
        self.server_gone = True

    def _alive(self):
        if self.server_gone:
            raise Failed("the JACK server went away")

    def count(self):
        """xruns since the probe opened"""
        self._alive()
        return self.total

    def cpu_load(self):
        """the server's DSP load in percent as it computes it, read from its shared memory: what the jack_cpu_load
        tool prints, with no process of its own to schedule and no pipe to lose"""
        if not self.client:
            raise Failed("the probe has no JACK client to read the DSP load from")
        self._alive()
        return float(self.lib.jack_cpu_load(self.client))

    def latency_frames(self, port):
        """the capture latency JACK reports at an input port, in frames, the longest of its range: the delay from
        the sources to the port as the clients on the path declared it; None when the port is not there"""
        self._alive()
        p = self.lib.jack_port_by_name(self.client, port.encode())
        if not p:
            return None
        self.lib.jack_recompute_total_latencies(self.client)
        rng = self.Range()
        self.lib.jack_port_get_latency_range(p, self.CAPTURE, ctypes.byref(rng))
        return int(rng.max)

    def close(self):
        if self.client:
            self.lib.jack_deactivate(self.client)
            self.lib.jack_client_close(self.client)
            self.client = None


def probe_serve(probe, requests, reply):
    """the probe's side of ProbeProcess: one JSON request per line, one JSON answer per line, until close"""
    ops = {"count": probe.count, "cpu_load": probe.cpu_load, "latency_frames": probe.latency_frames}
    for line in requests:
        req = json.loads(line)
        if req["op"] == "close":
            probe.close()
            reply.write(json.dumps({"ok": None}) + "\n")
            reply.flush()
            return
        try:
            answer = {"ok": ops[req["op"]](*req.get("args", []))}
        except Failed as e:
            answer = {"error": str(e)}
        reply.write(json.dumps(answer) + "\n")
        reply.flush()


def probe_child(server):
    """the process ProbeProcess starts. What libjack prints goes to stderr, so it never lands among the answers, and the
    process does not outlive the runner even while it is stuck inside a libjack call"""
    reply = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    ctypes.CDLL(None).prctl(1, int(signal.SIGKILL))  # PR_SET_PDEATHSIG
    try:
        probe = JackProbe(server)
    except SystemExit as e:
        reply.write(json.dumps({"error": str(e)}) + "\n")
        reply.flush()
        return
    reply.write(json.dumps({"ok": True}) + "\n")
    reply.flush()
    probe_serve(probe, sys.stdin, reply)


class ProbeProcess:
    """the JackProbe of a run, in a process of its own: a server that stops answering holds a libjack call forever, and
    here that costs one row, not the run. A call past PROBE_TIMEOUT_S kills the process and raises JackUnanswered, so the
    row fails with that reason and the server is started again. close always returns. `argv` replaces the probe's
    program in the unit tests"""

    def __init__(self, server, procs, argv=None):
        self.procs = procs
        self.buf = b""
        self.proc = subprocess.Popen(argv or [sys.executable, "-I", os.path.abspath(__file__), "--probe-child", server],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=procs.env,
                                     start_new_session=True)
        self.proc.name = "omx-bench-probe"
        procs.live.append(self.proc)
        self._answer()

    def _kill(self):
        if self.proc:
            proc, self.proc = self.proc, None
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
            self.procs.stop(proc)

    def _lost(self, why):
        self._kill()
        raise JackUnanswered("JACK did not answer: the xrun probe %s" % why)

    def _answer(self):
        fd = self.proc.stdout.fileno()
        end = time.monotonic() + PROBE_TIMEOUT_S
        while b"\n" not in self.buf:
            left = end - time.monotonic()
            if left <= 0:
                self._lost("timed out after %g s" % PROBE_TIMEOUT_S)
            if select.select([fd], [], [], left)[0]:
                chunk = os.read(fd, 4096)
                if not chunk:
                    self._lost("exited")
                self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        answer = json.loads(line)
        if "error" in answer:
            if "libjack is needed" in answer["error"]:
                self._kill()
                raise SystemExit(answer["error"])
            self._lost("said: " + answer["error"])
        return answer["ok"]

    def _ask(self, op, *args):
        if not self.proc:
            raise JackUnanswered("JACK did not answer: the xrun probe is gone")
        try:
            self.proc.stdin.write((json.dumps({"op": op, "args": list(args)}) + "\n").encode())
            self.proc.stdin.flush()
        except OSError:
            self._lost("exited")
        return self._answer()

    def count(self):
        return self._ask("count")

    def cpu_load(self):
        return self._ask("cpu_load")

    def latency_frames(self, port):
        return self._ask("latency_frames", port)

    def close(self):
        if self.proc:
            try:
                self._ask("close")
            except JackUnanswered:
                pass
            self._kill()


class CycleProcess(ProbeProcess):
    """the CycleProbe of one row in a process of its own (cycle_probe_child), spoken to as ProbeProcess speaks to the
    xrun probe: a hung call costs the row, never the run. `port` is its input, wired from the row's last output"""

    def __init__(self, server, procs, argv=None):
        super().__init__(server, procs, argv or [sys.executable, "-I", os.path.abspath(__file__), "--cycle-probe-child",
                                                 server])
        self.proc.name = "omx-bench-cycle"
        self.port = CycleProbe.CLIENT + ":in"

    def mark(self):
        return self._ask("mark")

    def read(self):
        return self._ask("read")


def log_size(logdir, name):
    try:
        return os.path.getsize(os.path.join(logdir, name + ".log"))
    except OSError:
        return 0


def log_since(logdir, name, start):
    """what a host wrote to its log after byte start"""
    try:
        with open(os.path.join(logdir, name + ".log"), "rb") as f:
            f.seek(start)
            return f.read().decode(errors="replace")
    except OSError:
        return ""


def jack_log_xruns(path, offset):
    """the xrun events the JACK server's own log names from offset on, and the new end of the file. The server
    writes one XRun line per client that missed the cycle, all of them together, so a run of consecutive lines that
    name an xrun is one event, whatever the number of clients late in it (jack_log_xrun_lines)"""
    _, events, end = jack_log_xrun_lines(path, offset)
    return events, end


def jack_log_xrun_lines(path, offset):
    """(late-client lines, events, new end) the JACK server's log names from offset on: jack2 writes one
    `JackEngine::XRun: client ...` line per client that missed the cycle (jack_log_xruns groups a run of them into one
    event). Each such line is one xrun notification the probe also hears"""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            raw = f.read()
    except OSError:
        return 0, 0, offset
    lines = events = 0
    in_burst = False
    for line in raw.decode(errors="replace").splitlines():
        named = "xrun" in line.lower()
        lines += 1 if named else 0
        if named and not in_burst:
            events += 1
        in_burst = named
    return lines, events, offset + len(raw)


# the counters of a window agree when they differ by no more than this, or a tenth of the larger
XRUN_TOLERANCE = 2


def xrun_sources_agree(counted, logged):
    return abs(counted - logged) <= max(XRUN_TOLERANCE, max(counted, logged) // 10)


def window_xruns(counted, logged, late_lines=None):
    """(xruns, counters, note) of one window from three counters (review 2026-12-02, F12):

      xruns_clients  what the probe's xrun callback counted. jack2 notifies every client once for each overrun of the
                     driver AND once for each client that missed the cycle, so 16 late clients of one cycle are 16
      xruns_log      the events of the server's own log: a run of consecutive `client ... was not finished` lines is
                     one event, whatever the number of clients in it
      xruns_driver   the driver's overruns: the probe's count less the late-client lines of the log (each of those
                     lines is a notification the probe heard too), never below 0

    The row's xruns is the driver's; the other two stand beside it and no rule takes the larger. `logged` None is a
    server with no such log (--stack pipewire): the probe's count alone is the row's, and the other two are None.
    Pre: counted >= 0; logged and late_lines both None or both counts"""
    if counted < 0:
        raise ValueError("window_xruns: a negative probe count %r" % (counted,))
    if logged is None:
        return counted, {"xruns_clients": counted, "xruns_log": None, "xruns_driver": None}, ""
    if late_lines is None:
        late_lines = logged
    if counted < late_lines:
        # the probe missed notifications the log proves were sent: the driver's count is not known, and the row
        # counts the log's events rather than read a deaf probe as no xrun
        counters = {"xruns_clients": counted, "xruns_log": logged, "xruns_driver": None}
        note = "" if xrun_sources_agree(counted, logged) else (
            "xruns: the probe heard %d notification(s), jackd logged %d event(s); the driver's count is not known"
            % (counted, logged))
        return logged, counters, note
    driver = counted - late_lines
    counters = {"xruns_clients": counted, "xruns_log": logged, "xruns_driver": driver}
    note = ""
    if not xrun_sources_agree(counted, logged):
        note = "xruns: the driver overran %d time(s); the probe heard %d notification(s), jackd logged %d event(s)" % (
            driver, counted, logged)
    return driver, counters, note


# ---------------------------------------------------------------- cycle end, from a client at the end of the graph


def cycle_summary(ends_us, period_us, seconds):
    """{period_us, cycle_end_p50, cycle_end_p99, cycle_end_p999, cycle_end_max, misses_per_hour} of the cycle-end times
    one window recorded (µs from the start of each cycle to the moment the probe at the end of the graph ran): the worst
    case a DSP-load mean hides. A miss is a cycle that ended past its period. Empty input reads None for each figure.
    Pre: period_us > 0 and seconds > 0"""
    if not period_us > 0 or not seconds > 0:
        raise ValueError("cycle_summary: the period and the window must be positive (%r, %r)" % (period_us, seconds))
    out = {"period_us": round(period_us, 1)}
    if not ends_us:
        out.update({k: None for k in ("cycle_end_p50", "cycle_end_p99", "cycle_end_p999", "cycle_end_max",
                                       "misses_per_hour")})
        return out
    v = sorted(ends_us)

    def pct(q):
        return round(v[min(len(v) - 1, int(q * len(v)))], 1)
    out.update({"cycle_end_p50": pct(0.50), "cycle_end_p99": pct(0.99), "cycle_end_p999": pct(0.999),
                "cycle_end_max": round(v[-1], 1),
                "misses_per_hour": round(sum(1 for x in v if x > period_us) * 3600.0 / seconds, 1)})
    return out


class CycleProbe:
    """a JACK client whose input is wired from the row's last output, so the graph runs it after every plugin: its
    process callback stores, each cycle, the time since the cycle began (jack_get_cycle_times) into a preallocated
    array. Runs in a process of its own (cycle_probe_child) with nothing else to do, so its callback never waits for
    the interpreter. Its cost is one Python call a cycle (tens of µs on a Pi 5), said in bench/README.md"""

    CLIENT = "omx-bench-cycle"
    MAX_CYCLES = 1 << 20  # 8 MB of doubles: a 600 s window at 192000/128 is 900 000 cycles

    def __init__(self, server, lib):
        self.lib = lib
        vp, ci, u32, u64 = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_uint64
        for name, res, args in (
                ("jack_client_open", vp, [ctypes.c_char_p, ci, ctypes.POINTER(ci), ctypes.c_char_p]),
                ("jack_port_register", vp, [vp, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_ulong]),
                ("jack_set_process_callback", ci, [vp, vp, vp]),
                ("jack_activate", ci, [vp]), ("jack_deactivate", ci, [vp]), ("jack_client_close", ci, [vp]),
                ("jack_get_time", u64, []),
                ("jack_get_cycle_times", ci, [vp, ctypes.POINTER(u32), ctypes.POINTER(u64), ctypes.POINTER(u64),
                                              ctypes.POINTER(ctypes.c_float)])):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args
        status = ctypes.c_int(0)
        self.client = lib.jack_client_open(self.CLIENT.encode(), JackProbe.NO_START | JackProbe.SERVER_NAME,
                                           ctypes.byref(status), server.encode())
        if not self.client:
            raise SystemExit("bench: the cycle probe cannot open a JACK client (status %d)" % status.value)
        lib.jack_port_register(self.client, b"in", b"32 bit float mono audio", 0x1, 0)  # JackPortIsInput
        import array
        self.ends = array.array("d", bytes(8 * self.MAX_CYCLES))
        self.n = 0
        self.period = 0.0
        self._f, self._cur, self._next, self._per = u32(), u64(), u64(), ctypes.c_float()
        self._cb = ctypes.CFUNCTYPE(ci, u32, vp)(self._process)
        lib.jack_set_process_callback(self.client, self._cb, None)
        if lib.jack_activate(self.client) != 0:
            raise SystemExit("bench: cannot activate the cycle probe")

    def _process(self, _nframes, _arg):
        lib = self.lib
        if lib.jack_get_cycle_times(self.client, ctypes.byref(self._f), ctypes.byref(self._cur),
                                    ctypes.byref(self._next), ctypes.byref(self._per)) == 0:
            if self.n < len(self.ends):
                self.ends[self.n] = float(lib.jack_get_time() - self._cur.value)
                self.n += 1
            self.period = self._per.value
        return 0

    def mark(self):
        """forget what was recorded: the window starts now"""
        self.n = 0

    def ends_us(self):
        return list(self.ends[:self.n])

    def close(self):
        if self.client:
            self.lib.jack_deactivate(self.client)
            self.lib.jack_client_close(self.client)
            self.client = None


def cycle_probe_child(server):
    """the process the runner starts for the CycleProbe: `mark` starts the window, `read` answers the cycle-end times
    and the period (one JSON line), `close` ends it"""
    reply = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    ctypes.CDLL(None).prctl(1, int(signal.SIGKILL))  # PR_SET_PDEATHSIG
    try:
        lib = ctypes.CDLL("libjack.so.0", use_errno=True)
        probe = CycleProbe(server, lib)
    except (OSError, SystemExit) as e:
        reply.write(json.dumps({"error": str(e)}) + "\n")
        reply.flush()
        return
    reply.write(json.dumps({"ok": CycleProbe.CLIENT + ":in"}) + "\n")
    reply.flush()
    for line in sys.stdin:
        op = json.loads(line)["op"]
        if op == "mark":
            probe.mark()
            answer = {"ok": None}
        elif op == "read":
            answer = {"ok": {"ends_us": probe.ends_us(), "period_us": probe.period}}
        else:
            probe.close()
            reply.write(json.dumps({"ok": None}) + "\n")
            reply.flush()
            return
        reply.write(json.dumps(answer) + "\n")
        reply.flush()


# ---------------------------------------------------------------- the protocol


class Control:
    """one controller connection to a mod-host protocol port, held for the life of the host, as a controller holds
    it: NUL-terminated lines, one reply each (the same framing as lib/send.sh)"""

    def __init__(self, port, proc, limit_s=READY_LIMIT_S):
        end = time.monotonic() + limit_s
        while True:
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise Failed("the host exited at start (exit %s)" % proc.returncode)
                if time.monotonic() > end:
                    raise Failed("no host on port %d after %.0f s" % (port, limit_s))
                time.sleep(0.05)
        self.sock.settimeout(60)

    def cmd(self, line):
        self.sock.sendall(line.encode() + b"\0")
        buf = b""
        while not buf.endswith(b"\0"):
            chunk = self.sock.recv(65536)
            if not chunk:
                raise Failed("the host closed the connection on: " + line)
            buf += chunk
        return buf[:-1].decode(errors="replace").strip()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def free_port(start):
    p = start
    while True:
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            s.close()
            # a daemon may take p+1 as its feedback port
            s = socket.socket()
            s.bind(("127.0.0.1", p + 1))
            s.close()
            return p
        except OSError:
            s.close()
            p += 2


# ---------------------------------------------------------------- the machine and the software


def read(path, default=""):
    try:
        with open(path, "rb") as f:
            return f.read().replace(b"\0", b"").decode(errors="replace").strip()
    except OSError:
        return default


def governors():
    return sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor"))


def governor_now():
    vals = sorted({read(p) for p in governors()})
    if not vals:
        return "none"
    return vals[0] if len(vals) == 1 else "mixed:" + ",".join(vals)


def write_sys(path, value):
    try:
        with open(path, "w") as f:
            f.write(value)
        return True
    except OSError:
        pass
    if shutil.which("sudo"):
        r = subprocess.run(["sudo", "-n", "tee", path], input=value, text=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        return r.returncode == 0
    return False


# what a board maker leaves in a DMI field it did not fill (desk-20261202-1 read "Default string Default string")
DMI_PLACEHOLDERS = re.compile(r"^(default string|to be filled by o\.?e\.?m\.?|system product name|system manufacturer|"
                              r"not applicable|none|o\.?e\.?m\.?|unknown|x\.x)$", re.I)


def dmi_model(get, hostname):
    """the machine's model from DMI: sys_vendor product_name, then board_vendor board_name for a field the maker left a
    placeholder in, then the hostname; never a placeholder (review 2026-12-02, F23). `get(name)` reads
    /sys/class/dmi/id/<name> ("" when absent). Post: a non-empty string with no placeholder word in it"""
    def real(name):
        v = (get(name) or "").strip()
        return "" if not v or DMI_PLACEHOLDERS.match(v) else v
    for pair in (("sys_vendor", "product_name"), ("board_vendor", "board_name")):
        vendor, name = real(pair[0]), real(pair[1])
        if name:
            return ("%s %s" % (vendor, name)).strip()
    out = hostname or "unknown"
    assert out and not DMI_PLACEHOLDERS.match(out), out
    return out


def machine(cls):
    host = socket.gethostname() or "unknown"
    model = read("/proc/device-tree/model") or dmi_model(lambda n: read("/sys/class/dmi/id/" + n), host)
    cpu = ""
    for line in read("/proc/cpuinfo").splitlines():
        if line.lower().startswith("model name"):
            cpu = line.split(":", 1)[1].strip()
            break
    if not cpu and shutil.which("lscpu"):
        for line in subprocess.run(["lscpu"], stdout=subprocess.PIPE, text=True).stdout.splitlines():
            if line.startswith("Model name:"):
                cpu = line.split(":", 1)[1].strip()
                break
    mem = 0
    for line in read("/proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            mem = int(line.split()[1]) // 1024
    rel = {}
    for line in read("/etc/os-release").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            rel[k] = v.strip('"')
    os_name = ("%s %s" % (rel.get("NAME", "Linux").split()[0], rel.get("VERSION_ID", ""))).strip()
    return {"class": cls, "model": model, "cpu": cpu or "unknown", "cores": os.cpu_count() or 1, "ram_mb": mem,
            "os": os_name, "kernel": os.uname().release, "governor": governor_now(), "hostname": host}


def package_of(path):
    """(package, version) of the installed package that owns path, from dpkg or rpm"""
    real = os.path.realpath(path)
    for cand in dict.fromkeys([path, real]):
        if shutil.which("dpkg-query"):
            r = subprocess.run(["dpkg-query", "-S", cand], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            if r.returncode == 0 and ":" in r.stdout:
                pkg = r.stdout.split(":", 1)[0].split(",")[0].strip()
                v = subprocess.run(["dpkg-query", "-W", "-f", "${Version}", pkg], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True).stdout.strip()
                return pkg, v or None
        if shutil.which("rpm"):
            r = subprocess.run(["rpm", "-qf", "--qf", "%{NAME} %{VERSION}-%{RELEASE}\n", cand], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True)
            if r.returncode == 0 and r.stdout.strip():
                pkg, v = r.stdout.splitlines()[0].split(" ", 1)
                return pkg, v
    return None, None


def apt_origin(policy):
    """the origin of the installed version in `apt-cache policy <pkg>` output: the first source line under the `***`
    line, as `<url> <suite/component>`; "local" when the only source is dpkg's status file (installed from a file);
    None when nothing is installed"""
    lines = policy.splitlines()
    for n, line in enumerate(lines):
        if line.strip().startswith("***"):
            for src in lines[n + 1:]:
                words = src.split()
                if len(words) < 2 or not words[0].lstrip("-").isdigit():
                    break
                if words[1] == "/var/lib/dpkg/status":
                    continue
                return " ".join(words[1:3])
            return "local"
    return None


# a dnf origin that is no channel: installed from a file on the command line, or not known
DNF_NO_CHANNEL = ("@commandline", "<unknown>", "@System", "")


def package_channel(pkg):
    """where the installed package `pkg` came from: the apt origin (apt_origin) or dnf's from_repo; None when it cannot
    be read. A value of `local` or in DNF_NO_CHANNEL is no channel"""
    if shutil.which("apt-cache"):
        r = subprocess.run(["apt-cache", "policy", pkg], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if r.returncode == 0:
            return apt_origin(r.stdout)
    if shutil.which("dnf"):
        r = subprocess.run(["dnf", "-q", "repoquery", "--installed", "--qf", "%{from_repo}\n", pkg],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.split()[0]
    return None


def from_a_channel(origin):
    return bool(origin) and origin != "local" and origin not in DNF_NO_CHANNEL


def package_version(pkg):
    """the installed version of the package named `pkg`, from dpkg or rpm; None when it is not installed"""
    if shutil.which("dpkg-query"):
        r = subprocess.run(["dpkg-query", "-W", "-f", "${Status} ${Version}", pkg], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
        if r.returncode == 0 and "installed" in r.stdout.split(" ", 3)[:3]:
            return r.stdout.rsplit(" ", 1)[-1] or None
    if shutil.which("rpm"):
        r = subprocess.run(["rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}", pkg], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


# the packages a run records beside the hosts' programs (review 2026-12-02, §3.3 Versions): the libraries the hosts run
# on and the qualification store the daemon reads; each recorded with the channel it came from
LIBRARY_PACKAGES = ("omx-clap-core", "libomx-clap1", "omx-dsp", "libomx-dsp1", "plugin-qualify",
                    "plugin-qualification-db", "plugin-qualification-db-base", "omx-plugins-clap", "omx-plugins-lv2")


def program_version(name):
    path = shutil.which(name)
    if not path:
        return None
    _, v = package_of(path)
    if v:
        return v
    for flag in ("-V", "--version"):
        try:
            out = subprocess.run([path, flag], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        m = re.search(r"\d+\.\d+[\w.+~-]*", out)
        if m:
            return m.group(0) + " (not packaged)"
    return "not packaged"


def pipewire_software():
    """--stack pipewire's server versions, over software()'s jackd"""
    return {"jack": program_version("pipewire"), "wireplumber": program_version("wireplumber")}


PROGRAMS = (("plugin-hostd", "plugin-hostd"), ("omx-clap-host", "omx-clap-host"), ("mod-host", "mod-host"),
            ("jalv", "jalv"), ("jack", "jackd"))


def software(plugin_files, with_channels=False):
    """{name: version} of the hosts' programs, the plugins' packages, the LIBRARY_PACKAGES installed and the kernel;
    with_channels, also {package: origin} of each packaged one (package_channel). A program no package owns reads
    `<version> (not packaged)` or `not packaged`"""
    sw, owners = {}, {}
    for key, prog in PROGRAMS:
        sw[key] = program_version(prog)
        path = shutil.which(prog)
        if path:
            owners[key] = package_of(path)[0]
    for f in plugin_files:
        pkg, v = package_of(f)
        if pkg and pkg not in sw:
            sw[pkg] = v
            owners[pkg] = pkg
    for pkg in LIBRARY_PACKAGES:
        if pkg not in sw:
            v = package_version(pkg)
            if v:
                sw[pkg], owners[pkg] = v, pkg
    sw["kernel"] = os.uname().release
    if not with_channels:
        return sw
    channels = {}
    for key, pkg in owners.items():
        if pkg:
            channels[key] = package_channel(pkg) or "unknown"
    return sw, channels


def unpackaged(sw, channels):
    """the entries of a run's software that come from no channel: a program no package owns, or a package installed
    from a file (review 2026-12-02, F22: hand-installed hosts on the Pi). A program that is not installed at all (None)
    is not one: its rows are unsupported"""
    out = []
    for key, v in sw.items():
        if key == "kernel" or v is None:
            continue
        if "not packaged" in str(v):
            out.append("%s %s" % (key, v))
        elif key in channels and not from_a_channel(channels[key]):
            out.append("%s %s (from %s, no channel)" % (key, v, channels[key]))
    return out


def harness_commit(tree=None):
    """{commit, dirty} of the bench's own checkout, or None when it is no git checkout: which harness wrote the
    document (review 2026-12-02, F30)"""
    tree = tree or os.path.dirname(BENCH)
    given = os.environ.get("OMX_BENCH_HARNESS_COMMIT", "")
    if re.match(r"^[0-9a-f]{7,40}$", given):
        # a harness shipped as an archive (the ops playbook's): the commit it was cut from, said by who cut it
        return {"commit": given, "dirty": False}
    if not shutil.which("git"):
        return None
    r = subprocess.run(["git", "-C", tree, "rev-parse", "HEAD"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       text=True)
    if r.returncode != 0:
        return None
    st = subprocess.run(["git", "-C", tree, "status", "--porcelain", "--untracked-files=no"], stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True)
    return {"commit": r.stdout.strip(), "dirty": bool(st.stdout.strip())}


# ---------------------------------------------------------------- plugins


_JALV_SCRATCH = []


def _jalv_scratch():
    """tools/zynthian/jalv_scratch.py, loaded once: the directory every jalv the bench starts stands in, which goes when
    the bench ends (jalv makes its state directory with a relative mkdtemp("jalvXXXXXX") and a killed one never removes
    it)"""
    if _JALV_SCRATCH:
        return _JALV_SCRATCH[0]
    import importlib.util
    path = os.environ.get("JALV_SCRATCH_TOOL") or os.path.join(HERE, "..", "..", "tools", "zynthian", "jalv_scratch.py")
    spec = importlib.util.spec_from_file_location("jalv_scratch", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _JALV_SCRATCH.append(mod)
    return mod


def _search_paths():
    """tools/search-paths.py: the lists plugin-hostd searches, written once in plugin-hostd-protocol's plugin-hostd-protocol/search_paths.h"""
    import importlib.util
    # SEARCH_PATHS_TOOL names it for a copy of bench/ that lives outside the checkout (bench/tests/sabotage.sh)
    path = os.environ.get("SEARCH_PATHS_TOOL") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                                                               "tools", "search-paths.py")
    spec = importlib.util.spec_from_file_location("search_paths", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def clap_dirs():
    return _search_paths().search("clap", env=True)


def lv2_dirs():
    return _search_paths().search("lv2", env=True)


def clap_uri(spec):
    fname, pid = spec.split("#", 1)
    for d in clap_dirs():
        if os.path.exists(os.path.join(d, fname)):
            return clap_address(os.path.join(d, fname), pid), os.path.join(d, fname)
    return None, None


def _names(manifest, uri):
    """whether a manifest names a plugin, written whole (<uri>) or through one of its @prefix lines (fil4:stereo)"""
    if "<%s>" % uri in manifest:
        return True
    for prefix, base in re.findall(r"@prefix\s+([\w-]*):\s*<([^>]*)>", manifest):
        if base and uri.startswith(base) and re.search(r"(?m)(^|\s)%s:%s(\s|$)" % (re.escape(prefix), re.escape(uri[len(base):])), manifest):
            return True
    return False


def _enclosing_block(text, pos):
    """(start, end) of the innermost [ ... ] of Turtle `text` around index `pos`, brackets inside "strings" and <iris>
    not counted; None when `pos` is in no block. Pre: 0 <= pos < len(text)"""
    if not 0 <= pos < len(text):
        raise ValueError("_enclosing_block: %d is outside a text of %d" % (pos, len(text)))
    plain = re.sub(r'"(?:[^"\\]|\\.)*"|<[^<>\s]*>', lambda m: " " * len(m.group(0)), text)
    depth, start = 0, None
    for i in range(pos, -1, -1):
        if plain[i] == "]" and i != pos:
            depth += 1
        elif plain[i] == "[":
            if depth == 0:
                start = i
                break
            depth -= 1
    if start is None:
        return None
    depth = 0
    for j in range(start, len(plain)):
        if plain[j] == "[":
            depth += 1
        elif plain[j] == "]":
            depth -= 1
            if depth == 0:
                assert start < pos <= j, (start, pos, j)
                return start, j + 1
    return None


def side_chain_symbols(ttl):
    """the lv2:symbol of every port block of Turtle `ttl` that carries lv2:isSideChain (lv2:portProperty
    lv2:isSideChain, or the full lv2core#isSideChain iri), in the order they come. Such an input is a side chain:
    Zynthian leaves it out of a chain's audio routing (zynautoconnect's sidechain ports), and a chain's worker does not
    sum it into the member's main input. Post: a list of distinct non-empty symbols"""
    out = []
    for m in re.finditer(r"lv2:isSideChain\b|lv2core#isSideChain>", ttl):
        block = _enclosing_block(ttl, m.start())
        if not block:
            continue
        sym = re.search(r'(?:\blv2:symbol|lv2core#symbol>)\s+"([^"]+)"', ttl[block[0]:block[1]])
        if sym and sym.group(1) not in out:
            out.append(sym.group(1))
    assert all(out) and len(set(out)) == len(out), out
    return out


def side_chain_port(port, symbols):
    """whether JACK port `port` (client:name) is a side-chain input of `symbols`: named by the symbol, as a host of one
    plugin names its ports (mod-host, jalv: effect_1:lv2_sidechain_in), or effect_<n>_<symbol>, as a chain's worker
    names a member's port on the chain's one client (effect_0:effect_1_lv2_sidechain_in)"""
    name = port.split(":", 1)[-1]
    return any(name == s or re.fullmatch(r"effect_\d+_" + re.escape(s), name) for s in symbols)


class Catalog:
    def __init__(self, table, pianoteq_dir):
        self.plugins = table["plugins"]
        self.midi = table["midi"]
        self.pianoteq_dir = pianoteq_dir
        self.manifests = {}

    def name(self, key):
        return self.plugins[key]["name"]

    def needs(self, key):
        if self.plugins[key].get("unresolved"):
            # an item of the Zynthian family whose build tools/zynthian/engines-list.py --resolve did not find here
            raise Refused(self.plugins[key]["unresolved"])
        if self.plugins[key].get("needs") == "pianoteq" and not self.pianoteq_dir:
            raise Refused("Pianoteq is not on this machine (no --pianoteq-dir)")

    def for_host(self, key, host, fmt=None):
        """(uri the host takes, label for the document, note) for one plugin on one host"""
        self.needs(key)
        p = self.plugins[key]
        if host in ("H1", "H2"):
            if fmt != "lv2" and "clap" in p:
                uri, _ = clap_uri(p["clap"])
                if not uri:
                    raise Refused("%s is not installed as CLAP" % p["name"])
                return uri, "%s (CLAP)" % p["name"], None
            if fmt == "clap":
                raise Refused("%s has no CLAP build" % p["name"])
            self.lv2_installed(p)
            return "lv2:" + p["lv2"], "%s (LV2)" % p["name"], None
        if fmt == "clap":
            raise Refused("%s runs LV2 only" % HOST_PROGRAM[host])
        if "lv2" not in p:
            raise Refused("%s has no LV2 build" % p["name"])
        self.lv2_installed(p)
        return p["lv2"], "%s (LV2)" % p["name"], p["name"] if "clap" in p else None

    def naming(self, p):
        """the manifests of the bundles that name the LV2 plugin `p` (a scenarios.json entry with an "lv2" uri), [] when
        none on this machine does"""
        uri = "<%s>" % p["lv2"]
        if uri not in self.manifests:
            dirs = ([self.pianoteq_dir] if self.pianoteq_dir else []) + lv2_dirs()
            found = [m for d in dirs for pat in ("manifest.ttl", "*.lv2/manifest.ttl")
                     for m in glob.glob(os.path.join(d, pat))]
            self.manifests[uri] = [m for m in found if _names(read(m), p["lv2"])]
        return self.manifests[uri]

    def lv2_installed(self, p):
        """a plugin no bundle's manifest names is not on this machine: the row is unsupported, not a failed add"""
        if not self.naming(p):
            raise Refused("%s is not installed (no LV2 bundle names %s)" % (p["name"], p["lv2"]))

    def side_chains(self, key):
        """the port symbols of plugin `key` that its LV2 bundle marks lv2:isSideChain (ZamComp's lv2_sidechain_in), read
        from every .ttl of the bundles that name it; empty for a plugin with no LV2 build or none installed. A CLAP
        plugin's side chain is a port that is not main, which a CLAP host does not put in the chain's flow"""
        p = self.plugins[key]
        if "lv2" not in p:
            return frozenset()
        out = set()
        for manifest in self.naming(p):
            for ttl in glob.glob(os.path.join(os.path.dirname(manifest), "*.ttl")):
                out.update(side_chain_symbols(read(ttl)))
        return frozenset(out)

    def files(self):
        out = []
        for p in self.plugins.values():
            if "clap" in p:
                _, f = clap_uri(p["clap"])
                if f:
                    out.append(f)
        for d in lv2_dirs():
            for b in ("omx-comp.lv2", "calf.lv2"):
                m = os.path.join(d, b, "manifest.ttl")
                if os.path.exists(m):
                    out.append(m)
        return list(dict.fromkeys(out))


# ---------------------------------------------------------------- pins for the plan and pool modes


def pin_key(uri):
    """the uri a pin line of the daemon's pin store names: an LV2 plugin's bare URI, any other as the add names it"""
    return uri[len("lv2:"):] if uri.startswith("lv2:") else uri


LEARN_WAIT_S = 15


def learned_all(store, uris):
    """whether the pin store at path store holds a line for each of uris (the daemon's key: pin_key)"""
    try:
        with open(store) as f:
            have = {line.split()[1] for line in f if line.startswith("pin_set ") and len(line.split()) > 1}
    except OSError:
        return False
    return all(pin_key(u) in have for u in uris)


def set_verdicts(store, verdicts):
    """the daemon's pin store with a verdict on the line of each uri in verdicts ({uri: word}), replacing any it had;
    the other lines as they were. Failed when a uri has no line: the daemon never learned it"""
    out, seen = [], set()
    # the daemon keeps an LV2 plugin's pin under its bare URI, the uri an add names with lv2: before it
    by_pin = {pin_key(u): u for u in verdicts}
    for line in store.splitlines():
        words = line.split()
        if len(words) >= 4 and words[0] == "pin_set" and words[1] in by_pin:
            seen.add(by_pin[words[1]])
            line = " ".join([w for w in words if not w.startswith("verdict=")] + ["verdict=" + verdicts[by_pin[words[1]]]])
        out.append(line)
    missing = sorted(set(verdicts) - seen)
    if missing:
        raise Failed("the daemon recorded no pin for %s" % ", ".join(missing))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- hosts


# The machine's qualification store, which a root plugin-hostd reads its pins from (pins-from-the-store): the bench's own
# pin store rows (first-use: learn_pins, and the plan rows' verdicts) run their daemon where those directories are empty,
# so it learns every plugin and holds the verdicts the row declares, as on 2026-12-08 before the Pi's store pinned them
# (plugin-hostd#2: the store had pinned the Guitarix trio, nothing was learned, learn_pins found no pin store)
MACHINE_STORES = ("/var/lib/omx/qualification", "/usr/share/omx/qualification")


def own_store(argv):
    """argv run in a mount namespace of its own, a private empty tmpfs over each machine store directory that exists
    (root only: unshare -m; under another user the daemon opens the user's store, the bench's own already)"""
    if os.geteuid() != 0 or not shutil.which("unshare"):
        return argv
    script = 'for d in "$@"; do case $d in --) shift; break;; esac; [ -d "$d" ] && mount -t tmpfs bench-own-store "$d"; ' \
             'shift; done; exec "$@"'
    return ["unshare", "-m", "--propagation", "private", "sh", "-c", script, "sh"] + list(MACHINE_STORES) + ["--"] + argv


class Host:
    """one host program started for one scenario row"""

    def __init__(self, key, procs, env, workdir, port, conf=("require_pins 0",), extra_args=()):
        self.own_fallback = set()
        self.key, self.procs, self.env, self.workdir, self.port = key, procs, env, workdir, port
        self.conf = conf
        self.extra_args = list(extra_args)
        self.proc = None
        self.ctl = None
        self.jalvs = {}
        self.replies = []  # the daemon's `placed` answer of every add that named a rack or a place= (#354)
        self.predates_place = False  # the daemon answered place=auto as a line it does not know: added `default`

    def start(self):
        if self.key == "H1":
            self.proc = self.procs.spawn(["omx-clap-host", "-n", "-p", str(self.port)] + self.extra_args, "H1",
                                         self.env)
        elif self.key == "H2":
            conf = os.path.join(self.workdir, "plugin-hostd.conf")
            with open(conf, "w") as f:
                f.write("".join(line + "\n" for line in self.conf))
            argv = ["plugin-hostd", "-n", "-p", str(self.port), "-c", conf]
            if "pin_mode first-use" in self.conf:
                argv = own_store(argv)
            self.proc = self.procs.spawn(argv, "H2", self.env)
        elif self.key == "H3":
            self.proc = self.procs.spawn(["mod-host", "-n", "-p", str(self.port)], "H3", self.env)
        if self.key != "H4":
            self.ctl = Control(self.port, self.proc)

    def roots(self):
        if self.key == "H4":
            return [p.pid for p in self.jalvs.values() if p.poll() is None]
        return [self.proc.pid] if self.proc and self.proc.poll() is None else []

    def pids(self):
        """the processes whose audio the row measures, alive now: the host's own and every descendant; under
        plugin-hostd the daemon and the workers its worker_list names, never its bookkeeping children. After an `add`
        the daemon forks a descriptor scan (plugin-hostd-probe, omx-clap-scan) and a store sync (plugin-qualify-sync
        with its helpers) of a plugin new to the run's state directory; each lives seconds (tens on a Pi 5 loading
        Surge XT) and exits on its own. Counted as the host, their normal exit read as 'a host process exited during
        the window' and their memory joined the row (plugin-hostd#383). Precondition: under plugin-hostd the
        controller is connected (start), refused by name"""
        if self.key == "H2":
            if self.ctl is None:
                raise Failed("pids: plugin-hostd's controller is not connected (start the host first)")
            out = self.roots() + [pid for _, pid, _, _, _, _ in self.workers()]
        else:
            out = []
            for r in self.roots():
                out += [r] + descendants(r)
        return [p for p in dict.fromkeys(out) if alive(p)]

    def bookkeeping(self):
        """plugin-hostd's descendants that are not the daemon nor a worker, alive now: its descriptor scan and store
        sync of a plugin new to the run's state directory (pids). [] for the other hosts, which fork nothing of the
        kind"""
        if self.key != "H2":
            return []
        own = set(self.pids())
        return [p for r in self.roots() for p in descendants(r) if p not in own and alive(p)]

    def wait_bookkeeping(self, limit_s):
        """until bookkeeping is empty, so that the window holds the plugin alone, at most limit_s; what still runs at
        the limit, [] when all is gone. Precondition: limit_s > 0, refused by name"""
        if not limit_s > 0:
            raise ValueError("wait_bookkeeping: the limit must be a positive number of seconds, not %r" % (limit_s,))
        end = time.monotonic() + limit_s
        left = self.bookkeeping()
        while left and time.monotonic() < end:
            time.sleep(0.05)
            left = self.bookkeeping()
        return left

    def workers(self):
        """plugin-hostd's worker_list: [(worker, pid, format, state, place, [instances])]"""
        reply = self.ctl.cmd("worker_list").split()
        out = []
        for rec in reply[2:]:
            f = rec.split(":")
            # an id followed by ! is an instance the pins read again refuse, still running
            insts = [int(i.rstrip("!")) for i in f[-1].split(",") if i.rstrip("!").isdigit()]
            # <worker>:<pid>:<format>:<state>:<core>:<pool>:<place>:<instances> (docs/placement.md), the place holding
            # colons of its own
            out.append((f[0], int(f[1]), f[2], f[3], ":".join(f[6:-1]), insts))
        return out

    def wait_workers(self, want, what):
        """until worker_list shows `want` workers, all up; the workers, or Failed after READY_LIMIT_S"""
        end = time.monotonic() + READY_LIMIT_S
        while True:
            ws = self.workers()
            if len(ws) == want and all(w[3] == "up" for w in ws):
                return ws
            if time.monotonic() > end:
                raise Failed("%s: %d workers up of %d wanted after %.0f s" % (
                    what, sum(1 for w in ws if w[3] == "up"), want, READY_LIMIT_S))
            time.sleep(0.01)

    def pooled_all(self, insts, pool_max, name=POOL_NAME, others=0):
        """every instance in the workers of pool:<name>, each holding at most pool_max, the first pool:<name>, each
        overflow pool:<name>#2, #3 (plugin-hostd's pool_config), and `others` workers beside them, all up. plugin-hostd
        keeps a pool per worker row (worker_list's format: a CLAP member and an LV2 one of the same pool run in two
        workers, pool_worker), so a row holding N of them runs ceil(N / pool_max) workers; cvp16 (12 CLAP, 4 LV2) is
        three, not two (Pi 2026-12-15, "3 workers up of 2 wanted"). Failed after READY_LIMIT_S (a daemon before pools
        reads pool:<name> as a client name and gives each add a worker of its own). Returns the workers.

        PRE: pool_max >= 1 (ValueError). POST: the workers of worker_list, shaped as above."""
        if pool_max < 1:
            raise ValueError("pooled_all: pool_max %r" % (pool_max,))
        end = time.monotonic() + READY_LIMIT_S
        while True:
            ws = self.workers()
            holders = [w for w in ws if w[4] == "pool:" + name or w[4].startswith("pool:%s#" % name)]
            rows = {}
            for w in holders:
                rows.setdefault(w[2], []).append(w)
            shaped = (sorted(i for w in holders for i in w[5]) == sorted(insts)
                      and all(len(w[5]) <= pool_max for w in holders)
                      and all(len(hs) == -(-sum(len(w[5]) for w in hs) // pool_max) for hs in rows.values()))
            if shaped and len(ws) == len(holders) + others and all(w[3] == "up" for w in ws):
                assert all(len(w[5]) <= pool_max for w in holders)
                return ws
            if time.monotonic() > end:
                raise Failed("pool: after %.0f s the workers are %s %s holding %s, not pool:%s holding %s at most %d "
                             "each, ceil(n / %d) per row, beside %d others" % (
                                 READY_LIMIT_S, [w[4] for w in ws], [w[3] for w in ws], [w[5] for w in ws], name,
                                 sorted(insts), pool_max, pool_max, others))
            time.sleep(0.01)

    def idle_worker(self, uri, name=POOL_NAME):
        """one empty worker: a plugin added into pool:<name> and removed again, the pool's worker left holding
        nothing (what a rack costs before its first plugin). Refused when the daemon stops an empty pool's worker"""
        self.add(uri, 0, "pool:" + name)
        self.wait_workers(1, "idle-worker")
        reply = self.ctl.cmd("remove 0")
        if reply != "resp 0":
            raise Failed("remove 0 answered '%s'" % reply)
        end = time.monotonic() + READY_LIMIT_S
        while time.monotonic() < end:
            ws = self.workers()
            if len(ws) == 1 and ws[0][3] == "up" and not ws[0][5]:
                return ws
            if not ws:
                raise Refused("this plugin-hostd stops a pool's worker once it is empty: there is no idle worker to "
                              "measure")
            time.sleep(0.05)
        raise Failed("idle-worker: worker_list shows %s after the remove" % self.workers())

    def declare_plan(self, insts, chain=1, others=0, one_segment=False):
        """plan <chain> <insts>: the segments the daemon made, [[inst, ...], ...], once their workers (and `others`
        workers of strips planned before) are up. One segment is a Failed row unless `one_segment` (a strip whose pins
        isolate nothing: the planner's one chain is its answer)"""
        reply = self.ctl.cmd("plan %d " % chain + " ".join(map(str, insts)))
        words = reply.split()
        if len(words) < 3 or words[:2] != ["resp", "0"]:
            raise Failed("plan answered '%s'" % reply)
        segments = [[int(i) for i in seg.split(",")] for seg in words[2].split(";")]
        if sorted(i for seg in segments for i in seg) != sorted(insts):
            raise Failed("plan answered segments '%s' for instances %s" % (words[2], insts))
        if len(segments) < 2 and not one_segment:
            raise Failed("the plan is one segment: no member of the strip was left alone, so it is the chain row")
        self.wait_workers(len(segments) + others, "plan")
        return segments

    def add(self, uri, inst, placement=None, params=None, rack=1):
        """add one plugin with its controls set (`params`, symbol -> value: jalv takes them as -c at start, as Zynthian
        starts it; the other hosts as param_set right after the add, which add_ms counts); returns the client name.
        `placement` is a word of the alias line (own, chain:<n>, pool:<name>, default) or `place=<mode>`, the #354 line
        into `rack`"""
        client = "effect_%d" % inst
        params = params or {}
        if self.key == "H4":
            argv = ["jalv", "-i", "-n", client] + [a for k, v in params.items() for a in ("-c", "%s=%s" % (k, v))] + [uri]
            self.jalvs[inst] = self.procs.spawn(argv, "H4-%d" % inst, self.env)
            end = time.monotonic() + READY_LIMIT_S
            while client not in ports(self.env):
                if self.jalvs[inst].poll() is not None:
                    raise Failed("jalv exited at start for %s" % uri)
                if time.monotonic() > end:
                    raise Failed("jalv shows no JACK client for %s after %.0f s" % (uri, READY_LIMIT_S))
                time.sleep(0.01)
            return client
        if placement and placement.startswith("place="):
            # the one add of plugin-hostd#354: `add <uri> <inst> to <rack> place=<mode>`, answered with the placement
            # chosen and its reasons, kept for the row
            line = "add %s %d to %d %s" % (uri, inst, rack, placement)
            reply = self.ctl.cmd(line)
            words = reply.split()
            if words[:2] == ["resp", str(inst)]:
                self.replies.append("%d %s" % (inst, " ".join(words[2:]) or "-"))
            elif placement == "place=auto" and reply == "resp -902":
                # a daemon before #354 takes no `to <rack>` (-902, a line it does not know): its own default placement
                # (policy_set) is what a controller that does not choose gets there. Any other refusal of auto is the
                # daemon's and fails the row below: read as "predates", cvp16's -501 hid a planner fault (2026-12-15)
                self.predates_place = True
                line = "add %s %d default" % (uri, inst)
                reply = self.ctl.cmd(line)
        else:
            line = "add %s %d" % (uri, inst) + (" " + placement if placement else "")
            reply = self.ctl.cmd(line)
        if placement and placement.startswith("chain:") and reply == "resp -501":
            # the daemon will not put it in the chain (a width the chain's head does not take): the controller adds it
            # in a worker of its own, as Zynthian does
            self.own_fallback.add(inst)
            line = "add %s %d own" % (uri, inst)
            reply = self.ctl.cmd(line)
        if reply.split()[:2] != ["resp", str(inst)] or (reply != "resp %d" % inst and not line.startswith(
                "add %s %d to " % (uri, inst))):
            raise Failed("%s answered '%s' to: %s" % (HOST_PROGRAM[self.key], reply, line))
        for k, v in params.items():
            line = "param_set %d %s %s" % (inst, k, v)
            reply = self.ctl.cmd(line)
            if reply != "resp 0":
                raise Failed("%s answered '%s' to: %s" % (HOST_PROGRAM[self.key], reply, line))
        return client

    def connect(self, a, b):
        if self.key == "H4":
            run(["jack_connect", a, b], self.env)
            return
        reply = self.ctl.cmd("connect %s %s" % (a, b))
        if reply != "resp 0":
            raise Failed("connect %s %s answered '%s'" % (a, b, reply))

    def stop(self):
        if self.ctl:
            self.ctl.close()
        for p in list(self.jalvs.values()):
            self.procs.stop(p)
        if self.proc:
            self.procs.stop(self.proc)


def client_ports(graph, client, kind):
    """the `kind` ports of `client` (audio_in, audio_out, midi_in) in the graph. A client gone from the graph, or one
    without that port, fails the row naming it (plugin-hostd#45: JACK dropped the clients at 96000/64 on the Pi and a
    bare KeyError ended the run)"""
    if client not in graph:
        raise Failed("%s is gone from the graph (JACK dropped the client)" % client)
    found = graph[client].get(kind) or []
    if not found:
        raise Failed("%s has no %s port" % (client, kind))
    return found


def fan(outs, ins):
    """the connections [(output, input)] from the audio outputs `outs` of one client into the audio inputs `ins` of the
    next, as Zynthian routes a chain and as a chain's worker runs it (omx-clap-host clap_chain.c, run_mono): input k
    takes output k; a narrower next client takes every surplus output into its last input, which JACK sums (a mono
    plugin after a stereo one hears L+R), and a wider one takes the last output into every surplus input (a stereo
    plugin after a mono one hears it on both sides).

    Wiring only output k into input k left a mono plugin after a stereo one hearing L alone, 6 dB under what the same
    plugins hear in one chain's worker: the ten-plugin chain read 3 to 7 dB off its one-process-per-plugin twin on the
    Pi 5 (2026-12-02), and the gate called it unstable.

    Pre: `outs` and `ins` are non-empty lists of distinct port names. Post: every output and every input is in a pair,
    and no pair is there twice."""
    if not outs or not ins:
        raise ValueError("fan: no %s port to wire" % ("output" if not outs else "input"))
    if len(set(outs)) != len(outs) or len(set(ins)) != len(ins):
        raise ValueError("fan: a port is named twice in %r -> %r" % (outs, ins))
    pairs = [(outs[min(k, len(outs) - 1)], port) for k, port in enumerate(ins)]
    pairs += [(out, ins[-1]) for out in outs[len(ins):]]
    assert {o for o, _ in pairs} == set(outs) and {i for _, i in pairs} == set(ins), pairs
    assert len(set(pairs)) == len(pairs), pairs
    return pairs


def chain_add_supported(reply):
    """whether the daemon's answer to `chain_get 1` says it adds into a chain (plugin-hostd#348): resp 0 (the chain
    the adds formed) or -522 (no chain 1 declared yet: plugin-hostd 0.23.9 answers so before the first add says
    place=chain). A daemon before #348 has no chain_get, or reads chain:1 as a client name"""
    w = reply.split()
    return w[:1] == ["resp"] and w[1:2] in (["0"], ["-522"])


def wire(host, env, clients, instrument, side_chains=frozenset(), source="sine", parallel=False):
    """sine (or the chords) into the first client, each client into the next, the last into the playback ports, each
    step as fan() wires it. An input side_chain_port() names of `side_chains` (the plugins' side-chain symbols) is left
    unwired, as Zynthian leaves it and as a chain's worker keeps it out of the member's main input: wired, it took the
    right side of a stereo plugin before ZamComp, whose main input then heard L alone, 6 dB under the chain's L+R.

    parallel (instruments only): every client is a channel of its own, as Zynthian runs the same instrument on many
    channels: the chords into each one's MIDI input, each one's outputs into the playback ports (JACK sums them).
    Pre: parallel implies instrument. Post: returns the last client's audio outputs (the capture's source)"""
    graph = ports(env)
    if parallel:
        if not instrument:
            raise ValueError("wire: parallel channels are instruments")
        src = []
        for c in clients:
            if c not in graph:
                raise Failed("%s is gone from the graph (JACK dropped the client)" % c)
            host.connect("seq:out", client_ports(graph, c, "midi_in")[0])
            src = client_ports(graph, c, "audio_out")
            for a, b in fan(src, client_ports(graph, "system", "audio_in")[:2]):
                host.connect(a, b)
        return src
    if instrument:
        host.connect("seq:out", client_ports(graph, clients[0], "midi_in")[0])
        src = []
    else:
        src = client_ports(graph, source, "audio_out")
    for c in clients:
        if c not in graph:
            raise Failed("%s is gone from the graph (JACK dropped the client)" % c)
        ins = [p for p in graph[c].get("audio_in", []) if not side_chain_port(p, side_chains)]
        if src and ins:
            for a, b in fan(src, ins):
                host.connect(a, b)
        src = client_ports(graph, c, "audio_out")
    for a, b in fan(src, client_ports(graph, "system", "audio_in")[:2]):
        host.connect(a, b)
    return src


# ---------------------------------------------------------------- variants of a row


VARIANT_KEYS = ("pool_max", "audio_cores", "thread_pool", "polyphony")
POOLED_MODES = ("pool", "pool-add", "auto")  # the placements whose rows run at each --pool-max


def variants(s, hkey, mode, args, instrument):
    """the variants of one planned row: every combination of the axes that apply to it, as dicts over VARIANT_KEYS
    (None where an axis does not apply). pool_max applies to a plugin-hostd row of a pooled placement, audio_cores to
    every plugin-hostd row, thread_pool to plugin-hostd and omx-clap-host rows, polyphony to an instrument scenario
    (its own `polyphony` list unless --polyphony is given)"""
    pm = (getattr(args, "pool_max", None) or [POOL_MAX]) if hkey == "H2" and mode in POOLED_MODES else [None]
    ac = (getattr(args, "audio_cores", None) or [None]) if hkey == "H2" else [None]
    tp = (getattr(args, "thread_pool", None) or [None]) if hkey in ("H1", "H2") else [None]
    poly = (getattr(args, "polyphony", None) or s.get("polyphony") or [None]) if instrument else [None]
    return [dict(zip(VARIANT_KEYS, v)) for v in itertools.product(pm, ac, tp, poly)]


def scenario_selected(args, s):
    """the scenario is asked for: named by --scenarios, or of the --family; every scenario when neither is given"""
    names, family = getattr(args, "scenarios", None), getattr(args, "family", None)
    if not names and not family:
        return True
    return bool(names and s["id"] in names) or bool(family and native.in_family(s, family))


def cell_key(row):
    """what makes two rows the same cell of a run: the key --resume skips by"""
    return (row.get("id"), row.get("host"), row.get("mode"), row.get("rate"), row.get("frames"),
            row.get("stress", "none")) + tuple(row.get(k) for k in VARIANT_KEYS)


def held_cells(doc):
    """the cells a document holds that a resumed run does not measure again: every row but a failed one"""
    return {cell_key(r) for r in doc.get("scenarios", []) if r.get("status") != "failed"}


def latest_document(out, cls):
    """(path, document) of the newest document of class `cls` in `out`, whole or partial, or (None, None)"""
    found = glob.glob(os.path.join(out, "%s-*.json" % cls)) + glob.glob(os.path.join(out, "%s-*.json.partial" % cls))
    for path in sorted(found, key=os.path.getmtime, reverse=True):
        try:
            with open(path) as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        if doc.get("schema") == "omx-bench/1":
            return path, doc
    return None, None


def rt_pids(pids, proc="/proc"):
    """the processes among pids that have a SCHED_FIFO or SCHED_RR thread"""
    out = set()
    for pid in pids:
        for stat in glob.glob("%s/%d/task/*/stat" % (proc, pid)):
            try:
                with open(stat) as f:
                    st = f.read()
                if int(st[st.rindex(")") + 2:].split()[38]) in (1, 2):
                    out.add(pid)
                    break
            except (OSError, IndexError, ValueError):
                pass
    return out


def pss_split(after, daemon, workers, pool, jack):
    """{daemon, workers, pool, jack} PSS in MB from one sample (pid -> proc_sample): the daemon's process, the workers
    that are no pool's, the pool workers, the JACK server. None for a class with no process (or no PSS read)"""
    def mb(pids):
        vals = [after[p]["pss"] for p in pids if p in after]
        if not pids or not vals or any(v is None for v in vals):
            return None
        return round(sum(vals) / 1024, 1)
    return {"daemon": mb([daemon] if daemon else []), "workers": mb(workers), "pool": mb(pool), "jack": mb(jack)}


def with_pin_words(store, uris, word):
    """the pin store with `word` (pool=cores or pool=off) on the line of each uri, replacing any pool= it had"""
    out = []
    for line in store.splitlines():
        words = line.split()
        if len(words) >= 4 and words[0] == "pin_set" and words[1] in {pin_key(u) for u in uris}:
            line = " ".join([w for w in words if not w.startswith("pool=")] + [word])
        out.append(line)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- the runner


ALSA_DEFAULT_PERIODS = 2  # the alsa driver's own default, which every row ran at before --periods


def jackd_argv(server, rate, frames, priority, alsa=None, periods=None):
    """the private server: the dummy driver, which has no clock but the CPU's, or with `alsa` (hw:X) the card's driver,
    paced by that card, with `periods` periods of the buffer (the driver's -n; its default when not given). The dummy
    driver has no periods"""
    if periods is not None and not alsa:
        raise ValueError("the dummy driver has no periods")
    driver = ["-d", "alsa", "-d", alsa] if alsa else ["-d", "dummy"]
    if periods is not None:
        driver += ["-n", str(periods)]
    return ["jackd", "-P", str(priority), "-n", server] + driver + ["-r", str(rate), "-p", str(frames)]


# --stack pipewire: the same graph on PipeWire, the JACK clients on pipewire-jack's libjack (the directory pw-jack puts
# first on LD_LIBRARY_PATH), sessions by WirePlumber, as the OpenMixer console runs
STACKS = ("jack2", "pipewire")
PIPEWIRE_JACK_GLOB = "/usr/lib/*/pipewire-0.3/jack"


def alsa_card_index(device, asound="/proc/asound"):
    """the ALSA card number of hw:N or hw:NAME (hw:3, hw:M2), or None"""
    m = re.match(r"^(?:plug)?hw:([^,]+)", device or "")
    if not m:
        return None
    card = m.group(1)
    if card.isdigit():
        return int(card)
    target = os.path.realpath(os.path.join(asound, card))
    m = re.search(r"card(\d+)$", target)
    return int(m.group(1)) if m else None


def pipewire_files(server, rate, frames, priority, alsa=None, periods=None, shipped="/usr/share/pipewire/pipewire.conf",
                   asound="/proc/asound"):
    """{path under XDG_CONFIG_HOME: text} of the private PipeWire that stands where jackd_argv's server would: its
    socket named `server` (core.name, so JACK_DEFAULT_SERVER reaches it as it reaches jackd -n), the clock fixed at
    rate/frames (forced: no client may move it), its real-time priority `priority` (module-rt's rt.prio, jackd's
    -P), the default device's ports named system:capture_N / system:playback_N as jackd names them. With `alsa` the
    card alone is enabled, all its channels (pro-audio profile), `periods` periods of `frames`, never suspended; without
    it two null nodes driven by PipeWire's own timer stand for jackd's dummy driver (a clock that is the CPU's)"""
    text = open(shipped).read() if os.path.exists(shipped) else ""
    text = re.sub(r"(rt\.prio\s*=\s*)\d+", r"\g<1>%d" % priority, text)
    files = {"pipewire/pipewire.conf": text}
    conf = ("context.properties = {\n    core.name = \"%s\"\n    default.clock.rate = %d\n"
            "    default.clock.allowed-rates = [ %d ]\n    default.clock.quantum = %d\n    default.clock.min-quantum = %d\n"
            "    default.clock.max-quantum = %d\n    default.clock.force-quantum = %d\n    default.clock.force-rate = %d\n}\n"
            % (server, rate, rate, frames, frames, frames, frames, rate))
    if not alsa:
        node = ("  { factory = adapter args = { factory.name = support.null-audio-sink node.name = \"%s\" "
                "media.class = \"%s\" audio.position = [ AUX0 AUX1 ] node.driver = true priority.driver = 100000 "
                "priority.session = 100000 node.always-process = true object.linger = true } }\n")
        conf += ("context.objects = [\n" + node % ("omx-bench-dummy-playback", "Audio/Sink")
                 + node % ("omx-bench-dummy-capture", "Audio/Source/Virtual") + "]\n")
    files["pipewire/pipewire.conf.d/omx-bench.conf"] = conf
    files["pipewire/jack.conf.d/omx-bench.conf"] = (
        "jack.properties = {\n    jack.default-as-system = true\n    node.latency = %d/%d\n}\n" % (frames, rate))
    card = alsa_card_index(alsa, asound)
    rules = ['  { matches = [ { device.name = "~alsa_card.*" } ] actions = { update-props = { device.disabled = true } } }']
    if card is not None:
        rules.append('  { matches = [ { api.alsa.card = "%d" } ] actions = { update-props = { device.disabled = false, '
                     'device.profile = "pro-audio" } } }' % card)
        rules.append('  { matches = [ { node.name = "~alsa_.*" } ] actions = { update-props = { api.alsa.period-size = '
                     '%d, api.alsa.period-num = %d, session.suspend-timeout-seconds = 0, node.pause-on-idle = false, '
                     'priority.driver = 100000, priority.session = 100000 } } }'
                     % (frames, periods if periods is not None else ALSA_DEFAULT_PERIODS))
    files["wireplumber/wireplumber.conf.d/omx-bench.conf"] = (
        "monitor.alsa.rules = [\n" + "\n".join(rules) + "\n]\nmonitor.bluez.enabled = false\n"
        "wireplumber.profiles = { main = { monitor.libcamera = disabled, monitor.v4l2 = disabled } }\n")
    return files


def pipewire_env(work, server):
    """what a JACK client, PipeWire and WirePlumber of --stack pipewire need in their environment. pipewire-jack does
    not read the JACK server name (JACK_DEFAULT_SERVER, jack_client_open's): it connects to PIPEWIRE_REMOTE, else
    pipewire-0, so the socket is named there too"""
    jack = sorted(glob.glob(PIPEWIRE_JACK_GLOB))
    run_dir = os.path.join(work, "pw-run")
    return {"LD_LIBRARY_PATH": ":".join(jack[:1] + [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(":") if p]),
            "XDG_CONFIG_HOME": os.path.join(work, "pw-config"), "XDG_RUNTIME_DIR": run_dir,
            "PIPEWIRE_RUNTIME_DIR": run_dir, "PIPEWIRE_REMOTE": server}


def rt_threads(proc="/proc"):
    """[(pid, comm, rt_priority)] of every SCHED_FIFO or SCHED_RR thread on the machine"""
    out = []
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        try:
            tids = os.listdir(os.path.join(proc, pid, "task"))
        except OSError:
            continue
        for tid in tids:
            try:
                with open(os.path.join(proc, pid, "task", tid, "stat")) as f:
                    st = f.read()
            except OSError:
                continue
            comm = st[st.index("(") + 1:st.rindex(")")]
            rest = st[st.rindex(")") + 2:].split()
            prio, policy = int(rest[37]), int(rest[38])  # stat fields 40 (rt_priority) and 41 (policy)
            if policy in (1, 2):
                out.append((int(pid), comm, prio))
    return out


def priority_refusal(threads, priority, own=()):
    """why the run must not start at this priority, or None: a JACK server of someone else above it, whose graph would
    preempt the rows. IRQ threads at or above it do not refuse the run: they are priority_warnings"""
    for pid, comm, prio in sorted(threads, key=lambda t: -t[2]):
        if pid in own:
            continue
        if comm.startswith("jackd") and prio > priority:
            return ("%s (pid %d) runs at real-time priority %d, above the bench's %d: its graph would preempt the "
                    "rows. Stop that JACK server (on Zynthian: systemctl stop zynthian jack2) or pass a higher "
                    "--jack-priority" % (comm, pid, prio, priority))
    return None


def priority_warnings(threads, priority, own=()):
    """the IRQ threads read at or above the bench's priority, one sentence each: they can run before the server, and
    the document says so. This is what was read, not a measurement of preemption"""
    return ["the IRQ thread %s (pid %d) runs at real-time priority %d, at or above the bench's %d"
            % (comm, pid, prio, priority)
            for pid, comm, prio in sorted(threads, key=lambda t: -t[2])
            if pid not in own and comm.startswith("irq/") and prio >= priority]


def server_priority_note(threads, pid, asked):
    """what the server's threads were read to run at, when that is not the priority asked: None if one of its threads
    is real-time at `asked`, else the sentence that says what was read"""
    have = sorted(prio for p, comm, prio in threads if p == pid)
    if asked in have:
        return None
    if not have:
        return ("jackd (pid %d) has no real-time thread: it was asked for priority %d and runs under the normal "
                "scheduler (no real-time permission for this user?)" % (pid, asked))
    return "jackd (pid %d) was asked for priority %d and its real-time threads run at %s" % (
        pid, asked, ", ".join(str(x) for x in have))


class Runner:
    def __init__(self, args, table):
        self.args = args
        self.table = table
        self.cat = Catalog(table, args.pianoteq_dir)
        self.work = tempfile.mkdtemp(prefix="omx-bench-")
        self.logdir = args.logs or os.path.join(self.work, "logs")
        os.makedirs(self.logdir, exist_ok=True)
        self.server = "bench%d" % os.getpid()
        self.procs = Procs(self.logdir, self.server)
        self.stack = getattr(args, "stack", "jack2")
        self.wireplumber = None
        if self.stack == "pipewire":
            self.procs.env.update(pipewire_env(self.work, self.server))
            os.makedirs(self.procs.env["XDG_RUNTIME_DIR"], mode=0o700, exist_ok=True)
        # a host with no HOME (a unit, a container) does not load Surge XT at all, the daemon's scan of it included
        # (plugin-hostd#383): every program of the run gets a HOME, a scratch one when the bench has none
        if not os.path.isdir(self.procs.env.get("HOME") or ""):
            self.procs.env["HOME"] = os.path.join(self.work, "home")
            os.makedirs(self.procs.env["HOME"], exist_ok=True)
        self.env = dict(self.procs.env)
        self.env["XDG_STATE_HOME"] = os.path.join(self.work, "state")
        self.env["XDG_RUNTIME_DIR"] = self.env.get("XDG_RUNTIME_DIR") or os.path.join(self.work, "run")
        os.makedirs(self.env["XDG_RUNTIME_DIR"], mode=0o700, exist_ok=True)
        if args.pianoteq_dir:
            self.env["LV2_PATH"] = ":".join([args.pianoteq_dir] + [d for d in lv2_dirs() if os.path.isdir(d)])
        self.saved_governor = {}
        self.jackd = None
        self.probe = None
        self.jack_dirty = True
        self.learned = {}
        self.jack_log = None
        self.jack_log_end = 0
        self.port = 5700
        self.held = set()  # the cells a resumed document already holds

    # -- governor

    def governor_on(self):
        if self.args.keep_governor:
            return
        paths = governors()
        for p in paths:
            self.saved_governor[p] = read(p)
        ok = paths and all(write_sys(p, "performance") for p in paths)
        if not ok:
            self.governor_off()
            msg = "cannot set the CPU governor to performance (run as root, or with sudo, or pass --keep-governor)"
            if self.args.cls != "ci":
                raise SystemExit("bench: " + msg)
            log(msg + "; class ci goes on with the governor it has: " + governor_now())

    def governor_off(self):
        for p, v in self.saved_governor.items():
            if v and read(p) != v:
                write_sys(p, v)
        self.saved_governor = {}

    # -- JACK

    def jack_argv(self, rate, frames):
        return jackd_argv(self.server, rate, frames, self.args.jack_priority, self.args.alsa, self.args.periods)

    def server_spawn(self, rate, frames):
        """the server of the cell: jackd, or (--stack pipewire) PipeWire then WirePlumber on its socket. self.jackd is
        the process that runs the graph either way: its pid is the one the rows read the server's threads of"""
        if self.stack != "pipewire":
            return self.procs.spawn(self.jack_argv(rate, frames), "jackd-%d-%d" % (rate, frames))
        a = self.args
        for rel, text in pipewire_files(self.server, rate, frames, a.jack_priority, a.alsa, a.periods).items():
            path = os.path.join(self.procs.env["XDG_CONFIG_HOME"], rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        server = self.procs.spawn(["pipewire"], "pipewire-%d-%d" % (rate, frames))
        sock = os.path.join(self.procs.env["PIPEWIRE_RUNTIME_DIR"], self.server)
        end = time.monotonic() + READY_LIMIT_S
        while not os.path.exists(sock) and server.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        self.wireplumber = self.procs.spawn(["wireplumber"], "wireplumber-%d-%d" % (rate, frames),
                                            {"PIPEWIRE_REMOTE": self.server})
        return server

    def jack_start(self, rate, frames):
        self.jack_stop()
        self.jackd = self.server_spawn(rate, frames)
        end = time.monotonic() + READY_LIMIT_S
        while "system" not in ports(self.env):
            if self.jackd.poll() is not None or time.monotonic() > end:
                raise JackUnanswered("JACK did not start at %d Hz / %d frames (see %s)" % (rate, frames, self.logdir))
            time.sleep(0.1)
        note = server_priority_note(rt_threads(), self.jackd.pid, self.args.jack_priority)
        if note:
            log("WARNING " + note)
        self.probe = ProbeProcess(self.server, self.procs)
        # PipeWire keeps no per-client xrun log: its rows count the probe's xruns alone (window_xruns, logged None)
        self.jack_log = (os.path.join(self.logdir, "jackd-%d-%d.log" % (rate, frames))
                         if self.stack != "pipewire" else None)
        self.jack_log_end = jack_log_xruns(self.jack_log, 0)[1] if self.jack_log else 0

    def jack_stop(self):
        if self.probe:
            self.probe.close()
            self.probe = None
        if getattr(self, "wireplumber", None):
            self.procs.stop(self.wireplumber)
            self.wireplumber = None
        if self.jackd:
            self.procs.stop(self.jackd)
            self.jackd = None

    def dsp_window(self, seconds, pace=1.0, warmup=1):
        """the server's DSP load read by the probe once a second (every `pace` s) for seconds+warmup s; the first
        `warmup` readings are the warm-up and are dropped (--warmup, 5 s by default: a worker that just loaded 16
        plugins is not measured from its second second, review 2026-12-02 F19). The probe reads the server's shared memory, so a machine every core of which
        is busy still answers: the jack_cpu_load tool, a process of its own, was starved under that load and its
        buffered lines were lost with it"""
        if warmup < 0:
            raise ValueError("dsp_window: a negative warm-up %r" % (warmup,))
        vals = []
        for _ in range(seconds + warmup):
            time.sleep(pace)
            vals.append(self.probe.cpu_load())
        return vals[warmup:]

    # -- rows

    def plan(self):
        """[(scenario, host, mode, stress, variant)] of the run. --modes picks plugin-hostd's placements; the other
        hosts' rows run as their family declares them. A scenario's `hosts` limits its hosts"""
        hosts = self.args.hosts
        modes = getattr(self.args, "modes", None)
        rows = []
        for s in self.table["scenarios"]:
            if not scenario_selected(self.args, s):
                continue
            loads = {"none": [False], "on": [True], "both": [False, True]}[self.args.stress] if s.get("stress") \
                else [False]
            instrument = any(self.table["plugins"].get(k, {}).get("instrument") for k in s["plugins"])
            mine = [h for h in hosts if h in s.get("hosts", hosts)]
            if s.get("family"):
                pairs = [(m["host"], m["mode"]) for m in self.table["modes"][s["family"]] if m["host"] in mine]
            else:
                # H0 and H5 run only the scenarios whose family names them
                pairs = [(h, None) for h in mine if h in HOSTS]
            pairs = [(h, m) for h, m in pairs if not (modes and h == "H2" and m and m not in modes)]
            for load in loads:
                for h, m in pairs:
                    for var in variants(s, h, m, self.args, instrument):
                        rows.append((s, h, m, load, var))
        return rows

    def plugin_list(self, s):
        keys = s["plugins"]
        if s.get("count"):
            keys = [keys[n % len(keys)] for n in range(s["count"])]
        elif s.get("repeat"):
            keys = keys * s["repeat"]
        return keys

    def blank_row(self, s, hkey, mode, rate, frames, stress=False, var=None):
        """a row before it runs: failed, no measure; the variant's axes that apply named"""
        r = {"id": s["id"], "title": s["title"], "host": hkey, "rate": rate, "frames": frames, "plugins": [],
             "dsp_load_avg": None, "dsp_load_max": None, "samples": 0, "rss_mb": None, "add_ms": None,
             "recover_ms": None, "status": "failed", "note": "",
             "stress": stress_profile(stress_cores()) if stress else "none"}
        if mode:
            r["mode"] = mode
        for k, v in (var or {}).items():
            if v is not None:
                r[k] = v
        return r

    def row_failed_by(self, e, r):
        """r failed with the reason e; a JACK that did not answer is started again before the next row"""
        r["status"], r["note"] = "failed", str(e)
        if isinstance(e, JackUnanswered):
            self.jack_dirty = True
        return r

    def strips(self, s, insts):
        """the instances of each strip of the scenario: `strips` consecutive equal runs (one when it names none)"""
        n = max(1, int(s.get("strips", 1)))
        size = -(-len(insts) // n) if insts else 0
        return [insts[k * size:(k + 1) * size] for k in range(n) if insts[k * size:(k + 1) * size]]

    def pool_name(self, k):
        """the pool of strip k (0-based): one pool for every strip (--pool shared, the default) or one each"""
        return POOL_NAME if getattr(self.args, "pool", "shared") == "shared" else "%s%d" % (POOL_NAME, k + 1)

    def row(self, s, hkey, mode, rate, frames, stress=False, var=None):
        """one run of scenario s on host hkey in mode at rate/frames: the daemon's conf (a grouping scenario's
        `unshared` plugins pinned isolated by uri), the adds, the measure, the teardown.
        PRE: s is a scenario with an id; rate and frames are positive.
        POST: a row of s's id whose status is ok, unsupported or failed, every process it started stopped."""
        assert s.get("id") and rate > 0 and frames > 0, "row: %r %r/%r" % (s.get("id"), rate, frames)
        var = dict.fromkeys(VARIANT_KEYS) if var is None else var
        if hkey in native.ROWS:
            r = native.ROWS[hkey](self, sys.modules[__name__], s, mode, rate, frames, stress)
            r.update({k: v for k, v in var.items() if v is not None})
            return r
        cores = stress_cores()
        r = self.blank_row(s, hkey, mode, rate, frames, stress, var)
        host = None
        cycle = None
        upstream = None
        sources = []
        try:
            keys = self.plugin_list(s)
            last_out = None
            if hkey == "H4" and not keys:
                raise Refused("jalv runs one plugin per process; it has no host without a plugin")
            if s.get("idle_worker") and hkey != "H2":
                raise Refused("only plugin-hostd has workers")
            if s.get("chain") and hkey == "H2":
                mode = "chain"
            picks = [self.cat.for_host(k, hkey, s.get("format")) for k in keys]
            r["plugins"] = [label for _, label, _ in picks]
            if not shutil.which(HOST_PROGRAM[hkey]):
                raise Refused("%s is not installed" % HOST_PROGRAM[hkey])
            builds = list(dict.fromkeys(n for _, _, n in picks if n))
            notes = ["LV2 builds of " + ", ".join(builds)] if builds else []
            instrument = any(self.cat.plugins[k].get("instrument") for k in keys) or bool(s.get("midi_only"))
            grouping = s.get("family") == "grouping-vs-processes"
            if var.get("pool_max") is not None:
                r["pool_shape"] = getattr(self.args, "pool", "shared")

            self.port = free_port(self.port + 2)
            wd = tempfile.mkdtemp(dir=self.work)
            alone, uris = set(), [u for u, _, _ in picks]
            if mode in ("plan", "pool", "auto") and hkey != "H2":
                raise Refused("only plugin-hostd plans, pools and places")
            if grouping:
                alone = {i for i, k in enumerate(keys) if k in s.get("unshared", [])}
            # alone holds instance numbers (the adds read them); the pin store is keyed by uri (plugin-hostd#25)
            conf = self.host_conf(wd, uris, {uris[i] for i in alone}, mode, var, grouping)
            if grouping and mode in ("plan", "pool", "auto") and alone:
                notes.append("pins: in-process, isolated for %s" % ", ".join(
                    dict.fromkeys(self.cat.name(keys[i]) for i in sorted(alone))))
            extra = []
            if hkey == "H1" and var.get("thread_pool") in ("on", "off"):
                extra = ["--thread-pool=" + var["thread_pool"]]
            host = Host(hkey, self.procs, self.env, wd, self.port, conf, extra)
            graph_before = graph_before_host(self.env)
            log_end = log_size(self.logdir, hkey)
            try:
                host.start()
            except Failed:
                if mode in ("plan", "pool") and "bad setting 'grouping'" in log_since(self.logdir, hkey, log_end):
                    raise Refused("this plugin-hostd has no grouping setting: it predates the planner (plugin-hostd#185)")
                raise
            if hkey == "H2" and var.get("pool_max") is not None:
                for k in range(len(self.strips(s, list(range(len(picks))))) or 1):
                    reply = host.ctl.cmd("pool_config %s %d" % (self.pool_name(k), var["pool_max"]))
                    if reply != "resp 0":
                        raise Failed("pool_config %s %d answered '%s'" % (self.pool_name(k), var["pool_max"], reply))
            if s.get("upstream"):
                # a Zynthian native engine feeds the hosted effects instead of the sine (lib/native.py)
                upstream = native.NativeEngine(native.engine_spec(self.table, s["upstream"]), sys.modules[__name__],
                                               self.procs, self.env, rate, frames, native.polyphony_of(self, s),
                                               s["upstream"])
                want = upstream.start()
                r["upstream"] = s["upstream"]
            elif instrument:
                notes_arg = native.chords(var["polyphony"]) if var.get("polyphony") else self.cat.midi["chords"]
                sources.append(self.procs.spawn(["jack_midiseq", "seq"] + notes_arg, "midiseq"))
                want = "seq"
            else:
                sources.append(self.procs.spawn(["jack_simple_client", "sine"], "sine"))
                want = "sine"
            end = time.monotonic() + READY_LIMIT_S
            while want not in ports(self.env):
                if time.monotonic() > end:
                    raise Failed("the %s source did not start" % want)
                time.sleep(0.05)
            for k in range(2):
                run(["jack_disconnect", "sine:output%d" % (k + 1), "system:playback_%d" % (k + 1)], self.env)

            insts = list(range(len(picks)))
            strips = self.strips(s, insts)
            strip_of = {i: k for k, strip in enumerate(strips) for i in strip}
            t0 = time.monotonic()
            if s.get("idle_worker"):
                host.idle_worker(uris[0])
                clients, insts = [], []
            else:
                clients = [host.add(uri, i, self.placement(hkey, mode, grouping, strip_of[i], i in alone),
                                    self.cat.plugins[k].get("params"), rack=strip_of[i] + 1)
                           for (uri, _, _), i, k in zip(picks, insts, keys)]
            if host.predates_place:
                notes.append("this plugin-hostd predates place=auto (plugin-hostd#354): added with its default")
            pm = var.get("pool_max") or POOL_MAX
            if mode == "chain-add" and insts:
                # a daemon before plugin-hostd#348 reads chain:1 as a client name and gives each add a worker of its own
                if not chain_add_supported(host.ctl.cmd("chain_get 1")):
                    raise Refused("this plugin-hostd has no add into a chain (plugin-hostd#348)")
                members = [i for i in insts if i not in host.own_fallback]
                if members:
                    self.chain_formed(host, members)
                if host.own_fallback:
                    notes.append("%d added own: the chain's head does not take their width" % len(host.own_fallback))
            elif mode == "chain" and insts:
                for k, strip in enumerate(strips):
                    reply = host.ctl.cmd("chain %d " % (k + 1) + " ".join(map(str, strip)))
                    if reply != "resp 0":
                        raise Failed("chain answered '%s'" % reply)
                    self.chain_formed(host, strip, k + 1)
            elif mode in ("pool-add", "pool") and insts:
                # every plugin added into a pool: one worker process per row (two and more past pool_max), each plugin
                # its own JACK client, as mod-host and omx-clap-host hold a board. In the grouping family the members
                # the pins isolate are added own and the rest into the pool, as the planner's pool would hold them: the
                # plan verb is an observer that moves nothing (planner design v2.1 slice (a)), so a pool declared
                # after a plan never formed ("plan: 16 workers up of 2 wanted", Pi 2026-12-15)
                alone_here = [i for i in insts if mode == "pool" and grouping and i in alone]
                pooled = [i for i in insts if i not in alone_here]
                names = list(dict.fromkeys(self.pool_name(strip_of[i]) for i in pooled))
                for name in names:
                    mine = [i for i in pooled if self.pool_name(strip_of[i]) == name]
                    host.pooled_all(mine, pm, name, len(host.workers()) - len(
                        [w for w in host.workers() if w[4] == "pool:" + name or w[4].startswith("pool:%s#" % name)]))
                if alone_here:
                    notes.append("pool: %s added own (isolated)" % ",".join(map(str, alone_here)))
            elif mode == "plan":
                segs_all = []
                for k, strip in enumerate(strips):
                    # the members of this strip run one worker each until it is planned
                    segs_all += host.declare_plan(strip, k + 1, len(host.workers()) - len(strip), not grouping)
                notes.append("plan: " + ";".join(",".join(map(str, g)) for g in segs_all))
            add_ms = (time.monotonic() - t0) * 1000 if insts else None
            if host.replies:
                r["placement_reply"] = list(host.replies)
            if clients:
                graph = ports(self.env)
                if instrument:
                    # an instrument that loads its patches (Surge XT on a Pi 5) may register its JACK client after
                    # the add answers: wait for it, and a client that never comes fails the row, never the run
                    deadline = time.monotonic() + READY_LIMIT_S
                    while not all(c in graph for c in clients) and time.monotonic() < deadline:
                        time.sleep(0.5)
                        graph = ports(self.env)
                added = clients
                clients = [c for c in clients if c in graph]
                if not clients:
                    raise Failed(missing_clients(host, added))
                # the side chains of the plugins run as LV2 (a CLAP one's is a port that is not main, off the flow)
                side = frozenset().union(*(self.cat.side_chains(k) for (u, _, _), k in zip(picks, keys)
                                           if hkey in ("H3", "H4") or u.startswith("lv2:")))
                if s.get("midi_only"):
                    last_out = native.wire_midi_only(host, self.env, sys.modules[__name__], clients)
                else:
                    last_out = wire(host, self.env, clients, instrument, side, want if upstream else "sine",
                                    parallel=bool(s.get("parallel")))
            if hkey == "H2" and insts:
                ws = host.workers()
                if mode is None:
                    mode = "individual" if len(ws) == len(insts) else "shared-process"
                if mode == "individual" and len(ws) != len(insts):
                    notes.append("worker_list shows %d workers for %d instances" % (len(ws), len(insts)))
                if mode in ("chain", "chain-add") and len(ws) != len(strips):
                    notes.append("worker_list shows %d workers for %d chain(s)" % (len(ws), len(strips)))
                if mode in ("chain", "chain-add") and len(clients) > 1:
                    notes.append("one worker, %d JACK clients" % len(clients))
                if mode == "auto":
                    notes.append("auto placed %d instances in %d workers" % (len(insts), len(ws)))
            elif insts:
                mode = mode or ("individual" if hkey == "H4" else "shared-process")
            if mode:
                r["mode"] = mode
            if last_out and getattr(self.args, "cycle_probe", "on") == "on":
                cycle = CycleProcess(self.server, self.procs)
                run(["jack_connect", last_out[0], cycle.port], self.env)
            loads_started = []
            if stress:
                for name, argv in stress_argvs(cores, guard=self.args.stress_guard):
                    loads_started.append(self.procs.spawn(argv, name))
                sources.extend(loads_started)
            time.sleep(2.0 if stress else 1.0)
            ended = stress_ended(loads_started)
            if ended:
                raise Failed("the stress load ended before the window: %s" % ", ".join(ended))

            # the window holds the plugin alone: the daemon's descriptor scan and store sync of a plugin new to this
            # run's state directory are waited out first (Host.pids, plugin-hostd#383); one that outlives the wait is
            # noted, the row stands
            still = host.wait_bookkeeping(READY_LIMIT_S)
            if still:
                notes.append("plugin-hostd's scan or store sync (%d processes) still ran at the window after %.0f s"
                             % (len(still), READY_LIMIT_S))
            pids = host.pids()
            state_before = machine_state(pids, self.jackd.pid)
            before = samples(pids)
            jackd_before = samples([self.jackd.pid])
            t_start = time.monotonic()
            x_before = self.probe.count()
            self.jack_log_end = jack_log_xruns(self.jack_log, self.jack_log_end)[1] if self.jack_log else 0
            if cycle:
                cycle.mark()
            loads = self.dsp_window(self.args.window, warmup=getattr(self.args, "warmup", 1))
            if self.jack_log:
                late, logged, self.jack_log_end = jack_log_xrun_lines(self.jack_log, self.jack_log_end)
            else:
                late, logged = None, None
            r["xruns"], counters, xrun_note = window_xruns(self.probe.count() - x_before, logged, late)
            r.update(counters)
            if xrun_note:
                notes.append(xrun_note)
            after = samples(pids)
            jackd_after = samples([self.jackd.pid])
            span = time.monotonic() - t_start
            if cycle:
                got = cycle.read()
                period = got["period_us"] or frames * 1e6 / rate
                r.update(cycle_summary(got["ends_us"], period, span))
            r["state"] = {"before": state_before, "after": machine_state(pids, self.jackd.pid)}
            r["cycles"] = max(1, int(round(span * rate / frames)))
            if not host.pids() or any(not alive(p) for p in pids):
                raise Failed("a host process exited during the window")
            if not loads:
                raise Failed("the DSP load was not read: the window is empty")
            if all(v == 0.0 for v in loads):
                notes.append("the DSP load read 0.0 on every sample")
            r["dsp_load_avg"] = round(sum(loads) / len(loads), 2)
            r["dsp_load_max"] = round(max(loads), 2)
            r["samples"] = len(loads)
            common = [p for p in pids if p in before and p in after]
            rss = sum(after[p]["rss"] for p in common) / 1024
            r["rss_mb"] = round(rss, 1)
            r["add_ms"] = round(add_ms, 1) if add_ms is not None else None
            r["processes"] = len(common)
            r["rss_mb_total"] = round(rss, 1)
            if all(after[p]["pss"] is not None for p in common):
                r["pss_mb_total"] = round(sum(after[p]["pss"] for p in common) / 1024, 1)
            r["process_set"] = process_set(common, after)
            if hkey == "H2":
                ws = host.workers()
                daemon = host.proc.pid if host.proc else None
                pool_pids = [w[1] for w in ws if w[4].startswith("pool:")]
                own_pids = [w[1] for w in ws if not w[4].startswith("pool:")]
            else:
                daemon, pool_pids, own_pids = None, [], common
            audio_pids = [p for p in pool_pids + own_pids if p in common]
            r["pss_split"] = pss_split({**after, **jackd_after}, daemon, [p for p in own_pids if p in common],
                                       [p for p in pool_pids if p in common], [self.jackd.pid])
            if rt_pids([self.jackd.pid]) and audio_pids:
                r["sched_fifo"] = rt_pids(audio_pids) == set(audio_pids)
            ticks = sum(after[p]["ticks"] - before[p]["ticks"] for p in common)
            r["cpu_pct"] = round(100.0 * ticks / CLK_TCK / span, 2)
            vol = sum(after[p]["vol"] - before[p]["vol"] for p in common)
            invol = sum(after[p]["invol"] - before[p]["invol"] for p in common)
            r["ctx_switches"] = vol + invol
            r["ctx_involuntary"] = invol
            if self.jackd.pid in jackd_before and self.jackd.pid in jackd_after:
                j0, j1 = jackd_before[self.jackd.pid], jackd_after[self.jackd.pid]
                r["ctx_jackd"] = j1["vol"] - j0["vol"] + j1["invol"] - j0["invol"]
                r["ctx_jackd_involuntary"] = j1["invol"] - j0["invol"]
            r["latency_frames"] = self.probe.latency_frames("system:playback_1")
            # the JACK clients the host put on the graph: every client there now that was not there before it started,
            # the source and the bench's cycle probe excepted
            r["jack_clients"] = len(set(ports(self.env)) - graph_before - {want, CycleProbe.CLIENT})
            if insts and clients and not s.get("kill"):
                self.capture_seq = getattr(self, "capture_seq", 0) + 1
                self.capture_tag = "%s-%s-%s-%d-%d-p%s-pm%s-n%d" % (
                    s["id"], hkey, mode or "none", rate, frames, var.get("polyphony") or 0, var.get("pool_max") or 0,
                    self.capture_seq)
                level = self.capture_output(last_out, notes)
                if level:
                    r["output"] = level
            r["status"] = "ok"

            if s.get("kill"):
                graph = ports(self.env)
                down = client_ports(graph, clients[1], "audio_in")[0] if len(clients) > 1 else "system:playback_1"
                self.kill_and_recover(host, r, insts[0], clients[0], "sine:output1", down)
            r["note"] = "; ".join(notes + ([r["note"]] if r["note"] else []))
        except Refused as e:
            r["status"], r["note"] = "unsupported", str(e)
        except Failed as e:
            self.row_failed_by(e, r)
        finally:
            if cycle:
                cycle.close()
            if host:
                host.stop()
            if upstream:
                upstream.stop()
            for p in sources:
                self.procs.stop(p)
            self.assert_only_jack("after %s %s %d/%d" % (s["id"], hkey, rate, frames))
        assert r["id"] == s["id"] and r["status"] in ("ok", "unsupported", "failed"), r["status"]
        return r

    def placement(self, hkey, mode, grouping, strip, isolated=False):
        """the placement word of an add on plugin-hostd for the row's mode: own for one worker each, chain:1 into the
        chain, pool:<name> for pool-add, place=pool:<name> (the #354 line) for a pool, own for a member of the
        grouping family's pool its pins isolate (`isolated`), place=auto for the daemon's own choice; None for the
        modes whose shape is declared after the adds (chain, plan) and for the other hosts"""
        if hkey != "H2":
            return None
        if mode == "auto":
            return "place=auto"
        if mode == "pool-add":
            return "pool:" + self.pool_name(strip)
        if mode == "pool":
            # the grouping family's isolated member runs alone, as the pins say (pooled_all's `others`)
            return "own" if grouping and isolated else "place=pool:" + self.pool_name(strip)
        return {"individual": "own", "chain-add": "chain:1"}.get(mode)

    def host_conf(self, wd, uris, alone, mode, var, grouping):
        """the daemon's conf for one row: no pins (the default), or, for the planner's rows (plan, pool and auto of the
        grouping family) and a thread pool forced on or off, the pins a qualification would write with their verdicts
        and pool= word (the planner's rows: plugin-hostd applies a plan with no setting); --thread-pool pin leaves the pins to the installed store.
        Then audio_cores when the row has one"""
        conf = ["require_pins 0"]
        tp = var.get("thread_pool")
        planner = mode in ("plan", "auto") or (grouping and mode == "pool")
        if tp == "pin":
            # the installed qualification store's verdicts; a plugin with no record is learned first-use into the
            # row's own pin store, never into the machine's
            conf = ["require_pins 1", "pin_mode first-use", "pin_store " + os.path.join(wd, "pins")]
        elif planner or tp in ("on", "off"):
            conf = list(self.plan_conf(wd, uris, alone, {"on": "pool=cores", "off": "pool=off"}.get(tp)))
        if var.get("audio_cores"):
            conf.append("audio_cores " + var["audio_cores"])
        return tuple(conf)

    def plan_conf(self, wd, uris, alone, pool_word=None):
        """the conf of a plan or pool row: pins on, the store holding a verdict for each plugin the strip uses
        (in-process, and isolated for those in `alone`) and `pool_word` (pool=cores, pool=off) when given, grouping
        on, no package pins to say otherwise"""
        store = os.path.join(wd, "pins")
        learned = self.learn_pins(uris)
        text = set_verdicts(learned, {u: "isolated" if u in alone else "in-process" for u in uris})
        if pool_word:
            text = with_pin_words(text, set(uris), pool_word)
        with open(store, "w") as f:
            f.write(text)
        return ("require_pins 1", "pin_mode first-use", "pin_store " + store, "pins_dir")

    def learn_pins(self, uris):
        """the pin store a daemon writes when it first sees each plugin (files hashed, layout learned): the pins a
        plugin-qualify run would write, minus the verdicts. One daemon start for each set of plugins in the run"""
        key = tuple(dict.fromkeys(uris))
        if key not in self.learned:
            wd = tempfile.mkdtemp(dir=self.work)
            store = os.path.join(wd, "pins")
            self.port = free_port(self.port + 2)
            host = Host("H2", self.procs, self.env, wd, self.port,
                        ("require_pins 1", "pin_mode first-use", "pin_store " + store, "pins_dir"))
            try:
                host.start()
                for i, uri in enumerate(key):
                    host.add(uri, i, "own")
                # the daemon writes its store on a thread of its own: the host is stopped once every plugin's line is
                # in it (up to LEARN_WAIT_S), not before (a store read too soon lacked the first plugin's line)
                end = time.monotonic() + LEARN_WAIT_S
                while time.monotonic() < end and not learned_all(store, key):
                    time.sleep(0.2)
            finally:
                host.stop()
            with open(store) as f:
                self.learned[key] = f.read()
        return self.learned[key]

    def capture_output(self, ports_out, notes):
        """CAPTURE_S seconds of what the strip puts on the system playback ports (its last client's output, the port
        wired there), as its level: a cell that makes no sound, or another sound than the same set run one process per
        plugin, is not a cheaper cell. None, with a note, where jack_rec is not installed"""
        if not shutil.which("jack_rec"):
            notes.append("no output check: jack_rec is not installed (jack-example-tools)")
            return None
        if not ports_out:
            return None
        path = os.path.join(self.work, "out-%d.wav" % time.monotonic_ns())
        said = run(["jack_rec", "-f", path, "-d", str(CAPTURE_S), "-b", "16", ports_out[0]], self.env,
                   timeout=CAPTURE_S + 10)
        if not os.path.exists(path):
            raise Failed("the output capture left no file: " + said.strip()[:200])
        keep = os.environ.get("OMX_BENCH_KEEP_CAPTURES")
        try:
            level = wav_level(path)
            if keep and getattr(self, "capture_tag", None):
                name = self.capture_tag + ".wav"
                shutil.copyfile(path, os.path.join(keep, name))
                level["capture"] = name
            return level
        finally:
            os.unlink(path)

    def measure_group(self, group):
        """the rows of `group` (plans of one scenario at one rate), run args.repeats times with the hosts interleaved:
        A B C A B C, not A A A B B B. The repeats of one row then see different moments of the machine, so a slow
        minute is a spread of every row of the group and not the whole of one. A row that cannot run, or breaks,
        leaves the turns; a JACK that does not answer is started again before the next row"""
        runs = [[] for _ in group]
        for _ in range(self.args.repeats):
            for i, plan in enumerate(group):
                s, h, mode, stress = plan[:4]
                var = plan[4] if len(plan) > 4 else None
                if runs[i] and runs[i][-1]["status"] != "ok":
                    continue
                r = None
                if self.jack_dirty:
                    try:
                        self.jack_start(self.cell_rate, self.cell_frames)
                        self.jack_dirty = False
                    except JackUnanswered as e:
                        self.jack_stop()
                        r = self.row_failed_by(e, self.blank_row(s, h, mode, self.cell_rate, self.cell_frames, stress,
                                                                 var))
                if r is None:
                    try:
                        r = self.row(s, h, mode, self.cell_rate, self.cell_frames, stress, var)
                    except JackUnanswered as e:
                        r = self.row_failed_by(e, self.blank_row(s, h, mode, self.cell_rate, self.cell_frames, stress,
                                                                 var))
                runs[i].append(r)
        return [aggregate(rs, self.args.repeats) for rs in runs]

    def chain_formed(self, host, insts, chain=1):
        want = ",".join(map(str, insts))
        end = time.monotonic() + READY_LIMIT_S
        while time.monotonic() < end:
            f = host.ctl.cmd("chain_get %d" % chain).split()
            if len(f) >= 5 and f[2] != "-" and f[4] == want:
                return
            time.sleep(0.01)
        raise Failed("the chain did not form within %.0f s; chain_get: %s; worker_list: %s" % (
            READY_LIMIT_S, host.ctl.cmd("chain_get %d" % chain), host.ctl.cmd("worker_list")))

    def kill_and_recover(self, host, r, inst, client, upstream="sine:output1", downstream="system:playback_1"):
        """kill -9 the process that holds the plugin (one worker of its own, the chain's worker, the pool's); time until
        its client is back and wired as before: its first input from `upstream`, its first output to `downstream`"""
        if host.key == "H2":
            holder = [w for w in host.workers() if inst in w[5]]
            if not holder:
                raise Failed("worker_list names no worker for instance %d" % inst)
            pid = holder[0][1]
        elif host.key == "H4":
            pid = host.jalvs[inst].pid
        else:
            pid = host.proc.pid
        graph = ports(self.env)
        ins = client_ports(graph, client, "audio_in")[0]
        outs = client_ports(graph, client, "audio_out")[0]
        wired = lambda: connected(self.env, ins, upstream) and connected(self.env, outs, downstream)
        t0 = time.monotonic()
        os.kill(pid, signal.SIGKILL)
        gone = False
        while time.monotonic() - t0 < RECOVER_LIMIT_S:
            reap()
            if host.key != "H2":
                if not alive(pid):
                    break
            elif not gone:
                # the old client leaves the graph first; only then can a wired client be the respawned one
                gone = not alive(pid) and not wired()
            elif wired():
                r["recover_ms"] = round((time.monotonic() - t0) * 1000, 1)
                return
            time.sleep(0.005)
        if host.key == "H2":
            raise Failed("the plugin's audio was not back %.0f s after kill -9 of its worker" % RECOVER_LIMIT_S)
        reap()
        time.sleep(0.5)
        if client in ports(self.env):
            raise Failed("the client outlived kill -9 of its process")
        r["status"] = "failed"
        r["note"] = "host process lost"

    def assert_only_jack(self, when):
        jack = {self.jackd.pid} if self.jackd and self.jackd.poll() is None else set()
        if self.probe and self.probe.proc:
            jack.add(self.probe.proc.pid)
        wp = getattr(self, "wireplumber", None)
        if wp and wp.poll() is None:
            jack.add(wp.pid)  # --stack pipewire: the session manager is the server's, as the probe is
        stray = [(p, c) for p, c in marked() if p not in jack]
        if stray:
            stop_strays(stray)
            raise SystemExit("bench: teardown %s left %s" % (when, ", ".join("%d %s" % x for x in stray)))

    # -- the run

    def qualify(self, rates, frames):
        if not shutil.which("plugin-qualify"):
            raise SystemExit("bench: --qualify needs plugin-qualify")
        empty = os.path.join(self.work, "no-lv2")
        os.makedirs(empty, exist_ok=True)
        env = dict(self.env)
        env["LV2_PATH"] = empty
        t0 = time.monotonic()
        p = subprocess.run(["plugin-qualify", "--all", "--isolate", "--rates", str(rates[0]), "--quanta",
                            str(frames[0]), "--format", "json"], env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
        secs = time.monotonic() - t0
        if p.returncode not in (0, 1):
            raise SystemExit("bench: plugin-qualify could not measure (exit %d)" % p.returncode)
        recs = json.loads(p.stdout)
        good = sum(1 for x in recs if x["verdicts"] and x["verdicts"][0].get("rating") == "suitable")
        return {"plugins": len(recs), "files": len({x["binary"]["path"] for x in recs}), "seconds": round(secs, 1),
                "rates": [rates[0]], "quanta": [frames[0]], "suitable": good, "unsuitable": len(recs) - good}

    def run_cell(self, rate, frames, rows):
        """the rows at one rate and frame count on a JACK server of their own. A row in which JACK did not answer fails
        with that reason and the server is started again for the next row; when it does not start, that row fails too
        and the next one tries again. One wedged server never ends the run"""
        out = []
        self.jack_dirty = True
        self.cell_rate, self.cell_frames = rate, frames
        groups = []
        if getattr(self, "held", None):
            rows = [p for p in rows if cell_key(self.blank_row(p[0], p[1], p[2], rate, frames, p[3],
                                                               p[4] if len(p) > 4 else None)) not in self.held]
        for plan in rows:
            if groups and (groups[-1][0][0]["id"], groups[-1][0][3]) == (plan[0]["id"], plan[3]):
                groups[-1].append(plan)
            else:
                groups.append([plan])
        for group in groups:
            results = self.measure_group(group)
            for plan, r in zip(group, results):
                if r["status"] == "ok" and soundness.check_row(r):
                    r = self.rerun_alone(plan, r)
                log("%-8s %s %-14s %6d/%-4d %-11s dsp %s%% rss %s MB add %s ms xruns %s %s%s" % (
                    r["id"], plan[1], r.get("mode", "-"), rate, frames, r["status"], r["dsp_load_avg"], r["rss_mb"],
                    r["add_ms"], r.get("xruns"), "" if r["stress"] == "none" else r["stress"] + " ", r["note"]))
                out.append(r)
        self.jack_stop()
        return out

    def rerun_alone(self, plan, first, reasons=None):
        """a cell the gate doubts is measured again with nothing else between its repeats; the second figure replaces
        the first, and the row says it was rerun and what it read the first time. Whether the second is any better is
        the gate's to say when the document is written"""
        log("gate: %s %s %d/%d breaks the gate (%s); rerun alone" % (
            first["id"], first["host"], first["rate"], first["frames"],
            "; ".join(reasons or soundness.check_row(first))))
        second = self.measure_group([plan])[0]
        if second["status"] != "ok":
            return first
        second["gate"] = {"verdict": "pass", "reasons": [], "rerun": True, "first_dsp_load_avg": first["dsp_load_avg"]}
        return second

    def doc_id(self):
        day = datetime.date.today().strftime("%Y%m%d")
        os.makedirs(self.args.out, exist_ok=True)
        seq = 1
        # a broken run's document so far holds its id too: the next run never writes over the cells it kept. A step of
        # the matrix (--matrix-step) writes into <out>/<step>: the ids of its sibling steps are taken too, so every
        # document of a pass has an id of its own when they are published side by side as <id>.json
        dirs = [self.args.out]
        if getattr(self.args, "matrix_step", None):
            parent = os.path.dirname(os.path.abspath(self.args.out))
            dirs += [d for d in glob.glob(os.path.join(parent, "*")) if os.path.isdir(d)]
        while any(os.path.exists(os.path.join(d, "%s-%s-%d.json%s" % (self.args.cls, day, seq, end)))
                  for d in dirs for end in ("", ".partial")):
            seq += 1
        return "%s-%s-%d" % (self.args.cls, day, seq)

    def jack_doc(self):
        """how the private JACK server was started, for the document: the driver, the priority asked, the periods of the
        alsa driver, and what was read of the machine that the priority does not answer for"""
        a = self.args
        jack = {"driver": "alsa" if a.alsa else "dummy", "priority": a.jack_priority}
        if getattr(a, "stack", "jack2") != "jack2":
            jack["server"] = a.stack
        if a.alsa:
            jack["device"] = a.alsa
            jack["periods"] = a.periods if a.periods is not None else ALSA_DEFAULT_PERIODS
        if getattr(a, "priority_warnings", None):
            jack["warnings"] = list(a.priority_warnings)
        return jack

    def preflight(self, rows):
        """every plugin and host program the planned rows need, resolved before anything runs: the missing ones, one
        line each naming the package that brings it (review 2026-12-02, F25: 96 rows of `not installed` were published
        as a run). An unsupported pairing (a plugin with no build of the host's format) is no miss"""
        missing = {}
        for s, h, _mode, _stress, *_ in rows:
            prog = HOST_PROGRAM.get(h)
            if prog and not shutil.which(prog):
                missing.setdefault(prog, "the host program %s (package %s)" % (prog, prog))
            for k in self.plugin_list(s):
                try:
                    self.cat.for_host(k, h, s.get("format"))
                except Refused as e:
                    if "not installed" in str(e) or "not on this machine" in str(e):
                        p = self.cat.plugins[k]
                        missing.setdefault(k, "%s (package %s): %s" % (p["name"], p.get("package", "?"), e))
        return sorted(missing.values())

    def resume_from(self):
        """(id, path, document) of the document --resume continues, or None: the newest of the class in --out"""
        path, doc = latest_document(self.args.out, self.args.cls)
        if not doc:
            return None
        did = doc["id"]
        return did, os.path.join(self.args.out, did + ".json"), doc

    def warm_pass(self, rows):
        """one unmeasured pass of every planned row at the first rate and frame count, 2 s a row, one repeat: page
        cache, plugin scans and the daemon's store syncs done before the first measured cell (review 2026-12-02 §3.3)"""
        keep = (self.args.window, self.args.repeats, getattr(self.args, "warmup", 1))
        self.args.window, self.args.repeats, self.args.warmup = 2, 1, 1
        held, self.held = self.held, set()
        try:
            log("warm pass: %d rows at %d/%d, not measured" % (len(rows), self.args.rates[0], self.args.frames[0]))
            self.run_cell(self.args.rates[0], self.args.frames[0], rows)
        finally:
            self.args.window, self.args.repeats, self.args.warmup = keep
            self.held = held

    def run(self):
        a = self.args
        rows = self.plan()
        missing = self.preflight(rows)
        if missing:
            if a.cls != "ci":
                raise SystemExit("bench: refused, not installed: " + "; ".join(missing))
            for m in missing:
                log("not installed (class ci goes on, its rows unsupported): " + m)
        sw, channels = software(self.cat.files(), with_channels=True)
        if getattr(self, "stack", "jack2") == "pipewire":
            sw.update(pipewire_software())
        loose = unpackaged(sw, channels)
        if loose and a.cls != "ci" and not getattr(a, "allow_unpackaged", False):
            raise SystemExit("bench: refused, from no channel: %s (install them from a channel, or pass "
                             "--allow-unpackaged for a local A/B that is not published)" % "; ".join(loose))
        self.governor_on()
        resumed = self.resume_from() if getattr(a, "resume", False) else None
        doc = {"schema": "omx-bench/1", "id": resumed[0] if resumed else self.doc_id(), "machine": machine(a.cls),
               **({"stress_guard": shlex.join(a.stress_guard)} if a.stress_guard else {}),
               "software": sw, "jack": self.jack_doc(), "scenarios": []}
        if channels:
            doc["software_channel"] = channels
        harness = harness_commit()
        if harness:
            doc["harness"] = harness
        if getattr(a, "channel", None):
            doc["channel"] = {"name": a.channel, **({"url": a.channel_url} if getattr(a, "channel_url", None) else {})}
        if getattr(a, "matrix_step", None):
            doc["matrix_step"] = a.matrix_step
        doc["window_s"] = a.window
        doc["warmup_s"] = getattr(a, "warmup", 1)
        if resumed:
            # what the run being continued said and this command line does not: its channel and its step
            for k in ("channel", "matrix_step"):
                if k not in doc and k in resumed[2]:
                    doc[k] = resumed[2][k]
            doc["scenarios"] = [r for r in resumed[2].get("scenarios", []) if r.get("status") != "failed"]
            self.held = held_cells(resumed[2])
            log("resume: %s holds %d cells; they are not measured again" % (doc["id"], len(self.held)))
        path = os.path.join(a.out, doc["id"] + ".json")
        if getattr(a, "warmup_pass", False):
            self.warm_pass(rows)
        for rate in self.args.rates:
            for frames in self.args.frames:
                doc["scenarios"].extend(self.run_cell(rate, frames, rows))
                # the cells so far, after every cell: a run that breaks later keeps them (plugin-hostd#45). Not
                # <id>.json, which only a whole run writes, so nothing reads a broken run as a whole one
                write_doc(doc, path + ".partial")
        self.settle_gate(doc, rows)
        if self.args.qualify:
            doc["qualification"] = self.qualify(self.args.rates, self.args.frames)
        write_doc(doc, path)
        if os.path.exists(path + ".partial"):
            os.remove(path + ".partial")
        return path

    def settle_gate(self, doc, rows):
        """the soundness gate over the whole document: each cell that disagrees with its neighbours (a stress pair, a
        smaller-frames neighbour, the output of the same set) is measured again alone, once, and the document is marked:
        gate.verdict pass, or unstable with its reasons. An unstable figure is shown as such and feeds no ratio"""
        bad = soundness.check([doc])
        for (_, n) in sorted(bad):
            r = doc["scenarios"][n]
            plan = [p for p in rows if p[0]["id"] == r["id"] and p[1] == r["host"]
                    and (p[3] and True or False) == (r.get("stress", "none") != "none") and p[2] in (None, r.get("mode"))
                    and all((p[4] if len(p) > 4 else {}).get(k) == r.get(k) for k in VARIANT_KEYS)]
            if not plan or (r.get("gate") or {}).get("rerun"):
                continue
            self.cell_rate, self.cell_frames = r["rate"], r["frames"]
            self.jack_dirty = True
            doc["scenarios"][n] = self.rerun_alone(plan[0], r, bad[(0, n)])
        self.jack_stop()
        unstable = soundness.annotate(doc)
        if unstable:
            log("gate: %d cell(s) are published as unstable" % unstable)

    def teardown(self):
        """always: every process stopped, the governor put back, then nothing of this run may be left"""
        self.procs.stop_all()
        self.governor_off()
        reap()
        time.sleep(0.2)
        left = marked()
        # the run's own temporary directory goes whatever happened; --logs keeps the logs outside it
        shutil.rmtree(self.work, ignore_errors=True)
        if os.path.exists(self.work):
            log("teardown could not remove the work dir %s" % self.work)
            return False
        if left:
            stop_strays(left)
            log("teardown left %d process(es) of this run: %s" % (len(left), ", ".join("%d %s" % x for x in left)))
            return False
        log("teardown: no host, no JACK server, no other process of this run is left")
        return True


def write_doc(doc, path):
    """doc at path, whole or not at all: written beside it and renamed over it"""
    with open(path + ".tmp", "w") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    os.rename(path + ".tmp", path)


def csv_ints(text):
    return [int(x) for x in text.split(",") if x]


def csv_words(text):
    return [x for x in text.split(",") if x]


def load_table(bench=None):
    """scenarios.json with the generated family file beside it (bench/scenarios.zynthian.json) merged in
    (native.merge_table, which refuses an id given twice)"""
    bench = bench or BENCH
    with open(os.path.join(bench, "scenarios.json")) as f:
        table = json.load(f)
    return native.merge_table(table, os.path.join(bench, "scenarios.zynthian.json"))


def check_args(args, table):
    """the error of a command line against the scenario table, or None"""
    if set(args.hosts) - set(ALL_HOSTS):
        return "--hosts takes " + ",".join(ALL_HOSTS)
    known = {s["id"] for s in table["scenarios"]}
    if args.scenarios and set(args.scenarios) - known:
        return "unknown scenario: " + ", ".join(sorted(set(args.scenarios) - known))
    if args.family and not any(native.in_family(s, args.family) for s in table["scenarios"]):
        return "no scenario of family " + args.family
    modes = {m["mode"] for ms in table["modes"].values() for m in ms}
    if args.modes and set(args.modes) - modes:
        return "unknown mode: " + ", ".join(sorted(set(args.modes) - modes))
    if any(n < 1 for n in args.pool_max or []):
        return "--pool-max takes 1 or more"
    if any(not 1 <= n <= 32 for n in args.polyphony or []):
        return "--polyphony takes 1 to 32 notes"
    if args.warmup < 0:
        return "--warmup takes 0 or more seconds"
    return None


def cpu_lists(text):
    out = [x.strip() for x in text.split(";") if x.strip()]
    for x in out:
        if not re.match(r"^[0-9]+([-,][0-9]+)*$", x):
            raise argparse.ArgumentTypeError("%r is not a cpu list" % x)
    return out


def thread_pools(text):
    out = csv_words(text)
    if set(out) - {"pin", "on", "off"}:
        raise argparse.ArgumentTypeError("--thread-pool takes pin, on, off")
    return out


def parser():
    """the command line of bench/run.sh (the ops playbook calls it with the options bench/matrix.json names)"""
    ap = argparse.ArgumentParser(prog="bench/run.sh", description="compare plugin hosts; write omx-bench/1")
    ap.add_argument("--class", dest="cls", required=True, choices=["rpi5", "desk", "ci"])
    ap.add_argument("--out", required=True, help="directory of the documents")
    ap.add_argument("--rates", type=csv_ints, default=[48000, 96000])
    ap.add_argument("--frames", type=csv_ints, default=[128, 256])
    ap.add_argument("--scenarios", type=lambda t: [x for x in t.split(",") if x], default=None)
    ap.add_argument("--hosts", type=lambda t: [x for x in t.split(",") if x], default=list(ALL_HOSTS))
    ap.add_argument("--stress-guard", type=shlex.split, default=[], metavar="CMD",
                    help="run every stress process under this command prefix, for example a load guard "
                         "(`load-guard.sh bench --`) that refuses synthetic load on a machine that runs a live "
                         "console; a refused load fails the row instead of measuring beside nothing")
    ap.add_argument("--stress", choices=["none", "on", "both"], default="both",
                    help="the scenarios that declare a stress run without it, with it, or both")
    ap.add_argument("--repeats", type=int, default=3, help="runs of each row; the document holds the median and the "
                    "spread (1 for a quick look, 3 at least for a document that says anything)")
    ap.add_argument("--window", type=int, default=10, help="seconds of DSP load and /proc sampling per row")
    ap.add_argument("--pianoteq-dir", default=None, help="the directory of Pianoteq's LV2 bundle")
    ap.add_argument("--qualify", action="store_true", help="also time plugin-qualify --all --isolate")
    ap.add_argument("--keep-governor", action="store_true", help="leave the CPU governor as it is")
    ap.add_argument("--logs", default=None, help="keep the host logs in this directory")
    ap.add_argument("--jack-priority", type=int, default=JACK_PRIORITY,
                    help="real-time priority asked of the private JACK server (default %d); the run refuses to start "
                    "when a JACK server of someone else or an IRQ thread runs at a higher one, and says when the "
                    "server it started was not read at that priority" % JACK_PRIORITY)
    ap.add_argument("--periods", type=int, default=None, metavar="N",
                    help="periods of the buffer of the alsa driver (jackd -n; its default is %d); needs --alsa" % ALSA_DEFAULT_PERIODS)
    ap.add_argument("--stack", choices=STACKS, default="jack2",
                    help="the audio server: jack2 (jackd, the default) or pipewire (PipeWire + WirePlumber, the clients "
                         "on pipewire-jack's libjack; same rate, frames, priority, device and periods)")
    ap.add_argument("--alsa", metavar="DEVICE", default=None,
                    help="run the private JACK server on this ALSA device (hw:X), paced by the card, instead of the "
                    "dummy driver; the rates and frame counts of the run must be ones the card takes")
    ap.add_argument("--modes", type=csv_words, default=None,
                    help="plugin-hostd's placements to run (individual, chain-add, chain, plan, pool, pool-add, auto); "
                    "the other hosts' rows run as their family declares them")
    ap.add_argument("--pool-max", type=csv_ints, default=None,
                    help="instances a pool holds before <name>#2 opens (pool_config), one row each: 8,16")
    ap.add_argument("--pool", choices=["shared", "per-strip"], default="shared",
                    help="the strips of a row add into one pool (shared) or one pool each")
    ap.add_argument("--audio-cores", type=cpu_lists, default=None,
                    help="plugin-hostd's audio_cores, one row each, ';' between cpu lists: '1;1-2;1-3'")
    ap.add_argument("--thread-pool", type=thread_pools, default=None,
                    help="the CLAP thread pool, one row each: pin (as the pins give it), on, off")
    ap.add_argument("--polyphony", type=csv_ints, default=None,
                    help="notes held by an instrument scenario, one row each (its own list by default)")
    ap.add_argument("--warmup", type=int, default=5, help="seconds dropped at the start of each window (default 5)")
    ap.add_argument("--warmup-pass", action="store_true",
                    help="one unmeasured pass of every row at the first rate and frames before the first measured cell")
    ap.add_argument("--resume", action="store_true",
                    help="continue the newest document of the class in --out: the cells it holds are not measured "
                    "again, the new ones are appended")
    ap.add_argument("--family", default=None, help="every scenario of this family (its set or family), e.g. zynthian")
    ap.add_argument("--matrix-step", default=None, help="the step of bench/matrix.json this run is, recorded")
    ap.add_argument("--channel", default=None, help="the package channel the run's software came from, recorded")
    ap.add_argument("--channel-url", default=None, help="that channel's repository URL, recorded")
    ap.add_argument("--allow-unpackaged", action="store_true",
                    help="run with software from no channel (a local A/B); such a document is not published")
    ap.add_argument("--native-strip-bench", metavar="PATH", default=None,
                    help="openmixer's strip-native-bench: the H0 rows of the strips scenarios (lib/native.py); without "
                    "it those rows are unsupported")
    ap.add_argument("--cycle-probe", choices=["on", "off"], default="on",
                    help="the client at the end of the graph that records each cycle's end (cycle_end_p99 and the rest)")
    return ap


def main():
    if sys.argv[1:2] == ["--probe-child"]:
        return probe_child(sys.argv[2])
    if sys.argv[1:2] == ["--cycle-probe-child"]:
        return cycle_probe_child(sys.argv[2])
    ap = parser()
    args = ap.parse_args()
    table = load_table()
    if args.repeats < 1:
        ap.error("--repeats takes 1 or more")
    error = check_args(args, table)
    if error:
        ap.error(error)
    if args.periods is not None and not args.alsa:
        ap.error("--periods needs --alsa: the dummy driver has no periods")
    if args.periods is not None and args.periods < 2:
        ap.error("--periods takes 2 or more")
    for prog in ("jackd", "jack_simple_client", "jack_lsp", "jack_connect"):
        if not shutil.which(prog):
            ap.error(prog + " is needed (packages jackd2 and jack-example-tools)")
    if args.stack == "pipewire":
        for prog in ("pipewire", "wireplumber"):
            if not shutil.which(prog):
                ap.error(prog + " is needed by --stack pipewire (packages pipewire, wireplumber)")
        if not glob.glob(PIPEWIRE_JACK_GLOB):
            ap.error("--stack pipewire needs pipewire-jack's libjack (package pipewire-jack)")
        if args.alsa and alsa_card_index(args.alsa) is None:
            ap.error("--stack pipewire takes --alsa as hw:N or hw:NAME of a card that is there")
    threads = rt_threads()
    why = priority_refusal(threads, args.jack_priority)
    if why:
        sys.exit("bench: " + why)
    args.priority_warnings = priority_warnings(threads, args.jack_priority)
    for w in args.priority_warnings:
        log("WARNING " + w + "; the document says so")

    # orphans of the hosts come back to the runner, which reaps them and sees them in the last check
    try:
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
    except (OSError, AttributeError):
        pass
    runner = Runner(args, table)

    def on_signal(sig, _frame):
        raise SystemExit("bench: stopped by signal %d" % sig)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    code = 0
    try:
        path = runner.run()
        print(path)
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code if isinstance(e.code, str) else "bench: exit %s" % e.code, file=sys.stderr)
            code = 1
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        if not runner.teardown():
            code = 3
    sys.exit(code)


if __name__ == "__main__":
    main()
