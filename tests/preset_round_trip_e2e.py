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


def round_trip(d, inst, params, saved_as):
    """set each of `params` to its own value, save, move every one, load the saved file: the values come back.
    saved_as(dir, name) is the path the worker's save wrote, which preset_load takes back"""
    # no value is 0.5, so 1 - v moves every one of them
    wanted = {p: 0.1 + 0.15 * n for n, p in enumerate(params)}
    for p, v in wanted.items():
        d.expect("param_set %d %s %.6f" % (inst, p, v), "resp 0")
    wait_for(lambda: all(abs(value(d, inst, p) - v) < 1e-4 for p, v in wanted.items()), "the values set", 10)
    where = tempfile.mkdtemp(prefix="plugin-hostd-446.")
    name = "round-trip-%d" % inst
    d.expect('preset_save %d %s %s "plugin-hostd 446"' % (inst, where, name), "resp 0")
    path = saved_as(where, name)
    check(os.path.exists(path), "preset_save wrote %s (the directory holds %r)" % (path, os.listdir(where)))
    for p, v in wanted.items():
        d.expect("param_set %d %s %.6f" % (inst, p, 1.0 - v), "resp 0")
    wait_for(lambda: all(abs(value(d, inst, p) - (1.0 - v)) < 1e-4 for p, v in wanted.items()), "every value moved", 10)
    d.expect("preset_load %d %s" % (inst, path), "resp 0")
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
        # docs/presets.md says an LV2 worker writes a pset bundle, <dir>/<file name>.lv2; omx-clap-host's LV2 adapter
        # (0.38.2) writes an org.openmixer.preset /2 file at <dir>/<file name> instead, and loads that file back
        round_trip(d, 2, PIANO_PORTS, lambda where, name: os.path.join(where, name))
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
        # a CLAP worker writes org.openmixer.preset at <dir>/<file name>
        round_trip(d, 3, ids, lambda where, name: os.path.join(where, name))
    finally:
        d.close()


sys.exit(run_tests(TESTS))
