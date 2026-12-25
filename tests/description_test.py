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
- the setting ask_unknown (plugin-hostd#246, declared by plugin-hostd-protocol#157): auto, the default, asks when
  plugin-qualify-sync is on the path and quietly does nothing when it is absent; 1 asks as the add word ask does, so with
  plugin-qualify-sync absent it logs the reason once; 0 asks nothing. The add's last word overrides it either way.
"""
import glob, os, shutil, stat, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
from desc_store_fixture import Store, have_command
from harness import Daemon, check, resp, run_tests, wait_for
from scan_fixture import sha, write
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

EXE = os.path.abspath(os.environ.get("PLUGIN_HOSTD", "./tests/plugin-hostd-test"))
FAKE = os.path.abspath(os.environ.get("FAKE_HOST", "tests/fake-host"))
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
            self.exe(os.path.join("bin", name), STANDIN % {"name": name, "extra": DESCRIBE if name == "omx-panel" else ""})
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

    def daemon(self, conf=None, env=None):
        c = {"probe": self.scanner, "lv2_path": self.lv2_dir, "descriptor_dir": self.descriptors, "clap_path": os.path.dirname(self.clap)}
        c.update(conf or {})
        e = {"PATH": self.bin + ":" + self.sysbin, "ASK_LOG": self.ask_log, "SCAN_LOG": self.scan_log,
             "DESC_STORE_DIR": self.store.dir, "DESC_BUNDLE": self.bundle, "DESC_GROUPS": repr(STORE_GROUPS),
             "DESC_FIXTURE_DIR": os.path.dirname(os.path.abspath(__file__))}
        e.update(self.store.daemon_env())
        e.update(env or {})
        return Daemon(EXE, FAKE, conf=c, env=e)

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
