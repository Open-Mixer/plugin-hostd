#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# The format tables are omx-clap's domains omx-clap/clap and omx-clap/lv2 (<contractdir>/omx-clap/<format>/<format>.json,
# omx-clap-contract 0.42.0; owner ruling 2026-12-17: they were this tree's plugin-hostd/clap and plugin-hostd/lv2), the
# sorting pass row V19 in omx-contract's mapping-table kind, and their unit and meaning pairs the owners' (M5, #215):
#   a. each domain is a header ($id, info.x-owner omx-clap) over its one item OMX_CLAP_<F>_MAP, x-kind map,
#      x-format the format, a oneOf of one row per source field, const = title = the field, x-code its place; its rows, in
#      the data form, are those of ca2bd900's sheet as 63fe294b's naming standard renamed them, byte for byte (their
#      sha256, canonical), but the M5 rows and the rows added since (ADDED), each of which, where the installed table
#      has it, is exactly the row ADDED states
#   b. the M5 rows (a unit lookup; an LV2 designation lookup, param:* and lv2:enabled) write the same word through
#      unit-id or designation-meaning and carry no values: the pair is the owner's published mapping
#   c. one owner per file: data/formats and contract.d/plugin-hostd/<f> are gone, and `make install-contract` into a
#      scratch directory puts nothing at <contractdir>/plugin-hostd/<f> (nor plugin-hostd/formats): the table is
#      omx-clap-contract's alone; and describe with no --table reads <contractdir>/omx-clap/<f>/<f>.json, the same
#      descriptor as with --table naming it
#   d. plugin-hostd-probe describe reads the domain document; the old data shape (a formatMap item at the top), the
#      sheet form and a map with no rows are refused, exit 2, naming the missing map
#   e. the pairs follow the owner: describe over a contract directory whose plugin-db lv2 domain maps units:db to dBu,
#      whose omx-param-contract swaps the codes db and dbu, writes dBu where the installed owners give dB; an owner's
#      domain lacking the mapping item is refused naming the item; a M5 row that carries values is refused
# Environment: PROBE, MAKE, CONTRACTDIR (the installed contract directory, default pkg-config's), FORMAT_TABLES_DIR (the
# tables from an omx-clap checkout instead: the default-path check is then not run, said) (make test-format-domains).
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

import format_tables

ROOT = format_tables.ROOT
PROBE = os.environ.get("PROBE", os.path.join(ROOT, "plugin-hostd-probe"))
# ca2bd900's rows as the naming standard renamed them (63fe294b, the tree's last own copy before the tables moved to
# omx-clap) less the M5 rows: count, M5 count, sha256 of the rest (canonical JSON)
GOLDEN = {"clap": (373, 1, "2327a5a619752be8e2f32223f0e8f19c5de9e5a0b151730bede2a170152bbeb2"),
          "lv2": (458, 29, "44c1177068df719692f78923dcb287f7c4388832127a21e35fc9672ac30151bc")}
M5 = {"clap": {"omx_clap_param_contract_entry.unit": "unit-id"},
      "lv2": dict([(k, "designation-meaning") for k in ("lv2:enabled", "param:attack", "param:bypass", "param:cutoffFrequency",
                   "param:decay", "param:delay", "param:frequency", "param:gain", "param:hold", "param:ratio", "param:release",
                   "param:resonance", "param:threshold", "param:wetDryRatio")]
                  + [("units:" + u, "unit-id") for u in ("bpm", "cent", "coef", "db", "degree", "frame", "hz", "midiNote", "min",
                                                         "ms", "oct", "pc", "s", "semitone12TET", "unit")])}
# rows a table gained after ca2bd900, each as its data form must read: kept out of the digest, held to this form instead
ADDED = {"clap": {},
         "lv2": {"rdfs:range": {"from": "https://www.w3.org/TR/rdf-schema/#ch_range", "extension": True}}}
fails = 0


def check(ok, what):
    global fails
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        fails += 1


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def installed_dir():
    if os.environ.get("CONTRACTDIR"):
        return os.environ["CONTRACTDIR"]
    r = subprocess.run([os.environ.get("PKG_CONFIG", "pkg-config"), "--variable=contractdir", "omx-contract"],
                       capture_output=True, text=True)
    return r.stdout.strip()


