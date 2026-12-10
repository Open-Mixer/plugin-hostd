# SPDX-License-Identifier: GPL-3.0-or-later
# The round trip of the PUBLISHED omx-plugins through this daemon's probe (owner 2026-12-03: omx-plugins runs in any
# host and no longer builds against plugin-hostd, so the round trip it ran in its own CI is plugin-hostd's): for every
# descriptor omx-plugins-contract installs (<contractdir>/omx-plugins/plugins/<stem>.json), `plugin-hostd-probe
# describe` of the installed CLAP face (clap:<clapdir>/<stem>.clap#<plugin.id>) and of the installed LV2 face
# (lv2:<plugin.uri>), compared word by word with the published descriptor:
#   equal     the scan states the word as published
#   lost      the scan does not state it (a format cannot carry every word; counted, never a failure)
#   differs   the scan states it otherwise: a FAILURE, named <stem> <format> <word>: published -> scanned
# The words compared are the ones every face carries: plugin id, uri and name, and per control (keyed by symbol) its
# kind, default and travel min, max and default. A descriptor with no scan (describe failed) fails; no descriptor at
# all fails (omx-plugins is not installed: the round trip never ran, which is no pass). What each format says
# otherwise is named here, each once (the rules omx-plugins' tools/round-trip.mjs held while the round trip was its):
#   - an LV2 control's id is its symbol (docs/formats.md), so a scan control is keyed by its symbol, else its id;
#   - a scan names a choice's points by their labels, so our point ids are no word a face carries: a choice's default
#     is the point it designates, compared by its value (the point's position where a descriptor gives no values);
#   - a choice whose points are not every whole step (the 12 and 24 dB/oct slopes) is a stepped travel on CLAP,
#     which has no enumeration with gaps: its kind and default are lost there, never a difference.
#   omx_plugins_round_trip.py               PROBE (default plugin-hostd-probe), OMX_PLUGINS_CONTRACT_DIR (default
#                                           /usr/share/omx-contract/contract.d), OMX_PLUGINS_CLAP_DIR (/usr/lib/clap)
#   omx_plugins_round_trip.py --self-test   over a stand-in probe and one fixture descriptor: equal passes, and five
#                                           arms go red (a moved range, a failing describe, nothing installed, a
#                                           choice's other point, an LV2 scan keyed by id with a moved range)
import json, math, os, subprocess, sys, tempfile

PROBE = os.environ.get("PROBE", "plugin-hostd-probe")
CONTRACT = os.environ.get("OMX_PLUGINS_CONTRACT_DIR", "/usr/share/omx-contract/contract.d")
CLAPDIR = os.environ.get("OMX_PLUGINS_CLAP_DIR", "/usr/lib/clap")
PLUGIN_WORDS = ("id", "uri", "name")
CONTROL_WORDS = (("kind",), ("default",), ("travel", "min"), ("travel", "max"), ("travel", "default"))


def word(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-9)
    return a == b


def compare(stem, fmt, pub, scan, out):
    """appends (verdict, line) for every compared word; returns the count of differs"""
    bad = 0
    for w in PLUGIN_WORDS:
        if fmt == "lv2" and w == "id" or fmt == "clap" and w == "uri":
            continue  # each format names the plugin by its own key
        p, s = word(pub, ("plugin", w)), word(scan, ("plugin", w))
        bad += note(stem, fmt, f"plugin.{w}", p, s, out)
    scanned = {c.get("symbol", c.get("id")): c for c in scan.get("controls", []) if isinstance(c, dict)}
    for c in pub.get("controls", []):
        sym = c.get("symbol")
        sc = scanned.get(sym)
        for path in CONTROL_WORDS:
            p = word(c, path)
            if p is None:
                continue
            s = None if sc is None else word(sc, path)
            if sc is not None and c.get("kind") == "choice":
                gaps = fmt == "clap" and sc.get("kind") == "travel" and not whole_steps(c)
                if gaps and path in (("kind",), ("default",)):
                    s = None  # an enumeration with gaps is a stepped travel on CLAP: lost, never a difference
                elif sc.get("kind") == "choice" and path == ("default",):
                    p, s = designated(c), designated(sc)
            bad += note(stem, fmt, f"controls[{sym}].{'.'.join(path)}", p, s, out)
    return bad


def designated(c):
    """the value of the point a choice's default names: its values entry, or its position where it gives none"""
    ids, values = c.get("ids") or [], c.get("values")
    if c.get("default") not in ids:
        return c.get("default")
    i = ids.index(c["default"])
    return values[i] if isinstance(values, list) and i < len(values) else i


def whole_steps(c):
    """a choice whose points are every whole step from the first (or that gives no values: its positions are)"""
    v = c.get("values")
    return not isinstance(v, list) or all(isinstance(x, (int, float)) and x == v[0] + i for i, x in enumerate(v))


