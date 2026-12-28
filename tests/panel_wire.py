# SPDX-License-Identifier: GPL-3.0-or-later
# panel_get on the wire, against the installed scanner and omx-clap-host-tests' fixture plugins (docs/panel.md): the
# daemon, this tree's probe and the installed omx-clap-scan, the add answered by the fake worker. For a plugin that
# publishes a panel (PANEL_CLAP, default the fixtures' curve plugin) panel_get answers the path of a file whose panel is
# the object omx-clap-scan --json prints for it, its bytes as the scan wrote them; for one that publishes none
# (NO_PANEL_CLAP, default the fixtures' fake compressor) the panel is null. descriptor_get answers beside it for both. The
# probe reads this tree's clap table (a wrapper adds --table), since the installed one may predate the panel rows.
# The descriptors carry what omx-clap-scan adds to the dump (docs/formats.md#the-field-dump): the curve plugin's
# parameter contract in its controls and the compressor's meters in meters[], each as omx-clap-scan --json prints it for
# the installed file.
# It ran on omx-plugins' omx-delay until 2026-12-17, which made this CI install omx-plugins; it checks this daemon's
# protocol, so it is this repository's test, on fixtures (owner ruling 2026-12-17: a test lives in the repo of what it
# checks, not of the fixture plugin it uses; Open-Mixer/plugin-hostd#28). A fixture that is not installed fails the
# test, naming it: omx-clap-host-tests is a build dependency with a floor.
#
#   panel_wire.py   PLUGIN_HOSTD, FAKE_HOST, PROBE (default ./plugin-hostd, ./tests/fake-host, ./plugin-hostd-probe);
#                   OMX_CLAP_SCAN (default omx-clap-scan on PATH); OMX_CLAP_HOST_TESTS (default
#                   /usr/libexec/omx-clap-host/tests); PANEL_CLAP and NO_PANEL_CLAP as <file>#<id>
import json, os, shutil, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import format_tables
import harness
from harness import Daemon, check, resp, run_tests, wait_for
from plugin_hostd_protocol import clap_address  # the protocol's codec of a plugin's address

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.abspath(os.environ.get("PLUGIN_HOSTD", os.path.join(ROOT, "plugin-hostd")))
FAKE = os.path.abspath(os.environ.get("FAKE_HOST", os.path.join(ROOT, "tests", "fake-host")))
PROBE = os.path.abspath(os.environ.get("PROBE", os.path.join(ROOT, "plugin-hostd-probe")))
SCAN = os.environ.get("OMX_CLAP_SCAN", "omx-clap-scan")
FIXTURES = os.environ.get("OMX_CLAP_HOST_TESTS", "/usr/libexec/omx-clap-host/tests")
PANEL_CLAP = os.environ.get("PANEL_CLAP", os.path.join(FIXTURES, "fake_curve.clap") + "#org.omx-clap-host.test.curve")
NO_PANEL_CLAP = os.environ.get("NO_PANEL_CLAP", os.path.join(FIXTURES, "fake_compressor.clap")
                               + "#org.omx-clap-host.test.compressor")
WRAPPER = """#!/bin/sh
# this tree's probe; describe reads this tree's clap table
if [ "$2" = --scanner ]; then exec %(probe)s describe --scanner; fi
if [ "$1" = describe ]; then shift; exec %(probe)s describe --table %(table)s "$@"; fi
exec %(probe)s "$@"
"""
TESTS = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def scanned(target):
    """omx-clap-scan --json of the target's file: (the text, the plugin's object)"""
    path, pid = target.rsplit("#", 1)
    text = subprocess.run([SCAN, "--json", path], capture_output=True, text=True, check=True, timeout=60).stdout
    doc = json.loads(text)
    plugins = [p for f in doc["files"] for p in f.get("plugins", []) if p.get("id") == pid]
    check(len(plugins) == 1, "the scan lists %s once" % pid)
    return text, plugins[0]


def dumped(v):
    """a value of omx-clap-scan --json as the field dump writes it: a number in %.17g, a text as it is"""
    return v if isinstance(v, str) else "%.17g" % v


def described(path):
    """the descriptor at path and its CLAP extension bag"""
    doc = json.load(open(path))
    return doc, doc.get("extensions", {}).get("clap", {})


