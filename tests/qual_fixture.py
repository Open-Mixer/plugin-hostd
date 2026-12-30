#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""Build a qualification store fixture for the test builds of the daemon.

Usage: qual_fixture.py <out> [options] [cell ...]

The test builds read the store through tests/libpqdb-double.so, a double of plugin-hostd's own <plugin-hostd/pqdb.h>
(tests/pqdb_double.c; owner ruling 2026-12-17, plugin-hostd#26: neither the build nor the tests of plugin-hostd name a
package of plugin-qualification-db). The fixture is that double's JSON: what the reader answers, stated, never the
store's schema. QUAL_FIXTURE_WRITER=<file.py> hands every build to that module's build/build_pins instead (same
arguments): plugin-qualification-db's CI names its own writer of a real store there, with PQDB_TEST_SONAME naming the
real reader, and runs these tests as the reader against the daemon.

  --user-version N   the store's user_version (default: PQDB_SCHEMA_VERSION of include/plugin-hostd/pqdb.h, the version
                     the reader reads; 0 is a file that is no store)
  --bad-word         a record whose word no item of its domain holds (the open is refused as word-unknown)
  --pin F,URI,FILE,SHA256,LAYOUT,RATING
                     a record that gives a pin (build_pins) instead of cells: format, the CLAP id or LV2 URI, its one
                     file and that file's digest, its layout (scheme:sha256) and the omx-clap-host verdict's rating
  cell               sha256,uri,rate,quantum,median,p95,declared,measured,firstkb,perkb  ("-" is NULL)