def note(stem, fmt, name, p, s, out):
    if p is None:
        return 0
    if s is None:
        out.append(("lost", f"lost {stem} {fmt} {name}"))
        return 0
    if same(p, s):
        out.append(("equal", f"equal {stem} {fmt} {name}"))
        return 0
    out.append(("differs", f"differs {stem} {fmt} {name}: published {json.dumps(p)} -> scanned {json.dumps(s)}"))
    return 1


def describe(target, env=None):
    p = subprocess.run([PROBE, "describe", target], capture_output=True, text=True, env=env)
    if p.returncode:
        return None, (p.stderr or p.stdout).strip().splitlines()[-1:] or ["exit %d" % p.returncode]
    try:
        return json.loads(p.stdout), None
    except ValueError as e:
        return None, [f"not JSON: {e}"]


def run(contract=None, clapdir=None):
    contract, clapdir = contract or CONTRACT, clapdir or CLAPDIR
    d = os.path.join(contract, "omx-plugins", "plugins")
    stems = sorted(f[:-5] for f in os.listdir(d) if f.endswith(".json")) if os.path.isdir(d) else []
    if not stems:
        print(f"FAIL omx-plugins round trip: no published descriptor under {d} (omx-plugins-contract not installed): it never ran")
        return 1
    fails, out = 0, []
    for stem in stems:
        pub = json.load(open(os.path.join(d, stem + ".json")))
        for fmt, target in (("clap", f"clap:{os.path.join(clapdir, stem + '.clap')}#{word(pub, ('plugin', 'id'))}"),
                            ("lv2", f"lv2:{word(pub, ('plugin', 'uri'))}")):
            scan, why = describe(target)
            if scan is None:
                print(f"FAIL omx-plugins round trip {stem} {fmt}: describe {target}: {why[0] if why else '?'}")
                fails += 1
                continue
            fails += compare(stem, fmt, pub, scan, out)
    for v, line in out:
        if v == "differs":
            print(line)
    counts = {v: sum(1 for x, _ in out if x == v) for v in ("equal", "lost", "differs")}
    print(f"{'FAIL' if fails else 'PASS'} omx-plugins round trip: {len(stems)} plugin(s), both faces: "
          f"{counts['equal']} equal, {counts['lost']} lost, {counts['differs']} differs")
    return 1 if fails else 0


def self_test():
    global PROBE
    fails = 0
    with tempfile.TemporaryDirectory() as t:
        d = os.path.join(t, "contract", "omx-plugins", "plugins")
        os.makedirs(d)
        pub = {"plugin": {"id": "org.openmixer.fixture", "uri": "urn:openmixer:fixture", "name": "omx fixture"},
               "controls": [{"symbol": "gain", "kind": "travel", "default": 0.0, "travel": {"min": -24.0, "max": 24.0}},
                            {"symbol": "on", "kind": "toggle", "default": False},
                            {"symbol": "shape", "kind": "choice", "ids": ["0", "1"], "labels": ["Soft", "Hard"],
                             "values": [0, 1], "default": "1"}]}
        json.dump(pub, open(os.path.join(d, "omx-fixture.json"), "w"))
        stub = os.path.join(t, "probe")
        scanf = os.path.join(t, "scan.json")
        open(stub, "w").write('#!/bin/sh\n[ -e "%s.fail" ] && { echo "describe: no such plugin" >&2; exit 2; }\ncat "%s"\n' % (scanf, scanf))
        os.chmod(stub, 0o755)
        PROBE = stub

        def arm(name, scan, want_red, contract=os.path.join(t, "contract")):
            nonlocal fails
            json.dump(scan, open(scanf, "w"))
            rc = run(contract, t)
            ok = (rc != 0) == want_red
            print(("SABOTAGE %s: %s" if want_red else "%s: %s") % (name, "red" if rc else "green") if ok else
                  f"FAIL self-test: {name} {'stays green' if want_red else 'is red'}")
            fails += 0 if ok else 1

        arm("the published descriptor scanned back as published", pub, False)
        moved = json.loads(json.dumps(pub))
        moved["controls"][0]["travel"]["max"] = 25.0
        arm("a range the probe reads otherwise", moved, True)
        open(scanf + ".fail", "w").close()
        arm("a describe that fails", pub, True)
        os.remove(scanf + ".fail")
        arm("omx-plugins not installed", pub, True, contract=os.path.join(t, "none"))
        labelled = json.loads(json.dumps(pub))
        labelled["controls"][2].update(ids=["Soft", "Hard"], default="Hard")
        arm("a choice scanned with its labels as point ids, the same point", labelled, False)
        other = json.loads(json.dumps(labelled))
        other["controls"][2]["default"] = "Soft"
        arm("a choice whose scanned default is another point", other, True)
        keyed = json.loads(json.dumps(moved))
        for c in keyed["controls"]:
            c["id"] = c.pop("symbol")
        arm("an LV2 scan, its controls keyed by id, with a moved range", keyed, True)
    print("omx-plugins round trip self-test: " + ("ok" if not fails else f"{fails} arm(s) wrong"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(self_test() if sys.argv[1:] == ["--self-test"] else run())
