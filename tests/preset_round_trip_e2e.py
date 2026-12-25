# SPDX-License-Identifier: GPL-3.0-or-later
# An instrument's state saved by preset_save loads back into it: a real LV2 instrument (mda Piano, through
# omx-clap-host's LV2 adapter, the lv2_worker Zynthian runs) and a real CLAP instrument (Surge XT), each behind the
# daemon with a real omx-clap-host, over jack, in the namespace tests/jack_e2e.sh built (#446). Each is driven as the
# Zynthian bench drives it: set values, preset_save in mod-host's grammar (<instance> <dir> <file name> <label>), move
# every value away, preset_load what the save wrote, and read back the values that were saved.
import json, os, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Daemon, check, run_tests, wait_for
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

EXE = os.environ["PLUGIN_HOSTD"]
CLAP_HOST = os.environ["OMX_CLAP_HOST"]
SURGE = os.environ["SURGE_CLAP"]             # Surge_XT.clap
SURGE_ID = "org.surge-synth-team.surge-xt"
PIANO = os.environ["MDA_PIANO_URI"]          # http://drobilla.net/plugins/mda/Piano (mda-lv2)
# mda Piano's control ports, every one 0..1
PIANO_PORTS = ("env_decay", "env_release", "hardness_offset", "muffling_filter", "stereo_width")
LABEL = "plugin-hostd 446"
PREFIXES = ("@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n@prefix pset: <http://lv2plug.in/ns/ext/presets#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n")
PROBE = os.environ.get("PLUGIN_HOSTD_PROBE") or os.path.join(os.path.dirname(EXE), "plugin-hostd-probe")
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def surge_params(count):
    """the first `count` automatable 0..1 travels of Surge XT outside its macros, as the scan names them: CLAP ids"""
    scan = json.loads(subprocess.run([PROBE, "describe", clap_address(SURGE, SURGE_ID)], capture_output=True,
                                     text=True, timeout=120, check=True).stdout)
    travels = [c for c in scan["controls"] if c.get("kind") == "travel" and c.get("automatable")
               and c["travel"]["min"] == 0 and c["travel"]["max"] == 1 and c.get("group") != ["Macros"]]
    return [str(c["id"]) for c in travels[:count]]


def value(d, inst, pid):
    return float(d.ok("param_get %d %s" % (inst, pid)).split()[2])


def offered(d, inst):
    """the presets the worker offers for an instance: {name: key}"""
    rows = [d.ok("preset_get %d %d" % (inst, i)) for i in range(int(d.ok("preset_list %d" % inst).split()[1]))]
    return {row.split(" ", 3)[3]: row.split(" ", 3)[2] for row in rows}


def file_saved(d, inst, where, name):
    """what a CLAP worker's save leaves, an org.openmixer.preset at <dir>/<file name>, and the word that loads it"""
    path = os.path.join(where, name)
    check(os.path.isfile(path), "preset_save wrote %s (the directory holds %r)" % (path, os.listdir(where)))
    return path


def bundle_saved(d, inst, where, name):
    """what an LV2 worker's save leaves, a standard preset bundle <dir>/<file name>.lv2 and nothing else, and the URI
    the worker offers its preset by"""
    check(os.listdir(where) == [name + ".lv2"], "preset_save wrote the bundle alone: %r" % os.listdir(where))
    bundle = os.path.join(where, name + ".lv2")
    check(os.path.isfile(os.path.join(bundle, "manifest.ttl")), "with its manifest: %r" % os.listdir(bundle))
    key = offered(d, inst).get(LABEL)
    check(key and key.startswith("file://%s/" % os.path.realpath(bundle)), "the saved preset is offered at once: %r" % key)
    return key