def answered_path(d, verb, uri):
    """the quoted path of resp 0 "<path>", or None while the reply is no such answer"""
    r = d.send("%s %s" % (verb, uri))
    if r == resp("DESCRIPTOR_PENDING") or r == resp("DESCRIPTOR_ABSENT"):
        return None
    check(r.startswith('resp 0 "') and r.endswith('"'), "%s %s answers a path: %s" % (verb, uri, r))
    return r[len('resp 0 "'):-1].replace('\\"', '"').replace("\\\\", "\\")


@test
def panel_get_answers_the_scans_panel_and_null_for_a_plugin_that_publishes_none():
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-panel.")
    wrapper = os.path.join(tmp, "probe")
    with open(wrapper, "w") as f:
        f.write(WRAPPER % {"probe": PROBE, "table": format_tables.path("clap")})
    os.chmod(wrapper, 0o755)
    descriptors = os.path.join(tmp, "descriptors")
    for target in (PANEL_CLAP, NO_PANEL_CLAP):
        check(os.path.isfile(target.rsplit("#", 1)[0]), "the fixture %s is installed (omx-clap-host-tests)" % target)
    d = Daemon(EXE, FAKE, conf={"probe": wrapper, "descriptor_dir": descriptors})
    try:
        with_panel, without = clap_address(PANEL_CLAP), clap_address(NO_PANEL_CLAP)
        text, plugin = scanned(PANEL_CLAP)
        check(isinstance(plugin.get("panel"), dict), "the scan prints a panel for %s" % PANEL_CLAP)
        _, bare = scanned(NO_PANEL_CLAP)
        check("panel" in bare and bare["panel"] is None, "the scan prints a null panel for %s" % NO_PANEL_CLAP)

        d.expect("panel_get %s" % with_panel, resp("DESCRIPTOR_ABSENT"))
        d.expect("add %s 0" % with_panel, "resp 0")
        d.expect("add %s 1" % without, "resp 1")
        path = wait_for(lambda: answered_path(d, "panel_get", with_panel), "panel_get of %s" % with_panel, timeout=60)
        descriptor = answered_path(d, "descriptor_get", with_panel)
        check(descriptor is not None and os.path.basename(path) == os.path.basename(descriptor)
              and os.path.dirname(path) == os.path.join(os.path.dirname(descriptor), "panels"),
              "the panel is filed under the descriptor's name in panels/: %s, %s" % (path, descriptor))
        # the parameter contract the curve plugin offers, in its descriptor as the scan prints it: the version and the
        # fingerprint in the bag, each entry's symbol, scale and step in a control
        (desc, bag), offered = described(descriptor), plugin
        contract = offered.get("param_contract")
        check(isinstance(contract, dict), "the scan prints the parameter contract of %s" % PANEL_CLAP)
        check(bag.get("omx_clap_plugin_param_contract_ext.version") == dumped(contract["version"])
              and bag.get("omx_clap_plugin_param_contract_ext.fingerprint") == contract["fingerprint"],
              "the descriptor carries the contract's version and fingerprint: %s" % contract)
        check(offered["params"] and all("contract" in p for p in offered["params"]),
              "the scan prints a contract entry for each parameter of %s" % PANEL_CLAP)
        by_symbol = {c.get("symbol"): c for c in desc.get("controls", [])}
        for p in offered["params"]:
            e = p["contract"]
            c = by_symbol.get(e["symbol"])
            check(c is not None, "a control answers to the contract's symbol %s" % e["symbol"])
            travel = (c or {}).get("travel")
            if travel is None:
                continue
            check(travel.get("scale") == e["scale"], "%s: the contract's scale %s: %r"
                  % (e["symbol"], e["scale"], travel.get("scale")))
            check(travel.get("step") == (e["step"] if e["step"] else None), "%s: the contract's step %s: %r"
                  % (e["symbol"], e["step"], travel.get("step")))

        raw = open(path).read()
        doc = json.loads(raw)
        check(doc["plugin"] == {"format": "clap", "id": PANEL_CLAP.rsplit("#", 1)[1]}, "it names its plugin: %s"
              % doc["plugin"])
        check(doc["panel"] == plugin["panel"], "the panel is the object omx-clap-scan --json prints")
        # the file is the panel's bytes as the scan wrote them, then the meters its displays index (docs/panel.md):
        # the panel's bytes are read up to the meters key, since the meters are this daemon's rows, not the scan's
        prefix = '{"plugin": {"format": "clap", "id": "%s"}, "panel": ' % PANEL_CLAP.rsplit("#", 1)[1]
        beside = raw.rfind(', "meters": ')
        check(raw.startswith(prefix) and raw.endswith("}\n") and beside > len(prefix)
              and raw[len(prefix):beside] in text, "its bytes are the scan's, as written")
        check(isinstance(doc.get("meters"), list), "the meters its displays index are beside the panel: %r"
              % doc.get("meters"))
        controls = doc["panel"]["controls"]
        check(controls and all({"paramId", "section", "widget", "visibleParamId", "visibleMask"} <= set(c)
                               for c in controls),
              "each control carries its parameter, section, widget and visibility: %d controls" % len(controls))
        check(doc["panel"]["sections"] and isinstance(doc["panel"]["roles"], (list, dict)),
              "sections and roles: %d sections" % len(doc["panel"]["sections"]))

        # fixed values of the curve plugin's panel (omx-clap's tests/fake_curve.c), held here so the test does not rest on
        # the scanner agreeing with itself: the sections "dynamics" and "eq", in that order; threshold (0) a fader and
        # ratio (1) a knob of section 0; band 1's on (8) a switch of section 1 and band 1's gain (6) a knob of section 1
        # shown while band 1 is on (visibleParamId 8, mask 2); one role, threshold, on parameter 0
        sections = doc["panel"]["sections"]
        check([s["key"] for s in sections] == ["dynamics", "eq"],
              "the curve plugin has the sections 'dynamics' and 'eq', in that order: %s" % sections)
        by_param = {c["paramId"]: c for c in controls}
        check(by_param.get(0, {}).get("section") == 0 and by_param[0]["widget"] == "fader",
              "control 0 (threshold) is a fader of section 0: %s" % by_param.get(0))
        check(by_param.get(1, {}).get("section") == 0 and by_param[1]["widget"] == "knob",
              "control 1 (ratio) is a knob of section 0: %s" % by_param.get(1))
        check(by_param.get(8, {}).get("section") == 1 and by_param[8]["widget"] == "switch",
              "control 8 (band 1 on) is a switch of section 1: %s" % by_param.get(8))
        check(by_param.get(6, {}).get("section") == 1 and by_param[6]["widget"] == "knob"
              and by_param[6]["visibleParamId"] == 8 and by_param[6]["visibleMask"] == "2",
              "control 6 (band 1 gain) is a knob of section 1 shown while band 1 is on: %s" % by_param.get(6))
        check(doc["panel"]["roles"] == [{"role": "threshold", "index": 0, "paramId": 0}],
              "one role, threshold, on parameter 0: %s" % doc["panel"]["roles"])

        path = wait_for(lambda: answered_path(d, "panel_get", without), "panel_get of %s" % without, timeout=60)
        check('"panel": null' in open(path).read(), "the file of %s carries \"panel\": null" % without)
        doc = json.load(open(path))
        check(doc == {"plugin": {"format": "clap", "id": NO_PANEL_CLAP.rsplit("#", 1)[1]}, "panel": None,
                     "meters": []},
              "a plugin that publishes no panel answers a null panel and no meters: %s" % doc)
        descriptor = answered_path(d, "descriptor_get", without)
        check(descriptor is not None, "and its descriptor beside it")
        # the meters the fake compressor offers, in meters[] of its descriptor as the scan prints them; one of a kind
        # the descriptor has no word for is no item, its kind in the bag
        desc, bag = described(descriptor)
        by_id = {m.get("id"): m for m in desc.get("meters", [])}
        check(bare.get("meters"), "the scan prints the meters of %s" % NO_PANEL_CLAP)
        for i, m in enumerate(bare["meters"]):
            got = by_id.get(m["id"])
            if got is None:
                check("meter:%d/clap_meter_info.kind" % i in bag, "meter %d is in meters[] or its kind in the bag" % i)
                continue
            for k in ("channels", "min", "max"):
                check(got.get(k) == m[k], "meter %d: %s is %r: %r" % (m["id"], k, m[k], got.get(k)))
        d.expect("panel_get", "resp -902")
    finally:
        d.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(run_tests(TESTS))
