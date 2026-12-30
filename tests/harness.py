# SPDX-License-Identifier: GPL-3.0-or-later
# The daemon under test and a controller for it: a command socket, a feedback socket read on a thread, and
# helpers that wait for what the daemon does instead of sleeping and hoping.
import contextlib, ctypes, json, os, re, resource, shutil, signal, socket, subprocess, sys, tempfile, threading, time

# the protocol's Python client, python3-plugin-hostd-client (plugin-hostd-protocol issue 45); PLUGIN_HOSTD_CLIENT_DIR a
# plugin-hostd-protocol checkout's clients/python
if os.environ.get("PLUGIN_HOSTD_CLIENT_DIR"):
    sys.path.insert(0, os.environ["PLUGIN_HOSTD_CLIENT_DIR"])
import plugin_hostd_client

# The protocol the daemon declares, read from the file a consumer reads: PLUGIN_HOSTD_PROTOCOL, else
# plugin-hostd-protocol's (pkg-config --variable=protocoljson plugin-hostd-protocol, or its checkout). No value of it is
# spelled in a test.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import declared as _declared
with open(os.environ.get("PLUGIN_HOSTD_PROTOCOL") or _declared.variable("protocoljson")) as f:
    DECLARED = json.load(f)
CODE = {e["name"]: e["code"] for e in DECLARED["errors"]}
READY_LINE = DECLARED["readiness"]["daemon_line"]


def scratch_path(prefix):
    """a path no file holds yet, in a directory of its own made for it (tempfile.mkdtemp, removed at exit): a log, a
    marker or a flag a test hands a worker to create, without mktemp's race between naming a path and creating it"""
    import atexit
    d = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, d, True)
    return os.path.join(d, "f")


def private_server(env, name=None):
    """env, the environment a daemon is to be started with, naming a sound server of that daemon's own: one daemon
    claims each server (src/claim.h), so two tests that ran at once, or a test beside the daemon of whoever runs it, would
    refuse each other. The one place a test's daemon gets its server from: the test build does not start without the name
    it leaves (PLUGIN_HOSTD_TEST_SERVER). An environment that names one already keeps it: tests/jack_e2e.sh starts a real
    server and names that. `name`: the server's, for two daemons that are to meet.

    No server runs under the name, for JACK or for PipeWire; the claims made on it are removed when the test ends."""
    import atexit
    if name is None and env.get("PLUGIN_HOSTD_TEST_SERVER"):
        return env
    name = name or "plugin-hostd-test-%d-%s" % (os.getpid(), os.urandom(6).hex())
    for k in ("JACK_PROMISCUOUS_SERVER", "PIPEWIRE_RUNTIME_DIR"):
        env.pop(k, None)
    env.update(PLUGIN_HOSTD_TEST_SERVER=name, JACK_DEFAULT_SERVER=name, PIPEWIRE_REMOTE="/nonexistent/" + name)

    def forget():
        for f in ("plugin-hostd.%d.jack:%s" % (os.getuid(), name), "plugin-hostd.pipewire:%2Fnonexistent%2F" + name):
            try:
                os.unlink(os.path.join("/dev/shm", f))
            except OSError:
                pass
    atexit.register(forget)
    return env


def resp(name):
    """the reply for a declared error, by its name: resp(\"GAVE_UP\") is "resp -505" while the header says so"""
    return "resp %d" % CODE[name]


# the refusals that say why after the code: a pin's (pins_why) and the LV2 adapter's
REASONED = [resp(n) for n in ("PIN_BINARY_MISMATCH", "PIN_ABSENT", "PIN_REFUSED", "LV2_ADAPTER_REFUSED")]


def answered(reply, want):
    """whether the reply is the one wanted: word for word, and a refusal of REASONED wanted by its code alone is that code
    with a reason after it, never the bare code"""
    if want in REASONED:
        return reply.startswith(want + " ") and reply[len(want):].strip() != ""
    return reply == want


def held_info(state):
    """instance_info's reply for an instance no worker holds, held bypassed (R-112): the worker none, the pid 0 and a
    state of the declared instance_states; a state the protocol does not declare fails the test, not the daemon"""
    states = [s["name"] for s in DECLARED.get("instance_states", [])]
    if state not in states:
        raise Fail("%s is not one of the protocol's instance_states %s" % (state, states))
    return "resp 0 %s 0 %s 0 0" % (DECLARED["words"]["none"], state)