for fmt, (count, nm5, want) in GOLDEN.items():
    doc = format_tables.load(fmt)
    item = format_tables.item(doc, fmt)
    ones = item.get("oneOf") or []
    check(doc.get("$id") == "https://openmixer.org/contract/omx-clap/" + fmt and doc["info"].get("x-owner") == "omx-clap",
          "%s: the document is the domain omx-clap/%s, owned by omx-clap" % (fmt, fmt))
    check(list(doc["components"]["schemas"]) == [format_tables.ITEMS[fmt]] and item.get("x-kind") == "map"
          and item.get("x-format") == fmt and "x-value" not in item,
          "%s: one item %s, x-kind map of format %s" % (fmt, format_tables.ITEMS[fmt], fmt))
    check(all(m.get("const") == m.get("title") and m.get("x-code") == i for i, m in enumerate(ones)),
          "%s: each row's const and title its field, x-code its place" % fmt)
    rows = {k: dict(r) for k, r in format_tables.rows(doc, fmt).items()}
    added = {k: r for k, r in ADDED[fmt].items() if k in rows}
    rest = {k: r for k, r in rows.items() if k not in M5[fmt] and k not in added}
    check(len(rows) == count + len(added) and len(rows) - len(added) - len(rest) == nm5 and digest(rest) == want,
          "%s: its %d rows less the %d M5 rows and the %d added are those of ca2bd900 as 63fe294b named them (%d, %s)"
          % (fmt, count, nm5, len(added), len(rows), digest(rest)[:12]))
    wrong = sorted(k for k, r in added.items() if rows[k] != r)
    check(not wrong, "%s: each row added since ca2bd900 is the row ADDED states (%s)" % (fmt, ", ".join(wrong) or "all"))
    bad = [k for k, tr in M5[fmt].items()
           if (rows.get(k, {}).get("word") or {}).get("transform") != tr or "values" in (rows.get(k, {}).get("word") or {})]
    check(not bad, "%s: the M5 rows read the owner's mapping (unit-id, designation-meaning) and carry no values (%s)"
          % (fmt, ", ".join(bad[:6]) or "all"))
check(not os.path.exists(os.path.join(ROOT, "data", "formats")), "data/formats is gone: one source per table")
check(not any(os.path.exists(os.path.join(ROOT, "contract.d", "plugin-hostd", f)) for f in GOLDEN),
      "contract.d/plugin-hostd/clap and /lv2 are gone: the tables are omx-clap's")

