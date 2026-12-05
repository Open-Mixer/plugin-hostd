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


# Shards (the CI split): ci.yml splits the long lists (the arms of tests/sabotage.py, the targets of `make test`) across runners,
# shard k of n taking every n-th item from the (k-1)-th, so the slow kinds that sit together in a list spread over every
# shard. Each shard writes a manifest of the whole list and of its own items; the job after them (shards_complete) holds
# the manifests to covering the whole list once, so a shard that ran nothing, ran twice or never ran is red by name.
def shard_of(spec):
    """(k, n) of a shard spec 'k/n', 1 <= k <= n; SystemExit naming the spec otherwise"""
    m = spec.split("/") if isinstance(spec, str) else []
    if len(m) != 2 or not all(p.isdigit() for p in m) or not 1 <= int(m[0]) <= int(m[1]):
        raise SystemExit("a shard is k/n with 1 <= k <= n, not '%s'" % spec)
    return int(m[0]), int(m[1])


def in_shard(index, shard):
    """True when the item at place `index` of a list belongs to shard (k, n): every n-th item from the (k-1)-th"""
    k, n = shard
    return index % n == k - 1


def write_manifest(path, shard, items, mine):
    """the manifest of shard (k, n) over the list `items`: the whole list and the items this shard took, in list order"""
    import json
    with open(path, "w") as f:
        json.dump({"shard": "%d/%d" % shard, "all": list(items), "mine": list(mine)}, f, indent=1)


def shards_complete(manifests, n):
    """every finding that keeps `manifests` (decoded manifests of one list) from covering it once with shards 1..n: a
    shard missing or twice, a shard of another split, a list unlike the others, an item of no shard or of two"""
    found = []
    seen = {}
    for m in manifests:
        k, of = shard_of(m.get("shard", ""))
        if of != n:
            found.append("shard %d/%d is of a split into %d, not %d" % (k, of, of, n))
        if k in seen:
            found.append("shard %d/%d is there twice" % (k, n))
        seen[k] = m
    for k in range(1, n + 1):
        if k not in seen:
            found.append("shard %d/%d wrote no manifest: it did not run" % (k, n))
    if not manifests:
        return found or ["no manifest"]
    whole = manifests[0].get("all", [])
    if not whole:
        found.append("the list is empty")
    for m in manifests[1:]:
        if m.get("all") != whole:
            found.append("shard %s holds another list than shard %s" % (m.get("shard"), manifests[0].get("shard")))
    owner = {}
    for m in manifests:
        for item in m.get("mine", []):
            if item not in whole:
                found.append("shard %s ran %r, which the list does not hold" % (m.get("shard"), item))
            elif item in owner:
                found.append("%r ran in shard %s and in shard %s" % (item, owner[item], m.get("shard")))
            else:
                owner[item] = m.get("shard")
    for item in whole:
        if item not in owner:
            found.append("%r ran in no shard" % (item,))
    return found


if __name__ == "__main__":
    # sabotage_pool.py select <k/n> <manifest> <item>...: the items of shard k/n, one per line, and its manifest written
    # sabotage_pool.py complete <n> <manifest>...: red unless the manifests cover their list once with shards 1..n
    import json, sys
    if len(sys.argv) >= 4 and sys.argv[1] == "select":
        shard = shard_of(sys.argv[2])
        items = sys.argv[4:]
        mine = [it for i, it in enumerate(items) if in_shard(i, shard)]
        write_manifest(sys.argv[3], shard, items, mine)
        print("\n".join(mine))
    elif len(sys.argv) >= 3 and sys.argv[1] == "complete":
        if not sys.argv[2].isdigit() or int(sys.argv[2]) < 1:
            sys.exit("the number of shards is a whole number of 1 or more, not '%s'" % sys.argv[2])
        n = int(sys.argv[2])
        decoded = []
        for path in sys.argv[3:]:
            with open(path) as f:
                decoded.append(json.load(f))
        problems = shards_complete(decoded, n)
        for p in problems:
            print("FAIL %s" % p)
        if problems:
            sys.exit(1)
        whole = decoded[0]["all"]
        print("ok   %d shards cover the %d items of the list once each (%s)"
              % (n, len(whole), ", ".join("%s: %d" % (m["shard"], len(m["mine"])) for m in sorted(decoded, key=lambda m: shard_of(m["shard"])))))
    else:
        sys.exit("usage: sabotage_pool.py select <k/n> <manifest> <item>... | complete <n> <manifest>...")
