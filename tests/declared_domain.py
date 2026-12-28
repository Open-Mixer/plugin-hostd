#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# The words of the protocol this tree reads (the daemon's verbs, the protocol's own verbs, the reply codes only plugin-hostd
# answers, the extensions hello grants) are the domain plugin-hostd-protocol, read from the contract directory
# through omx-contract's own rebuild (plugin-hostd-protocol#26; tests/declared.py), never from a verbs.json:
#   (a) the document is the domain's, <contractdir>/plugin-hostd-protocol/plugin-hostd-protocol.json, and no contract directory serves a
#       verbs.json of plugin-hostd-protocol's package;
#   (b) the four items come back whole: each holds the words the library's own headers have of it, no word lost and none
#       added, and the `since` of a protocol verb is there. The words are read from the headers, so a protocol with one more
#       reply code is no change here;
#   (c) a changed copy of the domain, rendered as plugin-hostd-protocol renders it, changes the header the daemon is built
#       against: the verb table the daemon answers from is the domain's.
# Usage: declared_domain.py
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import declared  # noqa: E402

ITEMS = {"PLUGIN_HOSTD_PROTOCOL_REPLY_CODES": "codes", "PLUGIN_HOSTD_PROTOCOL_DAEMON_VERBS": "verbs",
         "PLUGIN_HOSTD_PROTOCOL_LIBRARY_VERBS": "verbs", "PLUGIN_HOSTD_PROTOCOL_EXTENSIONS": "words"}
failures = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def item_words(item):
    """the words of an item as the protocol speaks them: a reply code's code, a verb's name, a word of the vocabulary"""
    rows = item[item["kind"]]
    return {row.get("code") or row.get("verb") or row.get("word") for row in rows.values()}


def header_words(item):
    """the words the library's headers define under the item's name, one comment for the whole item or one for each word"""
    words = set()
    for name in ("vocabulary.h", "host_verbs.h"):
        for part in declared.read_header(name).split("\n/* ")[1:]:
            title = part.split(" ", 1)[0]
            defined = [w for d, w in re.findall(r'^#define (\w+) "([^"]*)"', part, re.M) if not d.endswith("_TEXT_EN")]
            if title == item:
                words.update(defined)
            elif title.startswith(item + "."):
                words.update(defined[:1])  # a verb, then its format and reply
    return words


def main():
    path = declared.domain_json()
    check(path.endswith(os.path.join("plugin-hostd-protocol", "plugin-hostd-protocol.json")) and os.path.isfile(path),
          "(a) the words of the protocol are the document %s" % path)
    old = [os.path.join(d, declared.PACKAGE, "verbs.json") for d in declared.contract_dirs()
           if os.path.exists(os.path.join(d, declared.PACKAGE, "verbs.json"))]
    check(not old, "(a) no contract directory serves a verbs.json of plugin-hostd-protocol: %s" % old)
    items = declared.verbs()
    for item, kind in ITEMS.items():
        got, want = item_words(items[item]), header_words(item)
        check(items[item]["kind"] == kind and want and got == want,
              "(b) %s holds the %d %s of the headers, not theirs: %s, missing: %s"
              % (item, len(want), kind, sorted(got - want), sorted(want - got)))
    check(items["PLUGIN_HOSTD_PROTOCOL_LIBRARY_VERBS"]["verbs"]["hello"].get("since") == "0.1.0", "(b) hello's since is the domain's")
    work = tempfile.mkdtemp(prefix="declared-domain.")
    try:
        copy = os.path.join(work, "contract.d", "plugin-hostd-protocol", "plugin-hostd-protocol.json")
        os.makedirs(os.path.dirname(copy))
        with open(path) as f:
            text = f.read()
        check(text.count('"x-format": "chain_get %i"') == 1, "(c) the copy holds chain_get's format once")
        with open(copy, "w") as f:
            f.write(text.replace('"x-format": "chain_get %i"', '"x-format": "chain_get %i %i"'))
        out = os.path.join(work, "tree")
        os.makedirs(os.path.join(out, "include", "plugin-hostd-protocol"))
        declared.render_overlay(out, copy)
        with open(os.path.join(out, "include", "plugin-hostd-protocol", "host_verbs.h")) as f:
            check('"chain_get %i %i"' in f.read(), "(c) the changed copy renders into the header the daemon is built against")
    finally:
        shutil.rmtree(work)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
