# SPDX-License-Identifier: GPL-3.0-or-later
"""The presets of plugin-hostd-jalv with a real omx-clap-host, over jack, in the namespace tests/jack_e2e.sh built.

A preset it saves is read back by itself, by another run of it, by lilv and by jalv. The plugin is
urn:plugin-hostd:test:controls, whose state names a file it was given and holds a file it makes itself: the port level
reads how many bytes of that one it found at its last restore.
"""
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["JALV_FRONT_WORKER"] = os.environ["OMX_CLAP_HOST"]
from harness import Fail, check, run_tests, wait_for  # noqa: E402
from jalv_front_test import HERE, PRESETS, URI, Front, equal, preset  # noqa: E402

TRIM = 0.5  # the default of the port the fixture marks notOnGUI
FOLDER = "plugin-hostd_fixture__controls__all_.presets.lv2"  # the plugin's name, in the characters jalv leaves in one
NOTE = "seven b"
TESTS = []


def test(fn):
    """A test that gets a program started and leaves nothing of it."""
    def run():
        front = Front("-n", "jalv-front-e2e")
        try:
            fn(front)
        finally:
            front.close()
    TESTS.append((fn.__name__, run))
    return fn


def write_preset(path, gain, amount, file, trim=None):
    """Write a preset file that also sets the note, which no command can.
    PRE: trim is None for a file that does not name the port marked notOnGUI.
    POST: the file holds these values."""
    assert trim is None or 0 <= trim <= 1
    hidden = "" if trim is None else ", [ lv2:symbol \"trim\" ; pset:value %s ] " % trim
    with open(path, "w") as f:
        f.write('@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n@prefix pset: <%s> .\n'
                '@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n@prefix state: <http://lv2plug.in/ns/ext/state#> .\n'
                '@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n'
                '<> a pset:Preset ; lv2:appliesTo <%s> ; rdfs:label "Written" ;\n'
                'lv2:port [ lv2:symbol "gain" ; pset:value %s ] %s;\n'
                'state:state [ <%s#amount> "%s"^^xsd:float ; <%s#file> <%s> ; <%s#note> "%s" ] .\n'
                % (PRESETS, URI, gain, hidden, URI, amount, URI, file, URI, NOTE))
    assert os.path.getsize(path) > 0


def level(front):
    """The bytes of its own file the plugin found at the last restore."""
    return float(front.ask("monitors")[0].split("=")[1])


def set_values(front, gain, amount, file):
    """Post: the plugin has these values: it takes a property in the block after the command."""
    for line in ("gain=%s" % gain, "amount=%s" % amount, "file=" + file):
        equal(front.ask(line), [], line)
    equal(front.errors(), [], "no error")
    time.sleep(0.3)


def said(gain, amount, file, trim=None):
    """The lines of a preset with these values.
    PRE: file is a path; trim is None for a preset that does not name the port marked notOnGUI. A saved one names every
    port, as jalv's does.
    POST: one line per value, the controls jalv numbers first."""
    assert file.startswith("/")
    lines = ["#CTR> 0#gain=%f" % gain, "#CTR> 3#amount=%f" % amount, "#CTR> 4#file=" + file]
    lines += [] if trim is None else ["#HID> 8#trim=%f" % trim]
    assert all(line.startswith("#") for line in lines)
    return lines


def save(front, name):
    """Save a preset; its URI, which the line that is said names."""
    lines = front.ask("save preset " + name)
    label = name.partition(",")[2] or name
    equal(front.errors(), [], "no error")
    check(len(lines) == 1 and lines[0].startswith("#PRS> file://" + front.work + "/" + FOLDER + "/")
          and lines[0].endswith(".ttl (%s)" % label), "one line names the preset: %s" % lines)
    return lines[0][len("#PRS> "):-len(" (%s)" % label)]


def load(front, uri):
    """What the program says when it loads this preset; a control the preset does not name is not said."""
    lines = front.ask("preset " + uri)
    equal(front.errors(), [], "no error")
    return [line for line in lines if "#mode=" not in line and "#rate=" not in line]


def sound(front, name):
    """A file outside every bundle."""
    path = front.path(name)
    with open(path, "w") as f:
        f.write(name)
    return path