with tempfile.TemporaryDirectory(prefix="format-domains-") as tmp:
    r = subprocess.run([os.environ.get("MAKE", "make"), "--no-print-directory", "-C", ROOT, "install-contract", "DESTDIR=" + tmp],
                       capture_output=True, text=True)
    pkg = [root for root, _, files in os.walk(tmp) if root.endswith("/plugin-hostd") and "MANIFEST.json" in files]
    owned = [os.path.relpath(os.path.join(root, f), tmp) for root, _, files in os.walk(tmp) for f in files
             if any(("/plugin-hostd/" + g + "/") in os.path.join(root, f) or ("/plugin-hostd/formats" in root) for g in GOLDEN)]
    check(r.returncode == 0 and pkg and not owned,
          "one owner per file: install-contract installs plugin-hostd's package and no format table (%s)"
          % (r.stderr.strip()[-200:] if r.returncode else ", ".join(owned) or "none"))

    FIELDS = os.path.join(ROOT, "tests", "fixtures", "fields")
    CASES = {"clap": ("clap-comp.tsv", "clap:omx-comp.clap#org.openmixer.comp"),
             "lv2": ("lv2-compressor.tsv", "lv2:urn:example:compressor")}
    fixture_dir = os.path.join(ROOT, "tests", "fixtures", "contract-dir")

    def describe(fmt, table=None, contract_dir=fixture_dir):
        dump, target = CASES[fmt]
        return subprocess.run([PROBE, "describe", "--table", table or format_tables.path(fmt), "--contract-dir", contract_dir,
                               "--fields-from", os.path.join(FIELDS, dump), target], capture_output=True, text=True, timeout=60)

    def units(r):
        try:
            return [c.get("travel", {}).get("unit") for c in json.loads(r.stdout)["controls"]]
        except (ValueError, KeyError):
            return []

    good = {f: describe(f) for f in GOLDEN}
    for f, g in good.items():
        check(g.returncode == 0 and "dB" in units(g), "%s: describe over the domain document answers, a unit dB among its controls (%d: %s)"
              % (f, g.returncode, g.stderr.strip()[:200]))
    if os.environ.get("FORMAT_TABLES_DIR"):
        print("note the default table path is not checked: FORMAT_TABLES_DIR reads the tables from a checkout")
    else:
        for f in GOLDEN:
            dump, target = CASES[f]
            d = subprocess.run([PROBE, "describe", "--contract-dir", fixture_dir, "--fields-from", os.path.join(FIELDS, dump),
                                target], capture_output=True, text=True, timeout=60)
            check(d.returncode == 0 and d.stdout == good[f].stdout,
                  "%s: describe with no --table reads omx-clap's installed %s/%s.json, the descriptor --table gives (%d: %s)"
                  % (f, f, f, d.returncode, d.stderr.strip()[:200]))
    old = {"PLUGIN_HOSTD_CLAP_MAP": dict(kind="formatMap", format="clap", rows={k: dict(r) for k, r in format_tables.rows(format_tables.load("clap"), "clap").items()})}
    sheet = format_tables.load("clap")
    it = format_tables.item(sheet, "clap")
    it["x-value"] = {"format": "clap", "rows": old["PLUGIN_HOSTD_CLAP_MAP"]["rows"]}
    it["x-kind"] = "sheet"
    del it["oneOf"]
    empty = format_tables.load("clap")
    format_tables.item(empty, "clap")["oneOf"] = []
    for what, doc in (("the old data shape (a formatMap item)", old), ("the sheet form", sheet), ("a map with no rows", empty)):
        p = os.path.join(tmp, "t.json")
        with open(p, "w") as f:
            json.dump(doc, f)
        r = describe("clap", p)
        check(r.returncode == 2 and "holds no map item" in r.stderr and not r.stdout, "%s is refused, exit 2 (%d: %s)" % (what, r.returncode, r.stderr.strip()[:160]))

    # e. the pairs are the owner's: a scratch contract directory, the fixture's role tables beside edited copies of the
    # installed owners' domains, which it holds first
    inst = installed_dir()
    owners = {"lv2": ("lv2", "plugin-db"), "clap": ("omx-param-contract", "omx-clap")}
    for fmt, (domain, owner) in owners.items():
        src = os.path.join(inst, domain, domain + ".json")
        if not os.path.isfile(src):
            check(False, "%s: %s's domain %s is installed under %s" % (fmt, owner, domain, inst))
            continue
        moved = json.load(open(src))
        schemas = moved["components"]["schemas"]
        if fmt == "lv2":
            for w in schemas["LV2_UNIT_IDS"]["oneOf"]:
                if w["const"] == "dB":
                    w["const"] = "dBu"
        else:
            # swapped with dbu, so the mapping stays one to one
            ids = schemas["OMX_PARAM_CONTRACT_UNIT_IDS"]["x-value"]
            ids["db"], ids["dbu"] = ids["dbu"], ids["db"]
        scratch = os.path.join(tmp, "owners-" + fmt)
        shutil.copytree(fixture_dir, scratch)
        os.makedirs(os.path.join(scratch, domain))
        with open(os.path.join(scratch, domain, domain + ".json"), "w") as f:
            json.dump(moved, f)
        r = describe(fmt, contract_dir=scratch)
        before, after = units(good[fmt]), units(r)
        moved_at = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
        check(r.returncode == 0 and moved_at and all(before[i] == "dB" and after[i] == "dBu" for i in moved_at)
              and len(before) == len(after),
              "%s: an owner mapping db to dBu moves every dB control to dBu and nothing else (%d controls moved: %s)"
              % (fmt, len(moved_at), r.stderr.strip()[:160]))
        item = "LV2_UNIT_IDS" if fmt == "lv2" else "OMX_PARAM_CONTRACT_UNIT_IDS"
        del schemas[item]
        with open(os.path.join(scratch, domain, domain + ".json"), "w") as f:
            json.dump(moved, f)
        r = describe(fmt, contract_dir=scratch)
        check(r.returncode == 2 and item in r.stderr and not r.stdout,
              "%s: an owner's domain without %s is refused, naming it (%d: %s)" % (fmt, item, r.returncode, r.stderr.strip()[:160]))
    written = format_tables.load("lv2")
    format_tables.rows(written, "lv2")["units:db"]["word"]["values"] = {"units:db": "dB"}
    p = os.path.join(tmp, "values.json")
    with open(p, "w") as f:
        json.dump(written, f)
    r = describe("lv2", p)
    check(r.returncode == 2 and "units:db: unit-id reads the owner's published mapping" in r.stderr,
          "a unit-id row that writes its own values is refused (%d: %s)" % (r.returncode, r.stderr.strip()[:160]))

print("format_domains: %d failure(s)" % fails if fails else "format_domains: held")
sys.exit(1 if fails else 0)
