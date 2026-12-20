# SPDX-License-Identifier: GPL-3.0-or-later
# Whether the jack server runs separate clients in parallel: the grouping planner, design v2.1 §5 (2c) (owner ruling Q6,
# 2026-12-08: measure first, publish the row either way). The planner's packer prices parallel clients as the max of
# their costs and a chain as their sum; that holds only where the server wakes ready clients on several cores at once.
#
# In the namespace tests/jack_e2e.sh built (JACK_E2E_PY=parallelism_e2e.py; JACK_SERVER=pipewire or jackd; make
# bench-parallelism), N instances of tests/stress.clap, each spinning HOG microseconds in every process call, run as
#   own    N workers, N clients
#   pool   one worker, N clients (pool:p)
#   chain  one worker, one client running the N in series (chain:1)
# at RATE and FRAMES, none linked (a jack client is processed every cycle linked or not). The server's DSP load
# (jack_cpu_load, the share of the period the cycle took, as the server computes it) is read every 0.25 s for SECONDS
# after SETTLE, with the hog at 0 (the floor) and at HOG. A server that runs the clients in parallel shows own and pool
# near HOG/period over the floor and chain near N*HOG/period; one that serialises them shows all three near N*HOG/period.
# The run proves its own injection: the chain's rise must reach half of N*HOG/period, or the hog did not land and no
# row is printed. The row: one line "PARALLELISM-ROW <json>".
import ctypes, json, os, platform, re, statistics, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Daemon, Fail, check, wait_for
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

EXE = os.environ["PLUGIN_HOSTD"]
CLAP_HOST = os.environ["OMX_CLAP_HOST"]
STRESS = clap_address(os.environ["STRESS_CLAP"], "org.plugin-hostd.test.stress")
SERVER = os.environ.get("JACK_SERVER", "pipewire")
N = int(os.environ.get("PAR_N", "8"))
HOG = float(os.environ.get("PAR_HOG_US", "400"))
RATE = int(os.environ.get("PAR_RATE", "48000"))
FRAMES = int(os.environ.get("PAR_FRAMES", "256"))
SETTLE = float(os.environ.get("PAR_SETTLE_S", "2"))
SECONDS = float(os.environ.get("PAR_SECONDS", "6"))
MODES = (("own", "own"), ("pool", "pool:p"), ("chain", "chain:1"))
HOG_PARAM = 1  # tests/stress_plugin.c: parameter 1, hog, microseconds spun inside every process call


class Load:
    """a jack client of its own, no port, reading the server's DSP load"""

    def __init__(self):
        self.lib = ctypes.CDLL("libjack.so.0")
        self.lib.jack_client_open.restype = ctypes.c_void_p
        self.lib.jack_client_open.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
        self.lib.jack_activate.argtypes = [ctypes.c_void_p]
        self.lib.jack_cpu_load.restype = ctypes.c_float
        self.lib.jack_cpu_load.argtypes = [ctypes.c_void_p]
        self.lib.jack_get_buffer_size.argtypes = [ctypes.c_void_p]
        self.lib.jack_get_sample_rate.argtypes = [ctypes.c_void_p]
        self.lib.jack_client_close.argtypes = [ctypes.c_void_p]
        self.client = self.lib.jack_client_open(b"par-load", 1, None)  # JackNoStartServer
        if not self.client:
            raise Fail("no jack client for the load probe")
        self.lib.jack_activate(self.client)

    def window(self):
        time.sleep(SETTLE)
        out, end = [], time.monotonic() + SECONDS
        while time.monotonic() < end:
            out.append(float(self.lib.jack_cpu_load(self.client)))
            time.sleep(0.25)
        return out

    def shape(self):
        return int(self.lib.jack_get_sample_rate(self.client)), int(self.lib.jack_get_buffer_size(self.client))

    def close(self):
        self.lib.jack_client_close(self.client)


def server_version():
    if SERVER == "jackd":
        r = subprocess.run(["jackd", "--version"], capture_output=True, text=True)
        m = re.search(r"jackdmp (?:version )?([0-9.]+)", r.stdout + r.stderr)
        return "jack2 " + (m.group(1) if m else "?")
    r = subprocess.run(["pipewire", "--version"], capture_output=True, text=True)
    m = re.search(r"libpipewire ([0-9.]+)", r.stdout)
    return "pipewire " + (m.group(1) if m else "?")


def cpu_model():
    with open("/proc/cpuinfo") as f:
        m = re.search(r"^model name\s*:\s*(.*)$", f.read(), re.M)
    return (m.group(1).strip() if m else platform.machine()), os.cpu_count()


def measure(word, probe):
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST)
    try:
        for i in range(1, N + 1):
            d.expect("add %s %d %s" % (STRESS, i, word), "resp %d" % i)
        for i in range(1, N + 1):
            d.wait_up(i)
        workers = d.workers()
        floor = probe.window()
        for i in range(1, N + 1):
            d.expect("param_set %d %d %g" % (i, HOG_PARAM, HOG), "resp 0")
        load = probe.window()
        return {"workers": len(workers), "floor": statistics.median(floor), "load": statistics.median(load),
                "load_max": max(load)}
    finally:
        d.close()


def main():
    if SERVER == "pipewire":
        subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", str(FRAMES)], capture_output=True)
        subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-rate", str(RATE)], capture_output=True)
        time.sleep(0.5)
    probe = Load()
    rate, frames = probe.shape()
    period_us = frames * 1e6 / rate
    serial = 100.0 * N * HOG / period_us
    one = 100.0 * HOG / period_us
    rows = {}
    for name, word in MODES:
        rows[name] = measure(word, probe)
        rise = rows[name]["load"] - rows[name]["floor"]
        print("     %-5s workers %2d  floor %5.1f %%  load %5.1f %%  rise %5.1f %%" % (
            name, rows[name]["workers"], rows[name]["floor"], rows[name]["load"], rise), flush=True)
    probe.close()
    chain_rise = rows["chain"]["load"] - rows["chain"]["floor"]
    check(chain_rise >= 0.5 * serial, "the hog landed: the chain's rise %.1f %% is half of %d x %.0f us of a %.0f us period (%.1f %%) or more"
          % (chain_rise, N, HOG, period_us, serial))
    model, threads = cpu_model()
    row = {"server": server_version(), "rate": rate, "frames": frames, "n": N, "hog_us": HOG, "cpu": model, "threads": threads,
           "one_percent": round(one, 1), "serial_percent": round(serial, 1)}
    for name in rows:
        row[name + "_percent"] = round(rows[name]["load"] - rows[name]["floor"], 1)
        row[name + "_workers"] = rows[name]["workers"]
    # parallel when separate clients take well under the serial sum: under half of the chain's rise
    row["parallel"] = row["pool_percent"] < 0.5 * row["chain_percent"] and row["own_percent"] < 0.5 * row["chain_percent"]
    print("PARALLELISM-ROW " + json.dumps(row, sort_keys=True), flush=True)
    print("ok   the server runs %d separate clients %s" % (N, "in parallel" if row["parallel"] else "NOT in parallel (serialised)"))
    return 0


try:
    sys.exit(main())
except Fail as e:
    print("FAIL %s" % e, flush=True)
    sys.exit(1)