def full(front, trim=TRIM):
    """Load a preset with a note and this value of the port marked notOnGUI.
    PRE: trim is in the port's range.
    POST: the plugin holds the note, so that it makes a file with these bytes when it is saved, and has the value."""
    assert 0 <= trim <= 1
    write_preset(front.path("lv2", "controls-presets.lv2", "half.ttl"), 0.5, 0.5, "a%20sound.wav", trim)
    lines = load(front, preset(front, "half"))
    assert "#HID> 8#trim=%f" % trim in lines, lines


@test
def save_and_load(front):
    """The values, that of the port marked notOnGUI too, a file of the disk and the plugin's own file come back; one label
    twice is one preset, the last."""
    full(front, 0.125)
    one, two = sound(front, "one.wav"), sound(front, "two.wav")
    set_values(front, 0.123456, 0.625, one)
    first = save(front, "urn:bank:a,First (one)")
    check(first.endswith("/First__one_.ttl"), "jalv's file name: %s" % first)
    full(front, 0.875)
    set_values(front, 1.5, 0.75, two)
    second = save(front, "Second")
    set_values(front, 0.0, 0.0, two)
    for uri, values in ((first, (0.123456, 0.625, one, 0.125)), (second, (1.5, 0.75, two, 0.875)),
                        (first, (0.123456, 0.625, one, 0.125))):
        equal(load(front, uri), said(*values), "what %s sets" % uri)
        equal([c for c in front.ask("controls") if c[6] in "034"], said(*values[:3]), "controls")
        equal(front.ask("hidden"), said(*values)[3:], "the port that is no control")
        wait_for(lambda: level(front) == len(NOTE), "the plugin's own file, has %s" % level(front), 10)
    set_values(front, 0.25, 0.375, two)
    equal(save(front, "urn:bank:a,First (one)"), first, "the same label")
    equal(sorted(line for line in front.ask("presets") if FOLDER in line),
          ["#PRS> %s (First (one))" % first, "#PRS> %s (Second)" % second], "the presets it lists")
    set_values(front, 1.0, 1.0, one)
    equal(load(front, first), said(0.25, 0.375, two, 0.125), "the preset saved over the first")
    with open(os.path.join(front.work, FOLDER, "manifest.ttl")) as f:
        equal(f.read().count("a pset:Preset"), 2, "the presets the bundle lists")


@test
def load_a_file_written_after_the_start(front):
    """A preset the program did not write and no bundle lists; written again, its new values are loaded."""
    path = front.path("work", "by hand.ttl")
    uri = "file://" + path.replace(" ", "%20")
    given = sound(front, "given.wav")
    for gain, amount in ((0.75, 0.125), (1.25, 0.875)):
        write_preset(path, gain, amount, "../given.wav")
        equal(load(front, uri), said(gain, amount, given), "what it sets")
        kept = save(front, "Kept")
        set_values(front, 0.0, 0.0, given)
        equal(load(front, kept), said(gain, amount, given, TRIM), "what the plugin had taken")
    check(front.refused("preset file://" + front.path("work", "none.ttl")), "a file that is not there")


def saved(front):
    """The folder of a bundle with one preset, First, once the program that wrote it has ended with all it had."""
    full(front)
    set_values(front, 0.123456, 0.625, sound(front, "one.wav"))
    save(front, "urn:bank:a,First")
    front.proc.terminate()
    equal(front.end(), 0, "the exit status")
    return os.path.join(front.work, FOLDER)


@test
def another_run_has_the_preset(front):
    """In a bundle of the LV2 path it is listed, and it loads as it was saved."""
    bundle = saved(front)
    after = Front("-n", "jalv-front-e2e-after", bundles=[bundle])
    try:
        # a name the LV2 path leads to is the one lilv lists
        uri = "file://" + after.path("lv2", FOLDER, "First.ttl")
        check("#PRS> %s (First)" % uri in after.ask("presets"), "it is listed: %s" % after.lines)
        equal(load(after, uri), said(0.123456, 0.625, front.path("one.wav"), TRIM), "what it sets")
        wait_for(lambda: level(after) == len(NOTE), "the plugin's own file", 10)
    finally:
        after.close()


