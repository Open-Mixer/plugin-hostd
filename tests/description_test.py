# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""plugin-hostd and the descriptions store (omx-panel docs/descriptions-store.md, section 7; lane 9, plugin-hostd#210).

Over the wire, against workers that are no plugin hosts (tests/fake-host), with a store of each test's own
(tests/desc_store_fixture.py) and stand-ins on PATH for the programs the ask runs: each logs its arguments, its nice,
its scheduling policy and its I/O priority class, and the stand-in omx-panel puts an entry with the store's own command.

- groups from the store, else declared: an LV2 plugin with no pg:group pages by the store's groups, and by its declared
  ones when no layer holds it or no store is installed; plugin-hostd infers none;
- when: an add's reply, and the command sent after it, wait for no file of the plugin; its store entry is read and its
  scan starts when no command waits, when the plugin is asked about, or after a second under a steady stream;
- description_get <uri>: resp 0 <sha256> <format> <uri> <layer>, -529 when no layer holds the plugin, -530 while its
  ask runs;
- the ask, for a plugin no layer holds: plugin-qualify-sync --plugin, then omx-panel describe --plugin ... --store, then
  the three generators with that plugin's --only, each once, at the lowest priority, for that plugin only; none for a
  known key, none with add ... no-ask, none when plugin-qualify-sync is absent; description_changed <uri> when it ends;
- one ask runs at a time and the others wait in the order of their adds; one that waits is dropped with its plugin; a
  program that dies, or takes too long or too much memory, ends with its children and the reason in the log, and the next
  one runs; with the check's end, however it came, the held insert waits no longer, unless the plugin crashed it (#212);