DAEMONS = []


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail(what)


# A timing proof reads the load (ruling 2026-11-11). A bound on how long something takes holds on a quiet node; on a
# node loaded past its cores the scheduler, not the daemon, decides it. So a timing proof that misses its bound is a
# TimingMiss: run_tests reads the node's 1-minute load against the cores this process may use, and on a loaded node
# prints a warning naming the load (and TIMING-WARN <name>, for the gate to rerun the proof on a quiet node) instead of
# a failure; on a quiet node it fails as any check does. Only a timing check reads the load: every other check of the
# same proof fails on any node.
class TimingMiss(Fail):
    pass


# A test that cannot judge on this host (a shim not built, no room above its nice, a capability the identity holds, a tool not
# installed) raises Skip and judges nothing: run_tests prints `SKIP <name>: <why>` and no `ok`, so a reader never takes a skip for
# a pass. 2026-12-13 (#130): worker_env_reaches_new_and_running_workers printed "skip" and returned, run_tests printed "ok", and
# the sabotage runner read the broken daemon as "survived" from a test that had judged nothing.
class Skip(Exception):
    pass


def node_load():
    """(the 1-minute load average, the cores this process may use); HOSTD_TEST_LOADAVG fakes the load"""
    fake = os.environ.get("HOSTD_TEST_LOADAVG")
    if fake:
        load = float(fake)
    else:
        with open("/proc/loadavg") as f:
            load = float(f.read().split()[0])
    return load, len(os.sched_getaffinity(0))


def check_timing(cond, what):
    """a bound on time: a TimingMiss when it does not hold"""
    if not cond:
        raise TimingMiss(what)


def hold_port():
    """a free port of the loopback in the socket that holds it, bound and not listening. While it is held the kernel gives
    the port to nobody who asks for any port, a bind of port 0 or a connect; a program told its number binds it with
    SO_REUSEADDR and listens on it, as the daemon and the workers do, and holds it itself from then on"""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    return s


@contextlib.contextmanager
def port_pair():
    """two ports that stay ours until the block ends: what listens on them is started inside it, and listens before it ends"""
    with hold_port() as a, hold_port() as b:
        yield a.getsockname()[1], b.getsockname()[1]


def alive(pid):
    """Whether the process runs: a zombie has ended, and so has one its parent reaps at this moment, which /proc shows as
    dead (X) for an instant while a signal to it is ESRCH already.
    PRE: pid is a process id.
    POST: True or False, and nothing was sent to it."""
    assert pid > 0
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] not in "ZX"
    except (FileNotFoundError, ProcessLookupError):
        # a process that goes while its stat is read answers ESRCH to the read
        return False


def kill_left(pid):
    """Kill the process if it still runs. It may end of itself between the look and the signal, which is no error.
    PRE: pid is a process id.
    POST: it has ended or has SIGKILL; True when it ran at the look."""
    ran = alive(pid)
    if ran:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    return ran


# The ceilings below are generous on purpose: a wait ends on the thing it waits for (the daemon's reply, its feedback
# line, a process state), never on a count of milliseconds, so a loaded runner costs time and not a verdict.
CEILING = 60.0
# The controller's reply timeout: a prompt answer. A reply that waits on work the daemon bounds itself — a first-run
# add waits for a worker to come up (ready_timeout_ms) and learns its pin — is waited for up to CEILING, a bound for a
# hang (plugin-hostd#108: on a host at load 40-53 a first-run answer came after this; on an emulated one too).
REPLY_TIMEOUT = 10.0
# The commands whose reply waits for a worker to come up: `add`, and `pin_accept`, which makes the add it accepts.
WORKER_COMMANDS = ("add", "pin_accept")