def ports():
    """The ports of the graph: pw-link on PipeWire, jack_lsp on JACK2's jackd (which has no pw-link)."""
    lists = [["jack_lsp"]] if os.environ.get("JACK_SERVER") == "jackd" else [["pw-link", "-o"], ["pw-link", "-i"]]
    return "".join(subprocess.run(c, capture_output=True, text=True, timeout=10).stdout for c in lists).split("\n")


def the_client_has_the_name():
    """The JACK client has the name of -n, a space in it too, and its ports have the plugin's symbols. One after the other: a
    sound server has one plugin-hostd."""
    for name in ("jalv-front-e2e", "jalv front e2e"):
        front = Front("-n", name)
        try:
            for symbol in ("in", "out"):
                wait_for(lambda: "%s:%s" % (name, symbol) in ports(), "the port %s:%s" % (name, symbol), 10)
        finally:
            front.close()


TESTS.append(("the_client_has_the_name", the_client_has_the_name))


@test
def lilv_reads_the_bundle(front):
    """The bundle is an LV2 preset bundle, and each file it names is there."""
    import lilv
    bundle = saved(front)
    world = lilv.World()
    world.load_bundle(world.new_file_uri(None, os.path.join(HERE, "plugin-hostd-fixture.lv2") + "/"))
    world.load_bundle(world.new_file_uri(None, bundle + "/"))
    found = list(world.get_all_plugins()[URI].get_related(world.new_uri(PRESETS + "Preset")))
    equal([str(p) for p in found], ["file://%s/First.ttl" % bundle], "the plugin's presets")
    world.load_resource(found[0])

    def values(node, name):
        # no comprehension: the iterator of lilv 0.24 has no __iter__
        return list(map(str, world.find_nodes(node, world.new_uri(name), None)))
    equal(values(found[0], "http://www.w3.org/2000/01/rdf-schema#label"), ["First"], "its labels")
    equal(values(found[0], PRESETS + "bank"), ["urn:bank:a"], "its banks")
    state = list(world.find_nodes(found[0], world.new_uri("http://lv2plug.in/ns/ext/state#state"), None))
    equal(len(state), 1, "its states")
    equal(values(state[0], URI + "#file"), ["file://" + front.path("one.wav")], "the file it was given")
    made = values(state[0], URI + "#made")
    check(len(made) == 1 and made[0].startswith("file://%s/First.files/" % bundle), "the plugin's own file: %s" % made)
    with open(made[0][len("file://"):]) as f:
        equal(f.read(), NOTE, "what is in it")


def jalv_loads_the_bundle(front):
    """jalv itself lists the preset and takes its values.

    Fedora's jalv does not print the port that says how much of its own file the plugin found; Zynthian's does, tried by
    hand on 2026-12-23: 7.000000."""
    bundle = saved(front)
    world = front.path("jalv-world")
    os.mkdir(world)
    for path in (os.path.join(HERE, "plugin-hostd-fixture.lv2"), bundle):
        os.symlink(path, os.path.join(world, os.path.basename(path)))
    uri = "file://%s/%s/First.ttl" % (world, FOLDER)
    said_path = front.path("jalv.out")

    def jalv_said():
        with open(said_path) as f:
            return f.read()
    with open(said_path, "w") as out:
        run = subprocess.Popen(["jalv", "-p", "-n", "jalv", URI], stdin=subprocess.PIPE, stdout=out,
                               stderr=subprocess.STDOUT, env=dict(os.environ, LV2_PATH=world))
    try:
        for line, want in (("presets", uri + " (First)"), ("preset " + uri, "gain = 0.123456")):
            run.stdin.write(line.encode() + b"\n")
            run.stdin.flush()
            try:
                wait_for(lambda: want in jalv_said(), want, 20)
            except Fail:
                raise Fail("jalv said no %r after %r: %s" % (want, line, jalv_said()))
    finally:
        run.kill()
        run.wait()


if shutil.which("jalv"):
    test(jalv_loads_the_bundle)
else:
    print("note: no jalv is installed, jalv_loads_the_bundle is left out", flush=True)

if __name__ == "__main__":
    sys.exit(run_tests(TESTS))