- the measurement that ask leads to runs below the audio threads, in no real-time class, whatever the daemon's user may
  do: plugin-hostd-probe takes a priority only from a caller that says the machine is quiet (#162);
- the setting ask_unknown (plugin-hostd#246, declared by plugin-hostd-protocol#157): auto, the default, asks when
  plugin-qualify-sync is on the path and quietly does nothing when it is absent; 1 asks as the add word ask does, so with
  plugin-qualify-sync absent it logs the reason once; 0 asks nothing. The add's last word overrides it either way.
"""
import glob, json, os, resource, shutil, stat, subprocess, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
import qual_fixture
from desc_store_fixture import Store, have_command
from harness import Daemon, Skip, check, resp, run_tests, wait_for
from scan_fixture import sha, write
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

EXE = os.path.abspath(os.environ.get("PLUGIN_HOSTD", "./tests/plugin-hostd-test"))
FAKE = os.path.abspath(os.environ.get("FAKE_HOST", "tests/fake-host"))
PROBE = os.path.abspath(os.environ.get("PROBE", "./plugin-hostd-probe"))
PROBE_LOCK = os.path.abspath(os.environ.get("PROBE_LOCK", "./plugin-hostd-probe-lock.so"))
PROBE_CHILD = os.path.abspath("tests/probe-child")
STRESS_CLAP = os.path.abspath("tests/stress.clap")
OPEN_COUNT = os.path.abspath(os.environ.get("OPEN_COUNT_SHIM", os.path.join(os.path.dirname(FAKE), "open-count.so")))
TESTS = []

UNGROUPED = "urn:openmixer:test:ungrouped"
CLAP_ID = "org.openmixer.test.described"
MANIFEST = """@prefix lv2: <http://lv2plug.in/ns/lv2core#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<%s> a lv2:Plugin ; lv2:binary <ungrouped.so> ; rdfs:seeAlso <ungrouped.ttl> .
"""
# four control inputs in no pg:group, an output and a notOnGUI port: today one page "Controls"
PORTS = """@prefix lv2: <http://lv2plug.in/ns/lv2core#> .
@prefix pprops: <http://lv2plug.in/ns/ext/port-props#> .
<%s> a lv2:Plugin , lv2:EQPlugin ;
    lv2:port [ a lv2:AudioPort , lv2:InputPort ; lv2:index 0 ; lv2:symbol "in" ; lv2:name "In" ] ,
             [ a lv2:AudioPort , lv2:OutputPort ; lv2:index 1 ; lv2:symbol "out" ; lv2:name "Out" ] ,
             [ a lv2:ControlPort , lv2:InputPort ; lv2:index 2 ; lv2:symbol "gain1" ; lv2:name "Gain 1" ;
               lv2:default 0 ; lv2:minimum -12 ; lv2:maximum 12 ] ,
             [ a lv2:ControlPort , lv2:InputPort ; lv2:index 3 ; lv2:symbol "freq1" ; lv2:name "Freq 1" ;
               lv2:default 100 ; lv2:minimum 20 ; lv2:maximum 20000 ] ,
             [ a lv2:ControlPort , lv2:InputPort ; lv2:index 4 ; lv2:symbol "gain2" ; lv2:name "Gain 2" ;
               lv2:default 0 ; lv2:minimum -12 ; lv2:maximum 12 ] ,
             [ a lv2:ControlPort , lv2:InputPort ; lv2:index 5 ; lv2:symbol "freq2" ; lv2:name "Freq 2" ;
               lv2:default 1000 ; lv2:minimum 20 ; lv2:maximum 20000 ] ,
             [ a lv2:ControlPort , lv2:InputPort ; lv2:index 6 ; lv2:symbol "hidden" ; lv2:name "Hidden" ;
               lv2:portProperty pprops:notOnGUI ; lv2:default 0 ; lv2:minimum 0 ; lv2:maximum 1 ] ,
             [ a lv2:ControlPort , lv2:OutputPort ; lv2:index 7 ; lv2:symbol "meter" ; lv2:name "Meter" ;
               lv2:default 0 ; lv2:minimum 0 ; lv2:maximum 1 ] .
"""
STORE_GROUPS = [("band1", "Band 1", ["gain1", "freq1"]), ("band2", "Band 2", ["gain2", "freq2"])]
DECLARED_PAGES = ['resp 0 0 "" "Controls" gain1 freq1 gain2 freq2 - - - -']
STORE_PAGES = ['resp 0 0 "" "Band 1" gain1 freq1 - - - - - -', 'resp 0 1 "" "Band 2" gain2 freq2 - - - - - -']

# the probe the add's scan runs: a descriptor and a panel of its own, so no installed table is read
SCANNER = """#!/bin/sh
if [ "$1" = panel ]; then printf '{"plugin":{"id":"x","version":"1"},"panel":{}}'; exit 0; fi
if [ "$2" = --scanner ]; then exit 3; fi
echo "$2" >> "$SCAN_LOG"
printf '{"plugin":{"id":"%s","version":"1"},"controls":[]}' "$2"
"""
# each program of the ask: its name, its arguments, its nice, its policy and its I/O class, one line per run.
# /proc/self/stat field 19 is the nice, field 41 the policy (5 is SCHED_IDLE); ionice -p prints the class
STANDIN = """#!/bin/sh
nice=$(cut -d' ' -f19 /proc/$$/stat); policy=$(cut -d' ' -f41 /proc/$$/stat)
io=$(ionice -p $$ 2>/dev/null | cut -d: -f1)
echo "%(name)s $* nice=$nice policy=$policy io=$io" >> "$ASK_LOG"
if [ -n "$ASK_HOLD" ] && [ "%(name)s" = plugin-qualify-sync ]; then while [ ! -e "$ASK_HOLD" ]; do sleep 0.02; done; fi
%(extra)s
exit 0
"""
# the stand-in omx-panel describe --plugin <target> --descriptor <file> --sha256 <hex> --store: puts the entry of the
# key, as the real one does, through the store's own command
DESCRIBE = """
if [ "$1" = describe ]; then
  python3 - "$@" <<'EOF'
import os, sys
sys.path.insert(0, os.environ["DESC_FIXTURE_DIR"])
from desc_store_fixture import Store
a = sys.argv[1:]
target, sha = a[a.index("--plugin") + 1], a[a.index("--sha256") + 1]
s = Store.__new__(Store)
s.dir = os.environ["DESC_STORE_DIR"]
s.base, s.system, s.user = (os.path.join(s.dir, n + ".sqlite") for n in ("base", "system", "user"))
import desc_store_fixture as f
s.rules = int(f.run(["rules"])[1])
if target.startswith("lv2:"):
    fmt, uri, path = "lv2", target[4:], os.environ["DESC_BUNDLE"]
else:
    fmt, uri, path = "clap", target.split("#", 1)[1], a[a.index("--descriptor") + 1]
s.put(sha, fmt, uri, s.source(fmt, path), groups=eval(os.environ.get("DESC_GROUPS", "None")))
EOF
fi
"""
# the stand-in plugin-qualify-sync measures as the real one does under --under-load, when MEASURE_DIR names where: through
# the real probe, which says nothing of the machine; the child writes the scheduler it runs in to $PROBE_CHILD_LIMITS
MEASURE = """
if [ -n "$MEASURE_DIR" ]; then
  "$PROBE" run --child "$PROBE_CHILD" --lock-preload "$PROBE_LOCK" --rates 48000 --quantum 256 --wall-s 20 \\
    --log "$MEASURE_DIR/child.log" --out "$MEASURE_DIR/probe.json" "$STRESS_CLAP" org.plugin-hostd.test.stress 2> "$MEASURE_DIR/probe.log"
fi
"""
EXTRA = {"omx-panel": DESCRIBE, "plugin-qualify-sync": MEASURE}
PROGRAMS = ("plugin-qualify-sync", "omx-panel", "omx-complement-sync", "omx-modgui-sync", "omx-lv2ui-sync")


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


class World:
    """an LV2 bundle with no pg:group, a CLAP file, a scanner, a store, and the ask's stand-ins in a bin directory"""

    def __init__(self, base=True, programs=PROGRAMS):
        self.dir = tempfile.mkdtemp(prefix="plugin-hostd-describe.")
        self.lv2_dir = os.path.join(self.dir, "lv2")
        self.bundle = os.path.join(self.lv2_dir, "ungrouped.lv2")
        os.makedirs(self.bundle)
        write(os.path.join(self.bundle, "manifest.ttl"), (MANIFEST % UNGROUPED).encode())
        write(os.path.join(self.bundle, "ungrouped.ttl"), (PORTS % UNGROUPED).encode())
        self.lv2_binary = os.path.join(self.bundle, "ungrouped.so")
        write(self.lv2_binary, b"an lv2 build")
        self.clap = os.path.join(self.dir, "clap", "described.clap")
        os.makedirs(os.path.dirname(self.clap))
        write(self.clap, b"a clap build")
        self.clap_uri = clap_address(self.clap, CLAP_ID)
        self.lv2_uri = "lv2:" + UNGROUPED
        self.scanner = self.exe("scanner", SCANNER)
        self.descriptors = os.path.join(self.dir, "descriptors")
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        for name in programs:
            self.exe(os.path.join("bin", name), STANDIN % {"name": name, "extra": EXTRA.get(name, "")})
        # the system programs a daemon may run, WITHOUT the ask's own: a host that has plugin-qualify-sync or omx-panel in
        # /usr/bin (the refreshed image does) must not answer for a world that stands them in, or leaves them out
        self.sysbin = os.path.join(self.dir, "sysbin")
        os.makedirs(self.sysbin)
        for d in ("/usr/bin", "/bin"):
            for name in os.listdir(d) if os.path.isdir(d) else ():
                link = os.path.join(self.sysbin, name)
                if name not in PROGRAMS and not os.path.lexists(link):
                    os.symlink(os.path.join(d, name), link)
        self.ask_log = os.path.join(self.dir, "ask.log")
        self.scan_log = os.path.join(self.dir, "scans.log")
        self.store = Store(base=base)

    def exe(self, name, text):
        path = os.path.join(self.dir, name)
        write(path, text.encode())
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def daemon(self, conf=None, env=None, rlimits=None):
        """The daemon under test in this world, with its stand-ins on PATH.

        PRE: `rlimits` is what Daemon takes: {resource: (soft, hard)}.
        POST: none: a daemon that answers; the caller closes it.
        """
        assert all(len(v) == 2 for v in (rlimits or {}).values()), "PRE: a soft and a hard limit"
        c = {"probe": self.scanner, "lv2_path": self.lv2_dir, "descriptor_dir": self.descriptors, "clap_path": os.path.dirname(self.clap)}
        c.update(conf or {})
        e = {"PATH": self.bin + ":" + self.sysbin, "ASK_LOG": self.ask_log, "SCAN_LOG": self.scan_log,
             "DESC_STORE_DIR": self.store.dir, "DESC_BUNDLE": self.bundle, "DESC_GROUPS": repr(STORE_GROUPS),
             "DESC_FIXTURE_DIR": os.path.dirname(os.path.abspath(__file__))}
        e.update(self.store.daemon_env())
        e.update(env or {})
        return Daemon(EXE, FAKE, conf=c, env=e, rlimits=rlimits)

    def asked(self):
        if not os.path.exists(self.ask_log):
            return []
        with open(self.ask_log) as f:
            return [l.strip() for l in f if l.strip()]

    def descriptor(self):
        found = glob.glob(os.path.join(self.descriptors, "*.json"))
        return found[0] if found else None

    def put_lv2(self, groups=STORE_GROUPS):
        self.store.put(sha(self.lv2_binary), "lv2", UNGROUPED, self.store.source("lv2", self.bundle), groups)

    def close(self):
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


def pages(d, n):
    return [d.send("remote_page_get %d %d" % (n, k)) for k in range(int(d.send("remote_pages %d" % n).split()[1]))]


# ---------------------------------------------------------------- groups from the store, else declared

@test
def an_lv2_plugin_with_no_pg_group_pages_by_the_groups_its_store_entry_holds():
    """plugin-hostd#179 through the store: the store's grouped verdict replaces the declared groups for the pages; with
    the entry removed the plugin pages by its declared ones again (one page, Controls). plugin-hostd infers nothing"""
    w = World()
    try:
        w.put_lv2()
        d = w.daemon(conf={}, env={"PATH": w.sysbin})
        try:
            d.expect("add %s 0 no-ask" % w.lv2_uri, "resp 0")
            check(pages(d, 0) == STORE_PAGES, "the store's groups page the plugin: %s" % pages(d, 0))
        finally:
            d.close()
        w.store.remove(sha(w.lv2_binary), "lv2", UNGROUPED)
        d = w.daemon(env={"PATH": w.sysbin})
        try:
            d.expect("add %s 0 no-ask" % w.lv2_uri, "resp 0")
            check(pages(d, 0) == DECLARED_PAGES, "with no entry the declared groups: %s" % pages(d, 0))
        finally:
            d.close()
    finally:
        w.close()


@test
def with_no_store_installed_the_add_pages_by_the_declared_groups_and_description_get_is_529():
    w = World(base=False)
    try:
        w.put_lv2()     # a layer above no base: a store whose base is absent is no store
        d = w.daemon(env={"PATH": w.sysbin})
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            check(pages(d, 0) == DECLARED_PAGES, "no store: the declared groups: %s" % pages(d, 0))
            d.expect("description_get %s" % w.lv2_uri, resp("DESCRIPTOR_ABSENT"))
        finally:
            d.close()
    finally:
        w.close()


@test
def a_changed_ttl_stales_the_entry_and_the_plugin_pages_by_its_declared_groups():
    """the entry's source is the bundle's TTL as installed (3.6): an edit of the TTL over the same binary makes it stale"""
    w = World()
    try:
        w.put_lv2()
        with open(os.path.join(w.bundle, "ungrouped.ttl"), "a") as f:
            f.write("# an edit\n")
        d = w.daemon(env={"PATH": w.sysbin})
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            check(pages(d, 0) == DECLARED_PAGES, "a stale entry is absent: %s" % pages(d, 0))
            d.expect("description_get %s" % w.lv2_uri, resp("DESCRIPTOR_ABSENT"))
        finally:
            d.close()
    finally:
        w.close()


# ---------------------------------------------------------------- when an added plugin's files are read

# a tick longer than the test: only a question about the plugin, or the bound of an add's wait (ADDED_WAIT_MAX_MS), has
# its files read
NO_QUIET_TICK = {"idle_ms": 60000}


def scanned(w):
    if not os.path.exists(w.scan_log):
        return []
    with open(w.scan_log) as f:
        return f.read().split()


@test
def an_adds_reply_and_the_command_after_it_wait_for_no_file_of_the_plugin():
    """an entry put in the store after the add's reply pages the plugin: the store was not read before the reply. Asked
    about one plugin the daemon reads that one's files and leaves the other's for later"""
    w = World()
    try:
        d = w.daemon(conf=NO_QUIET_TICK, env={"PATH": w.sysbin})
        try:
            d.expect("add %s 0 no-ask" % w.lv2_uri, "resp 0")
            d.expect("add %s 1 no-ask" % w.clap_uri, "resp 1")
            w.put_lv2()
            time.sleep(0.3)
            check(scanned(w) == [], "no scan starts while commands may follow: %s" % scanned(w))
            check(pages(d, 0) == STORE_PAGES, "the pages are cut from the entry as it is when they are asked for: %s" % pages(d, 0))
            d.expect("descriptor_get %s" % w.clap_uri, resp("DESCRIPTOR_PENDING"))
            wait_for(lambda: d.send("descriptor_get %s" % w.clap_uri).startswith("resp 0 "), "the scan the question started")
            check(scanned(w) == [w.clap_uri], "only the plugin asked about is scanned: %s" % scanned(w))
        finally:
            d.close()
    finally:
        w.close()


@test
def plugins_added_in_a_row_are_read_with_the_store_opened_once():
    """opening the store reads its whole contract, and a plugin's source every Turtle file of its bundle, which each add of a
    rack did again (plugin-hostd#198): the adds that wait together share one opening and one source, and what is written once
    they are read is seen"""
    w = World()
    w.put_lv2()
    uris = [w.lv2_uri] + more_plugins(w, 11)
    count = os.path.join(w.dir, "opens.log")
    d = w.daemon(env={"LD_PRELOAD": OPEN_COUNT, "OPEN_COUNT_LOG": count, "OPEN_COUNT_ROOT": w.store.dir})
    n = len(uris)
    try:
        d.sock.sendall(b"".join(b"add %s %d no-ask\0" % (uri.encode(), k) for k, uri in enumerate(uris)))
        got = b""
        while got.count(b"\0") < n:
            got += d.sock.recv(4096)
        check(got == b"".join(b"resp %d\0" % k for k in range(n)), "the adds' answers: %r" % got)
        time.sleep(1.5)
        with open(count) as f:
            opened = [l for l in f.read().splitlines() if l == "%d %s" % (d.proc.pid, w.store.base)]
        check(1 <= len(opened) <= 3, "%d adds in a row opened the store's base %d times" % (n, len(opened)))
        write(os.path.join(w.bundle, "ungrouped.ttl"), (PORTS % UNGROUPED + "# another\n").encode())
        got = d.send("description_get " + w.lv2_uri)
        check(got == "resp -529", "a bundle written since is not the one the store describes: %s" % got)
    finally:
        d.close()
        w.close()


@test
def a_controller_that_never_pauses_holds_no_scan_back_and_the_ask_waits_for_it():
    w = World()
    try:
        d = w.daemon(conf=NO_QUIET_TICK)
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            # the entry is read for the pages, before the scan started: the ask it makes waits for that scan all the same
            check(pages(d, 0) == DECLARED_PAGES and w.asked() == [], "no ask before the scan: %s" % w.asked())
            wait_for(lambda: d.send("remote_pages 0") and runs(w, "omx-panel"), "a steady stream of commands, and the ask's programs run")
            check(scanned(w) == [w.lv2_uri], "one scan: %s" % scanned(w))
            check("--descriptor %s " % w.descriptor() in runs(w, "omx-panel")[0], "the ask has the scan's descriptor: %s" % w.asked())
        finally:
            d.close()
    finally:
        w.close()


# ---------------------------------------------------------------- description_get

@test
def description_get_answers_the_key_and_the_layer_that_holds_it():
    w = World()
    try:
        d = w.daemon(env={"PATH": w.sysbin})
        try:
            d.expect("description_get %s" % w.lv2_uri, resp("DESCRIPTOR_ABSENT"))
            d.expect("description_get clap:/nonexistent.clap#x", resp("DESCRIPTOR_ABSENT"))
            d.expect("description_get", "resp -902")
            d.expect("description_get a b", "resp -902")
            w.put_lv2()
            d.expect("description_get %s" % w.lv2_uri,
                     "resp 0 %s lv2 %s %s" % (sha(w.lv2_binary), UNGROUPED, w.store.layer()))
            # a CLAP plugin's source is the descriptor its scan wrote: no descriptor, no key it can be read by
            d.expect("add %s 1 no-ask" % w.clap_uri, "resp 1")
            wait_for(lambda: w.descriptor() is not None, "the scan writes the CLAP descriptor")
            d.expect("description_get %s" % w.clap_uri, resp("DESCRIPTOR_ABSENT"))
            w.store.put(sha(w.clap), "clap", CLAP_ID, w.store.source("clap", w.descriptor()))
            wait_for(lambda: d.send("description_get %s" % w.clap_uri) ==
                     "resp 0 %s clap %s %s" % (sha(w.clap), CLAP_ID, w.store.layer()), "description_get of the CLAP key")
        finally:
            d.close()
    finally:
        w.close()


# ---------------------------------------------------------------- the ask

def runs(w, name):
    return [l for l in w.asked() if l.split(" ", 1)[0] == name]


@test
def an_unknown_plugin_is_asked_for_once_at_the_lowest_priority_and_description_changed_tells_the_clients():
    w = World()
    hold = os.path.join(w.dir, "go")
    try:
        d = w.daemon(env={"ASK_HOLD": hold})
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            check(pages(d, 0) == DECLARED_PAGES, "meanwhile the plugin pages as today: %s" % pages(d, 0))
            wait_for(lambda: runs(w, "plugin-qualify-sync"), "the ask runs plugin-qualify-sync")
            d.expect("description_get %s" % w.lv2_uri, resp("DESCRIPTOR_PENDING"))
            d.expect("add %s 1" % w.lv2_uri, "resp 1")
            mark = d.mark()
            write(hold, b"")
            d.wait_event("description_changed %s" % w.lv2_uri, since=mark)
            d.expect("description_get %s" % w.lv2_uri,
                     "resp 0 %s lv2 %s %s" % (sha(w.lv2_binary), UNGROUPED, w.store.layer()))
            check(pages(d, 0) == STORE_PAGES and pages(d, 1) == STORE_PAGES,
                  "the next remote_pages answer from the entry: %s" % pages(d, 1))
            target = w.lv2_uri
            system = " --system" if os.geteuid() == 0 else ""
            # plugin-qualify-sync takes an LV2 plugin by its bare uri (its --plugin: a CLAP clap:<path>#<id> or an LV2
            # uri) and omx-panel by lv2:<uri>: a qualify step given lv2:<uri> matches no plugin and measures nothing
            want = ["plugin-qualify-sync --plugin %s --under-load%s" % (UNGROUPED, system),
                    "omx-panel describe --plugin %s --descriptor %s --sha256 %s --store" % (target, w.descriptor(), sha(w.lv2_binary)),
                    "omx-complement-sync --only ungrouped.lv2",
                    "omx-modgui-sync --only ungrouped.lv2",
                    "omx-lv2ui-sync --only ungrouped.lv2"]
            got = [l.split(" nice=")[0] for l in w.asked()]
            check(got == want, "each once, in order, for that plugin only:\n  %s\nwanted\n  %s" % ("\n  ".join(got), "\n  ".join(want)))
            check(all(l.endswith("nice=19 policy=5 io=idle") for l in w.asked()),
                  "nice 19, SCHED_IDLE, the idle I/O class: %s" % w.asked())
            # a known key asks nothing; a second plugin is never asked for by the first one's ask
            d.expect("add %s 2" % w.lv2_uri, "resp 2")
            time.sleep(0.3)
            check(len(w.asked()) == 5, "a known key runs none: %s" % w.asked())
        finally:
            d.close()
    finally:
        w.close()


# what omx-complement-sync does with a bundle that lacks groups or units: a bundle beside it that replaces it, of the same
# library, its own Turtle and a higher version
COMPLEMENT = """
new="$COMPLEMENT_DIR/omx-complement-ungrouped.lv2"
mkdir -p "$new" && cp "$DESC_BUNDLE"/ungrouped.so "$DESC_BUNDLE"/ungrouped.ttl "$new" &&
{ cat "$DESC_BUNDLE/manifest.ttl"; echo "<%s> lv2:microVersion 7 ." ; } > "$new/manifest.ttl"
""" % UNGROUPED


@test
def a_plugin_plays_on_after_the_daemons_own_ask_replaced_its_bundle():
    """plugin-hostd#174: the first add of a plugin asks omx-complement-sync for what its bundle lacks, and that program
    writes a bundle that replaces it. The daemon learned the plugin's pin just before, of the installed files: it refused
    the next add with -509, for good, by its own doing"""
    w = World()
    w.exe(os.path.join("bin", "omx-complement-sync"), STANDIN % {"name": "omx-complement-sync", "extra": COMPLEMENT})
    replaced = os.path.join(w.lv2_dir, "omx-complement-ungrouped.lv2", "manifest.ttl")
    try:
        d = w.daemon(conf={"require_pins": 1, "pin_mode": "first-use", "pin_store": os.path.join(w.dir, "state", "pins")},
                     env={"COMPLEMENT_DIR": w.lv2_dir})
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            d.expect("pin_accept %s" % w.lv2_uri, "resp 0")
            wait_for(lambda: runs(w, "omx-lv2ui-sync"), "the ask ends")
            check(os.path.exists(replaced), "the ask replaced the bundle: %s" % w.asked())
            d.expect("add %s 1" % w.lv2_uri, "resp 1")
            check(d.holder(1)[1]["state"] == "up", "it plays: %s" % d.workers())
            check(not [e for e in d.events if e.startswith("pin_changed")], "no pin changed: %s" % d.events)
        finally:
            d.close()
    finally:
        w.close()


def real_time_grant():
    """The limits a daemon starts under to hold a real-time grant: none where this user may take a priority already (root
    with CAP_SYS_NICE honoured, a login session of the audio group), else an RLIMIT_RTPRIO, as LimitRTPRIO= gives a service.

    PRE: none.
    POST: under them the kernel was seen to give a process SCHED_FIFO; a Skip where it gives none (a failure under
    PROBE_REQUIRE_REALTIME, as in probe_test.py).
    """
    said = ""
    for limits in ({}, {resource.RLIMIT_RTPRIO: (10, 10)}):
        under = ["prlimit", "--rtprio=%d:%d" % limits[resource.RLIMIT_RTPRIO], "--"] if limits else []
        p = subprocess.run([*under, "chrt", "-f", "1", "true"], capture_output=True, text=True)
        if p.returncode == 0:
            assert not limits or limits[resource.RLIMIT_RTPRIO][1] >= 1, "POST: a priority from 1 up"
            return limits
        said = p.stderr.strip()
    why = "no real-time grant to start the daemon with here: %s" % said
    if os.environ.get("PROBE_REQUIRE_REALTIME") == "1":
        raise AssertionError("PROBE_REQUIRE_REALTIME is set and " + why)
    raise Skip(why)


@test
def the_measurement_a_load_starts_runs_below_the_audio_threads_though_the_daemon_may_take_real_time():
    """plugin-hostd#162: the daemon starts the ask at SCHED_IDLE; the probe of the measurement took SCHED_FIFO at the
    highest priority its rights reach, above JACK and every plugin that plays, on every box where the daemon is root"""
    w = World()
    seen = os.path.join(w.dir, "child.json")
    document = os.path.join(w.dir, "probe.json")
    try:
        d = w.daemon(env={"MEASURE_DIR": w.dir, "PROBE": PROBE, "PROBE_CHILD": PROBE_CHILD, "PROBE_LOCK": PROBE_LOCK,
                          "STRESS_CLAP": STRESS_CLAP, "PROBE_CHILD_LIMITS": seen}, rlimits=real_time_grant())
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            wait_for(lambda: os.path.exists(document), "the measurement ends with its document", 30)
        finally:
            d.close()
        with open(seen) as f:
            child = json.load(f)
        with open(document) as f:
            realtime = json.load(f)["run"]["realtime"]
        check(child["policy"] == "idle" and child["priority"] == 0 and child["rtprio"] == 0,
              "the measured child runs at SCHED_IDLE as the ask does, and may take no priority: %s" % child)
        check(realtime["class"] == "none" and realtime["observed"] == {"policy": "idle", "priority": 0},
              "the document says so: %s" % realtime)
    finally:
        w.close()


@test
def a_clap_plugin_is_asked_for_with_the_descriptor_its_scan_wrote_and_no_generator():
    """the generators are LV2's (a MOD GUI, a complement and a desktop UI are LV2 bundles): a CLAP plugin has none"""
    w = World()
    try:
        d = w.daemon()
        try:
            mark = d.mark()
            d.expect("add %s 0" % w.clap_uri, "resp 0")
            d.wait_event("description_changed %s" % w.clap_uri, since=mark)
            target = clap_address(w.clap, CLAP_ID)
            got = [l.split(" nice=")[0].split(" --under-load")[0] for l in w.asked()]
            want = ["plugin-qualify-sync --plugin %s" % target,
                    "omx-panel describe --plugin %s --descriptor %s --sha256 %s --store" % (target, w.descriptor(), sha(w.clap))]
            check(got == want, "qualify and describe of that plugin, no generator: %s" % got)
            d.expect("description_get %s" % w.clap_uri, "resp 0 %s clap %s %s" % (sha(w.clap), CLAP_ID, w.store.layer()))
        finally:
            d.close()
    finally:
        w.close()


@test
def a_clap_plugin_a_layer_holds_asks_nothing_once_its_descriptor_is_in_place():
    """a CLAP plugin's source is the descriptor its scan writes: until it is in place no entry can be read, and once it
    is the key a layer holds asks nothing; its entry is readable then, and the clients are told"""
    w = World()
    try:
        target = clap_address(w.clap, CLAP_ID)
        written = os.path.join(w.dir, "descriptor.json")
        write(written, ('{"plugin":{"id":"%s","version":"1"},"controls":[]}' % target).encode())
        w.store.put(sha(w.clap), "clap", CLAP_ID, w.store.source("clap", written))
        d = w.daemon()
        try:
            mark = d.mark()
            d.expect("add %s 0" % w.clap_uri, "resp 0")
            d.wait_event("description_changed %s" % w.clap_uri, since=mark)
            check(w.asked() == [], "a known key runs none: %s" % w.asked())
            d.expect("description_get %s" % w.clap_uri, "resp 0 %s clap %s %s" % (sha(w.clap), CLAP_ID, w.store.layer()))
        finally:
            d.close()
    finally:
        w.close()


@test
def no_ask_asks_nothing_and_ask_asks_and_a_second_plugin_is_not_asked_for_by_the_first():
    w = World()
    try:
        d = w.daemon()
        try:
            d.expect("add %s 0 no-ask" % w.lv2_uri, "resp 0")
            d.expect("add %s 1 own no-ask" % w.clap_uri, "resp 1")
            time.sleep(0.5)
            check(w.asked() == [], "add ... no-ask runs none: %s" % w.asked())
            d.expect("description_get %s" % w.lv2_uri, resp("DESCRIPTOR_ABSENT"))
            mark = d.mark()
            d.expect("add %s 2 own client ask" % w.lv2_uri, "resp 2")
            d.wait_event("description_changed %s" % w.lv2_uri, since=mark)
            check(len(runs(w, "plugin-qualify-sync")) == 1 and all(l.split()[2] == UNGROUPED for l in runs(w, "plugin-qualify-sync")),
                  "add ... ask runs them for that plugin only: %s" % w.asked())
        finally:
            d.close()
    finally:
        w.close()


@test
def with_plugin_qualify_sync_absent_no_child_runs_and_the_add_answers_as_before():
    w = World(programs=[p for p in PROGRAMS if p != "plugin-qualify-sync"])
    try:
        d = w.daemon()
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            d.expect("add %s 1 ask" % w.lv2_uri, "resp 1")
            d.expect("add %s 2 ask" % w.lv2_uri, "resp 2")
            time.sleep(0.5)
            check(w.asked() == [], "no child runs: %s" % w.asked())
            check(pages(d, 0) == DECLARED_PAGES, "the plugin loads as today: %s" % pages(d, 0))
            d.expect("description_get %s" % w.lv2_uri, resp("DESCRIPTOR_ABSENT"))
            said = d.log().count("plugin-qualify-sync is not installed")
            check(said == 1, "a forced ask logs the reason once: %d times\n%s" % (said, d.log()[-600:]))
        finally:
            d.close()
    finally:
        w.close()


@test
def with_omx_panel_absent_the_describe_step_is_skipped_and_nothing_changes():
    w = World(programs=["plugin-qualify-sync"])
    try:
        d = w.daemon()
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            wait_for(lambda: runs(w, "plugin-qualify-sync"), "plugin-qualify-sync runs")
            wait_for(lambda: d.send("description_get %s" % w.lv2_uri) == resp("DESCRIPTOR_ABSENT"), "the ask ends")
            time.sleep(0.3)
            check([l.split(" ", 1)[0] for l in w.asked()] == ["plugin-qualify-sync"], "only qualify ran: %s" % w.asked())
            check(not [e for e in d.events if e.startswith("description_changed")], "no entry, no event: %s" % d.events)
        finally:
            d.close()
    finally:
        w.close()


# ---------------------------------------------------------------- how many asks run, and what one may take

# a program of the ask that says how many of them run as it does: a directory each while it runs, their number a line
OVERLAP = """
mkdir "$ASK_RUNNING/$$"; ls "$ASK_RUNNING" | wc -l >> "$ASK_RUNNING.counts"; sleep 0.02; rmdir "$ASK_RUNNING/$$"
"""
# a program that ignores SIGTERM and waits for a child of its own that does too, whose pid it writes: neither ends by itself
STUCK = """
case "$*" in *%s*)
  trap '' TERM
  sleep 600 & echo $! > "$ASK_LEFT"
  wait; wait; sleep 600;;
esac
"""
# a program whose child says its pid, then holds 300 MB
HUNGRY = """
case "$*" in *%s*)
  python3 -c 'import os, sys, time
open(os.environ["ASK_LEFT"], "w").write("%%d" %% os.getpid())
held = bytearray(os.urandom(1)) * (300 << 20)
time.sleep(600)'; sleep 600;;
esac
"""
DYING = """
case "$*" in *%s*) echo $$ > "$ASK_LEFT"; kill -SEGV $$;; esac
"""


def more_plugins(w, n):
    """n LV2 bundles more in the world, each with a uri and a binary of its own: their uris, as an add names them"""
    uris = []
    for k in range(n):
        uri = "%s:%02d." % (UNGROUPED, k)
        bundle = os.path.join(w.lv2_dir, "more%02d.lv2" % k)
        os.makedirs(bundle)
        write(os.path.join(bundle, "manifest.ttl"), (MANIFEST % uri).encode())
        write(os.path.join(bundle, "ungrouped.ttl"), (PORTS % uri).encode())
        write(os.path.join(bundle, "ungrouped.so"), b"an lv2 build %d" % k)
        uris.append("lv2:" + uri)
    return uris


def qualified(w):
    """the plugins plugin-qualify-sync was started for, in order, as an add names them"""
    return ["lv2:" + l.split()[2] for l in runs(w, "plugin-qualify-sync")]


def gone(pid):
    """Whether the process has ended (one that nobody has reaped has).
    PRE: pid is a process id.
    POST: True or False."""
    assert pid > 0
    ended = not harness.alive(pid)
    assert ended in (True, False)
    return ended


@test
def many_unknown_plugins_added_at_once_are_asked_for_one_at_a_time_and_each_once():
    """a snapshot of 21 plugins no layer holds started 21 asks at once, and a 4 GB box had no memory left for its shell"""
    w = World()
    hold, running = os.path.join(w.dir, "go"), os.path.join(w.dir, "running")
    os.makedirs(running)
    for name in PROGRAMS:
        w.exe(os.path.join("bin", name), STANDIN % {"name": name, "extra": OVERLAP})
    try:
        uris = more_plugins(w, 21)
        d = w.daemon(env={"ASK_HOLD": hold, "ASK_RUNNING": running})
        try:
            for n, uri in enumerate(uris):
                d.expect("add %s %d" % (uri, n), "resp %d" % n)
            wait_for(lambda: len(scanned(w)) == 21, "every plugin is scanned")
            wait_for(lambda: qualified(w), "the first ask runs")
            time.sleep(1)
            check(len(qualified(w)) == 1, "one ask runs, the others wait: %s" % qualified(w))
            check(all(d.send("description_get %s" % uri) == resp("DESCRIPTOR_PENDING") for uri in uris), "one that waits is pending")
            d.expect("add %s 30" % uris[0], "resp 30")      # its ask runs
            d.expect("add %s 31" % uris[20], "resp 31")     # its ask waits
            write(hold, b"")
            for n in range(1, 22):      # the asks run in turn: each has the ceiling, not all of them together
                wait_for(lambda: len(runs(w, "omx-lv2ui-sync")) >= n, "plugin %d of 21 is asked for" % n)
            wait_for(lambda: d.send("description_get %s" % uris[20]) == resp("DESCRIPTOR_ABSENT"), "the last ask ends")
            check(sorted(qualified(w)) == uris, "each once: %s" % qualified(w))
            with open(running + ".counts") as f:
                check(set(f.read().split()) == {"1"}, "no two programs of the asks ran at once")
        finally:
            d.close()
    finally:
        w.close()


@test
def an_ask_that_waits_is_dropped_with_its_plugin_and_a_later_add_asks_again():
    w = World()
    hold = os.path.join(w.dir, "go")
    try:
        first, removed, back = more_plugins(w, 3)
        d = w.daemon(env={"ASK_HOLD": hold})
        try:
            d.expect("add %s 0" % first, "resp 0")
            wait_for(lambda: qualified(w) == [first], "the first ask runs")
            for n, uri in ((1, removed), (2, back)):
                d.expect("add %s %d" % (uri, n), "resp %d" % n)
                d.expect("description_get %s" % uri, resp("DESCRIPTOR_PENDING"))
                d.expect("remove %d" % n, "resp 0")
                d.expect("description_get %s" % uri, resp("DESCRIPTOR_ABSENT"))
            d.expect("add %s 2" % back, "resp 2")
            write(hold, b"")
            wait_for(lambda: len(runs(w, "omx-lv2ui-sync")) == 2, "the asks end")
            time.sleep(0.3)
            check(qualified(w) == [first, back], "none for the plugin that is gone: %s" % qualified(w))
            d.expect("add %s 1" % removed, "resp 1")
            wait_for(lambda: qualified(w) == [first, back, removed], "added again it is asked for")
        finally:
            d.close()
    finally:
        w.close()


@test
def a_program_of_the_ask_that_dies_or_takes_too_long_or_too_much_memory_ends_and_the_next_one_runs():
    """its children end with it, the log names the reason, the plugin plays on with its declared pages, and its ask goes on
    with the programs that are left"""
    for extra, limits, reason in (
            (DYING, {}, "plugin-qualify-sync was killed by signal 11"),
            # the ask runs at the lowest priority: on a busy host its child needs seconds to say its pid
            (STUCK, {"PLUGIN_HOSTD_TEST_ASK_MS": "8000"}, "plugin-qualify-sync was stopped: it ran longer than 8 s"),
            (HUNGRY, {"PLUGIN_HOSTD_TEST_ASK_KB": str(200 << 10)}, "plugin-qualify-sync was stopped: it and its children held ")):
        w = World()
        try:
            bad, good = more_plugins(w, 2)
            left = os.path.join(w.dir, "left")
            w.exe(os.path.join("bin", "plugin-qualify-sync"), STANDIN % {"name": "plugin-qualify-sync", "extra": extra % bad[4:]})
            d = w.daemon(env=dict(limits, ASK_LEFT=left))
            try:
                d.expect("add %s 0" % bad, "resp 0")
                wait_for(lambda: qualified(w) == [bad], "the first ask runs")
                d.expect("add %s 1" % good, "resp 1")
                wait_for(lambda: "%s: a program of the ask failed: %s" % (bad, reason) in d.log(), "the log names the reason: %s" % reason, 40)
                with open(left) as f:
                    pid = int(f.read())
                wait_for(lambda: gone(pid), "%s: no process of it is left" % reason)
                check(d.holder(0)[1]["state"] == "up" and pages(d, 0) == DECLARED_PAGES, "the plugin plays on: %s" % d.workers())
                wait_for(lambda: len(runs(w, "omx-lv2ui-sync")) == 2, "its own ask and the next plugin's run to their ends", 20)
                check(qualified(w) == [bad, good], "the ask that ended is not run again: %s" % qualified(w))
            finally:
                d.close()
        finally:
            w.close()


# plugin-qualify-sync as the held insert meets it: the store it leaves (RECORDED, put beside by the test), and its exit
RECORDS = """
[ -n "$RECORDED" ] && cp "$RECORDED" "$RECORDED.part" && mv "$RECORDED.part" "$PLUGIN_HOSTD_TEST_QUALIFICATION_STORE"
exit %d
"""
FAILS = """
[ "$1" = describe ] && exit 1
"""


def held_daemon(w, env=None):
    """The daemon under first-use over a qualification store that holds nothing: a plugin's first add is held.

    PRE: w is a World.
    POST: none: a daemon that answers; the caller closes it."""
    assert isinstance(w, World)
    store = os.path.join(w.dir, "qualification.sqlite")
    if not os.path.exists(store):
        qual_fixture.build_pins(store, [])
    return w.daemon(conf={"require_pins": 1, "pin_mode": "first-use", "pin_store": os.path.join(w.dir, "pins.learned")},
                    env=dict({"PLUGIN_HOSTD_TEST_QUALIFICATION_STORE": store}, **(env or {})))


def recorded(w, **kw):
    """The path of a store as a check leaves it, not yet where the daemon reads it.

    PRE: kw is crashed=True for a check the plugin crashed; else the record is a suitable one, isolated by its run alone, or
    with shares=True one that may share a worker.
    POST: a file."""
    path = os.path.join(w.dir, "recorded.sqlite")
    files = [(os.path.basename(w.clap), sha(w.clap))]
    scheme, _, layout = subprocess.check_output([FAKE, "-L"], text=True).strip().partition(":")
    if kw.get("crashed"):
        qual_fixture.build_pins(path, [], no_figures=[("clap", CLAP_ID, "omx-clap-host", "probe.crashed", files)])
    else:
        qual_fixture.build_pins(path, [{"format": "clap", "uri": CLAP_ID, "files": files, "layout": (scheme, layout), "rating": "suitable",
                                        "steps": [] if kw.get("shares") else [("isolated", "isolated")]}])
    assert os.path.exists(path)
    return path


def held(d, inst, state="no-verdict"):
    return d.send("instance_info %d" % inst) == harness.held_info(state)


# the children read each page and copy none: m[:] would be 150 MB more in each of them, for a moment
SHARING = """
[ "$1" = describe ] && exec "%s" -c 'import mmap, os, time
m = mmap.mmap(-1, 150 << 20)
m.write(bytes(150 << 20))
for _ in range(3):
    if os.fork() == 0:
        sum(m[k] for k in range(0, len(m), 4096))
        time.sleep(3)
        os._exit(0)
time.sleep(3)
open(os.environ["ASK_LEFT"], "w").close()'
""" % sys.executable


@test
def pages_that_the_programs_of_an_ask_share_count_once_against_its_memory():
    """four processes over the same 150 MB hold some 180 MB, not 600"""
    w = World()
    try:
        left = os.path.join(w.dir, "left")
        w.exe(os.path.join("bin", "omx-panel"), STANDIN % {"name": "omx-panel", "extra": SHARING})
        d = w.daemon(env={"PLUGIN_HOSTD_TEST_ASK_KB": str(450 << 10), "ASK_LEFT": left})
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            wait_for(lambda: len(runs(w, "omx-lv2ui-sync")) == 1, "the ask runs to its end", 30)
            check(os.path.exists(left) and "was stopped" not in d.log(), "it was not stopped: %s" % d.log()[-600:])
        finally:
            d.close()
    finally:
        w.close()


@test
def a_check_that_ends_with_no_verdict_for_any_reason_makes_the_held_insert_live_alone():
    """Dexed was silent on a 4 GB box for ever: its ask had ended, and no check was to come. Added again it waits for
    nothing; a program that never answers is stopped at its limit"""
    for extra, limits in ((RECORDS % 2, {}), (RECORDS % 0, {}), (DYING % "", {}),
                          (STUCK % "", {"PLUGIN_HOSTD_TEST_ASK_MS": "4000"})):
        w = World()
        try:
            hold = os.path.join(w.dir, "go")
            w.exe(os.path.join("bin", "plugin-qualify-sync"), STANDIN % {"name": "plugin-qualify-sync", "extra": extra})
            d = held_daemon(w, dict(limits, ASK_HOLD=hold, ASK_LEFT=os.path.join(w.dir, "left")))
            try:
                d.expect("add %s 0" % w.clap_uri, "resp 0")
                wait_for(lambda: runs(w, "plugin-qualify-sync"), "the check runs")
                check(d.workers() == {} and held(d, 0), "held while its check runs: %s" % d.workers())
                write(hold, b"")
                wait_for(lambda: d.workers() != {}, "the insert is live: %s" % extra, 20)
                check(d.holder(0)[1]["place"] == "own", "alone: %s" % d.workers())
                d.expect("remove 0", "resp 0")
                d.expect("add %s 1" % w.clap_uri, "resp 1")
                check(d.holder(1)[1]["place"] == "own", "added again it waits for nothing: %s" % d.workers())
            finally:
                d.close()
        finally:
            w.close()


@test
def a_check_the_plugin_crashed_keeps_the_insert_held_at_the_end_of_its_ask():
    """the one end that holds it: the crash the check wrote into the store, read when the check ends"""
    w = World()
    try:
        w.exe(os.path.join("bin", "plugin-qualify-sync"), STANDIN % {"name": "plugin-qualify-sync", "extra": RECORDS % 2})
        d = held_daemon(w, {"RECORDED": recorded(w, crashed=True), "PLUGIN_HOSTD_TEST_HOLD_MS": "3000"})
        try:
            d.expect("add %s 0" % w.clap_uri, "resp 0")
            wait_for(lambda: held(d, 0, "refused"), "the crash is read: %s" % d.send("instance_info 0"))
            time.sleep(4)
            check(d.workers() == {} and held(d, 0, "refused"), "it stays held: %s" % d.workers())
        finally:
            d.close()
    finally:
        w.close()


@test
def a_description_that_fails_stops_neither_the_check_nor_the_programs_after_it():
    """the check's record is read at its end, with no word from the spool, and the generators still run"""
    for extra, limits in ((FAILS, {}), (HUNGRY % "describe", {"PLUGIN_HOSTD_TEST_ASK_KB": str(200 << 10)})):
        w = World()
        try:
            w.exe(os.path.join("bin", "plugin-qualify-sync"), STANDIN % {"name": "plugin-qualify-sync", "extra": RECORDS % 0})
            w.exe(os.path.join("bin", "omx-panel"), STANDIN % {"name": "omx-panel", "extra": extra})
            d = held_daemon(w, dict(limits, RECORDED=recorded(w), ASK_LEFT=os.path.join(w.dir, "left")))
            try:
                d.expect("add %s 0" % w.clap_uri, "resp 0")
                wait_for(lambda: d.workers() != {}, "the record places it", 20)
                check("runs alone" not in d.log(), "by its verdict: %s" % d.log()[-600:])
                d.expect("add %s 1" % w.lv2_uri, "resp 1")
                wait_for(lambda: len(runs(w, "omx-lv2ui-sync")) == 1, "the generators run after it", 20)
                check("a program of the ask failed: omx-panel " in d.log(), "the log names it: %s" % d.log()[-600:])
            finally:
                d.close()
        finally:
            w.close()


@test
def a_held_insert_nobody_checks_goes_live_alone_when_its_wait_is_over():
    """no program of the ask is installed and nobody answers the spool"""
    w = World(programs=())
    try:
        d = held_daemon(w, {"PLUGIN_HOSTD_TEST_HOLD_MS": "2000"})
        try:
            d.expect("add %s 0" % w.clap_uri, "resp 0")
            check(d.workers() == {} and held(d, 0), "held first: %s" % d.workers())
            wait_for(lambda: d.workers() != {}, "live once the wait is over")
            check(d.holder(0)[1]["place"] == "own", "alone: %s" % d.workers())
        finally:
            d.close()
    finally:
        w.close()


@test
def an_insert_whose_check_has_not_started_or_not_ended_in_time_goes_live_alone_and_the_log_tells_which():
    """one check runs at a time: the second plugin's waits for the first's, and the time of both runs from their adds"""
    w = World()
    try:
        first, second = more_plugins(w, 2)
        d = held_daemon(w, {"PLUGIN_HOSTD_TEST_HOLD_MS": "4000", "ASK_HOLD": os.path.join(w.dir, "never")})
        try:
            d.expect("add %s 0" % first, "resp 0")
            wait_for(lambda: runs(w, "plugin-qualify-sync"), "the first plugin's check runs")
            d.expect("add %s 1" % second, "resp 1")
            check(d.workers() == {} and held(d, 0) and held(d, 1), "both held first: %s" % d.workers())
            wait_for(lambda: len(d.workers()) == 2, "both live, each alone", 20)
            check(len(runs(w, "plugin-qualify-sync")) == 1, "the second check never started")
            for uri, why in ((first, "its check has not ended in time"), (second, "it was not checked yet")):
                check("%s: %s" % (uri[len("lv2:"):], why) in d.log(), "the log says %s: %s" % (why, d.log()[-900:]))
        finally:
            d.close()
    finally:
        w.close()


@test
def a_plugin_whose_files_have_a_record_is_placed_by_it_and_waits_for_no_ask():
    """isolated it runs alone; one that may share joins the pool it is asked for, which takes no plugin without a verdict"""
    for shares, asked, place in ((False, "", "own"), (True, " pool:p", "pool:p")):
        w = World()
        try:
            w.exe(os.path.join("bin", "plugin-qualify-sync"), STANDIN % {"name": "plugin-qualify-sync", "extra": RECORDS % 2})
            shutil.copy(recorded(w, shares=shares), os.path.join(w.dir, "qualification.sqlite"))
            d = held_daemon(w, {"ASK_HOLD": os.path.join(w.dir, "never")})
            try:
                d.expect("add %s 0%s" % (w.clap_uri, asked), "resp 0")
                check(d.holder(0)[1]["place"] == place, "placed at its add: %s" % d.workers())
                check("no verdict" not in d.log(), "by its record: %s" % d.log()[-600:])
            finally:
                d.close()
        finally:
            w.close()


@test
def the_daemons_end_ends_the_ask_that_runs_with_its_children_and_starts_none_that_waits():
    """the program and its child ignore SIGTERM: the daemon waited for them for ever"""
    w = World()
    try:
        uris = more_plugins(w, 3)
        left = os.path.join(w.dir, "left")
        w.exe(os.path.join("bin", "plugin-qualify-sync"), STANDIN % {"name": "plugin-qualify-sync", "extra": STUCK % ""})
        d = w.daemon(env={"ASK_LEFT": left})
        try:
            for n, uri in enumerate(uris):
                d.expect("add %s %d" % (uri, n), "resp %d" % n)
            wait_for(lambda: os.path.exists(left) and os.path.getsize(left), "the first ask runs")
            began = time.monotonic()
            d.send("quit")
            d.proc.wait(20)
            check(time.monotonic() - began < 10, "the daemon ends: %.1f s" % (time.monotonic() - began))
            with open(left) as f:
                pid = int(f.read())
            # the daemon has sent the kill when it ends; the child, no child of its own, ends a moment later
            wait_for(lambda: gone(pid), "the program's child ends with the daemon")
            check(len(qualified(w)) == 1, "no ask that waited was started: %s" % qualified(w))
        finally:
            d.close()
    finally:
        w.close()


# ---------------------------------------------------------------- the setting ask_unknown

@test
def ask_unknown_0_runs_none_and_add_ask_still_runs_them():
    """ask_unknown 0 never asks: an add with no last word runs no child and the key stays absent, not pending; the add
    word ask overrides the setting for that add, and runs them for that plugin only"""
    w = World()
    try:
        d = w.daemon(conf={"ask_unknown": "0"})
        try:
            d.expect("add %s 0" % w.lv2_uri, "resp 0")
            d.expect("add %s 1 own" % w.clap_uri, "resp 1")
            time.sleep(0.5)
            check(w.asked() == [], "ask_unknown 0 runs none: %s" % w.asked())
            d.expect("description_get %s" % w.lv2_uri, resp("DESCRIPTOR_ABSENT"))
            mark = d.mark()
            d.expect("add %s 2 ask" % w.lv2_uri, "resp 2")
            d.wait_event("description_changed %s" % w.lv2_uri, since=mark)
            qualify = runs(w, "plugin-qualify-sync")
            check(len(qualify) == 1 and qualify[0].split()[2] == UNGROUPED, "add ... ask with ask_unknown 0 runs them: %s" % w.asked())
            check(not [l for l in w.asked() if w.clap in l], "never for the other plugin: %s" % w.asked())
        finally:
            d.close()
    finally:
        w.close()


@test
def ask_unknown_1_asks_and_add_no_ask_still_stops_it():
    """ask_unknown 1 always asks: the add word no-ask overrides it for that add, and an add with no last word asks"""
    w = World()
    try:
        d = w.daemon(conf={"ask_unknown": "1"})
        try:
            d.expect("add %s 0 no-ask" % w.lv2_uri, "resp 0")
            time.sleep(0.5)
            check(w.asked() == [], "add ... no-ask with ask_unknown 1 runs none: %s" % w.asked())
            mark = d.mark()
            d.expect("add %s 1" % w.clap_uri, "resp 1")
            d.wait_event("description_changed %s" % w.clap_uri, since=mark)
            qualify = runs(w, "plugin-qualify-sync")
            check(len(qualify) == 1 and w.clap in qualify[0], "ask_unknown 1 asks for that plugin: %s" % w.asked())
        finally:
            d.close()
    finally:
        w.close()


@test
def with_plugin_qualify_sync_absent_ask_unknown_1_logs_the_reason_once_and_auto_says_nothing():
    """1 is the add word ask made the default: with plugin-qualify-sync absent no child runs and the reason is logged
    once; auto, the default, asks nothing and reports nothing, so the plugin loads as today"""
    w = World(programs=[p for p in PROGRAMS if p != "plugin-qualify-sync"])
    try:
        for setting, said_want in (("1", 1), ("auto", 0), (None, 0)):
            d = w.daemon(conf={"ask_unknown": setting} if setting else {})
            try:
                d.expect("add %s 0" % w.lv2_uri, "resp 0")
                d.expect("add %s 1" % w.clap_uri, "resp 1")
                time.sleep(0.5)
                check(w.asked() == [], "ask_unknown %s: no child runs: %s" % (setting, w.asked()))
                check(pages(d, 0) == DECLARED_PAGES, "ask_unknown %s: the plugin loads as today: %s" % (setting, pages(d, 0)))
                said = d.log().count("plugin-qualify-sync is not installed")
                check(said == said_want, "ask_unknown %s: the reason is logged %d times, want %d\n%s" %
                      (setting, said, said_want, d.log()[-600:]))
            finally:
                d.close()
    finally:
        w.close()

if __name__ == "__main__":
    if not have_command():
        print("skipping description_test: omx-panel-db is not installed (omx-panel-db, from omx-panel)", file=sys.stderr)
        sys.exit(77 if os.environ.get("DESCRIPTION_TEST_REQUIRED") else 0)
    sys.exit(run_tests(TESTS))
