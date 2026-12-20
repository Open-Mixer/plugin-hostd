# SPDX-License-Identifier: GPL-3.0-or-later
# Crash attribution in a packed worker, against real omx-clap-host workers over jack, in the namespace tests/jack_e2e.sh
# built (JACK_E2E_PY=pack_e2e.py: make test-pack, test-pack-jack2). The planner design v2.1 slice (b): the auto chains
# of several racks share one packed worker, pack:<k>; a death of it with no culprit starts the pack again as a pack, and
# a crash the daemon attributes moves the culprit alone and keeps the others packed.
#
# The crash is real: the stress plugin (tests/stress_plugin.c) aborts inside process() once its crash parameter is
# written above 0.5, so the worker dies on audio, after it answered the write (the suspect window names the culprit).
# The scans run the built probe (PLUGIN_HOSTD_PROBE) over the installed format tables (plugin-hostd-contract, or make
# install-contract), so every add has its descriptor: no scan -531 for a missing one.
import os, re, signal, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Daemon, check, resp, run_tests, wait_for
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

EXE = os.environ["PLUGIN_HOSTD"]
CLAP_HOST = os.environ["OMX_CLAP_HOST"]
PROBE = os.environ["PLUGIN_HOSTD_PROBE"]
STRESS = clap_address(os.environ["STRESS_CLAP"], "org.plugin-hostd.test.stress")
CRASH = 0   # the stress plugin's crash parameter: a write above 0.5 aborts in process
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def daemon():
    return Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST, conf={"probe": PROBE})


def racks(d, n):
    """n racks of one stress chain each, auto placed; the one packed worker that runs them all, as (key, worker)"""
    for r in range(1, n + 1):
        reply = d.send("add %s %d to %d" % (STRESS, r, r))
        check(reply.split()[:3] == ["resp", str(r), "chain"], "rack %d auto placed in its chain: %s" % (r, reply))
    for r in range(1, n + 1):
        d.wait_up(r)
    k, w = d.holder(1)
    check(w["place"].startswith("pack:") and sorted(w["inst"]) == list(range(1, n + 1)), "one pack runs them: %s" % d.workers())
    check("the scan wrote no descriptor" not in d.log(), "every scan found its descriptor: %s" % d.log()[-800:])
    return k, w


def up_in(d, inst, place):
    return wait_for(lambda: next((w for w in d.workers().values() if inst in w["inst"] and w["state"] == "up" and
                                  w["place"] == place), None), "%d up in %s: %s" % (inst, place, d.workers()))


@test
def a_packed_worker_killed_from_outside_starts_again_as_the_same_pack():
    d = daemon()
    try:
        k, w = racks(d, 3)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        died = d.wait_event("worker_died %s " % k, since=mark)
        check(died.endswith(" signal:9 1,2,3"), "the pack died with its three: " + died)
        again = [up_in(d, i, w["place"]) for i in (1, 2, 3)]
        check(len({x["pid"] for x in again}) == 1 and again[0]["pid"] != w["pid"], "one new process runs the pack: %s" % d.workers())
        check(not any(e.startswith("instance_quarantined") for e in d.events[mark:]), "nobody quarantined: %s" % d.events[mark:])
        check(re.search(r"^plugin-hostd: %s %s died with no culprit: its members 1,2,3 start again together$" % (w["place"], k),
                        d.log(), re.M), "the reason line: %s" % d.log()[-800:])
        check(d.send("plan_get") == "resp 3 1:1:1 2:2:2 3:3:3", "the host-wide plan: %s" % d.send("plan_get"))
    finally:
        d.close()


@test
def a_member_that_crashes_its_packed_worker_runs_alone_and_the_others_stay_packed():
    d = daemon()
    try:
        k, w = racks(d, 3)
        mark = d.mark()
        r = d.send("param_set 2 %d 1" % CRASH)
        check(r in ("resp 0", resp("VERB_DROPPED")), "the write that makes 2 abort in process: %s" % r)
        died = d.wait_event("worker_died %s " % k, since=mark)
        check(" signal:6 " in died and died.endswith(" 1,2,3"), "the stress plugin aborted the pack: " + died)
        d.wait_event("instance_quarantined 2 %s" % k, since=mark)
        alone = up_in(d, 2, "own")
        check(alone["inst"] == [2], "the culprit runs alone: %s" % d.workers())
        packed = [up_in(d, i, w["place"]) for i in (1, 3)]
        check(packed[0]["pid"] == packed[1]["pid"] != alone["pid"] and sorted(packed[0]["inst"]) == [1, 3],
              "1 and 3 stay packed together: %s" % d.workers())
        check(not any(e.startswith("instance_quarantined 1 ") or e.startswith("instance_quarantined 3 ")
                      for e in d.events[mark:]), "only 2 is blamed: %s" % d.events[mark:])
    finally:
        d.close()


sys.exit(run_tests(TESTS))
