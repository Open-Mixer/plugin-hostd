#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""plugin-hostd's build and tests name no package of plugin-qualification-db (owner ruling 2026-12-17, plugin-hostd#26).

Usage: no_reader_build_dep.py [<checkout>]

plugin-hostd owns the store's interface, <plugin-hostd/pqdb.h>, and plugin-qualification-db implements it and builds on
plugin-hostd-devel. A BuildRequires (or Build-Depends) of the reader's packages from here makes the release cycle
plugin-hostd <-> plugin-qualification-db again (the release dependency gate refuses it; this says so in this
repository first, by name). Red when:
  - packaging/plugin-hostd.spec has a BuildRequires naming plugin-qualification-db's packages (any name with
    `qualification-db`), or debian/control's Build-Depends does (a run-time Recommends is no build edge and is allowed);
  - the Makefile asks pkg-config for plugin-qualification-db, or a source includes <plugin-qualification-db/...>;
  - packaging/ci-only.txt or .github/wave-deps names one.
The check proves it sees before it trusts an empty result: each rule must find a planted line in a copy of its file.
"""
import os
import re
import sys

NAME = re.compile(r"qualification-db")


def spec_hits(text):
    return [l for l in text.splitlines() if re.match(r"\s*BuildRequires\s*:", l) and NAME.search(l)]


def control_hits(text):
    m = re.search(r"^Build-Depends(?:-Arch|-Indep)?:(.*?)(?=^\S|\Z)", text, re.M | re.S)
    return [w.strip() for w in (m.group(1).split(",") if m else []) if NAME.search(w)]


def make_hits(text):
    return [l for l in text.splitlines() if not l.lstrip().startswith("#")
            and re.search(r"(pkg-config|PKG_CONFIG\)).*plugin-qualification-db", l)]


def include_hits(text):
    return re.findall(r"^\s*#\s*include\s*<plugin-qualification-db/[^>]*>", text, re.M)


def rows_hits(text):
    return [l for l in text.splitlines() if not l.lstrip().startswith("#") and NAME.search(l)]


RULES = (
    ("packaging/plugin-hostd.spec", spec_hits, "BuildRequires: libplugin-qualification-db-devel\n"),
    ("debian/control", control_hits, None),  # planted inside the field below
    ("Makefile", make_hits, "X = $(shell $(PKG_CONFIG) --libs plugin-qualification-db)\n"),
    ("packaging/ci-only.txt", rows_hits, "libplugin-qualification-db  a planted row\n"),
    (".github/wave-deps", rows_hits, "plugin-qualification-db\n"),
)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def main(argv):
    root = argv[1] if len(argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bad = []
    for rel, rule, plant in RULES:
        text = read(os.path.join(root, rel))
        if rel == "debian/control":
            planted = re.sub(r"^(Build-Depends:)", r"\1 libplugin-qualification-db-dev,", text, count=1, flags=re.M)
        else:
            planted = text + plant
        if not rule(planted):
            sys.exit("FAIL %s: the rule does not see a planted dependency on the reader: nothing is proved" % rel)
        bad += ["%s: %s" % (rel, h.strip()) for h in rule(text)]
    sources = [os.path.join(d, f) for top in ("src", "tests", "tools", "fuzz", "bench") if os.path.isdir(os.path.join(root, top))
               for d, _, fs in os.walk(os.path.join(root, top)) for f in fs if f.endswith((".c", ".h"))]
    if not include_hits("#include <plugin-qualification-db/pqdb.h>\n"):
        sys.exit("FAIL the include rule does not see a planted include: nothing is proved")
    for path in sources:
        bad += ["%s: %s" % (os.path.relpath(path, root), h.strip()) for h in include_hits(read(path))]
    if bad:
        print("FAIL plugin-hostd names plugin-qualification-db at build or test time (the release cycle plugin-hostd <->"
              " plugin-qualification-db, plugin-hostd#26: the interface is <plugin-hostd/pqdb.h>, the tests read"
              " tests/pqdb_double.c):")
        for b in bad:
            print("  " + b)
        return 1
    print("ok   no-reader-build-dep: no BuildRequires, Build-Depends, pkg-config, include, ci-only or wave-deps row names"
          " plugin-qualification-db (%d sources read)" % len(sources))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
