# SPDX-License-Identifier: GPL-3.0-or-later
# The daemon's own JACK client, the observer of the grouping planner (design v2.1, slice (a) "observe + plan, no moves";
# src/observe.h), against real workers over jack, in the namespace tests/jack_e2e.sh built (JACK_E2E_PY=observe_e2e.py,
# on PipeWire's jack or on JACK2's jackd: make test-observe, test-observe-jack2).
#
# The job: three effects run, each in a worker of its own, wired in series, and planned as one chain; the plan moves
# none of them. Then the third is wired beside the second, fed by the first: the daemon hears the link change, plans
# again from the live graph and logs the third as a sibling (plans 1,2;3), and still no worker changes.
import os, re, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
from harness import Daemon, check, run_tests, wait_for
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

EXE = os.environ["PLUGIN_HOSTD"]
CLAP_HOST = os.environ["OMX_CLAP_HOST"]
STRESS = clap_address(os.environ["STRESS_CLAP"], "org.plugin-hostd.test.stress")
JACKD = os.environ.get("JACK_SERVER") == "jackd"
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def link(a, b, on=True):
    """a link made or broken from outside the daemon, as a patchbay makes one: pw-link on PipeWire, jack_connect on jackd"""
    if JACKD:
        cmd = ["jack_connect" if on else "jack_disconnect", a, b]
    else:
        cmd = ["pw-link"] + ([] if on else ["-d"]) + [a, b]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    check(r.returncode == 0, "%s -> %d %s" % (" ".join(cmd), r.returncode, r.stderr))


def ports():
    if JACKD:
        out = subprocess.run(["jack_lsp"], capture_output=True, text=True, timeout=10).stdout
    else:
        out = subprocess.run(["pw-link", "-o"], capture_output=True, text=True, timeout=10).stdout
        out += subprocess.run(["pw-link", "-i"], capture_output=True, text=True, timeout=10).stdout
    return set(out.split("\n"))


def lines(d, why):
    pat = re.compile(r"^plugin-hostd: plan 1 %s: plans (\S+) reasons (\S+) runs (\S+), moves nothing$" % why, re.M)
    return pat.findall(d.log())


def pids(d):
    return {i: (w["pid"], w["place"]) for w in d.workers().values() for i in w["inst"]}


@test
def the_observer_opens_one_client_with_no_port_once_a_worker_is_up():
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST)
    try:
        d.expect("add %s 1" % STRESS, "resp 1")
        d.wait_up(1)
        wait_for(lambda: "the live graph is observed (client plugin-hostd)" in d.log(), "the observer's client: %s" % d.log()[-800:])
        check(not any(p.startswith("plugin-hostd:") for p in ports()), "the observer has no port: %s" % sorted(ports()))
    finally:
        d.close()


def segments(pid):
    """{name: kB held locked} of the server's shared segments a process maps, without the semaphore of each client: a page,
    mapped and locked anew whenever a client comes"""
    with open("/proc/%d/smaps" % pid) as f:
        parts = re.split(r"^(?=[0-9a-f]+-[0-9a-f]+ )", f.read(), flags=re.M)
    held = {}
    for p in parts:
        name = p.split("\n")[0].partition(" /dev/shm/")[2]
        if name.startswith("jack") and not name.startswith("jack_sem."):
            held[name] = held.get(name, 0) + int(re.search(r"^Locked: +(\d+) kB", p, re.M).group(1))
    return held


@test
def the_observer_locks_none_of_the_servers_shared_memory():
    """JACK2 locks its segments in every client; the daemon has no thread in the audio cycle and holds none of them"""
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST)
    try:
        d.expect("add %s 1" % STRESS, "resp 1")
        d.wait_up(1)
        wait_for(lambda: "the live graph is observed" in d.log(), "the observer's client: %s" % d.log()[-800:])
        held = segments(d.proc.pid)
        check(not JACKD or held, "JACK2's segments are mapped, so there is something to check")
        check(not any(held.values()), "no page of them is locked: %s" % held)
        # and it hears the graph as before
        n = len(lines(d, "graph"))
        d.expect("add %s 2" % STRESS, "resp 2")
        d.wait_up(2)
        link("effect_1:out_1", "effect_2:in_1")
        check(d.send("plan 1 1 2").startswith("resp 0"), "a plan is made")
        link("effect_1:out_1", "effect_2:in_1", on=False)
        wait_for(lambda: len(lines(d, "graph")) > n, "a link broken is heard: %s" % d.log()[-800:], timeout=10)
    finally:
        d.close()


@test
def a_branch_wired_live_is_logged_as_a_sibling_and_no_worker_moves():
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST)
    try:
        for i in (1, 2, 3):
            d.expect("add %s %d" % (STRESS, i), "resp %d" % i)
            d.wait_up(i)
        wait_for(lambda: all("effect_%d:in_1" % i in ports() for i in (1, 2, 3)), "the three clients' ports")
        # in series: 1 -> 2 -> 3
        link("effect_1:out_1", "effect_2:in_1")
        link("effect_2:out_1", "effect_3:in_1")
        before = pids(d)
        r = d.send("plan 1 1 2 3")
        check(r.startswith("resp 0 1,2,3 "), "one segment by the descriptors: %s" % r)
        check(lines(d, "verb") and lines(d, "verb")[-1][::2] == ("1,2,3", "1;2;3"), "the plan is logged beside what runs: %s" % d.log()[-800:])
        # 3 beside 2: fed by 1, no longer by 2
        link("effect_2:out_1", "effect_3:in_1", on=False)
        link("effect_1:out_1", "effect_3:in_1")
        t0 = time.monotonic()
        got = wait_for(lambda: [l for l in lines(d, "graph") if l[0] == "1,2;3"], "the graph's plan: %s" % d.log()[-1200:], timeout=10)
        took = time.monotonic() - t0
        check("3:sibling" in got[-1][1] and got[-1][2] == "1;2;3", "3 is a sibling by the live graph: %s" % (got,))
        # the host-wide plan answers the graph's plan beside what runs
        check(d.send("plan_get") == "resp 1 1:1,2;3:1;2;3", "plan_get with no chain: %s" % d.send("plan_get"))
        print("     the graph's plan was logged %.3f s after the link" % took, flush=True)
        time.sleep(0.5)
        check(pids(d) == before, "no worker changed: %s, was %s" % (pids(d), before))
        # wired in series again: the graph's plan is one segment again, still nothing moves
        link("effect_1:out_1", "effect_3:in_1", on=False)
        link("effect_2:out_1", "effect_3:in_1")
        wait_for(lambda: lines(d, "graph") and lines(d, "graph")[-1][0] == "1,2,3", "in series again: %s" % d.log()[-800:], timeout=10)
        check(pids(d) == before, "no worker changed: %s" % pids(d))
    finally:
        d.close()


sys.exit(run_tests(TESTS))
