#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Every arm of tests/sabotage.py finds the text it breaks exactly once in its file. The arms themselves run in the release
# CI only (the whole table takes an hour), so an arm whose text a change moved was red weeks after that change, and until
# then nothing proved the guard it stands for. This reads the table and the files and builds nothing, so it runs with every
# `make test`.
# An arm on a file of a package this checkout does not own (the protocol's headers and its domain, the domains of
# plugin-qualification-contract, omx-contract's vocabulary) is looked at in the installed file, which is the one it copies.
# Usage: sabotage_texts.py. The scan proves it can see planted arms before it trusts a clean result.
import os, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import declared
import domain_source
import sabotage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def installed(path):
    """the installed file an arm on path copies, or None when path is no file of another package"""
    base = os.path.basename(path)
    if path == sabotage.PROTOCOL_VERBS:
        return declared.domain_json()
    if path.startswith("include/plugin-hostd-protocol/"):
        return declared.header(base)
    if path in ("contract.d/machine/machine.json", "contract.d/qualification/qualification.json"):
        domain = base[:-len(".json")]
        return os.path.join(domain_source.source_dir(domain), domain, base)
    if path == "omx-vocabulary.schema.json":
        return os.path.join(subprocess.run([declared.PKG_CONFIG, "--variable=datadir", "omx-contract"], capture_output=True,
                                           text=True, check=True).stdout.strip(), base)
    return None


def text_of(path):
    """the text of an arm's file, None when there is no such file"""
    own = os.path.join(ROOT, path)
    f = own if os.path.exists(own) else installed(path)
    if f is None or not os.path.exists(f):
        return None
    with open(f) as src:
        return src.read()


def scan(table, text):
    """every finding as 'what'; text(path) is the text of an arm's file, or None"""
    found = []
    for entry in table:
        what, path, broken = entry[:3]
        src = text(path)
        if src is None:
            found.append("%s: there is no file %s" % (what, path))
        elif src.count(broken) != 1:
            found.append("%s: the text to break occurs %d times in %s" % (what, src.count(broken), path))
    return found


def main():
    planted = [("sound", "f.c", "one"), ("moved", "f.c", "gone"), ("twice", "f.c", "two"), ("no file", "g.c", "one")]
    seen = [f.split(":")[0] for f in scan(planted, {"f.c": "one two two"}.get)]
    if seen != ["moved", "twice", "no file"]:
        print("FAIL the scan sees %s of the planted arms, not the three that are wrong: moved, twice, no file" % seen)
        return 1
    print("ok   the scan sees a planted arm whose text is gone, stands twice, or has no file")
    found = scan(sabotage.SABOTAGE, text_of)
    for f in found:
        print("FAIL %s" % f)
    if found:
        return 1
    print("ok   every arm of tests/sabotage.py finds its text once in its file (%d arms)" % len(sabotage.SABOTAGE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
