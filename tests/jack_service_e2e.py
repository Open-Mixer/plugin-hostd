#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# The daemon as a service beside a jackd that runs as a service of the machine, in the namespace tests/jack_e2e.sh built
# (JACK_E2E_PY=jack_service_e2e.py, on JACK2's jackd: make test-jack-service).
#
# The job: on a box whose JACK server and MOD UI are services, the daemon is started with no option of the site and no
# environment. It finds the plugins the JACK server's own service names, it leaves mod-host's port alone, it has the client
# MOD UI ends a pedalboard at as soon as MOD UI is there, and it leaves without taking the server along.
import os, shlex, socket, subprocess, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Daemon, check, private_server, run_tests, wait_for

EXE = os.environ["PLUGIN_HOSTD"]
CLAP_HOST = os.environ["OMX_CLAP_HOST"]
SLOW_JOIN = os.environ["SLOW_JOIN"]
UNIT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "packaging/systemd/system/plugin-hostd.service")
MOD_HOST_PORTS = {5555, 5556}
STOP_LIMIT = 15  # TimeoutStopSec of the unit
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def lsp(server=None):
    """the ports of a JACK server, or None when it does not answer"""
    env = dict(os.environ, **({"JACK_DEFAULT_SERVER": server} if server else {}))
    try:
        r = subprocess.run(["jack_lsp"], env=env, capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        return None
    return r.stdout.split("\n") if r.returncode == 0 else None


class JackServer:
    """a jackd as a service starts one: its name on its command line, or in its environment, and its LV2_PATH"""

    def __init__(self, name, by_option=True, **env):
        full = {k: v for k, v in os.environ.items() if k not in ("LV2_PATH", "JACK_DEFAULT_SERVER")}
        full.update(env, **({} if by_option else {"JACK_DEFAULT_SERVER": name}))
        self.proc = subprocess.Popen(["jackd"] + (["-n", name] if by_option else []) + ["-d", "dummy", "-r", "48000", "-p", "256"],
                                     env=full, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(lambda: lsp(name) is not None, "the server %s answers" % name)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.proc.terminate()
        self.proc.wait(10)


def searched(server, **env):
    """the LV2 path the daemon of a server searches, and where the daemon has it from"""
    e = {k: v for k, v in os.environ.items() if k != "LV2_PATH"}
    e.update(env, JACK_DEFAULT_SERVER=server)
    out = subprocess.run([EXE, "-c", "/dev/null", "--search-path"], env=e, capture_output=True, text=True, timeout=20)
    check(out.returncode == 0, "--search-path answers: %s" % out.stderr)
    rows = dict((tuple(l.split("\t")[:2]), l.split("\t")[2]) for l in out.stdout.splitlines())
    return rows.get(("lv2_path", "env")), rows.get(("lv2", "effective"))


@test
def the_plugins_of_the_jack_server_are_the_plugins_of_the_daemon():
    with JackServer("svc-a", LV2_PATH="/a/lv2:/a/more"), JackServer("svc-b", by_option=False, LV2_PATH="/b/lv2"), JackServer("svc-c"):
        check(searched("svc-a") == ("/a/lv2:/a/more",) * 2, "the path of its own server: %s" % (searched("svc-a"),))
        check(searched("svc-b") == ("/b/lv2",) * 2, "a server named by its environment: %s" % (searched("svc-b"),))
        check(searched("svc-c")[0] is None, "a server that names none, beside two that do: %s" % (searched("svc-c"),))
        check(searched("svc-a", LV2_PATH="/mine") == ("/mine",) * 2, "the daemon's own is kept: %s" % (searched("svc-a", LV2_PATH="/mine"),))


class Service:
    """the daemon with the command line of the packaged unit"""

    def __init__(self):
        line = next(l for l in open(UNIT) if l.startswith("ExecStart="))
        env = dict(os.environ, HOME=tempfile.mkdtemp(prefix="plugin-hostd-service."))
        private_server(env)
        self.log = open(os.path.join(env["HOME"], "log"), "w+")
        self.proc = subprocess.Popen([EXE] + shlex.split(line.split("=", 1)[1])[1:], env=env, stdout=self.log, stderr=subprocess.STDOUT)
        wait_for(lambda: self.listens() or self.proc.poll() is not None, "the daemon listens")
        check(self.proc.poll() is None, "the daemon runs: %s" % open(self.log.name).read()[-600:])

    def listens(self):
        """the ports of this daemon, which is the only listener of the namespace but for those a test holds itself"""
        out = subprocess.run(["ss", "-Hltnp"], capture_output=True, text=True, timeout=10).stdout
        return {int(l.split()[3].rsplit(":", 1)[1]) for l in out.splitlines() if "pid=%d," % self.proc.pid in l}

    def close(self):
        self.proc.terminate()
        self.proc.wait(STOP_LIMIT)


@test
def the_service_leaves_the_ports_of_mod_host_and_says_where_it_is():
    d = Service()
    try:
        ports = d.listens()
        check(len(ports) == 2 and not ports & MOD_HOST_PORTS, "a mod-host that starts later finds its ports free: %s" % ports)
        claim = "/dev/shm/plugin-hostd.%d.jack:%s" % (os.getuid(), os.environ["JACK_DEFAULT_SERVER"])
        pid, port = (int(x) for x in open(claim).read().split()[:2])
        check(pid == d.proc.pid and port == min(ports), "a client finds the port in the claim: %d %d, %s" % (pid, port, ports))
        # as mod-host's clients do: the commands on the port, the feedback on the next one
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s, socket.create_connection(("127.0.0.1", port + 1), timeout=10):
            s.sendall(b"cpu_load\0")
            check(s.recv(100).startswith(b"resp 0"), "and is answered there")
    finally:
        d.close()


def monitor_ports():
    return sorted(p for p in lsp() or [] if p.startswith("mod-monitor:"))


@test
def mod_ui_has_its_monitor_before_its_first_pedalboard():
    """MOD UI says "feature_enable processing 0" as it connects, before it loads anything (mod/host.py, init_host); the
    links of a pedalboard come later, and what is to pass between the two ports and the card is wired in between"""
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST)
    try:
        d.expect("cpu_load", "resp 0")
        check(monitor_ports() == [], "with a client that is not MOD UI no client is open: %s" % monitor_ports())
        d.expect("feature_enable processing 0", "resp 0")
        check(monitor_ports() == ["mod-monitor:" + p for p in ("in_1", "in_2", "out_1", "out_2")],
              "the client is there with the answer: %s" % monitor_ports())
    finally:
        d.close()


class BigClient:
    """a program with many links, as a mixer or a host of many plugins: its end is much news for every other client"""

    CODE = """
import ctypes, sys, time
j = ctypes.CDLL("libjack.so.0")
j.jack_client_open.restype = j.jack_port_register.restype = ctypes.c_void_p
j.jack_connect.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
j.jack_port_register.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_ulong]
c = ctypes.c_void_p(j.jack_client_open(sys.argv[1].encode(), 1, None))
for k in range(20):
    assert j.jack_port_register(c, b"i%d" % k, b"32 bit float mono audio", 1, 0)
    assert j.jack_port_register(c, b"o%d" % k, b"32 bit float mono audio", 2, 0)
assert j.jack_activate(c) == 0
name = sys.argv[1].encode()
for k in range(400):
    assert j.jack_connect(c, b"%s:o%d" % (name, k // 20), b"%s:i%d" % (name, k % 20)) == 0
print("ready", flush=True)
time.sleep(600)
"""

    def __init__(self, name):
        self.proc = subprocess.Popen([sys.executable, "-c", self.CODE, name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        check(self.proc.stdout.readline().strip() == "ready", "the client %s is up" % name)

    def kill(self):
        self.proc.kill()
        self.proc.wait()


@test
def the_server_lives_when_the_daemon_and_other_clients_end_together():
    """Each time libjack has ended one of its threads as the daemon closes its clients, a client of 400 links dies: the
    server writes the news of it to a client that has stopped reading and is about to wait for the server's answer."""
    big = [BigClient("big%d" % k) for k in range(4)]
    mark = tempfile.mktemp(prefix="plugin-hostd-joined.")
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST, env={"LD_PRELOAD": SLOW_JOIN, "JOIN_DELAY_MS": "700", "JOIN_MARK": mark})
    killed = 0
    try:
        d.expect("feature_enable processing 0", "resp 0")
        if os.path.exists(mark):
            os.unlink(mark)
        began = time.monotonic()
        d.proc.terminate()
        while d.proc.poll() is None and time.monotonic() - began < STOP_LIMIT:
            joined = open(mark).read().count("joined") if os.path.exists(mark) else 0
            while killed < min(joined, len(big)):
                big[killed].kill()
                killed += 1
            time.sleep(0.02)
        check(killed > 0, "clients ended as the daemon's did")
        check(d.proc.poll() is not None, "the daemon ends within the unit's stop time, %d s" % STOP_LIMIT)
        check(d.proc.returncode == 0, "and of itself: %s" % d.proc.returncode)
        check(lsp() is not None, "the server answers after it")
        check(monitor_ports() == [], "and holds nothing of the daemon: %s" % monitor_ports())
    finally:
        d.proc.kill()
        for b in big:
            b.kill()


sys.exit(run_tests(TESTS))
