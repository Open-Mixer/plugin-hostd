# SPDX-License-Identifier: GPL-3.0-or-later
# plugin-hostd against workers that are not plugin hosts (tests/fake-host). No jack, no plugin: the daemon's own
# behaviour, over the wire, the way a controller sees it. tests/jack_e2e.sh runs the real workers.
import ctypes, errno, json, os, random, re, resource, shutil, signal, socket, struct, subprocess, sys, tempfile, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
import qual_fixture
import scan_fixture
from harness import CEILING, Daemon, Fail, REPLY_TIMEOUT, alive, check, check_timing, held_info, kill_left, resp, run_tests, wait_for
from scan_fixture import CLAP_ID, FIELDS, LV2_COMPRESSOR, MANIFEST, PROBE, ROOT, descriptor_name, panel_name, sha, write
from plugin_hostd_protocol import clap_address, pin_key  # the protocol's codec of a plugin's address

EXE = os.path.abspath(os.environ.get("PLUGIN_HOSTD", "./plugin-hostd"))
FAKE = os.path.abspath(os.environ.get("FAKE_HOST", "tests/fake-host"))
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def daemon(**kw):
    return Daemon(EXE, FAKE, **kw)


@test
def ready_line_and_empty_table():
    d = daemon()
    try:
        check(d.workers() == {}, "a daemon with no controller work holds no worker")
        d.expect("worker_list", "resp 0")
        d.expect("instance_info 0", "resp -3")
    finally:
        d.close()


def proc_status(pid):
    with open("/proc/%d/status" % pid) as f:
        return dict(l.rstrip("\n").split(":\t", 1) for l in f if ":\t" in l)


def open_files(pid):
    """what each descriptor of the process names: socket:[ino], pipe:[ino] or a path"""
    out = {}
    for fd in os.listdir("/proc/%d/fd" % pid):
        try:
            out[int(fd)] = os.readlink("/proc/%d/fd/%s" % (pid, fd))
        except OSError:
            pass
    return out


def ptrace_errno():
    """the errno of this process's own ptrace(PTRACE_PEEKUSER) of its untraced self, under no filter of the daemon: ESRCH
    on a real kernel"""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
    libc.ptrace.restype = ctypes.c_long
    return ctypes.get_errno() if libc.ptrace(3, os.getpid(), None, None) == -1 else 0


@test
def a_worker_gets_no_new_privileges_no_daemon_descriptor_and_no_debugging_syscalls():
    """the least privilege a worker runs plugin code under (docs/threat-model.md): no_new_privs set before the exec, no
    descriptor of the daemon's past stdin, stdout and stderr (the command socket, a controller's, another worker's), and
    a seccomp filter that answers EPERM to ptrace, process_vm_readv/writev, mount, kexec, module loading and the like;
    nothing a JACK client's real-time audio needs. The daemon's own sockets are close-on-exec; the pipe it inherited here
    from what started it is not, and only the close before the exec keeps it from a worker"""
    held, given = os.pipe()
    d = daemon(pass_fds=(given,))
    try:
        inherited = os.readlink("/proc/self/fd/%d" % given)
        check(inherited in open_files(d.proc.pid).values(), "the daemon holds the pipe it was given: %s" % inherited)
        d.expect("add clap:/x.clap#first 0", "resp 0")
        d.expect("add clap:/x.clap#second 1", "resp 1")
        daemon_files = set(v for v in open_files(d.proc.pid).values() if v.startswith(("socket:", "pipe:", "anon_inode:")))
        workers = d.workers()
        check(len(workers) == 2, "two workers: %s" % workers)
        for k, w in workers.items():
            st = proc_status(w["pid"])
            check(st.get("NoNewPrivs") == "1", "%s runs with no_new_privs: %s" % (k, st.get("NoNewPrivs")))
            check(st.get("Seccomp") == "2", "%s runs under a seccomp filter: %s" % (k, st.get("Seccomp")))
            mine = open_files(w["pid"])
            shared = sorted(v for v in mine.values() if v in daemon_files)
            check(not shared, "%s holds none of the daemon's sockets or pipes: %s" % (k, shared))
            # what the worker inherits is stdin, stdout and stderr; everything else it opened itself after the exec
            check(mine.get(1) == mine.get(2) and "/" in mine.get(1, ""), "%s writes its log on 1 and 2: %s" % (k, mine))
            check(mine.get(0) == "/dev/null", "%s reads nothing on stdin, not the daemon's: %s" % (k, mine.get(0)))
        # an emulated kernel (qemu-user) never passes ptrace on, so no filter of ours can be seen there
        if ptrace_errno() == errno.ENOSYS:
            raise harness.Skip("this kernel serves no ptrace (emulated), so the filter's answer cannot be seen; the rest held")
        # the filter answers, it does not kill: a ptrace of the worker's own (untraced) self is ESRCH without it
        d.expect("param_get 0 ptrace", "resp 0 %d" % errno.EPERM)
        d.expect("param_get 1 ptrace", "resp 0 %d" % errno.EPERM)
        check(len(d.workers()) == 2, "both workers live on: %s" % d.workers())
    finally:
        d.close()
        os.close(held)
        os.close(given)


def worker_answers(lines):
    """what a fake worker, built on the protocol library, answers each line on its own socket, no daemon between"""
    import socket
    held = harness.hold_port()
    port = held.getsockname()[1]
    w = subprocess.Popen([FAKE, "-n", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        c = None
        end = time.monotonic() + 10
        while c is None:
            try:
                c = socket.create_connection(("127.0.0.1", port), timeout=5)
            except OSError:
                if time.monotonic() > end:
                    raise Fail("the fake worker never listened on %d" % port)
                time.sleep(0.05)
        out = []
        for line in lines:
            c.sendall(line.encode() + b"\0")
            buf = b""
            while not buf.endswith(b"\0"):
                got = c.recv(4096)
                if not got:
                    raise Fail("the fake worker closed on " + line)
                buf += got
            out.append(buf[:-1].decode())
        c.close()
        return out
    finally:
        held.close()
        w.kill()
        w.wait()


@test
def hello_opens_a_session_the_daemon_grants_and_no_worker_hears():
    # the control: a worker built on the protocol library answers hello and reads a tag once granted
    got = worker_answers(["hello 1 tags", "@t1 quit_not_a_verb"])
    check(got == ["resp 0 1 tags", "@t1 not found"], "the fake worker answers hello as the library does: %r" % got)
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        # no hello: mod-host mode, a line that starts with "@" names no verb, and a refusal is a number alone
        d.expect("@t1 param_get 0 gain", "not found")
        d.expect("param_get 7 gain", "resp -3")
        # hello grants what is asked for, once each and in the declared order; what is unknown is no error
        d.expect("hello 1 seq errors tags nonsense", "resp 0 1 tags errors seq")
        d.expect("hello 1 errors", "resp 0 1 errors")
        d.expect("hello 1", "resp 0 1")
        d.expect("hello 0 tags", "resp -902")
        d.expect("hello x", "resp -902")
        d.expect("hello", "few arguments")
        # a refused hello changes nothing: errors was dropped by "hello 1", and stays dropped
        d.expect("param_get 7 gain", "resp -3")
        # tags: the answer carries the tag; a tag alone is answered not found; "@" alone is a verb that is no verb
        d.expect("hello 1 tags", "resp 0 1 tags")
        d.expect("@t1 param_set 0 gain 0.2500", "@t1 resp 0")
        d.expect("@t1 param_get 0 gain", "@t1 resp 0 0.2500")
        d.expect("@t2 param_get 7 gain", "@t2 resp -3")
        d.expect("@t3 worker_list w1", "@t3 resp -902")
        d.expect("@t4 nonsense_verb", "@t4 resp -902")
        d.expect("@t5", "@t5 not found")
        d.expect("@", "not found")
        d.expect("@a/b param_get 0 gain", "not found")
        d.expect("param_get 0 gain", "resp 0 0.2500")
        d.expect("@h1 hello 1 tags errors", "@h1 resp 0 1 tags errors")
        # errors: a refusal alone is followed by its word; a success and a reply with a value after its number are not
        d.expect("param_get 7 gain", "resp -3 reply.host.instance-non-exists")
        d.expect("@e1 param_get 7 gain", "@e1 resp -3 reply.host.instance-non-exists")
        d.expect("param_get 0 gain", "resp 0 0.2500")
        d.expect("param_get_many 7 gain", "resp -3 reply.host.instance-non-exists")
        d.expect("param_get_many 0 gain nope", "resp -103 reply.host.param-symbol-invalid")
        d.expect("param_get_many 0 gain", "resp 0 0.2500")
        d.expect("worker_list w1", "resp -902 reply.host.invalid-operation")
        d.expect("hello 1", "resp 0 1")
        # param_get_many and param_set_many are verbs like any other and need no hello
        d.expect("bypass 0 1", "resp 0")
        d.expect("param_get_many 0 gain :bypass", "resp 0 0.2500 1")
        d.expect("param_get_many 0 gain nope", "resp -103")
        d.expect("param_get_many", "resp -902")
        with open(log) as f:
            sent = [l.split(" ", 1)[1] for l in f.read().splitlines()]
        check("param_get 0 gain" in sent and "param_get_many 0 gain :bypass" in sent,
              "the log holds what the worker was sent: %r" % sent)
        check(not [l for l in sent if l.startswith("hello") or l.startswith("@")],
              "no worker is sent hello or a tagged line: %r" % sent)
    finally:
        d.close()


def kill_and_collect(d, inst):
    """kill the worker that holds `inst` and answer the feedback lines the daemon wrote about it"""
    key, w = d.holder(inst)
    mark = d.mark()
    os.kill(w["pid"], signal.SIGKILL)
    wait_for(lambda: d.holder(inst)[1]["pid"] != w["pid"], "instance %d respawned" % inst)
    wait_for(lambda: any("instance_restored" in e for e in d.events[mark:]), "instance %d restored" % inst)
    return d.settle(mark)


@test
def seq_numbers_every_feedback_line_of_the_session_from_one():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        bare = kill_and_collect(d, 0)
        check(bare and not [e for e in bare if e.startswith("#")], "no hello: the lines carry no number: %s" % bare)
        d.expect("hello 1 seq", "resp 0 1 seq")
        got = kill_and_collect(d, 0)
        nums = [int(e.split(" ", 1)[0][1:]) for e in got if re.match(r"#[1-9][0-9]* ", e)]
        check(len(nums) == len(got) and len(got) >= 2, "every line of the session is numbered: %s" % got)
        check(nums == list(range(1, len(nums) + 1)), "from 1, one more for each line: %s" % got)
        check(any(e.split(" ", 1)[1].startswith("instance_restored 0 ") for e in got), "the line follows its number: %s" % got)
        # a hello that grants seq again starts again at 1; one that does not drops the numbers
        d.expect("hello 1 seq", "resp 0 1 seq")
        again = kill_and_collect(d, 0)
        check(again and again[0].startswith("#1 "), "a new hello starts at 1: %s" % again)
        d.expect("hello 1 tags", "resp 0 1 tags")
        dropped = kill_and_collect(d, 0)
        check(dropped and not [e for e in dropped if e.startswith("#")], "seq dropped, no number: %s" % dropped)
    finally:
        d.close()


@test
def a_new_controller_starts_with_nothing_granted():
    d = daemon()
    try:
        d.expect("hello 1 tags errors", "resp 0 1 tags errors")
        d.expect("@a param_get 7 gain", "@a resp -3 reply.host.instance-non-exists")
        d.reconnect()
        d.expect("@a param_get 7 gain", "not found")
        d.expect("param_get 7 gain", "resp -3")
    finally:
        d.close()


@test
def the_bulk_verbs_reach_only_the_worker_that_holds_the_instance_and_a_set_is_replayed():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        ka, wa = d.holder(0)
        kb, wb = d.holder(1)
        check(wa["pid"] != wb["pid"], "two workers, one instance each")
        d.expect("param_set_many 1 gain 0.5000 tone 0.2500", "resp 0")
        d.expect("param_get_many 1 gain tone", "resp 0 0.5000 0.2500")
        # all or nothing: a refused middle pair sets nothing
        d.expect("param_set_many 1 gain 0.9000 nope 1 tone 0.1000", "resp -103 2")
        d.expect("param_get_many 1 gain tone", "resp 0 0.5000 0.2500")
        d.expect("param_set_many 7 gain 0.5000", "resp -3")
        d.expect("param_set_many", "resp -902")
        with open(log) as f:
            sent = [l.split(" ", 1) for l in f.read().splitlines()]
        bulk = [(int(pid), l) for pid, l in sent if l.startswith("param_get_many") or l.startswith("param_set_many")]
        # the line for instance 7, which no worker holds, is the daemon's to refuse
        check(len(bulk) == 4, "the worker is sent each bulk line once: %r" % bulk)
        check(all(pid == wb["pid"] for pid, _ in bulk),
              "only the worker that holds instance 1 (%d) is sent the bulk lines: %r" % (wb["pid"], bulk))
        # what param_set_many set is replayed into the new process when the worker dies
        mark = d.mark()
        os.kill(wb["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 1 ", since=mark)
        d.expect("param_get_many 1 gain tone", "resp 0 0.5000 0.2500")
    finally:
        d.close()


@test
def a_curve_binding_reaches_only_its_worker_and_is_replayed_into_a_respawn_as_the_worker_held_it():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        ka, wa = d.holder(0)
        kb, wb = d.holder(1)
        check(wa["pid"] != wb["pid"], "two workers, one instance each")
        d.expect("curve_points 1 0 64", "resp -537")
        # a 32-band binding in three lines, as a controller sends one that does not fit a line
        thirds = []
        for k in range(3):
            terms = " ".join("band_freq.%d=f%d:Hz band_gain.%d=g%d:dB band_q.%d=q%d band_type.%d=t%d@peaking|lowShelf" % ((b,) * 8)
                             for b in range(k * 11, min(32, (k + 1) * 11)))
            thirds.append("curve_bind 1 0 eq_response eq " + terms)
            d.expect(thirds[-1], "resp 0")
        d.expect("curve_points 1 0 64", "resp 0 1 0,128")
        # a term replaced: the binding is the same terms
        d.expect("curve_bind 1 0 eq_response eq band_freq.0=f0:Hz", "resp 0")
        d.expect("curve_points 1 0 64", "resp 0 1 0,128")
        # a second display, a transfer curve that is then started again by another family, and a third that is cleared
        d.expect("curve_bind 1 1 transfer_curve dynamics threshold=thr:dB ratio=r:ratio knee=k:dB", "resp 0")
        d.expect("curve_bind 1 1 transfer_curve gate threshold=thr:dB range=rg:dB", "resp 0")
        d.expect("curve_points 1 1 9", "resp 0 1 1,2")
        d.expect("curve_bind 1 2 transfer_curve dynamics threshold=thr:dB ratio=r:ratio", "resp 0")
        d.expect("curve_bind 1 2 clear", "resp 0")
        d.expect("curve_points 1 2 9", "resp -537")
        # the first third sent again, as a panel that opens again sends it
        d.expect(thirds[0], "resp 0")
        # refused by the worker: the ledger keeps nothing of it
        d.expect("curve_bind 1 3 transfer_curve dynamics threshold=nope:dB", "resp -103")
        d.expect("curve_bind 7 0 transfer_curve dynamics threshold=thr:dB", "resp -3")
        d.expect("curve_points 7 0 9", "resp -3")
        d.expect("curve_bind 1 0", "resp -902")
        d.expect("curve_points 1 0", "resp -902")
        d.expect("curve_points 1 0 9 9", "resp -902")
        with open(log) as f:
            sent = [l.split(" ", 1) for l in f.read().splitlines()]
        curve = [(int(pid), l) for pid, l in sent if l.startswith("curve_")]
        check(curve and all(pid == wb["pid"] for pid, _ in curve),
              "only the worker that holds instance 1 (%d) is sent the curve lines: %r" % (wb["pid"], curve))
        # the respawned worker is given the binding the controller made, and holds what the first held
        mark = d.mark()
        os.kill(wb["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 1 ", since=mark)
        d.expect("curve_points 1 0 64", "resp 0 1 0,128")
        d.expect("curve_points 1 1 9", "resp 0 1 1,2")
        d.expect("curve_points 1 2 9", "resp -537")
        d.expect("curve_points 1 3 9", "resp -537")
        kb2, wb2 = d.holder(1)
        with open(log) as f:
            replayed = [l.split(" ", 1)[1] for l in f.read().splitlines() if l.startswith("%d curve_bind" % wb2["pid"])]
        # display 0's four lines (the third sent again last, once), display 1's gate, nothing of 2 and 3, in order
        want = [thirds[1], thirds[2], "curve_bind 1 0 eq_response eq band_freq.0=f0:Hz",
                "curve_bind 1 1 transfer_curve gate threshold=thr:dB range=rg:dB", thirds[0]]
        check(replayed == want, "the respawn was given %r, not %r" % (replayed, want))
        # remove drops the binding with the instance: a new add of the same number holds none
        d.expect("remove 1", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        d.expect("curve_points 1 0 64", "resp -537")
    finally:
        d.close()


@test
def the_whitespace_that_ends_a_command_is_not_part_of_its_last_word():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        # a tab separates words as a space does, so a tab at the end, after a carriage return, is trimmed like one
        d.expect("param_set 0 gain 0.5000\r\t", "resp 0")
        # read as bytes: a carriage return the worker was sent must not be taken for the end of a line of the log
        with open(log, "rb") as f:
            got = [l.split(b" ", 1)[1] for l in f.read().split(b"\n") if b" param_set " in l]
        check(got == [b"param_set 0 gain 0.5000"], "the worker gets the command without its trailing whitespace: %r" % got)
    finally:
        d.close()


@test
def a_state_root_that_does_not_exist_yet_is_made_and_the_add_answers():
    """issue 180: a configured state_root is created at start; an add used to answer -503 with nothing in the log"""
    base = tempfile.mkdtemp(prefix="plugin-hostd-root.")
    root = os.path.join(base, "run")
    d = daemon(conf={"state_root": root})
    try:
        d.expect("add fake:a 0", "resp 0")
        check(os.path.isdir(os.path.join(root, "plugin-hostd")), "the daemon's directory is under the new root")
    finally:
        d.close()
        shutil.rmtree(base, ignore_errors=True)


@test
def placement_own_default_and_pool():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1 own", "resp 1")
        d.expect("add fake:c 2 pool:p", "resp 2")
        d.expect("add fake:d 3 pool:p", "resp 3")
        d.expect("add fake:e 4 default", "resp 4")
        w = d.workers()
        by_inst = {tuple(v["inst"]): v for v in w.values()}
        check(set(by_inst) == {(0,), (1,), (2, 3), (4,)}, "workers hold %s" % sorted(by_inst))
        check(by_inst[(2, 3)]["place"] == "pool:p" and by_inst[(0,)]["place"] == "own", "places %s" % w)
        pids = {v["pid"] for v in w.values()}
        check(len(pids) == 4 and all(alive(p) for p in pids), "four processes, all alive")
        d.expect("add fake:x 9 pool:bad!name", resp("PLACEMENT_INVALID"))
        d.expect("add fake:x 9 pool:", resp("PLACEMENT_INVALID"))
        d.expect("add fake:a 0", "resp -2")
        d.expect("add fake:x 10000", "resp -1")
    finally:
        d.close()


@test
def lv2_prefix_is_stripped_and_missing_backend_refused():
    d = daemon(conf={"clap_host": "/nonexistent/omx-clap-host"})
    try:
        d.expect("add lv2:urn:test:one 0", "resp 0")
        d.expect("add clap:/x.clap#id 1", resp("NO_BACKEND"))
        check(list(d.workers().values())[0]["inst"] == [0], "only the LV2 instance has a worker")
    finally:
        d.close()


@test
def plain_verbs_pass_through_unchanged():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.7500", "resp 0")
        d.expect("param_get 0 gain", "resp 0 0.7500")
        d.expect("param_get 0 nope", "resp -103")
        d.expect("param_get 7 gain", "resp -3")
        d.expect("bypass 0 1", "resp 0")
        d.expect("param_get 0 :bypass", "resp 0 1")
        d.expect("remove 7", "resp 0")
        d.expect("remove 0", "resp 0")
        check(d.workers() == {}, "the last instance's removal retires its worker")
        d.expect("add fake:refuse 5", "resp -101")
        check(d.workers() == {}, "a worker's own refusal is passed through and nothing is left running")
    finally:
        d.close()


@test
def a_command_whose_first_argument_is_a_uri_reaches_every_worker():
    log = harness.scratch_path("plugin-hostd-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        pids = {w["pid"] for w in d.workers().values()}
        d.send("preset_show http://example.org/presets#0")
        with open(log) as f:
            got = {int(l.split(" ", 1)[0]) for l in f if l.split()[1:2] == ["preset_show"]}
        check(got == pids, "preset_show <uri> names no instance: every worker gets it, not the holder of %s: %s of %s"
              % ("instance 0", sorted(got), sorted(pids)))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


PRESET_LEARN_INSTANCE = ("preset_load 0 file:///presets/warm.preset", "preset_save 0 warm /tmp/presets warm.ttl",
                         "midi_learn 0 gain 0.0 1.0", "midi_map 0 gain 0 7 0.0 1.0", "midi_unmap 0 gain",
                         "cv_map 0 gain /cv/lfo 0.0 1.0 linear", "cv_unmap 0 gain")
PRESET_LEARN_WORLD = ("preset_show file:///presets/warm.preset", "bundle_add /usr/lib/lv2/warm.lv2",
                      "bundle_remove /usr/lib/lv2/warm.lv2 warm.ttl")


@test
def the_preset_bundle_and_learn_verbs_are_relayed_and_the_workers_answer_comes_back():
    """the host verb table requires preset_load, preset_save, preset_show, bundle_add, bundle_remove, midi_learn,
    midi_map, midi_unmap, cv_map and cv_unmap of a CLAP worker and of Zynthian: the daemon relays each one, an instance
    verb to the worker that holds the instance and the others to every worker, and passes the worker's answer back. It
    answers -902 only while the worker does"""
    for answers, want in ((True, "resp 0"), (False, "resp -902")):
        log = harness.scratch_path("plugin-hostd-log.")
        d = daemon(env={"FAKE_LOG": log, "FAKE_PRESETS_LEARN": "answer" if answers else "refuse"})
        try:
            d.expect("add clap:fake#a 0", "resp 0")
            d.expect("add clap:fake#b 1", "resp 1")
            holder = d.holder(0)[1]["pid"]
            pids = {w["pid"] for w in d.workers().values()}
            for line in PRESET_LEARN_INSTANCE:
                d.expect(line, want)
                got = {pid for pid in pids if line in sent_to(log, pid)}
                check(got == {holder}, "%s reaches the holder of 0 only: %s of %s" % (line, sorted(got), sorted(pids)))
            for line in PRESET_LEARN_WORLD:
                d.expect(line, want)
                got = {pid for pid in pids if line in sent_to(log, pid)}
                check(got == pids, "%s reaches every worker: %s of %s" % (line, sorted(got), sorted(pids)))
            if answers:
                # an instance no add made is the daemon's own answer, mod-host's ERR_INSTANCE_NON_EXISTS, and no worker is asked
                d.expect("midi_learn 9 gain 0.0 1.0", "resp -3")
                check(not any("midi_learn 9" in c for c in sent_to(log)), "no worker was asked about 9")
        finally:
            d.close()
            if os.path.exists(log):
                os.unlink(log)


@test
def preset_show_of_an_instance_answers_one_line_of_json_the_daemon_passes_on_unchanged():
    """plugin-hostd#151: the declared reply is `resp 0 <json>` (docs/presets.md, the domain plugin-hostd-protocol), and the worker's line
    comes back to the controller as it was, not rewritten into `resp 0 <carries> <name>`"""
    d = daemon(env={"FAKE_PRESETS_LEARN": "answer"})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        got = d.send("preset_show 0 warm")
        check(got.startswith("resp 0 {") and got.endswith("}"), "resp 0 and one JSON object, not <carries> <name>: %s" % got)
        body = json.loads(got[len("resp 0 "):])
        check(body == {"name": "Warm", "loadKey": "warm", "location": "file:///presets/warm.json"},
              "the worker's JSON comes back whole: %s" % got)
        d.expect("preset_show 9 warm", "resp -3")
    finally:
        d.close()


@test
def preset_show_of_an_instance_is_answered_by_the_worker_that_holds_it_whatever_another_worker_says():
    """preset_show has two forms, told apart by their number of words: preset_show <instance> <key>, plugin-hostd's,
    goes to the worker that holds the instance alone, so a worker that does not hold it (and would answer -3) is never
    asked and never answers for it"""
    log = harness.scratch_path("plugin-hostd-log.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_PRESETS_LEARN": "answer"})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("add clap:fake#b 1", "resp 1")
        check(len(d.workers()) == 2, "two workers: %s" % d.workers())
        for inst in (0, 1):
            got = d.send("preset_show %d warm" % inst)
            check(got.startswith("resp 0 {"), "preset_show %d warm is its holder's answer: %s" % (inst, got))
            holder = d.holder(inst)[1]["pid"]
            asked = {w["pid"] for w in d.workers().values() if "preset_show %d warm" % inst in sent_to(log, w["pid"])}
            check(asked == {holder}, "preset_show %d warm reaches the holder of %d only: %s" % (inst, inst, sorted(asked)))
        d.expect("preset_show x warm", "resp -902")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def preset_show_of_a_uri_is_answered_as_mod_host_answers_it_by_the_lv2_worker():
    """preset_show <uri>, mod-host's form, names no instance: every worker gets it, and the answer is mod-host's own,
    the LV2 worker's (the preset's state, no resp), whatever a worker of another format answers to it"""
    d = daemon(env={"FAKE_PRESETS_LEARN": "state"})
    try:
        # the CLAP worker first, so the LV2 worker's is not the first answer by chance
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        lv2 = [w for w in d.workers().values() if w["fmt"] == "lv2"]
        check(len(lv2) == 1 and len(d.workers()) == 2, "one CLAP and one LV2 worker: %s" % d.workers())
        got = d.send("preset_show urn:fake:preset#warm")
        check(got == "@prefix fake: <urn:fake:pid:%d> ." % lv2[0]["pid"], "the LV2 worker's answer, as it wrote it: %r" % got)
    finally:
        d.close()


@test
def preset_show_of_a_uri_the_adapter_holds_is_not_hidden_by_mod_hosts_refusal_of_a_different_world():
    """plugin-hostd#3: preset_show <uri> (mod-host's own form) used to be the lv2 row's alone to answer: an LV2
    plugin on omx-clap-host's adapter (lv2-clap) was never preferred over mod-host (lv2), even when mod-host's world
    does not hold the uri and the adapter's does. Both rows read lv2_path, so they are one world: mod-host's refusal
    of a uri it does not have must not hide the adapter's answer for the uri it does"""
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-adapter-world.")
    try:
        clap_host = os.path.join(tmp, "omx-clap-host")
        write(clap_host, ("#!/bin/sh\nexport FAKE_PRESETS_LEARN=answer\nexec %s \"$@\"\n" % FAKE).encode())
        os.chmod(clap_host, 0o755)
        log = os.path.join(tmp, "commands.log")
        d = daemon(conf={"lv2_worker": "omx-clap-host", "clap_host": clap_host}, env={"FAKE_LOG": log})
        try:
            d.expect("lv2_worker_set urn:test:mh mod-host", "resp 0")
            d.expect("add lv2:urn:test:mh 0", "resp 0")
            d.expect("add lv2:urn:test:ch 1", "resp 1")
            w0, w1 = d.holder(0)[1], d.holder(1)[1]
            check(w0["fmt"] == "lv2" and w1["fmt"] == "lv2-clap", "one instance of each lv2 row: %s %s" % (w0, w1))
            got = d.send("preset_show urn:test:ch#warm")
            check(got == "resp 0", "the adapter's answer, not mod-host's refusal of a different world: %r" % got)
        finally:
            d.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@test
def preset_show_counts_a_quoted_key_as_one_word_and_asks_the_holder_alone():
    """a key that holds a space is quoted, and is one word as the worker reads it: preset_show <instance> "<key>" is
    the instance form, the holder's to answer, not a line of four words every worker is sent"""
    log = harness.scratch_path("plugin-hostd-log.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_PRESETS_LEARN": "answer"})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("add clap:fake#b 1", "resp 1")
        check(len(d.workers()) == 2, "two workers: %s" % d.workers())
        for inst in (0, 1):
            line = 'preset_show %d "warm pad"' % inst
            got = d.send(line)
            check(got.startswith("resp 0 {"), "%s is its holder's answer: %s" % (line, got))
            holder = d.holder(inst)[1]["pid"]
            asked = {w["pid"] for w in d.workers().values() if line in sent_to(log, w["pid"])}
            check(asked == {holder}, "%s reaches the holder of %d only: %s" % (line, inst, sorted(asked)))
        d.expect('preset_show x "warm pad"', "resp -902")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def preset_show_counts_a_quoted_uri_as_one_word_and_answers_it_as_mod_host():
    """a quoted uri with a space is one word: preset_show "<uri>" is mod-host's form, the LV2 worker's answer"""
    d = daemon(env={"FAKE_PRESETS_LEARN": "state"})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        lv2 = [w for w in d.workers().values() if w["fmt"] == "lv2"]
        check(len(lv2) == 1 and len(d.workers()) == 2, "one CLAP and one LV2 worker: %s" % d.workers())
        got = d.send('preset_show "urn:fake:preset#warm pad"')
        check(got == "@prefix fake: <urn:fake:pid:%d> ." % lv2[0]["pid"], "the LV2 worker's answer, as it wrote it: %r" % got)
    finally:
        d.close()


@test
def a_client_name_with_a_space_reaches_the_worker_as_one_word():
    """the JACK client a worker makes has the whole name, at the add and at the add after a crash (#102); a name that
    needs no quotes goes as it came"""
    log = harness.scratch_path("plugin-hostd-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect('add clap:fake#a 0 own "a client \\"x\\""', "resp 0")
        d.expect("add clap:fake#b 1 own plain", "resp 1")
        os.kill(d.holder(0)[1]["pid"], signal.SIGKILL)
        want = 'add clap:fake#a 0 "a client \\"x\\""'
        wait_for(lambda: sent_to(log).count(want) == 2, "the add of a restarted worker: %s" % sent_to(log), timeout=20)
        adds = [line for line in sent_to(log) if line.startswith("add ")]
        check(sorted(set(adds)) == [want, "add clap:fake#b 1 plain"], "each name is one word: %s" % adds)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def remove_all_and_quit():
    d = daemon()
    try:
        for i in range(3):
            d.expect("add fake:a %d" % i, "resp %d" % i)
        pids = [w["pid"] for w in d.workers().values()]
        d.expect("remove -1", "resp 0")
        check(d.workers() == {}, "remove -1 leaves no worker")
        wait_for(lambda: not any(alive(p) for p in pids), "the workers to exit")
        d.expect("add fake:a 0", "resp 0")
        pid = list(d.workers().values())[0]["pid"]
        d.expect("quit", "resp 0")
        wait_for(lambda: d.proc.poll() is not None, "the daemon to exit")
        wait_for(lambda: not alive(pid), "the worker to exit with it")
    finally:
        d.close()


@test
def sigkill_of_the_daemon_takes_the_workers_with_it():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        pid = list(d.workers().values())[0]["pid"]
        d.proc.kill()
        d.proc.wait()
        wait_for(lambda: not alive(pid), "the orphaned worker to exit (PR_SET_PDEATHSIG)", 5)
    finally:
        d.close()


def one_server(name):
    """the environment of the daemons of one sound server, a server of this test's own"""
    return harness.private_server({}, "plugin-hostd-%s-%d" % (name, os.getpid()))


@test
def a_second_daemon_on_a_sound_server_does_not_start_and_names_the_first():
    """it stops with a status of its own before it reads a setting or makes a directory, and says the process and the
    port of the daemon that has the server; the first one goes on"""
    env = one_server("held")
    d = daemon(env=env)
    never = os.path.join(d.tmp, "a-second-daemons")
    try:
        d.expect("add fake:a 0", "resp 0")
        rc, out = start_refused({"descriptor_dir": never}, env=env)
        check(rc == 75, "the second daemon ends with 75: %r %r" % (rc, out))
        check("process %d, command port %d." % (d.proc.pid, d.cmd_port) in out, "it names the first one: %r" % out)
        check(harness.READY_LINE not in out and not os.path.exists(never), "it opened nothing: %r" % out)
        check(d.holder(0)[1]["state"] == "up", "the first has its worker: %s" % d.workers())
    finally:
        d.close()


@test
def two_sound_servers_have_a_daemon_each():
    a = daemon(env=one_server("one"))
    b = None
    try:
        b = daemon(env=one_server("other"))
        for d in (a, b):
            d.expect("add fake:a 0", "resp 0")
    finally:
        a.close()
        if b:
            b.close()


@test
def a_killed_daemon_leaves_its_sound_server_free_at_once():
    """with two workers up: the claim is the daemon's alone, so the next one starts at once, whatever still runs of the
    first"""
    env = one_server("killed")
    d = daemon(env=env)
    n = None
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        for w in d.workers().values():
            os.kill(w["pid"], signal.SIGSTOP)
        d.proc.kill()
        d.proc.wait()
        n = daemon(env=env)
        n.expect("add fake:a 0", "resp 0")
    finally:
        d.close()
        if n:
            n.close()


def port_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), 1).close()
        return True
    except OSError:
        return False


@test
def a_daemon_started_while_the_one_before_it_ends_waits_for_it():
    """the first closes its ports, then gives a worker that does not leave its two seconds: whoever saw the ports close starts
    the next one meanwhile, and that one has the server when the first is gone, instead of being refused"""
    env = one_server("ending")
    d = daemon(env=env)
    n = None
    try:
        d.expect("add fake:a 0", "resp 0")
        os.kill(d.holder(0)[1]["pid"], signal.SIGSTOP)
        d.proc.terminate()
        wait_for(lambda: not port_open(d.cmd_port), "the first to close its port", 5)
        check(d.proc.poll() is None, "the first is still ending its worker")
        n = daemon(env=env)
        check(d.proc.poll() is not None, "the next one started after the end of the first")
        n.expect("add fake:a 0", "resp 0")
    finally:
        d.close()
        if n:
            n.close()


@test
def a_test_daemon_whose_test_names_no_sound_server_does_not_start():
    """so no test runs its daemon on the server of whoever started it, beside the daemon there"""
    rc, out = start_refused({}, env={"PLUGIN_HOSTD_TEST_SERVER": None})
    check(rc == 1 and "PLUGIN_HOSTD_TEST_SERVER" in out, "it says what is missing: %r %r" % (rc, out))


@test
def a_test_that_is_killed_leaves_no_daemon_and_no_worker():
    code = """import signal, sys, harness
d = harness.Daemon(sys.argv[1], sys.argv[2])
d.expect("add fake:a 0", "resp 0")
print(d.proc.pid, list(d.workers().values())[0]["pid"], d.tmp, flush=True)
signal.pause()"""
    p = subprocess.Popen([sys.executable, "-c", code, EXE, FAKE], cwd=os.path.dirname(os.path.abspath(__file__)),
                         env=harness.private_server(dict(os.environ, PYTHONPATH=os.path.dirname(os.path.abspath(__file__)))),
                         stdout=subprocess.PIPE, text=True)
    pid, worker, tmp = p.stdout.readline().split()
    p.kill()
    p.wait()
    try:
        wait_for(lambda: not alive(int(pid)), "the daemon to end with its test", 5)
        wait_for(lambda: not alive(int(worker)), "the worker to end with the daemon", 5)
    finally:
        if alive(int(pid)):
            os.kill(int(pid), signal.SIGKILL)
        shutil.rmtree(tmp, ignore_errors=True)


WAITID_COUNT = os.path.abspath(os.environ.get("WAITID_COUNT_SHIM", os.path.join(os.path.dirname(FAKE), "waitid-count.so")))


@test
def an_idle_tick_asks_no_worker_whether_it_died_while_no_child_has_exited():
    """the tick asks once for every child whether one exited, and asks each worker only when one did (#368): with 24
    workers up and none dying, two seconds of ticks make no waitid of one pid, where each tick asked each of the 24;
    and a worker killed then is still found dead and started again"""
    if not os.path.exists(WAITID_COUNT):
        raise Fail("the waitid shim %s is not built: make tests/waitid-count.so" % WAITID_COUNT)
    counter = harness.scratch_path("plugin-hostd-waitid.")
    with open(counter, "wb") as f:
        f.write(b"\0" * 24)
    d = daemon(env={"LD_PRELOAD": WAITID_COUNT, "WAITID_COUNT": counter})
    try:
        mark0 = d.mark()
        for i in range(1, 25):
            d.expect("add clap:fake#idle%d %d" % (i, i), "resp %d" % i)
        # the count starts once every worker is up and the start-up's own feedback has gone quiet: a worker still starting
        # is one the tick rightly asks about (#130: red on a loaded host, green on a rerun, with a half-second pause here)
        for i in range(1, 25):
            d.wait_up(i)
        d.settle(mark0)

        def read():
            with open(counter, "rb") as f:
                return struct.unpack("@2l", f.read(16))
        pid0, all0 = read()
        time.sleep(2.0)
        pid1, all1 = read()
        check(pid1 - pid0 < 24, "waitid of one pid in 2 s with 24 workers up and none dying: %d, and of every child %d" %
              (pid1 - pid0, all1 - all0))
        check(all1 - all0 > 0, "the tick ran and asked for every child at once: %d" % (all1 - all0))
        k, w = d.holder(5)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("worker_respawned %s " % k, since=mark)
        d.wait_event("instance_restored 5 ", since=mark)
    finally:
        d.close()
        if os.path.exists(counter):
            os.unlink(counter)


@test
def a_worker_that_lost_the_race_for_its_ports_is_started_again_on_fresh_ones():
    marker = os.path.join(tempfile.mkdtemp(), "bind-failed")
    d = daemon(env={"FAKE_BIND_FAIL_ONCE": marker})
    try:
        d.expect("add fake:a 0", "resp 0")
        check(os.path.exists(marker), "positive control: the first worker did exit before it listened")
        check(d.holder(0)[1]["state"] == "up", "the instance is on a worker that is up")
    finally:
        d.close()


@test
def a_worker_that_never_listens_is_refused_after_a_bounded_number_of_starts():
    d = daemon(env={"FAKE_BIND_FAIL_ALWAYS": "1"})
    try:
        t0 = time.time()
        d.expect("add fake:a 0", resp("WORKER_SPAWN"))
        check_timing(time.time() - t0 < 3, "three quick starts, not three ready timeouts (%.1fs)" % (time.time() - t0))
    finally:
        d.close()


@test
def a_worker_that_warns_more_than_a_page_before_ready_still_starts():
    """lilv writes a warning line for every entry of the world that is no bundle, before mod-host says ready: a world
    of a few dozen stray files puts the marker past the first 4 KB of the log (plugin-hostd#105, resp -503)"""
    d = daemon(env={"FAKE_WARN_BEFORE_READY": "64"})
    try:
        t0 = time.time()
        d.expect("add fake:a 0", "resp 0")
        check_timing(time.time() - t0 < 3, "the start saw the ready line, it did not wait out the ready timeout (%.1fs)" % (time.time() - t0))
        log = open(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "%s.log" % d.holder(0)[0])).read()
        check(log.index("ready!") > 4096, "positive control: the ready line sits past the first page of the log (%d)" % log.index("ready!"))
    finally:
        d.close()


@test
def own_crash_respawns_only_that_instance_and_replays_it():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        for i, g in ((0, "0.7500"), (1, "0.2500")):
            d.expect("param_set %d gain %s" % (i, g), "resp 0")
            d.expect("param_set %d tone 0.1000" % i, "resp 0")
        d.expect("bypass 0 1", "resp 0")
        ka, wa = d.holder(0)
        kb, wb = d.holder(1)
        mark = d.mark()
        os.kill(wa["pid"], signal.SIGKILL)
        ev = d.wait_event("worker_respawned %s " % ka, since=mark)
        d.wait_event("instance_restored 0 ", since=mark)
        died = d.wait_event("worker_died %s " % ka, since=mark)
        check("signal:9" in died and died.endswith(" 0"), "the death names the signal and the instance: " + died)
        ka2, wa2 = d.holder(0)
        kb2, wb2 = d.holder(1)
        check(ka2 == ka and wa2["pid"] != wa["pid"] and wa2["state"] == "up", "instance 0 has a new process")
        check(wb2["pid"] == wb["pid"], "instance 1's process is the same one")
        d.expect("param_get 0 gain", "resp 0 0.7500")
        d.expect("param_get 0 tone", "resp 0 0.1000")
        d.expect("param_get 0 :bypass", "resp 0 1")
        d.expect("param_get 1 gain", "resp 0 0.2500")
        info = d.send("instance_info 0").split()
        check(info[:2] == ["resp", "0"] and info[4] == "up" and info[5] == "1" and info[6] == "0", "instance_info: %s" % info)
        check(not any(e.startswith("instance_quarantined") for e in d.events), "an own crash quarantines nothing")
    finally:
        d.close()


@test
def connections_are_replayed_and_disconnect_forgets():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("connect effect_0:out_1 system:playback_1", "resp 0")
        d.expect("connect effect_0:out_2 system:playback_2", "resp 0")
        d.expect("disconnect effect_0:out_2 system:playback_2", "resp 0")
        d.expect("list_connections", "resp 0 effect_0:out_1>system:playback_1")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("list_connections", "resp 0 effect_0:out_1>system:playback_1")
    finally:
        d.close()


@test
def a_connect_the_new_worker_cannot_make_yet_is_asked_again():
    # the fake refuses a connect (-205) until FAKE_CONNECT_AFTER_MS after its own start. What is proved is read from
    # events, never from a sleep: the connect the respawned worker was sent while new, its refusal and the connect
    # asked again are the worker's own log (FAKE_LOG, one "<pid> <line>" per command it received). The window is long
    # (3 s) so the replay, sent right after the restore, falls inside it on a loaded machine too; a list_connections
    # read between the restore and the retry was a race (the retry could already have landed).
    log = harness.scratch_path("plugin-hostd-fake-log.")
    after_ms = 3000
    d = daemon(env={"FAKE_CONNECT_AFTER_MS": str(after_ms), "FAKE_LOG": log})

    def connects(pid):
        if not os.path.exists(log):
            return []
        with open(log) as f:
            return [l for l in f if l.startswith("%d connect " % pid)]
    try:
        d.expect("add fake:a 0", "resp 0")
        # the first worker's own window: asked until it is past it (the daemon answers the worker's -205 while new)
        wait_for(lambda: d.send("connect effect_0:out_1 system:playback_1") == "resp 0", "the first worker to take the connect",
                 after_ms / 1000.0 + 5)
        d.expect("list_connections", "resp 0 effect_0:out_1>system:playback_1")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        _, w2 = d.holder(0)
        check(w2["pid"] != w["pid"], "the instance is held by a new worker")
        # the connection comes back, and the new worker's log shows it was asked more than once: refused while new, then
        # asked again
        wait_for(lambda: d.send("list_connections") == "resp 0 effect_0:out_1>system:playback_1", "the connection to come back",
                 after_ms / 1000.0 + 5)
        sent = connects(w2["pid"])
        check(len(sent) >= 2, "the new worker refused the connect while it was new and was asked again: %s" % sent)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_value_the_plugin_moved_itself_survives_a_respawn():
    """#7: the ledger replays what the controller set; a value the plugin moved on its own reached the daemon only as
    feedback, so no checkpoint held it and the respawned plugin came back without it"""
    d = daemon(conf={"checkpoint_ms": 300})
    try:
        ck = os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 mine 1.0000", "resp 0")
        wait_for(lambda: os.path.exists(ck), "the checkpoint of what the controller set")
        time.sleep(0.8)   # the checkpoint is taken: nothing of the controller's is dirty now
        seen = os.path.getmtime(ck)
        d.expect("param_get 0 moved=0.7500", "resp 0 0")
        wait_for(lambda: os.path.getmtime(ck) > seen or None, "a checkpoint after the plugin moved its value", timeout=5.0, timing=True)
        before = d.send("param_get 0 0")
        check(before.startswith("resp 0 "), "the plugin holds the value it moved: %s" % before)
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        check(d.send("param_get 0 0") == before, "the respawned plugin holds the value it had moved: %s, was %s" % (d.send("param_get 0 0"), before))
        check(d.send("param_get 0 mine").startswith("resp 0 "), "and the controller's own setting")
    finally:
        d.close()


@test
def replay_is_text_identical_and_state_checkpoint_is_byte_identical():
    d = daemon(conf={"checkpoint_ms": 300})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 old 9.0000", "resp 0")
        d.expect("preset_load 0 urn:preset:one", "resp 0")
        names = []
        for n in range(12):
            names.append("p%d" % n)
            d.expect("param_set 0 p%d %s" % (n, "%d.%04d" % (n, 1234 + n)), "resp 0")
        d.expect("patch_set 0 urn:ir:path /tmp/ir.wav", "resp 0")
        d.expect("bypass 0 1", "resp 0")
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "a checkpoint of instance 0")
        d.expect("param_set 0 late 5.5000", "resp 0")
        before = {n: d.send("param_get 0 " + n) for n in names + ["preset", "patch:urn:ir:path", "late", ":bypass"]}
        check(all(v.startswith("resp 0 ") for v in before.values()), "every parameter answers before: %s" % before)
        check(d.send("param_get 0 old") == "resp -103", "the preset dropped a parameter set before it")
        s1 = tempfile.mkdtemp(dir=d.tmp)
        s2 = tempfile.mkdtemp(dir=d.tmp)
        d.expect("state_save " + s1, "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        after = {n: d.send("param_get 0 " + n) for n in before}
        check(after == before, "replayed parameters differ: %s vs %s" % (before, after))
        check(d.send("param_get 0 old") == "resp -103", "the dropped parameter did not come back")
        d.expect("state_save " + s2, "resp 0")
        a = open(os.path.join(s1, "effect_0.fakestate"), "rb").read()
        b = open(os.path.join(s2, "effect_0.fakestate"), "rb").read()
        check(a == b and len(a) > 100, "state_save after the respawn is byte-identical (%d bytes)" % len(a))
    finally:
        d.close()


@test
def instance_without_state_replays_from_verbs_alone():
    d = daemon(conf={"checkpoint_ms": 300})
    try:
        d.expect("add fake:nostate 0", "resp 0")
        d.expect("param_set 0 gain 0.6000", "resp 0")
        time.sleep(0.8)
        check(not os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
              "the fake worker never writes state for it")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.6000")
    finally:
        d.close()


def refused_save_daemon(log, flag):
    """instances 0 and 1 in one worker with a checkpoint of each, then a setting of each after it while the worker
    refuses to save instance 0 (the file flag): returned once the worker answered that save"""
    d = daemon(conf={"checkpoint_ms": 300}, env={"FAKE_LOG": log, "FAKE_REFUSE_SAVE": flag})
    ckpt = os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt")
    make_pool(d, (0, 1))
    for i in (0, 1):
        d.expect("param_set %d gain 0.1000" % i, "resp 0")
    wait_for(lambda: all(os.path.exists(os.path.join(ckpt, "effect_%d.fakestate" % i)) for i in (0, 1)), "a checkpoint of each")
    pid = d.holder(0)[1]["pid"]
    time.sleep(0.8)   # nothing is dirty now
    with open(flag, "w") as f:
        f.write("0")
    seen = sent_to(log, pid).count("state_save " + ckpt)
    for i in (0, 1):
        d.expect("param_set %d gain 0.7000" % i, "resp 0")
    wait_for(lambda: sent_to(log, pid).count("state_save " + ckpt) > seen or None, "a checkpoint after the settings")
    d.expect("param_get 0 gain", "resp 0 0.7000")   # and it was answered
    return d


@test
def a_checkpoint_the_worker_refused_loses_no_setting_of_a_respawned_instance():
    """the worker's answer to the checkpoint's state_save counts: a refused one leaves the file of the checkpoint before,
    and the settings made since are replayed over it; those of an instance it did save are in its file"""
    log, flag = harness.scratch_path("plugin-hostd-fake-log."), harness.scratch_path("plugin-hostd-refuse-save.")
    d = refused_save_daemon(log, flag)
    try:
        mark = d.mark()
        os.kill(d.holder(0)[1]["pid"], signal.SIGKILL)
        for i in (0, 1):
            d.wait_event("instance_restored %d " % i, since=mark)
        for i in (0, 1):
            d.expect("param_get %d gain" % i, "resp 0 0.7000")
        sent = [c for i in (0, 1) for c in sent_to(log, d.holder(i)[1]["pid"]) if c.startswith("param_set ")]
        check(set(sent) == {"param_set 0 gain 0.7000"}, "the instance that was saved needs no replay of its settings: %s" % sent)
    finally:
        d.close()
        for f in (log, flag):
            if os.path.exists(f):
                os.unlink(f)


@test
def a_checkpoint_the_worker_refused_loses_no_setting_of_an_instance_that_moves():
    """the same for a move, which saves the instance in the worker it leaves and loads it in the one it joins"""
    log, flag = harness.scratch_path("plugin-hostd-fake-log."), harness.scratch_path("plugin-hostd-refuse-save.")
    d = refused_save_daemon(log, flag)
    try:
        was = d.holder(0)[1]["pid"]
        d.ok("place 0 own")
        wait_for(lambda: d.holder(0)[1]["pid"] not in (was, 0) and d.holder(0)[1]["state"] == "up" or None, "the instance in its own worker")
        for i in (0, 1):
            d.expect("param_get %d gain" % i, "resp 0 0.7000")
    finally:
        d.close()
        for f in (log, flag):
            if os.path.exists(f):
                os.unlink(f)


def make_pool(d, ids, name="p"):
    for i in ids:
        d.expect("add fake:m%d %d pool:%s" % (i, i, name), "resp %d" % i)
        d.expect("param_set %d gain 0.%d000" % (i, i % 10), "resp 0")


@test
def pool_callback_crash_splits_the_pool_and_the_culprit_comes_back_own():
    d = daemon(conf={"suspect_window_ms": 0})
    try:
        make_pool(d, [10, 11, 12, 13])
        w = d.workers()
        check(len(w) == 1 and w[list(w)[0]]["inst"] == [10, 11, 12, 13] and w[list(w)[0]]["place"] == "pool:p",
              "before the kill the pool holds all four: %s" % w)
        pool_k = list(w)[0]
        mark = d.mark()
        d.expect("param_set 12 crash 1", "resp 0")
        died = d.wait_event("worker_died %s " % pool_k, since=mark)
        check("signal:6" in died, "abort is signal 6: " + died)
        q = d.wait_event("instance_quarantined 12 ", since=mark)
        for i in (10, 11, 13):
            k, w = d.wait_up(i)
            check(w["place"] == "own" and w["inst"] == [i], "instance %d is back alone: %s" % (i, w))
            d.expect("param_get %d gain" % i, "resp 0 0.%d000" % (i % 10))
        info = d.send("instance_info 12").split()
        check(info[6] == "1" and int(info[5]) >= 1, "instance_info names the culprit: %s" % info)
        check(not any(e.startswith("instance_quarantined") and " %d " % i in e for e in d.events for i in (10, 11, 13)),
              "no innocent was quarantined: %s" % d.events)
        check(all(d.holder(i)[1]["pid"] != 0 for i in (10, 11, 13)), "the others run")
        k12, w12 = d.holder(12)
        check(w12["place"] == "own", "the culprit is own: %s" % w12)
    finally:
        d.close()


@test
def a_member_that_returns_with_a_callee_saved_register_changed_leaves_its_pool_with_its_state():
    """omx-clap-host put the registers back, so its own frame is whole, but the other members' state in the same process
    is not covered: the member is quarantined and goes to a worker of its own with its state, the others stay where they
    run, and a member already alone is only marked, never to be grouped again"""
    d = daemon()
    try:
        make_pool(d, [10, 11, 12])
        w = d.workers()
        pool_k = list(w)[0]
        pool_pid = w[pool_k]["pid"]
        d.expect("param_set 11 gain 0.7500", "resp 0")
        mark = d.mark()
        d.expect("param_set 11 abi_clobber 1", "resp 0")
        d.wait_event("abi_clobber 11 0x1 x19 process 2", since=mark)
        d.wait_event("instance_quarantined 11 %s" % pool_k, since=mark)
        k, w11 = d.wait_up(11)
        check(w11["place"] == "own" and w11["inst"] == [11], "the member runs alone: %s" % w11)
        d.expect("param_get 11 gain", "resp 0 0.7500")
        w = d.workers()
        check(pool_k in w and w[pool_k]["inst"] == [10, 12] and w[pool_k]["pid"] == pool_pid,
              "the others stay in the pool, the same process: %s" % w)
        for i in (10, 12):
            d.expect("param_get %d gain" % i, "resp 0 0.%d000" % (i % 10))
        check(not any(e.startswith("instance_quarantined") and (" 10 " in e or " 12 " in e) for e in d.events),
              "no other member was quarantined: %s" % d.events)
        own_pid = w11["pid"]
        mark = d.mark()
        d.expect("param_set 11 abi_clobber 1", "resp 0")
        d.wait_event("abi_clobber 11 ", since=mark)
        time.sleep(0.5)
        k2, w11 = d.holder(11)
        check(k2 == k and w11["pid"] == own_pid and not [e for e in d.events[mark:] if e.startswith("instance_quarantined")],
              "alone already: not moved again, not said again: %s %s" % (w11, d.events[mark:]))
    finally:
        d.close()


@test
def a_chain_member_that_returns_with_a_callee_saved_register_changed_leaves_the_chain_and_the_others_stay_chained():
    """quarantine splits the chain: the member goes to a worker of its own with its state, the chain's other members stay
    in the chain's worker, in order"""
    d = daemon()
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d chain:7" % (i, i), "resp %d" % i)
            d.expect("param_set %d gain 0.%d000" % (i, i), "resp 0")
        k_chain, w = list(chain_of(d, 7).items())[0]
        check(w["inst"] == [1, 2, 3], "the chain holds its three members: %s" % w)
        mark = d.mark()
        d.expect("param_set 2 abi_clobber 1", "resp 0")
        d.wait_event("instance_quarantined 2 %s" % k_chain, since=mark)
        k2, w2 = d.wait_up(2)
        check(w2["place"] == "own" and w2["inst"] == [2], "the member runs alone: %s" % w2)
        d.expect("param_get 2 gain", "resp 0 0.2000")
        wait_for(lambda: [x["inst"] for x in chain_of(d, 7).values()] == [[1, 3]] or None, "the chain without the member")
        for i in (1, 3):
            d.expect("param_get %d gain" % i, "resp 0 0.%d000" % i)
    finally:
        d.close()


@test
def every_member_that_says_abi_clobber_is_isolated_however_many_say_it_at_once():
    """twenty members in one worker (a pool raised to twenty; a plan's segment has no limit by default) report at once:
    every report between two ticks is acted on, none dropped"""
    d = daemon(conf={"pool_max": 20})
    try:
        ids = list(range(100, 120))
        make_pool(d, ids)
        w = d.workers()
        check(len(w) == 1 and list(w.values())[0]["inst"] == ids, "one worker holds the twenty: %s" % w)
        mark = d.mark()
        # one burst of twenty lines, all before the daemon's next tick
        d.expect("param_set %d abi_clobber_all 1" % ids[0], "resp 0")
        for i in ids:
            d.wait_event("instance_quarantined %d " % i, since=mark, timeout=30.0, timing=True)
        for i in ids:
            # the last left in the pool is alone where it is: quarantined, not moved
            _, w = d.wait_up(i, timeout=30.0, timing=True)
            check(w["inst"] == [i], "instance %d runs alone: %s" % (i, w))
    finally:
        d.close()


@test
def an_abi_report_of_a_removed_instance_never_reaches_the_new_instance_that_reuses_its_number():
    """the report and the remove race: whether the daemon acted on the report before the remove or the remove purged it,
    nothing of it is left once the number's quarantine is cleared: a new instance given the same number (another plugin,
    so no history of the old one applies) runs in the pool and is never quarantined. A quarantine is the number's until
    cleared, so the clear is what tells a stale report from the kept quarantine"""
    d = daemon()
    try:
        make_pool(d, [50, 51, 52])
        pool_k = list(d.workers())[0]
        d.expect("param_set 50 abi_clobber 1", "resp 0")
        d.expect("remove 50", "resp 0")
        time.sleep(0.5)
        r = d.send("quarantine_clear 50")
        check(r in ("resp 0", "resp -3"), "the clear answers 0 (it was quarantined) or -3 (it was purged first): " + r)
        mark = d.mark()
        d.expect("add fake:m53 50 pool:p", "resp 50")
        k, w = d.wait_up(50)
        time.sleep(1.0)
        check(not [e for e in d.events[mark:] if e.startswith("instance_quarantined 50 ")],
              "the new instance 50 was not quarantined: %s" % d.events[mark:])
        k, w = d.holder(50)
        check(k == pool_k and w["place"] == "pool:p" and 50 in w["inst"], "the new instance 50 runs in the pool: %s" % w)
    finally:
        d.close()


@test
def pool_in_flight_command_names_the_culprit_and_the_pool_stays_a_pool():
    d = daemon(conf={"rpc_timeout_ms": 400})
    try:
        make_pool(d, [20, 21, 22, 23])
        mark = d.mark()
        r = d.send("param_set 21 hang 1")
        check(r == resp("VERB_DROPPED"), "the controller is told its command was dropped: " + r)
        d.wait_event("instance_verb_dropped 21 param_set 21 hang 1", since=mark)
        d.wait_event("instance_quarantined 21 ", since=mark)
        # the worker it killed is said before it goes: the command, how long it waited, where each of its threads was,
        # and the daemon's own threads
        said = [l for l in d.log().splitlines() if "did not answer 'param_set 21 hang 1'" in l]
        check(len(said) == 1 and re.search(r" in [0-9]+ ms\b", said[0]) and re.search(r"its threads: [0-9]+ [A-Z] ", said[0])
              and re.search(r"the daemon's: [0-9]+ [A-Z] ", said[0]),
              "the kill says what the worker did not answer and where its threads and the daemon's were: %r" % said)
        for i in (20, 22, 23):
            k, w = d.wait_up(i)
            check(w["place"] == "pool:p" and set(w["inst"]) == {20, 22, 23}, "survivors stay pooled: %s" % w)
            d.expect("param_get %d gain" % i, "resp 0 0.%d000" % (i % 10))
        k, w = d.holder(21)
        check(w["place"] == "own", "the culprit left the pool: %s" % w)
    finally:
        d.close()


@test
def quarantined_instance_is_placed_own_until_cleared():
    # the pool's respawn waits out a backoff longer than the steps below take, so an add into the pool before its
    # instance_restored meets it in backoff every time, not one run in ten
    d = daemon(conf={"backoff_base_ms": 300, "backoff_max_ms": 300})
    try:
        make_pool(d, [30, 31])
        mark = d.mark()
        d.expect("param_set 30 crash 1", "resp 0")
        d.wait_event("instance_quarantined 30 ", since=mark)
        d.expect("remove 30", "resp 0")
        d.expect("add fake:m30 30 pool:p", "resp 30")
        k, w = d.holder(30)
        check(w["place"] == "own", "a quarantined instance asked into a pool is placed own: %s" % w)
        d.expect("remove 30", "resp 0")
        d.expect("quarantine_clear 30", "resp 0")
        d.wait_event("instance_restored 31 ", since=mark)
        d.expect("add fake:m30 30 pool:p", "resp 30")
        wait_for(lambda: d.holder(30)[1]["place"].startswith("pool:p"), "instance 30 back in the pool")
        d.expect("quarantine_clear 999", "resp -3")
        # the instance is a whole number, never what atoi makes of a word (plugin-hostd#146 1)
        d.expect("quarantine_clear 30x", "resp -902")
        d.expect("quarantine_clear abc", "resp -902")
        d.expect("quarantine_clear all", "resp 0")
    finally:
        d.close()


@test
def crash_on_add_in_a_pool_quarantines_it_and_spares_the_others():
    d = daemon()
    try:
        make_pool(d, [40, 41])
        r = d.send("add fake:crash_on_add 42 pool:p")
        check(r == "resp -102", "a worker that died instantiating answers -102: " + r)
        d.wait_event("instance_quarantined 42 ")
        for i in (40, 41):
            k, w = d.wait_up(i)
            check(w["place"] == "pool:p", "survivors are back in the pool: %s" % w)
            d.expect("param_get %d gain" % i, "resp 0 0.%d000" % (i % 10))
        d.expect("instance_info 42", "resp -3")
    finally:
        d.close()


@test
def storm_bound_is_per_placement_and_reset_rearms_it():
    d = daemon(conf={"storm_deaths": 3})
    try:
        d.expect("add fake:ok 50", "resp 50")
        d.expect("param_set 50 gain 0.5000", "resp 0")
        for _ in range(3):
            d.expect("add fake:crash_on_add 51", "resp -102")
        d.expect("add fake:crash_on_add 51", resp("GAVE_UP"))
        d.expect("add fake:ok 52", "resp 52")
        d.expect("param_get 50 gain", "resp 0 0.5000")
        d.expect("supervisor_reset all", "resp 0")
        d.expect("add fake:crash_on_add 51", "resp -102")
        d.expect("supervisor_reset w99", resp("NO_SUCH_WORKER"))
    finally:
        d.close()


@test
def crashing_own_instance_is_given_up_alone():
    d = daemon(conf={"storm_deaths": 3, "suspect_window_ms": 0})
    try:
        d.expect("add fake:ok 60", "resp 60")
        d.expect("param_set 60 gain 0.5000", "resp 0")
        d.expect("add fake:bad 61", "resp 61")
        mark = d.mark()
        d.expect("param_set 61 crash 1", "resp 0")
        gave = d.wait_event("supervisor_gave_up ", since=mark)
        k, w = d.holder(61)
        check(w["state"] == "given-up", "the crasher's placement is given up: %s" % w)
        check(gave.startswith("supervisor_gave_up %s " % k), "the event names its worker: " + gave)
        d.expect("param_get 61 gain", resp("GAVE_UP"))
        d.expect("param_get 60 gain", "resp 0 0.5000")
        d.expect("add fake:ok 62", "resp 62")
        check(d.holder(60)[1]["state"] == "up", "the neighbour is untouched")
        d.expect("supervisor_reset all", "resp 0")
        d.expect("remove 61", "resp 0")
        d.expect("instance_info 61", "resp -3")
    finally:
        d.close()


@test
def a_crash_just_after_the_reply_drops_the_verb_it_answered_and_does_not_crash_again():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.4000", "resp 0")
        mark = d.mark()
        d.expect("param_set 0 crash 1", "resp 0")
        dropped = d.wait_event("instance_verb_dropped 0 suspect:", since=mark)
        check(dropped.endswith(" param_set 0 crash 1"), "the event names the verb: " + dropped)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.4000")
        d.expect("param_get 0 crash", "resp -103")
        time.sleep(0.5)
        deaths = [e for e in d.events[mark:] if e.startswith("worker_died")]
        check(len(deaths) == 1, "the plugin does not crash again on the replay: %s" % deaths)
        check(d.holder(0)[1]["state"] == "up", "and it stays up")
        info = d.send("instance_info 0").split()
        check(info[4] == "up" and info[5] == "1", "one crash counted, not given up: %s" % info)
        check(not any(e.startswith("supervisor_gave_up") for e in d.events), "the storm bound was not spent")
    finally:
        d.close()


@test
def a_dropped_suspect_gives_back_the_value_it_replaced():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.4000", "resp 0")
        mark = d.mark()
        d.expect("param_set 0 gain 0.9000", "resp 0")
        d.expect("param_set 0 crash 1", "resp 0")
        d.wait_event("instance_verb_dropped 0 suspect:", since=mark)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.9000")
        d.expect("param_set 0 crash 0", "resp 0")
        mark = d.mark()
        d.expect("param_set 0 gain 0.2000", "resp 0")
        d.expect("param_set 0 crash 1", "resp 0")
        d.wait_event("instance_verb_dropped 0 suspect:", since=mark)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.2000")
        d.expect("param_get 0 crash", "resp 0 0")
    finally:
        d.close()


@test
def a_crash_well_after_the_reply_replays_the_verb_as_before():
    marker = harness.scratch_path("plugin-hostd-once.")
    d = daemon(env={"FAKE_CRASH_ONCE": marker, "FAKE_CRASH_AFTER_MS": "900"})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.4000", "resp 0")
        mark = d.mark()
        d.expect("param_set 0 crash 1", "resp 0")
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.4000")
        d.expect("param_get 0 crash", "resp 0 1")
        check(not any(e.startswith("instance_verb_dropped") for e in d.events), "nothing was dropped: %s" % d.events)
        check(d.holder(0)[1]["state"] == "up", "and it stays up")
        info = d.send("instance_info 0").split()
        check(info[5] == "1", "one crash counted: %s" % info)
    finally:
        d.close()
        if os.path.exists(marker):
            os.unlink(marker)


@test
def a_kill_from_outside_inside_the_window_drops_nothing():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.4000", "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.4000")
        check(not any(e.startswith("instance_verb_dropped") for e in d.events), "nothing was dropped: %s" % d.events)
    finally:
        d.close()


@test
def pool_crash_just_after_the_reply_names_the_sender_and_the_pool_stays_a_pool():
    d = daemon()
    try:
        make_pool(d, [80, 81, 82])
        mark = d.mark()
        d.expect("param_set 81 crash 1", "resp 0")
        d.wait_event("instance_verb_dropped 81 suspect:", since=mark)
        d.wait_event("instance_quarantined 81 ", since=mark)
        for i in (80, 82):
            k, w = d.wait_up(i)
            check(w["place"] == "pool:p" and set(w["inst"]) == {80, 82}, "survivors stay pooled: %s" % w)
            d.expect("param_get %d gain" % i, "resp 0 0.%d000" % (i % 10))
        d.wait_up(81)
        d.expect("param_get 81 crash", "resp -103")
        time.sleep(0.5)
        deaths = [e for e in d.events[mark:] if e.startswith("worker_died")]
        check(len(deaths) == 1, "one death, no second crash: %s" % deaths)
    finally:
        d.close()


@test
def the_verb_the_worker_died_on_is_dropped_and_not_replayed():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.4000", "resp 0")
        mark = d.mark()
        r = d.send("param_set 0 crashnow 1")
        check(r == resp("VERB_DROPPED"), "the controller is told its command was dropped: " + r)
        d.wait_event("instance_verb_dropped 0 param_set 0 crashnow 1", since=mark)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.4000")
        d.expect("param_get 0 crashnow", "resp -103")
        time.sleep(0.5)
        deaths = [e for e in d.events[mark:] if e.startswith("worker_died")]
        check(len(deaths) == 1, "the plugin does not crash again on the replay: %s" % deaths)
        check(d.holder(0)[1]["state"] == "up", "and it stays up")
        info = d.send("instance_info 0").split()
        check(info[4] == "up" and info[5] == "1", "one crash counted, not given up: %s" % info)
        check(not any(e.startswith("supervisor_gave_up") for e in d.events), "the storm bound was not spent")
    finally:
        d.close()


def at_once(d, lines, end=b"\0"):
    """the reply of each line, all of them sent in one piece before any reply is read"""
    d.sock.sendall(b"\0".join(x.encode() for x in lines) + end)
    if not end:
        d.sock.shutdown(socket.SHUT_WR)
    got = b""
    while got.count(b"\0") < len(lines):
        chunk = d.sock.recv(65536)
        if not chunk:
            break
        got += chunk
    return [x.decode() for x in got.split(b"\0")[:-1]]


@test
def lines_sent_at_once_reach_the_worker_before_it_answers_the_first():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        lines = ["preset_load 0 file:///p", "param_set 0 needs_next 1", "param_set_many 0 gain 0.5 mix 0.25",
                 "param_get 0 gain"]
        got = at_once(d, lines)
        check(got == ["resp 0", "resp 0", "resp 0", "resp 0 0.5"], "each its own answer, in order: %s" % got)
        d.expect("param_get 0 mix", "resp 0 0.25")
        got = at_once(d, ["param_set 0 gain 0.7", "param_set 9 gain 0.1", "param_set 0 mix 0.1"])
        check(got[0] == got[2] == "resp 0" and got[1].startswith("resp -"), "a refusal stays in its place: %s" % got)
    finally:
        d.close()


@test
def links_sent_at_once_reach_the_worker_before_it_answers_the_first_and_are_replayed():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        got = at_once(d, ["connect effect_0:needs_next system:playback_1", "connect effect_0:out_2 system:playback_2",
                          "connect effect_0:out_3 system:playback_3", "disconnect effect_0:out_2 system:playback_2"])
        check(got == ["resp 0"] * 4, "each its own answer: %s" % got)
        d.expect("list_connections", "resp 0 effect_0:needs_next>system:playback_1 effect_0:out_3>system:playback_3")
        # the replay sends one link at a time, which this one would refuse
        d.expect("disconnect effect_0:needs_next system:playback_1", "resp 0")
        # a link refused ahead is refused as one asked alone, and in its place
        alone = d.send("connect nobody:out nobody:in")
        got = at_once(d, ["param_set 0 gain 0.7", "connect nobody:out nobody:in", "param_set 0 mix 0.1"])
        check(got == ["resp 0", alone, "resp 0"], "as alone, %s: %s" % (alone, got))
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("list_connections", "resp 0 effect_0:out_3>system:playback_3")
    finally:
        d.close()


@test
def a_worker_that_dies_of_a_link_leaves_that_one_out_of_the_replay():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        mark = d.mark()
        got = at_once(d, ["connect effect_0:out_1 system:playback_1", "connect effect_0:crashnow system:playback_2",
                          "connect effect_0:out_3 system:playback_3"])
        check(got == ["resp 0", resp("WORKER_SPAWN"), resp("WORKER_SPAWN")], "no worker for it, nor for the next: %s" % got)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("list_connections", "resp 0 effect_0:out_1>system:playback_1")
        deaths = [e for e in d.events[mark:] if e.startswith("worker_died")]
        check(len(deaths) == 1, "one death: %s" % deaths)
    finally:
        d.close()


@test
def a_link_after_the_death_of_its_worker_leaves_the_other_worker_the_answers_of_its_own_lines():
    d = daemon()
    try:
        d.send("add fake:a 1 place=own")
        d.send("add fake:a 2 place=own")
        check(d.holder(1)[1]["pid"] != d.holder(2)[1]["pid"], "a worker for each")
        # the second link finds the first port's worker dead and goes to the other one, which refuses the third line
        got = at_once(d, ["connect effect_1:crashnow effect_2:in_1", "connect effect_1:out_2 effect_2:in_2",
                          "param_set_many 2 nope 1"])
        check(got == [resp("WORKER_SPAWN"), "resp 0", "resp -103 1"], "each its own answer: %s" % got)
        d.expect("param_get 2 nope", "resp -103")
    finally:
        d.close()


@test
def a_link_waits_for_the_lines_before_it_at_another_worker():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.send("add fake:a 1 place=own")
        d.send("add fake:a 2 place=own")
        check(d.holder(1)[1]["pid"] != d.holder(2)[1]["pid"], "a worker for each")
        d.expect("connect effect_1:out effect_2:in", "resp 0")
        # each group: the first worker is busy when the last line comes, and that line is for the second worker
        for lines in (["param_set 1 takes 200", "disconnect effect_1:out effect_2:in", "connect effect_2:out effect_1:in"],
                      ["param_set 1 takes 200", "connect effect_1:new effect_2:in", "disconnect effect_2:out effect_1:in"],
                      ["param_set 1 takes 200", "param_set 1 takes 1", "connect effect_2:muted effect_1:in"]):
            with open(log) as f:
                seen = len(f.readlines())
            got = at_once(d, lines)
            check(got == ["resp 0"] * len(lines), "each is done: %s" % got)
            with open(log) as f:
                came = [x.rstrip("\n").split(" ", 1)[1] for x in f.readlines()[seen:]]
            came = [x for x in came if x in lines]
            check(came == lines, "the workers did them in the order they were sent: %s" % came)
    finally:
        d.close()
        os.unlink(log)


@test
def lines_sent_at_once_reach_the_worker_in_one_read_and_their_answers_come_in_one():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        got = at_once(d, ["param_set 0 came_with 1", "param_set 0 gain 0.5"])
        check(got == ["resp 0", "resp 0"], "both in one read: %s" % got)
        # the second answer is 50 ms behind the first: sent alone, the first would be read alone
        d.sock.sendall(b"param_set 0 gain 0.4\0param_set 0 takes 50\0")
        first = d.sock.recv(65536)
        check(first == b"resp 0\0resp 0\0", "both answers in one read: %r" % first)
        d.expect("param_get 0 gain", "resp 0 0.4")
    finally:
        d.close()


@test
def the_values_of_a_scene_of_two_dozen_plugins_reach_the_worker_with_no_wait_between_them():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        line = "param_set_many 0 " + " ".join(["gain 0.5"] * 110)   # 1000 bytes, as a Calf plugin's values
        # the line past the first 16 KB is the one that waits for another behind it
        lines = [line] * 16 + ["param_set 0 needs_next 1"] + [line] * 7 + ["param_set 0 gain 0.7"]
        got = at_once(d, lines)
        check(got == ["resp 0"] * 25, "24 KB of lines, none held back for an answer: %s" % got)
        d.expect("param_get 0 gain", "resp 0 0.7")
    finally:
        d.close()


@test
def a_worker_that_dies_of_a_line_drops_that_one_and_those_sent_after_it_are_answered_as_after_a_death():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        mark = d.mark()
        got = at_once(d, ["param_set 0 gain 0.4", "param_set 0 crashnow 1", "param_set 0 mix 0.3", "param_get 0 mix"])
        check(got == ["resp 0", resp("VERB_DROPPED"), resp("WORKER_SPAWN"), resp("WORKER_SPAWN")],
              "dropped, and no worker yet for the others: %s" % got)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.4")
        d.expect("param_get 0 mix", "resp -103")
        d.expect("param_get 0 crashnow", "resp -103")
        deaths = [e for e in d.events[mark:] if e.startswith("worker_died")]
        check(len(deaths) == 1, "one death: %s" % deaths)
    finally:
        d.close()


@test
def more_lines_at_once_than_a_wire_takes_are_all_answered_and_so_is_a_last_one_with_no_end():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        many = " ".join(["gain 0.5 mix 0.5"] * 50)
        got = at_once(d, ["param_set_many 0 %s" % many] * 300 + ["param_set 0 gain 0.%03d" % n for n in range(300)])
        check(got == ["resp 0"] * 600, "600 answers: %d, %s" % (len(got), set(got)))
        d.expect("param_get 0 gain", "resp 0 0.299")
        got = at_once(d, ["param_set 0 gain 0.6", "param_set 0 mix 0.7"], end=b"")
        check(got == ["resp 0", "resp 0"], "the last one, with no NUL, is answered before the connection ends: %s" % got)
    finally:
        d.close()


@test
def pool_drops_the_verb_of_the_instance_it_names_and_replays_the_rest():
    d = daemon()
    try:
        make_pool(d, [70, 71, 72])
        mark = d.mark()
        r = d.send("param_set 71 crashnow 1")
        check(r == resp("VERB_DROPPED"), "dropped: " + r)
        d.wait_event("instance_verb_dropped 71 param_set 71 crashnow 1", since=mark)
        d.wait_event("instance_quarantined 71 ", since=mark)
        for i in (70, 71, 72):
            d.wait_up(i)
            d.expect("param_get %d gain" % i, "resp 0 0.%d000" % (i % 10))
        d.expect("param_get 71 crashnow", "resp -103")
        time.sleep(0.5)
        deaths = [e for e in d.events[mark:] if e.startswith("worker_died")]
        check(len(deaths) == 1, "one death, no second crash: %s" % deaths)
        check(sum(1 for e in d.events[mark:] if e.startswith("instance_verb_dropped")) == 1, "one verb dropped")
    finally:
        d.close()


@test
def policy_and_pool_config():
    d = daemon()
    try:
        d.expect("policy_set lv2 pool:x", "resp 0")
        d.expect("pool_config x 2", "resp 0")
        for i in range(3):
            d.expect("add fake:a %d default" % i, "resp %d" % i)
        places = sorted(w["place"] for w in d.workers().values())
        check(places == ["pool:x", "pool:x#2"], "a full pool opens a sibling: %s" % places)
        d.expect("add fake:o 5 own", "resp 5")
        d.expect("policy_set * own", "resp 0")
        d.expect("add fake:d 6", "resp 6")
        check(d.holder(6)[1]["place"] == "own", "the default follows the policy")
        d.expect("policy_set lv2 pool:!", resp("PLACEMENT_INVALID"))
        d.expect("policy_set midi own", "resp -902")
        d.expect("pool_config y 0", "resp -902")
        d.expect("pool_config x 2x", "resp -902")
        d.expect("pool_config x abc", "resp -902")
    finally:
        d.close()


# ---------------------------------------------------------------- core placement (docs/placement.md)

def cpu_list(text):
    """the cpus of a list as the kernel writes it, such as 0-2,5"""
    out = set()
    for part in text.split(","):
        a, _, b = part.partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return out


def allowed(pid, tid=None):
    """the cpus a process (or one of its threads) may run on, from /proc"""
    path = "/proc/%d/task/%d/status" % (pid, tid) if tid else "/proc/%d/status" % pid
    with open(path) as f:
        return cpu_list([l for l in f if l.startswith("Cpus_allowed_list")][0].split()[1])


def threads(pid):
    return [int(t) for t in os.listdir("/proc/%d/task" % pid)]


def four_cpus():
    """four cpus this test may use, lowest first: the 4-core mask of a Pi 5 on any machine that has four"""
    have = sorted(os.sched_getaffinity(0))
    check(len(have) >= 4, "the placement tests need four cpus to give the daemon a 4-core mask; this runner has %s" % have)
    return have[:4]


def reserved_cpu(cpus):
    """the cpu placement spread keeps for the daemon on a mask of cpus, read from this machine as the daemon reads it
    (src/placement.c): the least cpu_capacity, else the least cpuinfo_max_freq, the lowest cpu of a tie or of none"""
    def number(c, name):
        try:
            with open("/sys/devices/system/cpu/cpu%d/%s" % (c, name)) as f:
                v = int(f.read().split()[0])
            return v if v > 0 else 0
        except (OSError, ValueError, IndexError):
            return 0
    for name in ("cpu_capacity", "cpufreq/cpuinfo_max_freq"):
        caps = {c: number(c, name) for c in cpus}
        if all(caps.values()):
            return min(cpus, key=lambda c: (caps[c], c))
    return min(cpus)


def audio_of(cpus):
    return set(cpus) - {reserved_cpu(cpus)}


def cores_of(d, insts):
    """the core worker_list reports for the worker of each instance, and the one its process is pinned to"""
    out = []
    for i in insts:
        _, w = d.wait_up(i)
        out.append((w["core"], allowed(w["pid"])))
    return out


@test
def three_workers_on_a_four_core_mask_each_run_on_all_three_audio_cores_and_the_daemon_on_the_reserved_one():
    """placement spread, the default: the cpu of least capacity in the daemon's mask (the lowest of a tie) is the
    reserved core, the daemon and every
    thread of it are pinned there, and every worker is pinned to all the audio cores, never to one core of its own: a
    chain of workers linked in series hops core to core, and each hop onto a core of its own is a cold wakeup
    (docs/placement.md, 1100 xruns in 48-worker chains at 96 kHz/64 against 3 for jalv). Three audio threads fit the
    three audio cores, so nothing is lent"""
    cpus = four_cpus()
    audio, rsv = audio_of(cpus), reserved_cpu(cpus)
    d = daemon(cpus=cpus)
    try:
        for n in range(3):
            d.expect("add fake:%d %d" % (n, n), "resp %d" % n)
        got = cores_of(d, range(3))
        check(got == [(None, audio)] * 3, "each worker on all the audio cores %s, no core of its own: %s" % (sorted(audio), got))
        pid = d.proc.pid
        check(all(allowed(pid, t) == {rsv} for t in threads(pid)), "every thread of the daemon is on cpu %d: %s" %
              (rsv, [(t, allowed(pid, t)) for t in threads(pid)]))
        # a worker that is respawned is on the audio cores again
        _, w = d.holder(0)
        os.kill(w["pid"], signal.SIGKILL)
        wait_for(lambda: d.holder(0)[1]["pid"] != w["pid"] and d.holder(0)[1]["state"] == "up", "worker of 0 respawned")
        check(cores_of(d, [0]) == [(None, audio)], "the respawned worker is on the audio cores again: %s" % cores_of(d, [0]))
    finally:
        d.close()


def masks(d, insts):
    """the mask of every thread of the worker of each instance, one set per thread"""
    out = []
    for i in insts:
        _, w = d.wait_up(i)
        out.append([allowed(w["pid"], t) for t in threads(w["pid"])])
    return out


@test
def a_fourth_audio_thread_on_three_audio_cores_borrows_the_reserved_core_and_gives_it_back():
    """plugin-hostd#447: four instruments in workers of their own on a Pi 5's three audio cores ran two to a core, and
    the period's DSP load doubled (16.4 % against 9.4 % for omx-clap-host on four cores, Surge XT at 192 kHz/256). While
    the audio threads (one per instance, one per chain) outnumber the audio cores, every worker the policy pins, every
    thread of it, is on the audio cores and the reserved one; the daemon stays on the reserved core; and once the
    threads fit again they are back on the audio cores (docs/placement.md, Lending the reserved core)"""
    cpus = four_cpus()
    audio, rsv = audio_of(cpus), reserved_cpu(cpus)
    every = set(cpus)
    d = daemon(cpus=cpus)
    try:
        for n in range(3):
            d.expect("add fake:%d %d" % (n, n), "resp %d" % n)
        check(cores_of(d, range(3)) == [(None, audio)] * 3, "three threads fit the audio cores: %s" % cores_of(d, range(3)))
        d.expect("add fake:3 3", "resp 3")
        wait_for(lambda: all(m == [every] * len(m) for m in masks(d, range(4))),
                 "every thread of the four workers on the audio cores and the reserved one %s: %s" % (sorted(every), masks(d, range(4))))
        check(cores_of(d, range(4)) == [(None, every)] * 4, "worker_list still names no core: %s" % d.workers())
        pid = d.proc.pid
        check(all(allowed(pid, t) == {rsv} for t in threads(pid)), "the daemon stays on cpu %d: %s" %
              (rsv, [(t, allowed(pid, t)) for t in threads(pid)]))
        # a respawn while the core is lent starts with the lent mask
        _, w = d.holder(1)
        os.kill(w["pid"], signal.SIGKILL)
        wait_for(lambda: d.holder(1)[1]["pid"] != w["pid"] and d.holder(1)[1]["state"] == "up", "worker of 1 respawned")
        check(cores_of(d, [1]) == [(None, every)], "the respawned worker borrows the reserved core too: %s" % cores_of(d, [1]))
        # one worker fewer: three threads fit, every worker goes back to the audio cores
        d.expect("remove 3", "resp 0")
        wait_for(lambda: all(m == [audio] * len(m) for m in masks(d, range(3))),
                 "back on the audio cores %s: %s" % (sorted(audio), masks(d, range(3))))
    finally:
        d.close()


@test
def a_pool_counts_one_audio_thread_per_instance():
    """the count that lends the reserved core is of audio threads, not of workers: a pool's worker runs one JACK client
    per instance, so two in a pool and two of their own are four threads in three workers on three audio cores, and
    the reserved core is lent"""
    cpus = four_cpus()
    audio = audio_of(cpus)
    every = set(cpus)
    d = daemon(cpus=cpus)
    try:
        d.expect("add fake:0 0 pool:p", "resp 0")
        d.expect("add fake:1 1 pool:p", "resp 1")
        d.expect("add fake:2 2", "resp 2")
        check(cores_of(d, range(3)) == [(None, audio)] * 3, "three threads fit: %s" % cores_of(d, range(3)))
        d.expect("add fake:3 3", "resp 3")
        wait_for(lambda: cores_of(d, range(4)) == [(None, every)] * 4, "two pooled and two own are four threads: %s" % d.workers())
    finally:
        d.close()


@test
def audio_cores_names_the_cores_and_a_core_outside_the_mask_refuses_the_start():
    cpus = four_cpus()
    d = daemon(cpus=cpus, conf={"audio_cores": "%d,%d" % (cpus[2], cpus[3])})
    try:
        for n in range(2):
            d.expect("add fake:%d %d" % (n, n), "resp %d" % n)
        check(cores_of(d, range(2)) == [(None, {cpus[2], cpus[3]})] * 2, "each worker on the two audio cores: %s" % d.workers())
        pid = d.proc.pid
        check(all(allowed(pid, t) == {cpus[0], cpus[1]} for t in threads(pid)), "the daemon on the other two: %s" %
              [allowed(pid, t) for t in threads(pid)])
        # a third thread on two audio cores: the reserved ones, both, are lent; the daemon stays on them alone
        d.expect("add fake:2 2", "resp 2")
        wait_for(lambda: cores_of(d, range(3)) == [(None, set(cpus))] * 3, "three workers on all four cpus: %s" % d.workers())
        check(all(allowed(pid, t) == {cpus[0], cpus[1]} for t in threads(pid)), "the daemon still on its two")
    finally:
        d.close()
    # a cpu outside the daemon's mask, a word that is no cpu list, a range with no end
    for bad in ("%d" % (cpus[3] + 1), "x", "%d-" % cpus[1]):
        try:
            daemon(cpus=cpus, conf={"audio_cores": bad}).close()
        except Fail as e:
            check("audio_cores" in str(e), "the refusal names the setting: %s" % e)
        else:
            raise Fail("audio_cores %s started a daemon" % bad)


@test
def a_known_cost_pins_no_worker_to_a_core_of_its_own():
    """qualification records at group_rate and group_quantum, one of 60 % of a core and four of 10 %: the costs place no
    worker on a core of its own, every worker is on one mask, the ones with no record as well: six audio threads on three
    audio cores, so the audio cores and the reserved one lent (plugin-hostd#447)"""
    cpus = four_cpus()
    p = Plugins()
    d = p.daemon(conf={"require_pins": 0}, cpus=cpus)
    try:
        # ns per sample at 48 kHz: 12500 is 60 % of one core, 2083 is 10 %
        for n, ns in ((1, 12500), (2, 2083), (3, 2083), (4, 2083), (5, 2083)):
            record_for(d, "org.openmixer.fault.%d" % n, ns)
        for n in range(1, 6):
            d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
        d.expect("add fake:x 6", "resp 6")
        wait_for(lambda: cores_of(d, range(1, 7)) == [(None, set(cpus))] * 6,
                 "every worker on the audio cores and the lent one: %s" % cores_of(d, range(1, 7)))
    finally:
        d.close()
        p.close()


@test
def an_isolated_plugin_gets_a_worker_of_its_own_placed_by_the_same_rule_and_a_segment_stays_one_worker():
    """plugin-hostd#231: 1 and 2 in-process and 3 isolated plan as [1 2] [3]: the segment is one worker on one core, the
    isolated member a worker of its own on another, and plan and plan_get say where"""
    cpus = four_cpus()
    p = Plugins()
    d = p.daemon(conf=dict(DOWN_CONF, pin_mode="first-use"), cpus=cpus)
    try:
        for n in (1, 2):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        d.expect(pin_n(p, 3, "isolated"), "resp 0")
        for n in (1, 2, 3):
            d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
        check(cores_of(d, (1, 2, 3)) == [(None, audio_of(cpus))] * 3, "three own workers on the audio cores: %s" % d.workers())
        # a plan places members that are not running (the planner design v2.1, slice (a))
        down(d, (1, 2, 3))
        cores = expect_plan(d, "plan 1 1 2 3", "resp 0 1,2;3")
        seg = plan_of(d, 1)[0]
        _, w3 = d.wait_up(3)
        check(seg["inst"] == [1, 2] and w3["place"] == "own", "one worker for the segment, one for the isolated: %s" % d.workers())
        # the segment's new worker is on the audio cores as every other, and no member has a core of its own
        check(seg["core"] is None and w3["core"] is None and allowed(seg["pid"]) == audio_of(cpus) and
              allowed(w3["pid"]) == audio_of(cpus), "cores: %s" % d.workers())
        check(cores == "-,-;-", "plan names no core for any member: %s" % cores)
        r = d.send("plan_get 1")
        check(r.split()[-1] == cores and "3:verdict-isolated" in r, "plan_get ends in the same cores: %s" % r)
    finally:
        d.close()
        p.close()


@test
def the_owner_client_reads_every_typed_reply_and_feedback_line_the_daemon_writes():
    """plugin-hostd-protocol#17, #19: the owner's Python client reads, by the table alone, what this daemon writes:
    worker_list, instance_info, plan, plan_get, estimate and hello's replies, and every feedback line of the run"""
    from plugin_hostd_protocol import Protocol  # plugin-hostd-protocol's package, installed: this tree keeps no codec
    proto = Protocol()
    cpus = four_cpus()
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"}, cpus=cpus)

    def read(line, verb):
        w = d.send(line).split()
        check(w[0] == "resp" and int(w[1]) >= 0, "%s -> %s" % (line, " ".join(w)))
        return proto.read_reply(verb, w[2:], int(w[1]))
    try:
        for n in (1, 2):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        d.expect(pin_n(p, 3, "isolated"), "resp 0")
        for n in (1, 2, 3):
            d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
        plan = read("plan 1 1 2 3", "plan")
        check(plan == {"segments": [[1, 2], [3]], "cores": [[None, None], [None]]}, "plan read by the table: %s" % plan)
        got = read("plan_get 1", "plan_get")
        check(got["segments"] == plan["segments"] and {"instance": 3, "reason": "verdict-isolated"} in got["reasons"],
              "plan_get read by the table: %s" % got)
        workers = read("worker_list", "worker_list")["workers"]
        seen = d.workers()
        check(sorted(w["worker"] for w in workers) == sorted(seen) and
              all(w["pid"] == seen[w["worker"]]["pid"] and w["place"] == seen[w["worker"]]["place"] and
                  w["state"] == seen[w["worker"]]["state"] for w in workers),
              "worker_list read by the table: %s, the harness reads %s" % (workers, seen))
        info = read("instance_info 3", "instance_info")
        check(info["worker"] in [w["worker"] for w in workers] and info["crashes"] == 0,
              "instance_info read by the table: %s" % info)
        est = read("estimate 48000 128 %s" % clap_n(p, 1), "estimate")
        check(est["workers"] >= 1 and isinstance(est["unknown"], list), "estimate read by the table: %s" % est)
        hello = read("hello 1 tags", "hello")
        check(hello["version"] == 1 and hello["extensions"] == ["tags"], "hello read by the table: %s" % hello)
        ours = [e for e in d.events if e.split()[0] in proto.feedback and proto.feedback[e.split()[0]]["origin"] == "plugin-hostd"]
        for e in d.events:
            proto.parse(e)
        check(all(proto.parse(e).get("fields") for e in ours), "each plugin-hostd line has its fields: %s" % ours)
    finally:
        d.close()
        p.close()


@test
def placement_none_pins_nothing_and_the_option_overrides_the_file():
    cpus = four_cpus()
    for kw in ({"conf": {"placement": "none"}}, {"conf": {"placement": "spread"}, "args": ["--placement=none"]}):
        d = daemon(cpus=cpus, **kw)
        try:
            d.expect("add fake:a 0", "resp 0")
            d.expect("add fake:b 1", "resp 1")
            check(cores_of(d, (0, 1)) == [(None, set(cpus))] * 2, "%s: the workers keep the daemon's mask: %s" % (kw, cores_of(d, (0, 1))))
            check(allowed(d.proc.pid) == set(cpus), "%s: the daemon is not pinned" % kw)
        finally:
            d.close()
    for kw in ({"conf": {"placement": "wide"}}, {"args": ["--placement=wide"]}):
        try:
            daemon(cpus=cpus, **kw).close()
        except Fail as e:
            check("placement" in str(e), "the refusal names the setting: %s" % e)
        else:
            raise Fail("placement wide started a daemon")


@test
def a_format_given_cpus_by_worker_env_is_not_moved_by_the_policy():
    cpus = four_cpus()
    d = daemon(cpus=cpus)
    try:
        d.expect("add fake:a 0", "resp 0")
        check(cores_of(d, [0]) == [(None, audio_of(cpus))], "placed on the audio cores: %s" % d.workers())
        d.expect("worker_env lv2 %d,%d -" % (cpus[2], cpus[3]), "resp 0")
        wait_for(lambda: cores_of(d, [0]) == [(None, {cpus[2], cpus[3]})], "the running worker on worker_env's cpus, no core")
        d.expect("add fake:b 1", "resp 1")
        check(cores_of(d, [1]) == [(None, {cpus[2], cpus[3]})], "a new worker of the format too: %s" % d.workers())
    finally:
        d.close()


def can_lower():
    """whether this identity may give a process a nice below the one it has (CAP_SYS_NICE, or RLIMIT_NICE reaching it),
    asked of the kernel: a root without CAP_SYS_NICE, as in a container, cannot"""
    p = subprocess.Popen(["sleep", "30"])
    try:
        os.setpriority(os.PRIO_PROCESS, p.pid, os.getpriority(os.PRIO_PROCESS, p.pid) - 1)
        return True
    except PermissionError:
        return False
    finally:
        p.kill()
        p.wait()


@test
def worker_env_reaches_new_and_running_workers():
    cpus = sorted(os.sched_getaffinity(0))
    own = os.getpriority(os.PRIO_PROCESS, 0)   # the daemon's nice is the test's
    if own + 2 > 19:
        # the running worker is raised 2 above the nice it has, at least the test's own: a run already at nice 18 or 19
        # (a box under a suite lock) has no room for it; named, never a red that is the runner's and not the daemon's
        raise harness.Skip("the test runs at nice %d, which leaves no room above it (19 the highest)" % own)

    def applied(nice, current=own):
        """a daemon that cannot lower a nice cannot give a worker one below the one the worker has: its own, for a new worker"""
        return nice if can_lower() else max(nice, current)

    d = daemon()
    try:
        d.expect("worker_env lv2 %d 5" % cpus[0], "resp 0")
        d.expect("add fake:a 0", "resp 0")
        pid = d.holder(0)[1]["pid"]

        def stat():
            f = open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()
            allowed = [l for l in open("/proc/%d/status" % pid) if l.startswith("Cpus_allowed_list")][0].split()[1]
            return int(f[16]), allowed
        check(stat() == (applied(5), str(cpus[0])), "a new worker has nice %d and cpu %d: %s" % (applied(5), cpus[0], stat()))
        # the daemon says so when a nice is not applied, and only then
        kept = "worker_env: worker %d keeps nice" % pid
        check((kept in d.log()) == (applied(5) != 5), "a nice 5 not applied is logged, one applied is not: %r" % d.log())
        # a nice above the one the running worker already has: raising is never refused to an unprivileged daemon,
        # so this is the only request that proves the running worker was reached, whatever nice it started at
        running_have = stat()[0]
        running_want = running_have + 2
        before = len(d.log())
        d.expect("worker_env lv2 - %d" % running_want, "resp 0")
        wait_for(lambda: stat()[0] == running_want, "the running worker's nice reaching %d" % running_want)
        check(kept not in d.log()[before:], "raising a running worker's nice is never kept: %r" % d.log()[before:])
        # lower than the worker has: only a privileged daemon can, and one that cannot says so
        have = stat()[0]
        d.expect("worker_env lv2 - %d" % (have - 1), "resp 0")
        check(stat()[0] == applied(have - 1, have), "a nice below the worker's: %s" % (stat(),))
        check(("keeps nice %d, the nice %d was not applied" % (have, have - 1) in d.log()) == (applied(have - 1, have) != have - 1),
              "a nice below the worker's is logged when it is not applied: %r" % d.log())
        d.expect("worker_env lv2 abc -", "resp -902")
        # a nice is a whole number, never 0 for a word (plugin-hostd#146 2)
        d.expect("worker_env lv2 - abc", "resp -902")
        d.expect("worker_env lv2 - 5x", "resp -902")
        d.expect("worker_env lv2 - 99", "resp -902")
        d.expect("worker_env lv2 - - 50", "resp -902")   # no fifth word: a priority is not offered
        d.expect("worker_env midi - -", "resp -902")
    finally:
        d.close()


@test
def a_nice_the_daemon_cannot_apply_is_logged():
    """the not-applied branch, made to happen on any host: a daemon started under RLIMIT_NICE 0 cannot give a worker
    a nice below its own, and says so. worker_env_reaches_new_and_running_workers sees that branch only where the
    test's identity cannot lower a nice (a container's root); a desk whose audio group may lower one (RLIMIT_NICE 39
    from limits.d) applies every nice there, and a removed log line went unseen (#68)"""
    if not harness.held_cannot_lower():
        raise harness.Skip("this identity has CAP_SYS_NICE, which RLIMIT_NICE does not bind")
    own = os.getpriority(os.PRIO_PROCESS, 0)
    if own + 3 > 19:
        raise harness.Skip("the test runs at nice %d, which leaves no room for nice %d (19 the highest)" % (own, own + 3))
    d = daemon(rlimits={resource.RLIMIT_NICE: (0, 0)})
    try:
        d.expect("worker_env lv2 - %d" % (own + 3), "resp 0")
        d.expect("add fake:a 0", "resp 0")
        pid = d.holder(0)[1]["pid"]
        nice = lambda: int(open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()[16])
        wait_for(lambda: nice() == own + 3, "the worker's nice reaching %d" % (own + 3))
        d.expect("worker_env lv2 - %d" % (own + 1), "resp 0")
        wait_for(lambda: "keeps nice %d, the nice %d was not applied" % (own + 3, own + 1) in d.log(),
                 "a nice below the worker's, which the held daemon cannot give, logged: %r" % d.log())
        check(nice() == own + 3, "the worker keeps its nice: %d" % nice())
    finally:
        d.close()


@test
def feedback_off_is_the_same_daemon():
    d = daemon(feedback=False)
    try:
        d.expect("add fake:a 0", "resp 0")
        _, w = d.holder(0)
        os.kill(w["pid"], signal.SIGKILL)
        wait_for(lambda: d.holder(0)[1]["pid"] not in (0, w["pid"]) and d.holder(0)[1]["state"] == "up", "the respawn")
    finally:
        d.close()


# ---------------------------------------------------------------- the workers' own feedback (PHD_RELAY)

def outputs(d, inst, sym, since=0):
    """the values of every output_set line the controller got for one output, in the order it got them"""
    prefix = "output_set %d %s " % (inst, sym)
    with d.lock:
        return [float(e[len(prefix):]) for e in d.events[since:] if e.startswith(prefix)]


def counts_up(values):
    """the fake counts 0, 1, 2 ... per output and process: a lost, doubled or reordered line breaks the run"""
    return all(b == a + 1 for a, b in zip(values, values[1:]))


@test
def worker_feedback_reaches_the_controller_verbatim_and_in_order():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1 pool:p", "resp 1")
        d.expect("add fake:c 2 pool:p", "resp 2")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
        d.expect("monitor_output 2 level", "resp 1")
        d.expect("monitor_output 1 none", "resp 0")
        wait_for(lambda: len(outputs(d, 0, "gain_reduction")) >= 20 and len(outputs(d, 2, "level")) >= 20,
                 "twenty output_set lines of each monitored output")
        for inst, sym in ((0, "gain_reduction"), (2, "level")):
            v = outputs(d, inst, sym)
            check(v[0] == 0 and counts_up(v), "output_set %d %s arrives whole and in order: %s" % (inst, sym, v[:30]))
        with d.lock:
            line = next(e for e in d.events if e.startswith("output_set 0 "))
        check(line == "output_set 0 gain_reduction 0.000000", "the line is the worker's, unchanged: %r" % line)
        check(not outputs(d, 1, "none"), "an output the worker does not have sends nothing")
    finally:
        d.close()


@test
def a_respawned_worker_reports_the_same_outputs_once_each():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
        d.expect("monitor_output 0 input_level_0", "resp 1")
        wait_for(lambda: len(outputs(d, 0, "gain_reduction")) >= 5, "output_set before the kill")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        pid = d.holder(0)[1]["pid"]
        # what the dead worker wrote comes before the news of its death, the new worker's lines after it
        with d.lock:
            died = next(n for n in range(mark, len(d.events)) if d.events[n].startswith("worker_died "))
        for sym in ("gain_reduction", "input_level_0"):
            wait_for(lambda: len(outputs(d, 0, sym, died)) >= 10, "output_set %s after the respawn" % sym)
            v = outputs(d, 0, sym, died)
            check(v[0] == 0 and counts_up(v), "%s starts again from its first value, once: %s" % (sym, v[:30]))
        with open(log) as f:
            sent = [l.split(" ", 1)[1].strip() for l in f if l.startswith("%d " % pid)]
        mon = [l for l in sent if l.startswith("monitor_output")]
        check(mon == ["monitor_output 0 gain_reduction", "monitor_output 0 input_level_0"],
              "the new worker is asked for each output once: %s" % mon)
        check(sent.index(mon[0]) > sent.index(next(l for l in sent if l.startswith("add "))), "after its add: %s" % sent)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def monitor_output_off_ends_one_monitor_and_a_respawn_does_not_replay_it():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
        d.expect("monitor_output 0 input_level_0", "resp 1")
        wait_for(lambda: len(outputs(d, 0, "gain_reduction")) >= 5, "output_set before the off")
        d.expect("monitor_output_off 0 gain_reduction", "resp 0")
        # a line the worker wrote before it took the off is already on the feedback port: let it land, then count
        time.sleep(0.1)
        mark = d.mark()
        time.sleep(0.2)
        check(outputs(d, 0, "gain_reduction", mark) == [],
              "nothing more of the ended output: %s" % outputs(d, 0, "gain_reduction", mark))
        check(len(outputs(d, 0, "input_level_0", mark)) > 0, "the other monitor still reads")
        _, w = d.holder(0)
        mark2 = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark2)
        pid = d.holder(0)[1]["pid"]
        wait_for(lambda: len(outputs(d, 0, "input_level_0", mark2)) >= 5, "output_set input_level_0 after the respawn")
        time.sleep(0.2)
        check(outputs(d, 0, "gain_reduction", mark2) == [],
              "the ended monitor is not replayed into the respawn: %s" % outputs(d, 0, "gain_reduction", mark2))
        with open(log) as f:
            sent = [l.split(" ", 1)[1].strip() for l in f if l.startswith("%d " % pid)]
        mon = [l for l in sent if l.startswith("monitor_output")]
        check(mon == ["monitor_output 0 input_level_0"], "the new worker is asked only for the live monitor: %s" % mon)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def monitor_output_off_refuses_what_this_connection_did_not_monitor():
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("monitor_output_off 0 never_monitored", "resp -543")
        d.expect("monitor_output_off 9 gain_reduction", "resp -543")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
        d.expect("monitor_output_off 0 gain_reduction", "resp 0")
        d.expect("monitor_output_off 0 gain_reduction", "resp -543")
        d.expect("monitor_output_off 0", "resp -902")
        d.expect("monitor_output_off x gain_reduction", "resp -902")
        d.expect("monitor_output_off 0 gain_reduction extra", "resp -902")
    finally:
        d.close()


@test
def a_monitor_ends_with_the_connection_that_set_it():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
        wait_for(lambda: len(outputs(d, 0, "gain_reduction")) >= 5, "output_set before the disconnect")
        pid = d.holder(0)[1]["pid"]
        d.reconnect()
        mark = d.mark()
        time.sleep(0.2)
        check(outputs(d, 0, "gain_reduction", mark) == [],
              "the next connection gets nothing of the earlier connection's monitor: %s" % outputs(d, 0, "gain_reduction", mark))
        with open(log) as f:
            sent = [l.split(" ", 1)[1].strip() for l in f if l.startswith("%d " % pid)]
        check("monitor_output_off 0 gain_reduction" in sent, "the worker is told the monitor ended: %s" % sent)
        d.expect("monitor_output_off 0 gain_reduction", "resp -543")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_worker_is_read_when_no_controller_reads_the_feedback():
    """a worker whose feedback port no one reads stops on a full socket, as a real host does: the daemon reads it
    with no feedback port of its own, so the worker still answers"""
    d = daemon(feedback=False, env={"FAKE_FEEDBACK_BURST": "2000"})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("monitor_output 0 gain_reduction", "resp 1")
        time.sleep(2)
        for n in range(20):
            d.expect("param_set 0 gain 0.%d" % n, "resp 0")
        _, w = d.holder(0)
        check(alive(w["pid"]) and w["state"] == "up", "the worker is up: %s" % w)
    finally:
        d.close()


# ---------------------------------------------------------------- a controller's two connections, and none

def hang_up(d):
    """the controller goes: both its connections closed"""
    d.sock.close()
    d.fb.close()


def dial(d, port):
    """a connection to one of the daemon's ports, for a client the harness does not hold"""
    return socket.create_connection(("127.0.0.1", port), timeout=10)


def wait_taken(d, port, s):
    """Waits until the daemon holds its end of `s`: before that a connection waits in the kernel, and one closed there has
    no user any more, so accept refuses it and nothing behind accept sees it.
    PRE: s is connected to `port` of the daemon and open.
    POST: a descriptor of the daemon is its end of s, else a failure."""
    assert s.getpeername()[1] == port
    mine = s.getsockname()[1]
    def taken():
        """whether the daemon's end of s has an inode and the daemon a descriptor of it"""
        _, inode = harness.server_ends(port).get(mine, (0, 0))
        return inode and "socket:[%d]" % inode in open_files(d.proc.pid).values()
    wait_for(taken, "the daemon to take the connection from port %d" % mine)
    assert s.fileno() >= 0


def killed_and_told(d, inst):
    """the worker of `inst` is killed; the controller reads on its feedback port that the instance is back"""
    mark = d.mark()
    os.kill(d.holder(inst)[1]["pid"], signal.SIGKILL)
    d.wait_event("instance_restored %d " % inst, since=mark)


@test
def a_worker_that_dies_with_no_controller_connected_comes_back():
    """the controller is away when a plugin takes its worker down: the plugin comes back with its value at once, not when
    a controller connects again"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.7000", "resp 0")
        pid = d.holder(0)[1]["pid"]
        hang_up(d)
        os.kill(pid, signal.SIGKILL)
        wait_for(lambda: [l for l in open(log) if l.endswith(" param_set 0 gain 0.7000\n") and not l.startswith("%d " % pid)],
                 "another worker holding the plugin and its value, with no controller connected")
        d.reconnect()
        d.expect("param_get 0 gain", "resp 0 0.7000")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_connection_opened_and_closed_on_the_feedback_port_is_not_the_next_controllers():
    """something looks whether the feedback port is open and goes, with a controller connected and with none, before the
    daemon has taken its connection and while it waits behind another's: the next controller still gets its events"""
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        killed_and_told(d, 0)
        dial(d, d.fb_port).close()
        d.reconnect()
        d.expect("param_set 0 gain 0.2000", "resp 0")
        killed_and_told(d, 0)
        hang_up(d)
        dial(d, d.fb_port).close()
        d.reconnect()
        d.expect("param_set 0 gain 0.3000", "resp 0")
        killed_and_told(d, 0)
        # two connections before one client: it gets the first, and the second waits in the daemon for the next controller
        hang_up(d)
        first, second = dial(d, d.fb_port), dial(d, d.fb_port)
        client = dial(d, d.cmd_port)
        client.sendall(b"worker_list\0")
        wait_taken(d, d.fb_port, second)
        for s in (second, first, client):
            s.close()
        d.reconnect()
        d.expect("param_set 0 gain 0.4000", "resp 0")
        killed_and_told(d, 0)
    finally:
        d.close()


@test
def a_client_that_leaves_without_a_feedback_connection_keeps_no_later_controller_waiting():
    """a client sends a command, never opens the feedback port and goes, before the daemon has taken its connection or
    while the daemon waits for its feedback connection: the next controller is answered and gets its events"""
    d = daemon()
    try:
        d.expect("add fake:a 0", "resp 0")
        hang_up(d)
        s = dial(d, d.cmd_port)
        s.sendall(b"worker_list\0")
        s.close()
        d.reconnect()
        d.expect("param_set 0 gain 0.2000", "resp 0")
        killed_and_told(d, 0)
        hang_up(d)
        s = dial(d, d.cmd_port)
        s.sendall(b"worker_list\0")
        wait_taken(d, d.cmd_port, s)
        s.close()
        d.reconnect()
        d.expect("param_set 0 gain 0.3000", "resp 0")
        killed_and_told(d, 0)
    finally:
        d.close()


@test
def a_worker_that_dies_while_a_client_has_no_feedback_connection_comes_back():
    """a client sends a command and has not opened the feedback port: the daemon waits for it, and a worker that dies
    meanwhile comes back all the same"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("param_set 0 gain 0.7000", "resp 0")
        pid = d.holder(0)[1]["pid"]
        hang_up(d)
        s = dial(d, d.cmd_port)
        s.sendall(b"param_get 0 gain\0")
        time.sleep(0.2)
        os.kill(pid, signal.SIGKILL)
        wait_for(lambda: [l for l in open(log) if l.endswith(" param_set 0 gain 0.7000\n") and not l.startswith("%d " % pid)],
                 "another worker holding the plugin and its value, while the daemon waits for the feedback connection")
        fb = dial(d, d.fb_port)
        check(s.recv(64) == b"resp 0 0.7000\0", "the command is answered once the feedback port is open")
        s.close()
        fb.close()
        d.reconnect()
        d.expect("param_get 0 gain", "resp 0 0.7000")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_controller_that_does_not_read_its_feedback_is_answered_and_every_worker_is_still_read():
    """a controller stops reading its feedback port, as one that is stopped or stuck does: its commands are answered, the
    workers go on, one that dies comes back; when it reads again it gets whole lines, numbered, with a gap for those
    that were dropped, and the lines after them"""
    d = daemon(env={"FAKE_FEEDBACK_BURST": "2000"})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        hang_up(d)
        d.sock = dial(d, d.cmd_port)
        d.client = harness.plugin_hostd_client.Client(d.sock, REPLY_TIMEOUT)
        mute = dial(d, d.fb_port)
        d.expect("hello 1 seq", "resp 0 1 seq")
        d.expect("monitor_output 0 gain_reduction", "resp 1")

        def lines_dropped():
            """the relay said that the socket and the queue behind it are full; on the way there a command is answered"""
            d.expect("param_set 0 gain 0.5", "resp 0")
            return "the controller does not read its feedback port: lines are dropped" in d.log()

        # never a fixed time: how long the worker takes to fill both is the host's
        wait_for(lines_dropped, "the overflow this test needs, of the feedback port that nobody reads")
        for n in range(20):
            d.expect("param_set 0 gain 0.%02d" % n, "resp 0")
        pid = d.holder(1)[1]["pid"]
        os.kill(pid, signal.SIGKILL)
        wait_for(lambda: d.holder(1)[1]["pid"] not in (0, pid) and d.holder(1)[1]["state"] == "up", "the respawn")
        d.expect("monitor_output_off 0 gain_reduction", "resp 0")
        # it reads again: everything that waited, then the lines of what happens next
        mute.settimeout(0.5)
        buf = b""
        try:
            while True:
                buf += mute.recv(1 << 20)
        except socket.timeout:
            pass
        pid = d.holder(1)[1]["pid"]
        os.kill(pid, signal.SIGKILL)
        mute.settimeout(10)
        while b"instance_restored 1 " not in buf[-4096:] or not buf.endswith(b"\0"):
            got = mute.recv(1 << 20)
            check(got, "the feedback connection stays open")
            buf += got
        lines = buf[:-1].decode().split("\0")
        bad = [l for l in lines if not re.fullmatch(r"#[1-9][0-9]* [a-z_]+( [^ ]+)+", l)]
        check(not bad, "every line is whole: %s of %d" % (bad[:3], len(lines)))
        nums = [int(l.split(" ", 1)[0][1:]) for l in lines]
        check(all(b > a for a, b in zip(nums, nums[1:])), "the numbers go up")
        check(nums[-1] > len(nums), "the lines dropped are a gap in the numbers: %d lines, the last number %d" % (len(nums), nums[-1]))
    finally:
        d.close()


# ---------------------------------------------------------------- verbs a worker answers by instance (PHD_INSTANCE_VERBS)

VERBS = {v["name"]: v for v in harness.DECLARED["instance_verbs"]}
TRACK = 'track_info 0 "Kick \\"In\\" ñ" #FF8000 bus'
BAD_TRACK = ['track_info 0 "%s" - ' % ("x" * 256), "track_info 0 a #FF800", "track_info 0 a FF8000",
             "track_info 0 a #FF8000 aux", "track_info 0 a", 'track_info 0 "a\tb" -', "track_info x a -"]


def sent_to(log, pid=None):
    """the commands the fake workers were sent, or one worker's"""
    if not os.path.exists(log):
        return []
    with open(log, encoding="utf-8") as f:
        return [l.split(" ", 1)[1].rstrip("\n") for l in f if pid is None or l.startswith("%d " % pid)]


@test
def an_lv2_instance_is_answered_by_the_daemon_and_its_worker_never_sees_the_verbs():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        # the verbs this test drives by name must be declared; a protocol release may declare more (a minor adds rows),
        # and each of those is answered for an LV2 instance by the daemon, never by mod-host, below
        known = {"track_info", "remote_pages", "remote_page_get", "param_info", "note_input", "note_on", "note_off",
                 "all_notes_off", "preset_list", "preset_get", "show_external_ui", "hide_external_ui",
                 "node_label"}
        check((known | set(PROPERTY_VERBS)) <= set(VERBS), "declared: %s; this test drives %s" % (sorted(VERBS), sorted(known - set(VERBS))))
        d.expect("add fake:a 0", "resp 0")
        d.expect(TRACK, "resp 0")
        d.expect('track_info 0 "" -', "resp 0")
        d.expect("track_info 0 Kick #ff8000", "resp 0")
        for bad in BAD_TRACK:
            d.expect(bad, "resp -902")
        d.expect("track_info 9 a -", "resp -3")
        # mod-host sets no JACK metadata: an LV2 instance's node takes no label (#35), and the worker never hears it
        d.expect("node_label 0 Vocal 1", "resp -902")
        d.expect("node_label 9 x", "resp -3")
        d.expect("remote_pages 0", "resp 0")
        d.expect("remote_page_get 0 0", "resp -902")
        d.expect("param_set 0 gain 0.5000", "resp 0")
        d.expect("param_info 0 gain", resp("NO_PARAM_CONTRACT"))
        d.expect("param_info 0 no_such_symbol", "resp -103")
        d.expect("param_info 0 :bypass", "resp -103")
        d.expect("remote_pages 9", "resp -3")
        d.expect("param_info 9 gain", "resp -3")
        # 2 to the 32: cut to an int it would name instance 0
        d.expect("param_info 4294967296 gain", "resp -3")
        # the property verbs are answered from the bundle, and a plugin no bundle holds has no property
        d.expect("property_list 0", "resp 0")
        d.expect("property_info 0 0", "resp -106")
        d.expect("property_get 0 label", "resp -106")
        d.expect('property_set 0 label "x"', "resp -106")
        # a verb the protocol declares past those: mod-host has no answer of its own, so the daemon refuses it for an
        # LV2 instance as an invalid operation, and the worker never hears it (checked with the rest below)
        for verb in sorted(set(VERBS) - known - set(PROPERTY_VERBS)):
            d.expect("%s 0" % verb, "resp -902")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("remote_pages 0", "resp 0")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0] in VERBS]
        check(got == [], "mod-host learns none of the verbs, before or after a respawn: %s" % got)
        check(any(c.startswith("add ") for c in sent_to(log, d.holder(0)[1]["pid"])), "the respawned worker got its add")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


PORTS_URI = "urn:openmixer:test:ports"
PORTS_DIR = os.path.join(ROOT, "tests", "fixtures")
PROPS_URI = "urn:openmixer:test:props"
PROPERTY_VERBS = ("property_list", "property_info", "property_get", "property_set")


@test
def an_lv2_instance_on_mod_host_lists_its_properties_as_the_adapter_presents_them():
    """the text properties of the bundle, as omx-clap-host's LV2 adapter presents them: patch:writable lv2:Parameters of
    range atom:Path or atom:String, in the order of their URIs; the property's lv2:symbol, else the URI's tail with every
    other character '_' and a leading digit prefixed '_'; its rdfs:label, else its URI; rw when also patch:readable, else
    w. mod-host is never asked"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log}, conf={"lv2_path": PORTS_DIR})
    try:
        d.expect("add lv2:%s 0" % PROPS_URI, "resp 0")
        d.expect("property_list 0", "resp 4")
        d.expect("property_info 0 0", 'resp 0 _2nd string rw "Second"')
        d.expect("property_info 0 1", 'resp 0 gain_file path rw "Gain file"')
        d.expect("property_info 0 2", 'resp 0 note string w "%s#note"' % PROPS_URI)
        d.expect("property_info 0 3", 'resp 0 title_text string rw "Title \\"T\\""')
        d.expect("property_info 0 4", "resp -106")
        d.expect("property_info 0 -1", "resp -902")
        d.expect("property_info 0 x", "resp -902")
        d.expect("property_list 9", "resp -3")
        d.expect("property_info 9 0", "resp -3")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0] in VERBS or c.startswith("patch_")]
        check(got == [], "mod-host is asked nothing: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_property_of_an_lv2_instance_on_mod_host_is_set_and_read_through_its_patch_verbs():
    """property_set is mod-host's patch_set of the property's URI, the value one quoted word; a value mod-host's line cannot
    carry (a quote or a backslash), a relative path, a symbol that is none, are refused and mod-host hears nothing.
    property_get is mod-host's patch_get, its value the one the patch_set line on mod-host's feedback port carries,
    quoted-escaped; one that is not readable is -107, and a plugin that does not answer is -902"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log}, conf={"lv2_path": PORTS_DIR})
    gain, title = PROPS_URI + "#gainfile", PROPS_URI + "#title-text"
    try:
        d.expect("add lv2:%s 0" % PROPS_URI, "resp 0")
        d.expect('property_set 0 gain_file "/var/lib/a b.wav"', "resp 0")
        d.expect('property_set 0 title_text "Sala A"', "resp 0")
        d.expect('property_set 0 note ""', "resp 0")
        d.expect('property_set 0 title_text "Sala \\"A\\""', "resp -108")
        d.expect('property_set 0 title_text "a \\\\ b"', "resp -108")
        d.expect('property_set 0 gain_file "rel/a.wav"', "resp -108")
        d.expect('property_set 0 nope "x"', "resp -106")
        d.expect('property_set 0 gain_file', "resp -902")
        d.expect('property_set 9 gain_file "/a"', "resp -3")
        d.expect("property_get 0 gain_file", 'resp 0 "/var/lib/a b.wav"')
        d.expect("property_get 0 title_text", 'resp 0 "Sala A"')
        # what the plugin holds, whatever set it: mod-host's own patch_set, a quote in it as mod-host reads one, and a backslash
        d.expect('patch_set 0 %s "Sala \\"B\\" \\ 2"' % title, "resp 0")
        d.expect("property_get 0 title_text", 'resp 0 "Sala \\"B\\" \\\\ 2"')
        d.expect("property_get 0 note", "resp -107")
        d.expect("property_get 0 nope", "resp -106")
        d.expect("property_get 9 note", "resp -3")
        d.expect("property_get 0 _2nd", "resp -902")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0] in VERBS or c.startswith("patch_")]
        check(got == ['patch_set 0 %s "/var/lib/a b.wav"' % gain, 'patch_set 0 %s "Sala A"' % title,
                      'patch_set 0 %s#note ""' % PROPS_URI, "patch_get 0 %s" % gain, "patch_get 0 %s" % title,
                      'patch_set 0 %s "Sala \\"B\\" \\ 2"' % title, "patch_get 0 %s" % title,
                      "patch_get 0 %s#2nd" % PROPS_URI],
              "mod-host gets the patch verbs, and no property verb, nor a line the daemon refused: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_property_set_on_mod_host_is_replayed_the_latest_per_property_after_the_state():
    """the patch_set a property_set became is kept per property (replace-keyed): a respawned mod-host gets each property
    once, its latest value, in the order first set, after the checkpoint's state_load, and the checkpoint drops none"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    d = daemon(conf={"checkpoint_ms": 300, "lv2_path": PORTS_DIR}, env={"FAKE_LOG": log})
    gain, title = PROPS_URI + "#gainfile", PROPS_URI + "#title-text"
    try:
        d.expect("add lv2:%s 0" % PROPS_URI, "resp 0")
        d.expect('property_set 0 gain_file "/var/lib/a.wav"', "resp 0")
        d.expect('property_set 0 title_text "Sala A"', "resp 0")
        d.expect('property_set 0 gain_file "/var/lib/b.wav"', "resp 0")
        d.expect('property_set 0 gain_file "c.wav"', "resp -108")
        d.expect("param_set 0 gain 0.6000", "resp 0")
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "a checkpoint of instance 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        patches = [c for c in sent if c.startswith("patch_set ")]
        check(patches == ['patch_set 0 %s "/var/lib/b.wav"' % gain, 'patch_set 0 %s "Sala A"' % title],
              "each property once, its latest value, in the order first set: %s" % patches)
        verbs = [c.split(" ", 1)[0] for c in sent]
        check("state_load" in verbs and verbs.index("state_load") < sent.index(patches[0]),
              "after the checkpoint's state_load: %s" % sent)
        d.expect("property_get 0 gain_file", 'resp 0 "/var/lib/b.wav"')
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log}, conf={"lv2_path": PORTS_DIR})
    try:
        d.expect("add lv2:%s 0" % PORTS_URI, "resp 0")
        # a pg:group is a page, the control inputs of a group in index order: a further page for each 8 past the first, the
        # ports in no group one page of their own, an output and a notOnGUI port in none
        d.expect("remote_pages 0", "resp 5")
        d.expect("remote_page_get 0 0", 'resp 0 0 "" "Dynamics" threshold ratio attack knee_mode sidechain - - -')
        d.expect("remote_page_get 0 1", 'resp 0 1 "" "Tone \\"EQ\\"" low high - - - - - -')
        d.expect("remote_page_get 0 2", 'resp 0 2 "" "Controls" makeup loose - - - - - -')
        d.expect("remote_page_get 0 3", 'resp 0 3 "" "Bands" b1 b2 b3 b4 b5 b6 b7 b8')
        d.expect("remote_page_get 0 4", 'resp 0 4 "" "Bands 2" b9 - - - - - - -')
        d.expect("remote_page_get 0 5", "resp -902")
        d.expect("remote_page_get 0 -1", "resp -902")
        d.expect("remote_page_get 0 x", "resp -902")
        d.expect("remote_page_get 0", "resp -902")
        d.expect("remote_pages 9", "resp -3")
        d.expect("remote_page_get 9 0", "resp -3")
        # the unit and scale of a port, its range and default, its symbol; the unit is the standard id, PARAM_UNITS' const
        # (plugin-hostd#215 D1): `none` for a port that states none, `percent` for units:pc, `kHz` for units:khz
        d.expect("param_info 0 threshold", 'resp 0 "dB" linear -60 0 -18 0 threshold')
        d.expect("param_info 0 ratio", 'resp 0 "none" log 1 20 4 0 ratio')
        d.expect("param_info 0 attack", 'resp 0 "ms" linear 0.1 100 10 0 attack')
        d.expect("param_info 0 knee_mode", 'resp 0 "none" stepped 0 2 1 1 knee_mode')
        d.expect("param_info 0 sidechain", 'resp 0 "none" stepped 0 1 0 1 sidechain')
        d.expect("param_info 0 low", 'resp 0 "Hz" linear 20 400 80 0 low')
        d.expect("param_info 0 reduction", 'resp 0 "dB" linear 0 24 0 0 reduction')
        d.expect("param_info 0 b1", 'resp 0 "percent" linear 0 1 0.5 0 b1')
        d.expect("param_info 0 b2", 'resp 0 "kHz" linear 0 1 0.5 0 b2')
        # a unit the daemon has no word for and a port with no range are the worker's -511; what is no control port is -103
        d.expect("param_info 0 high", resp("NO_PARAM_CONTRACT"))
        d.expect("param_info 0 loose", resp("NO_PARAM_CONTRACT"))
        d.expect("param_info 0 in", "resp -103")
        d.expect("param_info 0 no_such_symbol", "resp -103")
        d.expect("param_info 0 :bypass", "resp -103")
        d.expect("param_info 9 threshold", "resp -3")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0] in VERBS]
        check(got == [], "mod-host learns none of the verbs: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


TTL_HEADS = "@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
STRAY = "<urn:t:other> rdfs:seeAlso <http://x.org/>> .\n"


def one_port_bundle(top, data, manifest_ends="", data_ends=""):
    """x.lv2 in `top`: one plugin with the port `g`, whose data file the manifest names `data`; the texts end as told."""
    path = os.path.join(top, "x.lv2")
    os.mkdir(path)
    open(os.path.join(path, "x.so"), "w").close()
    with open(os.path.join(path, "manifest.ttl"), "w") as f:
        f.write(TTL_HEADS + "<urn:t:p> a lv2:Plugin ; lv2:binary <x.so> ; rdfs:seeAlso <%s> .\n" % data + manifest_ends)
    with open(os.path.join(path, urllib.parse.unquote(data)), "w") as f:
        f.write(TTL_HEADS + "<urn:t:p> lv2:port [ a lv2:InputPort , lv2:ControlPort ; lv2:index 0 ; lv2:symbol \"g\" ; lv2:name \"G\" ;\n"
                "  lv2:minimum 0.0 ; lv2:maximum 2.0 ; lv2:default 0.5 ] .\n" + data_ends)


def an_lv2_port_is_answered(**bundle):
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as top:
        one_port_bundle(top, **bundle)
        d = daemon(conf={"lv2_path": top})
        try:
            d.expect("add lv2:urn:t:p 0", "resp 0")
            d.expect("param_info 0 g", 'resp 0 "none" linear 0 2 0.5 0 g')
            d.expect("remote_page_get 0 0", 'resp 0 0 "" "Controls" g - - - - - - -')
        finally:
            d.close()


@test
def a_closing_bracket_too_many_in_a_bundle_s_manifest_leaves_the_daemon_answering():
    an_lv2_port_is_answered(data="x.ttl", manifest_ends=STRAY)


@test
def a_closing_bracket_too_many_in_a_bundle_s_data_file_leaves_the_daemon_answering():
    an_lv2_port_is_answered(data="x.ttl", data_ends=STRAY)


@test
def the_ports_of_a_bundle_are_read_from_a_data_file_with_a_space_in_its_name():
    an_lv2_port_is_answered(data="my%20plugin.ttl")


PORT = ("<%s> lv2:port [ a lv2:InputPort , lv2:ControlPort ; lv2:index 0 ; lv2:symbol \"g\" ; lv2:name \"G\" ;\n"
        "  lv2:minimum 0.0 ; lv2:maximum %s ; lv2:default 0.5 ] .\n")


def two_plugin_bundle(top):
    """two.lv2 in `top` with the plugins urn:t:p and urn:t:q; p's port `g` ends at 2.0 and stands in p.ttl, which a question
    reads, q's at 5.0 in q.ttl. Answers the bundle."""
    path = os.path.join(top, "two.lv2")
    os.mkdir(path)
    write(os.path.join(path, "x.so"), b"")
    write(os.path.join(path, "manifest.ttl"), (TTL_HEADS + "".join(
        "<urn:t:%s> a lv2:Plugin ; lv2:binary <x.so> ; rdfs:seeAlso <%s.ttl> .\n" % (n, n) for n in "pq")).encode())
    for n, most in (("p", "2.0"), ("q", "5.0")):
        write(os.path.join(path, n + ".ttl"), (TTL_HEADS + PORT % ("urn:t:" + n, most)).encode())
    return path


@test
def an_lv2_plugin_s_description_is_read_once_for_all_that_is_asked_of_it():
    """a controller asks for the pages, each page and each control after an add, hundreds of questions for a large
    plugin; the daemon's one loop read the whole bundle for each of them, 80 s for a multiband compressor"""
    if not os.path.exists(OPEN_COUNT):
        raise Fail("the open-count shim %s is not built: make tests/open-count.so" % OPEN_COUNT)
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as top:
        two_plugin_bundle(top)
        count = os.path.join(top, "opens.log")
        d = daemon(conf={"lv2_path": top}, env={"LD_PRELOAD": OPEN_COUNT, "OPEN_COUNT_LOG": count, "OPEN_COUNT_ROOT": top})
        try:
            d.expect("add lv2:urn:t:p 0", "resp 0")
            d.expect("param_info 0 g", 'resp 0 "none" linear 0 2 0.5 0 g')
            since = os.path.getsize(count)
            for _ in range(5):
                d.expect("remote_pages 0", "resp 1")
                d.expect("remote_page_get 0 0", 'resp 0 0 "" "Controls" g - - - - - - -')
                d.expect("param_info 0 g", 'resp 0 "none" linear 0 2 0.5 0 g')
                d.expect("property_list 0", "resp 0")
            with open(count) as f:
                f.seek(since)
                read = [l for l in f.read().splitlines() if l.startswith("%d " % d.proc.pid) and l.endswith("/p.ttl")]
            check(not read, "20 more questions read the plugin's data file %d times" % len(read))
        finally:
            d.close()


@test
def a_changed_data_file_of_a_bundle_and_another_plugin_of_it_are_answered_from_their_own_text():
    """the description the daemon keeps is the plugin's own and the one its files hold now: replaced, written over, gone
    and there again, and with the other plugin of the bundle asked in between"""
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as top:
        data = os.path.join(two_plugin_bundle(top), "p.ttl")
        d = daemon(conf={"lv2_path": top})

        def most(n, value):
            d.expect("param_info %d g" % n, 'resp 0 "none" linear 0 %s 0.5 0 g' % value)
        try:
            d.expect("add lv2:urn:t:p 0", "resp 0")
            d.expect("add lv2:urn:t:q 1", "resp 1")
            for _ in range(2):
                most(0, "2")
                most(1, "5")
            most(0, "2")
            write(data + ".new", (TTL_HEADS + PORT % ("urn:t:p", "3.0")).encode())
            os.replace(data + ".new", data)
            most(0, "3")
            time.sleep(0.05)
            with open(data, "r+") as f:
                f.write(TTL_HEADS + PORT % ("urn:t:p", "4.0"))
            most(0, "4")
            os.rename(data, data + ".away")
            d.expect("remote_pages 0", "resp 0")
            os.rename(data + ".away", data)
            most(0, "4")
        finally:
            d.close()


@test
def a_clap_instance_is_routed_to_its_worker_and_its_reply_passed_through():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect(TRACK, "resp 0")
        d.expect("remote_pages 0", "resp 2")
        d.expect("remote_page_get 0 0", 'resp 0 7 "Main" "Page \\"A\\"" 0 2 - - - - - -')
        d.expect("remote_page_get 0 2", "resp -902")
        d.expect("param_info 0 0", "resp 0 ms linear 1 2000 350 1 time_ms")
        # a parameter the worker holds no contract for is -511, passed through as the worker said it; a symbol that is no parameter is -103
        d.expect("param_info 0 1", resp("NO_PARAM_CONTRACT"))
        d.expect("param_info 0 2", "resp -103")
        for bad in BAD_TRACK:
            d.expect(bad, "resp -902")
        d.expect("remote_pages 9", "resp -3")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0] in VERBS]
        check(got == [TRACK, "remote_pages 0", "remote_page_get 0 0", "remote_page_get 0 2", "param_info 0 0",
                      "param_info 0 1", "param_info 0 2"], "the worker gets each verb as sent, and no line the daemon refused: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def every_property_set_is_replayed_the_latest_per_symbol_after_the_state():
    """the ledger keeps property_set per instance and symbol (replace-keyed, omx-clap#15): a respawned worker gets
    back every symbol it was given, each its latest value, in the order the symbols were first set, after the
    checkpoint's state_load, and a checkpoint drops none of them; a refused set is not kept, a removed instance's are
    gone"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    d = daemon(conf={"checkpoint_ms": 300}, env={"FAKE_LOG": log})
    first_file, label, file = ('property_set 0 file "/var/lib/a.wav"', 'property_set 0 label "Sala \\"A\\" \\\\ 1"',
                               'property_set 0 file "/var/lib/b.wav"')
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect(first_file, "resp 0")
        d.expect(label, "resp 0")
        d.expect(file, "resp 0")
        d.expect('property_set 0 readonly "x"', "resp -107")
        d.expect("property_list 0", "resp 1")
        d.expect("param_set 0 gain 0.6000", "resp 0")
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "a checkpoint of instance 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        props = [c for c in sent if c.startswith("property_")]
        check(props == [file, label], "each symbol once, its latest value, in the order first set: %s" % props)
        verbs = [c.split(" ", 1)[0] for c in sent]
        check("state_load" in verbs and props and verbs.index("state_load") < sent.index(props[0]),
              "after the checkpoint's state_load: %s" % sent)
        d.expect("remove 0", "resp 0")
        d.expect("add clap:fake#a 0", "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check(not [c for c in sent if c.startswith("property_")], "a removed instance's properties are gone: %s" % sent)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def track_info_is_replayed_once_after_the_add_and_before_the_state():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(conf={"checkpoint_ms": 300}, env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("track_info 0 Old #000000", "resp 0")
        d.expect(TRACK, "resp 0")
        d.expect("remote_pages 0", "resp 2")
        d.expect("param_set 0 gain 0.6000", "resp 0")
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "a checkpoint of instance 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        first = [c.split(" ", 1)[0] for c in sent][:3]
        check(first == ["add", "track_info", "state_load"], "add, then track_info, then the state: %s" % sent)
        check([c for c in sent if c.startswith("track_info")] == [TRACK], "the latest track_info, once: %s" % sent)
        check(not [c for c in sent if c.split(" ", 1)[0] in ("remote_pages", "remote_page_get", "param_info")],
              "a query is never replayed: %s" % sent)
        d.expect("remove 0", "resp 0")
        d.expect("add clap:fake#a 0", "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check(not [c for c in sent if c.startswith("track_info")], "a removed instance's track_info is gone: %s" % sent)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)



@test
def a_preset_load_supersedes_the_properties_set_before_it_and_a_later_one_replays_after_it():
    """R-111 with a preset: a preset load replaces the plugin's state, so the property_set lines before it are dropped
    from the ledger, as the state verbs before it are; one set after it replays after it. Instance 0 checkpoints after
    its preset load (the state holds what the preset left), instance 1 ("nostate") never writes state, so its preset
    load stays in the verb tail: a respawned worker is given its preset load first, then the property set after it"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("add clap:fake#nostate 1", "resp 1")
        d.expect('property_set 0 sample "/a/before.wav"', "resp 0")
        d.expect("preset_load 0 file:///presets/one.lv2", "resp 0")
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "the checkpoint after instance 0's preset load")
        d.expect('property_set 1 sample "/b/before.wav"', "resp 0")
        d.expect("preset_load 1 file:///presets/two.lv2", "resp 0")
        d.expect('property_set 1 sample "/b/after.wav"', "resp 0")
        # each instance has a worker of its own: each is killed, and what its respawned worker is given is read
        mark = d.mark()
        for n in (0, 1):
            os.kill(d.holder(n)[1]["pid"], signal.SIGKILL)
        for n in (0, 1):
            d.wait_event("instance_restored %d " % n, since=mark)
        of = lambda n: [c for c in sent_to(log, d.holder(n)[1]["pid"]) if c.split(" ")[1:2] == [str(n)]]
        check(not [c for c in of(0) if c.startswith("property_set ")],
              "instance 0: the property set before its preset load is not replayed over the state: %s" % of(0))
        one = [c for c in of(1) if c.startswith(("preset_load ", "property_set "))]
        check(one == ["preset_load 1 file:///presets/two.lv2", 'property_set 1 sample "/b/after.wav"'],
              "instance 1: its preset load, then only the property set after it: %s" % of(1))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


def preset_daemon(log, **conf):
    """a daemon with instances 0 to 2 in one worker; answers it, that worker's pid and how many saves it was asked for"""
    d = daemon(conf=conf, env={"FAKE_LOG": log})
    make_pool(d, (0, 1, 2))
    pid = d.holder(0)[1]["pid"]
    time.sleep(0.5)
    return d, pid, lambda: len([c for c in sent_to(log, pid) if c.startswith("state_save ")])


@test
def a_scenes_presets_are_saved_once_after_the_last_and_a_worker_that_dies_before_that_is_given_them_again():
    """a checkpoint saves every instance of a worker, so one for each preset of a scene cost as many saves as presets, each
    before the next preset's answer (plugin-hostd#198): one follows the last. Until it does the ledger holds the presets"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    d, pid, saves = preset_daemon(log)
    try:
        before = saves()
        for k in range(9):
            d.expect("preset_load %d file:///presets/%d.lv2" % (k % 3, k), "resp 0")
        wait_for(lambda: saves() > before, "the checkpoint after the presets")
        time.sleep(0.5)
        check(saves() - before <= 2, "9 presets loaded in a row asked for %d saves" % (saves() - before))
        for n in range(3):
            d.expect("preset_load %d file:///presets/last%d.lv2" % (n, n), "resp 0")
        mark = d.mark()
        os.kill(pid, signal.SIGKILL)
        for n in range(3):
            d.wait_event("instance_restored %d " % n, since=mark)
            given = sent_to(log, d.holder(n)[1]["pid"])
            check("preset_load %d file:///presets/last%d.lv2" % (n, n) in given, "instance %d has its preset: %s" % (n, given))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def no_checkpoint_is_taken_while_commands_come():
    """a scene's commands waited for the checkpoint of the scene before it, half a millisecond in the middle of a switch
    (plugin-hostd#198): it waits for a tick with no command of any kind, and comes then"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    # a busy machine may leave a gap between two commands: a pause is far longer than one here
    d, pid, saves = preset_daemon(log, idle_ms=400)
    try:
        time.sleep(1)
        before, end = saves(), time.monotonic() + 0.7
        d.expect("preset_load 0 file:///presets/one.lv2", "resp 0")
        while time.monotonic() < end:
            d.send("param_get 1 gain")
            time.sleep(0.005)
        check(saves() == before, "%d saves while commands came every 5 ms for 0.7 s" % (saves() - before))
        wait_for(lambda: saves() > before, "the checkpoint once they stopped")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def presets_that_never_pause_are_saved_all_the_same():
    """the checkpoint waits for the presets that follow, and a second at most: a surface that steps through presets without a
    pause does not keep it off"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    # a busy machine may leave a gap between two presets: a pause is longer than the limit here
    d, pid, saves = preset_daemon(log, idle_ms=1200)
    try:
        before, end, k = saves(), time.monotonic() + 4, 0
        while time.monotonic() < end and saves() == before:
            d.expect("preset_load 0 file:///presets/%d.lv2" % k, "resp 0")
            k += 1
        check(saves() > before, "no save in 4 s of %d presets in a row" % k)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def property_set_keeps_the_latest_of_each_symbol_and_replays_them_after_the_state():
    """R-111: the ledger keeps one property_set per instance and symbol, the latest; a checkpoint does not drop it, and a
    respawned worker is given each after the state, in the order its symbol was first set; a set the worker refused is
    not kept, and a removed instance's are gone"""
    log = tempfile.mktemp(prefix="plugin-hostd-fake-log.")
    d = daemon(conf={"checkpoint_ms": 300}, env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("add clap:fake#b 1", "resp 1")
        d.expect('property_set 0 sample "/a/one.wav"', "resp 0")
        d.expect('property_set 0 title "first"', "resp 0")
        d.expect('property_set 1 sample "/b/one.wav"', "resp 0")
        d.expect('property_set 0 sample "/a/two.wav"', "resp 0")
        d.expect('property_set 0 readonly_path "/a/x.wav"', "resp -107")
        d.expect("param_set 0 gain 0.6000", "resp 0")
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "a checkpoint of instance 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        verbs = [c.split(" ", 1)[0] for c in sent]
        props = [c for c in sent if c.startswith("property_set ")]
        check(props == ['property_set 0 sample "/a/two.wav"', 'property_set 0 title "first"'],
              "the latest of each symbol, once, in the order each was first set, and no other instance's: %s" % sent)
        check("state_load" in verbs and "property_set" in verbs and verbs.index("state_load") < verbs.index("property_set"),
              "the properties after the state: %s" % sent)
        d.expect("remove 0", "resp 0")
        d.expect("add clap:fake#a 0", "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check(not [c for c in sent if c.startswith("property_set")], "a removed instance's properties are gone: %s" % sent)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)

# a display session the daemon's workers would put a window on; the fake shows nothing, it only answers
DISPLAY_ENV = {"WAYLAND_DISPLAY": "wayland-plugin-hostd-test", "DISPLAY": None}


@test
def the_window_verbs_go_to_the_worker_that_holds_the_instance_and_its_resp_comes_back():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env=dict(DISPLAY_ENV, FAKE_LOG=log))
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("add clap:fake#nowindow 1 pool:p", "resp 1")
        d.expect("add fake:lv2 2", "resp 2")
        d.expect("show_external_ui 0", "resp 0")
        d.expect("hide_external_ui 0", "resp 0")
        d.expect("show_external_ui 1", "resp -404 hosting.window.unsupported")
        d.expect("show_external_ui 2", "resp -902")
        d.expect("hide_external_ui 2", "resp -902")
        d.expect("show_external_ui 9", "resp -3")
        d.expect("hide_external_ui 9", "resp -3")
        d.expect("show_external_ui 0 x", "resp -902")
        pid0, pid1, pid2 = (d.holder(n)[1]["pid"] for n in (0, 1, 2))
        window = lambda pid: [c for c in sent_to(log, pid) if c.split(" ", 1)[0].endswith("_external_ui")]
        check(window(pid0) == ["show_external_ui 0", "hide_external_ui 0"], "instance 0's worker got both: %s" % window(pid0))
        check(window(pid1) == ["show_external_ui 1"], "instance 1's worker got its show, and nothing else: %s" % window(pid1))
        check(pid2 not in (pid0, pid1) and window(pid2) == [], "mod-host's worker is sent neither: %s" % window(pid2))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_shown_window_is_shown_again_after_a_respawn_and_a_hidden_one_is_not():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(conf={"checkpoint_ms": 300}, env=dict(DISPLAY_ENV, FAKE_LOG=log))
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("show_external_ui 0", "resp 0")
        d.expect("show_external_ui 0", "resp 0")
        d.expect("param_set 0 gain 0.6000", "resp 0")
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "a checkpoint of instance 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        verbs = [c.split(" ", 1)[0] for c in sent]
        check([c for c in sent if c.split(" ", 1)[0].endswith("_external_ui")] == ["show_external_ui 0"],
              "the respawned worker shows the window once: %s" % sent)
        check(verbs.index("show_external_ui") > verbs.index("state_load") > verbs.index("add"),
              "after the add and after the state: %s" % sent)
        d.expect("hide_external_ui 0", "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check(not [c for c in sent if c.startswith("show_external_ui")], "a hidden window is not shown again: %s" % sent)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_daemon_with_no_display_refuses_the_window_verbs_and_sends_the_worker_nothing():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log, "DISPLAY": None, "WAYLAND_DISPLAY": ""})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("show_external_ui 0", "resp -902 hosting.window.no-display")
        d.expect("hide_external_ui 0", "resp -902 hosting.window.no-display")
        d.expect("show_external_ui 9", "resp -3")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0].endswith("_external_ui")]
        check(got == [], "no worker is sent a window verb: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def remote_pages_changed_from_a_worker_reaches_the_controller():
    d = daemon()
    try:
        d.expect("add clap:fake#a 3", "resp 3")
        mark = d.mark()
        d.expect("param_set 3 pages_changed 1", "resp 0")
        check(d.wait_event("remote_pages_changed ", since=mark) == "remote_pages_changed 3",
              "the worker's line, unchanged: %s" % d.events[mark:])
    finally:
        d.close()


LINE_LIMIT = 1024 * 1024  # src/relay.c: the longest worker line the relay passes on


@test
def a_worker_line_too_long_to_relay_is_dropped_whole():
    d = daemon()
    try:
        d.expect("add clap:fake#a 3", "resp 3")
        # just over the limit, and sizes that do and do not land on the relay buffer's doubling
        for size in (LINE_LIMIT + 1, LINE_LIMIT + 32 * 1024, LINE_LIMIT + 200 * 1024, LINE_LIMIT + 600 * 1024,
                     LINE_LIMIT * 3 // 2, 2 * LINE_LIMIT):
            mark = d.mark()
            d.expect("param_set 3 long_line %d" % size, "resp 0")
            check(d.wait_event("remote_pages_changed ", since=mark) == "remote_pages_changed 3",
                  "the line after the %d-byte one, unchanged" % size)
            with d.lock:
                # an empty line is a piece too: the end of a 2 MiB line whose start filled the relay buffer
                pieces = ["%d bytes" % len(e) for e in d.events[mark:] if e.startswith("x") or not e]
            check(not pieces, "no piece of a %d-byte line reaches the controller: %s" % (size, pieces))
        # the longest line relayed arrives whole
        mark = d.mark()
        d.expect("param_set 3 long_line %d" % LINE_LIMIT, "resp 0")
        check(d.wait_event("remote_pages_changed ", since=mark) == "remote_pages_changed 3",
              "the line after the %d-byte one, unchanged" % LINE_LIMIT)
        with d.lock:
            lines = [len(e) for e in d.events[mark:] if e.startswith("x")]
        check(lines == [LINE_LIMIT], "a line of exactly %d bytes arrives whole: %s" % (LINE_LIMIT, lines))
    finally:
        d.close()


# ---------------------------------------------------------------- presets, gestures, values the plugin moved, suggested pages

FROM_PLUGIN = ("param_gesture ", "param_set ", "remote_page_suggest ")


def from_plugin(d, since):
    return [e for e in d.events[since:] if e.startswith(FROM_PLUGIN)]


@test
def presets_are_listed_by_a_clap_worker_and_an_lv2_instance_on_mod_host_answers_no_list():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("preset_list 0", "resp 2")
        d.expect("preset_get 0 0", 'resp 0 "file:///presets/warm.clap-preset" "Warm"')
        d.expect("preset_get 0 1", 'resp 0 urn:fake:bright "Bright \\"B\\""')
        d.expect("preset_get 0 2", "resp -902")
        d.expect("preset_list 9", "resp -3")
        d.expect("add fake:a 1", "resp 1")
        d.expect("preset_list 1", resp("NO_PRESET_LIST"))
        d.expect("preset_get 1 0", resp("NO_PRESET_LIST"))
        got = [c for c in sent_to(log) if c.startswith("preset_")]
        check(got == ["preset_list 0", "preset_get 0 0", "preset_get 0 1", "preset_get 0 2"],
              "the clap worker gets each as sent, mod-host none: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_clap_worker_is_started_with_clap_path_so_browsing_a_plugin_outside_the_default_does_not_answer_104():
    """plugin-hostd#3: Surge XT CLAP on Zynthian, pinned at /usr/local/lib/clap, answered preset_list -104
    (ERR_HOST_INVALID_PRESET_URI): an add never searches clap_path (the plugin's own path is given directly), so the
    daemon never set CLAP_PATH for the worker, and the worker's own preset browsing, which does search it, found
    nothing there. clap_path is this fixture's own directory, as it would hold the Pi's /usr/local/lib/clap once
    configured; the fake answers -104 in its place unless CLAP_PATH holds it"""
    p = Plugins()
    try:
        d = p.daemon(conf={"pin_mode": "first-use"}, env={"FAKE_PRESET_NEEDS_CLAP_PATH": p.dir})
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            d.expect("pin_accept %s" % p.clap_uri, "resp 0")
            d.expect("preset_list 0", "resp 2")
        finally:
            d.close()
    finally:
        p.close()


@test
def preset_save_of_an_lv2_instance_writes_a_pset_bundle_a_standard_lv2_loader_reads_back():
    """plugin-hostd#3: preset_save of an LV2 instance is mod-host's own five-word grammar, `<instance> <dir> <file
    name> <label>`; what the worker writes there is a standard LV2 pset bundle (docs/presets.md), never this tree's
    own org.openmixer.preset. A standard LV2 host's preset loader (lilv) reads the bundle back by its own rdf:type
    and label, not by a format of ours"""
    try:
        import lilv
    except ImportError:
        print("     skip: python3-lilv is not installed")
        return
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-lv2-preset.")
    try:
        d = daemon(env={"FAKE_PRESETS_LEARN": "answer"})
        try:
            d.expect("add fake:a 0", "resp 0")
            d.expect('preset_save 0 %s warm "Warm Pad"' % tmp, "resp 0")
        finally:
            d.close()
        bundle = os.path.join(tmp, "warm.lv2")
        check(os.path.exists(os.path.join(bundle, "manifest.ttl")),
              "the worker's bundle, dir/<file name>.lv2: %s" % (os.listdir(tmp) if os.path.isdir(tmp) else tmp))
        world = lilv.World()
        world.load_bundle(world.new_file_uri(None, bundle + "/"))
        rdf_type = world.new_uri("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        preset_class = world.new_uri("http://lv2plug.in/ns/ext/presets#Preset")
        presets = list(world.find_nodes(None, rdf_type, preset_class))
        check(len(presets) == 1, "one standard LV2 preset in the bundle, not our own file format: %s" % presets)
        label = world.get(presets[0], world.new_uri("http://www.w3.org/2000/01/rdf-schema#label"), None)
        check(str(label) == "Warm Pad", "labelled as preset_save's own word asked: %r" % label)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@test
def a_gesture_the_value_it_moved_and_a_suggested_page_reach_the_controller_unchanged_and_in_order():
    d = daemon()
    try:
        d.expect("add clap:fake#a 3", "resp 3")
        mark = d.mark()
        d.expect("param_set 3 gesture 0.7000", "resp 0")
        wait_for(lambda: len(from_plugin(d, mark)) >= 4, "the plugin's four lines")
        check(from_plugin(d, mark) == ["param_gesture 3 0 begin", "param_set 3 0 0.7000", "param_gesture 3 0 end",
                                       "remote_page_suggest 3 8"], "as the worker wrote them: %s" % d.events[mark:])
        # an ended gesture is not ended again when its worker dies
        _, w = d.holder(3)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 3 ", since=mark)
        # (the replay of the cue writes its own begin and end again: only an end without its begin is the daemon's)
        seen = d.events[mark:]
        check(seen.count("param_gesture 3 0 end") == seen.count("param_gesture 3 0 begin"), "no gesture to end: %s" % seen)
    finally:
        d.close()


@test
def a_value_the_plugin_moved_by_itself_reaches_the_controller_and_a_controllers_value_writes_no_feedback():
    """parameter feedback: a worker reports a value its plugin moved by itself (automation, an LFO, a preset load) as
    mod-host's param_set feedback line, and the daemon relays each one as written and in order. A value a controller
    set is answered and nothing more: a worker that reports nothing makes the daemon write no line of its own"""
    d = daemon()
    try:
        d.expect("add clap:fake#a 3", "resp 3")
        d.expect("add clap:fake#b 4", "resp 4")
        mark = d.mark()
        for line in ("param_set 3 0 0.5", "param_set 4 0 0.75", "bypass 3 1", "preset_load 4 urn:fake:bright"):
            d.expect(line, "resp 0")
        d.expect("param_set 3 moves 0.6000", "resp 0")
        wait_for(lambda: len(from_plugin(d, mark)) >= 2, "the two values the plugin moved")
        d.settle(mark)
        check(from_plugin(d, mark) == ["param_set 3 0 0.6000", "param_set 3 0 0.25"],
              "the plugin's values only, as written and in order, none for the controller's: %s" % d.events[mark:])
    finally:
        d.close()


@test
def a_gesture_its_worker_did_not_end_is_ended_by_the_daemon_before_worker_died():
    d = daemon()
    try:
        d.expect("add clap:fake#a 3", "resp 3")
        d.expect("add clap:fake#b 4", "resp 4")
        mark = d.mark()
        d.expect("param_set 3 hold 1", "resp 0")
        d.expect("param_set 4 hold 1", "resp 0")
        d.wait_event("param_gesture 4 0 begin", since=mark)
        d.wait_event("param_gesture 3 0 begin", since=mark)
        _, w = d.holder(3)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        died = d.wait_event("worker_died ", since=mark)
        seen = d.events[mark:]
        check("param_gesture 3 0 end" in seen and seen.index("param_gesture 3 0 end") < seen.index(died),
              "the held gesture ends before the death is told: %s" % seen)
        check("param_gesture 4 0 end" not in seen, "another worker's gesture is not touched: %s" % seen)
        # a removed instance's worker goes too: its held gesture ends
        mark = d.mark()
        d.expect("remove 4", "resp 0")
        d.wait_event("param_gesture 4 0 end", since=mark)
    finally:
        d.close()


@test
def a_gesture_of_a_removed_instance_is_ended_once_though_its_pool_worker_stays():
    d = daemon()
    try:
        d.expect("add clap:fake#a 3 pool:p", "resp 3")
        d.expect("add clap:fake#a 5 pool:p", "resp 5")
        mark = d.mark()
        d.expect("param_set 5 hold 1", "resp 0")
        d.wait_event("param_gesture 5 0 begin", since=mark)
        pid = d.holder(5)[1]["pid"]
        mark = d.mark()
        d.expect("remove 5", "resp 0")
        d.wait_event("param_gesture 5 0 end", since=mark)
        check(d.holder(3)[1]["pid"] == pid, "the pool worker stays")
        mark = d.mark()
        d.expect("remove 3", "resp 0")
        check("param_gesture 5 0 end" not in d.events[mark:], "ended once: %s" % d.events[mark:])
    finally:
        d.close()


# ---------------------------------------------------------------- notes, and the tempo across a respawn

NOTES = ["note_on 0 0 60 100", "note_on 0 15 127 127", "note_off 0 0 60 0", "note_off 0 15 127 64", "all_notes_off 0"]
BAD_NOTES = ["note_on 0 16 60 100", "note_on 0 0 128 100", "note_on 0 0 60 0", "note_on 0 0 60 128", "note_on 0 -1 60 100",
             "note_on 0 0 60", "note_on 0 0 60 100 1", "note_on 0 0 6x 100", "note_on 0 0 60 +100", "note_off 0 0 60 128",
             "note_on 0 -0 60 100", "note_on 0 0 -0 100", "note_off 0 0 60 -0", "note_on -0 0 60 100", "note_off 0 0 60", "all_notes_off 0 0", "note_input 0 midi_in", "note_on x 0 60 100"]
NOTE_VERBS = ("note_input", "note_on", "note_off", "all_notes_off")


@test
def notes_reach_a_clap_worker_unchanged_and_an_effect_refuses_them():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#synth 0", "resp 0")
        d.expect("add clap:fake#a 1", "resp 1")
        d.expect("note_input 0", "resp 0 midi_in")
        d.expect("note_input 1", "resp 0 -")
        for line in NOTES:
            d.expect(line, "resp 0")
        for bad in BAD_NOTES:
            d.expect(bad, "resp -902")
        d.expect("note_on 1 0 60 100", resp("NO_NOTE_INPUT"))
        d.expect("all_notes_off 1", resp("NO_NOTE_INPUT"))
        d.expect("note_on 9 0 60 100", "resp -3")
        d.expect("note_input 9", "resp -3")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0] in NOTE_VERBS]
        check(got == ["note_input 0", "note_input 1"] + NOTES + ["note_on 1 0 60 100", "all_notes_off 1"],
              "each note as sent, in order, and no line the daemon refused: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_worker_whose_note_queue_is_full_answers_the_declared_code_and_the_daemon_passes_it():
    """omx-clap-host refuses a note it has no room for in the block with NOTE_QUEUE_FULL; the daemon hands the code to the
    controller unchanged and keeps nothing of the note"""
    d = daemon()
    try:
        full = resp("NOTE_QUEUE_FULL")
        check(full != resp("NO_NOTE_INPUT") and int(full.split()[1]) <= -501, "a code of its own: %s" % full)
        d.expect("add clap:fake#synth_full 0", "resp 0")
        d.expect("note_on 0 0 60 100", full)
        d.expect("note_off 0 0 60 0", full)
        d.expect("all_notes_off 0", full)
        d.expect("note_input 0", "resp 0 midi_in")
    finally:
        d.close()


@test
def notes_are_never_replayed():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#synth 0", "resp 0")
        d.expect("note_on 0 0 60 100", "resp 0")
        d.expect("param_set 0 gain 0.2500", "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check("param_set 0 gain 0.2500" in sent, "the setting is replayed: %s" % sent)
        check(not [c for c in sent if c.split(" ", 1)[0] in NOTE_VERBS], "a note is never replayed: %s" % sent)
        d.expect("note_off 0 0 60 0", "resp 0")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def an_lv2_instance_on_mod_host_answers_notes_by_jack_and_mod_host_never_sees_them():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add fake:synth 0", "resp 0")
        d.expect("note_input 0", resp("NOTES_BY_JACK"))
        for line in NOTES:
            d.expect(line, resp("NOTES_BY_JACK"))
        for bad in BAD_NOTES:
            d.expect(bad, "resp -902")
        got = [c for c in sent_to(log) if c.split(" ", 1)[0] in NOTE_VERBS]
        check(got == [], "mod-host is sent no note: %s" % got)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


SETTINGS = ["set_bpb 3", "transport 1 4 140", "set_bpm 133", "transport_sync none"]


@test
def tempo_and_transport_are_handed_to_a_respawned_worker_before_its_add():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        # before any worker: kept for the first one
        d.expect("set_bpm 99", "resp 0")
        d.expect("add clap:fake#a 0", "resp 0")
        first = sent_to(log, d.holder(0)[1]["pid"])
        check(first[:2] == ["set_bpm 99", "add clap:fake#a 0"], "a worker's first lines: the tempo, then its add: %s" % first)
        d.expect("set_bpm 120", "resp 0")
        for line in SETTINGS:
            d.expect(line, "resp 0")
        # not the grammar: passed on, answered by the worker, never kept
        for bad in ("set_bpm fast", "set_bpm", "transport 1 4", "transport x 4 120", "set_bpb 3 4"):
            d.expect(bad, "resp 0")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check(sent[:len(SETTINGS) + 1] == SETTINGS + ["add clap:fake#a 0"],
              "the latest of each, in the order last sent, before the add: %s" % sent)
        check(sum(1 for c in sent if c.startswith(("set_b", "transport"))) == len(SETTINGS), "each once: %s" % sent)
        # a worker of a new placement is handed them too
        d.expect("add clap:fake#b 1", "resp 1")
        sent = sent_to(log, d.holder(1)[1]["pid"])
        check(sent[:len(SETTINGS) + 1] == SETTINGS + ["add clap:fake#b 1"], "a new worker gets them first: %s" % sent)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_worker_lost_in_its_replay_of_the_tempo_keeps_no_socket_number_of_another_worker():
    """the sockets of the worker that died on the tempo are closed once: the numbers go to the next worker, and retiring
    the dead one leaves that worker alone"""
    fd, die = tempfile.mkstemp(prefix="fake-die-on-settings-")
    os.close(fd)
    os.unlink(die)
    d = daemon(conf={"storm_deaths": 2}, env={"FAKE_DIE_ON_SETTINGS": die})
    try:
        d.expect("set_bpm 99", "resp 0")
        d.expect("add clap:fake#a 0", "resp 0")
        k, w = d.holder(0)
        mark = d.mark()
        open(die, "w").close()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("supervisor_gave_up %s " % k, since=mark)
        os.unlink(die)
        d.expect("add clap:fake#b 1", "resp 1")
        k1, w1 = d.wait_up(1)
        mark = d.mark()
        d.expect("remove 0", "resp 0")
        d.expect("param_set 1 gain 0.2500", "resp 0")
        time.sleep(0.2)
        check(not [e for e in d.events[mark:] if e.startswith("worker_died %s " % k1)], "the other worker lives: %s" % d.events[mark:])
        k2, w2 = d.wait_up(1)
        check(k2 == k1 and w2["pid"] == w1["pid"], "the other worker has its process: %s against %s" % (w2, w1))
        d.expect("param_get 1 gain", "resp 0 0.2500")
    finally:
        d.close()
        if os.path.exists(die):
            os.unlink(die)


@test
def a_tempo_the_worker_refuses_is_kept_written_and_the_worker_still_comes_back():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_REFUSE_SETTINGS": "1"})
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        d.expect("set_bpm 133", "resp -902")
        _, w = d.holder(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check(sent[:2] == ["set_bpm 133", "add clap:fake#a 0"], "kept though refused, and handed again: %s" % sent)
        check(d.holder(0)[1]["state"] == "up", "the worker is up: %s" % d.workers())
        check("refused 'set_bpm 133': resp -902" in d.log(), "the refusal is written: %s" % d.log()[-400:])
        d.expect("param_get 0 gain", "resp -103")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


# ---------------------------------------------------------------- pins (one-contract §10, supervisor §5.8)

LV2_URI = "urn:test:pinned"


def fake_layout(default=None):
    """the layout pin of the fake's one parameter, as the fake computes it through pin.h"""
    env = dict(os.environ)
    if default is not None:
        env["FAKE_LAYOUT_DEFAULT"] = default
    return subprocess.check_output([FAKE, "-L"], env=env, text=True).strip()


class Plugins:
    """a CLAP file and an LV2 bundle on disk, and the log of every command a fake worker received"""

    def __init__(self, folder="clap"):
        self.dir = tempfile.mkdtemp(prefix="plugin-hostd-pins.")
        self.clap = os.path.join(self.dir, folder, "omx-fault.clap")
        os.makedirs(os.path.dirname(self.clap))
        write(self.clap, b"clean pad build")
        self.clap_uri = clap_address(self.clap, "org.openmixer.fault")
        self.lv2_dir = os.path.join(self.dir, "lv2")
        self.bundle = os.path.join(self.lv2_dir, "pinned.lv2")
        os.makedirs(self.bundle)
        write(os.path.join(self.bundle, "manifest.ttl"), (MANIFEST % LV2_URI).encode())
        write(os.path.join(self.bundle, "pinned.so"), b"lv2 binary")
        write(os.path.join(self.bundle, "pinned.ttl"), b"lv2:port [ lv2:index 0 ; lv2:symbol \"gain\" ] .")
        self.log = os.path.join(self.dir, "commands.log")
        self.store = os.path.join(self.dir, "state", "plugin-hostd", "pins")
        self.pins_dir = os.path.join(self.dir, "pins.d")

    def clap_pin(self, layout=None):
        return "pin_set %s omx-fault.clap=%s %s" % (self.clap_uri, sha(self.clap), layout or fake_layout())

    def lv2_pin(self, files=("manifest.ttl", "pinned.so", "pinned.ttl")):
        return "pin_set %s %s %s" % (LV2_URI, ",".join("%s=%s" % (f, sha(os.path.join(self.bundle, f))) for f in files),
                                     fake_layout())

    def daemon(self, conf=None, env=None, cpus=None):
        # strict unless a test asks for first-use; the store and the pins_dir are the test's own, never the user's or
        # the system's
        # the CLAP search path is the fixture's own directory: first use learns only inside the declared search path
        c = {"require_pins": 1, "pin_mode": "strict", "lv2_path": self.lv2_dir, "clap_path": self.dir,
             "pin_store": self.store, "pins_dir": self.pins_dir}
        c.update(conf or {})
        e = {"FAKE_LOG": self.log}
        e.update(env or {})
        return daemon(conf=c, env=e, cpus=cpus)

    def received(self):
        """(pid, command) of every command a worker received, in order"""
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [tuple(l.rstrip("\n").split(" ", 1)) for l in f if l.strip()]

    def verbs(self, word):
        return [c for _, c in self.received() if c.split()[0] == word]

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


@test
def an_unpinned_plugin_is_refused_under_strict_and_no_worker_starts():
    p = Plugins()
    d = p.daemon(conf={"require_pins": None})
    try:
        d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
        d.expect("add %s 1" % LV2_URI, resp("PIN_ABSENT"))
        d.expect("add lv2:%s 1" % LV2_URI, resp("PIN_ABSENT"))
        check(d.workers() == {}, "no worker was spawned: %s" % d.workers())
        check(p.received() == [], "no worker received anything: %s" % p.received())
        d.expect(p.clap_pin().replace(fake_layout(), "omx-layout/0:" + "0" * 64), "resp 0")
        d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
        check(p.received() == [], "a pin in a scheme this version does not know is no pin")
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("pin_clear %s" % p.clap_uri, "resp 0")
        d.expect("add %s 2" % p.clap_uri, resp("PIN_ABSENT"))
    finally:
        d.close()
    os.unlink(p.log)
    d = p.daemon(conf={"require_pins": 0})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(p.verbs("pin_expect") == [], "with require_pins 0 no pin is asked for or sent")
    finally:
        d.close()
        p.close()


def children_of(pid):
    with open("/proc/%d/task/%d/children" % (pid, pid)) as f:
        return f.read().split()


@test
def the_first_adds_worker_starts_while_the_pin_is_checked_and_one_process_serves_it():
    """an own worker's and a chain's: the process that started before the pin's answer is the worker, not one beside it. An
    add that is refused then leaves no process and no worker, and the next add is served as if nothing had been"""
    def logs(d):
        return {n for n in os.listdir(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid))) if re.match(r"w\d+\.log$", n)}

    for place in (" own", " to 9"):
        p = Plugins()
        starts = os.path.join(p.dir, "starts")
        d = p.daemon(conf={"require_pins": None}, env={"FAKE_STARTS": starts})
        try:
            if place == " to 9":
                d.expect("rack_add 9", "resp 0")
            # large enough for the process to have said it started before its check ends; the refused one is not
            write(p.clap, b"clean pad build" * (1 << 22))
            d.expect(p.clap_pin(), "resp 0")
            with open(p.clap, "rb") as f:
                whole = f.read()
            write(p.clap, b"another build")
            before = logs(d)
            d.expect("add %s 0%s" % (p.clap_uri, place), resp("PIN_BINARY_MISMATCH"))
            check(len(logs(d) - before) == 1, "a process was started ahead of the answer (%s)" % place)
            check(children_of(d.proc.pid) == [], "it left with the refusal: %s" % children_of(d.proc.pid))
            check(d.workers() == {}, "no worker is listed: %s" % d.workers())
            check(p.received() == [], "it was sent nothing: %s" % p.received())
            write(p.clap, whole)
            write(starts, b"")
            check(d.send("add %s 0%s" % (p.clap_uri, place)).startswith("resp 0"), "the plugin's own build is added")
            pids = [str(w["pid"]) for w in d.workers().values()]
            with open(starts) as f:
                check(len(pids) == 1 and f.read().split() == pids, "one process was started and it is the worker: %s" % pids)
        finally:
            d.close()
            p.close()


@test
def a_process_waits_for_the_first_plugin_while_no_worker_runs_and_becomes_its_worker():
    """an idle daemon with no worker keeps one LV2 process started, listed nowhere: the first LV2 add is served by it, a
    plugin of another program starts its own and it leaves, and a daemon that ends leaves none"""
    programs = Programs()
    p = Plugins()
    starts, keep_on = os.path.join(p.dir, "starts"), os.path.join(p.dir, "keep-on")
    d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host"), env={"FAKE_STARTS": starts, "FAKE_KEEP_ON": keep_on})

    def started():
        if not os.path.exists(starts):
            return []
        with open(starts) as f:
            return f.read().split()

    try:
        d.expect(p.lv2_pin(), "resp 0")
        wait_for(lambda: len(started()) == 1, "a process in wait")
        first = started()[0]
        check(d.workers() == {}, "it is no worker yet: %s" % d.workers())
        d.expect("add %s 0" % LV2_URI, "resp 0")
        check([str(w["pid"]) for w in d.workers().values()] == [first] and started() == [first],
              "the plugin is served by the process that waited, and no other started: %s, %s" % (d.workers(), started()))
        d.expect("remove 0", "resp 0")
        wait_for(lambda: len(started()) == 2, "another in wait once the last worker left")
        second = started()[1]
        d.expect("lv2_worker_set %s mod-host" % LV2_URI, "resp 0")
        d.expect("add %s 0" % LV2_URI, "resp 0")
        pids = [str(w["pid"]) for w in d.workers().values()]
        check(len(started()) == 3 and pids == started()[2:], "a plugin of another program has a process of its own: %s" % pids)
        check(programs.of(int(pids[0]))[0] == "mod-host", "and it is that program")
        wait_for(lambda: second not in children_of(d.proc.pid), "the one that waited left")
        # the third does not leave at SIGTERM, which is all the kernel sends it once the daemon is gone: only the daemon
        # ends it, and before its own end
        open(keep_on, "w").close()
        d.expect("remove 0", "resp 0")
        wait_for(lambda: len(children_of(d.proc.pid)) >= 1 and len(started()) >= 4, "a third in wait")
        third = started()[-1]
    finally:
        d.close()
        p.close()
        programs.close()
    check(not kill_left(int(third)), "the daemon ended and left none")


@test
def the_process_in_wait_is_told_the_bundle_and_the_chain_while_the_pin_is_checked():
    """what a pin has no say in is done while it is checked: the process in wait reads the plugin's bundle and opens its
    chain's client. The plugin itself is added only when the pin holds: a refused one was never sent, and the process that was
    told of it leaves. One that ends while it is told gives way to a fresh worker, which serves the add"""
    programs = Programs()
    p = Plugins()
    starts, ends = os.path.join(p.dir, "starts"), os.path.join(p.dir, "ends")
    d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host"), env={"FAKE_STARTS": starts, "FAKE_END_AT_BUNDLE": ends})
    binary = os.path.join(p.bundle, "pinned.so")

    def started():
        with open(starts) as f:
            return f.read().split()

    def told(pid):
        return [c for q, c in p.received() if q == pid]

    def waiting(count):
        wait_for(lambda: os.path.exists(starts) and len(started()) == count, "process %d in wait" % count)
        return started()[-1]

    try:
        d.expect(p.lv2_pin(), "resp 0")
        d.expect("rack_set 4 ports=member client=ahead_rack", "resp 0")
        with open(binary, "rb") as f:
            whole = f.read()
        write(binary, b"another build")
        first = waiting(1)
        d.expect("add %s 1 to 4" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        check(p.verbs("add") == [], "the refused plugin was never sent: %s" % p.verbs("add"))
        check(d.workers() == {}, "no worker is listed: %s" % d.workers())
        wait_for(lambda: first not in [str(c) for c in children_of(d.proc.pid)], "the process told of it left")

        write(binary, whole)
        second = waiting(2)
        check(d.send("add %s 1 to 4" % LV2_URI).startswith("resp 1"), "the plugin's own build is added")
        check([str(w["pid"]) for w in d.workers().values()] == [second], "by the process that was told ahead: %s" % d.workers())
        lines = told(second)
        ahead = [c.split()[0] for c in lines if c.split()[0] in ("bundle_add", "chain_ports", "chain_expect")]
        # the refused one above may have been stopped before it read them; this one answered them all
        check(any(re.match(r"chain_ports \d+ member ahead_rack$", c) for c in lines), "it was told the chain's client: %s" % lines)
        check(any(re.match(r"chain_expect 1 \d+$", c) for c in lines), "and the place in it: %s" % lines)
        check(ahead[0] == "bundle_add" and lines.index("bundle_add %s" % p.bundle) < [c.split()[0] for c in lines].index("add"),
              "the bundle before the plugin: %s" % lines)
        d.expect("remove 1", "resp 0")

        third = waiting(3)
        write(ends, b"")
        check(d.send("add %s 1 to 4" % LV2_URI).startswith("resp 1"), "an add whose process ended ahead of it is served")
        pids = [str(w["pid"]) for w in d.workers().values()]
        check(third not in pids and pids == started()[3:], "by one process started afresh: %s, %s" % (pids, started()))
    finally:
        d.close()
        p.close()
        programs.close()


@test
def a_process_in_wait_that_ends_is_not_started_again_before_a_worker_ran():
    """with no sound server a worker ends as it starts: the daemon does not start one a tick for ever, and an add starts its
    own process"""
    programs = Programs()
    p = Plugins()
    starts = os.path.join(p.dir, "starts")
    d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host"), env={"FAKE_STARTS": starts})

    def started():
        with open(starts) as f:
            return f.read().split()

    try:
        d.expect(p.lv2_pin(), "resp 0")
        wait_for(lambda: os.path.exists(starts) and len(started()) == 1, "a process in wait")
        os.kill(int(started()[0]), signal.SIGKILL)
        time.sleep(0.5)
        check(len(started()) == 1, "none was started in its place: %s" % started())
        d.expect("add %s 0" % LV2_URI, "resp 0")
        check([str(w["pid"]) for w in d.workers().values()] == started()[1:] and len(started()) == 2,
              "the add has one process of its own: %s" % started())
        d.expect("remove 0", "resp 0")
        wait_for(lambda: len(started()) == 3, "one waits again after a worker ran")
    finally:
        d.close()
        p.close()
        programs.close()


@test
def a_clap_directory_bundle_pins_and_loads_by_its_one_object():
    # Cardinal and Ildaeil ship <name>.clap as a DIRECTORY holding the one shared object; the pin holds that object's
    # file, and the add is not refused as "is not a file" (-509)
    p = Plugins()
    bundle = os.path.join(p.dir, "clapdir", "Bundled.clap")
    os.makedirs(bundle)
    obj = os.path.join(bundle, "Bundled.clap")
    write(obj, b"bundle object")
    uri = clap_address(bundle, "org.openmixer.fault")
    d = p.daemon()
    try:
        d.expect("pin_set %s Bundled.clap/Bundled.clap=%s %s" % (uri, sha(obj), fake_layout()), "resp 0")
        d.expect("add %s 0" % uri, "resp 0")
        write(obj, b"another object")
        d.expect("add %s 1" % uri, resp("PIN_BINARY_MISMATCH"))
        write(obj, b"bundle object")
        d.expect("pin_set %s Bundled.clap=%s %s" % (uri, "0" * 64, fake_layout()), "resp 0")
        d.expect("add %s 1" % uri, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
        p.close()


@test
def a_manifest_with_a_leading_bom_still_pins_its_binary():
    # TAL-NoiseMaker and Vitalium both ship a manifest.ttl with a leading UTF-8 BOM. Unskipped, it glues onto the
    # first @prefix, which is then read as a plain name rather than a directive, so the prefix it would declare is
    # never registered; when lv2:binary depends on that prefix, first use learns a pin missing the plugin's own
    # binary, and a binary swapped in afterwards goes uncaught (no file is there for pins_loaded to compare against)
    p = Plugins()
    bundle = os.path.join(p.lv2_dir, "bom.lv2")
    os.makedirs(bundle)
    uri = "urn:test:bom-noisy"
    binary = os.path.join(bundle, "Noisy.so")
    write(os.path.join(bundle, "manifest.ttl"),
          b"\xef\xbb\xbf@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n"
          b"@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
          b"<%s> a lv2:Plugin ; lv2:binary <Noisy.so> ; rdfs:seeAlso <Noisy.ttl> .\n" % uri.encode())
    write(binary, b"noisy binary")
    write(os.path.join(bundle, "Noisy.ttl"), b"lv2:port [ lv2:index 0 ; lv2:symbol \"gain\" ] .")
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add lv2:%s 0" % uri, "resp 0")
    finally:
        d.close()
    with open(p.store) as f:
        saved = f.read()
    check("Noisy.so=%s" % sha(binary) in saved, "the learned pin holds the plugin's own binary, past the BOM: %r" % saved)
    write(binary, b"SWAPPED")
    d = p.daemon(conf={"pin_mode": "strict"})
    try:
        d.expect("add lv2:%s 1" % uri, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
        p.close()


@test
def a_binary_swapped_between_the_hash_and_the_load_is_refused():
    """the daemon hashes the pinned file, then the worker opens it by path: a file exchanged in between (here by the
    worker itself, just before it maps the plugin, FAKE_SWAP_ON_ADD) is refused with PIN_BINARY_MISMATCH, its worker is
    stopped and no instance is kept. Both the plain exchange and one put back right after the load (a directory
    exchanged and restored, so the pinned file itself is never touched) are caught, and so is a pinned file the worker
    reads without mapping it (an LV2 .ttl); adds with no swap still run."""
    for what in ("file", "directory put back"):
        p = Plugins()
        try:
            if what == "file":
                evil = os.path.join(p.dir, "clap", "evil.clap")
                write(evil, b"a build nobody hashed")
                env = {"FAKE_SWAP_ON_ADD": "%s=%s" % (p.clap, evil)}
            else:
                evil = os.path.join(p.dir, "evil")
                os.makedirs(evil)
                write(os.path.join(evil, "omx-fault.clap"), b"a build nobody hashed")
                env = {"FAKE_SWAP_ON_ADD": "%s=%s" % (os.path.dirname(p.clap), evil), "FAKE_SWAP_BACK": "1"}
            d = p.daemon(env=env)
            try:
                d.expect(p.clap_pin(), "resp 0")
                d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
                check(p.verbs("add"), "%s: the worker was asked to load it: %s" % (what, p.received()))
                check(d.workers() == {}, "%s: the worker that loaded it is stopped: %s" % (what, d.workers()))
                d.expect("instance_info 0", "resp -3")
            finally:
                d.close()
        finally:
            p.close()
    # a pinned file the worker reads but does not map (an LV2 bundle's .ttl) exchanged in between: its path is no longer
    # the file that was hashed
    p = Plugins()
    try:
        evil = os.path.join(p.dir, "evil.ttl")
        write(evil, b"lv2:port [ lv2:index 0 ; lv2:symbol \"other\" ] .")
        d = p.daemon(env={"FAKE_SWAP_ON_ADD": "%s=%s" % (os.path.join(p.bundle, "pinned.ttl"), evil)})
        try:
            d.expect(p.lv2_pin(), "resp 0")
            d.expect("add %s 1" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
            check(p.verbs("add"), "ttl: the worker was asked to load it: %s" % p.received())
            check(d.workers() == {}, "ttl: the worker that loaded it is stopped: %s" % d.workers())
        finally:
            d.close()
    finally:
        p.close()
    # the positive control: the same pins and adds, nothing swapped, are loaded and kept
    p = Plugins()
    d = p.daemon()
    try:
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect(p.lv2_pin(), "resp 0")
        d.expect("add %s 1" % LV2_URI, "resp 1")
        check(len(d.workers()) == 2, "adds with nothing swapped keep their workers: %s" % d.workers())
    finally:
        d.close()
        p.close()


def swap_late_env(p):
    """FAKE_SWAP_ON_ADD for the plugin file with an exchange partner that does not exist yet: the worker's adds swap
    nothing until the test writes the partner (the returned path), and the next load is then of a swapped file"""
    evil = os.path.join(p.dir, "clap", "late-evil.clap")
    return {"FAKE_SWAP_ON_ADD": "%s=%s" % (p.clap, evil)}, evil


@test
def a_worker_the_daemon_stops_on_a_pin_refusal_blames_and_drops_nothing():
    """a worker the daemon ends itself on a pin refusal (the add of a third member of a pool swapped between the hash and
    the load) is asked to leave with SIGTERM and exits 0, as the real host does: that is the daemon's own stop, so the
    verb a member was sent a moment before is not dropped as the suspect, and no member is quarantined"""
    p = Plugins()
    env, evil = swap_late_env(p)
    d = p.daemon(env=env)
    try:
        d.expect(p.clap_pin(), "resp 0")
        for i in (0, 1):
            d.expect("add %s %d pool:p" % (p.clap_uri, i), "resp %d" % i)
        d.expect("param_set 0 gain 0.7000", "resp 0")
        write(evil, b"a build nobody hashed")
        mark = d.mark()
        d.expect("add %s 2 pool:p" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        died = d.wait_event("worker_died ", since=mark)
        check(" exit:0 " in died, "the pool's worker left on SIGTERM, not SIGKILL: " + died)
        d.settle(mark)
        check(not any(e.startswith("instance_verb_dropped") or e.startswith("instance_quarantined") for e in d.events[mark:]),
              "no verb was dropped as the suspect and no member quarantined: %s" % d.events[mark:])
    finally:
        d.close()
        p.close()


@test
def an_add_waits_add_timeout_ms_for_a_slow_instantiation_where_other_commands_wait_rpc_timeout_ms():
    """a plugin slower to instantiate than rpc_timeout_ms (GxDetune 16.4 s on a Pi 5, plugin-hostd#392) is added, and its
    replay on a respawn too: an add waits add_timeout_ms. Another command still waits rpc_timeout_ms, and an add slower
    than add_timeout_ms is stopped as before"""
    d = daemon(conf={"rpc_timeout_ms": 300, "add_timeout_ms": 3000})
    try:
        start = time.monotonic()
        d.expect("add fake:slow_add_900 0", "resp 0")
        took = time.monotonic() - start
        check(took >= 0.9, "the add was answered when the instantiation ended: %.2f s" % took)
        k, w = d.wait_up(0)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        check(not [l for l in d.log().splitlines() if "did not answer 'add" in l],
              "neither the add nor its replay was stopped: %s" % d.log()[-400:])
        r = d.send("param_set 0 wedge 1")
        check(r == resp("VERB_DROPPED"), "a param_set that is not answered is dropped: " + r)
        waited = re.search(r"did not answer 'param_set 0 wedge 1' in (\d+) ms", d.log())
        check(waited and 300 <= int(waited.group(1)) < 3000, "it waited rpc_timeout_ms, not as long as an add: %s" % d.log()[-400:])
        r = d.send("add fake:slow_add_4000 1")
        check(r == "resp -102", "an add slower than add_timeout_ms is stopped: " + r)
    finally:
        d.close()


@test
def a_slow_state_or_preset_waits_as_an_add_does_and_does_not_cost_the_worker():
    """a plugin whose state or preset takes longer than rpc_timeout_ms to load or to save (Dexed after a cartridge, a
    sample set) keeps its worker: the preset_load of a controller, the daemon's own checkpoint and the state_load of a
    replay each wait add_timeout_ms. One slower than add_timeout_ms is stopped, and the log names the command"""
    d = daemon(conf={"rpc_timeout_ms": 300, "add_timeout_ms": 3000, "checkpoint_ms": 200}, env={"FAKE_STATE_MS": "900"})
    try:
        d.expect("add fake:a 0", "resp 0")
        k, w = d.wait_up(0)
        r = d.send("preset_load 0 fake:slow_bank")
        check(r == "resp 0", "the preset is loaded: " + r)
        d.expect("param_set 0 gain 0.7500", "resp 0")
        saved = os.path.join(d.tmp, "slow_state")
        r = d.send("state_save " + saved)
        check(r == "resp 0", "the state is saved: " + r)
        d.send("preset_save 0 slow %s slow.ttl" % d.tmp)
        check("did not answer" not in d.log(), "the preset is saved, or refused by the worker, never cut: %s" % d.log()[-400:])
        wait_for(lambda: os.path.exists(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid), "ckpt", "effect_0.fakestate")),
                 "the daemon's own checkpoint")
        check(alive(w["pid"]), "the worker is the one that was started: %s" % d.log()[-400:])
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_get 0 gain", "resp 0 0.7500")
        check("did not answer" not in d.log(), "no worker was stopped for a slow state: %s" % d.log()[-400:])
    finally:
        d.close()
    # far slower than add_timeout_ms: a daemon the machine kept waiting takes a reply that is there when it wakes, and rightly
    d = daemon(conf={"rpc_timeout_ms": 200, "add_timeout_ms": 500}, env={"FAKE_STATE_MS": "60000"})
    try:
        d.expect("add fake:a 0", "resp 0")
        r = d.send("preset_load 0 fake:slow_bank")
        check(r == resp("VERB_DROPPED"), "a preset slower than add_timeout_ms is stopped: " + r)
        check("did not answer 'preset_load 0 fake:slow_bank'" in d.log(), "the log names the command: %s" % d.log()[-400:])
    finally:
        d.close()


@test
def a_slow_window_waits_as_an_add_does_and_does_not_cost_the_worker():
    """a plugin whose window takes longer than rpc_timeout_ms to open (its pictures, its fonts, a toolkit started for the
    first time) keeps its worker, and so does one whose window a replay opens again"""
    d = daemon(conf={"rpc_timeout_ms": 300, "add_timeout_ms": 3000}, env=dict(DISPLAY_ENV, FAKE_WINDOW_MS="900"))
    try:
        d.expect("add clap:fake#a 0", "resp 0")
        k, w = d.wait_up(0)
        r = d.send("show_external_ui 0")
        check(r == "resp 0", "the window is open: " + r)
        check(alive(w["pid"]), "the worker is the one that was started: %s" % d.log()[-400:])
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        d.expect("param_set 0 gain 0.7500", "resp 0")
        check("did not answer" not in d.log(), "no worker was stopped for a slow window: %s" % d.log()[-400:])
    finally:
        d.close()


@test
def a_worker_that_will_not_leave_on_sigterm_does_not_hold_the_daemon_up_while_it_is_stopped():
    """a worker that does not answer (and ignores SIGTERM, stuck in a plugin) is stopped by the daemon: SIGTERM at once,
    SIGKILL once PROC_TERM_GRACE_MS has passed, and the daemon serves the others meanwhile: the verb that timed out is
    answered when its timeout ends, not two seconds later, another worker answers at once, and the wedged worker is
    respawned only after it is gone, so the new one never shares its name or ports with one still leaving"""
    d = daemon(conf={"rpc_timeout_ms": 300})
    try:
        d.expect("add fake:a 0", "resp 0")
        d.expect("add fake:b 1", "resp 1")
        d.expect("param_set 0 gain 0.7500", "resp 0")
        d.expect("param_set 1 gain 0.2500", "resp 0")
        ka, wa = d.holder(0)
        mark = d.mark()
        start = time.monotonic()
        r = d.send("param_set 0 wedge 1")
        took = time.monotonic() - start
        check(r == resp("VERB_DROPPED"), "the controller is told its command was dropped: " + r)
        check(took < 1.2, "the verb that timed out is answered when its timeout ends, not after the grace: %.2f s" % took)
        start = time.monotonic()
        d.expect("param_get 1 gain", "resp 0 0.2500")
        took = time.monotonic() - start
        check_timing(took < 0.5, "another worker answers while the wedged one is leaving: %.2f s" % took)
        check(alive(wa["pid"]), "the wedged worker is still there, ignoring SIGTERM, a moment after")
        died = d.wait_event("worker_died %s " % ka, since=mark)
        check("signal:9" in died, "it was killed when its grace passed: " + died)
        check_timing(time.monotonic() - start > 1.0, "and not before its grace")
        up = d.wait_event("worker_respawned %s " % ka, since=mark)
        check(not alive(wa["pid"]), "the old process is gone before the respawn: " + up)
        d.wait_up(0)
        d.expect("param_get 0 gain", "resp 0 0.7500")
    finally:
        d.close()


@test
def a_worker_refused_by_its_pin_at_a_replay_is_stopped_with_sigterm():
    """the respawned worker whose replayed add loads a swapped file is asked to leave with SIGTERM before it is killed:
    it exits 0, where a direct SIGKILL would show as signal:9"""
    p = Plugins()
    env, evil = swap_late_env(p)
    d = p.daemon(env=env)
    try:
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        _, w = d.holder(0)
        write(evil, b"a build nobody hashed")
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("worker_died ", since=mark)
        deaths = []
        deadline = time.time() + 15
        while time.time() < deadline and len(deaths) < 2:
            deaths = [e for e in d.events[mark:] if e.startswith("worker_died")]
            time.sleep(0.05)
        check(len(deaths) >= 2, "the worker the replay refused died too: %s" % deaths)
        check(len(deaths) >= 2 and " exit:0 " in deaths[1], "and it left on SIGTERM, not SIGKILL: %s" % deaths)
    finally:
        d.close()
        p.close()


@test
def a_swapped_clap_binary_is_refused_before_any_worker_sees_add():
    p = Plugins()
    d = p.daemon()
    try:
        d.expect(p.clap_pin(), "resp 0")
        good = open(p.clap, "rb").read()
        write(p.clap, b"another mode's build")
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        d.expect("add %s 0 pool:p" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        check(d.workers() == {}, "no worker was spawned: %s" % d.workers())
        check(p.received() == [], "no worker received anything: %s" % p.received())
        os.unlink(p.clap)
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        write(p.clap, good)
        other = os.path.join(os.path.dirname(p.clap), "other.clap")
        write(other, b"x")
        d.expect("pin_set %s other.clap=%s %s" % (p.clap_uri, sha(other), fake_layout()), "resp 0")
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        check(p.received() == [], "a pin that does not hold the .clap is refused before any worker")
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        got = p.received()
        check([c.split()[0] for _, c in got] == ["pin_expect", "add"] and got[0][0] == got[1][0],
              "the worker got the layout pin, then the add: %s" % got)
        check(got[0][1] == "pin_expect 0 %s" % fake_layout(), "the layout pin as set: %s" % got[0][1])
    finally:
        d.close()
        p.close()


@test
def a_changed_layout_is_refused_by_the_worker_and_reaches_the_client():
    p = Plugins()
    d = p.daemon(env={"FAKE_LAYOUT_DEFAULT": "0.25"})
    try:
        check(fake_layout("0.25") != fake_layout(), "the two defaults are two layouts")
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, resp("PIN_LAYOUT_MISMATCH"))
        check(p.verbs("add") == ["add %s 0" % p.clap_uri], "the binary passed and the worker checked the layout")
        check(d.workers() == {}, "the worker of the refused instance is gone: %s" % d.workers())
        d.expect("instance_info 0", "resp -3")
        d.expect(p.clap_pin(fake_layout("0.25")), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
    finally:
        d.close()
    d = p.daemon(env={"FAKE_NO_PIN_EXPECT": "1"})
    try:
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp -902")
        check(p.verbs("add").count("add %s 0" % p.clap_uri) == 2, "a worker that cannot check the layout gets no add")
        check(d.workers() == {}, "the worker of the refused instance is gone: %s" % d.workers())
    finally:
        d.close()
    os.unlink(p.log)
    d = p.daemon(conf={"rpc_timeout_ms": 400}, env={"FAKE_PIN_EXPECT_HANG": "1"})
    try:
        d.expect(p.clap_pin(), "resp 0")
        mark = d.mark()
        d.expect("add %s 0" % p.clap_uri, resp("VERB_DROPPED"))
        d.wait_event("instance_verb_dropped 0 pin_expect 0 %s" % fake_layout(), since=mark)
        # a busy machine may give the worker no processor in those 400 ms: it is then stopped before it has read pin_expect,
        # and the daemon collects it a little later. Neither is the daemon's answer, which is the same in every case.
        check(not p.verbs("add"), "a worker that does not answer the layout pin gets no add: %s" % p.received())
        wait_for(lambda: d.workers() == {}, "the worker that did not answer is gone")
        d.expect("instance_info 0", "resp -3")
    finally:
        d.close()
        p.close()


@test
def an_lv2_bundle_is_pinned_by_its_manifest_binary_and_seealso():
    p = Plugins()
    d = p.daemon()
    try:
        d.expect(p.lv2_pin(("manifest.ttl", "pinned.ttl")), "resp 0")
        d.expect("add %s 0" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        d.expect(p.lv2_pin(("manifest.ttl", "pinned.so")), "resp 0")
        d.expect("add %s 0" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        d.expect(p.lv2_pin(("pinned.so", "pinned.ttl")), "resp 0")
        d.expect("add %s 0" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        check(p.received() == [], "a pin short of a file the manifest names is refused before any worker")
        d.expect(p.lv2_pin(), "resp 0")
        for f, data in (("pinned.so", b"swapped"), ("pinned.ttl", b"lv2:port [ lv2:index 0 ; lv2:symbol \"mix\" ] ."),
                        ("manifest.ttl", (MANIFEST % LV2_URI + "<%s> lv2:extensionData <urn:x> .\n" % LV2_URI).encode())):
            path = os.path.join(p.bundle, f)
            good = open(path, "rb").read()
            write(path, data)
            d.expect("add lv2:%s 0" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
            write(path, good)
        check(p.received() == [], "a changed file of the bundle is refused before any worker: %s" % p.received())
        d.expect("add lv2:%s 0" % LV2_URI, "resp 0")
        check(p.verbs("add") == ["add %s 0" % LV2_URI] and p.verbs("pin_expect") == [],
              "the LV2 worker got its add and no pin verb: %s" % p.received())
        d.expect("pin_set %s ../pinned.so=%s %s" % (LV2_URI, "0" * 64, fake_layout()), "resp -902")
        d.expect("pin_set %s /abs=%s %s" % (LV2_URI, "0" * 64, fake_layout()), "resp -902")
        d.expect("pin_set %s pinned.so=%s %s" % (LV2_URI, "0" * 63, fake_layout()), "resp -902")
        d.expect("pin_set %s pinned.so=%s %s" % (LV2_URI, "A" * 64, fake_layout()), "resp -902")
        d.expect("pin_set %s pinned.so=%s,pinned.so=%s %s" % (LV2_URI, "0" * 64, "0" * 64, fake_layout()), "resp -902")
        d.expect("pin_set %s pinned.so=%s %s" % (LV2_URI, "0" * 64, "nolayout"), "resp -902")
        d.expect("pin_set %s pinned.so=%s" % (LV2_URI, "0" * 64), "resp -902")
        d.expect("pin_clear", "resp -902")
        d.expect("pin_clear all", "resp 0")
        d.expect("add %s 1" % LV2_URI, resp("PIN_ABSENT"))
    finally:
        d.close()
        p.close()


@test
def what_cannot_be_pinned_is_refused_and_never_pinned_in_part():
    line_max = next(c["value"] for c in harness.DECLARED["constants"] if c["name"] == "line_max")
    p = Plugins()
    d = p.daemon()
    try:
        # a path holding the digest separator: refused, and the earlier pin stands
        d.expect(p.lv2_pin(), "resp 0")
        eq = os.path.join(p.bundle, "a=b.so")
        write(eq, b"x")
        d.expect("pin_set %s a=b.so=%s,manifest.ttl=%s %s" % (LV2_URI, sha(eq), sha(os.path.join(p.bundle, "manifest.ttl")),
                                                              fake_layout()), "resp -902")
        d.expect("add %s 0" % LV2_URI, "resp 0")
        d.expect("remove 0", "resp 0")

        # a pin_set line of line_max bytes is taken, one byte more is not
        head = p.lv2_pin()
        cut = head.rindex(" ")
        pad = ",p%s=" + "0" * 64
        fill = line_max - len(head) - len(pad % "")
        d.expect(head[:cut] + (pad % ("a" * fill)) + head[cut:], "resp 0")
        check(len(head[:cut] + (pad % ("a" * fill)) + head[cut:]) == line_max, "the line is line_max long")
        d.expect(head[:cut] + (pad % ("a" * (fill + 1))) + head[cut:], "resp -902")
        d.expect(p.lv2_pin(), "resp 0")

        # a manifest that sets @base: its names are resolved against a base the daemon does not follow
        manifest = os.path.join(p.bundle, "manifest.ttl")
        good = open(manifest, "rb").read()
        write(manifest, b"@base <http://example.org/elsewhere/> .\n" + good)
        d.expect(p.lv2_pin(), "resp 0")
        mark = len(p.received())
        d.expect("add %s 1" % LV2_URI, resp("PIN_BINARY_MISMATCH"))

        # a name with a stray percent: no file a host would load can be told from it
        write(manifest, (MANIFEST % LV2_URI).replace("<pinned.so>", "<pinned%ZZso>").encode())
        d.expect(p.lv2_pin(("manifest.ttl", "pinned.so", "pinned.ttl")), "resp 0")
        d.expect("add %s 1" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        check(p.received()[mark:] == [], "no worker saw a refused add: %s" % p.received()[mark:])
        write(manifest, good)
    finally:
        d.close()
        p.close()


@test
def an_lv2_binary_named_by_a_percent_encoded_iri_is_pinned_and_checked_by_the_file_it_decodes_to():
    """plugin-hostd#239: Surge XT's manifest names its binary libSurge%20XT.so, the file is "libSurge XT.so"; the pin
    holds the name as the manifest writes it, one word, and the daemon opens the decoded file, in a bundle whose own
    directory holds a space"""
    p = Plugins()
    bundle = os.path.join(p.lv2_dir, "Surge XT.lv2")
    os.rename(p.bundle, bundle)
    p.bundle = bundle
    binary = os.path.join(bundle, "libSurge XT.so")
    os.rename(os.path.join(bundle, "pinned.so"), binary)
    write(os.path.join(bundle, "manifest.ttl"), (MANIFEST % LV2_URI).replace("<pinned.so>", "<libSurge%20XT.so>").encode())
    word = "libSurge%20XT.so"
    pin = "pin_set %s %s=%s,manifest.ttl=%s,pinned.ttl=%s %s" % (LV2_URI, word, sha(binary), sha(os.path.join(bundle, "manifest.ttl")),
                                                                 sha(os.path.join(bundle, "pinned.ttl")), fake_layout())
    good = open(binary, "rb").read()
    d = p.daemon()
    try:
        d.expect("add %s 0" % LV2_URI, resp("PIN_ABSENT"))
        d.expect(pin, "resp 0")
        d.expect("add %s 0" % LV2_URI, "resp 0")
        d.expect("remove 0", "resp 0")
        write(binary, b"another build")
        d.expect("add %s 1" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        write(binary, good)
    finally:
        d.close()
    # first use learns it, in one word, as the manifest writes it, and a strict daemon over that store admits it
    os.unlink(p.store) if os.path.exists(p.store) else None
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 2" % LV2_URI, "resp 2")
    finally:
        d.close()
    with open(p.store) as f:
        saved = f.read()
    check("%s=%s" % (word, sha(binary)) in saved, "the store holds the encoded name and the digest of the decoded file: %r" % saved)
    d = p.daemon()
    try:
        d.expect("add %s 3" % LV2_URI, "resp 3")
        write(binary, b"another build")
        d.expect("add %s 4" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
        p.close()


@test
def a_pinned_lv2_plugin_gets_a_worker_of_its_own():
    p = Plugins()
    d = p.daemon()
    try:
        d.expect(p.lv2_pin(), "resp 0")
        d.expect("add %s 0 pool:fx" % LV2_URI, resp("PLACEMENT_INVALID"))
        check(d.workers() == {} and p.received() == [], "a refused pool starts no worker: %s" % d.workers())
        d.expect("policy_set lv2 pool:fx", "resp 0")
        d.expect("add %s 1 default" % LV2_URI, "resp 1")
        d.expect("add %s 2" % LV2_URI, "resp 2")
        for i in (1, 2):
            check(d.holder(i)[1]["place"] == "own" and d.holder(i)[1]["inst"] == [i],
                  "a default that resolves to a pool is placed own: %s" % d.workers())
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 3 pool:fx" % p.clap_uri, "resp 3")
        d.expect("add %s 4 pool:fx" % p.clap_uri, "resp 4")
        check(d.holder(3)[1]["place"] == "pool:fx" and d.holder(3)[1]["inst"] == [3, 4],
              "a pinned CLAP still goes into a pool: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_binary_swapped_while_its_worker_was_down_is_not_replayed():
    p = Plugins()
    d = p.daemon()
    try:
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("param_set 0 gain 0.7", "resp 0")
        _, w = d.holder(0)
        good = open(p.clap, "rb").read()
        write(p.clap, b"another mode's build")
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("worker_respawned", since=mark)
        new = d.holder(0)[1]["pid"]
        check(new != w["pid"], "a new worker")
        check([c for pid, c in p.received() if int(pid) == new] == [],
              "the new worker got neither the add nor the verbs of the refused instance: %s" % p.received())
        check(not [e for e in d.events[mark:] if e.startswith("instance_restored 0 ")], "instance 0 is not restored")
        d.wait_event("instance_replay_refused 0 %d" % harness.CODE["PIN_BINARY_MISMATCH"], since=mark)
        log = d.log()
        check("resp %d, its pin resp %d" % (harness.CODE["REPLAY"], harness.CODE["PIN_BINARY_MISMATCH"]) in log,
              "the refusal is written with OMX_REPLY_PLUGIN_HOSTD_REPLAY_RESP, the step and the pin's code: %s" % log[-400:])
        write(p.clap, good)
        mark = d.mark()
        os.kill(new, signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        again = d.holder(0)[1]["pid"]
        check([c for pid, c in p.received() if int(pid) == again][:3] ==
              ["pin_expect 0 %s" % fake_layout(), "add %s 0" % p.clap_uri, "param_set 0 gain 0.7"],
              "with the true binary back the replay checks the layout, adds and replays: %s" % p.received())
    finally:
        d.close()
        p.close()


@test
def a_layout_pinned_again_while_its_worker_was_down_is_refused_by_the_replayed_add():
    p = Plugins()
    d = p.daemon()
    try:
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("param_set 0 gain 0.7", "resp 0")
        _, w = d.holder(0)
        d.expect(p.clap_pin(fake_layout("0.25")), "resp 0")
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_replay_refused 0 %d" % harness.CODE["PIN_LAYOUT_MISMATCH"], since=mark)
        d.wait_event("worker_respawned", since=mark)
        new = d.holder(0)[1]["pid"]
        check([c for pid, c in p.received() if int(pid) == new] ==
              ["pin_expect 0 %s" % fake_layout("0.25"), "add %s 0" % p.clap_uri],
              "the worker refused the replayed add and got none of its verbs: %s" % p.received())
        check(not [e for e in d.events[mark:] if e.startswith("instance_restored 0 ")], "instance 0 is not restored")
        check("resp %d, its add resp %d" % (harness.CODE["REPLAY"], harness.CODE["PIN_LAYOUT_MISMATCH"]) in d.log(),
              "the refusal is written with OMX_REPLY_PLUGIN_HOSTD_REPLAY_RESP, the step and the worker's code: %s" % d.log()[-400:])
    finally:
        d.close()
        p.close()


@test
def a_pin_whose_verdict_is_refused_refuses_the_add_with_its_own_code():
    """issue 71: verdict=refused names bytes that failed qualification; an add of them is refused by code, no worker
    sees it, and a replay of an instance whose pin turned refused is refused the same way"""
    p = Plugins()
    d = p.daemon()
    refused = harness.CODE.get("PIN_REFUSED")
    try:
        check(refused is not None, "the protocol declares PIN_REFUSED: %s" % sorted(harness.CODE))
        d.expect(p.clap_pin() + " verdict=refused", "resp 0")
        r = d.send("add %s 0" % p.clap_uri)
        check(harness.answered(r, "resp %d" % refused), "the add of a refused plugin answers PIN_REFUSED: %r" % r)
        check(d.workers() == {} and p.received() == [], "no worker started, none was told: %s %s" % (d.workers(), p.received()))
        # positive control: the same bytes qualified again run
        d.expect(p.clap_pin() + " verdict=isolated", "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        # a pin turned refused while the instance runs: its replay is refused with the same code
        _, w = d.holder(0)
        d.expect(p.clap_pin() + " verdict=refused", "resp 0")
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_replay_refused 0 %d" % refused, since=mark)
        check(not [e for e in d.events[mark:] if e.startswith("pin_changed")], "a refusal is no change of the files")
    finally:
        d.close()
    # bytes that changed are a mismatch first: a verdict is about the bytes it was given for
    d = p.daemon()
    try:
        d.expect(p.clap_pin().replace(sha(p.clap)[:8], "00000000") + " verdict=refused", "resp 0")
        d.expect("add %s 1" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
        p.close()


def pin_digest(path):
    """the digest a pin holds for a file and its scheme, through plugin-db's pin.h (fake-host -D)"""
    return subprocess.check_output([FAKE, "-D", path], text=True).split()


def build_elf(p, out, folder, define="42"):
    """a shared object built from one source in `folder` (another folder: another build directory in its debug info,
    so another build id), -g, as a distribution builds a plugin"""
    src = os.path.join(p.dir, folder, "fx.c")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    write(src, b"int fx_answer(void) { return ANSWER; }\n")
    subprocess.check_call([os.environ.get("CC", "cc"), "-shared", "-fPIC", "-O2", "-g", "-Wl,--build-id=sha1",
                           "-DANSWER=%s" % define, "-o", out, "fx.c"], cwd=os.path.dirname(src))


@test
def a_debug_only_rebuild_keeps_the_pin_and_a_pin_of_the_whole_file_holds_for_that_file_alone():
    """the pin of an ELF file is plugin-db's elf-load/1 digest, of the segments the loader maps: the same source built
    in another directory (another build id, other debug info) keeps it, a code change does not. A pin line recorded
    before the schemes holds the whole file's digest: it holds for that very file, a learned one is rewritten in the
    store with the file's elf-load/1 digest, and it does not hold for the debug-only rebuild"""
    p = Plugins()
    one, two, code = (os.path.join(p.dir, n) for n in ("one.so", "two.so", "code.so"))
    build_elf(p, one, "one/build")
    build_elf(p, two, "two/deeper/build")
    build_elf(p, code, "one/build", define="43")
    check(sha(one) != sha(two), "the injection landed: the debug-only rebuild is other bytes (%s, %s)" % (sha(one)[:12], sha(two)[:12]))
    pin_one, scheme = pin_digest(one)
    check(scheme == "elf-load/1" and pin_one != sha(one), "an ELF file's pin is elf-load/1, not the whole file: %s %s" % (scheme, pin_one))
    check(pin_digest(two)[0] == pin_one, "the debug-only rebuild has the same pin: %s %s" % (pin_digest(two)[0], pin_one))
    check(pin_digest(code)[0] != pin_one, "a code change has another pin")
    line = lambda digest, verb="pin_set ": "%s%s omx-fault.clap=%s %s" % (verb, p.clap_uri, digest, fake_layout())
    try:
        # the job: pinned, rebuilt with only its debug info changed, added again: admitted
        shutil.copyfile(one, p.clap)
        d = p.daemon()
        try:
            d.expect(line(pin_one), "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            shutil.copyfile(two, p.clap)
            d.expect("add %s 1" % p.clap_uri, "resp 1")
            shutil.copyfile(code, p.clap)
            d.expect("add %s 2" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        finally:
            d.close()
        # a learned pin of the whole file (a store written before the schemes): it holds for that file, and the store
        # keeps the file's own digest from then on
        shutil.copyfile(one, p.clap)
        os.makedirs(os.path.dirname(p.store), exist_ok=True)
        write(p.store, (line(sha(one)) + " verdict=in-process\n").encode())
        # the store is written after the add's reply (docs/durable-writes.md): a slow disk makes a read that does not
        # wait for it see the store of before on every run, not on a loaded runner alone
        mark, env = slow_disk(p, 1000)
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check("its pin holds the digest of the whole file (file/1)" in d.log(), "stderr names the migration: %s" % d.log())
            writes_landed(d)
            held = [w for l in store_lines(p) for w in l if w.startswith("omx-fault.clap=")]
            check(held == ["omx-fault.clap=%s" % pin_one], "the store holds the file's elf-load/1 digest now: %s" % held)
        finally:
            d.close()
        # an old pin of the whole file of ONE build, in a package's pins_dir file (read only; no pin_file since the
        # pins come from the store), does not hold for another build, debug-only or not
        os.remove(p.store)
        pins_d(p, {"10-old.pins": [line(sha(one), verb="") + " verdict=in-process"]})
        pins = os.path.join(p.pins_dir, "10-old.pins")
        shutil.copyfile(two, p.clap)
        d = p.daemon()
        try:
            d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
            shutil.copyfile(one, p.clap)
            d.expect("add %s 1" % p.clap_uri, "resp 1")
        finally:
            d.close()
        check(open(pins).read() == line(sha(one), verb="") + " verdict=in-process\n", "a pins_dir file is never written")
    finally:
        p.close()


def pin_line(p, verdict=None, good=True, uri=None, clap=None):
    """a pin line as a pins.d file holds it, no verb: the CLAP's real digest, or one that is not its own"""
    clap = clap or p.clap
    digest = sha(clap) if good else "0" * 64
    line = "%s %s=%s %s" % (uri or p.clap_uri, os.path.basename(clap), digest, fake_layout())
    return line + (" verdict=%s" % verdict if verdict else "")


def pins_d(p, files):
    """the test's pins_dir holding exactly these files, written in reverse name order so the directory's own order is
    not the order of their names"""
    shutil.rmtree(p.pins_dir, ignore_errors=True)
    os.makedirs(p.pins_dir)
    for name in sorted(files, reverse=True):
        write(os.path.join(p.pins_dir, name), "".join(l + "\n" for l in files[name]).encode())


def other_clap(p):
    """a second CLAP beside the first, for a uri that is not the one under test"""
    path = os.path.join(os.path.dirname(p.clap), "omx-other.clap")
    write(path, b"another clean build")
    return path, clap_address(path, "org.openmixer.other")


def add_answer(p, conf, inst=0, uri=None):
    """the reply to one add of a fresh daemon over the test's pins_dir"""
    d = p.daemon(conf=conf)
    try:
        return d.send("add %s %d" % (uri or p.clap_uri, inst))
    finally:
        d.close()


@test
def a_pins_d_pin_admits_its_plugin_and_of_two_files_the_last_by_name_wins():
    """issue 42: the *.pins files of pins_dir are read at start in name order; a pin there admits its plugin under
    strict, and of two pins of one uri that are not refusals the file last by name, or the later line, holds"""
    p = Plugins()
    try:
        pins_d(p, {"10-a.pins": [pin_line(p, good=False)], "20-b.pins": [pin_line(p)]})
        r = add_answer(p, {})
        check(r == "resp 0", "the later file's good pin holds over the earlier bad one: %r" % r)
        pins_d(p, {"10-a.pins": [pin_line(p)], "20-b.pins": [pin_line(p, good=False)]})
        r = add_answer(p, {})
        check(harness.answered(r, resp("PIN_BINARY_MISMATCH")), "the later file's bad pin holds over the earlier good one: %r" % r)
        pins_d(p, {"10-a.pins": [pin_line(p, good=False), pin_line(p)]})
        r = add_answer(p, {})
        check(r == "resp 0", "in one file the later line holds: %r" % r)
        # only *.pins files that are not hidden are read: a package manager's leftovers and an editor's are not pins (the
        # hidden one is a refusal, which would win whatever its place in name order)
        pins_d(p, {"10-a.pins": [pin_line(p)], "20-b.pins.rpmnew": [pin_line(p, good=False)],
                   ".30-c.pins": [pin_line(p, "refused")], "README": [pin_line(p, good=False)]})
        r = add_answer(p, {})
        check(r == "resp 0", "a file that is not a .pins file holds no pin: %r" % r)
        # first-use trusts a package pin as it is: nothing is learned into the store
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(store_lines(p) == [], "a package pin is not copied into the store: %s" % store_lines(p))
        finally:
            d.close()
    finally:
        p.close()


def rewrite_pins(path, lines):
    """the pin file as a package's sync leaves it: a new file renamed over the old one"""
    write(path + ".new", "".join(l + "\n" for l in lines).encode())
    os.rename(path + ".new", path)


@test
def a_store_written_under_a_running_daemon_is_read_again_and_no_restart_is_needed():
    """issue 255, with the pins from the store: the daemon notices a qualification store that changed at the next add
    (pqdb_changed), puts the new pins in at once, and answers the add by them; an instance that runs keeps running when
    the store no longer pins its bytes or refuses them, and worker_list marks it; a controller's pin_set outlives a
    reload"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    refused = resp("PIN_REFUSED")
    put_store(store, [store_pin(p, "suitable")])
    d = p.daemon(env=env)
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        _, w = d.holder(0)
        # the plugin was upgraded and re-qualified: the store now holds other bytes, and the next add reads them
        put_store(store, [store_pin(p, "suitable", digest="0" * 64)])
        d.expect("add %s 1" % p.clap_uri, resp("PIN_ABSENT"))
        _, now = d.holder(0)
        check(now["pid"] == w["pid"] and now["state"] == "up", "the running instance keeps its worker: %s" % now)
        check(now["pin_refused"] == [0], "worker_list marks the instance the new pins refuse: %s" % now)
        check("the reloaded pins refuse it" in d.log(), "and the daemon logs it: %s" % d.log())
        # requalified the other way: the add is hosted again, with no restart, and the mark is gone
        put_store(store, [store_pin(p, "suitable")])
        d.expect("add %s 1" % p.clap_uri, "resp 1")
        check(d.holder(0)[1]["pin_refused"] == [], "the mark goes with the refusal: %s" % d.holder(0)[1])
        # a verdict that turns refused is the same
        put_store(store, [store_pin(p, "unsuitable")])
        d.expect("add %s 2" % p.clap_uri, refused)
        check(d.holder(0)[1]["pin_refused"] == [0], "a refused verdict is marked too: %s" % d.workers())
        # the explicit verbs
        put_store(store, [store_pin(p, "suitable")])
        d.expect("pin_reload", "resp 0")
        d.expect("pin_changed %s files" % p.clap_uri, "resp 0")
        d.expect("pin_reload x", "resp -902")
        d.expect("add %s 2" % p.clap_uri, "resp 2")
        # a pin_set of the controller is in no store and outlives a reload, over the store's pin
        d.expect(p.clap_pin() + " verdict=refused", "resp 0")
        d.expect("pin_reload", "resp 0")
        d.expect("add %s 3" % p.clap_uri, refused)
    finally:
        d.close()
        p.close()

@test
def a_settings_line_naming_pin_file_is_refused_by_name():
    """pin_file is removed entirely (the owner's ruling of 2026-11-28): the pins come only from the qualification store, a
    controller's pin_set and the packages' pins_dir. A settings file that names pin_file, with a value or none, stops
    the daemon and names the setting; settings that do not name it start"""
    p = Plugins()
    pins = os.path.join(p.dir, "qualified.pins")
    rewrite_pins(pins, [pin_line(p)])
    try:
        for value in (pins, ""):
            try:
                d = p.daemon(conf={"pin_file": value})
            except Fail as e:
                check("bad setting 'pin_file'" in str(e), "stderr names the setting: %s" % e)
            else:
                d.close()
                raise Fail("a daemon started with a pin_file line (%r)" % value)
        d = p.daemon(env={"PLUGIN_HOSTD_TEST_DEFAULT_PIN_FILE": pins})
        try:
            d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
        finally:
            d.close()
    finally:
        p.close()


def store_pin(p, rating, digest=None, layout=None, **kw):
    """a qualification store record of the test's CLAP: its one file at its own digest (or another), the fake's layout"""
    scheme, _, hexd = (layout or fake_layout()).partition(":")
    r = {"format": "clap", "uri": p.clap_uri.rsplit("#", 1)[1], "files": [("omx-fault.clap", digest or sha(p.clap))],
         "layout": (scheme, hexd), "rating": rating}
    r.update(kw)
    return r


def put_store(path, records, no_figures=()):
    """the store the test build of the daemon reads, written whole and renamed over the earlier one"""
    qual_fixture.build_pins(path, records, no_figures=no_figures)


def no_figures_of(p, reason, digest=None):
    """the store's record of a quick check of the test's CLAP that ended with no figures"""
    return ("clap", p.clap_uri.rsplit("#", 1)[1], "omx-clap-host", reason, [("omx-fault.clap", digest or sha(p.clap))])


@test
def under_strict_a_plugin_whose_files_a_store_record_holds_is_admitted_with_no_pin_file():
    """the pins come from the qualification store (docs/pins-from-the-store.md): a record whose
    file list is exactly the plugin's files, hashed now, is its pin, with no pin_file and no pin_set; a record of other
    bytes pins nothing; a record whose verdict is unsuitable refuses the add with -516 and no worker sees it"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    try:
        put_store(store, [store_pin(p, "suitable", digest="0" * 64)])
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
            check(d.workers() == {}, "a record of other bytes pins nothing: %s" % d.workers())
        finally:
            d.close()
        put_store(store, [store_pin(p, "suitable")])
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(d.holder(0)[1]["state"] == "up", "the record's pin admitted it: %s" % d.workers())
        finally:
            d.close()
        put_store(store, [store_pin(p, "unsuitable")])
        before = len(p.received())
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, resp("PIN_REFUSED"))
            check(d.workers() == {} and p.received()[before:] == [], "no worker saw the refused plugin: %s" % p.received()[before:])
        finally:
            d.close()
    finally:
        p.close()


@test
def under_first_use_the_store_places_a_plugin_by_its_verdict():
    """first-use: a record that says in-process (suitable) lets the plugin share a worker, even with an isolated step
    that ran it alone, which never stands over in-process (store spec 3.7, plugin-qualification-db#131); one whose
    isolated step stands (no verdict word beside it) says isolated, and it gets a worker of its own; a learned pin is
    not needed for either"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    try:
        put_store(store, [store_pin(p, "suitable")])
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            w = d.holder(0)[1]
            check(w["place"] == "pool:shared", "in-process follows the policy into a shared worker: %s" % w)
            check(spool_requests(p) == {}, "a plugin with a verdict asks for no check: %s" % spool_requests(p))
        finally:
            d.close()
        put_store(store, [store_pin(p, "suitable", steps=[("isolated", "isolated")])])
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(d.holder(0)[1]["place"] == "pool:shared", "a step's isolated does not stand over in-process: %s" % d.workers())
        finally:
            d.close()
        put_store(store, [store_pin(p, "unknown", steps=[("isolated", "isolated")])])
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(d.holder(0)[1]["place"] == "own", "isolated runs alone whatever the policy: %s" % d.workers())
        finally:
            d.close()
    finally:
        p.close()


LV2_STORE_MANIFEST = """@prefix lv2: <http://lv2plug.in/ns/lv2core#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ui: <http://lv2plug.in/ns/extensions/ui#> .
<%s> a lv2:Plugin ; lv2:binary <3BandEQ_dsp.so> ; rdfs:seeAlso <3BandEQ_dsp.ttl> .
<%s#ui> a ui:X11UI ; ui:binary <3BandEQ_ui.so> ; rdfs:seeAlso <3BandEQ_dsp.ttl> .
"""


@test
def an_lv2_plugin_whose_files_sort_before_its_manifest_takes_its_pin_from_the_store():
    """plugin-hostd#352: the store lists a record's files ascending by path (store spec 3.7), and the daemon hashed them in
    the order the format names them, manifest.ttl first. A bundle whose files sort before manifest.ttl (3BandEQ_dsp.so,
    an upper-case name: 917 of the 1320 LV2 records of the Zynthian Pi's store) matched no record, so the plugin had no
    pin: under strict -508, under first-use learned and bypassed, its param_set -503. The bundle also holds a UI binary
    the record does not list, as tuna.lv2 holds tunaUI_gl.so: the pin is the plugin's files, not the bundle's"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    try:
        for f in ("manifest.ttl", "pinned.so", "pinned.ttl"):
            os.unlink(os.path.join(p.bundle, f))
        write(os.path.join(p.bundle, "manifest.ttl"), (LV2_STORE_MANIFEST % (LV2_URI, LV2_URI)).encode())
        write(os.path.join(p.bundle, "3BandEQ_dsp.so"), b"lv2 binary")
        write(os.path.join(p.bundle, "3BandEQ_dsp.ttl"), b"lv2:port [ lv2:index 0 ; lv2:symbol \"gain\" ] .")
        write(os.path.join(p.bundle, "3BandEQ_ui.so"), b"lv2 ui binary")
        files = [(f, sha(os.path.join(p.bundle, f))) for f in ("3BandEQ_dsp.so", "3BandEQ_dsp.ttl", "manifest.ttl")]
        check(sorted(files) == files and files[-1][0] == "manifest.ttl", "the fixture's files sort before its manifest")
        scheme, _, hexd = fake_layout().partition(":")
        record = {"format": "lv2", "uri": LV2_URI, "files": files, "layout": (scheme, hexd), "rating": "suitable",
                  "steps": [("isolated", "isolated")]}
        put_store(store, [record])
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % LV2_URI, "resp 0")
            check(d.holder(0)[1]["state"] == "up", "under strict the store's record is its pin: %s" % d.workers())
            check("no pin" not in d.log(), "the daemon found its pin: %s" % d.log()[-400:])
        finally:
            d.close()
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("add %s 0" % LV2_URI, "resp 0")
            w = d.holder(0)[1]
            check(w["state"] == "up" and w["place"] == "own", "under first-use it is live, isolated by the store: %s" % w)
            check(spool_requests(p) == {}, "a plugin with a verdict asks for no check: %s" % spool_requests(p))
            check(not os.path.exists(p.store) or LV2_URI not in open(p.store).read(),
                  "and nothing was learned for it: %s" % (open(p.store).read() if os.path.exists(p.store) else ""))
        finally:
            d.close()
        # positive control: a record of other bytes still pins nothing
        put_store(store, [dict(record, files=[(f, "0" * 64) for f, _ in files])])
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % LV2_URI, resp("PIN_ABSENT"))
        finally:
            d.close()
    finally:
        p.close()


DEXED_URI = "urn:test:dexed"
DEXED_MANIFEST = """@prefix lv2: <http://lv2plug.in/ns/lv2core#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<%s> a lv2:Plugin ; rdfs:seeAlso <Dexed.ttl> ; rdfs:seeAlso <modgui.ttl> .
""" % DEXED_URI


@test
def a_binary_named_only_in_a_seealso_file_is_pinned_and_its_qualified_record_makes_the_add_live():
    """plugin-hostd#397, Dexed on the Zynthian Pi: its manifest names Dexed.ttl and modgui.ttl, and only Dexed.ttl names
    dexed.so. The daemon collected the manifest's files alone, so the store's record (which lists dexed.so, as the host
    loads it) matched nothing; a pin it had learned of the three Turtle files, with no verdict, held the plugin bypassed
    (resp and no worker) until pin_accept. The binary a seeAlso file names is the pin's, so the record matches and the add
    is live; a new dexed.so under the stale learned pin is refused by name with pin_changed, and once the store holds a
    record of the new bytes the add is live again, the stale pin no hold"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    try:
        bundle = os.path.join(p.lv2_dir, "dexed.lv2")
        os.makedirs(bundle)
        write(os.path.join(bundle, "manifest.ttl"), DEXED_MANIFEST.encode())
        write(os.path.join(bundle, "Dexed.ttl"), ("@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n<%s> a lv2:Plugin ; "
                                                  "lv2:binary <dexed.so> ; lv2:port [ lv2:index 0 ; lv2:symbol \"gain\" ] .\n"
                                                  % DEXED_URI).encode())
        write(os.path.join(bundle, "modgui.ttl"), ("<%s> <urn:x> <urn:y> .\n" % DEXED_URI).encode())
        write(os.path.join(bundle, "dexed.so"), b"dexed prebuilt")
        names = ("Dexed.ttl", "dexed.so", "manifest.ttl", "modgui.ttl")
        scheme, _, hexd = fake_layout().partition(":")

        def record():
            return {"format": "lv2", "uri": DEXED_URI, "files": [(f, sha(os.path.join(bundle, f))) for f in names],
                    "layout": (scheme, hexd), "rating": "suitable", "steps": [("isolated", "isolated")]}

        put_store(store, [record()])
        # the pin an older daemon learned of the files it collected then: the three Turtle files, no verdict
        os.makedirs(os.path.dirname(p.store), exist_ok=True)
        write(p.store, ("pin_set %s %s %s\n" % (DEXED_URI, ",".join("%s=%s" % (f, sha(os.path.join(bundle, f)))
                                                                  for f in ("manifest.ttl", "Dexed.ttl", "modgui.ttl")),
                                                fake_layout())).encode())
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("add %s 0" % DEXED_URI, "resp 0")
            check(d.workers() != {} and d.holder(0)[1]["state"] == "up",
                  "the store's record of all four files admits it, live: %s" % d.workers())
            check(spool_requests(p) == {}, "a plugin with a verdict asks for no check: %s" % spool_requests(p))
            d.expect("remove 0", "resp 0")
            write(os.path.join(bundle, "dexed.so"), b"dexed built from source")
            mark = d.mark()
            d.expect("add %s 1" % DEXED_URI, resp("PIN_BINARY_MISMATCH"))
            d.wait_event("pin_changed %s files" % DEXED_URI, since=mark)
            check(not [w for w in d.workers().values() if 1 in w["inst"]], "the new binary reached no worker: %s" % d.workers())
            put_store(store, [record()])
            wait_for(lambda: d.send("add %s 1" % DEXED_URI) == "resp 1", "the add of the qualified new binary")
            check(d.holder(1)[1]["state"] == "up", "a qualified new binary is live, the stale learned pin no hold: %s" % d.workers())
        finally:
            d.close()
    finally:
        p.close()


OPEN_COUNT = os.path.abspath(os.environ.get("OPEN_COUNT_SHIM", os.path.join(os.path.dirname(FAKE), "open-count.so")))


@test
def a_new_lv2_plugins_add_reads_each_manifest_of_its_path_once():
    """plugin-hostd#422: the add of an LV2 plugin the daemon has not loaded before walks the LV2 path for the plugin's
    bundle and, for its worker's world, for its data bundles. Both are one walk: no other bundle's manifest is read twice
    by one add (it was 1027 manifests from a path of 507 bundles, each read twice, tests/add_cost.py), and the next
    add of the same plugin walks none. Nor does the first add of another plugin (#173): it reads its own manifest"""
    if not os.path.exists(OPEN_COUNT):
        raise Fail("the open-count shim %s is not built: make tests/open-count.so" % OPEN_COUNT)
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    count = os.path.join(p.dir, "opens.log")
    others = 30
    try:
        for k in range(others):
            bundle = os.path.join(p.lv2_dir, "other%02d.lv2" % k)
            os.makedirs(bundle)
            write(os.path.join(bundle, "manifest.ttl"), (MANIFEST % ("urn:test:other:%d" % k)).encode())
        scheme, _, hexd = fake_layout().partition(":")
        files = [(f, sha(os.path.join(p.bundle, f))) for f in ("manifest.ttl", "pinned.so", "pinned.ttl")]
        put_store(store, [{"format": "lv2", "uri": LV2_URI, "files": files, "layout": (scheme, hexd), "rating": "suitable"}])
        d = p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "omx-clap-host"},
                     env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store, "LD_PRELOAD": OPEN_COUNT,
                          "OPEN_COUNT_LOG": count, "OPEN_COUNT_ROOT": p.lv2_dir})

        def manifests_read(since):
            with open(count) as f:
                f.seek(since)
                lines = [l.split(" ", 1) for l in f.read().splitlines()]
            return [path for pid, path in lines if int(pid) == d.proc.pid and path.endswith("/manifest.ttl")
                    and "/other" in path]
        try:
            d.expect("add %s 0" % LV2_URI, "resp 0")
            check(d.holder(0)[1]["state"] == "up", "the plugin runs: %s" % d.workers())
            read = manifests_read(0)  # since the daemon's start: the walk is made before the first add when no one waits
            twice = sorted(set(m for m in read if read.count(m) > 1))
            check(len(set(read)) == others, "the walk read every other bundle's manifest: %d of %d" % (len(set(read)), others))
            check(not twice, "one add read %d manifests %d times: %s read more than once" % (others, len(read), twice[:3]))
            since = os.path.getsize(count)
            d.expect("add %s 1" % LV2_URI, "resp 1")
            check(manifests_read(since) == [], "the plugin's next add walks no path: %s" % manifests_read(since)[:3])
            since = os.path.getsize(count)
            d.send("add urn:test:other:7 2", CEILING)
            read = set(manifests_read(since))
            check(read == {os.path.join(p.lv2_dir, "other07.lv2", "manifest.ttl")},
                  "another plugin's first add reads its own manifest and no other bundle's: %s" % sorted(read)[:3])
        finally:
            d.close()
    finally:
        p.close()


def added_settled(d, uri):
    """what the daemon reads of a plugin's files after an add's reply, once it is quiet or asked, is read: the key of its
    descriptor and of its description"""
    d.send("descriptor_get %s" % uri)
    d.send("description_get %s" % uri)


@test
def one_add_hashes_each_file_of_its_plugin_once():
    """the place, the pin, the check before the worker and the descriptor of an add each ask for the digest of the plugin's
    files, which hashed them up to four times: one add hashes each file once, an LV2 bundle's and a CLAP's; while the files
    are a moment old the next add hashes them again, and a file replaced between two adds is refused"""
    if not os.path.exists(OPEN_COUNT):
        raise Fail("the open-count shim %s is not built: make tests/open-count.so" % OPEN_COUNT)
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    count = os.path.join(p.dir, "hashes.log")
    scheme, _, hexd = fake_layout().partition(":")
    names = ("manifest.ttl", "pinned.so", "pinned.ttl")
    files = [(f, sha(os.path.join(p.bundle, f))) for f in names]
    put_store(store, [{"format": "lv2", "uri": LV2_URI, "files": files, "layout": (scheme, hexd), "rating": "suitable"},
                      store_pin(p, "suitable")])
    d = p.daemon(conf={"lv2_worker": "omx-clap-host"},
                 env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store, "LD_PRELOAD": OPEN_COUNT, "OPEN_COUNT_LOG": count,
                      "OPEN_COUNT_ROOT": os.path.realpath(p.dir), "OPEN_COUNT_HASHES": "1"})

    def hashed(verb, answer):
        """the files the daemon hashed while it answered the verb, by name; what the daemon reads after an add's reply, its
        descriptor and its description, it has read before the next verb is measured"""
        for uri in (LV2_URI, p.clap_uri):
            added_settled(d, uri)
        since = os.path.getsize(count) if os.path.exists(count) else 0
        d.expect(verb, answer)
        with open(count) as f:
            f.seek(since)
            lines = [l.split(" ", 1) for l in f.read().splitlines()]
        return sorted(os.path.basename(path) for pid, path in lines if int(pid) == d.proc.pid)
    clap = os.path.basename(p.clap)
    try:
        for n in (0, 1):
            got = hashed("add %s %d" % (LV2_URI, n), "resp %d" % n)
            check(got == sorted(names), "add %d of the LV2 plugin hashed %s" % (n, got))
            got = hashed("add %s %d" % (p.clap_uri, 10 + n), "resp %d" % (10 + n))
            check(got == [clap], "add %d of the CLAP hashed %s" % (n, got))
        got = hashed("add %s 20 to 1 place=auto" % p.clap_uri, "resp 20 chain pinned,qualified-shared,cost-unknown")
        check(got == [clap], "an add to a rack hashed %s" % got)
        write(os.path.join(p.bundle, "pinned.ttl"), b"# another file\n")
        got = hashed("add %s 2" % LV2_URI, resp("PIN_ABSENT"))
        check(got == sorted(names), "the add after a file was replaced hashed %s" % got)
    finally:
        d.close()
        p.close()


@test
def a_store_record_written_while_the_daemon_runs_makes_the_bypassed_insert_live_R_112():
    """R-112 with the store: a plugin with no verdict is bypassed and asks for its check; the record of its files that
    the check writes into the store while the daemon runs is read when the service says so (pin_reload, or the sync's
    pin_changed notice) or at the next load (an add), with no restart, and the insert goes live; the add sees it too when
    an estimate read the new store before it. The idle tick reads no store (the owner's ruling of 2026-12-03): with no
    notice and no load it stays bypassed"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    try:
        add = "add %s 1" % p.clap_uri
        for notice in (("pin_reload",), ("pin_changed",), (add,), ("estimate 48000 128 %s" % p.clap_uri, add)):
            if os.path.exists(store):
                os.unlink(store)
            for name in spool_requests(p):
                os.unlink(os.path.join(os.path.dirname(p.store), "qualify", name))
            d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
            try:
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                check(d.workers() == {}, "bypassed first: %s" % d.workers())
                d.wait_event("qualify_requested %s" % p.clap_uri)
                put_store(store, [store_pin(p, "suitable", steps=[("isolated", "isolated")])])
                time.sleep(1.0)
                check(d.workers() == {}, "%s: no idle tick reads the store: %s" % (notice[-1], d.workers()))
                for verb in notice:
                    check(d.send(verb).startswith("resp "), "%s: answered" % verb)
                wait_for(lambda: d.send("worker_list") != "resp 0" and d.workers() != {}, "the worker of the qualified insert")
                w = d.holder(0)[1]
                check(w["place"] == "own" and w["state"] == "up", "%s: it is live, by the store's verdict: %s" % (notice[0], w))
                check(spool_requests(p) == {}, "%s: its request is answered: %s" % (notice[0], spool_requests(p)))
            finally:
                d.close()
    finally:
        p.close()


def spool_answer(p, answer):
    """what the runner of the quick checks does at a check's end: its answer beside the request, renamed into place"""
    spool = os.path.join(os.path.dirname(p.store), "qualify")
    request, = [n for n in os.listdir(spool) if n.endswith(".request")]
    path = os.path.join(spool, request[:-len(".request")] + ".verdict")
    with open(path + ".part", "w") as f:
        json.dump(answer, f)
    os.rename(path + ".part", path)


@test
def a_held_insert_goes_live_when_its_check_ends_with_no_word_from_anyone_R_112():
    """R-112: a plugin with no verdict is held and asks for its check. The runner writes the plugin's record into the store
    and then its answer beside the request; that answer alone makes the insert live, with no verb and no further load. The
    record alone does not: no tick reads the store (the owner's ruling of 2026-12-03). Request and answer are gone after"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    d = p.daemon(conf={"pin_mode": "first-use"}, env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.wait_event("qualify_requested %s" % p.clap_uri)
        put_store(store, [store_pin(p, "suitable", steps=[("isolated", "isolated")])])
        time.sleep(1.0)
        check(d.workers() == {}, "the record alone wakes nobody: %s" % d.workers())
        spool_answer(p, {"uri": p.clap_uri, "stored": True})
        wait_for(lambda: d.workers() != {}, "the worker of the insert whose check has ended")
        w = d.holder(0)[1]
        check(w["place"] == "own" and w["state"] == "up", "it is live where its verdict places it: %s" % w)
        check(spool_requests(p) == {}, "the request went with its answer: %s" % spool_requests(p))
    finally:
        d.close()
        p.close()


OLDER_DAY = "2026-11-02"


def older_pin(p, rating, digest="0" * 64, at=OLDER_DAY + "T10:00:00Z", **kw):
    """the store's record of another build of the test's CLAP: other bytes, and when it was measured"""
    return store_pin(p, rating, digest=digest, measured_at=at, **kw)


def needs_older_records(deciding=False):
    """the machine and the writer a test of older records needs"""
    if os.uname().machine != "x86_64":
        raise harness.Skip("the records of these tests are of an x86-64")
    if not qual_fixture.writes_measured_at():
        raise harness.Skip("the stores of this writer do not say when a record was measured (its module sets MEASURED_AT)")
    if deciding and not qual_fixture.writes_deciding():
        raise harness.Skip("the stores of this writer say no deciding code (its module sets DECIDING = True when they do)")


def first_use_over(p, records, **conf):
    """a daemon under first-use, over a store of these records"""
    store = os.path.join(p.dir, "qualification.sqlite")
    put_store(store, records)
    return p.daemon(conf={"pin_mode": "first-use", **conf}, env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})


def request_written(p):
    """whether the request of a check is in the spool under its own name: the daemon writes it beside, then renames it"""
    spool = os.path.join(os.path.dirname(p.store), "qualify")
    return os.path.isdir(spool) and any(n.endswith(".request") for n in os.listdir(spool))


def held_for_its_check(p, d):
    """the test's CLAP added as a plugin with no verdict: no worker, and its check asked for"""
    d.expect("add %s 0" % p.clap_uri, "resp 0")
    check(d.workers() == {}, "no worker holds it: %s" % d.workers())
    d.wait_event("qualify_requested %s" % p.clap_uri)
    d.expect("instance_info 0", held_info("no-verdict"))


@test
def a_plugin_whose_files_have_no_record_plays_alone_by_the_newest_record_of_another_build():
    """the owner's ruling of 2026-12-29 (plugin-hostd#211): the record of another build says how the plugin runs until its
    own files are checked. One measured, or one past a limit, plays at its add, in a worker of its own where the policy
    names a shared one; the placed add and the log give the day; the check of the installed files is asked for once, and
    no event says that an insert waits"""
    needs_older_records(deciding=True)
    for rating, more in (("suitable", {}), ("unsuitable", {"reasons": [("unsuitable", "probe.memory-limit")]}),
                         ("unsuitable", {"reasons": [("unsuitable", "probe.timeout")]})):
        p = Plugins()
        d = first_use_over(p, [older_pin(p, rating, **more)])
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            _, w = d.wait_up(0)
            check(w["place"] == "own", "%s %s: it is alone: %s" % (rating, more, w))
            wait_for(lambda: request_written(p), "the request of the check")
            req = spool_requests(p)
            check(list(req.values()) == [["uri %s" % p.clap_uri, "file omx-fault.clap %s" % sha(p.clap)]],
                  "the check of the installed files is asked for: %s" % req)
            _, where, why = placed(d.send("add %s 1 place=auto" % p.clap_uri))
            check(where == "own" and "needs-isolation:" + OLDER_DAY in why, "the reply names the older record: %s %s" % (where, why))
            check(len(spool_requests(p)) == 1, "a second add asks nothing more: %s" % spool_requests(p))
            check("the record of another build of it, measured %s" % OLDER_DAY in d.log(), "the log says so: %s" % d.log()[-600:])
            check(not [e for e in d.events if e.startswith("qualify_requested")], "nothing waits: %s" % d.events)
        finally:
            d.close()
            p.close()


@test
def the_newest_record_of_another_build_decides_and_a_crash_in_it_is_not_used():
    """one that crashed holds the plugin for its check as one with no record, over an older record that went well; a crash
    in an older record than the newest does not"""
    needs_older_records(deciding=True)
    crash = {"reasons": [("unsuitable", "probe.crashed")]}
    for newest_crashed in (True, False):
        p = Plugins()
        well_at, crash_at = ("2026-10-01T10:00:00Z", "2026-11-02T10:00:00Z")[::1 if newest_crashed else -1]
        d = first_use_over(p, [older_pin(p, "suitable", digest="1" * 64, at=well_at),
                               older_pin(p, "unsuitable", digest="2" * 64, at=crash_at, **crash)])
        try:
            if newest_crashed:
                held_for_its_check(p, d)
            else:
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                check(d.wait_up(0)[1]["place"] == "own", "it plays: %s" % d.workers())
        finally:
            d.close()
            p.close()


@test
def a_record_of_another_build_is_not_used_from_another_platform_nor_under_strict():
    """a record measured on another class of machine is no record here; under strict only the version installed counts"""
    needs_older_records()
    p = Plugins()
    d = first_use_over(p, [older_pin(p, "suitable", host_class="rpi5")])
    try:
        held_for_its_check(p, d)
    finally:
        d.close()
        p.close()
    p = Plugins()
    d = first_use_over(p, [older_pin(p, "suitable")], pin_mode="strict")
    try:
        d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
        check(d.workers() == {} and spool_requests(p) == {}, "nothing runs and nothing is asked: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def the_check_of_the_installed_files_replaces_the_record_of_another_build_under_a_plugin_that_plays():
    """the check ends: the instance keeps its worker and its process, whatever the verdict. A good one lets the next add
    share a worker; one past a limit runs alone and is a warning; a crash refuses the next add and marks the instance"""
    needs_older_records()
    for reason in (None, "probe.timeout", "probe.crashed"):
        p = Plugins()
        store = os.path.join(p.dir, "qualification.sqlite")
        old = older_pin(p, "suitable")
        d = first_use_over(p, [old])
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            name, before = d.wait_up(0)
            wait_for(lambda: request_written(p), "the request of the check")
            put_store(store, [old] + ([] if reason else [store_pin(p, "suitable")]),
                      no_figures=[no_figures_of(p, reason)] if reason else [])
            spool_answer(p, {"uri": p.clap_uri, "stored": True})
            wait_for(lambda: not request_written(p), "the request taken away with its answer")
            now, w = d.holder(0)
            check((now, w["pid"], w["state"]) == (name, before["pid"], "up"), "%s: it plays on: %s" % (reason, d.workers()))
            check(w["pin_refused"] == ([0] if reason == "probe.crashed" else []), "%s: the mark: %s" % (reason, w))
            if reason == "probe.crashed":
                r = d.send("add %s 1" % p.clap_uri)
                check(r.startswith(resp("PIN_REFUSED")), "the next add is refused: %s" % r)
            else:
                d.expect("add %s 1" % p.clap_uri, "resp 1")
                check(d.wait_up(1)[1]["place"] == ("own" if reason else "pool:shared"), "%s: the next add goes by the new verdict: %s" % (reason, d.workers()))
                check(spool_requests(p) == {}, "and asks for no check: %s" % spool_requests(p))
        finally:
            d.close()
            p.close()


def older_lv2(p, rating, tested, digest="0" * 64, at=OLDER_DAY + "T10:00:00Z", **kw):
    """the store's record of another build of the test's LV2 plugin, and the version it had then"""
    return store_pin(p, rating, format="lv2", uri=LV2_URI, measured_at=at, tested_version=tested,
                     files=[(f, digest) for f in ("pinned.so", "manifest.ttl", "pinned.ttl")], **kw)


def version_installed(p, minor=None, micro=None):
    """the version the installed LV2 bundle states, each number or nothing"""
    stated = [(w, n) for w, n in (("minorVersion", minor), ("microVersion", micro)) if n is not None]
    write(os.path.join(p.bundle, "manifest.ttl"),
          (MANIFEST % LV2_URI + "".join("<%s> lv2:%s %d .\n" % (LV2_URI, w, n) for w, n in stated)).encode())


def needs_tested_versions():
    """what needs_older_records needs, and a writer that writes the version"""
    needs_older_records()
    if not qual_fixture.writes_tested_version():
        raise harness.Skip("the stores of this writer do not say which version was measured (its module sets TESTED_VERSION)")


def descriptor_of(p, folder, version):
    """the descriptor a scan of the test's CLAP as installed wrote into folder, with the version it states"""
    os.makedirs(folder, exist_ok=True)
    write(descriptor_name(folder, p.clap_uri.rsplit("#", 1)[1], version, p.clap), json.dumps({"plugin": {"version": version}}).encode())


@test
def the_record_of_another_build_of_the_same_version_places_the_plugin_as_one_of_its_own_files():
    """the owner's ruling of 2026-12-29 (plugin-hostd#211): the same version rebuilt is trusted the same. It goes to the
    shared worker, under strict too, no check is asked for, and the log and the reply still give the day. The version of
    an LV2 plugin is its bundle's, a CLAP's the one its descriptor states"""
    needs_tested_versions()
    for kind, mode in (("lv2", "first-use"), ("lv2", "strict"), ("clap", "first-use")):
        p = Plugins()
        found = os.path.join(p.dir, "found")
        version_installed(p, 3, 4)
        descriptor_of(p, found, "3.4")
        uri = LV2_URI if kind == "lv2" else p.clap_uri
        old = older_lv2(p, "suitable", "3.4") if kind == "lv2" else older_pin(p, "suitable", tested_version="3.4")
        d = first_use_over(p, [old], pin_mode=mode, descriptor_dir=found, lv2_worker="omx-clap-host")
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % uri, "resp 0")
            _, w = d.wait_up(0)
            check(w["place"] == "pool:shared", "%s %s: it shares: %s" % (kind, mode, w))
            _, _, why = placed(d.send("add %s 1 place=auto" % uri))
            check("pinned:" + OLDER_DAY in why and "needs-isolation" not in why, "%s %s: the reply gives the day: %s" % (kind, mode, why))
            check("another build of the same version, measured %s" % OLDER_DAY in d.log(), "so does the log: %s" % d.log()[-600:])
            check(not request_written(p), "%s %s: no check is asked for" % (kind, mode))
        finally:
            d.close()
            p.close()


@test
def a_version_that_differs_or_that_one_side_does_not_state_is_another_version():
    """nothing is guessed: with 0.0, the 0.0.0 of a CLAP, or a number missing in the bundle or in the record, the plugin
    runs alone and its check is asked for, as with a version that differs"""
    needs_tested_versions()
    for installed, recorded in (((3, 5), "3.4"), ((0, 0), "0.0"), ((None, None), "0.0"), ((3, None), "3.0"), ((3, 4), None),
                                ("0.0.0", "0.0.0")):
        p = Plugins()
        clap, found = isinstance(installed, str), os.path.join(p.dir, "found")
        if clap:
            descriptor_of(p, found, installed)
        else:
            version_installed(p, *installed)
        old = older_pin(p, "suitable", tested_version=recorded) if clap else older_lv2(p, "suitable", recorded)
        d = first_use_over(p, [old], lv2_worker="omx-clap-host", **({"descriptor_dir": found} if clap else {}))
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % (p.clap_uri if clap else LV2_URI), "resp 0")
            check(d.wait_up(0)[1]["place"] == "own", "%s over %s: it is alone: %s" % (installed, recorded, d.workers()))
            wait_for(lambda: request_written(p), "%s over %s: the request of the check" % (installed, recorded))
        finally:
            d.close()
            p.close()


@test
def a_crash_of_the_same_version_refuses_the_plugin_whatever_a_newer_record_of_another_version_says():
    """the newest record of the version installed decides, and a crash in it counts as one of the installed files does: the
    add is refused with its reason and the day, and no check is asked for"""
    needs_tested_versions()
    p = Plugins()
    version_installed(p, 3, 4)
    d = first_use_over(p, [older_lv2(p, "suitable", "3.4", digest="1" * 64, at="2026-10-01T10:00:00Z"),
                           older_lv2(p, "unsuitable", "3.4", digest="2" * 64, reasons=[("unsuitable", "probe.crashed")]),
                           older_lv2(p, "suitable", "3.5", digest="3" * 64, at="2026-12-01T10:00:00Z")])
    try:
        r = d.send("add %s 0" % LV2_URI)
        check(r.startswith(resp("PIN_REFUSED")) and "measured " + OLDER_DAY in r, "the add is refused, with the day: %s" % r)
        check(d.workers() == {} and not request_written(p), "nothing runs and nothing is asked: %s" % d.workers())
    finally:
        d.close()
        p.close()


def refused_in_both_orders(why, version, records, **conf):
    """the add is refused as a crash of a record of this day, whichever of the records the store gives first: they are of one
    binary, which is what the store is read by, and differ in what else they hold"""
    for order in (1, -1):
        p = Plugins()
        version_installed(p, *version)
        d = first_use_over(p, records(p)[::order], lv2_worker="omx-clap-host", **conf)
        try:
            r = d.send("add %s 0" % LV2_URI)
            check(r.startswith(resp("PIN_REFUSED")) and "probe.crashed" in r, "%s, read %s: %s" % (why, order, r))
            check(d.workers() == {} and not request_written(p), "%s, read %s: nothing runs, nothing is asked" % (why, order))
        finally:
            d.close()
            p.close()


@test
def the_older_record_that_decides_is_the_same_in_whichever_order_the_store_is_read():
    """the records of one binary differ in their other files, their version and their day: the newest of the version
    installed decides, of one day the one that asks for more, and of two that ask for the same always the same one"""
    needs_tested_versions()

    def record(p, rating, tested, others, at=OLDER_DAY, **kw):
        files = [("pinned.so", "1" * 64), ("manifest.ttl", others * 64), ("pinned.ttl", others * 64)]
        return dict(older_lv2(p, rating, tested, at=at + "T10:00:00Z", **kw), files=files)

    crash = {"reasons": [("unsuitable", "probe.crashed")]}
    for why, others in (("an earlier record of the version", [("suitable", "3.4", "3", "2026-10-01")]),
                        ("a later record of another version", [("suitable", "3.5", "3", "2026-12-01")]),
                        ("a record of the same day", [("suitable", "3.4", "3")]),
                        ("a second record of the same files", [("suitable", "3.4", "2")]),
                        ("two later ones of one day", [("suitable", "3.4", n, "2026-12-01") for n in ("1", "2")])):
        refused_in_both_orders(why, (3, 4), lambda p, o=others: [record(p, *x) for x in o] + [record(p, "unsuitable", "3.4", "2", **crash)])


@test
def a_crash_of_the_installed_files_refuses_them_in_whichever_order_the_store_is_read():
    """a record of the same binary with other files beside it, or a second record of the same files, hides no crash"""
    needs_older_records()

    def record(p, rating, installed, **kw):
        names = ("pinned.so", "manifest.ttl", "pinned.ttl")
        files = [(f, sha(os.path.join(p.bundle, f)) if installed or f == "pinned.so" else "3" * 64) for f in names]
        return store_pin(p, rating, format="lv2", uri=LV2_URI, files=files, **kw)

    for installed in (False, True):
        for mode in ("first-use", "strict"):
            refused_in_both_orders("other files installed: %s, %s" % (installed, mode), (3, 4), lambda p, i=installed: [
                record(p, "suitable", i), record(p, "unsuitable", True, reasons=[("unsuitable", "probe.crashed")])], pin_mode=mode)


# what a record may hold where its day of measurement belongs: nothing, a word, a text too long to be one
NO_DAY = ("", "yesterday", OLDER_DAY + "T10:00:00" + "0" * 80)


def of_the_installed_version(p, records, **conf):
    """a daemon over these records of other builds of the test's CLAP, installed as version 3.4 by its descriptor"""
    found = os.path.join(p.dir, "found")
    descriptor_of(p, found, "3.4")
    return first_use_over(p, records, descriptor_dir=found, **conf)


@test
def a_record_that_does_not_say_when_it_was_measured_ranks_below_every_one_that_does():
    """what a store holds is not the daemon's to trust: with no day, a text that is none or one too long, a record is never
    the one that decides, first or last in the store. Alone it is no record. One that went well changes nothing"""
    needs_tested_versions()
    crash = {"reasons": [("unsuitable", "probe.crashed")]}
    for at in NO_DAY:
        for first, second in (("1", "2"), ("2", "1")):
            why = "%r, digest %s" % (at[:24], first)
            p = Plugins()
            d = of_the_installed_version(p, [older_pin(p, "suitable", digest=first * 64, at=at, tested_version="3.4"),
                                             older_pin(p, "suitable", digest=second * 64, tested_version="3.5")])
            try:
                d.expect("policy_set * pool:shared", "resp 0")
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                check(d.wait_up(0)[1]["place"] == "own", "%s: the dated one of another version decides: %s" % (why, d.workers()))
                wait_for(lambda: request_written(p), "%s: the request of the check" % why)
            finally:
                d.close()
                p.close()
            for rating in ("suitable", "unsuitable"):
                p = Plugins()
                d = of_the_installed_version(p, [
                    older_pin(p, rating, digest=first * 64, at=at, tested_version="3.4", **(crash if rating != "suitable" else {})),
                    older_pin(p, "unsuitable", digest=second * 64, tested_version="3.4", **crash)])
                try:
                    r = d.send("add %s 0" % p.clap_uri)
                    check(r.startswith(resp("PIN_REFUSED")) and "measured " + OLDER_DAY in r, "%s: the dated crash decides: %s" % (why, r))
                finally:
                    d.close()
                    p.close()
        p = Plugins()
        d = of_the_installed_version(p, [older_pin(p, "suitable", at=at, tested_version="3.4")])
        try:
            held_for_its_check(p, d)
        finally:
            d.close()
            p.close()


@test
def a_refusal_of_the_installed_version_with_no_day_leaves_the_plugin_to_its_check():
    """it may be the newest word on that version, so no milder record is trusted over it, of that version or another, in
    whichever order they are read, under strict too; the log names its reason. One of another version changes nothing"""
    needs_tested_versions()
    for code, dated, unpinnable in (("probe.crashed", "3.4", 0), ("probe.timeout", "3.4", 0), ("probe.crashed", "3.5", 0),
                                    ("probe.crashed", "3.4", 1)):
        for first, second in (("1", "2"), ("2", "1")):
            for mode in ("first-use", "strict"):
                why = "%s, dated %s, digest %s, %s" % (code, dated, first, mode)
                p = Plugins()
                d = of_the_installed_version(p, [
                    older_pin(p, "unsuitable", digest=first * 64, at=NO_DAY[0], tested_version="3.4", unpinnable=unpinnable,
                              reasons=[("unsuitable", code)]),
                    older_pin(p, "suitable", digest=second * 64, tested_version=dated)], pin_mode=mode)
                try:
                    if mode == "strict":
                        d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
                        check(d.workers() == {}, "%s: nothing runs: %s" % (why, d.workers()))
                    else:
                        held_for_its_check(p, d)
                    check("does not say when it was measured (rated unsuitable (%s))" % code in d.log(), "%s: the log: %s" % (why, d.log()[-600:]))
                finally:
                    d.close()
                    p.close()
    for first, second in (("1", "2"), ("2", "1")):
        p = Plugins()
        d = of_the_installed_version(p, [
            older_pin(p, "unsuitable", digest=first * 64, at=NO_DAY[0], tested_version="3.5", reasons=[("unsuitable", "probe.crashed")]),
            older_pin(p, "suitable", digest=second * 64, tested_version="3.4")])
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(d.wait_up(0)[1]["place"] == "pool:shared", "of another version, digest %s: it shares: %s" % (first, d.workers()))
            check(not request_written(p), "of another version, digest %s: no check is asked for" % first)
        finally:
            d.close()
            p.close()


@test
def an_older_record_the_store_refuses_to_give_leaves_the_plugin_to_its_check():
    """the daemon runs on and guesses nothing: whichever record of the version is read first, the plugin is held for its
    check; under strict it is refused as one with no record"""
    needs_tested_versions()
    if not qual_fixture.writes_json_refused():
        raise harness.Skip("the stores of this writer give every record (its module sets JSON_REFUSED = True for one refused)")
    for digests in ("1", "12", "21"):
        for mode in ("first-use", "strict"):
            p = Plugins()
            d = of_the_installed_version(p, [older_pin(p, "suitable", digest=n * 64, tested_version="3.4", json_refused=n == digests[0])
                                             for n in digests], pin_mode=mode)
            try:
                if mode == "strict":
                    d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
                    check(d.workers() == {}, "%s: nothing runs: %s" % (digests, d.workers()))
                else:
                    held_for_its_check(p, d)
            finally:
                d.close()
                p.close()


@test
def the_record_of_another_version_grants_no_chain_and_no_thread_pool():
    """isolated for real-time faults only shares the worker of its chain, and pool=cores starts a worker with the thread pool
    on: a record of the same version gives both, one of another version neither"""
    needs_tested_versions()
    for same in (True, False):
        p = Plugins()
        found = os.path.join(p.dir, "found")
        descriptor_of(p, found, "3.4" if same else "3.5")
        old = older_pin(p, tested_version="3.4", **qual_fixture.own_chain_verdict())
        d = first_use_over(p, [old], descriptor_dir=found)
        try:
            for inst in (0, 1):
                placed(d.send("add %s %d to 5" % (p.clap_uri, inst)))
                d.wait_up(inst)
            check((d.holder(0)[0] == d.holder(1)[0]) == same, "same version %s: the chain's worker: %s" % (same, d.workers()))
        finally:
            d.close()
            p.close()
        p = Plugins()
        found = os.path.join(p.dir, "found")
        descriptor_of(p, found, "3.4" if same else "3.5")
        d = first_use_over(p, [older_pin(p, "suitable", tested_version="3.4", steps=[("pool", "cores")])], descriptor_dir=found)
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            _, w = d.wait_up(0)
            check(pool_arg(w["pid"]) == (["--thread-pool=on"] if same else []), "same version %s: its thread pool: %s" % (same, w))
        finally:
            d.close()
            p.close()


@test
def two_lv2_plugins_an_older_record_refuses_for_time_or_memory_share_no_worker():
    """each runs alone, so a chain of the two is no chain of one worker"""
    needs_older_records(deciding=True)
    for code in ("probe.timeout", "probe.memory-limit"):
        p = Plugins()
        d = first_use_over(p, [older_lv2(p, "unsuitable", None, reasons=[("unsuitable", code)])], lv2_worker="omx-clap-host")
        try:
            for inst in (1, 2):
                d.expect("add %s %d" % (LV2_URI, inst), "resp %d" % inst)
                d.wait_up(inst)
            d.expect("chain 9 1 2", resp("PLACEMENT_INVALID"))
            check(d.wait_up(1)[0] != d.wait_up(2)[0], "%s: each has its own worker: %s" % (code, d.workers()))
        finally:
            d.close()
            p.close()


@test
def a_plugin_that_crashed_its_check_is_refused_over_its_older_record_until_its_files_change():
    """the answer says the crash and that nothing was stored: the older record that still is the store's word is used no more
    by a new add, and what plays plays on. Other files installed since were not in that check: they are asked for"""
    needs_older_records()
    p = Plugins()
    d = first_use_over(p, [older_pin(p, "suitable")])
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        name, before = d.wait_up(0)
        wait_for(lambda: request_written(p), "the request of the check")
        spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "probe.crashed"})

        def refused():
            if d.send("add %s 1" % p.clap_uri).startswith(resp("PIN_REFUSED")):
                return True
            d.send("remove 1")  # the answer is not read yet
            return False
        wait_for(refused, "the next add refused")
        check(d.holder(0)[0] == name and d.holder(0)[1]["pid"] == before["pid"], "the first plays on: %s" % d.workers())
        write(p.clap, b"the build that cures the crash")
        d.expect("add %s 2" % p.clap_uri, "resp 2")
        d.wait_up(2)
        wait_for(lambda: request_written(p) and sha(p.clap) in str(spool_requests(p)), "the check of the new files asked for")
    finally:
        d.close()
        p.close()


@test
def a_record_of_the_installed_files_from_another_class_of_machine_is_no_pin_here():
    """the same files measured on a Raspberry Pi say nothing of a PC"""
    needs_older_records()
    p = Plugins()
    d = first_use_over(p, [store_pin(p, "suitable", host_class="rpi5")])
    try:
        held_for_its_check(p, d)
    finally:
        d.close()
        p.close()


@test
def a_pin_somebody_wrote_and_the_choice_of_the_user_hold_over_the_record_of_another_build():
    """a pin of the installed files in a pins.d file or in the host's own places the plugin by its verdict, and a
    pin_accept takes the request of the check back; the older record then neither isolates the plugin nor asks again"""
    needs_older_records()
    for who in ("package", "host", "accepted"):
        p = Plugins()
        if who == "package":
            pins_d(p, {"10-a.pins": [pin_line(p, "in-process")]})
        elif who == "host":
            os.makedirs(os.path.dirname(p.store), exist_ok=True)
            write(p.store, (pin_line(p, "in-process") + "\n").encode())
        d = first_use_over(p, [older_pin(p, "suitable")])
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            if who == "accepted":
                d.expect("add %s 1" % p.clap_uri, "resp 1")
                wait_for(lambda: request_written(p), "the request of the check")
                d.expect("pin_accept %s" % p.clap_uri, "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            _, w = d.wait_up(0)
            check(w["place"] == ("own" if who == "accepted" else "pool:shared"), "%s: his pin places it: %s" % (who, w))
            check(spool_requests(p) == {}, "%s: no check is asked for: %s" % (who, spool_requests(p)))
        finally:
            d.close()
            p.close()


@test
def a_check_that_ends_without_a_verdict_leaves_the_store_unread_and_its_insert_alone_unless_the_plugin_crashed():
    """an answer that says nothing was stored: the daemon opens the store no more for it, since the store is the file it was.
    The insert goes live, alone; one whose check the plugin crashed stays held, and its files are not hashed again"""
    for shim in (WAITID_COUNT, OPEN_COUNT):
        if not os.path.exists(shim):
            raise Fail("the shim %s is not built: make %s" % (shim, os.path.relpath(shim, ROOT)))
    p = Plugins()
    hashes = os.path.join(p.dir, "hashes.log")
    counter = os.path.join(p.dir, "opens")
    with open(counter, "wb") as f:
        f.write(b"\0" * 24)
    store = os.path.join(p.dir, "qualification.sqlite")
    put_store(store, [])
    d = p.daemon(conf={"pin_mode": "first-use"},
                 env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store, "LD_PRELOAD": WAITID_COUNT + ":" + OPEN_COUNT,
                      "WAITID_COUNT": counter, "OPEN_COUNT_LOG": hashes, "OPEN_COUNT_ROOT": os.path.realpath(p.dir),
                      "OPEN_COUNT_HASHES": "1"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.wait_event("qualify_requested %s" % p.clap_uri)
        added_settled(d, p.clap_uri)
        before, read = store_opens(counter), os.path.getsize(hashes) if os.path.exists(hashes) else 0
        check(before >= 1, "positive control: the shim counted the opens of the start and the add: %d" % before)
        check(read, "positive control: the shim wrote the files the add hashed")
        spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "probe.crashed"})
        time.sleep(1.0)
        check(d.workers() == {}, "a crash keeps it held: %s" % d.workers())
        d.expect("instance_info 0", held_info("no-verdict"))
        check(os.path.getsize(hashes) == read, "the plugin was looked at again: %s" % open(hashes).read()[read:])
        spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "no audio cpus"})
        wait_for(lambda: d.workers() != {}, "the worker of the insert no check speaks of")
        check(own_worker_of(d, 0), "alone: %s" % d.workers())
        check(store_opens(counter) == before, "the store was opened again: %d, %d" % (before, store_opens(counter)))
    finally:
        d.close()
        p.close()


@test
def a_crash_that_is_answered_after_the_insert_went_live_holds_the_plugins_next_add():
    """plugin-hostd#212: the wait was over, and the plugin plays alone, when the runner answers that the plugin crashed its
    check. The live insert is not cut; the plugin added again is held"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.wait_event("qualify_requested %s" % p.clap_uri)
        spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "no audio cpus"})
        wait_for(lambda: d.workers() != {}, "live alone")
        spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "probe.crashed"})
        time.sleep(1.0)
        check(own_worker_of(d, 0), "the live insert plays on: %s" % d.workers())
        d.expect("add %s 1" % p.clap_uri, "resp 1")
        d.expect("instance_info 1", held_info("no-verdict"))
        check(own_worker_of(d, 0) and len(d.workers()) == 1, "no worker loads the crashed plugin again: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_held_insert_that_is_refused_when_its_wait_ends_says_so_once_and_is_tried_again():
    """plugin-hostd#212: at the end of its wait the insert is refused, by its changed files or by its worker. The log says it
    once, and the insert is live once the cause is gone and another check ends, or the plugin is added again"""
    for cause, code in (("files", resp("PIN_BINARY_MISMATCH")), ("worker", "resp -101")):
        for again in ("check", "add"):
            p = Plugins()
            _, other_uri = other_clap(p)
            refuse = os.path.join(p.dir, "refuse")
            d = p.daemon(conf={"pin_mode": "first-use"}, env={"FAKE_REFUSE_ADD": refuse})
            try:
                with open(p.clap, "rb") as f:
                    build = f.read()
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                d.wait_event("qualify_requested %s" % p.clap_uri)
                if cause == "files":
                    write(p.clap, b"a build put over it")
                else:
                    write(refuse, b"")
                spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "no audio cpus"})
                said = "instance 0 (%s): its add was refused (%s); it stays bypassed" % (p.clap_uri, code)
                wait_for(lambda: said in d.log(), "%s: the log says it: %s" % (cause, d.log()[-600:]))
                spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "no audio cpus"})
                time.sleep(1.0)
                check(d.log().count(said) == 1 and d.workers() == {}, "%s: tried again, said once: %s" % (cause, d.log()[-600:]))
                if cause == "files":
                    write(p.clap, build)
                else:
                    os.unlink(refuse)
                if again == "check":
                    spool_answer(p, {"uri": p.clap_uri, "stored": False, "reason": "no audio cpus"})
                    wait_for(lambda: d.workers() != {}, "%s: live at the end of the next check" % cause)
                else:
                    d.expect("add %s 1" % p.clap_uri, "resp 1")
                    check(own_worker_of(d, 1), "%s: the second plays: %s" % (cause, d.workers()))
                check(own_worker_of(d, 0), "%s: the first plays: %s" % (cause, d.workers()))
            finally:
                d.close()
                p.close()


@test
def a_check_that_ends_while_a_write_waits_for_the_disk_is_looked_at_once_it_is_done():
    """a check ends while the daemon writes (here the request of a second plugin's check, on a disk that is held): the pins
    are not read under the write, and the insert goes live once the disk is done, with no word from anyone"""
    p = Plugins()
    other, other_uri = other_clap(p)
    store = os.path.join(p.dir, "qualification.sqlite")
    mark, env, held = slow_disk(p, 0, hold=True)
    os.unlink(held)  # the disk is quick until the second plugin's request is to wait for it
    d = p.daemon(conf={"pin_mode": "first-use"}, env=dict(env, PLUGIN_HOSTD_TEST_QUALIFICATION_STORE=store))
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.wait_event("qualify_requested %s" % p.clap_uri)
        write(held, b"")
        d.expect("add %s 1" % other_uri, "resp 1")
        wait_for(lambda: in_flight(mark), "positive control: a write waits for the disk")
        # the record comes after that add, which reads the store itself
        put_store(store, [store_pin(p, "suitable", steps=[("isolated", "isolated")])])
        spool_answer(p, {"uri": p.clap_uri, "stored": True})
        time.sleep(1.0)
        check(d.workers() == {} and in_flight(mark), "nothing is read while the write waits: %s" % d.workers())
        os.unlink(held)
        wait_for(lambda: d.workers() != {}, "the worker of the insert once the write is done")
        check([w["inst"] for w in d.workers().values()] == [[0]], "the checked plugin alone: %s" % d.workers())
    finally:
        if os.path.exists(held):
            os.unlink(held)
        d.close()
        p.close()


@test
def a_request_that_was_answered_before_this_run_is_asked_again():
    """a plugin whose check ended in an earlier run and whose files have changed since (an upgrade): the request and the
    answer of then lie in the spool, and the runner checks no request that has an answer. The add asks anew: the request
    names the files of today, the old answer is gone, qualify_requested is said. A request that still waits for its
    answer is left as it is, and nothing is said"""
    p = Plugins()
    conf = {"pin_mode": "first-use"}
    try:
        d = p.daemon(conf=conf)
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            d.wait_event("qualify_requested %s" % p.clap_uri)
        finally:
            d.close()
        spool = os.path.join(os.path.dirname(p.store), "qualify")
        name, = spool_requests(p)
        today = spool_requests(p)[name]
        old = ["uri %s" % p.clap_uri, "file omx-fault.clap %s" % ("0" * 64)]
        for answered in (True, False):
            with open(os.path.join(spool, name), "w") as f:
                f.write("\n".join(old) + "\n")
            if answered:
                spool_answer(p, {"uri": p.clap_uri, "stored": True})
            d = p.daemon(conf=conf)
            try:
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                if answered:
                    d.wait_event("qualify_requested %s" % p.clap_uri)
                    check(spool_requests(p) == {name: today}, "asked anew, the old answer gone: %s" % spool_requests(p))
                else:
                    time.sleep(0.5)
                    check(spool_requests(p) == {name: old}, "the request that waits stays: %s" % spool_requests(p))
                    check(not [e for e in d.events if e.startswith("qualify_requested")], "nothing is said: %s" % d.events)
            finally:
                d.close()
    finally:
        p.close()


def store_opens(counter):
    """the daemon's opens of the qualification store so far, as the shim counted them (its third long)"""
    with open(counter, "rb") as f:
        return struct.unpack("@3l", f.read(24))[2]


@test
def the_pins_are_read_again_once_for_a_replaced_store_whichever_read_opened_it():
    """one open store serves the pins and the figures, so an estimate can be the first to see a replaced one: the next add
    still takes its pin from the new store (here a refused one: the plugin runs alone), and reads the pins again once. An add with nothing changed
    reads no file of the pins_dir"""
    if not os.path.exists(OPEN_COUNT):
        raise Fail("the open-count shim %s is not built: make tests/open-count.so" % OPEN_COUNT)
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    count = os.path.join(p.dir, "opens.log")
    try:
        pins_d(p, {"10-other.pins": [pin_line(p, uri=other_clap(p)[1])]})
        put_store(store, [store_pin(p, "suitable")])
        d = p.daemon(conf={"pin_mode": "first-use"},
                     env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store, "LD_PRELOAD": OPEN_COUNT, "OPEN_COUNT_LOG": count,
                          "OPEN_COUNT_ROOT": p.pins_dir})

        def reads(verb, answer):
            """how often the daemon read the pins_dir's file while it answered the verb with these words first"""
            since = os.path.getsize(count)
            got = d.send(verb)
            check((got + " ").startswith(answer + " "), "%s answered %s, not %s" % (verb, got, answer))
            with open(count) as f:
                f.seek(since)
                return len([l for l in f.read().splitlines() if l.startswith("%d " % d.proc.pid) and l.endswith(".pins")])
        try:
            check(os.path.getsize(count) > 0, "the start read the pins_dir's file")
            for n in (0, 1):
                again = reads("add %s %d" % (p.clap_uri, n), "resp %d" % n)
                check(again == 0, "an add with nothing changed read the pins %d times" % again)
            put_store(store, [store_pin(p, "unsuitable")])
            check(reads("estimate 48000 128 %s" % p.clap_uri, "resp 0") == 0, "an estimate reads no pin again")
            for n, expected in ((2, 1), (3, 0)):
                again = reads("add %s %d" % (p.clap_uri, n), "resp %d" % n)
                check(again == expected, "the add read the pins %d times, not %d" % (again, expected))
                check(d.holder(n)[1]["place"] == "own", "its pin is the new store's: %s" % d.workers())
        finally:
            d.close()
    finally:
        p.close()


@test
def an_idle_daemon_never_opens_the_store_again_and_a_reload_opens_only_one_that_failed():
    """the owner's ruling of 2026-12-03: the pins and the store are read only when loading (the start, an add, a plan,
    pin_reload or the sync's notice), never by the idle tick. On the test console plugin-hostd 0.23.9 with no worker burned 75% of a
    core: every tick reopened the store (pins_changed read the handle pins_reload had closed as a store that now opens)
    and read it whole. Over two seconds of idle ticks the daemon opens neither a store that opens, after a reload, nor
    one that fails to open; pin_reload tries that one again, once, and opens no store whose file is the one it holds
    open, and neither does an add after it"""
    if not os.path.exists(WAITID_COUNT):
        raise Fail("the count shim %s is not built: make tests/waitid-count.so" % WAITID_COUNT)
    for case in ("a store that opens", "a store that fails to open"):
        p = Plugins()
        store = os.path.join(p.dir, "qualification.sqlite")
        counter = harness.scratch_path("plugin-hostd-opens.")
        with open(counter, "wb") as f:
            f.write(b"\0" * 24)
        if case == "a store that opens":
            put_store(store, [store_pin(p, "suitable")])
        else:
            write(store, b"not a qualification store\n" * 64)
        d = p.daemon(env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store, "LD_PRELOAD": WAITID_COUNT,
                          "WAITID_COUNT": counter})
        try:
            started = store_opens(counter)
            check(started >= 1, "%s: the start opened it: %d" % (case, started))
            before = store_opens(counter)
            d.expect("pin_reload", "resp 0")
            reloaded = store_opens(counter) - before
            check(reloaded == (case != "a store that opens"), "%s: pin_reload opened it %d times" % (case, reloaded))
            before = store_opens(counter)
            time.sleep(2.0)
            idle = store_opens(counter) - before
            check(idle == 0, "%s: two seconds of idle ticks opened it %d times" % (case, idle))
            if case == "a store that opens":
                before = store_opens(counter)
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                check(store_opens(counter) == before, "%s: an add opened it %d times" % (case, store_opens(counter) - before))
                before = store_opens(counter)
                time.sleep(1.0)
                check(store_opens(counter) == before, "%s: idle after the add: %d opens" % (case, store_opens(counter) - before))
        finally:
            d.close()
            p.close()
            if os.path.exists(counter):
                os.unlink(counter)


@test
def the_store_is_opened_once_for_every_read_and_again_only_when_its_file_changed():
    """#112: an open of the store checks its schema and every word it holds, 0.15 s on a Raspberry Pi 5 for the 30 MB one,
    and each add, plan and estimate paid for one. One open store now serves every read, the pins' too: an estimate, an add,
    a plan and a remove of a store that did not change open nothing. A store replaced while the daemon runs (a new file
    renamed over it, as an update of its package does) still counts at once: the next estimate opens it, once, and answers
    with the new figure, and the add after it, which reads its pin there, opens nothing"""
    if not os.path.exists(WAITID_COUNT):
        raise Fail("the count shim %s is not built: make tests/waitid-count.so" % WAITID_COUNT)
    p = Plugins()
    counter = harness.scratch_path("plugin-hostd-opens.")
    with open(counter, "wb") as f:
        f.write(b"\0" * 24)
    d = p.daemon(conf={"pin_mode": "first-use"}, env={"LD_PRELOAD": WAITID_COUNT, "WAITID_COUNT": counter})
    one, two = clap_n(p, 1), clap_n(p, 2)
    estimate = "estimate 48000 128 %s" % one

    def opens(verb, answer, expected, why):
        """the daemon answers the verb, with these words first (the memory in use follows a figure), and opens the store so
        many times"""
        before = store_opens(counter)
        got = d.send(verb)
        check((got + " ").startswith(answer + " "), "%s answered %s" % (verb, got))
        n = store_opens(counter) - before
        check(n == expected, "%s: %s opened the store %d times" % (why, verb.split()[0], n))
    try:
        for n in (1, 2):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        for ns, percent in ((2000, "9.60"), (3000, "14.40")):
            answer = "resp 0 64 %s" % percent
            cell_for(d, "org.openmixer.fault.1", ns, measured=64)
            opens(estimate, answer, 1, "a replaced store")
            for verb, reply in ((estimate, answer), ("add %s 1" % one, "resp 1"), ("add %s 2" % two, "resp 2"), ("plan 1 1 2", "resp 0"), ("remove 2", "resp 0"),
                                ("add %s 2" % two, "resp 2"), ("remove 2", "resp 0"), ("remove 1", "resp 0"),
                                (estimate, answer)):
                opens(verb, reply, 0, "a store that did not change")
    finally:
        d.close()
        p.close()
        if os.path.exists(counter):
            os.unlink(counter)


@test
def a_first_add_of_code_no_store_record_holds_is_held_and_asks_for_its_check_R_112():
    """plugin-hostd#424, the Zynthian Pi's first-use proof: a CLAP whose code no record of the qualification store holds
    is held at its first add under first-use (no worker, one spool request, qualify_requested once, instance_info
    no-verdict), whether the store holds no record of it or a record of other code. The pin of an ELF file is its
    elf-load/1 digest, the segments the loader maps: bytes appended past them (the Pi's probe, five bytes on the .clap)
    are the same code, so the record of the qualified build still holds for it and it is admitted, as the Pi saw"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    one, code = (os.path.join(p.dir, n) for n in ("one.so", "code.so"))
    build_elf(p, one, "one/build")
    build_elf(p, code, "one/build", define="43")
    pin_one, pin_code = pin_digest(one)[0], pin_digest(code)[0]
    check(pin_one != pin_code, "the injection landed: the code change has another pin (%s, %s)" % (pin_one[:12], pin_code[:12]))

    def held_with_one_request(d, inst, digest):
        d.expect("add %s %d" % (p.clap_uri, inst), "resp %d" % inst)
        check(d.workers() == {}, "no worker holds the plugin whose code no record holds: %s" % d.workers())
        check(p.received() == [], "no worker was asked anything: %s" % p.received())
        d.wait_event("qualify_requested %s" % p.clap_uri)
        d.expect("instance_info %d" % inst, held_info("no-verdict"))
        req = spool_requests(p)
        check(len(req) == 1, "exactly one request is in the spool: %s" % req)
        check(list(req.values())[0] == ["uri %s" % p.clap_uri, "file omx-fault.clap %s" % digest],
              "the request names the files as they are now: %s" % req)
        d.expect("add %s %d" % (p.clap_uri, inst + 1), "resp %d" % (inst + 1))
        check(d.workers() == {} and len(spool_requests(p)) == 1, "a second add is held too and asks nothing more: %s %s"
              % (d.workers(), spool_requests(p)))
        check(len([e for e in d.events if e.startswith("qualify_requested")]) == 1, "said once: %s" % d.events)

    try:
        # a store that holds no record of the plugin at all
        put_store(store, [])
        shutil.copyfile(code, p.clap)
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            held_with_one_request(d, 0, pin_code)
        finally:
            d.close()
        shutil.rmtree(os.path.dirname(p.store), ignore_errors=True)
        # a store whose record of the plugin is of other code: the qualified build, not these bytes
        put_store(store, [store_pin(p, "suitable", digest=pin_one, steps=[("isolated", "isolated")])])
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            held_with_one_request(d, 0, pin_code)
        finally:
            d.close()
        shutil.rmtree(os.path.dirname(p.store), ignore_errors=True)
        # positive control, the Pi's probe: the qualified build with five bytes appended is other bytes and the same
        # code, so the record holds and the add is live in a worker of its own
        with open(one, "rb") as f:
            write(p.clap, f.read() + b"xxxxx")
        check(sha(p.clap) != sha(one) and pin_digest(p.clap)[0] == pin_one,
              "appended bytes change the file and not its pin: %s %s" % (sha(p.clap)[:12], pin_digest(p.clap)[0][:12]))
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            w = d.holder(0)[1]
            check(w["place"] == "own" and w["state"] == "up", "the record of its code admits it: %s" % w)
            check(spool_requests(p) == {}, "a plugin whose code a record holds asks for no check: %s" % spool_requests(p))
        finally:
            d.close()
    finally:
        p.close()


@test
def the_store_pin_takes_the_history_adjusted_verdict_of_this_class():
    """the daemon reads the history-adjusted verdict as the store records it (the owner's ruling of 2026-11-28): a record
    measured suitable whose adjust block of this daemon's history class (host_class) says refused refuses the add; the
    block of another class leaves the measured verdict"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    klass = "x86_64/test/class"
    try:
        put_store(store, [store_pin(p, "suitable", history=[(klass, [("omx-clap-host", "in-process", "refused")])])])
        d = p.daemon(conf={"host_class": klass}, env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, resp("PIN_REFUSED"))
        finally:
            d.close()
        d = p.daemon(conf={"host_class": "aarch64/other/class"}, env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
        finally:
            d.close()
    finally:
        p.close()


@test
def a_quick_check_that_ended_with_no_figures_refuses_its_files_and_first_use_only_those_that_crashed():
    """a quick check that crashed, outgrew its memory limit or ran past its budget is a record of the store with no
    figures: under strict the daemon answers -516 for those very files, each of the three; other bytes are no match.
    Under first-use the crash refuses them too, with its reason, until the user accepts the plugin; the other two load
    alone, with the check's end as a warning (plugin-hostd#197)"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    refused = resp("PIN_REFUSED")
    try:
        for reason in ("probe.crashed", "probe.memory-limit", "probe.timeout"):
            put_store(store, [], no_figures=[no_figures_of(p, reason)])
            d = p.daemon(env=env)
            try:
                why = "%s its pin carries verdict=refused: a check of its files ended with no figures (%s)" % (refused, reason)
                d.expect("add %s 0" % p.clap_uri, why)
                d.expect("add %s 0" % p.clap_uri, why)
                said = [line for line in d.log().splitlines()
                        if "the qualification store holds a check" in line and "ended with no figures (%s)" % reason in line]
                check(len(said) == 1, "stderr names the reason %s once for the store it is from: %s" % (reason, d.log()))
                check(("the plugin crashed" in said[0]) == (reason == "probe.crashed") and "refused" not in said[0],
                      "it says a crash of the crash alone, and whether the plugin is refused is the pin mode's: %s" % said[0])
            finally:
                d.close()
        put_store(store, [], no_figures=[no_figures_of(p, "probe.timeout", digest="0" * 64)])
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
        finally:
            d.close()
        for reason in ("probe.memory-limit", "probe.timeout"):
            put_store(store, [], no_figures=[no_figures_of(p, reason)])
            d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
            try:
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                check(d.holder(0)[1]["place"] == "own", "it runs alone: %s" % d.workers())
                warned = [line for line in d.log().splitlines() if "it runs all the same" in line and reason in line]
                check(len(warned) == 1 and p.clap_uri in warned[0], "with the end of its check as a warning: %s" % d.log())
            finally:
                d.close()
        put_store(store, [], no_figures=[no_figures_of(p, "probe.crashed")])
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, "%s its pin carries verdict=refused: a check of its files ended with no figures "
                     "(probe.crashed)" % refused)
            check(d.workers() == {}, "no worker saw it: %s" % d.workers())
            d.expect("pin_accept %s" % p.clap_uri, "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(own_worker_of(d, 0), "accepted, it runs alone: %s" % d.workers())
        finally:
            d.close()
    finally:
        p.close()


@test
def a_refused_add_says_what_refused_it():
    """the reason after the code: a plugin the store rates unsuitable names the code that decided it, or the rating alone
    where the store says no deciding code; a changed file names the file, and pin_accept under strict says where it is taken"""
    decided = " (hosting.stability.crashed)" if qual_fixture.writes_deciding() else ""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    try:
        put_store(store, [store_pin(p, "unsuitable", reasons=[("conditional", "hosting.rt-safety.violations-in-run"),
                                                              ("unsuitable", "hosting.stability.crashed")])])
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, "%s its pin carries verdict=refused: rated unsuitable%s" %
                     (resp("PIN_REFUSED"), decided))
            d.expect(p.lv2_pin(), "resp 0")
            write(os.path.join(p.bundle, "pinned.so"), b"another build")
            said = d.send("add %s 1" % LV2_URI)
            check(harness.answered(said, resp("PIN_BINARY_MISMATCH")) and "pinned.so" in said, "the file is named: %s" % said)
            said = d.send("add urn:test:nowhere 1")
            check(said.startswith("resp -") and "pinned.so" not in said, "a reason is of its own plugin: %s" % said)
        finally:
            d.close()
    finally:
        p.close()


@test
def a_plugin_whose_uri_starts_with_the_prefix_and_two_slashes_is_added_by_its_whole_uri():
    """lv2://host/name is a plugin's own uri, not the format word before one: with its format said in front or not, the
    pin and the worker get it whole"""
    p = Plugins()
    uri = "lv2://example.org/pinned"
    write(os.path.join(p.bundle, "manifest.ttl"), (MANIFEST % uri).encode())
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        for n, asked in enumerate((uri, "lv2:" + uri)):
            d.expect("pin_accept %s" % asked if n else "add %s 0" % uri, "resp 0")
            d.expect("add %s %d" % (asked, n + 1), "resp %d" % (n + 1))
        check(set(v.split()[1] for v in p.verbs("add")) == {uri}, "the worker is given the whole uri: %s" % p.received())
    finally:
        d.close()
        p.close()


@test
def a_plugin_the_store_refuses_for_no_crash_runs_alone_under_first_use():
    """a failed qualification that saw no crash is advice (plugin-hostd#197): under first-use the plugin loads, alone in a
    worker of its own, never in a pool or a chain. Strict refuses it, and so does a
    refusal the controller wrote (pin_set), which pin_accept alone lifts"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    refused = resp("PIN_REFUSED")
    try:
        put_store(store, [store_pin(p, "unsuitable")])
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("policy_set * pool:shared", "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            d.expect("add %s 1" % p.clap_uri, "resp 1")
            check(own_worker_of(d, 0) and own_worker_of(d, 1), "each alone, not in the policy's pool: %s" % d.workers())
            check("%s: its pin carries verdict=refused" % p.clap_uri in d.log(), "the log says what the store holds: %s" % d.log())
            d.expect("add %s 2 pool:x" % p.clap_uri, resp("PLACEMENT_INVALID"))
            d.expect("pin_reload", "resp 0")
            check(d.holder(0)[1]["pin_refused"] == [], "a warning marks no instance: %s" % d.workers())
            d.expect(p.clap_pin() + " verdict=refused", "resp 0")
            d.expect("add %s 2" % p.clap_uri, refused)
            d.expect("pin_accept %s" % p.clap_uri, "resp 0")
            d.expect("add %s 2" % p.clap_uri, "resp 2")
        finally:
            d.close()
        d = p.daemon(env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, refused)
        finally:
            d.close()
    finally:
        p.close()


@test
def a_plugin_the_store_saw_crash_is_refused_under_first_use_until_the_user_takes_it():
    """the owner's ruling of 2026-12-28 (plugin-hostd#197): a crash the qualification found refuses the plugin under
    first-use too, with the code that says so, whichever way the record says it: the probe's, the host's signal, a crash on
    the rig, or three crashes alone in its history here. The crash is named over another refusal of the same files. The
    user can still load it knowingly, by pin_accept or by a pin_set of his own"""
    if not qual_fixture.writes_deciding():
        raise harness.Skip("the stores of this writer say no deciding code (its module sets DECIDING = True when they do)")
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    klass = "x86_64/test/class"
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    unsuitable = lambda code: store_pin(p, "unsuitable", reasons=[("unsuitable", code)])
    refused = resp("PIN_REFUSED") + " its pin carries verdict=refused: "
    try:
        for code in ("probe.crashed", "hosting.stability.crashed", "hosting.stability.crashed-attributed-plugin",
                     "omx-clap-host.signal-SIGABRT", "omx-clap-host.died", "omx-clap-host.died-on-add"):
            put_store(store, [unsuitable(code)])
            d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
            try:
                d.expect("add %s 0" % p.clap_uri, refused + "rated unsuitable (%s)" % code)
                check(d.workers() == {}, "no worker saw it: %s" % d.workers())
                if code == "probe.crashed":
                    d.expect("pin_accept %s" % p.clap_uri, "resp 0")
                else:
                    d.expect(p.clap_pin() + " verdict=isolated", "resp 0")
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                check(own_worker_of(d, 0), "taken knowingly, it runs alone: %s" % d.workers())
            finally:
                d.close()
            shutil.rmtree(os.path.dirname(p.store), ignore_errors=True)
        for code in ("omx-clap-host.resp-102", "hosting.cost.above-ceiling", "hosting.stability.crash-unattributed"):
            put_store(store, [unsuitable(code)])
            d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
            try:
                d.expect("add %s 0" % p.clap_uri, "resp 0")
                check(own_worker_of(d, 0), "%s is no crash, it runs alone: %s" % (code, d.workers()))
            finally:
                d.close()
        put_store(store, [unsuitable("hosting.cost.above-ceiling")], no_figures=[no_figures_of(p, "probe.crashed")])
        d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, refused + "a check of its files ended with no figures (probe.crashed)")
        finally:
            d.close()
        put_store(store, [store_pin(p, "suitable", history=[(klass, [("omx-clap-host", "isolated", "refused")])])])
        d = p.daemon(conf={"pin_mode": "first-use", "host_class": klass}, env=env)
        try:
            d.expect("add %s 0" % p.clap_uri, refused + "rated suitable, refused by its history here")
        finally:
            d.close()
    finally:
        p.close()


@test
def a_plugin_its_run_alone_refused_is_refused_when_it_crashed_there_and_runs_when_it_did_not():
    """a record rated by its probe while the run alone in a worker refused it: the code of that step says whether the
    plugin crashed there. A crash refuses it under first-use as any other, over a rating that is no crash too; one that was
    silent, or that could not be added, runs, alone; one whose step says no code is refused, for it may have crashed"""
    if not qual_fixture.writes_step_codes():
        return
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    refused = resp("PIN_REFUSED") + " its pin carries verdict=refused: "
    unread = "why its record in the qualification store refuses it could not be read"
    try:
        for rating, code, why in (("suitable", "isolated.crashed", "rated suitable, refused by its run alone (isolated.crashed)"),
                                  ("unsuitable", "isolated.crashed", "rated unsuitable, refused by its run alone (isolated.crashed)"),
                                  ("suitable", None, unread),
                                  ("suitable", "isolated.silent-output", None), ("suitable", "isolated.not-added", None)):
            put_store(store, [store_pin(p, rating, steps=[("isolated", "refused")],
                                        step_codes={"isolated": code} if code else {})])
            d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
            try:
                d.expect("add %s 0" % p.clap_uri, refused + why if why else "resp 0")
                check(d.workers() == {} if why else own_worker_of(d, 0), "%s %s: %s" % (rating, code, d.workers()))
            finally:
                d.close()
    finally:
        p.close()


@test
def a_check_that_refuses_a_waiting_insert_makes_it_live_alone_unless_it_crashed():
    """the insert that waits bypassed for its check (R-112) goes live once the store holds the check's end, a refusal
    too; a check the plugin crashed keeps it bypassed, its state refused, until pin_accept"""
    p = Plugins()
    store = os.path.join(p.dir, "qualification.sqlite")
    d = p.daemon(conf={"pin_mode": "first-use"}, env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(d.workers() == {}, "bypassed first: %s" % d.workers())
        put_store(store, [], no_figures=[no_figures_of(p, "probe.timeout")])
        d.expect("pin_reload", "resp 0")
        check(own_worker_of(d, 0), "live, alone: %s" % d.workers())
    finally:
        d.close()
    os.unlink(store)
    shutil.rmtree(os.path.dirname(p.store), ignore_errors=True)
    d = p.daemon(conf={"pin_mode": "first-use"}, env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        put_store(store, [], no_figures=[no_figures_of(p, "probe.crashed")])
        d.expect("pin_reload", "resp 0")
        check(d.workers() == {}, "a crash keeps it bypassed: %s" % d.workers())
        check(d.send("instance_info 0").split()[4] == "refused", "and says so: %s" % d.send("instance_info 0"))
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        check(own_worker_of(d, 0), "accepted, it is live, alone: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_pins_d_refusal_wins_over_any_other_pins_d_pin_and_over_the_host():
    """issue 42, decisions of 2026-10-18: a pins.d pin of verdict=refused wins over another pins.d pin of its uri in
    either name order, and nothing of the host overrides it: not the pin store, not the qualification store, not pin_set, not
    pin_clear. Only the user's pin_accept does (a_user_can_load_a_plugin_its_package_refused)"""
    p = Plugins()
    refused = resp("PIN_REFUSED")
    try:
        other, other_uri = other_clap(p)
        for files in ({"10-a.pins": [pin_line(p, "refused")], "20-b.pins": [pin_line(p, "isolated")]},
                      {"10-a.pins": [pin_line(p, "isolated")], "20-b.pins": [pin_line(p, "refused")]},
                      {"10-a.pins": [pin_line(p, "refused"), pin_line(p, "isolated")]}):
            pins_d(p, files)
            r = add_answer(p, {})
            check(harness.answered(r, refused), "a refusal wins whichever file or line comes last (%s): %r" % (sorted(files), r))
        pins_d(p, {"10-a.pins": [pin_line(p, "refused"), pin_line(p, "isolated", uri=other_uri, clap=other)]})
        # the pin store and the qualification store both hold the same files as isolated
        os.makedirs(os.path.dirname(p.store), exist_ok=True)
        write(p.store, ("pin_set %s\n" % pin_line(p, "isolated")).encode())
        qual = os.path.join(p.dir, "qualification.sqlite")
        put_store(qual, [store_pin(p, "suitable", steps=[("isolated", "isolated")])])
        d = p.daemon(conf={"pin_mode": "first-use"}, env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": qual})
        try:
            r = d.send("add %s 0" % p.clap_uri)
            check(harness.answered(r, refused), "the pin store and the qualification store do not override a pins.d refusal: %r" % r)
            r = d.send("pin_set %s" % pin_line(p, "isolated"))
            check(harness.answered(r, refused), "pin_set of a uri a pins.d pin refuses answers PIN_REFUSED: %r" % r)
            d.expect("pin_clear %s" % p.clap_uri, "resp 0")
            d.expect("pin_clear all", "resp 0")
            r = d.send("add %s 0" % p.clap_uri)
            check(harness.answered(r, refused), "after pin_set and pin_clear the refusal still holds: %r" % r)
            check(d.workers() == {} and p.received() == [], "no worker saw it: %s %s" % (d.workers(), p.received()))
            # positive control: the other plugin of the same file runs
            d.expect("add %s 1" % other_uri, "resp 1")
        finally:
            d.close()
        # the store alone: its line has no effect and is not dropped from the store either
        write(p.store, ("pin_set %s\n" % pin_line(p, "isolated")).encode())
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            r = d.send("add %s 0" % p.clap_uri)
            check(harness.answered(r, refused), "the store does not override a pins.d refusal: %r" % r)
            check("which the pin of the pin store does not override" in d.log(), "stderr names the store line")
            d.expect("add %s 1" % other_uri, "resp 1")
            check([l[1] for l in store_lines(p)] == [p.clap_uri], "the store line is kept: %s" % store_lines(p))
        finally:
            d.close()
    finally:
        p.close()


@test
def a_user_can_load_a_plugin_its_package_refused_in_a_worker_of_its_own():
    """a refused qualification is our advice, not a wall: under first-use, pin_accept of a plugin whose pins.d pin
    carries verdict=refused records the user's choice. The plugin then runs, alone in a worker of its own, its pin in
    the store with no verdict (the user's choice, not a pass); the choice holds across a restart, pin_clear takes it
    back, and under strict it counts for nothing"""
    p = Plugins()
    refused = resp("PIN_REFUSED")
    first_use = {"pin_mode": "first-use"}
    try:
        other, other_uri = other_clap(p)
        pins_d(p, {"10-a.pins": [pin_line(p, "refused"), pin_line(p, "refused", uri=other_uri, clap=other)]})
        d = p.daemon(conf=first_use)
        try:
            d.expect("add %s 0" % p.clap_uri, refused)
            check(d.workers() == {} and p.received() == [], "positive control: refused, no worker saw it")
            d.expect("pin_accept %s" % p.clap_uri, "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            w = d.holder(0)[1]
            check(w["place"] == "own" and w["inst"] == [0], "it runs in a worker of its own: %s" % w)
            d.expect("add %s 1 pool:fx" % p.clap_uri, resp("PLACEMENT_INVALID"))
            line = [l for l in store_lines(p) if l[1] == p.clap_uri]
            check(len(line) == 1 and not [x for x in line[0] if x.startswith("verdict=")],
                  "the store holds the user's choice with no verdict: %s" % store_lines(p))
            d.expect("add %s 2" % other_uri, refused)
        finally:
            d.close()
        d = p.daemon(conf=first_use)
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(d.holder(0)[1]["place"] == "own", "after a restart it still runs alone: %s" % d.workers())
        finally:
            d.close()
        # strict is "qualified only": the user's choice counts for nothing there
        d = p.daemon()
        try:
            d.expect("add %s 0" % p.clap_uri, refused)
            d.expect("pin_accept %s" % p.clap_uri, "resp -902")
        finally:
            d.close()
        d = p.daemon(conf=first_use)
        try:
            d.expect("pin_clear %s" % p.clap_uri, "resp 0")
            d.expect("add %s 0" % p.clap_uri, refused)
            d.expect("pin_set %s" % pin_line(p, "isolated"), refused)
        finally:
            d.close()
        d = p.daemon(conf=first_use)
        try:
            d.expect("add %s 0" % p.clap_uri, refused)
            d.expect("pin_set %s" % pin_line(p, "isolated"), refused)
        finally:
            d.close()
    finally:
        p.close()


@test
def a_user_accepts_a_plugin_the_store_refused_and_the_choice_outlives_a_reload():
    """the qualification sync of a device writes its refusals in the store and writes it again: such a plugin runs alone and
    each add says why; the user's pin_accept of it holds over the refused record through pin_reload and a restart, with
    nothing said, and pin_clear takes the choice back"""
    p = Plugins()
    try:
        pins = os.path.join(p.dir, "qualification.sqlite")
        put_store(pins, [store_pin(p, "unsuitable")])
        conf = {"pin_mode": "first-use"}
        env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": pins}

        def add_says(d, lines):
            """the plugin added, alone in its worker, and removed: the daemon has said so many times that it is refused"""
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check(d.holder(0)[1]["place"] == "own", "it runs alone: %s" % d.workers())
            d.expect("remove 0", "resp 0")
            said = d.log().count("it runs all the same")
            check(said == lines, "the refused verdict was said %d times, not %d: %s" % (said, lines, d.log()))
        d = p.daemon(conf=conf, env=env)
        try:
            add_says(d, 1)
            d.expect("pin_accept %s" % p.clap_uri, "resp 0")
            add_says(d, 1)
            # the sync writes the store again: the refused record is read again, the user's choice holds
            put_store(pins, [store_pin(p, "unsuitable")])
            d.expect("pin_reload", "resp 0")
            add_says(d, 1)
        finally:
            d.close()
        d = p.daemon(conf=conf, env=env)
        try:
            add_says(d, 0)
            d.expect("pin_clear %s" % p.clap_uri, "resp 0")
            d.expect("pin_reload", "resp 0")
            add_says(d, 1)
        finally:
            d.close()
    finally:
        p.close()


@test
def the_host_holds_over_a_pins_d_pin_that_is_not_a_refusal():
    """issue 42: a pins.d pin that is not a refusal is under the host's layer: pin_set holds over it, a change of the
    files is announced by pin_changed until pin_accept records the new files in the store, which then hold across a
    restart, and pin_clear lets the package pin hold again"""
    p = Plugins()
    try:
        pins_d(p, {"50-pkg.pins": [pin_line(p, "isolated", good=False)]})
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            mark = d.mark()
            d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
            d.wait_event("pin_changed %s files" % p.clap_uri, since=mark)
            check(store_lines(p) == [], "a plugin with a package pin is not learned: %s" % store_lines(p))
            d.expect("pin_accept %s" % p.clap_uri, "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            check([l for l in store_lines(p) if l[1] == p.clap_uri][0][2] == "omx-fault.clap=%s" % sha(p.clap),
                  "the accepted files are in the store: %s" % store_lines(p))
        finally:
            d.close()
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            d.expect("remove 0", "resp 0")
            d.expect("pin_clear %s" % p.clap_uri, "resp 0")
            d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        finally:
            d.close()
        d = p.daemon()
        try:
            d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
            d.expect("pin_set %s" % pin_line(p), "resp 0")
            d.expect("add %s 0" % p.clap_uri, "resp 0")
        finally:
            d.close()
    finally:
        p.close()


@test
def a_bad_pins_d_line_or_file_is_skipped_and_the_rest_is_read():
    """issue 42: a line outside the grammar, a line longer than a pin line can be and a file that cannot be read are
    named on stderr and skipped; the daemon starts and the good lines hold"""
    p = Plugins()
    try:
        long_refusal = pin_line(p, "refused") + " " * 9000
        pins_d(p, {"10-a.pins": ["this is not a pin", long_refusal, pin_line(p)]})
        os.makedirs(os.path.join(p.pins_dir, "20-dir.pins"))
        d = p.daemon()
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            log = d.log()
            path = os.path.join(p.pins_dir, "10-a.pins")
            check("%s:1: not a pin; the line is skipped" % path in log, "the bad line is named: %s" % log)
            check("%s:2: not a pin (the line is too long); the line is skipped" % path in log, "the long line is named")
            check("can't read the pins.d file %s" % os.path.join(p.pins_dir, "20-dir.pins") in log,
                  "the file that cannot be read is named: %s" % log)
        finally:
            d.close()
    finally:
        p.close()


@test
def an_empty_or_missing_pins_dir_holds_no_pins():
    """issue 42: a pins_dir that is missing, empty or not set holds no pins and is no error"""
    p = Plugins()
    try:
        for what, conf in (("missing", {}), ("empty", {}), ("not set", {"pins_dir": ""})):
            if what == "empty":
                os.makedirs(p.pins_dir)
            d = p.daemon(conf=conf)
            try:
                d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
                check("pins directory" not in d.log(), "a %s pins_dir is no error: %s" % (what, d.log()))
            finally:
                d.close()
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            writes_landed(d)
            check(len(store_lines(p)) == 1, "first-use learns as before: %s" % store_lines(p))
        finally:
            d.close()
    finally:
        p.close()


def own_worker_of(d, inst):
    return d.holder(inst)[1]["place"] == "own"


def writes_landed(d):
    """descriptor_get answers only once no write of the daemon waits (docs/durable-writes.md): after it, the daemon's
    files hold what was handed over before it. An add's learned pin is written after its reply. The answer waits on the
    daemon's own writes landing, bounded by the daemon: a hang bound, not the prompt reply timeout"""
    d.send("descriptor_get clap:/nonexistent.clap#writes.landed", timeout=CEILING)


def store_lines(p):
    if not os.path.exists(p.store):
        return []
    with open(p.store) as f:
        return [l.split() for l in f if l.strip()]


def spool_requests(p):
    """the qualify spool beside the store: the request files, by name, each as its lines"""
    spool = os.path.join(os.path.dirname(p.store), "qualify")
    if not os.path.isdir(spool):
        return {}
    out = {}
    for name in sorted(os.listdir(spool)):
        with open(os.path.join(spool, name)) as f:
            out[name] = [l.rstrip("\n") for l in f if l.strip()]
    return out


@test
def a_first_add_with_no_verdict_is_bypassed_and_asks_for_one_check_R_112():
    """R-112: under first-use a plugin with no verdict is not instantiated in any worker: the add answers, the instance
    exists, no worker holds it and none ever saw it, one request for its quick check is in the spool beside the store
    with the files the daemon hashed, and qualify_requested says so once however often it is added again"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(d.workers() == {}, "no worker holds the bypassed insert: %s" % d.workers())
        check(p.received() == [], "no worker was asked anything, its code is loaded by none: %s" % p.received())
        # the add answered and nothing plays: the log says so, for a plugin with no worker looks like one that failed
        held = "%s: no verdict: no worker runs instance 0 until its check ends or pin_accept" % p.clap_uri
        check(held in d.log(), "stderr says that no worker runs it, and until when: %s" % d.log()[-400:])
        d.wait_event("qualify_requested %s" % p.clap_uri)
        req = spool_requests(p)
        check(len(req) == 1, "exactly one request is in the spool: %s" % req)
        lines = list(req.values())[0]
        check(lines == ["uri %s" % p.clap_uri, "file omx-fault.clap %s" % sha(p.clap)],
              "the request names the uri and the file it hashed: %s" % lines)
        check(not [n for n in os.listdir(os.path.join(os.path.dirname(p.store), "qualify")) if not n.endswith(".request")],
              "no temporary file is left in the spool")
        # a controller that connects late asks and reads the true state, not a dead worker's -503 (protocol#221)
        d.expect("instance_info 0", held_info("no-verdict"))
        d.expect("remove 0", "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("add %s 1" % p.clap_uri, "resp 1")
        check(len(spool_requests(p)) == 1, "at most one request per plugin until a verdict lands: %s" % spool_requests(p))
        check(len([e for e in d.events if e.startswith("qualify_requested")]) == 1,
              "qualify_requested is said once: %s" % d.events)
    finally:
        d.close()
        p.close()


@test
def a_verdict_that_passes_makes_the_bypassed_insert_live_on_the_services_notice_R_112():
    """the service writes a pin with verdict=isolated and says pin_changed; the daemon reloads it, the request is
    answered, and the insert is in a worker of its own with no restart and no verb about the instance. The idle tick
    reads no pins (the owner's ruling of 2026-12-03): with no notice it stays bypassed"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(d.workers() == {}, "bypassed first")
        d.wait_event("qualify_requested %s" % p.clap_uri)
        pins_d(p, {"90-qualify.pins": [pin_line(p, "isolated")]})
        time.sleep(1.0)
        check(d.workers() == {}, "no idle tick reads the pins: %s" % d.workers())
        d.expect("pin_changed", "resp 0")
        wait_for(lambda: d.send("worker_list") != "resp 0" and d.workers() != {}, "the worker of the passed insert")
        w = d.holder(0)[1]
        check(w["place"] == "own" and w["state"] == "up", "it is live in a worker of its own: %s" % w)
        check(spool_requests(p) == {}, "its request is answered: %s" % spool_requests(p))
    finally:
        d.close()
        p.close()


@test
def a_refused_verdict_keeps_the_insert_bypassed_until_pin_accept_R_112():
    """a refusal is recorded and the plugin stays bypassed and listed: an add of it answers -516, no worker saw it;
    pin_accept makes the bypassed instance live alone in a worker of its own"""
    p = Plugins()
    refused = resp("PIN_REFUSED")
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.wait_event("qualify_requested %s" % p.clap_uri)
        pins_d(p, {"90-qualify.pins": [pin_line(p, "refused")]})
        d.expect("pin_reload", "resp 0")
        d.expect("add %s 1" % p.clap_uri, refused)
        check(d.workers() == {} and p.received() == [], "still no worker: %s %s" % (d.workers(), p.received()))
        d.expect("instance_info 0", held_info("refused"))
        check(spool_requests(p) == {}, "a verdict, a refusal too, answers the request: %s" % spool_requests(p))
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        w = d.holder(0)[1]
        check(w["place"] == "own" and w["inst"] == [0], "after pin_accept it is live, alone: %s" % w)
        info = d.send("instance_info 0").split()
        check(info[2] == d.holder(0)[0] and info[4] == "up", "once live, instance_info names its worker: %s" % info)
        d.expect("add %s 1" % p.clap_uri, "resp 1")
        d.expect("pin_clear %s" % p.clap_uri, "resp 0")
        d.expect("add %s 2" % p.clap_uri, refused)
    finally:
        d.close()
        p.close()


@test
def pin_accept_answers_the_code_of_the_add_it_made_that_the_worker_refused():
    """the accepted plugin's bypassed insert is added at once: when its worker refuses that add, pin_accept answers the
    add's code, not resp 0, the log says it, and the insert stays bypassed. A refused insert of another plugin is not the
    answer; once the worker takes the plugin, pin_accept answers resp 0 and the insert is live"""
    p = Plugins()
    refuse = os.path.join(p.dir, "refuse")
    open(refuse, "w").close()
    d = p.daemon(conf={"pin_mode": "first-use"}, env={"FAKE_REFUSE_ADD": refuse})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("add %s 1" % LV2_URI, "resp 1")
        check(d.workers() == {}, "bypassed first")
        d.expect("pin_accept %s" % p.clap_uri, "resp -101")
        check(d.workers() == {}, "the refused insert is in no worker: %s" % d.workers())
        check("instance 0 (%s): its add was refused (resp -101); it stays bypassed" % p.clap_uri in d.log(),
              "the log says it: %s" % d.log()[-600:])
        os.unlink(refuse)
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        check(own_worker_of(d, 0), "it is live once the worker takes it: %s" % d.workers())
        # the fake refuses again: instance 2 is held no longer than its add, and the LV2 insert's refusal is its own
        open(refuse, "w").close()
        d.expect("pin_accept %s" % LV2_URI, "resp -101")
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
    finally:
        d.close()
        p.close()


@test
def a_live_insert_whose_verdict_turns_refused_keeps_playing_R_112():
    """the verdict of a live instance that a later check refuses does not cut it; nor does one landing after the
    operator accepted override the choice"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        pins_d(p, {"90-qualify.pins": [pin_line(p, "isolated")]})
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        pins_d(p, {"90-qualify.pins": [pin_line(p, "refused")]})
        d.expect("pin_reload", "resp 0")
        w = d.holder(0)[1]
        check(w["state"] == "up" and w["inst"] == [0], "the live insert keeps playing: %s" % w)
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        d.expect("add %s 1" % p.clap_uri, "resp 1")
        check(d.holder(1)[1]["place"] == "own", "an accepted plugin's refusal stays advice: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def first_use_pins_an_unpinned_plugin_and_runs_it_isolated():
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("policy_set * pool:shared", "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("add %s 1" % LV2_URI, "resp 1")
        check(d.workers() == {}, "R-112: with no verdict neither is in a worker: %s" % d.workers())
        # the first use is written to the store as it is learned, before any worker runs or a layout is found
        writes_landed(d)
        learned = sorted(l[1] for l in store_lines(p))
        check(learned == sorted([p.clap_uri, LV2_URI]), "the first adds write both pins to the store at once: %s" % learned)
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        d.expect("pin_accept %s" % LV2_URI, "resp 0")
        check(own_worker_of(d, 0) and own_worker_of(d, 1), "unpinned plugins run isolated, not in the policy's pool: %s"
              % d.workers())
        got = [c.split()[0] for _, c in p.received()]
        check("pin_expect" not in got[:got.index("add")], "the first add sends no layout to expect: %s" % got)
        check(len(p.verbs("pin_layout")) == 1, "the layout was asked of the CLAP worker once: %s" % p.received())
        writes_landed(d)
        lines = store_lines(p)
        check(sorted(l[1] for l in lines) == sorted([p.clap_uri, LV2_URI]), "both pins are in the store: %s" % lines)
        clap = [l for l in lines if l[1] == p.clap_uri][0]
        check(clap[0] == "pin_set" and clap[3] == fake_layout() and clap[2].startswith("omx-fault.clap=%s" % sha(p.clap)),
              "the CLAP pin has its file digest and the layout the worker found: %s" % clap)
        d.expect("add %s 2 pool:p" % p.clap_uri, resp("PLACEMENT_INVALID"))
        d.expect("remove 0", "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(p.verbs("pin_expect") == ["pin_expect 0 %s" % fake_layout()], "a later add checks the stored layout: %s"
              % p.received())
        check(len(p.verbs("pin_layout")) == 1, "a known layout is not asked again")
    finally:
        d.close()
    # a restart keeps what was learned
    os.unlink(p.log)
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(p.verbs("pin_expect") == ["pin_expect 0 %s" % fake_layout()] and not p.verbs("pin_layout"),
              "the stored pin is checked after a restart and learned nothing: %s" % p.received())
    finally:
        d.close()
        p.close()


@test
def first_use_learns_no_pin_outside_the_declared_search_path():
    """first use pins what it finds only in a directory clap_path or lv2_path declares, judged on the path as listed: a
    .clap anywhere else, reached by its own path, by a .. out of a declared directory, or by a symbolic link put outside
    the search path that points into it, stays unpinned (PIN_ABSENT), nothing is learned and no worker starts"""
    p = Plugins()
    outside = tempfile.mkdtemp(prefix="plugin-hostd-outside.")
    try:
        stray = os.path.join(outside, "stray.clap")
        write(stray, b"a build nobody installed")
        climb = os.path.join(p.dir, "clap", "..", "..", os.path.basename(outside), "stray.clap")
        inward = os.path.join(outside, "inward.clap")
        os.symlink(p.clap, inward)
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            for path in (stray, climb, inward):
                d.expect("add clap:%s#org.openmixer.fault 0" % path, resp("PIN_ABSENT"))
            check(store_lines(p) == [], "nothing outside the search path is learned: %s" % store_lines(p))
            check(p.received() == [], "no worker saw a refused add: %s" % p.received())
            check(d.workers() == {}, "no worker started: %s" % d.workers())
            # inside it, first use still learns
            d.expect("add %s 0" % p.clap_uri, "resp 0")
            writes_landed(d)
            check([l[1] for l in store_lines(p)] == [p.clap_uri], "the declared plugin is learned: %s" % store_lines(p))
        finally:
            d.close()
    finally:
        shutil.rmtree(outside, ignore_errors=True)
        p.close()


@test
def first_use_learns_a_binary_linked_out_of_a_bundle_in_the_search_path_by_the_file_it_resolves_to():
    """Debian's calf.lv2/calf.so -> ../../calf/calf.so: the bundle is in lv2_path as listed, so first use learns it; the
    pin holds the digest of the file the link resolves to, the log names both paths, and a change of that file is
    refused. A .clap linked out of clap_path is learned the same way."""
    p = Plugins()
    outside = tempfile.mkdtemp(prefix="plugin-hostd-outside.")
    try:
        real_so = os.path.join(outside, "pinned.so")
        write(real_so, b"lv2 binary of the package")
        so = os.path.join(p.bundle, "pinned.so")
        os.unlink(so)
        os.symlink(real_so, so)
        real_clap = os.path.join(outside, "linked.clap")
        write(real_clap, b"a clap the package installs elsewhere")
        link = os.path.join(p.dir, "clap", "linked.clap")
        os.symlink(real_clap, link)
        linked_uri = clap_address(link, "org.openmixer.fault")
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            d.expect("add %s 0" % LV2_URI, "resp 0")
            d.expect("add %s 1" % linked_uri, "resp 1")
            writes_landed(d)
            log = d.log()
            for listed, real in ((so, real_so), (link, real_clap)):
                check("%s resolves to %s" % (os.path.normpath(listed), os.path.realpath(real)) in log,
                      "the log names the listed and the resolved path of %s: %s" % (listed, log))
            lines = dict((l[1], l) for l in store_lines(p))
            check("pinned.so=%s" % sha(real_so) in " ".join(lines[LV2_URI]), "the LV2 pin holds the resolved file's digest: %s" % lines)
            check("linked.clap=%s" % sha(real_clap) in " ".join(lines[linked_uri]), "the CLAP pin holds the resolved file's digest: %s" % lines)
            d.expect("remove 0", "resp 0")
            write(real_so, b"another build")
            d.expect("add %s 2" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        finally:
            d.close()
    finally:
        shutil.rmtree(outside, ignore_errors=True)
        p.close()


@test
def a_plugin_changed_after_first_use_is_refused_with_an_event_until_accepted():
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        d.expect("remove 0", "resp 0")
        good = open(p.clap, "rb").read()
        write(p.clap, good[:-1] + b"X")
        mark = d.mark()
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        d.wait_event("pin_changed %s files" % p.clap_uri, since=mark)
        check(d.workers() == {}, "the changed plugin reached no worker: %s" % d.workers())
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(own_worker_of(d, 0), "an accepted plugin is isolated again")
        check(len(p.verbs("pin_layout")) == 2, "the layout is learned again after pin_accept: %s" % p.received())
        check([l for l in store_lines(p) if l[1] == p.clap_uri][0][2].startswith("omx-fault.clap=%s" % sha(p.clap)),
              "the store holds the new digest")
        d.expect("pin_accept clap:/nowhere/x.clap#id", resp("PIN_ABSENT"))
    finally:
        d.close()
        p.close()


def replacing_bundle(p, library=None, more="", files=None):
    """A bundle that replaces the installed one of LV2_URI, as omx-complement-sync writes it: the plugin's library, its own Turtle
    beside the installed one, and a higher version, so that every host takes it.

    PRE: `files` maps the names `more` links to their bytes.
    POST: its directory, first or not on lv2_path: the version decides.
    """
    assert all(isinstance(b, bytes) for b in (files or {}).values()), "PRE: the bytes of each file"
    bundle = os.path.join(p.lv2_dir, "omx-complement-pinned.lv2")
    os.makedirs(bundle, exist_ok=True)
    for name in ("pinned.so", "pinned.ttl"):
        shutil.copy(os.path.join(p.bundle, name), os.path.join(bundle, name))
    if library is not None:
        write(os.path.join(bundle, "pinned.so"), library)
    write(os.path.join(bundle, "groups.ttl"), b"# the groups the installed bundle lacks\n")
    write(os.path.join(bundle, "manifest.ttl"), (MANIFEST % LV2_URI + "<%s> lv2:minorVersion 2 ; lv2:microVersion 1 ; "
                                                 "rdfs:seeAlso <groups.ttl> .\n" % LV2_URI + more).encode())
    for name, content in (files or {}).items():
        write(os.path.join(bundle, name), content)
    assert os.path.isfile(os.path.join(bundle, "manifest.ttl")), "POST: a bundle"
    return bundle


def pinned_files(p):
    """The files the pin store's line of LV2_URI holds, each as <name>=<digest>. PRE: writes_landed. POST: at least one."""
    lines = [l[2] for l in store_lines(p) if l[1] == LV2_URI]
    assert len(lines) == 1, "POST: one line of the plugin: %s" % store_lines(p)
    return lines[0].split(",")


@test
def a_learned_pin_follows_its_lv2_plugin_into_the_bundle_that_replaces_it_and_back():
    """plugin-hostd#174: a tool gives a plugin the groups or the units its bundle lacks by writing a whole bundle that
    replaces it: the same library, other Turtle, a higher version (omx-complement-sync, which the daemon itself runs). Its
    learned pin was of the installed files, so from the next add the plugin was refused, -509, and again when the
    replacing bundle was taken away. The pin follows what was pinned, the library; one byte of it changed is refused"""
    for accepted in (True, False):
        p = Plugins()
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            files = lambda bundle, *more: ["%s=%s" % (n, sha(os.path.join(bundle, n)))
                                           for n in ("manifest.ttl", "pinned.so", "pinned.ttl") + more]
            d.expect("add %s 0" % LV2_URI, "resp 0")
            if accepted:
                d.expect("pin_accept %s" % LV2_URI, "resp 0")
            writes_landed(d)
            installed = files(p.bundle)
            check(pinned_files(p) == installed, "the pin is of the installed bundle: %s" % pinned_files(p))
            d.expect("remove 0", "resp 0")
            replaced = replacing_bundle(p)
            mark = d.mark()
            for step, want in (("replaced", files(replaced, "groups.ttl")),
                               ("the replacing bundle removed", installed)):
                if step != "replaced":
                    shutil.rmtree(replaced)
                d.expect("add %s 1" % LV2_URI, "resp 1")
                writes_landed(d)
                check(sorted(pinned_files(p)) == sorted(want), "%s: the pin is of the files there now: %s" % (step, pinned_files(p)))
                check(("up" == d.holder(1)[1]["state"]) if accepted else d.workers() == {},
                      "%s: it plays as before, alone, when the user accepted it, and is held for its check when not: %s"
                      % (step, d.workers()))
                d.expect("remove 1", "resp 0")
            check(not [e for e in d.events[mark:] if e.startswith("pin_changed")], "no pin changed: %s" % d.events[mark:])
            check(d.log().count("only the text beside it changed") == 2, "each following is said, once: %s" % d.log()[-600:])
            replaced = replacing_bundle(p, library=b"lv2 binarX")
            mark = d.mark()
            d.expect("add %s 2" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
            d.wait_event("pin_changed %s files" % LV2_URI, since=mark)
            writes_landed(d)
            check(pinned_files(p) == installed, "a changed library moves no pin: %s" % pinned_files(p))
        finally:
            d.close()
            p.close()


def refused_in_the_replacing_bundle(what, said, more="", files=None, line=None, mode="first-use", pinned=lambda p, d: None,
                                    change=lambda p, bundle: None):
    """A plugin whose bundle, library and pin are as the caller says is refused once its bundle was replaced, and its pin
    stays: `line` is the pin store's before the start, `pinned` pins it by hand, `change` has the last word on the new bundle.

    PRE: `said` is what the daemon says of the refusal. POST: -509, the event and these words, and no pin moved.
    """
    p = Plugins()
    try:
        build_elf(p, os.path.join(p.bundle, "pinned.so"), "one/build")
        if line:
            os.makedirs(os.path.dirname(p.store), exist_ok=True)
            write(p.store, line(p).encode())
        d = p.daemon(conf={"pin_mode": mode})
        try:
            pinned(p, d)
            d.expect("add %s 0" % LV2_URI, "resp 0")
            d.expect("remove 0", "resp 0")
            change(p, replacing_bundle(p, more=more, files=files))
            mark = d.mark()
            reply = d.send("add %s 1" % LV2_URI)
            check(harness.answered(reply, resp("PIN_BINARY_MISMATCH")), "%s: the add is refused: %s\n%s" % (what, reply, d.log()[-600:]))
            d.wait_event("pin_changed %s files" % LV2_URI, since=mark)
            check(said in d.log() and "only the text beside it changed" not in d.log(), "%s: it says why: %s" % (what, d.log()[-600:]))
        finally:
            d.close()
    finally:
        p.close()


@test
def a_learned_pin_follows_its_plugin_to_no_code_it_does_not_hold():
    """plugin-hostd#174: what may change is text. A library that changed, or one more of them, whatever its name, a file of
    no known kind and a file outside the search path are another plugin; a bundle that names no library is none"""
    p = Plugins()
    try:
        other = os.path.join(p.dir, "other.elf")
        build_elf(p, other, "one/build", define="43")
        with open(other, "rb") as f:
            code = f.read()
    finally:
        p.close()

    def no_library(p, bundle):
        shutil.rmtree(p.bundle)   # else the installed one, which names it, is the plugin's
        manifest = os.path.join(bundle, "manifest.ttl")
        with open(manifest) as f:
            text = f.read()
        check("lv2:binary <pinned.so> ;" in text, "the injection finds its place: %s" % text)
        write(manifest, text.replace("lv2:binary <pinned.so> ;", "").encode())

    names = "<%s> rdfs:seeAlso <%%s> .\n" % LV2_URI
    unheld = "%s is code the pin does not hold"
    refused_in_the_replacing_bundle("a library that changed", unheld % "pinned.so", files={"pinned.so": code})
    refused_in_the_replacing_bundle("a library more", unheld % "more.so", names % "more.so", {"more.so": code})
    refused_in_the_replacing_bundle("a library under a Turtle's name", unheld % "more.ttl", names % "more.ttl", {"more.ttl": code})
    refused_in_the_replacing_bundle("a file of no known kind", unheld % "more.bin", names % "more.bin", {"more.bin": b"what is it\n"})
    refused_in_the_replacing_bundle("a file outside the search path", "is outside the declared search path",
                                    names % "../../outside.ttl", {"../../outside.ttl": b"# text\n"})
    refused_in_the_replacing_bundle("no library named", "names no code", change=no_library)


@test
def a_pin_a_controller_set_does_not_follow_its_plugin():
    """plugin-hostd#174: pin_set names the files a controller vouches for, so only the controller changes them"""
    refused_in_the_replacing_bundle("a pin a controller set", "groups.ttl is named by the plugin and not held by the pin",
                                    pinned=lambda p, d: d.expect(p.lv2_pin(), "resp 0"))


@test
def a_pin_with_a_verdict_does_not_follow_its_plugin():
    """plugin-hostd#174: a verdict is of the files that were checked, their Turtle among them"""
    refused_in_the_replacing_bundle("a pin with a verdict", "groups.ttl is named by the plugin and not held by the pin",
                                    line=lambda p: p.lv2_pin() + " verdict=isolated\n")


@test
def no_learned_pin_follows_its_plugin_under_strict():
    """plugin-hostd#174: strict takes no file for what it was told, so a pin learned before it was set stays where it was"""
    refused_in_the_replacing_bundle("a pin learned before, now strict", "groups.ttl is named by the plugin and not held by the pin",
                                    line=lambda p: p.lv2_pin() + "\n", mode="strict")


@test
def a_learned_pin_of_the_whole_file_follows_its_plugin_too():
    """plugin-hostd#174: a pin learned before the schemes holds the digest of the whole library. The update that brings the
    replacing bundles brings a daemon that reads such a pin: it follows, and holds the library's own digest from then on"""
    p = Plugins()
    library = os.path.join(p.bundle, "pinned.so")
    try:
        build_elf(p, library, "one/build")
        check(pin_digest(library)[0] != sha(library), "the injection landed: two digests of one library")
        os.makedirs(os.path.dirname(p.store), exist_ok=True)
        write(p.store, (p.lv2_pin() + "\n").encode())
        replacing_bundle(p)
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            d.expect("add %s 0" % LV2_URI, "resp 0")
            writes_landed(d)
            check("pinned.so=%s" % pin_digest(library)[0] in pinned_files(p), "the library's own digest: %s" % pinned_files(p))
        finally:
            d.close()
    finally:
        p.close()


@test
def a_plugin_that_plays_is_replayed_when_its_bundle_was_replaced_meanwhile():
    """plugin-hostd#174: the daemon's own ask replaces the bundle of a plugin that plays; its worker dies later. The
    replay checks the pin again: the same library is replayed, not refused, and the pin is of the files there now"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % LV2_URI, "resp 0")
        d.expect("pin_accept %s" % LV2_URI, "resp 0")
        wait_for(lambda: d.holder(0) is not None and d.holder(0)[1]["state"] == "up", "the accepted plugin plays")
        replaced = replacing_bundle(p)
        mark = d.mark()
        os.kill(d.holder(0)[1]["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        check(not [e for e in d.events[mark:] if e.startswith(("pin_changed", "instance_replay_refused"))],
              "nothing was refused: %s" % d.events[mark:])
        writes_landed(d)
        check("groups.ttl=%s" % sha(os.path.join(replaced, "groups.ttl")) in pinned_files(p),
              "the pin is of the replacing bundle: %s" % pinned_files(p))
    finally:
        d.close()
        p.close()


def crashed_alone(p):
    """a daemon that keeps a history, whose accepted LV2 plugin crashed once in a worker of its own and was removed"""
    d = p.daemon(conf=history_conf(p, pin_mode="first-use", history_window_s=3600))
    d.expect("add %s 0" % LV2_URI, "resp 0")
    d.expect("pin_accept %s" % LV2_URI, "resp 0")
    wait_for(lambda: d.holder(0) is not None and d.holder(0)[1]["state"] == "up", "the accepted plugin plays")
    mark = d.mark()
    os.kill(d.holder(0)[1]["pid"], signal.SIGKILL)
    d.wait_event("instance_restored 0 ", since=mark)
    h = history_of(d, LV2_URI)
    check(isinstance(h, dict) and h["crashes_solo"] == "1" and h["crashed"] == "1", "its worker died with it alone: %s" % h)
    d.expect("remove 0", "resp 0")
    return d


@test
def a_crash_is_remembered_when_only_the_text_of_the_bundle_changed():
    """The running history is kept per binary: in a bundle that replaces its own, with the same library, the plugin has crashed"""
    p = Plugins()
    d = crashed_alone(p)
    try:
        replacing_bundle(p)
        d.expect("add %s 1" % LV2_URI, "resp 1")
        h = history_of(d, LV2_URI)
        check(isinstance(h, dict) and h["crashed"] == "1", "the same library, in the bundle that replaces its own: %s" % h)
        check(h["digest"] == sha(os.path.join(p.bundle, "pinned.so")), "the record is of the library: %s" % h["digest"])
    finally:
        d.close()
        p.close()


@test
def a_crash_is_not_held_against_another_library_under_the_same_text():
    """The running history is kept per binary: an update that replaces the library and leaves the Turtle as it was starts a record
    of its own"""
    p = Plugins()
    d = crashed_alone(p)
    try:
        with open(os.path.join(p.bundle, "pinned.so"), "ab") as f:
            f.write(b"another")
        d.expect("pin_accept %s" % LV2_URI, "resp 0")
        check(history_of(d, LV2_URI) == "-", "another library did not crash: %s" % history_of(d, LV2_URI))
    finally:
        d.close()
        p.close()


@test
def a_pin_that_names_text_alone_has_no_history():
    """A controller may pin a bundle by its Turtle alone, before any add: it names no binary, so there is no history to answer with"""
    p = Plugins()
    d = p.daemon(conf=history_conf(p, history_window_s=3600))
    try:
        d.expect(p.lv2_pin(files=["manifest.ttl"]), "resp 0")
        check(history_of(d, LV2_URI) == "-", "no binary, no history: %s" % history_of(d, LV2_URI))
        d.expect("add %s 0" % LV2_URI, "resp -509")
        d.expect("ping", "resp 0")
    finally:
        d.close()
        p.close()


@test
def a_layout_that_changed_after_first_use_is_refused_with_an_event():
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        writes_landed(d)
    finally:
        d.close()
    d = p.daemon(conf={"pin_mode": "first-use"}, env={"FAKE_LAYOUT_DEFAULT": "0.25"})
    try:
        mark = d.mark()
        d.expect("add %s 0" % p.clap_uri, resp("PIN_LAYOUT_MISMATCH"))
        d.wait_event("pin_changed %s layout" % p.clap_uri, since=mark)
    finally:
        d.close()
        p.close()


@test
def a_corrupt_store_line_is_kept_announced_and_its_plugin_is_not_learned_again():
    p = Plugins()
    bad = "pin_set %s not-a-pin-word\n" % p.clap_uri
    os.makedirs(os.path.dirname(p.store))
    write(p.store, bad.encode())
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        check("not a pin" in d.log() and "kept as it is" in d.log(), "the corrupt line is announced: %s" % d.log())
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        check(p.verbs("pin_layout") == [] and "its line in the pin store is corrupt" in d.log(),
              "the plugin of the corrupt line is refused, and says why: %s" % d.log())
        d.expect("add %s 1" % LV2_URI, "resp 1")   # another plugin is learned; that save keeps the corrupt line
        writes_landed(d)
        with open(p.store) as f:
            text = f.read()
        check(text.splitlines()[0] == bad.strip(), "the corrupt line survives the save verbatim: %r" % text)
        check(LV2_URI in text, "the new pin is saved beside it: %r" % text)
    finally:
        d.close()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
        p.close()


@test
def an_overlong_store_line_is_one_held_line_and_its_tail_is_not_a_pin():
    p = Plugins()
    os.makedirs(os.path.dirname(p.store))
    # a line longer than the daemon's read buffer whose tail, cut off where a buffer would end, is a good pin
    long_line = "pin_set junk " + "x" * 9000 + " " + p.clap_pin().split(" ", 1)[1]
    write(p.store, (long_line + "\n").encode())
    d = p.daemon()
    try:
        check("too long" in d.log(), "the overlong line is announced: %s" % d.log()[:300])
        d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
    finally:
        d.close()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 1" % LV2_URI, "resp 1")
        writes_landed(d)
        with open(p.store) as f:
            lines = f.read().split("\n")
        check(lines[0] == long_line and len([l for l in lines if l]) == 2,
              "the overlong line survives the save as one line: %d lines" % len(lines))
    finally:
        d.close()
        p.close()


@test
def a_pin_line_too_long_for_pin_set_is_refused_when_learned():
    p = Plugins()
    names = ["f%03d-%s.ttl" % (n, "n" * 40) for n in range(120)]
    seealso = " ;\n    ".join("rdfs:seeAlso <%s>" % n for n in names)
    for n in names:
        write(os.path.join(p.bundle, n), b"x")
    write(os.path.join(p.bundle, "manifest.ttl"), (MANIFEST.replace("rdfs:seeAlso <pinned.ttl>", seealso) % LV2_URI).encode())
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect("add %s 0" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
        check("too many files for one pin line" in d.log(), "the refusal is announced: %s" % d.log())
        check(store_lines(p) == [], "nothing too long is stored")
    finally:
        d.close()
        p.close()


@test
def a_missing_store_is_a_first_run_and_says_nothing():
    p = Plugins()
    check(not os.path.exists(p.store), "no store yet")
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        # the condition is the daemon's first-run answer: it waits for the worker to come up (ready_timeout_ms) and
        # learns the pin, so its bound is for a hang, not the prompt reply timeout (plugin-hostd#108)
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check("not a pin" not in d.log() and "can't" not in d.log() and "NOT" not in d.log(), "a first run is quiet: %s" % d.log())
        writes_landed(d)
        check([l[1] for l in store_lines(p)] == [p.clap_uri], "the pin is saved: %s" % store_lines(p))
    finally:
        d.close()
        p.close()


@test
def a_first_run_whose_worker_is_slow_to_come_up_is_answered_not_timed_out():
    """plugin-hostd#108: in an RPM build's %check on a host at load 40-53 the first-run add's answer came after the
    controller's reply timeout, and the test failed on a TimeoutError, not on a fault. The condition the test waits on is
    the daemon's first-run answer; its bound is for a hang (CEILING), not a fixed short reply timeout. Here the worker
    holds its ready line past that short timeout, so the answer that starts it comes late and still within the hang
    bound. With no verdict the add itself is bypassed and starts no worker (R-112): the operator's pin_accept is the
    first-run answer that waits for the worker."""
    p = Plugins()
    check(not os.path.exists(p.store), "no store yet")
    late_ms = int(REPLY_TIMEOUT * 1000) + 2000   # past the controller's reply timeout, well within the hang bound
    d = p.daemon(conf={"pin_mode": "first-use"}, env={"FAKE_READY_AFTER_MS": str(late_ms)})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        check(d.workers() == {}, "R-112: with no verdict the add starts no worker: %s" % d.workers())
        t0 = time.monotonic()
        d.expect("pin_accept %s" % p.clap_uri, "resp 0")
        took = time.monotonic() - t0
        check(took >= late_ms / 1000.0, "the answer waited for the worker's ready line (%.1f s, held %d ms): the delay landed" % (took, late_ms))
        writes_landed(d)
        check([l[1] for l in store_lines(p)] == [p.clap_uri], "the pin is saved: %s" % store_lines(p))
    finally:
        d.close()
        p.close()


@test
def a_store_that_cannot_be_written_is_announced_and_a_store_that_cannot_be_read_blocks_learning():
    p = Plugins()
    blocker = os.path.join(p.dir, "blocker")
    write(blocker, b"a file where the store's directory should be\n")
    d = p.daemon(conf={"pin_mode": "first-use", "pin_store": os.path.join(blocker, "pins")})
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        # the store is written by the writer, after the reply: its failure is said when the write ends
        writes_landed(d)
        check("can't write the pin store" in d.log() and "NOT persisted" in d.log(),
              "a failed save says the pin is not persisted: %s" % d.log())
    finally:
        d.close()
    os.makedirs(p.store)   # a store that exists and is not a readable file is not a first run
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        check("can't read the pin store" in d.log(), "the unreadable store is announced: %s" % d.log())
        d.expect("add %s 0" % p.clap_uri, resp("PIN_BINARY_MISMATCH"))
        check(os.path.isdir(p.store), "the store was not replaced")
    finally:
        d.close()
        p.close()


@test
def pin_accept_and_first_use_are_not_strict():
    p = Plugins()
    d = p.daemon()
    try:
        d.expect("pin_accept %s" % p.clap_uri, "resp -902")
        d.expect("add %s 0" % p.clap_uri, resp("PIN_ABSENT"))
        check(store_lines(p) == [], "strict learns nothing")
    finally:
        d.close()
        p.close()


class Programs:
    """two programs for the two workers, so a test sees which one ran a plugin: each wrapper notes its pid, its name and the
    LV2_PATH it was started with, then becomes the fake worker"""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="plugin-hostd-programs.")
        self.notes = os.path.join(self.dir, "notes")
        open(self.notes, "w").close()
        self.mod_host = self.wrapper("mod-host")
        self.clap_host = self.wrapper("omx-clap-host")

    def wrapper(self, name):
        path = os.path.join(self.dir, name)
        write(path, ('#!/bin/sh\necho "$$ %s $LV2_PATH" >> %s\nexec %s "$@"\n' % (name, self.notes, FAKE)).encode())
        os.chmod(path, 0o755)
        return path

    def conf(self, **more):
        c = {"mod_host": self.mod_host, "clap_host": self.clap_host}
        c.update(more)
        return c

    def of(self, pid):
        """(program, LV2_PATH) of a worker, by pid"""
        with open(self.notes) as f:
            for line in f:
                parts = line.rstrip("\n").split(" ", 2)
                if parts[0] == str(pid):
                    return parts[1], parts[2] if len(parts) > 2 else ""
        raise Fail("no program started as pid %d" % pid)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def lv2_run(**conf):
    """a daemon with both programs; returns (daemon, programs, log path of every command a worker received)"""
    programs = Programs()
    log = os.path.join(programs.dir, "commands.log")
    return Daemon(EXE, FAKE, conf=programs.conf(**conf), env={"FAKE_LOG": log}), programs, log


def adds_of(log, pid):
    return [c for c in sent_to(log, pid) if c.startswith("add ")]


@test
def lv2_worker_mod_host_runs_an_lv2_plugin_on_the_lv2_row():
    d, programs, log = lv2_run(lv2_worker="mod-host")
    try:
        d.expect("add lv2:urn:test:a 0", "resp 0")
        _, w = d.holder(0)
        check(w["fmt"] == "lv2", "the mod-host row is lv2: %s" % w)
        check(programs.of(w["pid"])[0] == "mod-host", "mod-host runs it, not %s" % programs.of(w["pid"])[0])
        check(adds_of(log, w["pid"]) == ["add urn:test:a 0"], "mod-host is given the bare uri: %s" % adds_of(log, w["pid"]))
    finally:
        d.close()
        programs.close()


def declared_lv2_worker():
    """the daemon's own lv2_worker, as plugin-hostd-protocol declares it: no default is spelled in a test"""
    return [c for c in harness.DECLARED["config"] if c["key"] == "lv2_worker"][0]["default"]


@test
def lv2_worker_default_sends_a_found_plugin_to_the_adapter_row():
    # None leaves lv2_worker out of the settings file: the daemon's own default holds
    check(declared_lv2_worker() == "omx-clap-host", "the default is omx-clap-host: %s" % declared_lv2_worker())
    d, programs, log = lv2_run(lv2_worker=None)
    try:
        d.expect("add lv2:urn:test:a 0", "resp 0")
        _, w = d.holder(0)
        check(w["fmt"] == "lv2-clap", "the default sends an LV2 plugin to the adapter row: %s" % w)
        check(programs.of(w["pid"])[0] == "omx-clap-host", "omx-clap-host runs it, not %s" % programs.of(w["pid"])[0])
        check(adds_of(log, w["pid"]) == ["add lv2:urn:test:a 0"], "the adapter's worker is given the lv2: uri: %s" % adds_of(log, w["pid"]))
    finally:
        d.close()
        programs.close()


@test
def lv2_worker_default_without_the_adapter_worker_installed():
    # with no clap_host program on the system the add has no backend, and mod-host is never started in its place
    d, programs, log = lv2_run(lv2_worker=None, clap_host=os.path.join(tempfile.gettempdir(), "no-such-omx-clap-host"))
    try:
        d.expect("add lv2:urn:test:a 0", resp("NO_BACKEND"))
        check(d.workers() == {}, "no worker starts, mod-host least of all: %s" % d.workers())
        check(sent_to(log) == [], "no program was given the add: %s" % sent_to(log))
    finally:
        d.close()
        programs.close()


@test
def without_mod_host_installed_the_daemon_runs_and_says_mod_host_is_not_installed():
    """mod-host is only suggested: a system without it runs every LV2 plugin on omx-clap-host's adapter and every CLAP
    plugin, says once that mod-host is not installed, and answers an add asked of mod-host no-backend, never a crash"""
    programs = Programs()
    log = os.path.join(programs.dir, "commands.log")
    # mod_host by its name, on a PATH that holds no mod-host, whatever the machine has installed
    empty = tempfile.mkdtemp(prefix="plugin-hostd-no-mod-host.")
    d = Daemon(EXE, FAKE, conf=programs.conf(mod_host="mod-host", lv2_worker="omx-clap-host"), env={"FAKE_LOG": log, "PATH": empty})
    try:
        said = [l for l in d.log().splitlines() if "mod-host is not installed" in l]
        check(len(said) == 1 and "the lv2 row answers its adds %d" % harness.CODE["NO_BACKEND"] in said[0],
              "the daemon says once that mod-host is not installed: %r" % d.log())
        check("omx-clap-host is not installed" not in d.log(), "and nothing of the program that is: %r" % d.log())
        d.expect("add lv2:urn:test:a 0", "resp 0")
        _, w = d.holder(0)
        check(w["fmt"] == "lv2-clap" and programs.of(w["pid"])[0] == "omx-clap-host", "omx-clap-host runs the LV2 plugin: %s" % w)
        d.expect("add clap:fake#c 1", "resp 1")
        # asked of mod-host, by the setting of one plugin: no backend, and the daemon and its instances carry on
        d.expect("lv2_worker_set urn:test:b mod-host", "resp 0")
        d.expect("add lv2:urn:test:b 2", resp("NO_BACKEND"))
        check(alive(d.proc.pid), "the daemon is up")
        check(sorted(i for v in d.workers().values() for i in v["inst"]) == [0, 1], "the instances it holds are untouched: %s" % d.workers())
        d.expect("param_set 0 gain 0.5000", "resp 0")
    finally:
        d.close()
        programs.close()
        shutil.rmtree(empty, ignore_errors=True)


@test
def lv2_worker_omx_clap_host_runs_the_plugin_in_the_clap_program_on_the_adapter_row():
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        d.expect("add lv2:urn:test:a 0", "resp 0")
        d.expect("add urn:test:b 1", "resp 1")
        for i, uri in ((0, "urn:test:a"), (1, "urn:test:b")):
            _, w = d.holder(i)
            check(w["fmt"] == "lv2-clap", "the adapter row: %s" % w)
            check(programs.of(w["pid"])[0] == "omx-clap-host", "omx-clap-host runs it, not %s" % programs.of(w["pid"])[0])
            check(adds_of(log, w["pid"]) == ["add lv2:%s %d" % (uri, i)],
                  "the adapter worker is given the uri with its lv2: prefix: %s" % adds_of(log, w["pid"]))
        d.expect("add clap:fake#c 2", "resp 2")
        check(d.holder(2)[1]["fmt"] == "clap", "a CLAP plugin is not affected")
    finally:
        d.close()
        programs.close()



@test
def a_plugin_can_be_given_its_own_lv2_worker_and_taken_back():
    d, programs, log = lv2_run()
    try:
        d.expect("lv2_worker_set lv2:urn:test:b omx-clap-host", "resp 0")
        d.expect("add urn:test:a 0", "resp 0")
        d.expect("add urn:test:b 1", "resp 1")
        check(d.holder(0)[1]["fmt"] == "lv2" and d.holder(1)[1]["fmt"] == "lv2-clap",
              "the override moves only its plugin: %s" % d.workers())
        d.expect("lv2_worker_set urn:test:b -", "resp 0")
        d.expect("add urn:test:b 2", "resp 2")
        check(d.holder(2)[1]["fmt"] == "lv2", "the override taken back, the setting holds again: %s" % d.workers())
        d.expect("lv2_worker_set urn:test:b nonsense", "resp -902")
        d.expect("lv2_worker_set urn:test:b", "resp -902")
        d.expect("lv2_worker_set urn:test:b -", "resp 0")
    finally:
        d.close()
        programs.close()
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        d.expect("lv2_worker_set urn:test:a mod-host", "resp 0")
        d.expect("add urn:test:a 0", "resp 0")
        d.expect("add urn:test:b 1", "resp 1")
        check(d.holder(0)[1]["fmt"] == "lv2" and d.holder(1)[1]["fmt"] == "lv2-clap",
              "the override can move a plugin the other way: %s" % d.workers())
    finally:
        d.close()
        programs.close()


@test
def the_adapter_row_answers_the_instance_verbs_from_its_worker_and_replays_track_info():
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        d.expect("add lv2:urn:test:a 0", "resp 0")
        d.expect(TRACK, "resp 0")
        d.expect("remote_pages 0", "resp 2")
        d.expect("remote_page_get 0 0", 'resp 0 7 "Main" "Page \\"A\\"" 0 2 - - - - - -')
        d.expect("param_info 0 0", "resp 0 ms linear 1 2000 350 1 time_ms")
        _, w = d.holder(0)
        got = [c for c in sent_to(log, w["pid"]) if c.split(" ", 1)[0] in VERBS]
        check(got == [TRACK, "remote_pages 0", "remote_page_get 0 0", "param_info 0 0"],
              "the adapter's worker gets each verb as sent, where mod-host gets none: %s" % got)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("instance_restored 0 ", since=mark)
        sent = sent_to(log, d.holder(0)[1]["pid"])
        check([c.split(" ", 1)[0] for c in sent][:2] == ["add", "track_info"] and TRACK in sent,
              "the respawned adapter worker is given its track_info after the add: %s" % sent)
    finally:
        d.close()
        programs.close()


@test
def a_plugin_the_adapter_refuses_answers_a_named_code_and_the_event_names_the_reason():
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        mark = d.mark()
        d.expect("add lv2:urn:test:adapter_midi 0", resp("LV2_ADAPTER_REFUSED"))
        event = d.wait_event("lv2_adapter_refused ", since=mark)
        check(event == "lv2_adapter_refused urn:test:adapter_midi hosting.features.midi-in-fed-empty omx-clap-host", "the event: %r" % event)
        check(d.workers() == {}, "the worker that refused is gone, no instance is left: %s" % d.workers())
        d.expect("add lv2:urn:test:fine 1", "resp 1")
        check(d.holder(1)[1]["fmt"] == "lv2-clap", "another plugin still runs on the adapter")
        d.expect("lv2_worker_set urn:test:adapter_midi mod-host", "resp 0")
        d.expect("add lv2:urn:test:adapter_midi 2", "resp 2")
        check(d.holder(2)[1]["fmt"] == "lv2", "the refused plugin runs on mod-host once it is placed there")
        check(CODE_OF_REFUSAL == -512, "the code is stable: %s" % CODE_OF_REFUSAL)
    finally:
        d.close()
        programs.close()


CODE_OF_REFUSAL = harness.CODE["LV2_ADAPTER_REFUSED"]


@test
def lv2_worker_auto_is_not_a_worker():
    """a plugin the LV2 adapter refuses is reported, never handed to another host: there is no auto to ask for it"""
    programs = Programs()
    try:
        conf = os.path.join(programs.dir, "auto.conf")
        write(conf, b"lv2_worker auto\n")
        p = subprocess.run([EXE, "-n", "-p", "0", "-c", conf], capture_output=True, text=True, timeout=10)
        check(p.returncode != 0 and "lv2_worker 'auto' is not one of: mod-host omx-clap-host\n" in p.stderr,
              "the daemon refuses to start on lv2_worker auto: %s %r" % (p.returncode, p.stderr))
    finally:
        programs.close()
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        d.expect("lv2_worker_set urn:test:adapter_midi auto", "resp -902")
        d.expect("lv2_worker_set urn:test:adapter_midi omx-clap-host", "resp 0")
    finally:
        d.close()
        programs.close()


@test
def a_plugin_the_adapter_refuses_is_refused_on_every_add_and_never_handed_to_another_host():
    """mod-host is installed and is never chosen for the user: each add of a refused plugin asks the adapter, answers
    its code and says why, and no other program is given it; a plugin the adapter does not find answers -101"""
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        for i in range(2):
            mark = d.mark()
            d.expect("add lv2:urn:test:adapter_midi %d" % i, resp("LV2_ADAPTER_REFUSED"))
            event = d.wait_event("lv2_adapter_refused ", since=mark)
            check(event == "lv2_adapter_refused urn:test:adapter_midi hosting.features.midi-in-fed-empty omx-clap-host",
                  "add %d says why: %r" % (i, event))
        check(adapter_asked(log) == 2, "the adapter is asked on every add, nothing is remembered: %s" % sent_to(log))
        d.expect("add lv2:urn:test:absent 2", "resp -101")
        bare = [c for c in sent_to(log) if c.startswith("add urn:test:")]
        check(bare == [], "no other host was given a plugin: %s" % bare)
        check(d.workers() == {}, "no instance is left: %s" % d.workers())
        d.expect("add lv2:urn:test:fine 3", "resp 3")
        check(d.holder(3)[1]["fmt"] == "lv2-clap", "positive control: the adapter runs a plugin it takes: %s" % d.workers())
    finally:
        d.close()
        programs.close()


@test
def an_add_that_kills_its_worker_answers_its_code_and_is_named_by_an_event():
    """issue 66: drumkv1 and its kin abort in instantiate with no display. On mod-host, chosen by the user, such an add
    answers -102, the event names the instance and the plugin it died adding, and the other instances keep running"""
    d, programs, log = lv2_run(lv2_worker="mod-host")
    try:
        d.expect("add lv2:urn:test:plain 0", "resp 0")
        k0, w0 = d.holder(0)
        mark = d.mark()
        d.expect("add lv2:urn:test:adapter_midi_abort_on_mod_host 1 own", "resp -102")
        dropped = d.wait_event("instance_verb_dropped 1 ", since=mark)
        check(dropped == "instance_verb_dropped 1 add urn:test:adapter_midi_abort_on_mod_host 1",
              "the event names the instance and the plugin it died adding: %r" % dropped)
        k, w = d.holder(0)
        check(k == k0 and w["pid"] == w0["pid"] and w["state"] == "up", "instance 0 kept its process: %s" % d.workers())
        d.expect("instance_info 1", "resp -3")
    finally:
        d.close()
        programs.close()


# what a refusal names after its code, as the fake answers it (omx-clap-core !7: the features it is missing)
NAMED = {"adapter_missing": "http://lv2plug.in/ns/ext/buf-size#fixedBlockLength "
                            "http://lv2plug.in/ns/ext/buf-size#powerOf2BlockLength"}


@test
def the_code_of_a_refusal_is_the_one_on_the_reply_of_its_own_add():
    # one pool worker, one log: each refusal is named by its own reply, never by what an earlier one wrote on stderr
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        d.expect("add lv2:urn:test:fine 0 pool:fx", "resp 0")
        for i, (uri, code) in enumerate((("adapter_wide", "hosting.topology.wider-than-strip"),
                                         ("adapter_nocode", "-"),
                                         # what the refusal names after its code is kept, whole, after the lv2_worker
                                         ("adapter_missing", "hosting.features.missing"),
                                         ("adapter_unrealised", "hosting.no-realisation"),
                                         ("adapter_nocode", "-")), 1):
            mark = d.mark()
            d.expect("add lv2:urn:test:%s %d pool:fx" % (uri, i), resp("LV2_ADAPTER_REFUSED"))
            event = d.wait_event("lv2_adapter_refused ", since=mark)
            named = NAMED.get(uri)
            want = "lv2_adapter_refused urn:test:%s %s omx-clap-host%s" % (uri, code, " " + named if named else "")
            check(event == want, "the event of %s: %r" % (uri, event))
        w = d.holder(0)[1]
        check(w["inst"] == [0] and w["fmt"] == "lv2-clap", "the pool worker lived through the refusals: %s" % d.workers())
    finally:
        d.close()
        programs.close()


@test
def a_refusal_naming_more_than_a_kilobyte_is_said_whole():
    """the event of a refusal is never cut: a reason longer than the daemon's stack line is said to its last word"""
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        mark = d.mark()
        d.expect("add lv2:urn:test:adapter_long 0", resp("LV2_ADAPTER_REFUSED"))
        event = d.wait_event("lv2_adapter_refused ", since=mark)
        named = " ".join("http://example.org/ns/fake-feature#required-%02d" % k for k in range(24))
        want = "lv2_adapter_refused urn:test:adapter_long hosting.features.missing omx-clap-host %s" % named
        check(len(want) > 1024, "positive control: the event is longer than the stack line (%d)" % len(want))
        check(event == want, "the event is whole: %d bytes of %d, ends %r" % (len(event), len(want), event[-40:]))
    finally:
        d.close()
        programs.close()


@test
def a_plugin_the_adapter_does_not_find_is_not_found_and_no_refusal():
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        mark = d.mark()
        d.expect("add lv2:urn:test:absent 0", "resp -101")
        check(d.workers() == {}, "no instance is left: %s" % d.workers())
        d.expect("add lv2:urn:test:adapter_midi 1", resp("LV2_ADAPTER_REFUSED"))
        d.wait_event("lv2_adapter_refused urn:test:adapter_midi ", since=mark)
        said = [e for e in d.events[mark:] if e.startswith("lv2_adapter_refused")]
        check(len(said) == 1, "the plugin not found is no refusal: %s" % said)
    finally:
        d.close()
        programs.close()


def adapter_asked(log, uri="urn:test:adapter_midi"):
    """how many times the adapter was sent an add of the uri"""
    return len([c for c in sent_to(log) if c.startswith("add lv2:%s " % uri)])


@test
def lv2_worker_must_be_one_of_the_declared_values():
    programs = Programs()
    try:
        conf = os.path.join(programs.dir, "bad.conf")
        write(conf, b"lv2_worker nonsense\n")
        p = subprocess.run([EXE, "-n", "-p", "0", "-c", conf], capture_output=True, text=True, timeout=10)
        check(p.returncode != 0 and "lv2_worker 'nonsense' is not one of: mod-host omx-clap-host\n" in p.stderr,
              "the daemon refuses to start: %s %r" % (p.returncode, p.stderr))
    finally:
        programs.close()


@test
def the_adapter_row_keeps_the_pin_rules_of_the_lv2_row_and_checks_no_layout():
    programs = Programs()
    p = Plugins()
    d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host"))
    try:
        d.expect("add %s 0" % LV2_URI, resp("PIN_ABSENT"))
        check(d.workers() == {}, "an unpinned plugin starts no worker on the adapter row either")
        d.expect(p.lv2_pin(), "resp 0")
        # pin_pool: the adapter walks its world at every add, so a pool's world is the union of its members' bundles and
        # a pinned plugin of this row shares one (#421, docs/placement.md); the lv2 row keeps it alone
        d.expect("add %s 0 pool:fx" % LV2_URI, "resp 0")
        _, w = d.holder(0)
        check(w["place"] == "pool:fx" and w["fmt"] == "lv2-clap", "a pool, on the adapter row: %s" % d.workers())
        world = programs.of(w["pid"])[1]
        # narrowed: a directory of its own, never the search path (which holds that one bundle too at this point)
        check(world != p.lv2_dir and os.listdir(world) == ["pinned.lv2"], "its world is its member's bundle: %s" % world)
        d.expect("remove 0", "resp 0")
        d.expect("add %s 1 own" % LV2_URI, "resp 1")
        d.expect("add %s 2 own" % LV2_URI, "resp 2")
        for i in (1, 2):
            _, w = d.holder(i)
            check(w["place"] == "own" and w["inst"] == [i] and w["fmt"] == "lv2-clap", "own, on the adapter row: %s" % d.workers())
        # layout_check: the layout of an LV2 pin is the ports', so the worker is never asked to check one or to report one
        check(p.verbs("pin_expect") == [] and p.verbs("pin_layout") == [],
              "no layout travels to the adapter's worker: %s" % p.received())
        # world_scope: the worker's LV2_PATH is a directory of one link, to the plugin's bundle
        _, w = d.holder(1)
        program, world = programs.of(w["pid"])
        check(program == "omx-clap-host" and world != p.lv2_dir and os.path.exists(os.path.join(world, "pinned.lv2", "manifest.ttl")),
              "the world is narrowed to the bundle: %s %s" % (program, world))
        check(os.listdir(world) == ["pinned.lv2"], "and holds nothing else: %s" % os.listdir(world))
        # the plugin's presets in bundles of their own (the user's, a distribution's) are in its world, so they list and
        # load (plugin-hostd#269); a preset bundle of another plugin is not, nor a bundle that names it and holds a binary
        mine = os.path.join(p.dir, "presets", "pinned.lv2")
        for bundle, applies, extra in ((mine, LV2_URI, ""), (os.path.join(p.lv2_dir, "user-pinned.lv2"), LV2_URI, ""),
                                       (os.path.join(p.lv2_dir, "other.lv2"), "urn:test:other", ""),
                                       (os.path.join(os.path.dirname(mine), "zz-addon.lv2"), LV2_URI,
                                        " .\n<urn:test:addon> a <http://lv2plug.in/ns/lv2core#Plugin> ; "
                                        "<http://lv2plug.in/ns/lv2core#binary> <addon.so>")):
            os.makedirs(bundle)
            write(os.path.join(bundle, "manifest.ttl"),
                  ("<urn:test:preset:%s> a <http://lv2plug.in/ns/ext/presets#Preset> ; "
                   "<http://lv2plug.in/ns/lv2core#appliesTo> <%s>%s .\n" % (os.path.basename(bundle), applies, extra)).encode())
        d.close()
        d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host", lv2_path=p.lv2_dir + ":" + os.path.dirname(mine)))
        d.expect(p.lv2_pin(), "resp 0")
        d.expect("add %s 4" % LV2_URI, "resp 4")
        _, w = d.holder(4)
        _, world = programs.of(w["pid"])
        links = {n: os.readlink(os.path.join(world, n)) for n in os.listdir(world)}
        check(links == {"pinned.lv2": p.bundle, "user-pinned.lv2": os.path.join(p.lv2_dir, "user-pinned.lv2"),
                        "1-pinned.lv2": mine},
              "the world holds the plugin's bundle and its preset bundles, a name taken twice told apart: %s" % links)
        # the pin is checked on every add as it is for the lv2 row
        write(os.path.join(p.bundle, "pinned.so"), b"swapped")
        d.expect("add %s 3" % LV2_URI, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
        p.close()
        programs.close()



def chain_of(d, chain):
    """the workers of place chain:<chain>"""
    return {k: w for k, w in d.workers().items() if w["place"] == "chain:%d" % chain}


def gains(d, ids):
    for i in ids:
        d.expect("param_get %d gain" % i, "resp 0 0.%d000" % (i % 10))


@test
def a_chain_is_declared_over_existing_instances_and_each_refusal_is_named():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        for i in (1, 2, 3, 4):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.expect("param_set %d gain 0.%d000" % (i, i), "resp 0")
        d.expect("add fake:lv %d" % 9, "resp 9")
        before = d.workers()
        d.expect("chain 1 1 2 77", resp("CHAIN_UNKNOWN_INSTANCE"))
        d.expect("chain 1 1 2 1", resp("CHAIN_DUPLICATE"))
        d.expect("chain 1 1 9", resp("CHAIN_MIXED_FORMAT"))
        for bad in ("chain 1", "chain x 1 2", "chain 1 1 two", "chain -1 1 2", "chain_clear", "chain_clear x"):
            d.expect(bad, "resp -902")
        check(d.workers() == before, "a refused chain moves nothing: %s" % d.workers())
        old = d.holder(1)[1]["pid"]
        mark = d.mark()
        d.expect("chain 1 1 2 3", "resp 0")
        formed = d.wait_event("chain_formed 1 ", since=mark)
        w = chain_of(d, 1)
        check(len(w) == 1, "one worker runs the chain: %s" % d.workers())
        k, w = list(w.items())[0]
        check(w["inst"] == [1, 2, 3] and w["fmt"] == "clap" and w["state"] == "up", "its members, in order: %s" % w)
        check(formed == "chain_formed 1 %s 1,2,3" % k, "the event names the chain, its worker and the order: " + formed)
        check(not any(1 in x["inst"] or 2 in x["inst"] or 3 in x["inst"] for kk, x in d.workers().items() if kk != k),
              "the members left their own workers: %s" % d.workers())
        gains(d, (1, 2, 3, 4))
        was = sent_to(log, old)
        check([c.split()[0] for c in was[-2:]] == ["state_save", "remove"] and was[-1] == "remove 1",
              "the worker a member leaves saves its state, then removes it: %s" % was[-3:])
        got = sent_to(log, w["pid"])
        adds = [c.split()[2] for c in got if c.startswith("add ")]
        check(adds == ["1", "2", "3"] and "chain 1 1 2 3" in got and got.index("chain 1 1 2 3") > max(
              n for n, c in enumerate(got) if c.startswith("add ")), "the worker is given the adds, then the order: %s" % got)
        d.expect("chain 2 4 3", resp("CHAIN_INSTANCE_BUSY"))
        d.expect("chain_clear 5", resp("NO_SUCH_CHAIN"))
        d.expect("chain_clear 1", "resp 0")
        for i in (1, 2, 3):
            _, w = d.wait_up(i)
            check(w["place"] == "own" and w["inst"] == [i], "chain_clear gives %d a worker of its own: %s" % (i, w))
        check(chain_of(d, 1) == {}, "the chain's worker is gone: %s" % d.workers())
        gains(d, (1, 2, 3))
        d.expect("chain 2 4 3", "resp 0")
        d.wait_event("chain_formed 2 ", since=mark)
        check(list(chain_of(d, 2).values())[0]["inst"] == [4, 3], "a freed member joins another chain: %s" % d.workers())
        # a declared chain takes a new order; the member it leaves out goes back to a worker of its own
        d.expect("chain 2 3 1 2", "resp 0")
        check(list(chain_of(d, 2).values())[0]["inst"] == [3, 1, 2], "the new order: %s" % d.workers())
        _, w = d.wait_up(4)
        check(w["place"] == "own" and w["inst"] == [4], "the member left out is alone: %s" % w)
        # a removed member leaves the order and the worker is told the order without it
        k, w = list(chain_of(d, 2).items())[0]
        d.expect("remove 3", "resp 0")
        check(chain_of(d, 2)[k]["inst"] == [1, 2], "the chain goes on without it, in order: %s" % d.workers())
        check(sent_to(log, w["pid"])[-1] == "chain 2 1 2", "the worker is told: %s" % sent_to(log, w["pid"])[-3:])
        d.expect("remove 1", "resp 0")
        d.expect("remove 2", "resp 0")
        d.expect("chain_clear 2", resp("NO_SUCH_CHAIN"))
        # mod-host runs no chain: its members share one worker and it is never sent the line
        d.expect("add fake:lv 8", "resp 8")
        d.expect("chain 3 9 8", "resp 0")
        k, w = list(chain_of(d, 3).items())[0]
        check(w["inst"] == [9, 8] and w["fmt"] == "lv2", "an lv2 chain is one worker too: %s" % w)
        check(not any(c.startswith("chain") for c in sent_to(log, w["pid"])), "mod-host never sees the line")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_chain_of_one_runs_in_a_worker_of_its_own_and_a_chain_of_none_is_refused():
    """chain_members_min is 1: one isolated plugin is a chain like any other, and a chain with no member is no line"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        d.expect("add clap:fake#solo 21", "resp 21")
        d.expect("param_set 21 gain 0.7000", "resp 0")
        before = d.workers()
        d.expect("chain 5", "resp -902")
        check(d.workers() == before and chain_of(d, 5) == {}, "a chain of none moves nothing: %s" % d.workers())
        d.expect("chain_clear 5", resp("NO_SUCH_CHAIN"))
        mark = d.mark()
        d.expect("chain 5 21", "resp 0")
        formed = d.wait_event("chain_formed 5 ", since=mark)
        w = chain_of(d, 5)
        check(len(w) == 1, "one worker runs the chain of one: %s" % d.workers())
        k, w = list(w.items())[0]
        check(w["inst"] == [21] and w["state"] == "up", "its one member: %s" % w)
        check(formed == "chain_formed 5 %s 21" % k, "the event names the chain of one: " + formed)
        d.expect("param_get 21 gain", "resp 0 0.7000")
        check("chain 5 21" in sent_to(log, w["pid"]), "the worker is told the chain of one: %s" % sent_to(log, w["pid"]))
        d.expect("chain_clear 5", "resp 0")
        _, w = d.wait_up(21)
        check(w["place"] == "own" and w["inst"] == [21], "chain_clear gives the member a worker of its own: %s" % w)
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def an_add_into_a_chain_goes_into_its_worker_with_no_worker_of_its_own_and_no_move():
    """add <uri> <instance> chain:<chain> (#348): the first member starts the chain's worker, the next ones join it, and the
    worker is told the order; no member ever has a worker of its own, so no state is saved and nothing is removed"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        mark = d.mark()
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d chain:7" % (i, i), "resp %d" % i)
            d.expect("param_set %d gain 0.%d000" % (i, i), "resp 0")
        w = chain_of(d, 7)
        check(len(w) == 1 and len(d.workers()) == 1, "one worker, the chain's, and no other: %s" % d.workers())
        k, w = list(w.items())[0]
        check(w["inst"] == [1, 2, 3] and w["fmt"] == "clap" and w["state"] == "up", "its members, in order: %s" % w)
        every = sent_to(log)
        check(not any(c.split()[0] in ("state_save", "remove") for c in every), "nothing was moved: %s" % every)
        got = sent_to(log, w["pid"])
        order = [c for c in got if c.startswith(("add ", "chain ", "chain_expect "))]
        check(order == ["add clap:fake#m1 1", "chain 7 1", "chain_expect 2 7", "add clap:fake#m2 2", "chain 7 1 2",
                        "chain_expect 3 7", "add clap:fake#m3 3", "chain 7 1 2 3"],
              "each member after the first is expected into the chain before its add, then the order: %s" % order)
        d.wait_event("chain_formed 7 %s 1,2,3" % k, since=mark)
        gains(d, (1, 2, 3))
        # the chain declared over members already there, in that order, is only the order line
        n = len(sent_to(log, w["pid"]))
        d.expect("chain 7 1 2 3", "resp 0")
        check([c.split()[0] for c in sent_to(log, w["pid"])[n:]] == ["chain"], "only the order line: %s" % sent_to(log, w["pid"])[n:])
        check(chain_of(d, 7)[k]["pid"] == w["pid"], "the same worker runs it: %s" % d.workers())
        # refused at the add, nothing started: another row, and placements that are no chain
        before = d.workers()
        d.expect("add fake:lv 9 chain:7", resp("CHAIN_MIXED_FORMAT"))
        for bad in ("chain:", "chain:x", "chain:-1", "chain:7x"):
            d.expect("add clap:fake#x 10 %s" % bad, resp("PLACEMENT_INVALID"))
        check(d.workers() == before, "a refused add starts nothing: %s" % d.workers())
        d.expect("instance_info 9", "resp -3")
        # a removed member leaves the order, as a declared chain's does
        d.expect("remove 2", "resp 0")
        check(chain_of(d, 7)[k]["inst"] == [1, 3] and [c for c in sent_to(log, w["pid"]) if c.startswith("chain ")][-1] == "chain 7 1 3",
              "the chain goes on without it: %s" % sent_to(log, w["pid"])[-2:])
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def an_add_the_chain_worker_refuses_to_run_in_the_chain_is_refused_and_left_out():
    """a member the worker will not run in series with the others (a width the head's output is not) is refused at the add
    with PLACEMENT_INVALID and the chain runs on as it was; the controller adds it own. The worker refuses the add it was
    told to expect into the chain, so nothing of it is there; a worker that does not know chain_expect refuses the order
    line instead, and the member is taken out again and the order sent as it was"""
    for no_expect in (False, True):
        log = harness.scratch_path("plugin-hostd-fake-log.")
        env = {"FAKE_LOG": log, "FAKE_REFUSE_CHAIN_MEMBER": "3"}
        if no_expect:
            env["FAKE_NO_CHAIN_EXPECT"] = "1"
        d = daemon(env=env)
        try:
            for i in (1, 2):
                d.expect("add clap:fake#m%d %d chain:4" % (i, i), "resp %d" % i)
            k, w = list(chain_of(d, 4).items())[0]
            d.expect("add clap:fake#wide 3 chain:4", resp("PLACEMENT_INVALID"))
            check(chain_of(d, 4)[k]["inst"] == [1, 2], "the chain runs on without it: %s" % d.workers())
            d.expect("instance_info 3", "resp -3")
            got = sent_to(log, w["pid"])
            if no_expect:
                check(got.count("chain_expect 2 4") == 1 and "chain_expect 3 4" not in got,
                      "a worker that refused chain_expect once is not asked again: %s" % got)
                check("remove 3" in got and got[-1] == "chain 4 1 2", "it was taken out and the order sent again: %s" % got[-3:])
            else:
                check(got[-2:] == ["chain_expect 3 4", "add clap:fake#wide 3"] and "remove 3" not in got,
                      "refused at its add, nothing to take out and no order to send again: %s" % got[-3:])
            d.expect("add clap:fake#wide 3 own", "resp 3")
            _, w3 = d.wait_up(3)
            check(w3["place"] == "own", "the controller's fallback, own: %s" % w3)
        finally:
            d.close()
            if os.path.exists(log):
                os.unlink(log)


# a bound for a chain that never comes to run as it should; the move itself is one or two workers started, well under 1 s
RACK_SETTLES = 20


def rack_members(d, rack):
    """the members of a rack in its order, [(instance, placement)], as rack_get reads them back"""
    words = d.ok("rack_get %d" % rack).split()[3]
    return [] if words == "-" else [(int(m.split("/")[0]), m.split("/")[2]) for m in words.split(",")]


def rack_runs(d, commands, rack):
    """the members of each chain the workers run for a rack, in the order its last chain line gave them; commands is
    [(pid, command)] of the fake workers, in order. A worker may run several chains of a rack, each under a number of its
    own (chain <number> <instance> ...). As omx-clap-host does it: a line that names a member of another chain is
    refused and changes nothing; a member that is removed leaves its chain; with the head a chain ends, and the others
    run each alone until a line names them"""
    runs = []
    members = {m for m, _ in rack_members(d, rack)}
    for w in d.workers().values():
        chains = {}
        for pid, command in commands:
            words = command.split()
            if int(pid) != w["pid"] or words[0] not in ("chain", "remove"):
                continue
            named = [int(m) for m in (words[2:] if words[0] == "chain" else words[1:2])]
            if words[0] == "remove":
                chains = {k: [m for m in run if m not in named] for k, run in chains.items() if run[0] not in named}
            elif not any(m in run for m in named for k, run in chains.items() if k != words[1]):
                chains[words[1]] = named
        if w["state"] == "up":
            runs += [[m for m in run if m in members and m in w["inst"]] for run in chains.values()]
    return sorted(run for run in runs if run)


def commands_in(log):
    """[(pid, command)]: what the fake workers were sent, in order"""
    if not os.path.exists(log):
        return []
    with open(log, encoding="utf-8") as f:
        return [tuple(line.rstrip("\n").split(" ", 1)) for line in f if " " in line]


def rack_numbers(d, rack, serial):
    """the numbers a rack's chains carry in the names of the workers that run one chain only, chain:<rack>[.<number>], 0
    for the first, in the order their members stand in the rack; a packed worker's name says none"""
    named = [(min(serial.index(m) for m in w["inst"]), w["place"].split(":")[1]) for w in d.workers().values()
             if w["inst"] and re.match(r"chain:%d(\.|$)" % rack, w["place"])]
    return [int(name.partition(".")[2] or 0) for _, name in sorted(named)]


def not_in_rack_order(d, commands, rack, siblings=()):
    """what is wrong with the order a rack's chains run in, or None: every member placed chain runs in exactly one chain,
    the members of each chain stand next to each other in the rack, in its order, and the chains are numbered in it. A
    sibling takes no signal from the rack, so it stands between no two members"""
    members = rack_members(d, rack)
    serial = [m for m, _ in members if m not in siblings]
    chained = [m for m, placed in members if placed == "chain" and m not in siblings]
    runs = rack_runs(d, commands, rack)
    if sorted(m for run in runs for m in run) != sorted(chained):
        return "the chains %s do not hold the members placed chain %s, each once" % (runs, chained)
    for run in runs:
        at = serial.index(run[0])
        if serial[at:at + len(run)] != run:
            return "the chain %s is no run of the rack %s" % (run, serial)
    numbers = rack_numbers(d, rack, serial)
    if numbers != sorted(set(numbers)):
        return "the chains %s carry the numbers %s" % (runs, numbers)
    return None


def wait_rack_runs(d, commands, rack, want, why):
    """waits until the workers run the rack's chains as `want`, [[instance, ...], ...]; commands() reads the fakes' log"""
    try:
        wait_for(lambda: rack_runs(d, commands(), rack) == want or None, why, timeout=RACK_SETTLES)
    except Fail:
        raise Fail("%s: the rack %s should run as %s, and runs as %s" %
                   (why, rack_members(d, rack), want, rack_runs(d, commands(), rack)))


@test
def a_rack_longer_than_its_workers_chain_goes_on_in_a_next_segment():
    """the worker's host says how many members a chain holds (--capabilities, chain_members=2 here; omx-clap-host says
    64): a member placed chain, by auto or by the person, whose rack's last chain is full opens the rack's next segment,
    chain:<rack>.<k>, and later members join the last one. None is refused (#390: the 65th to 96th strip of a 96-strip
    rack answered -501 and did not run). A removed segment's members leave no segment behind; a member moved into the
    chain after a full one opens a segment of its own. A host that says no number keeps one chain"""
    def runs(want, why):
        wait_rack_runs(d, lambda: commands_in(log), 4, want, why)

    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_CHAIN_MEMBERS": "2"})
    try:
        for n in (1, 2, 3):
            d.expect("add clap:fake#m%d %d to 4" % (n, n), "resp %d chain pins-off,cost-unknown" % n)
        d.expect("add clap:fake#m4 4 to 4 place=chain", "resp 4 chain person-choice,pins-off,cost-unknown")
        d.expect("add clap:fake#m5 5 to 4", "resp 5 chain pins-off,cost-unknown")
        runs([[1, 2], [3, 4], [5]], "rack 4 in three segments of at most 2")
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/chain,3/auto/chain,4/chain/chain,5/auto/chain")
        # the middle segment emptied is forgotten, and the next member joins the last one, which has room
        d.expect("remove 3", "resp 0")
        d.expect("remove 4", "resp 0")
        d.expect("add clap:fake#m6 6 to 4", "resp 6 chain pins-off,cost-unknown")
        runs([[1, 2], [5, 6]], "6 joined the last segment")
        d.expect("add clap:fake#m7 7 to 4 place=own", "resp 7 own person-choice,pins-off,cost-unknown")
        d.wait_up(7)
        d.expect("place 7 chain", "resp 0 chain person-choice,pins-off,cost-unknown restart")
        runs([[1, 2], [5, 6], [7]], "7 after the full segment, in one of its own")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)
    # a host that says no number: the rack is one chain, as before
    d = daemon(env={"FAKE_LOG": log})
    try:
        for n in (1, 2, 3):
            d.expect("add clap:fake#m%d %d to 4" % (n, n), "resp %d chain pins-off,cost-unknown" % n)
        runs([[1, 2, 3]], "one chain")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


class PortsDaemon:
    """a daemon whose rack 4 has members with ports of their own, on the client fuzz_rack, over fakes that log"""

    def __init__(self, conf=None, env=None, prepare=True):
        self.log = harness.scratch_path("plugin-hostd-fake-log.")
        self.d = daemon(conf=conf, env=dict({"FAKE_LOG": self.log}, **(env or {})))
        if prepare:
            self.d.expect("rack_set 4 ports=member client=fuzz_rack", "resp 0")

    def sent(self, pid):
        """what the worker pid was sent, in order"""
        return [c for q, c in commands_in(self.log) if int(q) == pid]

    def number(self, pid, client):
        """the number the worker pid was told the JACK client by (chain_ports), or None"""
        told = [c.split()[1] for c in self.sent(pid) if c.startswith("chain_ports ") and c.endswith(" member " + client)]
        return told[-1] if told else None

    def before_add(self, pid, inst):
        """the two lines the worker was sent before the last add of an instance"""
        sent = self.sent(pid)
        at = [n for n, c in enumerate(sent) if re.match(r"add \S+ %d( |$)" % inst, c)]
        check(at, "instance %d was added to %d: %s" % (inst, pid, sent))
        return sent[max(at[-1] - 2, 0):at[-1]]

    def close(self):
        self.d.close()
        if os.path.exists(self.log):
            os.unlink(self.log)


@test
def member_ports_a_rack_names_its_client_before_each_add_and_gets_no_order():
    """rack_set <rack> ports=member client=<name>: the worker is told the chain's client and the instance's place in the
    chain before every add of a member, the first too, and never an order (the links are the order); an ordinary rack
    beside it is told its order and no client, as ever"""
    p = PortsDaemon()
    d = p.d
    try:
        for n in (1, 2, 3):
            d.expect("add clap:fake#m%d %d to 4 m%d" % (n, n, n), "resp %d chain pins-off,cost-unknown" % n)
        _, w = d.wait_up(1)
        check(sorted(w["inst"]) == [1, 2, 3], "one worker for the rack: %s" % d.workers())
        for n in (1, 2, 3):
            number = p.number(w["pid"], "fuzz_rack")
            check(p.before_add(w["pid"], n) == ["chain_ports %s member fuzz_rack" % number, "chain_expect %d %s" % (n, number)],
                  "the client and the place before the add of %d: %s" % (n, p.sent(w["pid"])))
        d.expect("add clap:fake#m8 8 to 9", "resp 8 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m9 9 to 9", "resp 9 chain pins-off,cost-unknown")
        _, o = d.wait_up(9)
        check(p.sent(o["pid"]).count("chain 9 8 9") == 1, "the ordinary rack is told its order: %s" % p.sent(o["pid"]))
        everything = [c for _, c in commands_in(p.log)]
        check(not any(c.startswith("chain 4") or c.startswith("chain_ports 9") for c in everything),
              "no order for rack 4, no client for rack 9: %s" % everything)
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/chain,3/auto/chain")
        # the middle one goes, and nothing else is touched
        mark = len(p.sent(w["pid"]))
        d.expect("remove 2", "resp 0")
        check([c for c in p.sent(w["pid"])[mark:] if not c.startswith("chain 9 ")] == ["remove 2"], "one remove, nothing else: %s" % p.sent(w["pid"])[mark:])
    finally:
        p.close()


@test
def member_ports_what_no_rack_can_have_is_refused_and_changes_nothing():
    """-902 for a name no JACK client can have or that has no room for a segment's, another rack's or an instance's, for
    a rack that has members or an ordinary chain, and for a segment of a rack without ports=member; the same name again
    changes nothing; the chain verbs keep out of such a rack"""
    p = PortsDaemon(prepare=False)
    d = p.d
    try:
        for bad in ("rack_set 4 ports=member", "rack_set 4 ports=member client=", "rack_set 4 ports=chain client=a",
                    "rack_set 4 ports=member client=a:b", "rack_set x ports=member client=a", "rack_set 4 ports=member name=a",
                    "rack_set 4 ports=member client=" + "a" * 60, "rack_set -1 ports=member client=a",
                    "rack_set 10000 ports=member client=a", "rack_set 4 ports=member client=a b"):
            d.expect(bad, "resp -902")
        d.expect("rack_set 4 ports=member client=" + "a" * 59, "resp 0")
        d.expect("rack_set 4 ports=member client=fuzz_rack", "resp 0")
        d.expect("rack_set 4 ports=member client=fuzz_rack", "resp 0")
        # two racks never give one name: not the same, not a segment's of the other
        for bad in ("fuzz_rack", "fuzz_rack_1", "fuzz_rack_12"):
            d.expect("rack_set 5 ports=member client=" + bad, "resp -902")
        d.expect("rack_set 5 ports=member client=fuzz_rack_a", "resp 0")
        d.expect("add clap:fake#m1 1 to 4 one", "resp 1 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m2 2 to 4 two", "resp 2 chain pins-off,cost-unknown")
        d.expect("rack_set 4 ports=member client=other", "resp -902")
        d.expect("rack_set 4 ports=member client=fuzz_rack", "resp 0")
        d.expect("rack_set 6 ports=member client=one", "resp -902")
        # an ordinary rack: no segment is named, and none becomes one with ports while it has members
        d.expect("add clap:fake#m3 3 to 7", "resp 3 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m4 4 to 7.0", "resp -902")
        d.expect("place 3 auto to 7.1", "resp -902")
        d.expect("rack_set 7 ports=member client=seven", "resp -902")
        d.expect("place 3 auto to 7", "resp 0 chain pins-off,cost-unknown unchanged")
        for bad in ("add clap:fake#m4 4 to 4.x", "add clap:fake#m4 4 to 4.", "add clap:fake#m4 4 to 4.1000",
                    "add clap:fake#m4 4 to 4.-1", "place 1 auto to 7", "place 1 auto to 4.1000", "place 1 auto to",
                    "place 1 auto at 4", "place 3 auto to 4.1", "chain_clear 4", "chain 4 1"):
            d.expect(bad, "resp -902")
        d.expect("add clap:fake#m4 4 chain:4", "resp -501")
        d.expect("chain 8 1 2", "resp -520")
        d.expect("plan 8 1 2", "resp -520")
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/chain")
        # members of it that run own now are in no chain, and still its members: no other chain gets them
        for n in (1, 2):
            d.expect("place %d own" % n, "resp 0 own person-choice,pins-off,cost-unknown restart")
        d.expect("chain 8 1 2", "resp -520")
        d.expect("plan 8 1 2", "resp -520")
        d.expect("rack_get 4", "resp 0 auto 1/own/own,2/own/own")
    finally:
        p.close()


@test
def member_ports_a_rack_whose_last_member_went_is_an_ordinary_rack_again():
    """ports=member holds until the last member is removed: the rack is then ordinary, told its order and no client, also in
    a worker that knew it before, which never hears its number for both; rack_set before the next first member makes it
    one with ports again, under any client"""
    p = PortsDaemon()
    d = p.d
    try:
        # the rack beside it keeps the worker running while rack 4 is empty
        d.expect("add clap:fake#m8 8 to 9 m8", "resp 8 chain pins-off,cost-unknown")
        for n in (1, 2):
            d.expect("add clap:fake#m%d %d to 4 m%d" % (n, n, n), "resp %d chain pins-off,cost-unknown" % n)
        _, w = d.wait_up(1)
        check(sorted(w["inst"]) == [1, 2, 8], "one worker for both racks: %s" % d.workers())
        ports = p.number(w["pid"], "fuzz_rack")
        d.expect("remove 1", "resp 0")
        d.expect("rack_set 4 ports=member client=other", "resp -902")
        d.expect("remove 2", "resp 0")
        mark = len(p.sent(w["pid"]))
        d.expect("add clap:fake#m1 1 to 4 m1", "resp 1 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m2 2 to 4 m2", "resp 2 chain pins-off,cost-unknown")
        check(sorted(d.holder(1)[1]["inst"]) == [1, 2, 8], "the worker of before: %s" % d.workers())
        told = p.sent(w["pid"])[mark:]
        check("chain 4 1 2" in told and not any(c.startswith("chain_ports") for c in told), "an ordinary rack: %s" % told)
        check(ports != "4" and not any(ports in c.split() for c in told), "a number of its own for each: %s" % told)
        d.expect("add clap:fake#m3 3 to 4.1 m3", "resp -902")
        d.expect("remove 1", "resp 0")
        d.expect("remove 2", "resp 0")
        # the rack_set of before the first member stands, whatever is added elsewhere meanwhile
        d.expect("rack_set 4 ports=member client=other", "resp 0")
        d.expect("add clap:fake#m9 9 to 9 m9", "resp 9 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m3 3 to 4 m3", "resp 3 chain pins-off,cost-unknown")
        pid = d.wait_up(3)[1]["pid"]
        number = p.number(pid, "other")
        check(p.before_add(pid, 3) == ["chain_ports %s member other" % number, "chain_expect 3 %s" % number],
              "with ports again: %s" % p.sent(pid))
    finally:
        p.close()


@test
def member_ports_a_plugin_whose_name_could_be_a_racks_client_is_refused():
    """a port names one plugin: -902 for an add whose client, named or the default effect_<instance>, is a rack's client or
    one of its segments', in that rack or out of it, and nothing is started; a link to a member goes to that member"""
    p = PortsDaemon(prepare=False)
    d = p.d
    try:
        d.expect("rack_set 1 ports=member client=effect", "resp 0")
        for bad in ("add clap:fake#m3 3 to 1", "add clap:fake#m3 3", "add clap:fake#m3 3 to 1 effect", "add clap:fake#m3 3 to 2 effect_7"):
            d.expect(bad, "resp -902")
        check(not d.workers(), "nothing was started: %s" % d.workers())
        d.expect("rack_get 1", "resp 0 auto -")
        d.expect("add clap:fake#m3 3 to 1 m3", "resp 3 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m5 5 to 1.3 effect_5a", "resp 5 chain pins-off,cost-unknown")
        d.expect("connect system:capture_1 effect_3:effect_5a:in", "resp 0")
        _, w = d.wait_up(5)
        check(p.sent(w["pid"])[-1] == "connect system:capture_1 effect_3:effect_5a:in", "to 5 in segment 3: %s" % p.sent(w["pid"]))
        # the rack is ordinary again when it is empty, and the names are free
        d.expect("remove 3", "resp 0")
        d.expect("remove 5", "resp 0")
        d.expect("add clap:fake#m3 3", "resp 3")
    finally:
        p.close()


@test
def member_ports_a_refused_place_keeps_the_segment_of_before():
    """place <instance> chain to <rack>.<k> that the worker refuses: the plugin runs on in a worker of its own, its request
    and its segment are the ones of before, so a later place that names none puts it back there"""
    refuse = harness.scratch_path("plugin-hostd-refuse.")
    write(refuse, b"")
    p = PortsDaemon(env={"FAKE_REFUSE_PORT_MEMBER": refuse})
    d = p.d
    try:
        d.expect("add clap:fake#m1 1 to 4 m1", "resp 1 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m2 2 to 4 m2", "resp 2 chain pins-off,cost-unknown")
        write(refuse, b"2\n")
        d.expect("place 2 chain to 4.5", "resp -902")
        check(d.wait_up(2)[1]["inst"] == [2], "2 runs on, alone: %s" % d.workers())
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/own 2/chain-refused:-902")
        write(refuse, b"")
        d.expect("place 2 auto", "resp 0 chain pins-off,cost-unknown restart")
        pid = d.holder(2)[1]["pid"]
        check(p.before_add(pid, 2)[0].endswith(" member fuzz_rack"), "in the segment of before: %s" % p.sent(pid))
        # one that is taken is kept, through a worker of its own and back
        d.expect("place 2 own to 4.5", "resp 0 own person-choice,pins-off,cost-unknown restart")
        d.expect("place 2 auto", "resp 0 chain pins-off,cost-unknown restart")
        pid = d.holder(2)[1]["pid"]
        check(p.before_add(pid, 2)[0].endswith(" member fuzz_rack_5"), "in the segment named since: %s" % p.sent(pid))
    finally:
        p.close()
        os.unlink(refuse)


@test
def a_link_of_a_plugin_whose_name_has_a_space_is_made_again():
    """the ledger writes a port as the line did, in quotes when it has a space: after a restart, and when a member of a rack
    with ports=member moves, the worker is sent the same two ports; a disconnect takes the link out of the ledger"""
    p = PortsDaemon()
    d = p.d
    try:
        d.expect('add clap:fake#m1 1 to 4 "my amp"', "resp 1 chain pins-off,cost-unknown")
        d.expect('add clap:fake#m2 2 "old amp"', "resp 2")
        d.expect('connect "my amp:out 1" system:playback_1', "resp 0")
        d.expect('connect "old amp:out" "my amp:in"', "resp 0")
        d.expect('connect "old amp:out" system:playback_2', "resp 0")
        d.expect('disconnect "old amp:out" system:playback_2', "resp 0")

        def links(inst):
            pid = d.wait_up(inst)[1]["pid"]
            return sorted(c for c in p.sent(pid) if c.startswith("connect"))

        d.expect("place 1 own", "resp 0 own person-choice,pins-off,cost-unknown restart")
        want = ['connect "my amp:out 1" system:playback_1', 'connect "old amp:out" "my amp:in"']
        wait_for(lambda: links(1) == want or None, "the links of 1 under its own client: %s" % links(1))
        mark = d.mark()
        os.kill(d.wait_up(2)[1]["pid"], signal.SIGKILL)
        d.wait_event("worker_died", since=mark)
        wait_for(lambda: links(2) == want[1:] or None, "the link of 2 after a restart, and not the one taken out: %s" % links(2))
    finally:
        p.close()


@test
def member_ports_a_segment_named_runs_in_its_own_client_in_the_racks_worker():
    """add <uri> <instance> to <rack>.<k>: a segment is a client <name>_<k> of the rack's worker, whatever order its
    members came in; place moves a member to one and back, tells the worker the one remove and the one add, and leaves
    every other member as it is"""
    p = PortsDaemon()
    d = p.d
    try:
        d.expect("add clap:fake#m1 1 to 4.2 m1", "resp 1 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m2 2 to 4 m2", "resp 2 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m3 3 to 4.0 m3", "resp 3 chain pins-off,cost-unknown")
        _, w = d.wait_up(1)
        check(sorted(w["inst"]) == [1, 2, 3], "one worker for both segments: %s" % d.workers())
        ports, expect = p.before_add(w["pid"], 1)
        number = ports.split()[1]
        check(ports == "chain_ports %s member fuzz_rack_2" % number and int(number) >= 10000 and
              expect == "chain_expect 1 " + number, "segment 2 in a client of its own: %s" % p.sent(w["pid"]))
        first = p.number(w["pid"], "fuzz_rack")
        check(first != number and p.before_add(w["pid"], 3) == ["chain_ports %s member fuzz_rack" % first, "chain_expect 3 " + first],
              "segment 0: %s" % p.sent(w["pid"]))
        # to the other segment
        mark = len(p.sent(w["pid"]))
        d.expect("place 3 auto to 4.2", "resp 0 chain pins-off,cost-unknown restart")
        told = p.sent(w["pid"])[mark:]
        check(p.before_add(w["pid"], 3) == [ports, "chain_expect 3 " + number], "3 in segment 2: %s" % told)
        check([c for c in told if c.startswith(("remove", "add"))] == ["remove 3", "add clap:fake#m3 3 m3"],
              "only 3 was moved: %s" % told)
        check(d.holder(3)[1]["pid"] == w["pid"], "in the same worker: %s" % d.workers())
        # the same again, and with no segment said, is where it is
        d.expect("place 3 auto to 4.2", "resp 0 chain pins-off,cost-unknown unchanged")
        d.expect("place 3 auto", "resp 0 chain pins-off,cost-unknown unchanged")
        # to a worker of its own and back: to the segment it was last put in
        d.expect("place 3 own", "resp 0 own person-choice,pins-off,cost-unknown restart")
        check(d.wait_up(3)[1]["inst"] == [3], "3 in a worker of its own: %s" % d.workers())
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/chain,3/own/own")
        d.expect("place 3 auto", "resp 0 chain pins-off,cost-unknown restart")
        check(p.before_add(w["pid"], 3) == [ports, "chain_expect 3 " + number], "3 in segment 2 again: %s" % p.sent(w["pid"]))
        # a segment emptied is opened again under its number: the worker keeps the name it was told for one
        d.expect("place 1 auto to 4", "resp 0 chain pins-off,cost-unknown restart")
        d.expect("remove 3", "resp 0")
        d.expect("add clap:fake#m5 5 to 4.2 m5", "resp 5 chain pins-off,cost-unknown")
        check(p.before_add(w["pid"], 5) == [ports, "chain_expect 5 " + number], "the same number: %s" % p.sent(w["pid"]))
        # a segment nobody was in yet, opened by a move
        d.expect("place 2 auto to 4.3", "resp 0 chain pins-off,cost-unknown restart")
        check(d.holder(2)[1]["pid"] == w["pid"], "in the rack's worker too: %s" % d.workers())
        check(len([x for x in d.workers().values() if x["state"] == "up"]) == 1, "one worker still: %s" % d.workers())
    finally:
        p.close()


@test
def member_ports_a_link_follows_its_member_wherever_it_runs():
    """a controller may name a member's port as the graph does or by the member's own client; the worker is told the name
    of now, and when the member runs elsewhere the same link is made there under the name it has then"""
    p = PortsDaemon()
    d = p.d
    try:
        d.expect("add clap:fake#m1 1 to 4 m1", "resp 1 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m2 2 to 4 m2", "resp 2 chain pins-off,cost-unknown")
        _, w = d.wait_up(1)
        d.expect("connect system:capture_1 m1:in", "resp 0")
        d.expect("connect fuzz_rack:m1:out fuzz_rack:m2:in", "resp 0")
        d.expect("connect m2:out system:playback_1", "resp 0")
        made = ["connect system:capture_1 fuzz_rack:m1:in", "connect fuzz_rack:m1:out fuzz_rack:m2:in",
                "connect fuzz_rack:m2:out system:playback_1"]
        check([c for c in p.sent(w["pid"]) if c.startswith("connect")] == made, "as the graph names them: %s" % p.sent(w["pid"]))
        # apart: its links under its own client, and the other end under the chain's
        d.expect("place 2 own", "resp 0 own person-choice,pins-off,cost-unknown restart")
        _, o = d.wait_up(2)
        wait_for(lambda: sorted(c for c in p.sent(o["pid"]) if c.startswith("connect")) ==
                 ["connect fuzz_rack:m1:out m2:in", "connect m2:out system:playback_1"] or None, "the links of 2 in its own worker")
        # into another segment
        d.expect("place 2 auto to 4.1", "resp 0 chain pins-off,cost-unknown restart")
        wait_for(lambda: sorted(c for c in p.sent(w["pid"]) if c.startswith("connect"))[-2:] ==
                 ["connect fuzz_rack_1:m2:out system:playback_1", "connect system:capture_1 fuzz_rack:m1:in"] or None,
                 "the links of 2 in segment 1")
        check("connect fuzz_rack:m1:out fuzz_rack_1:m2:in" in p.sent(w["pid"]), "from 1 to 2: %s" % p.sent(w["pid"]))
        # a disconnect by the name of before, by its own client, takes the link of now out, and it does not come back
        d.expect("disconnect m1:out m2:in", "resp 0")
        check(p.sent(w["pid"])[-1] == "disconnect fuzz_rack:m1:out fuzz_rack_1:m2:in", "the link of now: %s" % p.sent(w["pid"]))
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("worker_died", since=mark)
        _, n = d.wait_up(2)
        wait_for(lambda: sorted(c for c in p.sent(n["pid"]) if c.startswith("connect")) ==
                 ["connect fuzz_rack_1:m2:out system:playback_1", "connect system:capture_1 fuzz_rack:m1:in"] or None,
                 "after a restart both links that stand, and not the one taken out")
    finally:
        p.close()


@test
def member_ports_a_plugin_that_crashes_runs_apart_and_the_others_keep_their_ports():
    """the worker of the rack dies on a member's parameter: the rack comes back in one worker, every member named before
    its add, the culprit in a worker of its own with its own client; rack_get says own of it, so that its controller
    names the next segment for the ones behind it; a person's place chain of it is refused and auto keeps it own"""
    p = PortsDaemon(conf={"checkpoint_ms": 300})
    d = p.d
    try:
        for n in (1, 2, 3):
            d.expect("add clap:fake#m%d %d to 4 m%d" % (n, n, n), "resp %d chain pins-off,cost-unknown" % n)
        d.expect("param_set 1 gain 3", "resp 0")
        d.expect("connect m1:out m2:in", "resp 0")
        mark = d.mark()
        d.expect("param_set 2 crash 1", "resp 0")
        d.wait_event("instance_quarantined 2 ", since=mark)
        _, w = d.wait_up(1)
        _, o = d.wait_up(2)
        wait_for(lambda: sorted(d.holder(1)[1]["inst"]) == [1, 3] or None, "the others in one worker")
        check(o["inst"] == [2], "the culprit apart: %s" % d.workers())
        for n in (1, 3):
            number = p.number(w["pid"], "fuzz_rack")
            check(p.before_add(w["pid"], n) == ["chain_ports %s member fuzz_rack" % number, "chain_expect %d %s" % (n, number)],
                  "%d with its ports: %s" % (n, p.sent(w["pid"])))
        check(not any(c.startswith("chain") for c in p.sent(o["pid"])), "2 on its own client: %s" % p.sent(o["pid"]))
        wait_for(lambda: "connect fuzz_rack:m1:out m2:in" in p.sent(o["pid"]) + p.sent(w["pid"]) or None, "the link to where 2 is")
        check(d.ok("param_get 1 gain").split()[2].startswith("3"), "1 keeps its state")
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/own,3/auto/chain")
        d.expect("place 3 auto to 4.1", "resp 0 chain pins-off,cost-unknown restart")
        d.expect("place 2 chain", "resp -501")
        reply = d.send("place 2 auto")
        check(reply.startswith("resp 0 own ") and reply.endswith(" unchanged"), "2 stays own: " + reply)
        check(d.holder(2)[1]["pid"] == o["pid"], "in the same process: %s" % d.workers())
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/own,3/auto/chain 2/chain-refused:-501")
    finally:
        p.close()


@test
def member_ports_a_host_that_cannot_name_the_ports_runs_each_plugin_own_and_says_why():
    """a host older than the verb: no plugin is refused and none is lost, each runs in a worker of its own with the
    reason chain-refused, and no worker is left behind with nobody in it; the same for one member the host refuses"""
    p = PortsDaemon(env={"FAKE_NO_CHAIN_PORTS": "1"})
    d = p.d
    try:
        for n in (1, 2):
            d.expect("add clap:fake#m%d %d to 4 m%d" % (n, n, n), "resp %d own pins-off,cost-unknown,chain-refused:-902" % n)
            check(d.wait_up(n)[1]["inst"] == [n], "%d alone: %s" % (n, d.workers()))
        check(len(d.workers()) == 2, "no worker with nobody in it: %s" % d.workers())
        d.expect("rack_get 4", "resp 0 auto 1/auto/own,2/auto/own 1/chain-refused:-902,2/chain-refused:-902")
    finally:
        p.close()
    refuse = harness.scratch_path("plugin-hostd-refuse.")
    write(refuse, b"2\n")
    p = PortsDaemon(env={"FAKE_REFUSE_PORT_MEMBER": refuse})
    d = p.d
    try:
        d.expect("add clap:fake#m1 1 to 4 m1", "resp 1 chain pins-off,cost-unknown")
        d.expect("add clap:fake#m2 2 to 4 m2", "resp 2 own pins-off,cost-unknown,chain-refused:-902")
        d.expect("add clap:fake#m3 3 to 4 m3", "resp 3 chain pins-off,cost-unknown")
        check(sorted(d.holder(1)[1]["inst"]) == [1, 3], "the rack goes on without it: %s" % d.workers())
        d.expect("place 2 chain", "resp -902")
        reply = d.send("place 2 auto")
        check(reply.startswith("resp 0 own ") and "chain-refused:-902" in reply, "auto runs it own and says why: " + reply)
        check(d.wait_up(2)[1]["inst"] == [2], "2 runs: %s" % d.workers())
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/own,3/auto/chain 2/chain-refused:-902")
        # own because a person says so is no refusal any more
        d.send("place 2 own")
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/own/own,3/auto/chain")
    finally:
        p.close()
        os.unlink(refuse)
    # a plugin on mod-host's row: its worker holds no client of several, so each runs own from the start and by a move
    d, programs, log = lv2_run(lv2_worker="mod-host")
    try:
        d.expect("rack_set 4 ports=member client=fuzz_rack", "resp 0")
        for ask in ("add urn:test:a 0 to 4 a", "place 0 auto to 4.1"):
            reply = d.send(ask)
            check(reply.startswith("resp 0 own ") and "chain-refused:-902" in reply, "own, and says why: %s: %s" % (ask, reply))
            d.expect("rack_get 4", "resp 0 auto 0/auto/own 0/chain-refused:-902")
        _, w = d.wait_up(0)
        sent = [c for q, c in commands_in(log) if c.startswith("chain")]
        check(programs.of(w["pid"])[0] == "mod-host" and not sent, "mod-host is asked for no chain: %s" % sent)
        with open(programs.notes) as f:
            starts = [line for line in f.read().splitlines() if line.split()[1] == "mod-host"]
        check(len(starts) == 1, "and no worker was started to find that out: %s" % starts)
    finally:
        d.close()
        programs.close()


@test
def member_ports_a_member_its_worker_refuses_after_a_restart_goes_on_own_with_its_state():
    """a replay the worker refuses as a member (a plugin updated since is wider): the plugin is not lost, it goes on in a
    worker of its own with the state it had and its links under its own client"""
    refuse = harness.scratch_path("plugin-hostd-refuse.")
    p = PortsDaemon(conf={"checkpoint_ms": 300}, env={"FAKE_REFUSE_PORT_MEMBER": refuse})
    d = p.d
    try:
        for n in (1, 2):
            d.expect("add clap:fake#m%d %d to 4 m%d" % (n, n, n), "resp %d chain pins-off,cost-unknown" % n)
        d.expect("param_set 2 gain 7", "resp 0")
        d.expect("connect m1:out m2:in", "resp 0")
        write(refuse, b"2\n")
        mark = d.mark()
        pid = d.holder(1)[1]["pid"]
        os.kill(pid, signal.SIGKILL)
        d.wait_event("worker_died", since=mark)
        wait_for(lambda: (d.holder(2) or (0, {"inst": []}))[1]["inst"] == [2] or None, "2 in a worker of its own")
        _, o = d.wait_up(2)
        check(d.wait_up(1)[1]["inst"] == [1], "1 is back in the rack's worker: %s" % d.workers())
        check(d.ok("param_get 2 gain").split()[2].startswith("7"), "2 has its state")
        wait_for(lambda: "connect fuzz_rack:m1:out m2:in" in p.sent(o["pid"]) or None, "its link under its own client")
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/own 2/chain-refused:-902")
        # the plugin put right: the segment takes it again, and the reason is gone
        write(refuse, b"")
        d.expect("place 2 auto", "resp 0 chain pins-off,cost-unknown restart")
        d.expect("rack_get 4", "resp 0 auto 1/auto/chain,2/auto/chain")
    finally:
        p.close()
        if os.path.exists(refuse):
            os.unlink(refuse)


@test
def member_ports_an_instrument_goes_in_the_segment_named_and_counts_in_the_figure():
    """in a rack with ports=member an instrument is a member like any other: its links say what hears it, and it runs in
    the one client; in an ordinary rack it runs beside the chain (reason sibling), as ever"""
    p, d = place_daemon()
    try:
        instrument_descriptor(d, p, 1)
        d.expect("rack_set 4 ports=member client=fuzz_rack", "resp 0")
        got = placed(d.send("add %s 1 to 4" % clap_n(p, 1)))
        check(got[1] == "chain" and "sibling" not in got[2], "in its segment: %s" % (got,))
        got = placed(d.send("add %s 2 to 5" % clap_n(p, 1)))
        check(got[1] != "chain" and "sibling" in got[2], "beside an ordinary rack: %s" % (got,))
    finally:
        d.close()
        p.close()


@test
def the_chains_of_one_rack_share_a_packed_worker_each_under_a_number_of_its_own():
    """a rack in several chains costs no worker more than a rack in one: auto puts them into one packed worker, each a
    client of its own there. The worker knows a chain by its number alone, so each has its own, and one that is gone gives
    its number to no other: under one number the worker would run the last chain's members and leave the others silent
    (#164). A worker that died gets them back as they were"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_CHAIN_MEMBERS": "2"})

    def runs(want, why):
        wait_rack_runs(d, lambda: commands_in(log), 4, want, why)
        wrong = not_in_rack_order(d, commands_in(log), 4)
        check(wrong is None, "%s: %s" % (why, wrong))
        w = d.holder(1)[1]
        check(w["place"].startswith("pack:") and sorted(w["inst"]) == sorted(m for run in want for m in run),
              "%s: all in one packed worker: %s" % (why, d.workers()))
        return w["pid"]

    def numbers(pid):
        """{the number the worker knows a chain by: the members the last line of that number named}"""
        return {int(c.split()[1]): [int(m) for m in c.split()[2:]] for c in sent_to(log, pid) if c.startswith("chain ")}

    try:
        for n in (1, 2, 3, 4, 5):
            d.expect("add clap:fake#m%d %d to 4" % (n, n), "resp %d chain pins-off,cost-unknown" % n)
        pid = runs([[1, 2], [3, 4], [5]], "three chains")
        said = numbers(pid)
        check(said.pop(4, None) == [1, 2] and sorted(said.values()) == [[3, 4], [5]] and min(said) >= 10000,
              "the first by the rack's number, the others by numbers no rack has: %s" % numbers(pid))
        d.expect("remove 5", "resp 0")
        d.expect("add clap:fake#m6 6 to 4", "resp 6 chain pins-off,cost-unknown")
        check(runs([[1, 2], [3, 4], [6]], "the last chain gone, a new one") == pid, "the same worker: %s" % d.workers())
        new = [n for n, members in numbers(pid).items() if members == [6]]
        check(len(new) == 1 and new[0] not in said, "6 goes by a number no chain had: %s, before it %s" % (new, said))
        check(d.ok("plan_get 4").split()[2] == "1,2;3,4;6", "plan_get names each: %s" % d.send("plan_get 4"))
        mark = d.mark()
        os.kill(pid, signal.SIGKILL)
        d.wait_event("worker_died ", since=mark)
        again = runs([[1, 2], [3, 4], [6]], "after the worker died")
        check(again != pid and len(numbers(again)) == 3, "three chains told to the new worker: %s" % numbers(again))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_member_after_one_that_runs_apart_opens_the_racks_next_chain():
    """a rack is one line of effects: a member that runs outside its chain, isolated by its verdict or
    put own by a person, cuts the line there, so the members after it are a chain of their own. In one chain
    with the members before it they would be heard before the member that stands between them (#164). A sibling takes no
    signal from the rack and cuts nothing"""
    p, d = place_daemon()
    record_for(d, "org.openmixer.fault.5", 1000)  # light, so that five in one rack stay under the deadline
    try:
        said = {}
        for n in (1, 2, 4, 5):
            i, where, why = placed(d.send("add %s %d to 5" % (clap_n(p, n), n)))
            said[n] = where
        check(said == {1: "chain", 2: "own", 4: "chain", 5: "chain"}, "2 isolated: %s" % said)
        wait_rack_runs(d, p.received, 5, [[1], [4, 5]], "1 before 2, then 4 and 5")
        check(d.ok("chain_get 5").split()[3] == "1", "the rack's chain is its first: %s" % d.send("chain_get 5"))
        # the same by a person's own, and a sibling between two members
        instrument_descriptor(d, p, 4)
        for i, n, how in ((11, 1, ""), (12, 5, " place=own"), (13, 5, ""), (14, 4, ""), (15, 5, "")):
            placed(d.send("add %s %d to 6%s" % (clap_n(p, n), i, how)))
        check(rack_members(d, 6) == [(11, "chain"), (12, "own"), (13, "chain"), (14, "pool:rack6"), (15, "chain")],
              "the rack: %s" % rack_members(d, 6))
        wait_rack_runs(d, p.received, 6, [[11], [13, 15]], "12 cuts the rack, the instrument 14 does not")
    finally:
        d.close()
        p.close()


@test
def a_member_moved_out_of_a_racks_chain_cuts_it_and_moved_back_joins_it():
    """place <instance> own of a member in the middle of a rack's chain: the members after it go on in a chain of their
    own, for it is heard between them (#164). Moved back it joins the chain before it, or after it, and where it was all
    that stood between two chains they are one again. Each worker runs its members in the rack's order"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})

    def runs(want, why):
        wait_rack_runs(d, lambda: commands_in(log), 4, want, why)
        wrong = not_in_rack_order(d, commands_in(log), 4)
        check(wrong is None, "%s: %s" % (why, wrong))

    try:
        for n in (1, 2, 3, 4):
            d.expect("add clap:fake#m%d %d to 4" % (n, n), "resp %d chain pins-off,cost-unknown" % n)
        runs([[1, 2, 3, 4]], "four in one chain")
        d.expect("param_set 3 gain 0.7000", "resp 0")
        for inst, mode, want, why in ((2, "own", [[1], [3, 4]], "2 out of the middle"),
                                      (3, "own", [[1], [4]], "3 out of the head of the second"),
                                      (3, "chain", [[1], [3, 4]], "3 back at the head of the chain after it"),
                                      (2, "chain", [[1, 2, 3, 4]], "2 back, all that stood between the two"),
                                      (1, "own", [[2, 3, 4]], "the head out"),
                                      (4, "own", [[2, 3]], "the end out"),
                                      (1, "chain", [[1, 2, 3]], "the head back"),
                                      (4, "chain", [[1, 2, 3, 4]], "the end back")):
            d.expect("place %d %s" % (inst, mode), "resp 0 %s person-choice,pins-off,cost-unknown restart" % mode)
            runs(want, why)
        d.expect("param_get 3 gain", "resp 0 0.7000")
        check(d.ok("chain_get 4").split()[3] == "1,2,3,4", "chain_get names the order: %s" % d.send("chain_get 4"))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def two_chains_of_a_rack_in_one_worker_become_one_there_when_the_member_between_them_comes_back():
    """auto puts the chains of a rack into one packed worker. place <instance> chain of the member that stood between two
    of them makes them one chain in that worker: the members of the second leave their chain there first, for the worker
    refuses a line that names a member of another chain (#164), and come back with their values and connections"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})

    def one(want, clients, why):
        """the rack's chains, and the instances of the packed worker in its order; those of its other chains keep theirs"""
        wait_rack_runs(d, lambda: commands_in(log), 4, want, why)
        wrong = not_in_rack_order(d, commands_in(log), 4)
        check(wrong is None, "%s: %s" % (why, wrong))
        w = d.holder(3)[1]
        check(w["place"].startswith("pack:") and w["inst"] == clients, "%s: the packed worker: %s" % (why, d.workers()))
        return w["pid"]

    def moved(inst, mode, want, clients, why):
        d.expect("place %d %s" % (inst, mode), "resp 0 %s person-choice,pins-off,cost-unknown restart" % mode)
        check(one(want, clients, why) == pid, "%s: the same worker: %s" % (why, d.workers()))
        for n in (3, 4, 6):
            d.expect("param_get %d gain" % n, "resp 0 0.%d000" % n)

    try:
        for n, how in ((1, ""), (2, " place=own"), (3, ""), (4, ""), (5, " place=own"), (6, "")):
            check(d.send("add clap:fake#m%d %d to 4%s" % (n, n, how)).startswith("resp %d " % n), "%d added" % n)
        for n in (3, 4, 6):
            d.expect("param_set %d gain 0.%d000" % (n, n), "resp 0")
        d.expect("connect effect_4:out_1 system:playback_1", "resp 0")
        pid = one([[1], [3, 4], [6]], [1, 3, 4, 6], "2 and 5 run apart")
        moved(2, "chain", [[1, 2, 3, 4], [6]], [1, 2, 3, 6, 4], "2 back, the second chain behind the first")
        said = sent_to(log, pid)
        added = max(k for k, c in enumerate(said) if c.split()[:3:2] == ["add", "4"])
        check("connect effect_4:out_1 system:playback_1" in said[added:], "4's connection made again: %s" % said[added:])
        # the head last: it is the chain's one client, and without it 4 would be given one of its own on the way
        check(said.index("remove 4") < said.index("remove 3"), "4 out of the chain, then its head 3: %s" % said)
        moved(1, "own", [[2, 3, 4], [6]], [2, 3, 6, 4], "the head out")
        moved(5, "chain", [[2, 3, 4, 5, 6]], [2, 3, 4, 5, 6], "5 back, the second chain amid the first")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def two_chains_become_one_when_the_worker_holds_the_later_one_before_the_first():
    """a member that left the packed worker and came back is its last one, so the rack's first chain can stand behind its
    second among the worker's instances. They become one in the rack's order all the same (#164)"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        for n, how in ((1, ""), (2, ""), (3, " place=own"), (4, "")):
            check(d.send("add clap:fake#m%d %d to 4%s" % (n, n, how)).startswith("resp %d " % n), "%d added" % n)
        d.expect("param_set 4 gain 0.4000", "resp 0")
        pid = d.holder(4)[1]["pid"]
        for inst, mode, want, clients in ((1, "own", [[2], [4]], [2, 4]), (1, "chain", [[1, 2], [4]], [1, 4, 2]),
                                          (1, "own", [[2], [4]], [4, 2]), (3, "chain", [[2, 3, 4]], [2, 3, 4])):
            why = "place %d %s" % (inst, mode)
            d.expect(why, "resp 0 %s person-choice,pins-off,cost-unknown restart" % mode)
            wait_rack_runs(d, lambda: commands_in(log), 4, want, why)
            w = d.holder(4)[1]
            check(w["inst"] == clients and w["pid"] == pid, "%s: the packed worker: %s" % (why, d.workers()))
        wrong = not_in_rack_order(d, commands_in(log), 4)
        check(wrong is None, "3 back: %s" % wrong)
        d.expect("param_get 4 gain", "resp 0 0.4000")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_worker_that_dies_while_two_of_its_chains_become_one_runs_the_rack_in_its_order_after_it():
    """the second chain's members leave it in the worker before they join the first (#164). The worker dies as it saves
    their state: the daemon still answers the verb, no member is lost, and the rack runs in its order with the values set
    before"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    flag = harness.scratch_path("plugin-hostd-save-crash.")
    # no verb is a suspect here: one set just before the death would keep its instance out of the rack
    d = daemon(conf={"suspect_window_ms": 0}, env={"FAKE_LOG": log, "FAKE_SAVE_CRASH_FILE": flag})
    try:
        for n, how in ((1, ""), (2, " place=own"), (3, ""), (4, "")):
            check(d.send("add clap:fake#m%d %d to 4%s" % (n, n, how)).startswith("resp %d " % n), "%d added" % n)
        d.expect("param_set 4 gain 0.4000", "resp 0")
        wait_rack_runs(d, lambda: commands_in(log), 4, [[1], [3, 4]], "2 runs apart")
        pid = d.holder(3)[1]["pid"]
        check(d.holder(1)[1]["pid"] == pid, "one packed worker holds both chains: %s" % d.workers())
        with open(flag, "w", encoding="utf-8") as f:
            f.write("3")
        mark = d.mark()
        d.expect("place 2 chain", "resp 0 chain person-choice,pins-off,cost-unknown restart")
        os.unlink(flag)
        d.wait_event("worker_died ", since=mark)
        wait_rack_runs(d, lambda: commands_in(log), 4, [[1, 2, 3, 4]], "after the death")
        check(d.holder(3)[1]["pid"] != pid, "another process: %s" % d.workers())
        d.expect("param_get 4 gain", "resp 0 0.4000")
    finally:
        d.close()
        for f in (log, flag):
            if os.path.exists(f):
                os.unlink(f)


@test
def a_member_moved_out_of_a_racks_later_chain_leaves_the_first_one_running():
    """a rack in two chains, for its worker holds two members of one (FAKE_CHAIN_MEMBERS): place <instance> own of the
    member in the second ends that chain, and the first runs on untouched in its worker"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_CHAIN_MEMBERS": "2"})
    try:
        for n in (1, 2, 3):
            d.expect("add clap:fake#m%d %d to 4" % (n, n), "resp %d chain pins-off,cost-unknown" % n)
        wait_rack_runs(d, lambda: commands_in(log), 4, [[1, 2], [3]], "two chains")
        first = d.holder(1)[1]["pid"]
        d.expect("place 3 own", "resp 0 own person-choice,pins-off,cost-unknown restart")
        d.wait_up(3)
        check(rack_members(d, 4) == [(1, "chain"), (2, "chain"), (3, "own")], "the rack: %s" % rack_members(d, 4))
        check(d.holder(1)[1]["pid"] == first and d.holder(2)[1]["pid"] == first, "the first chain ran on: %s" % d.workers())
        wait_rack_runs(d, lambda: commands_in(log), 4, [[1, 2]], "and it is the rack's only one")
        check(d.ok("chain_get 4").split()[3] == "1,2", "chain_get reads it back: %s" % d.send("chain_get 4"))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def every_chain_of_a_rack_is_a_run_of_its_members_whatever_was_added_moved_or_removed():
    """twenty racks built by chance from fixed seeds, a chain at most three or eight members long: after every add, place
    and
    remove each worker runs members that stand next to each other in the rack, in its order, and every member placed
    chain runs in exactly one chain (#164). The members auto places are the packed worker's, several chains of the rack in
    it"""
    for seed in range(20):
        dice = random.Random(seed)
        log = harness.scratch_path("plugin-hostd-fake-log.")
        d = daemon(env={"FAKE_LOG": log, "FAKE_CHAIN_MEMBERS": "38"[seed % 2]})
        done = []
        try:
            free = list(range(1, 60))
            for step in range(24):
                there = [m for m, _ in rack_members(d, 7)]
                what = "add" if len(there) < 3 else dice.choice(("add", "add", "place", "place", "remove"))
                if what == "add":
                    line = "add clap:fake#m%d %d to 7%s" % (free[0], free[0],
                                                            dice.choice(("", "", " place=chain", " place=own")))
                    free.pop(0)
                elif what == "place":
                    line = "place %d %s" % (dice.choice(there), dice.choice(("chain", "own")))
                else:
                    line = "remove %d" % dice.choice(there)
                done.append(line)
                answer = d.send(line)
                check(int(answer.split()[1]) >= 0, "seed %d: %s answered %r after %s" % (seed, line, answer, done))
                try:
                    wait_for(lambda: not_in_rack_order(d, commands_in(log), 7) is None or None, "the order",
                             timeout=RACK_SETTLES)
                except Fail:
                    raise Fail("seed %d, after %s: %s" % (seed, done, not_in_rack_order(d, commands_in(log), 7)))
        finally:
            d.close()
            if os.path.exists(log):
                os.unlink(log)


@test
def a_chain_that_does_not_form_is_said_once_with_the_member_the_step_and_the_code_that_held_it():
    """a chain whose worker will not take its members (every replayed add refused) never forms: after
    chain_form_timeout_ms the daemon says chain_stalled once, naming the member, the step and the code it answered,
    and goes on; a chain that forms says no such thing"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    refuse = harness.scratch_path("plugin-hostd-refuse-add.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_REFUSE_ADD": refuse}, conf={"chain_form_timeout_ms": "800"})
    try:
        # a chain that forms: no stall
        for i in (11, 12):
            d.expect("add clap:fake#ok%d %d" % (i, i), "resp %d" % i)
        mark = d.mark()
        d.expect("chain 2 11 12", "resp 0")
        d.wait_event("chain_formed 2 ", since=mark)
        time.sleep(1.5)
        check(not any(e.startswith("chain_stalled 2 ") for e in d.events[mark:]), "a chain that formed is not stalled")
        # every add refused from now on: the chain's worker refuses each member's replay
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
        open(refuse, "w").close()
        mark = d.mark()
        d.expect("chain 1 1 2 3", "resp 0")
        stalled = d.wait_event("chain_stalled 1 ", since=mark)
        check(stalled == "chain_stalled 1 1 add -101", "the stall names the member, the step and the code: %s" % stalled)
        time.sleep(1.5)
        check(len([e for e in d.events[mark:] if e.startswith("chain_stalled 1 ")]) == 1, "said once: %s" % d.events[mark:])
    finally:
        d.close()
        for f in (log, refuse):
            if os.path.exists(f):
                os.unlink(f)


@test
def a_chain_at_the_top_of_the_table_is_still_watched_by_the_tick():
    """the tick walks the chains up to the highest number in use, not the whole table (#367): a chain numbered 9999, the
    last slot, that never forms is said stalled as one numbered 5 is, and once 9999 is gone 5 still is watched"""
    log = harness.scratch_path("plugin-hostd-fake-log.")
    refuse = harness.scratch_path("plugin-hostd-refuse-add.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_REFUSE_ADD": refuse}, conf={"chain_form_timeout_ms": "600"})
    try:
        for i in (1, 2, 3, 4):
            d.expect("add clap:fake#top%d %d" % (i, i), "resp %d" % i)
        open(refuse, "w").close()
        mark = d.mark()
        d.expect("chain 9999 1 2", "resp 0")
        stalled = d.wait_event("chain_stalled 9999 ", since=mark)
        check(stalled.startswith("chain_stalled 9999 1 add "), "the top slot's chain is watched: %s" % stalled)
        d.expect("chain_clear 9999", "resp 0")
        mark = d.mark()
        d.expect("chain 5 3 4", "resp 0")
        stalled = d.wait_event("chain_stalled 5 ", since=mark)
        check(stalled.startswith("chain_stalled 5 3 add "), "a chain below a top that went is watched: %s" % stalled)
    finally:
        d.close()
        for f in (log, refuse):
            if os.path.exists(f):
                os.unlink(f)


def main_thread_cpu_us_per_s(pid, seconds=1.0, windows=3):
    """the daemon's main thread, where the tick runs: its time on a CPU (schedstat, nanoseconds) per second, the least
    of a few windows, so that a window another process disturbed does not count"""
    def oncpu():
        with open("/proc/%d/task/%d/schedstat" % (pid, pid)) as f:
            return int(f.read().split()[0])
    best = None
    for _ in range(windows):
        a = oncpu()
        time.sleep(seconds)
        v = (oncpu() - a) / seconds / 1e3
        best = v if best is None else min(best, v)
    return best


@test
def a_formed_chain_costs_the_idle_tick_next_to_nothing():
    """the idle tick runs every idle_ms whatever the controller does: a daemon holding one formed chain spends on its
    main thread about what it spends holding the same members unchained (#367). The tick walked the 10 000 slots of the
    chain table three times, about 300 000 instructions a tick and four times the time of a tick with no chain"""
    if not os.path.exists("/proc/self/task/%d/schedstat" % os.getpid()):
        raise harness.Skip("no schedstat on this kernel")
    d = daemon()
    try:
        for i in (1, 2):
            d.expect("add clap:fake#tick%d %d" % (i, i), "resp %d" % i)
        time.sleep(0.5)
        unchained = main_thread_cpu_us_per_s(d.proc.pid)
        mark = d.mark()
        d.expect("chain 1 1 2", "resp 0")
        d.wait_event("chain_formed 1 ", since=mark)
        time.sleep(0.5)
        chained = main_thread_cpu_us_per_s(d.proc.pid)
        check_timing(chained <= 1.5 * unchained + 200,
                     "the tick with one chain: %.0f us/s on the main thread, unchained %.0f us/s" % (chained, unchained))
    finally:
        d.close()


@test
def under_require_pins_a_chain_of_lv2_members_runs_in_a_world_of_the_union_of_their_bundles():
    """an LV2 pin holds only in a world narrowed to the plugin's bundle: a chain's worker sees a world narrowed to the union
    of its members' bundles, each linked once, so a chain of pinned LV2 members forms under require_pins; a chain with a
    member whose bundle is gone is refused with PLACEMENT_INVALID and nothing moves"""
    programs = Programs()
    p = Plugins()
    uri = "urn:test:second"
    second = os.path.join(p.lv2_dir, "second.lv2")
    os.makedirs(second)
    write(os.path.join(second, "manifest.ttl"), (MANIFEST % uri).encode())
    write(os.path.join(second, "pinned.so"), b"second lv2 binary")
    write(os.path.join(second, "pinned.ttl"), b"lv2:port [ lv2:index 0 ; lv2:symbol \"gain\" ] .")
    write(os.path.join(p.lv2_dir, "stray.lv2.txt"), b"no bundle")
    d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host"))
    try:
        d.expect(p.lv2_pin(), "resp 0")
        d.expect("pin_set %s %s %s" % (uri, ",".join("%s=%s" % (f, sha(os.path.join(second, f)))
                                                      for f in ("manifest.ttl", "pinned.so", "pinned.ttl")), fake_layout()), "resp 0")
        d.expect("add %s 1" % LV2_URI, "resp 1")
        d.expect("add %s 2" % uri, "resp 2")
        d.expect("add %s 3" % LV2_URI, "resp 3")
        mark = d.mark()
        d.expect("chain 4 1 2 3", "resp 0")
        d.wait_event("chain_formed 4 ", since=mark)
        k, w = list(chain_of(d, 4).items())[0]
        check(w["inst"] == [1, 2, 3] and w["fmt"] == "lv2-clap", "one adapter worker runs the chain: %s" % d.workers())
        program, world = programs.of(w["pid"])
        check(program == "omx-clap-host" and world != p.lv2_dir, "the chain's world is narrowed: %s %s" % (program, world))
        check(sorted(os.listdir(world)) == ["pinned.lv2", "second.lv2"],
              "it holds the union of the members' bundles, each once, and nothing else: %s" % os.listdir(world))
        check(os.path.exists(os.path.join(world, "second.lv2", "manifest.ttl")), "each link reaches its bundle")
        check("chain 4 1 2 3" in [c for _, c in p.received()], "the worker is told the chain: %s" % p.received()[-4:])
        # a chain of one gets the world of its one member
        d.expect("add %s 5" % uri, "resp 5")
        mark = d.mark()
        d.expect("chain 6 5", "resp 0")
        d.wait_event("chain_formed 6 ", since=mark)
        _, w = list(chain_of(d, 6).items())[0]
        check(os.listdir(programs.of(w["pid"])[1]) == ["second.lv2"], "a chain of one sees its own bundle only")
        # a member whose bundle is gone leaves no union to build: the chain is refused and nothing moves
        d.expect("add %s 7" % uri, "resp 7")
        d.expect("add %s 8" % LV2_URI, "resp 8")
        shutil.move(second, second + ".gone")
        before, seen = d.workers(), len(p.received())
        d.expect("chain 9 8 7", resp("PLACEMENT_INVALID"))
        check(d.workers() == before and chain_of(d, 9) == {}, "a refused chain moves nothing: %s" % d.workers())
        check(p.received()[seen:] == [], "no worker saw a refused chain: %s" % p.received()[seen:])
        d.expect("chain_clear 9", resp("NO_SUCH_CHAIN"))
    finally:
        d.close()
        p.close()
        programs.close()


@test
def a_chain_of_three_runs_in_one_worker_and_its_crashed_member_is_quarantined_while_the_others_go_on_in_order():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        for i in (10, 11, 12):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.expect("param_set %d gain 0.%d000" % (i, i % 10), "resp 0")
        d.expect("chain 7 10 11 12", "resp 0")
        d.wait_event("chain_formed 7 ")
        k, w = list(chain_of(d, 7).items())[0]
        check(w["inst"] == [10, 11, 12] and len(d.workers()) == 1, "three members, one worker: %s" % d.workers())
        # every instance verb names one member by its own number
        d.expect("bypass 12 1", "resp 0")
        d.expect("param_set 10 gain 0.5000", "resp 0")
        d.expect("param_get 10 gain", "resp 0 0.5000")
        d.expect("param_get 11 gain", "resp 0 0.1000")
        d.expect("param_info 11 0", "resp 0 ms linear 1 2000 350 1 time_ms")
        got = sent_to(log, w["pid"])
        check(["bypass 12 1", "param_set 10 gain 0.5000", "param_info 11 0"] == [c for c in got if c.startswith(
              ("bypass", "param_set 10", "param_info"))], "the chain's worker got each by its instance: %s" % got)
        d.expect("param_set 10 gain 0.0000", "resp 0")
        mark = d.mark()
        d.expect("param_set 11 crash 1", "resp 0")
        died = d.wait_event("worker_died %s " % k, since=mark)
        check(died.endswith(" 10,11,12"), "the chain's worker died with all three: " + died)
        d.wait_event("instance_quarantined 11 %s" % k, since=mark)
        formed = d.wait_event("chain_formed 7 ", since=mark)
        k2, w2 = list(chain_of(d, 7).items())[0]
        check(formed == "chain_formed 7 %s 10,12" % k2 and w2["inst"] == [10, 12] and w2["state"] == "up",
              "the chain goes on with the other two in order: %s %s" % (formed, w2))
        check("chain 7 10 12" in sent_to(log, w2["pid"]), "and its worker is told the order: %s" % sent_to(log, w2["pid"]))
        k11, w11 = d.wait_up(11)
        check(w11["place"] == "own" and w11["inst"] == [11] and k11 != k2, "the crashed member runs alone: %s" % w11)
        gains(d, (10, 11, 12))
        d.expect("param_get 12 :bypass", "resp 0 1")
        info = d.send("instance_info 11").split()
        check(info[6] == "1" and int(info[5]) == 1, "instance_info names the culprit: %s" % info)
        check(not any(e.startswith("instance_quarantined") and e.split()[1] in ("10", "12") for e in d.events),
              "no neighbour was quarantined: %s" % d.events)
        # cleared, it goes back into its place in the order
        mark = d.mark()
        d.expect("quarantine_clear 11", "resp 0")
        formed = d.wait_event("chain_formed 7 ", since=mark)
        k3, w3 = list(chain_of(d, 7).items())[0]
        check(formed.endswith(" 10,11,12") and w3["inst"] == [10, 11, 12] and len(d.workers()) == 1,
              "the chain is whole again: %s %s" % (formed, d.workers()))
        gains(d, (10, 11, 12))
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_chain_that_dies_naming_no_culprit_is_split_and_rejoins_without_the_one_that_dies_again():
    d = daemon(conf={"suspect_window_ms": 0})
    try:
        for i in (20, 21, 22):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.expect("param_set %d gain 0.%d000" % (i, i % 10), "resp 0")
        d.expect("chain 4 20 21 22", "resp 0")
        # the declaration's own chain_formed comes on the feedback port, after the reply: it is not the rejoin's
        d.wait_event("chain_formed 4 ")
        mark = d.mark()
        # no suspect window: the death names no one, the members are split, and the verb is replayed to 21 alone
        d.expect("param_set 21 crash 1", "resp 0")
        d.wait_event("instance_quarantined 21 ", since=mark)
        formed = d.wait_event("chain_formed 4 ", since=mark)
        k, w = list(chain_of(d, 4).items())[0]
        wait_for(lambda: d.workers()[k]["state"] == "up", "the chain's worker up")
        check(formed == "chain_formed 4 %s 20,22" % k and d.workers()[k]["inst"] == [20, 22],
              "the others rejoin in order: %s %s" % (formed, d.workers()))
        _, w21 = d.holder(21)
        check(w21["place"] == "own" and w21["inst"] == [21], "the one that died again is alone: %s" % w21)
        gains(d, (20, 22))
    finally:
        d.close()


def refusal_file():
    """the path FAKE_REFUSE_CHAIN reads: the fake's worker refuses every chain line while the file exists"""
    fd, path = tempfile.mkstemp(prefix="fake-refuse-chain-")
    os.close(fd)
    return path


def each_alone(d, ids):
    for i in ids:
        k, w = d.wait_up(i)
        check(w["place"] == "own" and w["inst"] == [i], "%d runs in a worker of its own: %s" % (i, d.workers()))


@test
def a_chain_its_worker_refuses_is_answered_and_each_member_runs_alone():
    path = refusal_file()
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_REFUSE_CHAIN": path, "FAKE_LOG": log})
    try:
        for i in (40, 41):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
        d.expect("param_set 40 gain 0.2500", "resp 0")
        mark = d.mark()
        d.expect("chain 5 41 40", resp("PLACEMENT_INVALID"))
        ev = d.wait_event("chain_refused 5 ", since=mark)
        check(ev == "chain_refused 5 -902", "the event names the chain and the worker's own code: " + ev)
        check("chain_formed 5 " not in "\n".join(d.events[mark:]), "a refused chain is not said to be formed")
        check("worker_died" not in "\n".join(d.events[mark:]), "a refusal is no death: %s" % d.events[mark:])
        d.expect("chain_get 5", resp("NO_SUCH_CHAIN"))
        check(chain_of(d, 5) == {}, "no worker is left in the chain's place: %s" % d.workers())
        each_alone(d, (40, 41))
        check("refused 'chain 5 41 40'" in d.log(), "the refusal is written: %s" % d.log()[-400:])
        # the refusal is kept on the chain and the worker stays up to hand the members back: it is told to remove each of
        # them. A refusal taken for the worker's death stops it instead, and nothing is removed from it
        lines = [l.split(" ", 1) for l in open(log).read().splitlines()]
        pid = [p for p, l in lines if l == "chain 5 41 40"][0]
        check([l for p, l in lines if p == pid and l.startswith("remove ")] == ["remove 41", "remove 40"],
              "the worker that refused the chain removes its members one by one: %s" % lines)
        d.expect("param_get 40 gain", "resp 0 0.2500")
        # refused once, the members are free: a chain the worker takes forms over them
        os.unlink(path)
        mark = d.mark()
        d.expect("chain 5 41 40", "resp 0")
        d.wait_event("chain_formed 5 ", since=mark)
        check(list(chain_of(d, 5).values())[0]["inst"] == [41, 40], "formed after the refusal: %s" % d.workers())
    finally:
        d.close()
        for f in (path, log):
            if os.path.exists(f):
                os.unlink(f)


@test
def a_running_chain_its_worker_refuses_to_change_ends_and_each_member_runs_alone():
    path = refusal_file()
    os.unlink(path)
    d = daemon(env={"FAKE_REFUSE_CHAIN": path})
    try:
        for i in (42, 43, 44):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
        mark = d.mark()
        d.expect("chain 6 42 43", "resp 0")
        d.wait_event("chain_formed 6 ", since=mark)
        open(path, "w").close()
        d.expect("chain 6 42 43 44", resp("PLACEMENT_INVALID"))
        d.expect("chain_get 6", resp("NO_SUCH_CHAIN"))
        check(chain_of(d, 6) == {}, "the chain's worker is gone: %s" % d.workers())
        each_alone(d, (42, 43, 44))
        d.expect("chain_clear 6", resp("NO_SUCH_CHAIN"))
    finally:
        d.close()
        os.unlink(path)


@test
def a_chain_its_worker_refuses_later_ends_and_the_event_says_so():
    """no reply waits for the line the worker is sent after a member's remove: the tick ends the chain, the event tells"""
    path = refusal_file()
    os.unlink(path)
    d = daemon(env={"FAKE_REFUSE_CHAIN": path})
    try:
        for i in (45, 46, 47):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
        mark = d.mark()
        d.expect("chain 7 45 46 47", "resp 0")
        d.wait_event("chain_formed 7 ", since=mark)
        open(path, "w").close()
        mark = d.mark()
        d.expect("remove 47", "resp 0")
        ev = d.wait_event("chain_refused 7 ", since=mark)
        check(ev == "chain_refused 7 -902", "the controller hears of it: " + ev)
        d.expect("chain_get 7", resp("NO_SUCH_CHAIN"))
        check(chain_of(d, 7) == {}, "the chain's worker is gone: %s" % d.workers())
        each_alone(d, (45, 46))
    finally:
        d.close()
        os.unlink(path)


@test
def a_plan_whose_segment_the_worker_refuses_is_answered_and_every_member_runs_alone():
    path = refusal_file()
    p = Plugins()
    d = p.daemon(conf=dict(DOWN_CONF, pin_mode="first-use"), env={"FAKE_REFUSE_CHAIN": path})
    try:
        for n in (1, 2):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
            d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
            d.wait_up(n)
        down(d, (1, 2))
        d.expect("plan 1 1 2", resp("PLACEMENT_INVALID"))
        each_alone(d, (1, 2))
        r = d.send("plan_get 1")
        code = harness.CODE["PLACEMENT_INVALID"]
        check("1:plan-refused:%d,2:plan-refused:%d" % (code, code) in r, "plan_get says why: %s" % r)
        check(plan_of(d, 1) == {}, "no segment runs: %s" % d.workers())
        d.expect("plan_clear 1", "resp 0")
    finally:
        d.close()
        p.close()
        os.unlink(path)


@test
def chain_get_reads_a_chain_back_as_declared_and_as_it_runs():
    d = daemon()
    try:
        for i in (50, 51, 52):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
        d.expect("chain_get 8", resp("NO_SUCH_CHAIN"))
        for bad in ("chain_get", "chain_get x", "chain_get 8 9"):
            d.expect(bad, "resp -902")
        mark = d.mark()
        d.expect("chain 8 52 50 51", "resp 0")
        d.wait_event("chain_formed 8 ", since=mark)
        k = list(chain_of(d, 8))[0]
        d.expect("chain_get 8", "resp 0 %s 52,50,51 52,50,51" % k)
        # a crashed member is declared and not running
        mark = d.mark()
        d.expect("param_set 50 crash 1", "resp 0")
        d.wait_event("instance_quarantined 50 ", since=mark)
        d.wait_event("chain_formed 8 ", since=mark)
        k2 = list(chain_of(d, 8))[0]
        wait_for(lambda: d.workers()[k2]["state"] == "up", "the chain's worker up")
        d.expect("chain_get 8", "resp 0 %s 52,50,51 52,51" % k2)
        d.expect("chain_clear 8", "resp 0")
        d.expect("chain_get 8", resp("NO_SUCH_CHAIN"))
    finally:
        d.close()


@test
def a_joiner_whose_worker_dies_saving_its_state_is_quarantined_and_does_not_join_the_chain():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    flag = harness.scratch_path("plugin-hostd-save-crash.")
    d = daemon(env={"FAKE_LOG": log, "FAKE_SAVE_CRASH_FILE": flag})
    try:
        d.expect("add clap:fake#m2 2", "resp 2")
        d.expect("add clap:fake#m3 3", "resp 3")
        d.expect("add clap:fake#m1 1 pool:p", "resp 1")
        mark = d.mark()
        d.expect("chain 9 2 3", "resp 0")
        d.wait_event("chain_formed 9 ", since=mark)
        k, w = list(chain_of(d, 9).items())[0]
        # the joiner's worker dies in the checkpoint that evicting it takes
        with open(flag, "w") as f:
            f.write("1")
        mark = d.mark()
        d.expect("chain 9 2 3 1", "resp 0")
        os.unlink(flag)
        d.wait_event("instance_quarantined 1 ", since=mark)
        check(not any(c.startswith("add ") and c.endswith(" 1") for c in sent_to(log, w["pid"])),
              "the quarantined joiner was not added to the chain's worker: %s" % sent_to(log, w["pid"]))
        check(chain_of(d, 9)[k]["inst"] == [2, 3], "the chain's worker holds the others only: %s" % d.workers())
        d.expect("chain_get 9", "resp 0 %s 2,3,1 2,3" % k)
        k1, w1 = d.wait_up(1)
        check(w1["inst"] == [1] and k1 != k, "the quarantined joiner runs alone: %s" % w1)
    finally:
        d.close()
        for f in (log, flag):
            if os.path.exists(f):
                os.unlink(f)


@test
def chain_form_leaves_out_a_member_whose_worker_dies_saving_its_state():
    flag = harness.scratch_path("plugin-hostd-save-crash.")
    d = daemon(env={"FAKE_SAVE_CRASH_FILE": flag})
    try:
        d.expect("add clap:fake#m1 1 pool:p", "resp 1")
        d.expect("add clap:fake#m2 2", "resp 2")
        with open(flag, "w") as f:
            f.write("1")
        mark = d.mark()
        d.expect("chain 9 1 2", "resp 0")
        os.unlink(flag)
        d.wait_event("instance_quarantined 1 ", since=mark)
        d.wait_event("chain_formed 9 ", since=mark)
        k = list(chain_of(d, 9))[0]
        check(chain_of(d, 9)[k]["inst"] == [2], "the chain's worker holds the member that is not quarantined: %s" % d.workers())
        d.expect("chain_get 9", "resp 0 %s 1,2 2" % k)
    finally:
        d.close()
        if os.path.exists(flag):
            os.unlink(flag)


@test
def chain_get_reports_no_survivor_running_while_the_chains_worker_waits_to_restart():
    d = daemon(conf={"backoff_base_ms": 3000, "backoff_max_ms": 3000})
    try:
        for i in (50, 51, 52):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
        mark = d.mark()
        d.expect("chain 8 52 50 51", "resp 0")
        d.wait_event("chain_formed 8 ", since=mark)
        k = list(chain_of(d, 8))[0]
        mark = d.mark()
        d.expect("param_set 50 crash 1", "resp 0")
        d.wait_event("worker_died %s " % k, since=mark)
        check(d.workers()[k]["state"] == "backoff", "the chain's worker waits to restart: %s" % d.workers())
        d.expect("chain_get 8", "resp 0 %s 52,50,51 -" % k)
        d.wait_event("chain_formed 8 ", since=mark)
        k2 = list(chain_of(d, 8))[0]
        wait_for(lambda: d.workers()[k2]["state"] == "up", "the chain's worker up")
        d.expect("chain_get 8", "resp 0 %s 52,50,51 52,51" % k2)
    finally:
        d.close()


@test
def a_chain_declared_again_keeps_its_running_worker_and_restarts_no_survivor():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(env={"FAKE_LOG": log})
    try:
        for i in (1, 3, 4):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.expect("param_set %d gain 0.%d000" % (i, i), "resp 0")
        d.expect("connect effect_4:out_1 system:playback_1", "resp 0")
        mark = d.mark()
        d.expect("chain 2 1 3", "resp 0")
        d.wait_event("chain_formed 2 ", since=mark)
        k, w = list(chain_of(d, 2).items())[0]
        pid, own4 = w["pid"], d.holder(4)[1]["pid"]
        # a survivor's value moved since its checkpoint: the joiner's state must not load the survivors' again
        d.expect("param_set 1 gain 0.9000", "resp 0")
        # a member joins at a position: the same worker, its add, the order, its state, its connection
        seen, mark = len(sent_to(log, pid)), d.mark()
        d.expect("chain 2 1 4 3", "resp 0")
        formed = d.wait_event("chain_formed 2 ", since=mark)
        check(chain_of(d, 2) == {k: dict(w, inst=[1, 4, 3])}, "the same worker, the new order: %s" % d.workers())
        check(formed == "chain_formed 2 %s 1,4,3" % k, "chain_formed names the same worker: " + formed)
        got = sent_to(log, pid)[seen:]
        check([c.split()[0] for c in got] == ["add", "chain", "state_load", "connect"] and got[0] == "add clap:fake#m4 4"
              and got[1] == "chain 2 1 4 3" and got[3] == "connect effect_4:out_1 system:playback_1",
              "the running worker is sent the add, the order, the joiner's state and its connection only: %s" % got)
        check(not any(x["pid"] == own4 for x in d.workers().values()), "the joiner's own worker is retired: %s" % d.workers())
        gains(d, (3, 4))
        d.expect("param_get 1 gain", "resp 0 0.9000")
        d.expect("chain_get 2", "resp 0 %s 1,4,3 1,4,3" % k)
        # a move is the order and nothing else
        seen, mark = len(sent_to(log, pid)), d.mark()
        d.expect("chain 2 3 1 4", "resp 0")
        d.wait_event("chain_formed 2 %s 3,1,4" % k, since=mark)
        check(sent_to(log, pid)[seen:] == ["chain 2 3 1 4"], "a move sends the order only: %s" % sent_to(log, pid)[seen:])
        d.expect("chain_get 2", "resp 0 %s 3,1,4 3,1,4" % k)
        # a member left out goes to a worker of its own; the chain's worker goes on
        seen, mark = len(sent_to(log, pid)), d.mark()
        d.expect("chain 2 3 4", "resp 0")
        d.wait_event("chain_formed 2 %s 3,4" % k, since=mark)
        check(sent_to(log, pid)[seen:][-2:] == ["remove 1", "chain 2 3 4"], "removed, then the order: %s" % sent_to(log, pid)[seen:])
        _, w1 = d.wait_up(1)
        check(w1["place"] == "own" and w1["inst"] == [1], "the member left out is alone: %s" % w1)
        check(chain_of(d, 2)[k]["pid"] == pid, "no survivor restarted: %s" % d.workers())
        gains(d, (3, 4))
        d.expect("param_get 1 gain", "resp 0 0.9000")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


def cmdline(pid):
    """the arguments a process was started with, from /proc"""
    with open("/proc/%d/cmdline" % pid, "rb") as f:
        return f.read().decode().split("\0")[:-1]


def pool_pin(p, n, verdict, pool):
    return pin_n(p, n, verdict) + (" pool=" + pool if pool else "")


@test
def a_worker_of_a_plugin_whose_pin_says_pool_cores_starts_with_the_thread_pool_on_and_no_other_does():
    """plugin-hostd#236: the pool is the plugin's qualification's to give. The worker of 1 (pool=cores) is started with
    --thread-pool=on; those of 2 (no word) and 3 (pool=off) with no option, and 4 (pool=cores, refused) is not started;
    worker_list says which, and a pool placement is refused for it (a chain is not, since #355: the next test)"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        d.expect(pool_pin(p, 1, "in-process", "cores"), "resp 0")
        d.expect(pool_pin(p, 2, "in-process", None), "resp 0")
        d.expect(pool_pin(p, 3, "in-process", "off"), "resp 0")
        d.expect(pool_pin(p, 4, "refused", "cores"), "resp 0")
        for n in (1, 2, 3):
            d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
        d.expect("add %s 4" % clap_n(p, 4), resp("PIN_REFUSED"))
        for n, on in ((1, True), (2, False), (3, False)):
            _, w = d.wait_up(n)
            args = cmdline(w["pid"])
            check([a for a in args if a.startswith("--thread-pool")] == (["--thread-pool=on"] if on else []),
                  "instance %d: worker started as %s" % (n, args))
            check(w["pool"] == ("on" if on else "qualified"), "instance %d: worker_list says %r" % (n, w["pool"]))
        _, w1 = d.wait_up(1)
        check(w1["place"] == "own" and w1["inst"] == [1] and w1["pool"] == "on",
              "1, added with no placement, runs alone with its pool: %s" % d.workers())
        d.expect("add %s 6 pool:p" % clap_n(p, 1), resp("PLACEMENT_INVALID"))
        os.kill(w1["pid"], signal.SIGKILL)
        back = wait_for(lambda: next((w for w in d.workers().values() if w["inst"] == [1] and w["state"] == "up" and
                                      w["pid"] != w1["pid"]), None), "instance 1 up again")
        check("--thread-pool=on" in cmdline(back["pid"]) and back["pool"] == "on",
              "a respawned worker is started with the pool again: %s" % cmdline(back["pid"]))
    finally:
        d.close()
        p.close()


def pool_arg(pid):
    """the --thread-pool options a worker was started with"""
    return [a for a in cmdline(pid) if a.startswith("--thread-pool")]


@test
def a_chain_worker_gets_the_thread_pool_when_a_member_grants_it_and_none_says_off():
    """plugin-hostd#355 (the owner's ruling of 2026-11-30): the CLAP thread pool is granted to a chain's worker too, when a
    member's pin says pool=cores, so a rack keeps the cheap chain and still uses the cores. A chain with no granting
    member stays qualified; one that also holds a member whose pin says pool=off stays qualified, since omx-clap-host's
    on serves every member that asks; a granting member that joins a running chain forms it again with the pool; the
    plan lets the granting member share a segment, whose worker has the pool; a pool:<name> placement is still refused
    for it, and a pool's worker never gets the pool."""
    p = Plugins()
    d = p.daemon(conf=dict(DOWN_CONF, pin_mode="first-use"))
    try:
        d.expect(pool_pin(p, 1, "in-process", "cores"), "resp 0")
        d.expect(pool_pin(p, 2, "in-process", None), "resp 0")
        d.expect(pool_pin(p, 3, "in-process", "off"), "resp 0")
        d.expect(pool_pin(p, 4, "in-process", None), "resp 0")
        # a chain of a granting member and a plain one: the chain's worker starts with the pool
        d.expect("add %s 1 chain:1" % clap_n(p, 1), "resp 1")
        d.expect("add %s 2 chain:1" % clap_n(p, 2), "resp 2")
        (k, w), = chain_of(d, 1).items()
        check(sorted(w["inst"]) == [1, 2], "1 and 2 share the chain's worker: %s" % d.workers())
        check(pool_arg(w["pid"]) == ["--thread-pool=on"] and w["pool"] == "on",
              "the chain's worker has the pool: %s, worker_list says %r" % (cmdline(w["pid"]), w["pool"]))
        # a chain with no granting member keeps no option
        d.expect("add %s 5 chain:2" % clap_n(p, 2), "resp 5")
        d.expect("add %s 6 chain:2" % clap_n(p, 4), "resp 6")
        (_, w2), = chain_of(d, 2).items()
        check(pool_arg(w2["pid"]) == [] and w2["pool"] == "qualified", "no member grants it: %s" % w2)
        # a granting member and one measured off: no pool for the worker that runs both
        d.expect("add %s 7 chain:3" % clap_n(p, 1), "resp 7")
        d.expect("add %s 8 chain:3" % clap_n(p, 3), "resp 8")
        (_, w3), = chain_of(d, 3).items()
        check(sorted(w3["inst"]) == [7, 8] and pool_arg(w3["pid"]) == [] and w3["pool"] == "qualified",
              "a member says pool=off: %s %s" % (w3, cmdline(w3["pid"])))
        # a granting member joins a chain whose worker runs without the pool: the chain is formed again, with it
        mark = d.mark()
        d.expect("add %s 9 chain:2" % clap_n(p, 1), "resp 9")
        d.wait_event("chain_formed 2 ", since=mark)
        back = wait_for(lambda: next((w for w in chain_of(d, 2).values() if sorted(w["inst"]) == [5, 6, 9] and
                                      w["state"] == "up"), None), "chain 2 up again with 9")
        check(pool_arg(back["pid"]) == ["--thread-pool=on"] and back["pool"] == "on",
              "chain 2 formed again with the pool: %s" % cmdline(back["pid"]))
        # the plan lets the granting member share a segment, and that segment's worker has the pool
        d.expect("add %s 11 own" % clap_n(p, 1), "resp 11")
        d.expect("add %s 12 own" % clap_n(p, 2), "resp 12")
        d.wait_up(11)
        d.wait_up(12)
        down(d, (11, 12))
        expect_plan(d, "plan 7 11 12", "resp 0 11,12")
        check("11:verdict-isolated" not in d.send("plan_get 7"), "the granting member is not left alone: %s" % d.send("plan_get 7"))
        seg = wait_for(lambda: next((w for w in plan_of(d, 7).values() if sorted(w["inst"]) == [11, 12] and w["state"] == "up"),
                                    None), "plan 7's segment up")
        check(pool_arg(seg["pid"]) == ["--thread-pool=on"] and seg["pool"] == "on", "the segment's worker has the pool: %s" % seg)
        # a pool is never granted it
        d.expect("add %s 13 pool:p" % clap_n(p, 1), resp("PLACEMENT_INVALID"))
    finally:
        d.close()
        p.close()


# ---------------------------------------------------------------- one add with a placement (#354, the owner's ruling of 2026-11-30)

def placed(reply):
    """resp <instance> <placement> <reasons> -> (instance, placement, [reason words, values kept])"""
    parts = reply.split()
    check(len(parts) == 4 and parts[0] == "resp", "a placed reply: %r" % reply)
    return int(parts[1]), parts[2], parts[3].split(",")


def place_daemon(more=None, env=None):
    """five pinned plugins of one file under first-use: 1, 4 and 5 in-process, 3 in-process and dear (62.4 % of a core at
    48 kHz, over the deadline alone), 2 isolated; 6 never given a verdict. 1 costs 24 %. A median is half its cost
    (record_for)"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use", "group_rate": 48000, "group_quantum": 128, **(more or {})}, env=env)
    for n in (1, 3, 4, 5):
        d.expect(pin_n(p, n, "in-process"), "resp 0")
    d.expect(pin_n(p, 2, "isolated"), "resp 0")
    record_for(d, "org.openmixer.fault.1", 5000)
    record_for(d, "org.openmixer.fault.3", 13000)
    return p, d


def place_of(d, inst):
    return d.holder(inst)[1]["place"]


def runs_in(d, inst, place):
    """waits until a worker of that place, up, holds the instance"""
    return wait_for(lambda: next((w for w in d.workers().values() if inst in w["inst"] and w["place"] == place and
                                  w["state"] == "up"), None), "%d up in %s" % (inst, place))


@test
def an_auto_add_answers_its_placement_and_reason_from_the_qualification_store():
    """add <uri> <instance> to <rack>, no place=: auto. An in-process plugin joins the rack's chain and says why, its
    measured cost too; an isolated one runs own, pinned and needing isolation; one with no rack runs in its binary's
    shared worker (shared-binary, #400)"""
    p, d = place_daemon()
    try:
        i, where, why = placed(d.send("add %s 1 to 5" % clap_n(p, 1)))
        check((i, where) == (1, "chain") and why[:2] == ["pinned", "qualified-shared"] and "measured-cost:0.240" in why,
              "1: %s %s" % (where, why))
        # the rack's chain auto placed runs in a packed worker (the planner design v2.1 slice (b))
        check(place_of(d, 1).startswith("pack:"), "1 runs in the rack's chain, in a packed worker: %s" % d.workers())
        i, where, why = placed(d.send("add %s 2 to 5" % clap_n(p, 2)))
        check(where == "own" and why[:2] == ["pinned", "needs-isolation"], "2: %s %s" % (where, why))
        check(place_of(d, 2) == "own", "2 runs own: %s" % d.workers())
        i, where, why = placed(d.send("add %s 4 place=auto" % clap_n(p, 4)))
        check(where.startswith("pool:bin") and "shared-binary" in why and "cost-unknown" in why, "4: %s %s" % (where, why))
        d.expect("rack_get 5", "resp 0 auto 1/auto/chain,2/auto/own")
    finally:
        d.close()
        p.close()


@test
def auto_with_no_rack_runs_the_instances_of_one_binary_in_one_worker():
    """#400: place=auto with no rack, as Zynthian adds an engine per MIDI channel. The in-process plugins of one .clap
    file, two plugin ids of it among them, run in one worker, the pool bin<key> of that file, and say shared-binary; a
    plugin whose verdict needs isolation and one with no verdict stay own, and so does a person's own. A dear one shares
    like any other: its cost never leaves it alone (#163)"""
    p, d = place_daemon()
    try:
        pools = set()
        for inst, n in ((21, 1), (22, 4), (23, 5), (24, 1), (25, 4), (27, 3)):
            i, where, why = placed(d.send("add %s %d place=auto" % (clap_n(p, n), inst)))
            check(where.startswith("pool:bin") and "shared-binary" in why and "no-rack" not in why,
                  "%d shares its binary's worker: %s %s" % (inst, where, why))
            pools.add(where)
        check(len(pools) == 1, "one pool for one file: %s" % pools)
        place = pools.pop()
        w = runs_in(d, 21, place)
        check(sorted(w["inst"]) == [21, 22, 23, 24, 25, 27], "one worker holds the six instances: %s" % d.workers())
        check(len(d.workers()) == 1, "and no other worker runs: %s" % d.workers())
        for inst, n, word in ((26, 2, "needs-isolation"), (28, 6, "not-qualified-shared")):
            i, where, why = placed(d.send("add %s %d place=auto" % (clap_n(p, n), inst)))
            check(where == "own" and word in why and "shared-binary" not in why, "%d stays alone: %s %s" % (inst, where, why))
        i, where, why = placed(d.send("add %s 29 place=own" % clap_n(p, 1)))
        check(where == "own" and why[0] == "person-choice", "a person's own stands: %s %s" % (where, why))
        check(sorted(d.holder(21)[1]["inst"]) == [21, 22, 23, 24, 25, 27], "the shared worker took none of them: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def auto_with_no_rack_keys_the_shared_worker_by_the_file_and_pool_max_opens_its_sibling():
    """#400, pins off: two names of one file (a symlink) are one binary and one worker; another file opens a pool of its
    own; past pool_max the binary's pool opens its sibling bin<key>#2"""
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-binary.")
    write(os.path.join(tmp, "a.clap"), b"one file")
    write(os.path.join(tmp, "b.clap"), b"another file")
    os.symlink(os.path.join(tmp, "a.clap"), os.path.join(tmp, "link.clap"))
    d = daemon(conf={"pool_max": 3})
    try:
        where = {}
        for inst, uri in ((0, "a.clap#one"), (1, "link.clap#two"), (2, "b.clap#one"), (3, "a.clap#one"), (4, "a.clap#two")):
            i, where[inst], why = placed(d.send("add clap:%s/%s %d place=auto" % (tmp, uri, inst)))
            check(why == ["pins-off", "shared-binary", "cost-unknown"], "%d: %s %s" % (inst, where[inst], why))
        check(where[0] == where[1] == where[3] == where[4] != where[2] and where[2].startswith("pool:bin"),
              "a.clap and its link are one pool, b.clap another: %s" % where)
        held = {w["place"]: sorted(w["inst"]) for w in d.workers().values()}
        check(held == {where[0]: [0, 1, 3], where[0] + "#2": [4], where[2]: [2]},
              "three in the binary's pool, the fourth in its sibling, b.clap alone: %s" % held)
    finally:
        d.close()
        shutil.rmtree(tmp, ignore_errors=True)


@test
def an_auto_add_over_the_deadline_runs_apart_and_is_told():
    """docs/planner.md 7(e): a rack whose predicted figure passes the deadline (60 % of the period) refuses nothing. The
    member that takes the run past it, or is past it alone, runs in a worker of its own; one after it joins the chain, and
    each reply says what the rack would take"""
    p, d = place_daemon()
    try:
        i, where, why = placed(d.send("add %s 3 to 5" % clap_n(p, 3)))
        check(where == "own" and "deadline-over:63" in why, "3, over it alone: %s %s" % (where, why))
        # the medians 0.120 and 0.312 added, and the peaks 0.120 and 0.312 by the root of their squares: 0.766
        i, where, why = placed(d.send("add %s 1 to 5" % clap_n(p, 1)))
        check(where == "chain" and "deadline-over:77" in why, "1, after it: %s %s" % (where, why))
        d.expect("add %s 11 to 6" % clap_n(p, 1), "resp 11 chain pinned,qualified-shared,measured-cost:0.240")
        i, where, why = placed(d.send("add %s 13 to 6" % clap_n(p, 3)))
        check(where == "own" and "deadline-over:77" in why, "13, which takes the run over: %s %s" % (where, why))
        for i in (1, 3, 11, 13):
            d.wait_up(i)
        d.expect("rack_get 5", "resp 0 auto 3/auto/own,1/auto/chain")
    finally:
        d.close()
        p.close()


@test
def a_scene_reloaded_over_itself_counts_each_plugin_once():
    """a controller that reloads a scene adds the new plugins before it removes the old ones: 4 racks of 6 plugins, each
    0.06 of a core, within the deadline once and past it twice. Every plugin of the reload is placed as the first one was,
    and one more that replaces nothing is counted with all of them"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use", "group_rate": 48000, "group_quantum": 128})
    try:
        for n in range(1, 8):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
            record_for(d, "org.openmixer.fault.%d" % n, 2500)
        said = {}
        for load in (0, 1):
            for rack in range(4):
                for n in range(1, 7):
                    inst = 100 * load + 10 * rack + n
                    _, where, why = placed(d.send("add %s %d to %d" % (clap_n(p, n), inst, rack)))
                    check(where == "chain" and not any(w.startswith("deadline-over") for w in why),
                          "load %d, rack %d, plugin %d: %s %s" % (load, rack, n, where, why))
                    check(said.setdefault((rack, n), (where, why)) == (where, why), "as at the first load: %s" % why)
        _, where, why = placed(d.send("add %s 200 to 0" % clap_n(p, 7)))
        check(any(w.startswith("deadline-over") for w in why), "a thirteenth, new, is counted with the twelve: %s" % why)
    finally:
        d.close()
        p.close()


@test
def a_plugin_loaded_over_itself_alone_in_its_rack_counts_once():
    """the shortest reload, a rack of one plugin: 0.36 of the period once, over the deadline twice. The new one is placed
    as the first was; the first one, still there, is not counted beside it"""
    p, d = place_daemon()
    try:
        record_for(d, "org.openmixer.fault.1", 7500)
        first = placed(d.send("add %s 1 to 5" % clap_n(p, 1)))[1:]
        check(first[0] == "chain" and "measured-cost:0.360" in first[1], "the first: %s %s" % first)
        again = placed(d.send("add %s 2 to 5" % clap_n(p, 1)))[1:]
        check(again == first, "the same, loaded over it: %s %s" % again)
    finally:
        d.close()
        p.close()


@test
def a_chain_a_person_names_over_the_deadline_is_placed_and_told():
    """the person names chain for a plugin auto would run apart for the deadline: it runs in the chain, and the reply says
    it was the person's choice, what the rack takes of the period with it and what the plugin costs"""
    p, d = place_daemon()
    try:
        d.expect("add %s 1 to 5" % clap_n(p, 1), "resp 1 chain pinned,qualified-shared,measured-cost:0.240")
        i, where, why = placed(d.send("add %s 3 to 5 place=chain" % clap_n(p, 3)))
        check(where == "chain" and why[0] == "person-choice" and "deadline-over:77" in why and "measured-cost:0.624" in why,
              "3: %s %s" % (where, why))
        check(place_of(d, 3) == place_of(d, 1) and sorted(d.holder(3)[1]["inst"]) == [1, 3], "3 joined the chain: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_chain_a_person_names_for_a_plugin_that_crashed_is_placed_and_told():
    """a plugin with a crash in its history here: auto runs it own, and a chain a person names stands; both say history"""
    p, d = estimate_daemon(history={4: "crashes_solo=1 last_crash=%d" % time.time()})
    try:
        d.expect("add %s 1 to 5" % clap_n(p, 1), "resp 1 chain pinned,qualified-shared,measured-cost:0.192")
        i, where, why = placed(d.send("add %s 4 to 5" % clap_n(p, 4)))
        check(where == "own" and "history" in why, "auto keeps it alone: %s %s" % (where, why))
        d.expect("remove 4", "resp 0")
        i, where, why = placed(d.send("add %s 4 to 5 place=chain" % clap_n(p, 4)))
        check(where == "chain" and why[0] == "person-choice" and "history" in why, "the person's chain stands: %s %s" % (where, why))
    finally:
        d.close()
        p.close()


@test
def a_siblings_cost_never_enters_the_chains_figure():
    """a source takes no signal of its rack, so it waits for no member of it: one over the deadline alone is pooled, and
    says nothing of it, and a member in series added after it is judged without it"""
    p, d = place_daemon()
    try:
        instrument_descriptor(d, p, 3)
        d.expect("add %s 1 to 5" % clap_n(p, 1), "resp 1 chain pinned,qualified-shared,measured-cost:0.240")
        i, where, why = placed(d.send("add %s 3 to 5" % clap_n(p, 3)))
        check(where == "pool:rack5" and "sibling" in why and "measured-cost:0.624" in why, "3 is pooled: %s %s" % (where, why))
        i, where, why = placed(d.send("add %s 4 to 5" % clap_n(p, 1)))
        check(where == "chain", "4, in series, is judged without 3: %s %s" % (where, why))
    finally:
        d.close()
        p.close()


@test
def the_figure_of_a_rack_counts_every_segment_and_a_member_that_runs_own():
    """the segments of a rack, and a member of it that runs own, wait for each other in the same period: a full chain
    never starts the figure again. Chains of 2 members; each 0.2448 of a core, median 0.1224"""
    p, d = place_daemon(env={"FAKE_CHAIN_MEMBERS": "2"})
    try:
        record_for(d, "org.openmixer.fault.1", 5100)
        for i in (1, 2, 3):
            _, where, why = placed(d.send("add %s %d to 5" % (clap_n(p, 1), i)))
            check(where == "chain", "%d: %s %s" % (i, where, why))
        check(d.holder(3)[1]["place"] != "" and 3 not in d.holder(1)[1]["inst"], "3 is in the rack's next segment: %s" % d.workers())
        _, where, why = placed(d.send("add %s 4 to 5" % clap_n(p, 3)))
        check(where == "own" and "deadline-over:106" in why, "4, after three of them: %s %s" % (where, why))
        # a member a person placed own stands in series too
        i, where, why = placed(d.send("add %s 6 to 6 place=own" % clap_n(p, 3)))
        check(where == "own", "6: %s %s" % (where, why))
        _, where, why = placed(d.send("add %s 7 to 6" % clap_n(p, 1)))
        check(where == "chain" and "deadline-over:77" in why, "7, with the one placed own: %s %s" % (where, why))
    finally:
        d.close()
        p.close()


@test
def a_member_placed_again_is_counted_once_in_its_racks_figure():
    """place <instance> auto of a member of the rack's chain: the rack holds it already, so its cost is not added again
    (three of 0.240 take 0.568; a fourth would take the run past the deadline)"""
    p, d = place_daemon()
    try:
        for i in (1, 2, 3):
            _, where, why = placed(d.send("add %s %d to 5" % (clap_n(p, 1), i)))
            check(where == "chain", "%d: %s %s" % (i, where, why))
        r = d.send("place 3 auto")
        check(r.startswith("resp 0 chain "), "3 stays where it is: %s" % r)
    finally:
        d.close()
        p.close()


@test
def two_chains_whose_figures_pass_the_deadline_together_never_share_a_worker():
    """a packed worker runs its chains one after another in one thread: the figures of its members and the new chain's
    head, added, stay within the deadline; past it the chain starts another packed worker, and a cheap one joins"""
    p, d = place_daemon()
    try:
        record_for(d, "org.openmixer.fault.1", 8400)       # 0.403 each: 0.807 together
        record_for(d, "org.openmixer.fault.4", 100)
        for rack, n in ((1, 1), (2, 1), (3, 4)):
            _, where, why = placed(d.send("add %s %d to %d" % (clap_n(p, n), rack, rack)))
            check(where == "chain", "rack %d: %s %s" % (rack, where, why))
            d.wait_up(rack)
        w = {rack: d.holder(rack)[1] for rack in (1, 2, 3)}
        check(all(x["place"].startswith("pack:") for x in w.values()), "every rack in a packed worker: %s" % d.workers())
        check(w[1]["pid"] != w[2]["pid"], "the two dear chains run in two workers: %s" % d.workers())
        check(w[3]["pid"] in (w[1]["pid"], w[2]["pid"]), "the cheap one shares: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_safety_conflict_is_refused_by_name_and_moves_nothing():
    """chain or pool for an isolated plugin, or for one with no verdict: resp -546 <mode> own <reason>, REFUSED placement
    <mode>: plugin requires own; no instance is made and no worker moves; own is taken"""
    p, d = place_daemon()
    try:
        d.expect("add %s 1 to 5" % clap_n(p, 1), "resp 1 chain pinned,qualified-shared,measured-cost:0.240")
        before = d.workers()
        d.expect("add %s 2 to 5 place=chain" % clap_n(p, 2), resp("PLACEMENT_REFUSED") + " chain own needs-isolation")
        d.expect("add %s 2 to 5 place=pool:fx" % clap_n(p, 2), resp("PLACEMENT_REFUSED") + " pool:fx own needs-isolation")
        d.expect("add %s 6 to 5 place=chain" % clap_n(p, 6), resp("PLACEMENT_REFUSED") + " chain own not-qualified-shared")
        check(d.workers() == before, "a refused placement moves nothing: %s" % d.workers())
        d.expect("rack_get 5", "resp 0 auto 1/auto/chain")
        i, where, why = placed(d.send("add %s 2 to 5 place=own" % clap_n(p, 2)))
        check(where == "own" and why[0] == "person-choice" and "needs-isolation" in why, "own is taken: %s %s" % (where, why))
        d.expect("add %s 7 place=chain" % clap_n(p, 1), resp("PLACEMENT_INVALID"))
        for bad in ("add %s 8 to x" % clap_n(p, 1), "add %s 8 to 5 place=everywhere" % clap_n(p, 1),
                    "add %s 8 to 5 own" % clap_n(p, 1)):
            d.expect(bad, "resp -902")
    finally:
        d.close()
        p.close()


@test
def a_plugin_the_racks_chain_cannot_hold_runs_own_and_the_reply_says_why():
    """omx-clap#299: the chain's worker refuses a member it cannot run in series (an instrument, which has no audio
    input; a plugin wider than the walk). That is no safety conflict, so the add is not lost: under place=chain and under
    auto the plugin runs own, the reply says own with chain-refused:<the worker's code>, and the chain runs on with its
    other members. Refused as the first member of an empty rack (the order line), and as a member that joins a running
    chain, at its add (chain_expect) or by the order line (a worker that does not know chain_expect)"""
    for no_expect in (False, True):
        env = {"FAKE_REFUSE_CHAIN_MEMBER": "1"}
        if no_expect:
            env["FAKE_NO_CHAIN_EXPECT"] = "1"
        d = daemon(env=env)
        try:
            i, where, why = placed(d.send("add clap:fake#synth 1 to 5"))
            check((i, where) == (1, "own") and why[-1] == "chain-refused:-902", "auto, first member: %s %s" % (where, why))
            check(place_of(d, 1) == "own", "1 runs own: %s" % d.workers())
            for n in (2, 3):
                i, where, why = placed(d.send("add clap:fake#fx%d %d to 5 place=chain" % (n, n)))
                check(where == "chain" and "chain-refused" not in ",".join(why), "%d joins the chain: %s %s" % (n, where, why))
            env_k, w = list(chain_of(d, 5).items())[0]
            check(sorted(w["inst"]) == [2, 3], "the chain holds 2 and 3: %s" % d.workers())
        finally:
            d.close()
        env = {"FAKE_REFUSE_CHAIN_MEMBER": "4"}
        if no_expect:
            env["FAKE_NO_CHAIN_EXPECT"] = "1"
        d = daemon(env=env)
        try:
            for n in (2, 3):
                placed(d.send("add clap:fake#fx%d %d to 5 place=chain" % (n, n)))
            i, where, why = placed(d.send("add clap:fake#wide 4 to 5 place=chain"))
            check((i, where) == (4, "own") and why[0] == "person-choice" and why[-1] == "chain-refused:-902",
                  "chain, a member that joins: %s %s" % (where, why))
            check(place_of(d, 4) == "own", "4 runs own: %s" % d.workers())
            _, w = list(chain_of(d, 5).items())[0]
            check(sorted(w["inst"]) == [2, 3], "the chain runs on with 2 and 3: %s" % d.workers())
            d.expect("rack_get 5", "resp 0 auto 2/chain/chain,3/chain/chain,4/chain/own")
        finally:
            d.close()


@test
def an_explicit_placement_persists_in_the_rack_and_auto_is_decided_again_at_load():
    """rack_get gives each member's request, the mode its add asked for: an explicit one as it is, auto as auto. A rack
    loaded again from it keeps the explicit placement and decides auto again: a plugin whose verdict turned isolated
    since runs own"""
    p, d = place_daemon()
    try:
        d.expect("add %s 1 to 7" % clap_n(p, 1), "resp 1 chain pinned,qualified-shared,measured-cost:0.240")
        placed(d.send("add %s 4 to 7 place=own" % clap_n(p, 4)))
        placed(d.send("add %s 5 to 7" % clap_n(p, 5)))
        saved = d.send("rack_get 7")
        check(saved == "resp 0 auto 1/auto/chain,4/own/own,5/auto/chain", "the requests persist: %s" % saved)
        # the qualification store changed: 1 is isolated now
        d.expect(pin_n(p, 1, "isolated"), "resp 0")
        # the controller loads the rack again from what it saved
        members = [m.split("/") for m in saved.split()[3].split(",")]
        for inst, _, _ in members:
            d.expect("remove %s" % inst, "resp 0")
        got = {}
        for inst, request, _ in members:
            got[int(inst)] = placed(d.send("add %s %s to 7 place=%s" % (clap_n(p, int(inst)), inst, request)))
        check(got[1][1] == "own" and "needs-isolation" in got[1][2], "auto is decided again: 1 %s" % (got[1],))
        check(got[4][1] == "own" and got[4][2][0] == "person-choice", "the explicit placement stands: 4 %s" % (got[4],))
        check(got[5][1] == "chain", "5 is in the chain again: %s" % (got[5],))
        d.expect("rack_get 7", "resp 0 auto 1/auto/own,4/own/own,5/auto/chain")
    finally:
        d.close()
        p.close()


def instrument_descriptor(d, p, n, audio_in=False, instrument=True):
    """the descriptor of the n-th plugin of the fault file, put in place as a scan writes one: a note input and a main
    audio output; with audio_in a main audio input too (an LV2 instrument may declare one, clap-core#303); with
    instrument the instrument feature and block. descriptors_source reads it as a source, a sibling of the member before
    it, by its instrument block, or by its having no main audio input (a generator)"""
    ports = [{"id": 0, "name": "notes", "kind": "note", "direction": "in"},
             {"id": 1, "name": "out", "kind": "audio", "direction": "out", "role": "main", "channels": 2}]
    if audio_in:
        ports.append({"id": 2, "name": "in", "kind": "audio", "direction": "in", "role": "main", "channels": 2})
    doc = {"plugin": {"id": "org.openmixer.fault.%d" % n, "name": "fault %d" % n,
                      "features": ["instrument"] if instrument else ["audio-effect"]}, "ports": ports}
    if instrument:
        doc["instrument"] = {"polyphonic": True}
    path = descriptor_name(os.path.join(d.tmp, "descriptors"), "org.openmixer.fault.%d" % n, "1", p.clap)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write(path, json.dumps(doc).encode())
    return path


@test
def an_auto_add_puts_a_sibling_in_the_racks_pool_never_in_its_chain():
    """the grouping planner, A (owner ruling 2026-12-08, Q1): a plugin whose descriptor says it takes no output of the
    member before it (an instrument) joins its rack's pool under auto, one client beside the chain, and says sibling;
    it is no part of the chain. A serial member still joins the chain; a person's chain stands"""
    p, d = place_daemon()
    try:
        # 4 and 5 are instruments; 4 costs 0.300 of a core
        instrument_descriptor(d, p, 4)
        instrument_descriptor(d, p, 5)
        record_for(d, "org.openmixer.fault.4", 6250)
        i, where, why = placed(d.send("add %s 1 to 5" % clap_n(p, 1)))
        check(where == "chain" and "sibling" not in why, "1, serial, joins the chain: %s %s" % (where, why))
        i, where, why = placed(d.send("add %s 4 to 5" % clap_n(p, 4)))
        check(where == "pool:rack5" and "sibling" in why and "measured-cost:0.300" in why,
              "4, an instrument, runs in the rack's pool: %s %s" % (where, why))
        i, where, why = placed(d.send("add %s 5 to 5" % clap_n(p, 5)))
        check(where == "pool:rack5" and "sibling" in why, "5 too: %s %s" % (where, why))
        w4, w5 = runs_in(d, 4, "pool:rack5"), runs_in(d, 5, "pool:rack5")
        check(w4 is w5 or w4 == w5, "4 and 5 share one pool worker: %s" % d.workers())
        check(place_of(d, 1).startswith("pack:"), "1 stays in the chain, in its packed worker: %s" % d.workers())
        d.expect("rack_get 5", "resp 0 auto 1/auto/chain,4/auto/pool:rack5,5/auto/pool:rack5")
        # a person's chain stands: a layer is a chain of siblings someone asked for
        i, where, why = placed(d.send("add %s 6 to 5 place=chain" % clap_n(p, 5)))
        check(where == "chain" and why[0] == "person-choice" and "sibling" not in why, "6: %s %s" % (where, why))
    finally:
        d.close()
        p.close()


@test
def auto_chains_of_several_racks_share_a_packed_worker_up_to_the_ceiling():
    """the planner design v2.1 slice (b), section 2.1: the chain of each rack auto placed is one client, and the chains
    of racks share a packed worker, pack:<k>, up to worker_chains_ceiling (8) of them; the ninth starts a second one.
    Each chain's worker is told its own order, one chain line per chain, and a member after a chain's head joins that
    chain's walk, never another rack's"""
    p, d = place_daemon()
    try:
        for rack in range(1, 10):
            i, where, why = placed(d.send("add %s %d to %d" % (clap_n(p, 4), rack, rack)))
            check(where == "chain", "rack %d: %s %s" % (rack, where, why))
        for rack in range(1, 10):
            d.wait_up(rack)
        packs = {k: w for k, w in d.workers().items() if w["place"].startswith("pack:")}
        check(sorted(len(w["inst"]) for w in packs.values()) == [1, 8],
              "9 racks: one packed worker of 8 chains and one of 1: %s" % d.workers())
        first = next(w for w in packs.values() if len(w["inst"]) == 8)
        check(sorted(first["inst"]) == list(range(1, 9)), "racks 1-8 in the first: %s" % d.workers())
        # a second member of rack 2 joins rack 2's chain, in the same worker, and its chain line names 2 and 12 only
        placed(d.send("add %s 12 to 2" % clap_n(p, 5)))
        d.wait_up(12)
        check(d.holder(12)[1]["pid"] == first["pid"], "12 joins rack 2's chain in its packed worker: %s" % d.workers())
        chain_lines = [c for pid, c in p.received() if pid == str(first["pid"]) and c.startswith("chain ")]
        check("chain 2 2 12" in chain_lines and "chain 1 1" in chain_lines,
              "each chain's own order to the packed worker: %s" % chain_lines)
        check(not any("12" in c.split()[2:] for c in chain_lines if not c.startswith("chain 2 ")),
              "12 is in no other rack's chain line: %s" % chain_lines)
    finally:
        d.close()
        p.close()


@test
def a_crash_in_a_packed_worker_quarantines_its_member_and_the_next_add_of_it_runs_alone():
    """the planner design v2.1 slice (b): crash attribution per worker. A member that crashes a packed worker is
    quarantined to a worker of its own; the pack's other chains come back in their packed worker, each told its own
    order; the next rack chain of that plugin runs alone (its crash history); and a packed worker still running
    another instance of that plugin takes no new chain (no chain holding it is packed with more: the blast radius)"""
    p, d = place_daemon()
    try:
        for rack, n in ((1, 1), (2, 4), (3, 4)):
            placed(d.send("add %s %d to %d" % (clap_n(p, n), rack, rack)))
            d.wait_up(rack)
        k, w = d.holder(1)
        check(w["place"].startswith("pack:") and sorted(w["inst"]) == [1, 2, 3], "three racks, one pack: %s" % d.workers())
        mark = d.mark()
        d.expect("param_set 2 crash 1", "resp 0")
        died = d.wait_event("worker_died %s " % k, since=mark)
        check(died.endswith(" 1,2,3"), "the packed worker died with all three: " + died)
        d.wait_event("instance_quarantined 2 %s" % k, since=mark)
        _, w2 = d.wait_up(2)
        check(w2["place"] == "own" and w2["inst"] == [2], "the crashed member runs alone: %s" % d.workers())
        _, w1 = d.wait_up(1)
        _, w3 = d.wait_up(3)
        check(w1["place"].startswith("pack:") and w1["pid"] == w3["pid"] and sorted(w1["inst"]) == [1, 3],
              "racks 1 and 3 run on in their packed worker: %s" % d.workers())
        chain_lines = [c for pid, c in p.received() if pid == str(w1["pid"]) and c.startswith("chain ")]
        check("chain 1 1" in chain_lines and "chain 3 3" in chain_lines and not any(c.startswith("chain 2") for c in chain_lines),
              "each chain's own order to the new process, rack 2 in none: %s" % chain_lines)
        # the plugin that crashed: its next rack chain runs alone
        placed(d.send("add %s 6 to 6" % clap_n(p, 4)))
        _, w6 = d.wait_up(6)
        check(w6["place"] == "own" and w6["inst"] == [6], "the crashed plugin's next chain runs alone: %s" % d.workers())
        # the pack still runs 3, an instance of the plugin with crash history: a new chain goes to another pack
        placed(d.send("add %s 7 to 7" % clap_n(p, 1)))
        _, w7 = d.wait_up(7)
        check(w7["place"].startswith("pack:") and w7["pid"] != w1["pid"] and w7["inst"] == [7],
              "a new chain is never packed beside a plugin with crash history: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def an_unattributed_crash_of_a_packed_worker_starts_the_pack_again_as_a_pack():
    """the planner design v2.1 slice (b), crash attribution per worker: a packed worker that dies with no culprit (a
    kill from outside, no verb in flight) starts again as the pack it was, the same chains in ONE new process, each told
    its own order, nobody quarantined, and the daemon logs why; plan_get still lists every rack. Only a second death of
    the pack within storm_window_ms with no culprit splits it, each chain to a worker of its own, so that the next death
    names its culprit"""
    p, d = place_daemon()
    try:
        for rack in (1, 2, 3):
            placed(d.send("add %s %d to %d" % (clap_n(p, 4), rack, rack)))
        for rack in (1, 2, 3):
            d.wait_up(rack)
        k, w = d.holder(1)
        check(w["place"].startswith("pack:") and sorted(w["inst"]) == [1, 2, 3], "three racks, one pack: %s" % d.workers())
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        died = d.wait_event("worker_died %s " % k, since=mark)
        check(died.endswith(" 1,2,3"), "the packed worker died with all three: " + died)
        _, w1 = d.wait_up(1)
        _, w2 = d.wait_up(2)
        _, w3 = d.wait_up(3)
        check(w1["place"] == w["place"] and w1["pid"] == w2["pid"] == w3["pid"] != w["pid"] and sorted(w1["inst"]) == [1, 2, 3],
              "the pack started again as one worker, all three in it: %s" % d.workers())
        check(len([x for x in d.workers().values() if x["state"] == "up"]) == 1, "and no other worker: %s" % d.workers())
        check(not any(e.startswith("instance_quarantined") for e in d.events[mark:]), "nobody quarantined: %s" % d.events[mark:])
        chain_lines = sorted(c for pid, c in p.received() if pid == str(w1["pid"]) and c.startswith("chain "))
        check(chain_lines == ["chain 1 1", "chain 2 2", "chain 3 3"], "each chain's own order to the new process: %s" % chain_lines)
        check(re.search(r"^plugin-hostd: %s %s died with no culprit: its members 1,2,3 start again together$" % (w["place"], k),
                        d.log(), re.M), "the daemon says why the pack is a pack again: %s" % d.log()[-600:])
        d.expect("plan_get", "resp 3 1:1:1 2:2:2 3:3:3")
        # a second death of the pack with no culprit inside the storm window: each chain to a worker of its own
        mark = d.mark()
        os.kill(w1["pid"], signal.SIGKILL)
        d.wait_event("worker_died %s " % k, since=mark)
        owns = [runs_in(d, i, "own") for i in (1, 2, 3)]
        check(len({x["pid"] for x in owns}) == 3, "the pack split, each chain alone: %s" % d.workers())
        check(re.search(r"^plugin-hostd: %s %s died again with no culprit: each of its members 1,2,3 to a worker of its own$" %
                        (w["place"], k), d.log(), re.M), "the daemon says why the pack split: %s" % d.log()[-600:])
    finally:
        d.close()
        p.close()


@test
def plan_get_lists_the_racks_auto_placed_and_answers_the_plan_of_one():
    """owner ruling 2026-12-08: plan_get with no chain is THE host-wide plan. A rack whose chain an auto add placed (a
    packed worker's included) is a chain the planner placed: a record <rack>:<planned>:<running> beside the plans, and
    plan_get <rack> answers its plan as for a plan, never -532. A rack only a person placed is the person's, not the
    planner's, and stays -532"""
    p, d = place_daemon()
    try:
        d.expect("plan_get", "resp 0")
        for rack in (1, 2, 3):
            placed(d.send("add %s %d to %d" % (clap_n(p, 1), rack, rack)))
        placed(d.send("add %s 12 to 2" % clap_n(p, 4)))
        placed(d.send("add %s 9 to 9 place=own" % clap_n(p, 1)))
        for i in (1, 2, 3, 12, 9):
            d.wait_up(i)
        check(d.holder(12)[1]["place"].startswith("pack:"), "the racks run packed: %s" % d.workers())
        d.expect("plan_get", "resp 3 1:1:1 2:2,12:2,12 3:3:3")
        r = d.send("plan_get 2")
        words = without_cores(r).split()
        check(words[2] == "2,12" and len(words) == 4, "plan_get 2 answers the rack's plan, its segments and reasons: %r" % r)
        check(r.split()[-1] == "-,-", "and its cores: %r" % r)
        d.expect("plan_get 9", "resp -532")
        d.expect("plan_get 4", "resp -532")
    finally:
        d.close()
        p.close()


def pack_of_two_racks(p, d):
    """racks 1 (instances 1 and 2) and 2 (instances 3 and 4) auto placed in one packed worker: (its key, its record).
    Plugin 1 is made cheap, so the four together stay under the deadline"""
    record_for(d, "org.openmixer.fault.1", 2500)
    for rack, inst, n in ((1, 1, 1), (1, 2, 4), (2, 3, 1), (2, 4, 4)):
        placed(d.send("add %s %d to %d" % (clap_n(p, n), inst, rack)))
        d.wait_up(inst)
    k, w = d.holder(1)
    check(w["place"].startswith("pack:") and w["inst"] == [1, 2, 3, 4], "two racks, one pack: %s" % d.workers())
    return k, w


@test
def an_order_for_one_chain_of_a_packed_worker_leaves_its_other_chains_as_they_are():
    """chain <rack> again, for a rack whose chain runs in a packed worker: the worker runs that chain in the new order,
    and goes on holding every member of its other chains, each once; a worker that dies after it brings all of them
    back, each chain in its order"""
    p, d = place_daemon()
    try:
        k, w = pack_of_two_racks(p, d)
        told = len(p.received())
        d.expect("chain 2 4 3", "resp 0")
        now = d.workers()
        check(k in now and now[k]["pid"] == w["pid"] and sorted(now[k]["inst"]) == [1, 2, 3, 4],
              "the packed worker holds the four, each once: %s" % now)
        chain_lines = [c for pid, c in p.received()[told:] if pid == str(w["pid"]) and c.startswith("chain ")]
        check("chain 2 4 3" in chain_lines and not any(c.startswith("chain 1 ") and c != "chain 1 1 2" for c in chain_lines),
              "the new order of chain 2, chain 1 in its own: %s" % chain_lines)
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        died = d.wait_event("worker_died %s " % k, since=mark)
        check(sorted(died.rsplit(" ", 1)[1].split(",")) == ["1", "2", "3", "4"], "the four died with it: " + died)
        for i in (1, 2, 3, 4):
            d.wait_up(i)
        again = d.holder(1)[1]
        check(sorted(again["inst"]) == [1, 2, 3, 4], "the four are back in one worker: %s" % d.workers())
        chain_lines = sorted(c for pid, c in p.received() if pid == str(again["pid"]) and c.startswith("chain "))
        check(chain_lines == ["chain 1 1 2", "chain 2 4 3"], "each chain in its order: %s" % chain_lines)
    finally:
        d.close()
        p.close()


@test
def a_member_taken_out_of_a_packed_chain_leaves_every_other_member_in_the_worker_once():
    """place <instance> own, for a member of the second rack of a packed worker: it goes to a worker of its own and the
    worker goes on holding the three others, each once. One held twice is still in the worker's list after its remove,
    and one held no more is lost with the next death of the worker"""
    p, d = place_daemon()
    try:
        k, w = pack_of_two_racks(p, d)
        d.ok("place 4 own")
        d.wait_up(4)
        now = d.workers()
        check(place_of(d, 4) == "own" and now[k]["inst"] == [1, 2, 3] and now[k]["pid"] == w["pid"],
              "4 runs alone, the packed worker holds 1, 2 and 3, each once: %s" % now)
        d.expect("remove 3", "resp 0")
        check(d.workers()[k]["inst"] == [1, 2], "3 is gone, 1 and 2 stay: %s" % d.workers())
        mark = d.mark()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("worker_died %s " % k, since=mark)
        for i in (1, 2):
            d.wait_up(i)
        check(d.holder(1)[1]["inst"] == [1, 2], "1 and 2 are back together: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_person_chain_runs_in_a_worker_of_its_own_never_packed():
    """a placement a person named is pinned (the planner design v2.1 section 1): place=chain keeps the rack's chain in
    its own worker, chain:<rack>, and never in a packed one"""
    p, d = place_daemon()
    try:
        placed(d.send("add %s 1 to 1" % clap_n(p, 1)))
        i, where, why = placed(d.send("add %s 2 to 2 place=chain" % clap_n(p, 1)))
        check(where == "chain" and why[0] == "person-choice", "2: %s %s" % (where, why))
        d.wait_up(2)
        check(place_of(d, 2) == "chain:2" and place_of(d, 1).startswith("pack:"),
              "the person's chain alone, the auto one packed: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def plan_cuts_its_segments_at_a_sibling():
    """plan of 1 4 5 with 4 a generator (no audio input) and 5 an instrument declaring a main audio input: three
    segments, never 1,4,5; 4 and 5 say sibling"""
    p, d = place_daemon()
    try:
        instrument_descriptor(d, p, 4, instrument=False)
        instrument_descriptor(d, p, 5, audio_in=True)
        for n in (1, 4, 5):
            d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
        expect_plan(d, "plan 9 1 4 5", "resp 0 1;4;5")
        expect_plan(d, "plan_get 9", "resp 0 1;4;5 1:no-neighbour,4:sibling,5:sibling")
    finally:
        d.close()
        p.close()


@test
def a_rack_default_placement_is_taken_by_an_add_that_names_none():
    p, d = place_daemon()
    try:
        d.expect("rack_set 8 placement=own", "resp 0")
        i, where, why = placed(d.send("add %s 1 to 8" % clap_n(p, 1)))
        check(where == "own" and why[0] == "rack-default", "1 takes the rack's own: %s %s" % (where, why))
        i, where, why = placed(d.send("add %s 4 to 8 place=chain" % clap_n(p, 4)))
        check(where == "chain" and why[0] == "person-choice", "a member's own place= overrides it: %s %s" % (where, why))
        d.expect("rack_get 8", "resp 0 own 1/own/own,4/chain/chain")
        d.expect("rack_get 9", "resp 0 auto -")
        for bad in ("rack_set 8 placement=everywhere", "rack_set 8 own", "rack_set x placement=own", "rack_get x"):
            d.expect(bad, "resp -902")
    finally:
        d.close()
        p.close()


@test
def place_moves_a_running_plugin_and_says_the_restart():
    """place <instance> <mode>: the plugin moves, its state replayed where it lands, and the reply names the placement,
    its reasons and restart; a move to where it runs already says unchanged; a mode the qualification forbids is refused
    and moves nothing"""
    p, d = place_daemon()
    try:
        d.expect("add %s 1 to 9" % clap_n(p, 1), "resp 1 chain pinned,qualified-shared,measured-cost:0.240")
        rack9 = place_of(d, 1)
        placed(d.send("add %s 4 to 9" % clap_n(p, 4)))
        placed(d.send("add %s 2 to 9" % clap_n(p, 2)))
        d.expect("param_set 4 gain 0.4000", "resp 0")
        old = d.holder(4)[1]["pid"]
        r = d.send("place 4 own").split()
        check(r[:3] == ["resp", "0", "own"] and r[3].split(",")[0] == "person-choice" and r[4] == "restart", "place 4 own: %s" % r)
        _, w4 = d.wait_up(4)
        check(w4["place"] == "own" and w4["pid"] != old, "4 runs own now: %s" % d.workers())
        d.expect("param_get 4 gain", "resp 0 0.4000")
        r = d.send("place 4 own").split()
        check(r[2] == "own" and r[4] == "unchanged", "place 4 own again: %s" % r)
        r = d.send("place 4 chain").split()
        check(r[2] == "chain" and r[4] == "restart", "place 4 chain: %s" % r)
        runs_in(d, 4, rack9)
        d.expect("param_get 4 gain", "resp 0 0.4000")
        r = d.send("place 4 pool:fx").split()
        check(r[2] == "pool:fx" and r[4] == "restart", "place 4 pool:fx: %s" % r)
        runs_in(d, 4, "pool:fx")
        d.expect("rack_get 9", "resp 0 auto 1/auto/chain,4/pool:fx/pool:fx,2/auto/own")
        before = d.workers()
        d.expect("place 2 chain", resp("PLACEMENT_REFUSED") + " chain own needs-isolation")
        check(d.workers() == before, "a refused place moves nothing: %s" % d.workers())
        d.expect("place 99 own", "resp -3")
        for bad in ("place 4 everywhere", "place x own", "place 4"):
            d.expect(bad, "resp -902")
    finally:
        d.close()
        p.close()


# ---------------------------------------------------------------- isolated for real-time faults only (#171)

OWN_CHAIN_FUNCTION = "pqdb_own_chain_of"


def reader_without(function, directory):
    """a copy of these tests' reader in the directory, its export of that name renamed: a reader older than the function"""
    name = os.environ.get("PQDB_TEST_SONAME") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "libpqdb-double.so")
    ctypes.CDLL(name)
    with open("/proc/self/maps") as maps:
        path = next(w[5] for w in map(str.split, maps) if len(w) == 6 and os.path.basename(w[5]).startswith(os.path.basename(name)))
    with open(path, "rb") as f:
        whole = f.read()
    older = os.path.join(directory, "older-reader.so")
    with open(older, "wb") as f:
        f.write(whole.replace(function.encode() + b"\0", b"x" * len(function) + b"\0"))
    check(not hasattr(ctypes.CDLL(older), function), "the older reader has no %s" % function)
    return older


def own_chain_daemon(older=False):
    """a daemon under first-use whose store holds plugins 1 to 5 of one CLAP file: 2 with a verdict that is isolated for
    real-time faults only, 5 with that verdict too and marked isolated by the history of this host class (it crashed where
    it was qualified), the others suitable. A reader
    that does not answer which verdicts are for real-time faults only (pqdb_own_chain_of is optional) judges nothing here.
    older: the daemon reads that store with a reader that lacks that function"""
    reader = os.environ.get("PQDB_TEST_SONAME")
    if reader and not hasattr(ctypes.CDLL(reader), OWN_CHAIN_FUNCTION):
        raise harness.Skip("the reader %s has no %s" % (reader, OWN_CHAIN_FUNCTION))
    p = Plugins()
    scheme, _, hexd = fake_layout().partition(":")
    records = []
    for n in range(1, 6):
        r = {"format": "clap", "uri": "org.openmixer.fault.%d" % n, "files": [("omx-fault.clap", sha(p.clap))],
             "layout": (scheme, hexd), "rating": "suitable"}
        r.update(qual_fixture.own_chain_verdict() if n in (2, 5) else {})
        r.update({"history": [(HISTORY_CLASS, [("omx-clap-host", 1, "isolated")])]} if n == 5 else {})
        records.append(r)
    store = os.path.join(p.dir, "qualification.sqlite")
    put_store(store, records)
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}
    if older:
        env["PQDB_TEST_SONAME"] = reader_without(OWN_CHAIN_FUNCTION, p.dir)
    d = p.daemon(conf={"pin_mode": "first-use", "host_class": HISTORY_CLASS}, env=env)
    return p, d


@test
def a_reader_that_lacks_a_function_is_named_in_the_log_with_what_it_costs():
    """by the time the daemon is ready, and once: with a reader that has no pqdb_own_chain_of a plugin isolated for
    real-time faults only runs alone, and nothing else said so. A reader with every function is not named"""
    for older in (True, False):
        p, d = own_chain_daemon(older)
        try:
            at_start = [line for line in d.log().splitlines() if "the qualification store's reader" in line]
            if older:
                check(len(at_start) == 1 and "has no %s:" % OWN_CHAIN_FUNCTION in at_start[0] and "runs alone" in at_start[0],
                      "one line names the function and its cost: %s" % at_start)
                where = placed(d.send("add %s 1 to 9" % clap_n(p, 1)))[1], placed(d.send("add %s 2 to 9" % clap_n(p, 2)))[1]
                check(where == ("chain", "own"), "the plugin it speaks of runs alone: %s, %s" % where)
                said = [line for line in d.log().splitlines() if OWN_CHAIN_FUNCTION in line]
                check(said == at_start, "it is said once: %s" % said)
            else:
                check(at_start == [], "a whole reader is not named: %s" % at_start)
        finally:
            d.close()
            p.close()


def in_chain(d, p, n, inst, rack):
    """adds plugin n to the rack, which must place it in its chain, and waits for its worker; that worker"""
    _, where, why = placed(d.send("add %s %d to %d" % (clap_n(p, n), inst, rack)))
    check(where == "chain" and "needs-isolation" not in why, "plugin %d joins the chain of rack %d: %s %s" % (n, rack, where, why))
    return d.wait_up(inst)[1]


@test
def a_plugin_with_real_time_faults_only_runs_in_the_worker_of_its_chain_and_no_other_chain_joins_it():
    """docs/planner.md, 2.2 rule 2b: its verdict says isolated, and it asked for memory, waited or locked inside its audio
    call and nothing else. It shares the worker of the members before and after it; that worker takes no other rack's
    chain from then on, while two racks without such a member still share one"""
    p, d = own_chain_daemon()
    try:
        in_chain(d, p, 1, 1, 5)
        in_chain(d, p, 2, 2, 5)
        w5 = in_chain(d, p, 4, 4, 5)
        check(sorted(w5["inst"]) == [1, 2, 4], "one worker holds the chain: %s" % d.workers())
        w6 = in_chain(d, p, 1, 11, 6)
        w7 = in_chain(d, p, 4, 14, 7)
        check(w6["pid"] != w5["pid"] and d.holder(2)[1]["inst"] == [1, 2, 4], "rack 6 runs beside it, not in it: %s" % d.workers())
        check(w7["pid"] == w6["pid"], "racks 6 and 7, with no such member, share a worker: %s" % d.workers())
        d.expect("rack_get 5", "resp 0 auto 1/auto/chain,2/auto/chain,4/auto/chain")
    finally:
        d.close()
        p.close()


@test
def a_chain_that_starts_with_a_plugin_of_real_time_faults_only_has_a_worker_of_its_own():
    """the head of a rack's chain is not put in the worker of another rack's, and the worker it starts is no packed one: the
    next rack's chain goes to the worker that was there"""
    p, d = own_chain_daemon()
    try:
        w6 = in_chain(d, p, 1, 11, 6)
        w5 = in_chain(d, p, 2, 2, 5)
        check(w5["pid"] != w6["pid"] and w5["inst"] == [2] and w5["place"] == "chain:5", "a worker of its own: %s" % d.workers())
        w5 = in_chain(d, p, 1, 1, 5)
        check(w5["inst"] == [2, 1], "the next member joins it: %s" % d.workers())
        w7 = in_chain(d, p, 4, 14, 7)
        check(w7["pid"] == w6["pid"] and d.holder(2)[1]["inst"] == [2, 1], "rack 7 joins rack 6's worker: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_plugin_with_real_time_faults_only_behind_a_chain_that_shares_its_worker_opens_the_next_one():
    """a running member is not moved by an add: where the rack's chain runs beside another rack's, such a plugin starts the
    rack's next chain in a worker of its own, the members after it join it there, and the shared worker keeps both chains.
    A controller that names the shared chain itself is refused"""
    p, d = own_chain_daemon()
    try:
        in_chain(d, p, 1, 1, 5)
        shared = in_chain(d, p, 1, 11, 6)
        check(sorted(shared["inst"]) == [1, 11], "racks 5 and 6 share a worker: %s" % d.workers())
        d.expect("add %s 3 chain:5" % clap_n(p, 2), resp("PLACEMENT_INVALID"))
        w = in_chain(d, p, 2, 2, 5)
        check(w["pid"] != shared["pid"] and w["inst"] == [2], "2 opens the rack's next chain: %s" % d.workers())
        w = in_chain(d, p, 4, 4, 5)
        check(w["inst"] == [2, 4], "and 4 joins it: %s" % d.workers())
        check(d.holder(1)[1]["pid"] == shared["pid"] and sorted(d.holder(1)[1]["inst"]) == [1, 11],
              "the shared worker runs on as it was: %s" % d.workers())
        d.expect("rack_get 5", "resp 0 auto 1/auto/chain,2/auto/chain,4/auto/chain")
    finally:
        d.close()
        p.close()


@test
def a_plugin_with_real_time_faults_only_that_crashed_runs_alone_and_the_others_share_again():
    """docs/planner.md, 2.2 rule 2a: a plugin that crashed runs alone, always. The chain's worker dies with the plugin named:
    it comes back in a worker of its own, the other members together in one, in their order; and the next one of it, in
    another rack, is placed own"""
    p, d = own_chain_daemon()
    try:
        in_chain(d, p, 1, 1, 5)
        in_chain(d, p, 2, 2, 5)
        in_chain(d, p, 4, 4, 5)
        for i in (1, 2, 4):
            d.expect("param_set %d gain 0.%d000" % (i, i), "resp 0")
        k, w = d.holder(2)
        check(w["inst"] == [1, 2, 4], "the chain in one worker: %s" % d.workers())
        mark = d.mark()
        d.expect("param_set 2 crash 1", "resp 0")
        died = d.wait_event("worker_died %s " % k, since=mark)
        check(died.endswith(" 1,2,4"), "the chain's worker died with all three: " + died)
        d.wait_event("instance_quarantined 2 %s" % k, since=mark)
        alone = runs_in(d, 2, "own")
        others = d.wait_up(1)[1]
        check(alone["inst"] == [2], "the one that crashed runs alone: %s" % d.workers())
        check(others["inst"] == [1, 4] and d.wait_up(4)[1]["pid"] == others["pid"], "the others share again: %s" % d.workers())
        gains(d, (1, 2, 4))
        _, where, why = placed(d.send("add %s 12 to 6" % clap_n(p, 2)))
        check(where == "own" and "needs-isolation" in why, "the next one of it is placed own: %s %s" % (where, why))
        check(d.wait_up(12)[1]["inst"] == [12], "and runs alone: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_plugin_isolated_for_more_than_real_time_faults_runs_alone():
    """a pin a person gives as isolated keeps a plugin alone, whatever the store says of it, and so does a crash the store's
    history holds beside the real-time faults"""
    p, d = own_chain_daemon()
    try:
        in_chain(d, p, 1, 1, 5)
        d.expect(pin_n(p, 2, "isolated"), "resp 0")
        d.expect(pin_n(p, 3, "isolated"), "resp 0")
        for n in (2, 3, 5):
            _, where, why = placed(d.send("add %s %d to 5" % (clap_n(p, n), n)))
            check(where == "own" and why[:2] == ["pinned", "needs-isolation"], "%d: %s %s" % (n, where, why))
            check(d.wait_up(n)[1]["inst"] == [n], "%d runs alone: %s" % (n, d.workers()))
            d.expect("add %s 9 to 5 place=chain" % clap_n(p, n), resp("PLACEMENT_REFUSED") + " chain own needs-isolation")
        check(d.holder(1)[1]["inst"] == [1], "the chain runs on without them: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_plugin_with_real_time_faults_only_shares_no_pool():
    """its own chain is the one worker it shares: with no rack, in a pool a person names and as an instrument beside its
    rack's chain, it needs isolation"""
    p, d = own_chain_daemon()
    try:
        _, where, why = placed(d.send("add %s 1 place=auto" % clap_n(p, 1)))
        check(where.startswith("pool:bin"), "a plugin that shares, with no rack, runs in its binary's pool: %s %s" % (where, why))
        _, where, why = placed(d.send("add %s 2 place=auto" % clap_n(p, 2)))
        check(where == "own" and "needs-isolation" in why, "one with real-time faults, own: %s %s" % (where, why))
        d.expect("add %s 3 place=pool:fx" % clap_n(p, 2), resp("PLACEMENT_REFUSED") + " pool:fx own needs-isolation")
        instrument_descriptor(d, p, 2)
        in_chain(d, p, 1, 11, 5)
        _, where, why = placed(d.send("add %s 12 to 5" % clap_n(p, 2)))
        check(where == "own" and "needs-isolation" in why, "a sibling of the rack's chain, own: %s %s" % (where, why))
        for i in (2, 12):
            check(d.wait_up(i)[1]["inst"] == [i], "%d runs alone: %s" % (i, d.workers()))
    finally:
        d.close()
        p.close()


@test
def a_chain_a_person_puts_together_with_real_time_faults_leaves_the_worker_it_shared():
    """place <instance> chain, for such a plugin that runs own beside a chain in a shared worker: the chain is gathered with
    it in a worker of its own, and the other rack's chain runs on where it is"""
    p, d = own_chain_daemon()
    try:
        in_chain(d, p, 1, 1, 5)
        shared = in_chain(d, p, 4, 14, 6)
        check(sorted(shared["inst"]) == [1, 14], "racks 5 and 6 share a worker: %s" % d.workers())
        _, where, why = placed(d.send("add %s 2 to 5 place=own" % clap_n(p, 2)))
        check(where == "own", "a person's own: %s %s" % (where, why))
        d.expect("param_set 1 gain 0.1000", "resp 0")
        r = d.send("place 2 chain").split()
        check(r[:3] == ["resp", "0", "chain"], "place 2 chain: %s" % r)
        w = wait_for(lambda: next((w for w in d.workers().values() if w["inst"] == [1, 2] and w["state"] == "up"), None),
                     "1 and 2 in one worker: %s" % d.workers())
        check(d.holder(14)[1]["pid"] == shared["pid"] != w["pid"] and d.holder(14)[1]["inst"] == [14],
              "rack 6 runs on in the worker it was in: %s" % d.workers())
        d.expect("param_get 1 gain", "resp 0 0.1000")
    finally:
        d.close()
        p.close()


# ---------------------------------------------------------------- pinned LV2 plugins in a shared worker (#421)

def lv2_rack(p, n, rating="suitable", decoys=2, more=(), says=None):
    """n LV2 bundles fx<k>.lv2 of their own (urn:test:fx:<k>, a binary each), and decoy bundles on the same path no add
    names; a store record of each plugin with the rating given and the keys `says` holds, and the records `more` beside
    them; the uris, and the store's path"""
    store = os.path.join(p.dir, "qualification.sqlite")
    scheme, _, hexd = fake_layout().partition(":")
    uris, records = [], []
    for k in range(1, n + decoys + 1):
        uri = "urn:test:fx:%d" % k if k <= n else "urn:test:decoy:%d" % k
        bundle = os.path.join(p.lv2_dir, ("fx%d.lv2" if k <= n else "decoy%d.lv2") % k)
        os.makedirs(bundle)
        write(os.path.join(bundle, "manifest.ttl"), (MANIFEST % uri).encode())
        write(os.path.join(bundle, "pinned.so"), ("lv2 binary %d" % k).encode())
        write(os.path.join(bundle, "pinned.ttl"), b"lv2:port [ lv2:index 0 ; lv2:symbol \"gain\" ] .")
        if k <= n:
            uris.append(uri)
            files = [(f, sha(os.path.join(bundle, f))) for f in ("manifest.ttl", "pinned.so", "pinned.ttl")]
            records.append({"format": "lv2", "uri": uri, "files": files, "layout": (scheme, hexd), "rating": rating})
            records[-1].update(says or {})
    put_store(store, records + list(more))
    return uris, store


def world_of(d, inst):
    """the bundles the world of the worker holding inst links to: the names of its LV2_PATH directory"""
    pid = d.holder(inst)[1]["pid"]
    with open("/proc/%d/environ" % pid, "rb") as f:
        env = dict(x.split(b"=", 1) for x in f.read().split(b"\0") if b"=" in x)
    path = env[b"LV2_PATH"].decode()
    return sorted(os.path.basename(os.path.realpath(os.path.join(path, e))) for e in os.listdir(path))


def maps_binary_of(pid, bundle):
    with open("/proc/%d/maps" % pid) as f:
        return any(line.rstrip().endswith(os.path.join(bundle, "pinned.so")) for line in f)


@test
def an_lv2_plugin_the_store_isolates_is_in_no_chain_whichever_verb_asks():
    """plugin-hostd#176: the chain verb refuses a member whose verdict is isolated, as it refuses a CLAP one and as add
    place=chain does; with a verdict that lets them share, the plugins of the same bundles form the chain"""
    alone = {"measured": 0, "steps": [("isolated", "isolated")]}
    for verdict, says, forms in (("isolated", alone, False), ("in-process", {}, True)):
        p = Plugins()
        try:
            uris, store = lv2_rack(p, 3, says=says)
            d = p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "omx-clap-host"},
                         env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
            try:
                for k, uri in enumerate(uris, 1):
                    d.expect("add %s %d" % (uri, k), "resp %d" % k)
                before = d.workers()
                d.expect("chain 9 1 2 3", "resp 0" if forms else resp("PLACEMENT_INVALID"))
                if forms:
                    check(sorted(d.holder(1)[1]["inst"]) == [1, 2, 3], "%s: one worker holds the chain: %s" % (verdict, d.workers()))
                else:
                    check(d.workers() == before, "%s: a refused chain moves nothing: %s" % (verdict, d.workers()))
                    d.expect("add %s 11 to 7 place=chain" % uris[0], resp("PLACEMENT_REFUSED") + " chain own needs-isolation")
            finally:
                d.close()
        finally:
            p.close()


@test
def lv2_plugins_nobody_checked_are_in_no_chain_until_the_operator_accepts_them():
    """plugin-hostd#212: a plugin with no verdict runs alone, whatever its format. The chain verb refuses LV2 plugins that
    are still held, which would load them unchecked, and those that went live alone; accepted, they form the chain"""
    p = Plugins()
    try:
        uris, store = lv2_rack(p, 2, says={"measured": 0})
        d = p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "omx-clap-host"},
                     env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store, "PLUGIN_HOSTD_TEST_HOLD_MS": "3000"})
        try:
            for k, uri in enumerate(uris, 1):
                d.expect("add %s %d" % (uri, k), "resp %d" % k)
            d.expect("chain 9 1 2", resp("PLACEMENT_INVALID"))
            check(d.workers() == {}, "held, they are loaded by no worker: %s" % d.workers())
            wait_for(lambda: len(d.workers()) == 2, "each is live in a worker of its own")
            d.expect("chain 9 1 2", resp("PLACEMENT_INVALID"))
            check(own_worker_of(d, 1) and own_worker_of(d, 2), "live, they stay alone: %s" % d.workers())
            for uri in uris:
                d.expect("pin_accept %s" % uri, "resp 0")
            d.expect("chain 9 1 2", "resp 0")
            check(sorted(d.holder(1)[1]["inst"]) == [1, 2], "accepted, they share it: %s" % d.workers())
        finally:
            d.close()
    finally:
        p.close()


@test
def pinned_lv2_plugins_share_a_chain_and_a_pool_whose_world_grows_by_each_member():
    """plugin-hostd#421: under require_pins and first-use, LV2 plugins the store rates suitable, run by omx-clap-host,
    share one worker: a rack's chain and a pool each hold all of them, the worker started once, its world the union of
    their bundles and nothing else on the path; each member's binary is the one the worker loaded. auto no longer runs
    each one own for want of a shared world"""
    p = Plugins()
    try:
        uris, store = lv2_rack(p, 3)
        d = p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "omx-clap-host"},
                     env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
        try:
            for k, uri in enumerate(uris, 1):
                i, where, why = placed(d.send("add %s %d to 5 place=chain" % (uri, k)))
                check(where == "chain" and "not-qualified-shared" not in why, "%d joins the rack's chain: %s %s" % (k, where, why))
            key, w = d.holder(1)
            check(sorted(w["inst"]) == [1, 2, 3] and w["place"] == "chain:5" and w["fmt"] == "lv2-clap",
                  "one worker holds the chain: %s" % d.workers())
            check(world_of(d, 1) == ["fx1.lv2", "fx2.lv2", "fx3.lv2"], "its world is the members' bundles: %s" % world_of(d, 1))
            for k in (1, 2, 3):
                check(maps_binary_of(w["pid"], os.path.join(p.lv2_dir, "fx%d.lv2" % k)), "the worker loaded fx%d's binary" % k)
            for k, uri in enumerate(uris, 11):
                i, where, why = placed(d.send("add %s %d place=pool:fx" % (uri, k)))
                check(where == "pool:fx", "%d joins the pool: %s %s" % (k, where, why))
            check(sorted(d.holder(11)[1]["inst"]) == [11, 12, 13], "one worker holds the pool: %s" % d.workers())
            check(world_of(d, 11) == ["fx1.lv2", "fx2.lv2", "fx3.lv2"], "the pool's world: %s" % world_of(d, 11))
            i, where, why = placed(d.send("add %s 21 to 7" % uris[0]))
            check(where != "own" and "not-qualified-shared" not in why, "auto shares it: %s %s" % (where, why))
        finally:
            d.close()
    finally:
        p.close()


@test
def auto_places_a_rack_of_clap_and_lv2_members_of_one_program_in_one_worker_as_chain_does():
    """the bench's cvp16 (comp, calf, delay, drive x4; Pi 2026-12-15): under require_pins and first-use, a rack whose
    members alternate CLAP and LV2 plugins run by one program (clap and lv2-clap, omx-clap-host) is one class to the
    planner (plan_class), and the chain verb runs it in one worker of the row that narrows its world. auto must place
    every member (never answer a refusal the controller has to work around) and use no more workers than that chain:
    the planner gate auto <= min(chain, pool) by worker count. Before the fix the first LV2 member after a CLAP head
    answered -501 (world_admit: the CLAP-row worker cannot narrow an LV2 world) and the bench re-added it own: 5 workers"""
    p = Plugins()
    try:
        uris, store = lv2_rack(p, 2, more=[store_pin(p, "suitable")])
        order = [p.clap_uri, uris[0], p.clap_uri, p.clap_uri, uris[1], p.clap_uri, p.clap_uri, uris[0]]
        d = p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "omx-clap-host"},
                     env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
        try:
            for k, uri in enumerate(order, 1):
                reply = d.send("add %s %d to 5 place=auto" % (uri, k))
                check(reply.split()[:2] == ["resp", str(k)], "auto places member %d (%s): %s" % (k, uri, reply))
                i, where, why = placed(reply)
                check(where == "chain", "member %d joins the rack's chain: %s %s" % (k, where, why))
            for k in range(1, len(order) + 1):
                d.wait_up(k)
            holders = {d.holder(k)[0] for k in range(1, len(order) + 1)}
            check(len(holders) == 1, "auto runs the rack in one worker, as the chain verb does: %s" % d.workers())
            _, w = d.holder(1)
            check(w["fmt"] == "lv2-clap" and sorted(w["inst"]) == list(range(1, len(order) + 1)),
                  "the worker is of the row that narrows its world, every member in it: %s" % w)
            check(world_of(d, 1) == ["fx1.lv2", "fx2.lv2"], "its world is the LV2 members' bundles: %s" % world_of(d, 1))
        finally:
            d.close()
    finally:
        p.close()


@test
def a_pinned_lv2_plugin_whose_worker_loads_its_world_once_still_runs_alone():
    """mod-host loads its world at its start, so a member added later would not be in it: a pinned LV2 plugin of the
    mod-host row is refused a chain and a pool by name and auto runs it own, as before #421; one with no in-process
    verdict is refused a shared worker under the adapter too"""
    p = Plugins()
    try:
        uris, store = lv2_rack(p, 2)
        d = p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "mod-host"},
                     env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
        try:
            d.expect("add %s 1 to 5 place=chain" % uris[0], resp("PLACEMENT_REFUSED") + " chain own not-qualified-shared")
            d.expect("add %s 1 place=pool:fx" % uris[0], resp("PLACEMENT_REFUSED") + " pool:fx own not-qualified-shared")
            i, where, why = placed(d.send("add %s 1 to 5" % uris[0]))
            check(where == "own" and "not-qualified-shared" in why, "auto runs it own: %s %s" % (where, why))
        finally:
            d.close()
    finally:
        p.close()
    p = Plugins()
    try:
        uris, store = lv2_rack(p, 2, rating="unsuitable")
        d = p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "omx-clap-host"},
                     env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store})
        try:
            d.expect("add %s 1 to 5 place=chain" % uris[0], resp("PLACEMENT_REFUSED") + " chain own needs-isolation")
            check(d.workers() == {}, "nothing runs: %s" % d.workers())
        finally:
            d.close()
    finally:
        p.close()


@test
def the_old_placement_words_and_verbs_are_aliases_that_log_their_deprecation():
    """own, pool:<name>, chain:<chain> and default of add, and the verbs chain and plan, answer as they did for one
    release, and each use writes deprecated: to stderr with what it is an alias of"""
    p, d = place_daemon()
    try:
        d.expect("add %s 1 own" % clap_n(p, 1), "resp 1")
        d.expect("add %s 4 chain:3" % clap_n(p, 4), "resp 4")
        d.expect("chain 3 4 1", "resp 0")
        log = d.log()
        for alias in ("add <uri> <instance> own is an alias of add <uri> <instance> place=own",
                      "add <uri> <instance> chain:<chain> is an alias of",
                      "chain <chain> <instance> ... is an alias of"):
            check(("deprecated: " + alias) in log, "the log names %r: %s" % (alias, log[-1500:]))
        check("removed in plugin-hostd-protocol 0.23.0" in log, "and the release that removes it")
    finally:
        d.close()
        p.close()


@test
def pin_set_takes_pool_after_or_before_the_verdict_once_and_only_cores_or_off():
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use"})
    try:
        base = pin_n(p, 1)
        for tail in (" pool=cores", " pool=off", " verdict=isolated pool=cores", " pool=cores verdict=isolated"):
            d.expect(base + tail, "resp 0")
        for tail in (" pool=", " pool=on", " pool=cores pool=off", " verdict=isolated verdict=refused", " pool=cores x=1"):
            d.expect(base + tail, "resp -902")
    finally:
        d.close()
        p.close()


# ---------------------------------------------------------------- plan (the grouping planner, src/planner.c)

def without_cores(reply):
    """a plan or plan_get reply less its last word, the cores, after checking that word has the shape of the segments: the
    same members in the same runs, each a core or -"""
    words = reply.split()
    check(len(words) >= 4 and words[:2] == ["resp", "0"], "a plan reply with its cores: %r" % reply)
    segs, cores = words[2], words[-1]
    check(re.sub(r"[0-9]+", "n", segs) == re.sub(r"[0-9]+|-", "n", cores), "the cores %r have the shape of the segments %r" % (cores, segs))
    return " ".join(words[:-1])


def expect_plan(d, line, want):
    r = d.send(line)
    check(without_cores(r) == want, "%s -> %r, wanted %r and the cores" % (line, r, want))
    return r.split()[-1]


def plan_of(d, plan):
    """{k: worker} of the segment workers of a plan, place chain:<plan>.<k>, by the segment's k"""
    prefix = "chain:%d." % plan
    return {int(w["place"][len(prefix):]): dict(w, name=name) for name, w in d.workers().items() if w["place"].startswith(prefix)}


def clap_n(p, n):
    """the uri of the n-th plugin of one file: five plugins in one .clap, each with a pin of its own"""
    return clap_address(p.clap, "org.openmixer.fault.%d" % n)


def pin_n(p, n, verdict=None):
    return "pin_set %s omx-fault.clap=%s %s%s" % (clap_n(p, n), sha(p.clap), fake_layout(), " verdict=" + verdict if verdict else "")


def put_cell(d, name, plugin_id, rate, quantum, median, p95, declared="-", measured="-", first="-", per="-"):
    """a cell in the qualification store of the daemon d, as the test build of the daemon reads it: the file
    <tmp>/qualification.sqlite (PLUGIN_HOSTD_TEST_QUALIFICATION_STORE of harness.Daemon), rebuilt with every cell put so far (tests/qual_fixture.py). A
    cell of the same name replaces the earlier one (as a record file of that name did), and each name is a binary of its own."""
    cells = d.__dict__.setdefault("qual_cells", {})
    cells[name] = [format(len(cells) + 1, "x") if name not in cells else cells[name][0], plugin_id, rate, quantum, median, p95,
                   declared, measured, first, per]
    store = os.path.join(d.tmp, "qualification.sqlite")
    qual_fixture.build(store + ".new", list(cells.values()))
    os.replace(store + ".new", store)


def record_for(d, plugin_id, ns_p95, rate=48000, quantum=128, name=None):
    """a qualification record as far as the daemon reads one: the cost of one grid point, its 95th percentile in ns per sample"""
    put_cell(d, name or "%s@1.0-0123456789ab.default.qualification.json" % plugin_id, plugin_id, rate, quantum, ns_p95 / 2, ns_p95)


def plan_run(conf=None, history=None):
    """five pinned plugins of one file under first-use, 3 of verdict isolated and 6 never given a verdict, and a daemon.
    history is the body of a history file the daemon finds at start: the lines of {n: "key=value ..."}, each
    for the n-th plugin and the binary its pin holds, under the test's own host class, or a string written as it is"""
    p = Plugins()
    c = {"pin_mode": "first-use"}
    if history is not None:
        path = os.path.join(p.dir, "history")
        if isinstance(history, str):
            body = history
        else:
            body = "# plugin-hostd history/1\n" + "".join(
                "history %s %s %s %s\n" % (clap_n(p, n), sha(p.clap), HISTORY_CLASS, kv) for n, kv in sorted(history.items()))
        write(path, body.encode())
        c.update({"history_file": path, "host_class": HISTORY_CLASS, "history_window_s": 3600})
    c.update(conf or {})
    d = p.daemon(conf=c)
    for n in (1, 2, 4, 5):
        d.expect(pin_n(p, n, "in-process"), "resp 0")
    d.expect(pin_n(p, 3, "isolated"), "resp 0")
    for n in range(1, 7):
        d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
    return p, d


# the planner design v2.1, slice (a): a plan is applied to members that are not running (a replay after a crash or a
# restart) and never moves a running one; what it would move is logged, and moving a running member is slice (c)
DOWN_CONF = {"backoff_base_ms": 4000, "backoff_max_ms": 4000}
# for the regroup tests: down long enough to plan, back up well before history_regroup_s, so the replan finds them running
DOWN_SHORT = {"backoff_base_ms": 1500, "backoff_max_ms": 1500}


def pids_and_places(d):
    """{member: (pid, place)} of every worker's members"""
    return {i: (w["pid"], w["place"]) for w in d.workers().values() for i in w["inst"]}


def plan_lines(d, plan, why):
    """the lines the daemon logged setting plan `plan` beside what runs, asked for by `why` (verb: the plan verb; again:
    the daemon's own replan; graph: the live graph): each
    as (segments planned, reasons, segments running)"""
    pat = re.compile(r"^plugin-hostd: plan %d %s: plans (\S+) reasons (\S+) runs (\S+), moves nothing$" % (plan, why), re.M)
    return pat.findall(d.log())


def down(d, members):
    """each member's worker killed from outside (no culprit) and left in backoff (DOWN_CONF): the members are not
    running, so a plan made now places them"""
    for pid in {d.holder(n)[1]["pid"] for n in members}:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    wait_for(lambda: all(d.holder(n)[1]["state"] == "backoff" for n in members), "the members are down: %s" % d.workers())
    # the kills are the test's, not the plugins': the history forgets them, or the planner would keep each member alone
    # (a daemon with the history off answers that it has none, and has nothing to forget)
    d.send("history_clear all")


@test
def a_plan_over_running_members_moves_no_worker_and_logs_what_it_would_move():
    """three members that run, each in a worker of its own: plan 1 1 2 3 answers its one segment and keeps it for plan_get,
    but every member stays in the worker it ran in (the same process, the same place), no chain forms, and the daemon
    logs the plan against what runs"""
    d = daemon()
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        before = pids_and_places(d)
        mark = d.mark()
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        expect_plan(d, "plan_get 1", "resp 0 1,2,3 1:cost-assumed,2:cost-assumed,3:cost-assumed")
        time.sleep(1.0)
        check(pids_and_places(d) == before, "no worker changed: %s, was %s" % (pids_and_places(d), before))
        check(not any(e.startswith("chain_formed") for e in d.events[mark:]), "no chain formed: %s" % d.events[mark:])
        check(plan_lines(d, 1, "verb") == [("1,2,3", "1:cost-assumed,2:cost-assumed,3:cost-assumed", "1;2;3")],
              "the plan and what runs are logged: %s" % d.log()[-600:])
        # planned again the same: still nothing moves, and the line says so again
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        check(pids_and_places(d) == before, "planned again, no worker changed: %s" % pids_and_places(d))
    finally:
        d.close()


@test
def plan_get_with_no_chain_answers_every_plan_beside_what_runs():
    """the host-wide plan (owner ruling 2026-12-08: plan_get with no chain, no new word): one record per plan,
    <chain>:<planned>:<running>; a plan over running members shows the move it did not make, a formed one none"""
    d = daemon(conf=DOWN_CONF)
    try:
        d.expect("plan_get", "resp 0")
        for i in (1, 2, 3, 4, 5):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        before = pids_and_places(d)
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.expect("plan_get", "resp 1 1:1,2,3:1;2;3")
        down(d, (4, 5))
        expect_plan(d, "plan 7 4 5", "resp 0 4,5")
        d.wait_event("chain_formed 7.0 ")
        d.expect("plan_get", "resp 2 1:1,2,3:1;2;3 7:4,5:4,5")
        check({i: before[i] for i in (1, 2, 3)} == {i: pids_and_places(d)[i] for i in (1, 2, 3)}, "it moved nothing: %s" % d.workers())
        d.expect("plan_get 1 2", "resp -902")
    finally:
        d.close()


@test
def a_plan_over_members_that_are_down_forms_its_segments_and_logs_nothing():
    """the same three members, each worker killed and waiting out a long backoff: they are not running, so the plan
    places them, one chain worker of place chain:1.0 holding 1, 2 and 3 in order, and its running matches the plan"""
    d = daemon(conf=DOWN_CONF)
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (1, 2, 3))
        mark = d.mark()
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 1.0 ", since=mark)
        check(places(d) == {"chain:1.0": [1, 2, 3]}, "one chain worker: %s" % d.workers())
        check(not plan_lines(d, 1, "verb"), "nothing to log: %s" % d.log()[-600:])
    finally:
        d.close()


@test
def a_plan_over_a_running_chain_and_a_member_that_is_down_moves_only_the_one_that_is_down():
    """1 and 2 run as segment 1.0 (formed while they were down); 3 runs alone and 4 is down. plan 1 1 2 3 4 with
    chains of 2 members cuts [1 2] [3 4]: segment 1.0 did not change and keeps its worker; [3 4] holds 3, which runs, so it is not
    formed and 3 stays where it runs; 4, not running, is placed alone; the log names what was not moved"""
    d = daemon(conf=DOWN_CONF, env={"FAKE_CHAIN_MEMBERS": "2"})
    try:
        for i in (1, 2, 3, 4):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (1, 2))
        expect_plan(d, "plan 1 1 2", "resp 0 1,2")
        d.wait_event("chain_formed 1.0 ")
        first = plan_of(d, 1)[0]["pid"]
        p3 = d.holder(3)[1]["pid"]
        down(d, (4,))
        expect_plan(d, "plan 1 1 2 3 4", "resp 0 1,2;3,4")
        time.sleep(1.0)
        check(plan_of(d, 1)[0]["pid"] == first, "segment 1.0 kept its worker: %s" % d.workers())
        check(d.holder(3)[1]["pid"] == p3 and d.holder(3)[1]["place"] == "own", "3 did not move: %s" % d.workers())
        check(d.holder(4)[1]["place"] == "own", "4 is placed alone: %s" % d.workers())
        check([(seg, runs) for seg, _, runs in plan_lines(d, 1, "verb")] == [("1,2;3,4", "1,2;3;4")], "the diff: %s" % d.log()[-600:])
    finally:
        d.close()


@test
def a_plan_forms_the_runs_that_may_share_and_leaves_the_member_that_may_not_in_a_worker_of_its_own():
    """A B C D E with C isolated is [A B] [C] [D E]: chain workers of place chain:1.0 and chain:1.2 (k counts the segments of
    the plan, the lone one too), and C own"""
    p, d = plan_run(conf=DOWN_CONF)
    try:
        for n in range(1, 6):
            d.expect("param_set %d gain 0.%d000" % (n, n), "resp 0")
        down(d, (1, 2, 3, 4, 5))
        mark = d.mark()
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3;4,5")
        e0 = d.wait_event("chain_formed 1.0 ", since=mark)
        e1 = d.wait_event("chain_formed 1.2 ", since=mark)
        segs = plan_of(d, 1)
        check(sorted(segs) == [0, 2] and segs[0]["inst"] == [1, 2] and segs[2]["inst"] == [4, 5], "two chain workers: %s" % d.workers())
        check(e0 == "chain_formed 1.0 %s 1,2" % segs[0]["name"] and e1 == "chain_formed 1.2 %s 4,5" % segs[2]["name"],
              "the events name the segments: %s / %s" % (e0, e1))
        _, w3 = d.wait_up(3)
        check(w3["place"] == "own" and w3["inst"] == [3], "the isolated member is alone: %s" % w3)
        gains(d, (1, 2, 3, 4, 5))
        expect_plan(d, "plan_get 1", "resp 0 1,2;3;4,5 1:cost-assumed,2:cost-assumed,3:verdict-isolated,4:cost-assumed,5:cost-assumed")
        check(d.wait_event("plan_reason 1 ", since=mark) == "plan_reason 1 1:cost-assumed,2:cost-assumed,3:verdict-isolated,"
              "4:cost-assumed,5:cost-assumed", "the plan_reason event carries the reasons")
        # a member that was never given a verdict is alone as well
        expect_plan(d, "plan 2 6", "resp 0 6")
        expect_plan(d, "plan_get 2", "resp 0 6 6:no-verdict")
        d.expect("plan 3 5", resp("CHAIN_INSTANCE_BUSY"))
    finally:
        d.close()
        p.close()


@test
def a_plan_again_keeps_the_worker_of_a_segment_that_did_not_change_and_forms_the_ones_that_did():
    p, d = plan_run(conf=DOWN_CONF)
    try:
        down(d, (1, 2, 3, 4, 5))
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3;4,5")
        d.wait_event("chain_formed 1.2 ")
        for n in (1, 2, 3, 4, 5):
            d.wait_up(n)
        segs = plan_of(d, 1)
        first, second = segs[0], segs[2]
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3;4,5")
        again = plan_of(d, 1)
        check(again[0]["pid"] == first["pid"] and again[2]["pid"] == second["pid"] and again[0]["name"] == first["name"],
              "the same plan moves nothing: %s" % d.workers())
        # the plan loses its last two members: [1 2] stays where it runs, and 4 and 5, which no longer run (a plan moves
        # no member that runs), are alone
        down(d, (4, 5))
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2;3")
        now = plan_of(d, 1)
        check(sorted(now) == [0] and now[0]["pid"] == first["pid"], "the segment that did not change keeps its worker: %s" % d.workers())
        for n in (4, 5):
            _, w = d.wait_up(n)
            check(w["place"] == "own" and w["inst"] == [n], "%d is alone: %s" % (n, w))
        # 3 earns an in-process verdict: all of 1 2 3 are one segment, in a worker that is formed again
        d.expect(pin_n(p, 3, "in-process"), "resp 0")
        d.wait_up(3)
        # over members that run, the plan answers and logs, and moves nothing
        before = pids_and_places(d)
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        check(pids_and_places(d) == before, "nothing moved: %s" % d.workers())
        check(plan_lines(d, 1, "verb")[-1][::2] == ("1,2,3", "1,2;3"), "and the plan is logged: %s" % plan_lines(d, 1, "verb"))
        down(d, (1, 2, 3))
        mark = d.mark()
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 1.0 ", since=mark)
        now = plan_of(d, 1)
        check(sorted(now) == [0] and now[0]["inst"] == [1, 2, 3], "one segment of three: %s" % d.workers())
        # a segment that moves to another place in the plan keeps its worker and takes the place's name; 4, which runs
        # alone, stays where it runs
        d.expect(pin_n(p, 4, "isolated"), "resp 0")
        d.wait_up(1)
        _, was4 = d.wait_up(4)
        three = plan_of(d, 1)[0]["pid"]
        expect_plan(d, "plan 1 4 1 2 3", "resp 0 4;1,2,3")
        moved2 = plan_of(d, 1)
        check(sorted(moved2) == [1] and moved2[1]["inst"] == [1, 2, 3] and moved2[1]["pid"] == three,
              "the segment of 1 2 3 is the plan's second now, the same worker named for it: %s" % d.workers())
        _, w4 = d.wait_up(4)
        check(w4["place"] == "own" and w4["inst"] == [4] and w4["pid"] == was4["pid"], "and 4 is alone, as it ran: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_plan_that_keeps_a_segment_in_another_place_renames_its_worker_and_restarts_nothing():
    p, d = plan_run(conf=DOWN_CONF)
    try:
        d.expect(pin_n(p, 1, "isolated"), "resp 0")
        down(d, (2, 3, 4, 5))
        expect_plan(d, "plan 1 2 3 4 5", "resp 0 2;3;4,5")
        d.wait_event("chain_formed 1.2 ")
        was = plan_of(d, 1)[2]
        check(was["inst"] == [4, 5], "4 5 is the plan's third segment: %s" % d.workers())
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1;2;3;4,5")
        now = plan_of(d, 1)
        check(sorted(now) == [3] and now[3]["pid"] == was["pid"] and now[3]["inst"] == [4, 5],
              "the same worker, named for the place it stands in now: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def a_plan_is_refused_for_what_chain_refuses_and_moves_nothing():
    d = daemon(conf=DOWN_CONF)
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
        before = d.workers()
        d.expect("plan 1 1 2 77", resp("CHAIN_UNKNOWN_INSTANCE"))
        d.expect("plan 1 1 2 1", resp("CHAIN_DUPLICATE"))
        for bad in ("plan 1", "plan x 1 2", "plan 1 1 two", "plan -1 1 2", "plan_get x", "plan_clear", "plan_clear x"):
            d.expect(bad, "resp -902")
        d.expect("plan_get 1", resp("NO_SUCH_PLAN"))
        d.expect("plan_clear 1", resp("NO_SUCH_PLAN"))
        check(d.workers() == before, "a refused plan moves nothing: %s" % d.workers())
        # a member of a chain, or of another chain's plan, is not the plan's to place
        d.expect("chain 9 1 2", "resp 0")
        d.expect("plan 1 2 3", resp("CHAIN_INSTANCE_BUSY"))
        d.expect("chain_clear 9", "resp 0")
        d.wait_up(2)
        d.wait_up(3)
        down(d, (2, 3))
        expect_plan(d, "plan 1 2 3", "resp 0 2,3")
        d.expect("plan 2 3", resp("CHAIN_INSTANCE_BUSY"))
        d.expect("chain 9 3 1", resp("CHAIN_INSTANCE_BUSY"))
        # a plan and a chain of one number are two things
        d.expect("chain 1 1", "resp 0")
        d.expect("chain_get 1", "resp 0 " + [k for k, w in d.workers().items() if w["place"] == "chain:1"][0] + " 1 1")
        expect_plan(d, "plan_get 1", "resp 0 2,3 2:cost-assumed,3:cost-assumed")
    finally:
        d.close()


@test
def plan_clear_gives_every_member_a_worker_of_its_own_and_forgets_the_plan():
    d = daemon(conf=DOWN_CONF)
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.expect("param_set %d gain 0.%d000" % (i, i), "resp 0")
            d.wait_up(i)
        down(d, (1, 2, 3))
        mark = d.mark()
        expect_plan(d, "plan 4 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 4.0 ", since=mark)
        check(plan_of(d, 4)[0]["inst"] == [1, 2, 3], "one worker: %s" % d.workers())
        d.expect("plan_clear 4", "resp 0")
        for i in (1, 2, 3):
            _, w = d.wait_up(i)
            check(w["place"] == "own" and w["inst"] == [i], "plan_clear gives %d a worker of its own: %s" % (i, w))
        check(plan_of(d, 4) == {}, "the segment worker is gone: %s" % d.workers())
        gains(d, (1, 2, 3))
        d.expect("plan_get 4", resp("NO_SUCH_PLAN"))
        d.expect("plan_clear 4", resp("NO_SUCH_PLAN"))
        d.expect("chain 4 1 2", "resp 0")
    finally:
        d.close()


@test
def a_member_that_is_removed_leaves_its_segment_and_the_worker_is_told_the_order_without_it():
    log = harness.scratch_path("plugin-hostd-fake-log.")
    d = daemon(conf=DOWN_CONF, env={"FAKE_LOG": log})
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (1, 2, 3))
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 1.0 ")
        w = plan_of(d, 1)[0]
        d.expect("remove 2", "resp 0")
        check(plan_of(d, 1)[0]["inst"] == [1, 3], "the segment goes on without it: %s" % d.workers())
        check(sent_to(log, w["pid"])[-1] == "chain 1 1 3", "the worker is told: %s" % sent_to(log, w["pid"])[-3:])
        d.expect("remove 1", "resp 0")
        d.expect("remove 3", "resp 0")
        check(plan_of(d, 1) == {}, "no segment is left: %s" % d.workers())
        d.expect("plan_clear 1", "resp 0")
    finally:
        d.close()
        if os.path.exists(log):
            os.unlink(log)


@test
def a_segment_whose_worker_is_killed_from_outside_is_split_into_own_workers_and_its_plan_is_still_read_back():
    """a kill from outside names no culprit: each member starts again in a worker of its own (docs/guide.md, plan). The
    workers are read after the death was seen: before it, worker_list still answers the segment that is dying"""
    d = daemon(conf=DOWN_CONF)
    try:
        for i in (10, 11, 12):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (10, 11, 12))
        expect_plan(d, "plan 7 10 11 12", "resp 0 10,11,12")
        d.wait_event("chain_formed 7.0 ")
        os.kill(plan_of(d, 7)[0]["pid"], signal.SIGKILL)
        wait_for(lambda: plan_of(d, 7) == {}, "the segment is split: %s" % d.workers())
        for i in (10, 11, 12):
            _, w = d.wait_up(i)
            check(w["place"] == "own" and w["inst"] == [i], "%d in a worker of its own: %s" % (i, d.workers()))
        expect_plan(d, "plan_get 7", "resp 0 10,11,12 10:cost-assumed,11:cost-assumed,12:cost-assumed")
    finally:
        d.close()


@test
def the_cost_a_qualification_record_holds_decides_who_is_told_the_deadline_and_a_missing_one_is_assumed():
    """a record's nanoseconds per sample at the planner's rate and quantum are a fraction of a core: 5000 ns at 48 kHz is
    24 %. Cost cuts no chain (#163): the member that takes the chain past the deadline says deadline-over, and the ones
    after it; one with no record counts the median of the known medians"""
    p, d = plan_run(conf={"group_rate": 48000, "group_quantum": 128})
    try:
        for n in (1, 2, 3, 4, 5):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        # medians 0.120, peaks 0.120: three of them take 0.568
        for n in (1, 2, 3):
            record_for(d, "org.openmixer.fault.%d" % n, 5000)
        record_for(d, "org.openmixer.fault.4", 12500)        # 60 %
        record_for(d, "org.openmixer.fault.5", 100, rate=96000)   # another rate: not this plan's figure
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2,3,4,5")
        expect_plan(d, "plan_get 1", "resp 0 1,2,3,4,5 4:deadline-over,5:deadline-over")
        # a record of the plugin at a lower cost, in another version, is not preferred: the larger figure stands
        record_for(d, "org.openmixer.fault.4", 100, name="org.openmixer.fault.4@0.9-fedcba987654.default.qualification.json")
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2,3,4,5")
        expect_plan(d, "plan_get 1", "resp 0 1,2,3,4,5 4:deadline-over,5:deadline-over")
        # the plugin's figure lowered, in the record that held it: 0.570 fits; 5 counts 0.120 and does not
        record_for(d, "org.openmixer.fault.4", 100)
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2,3,4,5")
        expect_plan(d, "plan_get 1", "resp 0 1,2,3,4,5 5:deadline-over")
        expect_plan(d, "plan 1 1 2 3 4", "resp 0 1,2,3,4")
        expect_plan(d, "plan_get 1", "resp 0 1,2,3,4 -")
    finally:
        d.close()
        p.close()


@test
def the_same_members_are_planned_into_the_same_segments_and_reasons_by_every_daemon_and_every_time():
    answers = []
    for _ in range(2):
        p, d = plan_run()
        try:
            run = []
            for _ in range(3):
                expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3;4,5")
                run.append(without_cores(d.send("plan_get 1")))
            answers.append(run)
        finally:
            d.close()
            p.close()
    check(len(set(answers[0] + answers[1])) == 1, "six plan_get answers, one text: %s" % answers)


# ---------------------------------------------------------------- estimate (a chain's cost from the records, nothing loaded)

def cell_for(d, plugin_id, median, measured=None, declared=0, rate=48000, quantum=128, memory=None):
    """a qualification record of one grid point with a cost median (ns per sample) and a latency: measured None leaves the
    measured frames out, so the declared frames stand; memory is {"firstInstanceKb": , "perInstanceKb": }"""
    memory = memory or {}
    put_cell(d, "%s@1.0-0123456789ab.default.qualification.json" % plugin_id, plugin_id, rate, quantum, median, median * 2, declared, "-" if measured is None else measured,
             memory.get("firstInstanceKb", "-"), memory.get("perInstanceKb", "-"))


def estimate_daemon(history=None):
    """plugins 1 and 2 of one file pinned in-process, 3 isolated, 4 in-process, none added; first-use.
    history is {n: "key=value ..."} for the n-th plugin and the binary its pin holds, on the test's host class. The records:
    1 at 48000/128 (2000 ns, 64 frames measured), 2 only at 96000/128, 3 at 48000/128 (3000 ns, 128 frames declared), 4
    none"""
    p = Plugins()
    c = {"pin_mode": "first-use"}
    if history is not None:
        path = os.path.join(p.dir, "history")
        write(path, ("# plugin-hostd history/1\n" + "".join(
            "history %s %s %s %s\n" % (clap_n(p, n), sha(p.clap), HISTORY_CLASS, kv) for n, kv in sorted(history.items()))).encode())
        c.update({"history_file": path, "host_class": HISTORY_CLASS, "history_window_s": 3600})
    d = p.daemon(conf=c)
    for n in (1, 2, 4):
        d.expect(pin_n(p, n, "in-process"), "resp 0")
    d.expect(pin_n(p, 3, "isolated"), "resp 0")
    cell_for(d, "org.openmixer.fault.1", 2000, measured=64, declared=60)
    cell_for(d, "org.openmixer.fault.2", 1000, measured=32, rate=96000)
    cell_for(d, "org.openmixer.fault.3", 3000, declared=128)
    return p, d


@test
def an_estimate_adds_up_the_latency_and_the_cpu_of_the_members_and_counts_the_workers_and_the_unknown():
    """1 2 3 at 48000/128: 64 + 128 frames; (2000 + 3000) ns per sample at 48 kHz is 24 % of a core; 1 and 2 share a
    worker, 3 is isolated and alone: two workers; 2 has no cell at 48000/128 and is named by its position, 1, with -534.
    No plugin is loaded to answer"""
    p, d = estimate_daemon()
    try:
        ref = lambda n: clap_n(p, n)
        no_cell, no_record, unknown = (harness.CODE[k] for k in ("NO_CELL", "NO_RECORD", "UNKNOWN_PLUGIN"))
        d.expect("estimate 48000 128 %s %s %s" % (ref(1), ref(2), ref(3)), "resp 0 192 24.00 - 2 1 1:%d 0 - - 3 warn no-cell" % no_cell)
        check(d.workers() == {}, "no worker was spawned to answer: %s" % d.workers())
        # one member, and two that share: one worker; 4 has no record at all
        d.expect("estimate 48000 128 %s" % ref(1), "resp 0 64 9.60 - 1 0 - 0 - - 1 warn ram-unknown")
        d.expect("estimate 48000 128 %s %s" % (ref(1), ref(4)), "resp 0 64 9.60 - 1 1 1:%d 0 - - 2 not-measured no-record" % no_record)
        # at 96000/128 2 has its cell and 1 and 3 have none
        d.expect("estimate 96000 128 %s %s %s" % (ref(1), ref(2), ref(3)), "resp 0 32 9.60 - 2 2 0:%d,2:%d 0 - - 3 not-measured no-cell" % (no_cell, no_cell))
        # a uri that names no plugin installed here is placed nowhere: 3 alone is one worker
        d.expect("estimate 48000 128 urn:plugin-hostd:test:nosuch %s clap:/nonexistent/x.clap#org.example.x" % ref(3),
                 "resp 0 128 14.40 - 1 2 0:%d,2:%d 0 - - 3 refuse unknown-plugin" % (unknown, unknown))
        # the same plugin twice is two members
        d.expect("estimate 48000 128 %s %s" % (ref(1), ref(1)), "resp 0 128 19.20 - 1 0 - 0 - - 2 warn ram-unknown")
        for bad in ("estimate", "estimate 48000 128", "estimate 0 128 %s" % ref(1), "estimate 48000 -1 %s" % ref(1),
                    "estimate x 128 %s" % ref(1)):
            d.expect(bad, "resp -902")
        check(d.workers() == {}, "still no worker: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def an_estimate_adds_up_the_ram_of_the_members_only_when_every_one_has_a_figure():
    """the RAM is the history's pss_mb_solo of each member, in bytes: 10 + 20 + 5 MiB; a member without one makes it -"""
    p, d = estimate_daemon(history={1: "windows_solo=6 pss_mb_solo=10", 2: "windows_solo=6 pss_mb_solo=20",
                                    3: "windows_solo=6 pss_mb_solo=5"})
    try:
        ref = lambda n: clap_n(p, n)
        d.expect("estimate 48000 128 %s %s %s" % (ref(1), ref(2), ref(3)),
                 "resp 0 192 24.00 %d 2 1 1:%d 0 - - 3 warn no-cell" % (35 * 1024 * 1024, harness.CODE["NO_CELL"]))
        d.expect("estimate 48000 128 %s %s" % (ref(1), ref(4)), "resp 0 64 9.60 - 1 1 1:%d 0 - - 2 not-measured no-record" % harness.CODE["NO_RECORD"])
    finally:
        d.close()
        p.close()


@test
def an_estimate_says_what_is_held_what_the_members_add_with_what_they_share_counted_once_and_the_budget():
    """the records say: 1 holds 100 MiB alone and 10 more per instance, 3 holds 40 and 40. 1 twice in one worker is 100 +
    10; 3 is isolated, so it adds its whole figure. A member with no figure is counted and never read as 0, and with none
    known the answer is -"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use", "ram_budget_mb": 2048})
    mib = 1024 * 1024
    try:
        for n in (1, 2):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        d.expect(pin_n(p, 3, "isolated"), "resp 0")
        ref = lambda n: clap_n(p, n)
        cell_for(d, "org.openmixer.fault.1", 2000, measured=64, memory={"firstInstanceKb": 100 * 1024, "perInstanceKb": 10 * 1024})
        cell_for(d, "org.openmixer.fault.2", 2000, measured=64)
        cell_for(d, "org.openmixer.fault.3", 3000, declared=128, memory={"firstInstanceKb": 40 * 1024, "perInstanceKb": 40 * 1024})
        # the four memory words, before the verdict and its reason
        words = lambda line: d.send(line).split()[-6:-2]
        check(words("estimate 48000 128 %s" % ref(1)) == ["0", str(100 * mib), str(2048 * mib), "0"], "one instance holds all it shares")
        check(words("estimate 48000 128 %s %s" % (ref(1), ref(1))) == ["0", str(110 * mib), str(2048 * mib), "0"],
              "what two instances share is counted once")
        check(words("estimate 48000 128 %s %s" % (ref(1), ref(3))) == ["0", str(140 * mib), str(2048 * mib), "0"], "1 and 3")
        check(words("estimate 48000 128 %s %s" % (ref(1), ref(2))) == ["0", str(100 * mib), str(2048 * mib), "1"],
              "2 has no figure: counted, and not read as 0")
        check(words("estimate 48000 128 %s" % ref(2)) == ["0", "-", str(2048 * mib), "1"], "nothing known is -")
        # the same plugin running: the workers' Pss is what is held now, and an estimate moves nothing
        d.expect("add %s 1" % ref(1), "resp 1")
        used = int(words("estimate 48000 128 %s" % ref(1))[0])
        check(used > 0, "a running worker holds memory: %d" % used)
    finally:
        d.close()
        p.close()


# ---------------------------------------------------------------- the insert verdict of estimate (the host judges)

def verdict_daemon(budget_mb=120):
    """the host's insert verdict on the last uri of an estimate, the candidate (coordinator ruling, 2026-11-20): plugins
    1, 2, 4 and 5 of one file pinned in-process, 3 isolated, a memory budget of budget_mb MiB. The records: 1 at
    48000/128 (2000 ns, 64 frames, 100 MiB first and 10 per instance), 2 only at 96000/128 (1000 ns, no memory figure), 3
    at 48000/128 (3000 ns, 128 frames declared, 40 and 40 MiB), 4 none, 5 at 48000/128 (12500 ns: 60.00 percent of a core
    at 48 kHz, the ceiling itself; 10 and 10 MiB), and 5 again at 44100/128 in a record of its own (13606 ns: 60.00246
    percent, which the reply writes 60.00 and is over the ceiling)"""
    p = Plugins()
    d = p.daemon(conf={"pin_mode": "first-use", "ram_budget_mb": budget_mb})
    for n in (1, 2, 4, 5):
        d.expect(pin_n(p, n, "in-process"), "resp 0")
    d.expect(pin_n(p, 3, "isolated"), "resp 0")
    cell_for(d, "org.openmixer.fault.1", 2000, measured=64, memory={"firstInstanceKb": 100 * 1024, "perInstanceKb": 10 * 1024})
    cell_for(d, "org.openmixer.fault.2", 1000, measured=32, rate=96000)
    cell_for(d, "org.openmixer.fault.3", 3000, declared=128, memory={"firstInstanceKb": 40 * 1024, "perInstanceKb": 40 * 1024})
    cell_for(d, "org.openmixer.fault.5", 12500, measured=16, memory={"firstInstanceKb": 10 * 1024, "perInstanceKb": 10 * 1024})
    put_cell(d, "org.openmixer.fault.5@1.1-0123456789ac.default.qualification.json", "org.openmixer.fault.5", 44100, 128, 13606,
             13606 * 2, "-", 16, 10 * 1024, 10 * 1024)
    return p, d


def verdict_of(d, line):
    """the last two words of an estimate's reply: the verdict and its reason"""
    words = d.send(line).split()
    check(len(words) == 14 and words[:2] == ["resp", "0"], "%s: an estimate reply of 12 words: %s" % (line, words))
    return words[-2:]


def verdict_case(line_of, want, why):
    """one estimate through the verb, its verdict and reason held to want; line_of(ref) writes the line"""
    p, d = verdict_daemon()
    try:
        line = line_of(lambda n: clap_n(p, n))
        got = verdict_of(d, line)
        check(got == want, "%s: %s answers %s, want %s" % (why, line, got, want))
        check(d.workers() == {}, "no worker was spawned to judge: %s" % d.workers())
    finally:
        d.close()
        p.close()


@test
def the_insert_verdict_golden_reply_of_a_candidate_within_every_budget():
    """golden: 1 alone at 48000/128, budget 120 MiB: 64 frames, 9.60 percent, no history RAM, one worker, every member
    with a figure, nothing held, 100 MiB added, the budget, no memory unknown; then the host's words, recommend within"""
    mib = 1024 * 1024
    p, d = verdict_daemon()
    try:
        d.expect("estimate 48000 128 %s" % clap_n(p, 1), "resp 0 64 9.60 - 1 0 - 0 %d %d 0 recommend within" % (100 * mib, 120 * mib))
    finally:
        d.close()
        p.close()


@test
def the_insert_verdict_is_within_at_the_cpu_ceiling_itself():
    """5 alone is 12500 ns per sample at 48 kHz, 60.00 percent of one core: at the real-time admission ceiling of one core,
    not over it, and its 10 MiB are within the budget: the host recommends"""
    verdict_case(lambda ref: "estimate 48000 128 %s" % ref(5), ["recommend", "within"], "at the ceiling")


@test
def the_insert_verdict_warns_when_the_cpu_is_over_the_ceiling_of_one_core():
    """1 then 5: (2000 + 12500) ns per sample at 48 kHz is 69.60 percent of one core, over the ceiling: warn
    cpu-over-budget. With 3 as well the memory is over the budget too (150 MiB), and the CPU is the first reason"""
    verdict_case(lambda ref: "estimate 48000 128 %s %s" % (ref(1), ref(5)), ["warn", "cpu-over-budget"], "the CPU over")
    verdict_case(lambda ref: "estimate 48000 128 %s %s %s" % (ref(1), ref(3), ref(5)), ["warn", "cpu-over-budget"],
                 "the CPU and the memory over, the CPU first")


@test
def the_insert_verdict_judges_the_cpu_figure_and_not_the_word_the_reply_rounds_it_to():
    """5 alone at 44100/128 is 13606 ns per sample, 60.00246 percent of one core: over the ceiling, though the reply
    writes it 60.00, so the host warns cpu-over-budget; 5 at 48000/128 is 60.00 exactly, within"""
    p, d = verdict_daemon()
    try:
        words = d.send("estimate 44100 128 %s" % clap_n(p, 5)).split()
        check(words[3] == "60.00" and words[-2:] == ["warn", "cpu-over-budget"],
              "60.00246 percent, written 60.00, is over the ceiling: %s" % words)
        words = d.send("estimate 48000 128 %s" % clap_n(p, 5)).split()
        check(words[3] == "60.00" and words[-2:] == ["recommend", "within"], "60.00 exactly is within: %s" % words)
    finally:
        d.close()
        p.close()


@test
def the_insert_verdict_warns_when_the_memory_used_and_added_is_over_the_budget():
    """1 then 3: 100 + 40 MiB added, nothing held, over a budget of 120 MiB, the CPU 24.00 percent: warn ram-over-budget"""
    verdict_case(lambda ref: "estimate 48000 128 %s %s" % (ref(1), ref(3)), ["warn", "ram-over-budget"], "the memory over")


@test
def the_insert_verdict_warns_when_a_memory_figure_is_missing():
    """2 alone at 96000/128 has its cost and no memory figure: warn ram-unknown"""
    verdict_case(lambda ref: "estimate 96000 128 %s" % ref(2), ["warn", "ram-unknown"], "no memory figure")


@test
def the_insert_verdict_refuses_a_candidate_that_names_no_plugin_installed_here():
    """1 then a uri that names no plugin installed here: refuse unknown-plugin, whatever the rest says"""
    verdict_case(lambda ref: "estimate 48000 128 %s urn:plugin-hostd:test:nosuch" % ref(1), ["refuse", "unknown-plugin"],
                 "an unknown candidate")
    verdict_case(lambda ref: "estimate 48000 128 %s clap:/nonexistent/x.clap#org.example.x" % ref(1),
                 ["refuse", "unknown-plugin"], "a clap: candidate whose file is not there")


@test
def the_insert_verdict_is_not_measured_for_a_candidate_with_no_record():
    """1 then 4, which no qualification record names: not-measured no-record"""
    verdict_case(lambda ref: "estimate 48000 128 %s %s" % (ref(1), ref(4)), ["not-measured", "no-record"], "no record")


@test
def the_insert_verdict_is_not_measured_for_a_candidate_with_no_cell_at_the_rate():
    """1 then 2, whose records hold no point at 48000/128: not-measured no-cell"""
    verdict_case(lambda ref: "estimate 48000 128 %s %s" % (ref(1), ref(2)), ["not-measured", "no-cell"], "no cell")


@test
def the_insert_verdict_warns_with_the_code_of_another_member_that_has_no_figure():
    """the candidate 1 is measured, a member before it is not: the host warns with that member's word, ahead of the
    memory it then cannot add up (4 no-record, 2 no-cell, an uninstalled uri unknown-plugin)"""
    verdict_case(lambda ref: "estimate 48000 128 %s %s" % (ref(4), ref(1)), ["warn", "no-record"], "another member, no record")
    verdict_case(lambda ref: "estimate 48000 128 %s %s" % (ref(2), ref(1)), ["warn", "no-cell"], "another member, no cell")
    verdict_case(lambda ref: "estimate 48000 128 urn:plugin-hostd:test:nosuch %s" % ref(1), ["warn", "unknown-plugin"],
                 "another member, not installed")


# ---------------------------------------------------------------- the planner reads the history, and plans again

HISTORY_CLASS = "testarch/1-2/0-1.5GHz"
DAY = 86400


def plan_after_history(history, conf=None, records=None):
    """the plan of 1 2 3 4 5 under a history, all five pinned in-process, then the daemon's two answers"""
    p, d = plan_run(conf=conf, history=history)
    try:
        for n in range(1, 6):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        for plugin_id, ns, kw in records or []:
            record_for(d, plugin_id, ns, **kw)
        segments = d.send("plan 1 1 2 3 4 5")
        return without_cores(segments), without_cores(d.send("plan_get 1"))
    finally:
        d.close()
        p.close()


@test
def a_plugin_the_history_marks_crashed_stays_alone_for_30_days_and_says_so():
    now = int(time.time())
    seg, got = plan_after_history({3: "crashes_solo=1 last_crash=%d" % (now - 29 * DAY)})
    check(seg == "resp 0 1,2;3;4,5", "the crashed one is alone: %s" % seg)
    check(got == "resp 0 1,2;3;4,5 1:cost-assumed,2:cost-assumed,3:history-crashed,4:cost-assumed,5:cost-assumed", got)
    # a crash in a group counts the same; one 31 days old does not
    seg, got = plan_after_history({2: "crashes_grouped=2 last_crash_grouped=%d" % (now - DAY),
                                   4: "crashes_solo=3 last_crash=%d" % (now - 31 * DAY)})
    check(seg == "resp 0 1;2;3,4,5", "plugin 2 alone, plugin 4 forgiven: %s" % seg)
    check(got == "resp 0 1;2;3,4,5 1:no-neighbour,2:history-crashed,3:cost-assumed,4:cost-assumed,5:cost-assumed", got)


@test
def a_plugin_the_history_marks_as_raising_xruns_stays_alone_and_says_so():
    # 20 of 40 windows in a group with an xrun, none of 40 alone: far over the 5 point margin
    seg, got = plan_after_history({3: "windows_solo=40 windows_grouped=40 xrun_windows_grouped=20"})
    check(seg == "resp 0 1,2;3;4,5", seg)
    check(got == "resp 0 1,2;3;4,5 1:cost-assumed,2:cost-assumed,3:history-xruns,4:cost-assumed,5:cost-assumed", got)
    # too few windows, or a share that is not over the margin: it joins
    seg, got = plan_after_history({3: "windows_solo=40 windows_grouped=29 xrun_windows_grouped=29",
                                   4: "windows_solo=40 windows_grouped=40 xrun_windows_solo=20 xrun_windows_grouped=22"})
    check(seg == "resp 0 1,2,3,4,5", "29 windows are too few, 22 of 40 against 20 of 40 is no margin: %s" % seg)


@test
def a_crash_is_said_before_xruns_and_the_pin_is_said_before_both():
    now = int(time.time())
    hist = {3: "crashes_solo=1 last_crash=%d windows_solo=40 windows_grouped=40 xrun_windows_grouped=40" % now,
            2: "crashes_solo=1 last_crash=%d" % now}
    p, d = plan_run(history=hist)
    try:
        for n in (1, 3, 4, 5):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        # 2 is crashed and isolated, 3 is crashed and raises xruns
        d.expect(pin_n(p, 2, "isolated"), "resp 0")
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1;2;3;4,5")
        expect_plan(d, "plan_get 1", "resp 0 1;2;3;4,5 1:no-neighbour,2:verdict-isolated,3:history-crashed,4:cost-assumed,5:cost-assumed")
    finally:
        d.close()
        p.close()


@test
def the_solo_cost_the_history_holds_is_the_cost_when_it_is_larger_than_the_qualified_one():
    # 48 kHz: 5000 ns/sample is 24 % (its median 12 %), 12500 ns is 60 % (its median 30 %); a member of no cost counts
    # the median of the known medians
    seg, got = plan_after_history({2: "windows_solo=40 cpu_p95_solo=55.00"}, records=[("org.openmixer.fault.2", 5000, {})])
    check(seg == "resp 0 1,2,3,4,5", seg)
    # 1 and 2 take 0.12 + 0.12 and a peak of 0.43 by the history; by the record alone they and 3 would fit
    check(got == "resp 0 1,2,3,4,5 1:cost-assumed,2:deadline-over,3:deadline-over,4:deadline-over,5:deadline-over", got)
    # the record's 60 % over the history's 10 %: by the history alone nobody would pass it
    seg, got = plan_after_history({4: "windows_solo=40 cpu_p95_solo=10.00"}, records=[("org.openmixer.fault.4", 12500, {})])
    check(got == "resp 0 1,2,3,4,5 1:cost-assumed,2:cost-assumed,3:cost-assumed,4:deadline-over,5:deadline-over", got)
    # a plugin with no record: the larger of nothing and 25 percent is 25 percent, whole, and 1 counts as much
    seg, got = plan_after_history({2: "windows_solo=40 cpu_p95_solo=25.00"})
    check(got == "resp 0 1,2,3,4,5 1:cost-assumed,3:deadline-over,4:deadline-over,5:deadline-over", got)
    # a plugin that never ran alone has no solo cost, whatever cpu_p95_solo says
    seg, got = plan_after_history({2: "windows_solo=0 windows_grouped=40 cpu_p95_solo=55.00"})
    check(got == "resp 0 1,2,3,4,5 1:cost-assumed,2:cost-assumed,3:cost-assumed,4:cost-assumed,5:cost-assumed", got)


@test
def a_history_that_cannot_be_read_or_is_off_plans_as_without_one_and_says_so():
    now = int(time.time())
    line = "crashes_solo=1 last_crash=%d" % now
    want = "resp 0 1,2,3,4,5 " + ",".join("%d:history-unavailable" % n for n in range(1, 6))
    # a file of another version: blocked, so the crash in it is not read
    p, d = plan_run(history="# plugin-hostd history/2\nhistory x y z %s\n" % line)
    try:
        for n in range(1, 6):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2,3,4,5")
        expect_plan(d, "plan_get 1", want)
    finally:
        d.close()
        p.close()
    # window 0: the history is off, and so is the crash in its file
    p, d = plan_run(history={3: line}, conf={"history_window_s": 0})
    try:
        for n in range(1, 6):
            d.expect(pin_n(p, n, "in-process"), "resp 0")
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2,3,4,5")
        expect_plan(d, "plan_get 1", want)
        # a member that has a harder reason says that one
        d.expect(pin_n(p, 3, "isolated"), "resp 0")
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3;4,5")
        expect_plan(d, "plan_get 1", "resp 0 1,2;3;4,5 1:history-unavailable,2:history-unavailable,3:verdict-isolated,"
                 "4:history-unavailable,5:history-unavailable")
    finally:
        d.close()
        p.close()


def plan_of_five(conf=None, env=None):
    """a fake-host daemon with the members 1 to 5 planned"""
    c = {}
    c.update(conf or {})
    d = daemon(conf=c, env=env)
    for i in range(1, 6):
        d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
    return d


def places(d):
    """{place: [members]} of the workers, by place"""
    return {w["place"]: w["inst"] for w in d.workers().values()}


@test
def a_member_that_is_quarantined_leaves_its_plan_alone_and_the_segments_that_did_not_change_keep_their_workers():
    """the plan is made again when a member is quarantined, and plan_get tells it; the planner design v2.1, slice (a): the
    replan moves no member that runs, so the segment it would dissolve runs on as it ran, and the daemon logs the replan
    against what runs; the segment that did not change never restarts, and once the quarantine is cleared the plan is the
    first one again"""
    d = plan_of_five(DOWN_CONF, env={"FAKE_CHAIN_MEMBERS": "2"})
    try:
        down(d, (1, 2, 3, 4, 5))
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3,4;5")
        d.wait_event("chain_formed 1.1 ")
        for i in (1, 2, 3, 4, 5):
            d.wait_up(i)
        first = plan_of(d, 1)[0]["pid"]
        mark = d.mark()
        d.expect("param_set 4 crash 1", "resp 0")
        d.wait_event("instance_quarantined 4 ", since=mark)
        wait_for(lambda: d.send("plan_get 1").startswith("resp 0 1,2;3;4;5 "), "the plan again: %s" % d.send("plan_get 1"))
        expect_plan(d, "plan_get 1", "resp 0 1,2;3;4;5 1:cost-assumed,2:cost-assumed,3:group-full,4:history-crashed,5:no-neighbour")
        d.wait_event("plan_reason 1 1:cost-assumed,2:cost-assumed,3:group-full,4:history-crashed,5:no-neighbour", since=mark)
        for i in (1, 2, 3, 4, 5):
            d.wait_up(i)
        check(places(d)["chain:1.0"] == [1, 2], "the first segment runs: %s" % d.workers())
        check(plan_of(d, 1)[0]["pid"] == first, "and it is the worker it was: no restart")
        check(not any(w["place"].startswith("chain:1.") and w["place"] != "chain:1.0" for w in d.workers().values()),
              "the death split the second segment, and no worker of it is left: %s" % d.workers())
        check(sorted(w["inst"][0] for w in d.workers().values() if w["place"] == "own") == [3, 4, 5], "three alone: %s" % d.workers())
        # cleared, the daemon plans it again: the first plan, which would gather 3 and 4, which run: it is logged and
        # nothing moves (gathering running members is slice (c))
        before = pids_and_places(d)
        d.expect("quarantine_clear 4", "resp 0")
        wait_for(lambda: d.send("plan_get 1").startswith("resp 0 1,2;3,4;5 "), "the plan once more: %s" % d.send("plan_get 1"))
        wait_for(lambda: any(seg == "1,2;3,4;5" and runs == "1,2;3;4;5" for seg, _, runs in plan_lines(d, 1, "again")),
                 "the replan is logged: %s" % d.log()[-800:])
        check(pids_and_places(d) == before, "nothing moved: %s, was %s" % (pids_and_places(d), before))
        check(plan_of(d, 1)[0]["pid"] == first, "and the first segment never restarted: %s" % d.workers())
        # 2, of the segment that runs, quarantined, and every quarantine cleared at once: the plan is made again the same
        # way (4 runs alone now, and a crash alone quarantines only a member a death split)
        mark = d.mark()
        d.expect("param_set 2 crash 1", "resp 0")
        d.wait_event("instance_quarantined 2 ", since=mark)
        wait_for(lambda: "2:history-crashed" in d.send("plan_get 1"), "the plan again: %s" % d.send("plan_get 1"))
        d.expect("quarantine_clear all", "resp 0")
        wait_for(lambda: d.send("plan_get 1").startswith("resp 0 1,2;3,4;5 "), "the plan once more: %s" % d.send("plan_get 1"))
    finally:
        d.close()


def kill_chain(d, plan, k):
    """kill the worker of segment k of a plan from outside: it names no culprit, so the group is split"""
    os.kill(plan_of(d, plan)[k]["pid"], signal.SIGKILL)
    wait_for(lambda: len(plan_of(d, plan)) == 0, "the group split")
    t0 = time.monotonic()
    for i in (1, 2, 3):
        d.wait_up(i)
    return t0


@test
def a_group_split_by_a_death_with_no_culprit_is_planned_again_after_history_regroup_s_and_logged_not_moved():
    """a segment's worker killed from outside names no culprit: its members run apart, each in a worker of its own. After
    history_regroup_s of steady running the plan is made again; the planner design v2.1, slice (a): its members run, so
    the replan moves none of them (gathering a running group is the migration of slice (c)) and is logged against what
    runs, about history_regroup_s after the death and not before"""
    d = daemon(conf=dict(DOWN_SHORT, history_regroup_s=3))
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (1, 2, 3))
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 1.0 ")
        d.wait_up(1)
        mark = d.mark()
        t0 = kill_chain(d, 1, 0)
        time.sleep(1.2)
        check(not plan_lines(d, 1, "again"), "not before its time: %s" % d.log()[-600:])
        wait_for(lambda: plan_lines(d, 1, "again"), "the replan is logged: %s" % d.log()[-600:])
        late = time.monotonic() - t0
        check(late > 2.0, "about 3 s of steady running after the death: %.1f s" % late)
        check_timing(late < 8.0, "about 3 s of steady running after the death: %.1f s" % late)
        check(plan_lines(d, 1, "again")[0] == ("1,2,3", "1:cost-assumed,2:cost-assumed,3:cost-assumed", "1;2;3"),
              "the plan against what runs: %s" % plan_lines(d, 1, "again"))
        check(not plan_of(d, 1) and not any(e.startswith("chain_formed") for e in d.events[mark:]),
              "and nothing moved: %s %s" % (d.workers(), d.events[mark:]))
        expect_plan(d, "plan_get 1", "resp 0 1,2,3 1:cost-assumed,2:cost-assumed,3:cost-assumed")
    finally:
        d.close()

@test
def another_death_of_a_member_puts_the_regroup_off_by_another_history_regroup_s():
    d = daemon(conf=dict(DOWN_SHORT, history_regroup_s=3), env={"FAKE_CHAIN_MEMBERS": "2"})
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (1, 2, 3))
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2;3")
        d.wait_event("chain_formed 1.0 ")
        for i in (1, 2, 3):
            d.wait_up(i)
        os.kill(plan_of(d, 1)[0]["pid"], signal.SIGKILL)
        t0 = time.monotonic()
        wait_for(lambda: not plan_of(d, 1), "the group split")
        time.sleep(1.8)
        # the window this proof needs: the second death comes BEFORE the replan the first one scheduled (3 s after it), and
        # the check for "no replan yet" comes before the second death's own 3 s are up. A host too slow to give that window
        # cannot judge it: a TimingMiss (a warning on a loaded node, a failure on a quiet one), never a red that reads as the
        # daemon's (plugin-hostd#90: 1 of 4 red at load 22, 0 of 32 quiet)
        split = time.monotonic() - t0
        if split > 2.6:
            raise harness.TimingMiss("the split and the pause took %.1f s: the second death would come after the first replan" % split)
        # member 3 is alone and not of the split group: its death is steady running broken
        _, w3 = d.holder(3)
        os.kill(w3["pid"], signal.SIGKILL)
        t1 = time.monotonic()
        d.wait_up(3)
        back = time.monotonic() - t1
        if back > 2.4:
            raise harness.TimingMiss("3 came back %.1f s after its death: the window to see the replan put off (3 s) is gone" % back)
        time.sleep(max(0, 3.6 - (time.monotonic() - t0)))
        check(not plan_lines(d, 1, "again"), "3 s after the first death, 1.8 s after the second: no replan yet: %s" % d.log()[-600:])
        wait_for(lambda: plan_lines(d, 1, "again"), "the replan is logged: %s" % d.log()[-600:])
        late = time.monotonic() - t1
        check(late > 2.0, "3 s after the second death, not 3 s after the first: %.1f s" % late)
        check(not plan_of(d, 1), "the replan moved nothing: %s" % d.workers())
    finally:
        d.close()

@test
def history_regroup_s_zero_leaves_a_split_group_apart_and_a_plan_over_its_running_members_moves_nothing():
    d = daemon(conf=dict(DOWN_SHORT, history_regroup_s=0))
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (1, 2, 3))
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 1.0 ")
        d.wait_up(1)
        kill_chain(d, 1, 0)
        time.sleep(4.5)
        check(not plan_of(d, 1) and [w["place"] for w in d.workers().values()] == ["own", "own", "own"], "apart after longer than the timer of the other tests: %s" % d.workers())
        check(not plan_lines(d, 1, "again"), "no replan: %s" % d.log()[-600:])
        before = pids_and_places(d)
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        check(pids_and_places(d) == before, "a plan over its running members moves nothing: %s" % d.workers())
        check(plan_lines(d, 1, "verb")[-1] == ("1,2,3", "1:cost-assumed,2:cost-assumed,3:cost-assumed", "1;2;3"), "it logs: %s" % d.log()[-600:])
    finally:
        d.close()

@test
def a_plan_over_a_split_group_whose_members_are_down_gathers_it_again_in_the_segment_it_kept():
    """a segment's worker killed from outside splits its group: each member waits out its backoff in a worker of its own.
    A plan made then, before any member runs again, keeps the segment (it did not change) and gathers its members in it
    once more: a member that does not run is the plan's to place (the planner design v2.1, slice (a)); only one that runs
    outside it is left where it runs"""
    d = daemon(conf=dict(DOWN_CONF, history_regroup_s=0))
    try:
        for i in (1, 2, 3):
            d.expect("add clap:fake#m%d %d" % (i, i), "resp %d" % i)
            d.wait_up(i)
        down(d, (1, 2, 3))
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 1.0 ")
        d.wait_up(1)
        os.kill(plan_of(d, 1)[0]["pid"], signal.SIGKILL)
        wait_for(lambda: not plan_of(d, 1) and all(d.holder(n)[1]["place"] == "own" and d.holder(n)[1]["state"] == "backoff"
                                                    for n in (1, 2, 3)),
                 "the group split, each member down in a worker of its own: %s" % d.workers())
        # the kill is the test's: the history forgets it, or the planner would keep each member alone
        d.send("history_clear all")
        mark = d.mark()
        expect_plan(d, "plan 1 1 2 3", "resp 0 1,2,3")
        d.wait_event("chain_formed 1.0 ", since=mark)
        check(places(d) == {"chain:1.0": [1, 2, 3]}, "the segment it kept holds its three members again: %s" % d.workers())
    finally:
        d.close()


@test
def a_member_a_new_plan_leaves_out_goes_from_the_worker_of_its_old_segment_to_one_of_its_own():
    """1 2 | 3 4 | 5 with chains of 2 members. 5 is removed (a member gone: the daemon's own replan leaves the plan as it was), then 4
    crashes its segment's worker: 4 is the culprit, quarantined in a worker of its own, and 3 waits out the backoff in the
    worker of segment 1.1, not running. A plan over 1 2 alone keeps segment 1.0 in its worker and dissolves 1.1: 3, which
    it leaves out, leaves that worker for one of its own"""
    d = plan_of_five(DOWN_CONF, env={"FAKE_CHAIN_MEMBERS": "2"})
    try:
        down(d, (1, 2, 3, 4, 5))
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3,4;5")
        d.wait_event("chain_formed 1.1 ")
        for i in (1, 2, 3, 4, 5):
            d.wait_up(i)
        first = plan_of(d, 1)[0]["pid"]
        d.expect("remove 5", "resp 0")
        mark = d.mark()
        d.expect("param_set 4 crash 1", "resp 0")
        d.wait_event("instance_quarantined 4 ", since=mark)
        wait_for(lambda: d.holder(3)[1]["place"] == "chain:1.1" and d.holder(3)[1]["state"] == "backoff",
                 "3 waits in the worker of its segment: %s" % d.workers())
        check(d.holder(4)[1]["place"] == "own", "4, the culprit, is in a worker of its own: %s" % d.workers())
        expect_plan(d, "plan 1 1 2", "resp 0 1,2")
        check(plan_of(d, 1)[0]["pid"] == first and sorted(plan_of(d, 1)) == [0], "segment 1.0 runs on, 1.1 is gone: %s" % d.workers())
        _, w3 = d.wait_up(3)
        check(w3["place"] == "own" and w3["inst"] == [3], "3, left out, runs in a worker of its own: %s" % d.workers())
    finally:
        d.close()


@test
def a_plan_made_again_for_a_quarantine_keeps_a_segment_that_did_not_change_in_its_worker_under_its_new_place():
    """1 2 | 3 4 | 5 with chains of 2 members: 2 crashes segment 1.0's worker and is quarantined, so the plan made again cuts 1 and
    2 apart and [3 4], which did not change, is its third segment now. The daemon keeps that segment in the worker that
    runs it, restarts nothing, and the worker takes the name of its new place, chain:1.2"""
    d = plan_of_five(DOWN_CONF, env={"FAKE_CHAIN_MEMBERS": "2"})
    try:
        down(d, (1, 2, 3, 4, 5))
        expect_plan(d, "plan 1 1 2 3 4 5", "resp 0 1,2;3,4;5")
        d.wait_event("chain_formed 1.1 ")
        for i in (1, 2, 3, 4, 5):
            d.wait_up(i)
        kept = plan_of(d, 1)[1]["pid"]
        mark = d.mark()
        d.expect("param_set 2 crash 1", "resp 0")
        d.wait_event("instance_quarantined 2 ", since=mark)
        wait_for(lambda: d.send("plan_get 1").startswith("resp 0 1;2;3,4;5 "), "the plan again: %s" % d.send("plan_get 1"))
        segs = plan_of(d, 1)
        check(sorted(segs) == [2] and segs[2]["inst"] == [3, 4] and segs[2]["pid"] == kept,
              "the segment of 3 and 4 is the plan's third, in the worker it ran in, named for it: %s" % d.workers())
    finally:
        d.close()


@test
def a_clap_member_and_an_lv2_member_of_the_adapter_row_form_one_chain():
    """clap and lv2-clap are two rows of one program, both running chains in one client; lv2 (mod-host) and clap are two
    programs and stay refused. An LV2 member joining a running chain forms it again: its bundle is not in the world"""
    d, programs, log = lv2_run(lv2_worker="omx-clap-host")
    try:
        d.expect("add clap:fake#a 1", "resp 1")
        d.expect("add lv2:urn:test:b 2", "resp 2")
        mark = d.mark()
        d.expect("chain 1 1 2", "resp 0")
        d.wait_event("chain_formed 1 ", since=mark)
        k, w = list(chain_of(d, 1).items())[0]
        check(w["inst"] == [1, 2] and w["fmt"] == "lv2-clap" and len(d.workers()) == 1,
              "one worker, of the row that narrows its world: %s" % d.workers())
        check(programs.of(w["pid"])[0] == "omx-clap-host", "omx-clap-host runs it: %s" % (programs.of(w["pid"]),))
        got = sent_to(log, w["pid"])
        check(adds_of(log, w["pid"]) == ["add clap:fake#a 1", "add lv2:urn:test:b 2"] and "chain 1 1 2" in got,
              "each member's own add, then the order: %s" % got)
        d.expect("chain_get 1", "resp 0 %s 1,2 1,2" % k)
        # a CLAP member joins in place
        d.expect("add clap:fake#c 3", "resp 3")
        mark = d.mark()
        d.expect("chain 1 3 1 2", "resp 0")
        d.wait_event("chain_formed 1 %s 3,1,2" % k, since=mark)
        check(chain_of(d, 1)[k]["pid"] == w["pid"], "the CLAP joiner restarts no one: %s" % d.workers())
        # an LV2 member forms the chain again, in a world with its bundle
        d.expect("add lv2:urn:test:d 4", "resp 4")
        mark = d.mark()
        d.expect("chain 1 3 4 1 2", "resp 0")
        d.wait_event("chain_formed 1 ", since=mark)
        k2, w2 = list(chain_of(d, 1).items())[0]
        check(k2 != k and w2["inst"] == [3, 4, 1, 2], "an LV2 joiner forms the chain again: %s" % d.workers())
        # two programs are still two workers
        d.expect("lv2_worker_set urn:test:e mod-host", "resp 0")
        d.expect("add lv2:urn:test:e 5", "resp 5")
        d.expect("add clap:fake#f 6", "resp 6")
        d.expect("chain 2 6 5", resp("CHAIN_MIXED_FORMAT"))
        d.expect("chain 2 5 6", resp("CHAIN_MIXED_FORMAT"))
    finally:
        d.close()
        programs.close()


@test
def under_require_pins_a_chain_of_a_clap_and_an_lv2_member_sees_the_lv2_members_bundle_only():
    programs = Programs()
    p = Plugins()
    d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host"))
    try:
        d.expect(p.lv2_pin(), "resp 0")
        d.expect(p.clap_pin(), "resp 0")
        d.expect("add %s 1" % p.clap_uri, "resp 1")
        d.expect("add %s 2" % LV2_URI, "resp 2")
        mark = d.mark()
        d.expect("chain 3 1 2", "resp 0")
        d.wait_event("chain_formed 3 ", since=mark)
        _, w = list(chain_of(d, 3).items())[0]
        check(w["inst"] == [1, 2] and w["fmt"] == "lv2-clap", "one adapter-row worker: %s" % d.workers())
        program, world = programs.of(w["pid"])
        check(program == "omx-clap-host" and world != p.lv2_dir and os.listdir(world) == ["pinned.lv2"],
              "the world is the LV2 member's bundle, the CLAP member found by its path: %s %s" % (program, world))
    finally:
        d.close()
        p.close()
        programs.close()



# ---------------------------------------------------------------- the planner gates (plugin-hostd#22)
# Owner 2026-12-15: "Check if there are real planner faults. This should be standard tests we run every time to detect the
# possible errors." Every scenario of the Pi planner bench set, read from bench/scenarios.json (the one list: a scenario
# renamed or dropped there is red here), is added three ways on the fake host, under the pins the bench writes (in-process,
# isolated for a scenario's `unshared`): `place=auto` into one rack, the chain verb over the same members, and a pool. On a
# FIXED cost model, never a measured CPU, the gate the planner design holds every bench row to is asserted:
#   1. auto places every member: no refusal a controller has to work around (cvp16 answered -501, #20)
#   2. (checked after 3) model(auto) <= min(model(chain), model(pool)); model = sum of the members' costs + workers x GATE_WORKER_COST +
#      hops x GATE_HOP_COST, a hop being two members in a row of the signal order run by two workers (a JACK hop between
#      processes, the cost the Pi measured on cvp16: 5 workers, 14.45 % against chain's 13.41 % at 96k)
#   3. workers(auto) <= the design's bound: one worker for the rack's chain (one class, PHD_WORKER_CHAINS_CEILING is never
#      reached by one rack) and one per isolated member, and every isolated member alone in its worker. On these five
#      one-rack scenarios chain is the cheapest placement and meets the bound, so a placement over the bound is also over
#      gate 2: gate 3 is checked first so its arms red at it; gate 2 stands on its own once a scenario's bound is above
#      chain's count (several racks)
#   4. plan and apply of the whole set within GATE_APPLY_S (grp16 never ran on the Pi, every cell timed out: off the Pi its
#      apply is held to a bound)
# Each assertion has a sabotage arm in tests/sabotage.py.
GATE_SCENARIOS = ("cvp16", "cvc16", "tp10", "pedal7", "grp16")
GATE_PLUGIN_COST = 0.02     # a fraction of one core, every member the same: the gate compares placements, not plugins
GATE_WORKER_COST = 0.010    # one worker process: its wake-up and its JACK client's cycle
GATE_HOP_COST = 0.004       # one hop of the signal between two workers
GATE_APPLY_S = 30.0         # adds of the whole set up to every member up, on the fake host under the suite's load
BENCH_TABLE = os.path.join(ROOT, "bench", "scenarios.json")


def gate_scenario(sid):
    """(scenario, its members' plugin keys in order) of the bench table"""
    with open(BENCH_TABLE) as f:
        table = json.load(f)
    s = [x for x in table["scenarios"] if x["id"] == sid]
    check(len(s) == 1, "the bench table holds scenario %s once: %s" % (sid, [x["id"] for x in table["scenarios"]]))
    s = s[0]
    keys = [s["plugins"][k % len(s["plugins"])] for k in range(s.get("count", len(s["plugins"])))]
    return s, keys, table["plugins"]


class GatePlugins:
    """one fake plugin file per bench key: a CLAP file for a key the bench runs as CLAP on plugin-hostd (bench.py
    for_host: a clap build and the scenario not lv2), else an LV2 bundle; a qualification store record of each, suitable,
    isolated for the scenario's `unshared`; the uri each add names"""

    def __init__(self, s, keys, catalog):
        self.p = Plugins()
        self.store = os.path.join(self.p.dir, "qualification.sqlite")
        scheme, _, hexd = fake_layout().partition(":")
        self.uri, records = {}, []
        for key in dict.fromkeys(keys):
            name = re.sub(r"[^a-z0-9]", "", key.lower())
            steps = [("isolated", "isolated")] if key in s.get("unshared", []) else None
            if s.get("format") != "lv2" and "clap" in catalog[key]:
                path = os.path.join(self.p.dir, "clap", "gate-%s.clap" % name)
                write(path, ("gate clap %s" % key).encode())
                cid = "org.gate.%s" % name
                self.uri[key] = clap_address(path, cid)
                r = {"format": "clap", "uri": cid, "files": [(os.path.basename(path), sha(path))], "layout": (scheme, hexd),
                     "rating": "suitable"}
            else:
                uri = "urn:test:gate:%s" % name
                bundle = os.path.join(self.p.lv2_dir, "gate-%s.lv2" % name)
                os.makedirs(bundle)
                write(os.path.join(bundle, "manifest.ttl"), (MANIFEST % uri).encode())
                write(os.path.join(bundle, "pinned.so"), ("gate lv2 %s" % key).encode())
                write(os.path.join(bundle, "pinned.ttl"), b"lv2:port [ lv2:index 0 ; lv2:symbol \"gain\" ] .")
                self.uri[key] = uri
                files = [(f, sha(os.path.join(bundle, f))) for f in ("manifest.ttl", "pinned.so", "pinned.ttl")]
                r = {"format": "lv2", "uri": uri, "files": files, "layout": (scheme, hexd), "rating": "suitable"}
            if steps:
                # an isolated step stands only beside no verdict word (under_first_use_the_store_places_a_plugin_by_its_verdict)
                r["steps"], r["rating"] = steps, "unknown"
            records.append(r)
        put_store(self.store, records)
        self.isolated = {k for k in keys if k in s.get("unshared", [])}

    def daemon(self):
        return self.p.daemon(conf={"pin_mode": "first-use", "lv2_worker": "omx-clap-host"},
                             env={"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": self.store})

    def close(self):
        self.p.close()


def gate_measure(d, n, started):
    """(workers, hops, seconds to every member up) of members 1..n, the signal running 1 -> n"""
    for k in range(1, n + 1):
        d.wait_up(k)
    took = time.monotonic() - started
    holder = {k: d.holder(k)[0] for k in range(1, n + 1)}
    hops = sum(1 for k in range(1, n) if holder[k] != holder[k + 1])
    return len(set(holder.values())), hops, took


def gate_model(n, workers, hops):
    return n * GATE_PLUGIN_COST + workers * GATE_WORKER_COST + hops * GATE_HOP_COST


def gate_run(g, keys, mode):
    """add the members the way `mode` places them; (workers, hops, seconds, model, the auto replies)"""
    n, replies = len(keys), []
    d = g.daemon()
    try:
        started = time.monotonic()
        if mode == "auto":
            for k, key in enumerate(keys, 1):
                reply = d.send("add %s %d to 1 place=auto" % (g.uri[key], k))
                replies.append(reply)
                check(reply.split()[:2] == ["resp", str(k)], "gate 1, auto places member %d (%s): %s" % (k, key, reply))
        elif mode == "chain":
            for k, key in enumerate(keys, 1):
                reply = d.send("add %s %d place=own" % (g.uri[key], k))
                check(reply.split()[:3] == ["resp", str(k), "own"], "member %d added own: %s" % (k, reply))
            shared = [k for k, key in enumerate(keys, 1) if key not in g.isolated]
            if len(shared) > 1:
                mark = d.mark()
                d.expect("chain 1 %s" % " ".join(map(str, shared)), "resp 0")
                d.wait_event("chain_formed 1 ", since=mark)
        else:
            for k, key in enumerate(keys, 1):
                reply = d.send("add %s %d place=pool:fx" % (g.uri[key], k))
                if key in g.isolated:
                    check(reply.split()[:2] != ["resp", str(k)] or "own" in reply, "an isolated member never pools: %s" % reply)
                    if reply.split()[:2] != ["resp", str(k)]:
                        reply = d.send("add %s %d place=own" % (g.uri[key], k))
                        check(reply.split()[:3] == ["resp", str(k), "own"], "isolated member %d own: %s" % (k, reply))
                else:
                    check(reply.split()[:2] == ["resp", str(k)], "member %d pools: %s" % (k, reply))
        workers, hops, took = gate_measure(d, n, started)
        return workers, hops, took, gate_model(n, workers, hops), d.workers()
    finally:
        d.close()


def planner_gate(sid):
    s, keys, catalog = gate_scenario(sid)
    g = GatePlugins(s, keys, catalog)
    try:
        got = {m: gate_run(g, keys, m) for m in ("auto", "chain", "pool")}
        line = ", ".join("%s %d workers %d hops %.3f" % (m, w, h, c) for m, (w, h, _, c, _) in got.items())
        sys.stderr.write("planner gate %s: %s; apply %s s\n" % (sid, line, "/".join("%.1f" % v[2] for v in got.values())))
        bound = 1 + len([k for k in keys if k in g.isolated])
        check(got["auto"][0] <= bound, "gate 3, %s: auto runs %d workers, the design's bound is %d (%s)"
              % (sid, got["auto"][0], bound, line))
        alone = [k for k, key in enumerate(keys, 1) if key in g.isolated]
        shared = [k for k, w in got["auto"][4].items() if len(w["inst"]) > 1 and set(w["inst"]) & set(alone)]
        check(not shared, "gate 3, %s: an isolated member shares its worker under auto: %s" % (sid, got["auto"][4]))
        best = min(got["chain"][3], got["pool"][3])
        check(got["auto"][3] <= best + 1e-9, "gate 2, %s: auto %.3f > min(chain, pool) %.3f by the model (%s; auto ran %s)"
              % (sid, got["auto"][3], best, line, got["auto"][4]))
        for m, (_, _, took, _, _) in got.items():
            check(took <= GATE_APPLY_S, "gate 4, %s: %s placed %d members in %.1f s, over %.0f s" % (sid, m, len(keys), took,
                                                                                                   GATE_APPLY_S))
    finally:
        g.close()


@test
def planner_gate_cvp16():
    planner_gate("cvp16")


@test
def planner_gate_cvc16():
    planner_gate("cvc16")


@test
def planner_gate_tp10():
    planner_gate("tp10")


@test
def planner_gate_pedal7():
    planner_gate("pedal7")


@test
def planner_gate_grp16():
    planner_gate("grp16")


@test
def planner_gates_cover_every_scenario_of_the_pi_bench_set():
    """the gates name every scenario the Pi bench runs (ops pi-planner-bench) and the bench table holds each of them"""
    for sid in GATE_SCENARIOS:
        check(("planner_gate_" + sid) in {n for n, _ in TESTS}, "a gate test for %s" % sid)
        gate_scenario(sid)


# ---------------------------------------------------------------- descriptors

def child_names(pid):
    """the names of the processes the process started and has not collected"""
    names = []
    for entry in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open("/proc/%s/stat" % entry) as f:
                name, rest = f.read().split("(", 1)[1].rsplit(")", 1)
        except OSError:
            continue
        if int(rest.split()[1]) == pid:
            names.append(name)
    return names


def Scan():
    """tests/scan_fixture.py's files and scanner, in front of the daemon under test"""
    return scan_fixture.Scan(daemon)


def config_meaning(key):
    return [c for c in harness.DECLARED["config"] if c["key"] == key][0]


def answered(d, uri, path):
    return d.send("descriptor_get %s" % uri) == 'resp 0 "%s"' % path


def panel_answered(d, uri, path):
    return d.send("panel_get %s" % uri) == 'resp 0 "%s"' % path


def same_bytes(a, b):
    with open(a, "rb") as f, open(b, "rb") as g:
        return f.read() == g.read()


@test
def a_clap_file_whose_name_holds_a_space_is_added_pinned_stored_and_described_by_its_percent_encoded_path():
    """issue 240: Surge XT ships as "Surge XT.clap"; the uri writes the space as %20 and the daemon decodes the path where
    it opens, hashes and scans the file and in the add it gives the worker, which opens the path it is given; the pin
    names the file as the uri does, one word"""
    s = Scan()
    path = os.path.join(os.path.dirname(s.clap), "Surge XT.clap")
    os.rename(s.clap, path)
    s.clap = path
    uri = clap_address(path, CLAP_ID)
    pin = "pin_set %s Surge%%20XT.clap=%s %s" % (uri, sha(path), fake_layout())
    store = os.path.join(s.dir, "pins")
    pins_dir = os.path.join(s.dir, "pins.d")
    conf = {"require_pins": 1, "pin_mode": "strict", "pin_store": store, "pins_dir": pins_dir, "clap_path": s.dir}
    env = {"FAKE_LOG": os.path.join(s.dir, "commands.log")}
    d = s.daemon(conf=conf, env=env)
    try:
        d.expect("add %s 0" % uri, resp("PIN_ABSENT"))
        d.expect(pin, "resp 0")
        d.expect("add %s 0" % uri, "resp 0")
        wait_for(lambda: answered(d, uri, s.clap_name()), "descriptor_get answers %s" % s.clap_name())
        # plugin-hostd#414: the probe is given the uri as it is written and decodes it once itself; a daemon that
        # decoded it first would decode a file named a%2520b.clap twice
        check(s.scans() == [uri], "the probe is given the uri as written, %s: %s" % (uri, s.scans()))
        check(['add "%s" 0' % pin_key(clap_address(path, CLAP_ID))] == [c for c in sent_to(env["FAKE_LOG"]) if c.startswith("add ")],
              "the worker is given the decoded path, one quoted word: %s" % sent_to(env["FAKE_LOG"]))
        write(path, b"another build")
        d.expect("add %s 1" % uri, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
    # a pins.d file holds the pin as one line, and a daemon that reads it admits the unchanged file
    write(path, b"a clap build")
    os.makedirs(pins_dir, exist_ok=True)
    write(os.path.join(pins_dir, "plugin.pins"), (pin[len("pin_set "):] + "\n").encode())
    strict = dict(conf, pin_store=os.path.join(s.dir, "empty-store"))
    d = s.daemon(conf=strict, env=env)
    try:
        d.expect("add %s 2" % uri, "resp 2")
    finally:
        d.close()
    shutil.rmtree(pins_dir)
    # first use learns the file into the store, in one word, and a strict daemon over that store admits it
    learn = dict(conf, pin_mode="first-use")
    d = s.daemon(conf=learn, env=env)
    try:
        d.expect("add %s 3" % uri, "resp 3")
    finally:
        d.close()
    with open(store) as f:
        saved = f.read()
    # the key is the path decoded, one quoted word, whichever spelling the add used
    check(saved.startswith('pin_set "%s" Surge%%20XT.clap=%s ' % (pin_key(clap_address(path, CLAP_ID)), sha(path))),
          "the store holds the pin: %r" % saved)
    d = s.daemon(conf=conf, env=env)
    try:
        d.expect("add %s 4" % uri, "resp 4")
        write(path, b"another build")
        d.expect("add %s 5" % uri, resp("PIN_BINARY_MISMATCH"))
    finally:
        d.close()
        s.close()


@test
def a_clap_file_whose_name_holds_a_space_is_added_bare_quoted_or_encoded_and_pinned_as_one_word():
    """Surge XT on the Pi: /usr/local/lib/clap/Surge XT.clap written as it is. A bare add is split at the space by the
    line's words; the uri goes on to the word that holds the '#' (plugin-hostd-protocol's phd_add_uri), so the add is
    the plugin's and its placement and client name are read after it. First use pins the file as one percent-encoded
    word whichever way the uri was written, and a pin_set whose file is encoded (plugin-qualify's) admits the add"""
    s = Scan()
    path = os.path.join(os.path.dirname(s.clap), "Surge XT.clap")
    os.rename(s.clap, path)
    s.clap = path
    raw = pin_key(clap_address(path, CLAP_ID))  # the plain spelling, its path as it is (the protocol's pin key)
    store = os.path.join(s.dir, "pins")
    env = {"FAKE_LOG": os.path.join(s.dir, "commands.log")}
    learn = {"require_pins": 1, "pin_mode": "first-use", "pin_store": store, "clap_path": s.dir}
    d = s.daemon(conf=learn, env=env)
    try:
        d.expect("add %s 0" % raw, "resp 0")
        d.expect("add %s 1 own spaced" % raw, "resp 1")
        d.expect('pin_accept "%s"' % raw, "resp 0")
        adds = [c for c in sent_to(env["FAKE_LOG"]) if c.startswith("add ")]
        check(adds[:1] == ['add "%s" 0' % raw], "the worker is given the whole path, one quoted word: %s" % adds)
        check(len(adds) == 2 and adds[1].startswith('add "%s" 1' % raw) and adds[1].endswith("spaced"),
              "the placement and the client name are read after the uri: %s" % adds)
    finally:
        d.close()
    with open(store) as f:
        saved = f.read()
    check(saved.startswith('pin_set "%s" Surge%%20XT.clap=%s ' % (raw, sha(path))),
          "the store holds the file as one encoded word: %r" % saved)
    # the pin plugin-qualify writes: the uri quoted, the file encoded; a strict daemon admits the bare and the quoted add
    strict = {"require_pins": 1, "pin_mode": "strict", "pin_store": os.path.join(s.dir, "strict-store")}
    d = s.daemon(conf=strict, env=env)
    try:
        d.expect('pin_set "%s" Surge%%20XT.clap=%s %s' % (raw, sha(path), fake_layout()), "resp 0")
        d.expect("add %s 2" % raw, "resp 2")
        d.expect('add "%s" 3' % raw, "resp 3")
        d.expect('pin_set "%s" Surge%%ZZXT.clap=%s %s' % (raw, sha(path), fake_layout()), "resp -902")
    finally:
        d.close()
        s.close()


@test
def a_pin_and_an_add_that_spell_a_clap_path_differently_are_one_pin():
    """the key of a pin is a clap: uri's path decoded: a pin written with the space as it is admits an add written
    %20-encoded, and a pin written encoded admits the add written as it is; pin_clear in either spelling clears it"""
    s = Scan()
    path = os.path.join(os.path.dirname(s.clap), "Surge XT.clap")
    os.rename(s.clap, path)
    s.clap = path
    raw = pin_key(clap_address(path, CLAP_ID))  # the plain spelling, its path as it is (the protocol's pin key)
    encoded = clap_address(path, CLAP_ID)
    files = "Surge%%20XT.clap=%s %s" % (sha(path), fake_layout())
    conf = {"require_pins": 1, "pin_mode": "strict", "pin_store": os.path.join(s.dir, "pins")}
    d = s.daemon(conf=conf, env={"FAKE_LOG": os.path.join(s.dir, "commands.log")})
    try:
        d.expect('pin_set "%s" %s' % (raw, files), "resp 0")
        d.expect("add %s 0" % encoded, "resp 0")
        d.expect("pin_clear %s" % encoded, "resp 0")
        d.expect('add "%s" 1' % raw, resp("PIN_ABSENT"))
        d.expect("pin_set %s %s" % (encoded, files), "resp 0")
        d.expect('add "%s" 2' % raw, "resp 2")
        d.expect("add %s 3" % raw, "resp 3")
        d.expect('pin_clear "%s"' % raw, "resp 0")
        d.expect("add %s 4" % encoded, resp("PIN_ABSENT"))
    finally:
        d.close()
        s.close()


def worker_environ(d):
    """the environment of each worker the daemon runs, read from /proc"""
    out = []
    for w in d.send("worker_list").split()[2:]:
        with open("/proc/%s/environ" % w.split(":")[1], "rb") as f:
            out.append(dict(x.split(b"=", 1) for x in f.read().split(b"\0") if b"=" in x))
    return out


@test
def a_worker_with_no_display_gives_qt_the_offscreen_platform_and_keeps_the_users():
    """synthv1 and the other Qt-linked LV2 plugins make a QApplication as they are instantiated, and abort when Qt's
    platform plugin cannot open a display (mod-host and jalv die so too). A daemon with neither DISPLAY nor
    WAYLAND_DISPLAY starts its workers with QT_QPA_PLATFORM=offscreen (plugin-hostd-protocol's phd_headless_qt); a
    platform the user set is kept, and a display is left to Qt"""
    cases = [({"DISPLAY": None, "WAYLAND_DISPLAY": None, "QT_QPA_PLATFORM": None}, b"offscreen"),
             ({"DISPLAY": None, "WAYLAND_DISPLAY": None, "QT_QPA_PLATFORM": "minimal"}, b"minimal"),
             ({"DISPLAY": ":7", "WAYLAND_DISPLAY": None, "QT_QPA_PLATFORM": None}, None),
             ({"DISPLAY": None, "WAYLAND_DISPLAY": "wayland-7", "QT_QPA_PLATFORM": None}, None)]
    for n, (env, want) in enumerate(cases):
        p = Plugins()
        try:
            d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
            try:
                d.expect("add %s %d" % (p.clap_uri, n), "resp %d" % n)
                d.expect("pin_accept %s" % p.clap_uri, "resp 0")
                envs = worker_environ(d)
                check(envs and all(e.get(b"QT_QPA_PLATFORM") == want for e in envs),
                      "%s: the worker's QT_QPA_PLATFORM is %s, wanted %s" % (env, [e.get(b"QT_QPA_PLATFORM") for e in envs], want))
            finally:
                d.close()
        finally:
            p.close()


@test
def an_add_writes_the_descriptor_by_id_version_and_hash_and_descriptor_get_answers_from_it():
    s = Scan()
    d = s.daemon()
    try:
        d.expect("descriptor_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        name = s.clap_name()
        wait_for(lambda: answered(d, s.clap_uri, name), "descriptor_get answers %s" % name)
        check(same_bytes(name, os.path.join(FIELDS, "clap-controls.json")),
              "the file is what describe writes for the plugin")
        wait_for(lambda: panel_answered(d, s.clap_uri, panel_name(name)), "panel_get answers %s" % panel_name(name))
        check(sorted(os.listdir(os.path.dirname(name))) == sorted([os.path.basename(name), "panels"]),
              "nothing else is left beside it but the panels: %s" % os.listdir(os.path.dirname(name)))
        check(os.listdir(os.path.dirname(panel_name(name))) == [os.path.basename(name)],
              "the panels hold its panel alone: %s" % os.listdir(os.path.dirname(panel_name(name))))
        check(os.stat(s.descriptors).st_mode & 0o777 == 0o700, "%s is made 0700" % s.descriptors)
        check(not os.path.exists(os.path.join(s.dir, "qualification")), "the daemon makes no qualification directory: it reads a store")
        # written once: a second instance of the same files reads the file and runs no scan
        d.expect("add %s 1" % s.clap_uri, "resp 1")
        d.expect("add lv2:%s 2" % LV2_COMPRESSOR, "resp 2")
        wait_for(lambda: answered(d, "lv2:" + LV2_COMPRESSOR, s.lv2_name()), "the LV2 descriptor %s" % s.lv2_name())
        check(same_bytes(s.lv2_name(), os.path.join(FIELDS, "lv2-compressor.json")), "the LV2 file is describe's")
        check(s.scans() == [s.clap_uri, "lv2:" + LV2_COMPRESSOR], "one scan per plugin: %s" % s.scans())
        # the name hashes the binary alone: a changed data file of the bundle keeps it
        write(os.path.join(s.bundle, "pinned.ttl"), b"lv2:port [ lv2:index 1 ] .")
        check(answered(d, "lv2:" + LV2_COMPRESSOR, s.lv2_name()), "a changed .ttl keeps the LV2 binary's descriptor")
        # a changed binary is no longer described: its next add scans again under a new name; the old file stays
        write(s.clap, b"another clap build")
        d.expect("descriptor_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        d.expect("add %s 3" % s.clap_uri, "resp 3")
        wait_for(lambda: answered(d, s.clap_uri, s.clap_name()), "the new binary's descriptor")
        check(s.clap_name() != name and os.path.exists(name), "a new file, and the old one kept")
        check(len(s.scans()) == 3, "the changed binary was scanned: %s" % s.scans())
    finally:
        d.close()
        s.close()


def scan_words(path):
    """what the descriptor names as its scanner"""
    with open(path) as f:
        return json.load(f).get("scan")


def scans_of_an_add(s, d, n):
    """what an add of the CLAP plugin has scanned, and an add of the LV2 plugin after it, whose descriptor is taken away
    before: its scan names the scanner that is installed now. Both `_get` verbs start the scan an add still waits for"""
    before = len(s.scans())
    d.expect("add %s %d" % (s.clap_uri, n), "resp %d" % n)
    wait_for(lambda: resp("DESCRIPTOR_PENDING") not in (d.send("descriptor_get %s" % s.clap_uri), d.send("panel_get %s" % s.clap_uri)),
             "the end of the add's scans")
    ran = s.scans()[before:]
    if os.path.exists(s.lv2_name()):
        os.unlink(s.lv2_name())
    d.expect("add lv2:%s %d" % (LV2_COMPRESSOR, n + 1), "resp %d" % (n + 1))
    wait_for(lambda: answered(d, "lv2:" + LV2_COMPRESSOR, s.lv2_name()), "the descriptor of the add after it")
    return ran


@test
def a_descriptor_another_scanner_wrote_is_absent_and_the_next_add_scans_it_again():
    """a fault of the scanner ends with the scanner's repair: the descriptors the faulty one wrote do not outlive it. A
    descriptor of the installed scanner is written once, over every start of the daemon; one that names no scanner is an
    older one's; one no scan wrote is its owner's, whatever scanner is installed"""
    s = Scan()
    d = None

    def start(version, env=None):
        if d:
            d.close()
        s.scanned_by(version)
        return s.daemon(env=env)

    try:
        d = start("0.44.0")
        check(scans_of_an_add(s, d, 0) == [s.clap_uri], "a plugin with no descriptor is scanned: %s" % s.scans())
        name = s.clap_name()
        wait_for(lambda: panel_answered(d, s.clap_uri, panel_name(name)), "its descriptor and its panel")
        check(scan_words(name) == {"scanner": "omx-clap-scan", "version": "0.44.0"}, "it names its scanner: %s" % scan_words(name))
        d = start("0.44.0")
        check(answered(d, s.clap_uri, name) and panel_answered(d, s.clap_uri, panel_name(name)),
              "the same scanner's descriptor and panel are answered as they are")
        check(scans_of_an_add(s, d, 0) == [], "and not scanned again: %s" % s.scans())
        # another scanner: absent, and scanned at the add. The panel of the first scan goes before the second's descriptor is
        # there, so a panel stage that fails leaves none, never the old one
        d = start("0.45.0", {"PANEL_EXIT": "1"})
        d.expect("descriptor_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        d.expect("panel_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        check(scans_of_an_add(s, d, 0) == [s.clap_uri], "scanned once by the installed scanner: %s" % s.scans())
        check(answered(d, s.clap_uri, name) and scan_words(name) == {"scanner": "omx-clap-scan", "version": "0.45.0"},
              "its descriptor is answered: %s" % scan_words(name))
        check(not os.path.exists(panel_name(name)), "no panel of the scan before is left under it")
        # none named: an older scanner's
        with open(name) as f:
            doc = json.load(f)
        del doc["scan"]
        write(name, json.dumps(doc).encode())
        d = start("0.45.0")
        d.expect("descriptor_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        check(scans_of_an_add(s, d, 0) == [s.clap_uri], "one that names no scanner is scanned: %s" % s.scans())
        # an author's
        write(name, json.dumps(dict(doc, origin="authored")).encode())
        d = start("0.46.0")
        check(answered(d, s.clap_uri, name), "an authored descriptor is answered under any scanner")
        check(scans_of_an_add(s, d, 0) == [], "and never scanned over: %s" % s.scans())
    finally:
        if d:
            d.close()
        s.close()


@test
def a_descriptor_its_owner_puts_in_place_while_the_scan_runs_stays():
    """the add starts the scan because the plugin has no descriptor; its owner copies one in before the scan ends. The
    owner's stays, and its panel with it; one that came without a panel gets the scan's"""
    for panel in (b'{"plugin": {"format": "clap", "id": "%s"}, "panel": null, "meters": []}' % CLAP_ID.encode(), None):
        s = Scan()
        s.scanned_by("0.45.0")
        hold = os.path.join(s.dir, "go")
        d = s.daemon(env={"SCAN_HOLD": hold})
        try:
            d.expect("add %s 0" % s.clap_uri, "resp 0")
            wait_for(lambda: s.scans(), "the scan starts")
            name = s.clap_name()
            check(not os.path.exists(name), "nothing is in place while it runs")
            mine = json.dumps({"origin": "authored", "plugin": {"format": "clap", "id": CLAP_ID}, "scopes": []}).encode()
            if panel:
                os.makedirs(os.path.dirname(panel_name(name)), exist_ok=True)
                write(panel_name(name), panel)
            write(name, mine)
            write(hold, b"")
            wait_for(lambda: not [f for f in os.listdir(os.path.dirname(name)) if f.endswith(".tmp")], "the scan's file is gone")
            wait_for(lambda: panel_answered(d, s.clap_uri, panel_name(name)), "a panel is answered")
            check(answered(d, s.clap_uri, name), "the owner's descriptor is answered: %s" % d.send("descriptor_get %s" % s.clap_uri))
            with open(name, "rb") as f:
                check(f.read() == mine, "byte for byte as its owner wrote it")
            if panel:
                with open(panel_name(name), "rb") as f:
                    check(f.read() == panel, "and so is its panel")
            check(len(s.scans(".panel")) == (0 if panel else 1),
                  "a panel is scanned where the owner's has none: %s" % s.scans(".panel"))
            check(len(s.scans()) == 1, "one scan: %s" % s.scans())
        finally:
            d.close()
            s.close()


@test
def a_scanner_updated_while_the_daemon_runs_is_known_from_the_next_scan_on():
    """a package update does not restart the daemon: the scanner a new descriptor names is the installed one, so what the
    one before wrote is scanned again, once; and a scanner that names itself no more leaves every descriptor as it is"""
    s = Scan()
    s.scanned_by("0.44.0")
    d = s.daemon()
    try:
        check(scans_of_an_add(s, d, 0) == [s.clap_uri], "the first scanner's descriptor: %s" % s.scans())
        s.scanned_by("0.45.0")
        check(answered(d, s.clap_uri, s.clap_name()), "no scan has told of the update yet")
        check(scans_of_an_add(s, d, 2) == [], "nor at an add of its own: %s" % s.scans())
        d.expect("descriptor_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        check(scans_of_an_add(s, d, 4) == [s.clap_uri], "the LV2 scan told of it: %s" % s.scans())
        check(answered(d, s.clap_uri, s.clap_name()) and scan_words(s.clap_name())["version"] == "0.45.0",
              "the second scanner's descriptor: %s" % scan_words(s.clap_name()))
        # one that says nothing: its descriptor stands, and so does every other
        os.unlink(s.log + ".scanner")
        check(scans_of_an_add(s, d, 6) == [], "%s" % s.scans())
        check(scan_words(s.lv2_name()) is None and answered(d, s.clap_uri, s.clap_name()),
              "a descriptor that names no scanner, and one that names another, are both answered")
        check(scans_of_an_add(s, d, 8) == [], "and not scanned again: %s" % s.scans())
    finally:
        d.close()
        s.close()


@test
def a_scanner_that_does_not_say_which_it_is_holds_no_add_and_leaves_the_descriptors_as_they_are():
    """the question about the scanner has a limit and is asked once: until its answer or its limit the adds are answered and
    their scans wait; a question no one answers leaves nothing behind"""
    s = Scan()
    s.scanned_by("0.44.0")
    hold = os.path.join(s.dir, "go")
    d = s.daemon(env={"SCANNER_HOLD": hold})
    try:
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        d.settle(d.mark())
        since = time.monotonic()
        d.expect("add %s 1" % s.clap_uri, "resp 1")
        harness.check_timing(time.monotonic() - since < 1.5, "an add beside the question waits for nothing: %.1f s"
                             % (time.monotonic() - since))
        early, over = s.scans(), "names no scanner" in d.log()
        write(hold, b"")
        wait_for(lambda: answered(d, s.clap_uri, s.clap_name()), "the scan follows the answer")
        d.close()
        os.unlink(hold)
        s.scanned_by("0.45.0")
        d = s.daemon(env={"SCANNER_HOLD": hold})
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        check(answered(d, s.clap_uri, s.clap_name()), "past the limit the descriptor is answered as it is")
        check(scans_of_an_add(s, d, 1) == [], "nothing is scanned again: %s" % s.scans())
        check(d.log().count("names no scanner") == 1, "said once: %s" % d.log()[-300:])
        wait_for(lambda: "scanner" not in child_names(d.proc.pid), "the question's process is gone")
        if over:
            raise harness.Skip("the machine was too slow to look before the limit")
        check(early == [], "no scan starts before the scanner is known: %s" % early)
    finally:
        d.close()
        s.close()


@test
def a_sibling_stays_one_while_its_descriptor_is_another_scanners():
    """whether a member takes the rack's sound is read from the descriptor in place, whichever scanner wrote it: the plan of a
    rack does not change while an update's scans run"""
    s = Scan()
    s.scanned_by("0.45.0")
    p, d = place_daemon({"probe": s.scanner}, {"SCAN_LOG": s.log})
    try:
        path = instrument_descriptor(d, p, 4)
        i, where, why = placed(d.send("add %s 1 to 5" % clap_n(p, 1)))
        check(where == "chain", "1: %s %s" % (where, why))
        d.expect("descriptor_get %s" % clap_n(p, 4), resp("DESCRIPTOR_ABSENT"))
        check(scan_words(path) is None, "it names no scanner")
        i, where, why = placed(d.send("add %s 4 to 5" % clap_n(p, 4)))
        check(where == "pool:rack5" and "sibling" in why, "4, an instrument by it: %s %s" % (where, why))
    finally:
        d.close()
        p.close()
        s.close()


@test
def a_scan_that_runs_answers_pending_and_one_that_fails_answers_its_code_while_the_add_stands():
    s = Scan()
    hold = os.path.join(s.dir, "go")
    d = s.daemon(env={"SCAN_HOLD": hold})
    try:
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        wait_for(lambda: s.scans(), "the scan starts")
        d.expect("descriptor_get %s" % s.clap_uri, resp("DESCRIPTOR_PENDING"))
        d.expect("add %s 1" % s.clap_uri, "resp 1")
        write(hold, b"")
        wait_for(lambda: answered(d, s.clap_uri, s.clap_name()), "the held scan ends")
        check(len(s.scans()) == 1, "an add while the scan runs starts no second one: %s" % s.scans())
    finally:
        d.close()
    d = s.daemon(conf={"descriptor_dir": os.path.join(s.dir, "other")}, env={"SCAN_EXIT": "2"})
    try:
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        wait_for(lambda: d.send("descriptor_get %s" % s.clap_uri) == resp("DESCRIPTOR_SCAN_FAILED"),
                 "the failed scan's code")
        check(d.workers() and list(d.workers().values())[0]["inst"] == [0], "the instance runs")
        check("the scan wrote no descriptor" in d.log() and "resp %d" % harness.CODE["DESCRIPTOR_SCAN_FAILED"] in d.log(),
              "stderr says so with the code: %s" % d.log()[-400:])
        check(not [f for r, _, fs in os.walk(os.path.join(s.dir, "other")) for f in fs], "no file is left behind")
    finally:
        d.close()
    d = s.daemon(conf={"descriptor_dir": os.path.join(s.dir, "third"), "probe": os.path.join(s.dir, "absent")})
    try:
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        d.expect("descriptor_get %s" % s.clap_uri, resp("DESCRIPTOR_SCAN_FAILED"))
        d.expect("descriptor_get clap:fake#x", resp("DESCRIPTOR_ABSENT"))
        d.expect("descriptor_get", "resp -902")
    finally:
        d.close()
        s.close()


@test
def the_scan_files_the_panel_under_the_descriptors_name_and_panel_get_answers_from_it():
    s = Scan()
    hold = os.path.join(s.dir, "go")
    d = s.daemon(env={"SCAN_HOLD": hold})
    try:
        d.expect("panel_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        wait_for(lambda: s.scans(), "the scan starts")
        d.expect("panel_get %s" % s.clap_uri, resp("DESCRIPTOR_PENDING"))
        write(hold, b"")
        name = s.clap_name()
        wait_for(lambda: panel_answered(d, s.clap_uri, panel_name(name)), "panel_get answers %s" % panel_name(name))
        doc = json.load(open(panel_name(name)))
        check(doc["plugin"] == {"format": "clap", "id": CLAP_ID}, "the panel names its plugin: %s" % doc["plugin"])
        scan = json.load(open(os.path.join(FIELDS, "clap-panel-scan.json")))
        check(doc["panel"] == scan["files"][0]["plugins"][0]["panel"], "the panel is the scan's panel object")
        check(doc["panel"]["roles"] == {"refused": "too-many", "count": 5000, "max": 4096},
              "a table the scan refused is refused: %s" % doc["panel"]["roles"])
        check(s.scans(".panel") == [s.clap_uri], "one panel stage, after the descriptor: %s" % s.scans(".panel"))
        d.expect("add lv2:%s 1" % LV2_COMPRESSOR, "resp 1")
        wait_for(lambda: panel_answered(d, "lv2:" + LV2_COMPRESSOR, panel_name(s.lv2_name())), "the LV2 panel")
        check(json.load(open(panel_name(s.lv2_name()))) == {"plugin": {"format": "lv2", "id": LV2_COMPRESSOR},
                                                            "panel": None, "meters": []},
              "an LV2 plugin's panel is null, its meters none")
        d.expect("panel_get", "resp -902")
        d.expect("panel_get clap:fake#x", resp("DESCRIPTOR_ABSENT"))
        # a descriptor in place with no panel (filed before the panel stage was): absent until an add scans the panel
        os.unlink(panel_name(name))
        d.expect("panel_get %s" % s.clap_uri, resp("DESCRIPTOR_ABSENT"))
        d.expect("add %s 2" % s.clap_uri, "resp 2")
        wait_for(lambda: panel_answered(d, s.clap_uri, panel_name(name)), "the panel scanned again")
        check(len(s.scans()) == 2 and len(s.scans(".panel")) == 3,
              "the descriptor is not scanned again, its panel is: %s %s" % (s.scans(), s.scans(".panel")))
    finally:
        d.close()
    d = s.daemon(conf={"descriptor_dir": os.path.join(s.dir, "other")}, env={"PANEL_EXIT": "2"})
    try:
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        other = descriptor_name(os.path.join(s.dir, "other"), CLAP_ID, "1", s.clap)
        wait_for(lambda: d.send("panel_get %s" % s.clap_uri) == resp("DESCRIPTOR_SCAN_FAILED"), "the failed panel's code")
        check(answered(d, s.clap_uri, other), "the descriptor stands")
        check("the scan wrote no panel" in d.log(), "stderr says so: %s" % d.log()[-400:])
        check(os.listdir(os.path.join(s.dir, "other", "panels")) == [], "no file is left behind")
    finally:
        d.close()
        s.close()


@test
def the_panel_file_resolves_the_meters_its_displays_index():
    # the reply's own consistency: every meter id a display of the panel names (its meterIds) is the id of one row of
    # the file's meters, each a row of the descriptor's meters[] shape for the scan's meter of that id, and no row no
    # display names
    s = Scan()
    d = s.daemon()
    try:
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        name = s.clap_name()
        wait_for(lambda: panel_answered(d, s.clap_uri, panel_name(name)), "panel_get answers %s" % panel_name(name))
        doc = json.load(open(panel_name(name)))
        named = [i for disp in doc["panel"]["displays"] for i in disp.get("meterIds", []) if i is not None]
        check(named, "the fixture's panel indexes meters: %s" % doc["panel"]["displays"])
        check(isinstance(doc.get("meters"), list), "the panel file carries meters: its keys are %s" % sorted(doc))
        carried = {m["id"]: m for m in doc["meters"]}
        check(len(carried) == len(doc["meters"]), "one row per meter id: %s" % doc["meters"])
        missing = sorted(set(named) - set(carried))
        check(not missing, "a display names meter ids %s the panel file does not carry (it carries %s)"
              % (missing, sorted(carried)))
        check(set(carried) == set(named), "the file carries the meters its displays index and no other: %s, named %s"
              % (sorted(carried), named))
        scan = json.load(open(os.path.join(FIELDS, "clap-panel-scan.json")))
        rows = {m["id"]: m for m in scan["files"][0]["plugins"][0]["meters"]}
        check(all(list(carried[i]) == ["id", "symbol", "kind", "channels", "unit", "min", "max", "scale"]
                  and carried[i]["symbol"] == rows[i]["name"] and carried[i]["kind"] == rows[i]["kind"]
                  and carried[i]["channels"] == rows[i]["channels"] for i in carried),
              "each row is the descriptor's meters[] row of the scan's meter of that id: %s" % doc["meters"])
    finally:
        d.close()
        s.close()


def start_refused(conf, env=None):
    """the daemon run with a settings file that must stop it before it is ready: (exit status, output)"""
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-refused.")
    path = os.path.join(tmp, "plugin-hostd.conf")
    settings = {"state_root": tmp, "require_pins": 0, "pins_dir": "", "mod_host": FAKE, "clap_host": FAKE}
    settings.update(conf)
    with open(path, "w") as f:
        for k, v in settings.items():
            if v is not None:
                f.write("%s %s\n" % (k, v))
    e = harness.private_server(dict(os.environ))
    e.update(env or {})
    e = {k: v for k, v in e.items() if v is not None}
    try:
        with harness.port_pair() as (cmd, fb):
            p = subprocess.run([EXE, "-n", "-p", str(cmd), "-f", str(fb), "-c", path], capture_output=True, text=True,
                               timeout=10, env=e)
        return p.returncode, p.stdout + p.stderr
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@test
def a_read_only_directory_stops_the_daemon_with_its_code_and_names_the_key():
    if os.geteuid() == 0:
        print("     skip: root writes a 0500 directory")
        return
    s = Scan()
    try:
        for key in ("descriptor_dir",):
            ro = os.path.join(s.dir, "ro-" + key)
            os.makedirs(ro)
            os.chmod(ro, 0o500)
            for path in (ro, os.path.join(ro, "below")):
                rc, out = start_refused({key: path})
                check(rc != 0 and harness.READY_LINE not in out, "%s %s: the daemon does not start: %d %r" % (key, path, rc, out))
                check("%s %s" % (key, path) in out and "resp %d" % harness.CODE["DIR_NOT_WRITABLE"] in out,
                      "stderr names the key, the path and the code: %r" % out)
            os.chmod(ro, 0o700)
        # a path that is a file is no directory either
        write(os.path.join(s.dir, "plain"), b"")
        rc, out = start_refused({"descriptor_dir": os.path.join(s.dir, "plain")})
        check(rc != 0 and "resp %d" % harness.CODE["DIR_NOT_WRITABLE"] in out, "a file in its place: %r" % out)
    finally:
        s.close()


@test
def a_directory_that_turns_read_only_makes_the_scan_answer_its_code():
    if os.geteuid() == 0:
        print("     skip: root writes a 0500 directory")
        return
    s = Scan()
    d = s.daemon()
    try:
        os.chmod(s.descriptors, 0o500)
        d.expect("add %s 0" % s.clap_uri, "resp 0")
        d.expect("descriptor_get %s" % s.clap_uri, resp("DIR_NOT_WRITABLE"))
        check(s.scans() == [], "no scan ran: %s" % s.scans())
        os.chmod(s.descriptors, 0o700)
        d.expect("add %s 1" % s.clap_uri, "resp 1")
        wait_for(lambda: answered(d, s.clap_uri, s.clap_name()), "the next add scans again")
    finally:
        os.chmod(s.descriptors, 0o700)
        d.close()
        s.close()


@test
def a_missing_key_falls_to_the_documented_default_and_the_key_holds_over_the_variable():
    s = Scan()
    try:
        # the defaults as protocol.json documents them, the same text the man page and the README carry
        declared = {}
        for key in ("descriptor_dir",):
            meaning = config_meaning(key)["meaning"]
            check(config_meaning(key)["default"] == "", "%s's declared default is empty, resolved at start" % key)
            xdg = meaning.split("empty is $XDG_STATE_HOME/", 1)[1].split(",", 1)[0]
            home = meaning.split("else $HOME/", 1)[1].split(";", 1)[0]
            declared[key] = (xdg, home)
        cases = [
            ({"XDG_STATE_HOME": os.path.join(s.dir, "xdg"), "HOME": os.path.join(s.dir, "home")}, 0),
            ({"XDG_STATE_HOME": "", "HOME": os.path.join(s.dir, "home")}, 1),
        ]
        for env, which in cases:
            if which == 1 and os.geteuid() == 0:
                # a root daemon without $XDG_STATE_HOME keeps its state in /var/lib, which a test must not write;
                # the $HOME branch is exercised by the non-root runs
                print("skip: the $HOME default, the euid is 0 and the daemon then picks /var/lib")
                continue
            env = dict(env, OMX_DESCRIPTOR_DIR="")
            base = env["XDG_STATE_HOME"] or env["HOME"]
            d = s.daemon(conf={"descriptor_dir": None}, env=env)
            try:
                want = {k: os.path.join(base, v[which]) for k, v in declared.items()}
                d.expect("add %s 0" % s.clap_uri, "resp 0")
                name = s.clap_name(want["descriptor_dir"])
                wait_for(lambda: answered(d, s.clap_uri, name), "the descriptor at the default %s" % name)
            finally:
                d.close()
        # the variable stands in for the default; the key in the settings file holds over it
        env = {"OMX_DESCRIPTOR_DIR": os.path.join(s.dir, "by-env")}
        d = s.daemon(conf={"descriptor_dir": None}, env=env)
        try:
            d.expect("add %s 0" % s.clap_uri, "resp 0")
            wait_for(lambda: answered(d, s.clap_uri, s.clap_name(env["OMX_DESCRIPTOR_DIR"])), "the variable's directory")
        finally:
            d.close()
        d = s.daemon(conf={"descriptor_dir": os.path.join(s.dir, "by-key")}, env=env)
        try:
            d.expect("add %s 0" % s.clap_uri, "resp 0")
            wait_for(lambda: answered(d, s.clap_uri, s.clap_name(os.path.join(s.dir, "by-key"))), "the key's directory")
        finally:
            d.close()
    finally:
        s.close()


# ---------------------------------------------------------------- the running history (src/history.c)

HISTORY_CLASS = "testarch/1-2/0-1.5GHz"


def history_conf(p, **kw):
    """a daemon that keeps its history in the test's own file, under a class of the test's own, a window of one second"""
    c = {"pin_mode": "strict", "history_file": os.path.join(p.dir, "history"), "history_window_s": 1,
         "history_save_s": 1, "host_class": HISTORY_CLASS}
    c.update(kw)
    return c


def pin_in_process(p, d, uri=None, clap=None):
    """the pin of the CLAP (or of another) with the verdict that lets it share a worker"""
    d.expect("pin_set %s verdict=in-process" % pin_line(p, uri=uri, clap=clap), "resp 0")


def history_of(d, uri):
    """history_get's one word as a dict, or the word itself ('-', 'unavailable')"""
    r = d.send("history_get %s" % uri)
    check(r.startswith("resp 0 "), "history_get answers resp 0: %r" % r)
    word = r[len("resp 0 "):]
    if word in ("-", "unavailable"):
        return word
    return dict(kv.split("=", 1) for kv in word.split(","))


def history_lines(path):
    """(uri, digest, class, {key: value}) of every history line of the file"""
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as f:
        for l in f:
            w = l.split()
            if w and w[0] == "history":
                out.append((w[1], w[2], w[3], dict(kv.split("=", 1) for kv in w[4:])))
    return out


@test
def a_pinned_plugin_leaves_a_record_of_its_windows_alone_and_in_a_group():
    t0 = int(time.time())
    p = Plugins()
    d = p.daemon(conf=history_conf(p))
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        h = wait_for(lambda: (lambda r: r if isinstance(r, dict) and int(r["windows_solo"]) >= 1 else None)(history_of(d, p.clap_uri)),
                     "a window of the plugin alone")
        check(h["digest"] == sha(p.clap), "the record is of the binary its pin holds: %s" % h["digest"])
        check(h["class"] == HISTORY_CLASS, "under the class the setting names: %s" % h["class"])
        check(h["windows_grouped"] == "0" and h["crashed"] == "0" and h["raises_xruns"] == "0", "%s" % h)
        check(0 < float(h["pss_mb_solo"]) < 100, "the worker's Pss was read, in MiB: %s" % h["pss_mb_solo"])
        check(0 <= float(h["cpu_p95_solo"]) <= float(h["cpu_max_solo"]), "cpu p95 %s, max %s" % (h["cpu_p95_solo"], h["cpu_max_solo"]))
        check(t0 <= int(h["first"]) <= int(h["last"]), "first %s, last %s, since %d" % (h["first"], h["last"], t0))
        check(history_of(d, "clap:/nowhere.clap#x") == "-", "a plugin with no pin has no history")
        # the file, written within history_save_s of a change
        lines = wait_for(lambda: history_lines(os.path.join(p.dir, "history")) or None, "the history file")
        check(len(lines) == 1 and lines[0][0] == p.clap_uri and lines[0][1] == sha(p.clap) and lines[0][2] == HISTORY_CLASS,
              "the file holds the record under its key: %s" % lines)
        st = os.stat(os.path.join(p.dir, "history"))
        check(st.st_mode & 0o777 == 0o600, "mode %o" % (st.st_mode & 0o777))
        # a group: the same plugin twice in a pool; the windows of the group are counted apart
        d.expect("remove 0", "resp 0")
        solo = int(history_of(d, p.clap_uri)["windows_solo"])
        d.expect("add %s 1 pool:g" % p.clap_uri, "resp 1")
        d.expect("add %s 2 pool:g" % p.clap_uri, "resp 2")
        h = wait_for(lambda: (lambda r: r if int(r["windows_grouped"]) >= 1 else None)(history_of(d, p.clap_uri)), "a window of the group")
        check(int(h["windows_solo"]) == solo, "the group's windows did not move the solo ones: %d then %s" % (solo, h["windows_solo"]))
    finally:
        d.close()
        p.close()


@test
def crashes_restarts_and_quarantines_are_counted_for_the_plugin_that_earned_them():
    p = Plugins()
    other, other_uri = other_clap(p)
    d = p.daemon(conf=history_conf(p, history_window_s=3600))
    try:
        pin_in_process(p, d)
        pin_in_process(p, d, other_uri, other)
        d.expect("add %s 0 pool:g" % p.clap_uri, "resp 0")
        d.expect("add %s 1 pool:g" % other_uri, "resp 1")
        a, b = history_of(d, p.clap_uri), history_of(d, other_uri)
        check(a == "-" and b == "-", "nothing has happened yet, so there is no record: %s %s" % (a, b))
        mark = d.mark()
        # the second dies just after a reply, in a pool of two: it is the culprit, the first only went down with it
        d.expect("param_set 1 crash 1", "resp 0")
        d.wait_event("instance_quarantined 1 ", since=mark)
        d.wait_up(0)
        a, b = history_of(d, p.clap_uri), history_of(d, other_uri)
        check((a["crashes_grouped"], a["restarts_grouped"], a["quarantines"], a["crashes_solo"]) == ("0", "1", "0", "0"),
              "the member that was not the culprit went down with the group: %s" % a)
        check((b["crashes_grouped"], b["restarts_grouped"], b["quarantines"], b["crashes_solo"]) == ("1", "0", "1", "0"),
              "the culprit crashed in a group and was quarantined: %s" % b)
        check(int(b["last_crash_grouped"]) > 1600000000 and b["last_crash"] == "0", "when: %s" % b)
        check(b["crashed"] == "1" and a["crashed"] == "0", "only the culprit is marked crashed: %s %s" % (a["crashed"], b["crashed"]))
        # the culprit is alone now: its next crash is a crash alone
        # it is moved to a worker of its own and restored there: wait for that restore, or the one below is taken for it
        d.wait_event("instance_restored 1 ", since=mark)
        d.wait_up(1)
        mark = d.mark()
        d.expect("param_set 1 crash 1", "resp 0")
        d.wait_event("instance_restored 1 ", since=mark)
        b = history_of(d, other_uri)
        check((b["crashes_solo"], b["crashes_grouped"], b["restarts_grouped"]) == ("1", "1", "0"), "a crash alone: %s" % b)
        a = history_of(d, p.clap_uri)
        check(a["restarts_grouped"] == "1" and a["crashes_solo"] == "0", "the other plugin is not touched by it: %s" % a)
    finally:
        d.close()
        p.close()


@test
def a_worker_that_dies_after_half_a_window_still_counts_it_and_before_half_does_not():
    p = Plugins()
    d = p.daemon(conf=history_conf(p, history_window_s=4, history_save_s=3600))
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        mark = d.mark()
        d.expect("param_set 0 crash 1", "resp 0")
        d.wait_event("instance_restored 0 ", since=mark)
        h = history_of(d, p.clap_uri)
        check(h["crashes_solo"] == "1" and h["windows_solo"] == "0", "up for less than half a window: not counted: %s" % h)
        # half of four seconds is two: the new worker is up, and a window of it is open; let it pass half
        time.sleep(2.6)
        mark = d.mark()
        d.expect("param_set 0 crash 1", "resp 0")
        d.wait_event("instance_restored 0 ", since=mark)
        h = history_of(d, p.clap_uri)
        check(h["crashes_solo"] == "2" and h["windows_solo"] == "1", "up for more than half a window: counted: %s" % h)
    finally:
        d.close()
        p.close()


@test
def history_clear_deletes_one_plugin_or_all_of_it_and_the_file_follows_at_once():
    p = Plugins()
    other, other_uri = other_clap(p)
    # history_clear answers once its file is on disk: a slow disk holds the answer past a window of a running plugin
    _, env = slow_disk(p, 1500)
    d = p.daemon(conf=history_conf(p, history_save_s=3600), env=env)
    path = os.path.join(p.dir, "history")
    try:
        for uri, clap in ((p.clap_uri, None), (other_uri, other)):
            pin_in_process(p, d, uri if clap else None, clap)
            d.expect("add %s %d own" % (uri, 0 if not clap else 1), "resp %d" % (0 if not clap else 1))
        wait_for(lambda: all(isinstance(history_of(d, u), dict) for u in (p.clap_uri, other_uri)), "both have a window")
        # a plugin still running records its next window while the clear waits for the disk: the cleared one is removed first
        d.expect("remove 0", "resp 0")
        d.expect("history_clear %s" % p.clap_uri, "resp 0")
        check(history_of(d, p.clap_uri) == "-", "the plugin has no history")
        check(isinstance(history_of(d, other_uri), dict), "and the other one is untouched")
        check([l[0] for l in history_lines(path)] == [other_uri], "the file lost the line at once: %s" % history_lines(path))
        d.expect("history_clear all", "resp 0")
        check(history_lines(path) == [], "all of it: %s" % history_lines(path))
        d.expect("history_clear", "resp -902")
        d.expect("history_clear a b", "resp -902")
        d.expect("history_get", "resp -902")
    finally:
        d.close()
        p.close()


@test
def a_history_file_of_another_version_is_neither_read_nor_overwritten_and_the_daemon_runs_on():
    p = Plugins()
    path = os.path.join(p.dir, "history")
    body = "# plugin-hostd history/2\nhistory %s %s %s windows_solo=7\n" % (p.clap_uri, sha(p.clap), HISTORY_CLASS)
    write(path, body.encode())
    d = p.daemon(conf=history_conf(p))
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        check(history_of(d, p.clap_uri) == "unavailable", "the history is unavailable")
        d.expect("history_clear all", "resp -902")
        check("has a version this daemon does not know" in d.log(), "stderr says why: %s" % d.log())
        check(d.holder(0)[1]["state"] == "up", "the plugin runs")
    finally:
        d.close()
    with open(path) as f:
        check(f.read() == body, "the file is as it was")
    p.close()


@test
def with_history_window_s_zero_nothing_is_kept_and_a_plugin_runs_as_before():
    p = Plugins()
    d = p.daemon(conf=history_conf(p, history_window_s=0))
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        check(history_of(d, p.clap_uri) == "unavailable", "no history")
        d.expect("param_set 0 crash 1", "resp 0")
        d.wait_up(0)
        check(not os.path.exists(os.path.join(p.dir, "history")), "no file")
    finally:
        d.close()
        p.close()


@test
def the_history_is_written_when_the_daemon_quits_and_found_again_by_the_next_one():
    p = Plugins()
    path = os.path.join(p.dir, "history")
    d = p.daemon(conf=history_conf(p, history_save_s=3600))
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        wait_for(lambda: isinstance(history_of(d, p.clap_uri), dict) or None, "a window")
        check(not os.path.exists(path), "an hour between saves: nothing written yet")
        d.expect("quit", "resp 0")
        wait_for(lambda: d.proc.poll() is not None, "the daemon to exit")
    finally:
        d.close()
    lines = history_lines(path)
    check(len(lines) == 1 and int(lines[0][3]["windows_solo"]) >= 1, "the quit wrote the record: %s" % lines)
    first = lines[0][3]["first"]
    d = p.daemon(conf=history_conf(p, history_save_s=3600))
    try:
        pin_in_process(p, d)
        h = history_of(d, p.clap_uri)
        check(isinstance(h, dict) and h["first"] == first and h["windows_solo"] == lines[0][3]["windows_solo"],
              "the next daemon reads what the last wrote: %s" % h)
    finally:
        d.close()
        p.close()


@test
def the_history_goes_to_the_xdg_state_home_by_default_and_to_the_machines_class_unless_host_class_says_otherwise():
    p = Plugins()
    state = os.path.join(p.dir, "xdg")
    d = p.daemon(conf=history_conf(p, history_file=None, host_class=None, history_save_s=3600), env={"XDG_STATE_HOME": state})
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        h = wait_for(lambda: (lambda r: r if isinstance(r, dict) else None)(history_of(d, p.clap_uri)), "a window")
        arch = subprocess.check_output(["uname", "-m"], text=True).strip()
        cls = h["class"].split("/")
        check(cls[0] == arch and len(cls) == 3, "arch/cores/clock of this machine: %s" % h["class"])
        d.expect("quit", "resp 0")
        wait_for(lambda: d.proc.poll() is not None, "the daemon to exit")
    finally:
        d.close()
    lines = history_lines(os.path.join(state, "plugin-hostd", "history"))
    check(len(lines) == 1 and lines[0][2] == h["class"], "$XDG_STATE_HOME/plugin-hostd/history: %s" % lines)
    p.close()
    bad = Plugins()
    try:
        d = bad.daemon(conf=history_conf(bad, host_class="two words"))
    except Fail:
        d = None
    check(d is None, "a host class with white space stops the daemon")
    bad.close()


@test
def a_window_in_which_the_members_of_a_worker_changed_is_not_counted():
    p = Plugins()
    other, other_uri = other_clap(p)
    d = p.daemon(conf=history_conf(p, history_window_s=4, history_save_s=3600))
    try:
        pin_in_process(p, d)
        pin_in_process(p, d, other_uri, other)
        d.expect("add %s 0 pool:g" % p.clap_uri, "resp 0")
        t0 = time.monotonic()
        time.sleep(2.4)
        d.expect("add %s 1 pool:g" % other_uri, "resp 1")
        # the window that began with one member would have closed at four seconds with two: it was dropped, and a new one
        # began when the second came, to close at six
        time.sleep(max(0, 4.8 - (time.monotonic() - t0)))
        check(history_of(d, p.clap_uri) == "-" and history_of(d, other_uri) == "-",
              "no window closed on a pool whose members changed: %s %s" % (history_of(d, p.clap_uri), history_of(d, other_uri)))
        h = wait_for(lambda: (lambda r: r if isinstance(r, dict) else None)(history_of(d, p.clap_uri)), "the window of the two")
        check(h["windows_grouped"] == "1" and h["windows_solo"] == "0", "it is a window of a group: %s" % h)
    finally:
        d.close()
        p.close()


def history_windows(d, uri):
    """the windows the plugin has, alone and in a group"""
    h = history_of(d, uri)
    return int(h["windows_solo"]) + int(h["windows_grouped"]) if isinstance(h, dict) else 0


def worker_writes_xruns(d, uri, inst, count):
    """the worker of the instance writes `xruns <count>` as the fake is told to, and the call returns when two windows of the
    plugin have closed since: the second began after the line, so the line is inside a window that is folded by then"""
    before = history_windows(d, uri)
    d.expect("param_get %d xruns=%s" % (inst, count), "resp 0 0")
    wait_for(lambda: history_windows(d, uri) >= before + 2, "two windows after xruns %s" % count, timeout=15.0, timing=True)


@test
def a_window_in_which_the_count_of_xruns_rose_is_counted_once_for_the_plugin_alone():
    p = Plugins()
    d = p.daemon(conf=history_conf(p))
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        wait_for(lambda: history_windows(d, p.clap_uri) >= 2 or None, "two windows")
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "0" and h["xrun_windows_grouped"] == "0",
              "a worker that wrote no count had no xruns: %s" % h)
        worker_writes_xruns(d, p.clap_uri, 0, 5)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "0", "the first count is where the daemon begins to look, not xruns: %s" % h)
        worker_writes_xruns(d, p.clap_uri, 0, 8)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "1" and h["xrun_windows_grouped"] == "0", "3 xruns in a window are one window, alone: %s" % h)
        worker_writes_xruns(d, p.clap_uri, 0, 8)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "1", "the same count again is no new xrun, the count is the worker's since it started: %s" % h)
        worker_writes_xruns(d, p.clap_uri, 0, 11)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "2", "3 more are the next window: %s" % h)
        # lines that are not a count: none of them moves the baseline or counts
        for bad in ("14x", "-5", "abc", "99999999999999999999999"):
            d.expect("param_get 0 xruns=%s" % bad, "resp 0 0")
        before = history_windows(d, p.clap_uri)
        wait_for(lambda: history_windows(d, p.clap_uri) >= before + 2, "two windows after the lines that are no count", timeout=15.0, timing=True)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "2", "a line that is not a whole number counts nothing: %s" % h)
        worker_writes_xruns(d, p.clap_uri, 0, 12)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "3", "and the baseline was where it was: %s" % h)
    finally:
        d.close()
        p.close()


@test
def a_worker_that_restarts_begins_its_xruns_count_again_and_its_first_count_is_a_baseline_again():
    p = Plugins()
    d = p.daemon(conf=history_conf(p))
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        wait_for(lambda: history_windows(d, p.clap_uri) >= 1 or None, "a window")
        worker_writes_xruns(d, p.clap_uri, 0, 2)
        worker_writes_xruns(d, p.clap_uri, 0, 3)
        check(history_of(d, p.clap_uri)["xrun_windows_solo"] == "1", "one window of xruns before the restart: %s" % history_of(d, p.clap_uri))
        mark = d.mark()
        d.expect("param_set 0 crash 1", "resp 0")
        d.wait_event("instance_restored 0 ", since=mark)
        d.wait_up(0)
        # the new process counts from zero: 40 is its first count, above the 3 the old one ended at
        worker_writes_xruns(d, p.clap_uri, 0, 40)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "1", "the restarted worker's first count is a baseline, not 37 more xruns: %s" % h)
        worker_writes_xruns(d, p.clap_uri, 0, 41)
        h = history_of(d, p.clap_uri)
        check(h["xrun_windows_solo"] == "2", "and its next is counted: %s" % h)
    finally:
        d.close()
        p.close()


@test
def the_xruns_of_a_worker_of_two_are_a_window_of_each_member_in_a_group_and_none_alone():
    p = Plugins()
    other, other_uri = other_clap(p)
    d = p.daemon(conf=history_conf(p))
    try:
        pin_in_process(p, d)
        pin_in_process(p, d, other_uri, other)
        d.expect("add %s 0 pool:g" % p.clap_uri, "resp 0")
        d.expect("add %s 1 pool:g" % other_uri, "resp 1")
        wait_for(lambda: history_windows(d, p.clap_uri) >= 1 or None, "a window of the two")
        worker_writes_xruns(d, p.clap_uri, 0, 1)
        worker_writes_xruns(d, p.clap_uri, 0, 4)
        for uri in (p.clap_uri, other_uri):
            h = history_of(d, uri)
            check(h["xrun_windows_grouped"] == "1" and h["xrun_windows_solo"] == "0",
                  "every member of the worker has the window, in the grouped count: %s %s" % (uri, h))
    finally:
        d.close()
        p.close()


@test
def xruns_in_a_window_dropped_because_the_members_changed_are_nobodys():
    p = Plugins()
    other, other_uri = other_clap(p)
    d = p.daemon(conf=history_conf(p, history_window_s=2))
    try:
        pin_in_process(p, d)
        pin_in_process(p, d, other_uri, other)
        d.expect("add %s 0 pool:g" % p.clap_uri, "resp 0")
        wait_for(lambda: history_windows(d, p.clap_uri) >= 1 or None, "a window")
        worker_writes_xruns(d, p.clap_uri, 0, 1)
        # just after a window closed: the count rises, and the second member comes, inside the next one
        before = history_windows(d, p.clap_uri)
        wait_for(lambda: history_windows(d, p.clap_uri) > before or None, "the next window to close", timeout=15.0, timing=True)
        d.expect("param_get 0 xruns=4", "resp 0 0")
        d.expect("add %s 1 pool:g" % other_uri, "resp 1")
        grouped = int(history_of(d, p.clap_uri)["windows_grouped"])
        wait_for(lambda: int(history_of(d, p.clap_uri)["windows_grouped"]) >= grouped + 2 or None, "two windows of the two", timeout=15.0, timing=True)
        for uri in (p.clap_uri, other_uri):
            h = history_of(d, uri)
            check(h["xrun_windows_grouped"] == "0" and h["xrun_windows_solo"] == "0",
                  "the window the xruns came in was dropped with the change of members, and no later one has them: %s %s" % (uri, h))
    finally:
        d.close()
        p.close()


@test
def an_lv2_plugins_record_is_under_its_library_with_or_without_the_prefix():
    p = Plugins()
    # history_clear answers once its file is on disk: a slow disk holds the answer past a window of the running plugin
    _, env = slow_disk(p, 1500)
    d = p.daemon(conf=history_conf(p, lv2_worker="mod-host"), env=env)
    try:
        d.expect(p.lv2_pin(), "resp 0")
        d.expect("add lv2:%s 0 own" % LV2_URI, "resp 0")
        h = wait_for(lambda: (lambda r: r if isinstance(r, dict) else None)(history_of(d, "lv2:" + LV2_URI)), "a window")
        check(h["digest"] == sha(os.path.join(p.bundle, "pinned.so")), "the library, between two Turtle files in the pin: %s" % h["digest"])
        check(history_of(d, LV2_URI)["digest"] == h["digest"], "with or without the lv2: prefix")
        # a plugin still running records its next window while the clear waits for the disk: it is removed first
        d.expect("remove 0", "resp 0")
        d.expect("history_clear lv2:%s" % LV2_URI, "resp 0")
        check(history_of(d, LV2_URI) == "-", "and cleared by either")
    finally:
        d.close()
        p.close()


# only `make test-plan-refused` has the daemon whose joint world cannot be built (tests/world_refuse.c)
if os.environ.get("PLUGIN_HOSTD_WORLD_REFUSE"):
    @test
    def a_refused_plan_shorter_than_the_one_before_it_keeps_every_segment():
        programs = Programs()
        p = Plugins()
        d = p.daemon(conf=programs.conf(lv2_worker="omx-clap-host", pin_mode="first-use", **DOWN_CONF),
                     env={"FAKE_CHAIN_MEMBERS": "2"})
        try:
            for n in (1, 2, 3, 4):
                d.expect(pin_n(p, n, "in-process"), "resp 0")
                d.expect("add %s %d" % (clap_n(p, n), n), "resp %d" % n)
                d.wait_up(n)
            down(d, (1, 2, 3, 4))
            expect_plan(d, "plan 1 1 2 3 4", "resp 0 1,2;3,4")
            d.wait_event("chain_formed 1.0 ")
            d.wait_event("chain_formed 1.1 ")
            d.expect(p.lv2_pin() + " verdict=in-process", "resp 0")
            for i in (8, 9):
                d.expect("add %s %d" % (LV2_URI, i), "resp %d" % i)
            d.expect("plan 1 8 9", resp("PLACEMENT_INVALID"))
            check(sorted(w["inst"] for w in plan_of(d, 1).values()) == [[1, 2], [3, 4]], "the segments that ran still run: %s" % d.workers())
            r = d.send("plan_get 1")
            check("8:plan-refused:" in r, "plan_get says why: %s" % r)
            d.expect("plan_clear 1", "resp 0")
        finally:
            d.close()
            p.close()
            programs.close()


@test
def a_plugin_in_a_folder_with_a_space_is_one_quoted_word_in_add_pin_set_and_a_pins_d_line():
    """the protocol's word is a bare word or a quoted one (a path may hold spaces): add, pin_set and the pin lines read
    "clap:/p/My Plugins/x.clap#id" as one word, the quotes are no part of the uri, and what the daemon writes (the worker's
    add, the store) is that word quoted again. The plain spelling, its path as it is (the codec's pin_key): the codec's
    own address (p.clap_uri) encodes the space and is one bare word already"""
    p = Plugins(folder="My Plugins")
    quoted = '"%s"' % pin_key(p.clap_uri)
    check(" " in quoted, "the uri this test quotes holds the folder's space: %s" % quoted)
    try:
        d = p.daemon(conf={"pin_mode": "strict"})
        try:
            # pin_set takes the quoted uri as one word; before, it was cut at the space and answered -902
            d.expect(p.clap_pin().replace(p.clap_uri, quoted, 1), "resp 0")
            d.expect("add %s 0" % quoted, "resp 0")
            sent = p.verbs("add")
            check(sent == ["add %s 0" % quoted], "the worker is given the uri as one quoted word: %r" % sent)
            # the same without the space is a quoted word too, and its quotes are not part of the uri
            d.expect("pin_clear %s" % quoted, "resp 0")
            d.expect("add %s 1" % quoted, resp("PIN_ABSENT"))
        finally:
            d.close()
        # first-use learns the pin, writes it to the store with the uri quoted, and a strict daemon reads it back
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            d.expect("add %s 2" % quoted, "resp 2")
        finally:
            d.close()
        with open(p.store) as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        check(len(lines) == 1 and lines[0].startswith("pin_set %s " % quoted),
              "the store holds the uri as one quoted word: %s" % lines)
        d = p.daemon(conf={"pin_mode": "strict"})
        try:
            d.expect("add %s 3" % quoted, "resp 3")
        finally:
            d.close()
        # a pins.d line, without the verb, reads the same
        pins_d(p, {"10-p.pins": ['%s omx-fault.clap=%s %s' % (quoted, sha(p.clap), fake_layout())]})
        os.unlink(p.store)
        d = p.daemon(conf={"pin_mode": "strict"})
        try:
            d.expect("add %s 4" % quoted, "resp 4")
        finally:
            d.close()
    finally:
        p.close()


@test
def a_plugin_in_a_folder_with_a_backslash_and_a_quote_is_the_same_plugin_after_the_store_is_read_back():
    """a path may hold a space, a backslash and a quote at once; each is one character of the word the controller writes
    (\\\\ and \\"), and the store's line, written and read back by the daemon, names the same plugin"""
    p = Plugins(folder='My \\ "Plugins\\"')
    quoted = '"%s"' % pin_key(p.clap_uri).replace("\\", "\\\\").replace('"', '\\"')
    try:
        d = p.daemon(conf={"pin_mode": "first-use"})
        try:
            d.expect("add %s 2" % quoted, "resp 2")
        finally:
            d.close()
        with open(p.store) as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        check(len(lines) == 1 and lines[0].startswith("pin_set %s " % quoted),
              "the store holds the uri as the controller writes it: %s" % lines)
        d = p.daemon(conf={"pin_mode": "strict"})
        try:
            d.expect("add %s 3" % quoted, "resp 3")
        finally:
            d.close()
    finally:
        p.close()


@test
def a_quoted_uri_without_a_space_is_the_uri_and_not_a_name_with_quotes():
    p = Plugins()
    try:
        d = p.daemon(conf={"pin_mode": "strict"})
        try:
            d.expect(p.clap_pin().replace(p.clap_uri, '"%s"' % p.clap_uri, 1), "resp 0")
            d.expect('add "%s" 0' % p.clap_uri, "resp 0")
            d.expect("add %s 1" % p.clap_uri, "resp 1")
        finally:
            d.close()
    finally:
        p.close()



# ---------------------------------------------------------------- the writer: the loop never waits on the disk

SLOW_FSYNC = os.path.abspath(os.environ.get("SLOW_FSYNC", os.path.join(os.path.dirname(FAKE), "slow-fsync.so")))


def slow_disk(p, ms, hold=False):
    """the env of a daemon whose every fsync takes ms milliseconds (tests/slow_fsync.c), and the file that says when one
    is in flight. With hold, every fsync also waits while the file FSYNC_HOLD (returned third) exists: a test that needs a
    write to be in flight at a moment of its choosing holds the disk, does its thing and removes the file, instead of racing
    a delay against a loaded host (#130: the positive control "writes wait" lost that race). A shim that is not built is a
    failure, never a skip"""
    if not os.path.exists(SLOW_FSYNC):
        raise Fail("the slow-fsync shim %s is not built: make tests/slow-fsync.so" % SLOW_FSYNC)
    mark = os.path.join(p.dir, "fsync.mark")
    env = {"LD_PRELOAD": SLOW_FSYNC, "FSYNC_DELAY_MS": str(ms), "FSYNC_MARK": mark}
    if not hold:
        return mark, env
    held = os.path.join(p.dir, "fsync.hold")
    with open(held, "w"):
        pass
    env["FSYNC_HOLD"] = held
    return mark, env, held


def in_flight(mark):
    """an fsync has begun and not ended"""
    if not os.path.exists(mark):
        return False
    with open(mark) as f:
        words = f.read().split()
    return words.count("begin") > words.count("end")


def third_clap(p):
    path = os.path.join(os.path.dirname(p.clap), "omx-third.clap")
    write(path, b"a third clean build")
    return path, clap_address(path, "org.openmixer.third")


@test
def a_save_on_a_slow_disk_leaves_every_command_answered_at_once():
    """the history is written by the writer: while its fsync takes seconds, worker_list still answers within a second"""
    p = Plugins()
    mark, env = slow_disk(p, 4000)
    d = p.daemon(conf=history_conf(p), env=env)
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        wait_for(lambda: in_flight(mark) or None, "a history save in flight", timeout=20.0, timing=True)
        t0 = time.monotonic()
        workers = d.workers()
        took = time.monotonic() - t0
        busy = in_flight(mark)
        check_timing(took < 1.0, "worker_list answered in %.2f s while a save waited on the disk" % took)
        check(busy, "the save was still in flight when it answered")
        check(len(workers) == 1, "and it answered the workers: %s" % workers)
    finally:
        d.close()
        p.close()


@test
def a_verb_that_promises_its_file_answers_once_the_file_is_on_disk():
    """history_clear says the file holds the change: its reply waits for the writer, and the file is rewritten by then"""
    p = Plugins()
    path = os.path.join(p.dir, "history")
    mark, env = slow_disk(p, 1500)
    d = p.daemon(conf=history_conf(p), env=env)
    try:
        pin_in_process(p, d)
        d.expect("add %s 0 own" % p.clap_uri, "resp 0")
        wait_for(lambda: len(history_lines(path)) == 1 or None, "a saved record", timeout=30.0, timing=True)
        # no more windows: the record the clear removes is the last one
        d.expect("remove 0", "resp 0")
        wait_for(lambda: not in_flight(mark) or None, "the saves to land", timeout=30.0, timing=True)
        t0 = time.monotonic()
        d.expect("history_clear all", "resp 0")
        took = time.monotonic() - t0
        check(history_lines(path) == [], "the reply came with the file already rewritten: %s" % history_lines(path))
        check(took >= 1.0, "the reply waited for the write (%.2f s)" % took)
    finally:
        d.close()
        p.close()


@test
def an_answer_that_waits_for_the_disk_goes_out_when_its_write_has_landed():
    """the reload waits for the learned pin's write, and is answered when that has landed: the daemon's next tick, a minute
    away here, is not waited for. While it waits the daemon looks at the write alone and makes no tick more (a tick asks
    once for every child, which the shim counts)"""
    if not os.path.exists(WAITID_COUNT):
        raise Fail("the waitid shim %s is not built: make tests/waitid-count.so" % WAITID_COUNT)
    p = Plugins()
    mark, env, held = slow_disk(p, 0, hold=True)
    counter = os.path.join(p.dir, "waitid.count")
    with open(counter, "wb") as f:
        f.write(b"\0" * 24)
    env = {**env, "LD_PRELOAD": env["LD_PRELOAD"] + ":" + WAITID_COUNT, "WAITID_COUNT": counter}

    def ticks():
        with open(counter, "rb") as f:
            return struct.unpack("@2l", f.read(16))[1]
    d = p.daemon(conf={"pin_mode": "first-use", "idle_ms": 60000}, env=env)
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        wait_for(lambda: in_flight(mark), "positive control: the pin's write is in flight")
        before = ticks()
        check(before > 0, "positive control: a tick asks for every child")
        d.sock.sendall(b"pin_reload\0")
        d.sock.settimeout(0.5)
        try:
            check(False, "the reload was answered while the write waited for the disk: %r" % d.sock.recv(64))
        except TimeoutError:
            made = ticks() - before
            check(made <= 2, "half a second of waiting made no tick but the command's own: %d" % made)
            os.unlink(held)
        d.sock.settimeout(REPLY_TIMEOUT)
        check(d.sock.recv(64) == b"resp 0\0", "the reload is answered with no tick and no other command")
    finally:
        if os.path.exists(held):
            os.unlink(held)
        d.close()
        p.close()


@test
def a_reload_after_a_learned_pin_reads_the_store_that_holds_it():
    """pin_reload reads the store back: it waits for the store's write the add handed over, so it never reads the
    older store and the learned pin is not lost"""
    p = Plugins()
    other, other_uri = other_clap(p)
    mark, env = slow_disk(p, 2000)
    d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
    try:
        d.expect("add %s 0" % p.clap_uri, "resp 0")
        # the add no longer starts a worker (R-112), so it returns before the writer's thread has begun the fsync: the
        # control waits for it to begin, which it does as the 2 s fsync the reload must outwait
        wait_for(lambda: in_flight(mark), "positive control: the store's write is in flight when the reload comes")
        d.expect("pin_reload", "resp 0")
        # the next learned pin's write holds what the reload left in memory
        d.expect("add %s 1" % other_uri, "resp 1")
        d.expect("quit", "resp 0")
        wait_for(lambda: d.proc.poll() is not None, "the daemon to exit", timeout=30.0, timing=True)
    finally:
        d.close()
    uris = [l[1] for l in store_lines(p) if len(l) > 1]
    check(p.clap_uri in uris and other_uri in uris, "the store holds both learned pins: %s" % store_lines(p))
    p.close()


@test
def quit_with_three_writes_waiting_leaves_all_three_on_disk():
    """quit drains the writer: three learned pins whose writes wait on a slow disk are all in the store after the exit"""
    p = Plugins()
    other, other_uri = other_clap(p)
    third, third_uri = third_clap(p)
    mark, env, held = slow_disk(p, 200, hold=True)   # the disk is HELD, not merely slow: the first write waits until the test lets go
    d = p.daemon(conf={"pin_mode": "first-use"}, env=env)
    try:
        for n, uri in enumerate((p.clap_uri, other_uri, third_uri)):
            d.expect("add %s %d" % (uri, n), "resp %d" % n)
        wait_for(lambda: in_flight(mark), "the first write to reach the held disk")
        check(in_flight(mark), "positive control: writes wait when the quit comes")
        d.expect("quit", "resp 0")
        os.unlink(held)
        wait_for(lambda: d.proc.poll() is not None, "the daemon to exit", timeout=30.0, timing=True)
    finally:
        if os.path.exists(held):
            os.unlink(held)
        d.close()
    uris = [l[1] for l in store_lines(p) if len(l) > 1]
    check(all(u in uris for u in (p.clap_uri, other_uri, third_uri)), "all three learned pins: %s" % store_lines(p))
    p.close()



@test
def while_a_promised_write_waits_the_daemon_still_supervises_and_reports_at_once():
    """the daemon serves one controller at a time (the protocol library's socket loop), so a promised write holds only
    that controller's later replies: the rest of the daemon goes on. A worker killed while history_clear waits on a slow
    disk is said dead on the feedback port and respawned within a second, and the reply comes after, in its turn"""
    p = Plugins()
    path = os.path.join(p.dir, "history")
    mark, env = slow_disk(p, 4000)
    write(path, ("# plugin-hostd history/1\nhistory %s %s %s windows_solo=7\n" % (p.clap_uri, sha(p.clap), HISTORY_CLASS)).encode())
    d = daemon(conf=history_conf(p, history_save_s=3600), env=env)
    try:
        d.expect("add fake:a 0", "resp 0")
        key, w = d.holder(0)
        since = d.mark()
        d.sock.sendall(b"history_clear all\0")
        wait_for(lambda: in_flight(mark) or None, "the clear's write in flight", timeout=10.0, timing=True)
        t0 = time.monotonic()
        os.kill(w["pid"], signal.SIGKILL)
        d.wait_event("worker_died %s " % key, since=since)
        d.wait_event("instance_restored 0 ", since=since)
        took = time.monotonic() - t0
        busy = in_flight(mark)
        check_timing(took < 1.0, "the death was said and the worker respawned in %.2f s while the write waited" % took)
        check(busy, "the write was still in flight then")
        d.sock.settimeout(30)
        buf = b""
        while b"\0" not in buf:
            chunk = d.sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        check(buf.split(b"\0")[0] == b"resp 0", "history_clear answered once its write landed: %r" % buf)
        check(history_lines(path) == [], "and the record is gone: %s" % history_lines(path))
    finally:
        d.close()
        p.close()


# the packages the daemon does not start beside an older one of (src/floors.c, plugin-hostd#508): by rpm and by deb name
FLOORED = {"rpm": ("omx-clap-contract", "plugin-hostd-protocol", "omx-panel-db"),
           "deb": ("omx-clap-contract", "libplugin-hostd-protocol0", "libomx-panel-db0")}


class Packages:
    """a machine's package managers, faked: the directory alone on PATH holds an rpm, a dpkg-query, both or neither, which
    answer for every package of packaging/deps.txt. A package is installed at its floor unless `versions` names another
    version for it, None for one that is not installed. A deb's version carries an epoch and a revision, as one does"""

    def __init__(self, family, versions=None, status="installed"):
        self.dir = tempfile.mkdtemp(prefix="plugin-hostd-packages.")
        self.floor = {}
        column = {"rpm": 0, "deb": 1}
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "packaging", "deps.txt")) as f:
            for row in (line.split() for line in f if line.strip() and not line.startswith("#")):
                self.floor[row[column.get(family, 0)]] = row[2]
        if family == "rpm":
            self._write("rpm", "%s installed %s", versions, "", "")
        elif family == "deb":
            self._write("dpkg-query", "%s " + status + " %s", versions, "1:", "-1+deb13u0omx1")
        elif family == "fails":
            write(os.path.join(self.dir, "rpm"), b"#!/bin/sh\nexit 1\n")
            os.chmod(os.path.join(self.dir, "rpm"), 0o755)

    def _write(self, program, line, versions, before, after):
        """a script of the shell's own words: PATH holds nothing else"""
        installed = dict(self.floor, **(versions or {}))
        cases = "".join("%s) echo '%s' ;;\n" % (n, line % (n, before + v + after)) for n, v in installed.items() if v is not None)
        text = "#!/bin/sh\nshift 3\nfor p; do case $p in\n%s*) echo \"package $p is not installed\" ;;\nesac; done\n" % cases
        write(os.path.join(self.dir, program), text.encode())
        os.chmod(os.path.join(self.dir, program), 0o755)

    def refused(self):
        """(exit status, what the daemon says of it) of a daemon started on this machine"""
        rc, out = start_refused({}, env={"PATH": self.dir})
        return rc, [line for line in out.splitlines() if "not started" in line], out

    def starts(self):
        """the log of a daemon that got ready on this machine"""
        d = daemon(env={"PATH": self.dir})
        try:
            return d.log()
        finally:
            d.close()

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def older_than(floor):
    """the version just before a floor, 0.41.99 for 0.42.0"""
    n = [int(x) for x in floor.split(".")]
    last = max(i for i, x in enumerate(n) if x)
    return ".".join(str(x) for x in n[:last] + [n[last] - 1] + [99] * (len(n) - last - 1))


@test
def a_package_older_than_the_daemon_needs_refuses_the_start_and_is_named():
    for family, names in FLOORED.items():
        for name in names:
            p = Packages(family)
            floor, old = p.floor[name], older_than(p.floor[name])
            p.close()
            p = Packages(family, {name: old})
            try:
                rc, said, out = p.refused()
                check(rc == 78 and len(said) == 1, "%s %s: exit 78 and one line: %s %s" % (name, old, rc, out))
                check("%s %s" % (name, old if family == "rpm" else "1:" + old) in said[0] and
                      "%s or later is needed" % floor in said[0], "it names %s, %s and %s: %s" % (name, old, floor, said))
                check(said[0].count("is needed") == 1, "and no package that is new enough: %s" % said)
            finally:
                p.close()


@test
def the_exact_floor_of_every_package_starts_the_daemon_and_a_later_version_too():
    for family, names in FLOORED.items():
        # 0.100.0 is later than any 0.x floor here, and before it as text
        for versions in ({}, dict.fromkeys(names, "0.100.0")):
            p = Packages(family, versions)
            try:
                log = p.starts()
                check("not started" not in log and "not compared" not in log, "%s %s: %s" % (family, versions, log))
            finally:
                p.close()


@test
def a_package_that_is_not_installed_refuses_the_start_with_its_own_words():
    for family, names in FLOORED.items():
        for name in names:
            p = Packages(family, {name: None})
            try:
                rc, said, out = p.refused()
                check(rc == 78 and len(said) == 1 and "%s is not installed, %s or later is needed" % (name, p.floor[name]) in said[0],
                      "%s: exit 78 and the package named as not installed: %s %s" % (name, rc, out))
            finally:
                p.close()


@test
def one_line_names_every_package_that_refuses_the_start():
    old, gone = FLOORED["rpm"][0], FLOORED["rpm"][2]
    p = Packages("rpm", {old: "0.38.2", gone: None})
    try:
        rc, said, out = p.refused()
        check(rc == 78 and len(said) == 1 and old + " 0.38.2 is installed" in said[0] and gone + " is not installed" in said[0],
              "both in one line: %s %s" % (rc, out))
    finally:
        p.close()


@test
def a_removed_deb_whose_settings_remain_is_not_installed():
    # dpkg lists it with its last version; every package is in that state here, so none is known and none is compared
    p = Packages("deb", status="config-files")
    try:
        check("were not compared" in p.starts(), "a package that is only its settings files is not taken for installed")
    finally:
        p.close()


@test
def versions_no_package_manager_knows_are_said_not_to_be_compared():
    for family in ("none", "fails"):
        p = Packages(family)
        try:
            log = p.starts()
            check(len([l for l in log.splitlines() if "were not compared" in l]) == 1 and
                  all(n + " " + p.floor[n] in log for n in FLOORED["rpm"]), "%s: one line says so, with what is needed: %s" % (family, log))
        finally:
            p.close()


def worker_files(d):
    """the logs and the narrowed worlds under the daemon's runtime directory"""
    return sorted(n for n in os.listdir(os.path.join(d.tmp, "plugin-hostd", str(d.proc.pid)))
                  if re.match(r"(w\d+\.log|world-w\d+)$", n))


@test
def a_worker_whose_last_plugin_left_ends_while_the_daemon_goes_on():
    """a remove is answered when the worker gave the plugin up, not when its process ended: a scene of single processes
    goes without a wait for each. The same instance is added again meanwhile, in a process of its own; the ones that left
    are reaped and their logs go, no crash is told, and a daemon that ends leaves none of them. A file holds the workers: one
    asked to end stays while it exists, past the SIGTERM the kernel sends it when the daemon dies, so only the daemon's own
    wait and kill end the last one"""
    held = tempfile.mkdtemp()
    hold = os.path.join(held, "hold")
    open(hold, "w").close()
    d = daemon(env={"FAKE_LEAVE_HOLD": hold})
    try:
        for n in range(3):
            d.expect("add fake:a %d" % n, "resp %d" % n)
        pids = [d.holder(n)[1]["pid"] for n in range(3)]
        mark = d.mark()
        start = time.monotonic()
        for n in range(3):
            d.expect("remove %d" % n, "resp 0")
        took = time.monotonic() - start
        check(took < 1.4, "three removes are answered before one process has ended: %.2f s" % took)
        check(all(alive(p) for p in pids), "the processes are still ending")
        check(d.workers() == {}, "and the daemon holds no worker of theirs")
        d.expect("add fake:a 0", "resp 0")
        new = d.holder(0)[1]["pid"]
        check(new not in pids, "the instance is back in another process")
        os.unlink(hold)
        wait_for(lambda: not any(str(p) in children_of(d.proc.pid) for p in pids), "the ended processes are reaped")
        wait_for(lambda: len({re.sub(r"\D", "", n) for n in worker_files(d)}) == 1, "their files go with them: %s" % worker_files(d))
        d.expect("param_set 0 gain 0.2500", "resp 0")
        check(not any(e.startswith("worker_died") for e in d.events[mark:]), "no crash is told")
        open(hold, "w").close()
        d.expect("remove 0", "resp 0")
        check(alive(new), "the last process is still ending when the daemon is told to end")
        d.proc.terminate()
        d.proc.wait(20)
        check(not alive(new), "a daemon that ends leaves no process that was still ending")
    finally:
        d.close()
        shutil.rmtree(held)     # a process the daemon left ends now


@test
def a_worker_let_go_that_does_not_end_is_killed_when_its_grace_has_passed():
    d = daemon(env={"FAKE_LEAVE_MS": "30000"})
    try:
        d.expect("add fake:a 0", "resp 0")
        pid = d.holder(0)[1]["pid"]
        start = time.monotonic()
        d.expect("remove 0", "resp 0")
        wait_for(lambda: str(pid) not in children_of(d.proc.pid), "it is killed and reaped", 8)
        took = time.monotonic() - start
        check(1.9 < took < 15, "after its grace and not before: %.2f s" % took)
        wait_for(lambda: worker_files(d) == [], "its log is gone")
    finally:
        d.close()


@test
def a_daemon_that_ends_gives_all_its_workers_one_grace_together():
    """a service manager gives the daemon's end a limit of its own: with four workers stuck in a plugin the end takes the
    grace of one, not of four, and none is left"""
    d = daemon(env={"FAKE_LEAVE_MS": "30000"})
    pids = []
    try:
        for n in range(4):
            d.expect("add fake:a %d" % n, "resp %d" % n)
        pids = [d.holder(n)[1]["pid"] for n in range(4)]
        check(len(set(pids)) == 4, "each plugin has a process of its own")
        start = time.monotonic()
        d.proc.terminate()
        d.proc.wait(20)
        took = time.monotonic() - start
        check(1.9 < took < 4, "the end takes one grace: %.2f s" % took)
        check(not any(alive(p) for p in pids), "and leaves no worker")
    finally:
        d.close()


# PLUGIN_HOSTD_TESTS=store runs the store tests alone (tests/store_tests.py derives them from this file): what
# plugin-hostd-store-tests runs over a consumer's reader. Any other value is refused by name, never read as "all"
if os.environ.get("PLUGIN_HOSTD_TESTS"):
    import store_tests
    if os.environ["PLUGIN_HOSTD_TESTS"] != "store":
        sys.exit("PLUGIN_HOSTD_TESTS=%s: the one set is 'store'" % os.environ["PLUGIN_HOSTD_TESTS"])
    with open(os.path.abspath(__file__), encoding="utf-8") as _f:
        _store = set(store_tests.names(_f.read()))
    TESTS[:] = [t for t in TESTS if t[0] in _store]
    print("the store tests: %d of this suite's tests write a qualification store" % len(TESTS), flush=True)

sys.exit(run_tests(TESTS))
