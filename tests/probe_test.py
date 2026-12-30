# SPDX-License-Identifier: GPL-3.0-or-later
# The probe runner (plugin-hostd-probe) against the stress plugin: a plugin that crashes, hangs or leaves a process behind
# in process() gives the named outcome, in a document that validates, and the whole tree is gone afterwards.
#   PROBE=<runner> PROBE_CHILD=<tests/probe-child> STRESS_CLAP=<tests/stress.clap> probe_test.py
# ONLY=<test name> runs one test (tests/sabotage.py turns each guard off and runs the test that must go red).
# PLUGIN_QUALIFY_BUILD=<a plugin-qualify checkout's native/build> also runs its real prober and lv2_measure over its own
# instrument fixtures; without it those tests say they skipped.
import json, os, pwd, resource, shutil, signal, subprocess, sys, tempfile, time

try:
    import jsonschema
except ImportError:
    sys.exit("the probe runner test needs python3-jsonschema (dnf install python3-jsonschema, apt install python3-jsonschema)")

import format_tables
import scan_fixture
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.abspath(os.environ.get("PROBE", os.path.join(ROOT, "plugin-hostd-probe")))
CHILD = os.path.abspath(os.environ.get("PROBE_CHILD", os.path.join(ROOT, "tests", "probe-child")))
CLAP = os.path.abspath(os.environ.get("STRESS_CLAP", os.path.join(ROOT, "tests", "stress.clap")))
SCHEMA = json.load(open(os.path.join(ROOT, "protocol", "probe-output.schema.json")))
ID = "org.plugin-hostd.test.stress"
ONLY = os.environ.get("ONLY")
failed = 0
tests = []


def test(fn):
    tests.append(fn)
    return fn


def check(cond, what):
    if not cond:
        raise AssertionError(what)


class Skip(Exception):
    """a test that cannot be taken here: it prints why and counts as neither ok nor failed"""


def run(fault=None, wall=5, extra=(), timeout=30, env=None, rates="48000", child=CHILD, prefix=()):
    """the runner over the stress plugin; returns (exit status, document or None, seconds, the files it used); rates None
    leaves the runner's default rates; prefix is a command the runner is started under (prlimit, setpriv)"""
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-test.")
    out = os.path.join(work, "probe.json")
    pidfile = os.path.join(work, "forkpid")
    e = dict(os.environ, STRESS_FORK_PIDFILE=pidfile, **(env or {}))
    if fault:
        e["STRESS_FAULT"] = fault
    else:
        e.pop("STRESS_FAULT", None)
    cmd = [*prefix, PROBE, "run", "--child", child, *(("--rates", rates) if rates else ()), "--quantum", "256", "--wall-s", str(wall),
           "--grace-ms", "200", "--log", os.path.join(work, "child.log"), "--out", out, *extra, CLAP, ID]
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, env=e, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_leftover(pidfile)
        raise AssertionError("the runner did not return within %d s" % timeout)
    took = time.monotonic() - start
    doc = json.load(open(out)) if os.path.exists(out) else None
    return p.returncode, doc, took, pidfile, p.stderr


def kill_leftover(pidfile):
    try:
        os.kill(int(open(pidfile).read()), signal.SIGKILL)
    except (OSError, ValueError):
        pass


def floor_rates():
    """omx-dsp's ORACLE_FLOOR_RATES, the rates a run measures at by default, read from omx-dsp's package of the installed
    contract directory (the sorting pass, V25: the oracle rates left omx-contract)"""
    base = subprocess.run(["pkg-config", "--variable=contractdir", "omx-contract"], capture_output=True, text=True, check=True).stdout.strip()
    rates = os.path.join(base, "omx-dsp", "primitives", "rates.json")
    if os.path.exists(rates):
        return json.load(open(rates))["ORACLE_FLOOR_RATES"]["values"]
    raise AssertionError("omx-dsp declares no ORACLE_FLOOR_RATES")


def valid(doc):
    errors = [e.message for e in jsonschema.Draft202012Validator(SCHEMA).iter_errors(doc)]
    check(not errors, "the document does not validate: %s" % errors[:3])


@test
def a_run_that_ends_well_is_a_complete_document():
    code, doc, _, pidfile, _ = run()
    check(code == 0, "exit status %d" % code)
    valid(doc)
    check(doc["run"]["outcome"] == "probe.ok" and doc["run"]["complete"], "outcome %s" % doc["run"]["outcome"])
    check([s["step"] for s in doc["steps"]] == ["hash", "instantiate", "latency", "lifecycle"], "steps %s" % [s["step"] for s in doc["steps"]])
    check(doc["binary"]["sha256"] == scan_fixture.pin_sha(CLAP),
          "the binary is pinned by its own digest, plugin-db's (elf-load/1 of the ELF build): %s" % doc["binary"]["sha256"])


@test
def the_run_id_carries_no_host_name_and_the_runner_names_the_package_version():
    import re, socket
    code, doc, _, _, _ = run()
    rid = doc["run"]["id"]
    check(socket.gethostname() not in rid, "the run id %s carries the host name" % rid)
    check(re.fullmatch(r"\d{8}T\d{6}Z-[0-9a-f]+-[0-9a-f]{8}", rid) is not None, "the run id %s is not utc-pid-random" % rid)
    want = re.search(r"^Version:\s*(\S+)", open(os.path.join(ROOT, "packaging/plugin-hostd.spec")).read(), re.M).group(1)
    check(doc["run"]["tools"]["runner"] == "plugin-hostd-probe " + want, "runner %s, package %s" % (doc["run"]["tools"]["runner"], want))


@test
def a_crash_keeps_the_steps_before_it():
    code, doc, _, _, _ = run("crash")
    check(code == 1, "exit status %d, a crash is 1" % code)
    check(doc is not None, "no document after a crash")
    valid(doc)
    steps = doc["steps"]
    check([s["step"] for s in steps] == ["hash", "instantiate", "latency", "lifecycle"], "steps %s" % [s["step"] for s in steps])
    check([s["outcome"] for s in steps[:3]] == ["probe.ok"] * 3, "the steps before the crash kept: %s" % steps)
    check(steps[3]["outcome"] == "probe.crashed" and steps[3]["signal"] == "SIGABRT", "the step it died in: %s" % steps[3])
    check(doc["run"]["outcome"] == "probe.crashed" and not doc["run"]["complete"], "the run: %s" % doc["run"])
    check(doc["crash"]["signal"] == "SIGABRT", "the crash block names the signal")


@test
def a_crash_on_reactivation_keeps_the_step_it_died_in_and_the_rate_it_came_from():
    """the prober names the step it died in (reactivate, the rate pair) before the plugin kills it: the document keeps that
    record beside the child's end, so the crash is judged by its step (owner ruling 2026-12-10, plugin-hostd-protocol#1)"""
    code, doc, _, _, _ = run(env={"PROBE_CHILD_REACTIVATE_CRASH": "192000,44100"})
    check(code == 1, "exit status %d, a crash is 1" % code)
    check(doc is not None, "no document after a crash")
    valid(doc)
    died = [s for s in doc["steps"] if s["step"] == "reactivate"]
    check(len(died) == 1, "one reactivate step: %s" % doc["steps"])
    if died:
        check(died[0]["outcome"] == "probe.crashed" and died[0].get("rate") == 44100 and died[0].get("fromRate") == 192000
              and died[0].get("quantum") == 256, "the step it died in, its rate and the rate before: %s" % died[0])
    end = [s for s in doc["steps"] if s["step"] == "lifecycle"]
    check(bool(end) and end[-1].get("signal") == "SIGABRT", "the child's end names the signal: %s" % end)
    check(doc["run"]["outcome"] == "probe.crashed" and doc["crash"]["signal"] == "SIGABRT", "the run: %s" % doc["run"])


@test
def the_document_says_what_the_runner_was_asked_to_run_so_a_crash_can_be_replayed():
    """run.request: the rates in the order the child was given them, the quantum and the blocks. A crash a rate sequence
    sets off is replayed by that sequence only (lsp-plugins 1.2.26, 2026-12-10), so the document carries it, a crash's too"""
    _, doc, _, _, _ = run(rates="96000,48000", extra=("--blocks", "8"))
    valid(doc)
    check(doc["run"].get("request") == {"rates": [96000, 48000], "quantum": 256, "blocks": 8}, "request %s" % doc["run"].get("request"))
    _, crashed, _, _, _ = run(env={"PROBE_CHILD_REACTIVATE_CRASH": "192000,44100"}, rates="44100,192000")
    valid(crashed)
    check(crashed["run"].get("request") == {"rates": [44100, 192000], "quantum": 256}, "a crash's request %s" % crashed["run"].get("request"))


@test
def a_plugin_that_hangs_ends_at_the_wall_clock_and_the_tree_is_killed():
    code, doc, took, _, _ = run("hang", wall=2, timeout=20)
    check(code == 1, "exit status %d" % code)
    valid(doc)
    check(doc["run"]["outcome"] == "probe.timeout", "outcome %s" % doc["run"]["outcome"])
    check(took < 2 + 0.2 + 1.5, "ended in %.1f s, the deadline and the grace being 2.2 s" % took)
    check(doc["steps"][-1]["outcome"] == "probe.timeout" and "wall clock" in doc["steps"][-1]["detail"], "the step says why: %s" % doc["steps"][-1])


def run_stopped(to_child, to_runner):
    """the runner over a plugin that hangs in process(), its measured child sent to_child and 100 ms later the runner
    to_runner (None: not sent); returns (exit status, document, seconds from the first signal to the end)"""
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-test.")
    out = os.path.join(work, "probe.json")
    log = open(os.path.join(work, "stderr"), "w+")
    p = subprocess.Popen([PROBE, "run", "--child", CHILD, "--rates", "48000", "--quantum", "256", "--wall-s", "20", "--grace-ms", "200",
                          "--out", out, CLAP, ID], env=dict(os.environ, STRESS_FAULT="hang"), stdout=subprocess.DEVNULL, stderr=log)
    try:
        until, child = time.monotonic() + 15, None
        while child is None and time.monotonic() < until:
            check(p.poll() is None, "the runner ended before its child hung")
            for pid in open("/proc/%d/task/%d/children" % (p.pid, p.pid)).read().split():
                # the measured child, past its exec and burning CPU in process()
                try:
                    stat = open("/proc/%s/stat" % pid).read()
                    if os.readlink("/proc/%s/exe" % pid) == os.path.realpath(CHILD) and int(stat.rsplit(")", 1)[1].split()[11]) >= 20:
                        child = int(pid)
                except (FileNotFoundError, ProcessLookupError):
                    pass
            time.sleep(0.02)
        check(child is not None, "the measured child was not seen hanging")
        start = time.monotonic()
        os.kill(child, to_child)
        if to_runner is not None:
            time.sleep(0.1)
            p.send_signal(to_runner)
        code = p.wait(timeout=15)
        return code, json.load(open(out)), time.monotonic() - start
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=15)
        log.close()


@test
def a_stop_that_reaches_the_child_first_is_a_cancelled_run_and_no_crash():
    # as systemd stops a service: every process of it gets the SIGTERM, in no order
    code, doc, _ = run_stopped(signal.SIGTERM, signal.SIGTERM)
    check(code == 1, "exit status %d" % code)
    valid(doc)
    check(doc["run"]["outcome"] == "probe.cancelled", "outcome %s" % doc["run"]["outcome"])
    check(doc["run"].get("cancelledBy") == "client" and not doc["run"]["complete"], "run %s" % doc["run"])
    check("crash" not in doc, "a crash is written: %s" % doc.get("crash"))


