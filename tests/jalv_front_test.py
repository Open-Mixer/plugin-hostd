#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The program plugin-hostd-jalv against jalv's options, commands and lines, with a real plugin-hostd behind it.

The program starts its own daemon and writes its own configuration. PLUGIN_HOSTD names a wrapper here, which starts the
test build of the daemon with the stand-in worker (tests/fake_host.c) and otherwise as the program asked. The plugin is
urn:plugin-hostd:test:controls of tests/plugin-hostd-fixture.lv2. No JACK server is needed. What needs a worker that loads
the plugin is in tests/jalv_front_e2e.py: the presets it writes, and those written after it started.

JALV_FRONT names another copy of the program (tests/sabotage.py).
"""
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ports_given  # noqa: E402
import harness  # noqa: E402
from harness import Fail, alive, check, run_tests, wait_for  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FRONT = os.path.abspath(os.environ.get("JALV_FRONT") or os.path.join(HERE, "..", "src", "plugin-hostd-jalv"))
DAEMON = os.path.abspath(os.environ["PLUGIN_HOSTD"])
REAL_WORKER = os.environ.get("JALV_FRONT_WORKER")  # omx-clap-host, for the tests that need one (jalv_front_e2e.py)
WORKER = os.path.abspath(REAL_WORKER or os.environ["FAKE_HOST"])
URI = "urn:plugin-hostd:test:controls"
PRESETS = "http://lv2plug.in/ns/ext/presets#"

# what help prints, which also marks the end of what a command before it printed
HELP_FIRST = "Commands:"
HELP_LAST = "  bypass 0|1        Let the sound through as it came in"

CONTROLS = ["#CTR> 0#gain=1.000000", "#CTR> 2#mode=2.000000", "#CTR> 3#amount=0.250000", "#CTR> 4#file=",
            "#CTR> 5#note=0.000000", "#CTR> 6#rate=0.000000", "bypass=0"]


class Front:
    """The program at work in a directory of its own.

    Invariant: lines has what it printed on the standard output so far, in order; the standard error is in a file."""

    def __init__(self, *options, uri=URI, env=None, ready=True, bundles=()):
        """bundles: more LV2 bundles of this run. Post: with ready, the program has printed its prompt."""
        self.tmp = tempfile.mkdtemp(prefix="plugin-hostd-jalv-test.")
        self.work = self.path("work")
        os.mkdir(self.work)
        self.world(bundles)
        self.wrapper()
        self.say_path, self.log_path, self.err_path = self.path("say"), self.path("worker.log"), self.path("err")
        e = dict(os.environ, PLUGIN_HOSTD=self.path("wrapper"), LV2_PATH=self.path("lv2"), PWD=self.work,
                 FAKE_LOG=self.log_path, FAKE_SAY=self.say_path, HOME=self.tmp, XDG_RUNTIME_DIR=self.tmp,
                 PLUGIN_HOSTD_TEST_QUALIFICATION_STORE=self.path("qualification.sqlite"), **(env or {}))
        harness.private_server(e)
        self.lines, self.seen, self.ended = [], 0, False
        with open(self.err_path, "w") as err:
            self.proc = subprocess.Popen(
                [sys.executable, FRONT, *options, uri], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                cwd=self.work, env=e, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
        threading.Thread(target=self.read, daemon=True).start()
        self.children = set()
        if ready:
            self.prompt = self.until("> ")
            self.children = descendants(self.proc.pid)
            check(len(self.children) >= 2, "the program has a daemon and a worker, has %s" % self.children)

    def path(self, *names):
        """A name inside the test's own directory."""
        return os.path.join(self.tmp, *names)

    def world(self, bundles):
        """Post: the LV2 path of this run has the fixture's bundle, a bundle of presets of its own and the given bundles,
        and no other."""
        os.mkdir(self.path("lv2"))
        for bundle in (os.path.join(HERE, "plugin-hostd-fixture.lv2"), *bundles):
            os.symlink(bundle, self.path("lv2", os.path.basename(bundle)))
        bundle = self.path("lv2", "controls-presets.lv2")
        os.mkdir(bundle)
        head = ("@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n@prefix pset: <%s> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                "@prefix state: <http://lv2plug.in/ns/ext/state#> .\n") % PRESETS
        with open(os.path.join(bundle, "manifest.ttl"), "w") as f:
            f.write(head + "".join("<%s.ttl> a pset:Preset ; lv2:appliesTo <%s> ; rdfs:seeAlso <%s.ttl> .\n" % (n, URI, n)
                                   for n in ("half", "whole%20tone")))
        with open(os.path.join(bundle, "half.ttl"), "w") as f:
            f.write(head + '<> a pset:Preset ; lv2:appliesTo <%s> ; rdfs:label "Half" ;\n'
                    'lv2:port [ lv2:symbol "gain" ; pset:value 0.5 ] , [ lv2:symbol "trim" ; pset:value 0.125 ] .\n' % URI)
        with open(os.path.join(bundle, "whole tone.ttl"), "w") as f:
            f.write(head + '<> a pset:Preset ; lv2:appliesTo <%s> ; rdfs:label "Whole tone" ;\n'
                    'lv2:port [ lv2:symbol "mode" ; pset:value 3 ] ;\n'
                    'state:state [ <%s#amount> 0.75 ; <%s#file> <a%%20sound.wav> ; <%s#note> "la" ] .\n' % (URI, URI, URI, URI))

    def wrapper(self):
        """Post: a program that starts the daemon's test build with the options it is given, the worker added to the
        configuration they name, and keeps the options in the file args and the configuration as it came in conf. With
        AT_START in the environment, a Python program that is given the options first, and what it says is in at_start."""
        lines = {"mod_host": WORKER, "clap_host": WORKER, "lv2_worker": "omx-clap-host" if REAL_WORKER else "mod-host", "state_root": self.tmp,
                 "ready_timeout_ms": 20000, "rpc_timeout_ms": 10000, "backoff_base_ms": 20, "pins_dir": "",
                 "descriptor_dir": self.path("descriptors"), "probe": self.path("no-probe"),
                 "history_file": self.path("history")}
        with open(self.path("add.conf"), "w") as f:
            f.writelines("%s %s\n" % line for line in lines.items())
        with open(self.path("wrapper"), "w") as f:
            f.write('#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/args"\nfor conf; do :; done\ncp "$conf" "%s/conf"\n'
                    'cat "$conf" "%s/add.conf" > "%s/both.conf"\n[ -z "$AT_START" ] || "%s" "$AT_START" "$@" > "%s/at_start"\n'
                    'exec "%s" "$@" -c "%s/both.conf"\n'
                    % (self.tmp, self.tmp, self.tmp, self.tmp, sys.executable, self.tmp, DAEMON, self.tmp))
        os.chmod(self.path("wrapper"), 0o755)

    def read(self):
        """Keep each line of the program's standard output, until its end."""
        for line in self.proc.stdout:
            self.lines.append(line.decode(errors="surrogateescape").rstrip("\n"))
        self.ended = True

    def until(self, last):
        """The lines printed since the last call, up to the line last. Fail when the program ends without it."""
        def found():
            if last in self.lines[self.seen:]:
                return True
            if self.ended:
                raise Fail("the program ended before %r, said %s and %s" % (last, self.lines[self.seen:], self.errors()))
            return False
        wait_for(found, "the line %r after %s, errors %s" % (last, self.lines[self.seen:], self.errors()), timeout=30)
        end = self.lines.index(last, self.seen) + 1
        lines, self.seen = self.lines[self.seen:end], end
        return lines

    def send(self, line):
        """Write one line on the program's input."""
        self.proc.stdin.write(line.encode() + b"\n")
        self.proc.stdin.flush()

    def ask(self, line):
        """What a command prints on the standard output."""
        self.send(line)
        self.send("help")
        lines = self.until(HELP_LAST)
        return lines[:lines.index(HELP_FIRST)]

    def refused(self, line):
        """The error lines a command prints; Fail when it prints on the standard output too."""
        before = len(self.errors())
        check(self.ask(line) == [], "%r prints nothing on the standard output" % line)
        return self.errors()[before:]

    def errors(self):
        """The error lines so far, without what the daemon logs."""
        with open(self.err_path, errors="replace") as f:
            return [line[len("error: "):].rstrip("\n") for line in f if line.startswith("error: ")]

    def worker_lines(self):
        """The commands the worker has had, without the process number the stand-in writes first and without the daemon's
        own checkpoints."""
        with open(self.log_path) as f:
            lines = [line.partition(" ")[2] for line in f.read().splitlines()]
        return [line for line in lines if not line.startswith("state_save ")]

    def says(self, *lines):
        """The plugin says these feedback lines of itself; the lines the program prints for them.

        They go out on a setting of mode, whose own value stays 2."""
        with open(self.say_path, "w") as f:
            f.write("\n".join(lines) + "\nparam_set 0 mode 2\n")
        self.send("mode=2")
        return self.until("#CTR> 2#mode=2.000000")[:-1]

    def end(self):
        """The program's exit status, once it has ended and nothing it started is left."""
        status = self.proc.wait(20)
        wait_for(lambda: not [p for p in self.children if alive(p)], "the end of %s" % self.children, timeout=20)
        return status

    def close(self):
        """Post: nothing of this run is left."""
        self.children |= descendants(self.proc.pid)
        self.proc.kill()
        self.proc.wait()
        for pid in self.children:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
        shutil.rmtree(self.tmp, ignore_errors=True)


def descendants(pid):
    """The processes pid started and those they started."""
    parents = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open("/proc/%s/stat" % name) as f:
                    parents[int(name)] = int(f.read().rsplit(")", 1)[1].split()[1])
            except (FileNotFoundError, ProcessLookupError):
                continue
    found = {pid}
    while True:
        more = {p for p, parent in parents.items() if parent in found} | found
        if more == found:
            return found - {pid}
        found = more


def daemon_and_worker(front):
    """(the daemon's process, the worker's). Under qemu-user the first word is the emulator's and the program comes after it."""
    programs = [os.path.basename(DAEMON), os.path.basename(WORKER)]
    found = {}
    for pid in front.children:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            words = [os.path.basename(word) for word in f.read().decode(errors="replace").split("\0")]
        found.update({name: pid for name in [word for word in words if word in programs][:1]})
    return found[programs[0]], found[programs[1]]


def test(*options, **how):
    """A test that gets a program started with these options, and leaves nothing of it."""
    def wrap(fn):
        def run():
            front = Front(*options, **how)
            try:
                fn(front)
            finally:
                front.close()
        TESTS.append((fn.__name__, run))
        return run
    return wrap


TESTS = []


def equal(got, want, what):
    """Fail, with both, when got is not want."""
    check(got == want, "%s: %s, not %s" % (what, got, want))


@test("-n", "a client")
def start(front):
    """The daemon is asked for one plugin in a process of its own under the client's name; the prompt comes after."""
    equal(front.prompt, ["JACK Name:    a client", "> "], "the first lines")
    adds = [line for line in front.worker_lines() if line.startswith("add ")]
    equal(adds, ['add %s 0 "a client"' % URI], "one plugin is loaded")
    with open(front.path("args")) as f:
        args = f.read().split("\n")
    check("--placement=none" in args and "-n" in args, "the daemon stays in the foreground and places nothing: %s" % args)
    with open(front.path("conf")) as f:
        equal(f.read(), "require_pins 0\nask_unknown 0\n", "the configuration of a program of one plugin")
    equal(front.errors(), [], "no error")


@test(env={"AT_START": os.path.join(HERE, "ports_given.py")})
def the_ports_of_its_daemon_are_held(front):
    """No other program is given one of the two ports before the daemon listens on it (plugin-hostd#145): the daemon would
    end, or the program would be connected to a stranger. Once the daemon listens the program holds neither."""
    ports_given.can_ask()
    with open(front.path("at_start")) as f:
        equal(f.read(), "given [[], []]\n", "who was given them at the daemon's start")
    fds = "/proc/%d/fd" % front.proc.pid
    sockets = [fd for fd in os.listdir(fds) if os.readlink(os.path.join(fds, fd)).startswith("socket:")]
    equal(len(sockets), 2, "the program's sockets, its two connections to the daemon")


@test()
def the_name_without_an_option(front):
    """The client has the plugin's name in characters a client name may have."""
    equal(front.prompt[0], "JACK Name:    plugin-hostd_fixture__controls__all_", "the name")


@test("-n", "place=1")
def a_name_that_starts_as_a_placement(front):
    """It names the client all the same."""
    equal([line for line in front.worker_lines() if line.startswith("add ")], ["add %s 0 place=1" % URI], "the client")


@test()
def numbering(front):
    """Ports first, then the writable properties by URI, then the ones that are only readable; notOnGUI is left out."""
    equal(front.ask("controls"), CONTROLS, "what can be set")
    equal([line.split("=")[0] for line in front.ask("monitors")], ["#MON> 1#level", "#MON> 6#rate", "#MON> 7#seen"],
          "what can be read")


@test()
def a_port_marked_not_on_gui_is_set_read_and_restored(front):
    """trim is notOnGUI: jalv's numbers and the lists of controls and monitors stay as they were, and the port is the
    last number, set by index and by symbol, read by `hidden` with the hint (#HID>), moved by the plugin, and given its
    value by a preset."""
    equal(front.ask("hidden"), ["#HID> 8#trim=0.500000"], "read at the start (its default)")
    equal(front.ask("set trim 0.25"), [], "set by symbol")
    equal(front.worker_lines()[-1], "param_set 0 trim 0.25", "it reaches the plugin")
    equal(front.ask("set 8 0.75"), [], "set by index")
    equal(front.worker_lines()[-1], "param_set 0 trim 0.75", "it reaches the plugin by index")
    equal(front.ask("hidden"), ["#HID> 8#trim=0.750000"], "read after a set")
    equal(front.ask("controls"), CONTROLS, "the list jalv prints has no hidden port")
    equal(front.says("param_set 0 trim 0.5"), ["#HID> 8#trim=0.500000"], "a value the plugin moved")
    equal(front.ask("preset " + preset(front, "half")), ["#CTR> 0#gain=0.500000", "#HID> 8#trim=0.125000"],
          "a preset gives it its value")
    equal(front.ask("hidden"), ["#HID> 8#trim=0.125000"], "read after the preset")
    equal(front.errors(), [], "no error")


@test()
def an_unknown_port_among_known_ones_loses_none_of_them(front):
    """Three commands in one write, the middle one naming no port: the first and the last are done, the middle one is
    one error line."""
    front.proc.stdin.write(b"gain=0.5\nnoport=1\ntrim=0.25\n")
    front.proc.stdin.flush()
    wait_for(lambda: front.worker_lines()[-1] == "param_set 0 trim 0.25", "the last command", timeout=20)
    equal([l for l in front.worker_lines() if l.startswith("param_set ")], ["param_set 0 gain 0.5", "param_set 0 trim 0.25"],
          "what reached the plugin")
    equal(front.errors(), ["unknown control `noport'"], "the one refused")
    equal(front.ask("controls")[0], "#CTR> 0#gain=0.500000", "the first kept")
    equal(front.ask("hidden"), ["#HID> 8#trim=0.250000"], "the last kept")


@test()
def set_by_index_and_symbol(front):
    """Each way to set a control reaches the plugin in full, prints nothing, and is what controls prints after."""
    for line, sent, index, said in (
            ("set 0 1.5", "param_set 0 gain 1.5", 0, "#CTR> 0#gain=1.500000"),
            ("set gain 0.123456", "param_set 0 gain 0.123456", 0, "#CTR> 0#gain=0.123456"),
            ("mode=3", "param_set 0 mode 3", 1, "#CTR> 2#mode=3.000000"),
            ("set 3 0.5", "patch_set 0 %s#amount 0.5" % URI, 2, "#CTR> 3#amount=0.500000"),
            ("set 4 /a/b.wav", "patch_set 0 %s#file /a/b.wav" % URI, 3, "#CTR> 4#file=/a/b.wav"),
            ('file=/a "b" c.wav', 'patch_set 0 %s#file "/a \\"b\\" c.wav"' % URI, 3, '#CTR> 4#file=/a "b" c.wav'),
            ("rate=1e-1", "patch_set 0 %s#rate 0.1" % URI, 5, "#CTR> 6#rate=0.100000"),
            ("set 0 -2.5 and more", "param_set 0 gain -2.5", 0, "#CTR> 0#gain=-2.500000"),
            ("gain=INF", "param_set 0 gain inf", 0, "#CTR> 0#gain=inf")):
        equal(front.ask(line), [], "%r prints nothing" % line)
        equal(front.worker_lines()[-1], sent, "%r reaches the plugin" % line)
        equal(front.ask("controls")[index], said, "controls after %r" % line)
    equal(front.errors(), [], "no error")


@test()
def bypass(front):
    """In the three forms, with the last line of controls; a plugin has no control of that name here."""
    for line, value in (("bypass 1", 1), ("set bypass 0", 0), ("bypass=1", 1), ("bypass 0", 0)):
        equal(front.ask(line), [], "%r prints nothing" % line)
        equal(front.worker_lines()[-1], "bypass 0 %d" % value, "%r reaches the plugin" % line)
        equal(front.ask("controls")[-1], "bypass=%d" % value, "controls after %r" % line)
    equal(front.refused("bypass on"), ["wrong value type for bypass"], "a text")
    equal(front.ask("controls")[-1], "bypass=0", "a text changes nothing")


@test()
def wrong_input(front):
    """Each wrong line is one error line in jalv's words, reaches no plugin and changes nothing."""
    had = len(front.worker_lines())
    for line, said in (
            ("set nothing 1", "unknown control `nothing'"),
            ("nothing=1", "unknown control `nothing'"),
            ("chunk=1", "unknown control `chunk'"),
            ("set 9 1", "control index out of range"),
            ("set -1 1", "control index out of range"),
            ("set 0 loud", "wrong value type for control `gain'"),
            ("gain=", "wrong value type for control `gain'"),
            ("gain=.", "wrong value type for control `gain'"),
            ("note=word", "wrong value type for control `note'"),
            ("amount=much", "wrong value type for control `amount'"),
            ("gain = 1", "invalid command (try `help')"),
            ("control", "invalid command (try `help')"),
            ("preset", "invalid command (try `help')"),
            ("save preset ", "wrong name for a preset"),
            ("save preset a bank,name", "wrong name for a preset")):
        equal(front.refused(line), [said], "%r" % line)
    equal(front.ask(""), [], "an empty line")
    equal(len(front.worker_lines()), had, "nothing reached the plugin")
    equal(front.ask("controls"), CONTROLS, "nothing changed")


@test()
def a_line_with_a_nul(front):
    """A path that would end plugin-hostd's command in its middle is an error line, and the program goes on."""
    check("NUL" in front.refused("file=/a\0b.wav")[0], "the NUL is named: %s" % front.errors())
    equal(front.ask("controls"), CONTROLS, "nothing changed")


@test()
def help_text(front):
    """Every command of jalv's own list is there."""
    front.send("help")
    lines = front.until(HELP_LAST)
    for command in ("controls", "monitors", "presets", "preset URI", "presetd URI", "presetn URI",
                    "save preset [BANK_URI,] LABEL", "set INDEX VALUE", "set SYMBOL VALUE"):
        check(any(line.startswith("  " + command) for line in lines), "help names %s" % command)


@test()
def what_the_plugin_moves(front):
    """A value the plugin moved is a #CTR> line and what controls prints after; a text is jalv's nan."""
    equal(front.says("param_set 0 gain 0.75", "patch_set 0 %s#amount f 0.6" % URI,
                     "patch_set 0 %s#file p /a sound/of mine.wav" % URI, "patch_set 0 %s#note s some words" % URI,
                     "patch_set 0 %s#seen f 5" % URI, "param_set 0 rate 7"),
          ["#CTR> 0#gain=0.750000", "#CTR> 3#amount=0.600000", "#CTR> 4#file=/a sound/of mine.wav",
           "#CTR> 5#note=nan", "#CTR> 7#seen=5.000000", "#CTR> 6#rate=7.000000"], "the lines")
    equal(front.ask("controls"),
          ["#CTR> 0#gain=0.750000", "#CTR> 2#mode=2.000000", "#CTR> 3#amount=0.600000",
           "#CTR> 4#file=/a sound/of mine.wav", "#CTR> 5#note=nan", "#CTR> 6#rate=7.000000", "bypass=0"], "controls")
    equal(front.ask("monitors")[1:], ["#MON> 6#rate=7.000000", "#MON> 7#seen=5.000000"], "monitors")
    equal(front.says("param_set 0 gain 0.75", "param_set 1 gain 0.1", "param_set 0 other 1", "patch_set 0 urn:other f 1",
                     "cpu_load 1 2 3", "param_set 0"), ["#CTR> 0#gain=0.750000"], "what is of no control of this plugin")


@test()
def the_same_line_once(front):
    """A plugin that says one value again and again is one line, and is heard again after another."""
    equal(front.says("param_set 0 gain 0.75", "param_set 0 gain 0.75", "param_set 0 gain 0.5", "param_set 0 gain 0.75"),
          ["#CTR> 0#gain=0.750000", "#CTR> 0#gain=0.500000", "#CTR> 0#gain=0.750000"], "the lines")


@test()
def outputs_only_when_asked(front):
    """Without -p an output's value is what monitors prints, and nothing more; the stand-in counts it up."""
    asked = []

    def level():
        asked.append(front.ask("monitors")[0])
        return float(asked[-1].split("=")[1])
    wait_for(lambda: level() > 3, "the output's value", timeout=20)
    equal([line for line in front.lines if line.startswith("#MON> 1#level=")], asked, "the lines of the output")


@test("-p")
def outputs_as_they_move(front):
    """With -p each new value of an output is a #MON> line."""
    wait_for(lambda: len([line for line in front.lines if line.startswith("#MON> 1#level=")]) > 3, "four lines", timeout=20)
    values = [line for line in front.lines if line.startswith("#MON> 1#level=")]
    equal(len(values), len(set(values)), "no value twice")


@test("-c", "gain=0.5", "-c", "amount=0.125", "-c", "nothing=1", "-c", "gain", "-c", "mode=loud")
def controls_on_the_command_line(front):
    """Each -c sets a control before the prompt; a wrong one is an error line, and the rest are set."""
    controls = front.ask("controls")
    equal((controls[0], controls[2]), ("#CTR> 0#gain=0.500000", "#CTR> 3#amount=0.125000"), "the values")
    equal(front.errors(), ["unknown control `nothing'", "Ignoring invalid value `gain'",
                           "wrong value type for control `mode'"], "the wrong ones")


def preset(front, name):
    """The URI of one of this run's presets."""
    return "file://" + front.path("lv2", "controls-presets.lv2", name + ".ttl")


@test()
def presets(front):
    """Each installed preset is a line with its URI and its label."""
    equal(sorted(front.ask("presets")), ["#PRS> %s (Half)" % preset(front, "half"),
                                         "#PRS> %s (Whole tone)" % preset(front, "whole%20tone")], "the list")


@test()
def load_a_preset(front):
    """What a preset names is loaded and said; a control it does not name keeps its value and is not said."""
    front.ask("set 6 4")
    front.ask("gain=1.5")
    equal(front.ask("preset " + preset(front, "whole%20tone")),
          ["#CTR> 2#mode=3.000000", "#CTR> 3#amount=0.750000",
           "#CTR> 4#file=" + front.path("lv2", "controls-presets.lv2", "a sound.wav")], "the lines")
    loads = [line for line in front.worker_lines() if line.startswith("preset_load ")]
    check(len(loads) == 1 and loads[0].endswith("/controls-presets.lv2/whole%2520tone.ttl"), "the worker loads it: %s" % loads)
    controls = front.ask("controls")
    equal((controls[0], controls[1], controls[2], controls[5]),
          ("#CTR> 0#gain=1.500000", "#CTR> 2#mode=3.000000", "#CTR> 3#amount=0.750000", "#CTR> 6#rate=4.000000"), "controls")


@test(env={"FAKE_PATCH_GET": "/a sound/of its own.wav"})
def a_path_the_plugin_holds(front):
    """A path nobody here set, at the start or after a preset, is said once and is what controls prints."""
    own = "#CTR> 4#file=/a sound/of its own.wav"
    equal(front.ask("controls"), [own, *CONTROLS[:3], own, *CONTROLS[4:]], "the start and controls")
    equal(front.ask("preset " + preset(front, "half")), ["#CTR> 0#gain=0.500000", "#HID> 8#trim=0.125000"], "a preset that leaves it there")
    equal(front.ask("preset " + preset(front, "whole%20tone"))[2:],
          ["#CTR> 4#file=" + front.path("lv2", "controls-presets.lv2", "a sound.wav"), own], "a preset the plugin answers its own way")


@test()
def the_plugin_tells_what_a_preset_gave(front):
    """The worker tells the values of a preset on the feedback connection after the load (omx-clap-host 0.45): they were said
    with the preset, so they are said once; the next word of the control, and another value, are news."""
    equal(front.ask("preset " + preset(front, "whole%20tone"))[1], "#CTR> 3#amount=0.750000", "the preset's lines")
    equal(front.says("patch_set 0 %s#amount f 0.75000001" % URI,
                     "patch_set 0 %s#file p %s" % (URI, front.path("lv2", "controls-presets.lv2", "a sound.wav"))),
          [], "what the preset said already")
    equal(front.says("patch_set 0 %s#amount f 0.75" % URI), ["#CTR> 3#amount=0.750000"], "a second time")
    front.ask("preset " + preset(front, "half"))
    equal(front.says("param_set 0 gain 0.75"), ["#CTR> 0#gain=0.750000"], "another value than the preset's")


@test()
def a_value_set_after_a_preset_stays(front):
    """The plugin's late word of what a preset gave does not take the place of a value set since."""
    front.ask("preset " + preset(front, "half"))
    with open(front.say_path, "w") as f:
        f.write("param_set 0 gain 0.5\nparam_set 0 rate 7\n")
    front.send("gain=1.5")
    equal(front.until("#CTR> 6#rate=7.000000"), ["#CTR> 6#rate=7.000000"], "the lines")
    equal(front.ask("controls")[0], "#CTR> 0#gain=1.500000", "the value set")


def defaulting(command, resets):
    """A test body: whether command sets the ports the preset Half does not name to their defaults."""
    def body(front):
        front.ask("mode=4")
        front.ask("amount=1")
        want = ["#CTR> 0#gain=0.500000"] + (["#CTR> 2#mode=2.000000"] if resets else []) + ["#HID> 8#trim=0.125000"]
        equal(front.ask("%s %s" % (command, preset(front, "half"))), want, "the lines")
        sets = [line for line in front.worker_lines()[-3:] if line == "param_set 0 mode 2"]
        equal(len(sets), int(resets), "the unnamed port at the plugin")
        controls = front.ask("controls")
        equal(controls[1:3], ["#CTR> 2#mode=%s.000000" % (2 if resets else 4), "#CTR> 3#amount=1.000000"], "controls")
    return body


for name, options, command, resets in (("preset_keeps", (), "preset", False), ("presetd_defaults", (), "presetd", True),
                                       ("presetn_keeps", ("-D",), "presetn", False),
                                       ("preset_defaults_with_D", ("-D",), "preset", True)):
    body = defaulting(command, resets)
    body.__name__ = name
    test(*options)(body)


@test(env={"FAKE_PRESETS_LEARN": "refuse"})
def a_preset_that_does_not_load(front):
    """A refused load, or save, is an error line, says no value and changes none, and leaves no folder."""
    front.ask("mode=4")
    for line in ("presetd " + preset(front, "none"), "presetd urn:nothing", "save preset mine"):
        equal(len(front.refused(line)), 1, "the errors of %r" % line)
        equal(front.ask("controls")[:2], ["#CTR> 0#gain=1.000000", "#CTR> 2#mode=4.000000"], "the values after %r" % line)
    equal(os.listdir(front.work), [], "the folder it works in")


@test(env={"FAKE_PRESETS_LEARN": "answer"})
def a_saved_preset_is_listed_once(front):
    """Each save is said and the next command is answered; one label twice is one preset of the bundle."""
    folder = os.path.join(front.work, "plugin-hostd_fixture__controls__all_.presets.lv2")
    for label in ("First", "Second", "First"):
        equal(front.ask("save preset " + label), ["#PRS> file://%s/%s.ttl (%s)" % (folder, label, label)], "what a save says")
    equal(front.errors(), [], "no error")
    equal(sorted(os.listdir(folder)), ["First.ttl", "Second.ttl", "manifest.ttl"], "the files of the bundle")
    with open(os.path.join(folder, "manifest.ttl")) as f:
        equal([line for line in f.read().split("\n") if line.startswith("<")], ["<First.ttl>", "<Second.ttl>"], "the presets it lists")


@test()
def lines_as_they_come(front):
    """Two commands in one write, one command in two, and Windows line ends."""
    front.proc.stdin.write(b"file=/a sound.wav\r\nmode=1\nga")
    front.proc.stdin.flush()
    wait_for(lambda: front.worker_lines()[-1] == "param_set 0 mode 1", "both commands", timeout=20)
    front.proc.stdin.write(b"in=0.25\n")
    equal(front.ask("controls")[:4], ["#CTR> 0#gain=0.250000", "#CTR> 2#mode=1.000000", CONTROLS[2],
                                      "#CTR> 4#file=/a sound.wav"], "the values")


@test()
def the_end_of_the_input_ends_nothing(front):
    """As jalv, which goes on with no input; SIGTERM is what ends it."""
    front.proc.stdin.close()
    front.proc.stdin = None
    with open(front.say_path, "w"):
        pass
    try:
        front.proc.wait(1.5)
        raise Fail("it ended with %d" % front.proc.returncode)
    except subprocess.TimeoutExpired:
        pass
    check(all(alive(pid) for pid in front.children), "its daemon and its worker run")
    front.proc.terminate()
    equal(front.end(), 0, "the exit status")


@test()
def sigterm_ends_both(front):
    """The program ends with 0, as jalv, and its daemon and worker with it."""
    front.proc.terminate()
    equal(front.end(), 0, "the exit status")


@test()
def sigint_ends_both(front):
    """As SIGTERM: the interrupt key in a terminal."""
    front.proc.send_signal(signal.SIGINT)
    equal(front.end(), 0, "the exit status")


@test()
def sigkill_leaves_no_daemon(front):
    """A program that ends with no time to say so leaves no daemon, no worker and no configuration file."""
    front.proc.kill()
    equal(front.end(), -signal.SIGKILL, "the exit status")
    with open(front.path("args")) as f:
        conf = f.read().splitlines()[-1]
    check(not os.path.exists(conf), "%s is gone" % conf)


def dies_by(number):
    """A test body: a plugin that dies by this signal ends the program by the same, and nothing is left."""
    def body(front):
        os.kill(daemon_and_worker(front)[1], number)
        equal(front.end(), -number, "the exit status")
    return body


for number in (signal.SIGSEGV, signal.SIGABRT, signal.SIGFPE, signal.SIGKILL):
    body = dies_by(number)
    body.__name__ = "a_plugin_that_dies_by_" + signal.Signals(number).name.lower()
    test()(body)


def no_traceback(front):
    """Fail when the program's standard error holds a traceback: the daemon's end is said, never shown as a crash."""
    with open(front.err_path, errors="replace") as f:
        text = f.read()
    check("Traceback" not in text, "a traceback on the standard error: %r" % text[-400:])


@test()
def a_daemon_that_dies(front):
    """plugin-hostd itself gone: an exit status of 1, not a program that hangs, and no traceback."""
    front.ask("controls")  # its answer comes from the loop that waits for both, which has to notice
    daemon, worker = daemon_and_worker(front)
    os.kill(daemon, signal.SIGKILL)
    equal(front.proc.wait(20), 1, "the exit status")
    no_traceback(front)
    if alive(worker):  # the daemon had no time to end it
        os.kill(worker, signal.SIGKILL)


def unread_bytes(port):
    """The bytes waiting unread in the daemon's end of its command connection.
    PRE: port is the daemon's command port, with one connection at most.
    POST: 0 with no connection."""
    waiting = [unread for unread, _ in harness.server_ends(port).values()]
    assert len(waiting) <= 1
    return sum(waiting)


@test()
def a_daemon_that_dies_with_a_command_unread(front):
    """plugin-hostd gone with a command of ours still unread in its socket: the kernel resets the connection instead of
    ending it, and the exit status is 1 all the same, said, with no traceback (plugin-hostd#143: under load the reset
    path kept a status of its own, so a sabotage of the clean end's status lived). The daemon is stopped, a command
    sent, the bytes seen waiting in its socket, then it is killed: the reset every time, no load needed."""
    daemon, worker = daemon_and_worker(front)
    with open(front.path("args")) as f:
        args = f.read().split("\n")
    port = int(args[args.index("-p") + 1])
    os.kill(daemon, signal.SIGSTOP)
    front.send("gain=0.25")  # param_set goes to the daemon, which cannot read it; the program waits for the reply
    wait_for(lambda: unread_bytes(port) > 0, "the command waiting unread in the daemon's socket", timeout=10)
    os.kill(daemon, signal.SIGKILL)
    equal(front.proc.wait(20), 1, "the exit status")
    check(any(e.startswith("plugin-hostd is gone: ") for e in front.errors()), "the end said: %s" % front.errors())
    no_traceback(front)
    if alive(worker):
        os.kill(worker, signal.SIGKILL)


LILV = """import atexit, importlib.machinery, importlib.util, os, sys, time
spec = importlib.machinery.PathFinder.find_spec("lilv", [p for p in sys.path if p != os.path.dirname(__file__)])
real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)
seen = set()

def around(call, read):
    def reading(world, *args):
        if "before" not in seen:
            seen.add("before")
            before()
        read(world, *args)
        with open(os.environ["LILV_LOG"], "a") as log:
            print(call, *map(str, args), file=log)
        if "after" not in seen:
            seen.add("after")
            after()
    return reading

for call in ("load_all", "load_bundle"):
    setattr(real.World, call, around(call, getattr(real.World, call)))
sys.modules["lilv"] = real
"""


def with_lilv(before="pass", after="pass", uri=URI, bundles=lambda folder: ()):
    """A test that gets a program whose lilv runs these lines of the test's own around its first reading of LV2 folders,
    and keeps each reading as a line of front.reads. bundles: makes more LV2 bundles of this run in a folder."""
    def wrap(fn):
        def run():
            folder = tempfile.mkdtemp(prefix="plugin-hostd-jalv-test.")
            with open(os.path.join(folder, "lilv.py"), "w") as f:
                f.write(LILV)
                for name, lines in (("before", before), ("after", after)):
                    f.write("\ndef %s():\n    %s\n" % (name, lines.strip().replace("\n", "\n    ")))
            log = os.path.join(folder, "reads")
            front = Front("-n", "a client", uri=uri, env={"PYTHONPATH": folder, "LILV_LOG": log}, bundles=bundles(folder))
            try:
                with open(log) as f:
                    front.reads = f.read().splitlines()
                fn(front)
            finally:
                front.close()
                shutil.rmtree(folder)
        TESTS.append((fn.__name__, run))
        return run
    return wrap


@with_lilv(before="""
end = time.monotonic() + 5
while not os.path.exists(os.environ["FAKE_LOG"]) or " add " not in open(os.environ["FAKE_LOG"]).read():
    if time.monotonic() > end:
        print("error: the plugin is not being loaded", file=sys.stderr, flush=True)
        break
    time.sleep(0.01)
""")
def loads_while_it_reads(front):
    """The plugin is being loaded before the LV2 folders are read, which takes as long again on a small machine."""
    equal(front.errors(), [], "no error")
    equal(front.ask("controls"), CONTROLS, "what can be set")


@with_lilv()
def reads_the_bundles_of_its_plugin_alone(front):
    """What is installed besides is not read: it takes longer than the plugin takes to load where much is installed."""
    equal(sorted(front.reads), ["load_bundle file://%s/" % front.path("lv2", name)
                                for name in ("controls-presets.lv2", "plugin-hostd-fixture.lv2")], "what lilv reads")
    equal(front.ask("controls"), CONTROLS, "what can be set")
    equal(len(front.ask("presets")), 2, "the presets of the other bundle that names the plugin")


ELSEWHERE = "urn:plugin-hostd:test:elsewhere"


def described_elsewhere(folder):
    """Two bundles in folder: one has the plugin ELSEWHERE with a property, the other alone says of which type that is."""
    head = "@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    for name, text in (("elsewhere.lv2", '<%s> a lv2:Plugin ; lv2:binary <none.so> ; <http://usefulinc.com/ns/doap#name> "Elsewhere" ;\n'
                                         '<http://lv2plug.in/ns/ext/patch#writable> <%s#depth> .\n' % (ELSEWHERE, ELSEWHERE)),
                       ("words.lv2", '<%s#depth> rdfs:range <http://lv2plug.in/ns/ext/atom#Float> .\n' % ELSEWHERE)):
        os.mkdir(os.path.join(folder, name))
        with open(os.path.join(folder, name, "manifest.ttl"), "w") as f:
            f.write(head + text)
    return [os.path.join(folder, name) for name in ("elsewhere.lv2", "words.lv2")]


