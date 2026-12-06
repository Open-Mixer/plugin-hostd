# SPDX-License-Identifier: GPL-3.0-or-later
# plugin-hostd#422: where the time of one add goes. A rack of K LV2 plugins is added one by one to the test build of the
# daemon, as a Zynthian adds a rack (`add <uri> <n>`, the adapter's row, require_pins 1, pin_mode first-use, every
# plugin's pin a record of the qualification store), from an LV2 path of N other bundles beside the rack's, each
# plugin's binary S bytes. The worker is tests/fake-host, so a worker's start here is the daemon's own part of it (fork,
# exec, the ready line, the add's round trip), not omx-clap-host's.
#
# It prints, per add, the milliseconds of the add's round trip under five settings, each changing one thing, so the
# difference names a phase:
#   full        the Zynthian's: pins on, N other bundles, binaries of S bytes
#   small-bin   binaries of 16 bytes               full - small-bin   = hashing the plugin's files
#   no-others   no other bundle on the path         full - no-others   = walking the LV2 path for the plugin's bundles
#   no-pins     require_pins 0                      full - no-pins     = the pins (hashing, the store)
#   bare        require_pins 0, no other bundle     bare               = the worker's start and the add itself
# and, under `full`, what one add opens (tests/open-count.so): the manifests read, and how often each of the plugin's
# own files is opened, by the daemon alone (a worker's opens are left out by its pid).
#
#   python3 tests/add_cost.py [--plugins K] [--others N] [--binary-kb S] [--repeats R] [--place own|auto] [--json FILE]
#
# --place auto adds the rack as a Zynthian loads one through the placements of the owner's ruling of 2026-11-30
# (`add <uri> <n> to 1`, auto deciding each member from its pin, verdict and cost); own, the default, as `add <uri> <n>`.
#
# PLUGIN_HOSTD, FAKE_HOST and OPEN_COUNT_SHIM name the daemon's test build, the fake worker and the shim (made by
# `make tests/plugin-hostd-test tests/fake-host tests/open-count.so`).
import argparse, json, os, shutil, statistics, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import harness
import qual_fixture
from harness import Daemon, CEILING
from scan_fixture import sha, write

EXE = os.path.abspath(os.environ.get("PLUGIN_HOSTD", os.path.join(HERE, "plugin-hostd-test")))
FAKE = os.path.abspath(os.environ.get("FAKE_HOST", os.path.join(HERE, "fake-host")))
SHIM = os.path.abspath(os.environ.get("OPEN_COUNT_SHIM", os.path.join(HERE, "open-count.so")))

PLUGIN_MANIFEST = """@prefix lv2: <http://lv2plug.in/ns/lv2core#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix doap: <http://usefulinc.com/ns/doap#> .

<%(uri)s>
    a lv2:Plugin, lv2:CompressorPlugin ;
    doap:name "%(name)s" ;
    lv2:binary <%(name)s.so> ;
    rdfs:seeAlso <%(name)s.ttl> .
"""

# an effect: an audio input and output, and one control (auto chains a member its chain feeds, docs/placement.md)
PLUGIN_TTL = (b'@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n<%s> lv2:port [ a lv2:AudioPort , lv2:InputPort ; lv2:index 0 ; '
              b'lv2:symbol "in" ] , [ a lv2:AudioPort , lv2:OutputPort ; lv2:index 1 ; lv2:symbol "out" ] , '
              b'[ a lv2:ControlPort , lv2:InputPort ; lv2:index 2 ; lv2:symbol "gain" ] .\n')


def fake_layout():
    return subprocess.check_output([FAKE, "-L"], text=True).strip()


class Tree:
    """an LV2 path: the rack's K bundles and N others, and the store's records of the rack's plugins"""

    def __init__(self, plugins, others, binary_bytes):
        self.dir = tempfile.mkdtemp(prefix="plugin-hostd-add-cost.")
        self.lv2 = os.path.join(self.dir, "lv2")
        os.makedirs(self.lv2)
        self.uris = []
        self.binaries = []
        records = []
        scheme, _, hexd = fake_layout().partition(":")
        for k in range(others):
            name = "other%04d" % k
            bundle = os.path.join(self.lv2, name + ".lv2")
            os.makedirs(bundle)
            write(os.path.join(bundle, "manifest.ttl"),
                  (PLUGIN_MANIFEST % {"uri": "urn:add-cost:other:%d" % k, "name": name}).encode())
        for k in range(plugins):
            name = "rack%02d" % k
            uri = "urn:add-cost:rack:%d" % k
            bundle = os.path.join(self.lv2, name + ".lv2")
            os.makedirs(bundle)
            write(os.path.join(bundle, "manifest.ttl"), (PLUGIN_MANIFEST % {"uri": uri, "name": name}).encode())
            write(os.path.join(bundle, name + ".so"), os.urandom(binary_bytes))
            write(os.path.join(bundle, name + ".ttl"), PLUGIN_TTL.replace(b"%s", uri.encode()))
            files = sorted((f, sha(os.path.join(bundle, f))) for f in ("manifest.ttl", name + ".so", name + ".ttl"))
            records.append({"format": "lv2", "uri": uri, "files": files, "layout": (scheme, hexd), "rating": "suitable"})
            self.uris.append(uri)
            self.binaries.append(os.path.join(bundle, name + ".so"))
        self.store = os.path.join(self.dir, "qualification.sqlite")
        qual_fixture.build_pins(qual_fixture.schema_path(), self.store, records)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