A cell is one grid point of one plugin binary (its sha256 is a hex digit or digits repeated to 64 characters) on one host
class; its record is made once per sha256 and uri.
"""
import importlib.util
import json
import os
import re
import sys

DOUBLE_FORMAT = "plugin-hostd/pqdb-double/1"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def schema_version():
    """The user_version the reader reads: PQDB_SCHEMA_VERSION of plugin-hostd's own header, never a number kept here: the
    checkout's, or the installed one PQDB_H names (plugin-hostd-store-tests names plugin-hostd-devel's)"""
    path = os.environ.get("PQDB_H") or os.path.join(ROOT, "include", "plugin-hostd", "pqdb.h")
    with open(path, encoding="utf-8") as f:
        m = re.search(r"^#define PQDB_SCHEMA_VERSION (\d+)\b", f.read(), re.M)
    if not m:
        raise SystemExit("%s declares no PQDB_SCHEMA_VERSION" % path)
    return int(m.group(1))


def _writer():
    """The module QUAL_FIXTURE_WRITER names (the reader's own writer of a real store), or None for the double's JSON."""
    path = os.environ.get("QUAL_FIXTURE_WRITER")
    if not path:
        return None
    spec = importlib.util.spec_from_file_location("qual_fixture_writer", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha(letter):
    """The 64-hex sha256 a plugin binary of this letter (or hex digits) has: it repeated up to 64 characters."""
    return (letter * 64)[:64]


def num(text):
    """A cell figure: "-" is NULL; a number stands for itself, a string is read."""
    text = str(text)
    return None if text == "-" else float(text) if "." in text else int(text)


def _write(out, doc):
    """The fixture written to a temporary file renamed over out, as the store's writer replaces a layer."""
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
    os.replace(tmp, out)


def _doc(user_version, bad_word=False):
    return {"double": DOUBLE_FORMAT, "user_version": schema_version() if user_version is None else user_version,
            "word_unknown": bool(bad_word), "results": [], "records": [], "no_figures": []}


def _key(r):
    """The reader's key order: the shadow key, then the grid point."""
    return (r["sha256"], r["format"], r["uri"], r["offer"], r["host_class"], r["rate"], r["quantum"])


def build(out, cells, user_version=None, bad_word=False):
    """Write the fixture out: cells are sequences of the ten cell fields (strings), one record per sha256 and uri."""
    w = _writer()
    if w:
        return w.build(out, cells, user_version=user_version, bad_word=bad_word)
    doc = _doc(user_version, bad_word)
    records = {}
    for letter, uri, rate, quantum, median, p95, declared, measured, first, per in cells:
        key = (letter, uri)
        if key not in records:
            records[key] = len(doc["records"])
            doc["records"].append({"files": [], "unpinnable": 0, "verdicts": {}, "steps": {}, "history": []})
        median, p95, declared, measured, first, per = map(num, (median, p95, declared, measured, first, per))
        r = {"layer": "base", "sha256": sha(letter), "format": "clap", "uri": uri, "offer": "default",
             "host_class": "x86-64", "set": "fixture", "rate": int(rate), "quantum": int(quantum), "outcome": "probe.ok",
             "record": records[key], "depth": "full"}
        if median is not None and p95 is not None:
            r.update(has_cost=1, cost_median_ns=median, cost_p=95, cost_p_ns=p95)
        if measured is not None or declared is not None:
            r.update(has_latency=1, latency_frames=measured if measured is not None else declared)
        if first is not None and per is not None:
            r.update(has_memory=1, mem_first_kb=first, mem_per_instance_kb=per)
        doc["results"].append(r)
    doc["results"].sort(key=_key)
    _write(out, doc)
    return None


def _writes(fact):
    """Whether build_pins writes a fact that came to it later: the double's JSON does, a writer of a real store when its
    module says so with <fact> = True"""
    w = _writer()
    return w is None or bool(getattr(w, fact, False))


def writes_step_codes():
    """Whether build_pins writes the code of a step (STEP_CODES)"""
    return _writes("STEP_CODES")


def writes_deciding():
    """Whether build_pins writes the code that decided a verdict (DECIDING): the first of its reasons rated as it is"""
    return _writes("DECIDING")


def writes_measured_at():
    """Whether build_pins writes when a record was measured (MEASURED_AT)"""
    return _writes("MEASURED_AT")


def writes_tested_version():
    """Whether build_pins writes the version of the plugin that was measured (TESTED_VERSION)"""
    return _writes("TESTED_VERSION")


def writes_json_refused():
    """Whether build_pins writes a record whose document the reader refuses to give (JSON_REFUSED)"""
    return _writes("JSON_REFUSED")


def own_chain_verdict():
    """The keys of a build_pins record whose verdict is isolated for real-time faults only: a real store holds the code of
    the fault the check saw, the double's fixture the answer"""
    return {"rating": "conditional", "reasons": [("conditional", "hosting.rt-safety.violations-in-run")],
            "steps": [("isolated", "isolated")], "own_chain": 1}


def build_pins(out, records, user_version=None, no_figures=()):
    """Write a fixture of records that give pins (docs/pins-from-the-store.md): each record a dict of format, uri (the
    CLAP id or the LV2 URI), files [(path, sha256)] (the first is the binary), layout (scheme, sha256), rating (the
    omx-clap-host verdict's), and optionally measured (1), reasons [(rating, code)], steps [(step, result)], step_codes
    {step: code} (a writer that writes them says so, writes_step_codes), history
    [(history class, [(host, measured, adjusted)])], the blocks of a plugin that crashed (a writer of a real store says so
    in their summary), unpinnable, host_class (x86-64), measured_at (the ISO 8601 text of when it was measured, in UTC; a
    writer that writes it says so, writes_measured_at), tested_version (the plugin's own version then, "3.4" for an LV2;
    the same, writes_tested_version), json_refused (1: the reader refuses to give the record's document; the same,
    writes_json_refused). One cell, 48000/256. own_chain (0) is
    what the double answers of a conditional verdict, which it cannot judge from the codes in reasons: 1 for real-time
    faults only (own_chain_verdict). A writer of a real store takes no notice of it, its reader judges the codes.
    no_figures: the quick checks that ended with no figures, (format, uri, host, reason, [(path, sha256)])"""
    w = _writer()
    if w:
        return w.build_pins(out, records, user_version=user_version, no_figures=no_figures)
    doc = _doc(user_version)
    for r in records:
        files = r["files"]
        doc["records"].append({
            "files": [list(f) for f in sorted(files)],
            "unpinnable": 1 if r.get("unpinnable") else 0,
            "verdicts": {"omx-clap-host": {"rating": r["rating"], "measured": r.get("measured", 1),
                                           "reasons": [list(x) for x in r.get("reasons", ())],
                                           "own_chain": 1 if r.get("own_chain") else 0}},
            "steps": dict(r.get("steps", ())), "step_codes": dict(r.get("step_codes", {})),
            "measured_at": r.get("measured_at"), "json_refused": 1 if r.get("json_refused") else 0,
            "history": [[klass, [[host, adjusted] for host, _measured, adjusted in verdicts]]
                        for klass, verdicts in r.get("history", ())]})
        doc["results"].append({
            "layer": "base", "sha256": files[0][1], "format": r["format"], "uri": r["uri"], "offer": "default",
            "host_class": r.get("host_class", "x86-64"), "set": "fixture", "binary_path": files[0][0],
            "tested_version": r.get("tested_version"), "layout_scheme": r["layout"][0], "layout_sha256": r["layout"][1],
            "unpinnable": 1 if r.get("unpinnable") else 0, "rate": 48000, "quantum": 256, "outcome": "probe.ok",
            "record": len(doc["records"]) - 1, "depth": "full"})
    doc["results"].sort(key=_key)
    for fmt, uri, host, reason, files in no_figures:
        doc["no_figures"].append({"format": fmt, "uri": uri, "host": host, "reason": reason,
                                  "files": [list(f) for f in sorted(files)]})
    _write(out, doc)
    return None


def main(argv):
    """Build the fixture the arguments name."""
    out, rest = argv[1], argv[2:]
    version, bad_word, cells, pins = None, False, [], []
    while rest:
        arg = rest.pop(0)
        if arg == "--user-version":
            version = int(rest.pop(0))
        elif arg == "--bad-word":
            bad_word = True
        elif arg == "--pin":
            fmt, uri, path, digest, layout, rating = rest.pop(0).split(",")
            scheme, _, lsha = layout.partition(":")
            pins.append({"format": fmt, "uri": uri, "files": [(path, digest)], "layout": (scheme, lsha), "rating": rating})
        else:
            cells.append(arg.split(","))
    if pins:
        build_pins(out, pins, version)
    else:
        build(out, cells, version, bad_word)


if __name__ == "__main__":
    main(sys.argv)