def wait_for(cond, what, timeout=CEILING, step=0.02, timing=False):
    """cond's first true value; past `timeout` a failure, or a TimingMiss when the timeout is the proof's bound
    (timing=True). What cond raises is its own: a daemon that exited is a failure on any node"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(step)
    raise (TimingMiss if timing else Fail)("timed out waiting for " + what)


def server_ends(port):
    """The daemon's ends of the established connections to one of its ports on 127.0.0.1 (/proc/net/tcp).
    PRE: port is a TCP port number.
    POST: {the peer's port: (the bytes that wait unread, the inode, 0 while no accept has taken the connection)}."""
    assert 0 < port < 65536
    with open("/proc/net/tcp") as f:
        next(f)
        rows = [line.split() for line in f]
    ends = {int(r[2].split(":")[1], 16): (int(r[4].split(":")[1], 16), int(r[9]))
            for r in rows if int(r[1].split(":")[1], 16) == port and r[3] == "01"}
    assert all(unread >= 0 for unread, _ in ends.values())
    return ends


class Daemon:
    def __init__(self, exe, worker, clap_worker=None, conf=None, env=None, feedback=True, cpus=None, args=None, rlimits=None,
                 pass_fds=()):
        """cpus: the daemon starts with this affinity, as under taskset; args: more options on its command line;
        rlimits: {resource: (soft, hard)} the daemon starts under, as under prlimit; pass_fds: descriptors it inherits from
        what starts it, which are not close-on-exec"""
        self.exe = exe
        DAEMONS.append(self)
        self.tmp = tempfile.mkdtemp(prefix="plugin-hostd-test.")
        settings = {
            "mod_host": worker, "clap_host": clap_worker or worker, "state_root": self.tmp,
            "backoff_base_ms": 20, "backoff_max_ms": 80, "checkpoint_ms": 600000, "ready_timeout_ms": 20000,
            "rpc_timeout_ms": 10000, "idle_ms": 10,
            # the tests of placement, replay and attribution add plugins no one pinned; the pin tests turn it back on,
            # and a None leaves a setting out of the file, so the daemon's own default holds
            "require_pins": 0,
            # the daemon's own default is plugin-hostd-protocol's (the adapter's row); the tests of the mod-host row name
            # that row, and the tests of the default pass None to leave the setting out of the file
            "lv2_worker": "mod-host",
            # no package's pins: the system's pins_dir is not the test's
            "pins_dir": "",
            # what an add gathers goes to the test's own directories, never the user's state; no scanner runs unless
            # a test names one
            "descriptor_dir": os.path.join(self.tmp, "descriptors"),
            "probe": os.path.join(self.tmp, "no-probe"),
            # the running history is the test's own, never the user's
            "history_file": os.path.join(self.tmp, "history"),
        }
        settings.update(conf or {})
        self.conf = os.path.join(self.tmp, "plugin-hostd.conf")
        with open(self.conf, "w") as f:
            for k, v in settings.items():
                if v is not None:
                    f.write("%s %s\n" % (k, v))
        e = dict(os.environ)
        # the test build of the daemon reads the qualification store from this file (src/main.c, OMX_QUALIFICATION_TEST_STORE)
        e["PLUGIN_HOSTD_TEST_QUALIFICATION_STORE"] = os.path.join(self.tmp, "qualification.sqlite")
        private_server(e)
        # a name given None is not in the daemon's environment at all
        for k, v in (env or {}).items():
            if v is None:
                e.pop(k, None)
            else:
                e[k] = v
        test = os.getpid()
        prctl = ctypes.CDLL(None).prctl
        def pin():
            """in the daemon's process, before it runs: it ends with the test that started it, so a test killed at its
            limit (tests/sabotage.py) leaves no daemon behind"""
            prctl(1, signal.SIGKILL)   # PR_SET_PDEATHSIG
            if os.getppid() != test:
                os._exit(1)
            if cpus:
                os.sched_setaffinity(0, cpus)
            for r, limit in (rlimits or {}).items():
                resource.setrlimit(r, limit)
        with port_pair() as (self.cmd_port, self.fb_port):
            line = [exe, "-n", "-p", str(self.cmd_port), "-c", self.conf]
            if feedback:
                line += ["-f", str(self.fb_port)]
            self.out = open(os.path.join(self.tmp, "daemon.out"), "w+")
            self.proc = subprocess.Popen(line + list(args or []), stdout=self.out, stderr=subprocess.STDOUT, env=e, preexec_fn=pin,
                                         pass_fds=pass_fds)
            wait_for(lambda: READY_LINE in self.log().splitlines() or self.proc.poll() is not None, "the readiness line")
        if READY_LINE not in self.log().splitlines():
            raise Fail("the daemon exited before it was ready: " + self.log())
        self.events = []
        self.lock = threading.Lock()
        self.sock = socket.create_connection(("127.0.0.1", self.cmd_port), timeout=10)
        self.client = plugin_hostd_client.Client(self.sock, REPLY_TIMEOUT)
        self.fb = socket.create_connection(("127.0.0.1", self.fb_port), timeout=10) if feedback else None
        if self.fb:
            self.fb.settimeout(None)   # silence on the feedback port is not an error
            threading.Thread(target=self._read_feedback, daemon=True).start()

    def reconnect(self):
        """the controller goes and another connects: new command and feedback connections, nothing granted"""
        self.sock.close()
        if self.fb:
            self.fb.close()
        self.sock = socket.create_connection(("127.0.0.1", self.cmd_port), timeout=10)
        self.client = plugin_hostd_client.Client(self.sock, REPLY_TIMEOUT)
        if self.fb:
            self.fb = socket.create_connection(("127.0.0.1", self.fb_port), timeout=10)
            self.fb.settimeout(None)
            threading.Thread(target=self._read_feedback, daemon=True).start()

    def log(self):
        self.out.flush()
        with open(self.out.name) as f:
            return f.read()

    def _read_feedback(self):
        buf = b""
        while True:
            try:
                c = self.fb.recv(4096)
            except OSError:
                return
            if not c:
                return
            buf += c
            while b"\0" in buf:
                line, buf = buf.split(b"\0", 1)
                with self.lock:
                    self.events.append(line.decode())

    def send(self, msg, timeout=None):
        """the reply; `timeout` is the bound to wait for it. When None: CEILING, a bound for a hang, for the
        WORKER_COMMANDS, so a slow host is told apart from a daemon that never answers (plugin-hostd#108), and
        REPLY_TIMEOUT (a prompt answer) for every other. How soon an add answers is a check_timing of its test."""
        if timeout is None and msg.split(" ", 1)[0] in WORKER_COMMANDS:
            timeout = CEILING
        try:
            return self.client.send(msg, timeout)
        except ConnectionError:
            raise Fail("daemon closed on " + msg)

    def ok(self, msg, expect=None, timeout=None):
        r = self.send(msg, timeout)
        check((expect is None or answered(r, expect)) and r.startswith("resp") and
              (expect is not None or not r.startswith("resp -")), "%s -> %r (wanted %r)" % (msg, r, expect or "resp >= 0"))
        return r

    def expect(self, msg, expect, timeout=None):
        r = self.send(msg, timeout)
        check(answered(r, expect), "%s -> %r, wanted %r" % (msg, r, expect))

    def until_ok(self, msg, timeout=30.0):
        """a jack port is announced to the other clients a moment after it is registered: ask again"""
        end = time.monotonic() + timeout
        while True:
            r = self.send(msg)
            if r == "resp 0":
                return
            if time.monotonic() > end:
                raise Fail("%s -> %r after %.0f s" % (msg, r, timeout))
            time.sleep(0.05)

    def workers(self):
        r = self.send("worker_list")
        parts = r.split()
        check(parts[0] == "resp" and int(parts[1]) == len(parts) - 2, "worker_list shape: " + r)
        out = {}
        for rec in parts[2:]:
            # the place holds colons: six fields on the left, the instances on the right
            head, insts = rec.rsplit(":", 1)
            k, pid, fmt, state, core, pool, place = head.split(":", 6)
            ids = [] if insts == "-" else insts.split(",")
            # an id followed by ! is an instance the pins read again refuse; it keeps running
            out[k] = {"pid": int(pid), "fmt": fmt, "state": state, "core": None if core == "-" else int(core), "pool": pool, "place": place,
                      "inst": [int(x.rstrip("!")) for x in ids], "pin_refused": [int(x[:-1]) for x in ids if x.endswith("!")]}
        return out

    def holder(self, inst):
        for k, w in self.workers().items():
            if inst in w["inst"]:
                return k, w
        raise Fail("no worker holds instance %d" % inst)

    def wait_event(self, prefix, timeout=CEILING, since=0, timing=False):
        def find():
            if self.proc.poll() is not None:
                raise Fail("the daemon exited with %s: %s" % (self.proc.returncode, self.log()[-600:]))
            with self.lock:
                for i, e in enumerate(self.events):
                    if i >= since and e.startswith(prefix):
                        return e
            return None
        return wait_for(find, "event '%s' (have %s)" % (prefix, self.events), timeout, timing=timing)

    def settle(self, since, quiet=0.3, ceiling=CEILING):
        """the feedback lines the daemon wrote about what just happened have all arrived: none came for `quiet` seconds.
        The quiet is counted from the last line that arrived, not from the call, so a reader that is late because the
        machine is busy is waited for"""
        end = time.monotonic() + ceiling
        last_n, last_t = self.mark(), time.monotonic()
        while time.monotonic() < end:
            time.sleep(0.02)
            n = self.mark()
            if n != last_n:
                last_n, last_t = n, time.monotonic()
            elif time.monotonic() - last_t >= quiet:
                return list(self.events[since:])
        raise Fail("feedback did not go quiet within %.0f s" % ceiling)

    def mark(self):
        with self.lock:
            return len(self.events)

    def wait_up(self, inst, timeout=CEILING, timing=False):
        return wait_for(lambda: self._up(inst), "instance %d up" % inst, timeout, timing=timing)

    def _up(self, inst):
        for k, w in self.workers().items():
            if inst in w["inst"] and w["state"] == "up":
                return k, w
        return None

    def close(self, kill_workers=True):
        self.snap = "daemon exit %s, events %s, log:\n%s" % (self.proc.poll(), self.events[-12:], self.log()[-800:])
        try:
            self.sock.settimeout(3)
            self.snap += "\nworkers: " + self.send("worker_list")
        except Exception as e:
            self.snap += "\nworker_list failed: %r" % (e,)
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)


