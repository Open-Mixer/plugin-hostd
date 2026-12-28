# SPDX-License-Identifier: GPL-3.0-or-later
# A rack whose members have ports of their own (rack_set <rack> ports=member), with the real omx-clap-host over jack, in
# the namespace tests/jack_e2e.sh built (JACK_E2E_PY=member_ports_e2e.py: make test-member-ports, test-member-ports-jack2).
#
# A member crashes on audio and goes on alone; the controller names the segment behind it. Three chains of the same five
# plugins are recorded from the same cycles of one input (omx-clap-host-tests' jack_identity) and compared bit for bit:
#   rack    the daemon's, the one that crashes
#   twin    the daemon's, declared after it as the first one ended
#   whole   a worker of its own the daemon has nothing to do with, that never crashes
import os, re, socket, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
from harness import Daemon, Fail, check, port_pair, resp, run_tests, wait_for
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address
import plugin_hostd_client

EXE = os.environ["PLUGIN_HOSTD"]
CLAP_HOST = os.environ["OMX_CLAP_HOST"]
FIXTURES = os.environ["OMX_CLAP_HOST_TESTS"]
STRESS = clap_address(os.environ["STRESS_CLAP"], "org.plugin-hostd.test.stress")
COMP = clap_address(os.path.join(FIXTURES, "fake_compressor.clap"), "org.omx-clap-host.test.compressor")
PASS = clap_address(os.path.join(FIXTURES, "fake.clap"), "org.omx-clap-host.test.passthrough")   # 64 frames late
GAIN = clap_address(os.path.join(FIXTURES, "fault-14.clap"), "org.openmixer.fault.14")
CHAIN = (COMP, PASS, STRESS, COMP, GAIN)   # the third crashes in process once its parameter 0 is written above 0.5
FRAMES = 24000
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def jack(*words):
    return subprocess.run(words, capture_output=True, text=True, timeout=20)


def ports():
    return [l for l in jack("jack_lsp").stdout.split("\n") if l]


def graph(client, first):
    """every link of a chain's ports, an instance said by its place from `first` on and a client by its segment"""
    links, at = set(), None
    plain = lambda p: re.sub(r"effect_(\d+)", lambda m: "m%d" % (int(m.group(1)) - first), re.sub(r"^%s(?=[:_])" % client, "client", p))
    mine = lambda p: any(re.search(r"(^|:)effect_%d:" % (first + n), p) for n in range(5))
    for line in jack("jack_lsp", "-c").stdout.split("\n"):
        if line and not line.startswith(" "):
            at = line
        elif line.strip() and (mine(at) or mine(line.strip())):
            links.add((plain(at), plain(line.strip())))
    return links


def port(client, inst, name):
    """a member's port under the name the graph has it by now: on the client of a segment, or on its own"""
    ends = "effect_%d:%s" % (inst, name)
    return wait_for(lambda: next((p for p in ports() if p == ends or re.fullmatch(r"%s(_\d+)?:%s" % (client, ends), p)), None),
                    "the port %s" % ends)


class Whole:
    """the chain that never crashes, in a worker the test starts by itself; its instances are 21 to 25"""

    def __init__(self):
        self.path = harness.scratch_path("plugin-hostd-whole.")
        with port_pair() as (cmd, _):
            with open(self.path, "w") as log:
                self.proc = subprocess.Popen([CLAP_HOST, "-n", "-p", str(cmd)], stdout=log, stderr=log)
            wait_for(lambda: "ready!" in open(self.path, errors="replace").read(), "the worker of the whole chain")
        self.client = plugin_hostd_client.Client(socket.create_connection(("127.0.0.1", cmd)), 30)
        self.say("chain_ports 9 member whole", "resp 0")
        for n, uri in enumerate(CHAIN, 21):
            self.say("chain_expect %d 9" % n, "resp 0")
            self.say("add %s %d" % (uri, n), "resp %d" % n)
        for a in range(21, 25):
            for c in "12":
                self.say("connect effect_%d:out_%s effect_%d:in_%s" % (a, c, a + 1, c), "resp 0")

    def say(self, line, want):
        got = self.client.send(line, 30)
        check(got == want, "the whole chain's worker: %s -> %r, wanted %r" % (line, got, want))

    def close(self):
        self.proc.kill()
        self.proc.wait()
        os.unlink(self.path)


def declare(d, rack, client, first):
    """the five plugins as one chain, linked by the daemon's own connect"""
    d.expect("rack_set %d ports=member client=%s" % (rack, client), "resp 0")
    for n, uri in enumerate(CHAIN, first):
        r = d.send("add %s %d to %d" % (uri, n, rack), harness.CEILING)
        check(r.split()[:3] == ["resp", str(n), "chain"], "member %d in the chain's client: %s" % (n, r))
    for a in range(first, first + 4):
        for c in "12":
            d.until_ok("connect effect_%d:out_%s effect_%d:in_%s" % (a, c, a + 1, c))


