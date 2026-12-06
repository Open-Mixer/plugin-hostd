#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""Every engine and effect of https://zynthian.org/engines, as rows of the bench's `zynthian` family.

    engines-list.py (--fetch | --from FILE) [--resolve] [--out bench/scenarios.zynthian.json] [--engines FILE]

Standing rule (owner 2026-12-02): every item of that page is measured on the Pi 5, natively where Zynthian runs it
natively and hosted where it is a plugin. The page is read AT RUN TIME: --fetch reads it now, --from reads a saved
copy. Its items are diffed against the list pinned below (the page of 2026-12-02): an item still there is `listed`, an
item the pinned list lacks is `new` (a new row), an item the page dropped is kept and flagged `removed` (its row stays,
so a run says what it lost).

--resolve (on the Pi, arm64, where the bench runs) finds each item's build: `lv2ls` for the LV2 URIs that match the
item's pattern, the bundle that declares each URI, `dpkg -S` for its package and `dpkg-query` for the version. A
collection (Calf, Guitarix, LSP...) becomes one row per plugin it installs. Each of the five native engines records
`hosted = {format, uri, package, version}`, or the string "no LV2/CLAP build" with the evidence (what lv2ls and dpkg
said), so a page prints the mark with its reason, never a blank. Without --resolve every plugin row carries its
pattern and no URI: the bench refuses such a row as unsupported, naming the item.

Writes the scenarios file (--out) and prints the `zynthian_engines` object the run document carries (source, sha256
of the page read, fetched, items) as JSON on stdout; --engines FILE writes it there too.

