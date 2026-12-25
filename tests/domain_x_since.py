# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# An item's x-since is the info.version of its domain document that first carried it (omx-contract's contract
# directory rule): never a version above the document's own, never a package's or omx-contract's release. A domain's
# version is the version of its vocabulary, never the package's (owner, 2026-11-25): it started again at 0.1.0 and
# rises only when that domain's own words or items change. The domains plugin-hostd owns are held to the versions that
# added each item, every one of them 0.1.0 at the reset (SINCE below). The machine and qualification domains are
# plugin-qualification-contract's: their versions are that package's to hold, not this tree's.
#
# An item a domain gains later is added to SINCE with the version that adds it, and a domain this tree gains is added
# with its items, or this check is red.
#
#   python3 tests/domain_x_since.py [<contract.d>]   red on an item whose x-since is not the one above (default: this tree's)
#   python3 tests/domain_x_since.py --self-test      an omx-contract release (2.18.0), a version above the document's,
#                                                    a missing x-since, an item not listed and a domain not listed, each
#                                                    planted in a scratch copy, must be red
import copy
import json
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SINCE = {
    "plugin-hostd/grouping": {
        "PLUGIN_HOSTD_GROUPING_REASONS": "0.1.0",
        "PLUGIN_HOSTD_GROUPING_REASON_GROUPS": "0.1.0",
    },
    "plugin-hostd/history": {
        "PLUGIN_HOSTD_HISTORY_KEYS": "0.1.0",
    },
}

SEMVER = re.compile(r"^([0-9]+)\.([0-9]+)\.([0-9]+)$")


def ver(v):
    return tuple(int(x) for x in SEMVER.match(v).groups())


def document(contract_dir, domain):
    return os.path.join(contract_dir, domain, os.path.basename(domain) + ".json")


def declared(contract_dir):
    """the domains under <contract_dir>: every directory <d> that holds its document <d>/<last name of d>.json"""
    dirs = [os.path.relpath(d, contract_dir) for d, _, _ in os.walk(contract_dir)]
    return sorted(d for d in dirs if os.path.isfile(document(contract_dir, d)))


def check(contract_dir):
    fails = ["%s: the domain is not listed in tests/domain_x_since.py" % d for d in declared(contract_dir) if d not in SINCE]
    for domain, want in SINCE.items():
        with open(document(contract_dir, domain), encoding="utf-8") as f:
            doc = json.load(f)
        own = doc["info"]["version"]
        items = doc["components"]["schemas"]
        for item, schema in items.items():
            since = schema.get("x-since")
            if since is None or not SEMVER.match(since):
                fails.append("%s: %s has no x-since version (%r)" % (domain, item, since))
                continue
            if ver(since) > ver(own):
                fails.append("%s: %s x-since %s is above the document's %s" % (domain, item, since, own))
            if item not in want:
                fails.append("%s: %s is not listed in tests/domain_x_since.py (add the version that adds it)" % (domain, item))
            elif since != want[item]:
                fails.append("%s: %s x-since is %s, the domain added it at %s" % (domain, item, since, want[item]))
        for item in want:
            if item not in items:
                fails.append("%s: %s is listed and not in the document" % (domain, item))
    return fails


def self_test():
    src = os.path.join(ROOT, "contract.d")
    planted = "plugin-hostd/grouping"
    with open(document(src, planted), encoding="utf-8") as f:
        grouping = json.load(f)

    def plant(change, domain=planted):
        doc = copy.deepcopy(grouping)
        change(doc)
        tmp = tempfile.mkdtemp(prefix="x-since-")
        try:
            dst = os.path.join(tmp, "contract.d")
            shutil.copytree(src, dst)
            os.makedirs(os.path.join(dst, domain), exist_ok=True)
            with open(document(dst, domain), "w", encoding="utf-8") as f:
                json.dump(doc, f)
            return check(dst)
        finally:
            shutil.rmtree(tmp)

    s = lambda doc: doc["components"]["schemas"]
    plants = {
        "an omx-contract release": plant(lambda d: s(d)["PLUGIN_HOSTD_GROUPING_REASONS"].__setitem__("x-since", "2.18.0")),
        "a version above the document's": plant(lambda d: s(d)["PLUGIN_HOSTD_GROUPING_REASON_GROUPS"].__setitem__("x-since", "9.0.0")),
        "an item given a version the domain did not add it at":
            plant(lambda d: s(d)["PLUGIN_HOSTD_GROUPING_REASON_GROUPS"].__setitem__("x-since", "0.0.9")),
        "a missing x-since": plant(lambda d: s(d)["PLUGIN_HOSTD_GROUPING_REASONS"].pop("x-since")),
        "an item not listed": plant(lambda d: s(d).__setitem__("PLUGIN_HOSTD_PLANTED", dict(s(d)["PLUGIN_HOSTD_GROUPING_REASONS"]))),
        "a domain not listed": plant(lambda d: None, "plugin-hostd/planted"),
    }
    bad = 0
    for name, fails in plants.items():
        if fails:
            print("PASS self-test: %s is red (%s)" % (name, fails[0]))
        else:
            print("FAIL self-test: %s passes" % name)
            bad += 1
    return bad


def main():
    if sys.argv[1:] == ["--self-test"]:
        sys.exit(1 if self_test() else 0)
    contract_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "contract.d")
    fails = check(contract_dir)
    for f in fails:
        print("FAIL " + f)
    if fails:
        sys.exit(1)
    print("PASS every item's x-since is the version of its domain that added it (%s)" % ", ".join(SINCE))


if __name__ == "__main__":
    main()