def blocks_late(chains):
    """how many blocks each of the chains is behind the whole one, bit for bit: [(client, first instance)] -> [blocks]"""
    chains = [("whole", 21)] + chains
    files = [harness.scratch_path("plugin-hostd-heard.") for _ in range(1 + 2 * len(chains))]
    try:
        for attempt in range(5):
            f = subprocess.Popen([os.path.join(FIXTURES, "jack_identity"), str(FRAMES), "16"] + files, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True)
            line = said = f.stdout.readline()
            while line and not line.startswith("ready"):
                line = f.stdout.readline()
                said += line
            for i, (client, first) in enumerate(chains):
                for c in "12":
                    for a, b in (("identity-src:out", port(client, first, "in_" + c)),
                                 (port(client, first + 4, "out_" + c), "identity-rec:" + "abcdef"[2 * i + int(c) - 1])):
                        r = jack("jack_connect", a, b)
                        check(r.returncode == 0, "jack_connect %s %s: %s" % (a, b, r.stderr))
            time.sleep(0.4)
            said += f.communicate("go\n", timeout=60)[0]
            if " skipped=0" in said:
                break   # else a cycle was lost on a loaded machine: that recording says nothing of the chains
        else:
            raise Fail("five recordings each lost a cycle: " + said)
        check(not re.search(r" peak_[a-f]=0( |$)", said), "every chain is heard: " + said)
        quantum = int(re.search(r" quantum=(\d+)", said).group(1))
        heard = [open(p, "rb").read() for p in files[1:]]
        late = []
        for i in range(1, len(chains)):
            fits = [k for k in range(8) if all(heard[2 * i + c][4 * k * quantum:] == heard[c][:4 * (FRAMES - k * quantum)] for c in (0, 1))]
            check(len(fits) == 1, "%s plays the whole chain's samples, some blocks late or none: %s" % (chains[i][0], fits))
            late += fits
        return late
    finally:
        for p in files:
            if os.path.exists(p):
                os.unlink(p)


@test
def after_a_crash_the_chain_relinked_plays_the_samples_of_one_that_never_crashed():
    """the member that crashed runs apart and what follows it hears its block of the cycle before, one block and no more,
    until the members behind it are placed in the next segment; then the samples are those of a chain that never crashed,
    and the graph is that of the same chain declared so from the start"""
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST)
    whole = None
    try:
        whole = Whole()
        declare(d, 4, "rack", 1)
        check(blocks_late([("rack", 1)]) == [0], "the chain before the crash is the whole one's")
        mark = d.mark()
        r = d.send("param_set 3 0 1")
        check(r in ("resp 0", resp("VERB_DROPPED")), "the write that makes 3 abort in process: %s" % r)
        d.wait_event("worker_died ", since=mark)
        died = time.monotonic()
        d.wait_event("instance_quarantined 3 ", since=mark)
        for n in (1, 2, 3, 4, 5):
            d.wait_up(n)
        wait_for(lambda: len([l for l in graph("rack", 1) if "out_" in l[0]]) == 8, "every link of the chain made again")
        back = time.monotonic()
        check(d.holder(3)[1]["inst"] == [3] and d.holder(1)[1]["inst"] == [1, 2, 4, 5], "3 alone, the others together: %s" % d.workers())
        check(blocks_late([("rack", 1)]) == [1], "one block late, until the next segment is named")
        start = time.monotonic()
        for n in (4, 5):
            r = d.send("place %d auto to 4.2" % n, harness.CEILING)
            check(r.startswith("resp 0 chain ") and r.endswith(" restart"), "%d goes to the next segment: %s" % (n, r))
        wait_for(lambda: len([l for l in graph("rack", 1) if "out_" in l[0]]) == 8, "every link of the chain after it")
        placed = time.monotonic()
        print("CRASH-ROW links back %.0f ms after the crash, two plugins to the next segment in %.0f ms" %
              (1000 * (back - died), 1000 * (placed - start)), flush=True)
        declare(d, 5, "twin", 11)
        d.send("place 13 own", harness.CEILING)
        for n in (14, 15):
            d.send("place %d auto to 5.2" % n, harness.CEILING)
        wait_for(lambda: graph("twin", 11) == graph("rack", 1) or None, "the graph of the same chain declared so: %s, %s" %
                 (sorted(graph("rack", 1)), sorted(graph("twin", 11))))
        check(blocks_late([("rack", 1), ("twin", 11)]) == [0, 0], "the samples of a chain that never crashed, both")
        mine, other = (d.send("rack_get %d" % r).split()[3:] for r in (4, 5))
        said = lambda words, first: [re.sub(r"\d+(?=/)", lambda m: str(int(m.group(0)) - first), w) for w in words]
        check([re.sub("/own/", "/auto/", w) for w in said(mine, 1)] == [re.sub("/own/", "/auto/", w) for w in said(other, 11)],
              "rack_get says the same of both: %s, %s" % (mine, other))
    finally:
        if whole:
            whole.close()
        d.close()


sys.exit(run_tests(TESTS))