Exit 0 written; 2 the page could not be read or held no item (a page whose layout changed is a refusal, not an empty
list).
"""

import argparse
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request

SOURCE = "https://zynthian.org/engines"

# The page of 2026-12-02, by the slug of each item's link (/engines/_engine-list/engine-<slug>): group, and the pattern
# an LV2 URI (or CLAP file) of its build matches; a list of patterns is an order of preference, the first that matches
# any URI wins (FluidPlug before Calf's Fluidsynth; setBfree's synth, never its controller). `collection` items are
# one row per plugin they install; `exclude`
# drops the URIs of a collection that are not its kind (an instrument inside an effects collection).
PINNED = {
    # native engines: Zynthian starts them as programs of their own
    "zynaddsubfx": {"group": "native", "name": "ZynAddSubFX", "lv2": r"zynaddsubfx"},
    "fluidsynth": {"group": "native", "name": "FluidSynth", "lv2": [r"fluidplug_fluidgm", r"fluidplug", r"fluidsynth"]},
    "setbfree": {"group": "native", "name": "setBfree",
                 "lv2": [r"gareus\.org/oss/lv2/b_synth", r"setbfree(?!-controller)"]},
    "linuxsampler": {"group": "native", "name": "LinuxSampler", "lv2": r"linuxsampler"},
    "aeolus": {"group": "native", "name": "Aeolus", "lv2": r"aeolus"},
    # plugin synths
    "dexed": {"group": "synth", "name": "Dexed", "lv2": r"dexed"},
    "obxd": {"group": "synth", "name": "OBX-D", "lv2": r"obxd"},
    "epiano": {"group": "synth", "name": "MDA ePiano", "lv2": r"mda.*e-?piano"},
    "noizemaker": {"group": "synth", "name": "TAL NoizeMaker", "lv2": r"noi[sz]e-?maker"},
    "helm": {"group": "synth", "name": "Helm", "lv2": r"tytel\.org/helm|/helm$"},
    "pianoteq": {"group": "synth", "name": "Pianoteq", "lv2": r"modartt\.com/lv2/pianoteq"},
    "raffo": {"group": "synth", "name": "Raffo", "lv2": r"raffo"},
    "amsynth": {"group": "synth", "name": "AMSynth", "lv2": r"amsynth"},
    "synthv1": {"group": "synth", "name": "SynthV1", "lv2": r"synthv1"},
    "jx10": {"group": "synth", "name": "MDA JX-10", "lv2": r"mda.*jx-?10"},
    "calfmonosynth": {"group": "synth", "name": "Calf Monosynth", "lv2": r"calf\.sourceforge\.net/plugins/Monosynth"},
    "surge": {"group": "synth", "name": "Surge XT", "lv2": r"surge-?xt|surge-synth-team",
              "clap": "SurgeXT.clap#org.surge-synth-team.surge-xt"},
    "sfizz": {"group": "synth", "name": "Sfizz", "lv2": r"sfztools\.github\.io/sfizz"},
    "odin2": {"group": "synth", "name": "Odin2", "lv2": r"odin2|thewavewarden"},
    "jc303": {"group": "synth", "name": "JC303", "lv2": r"jc-?303"},
    "monique": {"group": "synth", "name": "Monique", "lv2": r"monique"},
    "tal-u-no-lx": {"group": "synth", "name": "TAL-U-NO-LX", "lv2": r"tal-?u-?no"},
    # MIDI: measured in front of a synth, MIDI only
    "arpeggiator": {"group": "midi", "name": "Arpeggiator", "lv2": r"arpeggiator"},
    "x42-midifilters": {"group": "midi", "name": "x42 MIDI-filters", "lv2": r"gareus\.org/oss/lv2/midifilter",
                        "collection": True},
    # effects
    "argotlunar": {"group": "effect", "name": "Argotlunar", "lv2": r"argotlunar"},
    "calf": {"group": "effect", "name": "Calf Studio Gear", "lv2": r"calf\.sourceforge\.net/plugins/",
             "collection": True, "exclude": r"/(Monosynth|Organ|Fluidsynth|Wavetable)$"},
    "guitarix": {"group": "effect", "name": "Guitarix", "lv2": r"guitarix\.sourceforge\.net/plugins/",
                 "collection": True},
    "artyfx": {"group": "effect", "name": "ArtyFX", "lv2": r"openavproductions\.com/artyfx", "collection": True},
    "zam": {"group": "effect", "name": "ZAM Plugins", "lv2": r"urn:zamaudio:", "collection": True,
            "exclude": r"ZamSynth"},
    "mverb": {"group": "effect", "name": "MVerb", "lv2": r"distrho\.sf\.net/plugins/MVerb"},
    "drow": {"group": "effect", "name": "dRowAudio", "lv2": r"drowaudio", "collection": True},
    "x42-whirl": {"group": "effect", "name": "X42 Whirl Speaker", "lv2": r"gareus\.org/oss/lv2/b_whirl"},
    "x42-fat1": {"group": "effect", "name": "X42 Autotune", "lv2": r"gareus\.org/oss/lv2/fat1"},
    "x42-darc": {"group": "effect", "name": "X42 Compressor", "lv2": r"gareus\.org/oss/lv2/darc"},
    "abgate": {"group": "effect", "name": "abGate", "lv2": r"hippie\.lt/lv2/gate|abgate"},
    "x42-fil4": {"group": "effect", "name": "X42 Equalizer", "lv2": r"gareus\.org/oss/lv2/fil4"},
    "dragonfly": {"group": "effect", "name": "Dragonfly", "lv2": r"dragonfly", "collection": True},
    "ykchorus": {"group": "effect", "name": "YK Chorus", "lv2": r"ykchorus"},
    "lsp": {"group": "effect", "name": "LSP - Linux Studio Plugins", "lv2": r"lsp-plug\.in/plugins/lv2/",
            "collection": True},
    "aidax": {"group": "effect", "name": "AIDA-X", "lv2": r"aidadsp|aida-?x"},
    "nam": {"group": "effect", "name": "NAM - Neural Amp Modeler", "lv2": r"neural.?amp.?modeler"},
    "ratatouille": {"group": "effect", "name": "Ratatouille - Dual Neural Modeler", "lv2": r"ratatouille"},
}

# How Zynthian starts each native engine (zyngine/zynthian_engine_<name>.py), {rate} and {frames} filled by the bench
# per cell, {var} from `vars` (the Pi's own paths: the playbook overrides them). `lscp`: lines sent to LinuxSampler's
# control port once it listens, to load the same SFZ the hosted row loads.
NATIVE = {
    # the default instrument, as the hosted row's LV2 build starts: the same patch on both rows (a preset of the
    # page's 0033-Soft Pad name is not in Debian's banks, and zynaddsubfx exits 1 on a missing -L file)
    "zynaddsubfx": {"command": ["zynaddsubfx", "-U", "-A=0", "-b", "{frames}", "-r", "{rate}", "-I", "jack",
                                "-O", "jack"],
                    "vars": {}, "package": "zynaddsubfx"},
    "fluidsynth": {"command": ["fluidsynth", "-a", "jack", "-m", "jack", "-g", "1", "-i", "-s", "{sf2}"],
                   "vars": {"sf2": "/usr/share/sounds/sf2/FluidR3_GM.sf2"}, "package": "fluidsynth"},
    "setbfree": {"command": ["setBfree", "-p", "{setbfree_pgm}", "midi.driver=jack"],
                 "vars": {"setbfree_pgm": "/usr/share/setBfree/pgm/default.pgm"}, "package": "setbfree"},
    "linuxsampler": {"command": ["linuxsampler", "--lscp-port", "{lscp_port}"],
                     "vars": {"lscp_port": "8888", "sfz": "/usr/share/sounds/sfz/piano.sfz"},
                     "lscp": ["SET ECHO 0", "ADD CHANNEL", "LOAD ENGINE SFZ 0", "CREATE AUDIO_OUTPUT_DEVICE JACK",
                              "CREATE MIDI_INPUT_DEVICE JACK", "SET CHANNEL AUDIO_OUTPUT_DEVICE 0 0",
                              "SET CHANNEL MIDI_INPUT_DEVICE 0 0", "LOAD INSTRUMENT '{sfz}' 0 0"],
                     "package": "linuxsampler"},
    "aeolus": {"command": ["aeolus", "-t", "-J", "-u"], "vars": {}, "package": "aeolus"},
}

# the heavy items each go into a rack of three effects; the five native engines each feed one (native-rack)
RACK_EFFECTS = ["x42-fil4", "x42-darc", "mverb"]
RACK_SYNTHS = ["pianoteq", "surge", "odin2", "helm", "monique"]
RACK_AMPS = ["nam", "aidax", "ratatouille"]
# the same instrument on many channels, each its own channel and rack, the chords into every one (Zynthian runs one
# sfizz per channel, and Pianoteq per channel; plugin-hostd#400 groups instances of one binary)
MANY_CHANNELS = {"sfizz": 8, "pianoteq": 4}

MODES = {
    # the engine as Zynthian starts it
    "zynthian-native": [{"host": "H5", "mode": "individual"}],
    # the same engine's LV2/CLAP build through plugin-hostd in every placement
    "zynthian-native-hosted": [{"host": "H2", "mode": m} for m in ("individual", "chain", "pool", "auto")]
    + [{"host": "H4", "mode": "individual"}],
    "zynthian-synth": [{"host": "H2", "mode": "individual"}, {"host": "H2", "mode": "auto"},
                       {"host": "H4", "mode": "individual"}, {"host": "H1", "mode": "individual"}],
    "zynthian-midi": [{"host": "H2", "mode": "individual"}, {"host": "H2", "mode": "auto"},
                      {"host": "H3", "mode": "shared-process"}],
    "zynthian-effect": [{"host": "H2", "mode": "individual"}, {"host": "H2", "mode": "auto"},
                        {"host": "H3", "mode": "shared-process"}, {"host": "H4", "mode": "individual"}],
    "zynthian-rack": [{"host": "H2", "mode": m} for m in ("chain-add", "pool", "auto")]
    + [{"host": "H3", "mode": "shared-process"}, {"host": "H4", "mode": "individual"}],
    "zynthian-native-rack": [{"host": "H2", "mode": m} for m in ("chain", "pool", "auto")],
    # one instrument on many channels: a worker each, one pool, auto (the binary grouping), mod-host's one process,
    # jalv's one process each
    "zynthian-synth-many": [{"host": "H2", "mode": m} for m in ("individual", "pool-add", "auto")]
    + [{"host": "H3", "mode": "shared-process"}, {"host": "H4", "mode": "individual"}],
}

ARTICLE = re.compile(r'<article class="product-card" data-cat="([^"]*)" data-tag="([^"]*)">(.*?)</article>', re.S)
SLUG = re.compile(r'href="[^"]*/engine-([a-z0-9-]+)"')
TITLE = re.compile(r"<h3>(.*?)</h3>", re.S)


class Refused(Exception):
    """the page or the host gave nothing this can stand on"""


def parse(page):
    """the items of the engines page: [{slug, name, group}], in page order. The group is the page's own: data-cat
    synthesizer or effect, an effect tagged fx-midi is MIDI; a synthesizer the pinned list knows as native stays native.
    Pre: page is the page's HTML text. Post: every slug once; Refused when the page holds no item"""
    items, seen = [], set()
    for cat, tags, body in ARTICLE.findall(page):
        slug, title = SLUG.search(body), TITLE.search(body)
        if not slug or not title:
            continue
        slug = slug.group(1)
        if slug in seen:
            continue
        seen.add(slug)
        tags = tags.split(",")
        if cat == "synthesizer":
            group = "native" if PINNED.get(slug, {}).get("group") == "native" else "synth"
        elif "fx-midi" in tags:
            group = "midi"
        else:
            group = "effect"
        items.append({"slug": slug, "name": html.unescape(re.sub(r"<[^>]+>", "", title.group(1))).strip(),
                      "group": group})
    if not items:
        raise Refused("the engines page holds no item (its layout changed?): nothing to diff against the pinned list")
    return items