def run_tests(tests):
    only = os.environ.get("ONLY")
    if only and only not in [name for name, _ in tests]:
        # a name cut short ran nothing and read as green
        print("plugin-hostd tests FAILED: no test of this file is named by ONLY=%s" % only)
        return 1
    failed = 0
    warned = []
    skipped = []
    for name, fn in tests:
        if only and only != name:
            continue
        del DAEMONS[:]
        try:
            fn()
            print("ok   " + name, flush=True)
        except Skip as e:
            skipped.append(name)
            print("SKIP %s: %s" % (name, e), flush=True)
        except TimingMiss as e:
            load, cores = node_load()
            if load > cores:
                warned.append(name)
                print("WARN %s: %s (loaded node: 1-min load %.2f on %d cores)" % (name, e, load, cores), flush=True)
                print("TIMING-WARN " + name, flush=True)
            else:
                failed += 1
                print("FAIL %s: %s (quiet node: 1-min load %.2f on %d cores)" % (name, e, load, cores), flush=True)
                for d in DAEMONS:
                    print("     " + getattr(d, "snap", "daemon not closed"), flush=True)
        except (Fail, Exception) as e:
            failed += 1
            print("FAIL %s: %s" % (name, e if isinstance(e, Fail) else "%s: %s" % (type(e).__name__, e)), flush=True)
            for d in DAEMONS:
                print("     " + getattr(d, "snap", "daemon not closed"), flush=True)
    warn = (", %d timing warning%s on a loaded node: rerun %s on a quiet node (ONLY=<name>)"
            % (len(warned), "" if len(warned) == 1 else "s", "it" if len(warned) == 1 else "them")) if warned else ""
    skip = ", %d skipped (judged nothing on this host: SKIP lines above)" % len(skipped) if skipped else ""
    print("%s (%d failed%s%s)" % ("plugin-hostd tests FAILED" if failed else "plugin-hostd tests ok", failed, warn, skip))
    return 1 if failed else 0


def held_cannot_lower():
    """whether a process under RLIMIT_NICE 0 is refused a nice below its own: true unless this identity has
    CAP_SYS_NICE, which no rlimit binds; asked of the kernel in a child under that limit"""
    r = subprocess.run([sys.executable, "-c", "import os, resource\n"
                        "resource.setrlimit(resource.RLIMIT_NICE, (0, 0))\n"
                        "try:\n    os.setpriority(os.PRIO_PROCESS, 0, os.getpriority(os.PRIO_PROCESS, 0) - 1)\n"
                        "except PermissionError:\n    raise SystemExit(0)\nraise SystemExit(1)"])
    return r.returncode == 0