@test
def a_child_that_dies_with_no_stop_to_the_runner_is_still_a_crash():
    for sig in (signal.SIGTERM, signal.SIGSEGV):
        code, doc, took = run_stopped(sig, None)
        valid(doc)
        check(code == 1 and doc["run"]["outcome"] == "probe.crashed", "%s: exit %d, outcome %s" % (sig.name, code, doc["run"]["outcome"]))
        check(doc["crash"]["signal"] == sig.name, "crash %s" % doc["crash"])
        check(took < 5, "%s: ended after %.1f s" % (sig.name, took))


@test
def a_process_the_plugin_left_in_its_own_session_is_gone_after_the_run():
    code, doc, _, pidfile, _ = run("fork")
    try:
        check(os.path.exists(pidfile), "the stress plugin did not leave its process")
        pid = int(open(pidfile).read())
        time.sleep(0.2)
        check(not os.path.exists("/proc/%d" % pid), "pid %d, the plugin's own-session process, is still alive" % pid)
        check(code == 0, "exit status %d" % code)
        valid(doc)
        check("left behind were killed" in " ".join(s.get("detail", "") for s in doc["steps"]), "the document says it killed a leftover")
    finally:
        kill_leftover(pidfile)


# a hierarchy that is not there: the memory limit is RLIMIT_DATA, on any machine
NO_CGROUP = ("--cgroup-root", "/nonexistent/plugin-hostd-probe-test")


def own_cgroup():
    for line in open("/proc/self/cgroup"):
        if line.startswith("0::"):
            return line[3:].strip()
    return None


def fake_cgroup_tree(controllers):
    """a directory laid out as a hierarchy where this process's cgroup lists these controllers: the runner can make a
    directory there, and no kernel answers its writes"""
    root = tempfile.mkdtemp(prefix="plugin-hostd-probe-cgroup.")
    own = os.path.join(root, (own_cgroup() or "/").lstrip("/"))
    os.makedirs(own, exist_ok=True)
    open(os.path.join(own, "cgroup.controllers"), "w").write(controllers + "\n")
    open(os.path.join(own, "cgroup.subtree_control"), "w").write("\n")
    return root


def limit_memory(doc):
    return next(l for l in doc["limits"]["applied"] if l["limit"] == "memory"), [
        u["code"] for u in doc["limits"]["unavailable"] if u["limit"] == "memory"]


def delegated_cgroup():
    """whether a run here gets its memory.max from the kernel; a machine that does not is the other arm"""
    r = subprocess.run([PROBE, "run", "--list-limits", CLAP, ID], capture_output=True, text=True)
    return r.returncode == 0 and any(l.startswith("memory\tcgroup\t") for l in r.stdout.splitlines())


def probe_cgroups_left():
    """the runner's cgroups this run's parent and own cgroup still hold"""
    own = "/sys/fs/cgroup" + (own_cgroup() or "")
    left = []
    for d in (own, os.path.dirname(own)):
        left += [e for e in os.listdir(d) if e.startswith("plugin-hostd-probe.")]
    return left


@test
def a_machine_with_no_cgroup_hierarchy_says_so_and_bounds_the_child_with_rlimit_data():
    code, doc, _, _, _ = run(extra=NO_CGROUP)
    valid(doc)
    check(code == 0 and doc["run"]["outcome"] == "probe.ok", "the run ends well: %s %s" % (code, doc["run"]["outcome"]))
    applied, why = limit_memory(doc)
    check(applied["by"] == "rlimit", "the limit falls back to RLIMIT_DATA: %s" % applied)
    check(why == ["probe.limit.cgroup-absent"], "the document says why: %s" % why)


@test
def a_machine_that_does_not_delegate_the_controller_says_so_and_bounds_the_child_with_rlimit_data():
    for controllers, arm in (("cpu pids", "the controller is not listed"),
                             ("cpu memory pids", "it is listed and its files cannot be written")):
        root = fake_cgroup_tree(controllers)
        try:
            code, doc, _, _, _ = run(extra=("--cgroup-root", root))
            valid(doc)
            check(code == 0, "%s: the run ends well: %s" % (arm, code))
            applied, why = limit_memory(doc)
            check(applied["by"] == "rlimit" and why == ["probe.limit.controller-not-delegated"], "%s: %s %s" % (arm, applied, why))
        finally:
            shutil.rmtree(root)


@test
def a_plugin_past_memory_max_is_a_recorded_outcome_with_the_limit_and_a_plugin_within_it_is_not():
    if not delegated_cgroup():
        raise Skip("this machine delegates no memory controller to this user")
    limit = 64 << 20
    code, doc, _, _, _ = run(extra=("--data-bytes", str(limit)), env={"PROBE_CHILD_HOG_MB": "256"})
    valid(doc)
    applied, why = limit_memory(doc)
    check(applied == {"limit": "memory", "value": limit, "unit": "bytes", "by": "cgroup"} and why == [], "the kernel's limit: %s %s" % (applied, why))
    check(code == 1 and doc["run"]["outcome"] == "probe.memory-limit" and not doc["run"]["complete"], "the outcome: %s %s" % (code, doc["run"]))
    ended = [s for s in doc["steps"] if s["outcome"] == "probe.memory-limit"]
    check(len(ended) == 1 and str(limit) in ended[0]["detail"], "the step names the limit: %s" % doc["steps"])
    check(probe_cgroups_left() == [], "the run left its cgroup behind: %s" % probe_cgroups_left())
    # the same plugin with room: the limit is what ended it, not the plugin
    code, doc, _, _, _ = run(extra=("--data-bytes", str(1 << 30)), env={"PROBE_CHILD_HOG_MB": "256"})
    valid(doc)
    check(code == 0 and doc["run"]["outcome"] == "probe.ok", "256 MiB within 1 GiB ends well: %s %s" % (code, doc["run"]["outcome"]))
    check(probe_cgroups_left() == [], "the run left its cgroup behind: %s" % probe_cgroups_left())


@test
def a_runner_alone_in_a_delegated_scope_gets_the_limit_and_goes_home_after():
    """systemd's delegated scope holds the runner alone: it steps into a leaf to turn the controller on, and steps back"""
    if subprocess.run(["systemd-run", "--user", "--scope", "-q", "-p", "Delegate=yes", "true"], capture_output=True).returncode != 0:
        raise Skip("no user manager to make a delegated scope")
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-scope.")
    out = os.path.join(work, "doc.json")
    try:
        env = dict(os.environ, PROBE_CHILD_HOG_MB="256")
        r = subprocess.run(["systemd-run", "--user", "--scope", "-q", "-p", "Delegate=yes", "--setenv=PROBE_CHILD_HOG_MB=256",
                            PROBE, "run", "--child", CHILD, "--rates", "48000", "--wall-s", "10",
                            "--data-bytes", str(64 << 20), "--out", out, CLAP, ID], capture_output=True, text=True, env=env)
        doc = json.load(open(out))
        valid(doc)
        applied, _ = limit_memory(doc)
        check(applied["by"] == "cgroup" and doc["run"]["outcome"] == "probe.memory-limit", "%s %s %s" % (applied, doc["run"]["outcome"], r.stderr))
    finally:
        shutil.rmtree(work)


@test
def a_point_carries_the_footprint_taken_at_its_own_rate_and_a_rate_with_none_says_why():
    code, doc, _, _, _ = run(rates="48000,96000", env={"PROBE_CHILD_MEMORY": "1", "PROBE_CHILD_NO_MEMORY_RATE": "96000"})
    valid(doc)
    at = {p["rate"]: p.get("memory") for p in doc["grid"]}
    check(at[48000] == {"afterInstantiateKb": 480, "afterActivateKb": 960, "atRestKb": 1200, "secondInstanceKb": 240}, "48000: %s" % at[48000])
    check(at[96000]["unmeasuredReason"] == "probe-failed" and "atRestKb" not in at[96000], "96000 says why: %s" % at[96000])
    code, doc, _, _, _ = run(rates="48000")
    check("memory" not in doc["grid"][0], "a child that took none gives none: %s" % doc["grid"][0])


@test
def every_limit_the_set_asks_for_is_applied_or_listed_unavailable():
    code, doc, _, _, _ = run(extra=NO_CGROUP)
    valid(doc)
    applied = {l["limit"]: l for l in doc["limits"]["applied"]}
    for name, by in (("wall-clock", "supervisor"), ("cpu-time", "rlimit"), ("memory", "rlimit"), ("files", "rlimit"),
                     ("file-size", "rlimit"), ("core-dump", "rlimit"), ("rt-priority", "rlimit"), ("no-new-privs", "prctl")):
        check(name in applied and applied[name]["by"] == by, "%s is applied by %s: %s" % (name, by, sorted(applied)))
    check({u["limit"]: u["code"] for u in doc["limits"]["unavailable"]} ==
          {"tasks": "probe.limit.not-implemented", "memory": "probe.limit.cgroup-absent"},
          "tasks and the cgroup of memory are listed unavailable: %s" % doc["limits"]["unavailable"])


@test
def a_limit_that_was_required_and_is_not_applied_refuses_the_run_and_writes_no_document():
    code, doc, _, _, err = run(extra=("--require", "tasks"))
    check(code == 2, "exit status %d, a required limit that is unavailable is 2" % code)
    check(doc is None, "a document was written")
    code, doc, _, _, _ = run(extra=("--require", "memory"))
    check(code == 0 and doc is not None, "a required limit that is applied runs: %d" % code)


@test
def a_plugin_file_that_does_not_exist_is_3_and_has_no_document():
    p = subprocess.run([PROBE, "run", "--child", CHILD, "/nonexistent/none.clap"], capture_output=True, text=True)
    check(p.returncode == 3 and p.stdout == "", "exit %d, stdout %r" % (p.returncode, p.stdout))


@test
def the_limits_reach_the_child():
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-limits.")
    report = os.path.join(work, "limits.json")
    cpus = sorted(os.sched_getaffinity(0))[:1]
    code, doc, _, _, _ = run(extra=("--file-bytes", "4096", "--files", "64", "--cpu-s", "100", "--data-bytes", str(1 << 32),
                                    "--cpus", str(cpus[0])) + NO_CGROUP, env={"PROBE_CHILD_LIMITS": report})
    valid(doc)
    seen = json.load(open(report))
    rtprio = next(l["value"] for l in doc["limits"]["applied"] if l["limit"] == "rt-priority")
    want = {"fsize": 4096, "nofile": 64, "cpu": 100, "data": 1 << 32, "core": 0, "rtprio": rtprio, "no_new_privs": 1,
            "pdeathsig": signal.SIGKILL, "own_group": True, "cpus": 1}
    check({k: seen.get(k) for k in want} == want, "the child's own limits are %s, wanted %s" % (seen, want))
    check(doc["machine"]["pinnedCpus"] == str(cpus[0]), "pinnedCpus %s" % doc["machine"]["pinnedCpus"])