PLACE = "own"


def add_line(uri, k):
    """the add of the rack's k-th member under --place"""
    return "add %s %d to 1" % (uri, k) if PLACE == "auto" else "add %s %d" % (uri, k)


def run(tree, pins, count=None, workers=None):
    """the ms of each add of the rack, and with count (a log file) the daemon's opens of each add; with workers (a
    list), the number of workers the rack ran in is appended to it"""
    conf = {"lv2_worker": "omx-clap-host", "lv2_path": tree.lv2, "require_pins": 1 if pins else 0,
            "pin_mode": "first-use", "pin_store": os.path.join(tree.dir, "pins"), "pins_dir": ""}
    env = {"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": tree.store}
    if count:
        env.update({"LD_PRELOAD": SHIM, "OPEN_COUNT_LOG": count, "OPEN_COUNT_ROOT": tree.lv2})
    d = Daemon(EXE, FAKE, conf=conf, env=env)
    ms, opens = [], []
    try:
        for k, uri in enumerate(tree.uris):
            seen = os.path.getsize(count) if count and os.path.exists(count) else 0
            t = time.monotonic()
            got = d.send(add_line(uri, k), CEILING)
            ms.append((time.monotonic() - t) * 1000.0)
            if got.split()[:2] != ["resp", str(k)]:
                raise SystemExit("add %s %d -> %r\n%s" % (uri, k, got, d.log()[-800:]))
            if count:
                with open(count) as f:
                    f.seek(seen)
                    lines = [l.split(" ", 1) for l in f.read().splitlines()]
                opens.append([p for pid, p in lines if int(pid) == d.proc.pid])
        if workers is not None:
            workers.append(len(d.workers()))
    finally:
        d.close()
    return ms, opens


def median_add(trees, pins, repeats):
    """the median over the repeats of the mean ms of one add of the rack"""
    return statistics.median(statistics.mean(run(trees, pins)[0]) for _ in range(repeats))


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--plugins", type=int, default=7)
    a.add_argument("--others", type=int, default=500)
    a.add_argument("--binary-kb", type=int, default=1024)
    a.add_argument("--repeats", type=int, default=3)
    a.add_argument("--place", choices=("own", "auto"), default="own")
    a.add_argument("--json")
    o = a.parse_args()
    global PLACE
    PLACE = o.place
    for path, what in ((EXE, "the daemon's test build"), (FAKE, "the fake worker"), (SHIM, "the open-count shim")):
        if not os.path.exists(path):
            raise SystemExit("%s %s is not built" % (what, path))
    full = Tree(o.plugins, o.others, o.binary_kb * 1024)
    small = Tree(o.plugins, o.others, 16)
    alone = Tree(o.plugins, 0, o.binary_kb * 1024)
    try:
        row = {
            "full": median_add(full, True, o.repeats),
            "small-bin": median_add(small, True, o.repeats),
            "no-others": median_add(alone, True, o.repeats),
            "no-pins": median_add(full, False, o.repeats),
            "bare": median_add(alone, False, o.repeats),
        }
        log = os.path.join(full.dir, "opens.log")
        workers = []
        _, opens = run(full, True, log, workers)
        manifests = [sum(1 for p in add if p.endswith("/manifest.ttl")) for add in opens]
        binary = [sum(1 for p in add if p == full.binaries[k]) for k, add in enumerate(opens)]
        own_manifest = [sum(1 for p in add if p == os.path.join(os.path.dirname(full.binaries[k]), "manifest.ttl"))
                        for k, add in enumerate(opens)]
    finally:
        for t in (full, small, alone):
            t.close()
    print("plugins %d, other bundles %d, binary %d KiB, repeats %d, place %s: %d worker(s) under full" %
          (o.plugins, o.others, o.binary_kb, o.repeats, o.place, workers[0]))
    for k, v in row.items():
        print("%-10s %8.2f ms per add" % (k, v))
    print("hashing    %8.2f ms per add (full - small-bin)" % (row["full"] - row["small-bin"]))
    print("path walk  %8.2f ms per add (full - no-others)" % (row["full"] - row["no-others"]))
    print("pins       %8.2f ms per add (full - no-pins)" % (row["full"] - row["no-pins"]))
    print("manifests read per add: %s (%d bundles on the path)" % (manifests, o.plugins + o.others))
    print("its own manifest opened per add: %s" % own_manifest)
    print("its binary opened per add: %s" % binary)
    if o.json:
        with open(o.json, "w") as f:
            json.dump({"settings": vars(o), "ms": row, "manifests": manifests, "own_manifest": own_manifest,
                       "binary": binary, "workers": workers[0]}, f, indent=1)


if __name__ == "__main__":
    main()
