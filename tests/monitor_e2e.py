# SPDX-License-Identifier: GPL-3.0-or-later
# The client mod-monitor (src/monitor.h) as a controller of mod-host uses it, against a real worker over jack, in the
# namespace tests/jack_e2e.sh built (JACK_E2E_PY=monitor_e2e.py, on PipeWire's jack or on JACK2's jackd:
# make test-monitor, test-monitor-jack2).
#
# The job: a pedalboard of one effect ends at mod-monitor:in_1 and in_2, and what is wired to mod-monitor:out_1 and out_2
# hears it, each side its own. Before a link names the client it is not in the graph, and one of another program is used.
import ctypes, os, subprocess, sys, threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Daemon, check, run_tests, wait_for
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

EXE = os.environ["PLUGIN_HOSTD"]
CLAP_HOST = os.environ["OMX_CLAP_HOST"]
STRESS = clap_address(os.environ["STRESS_CLAP"], "org.plugin-hostd.test.stress")
LEVELS = os.environ["JACK_LEVELS"]
JACKD = os.environ.get("JACK_SERVER") == "jackd"
TONE = 0.3  # what jack_levels plays on both sides
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def monitor_ports():
    cmds = [["jack_lsp"]] if JACKD else [["pw-link", "-o"], ["pw-link", "-i"]]
    out = "\n".join(subprocess.run(c, capture_output=True, text=True, timeout=10).stdout for c in cmds)
    return sorted(p.strip() for p in out.split("\n") if p.strip().startswith("mod-monitor:"))


class Listener:
    """jack_levels: a tone on lv_src:out_1 and out_2, and the peaks of lv_sink:in_1 and in_2"""

    def __init__(self):
        self.rows = []
        self.probe = subprocess.Popen([LEVELS, "120000"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        assert self.probe.stdout.readline().strip() == "ready"
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.probe.stdout:
            self.rows.append(tuple(float(x) for x in line.split()[1:3]))

    def hears(self, left, right, what):
        n = len(self.rows)

        def steady():
            last = self.rows[-6:]
            return len(self.rows) > n + 6 and all(abs(a - left) < 0.005 and abs(b - right) < 0.005 for a, b in last)

        wait_for(steady, "%s: expected %.2f %.2f, heard %s" % (what, left, right, self.rows[-2:]))

    def close(self):
        self.probe.kill()
        self.probe.wait()


def hosted(d, links):
    d.expect("add %s 1" % STRESS, "resp 1")
    d.wait_up(1)
    for a, b in links:
        d.until_ok("connect %s %s" % (a, b))


@test
def a_pedalboard_that_ends_at_the_monitor_is_heard_each_side_its_own():
    d, ear = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST), Listener()
    try:
        hosted(d, [("lv_src:out_1", "effect_1:in_1"), ("lv_src:out_2", "effect_1:in_2")])
        check(monitor_ports() == [], "no link names the client, so it is not in the graph: %s" % monitor_ports())
        d.until_ok("connect effect_1:out_1 mod-monitor:in_1")
        wait_for(lambda: monitor_ports() == ["mod-monitor:" + p for p in ("in_1", "in_2", "out_1", "out_2")],
                 "the ports a controller of mod-host knows: %s" % monitor_ports())
        d.until_ok("connect mod-monitor:out_1 lv_sink:in_1")
        d.until_ok("connect mod-monitor:out_2 lv_sink:in_2")
        ear.hears(TONE, 0, "the left side alone")
        d.until_ok("connect effect_1:out_2 mod-monitor:in_2")
        ear.hears(TONE, TONE, "both sides")
        d.expect("disconnect effect_1:out_1 mod-monitor:in_1", "resp 0")
        ear.hears(0, TONE, "the right side alone")
        d.expect("disconnect effect_1:out_2 mod-monitor:in_2", "resp 0")
        ear.hears(0, 0, "nothing wired")
    finally:
        ear.close()
        d.close()
    wait_for(lambda: monitor_ports() == [], "the client leaves with the daemon: %s" % monitor_ports())


@test
def the_pedalboard_is_heard_again_after_its_worker_died():
    d, ear = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST), Listener()
    try:
        hosted(d, [("lv_src:out_1", "effect_1:in_1"), ("effect_1:out_1", "mod-monitor:in_1"), ("mod-monitor:out_1", "lv_sink:in_1")])
        ear.hears(TONE, 0, "before")
        pid = d.holder(1)[1]["pid"]
        os.kill(pid, 9)
        d.wait_up(1)
        wait_for(lambda: d.holder(1)[1]["pid"] != pid, "another worker holds the effect")
        ear.hears(TONE, 0, "after")
    finally:
        ear.close()
        d.close()


class OtherProgram:
    """a program that has a client mod-monitor with the port in_1, as a mod-host beside the daemon would"""

    def __init__(self):
        self.jack = ctypes.CDLL("libjack.so.0")
        self.jack.jack_client_open.restype = ctypes.c_void_p
        self.jack.jack_port_register.restype = ctypes.c_void_p
        self.jack.jack_port_register.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_ulong]
        self.client = ctypes.c_void_p(self.jack.jack_client_open(b"mod-monitor", 1, None))
        assert self.client.value
        assert self.jack.jack_port_register(self.client, b"in_1", b"32 bit float mono audio", 1, 0)
        assert self.jack.jack_activate(self.client) == 0

    def close(self):
        self.jack.jack_client_close(self.client)


@test
def a_monitor_of_another_program_is_used_and_left_alone():
    other = OtherProgram()
    try:
        d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST)
        try:
            hosted(d, [("effect_1:out_1", "mod-monitor:in_1")])
            check("another program has a client of that name" in d.log(), "it says whose it is: %s" % d.log()[-600:])
        finally:
            d.close()
        check(monitor_ports() == ["mod-monitor:in_1"], "the other program's client, as it was: %s" % monitor_ports())
    finally:
        other.close()


sys.exit(run_tests(TESTS))