@test
def the_child_runs_confined_as_a_daemon_worker_does():
    """a qualification verdict describes the plugin as the console hosts it, so the probe's child runs under the
    confinement a daemon worker runs under (proc_confine): no_new_privs, a seccomp filter, and no descriptor of the
    runner's past stdin, stdout, stderr and the step records on 3 (the plugin-hostd issue of the probe's sandbox)"""
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-confine.")
    report = os.path.join(work, "confinement")
    code, doc, _, _, _ = run(env={"PROBE_CHILD_CONFINEMENT": report})
    check(code == 0, "exit status %d" % code)
    lines = open(report).read().splitlines()
    status = dict(l.split(":", 1) for l in lines if ":" in l and not l.startswith("fd "))
    check(status.get("NoNewPrivs", "").strip() == "1", "the child cannot gain a privilege: %s" % status)
    check(status.get("Seccomp", "").strip() == "2", "the child runs under a seccomp filter: %s" % status)
    fds = {int(l.split()[1]): (l.split(" ", 2) + [""])[2] for l in lines if l.startswith("fd ")}
    check(set(fds) <= {0, 1, 2, 3}, "the child holds stdin, stdout, stderr and the step records only: %s" % fds)


@test
def a_child_gets_its_users_home_when_the_caller_gives_none():
    """plugin-hostd#414: a unit with no User= starts the daemon, and so the probe, with no HOME, and Surge XT's scan dies
    on SIGSEGV without one, so its add answered that the scan wrote no panel. The probe's child gets the home of its
    user (its passwd entry) when HOME is unset or empty; a HOME the caller gives is passed on as it is"""
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-home.")
    scan = os.path.join(ROOT, "tests", "fixtures", "fields", "clap-panel-scan.json")
    child = os.path.join(work, "scan-json-home")
    with open(child, "w") as f:
        f.write("#!/bin/sh\n[ \"$1\" = --json ] && [ \"$HOME\" = \"$WANT_HOME\" ] || exit 9\ncat '%s'\n" % scan)
    os.chmod(child, 0o700)
    target = "clap:controls.clap#org.freemixer.plugin-qualify.fixture.controls"
    home = pwd.getpwuid(os.getuid()).pw_dir
    for given, want in ((None, home), ("", home), ("/elsewhere", "/elsewhere")):
        env = {k: v for k, v in os.environ.items() if k != "HOME"}
        env["WANT_HOME"] = want
        if given is not None:
            env["HOME"] = given
        p = subprocess.run([PROBE, "panel", "--child", child, target], capture_output=True, text=True, timeout=60, env=env)
        check(p.returncode == 0 and "panel" in json.loads(p.stdout or "{}"),
              "a caller whose HOME is %r gives the child HOME=%s (exit %d: %s)" % (given, want, p.returncode, p.stderr.strip()))
    shutil.rmtree(work)


@test
def the_notes_an_instrument_holds_reach_the_clap_child():
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-argv.")
    seen = os.path.join(work, "argv")
    code, doc, _, _, _ = run(extra=("--probe-notes", "32", "--hold", "8"), env={"PROBE_CHILD_ARGV": seen})
    check(code == 0, "exit status %d" % code)
    args = open(seen).read().split("\n")
    check(args[args.index("--probe-notes") + 1] == "32" if "--probe-notes" in args else False, "--probe-notes 32 reached the child: %s" % args)
    check(args[args.index("--hold") + 1] == "8" if "--hold" in args else False, "--hold 8 reached the child: %s" % args)
    code, doc, _, _, _ = run(env={"PROBE_CHILD_ARGV": seen})
    args = open(seen).read().split("\n")
    check("--probe-notes" not in args and "--hold" not in args, "no count is given when none was asked for: %s" % args)
    for bad in ("0", "-3", "many"):
        p = subprocess.run([PROBE, "run", "--child", CHILD, "--probe-notes", bad, CLAP], capture_output=True, text=True)
        check(p.returncode == 2 and p.stdout == "", "--probe-notes %s is refused with no document: exit %d" % (bad, p.returncode))


@test
def every_point_carries_the_cost_timed_at_its_own_rate():
    rates = floor_rates()
    code, doc, _, _, _ = run(rates=None)
    check(code == 0, "exit status %d" % code)
    valid(doc)
    check([g["rate"] for g in doc["grid"]] == rates, "a point per rate of omx-contract's floor %s: %s" % (rates, doc["grid"]))
    for g in doc["grid"]:
        c = g.get("cost", {})
        want = {"unit": "nsPerSample", "median": g["rate"] / 1000, "percentile": {"p": 95, "value": g["rate"] / 1000 + 1},
                "min": g["rate"] / 1000 - 1, "max": g["rate"] / 1000 + 4, "blocks": 256, "warmupBlocks": 64}
        check(c == want, "the point at %d carries the figures timed at %d, and no voices for an effect: %s" % (g["rate"], g["rate"], c))