def diff(items, pinned=PINNED):
    """items with their status against the pinned list: listed, new (the page has it, the pin does not) and removed
    (the pin has it, the page dropped it; kept). Post: every pinned slug and every page slug exactly once"""
    out, page = [], {i["slug"] for i in items}
    for i in items:
        out.append(dict(i, status="listed" if i["slug"] in pinned else "new"))
    for slug, p in pinned.items():
        if slug not in page:
            out.append({"slug": slug, "name": p["name"], "group": p["group"], "status": "removed"})
    assert len({i["slug"] for i in out}) == len(out), out
    return out


def scenario_id(slug, uri=None):
    """a scenario id of the omx-bench/1 grammar ^[a-z0-9-]+$: zy-<slug>, or zy-<slug>-<the URI's tail>"""
    if uri is None:
        tail = ""
    else:
        tail = "-" + re.sub(r"[^a-z0-9]+", "-", uri.lower().rstrip("/").split("/")[-1].split(":")[-1])
    return re.sub(r"-+", "-", "zy-" + slug + tail).strip("-")


# ---- resolution on the host (the Pi)


def lv2_uris(run=subprocess.run):
    """every LV2 URI the host's lv2ls lists; Refused without lv2ls (package lilv-utils)"""
    if not shutil.which("lv2ls"):
        raise Refused("--resolve needs lv2ls (package lilv-utils)")
    p = run(["lv2ls"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return [u.strip() for u in p.stdout.splitlines() if u.strip()]


def lv2_dirs():
    env = os.environ.get("LV2_PATH")
    dirs = env.split(":") if env else [os.path.expanduser("~/.lv2"), "/usr/local/lib/lv2", "/usr/lib/lv2",
                                       "/usr/lib/aarch64-linux-gnu/lv2", "/zynthian/zynthian-plugins/lv2"]
    return [d for d in dirs if os.path.isdir(d)]


def bundle_of(uri, dirs):
    """the bundle directory whose .ttl files name `uri`, or None"""
    needle = "<%s>" % uri
    for d in dirs:
        for b in sorted(os.listdir(d)):
            path = os.path.join(d, b)
            if not os.path.isdir(path):
                continue
            for f in os.listdir(path):
                if f.endswith(".ttl"):
                    try:
                        with open(os.path.join(path, f), errors="replace") as fh:
                            if needle in fh.read():
                                return path
                    except OSError:
                        continue
    return None


def package_of(path, run=subprocess.run):
    """(package, version) dpkg says owns `path`, or (None, None)"""
    if not path:
        return None, None
    try:
        p = run(["dpkg", "-S", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if p.returncode != 0 or ":" not in p.stdout:
            return None, None
        pkg = p.stdout.splitlines()[0].split(":")[0].split(",")[0].strip()
        v = run(["dpkg-query", "-W", "-f", "${Version}", pkg], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True)
    except OSError:  # no dpkg on this host
        return None, None
    return pkg, (v.stdout.strip() or None)


def matches(slug, uris, pinned=PINNED):
    """the URIs of `uris` the pinned pattern of `slug` matches, its exclusions dropped; a single item takes the first"""
    p = pinned.get(slug) or {}
    if not p.get("lv2"):
        return []
    got = []
    for pat in p["lv2"] if isinstance(p["lv2"], list) else [p["lv2"]]:
        got = [u for u in uris if re.search(pat, u, re.I)]
        if got:
            break
    if p.get("exclude"):
        got = [u for u in got if not re.search(p["exclude"], u)]
    return got if p.get("collection") else got[:1]


def resolve(items, uris, dirs, run=subprocess.run, pinned=PINNED):
    """each item with `builds` [{format, uri, package, version}] found on this host; a native engine also with
    `hosted` (its first build, or "no LV2/CLAP build") and `evidence` (what was asked and answered)"""
    out = []
    for i in items:
        i = dict(i)
        builds = []
        for u in matches(i["slug"], uris, pinned):
            pkg, ver = package_of(bundle_of(u, dirs), run)
            builds.append({"format": "lv2", "uri": u, "package": pkg, "version": ver})
        i["builds"] = builds
        if i["group"] == "native":
            pat = (pinned.get(i["slug"]) or {}).get("lv2", "")
            pat = " or ".join(pat) if isinstance(pat, list) else pat
            if builds:
                i["hosted"] = builds[0]
                i["evidence"] = "lv2ls: %s matches /%s/" % (builds[0]["uri"], pat)
            else:
                native_pkg = NATIVE.get(i["slug"], {}).get("package", i["slug"])
                try:
                    p = run(["dpkg", "-L", native_pkg], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                    lv2_files = ", ".join(x for x in p.stdout.splitlines() if "/lv2/" in x)[:300]
                except OSError:
                    lv2_files = "dpkg absent"
                i["hosted"] = "no LV2/CLAP build"
                i["evidence"] = "lv2ls: no URI matches /%s/ of %d listed; dpkg -L %s: %s" % (
                    pat, len(uris), native_pkg, lv2_files or "no lv2 file")
        out.append(i)
    return out


# ---- the scenarios file


def plugin_entry(slug, build, pinned=PINNED):
    p = pinned.get(slug) or {}
    e = {"name": p.get("name", slug) if build is None else "%s (%s)" % (p.get("name", slug), build["uri"])}
    if build:
        e["lv2"] = build["uri"]
    if p.get("clap"):
        e["clap"] = p["clap"]
    if "lv2" not in e and "clap" not in e:
        e["unresolved"] = "no build of %s found: engines-list.py --resolve on the bench host" % p.get("name", slug)
    if p.get("group") in ("synth", "native"):
        e["instrument"] = True
    if p.get("group") == "midi":
        e["midi_only"] = True
    if slug == "pianoteq":
        e["needs"] = "pianoteq"
    return e


def scenarios(items, pinned=PINNED, native=NATIVE):
    """the `zynthian` family: plugins, scenarios and modes to merge into bench/scenarios.json's table. An item with
    no build found has one row whose plugin is unresolved (the bench refuses it as unsupported, naming why)"""
    plugins, rows = {}, []
    keys_of = {}
    for i in items:
        slug, group = i["slug"], i["group"]
        builds = i.get("builds") or [None]
        keys = []
        for b in builds:
            key = scenario_id(slug, b["uri"] if b and (pinned.get(slug) or {}).get("collection") else None)
            plugins[key] = plugin_entry(slug, b, pinned)
            keys.append(key)
        keys_of[slug] = keys
        flag = {"removed": True} if i.get("status") == "removed" else {}
        if group == "native":
            n = native.get(slug)
            if n:
                rows.append(dict({"id": scenario_id(slug) + "-native", "title": "%s as Zynthian starts it" % i["name"],
                                  "plugins": [], "native": {"command": n["command"], "vars": n["vars"], "midi": True,
                                                            **({"lscp": n["lscp"]} if n.get("lscp") else {})},
                                  "set": "zynthian", "family": "zynthian-native"}, **flag))
            rows.append(dict({"id": scenario_id(slug) + "-hosted", "title": "%s, its LV2/CLAP build" % i["name"],
                              "plugins": keys[:1], "set": "zynthian", "family": "zynthian-native-hosted"}, **flag))
            continue
        fam = {"synth": "zynthian-synth", "midi": "zynthian-midi", "effect": "zynthian-effect"}[group]
        for key in keys:
            row = {"id": key, "title": "%s, one instance" % plugins[key]["name"], "plugins": [key], "set": "zynthian",
                   "family": fam}
            if group == "midi":
                row["midi_only"] = True
            rows.append(dict(row, **flag))
    fx = [keys_of[s][0] for s in RACK_EFFECTS if s in keys_of]
    for s in RACK_SYNTHS:
        if s in keys_of:
            rows.append({"id": "zy-rack-synth-" + s, "title": "rack: %s into three effects" % pinned[s]["name"],
                         "plugins": [keys_of[s][0]] + fx, "set": "zynthian", "family": "zynthian-rack"})
    for s in RACK_AMPS:
        if s in keys_of:
            rows.append({"id": "zy-rack-nam-" + s, "title": "rack: %s into three effects" % pinned[s]["name"],
                         "plugins": [keys_of[s][0]] + fx, "set": "zynthian", "family": "zynthian-rack"})
    for s, n in MANY_CHANNELS.items():
        if s in keys_of:
            rows.append({"id": "zy-many-%s" % s, "title": "%s on %d channels, chords into every one"
                         % (pinned[s]["name"], n), "plugins": [keys_of[s][0]], "repeat": n, "strips": n,
                         "parallel": True, "polyphony": [4], "set": "zynthian", "family": "zynthian-synth-many"})
    for s in native:
        if s in keys_of:
            rows.append({"id": "zy-native-rack-" + s, "title": "rack: %s natively into three hosted effects"
                         % pinned[s]["name"], "plugins": fx, "upstream": scenario_id(s) + "-native", "set": "zynthian",
                         "family": "zynthian-native-rack"})
    ids = [r["id"] for r in rows]
    assert len(set(ids)) == len(ids), [x for x in ids if ids.count(x) > 1]
    return {"about": "generated by tools/zynthian/engines-list.py; do not edit by hand", "plugins": plugins,
            "scenarios": rows, "modes": MODES}


def engines_object(items, page, fetched):
    """the run document's zynthian_engines (omx-bench/1): the page's sha256 and every item with its status"""
    out = []
    for i in items:
        e = {"name": i["name"], "group": i["group"], "status": i.get("status", "listed")}
        if i["group"] == "native" and "hosted" in i:
            h = i["hosted"]
            e["hosted"] = h if isinstance(h, str) else {k: h[k] for k in ("format", "uri", "package", "version")}
            e["evidence"] = i.get("evidence", "")
        out.append(e)
    return {"source": SOURCE, "sha256": hashlib.sha256(page.encode()).hexdigest(), "fetched": fetched, "items": out}


def fetch(url=SOURCE, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "openmixer-bench/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="engines-list.py", description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--fetch", action="store_true", help="read %s now" % SOURCE)
    src.add_argument("--from", dest="path", help="read a saved copy of the page")
    ap.add_argument("--resolve", action="store_true", help="find each item's LV2 build on this host (the Pi)")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bench",
                                                  "scenarios.zynthian.json"))
    ap.add_argument("--engines", help="also write the zynthian_engines object to this file")
    a = ap.parse_args(argv)
    try:
        if a.fetch:
            page = fetch()
            fetched = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            with open(a.path, encoding="utf-8", errors="replace") as f:
                page = f.read()
            fetched = "from " + os.path.basename(a.path)
        items = diff(parse(page))
        if a.resolve:
            items = resolve(items, lv2_uris(), lv2_dirs())
    except (Refused, OSError) as e:
        print("engines-list: %s" % e, file=sys.stderr)
        return 2
    with open(a.out + ".tmp", "w") as f:
        json.dump(scenarios(items), f, indent=1)
        f.write("\n")
    os.rename(a.out + ".tmp", a.out)
    eng = engines_object(items, page, fetched)
    if a.engines:
        with open(a.engines, "w") as f:
            json.dump(eng, f, indent=1)
            f.write("\n")
    print(json.dumps(eng, indent=1))
    counts = {s: sum(1 for i in items if i.get("status") == s) for s in ("listed", "new", "removed")}
    print("engines-list: %d items (%s), %d scenarios written to %s" % (
        len(items), ", ".join("%s %d" % kv for kv in counts.items()), len(scenarios(items)["scenarios"]), a.out),
        file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