@with_lilv(uri=ELSEWHERE, bundles=described_elsewhere)
def a_property_another_bundle_describes(front):
    """It is a control, as in jalv, which reads every bundle."""
    equal(front.ask("controls"), ["#CTR> 0#depth=0.000000", "bypass=0"], "what can be set")
    equal(front.reads[-1], "load_all", "the last reading")


@with_lilv(after="""
sleep = time.sleep
def said(seconds):
    print("error: a sleep of %g s" % seconds, file=sys.stderr, flush=True)
    sleep(seconds)
time.sleep = said
atexit.register(lambda: print("error: what was read is freed", file=sys.stderr, flush=True))
""")
def ends_at_once(front):
    """It ends when its daemon has: it does not look from time to time, and frees nothing the system frees by itself."""
    front.proc.terminate()
    equal(front.end(), 0, "the exit status")
    equal(front.errors(), [], "no wait of its own")


@with_lilv(after="""
import signal, subprocess
terminate = subprocess.Popen.terminate
def ended_since(daemon):
    os.kill(daemon.pid, signal.SIGKILL)
    while daemon.poll() is None:
        time.sleep(0.01)
    terminate(daemon)
subprocess.Popen.terminate = ended_since
""")
def a_daemon_that_ends_while_it_is_ended(front):
    """The daemon ends between the program's look and its signal, and the signal's own look takes its exit status: the
    program ends as it would have, with no traceback (plugin-hostd#143: a daemon killed while it closes its connections
    was seen alive, then had no pid to open)."""
    worker = daemon_and_worker(front)[1]
    front.proc.terminate()
    equal(front.end(), 0, "the exit status")
    no_traceback(front)
    if alive(worker):
        os.kill(worker, signal.SIGKILL)


