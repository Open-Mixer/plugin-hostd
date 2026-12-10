# SPDX-License-Identifier: GPL-3.0-or-later
# The pool tests/sabotage.py runs its arms in. An arm is one broken line, one rebuild, one test; arms share nothing but the
# read-only checkout, so they run side by side, and what they print comes out in the order of the table, whichever
# finishes first.
import multiprocessing, os, shutil, subprocess
from concurrent.futures import ProcessPoolExecutor

# every slot owns this many ports below the range the kernel hands out for bind(0) (32768 and up), starting here:
# two arms never draw the same one, and neither draws one an arm of the unbroken kind already holds
PORT_BASE = 20000
PORTS_PER_SLOT = 200
MAX_JOBS = (32768 - PORT_BASE) // PORTS_PER_SLOT


class Failed(str):
    """the FAIL line of an arm whose command exited non-zero: what the pool emits for that arm in place of its result"""


def failure_line(label, e):
    """the FAIL line for an arm whose command (a CalledProcessError e) exited non-zero: the command, its exit code and its stderr"""
    cmd = e.cmd if isinstance(e.cmd, str) else " ".join(str(c) for c in e.cmd)
    err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
    err = " | ".join(line.strip() for line in err.strip().splitlines() if line.strip())
    return Failed("FAIL %s: `%s` exited %d%s" % (label, cmd, e.returncode, ": " + err if err else " with no stderr"))


def jobs_from(env, cpus=None):
    """SABOTAGE_JOBS, else min(the cores this process may run on, 8); never under 1, never over what the ports allow"""
    if cpus is None:
        cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    raw = env.get("SABOTAGE_JOBS")
    if raw:
        if not raw.isdigit() or int(raw) < 1:
            raise SystemExit("SABOTAGE_JOBS must be a whole number of 1 or more, not '%s'" % raw)
        return min(int(raw), MAX_JOBS)
    return max(1, min(cpus, 8))


def shard_from(env):
    """SABOTAGE_SHARD=<k>/<n> as (k, n), 1 <= k <= n; unset is (1, 1), the whole table. Anything else is refused by
    name: a shard that read as no shard would run every arm, or none, and say ok"""
    raw = env.get("SABOTAGE_SHARD")
    if not raw:
        return 1, 1
    k, sep, n = raw.partition("/")
    if not sep or not k.isdigit() or not n.isdigit() or not 1 <= int(k) <= int(n):
        raise SystemExit("SABOTAGE_SHARD must be <k>/<n> with 1 <= k <= n, not '%s'" % raw)
    return int(k), int(n)


def shards(kinds, n):
    """the shard (1 .. n) of each arm of the table, from the arms' kinds alone, never the environment: every shard job
    cuts the same table the same way. The arms of each kind are dealt round the shards in the order of the table, each
    kind starting one shard on from the kind before it, so a kind's heavy rebuilds, and the jack arms that run one at a
    time, spread over every shard. Every arm lands in exactly one shard."""
    first, dealt, out = {}, {}, []
    for kind in kinds:
        if kind not in first:
            first[kind] = len(first)
        out.append((first[kind] + dealt.get(kind, 0)) % n + 1)
        dealt[kind] = dealt.get(kind, 0) + 1
    return out


def arm_tree(work, index):
    """the directory arm number `index` of the table builds and breaks in: its own, never another arm's"""
    return os.path.join(work, "arm%04d" % index)


_slots = None
_exclusive = None


def _start(slots, exclusive):
    global _slots, _exclusive
    _slots, _exclusive = slots, exclusive
    slot = slots.get()
    os.environ["PLUGIN_HOSTD_TEST_PORT_BASE"] = str(PORT_BASE + slot * PORTS_PER_SLOT)
    os.environ["PLUGIN_HOSTD_TEST_PORT_SPAN"] = str(PORTS_PER_SLOT)


def _call(fn, arm, exclusive, label):
    # an arm that needs a server of its own (the jack arms start a PipeWire) takes the one lock, so two never run at once
    if exclusive:
        with _exclusive:
            return _named(fn, arm, label)
    return _named(fn, arm, label)


def _named(fn, arm, label):
    # a command of the arm that exits non-zero is said by name here, in the arm's own process, where its stderr is
    # still whole; the pool goes on with the arms beside it
    try:
        return fn(arm)
    except subprocess.CalledProcessError as e:
        return failure_line(label(arm), e)


def run(arms, fn, jobs, emit, exclusive=lambda arm: False, label=str):
    """fn(arm) for each arm, `jobs` at a time in processes of their own; emit(arm, result) is called in the order of
    `arms`, each as soon as it and every arm before it is done. An arm whose command exits non-zero yields a Failed
    result named by label(arm); any other exception ends the run with it."""
    ctx = multiprocessing.get_context("fork")
    slots = ctx.Queue()
    for n in range(jobs):
        slots.put(n)
    lock = ctx.Lock()
    pool = ProcessPoolExecutor(max_workers=jobs, mp_context=ctx, initializer=_start, initargs=(slots, lock))
    try:
        futures = [(arm, pool.submit(_call, fn, arm, exclusive(arm), label)) for arm in arms]
        for arm, future in futures:
            emit(arm, future.result())
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def remove(tree):
    shutil.rmtree(tree, ignore_errors=True)