@test
def a_cost_percentile_other_than_95_is_refused_naming_the_value_and_95_is_read_as_before():
    code, doc, _, _, err = run(env={"PROBE_CHILD_PERCENTILE": "99"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check(all("cost" not in g for g in doc["grid"]), "no point carries a cost read from a 99th percentile: %s" % doc["grid"])
    steps = [s for s in doc["steps"] if s["step"] == "cost"]
    check(len(steps) == 1 and steps[0]["outcome"] == "probe.child-protocol" and "99" in steps[0].get("detail", ""),
          "one cost step, coded child-protocol, naming 99: %s" % doc["steps"])
    check(doc["run"]["outcome"] == "probe.child-protocol", "the run says so: %s" % doc["run"])
    code, doc, _, _, err = run(env={"PROBE_CHILD_PERCENTILE": "95"})
    check(all(g["cost"]["percentile"]["p"] == 95 for g in doc["grid"]) and doc["run"]["outcome"] == "probe.ok",
          "the 95th is read: %s" % doc["grid"])


@test
def a_latency_taken_from_a_note_says_so_and_whether_the_note_was_heard():
    rates = floor_rates()
    silent = rates[-1]
    code, doc, _, _, _ = run(rates=None, env={"PROBE_CHILD_INSTRUMENT": "1", "PROBE_CHILD_SILENT_RATE": str(silent)})
    valid(doc)
    for g in doc["grid"]:
        want = {"declaredFrames": 0, "measuredFrames": 1, "method": "note-onset", "heard": g["rate"] != silent}
        check(g["latency"] == want, "the point at %d: %s, wanted %s" % (g["rate"], g["latency"], want))
    code, doc, _, _, _ = run()
    check(doc["grid"][0]["latency"] == {"declaredFrames": 0, "measuredFrames": 0, "method": "impulse-onset"},
          "an effect's latency is an impulse's: %s" % doc["grid"][0]["latency"])

@test
def an_instrument_point_carries_the_notes_it_held_and_an_untimed_rate_has_no_cost():
    rates = floor_rates()
    untimed = rates[1]
    code, doc, _, _, _ = run(rates=None, extra=("--probe-notes", "32"),
                             env={"PROBE_CHILD_INSTRUMENT": "1", "PROBE_CHILD_UNMEASURED_RATE": str(untimed)})
    check(code == 0, "exit status %d" % code)
    valid(doc)
    check(doc["formatVersion"] == "2.1", "formatVersion %s" % doc["formatVersion"])
    check([g["rate"] for g in doc["grid"]] == rates, "a point per rate %s: %s" % (rates, [g["rate"] for g in doc["grid"]]))
    for g in doc["grid"]:
        if g["rate"] == untimed:
            check("cost" not in g, "the rate the child did not time has no cost, not a neighbour's: %s" % g)
            continue
        c = g.get("cost", {})
        check(c.get("median") == g["rate"] / 1000, "the point at %d carries its own median: %s" % (g["rate"], c))
        check(c.get("voices") == {"held": 32, "basis": "probe"}, "the point at %d carries the notes held: %s" % (g["rate"], c))
    code, doc, _, _, _ = run(env={"PROBE_CHILD_INSTRUMENT": "1"})
    valid(doc)
    check(all("cost" not in g for g in doc["grid"]), "an instrument with no count to hold has no cost: %s" % doc["grid"])
    code, doc, _, _, _ = run(extra=("--hold", "8"), env={"PROBE_CHILD_INSTRUMENT": "1"})
    valid(doc)
    check(doc["grid"][0]["cost"]["voices"] == {"held": 8, "basis": "probe"}, "--hold 8 is the count held: %s" % doc["grid"][0])
    check(all("voiceCurve" not in g.get("cost", {}) for g in doc["grid"]), "a child that times one count gives no curve: %s" % doc["grid"])
    # plugin-qualification#203: the cost at each count held, carried into each point; an entry that is not a count and its
    # two figures is left out
    code, doc, _, _, _ = run(rates=None, extra=("--probe-notes", "32"),
                             env={"PROBE_CHILD_INSTRUMENT": "1", "PROBE_CHILD_VOICE_CURVE": "1", "PROBE_CHILD_UNMEASURED_RATE": str(untimed)})
    check(code == 0, "exit status %d" % code)
    valid(doc)
    for g in doc["grid"]:
        if g["rate"] == untimed:
            check("cost" not in g, "the rate the child did not time has no curve either: %s" % g)
            continue
        ns = g["rate"] / 1000
        want = [{"held": k, "median": ns + k, "percentile": {"p": 95, "value": ns + k + 1}} for k in (1, 8, 16, 32)]
        check(g["cost"].get("voiceCurve") == want, "the point at %d carries the cost at 1, 8, 16 and 32 notes: %s" % (g["rate"], g["cost"].get("voiceCurve")))

# ---------------------------------------------------------------- LV2: the runner drives lv2_measure's passes

LV2_CHILD = os.path.abspath(os.environ.get("PROBE_LV2_CHILD", os.path.join(ROOT, "tests", "lv2-probe-child")))
LV2_BUNDLES = os.path.abspath(os.environ.get("LV2_FIXTURE_DIR", os.path.join(ROOT, "tests")))
LV2_STRESS = "urn:plugin-hostd:test:stress"
REAL_LV2_MEASURE = "/usr/libexec/plugin-qualify/lv2_measure"


def run_lv2(fault=None, uri=LV2_STRESS, child=LV2_CHILD, wall=5, timeout=30, rates="48000,96000", env=None, bundles=LV2_BUNDLES):
    """the runner over the LV2 stress fixture with the fake lv2_measure (or the real one)"""
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-lv2.")
    out = os.path.join(work, "probe.json")
    pidfile = os.path.join(work, "forkpid")
    e = dict(os.environ, STRESS_FORK_PIDFILE=pidfile, LV2_PATH=bundles, **(env or {}))
    if fault:
        e["STRESS_FAULT"] = fault
    else:
        e.pop("STRESS_FAULT", None)
    cmd = [PROBE, "run", "--child", child, "--rates", rates, "--quantum", "256", "--wall-s", str(wall), "--grace-ms", "200",
           "--log", os.path.join(work, "child.log"), "--out", out, "lv2:" + uri]
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, env=e, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_leftover(pidfile)
        raise AssertionError("the runner did not return within %d s" % timeout)
    took = time.monotonic() - start
    doc = json.load(open(out)) if os.path.exists(out) else None
    return p.returncode, doc, took, pidfile, p.stderr


@test
def an_lv2_plugin_is_pinned_then_measured_at_the_highest_rate():
    code, doc, _, _, err = run_lv2()
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check(code == 0 and doc["run"]["complete"] and doc["run"]["outcome"] == "probe.ok", "exit %d run %s" % (code, doc["run"]))
    check(doc["plugin"]["format"] == "lv2" and doc["plugin"]["id"] == LV2_STRESS, "plugin %s" % doc["plugin"])
    files = {f["path"] for f in doc["binary"]["files"]}
    check({"manifest.ttl", "plugin-hostd-fixture.so"} <= files, "the bundle's files are pinned: %s" % files)
    check(doc["binary"]["path"] == "plugin-hostd-fixture.so", "binary is the library: %s" % doc["binary"]["path"])
    check([s["step"] for s in doc["steps"]][:1] == ["hash"] and "rt-safety" in [s["step"] for s in doc["steps"]],
          "steps %s" % [s["step"] for s in doc["steps"]])
    check([(g["rate"], g["quantum"]) for g in doc["grid"]] == [(96000, 256)], "one point, the highest rate: %s" % doc["grid"])
    rt = doc["grid"][0]["rtSafety"]
    check(rt["blocks"] > 0 and "allocations" in rt and "locks" in rt and "syscalls" in rt, "rtSafety %s" % rt)
    check(doc["run"]["tools"].get("interposer") == "rt_interpose.so" and rt["interposer"],
          "measured under the interposer beside the child: %s %s" % (doc["run"]["tools"], rt))
    b = doc["behaviour"]
    check(b["lifecycle"]["cycles"] == b["lifecycle"]["instantiated"] > 0 and b["lifecycle"]["failed"] == 0, "lifecycle %s" % b)
    check("threads" in b and "required" in b["features"], "threads and features %s" % b)


@test
def an_lv2_point_carries_the_note_sweep_and_what_run_did_while_the_notes_played():
    code, doc, _, _, err = run_lv2(env={"PROBE_CHILD_NOTE_ALLOCATIONS": "7"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    ns = doc["grid"][0].get("noteSweep")
    check(ns == {"applicable": True, "dialect": "midi", "allocations": 7, "locks": 0, "syscalls": 0}, "noteSweep %s" % ns)
    code, doc, _, _, _ = run_lv2()
    valid(doc)
    check(doc["grid"][0].get("noteSweep") == {"applicable": False}, "an effect's sweep does not apply: %s" % doc["grid"][0])


@test
def an_lv2_point_carries_the_latency_and_cost_the_child_took():
    code, doc, _, _, err = run_lv2(env={"PROBE_CHILD_LATENCY": "480,483"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    point = doc["grid"][0]
    check(point["latency"] == {"declaredFrames": 480, "measuredFrames": 483, "method": "impulse-onset"}, "latency %s" % point)
    check(point["cost"]["median"] == 1.5 and point["cost"]["percentile"] == {"p": 95, "value": 2.5} and point["cost"]["blocks"] == 512
          and point["cost"]["warmupBlocks"] == 64, "cost %s" % point.get("cost"))
    steps = {s["step"]: s for s in doc["steps"]}
    check(steps["latency"]["outcome"] == "probe.ok" and steps["cost"]["outcome"] == "probe.ok", "steps %s" % doc["steps"])


@test
def an_lv2_latency_the_child_could_not_take_is_a_step_with_its_hosting_code_and_no_figure():
    code, doc, _, _, err = run_lv2(env={"PROBE_CHILD_LATENCY": "silent"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check(doc["run"]["outcome"] == "probe.ok" and doc["run"]["complete"], "the run still ends well: %s" % doc["run"])
    check("latency" not in doc["grid"][0] and "cost" in doc["grid"][0], "no guessed latency: %s" % doc["grid"][0])
    step = [s for s in doc["steps"] if s["step"] == "latency"][0]
    check(step["outcome"] == "probe.not-attempted" and step["hostingCode"] == "hosting.latency.unmeasured"
          and step["detail"].startswith("silent-output: "), "step %s" % step)


@test
def an_lv2_instrument_whose_note_did_not_sound_keeps_the_latency_it_declares():
    code, doc, _, _, err = run_lv2(env={"PROBE_CHILD_LATENCY": "silent-note,64"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    point = doc["grid"][0]
    check(point.get("latency") == {"declaredFrames": 64, "method": "declared-port"},
          "the declared figure, and no measured one: %s" % point)
    step = [s for s in doc["steps"] if s["step"] == "latency"][0]
    check(step["outcome"] == "probe.not-attempted" and step["detail"].startswith("silent-output: "),
          "the step still says the note was not heard: %s" % step)


@test
def an_lv2_child_that_prints_no_latency_or_cost_map_is_a_child_protocol_step_each():
    code, doc, _, _, err = run_lv2(env={"PROBE_CHILD_NO_FIGURES": "1"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    steps = {s["step"]: s for s in doc["steps"]}
    check(steps.get("latency", {}).get("outcome") == "probe.child-protocol"
          and steps.get("cost", {}).get("outcome") == "probe.child-protocol",
          "a missing map is a refusal, not silence: %s" % doc["steps"])


@test
def the_real_lv2_measure_latency_and_cost_reach_the_grid():
    build = pq("the_real_lv2_measure_latency_and_cost_reach_the_grid")
    if not build:
        return
    for kind, want in (("declared", {"declaredFrames": 960, "measuredFrames": 960}), ("undeclared", {"declaredFrames": 0, "measuredFrames": 883}),
                       ("misdeclared", {"declaredFrames": 128, "measuredFrames": 883})):
        code, doc, _, _, err = run_lv2(uri="urn:plugin-qualify:fixture:lv2-latency-" + kind, child=os.path.join(build, "lv2_measure"),
                                       wall=120, timeout=300, bundles=os.path.join(build, "fixtures", "lv2"))
        check(doc is not None, "%s: no document: exit %d %s" % (kind, code, err))
        valid(doc)
        point = doc["grid"][0]
        check(point["rate"] == 96000 and {k: point["latency"][k] for k in want} == want, "%s: %s" % (kind, point))
        check(point["cost"]["median"] > 0 and point["cost"]["blocks"] == 512, "%s cost %s" % (kind, point))
    code, doc, _, _, err = run_lv2(uri="urn:plugin-qualify:fixture:lv2-latency-mute", child=os.path.join(build, "lv2_measure"),
                                   wall=120, timeout=300, bundles=os.path.join(build, "fixtures", "lv2"))
    valid(doc)
    check("latency" not in doc["grid"][0], "a mute has no measured latency: %s" % doc["grid"][0])
    check(any(s["step"] == "latency" and s.get("hostingCode") == "hosting.latency.unmeasured" for s in doc["steps"]), "steps %s" % doc["steps"])


@test
def a_clap_point_carries_the_note_sweep_counts():
    code, doc, _, _, _ = run(extra=("--probe-notes", "4"), env={"PROBE_CHILD_INSTRUMENT": "1", "PROBE_CHILD_NOTE_ALLOCATIONS": "3"})
    valid(doc)
    ns = doc["grid"][0].get("noteSweep")
    check(ns == {"applicable": True, "dialect": "clap", "allocations": 3, "locks": 0, "syscalls": 0}, "noteSweep %s" % ns)

def child_alone(interposer=None):
    """a copy of the fake CLAP child in a directory of its own, with no interposer beside it, or with `interposer`
    (the bytes of a file named rt_interpose.so) beside it"""
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-alone.")
    child = os.path.join(work, "probe-child")
    with open(CHILD, "rb") as src, open(child, "wb") as dst:
        dst.write(src.read())
    os.chmod(child, 0o755)
    if interposer is not None:
        open(os.path.join(work, "rt_interpose.so"), "wb").write(interposer)
    return work, child


def step(doc, name):
    return next((s for s in doc["steps"] if s["step"] == name), None)


@test
def a_clap_child_runs_under_the_interposer_beside_it():
    code, doc, _, _, err = run(rates=None, extra=("--probe-notes", "4"),
                               env={"PROBE_CHILD_ALLOCATIONS": "5", "PROBE_CHILD_INSTRUMENT": "1", "PROBE_CHILD_NOTE_ALLOCATIONS": "3",
                                    "PROBE_CHILD_NO_RECORDS": "1"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check(doc["run"]["tools"].get("interposer") == "rt_interpose.so", "the run names the interposer: %s" % doc["run"]["tools"])
    rt = doc["grid"][0].get("rtSafety", {})
    check(rt.get("interposer") is True and rt.get("allocations") == 5 and rt.get("locks") == 0 and rt.get("syscalls") == 0,
          "the first point carries the counts taken under the interposer: %s" % rt)
    ns = doc["grid"][0].get("noteSweep")
    check(ns == {"applicable": True, "dialect": "clap", "allocations": 3, "locks": 0, "syscalls": 0}, "noteSweep %s" % ns)
    for name in ("rt-safety", "note-sweep"):
        s = step(doc, name)
        check(s.get("outcome") is not None and s["outcome"] == "probe.ok", "the %s step: %s" % (name, s))


@test
def the_rt_safety_arm_carries_the_plugins_own_threads_and_what_other_threads_did():
    """D20: the arm counts the audio thread and the other threads apart, and the threads the plugin started; the
    document carries both figures and validates, for a CLAP child and an LV2 one (plugin-hostd#63)"""
    code, doc, _, _, err = run(env={"PROBE_CHILD_ALLOCATIONS": "0", "PROBE_CHILD_OWN_THREADS": "2", "PROBE_CHILD_OTHER_ALLOCATIONS": "5"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    rt = doc["grid"][0]["rtSafety"]
    check(rt.get("allocations") == 0 and rt.get("ownThreads") == 2
          and rt.get("otherThreads") == {"allocations": 5, "locks": 1, "syscalls": 2},
          "the CLAP child's own threads and other-thread figures reach the document: %s" % rt)
    code, doc, _, _, err = run_lv2(env={"PROBE_CHILD_OWN_THREADS": "1"})
    check(doc is not None, "no LV2 document: exit %d %s" % (code, err))
    valid(doc)
    rt = doc["grid"][0]["rtSafety"]
    check(rt.get("ownThreads") == 3 and rt.get("otherThreads") == {"allocations": 7, "locks": 1, "syscalls": 2},
          "the LV2 child's own threads and other-thread figures reach the document: %s" % rt)


@test
def a_bare_clap_child_is_found_on_path_and_runs_under_the_interposer_beside_it():
    code, doc, _, _, err = run(child=os.path.basename(CHILD), env={"PATH": os.path.dirname(CHILD) + ":" + os.environ.get("PATH", ""),
                                                                   "PROBE_CHILD_ALLOCATIONS": "2"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    check(doc["run"]["tools"].get("interposer") == "rt_interpose.so" and doc["grid"][0]["rtSafety"].get("allocations") == 2,
          "the child named by PATH counts under the interposer beside it: %s %s" % (doc["run"]["tools"], doc["grid"][0]))


@test
def a_clap_child_with_no_interposer_beside_it_is_unmeasured_and_says_why():
    work, child = child_alone()
    code, doc, _, _, err = run(child=child, extra=("--probe-notes", "4"),
                               env={"PROBE_CHILD_INSTRUMENT": "1", "PROBE_CHILD_NOTE_ALLOCATIONS": "3", "PROBE_CHILD_NO_RECORDS": "1"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check("interposer" not in doc["run"]["tools"], "no interposer is named: %s" % doc["run"]["tools"])
    check(doc["grid"][0].get("rtSafety") == {"interposer": False}, "no counts without the interposer: %s" % doc["grid"][0])
    check(doc["grid"][0].get("noteSweep") == {"applicable": True, "dialect": "clap"},
          "a note sweep the interposer did not count carries no counts, whatever the child printed: %s" % doc["grid"][0].get("noteSweep"))
    rt, ns = step(doc, "rt-safety"), step(doc, "note-sweep")
    why = "no rt_interpose.so beside the child in %s" % work
    check(rt is not None and rt["outcome"] == "probe.not-attempted" and rt.get("detail") == why, "the rt-safety step says why: %s" % rt)
    check(ns is not None and ns["outcome"] == "probe.not-attempted" and why in ns.get("detail", ""), "the note-sweep step says why: %s" % ns)


def child_env(path):
    return dict(l.split("=", 1) for l in open(path).read().split("\n") if "=" in l)


@test
def a_preload_the_runner_had_is_dropped_for_the_measurement_and_recorded():
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-env.")
    seen = os.path.join(work, "env")
    stub = os.path.join(os.path.dirname(CHILD), "rt_interpose.so")
    # a library the runner itself was started under, which is no interposer of the measurement
    foreign = CLAP
    code, doc, _, _, err = run(env={"LD_PRELOAD": foreign, "PROBE_CHILD_ENV": seen, "PROBE_CHILD_NO_RECORDS": "1"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check(child_env(seen).get("LD_PRELOAD") == stub, "the measured child gets only the interposer: %s" % child_env(seen).get("LD_PRELOAD"))
    check(doc["run"]["tools"].get("droppedPreload") == foreign, "the run records the preload it dropped: %s" % doc["run"]["tools"])
    rt = step(doc, "rt-safety")
    check(rt is not None and rt["outcome"] == "probe.ok" and ("dropped LD_PRELOAD=%s for the measurement" % foreign) in rt.get("detail", ""),
          "the rt-safety step says what was dropped: %s" % rt)
    # with no interposer beside the child, the foreign preload is dropped all the same
    _, alone = child_alone()
    code, doc, _, _, err = run(child=alone, env={"LD_PRELOAD": foreign, "PROBE_CHILD_ENV": seen, "PROBE_CHILD_NO_RECORDS": "1"})
    check("LD_PRELOAD" not in child_env(seen), "a child with no interposer beside it gets no preload: %s" % child_env(seen).get("LD_PRELOAD"))
    check(doc["run"]["tools"].get("droppedPreload") == foreign and "dropped LD_PRELOAD" in step(doc, "rt-safety").get("detail", ""),
          "and the record says so: %s %s" % (doc["run"]["tools"], step(doc, "rt-safety")))
    # the interposer itself, already preloaded (as plugin-qualify starts the runner), is not dropped
    code, doc, _, _, err = run(env={"LD_PRELOAD": stub, "PROBE_CHILD_ENV": seen, "PROBE_CHILD_NO_RECORDS": "1"})
    check(child_env(seen).get("LD_PRELOAD") == stub and "droppedPreload" not in doc["run"]["tools"],
          "the interposer the child gets is not called dropped: %s" % doc["run"]["tools"])
    code, doc, _, _, err = run_lv2(env={"LD_PRELOAD": foreign})
    valid(doc)
    check(doc["run"]["tools"].get("droppedPreload") == foreign and "dropped LD_PRELOAD" in step(doc, "rt-safety").get("detail", ""),
          "an LV2 measurement records it too: %s %s" % (doc["run"]["tools"], step(doc, "rt-safety")))


@test
def an_interposer_that_does_not_load_is_not_named_and_the_record_says_so():
    work, child = child_alone(interposer=b"not a library\n")
    code, doc, _, _, err = run(child=child, env={"PROBE_CHILD_NO_RECORDS": "1"})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check("interposer" not in doc["run"]["tools"], "an interposer that did not load is not named: %s" % doc["run"]["tools"])
    check(doc["grid"][0].get("rtSafety") == {"interposer": False}, "no counts: %s" % doc["grid"][0])
    rt = step(doc, "rt-safety")
    want = "%s/rt_interpose.so was preloaded and the child says no interposer was loaded" % work
    check(rt is not None and rt["outcome"] == "probe.not-attempted" and rt.get("detail") == want, "the rt-safety step: %s" % rt)


@test
def an_lv2_crash_keeps_the_pin_and_names_the_signal():
    code, doc, _, _, err = run_lv2("crash")
    check(doc is not None, "no document after a crash: %s" % err)
    valid(doc)
    check(code == 1, "exit status %d, a crash is 1" % code)
    steps = doc["steps"]
    check(steps[0]["step"] == "hash" and steps[0]["outcome"] == "probe.ok", "the pin pass before the crash is kept: %s" % steps)
    check(steps[-1]["outcome"] == "probe.crashed" and steps[-1]["signal"] == "SIGABRT", "the step it died in: %s" % steps[-1])
    check(doc["run"]["outcome"] == "probe.crashed" and not doc["run"]["complete"], "the run: %s" % doc["run"])
    check(doc["crash"]["signal"] == "SIGABRT", "the crash block names the signal")


@test
def an_lv2_plugin_that_hangs_ends_at_the_wall_clock():
    code, doc, took, _, _ = run_lv2("hang", wall=2, timeout=20)
    check(code == 1, "exit status %d" % code)
    valid(doc)
    check(doc["run"]["outcome"] == "probe.timeout", "outcome %s" % doc["run"]["outcome"])
    check(took < 2 + 0.2 + 1.5, "ended in %.1f s, the deadline and the grace being 2.2 s" % took)


@test
def a_process_an_lv2_plugin_left_in_its_own_session_is_gone_after_the_run():
    code, doc, _, pidfile, _ = run_lv2("fork")
    try:
        check(os.path.exists(pidfile), "the stress plugin did not leave its process")
        pid = int(open(pidfile).read())
        time.sleep(0.2)
        check(not os.path.exists("/proc/%d" % pid), "pid %d, the plugin's own-session process, is still alive" % pid)
        valid(doc)
        check("left behind were killed" in " ".join(s.get("detail", "") for s in doc["steps"]), "the document says it killed a leftover")
    finally:
        kill_leftover(pidfile)


@test
def an_lv2_plugin_no_bundle_holds_is_3_and_has_no_document():
    code, doc, _, _, _ = run_lv2(uri="urn:plugin-hostd:test:nowhere")
    check(code == 3 and doc is None, "exit %d, document %s" % (code, doc is not None))


@test
def an_lv2_plugin_of_which_nothing_is_pinned_is_refused_by_code_with_no_document():
    code, doc, _, _, err = run_lv2(uri=LV2_STRESS + "-unpinnable")
    check(code == 2 and doc is None, "exit %d, document %s" % (code, doc is not None))
    check("lv2:%s-unpinnable: probe.unpinnable: " % LV2_STRESS in err, "the refusal names its code: %r" % err)


@test
def the_real_lv2_measure_is_translated_when_it_is_installed():
    if not os.access(REAL_LV2_MEASURE, os.X_OK):
        print("skip the_real_lv2_measure_is_translated_when_it_is_installed: %s is not installed" % REAL_LV2_MEASURE)
        return
    code, doc, _, _, err = run_lv2(uri="urn:plugin-hostd:test:gain", child=REAL_LV2_MEASURE, wall=60, timeout=120)
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check(doc["run"]["outcome"] == "probe.ok", "the gain fixture measures: %s %s" % (doc["run"], doc["steps"]))
    check(doc["binary"]["layout"]["scheme"] == "omx-layout/1", "the real child's layout pin is kept: %s" % doc["binary"])
    check(doc["grid"][0]["rtSafety"]["blocks"] > 0, "rtSafety %s" % doc["grid"])
    if os.path.exists(os.path.join(os.path.dirname(REAL_LV2_MEASURE), "rt_interpose.so")):
        check(doc["run"]["tools"].get("interposer") == "rt_interpose.so" and doc["grid"][0]["rtSafety"]["interposer"],
              "the measurement ran under plugin-qualify's interposer: %s %s" % (doc["run"]["tools"], doc["grid"][0]["rtSafety"]))


# ---------------------------------------------------------------- plugin-qualify's own prober and fixtures

PQ_BUILD = os.environ.get("PLUGIN_QUALIFY_BUILD")


def pq(what):
    """a file of the plugin-qualify build, or None (the test says it skipped) when no build is named"""
    if not PQ_BUILD:
        print("skip %s: PLUGIN_QUALIFY_BUILD names no plugin-qualify native/build" % what)
        return None
    return os.path.abspath(PQ_BUILD)


def run_pq_clap(build, plugin, extra=()):
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-pq.")
    out = os.path.join(work, "probe.json")
    p = subprocess.run([PROBE, "run", "--child", os.path.join(build, "clap-qualify"), "--quantum", "512", "--wall-s", "300",
                        "--out", out, *extra, os.path.join(build, "fixtures", plugin)], capture_output=True, text=True, timeout=600)
    return p.returncode, json.load(open(out)) if os.path.exists(out) else None, p.stderr


@test
def the_real_prober_times_an_instrument_holding_the_probe_notes_at_every_floor_rate():
    build = pq("the_real_prober_times_an_instrument_holding_the_probe_notes_at_every_floor_rate")
    if not build:
        return
    rates = floor_rates()
    code, doc, err = run_pq_clap(build, "synth.clap", ("--probe-notes", "32"))
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check([g["rate"] for g in doc["grid"]] == rates, "a point per floor rate %s: %s" % (rates, [g["rate"] for g in doc["grid"]]))
    for g in doc["grid"]:
        c = g.get("cost", {})
        check(c.get("voices") == {"held": 32, "basis": "probe"} and c.get("median", 0) > 0 and c.get("blocks", 0) > 0,
              "the point at %d carries the cost it was timed at, 32 notes held: %s" % (g["rate"], c))
        check(g["latency"].get("method") == "note-onset" and g["latency"].get("heard") is True,
              "the point at %d: a latency from a note that sounded: %s" % (g["rate"], g["latency"]))
    code, doc, err = run_pq_clap(build, "synth.clap")
    valid(doc)
    check(all("cost" not in g for g in doc["grid"]), "with no count to hold, no rate has a cost: %s" % doc["grid"])
    code, doc, err = run_pq_clap(build, "synth-voices.clap", ("--probe-notes", "32"))
    valid(doc)
    for g in doc["grid"]:
        v = g.get("cost", {}).get("voices", {})
        check(v.get("basis") == "declared" and v.get("held") == v.get("capacity"),
              "an instrument declaring its voices holds that many at %d: %s" % (g["rate"], v))


@test
def the_real_prober_counts_under_the_interposer_beside_it_at_every_floor_rate():
    build = pq("the_real_prober_counts_under_the_interposer_beside_it_at_every_floor_rate")
    if not build:
        return
    rates = floor_rates()
    seen = {}
    for plugin, extra in (("rt-safe.clap", ()), ("rt-unsafe.clap", ()), ("synth.clap", ("--probe-notes", "32")),
                          ("synth-alloc.clap", ("--probe-notes", "32"))):
        code, doc, err = run_pq_clap(build, plugin, extra)
        check(doc is not None, "%s: no document: exit %d %s" % (plugin, code, err))
        valid(doc)
        check([g["rate"] for g in doc["grid"]] == rates, "%s: a point per floor rate %s: %s" % (plugin, rates, [g["rate"] for g in doc["grid"]]))
        check(doc["run"]["tools"].get("interposer") == "rt_interpose.so", "%s: the run names the interposer: %s" % (plugin, doc["run"]["tools"]))
        rt = doc["grid"][0].get("rtSafety", {})
        check(rt.get("interposer") is True and rt.get("blocks", 0) > 0 and "allocations" in rt, "%s: rtSafety %s" % (plugin, rt))
        check(step(doc, "rt-safety")["outcome"] == "probe.ok", "%s: the rt-safety step %s" % (plugin, step(doc, "rt-safety")))
        seen[plugin] = (rt, doc["grid"][0].get("noteSweep", {}))
    check(seen["rt-safe.clap"][0]["allocations"] == 0, "the clean effect allocates nothing: %s" % (seen["rt-safe.clap"],))
    check(seen["rt-unsafe.clap"][0]["allocations"] > 0, "the allocating effect is counted: %s" % (seen["rt-unsafe.clap"],))
    for plugin in ("synth.clap", "synth-alloc.clap"):
        ns = seen[plugin][1]
        check(ns.get("applicable") is True and ns.get("dialect") == "clap" and "allocations" in ns, "%s noteSweep %s" % (plugin, ns))
    check(seen["synth.clap"][1]["allocations"] == 0, "the clean synth allocates nothing under the notes: %s" % (seen["synth.clap"],))
    check(seen["synth-alloc.clap"][1]["allocations"] > 0, "the allocating synth is counted under the notes: %s" % (seen["synth-alloc.clap"],))


@test
def the_real_lv2_measure_counts_what_run_does_while_notes_play():
    build = pq("the_real_lv2_measure_counts_what_run_does_while_notes_play")
    if not build:
        return
    seen = {}
    for uri in ("urn:plugin-qualify:fixture:lv2-synth-alloc", "urn:plugin-qualify:fixture:lv2-synth"):
        code, doc, _, _, err = run_lv2(uri=uri, child=os.path.join(build, "lv2_measure"), wall=120, timeout=300,
                                       bundles=os.path.join(build, "fixtures", "lv2"))
        check(doc is not None, "%s: no document: exit %d %s" % (uri, code, err))
        valid(doc)
        seen[uri] = doc["grid"][0].get("noteSweep", {})
        check(seen[uri].get("applicable") is True and seen[uri].get("dialect") == "midi", "%s noteSweep %s" % (uri, seen[uri]))
    check(seen["urn:plugin-qualify:fixture:lv2-synth-alloc"].get("allocations", 0) > 0, "the allocating synth: %s" % seen)
    check(seen["urn:plugin-qualify:fixture:lv2-synth"].get("allocations") == 0, "its clean twin: %s" % seen)


# ---------------------------------------------------------------- real time and the memory lock (#225)

# the lock preload of this checkout: a sabotage arm breaks the runner, never the preload
LOCK = os.path.abspath(os.environ.get("PROBE_LOCK", os.path.join(ROOT, "plugin-hostd-probe-lock.so")))
FIFO_MAX = os.sched_get_priority_max(os.SCHED_FIFO)


def cap_sys_nice():
    for l in open("/proc/self/status"):
        if l.startswith("CapEff:"):
            return bool(int(l.split()[1], 16) >> 23 & 1)
    return False


def in_initial_user_namespace():
    """PRE: none. POST: True when /proc/self/uid_map is the one identity line 0 0 4294967295 (or absent: a kernel with
    no user namespaces), the test of the probe's own in_initial_user_namespace(); False in rootless podman, unshare -r
    or PrivateUsers=yes, where CapEff may show CAP_SYS_NICE that sched_setscheduler does not honour"""
    try:
        rows = [l.split() for l in open("/proc/self/uid_map") if l.strip()]
    except FileNotFoundError:
        return True
    return rows == [["0", "0", "4294967295"]]


def cap_sys_nice_honoured():
    """PRE: none. POST: True when the kernel honours this process's CAP_SYS_NICE for SCHED_FIFO, which is the probe's
    has_cap_sys_nice(): in CapEff AND in the initial user namespace; the grant run.realtime must then name is cap"""
    return cap_sys_nice() and in_initial_user_namespace()


def cap_sys_resource():
    for l in open("/proc/self/status"):
        if l.startswith("CapEff:"):
            return bool(int(l.split()[1], 16) >> 24 & 1)
    return False


# PROBE_REQUIRE_REALTIME=1 (CI, whose container holds CAP_SYS_NICE and CAP_SYS_RESOURCE): an arm of the real-time
# grant or of the memory lock that cannot be taken is a failure, never a skip, so a runner that refuses them cannot go
# green in silence
REQUIRE_REALTIME = os.environ.get("PROBE_REQUIRE_REALTIME") == "1"


def cannot(why):
    if REQUIRE_REALTIME:
        raise AssertionError("PROBE_REQUIRE_REALTIME is set and " + why)
    raise Skip(why)


def without_cap():
    """the prefix that drops CAP_SYS_NICE from what the runner is started with, when this process holds it"""
    return ["setpriv", "--bounding-set", "-sys_nice", "--inh-caps", "-sys_nice"] if cap_sys_nice() else []


def kernel_grants(prefix, priority):
    """None when the kernel gives a process started with `prefix` SCHED_FIFO at `priority`, else why not"""
    p = subprocess.run([*prefix, "chrt", "-f", str(priority), "true"], capture_output=True, text=True)
    return None if p.returncode == 0 else (p.stderr.strip() or "chrt exited %d" % p.returncode)


# the caller's word that nothing plays on the machine: only with it the measurement takes the real-time grant
QUIET = ("--quiet-machine",)


def rt_run(prefix=(), extra=(), env=None):
    """One measurement of the fake child, and what that child read of itself.

    PRE: `extra` holds words of plugin-hostd-probe run.
    POST: the document, valid against its schema, and the child's own reading (None when no child ran).
    """
    assert all(isinstance(w, str) for w in extra), "PRE: extra holds words"
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-rt.")
    seen = os.path.join(work, "limits.json")
    code, doc, _, _, err = run(extra=("--lock-preload", LOCK, *extra), env=dict(env or {}, PROBE_CHILD_LIMITS=seen), prefix=prefix)
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    assert "run" in doc, "POST: a document of one run"
    return doc, (json.load(open(seen)) if os.path.exists(seen) else None)


def a_grant():
    """The words that start the runner with a real-time grant, and the priority it reaches.

    PRE: none.
    POST: (prefix, priority from 1 up) the kernel was seen to grant; a Skip (a failure under PROBE_REQUIRE_REALTIME) else.
    """
    hard = resource.getrlimit(resource.RLIMIT_RTPRIO)[1]
    n = FIFO_MAX if cap_sys_nice_honoured() or hard == resource.RLIM_INFINITY else min(hard, FIFO_MAX)
    prefix = []
    if n < 1:
        if not cap_sys_resource():
            cannot("no CAP_SYS_NICE the kernel honours and an RLIMIT_RTPRIO hard limit of 0")
        n, prefix = 10, ["prlimit", "--rtprio=10:10", "--"]
    why = kernel_grants(prefix, n)
    if why:
        cannot("the kernel refuses SCHED_FIFO %d here (%s)" % (n, why))
    assert n >= 1, "POST: a priority from 1 up"
    return prefix, n


def below_the_audio_threads(doc, seen, policy):
    """The measurement took no real-time class, may take none, and the document says why.

    PRE: `seen` is the child's own reading.
    POST: none: a Fail names what is not so.
    """
    assert seen is not None, "PRE: the measured child ran"
    rt = doc["run"]["realtime"]
    check(seen["policy"] == policy and seen["priority"] == 0 and seen["rtprio"] == 0,
          "the child runs %s and may take no priority: %s" % (policy, seen))
    check(rt["class"] == "none" and rt["priority"] == 0 and rt["grantedBy"] == "none"
          and rt["observed"] == {"policy": policy, "priority": 0}, "run.realtime %s" % rt)
    check("--quiet-machine" in rt.get("reason", ""), "the reason names the word that was not said: %s" % rt)
    check(doc["offer"]["realtime"] == "none", "offer.realtime %s" % doc["offer"]["realtime"])


@test
def with_nothing_said_a_measurement_stays_below_the_audio_threads_whatever_the_runner_may_do():
    # plugin-hostd starts the check of an unknown plugin at SCHED_IDLE beside playing audio; on a box where it runs as
    # root the runner may take SCHED_FIFO 99, above JACK and above every plugin that plays (#162)
    prefix, _ = a_grant()
    doc, seen = rt_run([*prefix, "chrt", "--idle", "0"])
    below_the_audio_threads(doc, seen, "idle")


@test
def with_nothing_said_a_real_time_class_of_the_runner_is_given_up_in_the_measured_child():
    prefix, n = a_grant()
    doc, seen = rt_run([*prefix, "chrt", "-f", str(n)])
    below_the_audio_threads(doc, seen, "other")


def applied(doc, name):
    return next((l for l in doc["limits"]["applied"] if l["limit"] == name), None)


@test
def with_the_grant_the_measurement_runs_fifo_at_the_highest_priority():
    hard = resource.getrlimit(resource.RLIMIT_RTPRIO)[1]
    prefix = []
    if not cap_sys_nice_honoured() and hard != resource.RLIM_INFINITY and hard < FIFO_MAX:
        if not cap_sys_resource():
            cannot("no CAP_SYS_NICE the kernel honours (%s) and an RLIMIT_RTPRIO hard limit of %d, below %d; the rlimit "
                   "arm measures the grant there is" % ("held in a user namespace, so not honoured" if cap_sys_nice()
                                                        else "not held", hard, FIFO_MAX))
        # a process holding CAP_SYS_RESOURCE (root in a container) grants the highest priority as LimitRTPRIO= does
        prefix = ["prlimit", "--rtprio=%d:%d" % (FIFO_MAX, FIFO_MAX), "--"]
    why = kernel_grants(prefix, FIFO_MAX)
    if why:
        cannot("the kernel refuses SCHED_FIFO %d here (%s)" % (FIFO_MAX, why))
    doc, seen = rt_run(prefix, extra=QUIET)
    rt = doc["run"]["realtime"]
    check(rt["class"] == "fifo" and rt["priority"] == FIFO_MAX and rt["requested"] == FIFO_MAX
          and rt["grantedBy"] == ("cap" if cap_sys_nice_honoured() else "rlimit"), "run.realtime %s" % rt)
    check(rt["observed"] == {"policy": "fifo", "priority": FIFO_MAX}, "the kernel's word: %s" % rt.get("observed"))
    check(seen["policy"] == "fifo" and seen["priority"] == FIFO_MAX, "the child's own scheduler: %s" % seen)
    check(doc["offer"]["realtime"] == "fifo", "offer.realtime %s" % doc["offer"]["realtime"])


@test
def under_an_rtprio_rlimit_the_measurement_runs_fifo_at_the_rlimit_and_keeps_it_as_its_bound():
    hard = resource.getrlimit(resource.RLIMIT_RTPRIO)[1]
    # a process holding CAP_SYS_RESOURCE (root in a container) raises the hard limit itself
    n = min(10, FIFO_MAX - 1) if hard == resource.RLIM_INFINITY or cap_sys_resource() else min(10, hard, FIFO_MAX - 1)
    if n < 1:
        cannot("the RLIMIT_RTPRIO hard limit is 0, and only a process with CAP_SYS_RESOURCE can raise it")
    prefix = [*without_cap(), "prlimit", "--rtprio=%d:%d" % (n, n), "--"]
    why = kernel_grants(prefix, n)
    if why:
        cannot("the kernel refuses SCHED_FIFO %d under the rlimit here (%s)" % (n, why))
    doc, seen = rt_run(prefix, extra=QUIET)
    rt = doc["run"]["realtime"]
    check(rt == {"class": "fifo", "priority": n, "requested": FIFO_MAX, "grantedBy": "rlimit",
                 "capabilityBound": True, "observed": {"policy": "fifo", "priority": n}}, "run.realtime %s" % rt)
    check(seen["policy"] == "fifo" and seen["priority"] == n and seen["rtprio"] == n,
          "the child runs fifo %d bounded by RLIMIT_RTPRIO %d: %s" % (n, n, seen))
    check(applied(doc, "rt-priority") == {"limit": "rt-priority", "value": n, "by": "rlimit"},
          "the document lists the bound: %s" % applied(doc, "rt-priority"))


@test
def the_measured_child_keeps_no_capability_and_the_document_says_so():
    doc, _ = rt_run([*without_cap(), "prlimit", "--rtprio=0:0", "--"])
    rt = doc["run"]["realtime"]
    check(rt.get("capabilityBound") is True, "run.realtime.capabilityBound %s" % rt)


@test
def a_root_runner_s_measured_child_keeps_no_capability_either():
    # unshare -r makes the runner root with every capability in its sets, as a service without User= is: the child must
    # still come out of the exec holding none, or the bound on RLIMIT_RTPRIO and RLIMIT_MEMLOCK is a promise it cannot keep
    if subprocess.run(["unshare", "-r", "true"], capture_output=True).returncode != 0:
        cannot("no unprivileged user namespace here")
    doc, _ = rt_run([*without_cap(), "prlimit", "--rtprio=0:0", "--", "unshare", "-r"])
    rt = doc["run"]["realtime"]
    check(rt.get("capabilityBound") is True, "run.realtime.capabilityBound %s" % rt)


@test
def without_a_grant_the_measurement_stays_at_none_and_says_why():
    prefix = [*without_cap(), "prlimit", "--rtprio=0:0", "--"]
    doc, seen = rt_run(prefix, extra=QUIET)
    rt = doc["run"]["realtime"]
    check(rt["class"] == "none" and rt["priority"] == 0 and rt["grantedBy"] == "none" and rt["requested"] == FIFO_MAX,
          "run.realtime %s" % rt)
    check("RLIMIT_RTPRIO" in rt.get("reason", "") and "CAP_SYS_NICE" in rt["reason"], "the reason names the grant: %s" % rt)
    check(rt.get("observed") == {"policy": "other", "priority": 0}, "the kernel's word: %s" % rt.get("observed"))
    check(seen["policy"] == "other" and seen["rtprio"] == 0, "the child: %s" % seen)
    check(doc["offer"]["realtime"] == "none", "offer.realtime %s" % doc["offer"]["realtime"])


@test
def the_rt_time_bound_is_the_wall_budget():
    doc, seen = rt_run()
    check(seen["rttime"] == 5 * 1000000, "the child's RLIMIT_RTTIME is the 5 s wall budget in us: %s" % seen)
    check(applied(doc, "rt-time") == {"limit": "rt-time", "value": 5 * 1000000, "unit": "us", "by": "rlimit"},
          "the document lists it: %s" % applied(doc, "rt-time"))


def listed(prefix, *words):
    """The rows of --list-limits, by the limit's name.

    PRE: `words` are options of plugin-hostd-probe run.
    POST: at least the realtime row.
    """
    assert all(isinstance(w, str) for w in words), "PRE: words"
    p = subprocess.run([*prefix, PROBE, "run", "--list-limits", "--lock-preload", LOCK, *words], capture_output=True, text=True)
    check(p.returncode == 0, "exit %d %s" % (p.returncode, p.stderr))
    rows = {l.split("\t")[0]: l.split("\t")[1:] for l in p.stdout.splitlines()}
    assert "realtime" in rows, "POST: a realtime row"
    return rows


@test
def list_limits_says_what_a_run_takes_with_and_without_the_word_that_the_machine_is_quiet():
    prefix, n = a_grant()
    quiet, playing = listed(prefix, *QUIET), listed(prefix)
    check(quiet["realtime"][0] in ("cap", "rlimit") and quiet["realtime"][1] == "%d of %d" % (n, FIFO_MAX), "quiet: %s" % quiet["realtime"])
    check(playing["realtime"][0] == "none" and playing["realtime"][1] == "0 of %d" % FIFO_MAX
          and "--quiet-machine" in playing["realtime"][-1] and playing["rt-priority"] == ["rlimit", "0"],
          "nothing said: %s %s" % (playing["realtime"], playing["rt-priority"]))


@test
def list_limits_prints_the_bounds_a_run_would_apply_here():
    rows = listed([*without_cap(), "prlimit", "--rtprio=0:0", "--"], "--wall-s", "7", "--data-bytes", str(1 << 30), *QUIET)
    check(rows.get("rt-priority") == ["rlimit", "0"], "rt-priority %s" % rows.get("rt-priority"))
    check(rows.get("rt-time") == ["rlimit", "7000000 us"], "rt-time %s" % rows.get("rt-time"))
    check(rows.get("memory-lock", [None])[0] == "rlimit", "memory-lock %s" % rows.get("memory-lock"))
    check(rows.get("realtime", [None])[0] == "none" and "RLIMIT_RTPRIO" in rows["realtime"][-1], "realtime %s" % rows.get("realtime"))
    check("tasks" in rows and rows["tasks"][0] == "unavailable", "tasks %s" % rows.get("tasks"))


@test
def a_describe_child_keeps_the_memory_lock_and_rt_time_the_runner_was_started_with():
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-describe.")
    seen = os.path.join(work, "limits.json")
    hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)[1]
    # an unlimited hard limit reads as -1, and min() would take it
    memlock = 2 << 20 if hard == resource.RLIM_INFINITY else min(hard, 2 << 20)
    # the fake child is no scanner: describe refuses its output, and its limits are what is read
    subprocess.run(["prlimit", "--memlock=%d:%d" % (memlock, memlock), "--", PROBE, "describe", "--table",
                    format_tables.path("clap"), "--child", CHILD, "--wall-s", "5", clap_address(CLAP, ID)],
                   env=dict(os.environ, PROBE_CHILD_LIMITS=seen), capture_output=True, text=True, timeout=30)
    check(os.path.exists(seen), "the describe child did not run")
    got = json.load(open(seen))
    check(got["memlock"] == memlock and got["rttime"] == 2 ** 64 - 1 and got["policy"] == "other",
          "a describe child is no measurement: RLIMIT_MEMLOCK %d, RLIMIT_RTTIME unlimited, SCHED_OTHER: %s" % (memlock, got))


@test
def the_measured_child_holds_no_cap_sys_nice_past_its_exec():
    # with the capability, as the AmbientCapabilities= route grants it; without, a user namespace gives the runner all of
    # them there (the kernel then refuses the priority, which does not matter here)
    prefix = []
    if not cap_sys_nice():
        if subprocess.run(["unshare", "-r", "true"], capture_output=True).returncode != 0:
            cannot("no CAP_SYS_NICE and no unprivileged user namespace to get one in")
        prefix = ["unshare", "-r"]
    doc, seen = rt_run(prefix, extra=QUIET)
    check(seen["cap_sys_nice"] == "", "the child still holds CAP_SYS_NICE in %s" % seen["cap_sys_nice"])


@test
def in_a_user_namespace_the_rlimit_is_the_grant_not_the_namespaces_cap_sys_nice():
    # unshare -r shows every capability in CapEff, but the kernel checks CAP_SYS_NICE against the initial namespace: the
    # runner must take the RLIMIT_RTPRIO grant it holds, not ask for the capability's priority and be refused
    hard = resource.getrlimit(resource.RLIMIT_RTPRIO)[1]
    n = FIFO_MAX if hard == resource.RLIM_INFINITY else min(hard, FIFO_MAX)
    prefix = []
    if n < 1 or n == FIFO_MAX:
        if not cap_sys_resource():
            cannot("an RLIMIT_RTPRIO hard limit of %d: the arm needs one between 1 and %d, and only CAP_SYS_RESOURCE sets "
                   "it" % (hard, FIFO_MAX - 1))
        n = 10
        prefix = ["prlimit", "--rtprio=%d:%d" % (n, n), "--"]
    if subprocess.run([*prefix, "unshare", "-r", "true"], capture_output=True).returncode != 0:
        cannot("no unprivileged user namespace here")
    why = kernel_grants([*prefix, "unshare", "-r"], n)
    if why:
        cannot("the kernel refuses SCHED_FIFO %d in a user namespace here (%s)" % (n, why))
    doc, seen = rt_run([*prefix, "unshare", "-r"], extra=QUIET)
    rt = doc["run"]["realtime"]
    check(rt["class"] == "fifo" and rt["priority"] == n and rt["grantedBy"] == "rlimit", "run.realtime %s" % rt)
    check(seen["policy"] == "fifo" and seen["priority"] == n, "the child: %s" % seen)


@test
def a_grant_the_kernel_refuses_is_recorded_as_none_with_the_refusal():
    hard = resource.getrlimit(resource.RLIMIT_RTPRIO)[1]
    prefix = []
    if not cap_sys_nice() and hard == 0:
        if not cap_sys_resource():
            cannot("no grant here (no CAP_SYS_NICE, RLIMIT_RTPRIO hard limit 0), so nothing for the kernel to refuse")
        # a process holding CAP_SYS_RESOURCE (root in a container) grants itself an rlimit for the kernel to refuse
        prefix = ["prlimit", "--rtprio=10:10", "--"]
    refuse = os.path.join(os.path.dirname(CHILD), "sched-refuse.so")
    doc, seen = rt_run(prefix, extra=QUIET, env={"LD_PRELOAD": refuse})
    rt = doc["run"]["realtime"]
    check(rt["class"] == "none" and rt["grantedBy"] == "none" and rt["priority"] == 0, "run.realtime %s" % rt)
    check("the kernel refused SCHED_FIFO" in rt.get("reason", "") and rt.get("observed") == {"policy": "other", "priority": 0},
          "the refusal and the kernel's word: %s" % rt)
    check(seen["policy"] == "other" and seen["rtprio"] == 0, "the child runs SCHED_OTHER with no rt bound: %s" % seen)
    check(applied(doc, "rt-priority")["value"] == 0, "the document's rt-priority: %s" % applied(doc, "rt-priority"))


@test
def an_lv2_measurement_is_scheduled_as_a_clap_one_is():
    clap, _ = rt_run()
    code, doc, _, _, err = run_lv2()
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    check(doc["run"]["realtime"] == clap["run"]["realtime"], "lv2 %s, clap %s" % (doc["run"]["realtime"], clap["run"]["realtime"]))


@test
def the_measured_child_locks_its_memory_or_the_record_says_why_not():
    data = 1 << 30
    hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)[1]
    raise_lock = []
    if hard != resource.RLIM_INFINITY and hard < data and cap_sys_resource():
        # a process holding CAP_SYS_RESOURCE (root in a container) raises the hard limit itself, as LimitMEMLOCK= does
        raise_lock, hard = ["prlimit", "--memlock=unlimited:unlimited", "--"], resource.RLIM_INFINITY
    if hard != resource.RLIM_INFINITY and hard < data:
        if REQUIRE_REALTIME:
            raise AssertionError("PROBE_REQUIRE_REALTIME is set and RLIMIT_MEMLOCK %d is below %d" % (hard, data))
        print("skip the locked arm of the_measured_child_locks_its_memory_or_the_record_says_why_not: RLIMIT_MEMLOCK %d is "
              "below %d" % (hard, data))
    else:
        env_file = os.path.join(tempfile.mkdtemp(prefix="plugin-hostd-probe-lock."), "env")
        doc, seen = rt_run(raise_lock, extra=("--data-bytes", str(data)), env={"PROBE_CHILD_ENV": env_file})
        unbounded = hard == resource.RLIM_INFINITY
        check(doc["run"]["memoryLock"] == {"locked": True, "limitBytes": None if unbounded else hard},
              "memoryLock %s" % doc["run"]["memoryLock"])
        check(seen["vmlck_kb"] > 0 and seen["memlock"] == (2 ** 64 - 1 if unbounded else hard),
              "the child holds locked pages under the hard limit: %s" % seen)
        stub = os.path.join(os.path.dirname(CHILD), "rt_interpose.so")
        got = child_env(env_file)
        check(got.get("LD_PRELOAD") == stub + ":" + LOCK and "PLUGIN_HOSTD_PROBE_LOCK_FD" not in got,
              "the child gets the interposer and the lock preload, which takes its variable: %s" % got.get("LD_PRELOAD"))
    # a bound below the memory limit: no lock, which the record says
    doc, seen = rt_run(prefix=["prlimit", "--memlock=%d:%d" % (1 << 20, 1 << 20), "--"], extra=("--data-bytes", str(data)))
    ml = doc["run"]["memoryLock"]
    check(ml["locked"] is False and "RLIMIT_MEMLOCK" in ml.get("reason", "") and seen["vmlck_kb"] == 0, "memoryLock %s %s" % (ml, seen))
    # no preload: no lock, which the record says
    code, doc, _, _, err = run(extra=("--lock-preload", "/nonexistent/lock.so"))
    valid(doc)
    ml = doc["run"]["memoryLock"]
    check(ml["locked"] is False and "/nonexistent/lock.so" in ml.get("reason", ""), "memoryLock %s" % ml)

PROTOCOL_DOC = os.path.join(ROOT, "protocol", "probe-protocol.json")


def standard_quanta():
    """omx-dsp's STANDARD_QUANTA, read from its package of the installed contract directory.
    PRE: omx-dsp's directory is in the installed contract directory.
    POST: a list of positive integers that holds one at least."""
    base = subprocess.run(["pkg-config", "--variable=contractdir", "omx-contract"], capture_output=True, text=True, check=True).stdout.strip()
    home = os.path.join(base, "omx-dsp")
    assert os.path.isdir(home), "PRE: %s is not installed (omx-dsp-contract)" % home
    for top, _, files in os.walk(home):
        for f in files:
            if f.endswith(".json") and f != "MANIFEST.json":
                data = json.load(open(os.path.join(top, f)))
                if isinstance(data, dict) and "STANDARD_QUANTA" in data:
                    values = data["STANDARD_QUANTA"]["values"]
                    assert values and all(isinstance(v, int) and v > 0 for v in values), "POST: STANDARD_QUANTA %s" % values
                    return values
    raise AssertionError("omx-dsp declares no STANDARD_QUANTA")


@test
def the_protocol_document_is_version_1_of_the_named_protocol_over_the_declared_rates_and_quanta():
    doc = json.load(open(PROTOCOL_DOC))
    check(doc["name"] == "plugin-hostd.probe-protocol" and doc["version"] == 1, "name and version %s %s" % (doc["name"], doc["version"]))
    check(doc["grid"]["rates"] == floor_rates(), "grid.rates %s, ORACLE_FLOOR_RATES %s" % (doc["grid"]["rates"], floor_rates()))
    check(doc["grid"]["quanta"] == standard_quanta(), "grid.quanta %s, STANDARD_QUANTA %s" % (doc["grid"]["quanta"], standard_quanta()))
    check((doc["warmupBlocks"], doc["blocks"], doc["minBlocks"]) == (64, 512, 64), "warm-up and lengths %s" % doc)
    check(doc["stimulus"]["cost"]["amplitude"] == 0.5 and doc["stimulus"]["cost"]["frequencyHz"] == 1000, "stimulus %s" % doc["stimulus"])


@test
def a_run_under_the_protocol_measures_its_rates_and_blocks_and_names_it():
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-test.")
    argv_file = os.path.join(work, "argv")
    code, doc, _, _, err = run(rates=None, extra=("--protocol", PROTOCOL_DOC), env={"PROBE_CHILD_ARGV": argv_file})
    check(code == 0, "exit status %d: %s" % (code, err))
    valid(doc)
    got = open(argv_file).read().split("\n")
    want = ",".join(str(r) for r in json.load(open(PROTOCOL_DOC))["grid"]["rates"])
    check(got[got.index("--rates") + 1] == want and got[got.index("--blocks") + 1] == "512",
          "the child is given the document's rates and blocks: %s" % got)
    check(doc["run"]["protocol"] == {"name": "plugin-hostd.probe-protocol", "version": 1}, "run.protocol %s" % doc["run"]["protocol"])
    check(sorted({p["rate"] for p in doc["grid"]}) == sorted(int(r) for r in want.split(",")) and
          {p["quantum"] for p in doc["grid"]} == {256}, "grid points %s" % [(p["rate"], p["quantum"]) for p in doc["grid"]])


@test
def a_protocol_beside_a_shaping_flag_or_off_its_grid_or_of_another_version_is_refused_with_no_document():
    work = tempfile.mkdtemp(prefix="plugin-hostd-probe-test.")
    other = os.path.join(work, "v2.json")
    d = json.load(open(PROTOCOL_DOC))
    d["version"] = 2
    json.dump(d, open(other, "w"))
    for extra, rates, word in ((("--protocol", PROTOCOL_DOC), "48000", "--rates"),
                               (("--protocol", PROTOCOL_DOC, "--blocks", "8"), None, "--blocks"),
                               (("--protocol", PROTOCOL_DOC, "--quantum", "100"), None, "--quantum 100"),
                               (("--protocol", other), None, "the document is another"),
                               (("--protocol", os.path.join(work, "none.json")), None, "not a JSON document")):
        code, doc, _, _, err = run(rates=rates, extra=extra)
        check(code == 2 and doc is None and word in err, "%s: exit %d, document %s, %s" % (extra, code, doc is not None, err))


LOST = {"outcome": "lost", "stage": "params", "rate": 48000, "otherRate": 96000, "stageRate": 48000, "params": 2, "properties": 0,
        "render": "not-compared", "param": "tilt (id 13)", "saved": -0.26, "restored": 0,
        "detail": "tilt (id 13) did not come back at params: saved -0.26, restored 0",
        "reproducer": "clap-qualify --state-restore --rates 48000,96000 --block 256 /x/state-drops-param.clap org.x.state"}


@test
def a_clap_state_that_did_not_come_back_is_the_step_state_restore_lost_with_its_stage_and_reproducer():
    code, doc, _, _, err = run(env={"PROBE_CHILD_NO_RECORDS": "1", "PROBE_CHILD_STATE_RESTORE": json.dumps(LOST)})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    s = step(doc, "state-restore") or {}
    check(s.get("outcome") is not None and s["outcome"] == "probe.state-lost", "the state-restore step: %s" % s)
    check(s["rate"] == 48000 and s["quantum"] == 256, "at the stage's rate and the run's quantum: %s" % s)
    check(s["detail"] == "params: %s; reproducer: %s" % (LOST["detail"], LOST["reproducer"]), "the stage, what and the reproducer: %s" % s)
    check(code == 1 and doc["run"]["outcome"] == "probe.state-lost" and not doc["run"]["complete"],
          "a lost state ends the run by its outcome: exit %d run %s" % (code, doc["run"]))


@test
def a_clap_state_that_came_back_is_an_ok_step_and_a_line_without_one_says_it_took_none():
    ok = {"outcome": "ok", "rate": 48000, "otherRate": 96000, "params": 3, "properties": 0, "render": "same", "renderMaxDiff": 0}
    code, doc, _, _, err = run(env={"PROBE_CHILD_NO_RECORDS": "1", "PROBE_CHILD_STATE_RESTORE": json.dumps(ok)})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    s = step(doc, "state-restore") or {}
    check(s.get("outcome") is not None and s["outcome"] == "probe.ok" and "3 parameters" in s["detail"] and "render same" in s["detail"], "ok: %s" % s)
    check(code == 0 and doc["run"]["outcome"] == "probe.ok", "the run ends well: exit %d %s" % (code, doc["run"]))
    code, doc, _, _, err = run(env={"PROBE_CHILD_NO_RECORDS": "1"})
    s = step(doc, "state-restore") or {}
    check(s.get("outcome") is not None and s["outcome"] == "probe.not-attempted" and "no state check" in s["detail"], "none: %s" % s)
    check(code == 0 and doc["run"]["outcome"] == "probe.ok", "a check not taken is no failure: exit %d %s" % (code, doc["run"]))


@test
def a_clap_state_check_the_plugin_died_in_is_probe_crashed_with_its_signal_and_a_word_outside_the_grammar_is_refused():
    crashed = dict(LOST, outcome="crashed", stage="restore", signal="SIGABRT", detail="the plugin died of signal 6 in the restore stage")
    del crashed["param"], crashed["saved"], crashed["restored"]
    code, doc, _, _, err = run(env={"PROBE_CHILD_NO_RECORDS": "1", "PROBE_CHILD_STATE_RESTORE": json.dumps(crashed)})
    valid(doc)
    s = step(doc, "state-restore") or {}
    check(s["outcome"] == "probe.crashed" and s["signal"] == "SIGABRT" and s["detail"].startswith("restore: "), "crashed: %s" % s)
    check(doc["run"]["outcome"] == "probe.crashed", "the run: %s" % doc["run"])
    code, doc, _, _, err = run(env={"PROBE_CHILD_NO_RECORDS": "1", "PROBE_CHILD_STATE_RESTORE": json.dumps(dict(LOST, outcome="gone"))})
    s = step(doc, "state-restore") or {}
    check(s["outcome"] == "probe.child-protocol" and "gone" in s["detail"], "outside the grammar: %s" % s)


@test
def an_lv2_state_that_did_not_come_back_is_the_step_state_restore_lost():
    lost = dict(LOST, param="urn:x#trim", reproducer="LV2_PATH=/x lv2_measure --state-restore urn:x 96000 256", rate=96000, stageRate=96000)
    code, doc, _, _, err = run_lv2(env={"PROBE_CHILD_STATE_RESTORE": json.dumps(lost)})
    check(doc is not None, "no document: exit %d %s" % (code, err))
    valid(doc)
    s = step(doc, "state-restore") or {}
    check(s.get("outcome") is not None and s["outcome"] == "probe.state-lost" and s["rate"] == 96000 and lost["reproducer"] in s["detail"], "lv2: %s" % s)
    check(code == 1 and doc["run"]["outcome"] == "probe.state-lost", "the run: exit %d %s" % (code, doc["run"]))


for t in tests:
    if ONLY and t.__name__ != ONLY:
        continue
    try:
        t()
        print("ok   " + t.__name__)
    except Skip as e:
        print("skip %s: %s" % (t.__name__, e))
    except AssertionError as e:
        print("FAIL %s: %s" % (t.__name__, e))
        failed += 1
print("plugin-hostd probe tests FAILED (%d)" % failed if failed else "plugin-hostd probe tests ok")
sys.exit(1 if failed else 0)