@test()
def a_daemon_that_does_not_end(front):
    """It is killed after 4 s, and its worker goes with it."""
    os.kill(daemon_and_worker(front)[0], signal.SIGSTOP)
    front.proc.terminate()
    equal(front.end(), 0, "the exit status")


def no_plugin():
    """A plugin that is not installed, one that does not load, and no plugin-hostd: 1 and an error line, with no prompt."""
    for how, said in ((dict(uri="urn:plugin-hostd:test:none"), "failed to find plugin <urn:plugin-hostd:test:none>"),
                      (dict(env={"FAKE_REFUSE_ADD": "/"}), "plugin-hostd refused 'add %s 0 plugin-hostd_fixture__controls__all_': " % URI),
                      (dict(options=("--plugin-hostd", "/nowhere/plugin-hostd")), "cannot start plugin-hostd: ")):
        front = Front(*how.pop("options", ()), ready=False, **how)
        try:
            equal(front.proc.wait(30), 1, "the exit status")
            wait_for(lambda: front.ended, "the end of its output")
            check("> " not in front.lines, "no prompt: %s" % front.lines)
            check(len(front.errors()) == 1 and front.errors()[0].startswith(said), "it says %r: %s" % (said, front.errors()))
        finally:
            front.close()


TESTS.append(("no_plugin", no_plugin))

if __name__ == "__main__":
    sys.exit(run_tests(TESTS))