def round_trip(d, inst, params, saved):
    """set each of `params` to its own value, save, move every one, load what was saved: the values come back.
    saved(d, inst, dir, name) checks what the worker's save wrote and gives the word preset_load takes it back by"""
    # no value is 0.5, so 1 - v moves every one of them
    wanted = {p: 0.1 + 0.15 * n for n, p in enumerate(params)}
    for p, v in wanted.items():
        d.expect("param_set %d %s %.6f" % (inst, p, v), "resp 0")
    wait_for(lambda: all(abs(value(d, inst, p) - v) < 1e-4 for p, v in wanted.items()), "the values set", 10)
    where = tempfile.mkdtemp(prefix="plugin-hostd-446.")
    name = "round-trip-%d" % inst
    d.expect('preset_save %d %s %s "%s"' % (inst, where, name, LABEL), "resp 0")
    key = saved(d, inst, where, name)
    for p, v in wanted.items():
        d.expect("param_set %d %s %.6f" % (inst, p, 1.0 - v), "resp 0")
    wait_for(lambda: all(abs(value(d, inst, p) - (1.0 - v)) < 1e-4 for p, v in wanted.items()), "every value moved", 10)
    d.expect("preset_load %d %s" % (inst, key), "resp 0")
    restored = lambda: all(abs(value(d, inst, p) - v) < 1e-4 for p, v in wanted.items())
    wait_for(restored, "the saved values back: %r, reading %r" % (wanted, {p: value(d, inst, p) for p in params}), 10)


def neighbour(d, inst):
    """the other instrument, added first, in a worker of its own: a verb the daemon does not route to the worker that
    holds its instance reaches this one, and the round trip sees it"""
    if inst == 2:
        d.expect("add lv2:%s 2" % PIANO, "resp 2")
    else:
        d.expect("add clap:%s#%s 3" % (SURGE, SURGE_ID), "resp 3")
    d.wait_up(inst)


@test
def an_lv2_instrument_saves_and_loads_back_its_values():
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST, conf={"lv2_worker": "omx-clap-host"})
    try:
        neighbour(d, 3)
        d.expect("add lv2:%s 2" % PIANO, "resp 2")
        d.wait_up(2)
        round_trip(d, 2, PIANO_PORTS, bundle_saved)
    finally:
        d.close()


@test
def a_preset_bundle_written_after_the_start_loads_once_added():
    """a bundle another LV2 host writes while the worker runs: bundle_add makes its preset known, to a worker of each
    format (the daemon sends the line to all of them)"""
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST, conf={"lv2_worker": "omx-clap-host"})
    try:
        neighbour(d, 3)
        d.expect("add lv2:%s 2" % PIANO, "resp 2")
        d.wait_up(2)
        before = offered(d, 2)
        bundle = os.path.join(tempfile.mkdtemp(prefix="plugin-hostd-446."), "late.lv2")
        os.mkdir(bundle)
        with open(os.path.join(bundle, "manifest.ttl"), "w") as f:
            f.write(PREFIXES + "<late.ttl> a pset:Preset ; lv2:appliesTo <%s> ; rdfs:seeAlso <late.ttl> .\n" % PIANO)
        with open(os.path.join(bundle, "late.ttl"), "w") as f:
            f.write(PREFIXES + '<> a pset:Preset ; lv2:appliesTo <%s> ; rdfs:label "written late" ;\n'
                               '   lv2:port [ lv2:symbol "env_decay" ; pset:value 0.25 ] .\n' % PIANO)
        d.expect("bundle_add %s" % bundle, "resp 0")
        after = offered(d, 2)
        check(set(after) - set(before) == {"written late"}, "one more preset is offered: %r" % after)
        d.expect("preset_load 2 %s" % after["written late"], "resp 0")
        wait_for(lambda: abs(value(d, 2, "env_decay") - 0.25) < 1e-4, "the bundle's value", 10)
    finally:
        d.close()


@test
def a_clap_instrument_saves_and_loads_back_its_values():
    d = Daemon(EXE, CLAP_HOST, clap_worker=CLAP_HOST, conf={"lv2_worker": "omx-clap-host"})
    try:
        neighbour(d, 2)
        d.expect("add clap:%s#%s 3" % (SURGE, SURGE_ID), "resp 3")
        d.wait_up(3)
        ids = surge_params(4)
        check(len(ids) == 4, "four parameters to set (the scan gave %r)" % ids)
        round_trip(d, 3, ids, file_saved)
    finally:
        d.close()


sys.exit(run_tests(TESTS))
