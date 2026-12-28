# SPDX-License-Identifier: GPL-3.0-or-later
# plugin-hostd-probe describe over recorded field dumps (tests/fixtures/fields/*.tsv, docs/formats.md#the-field-dump):
# each dump through this tree's table of its format gives the descriptor recorded beside it (<name>.json), which
# validates against omx-contract's descriptor schema. A field with no row, a dump of another version, a target of the
# other format, a dump that names no file, a table whose lookup is not one to one or names a transform outside
# TRANSFORMS(X), and a value a transform cannot read are each refused (exit 2, naming what). The child path runs a stand-in for omx-clap-scan
# --fields under the runner's limits: its dump gives the same descriptor, and a child that fails gives exit 3. A dump
# with a panel description (clap-panel.tsv) gives the descriptor without one. plugin-hostd-probe panel over a recorded
# omx-clap-scan --json (clap-panel-scan.json) writes the plugin's panel object byte for byte, null for a plugin that
# serves none and for an LV2 plugin, and refuses a scan that states no panel for the plugin. Beside it, meters: the
# clap.meters/1 meters the panel's displays index, each a row of the descriptor's meters[] shape, so the reply resolves
# every meter id its displays name; a display naming a meter the scan does not carry is refused.
#   describe_test.py   PROBE is the runner (default ./plugin-hostd-probe); the schema is $OMX_CONTRACT_SCHEMA, or
#                      omx-contract.schema.json in pkg-config's datadir of omx-contract
import json, os, stat, subprocess, sys, tempfile

import jsonschema

import format_tables

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.environ.get("PROBE", os.path.join(ROOT, "plugin-hostd-probe"))
FIELDS = os.path.join(ROOT, "tests", "fixtures", "fields")
# the contract directory describe reads role tables from: the fixture, never what the machine has installed
CONTRACT_DIR = os.path.join(ROOT, "tests", "fixtures", "contract-dir")
CASES = {"clap-controls": "clap:controls.clap#org.freemixer.plugin-qualify.fixture.controls",
         "lv2-compressor": "lv2:urn:example:compressor", "lv2-eq": "lv2:urn:example:eq"}
# omx-contract's reader and a data tree it reads (an omx-contract checkout's data/), when OMX_CONTRACT_CLI and
# OMX_CONTRACT_DATA name them
CLI = os.environ.get("OMX_CONTRACT_CLI")
CLI_DATA = os.environ.get("OMX_CONTRACT_DATA")
failed = 0


def check(cond, what):
    global failed
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failed += 1


def schema_path():
    if os.environ.get("OMX_CONTRACT_SCHEMA"):
        return os.environ["OMX_CONTRACT_SCHEMA"]
    datadir = subprocess.run([os.environ.get("PKG_CONFIG", "pkg-config"), "--variable=datadir", "omx-contract"],
                             capture_output=True, text=True).stdout.strip()
    return os.path.join(datadir, "omx-contract.schema.json")


def describe(target, dump=None, table=None, extra=(), contract_dir=CONTRACT_DIR):
    fmt = target.split(":", 1)[0]
    cmd = [PROBE, "describe", "--table", table or format_tables.path(fmt),
           "--contract-dir", contract_dir] + list(extra)
    if dump is not None:
        cmd += ["--fields-from", dump]
    return subprocess.run(cmd + [target], capture_output=True, text=True, timeout=60)


def meters_resolved(doc):
    """the reply's own consistency: every meter id a display of its panel names is the id of one row of its meters,
    and its meters hold no row no display names. (ok, why)"""
    if not isinstance(doc, dict) or not isinstance(doc.get("meters"), list):
        return False, "the reply carries no meters: %s" % sorted(doc) if isinstance(doc, dict) else doc
    ids = [m.get("id") for m in doc["meters"] if isinstance(m, dict)]
    if len(ids) != len(doc["meters"]) or len(set(ids)) != len(ids):
        return False, "the meters are not rows of distinct ids: %s" % doc["meters"]
    panel = doc.get("panel") or {}
    named = {i for disp in (panel.get("displays") or []) for i in (disp.get("meterIds") or []) if i is not None}
    if named - set(ids):
        return False, "a display names meter ids %s the reply does not carry (it carries %s)" % (sorted(named - set(ids)), ids)
    if set(ids) - named:
        return False, "the reply carries meters %s no display names" % sorted(set(ids) - named)
    return True, ""


def panel(target, extra=()):
    return subprocess.run([PROBE, "panel"] + list(extra) + [target], capture_output=True, text=True, timeout=60)


def scratch(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w") as f:
        f.write(text)
    return path


def contract_dir(tmp, name, packages, bad_hash=False):
    """a contract directory <tmp>/<name>/<package>/ per package, each a MANIFEST.json and one role table of
    {role: meaning}; bad_hash writes a manifest hash the file does not have. The directory, as --contract-dir takes it"""
    import hashlib
    for package, roles in packages.items():
        d = os.path.join(tmp, name, package)
        os.makedirs(d, exist_ok=True)
        body = json.dumps({"ROLES": {"kind": "roleMeanings", "since": "0.1.0", "doc": "roles",
                                     "roles": {r: {"role": r, "meaning": m} for r, m in roles.items()}}}) + "\n"
        scratch(d, "roles.json", body)
        digest = hashlib.sha256((body + ("x" if bad_hash else "")).encode()).hexdigest()
        scratch(d, "MANIFEST.json", json.dumps({"package": package, "files": {"roles.json": digest}}))
    return os.path.join(tmp, name)


def main():
    if not (CLI and CLI_DATA):
        print("skip omx-contract validate: OMX_CONTRACT_CLI and OMX_CONTRACT_DATA name no reader and data tree")
    schema = json.load(open(schema_path()))
    validator = jsonschema.validators.validator_for(schema)({"$defs": schema["$defs"], "$ref": "#/$defs/descriptor"})
    with tempfile.TemporaryDirectory() as tmp:
        for name, target in CASES.items():
            dump = os.path.join(FIELDS, name + ".tsv")
            r = describe(target, dump)
            check(r.returncode == 0, "%s: describe exits 0 (%s)" % (name, r.stderr.strip()))
            if r.returncode:
                continue
            got = json.loads(r.stdout)
            want = json.load(open(os.path.join(FIELDS, name + ".json")))
            check(got == want, "%s: the descriptor is the one recorded" % name)
            errors = sorted(validator.iter_errors(got), key=lambda e: list(e.path))
            check(not errors, "%s: the descriptor validates against omx-contract's schema%s"
                  % (name, "".join("\n     %s: %s" % (list(e.path), e.message) for e in errors)))
            if CLI and CLI_DATA:
                # omx-contract's own reader, its rules beside the schema's (origin-source, port-words, instrument): the
                # descriptor in a scratch data tree of the reader's schema, as an in-tree file names it
                data = os.path.join(tmp, "data-" + name)
                subprocess.run(["cp", "-r", CLI_DATA, data], check=True)
                os.makedirs(os.path.join(data, "descriptors"))
                doc = dict(got, **{"$schema": "../../schema/omx-contract.schema.json"})
                scratch(data, os.path.join("descriptors", name + ".json"), json.dumps(doc, indent=2))
                r2 = subprocess.run([CLI, "validate", "--data", data], capture_output=True, text=True)
                check(r2.returncode == 0, "%s: omx-contract validate reads it: %s" % (name, (r2.stdout + r2.stderr).strip()))
            fmt = target.split(":", 1)[0]
            check(got["origin"] == "scanned" and got["plugin"]["format"] == fmt and got.get("extensions", {}).get(fmt),
                  "%s: scanned, format %s, the bag carries what the table classes extension" % (name, fmt))

        # a toggle stays a toggle whichever order the dump lists its port's records in: omx-clap-scan lists them by
        # field, so rdf:type lv2:ControlPort (travel) comes after lv2:portProperty lv2:toggled
        base = open(os.path.join(FIELDS, "lv2-compressor.tsv")).read().splitlines(True)
        port10 = [l for l in base if l.startswith("port:10\t")]
        rest = [l for l in base if not l.startswith("port:10\t")]
        for order, lines in (("by field", sorted(port10, key=lambda l: l.split("\t")[1])),
                             ("ControlPort last", [l for l in port10 if "\trdf:type\t" not in l] +
                              [l for l in port10 if "\trdf:type\t" in l])):
            r = describe(CASES["lv2-compressor"], scratch(tmp, "toggle-order.tsv", "".join(rest + lines)))
            kinds = {c["id"]: c["kind"] for c in json.loads(r.stdout or "{}").get("controls", [])} if r.returncode == 0 else {}
            check(kinds.get("enable") == "toggle", "a toggle listed with its port's records %s stays a toggle (%s)"
                  % (order, kinds.get("enable") or r.stderr.strip()))

        # a travel with lv2:integer and pprops:logarithmic is log in either order (#142)
        for order, extra in (("integer first", "port:6\tlv2:portProperty\tlv2:integer\n"), ("integer last", None)):
            lines = list(rest + port10)
            at = next(i for i, l in enumerate(lines) if l.startswith("port:6\t") and "pprops:logarithmic" in l)
            lines.insert(at if extra else at + 1, "port:6\tlv2:portProperty\tlv2:integer\n")
            r = describe(CASES["lv2-compressor"], scratch(tmp, "scale-order.tsv", "".join(lines)))
            scales = {c["id"]: (c.get("travel") or {}).get("scale") for c in json.loads(r.stdout or "{}").get("controls", [])} if r.returncode == 0 else {}
            check(scales.get("ratio") == "log", "a travel with lv2:integer and pprops:logarithmic, %s, is log (%s)"
                  % (order, scales.get("ratio") or r.stderr.strip()))

        # an LV2 plugin may carry its own lv2:symbol (mda Piano: lv2:symbol "Piano" on the plugin, plugin-hostd#269): a
        # control's word said of the plugin is carried as its extension, and the descriptor is otherwise the recorded one
        eq = open(os.path.join(FIELDS, "lv2-eq.tsv")).read()
        r = describe(CASES["lv2-eq"], scratch(tmp, "plugin-symbol.tsv", eq + "plugin\tlv2:symbol\tEq\n"))
        doc = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
        carried = doc.get("extensions", {}).get("lv2", {}).pop("lv2:symbol", None)
        check(r.returncode == 0 and carried in ("Eq", ["Eq"]) and doc == json.load(open(os.path.join(FIELDS, "lv2-eq.json"))),
              "a plugin's own lv2:symbol is carried as its extension and is no control (%d: %s, %s)"
              % (r.returncode, carried, r.stderr.strip()))

        # a parameter's rdfs:range (omx-clap-scan's `plugin rdfs:range <param> <range>`, what tells a content parameter, a
        # patch:writable whose range is atom:Path, from the rest) is carried as the plugin's extension, never refused
        rng = "urn:example:eq#sample atom:Path"
        # the table is the installed one with the row (omx-clap-contract gained it after 0.42.0; added here where it is not yet)
        table = json.load(open(format_tables.path("lv2")))
        rows = next(i for i in table["components"]["schemas"].values() if i.get("x-kind") == "map")["oneOf"]
        if not any(m["const"] == "rdfs:range" for m in rows):
            rows.append({"const": "rdfs:range", "title": "rdfs:range", "x-code": len(rows),
                         "x-from": "https://www.w3.org/TR/rdf-schema/#ch_range", "x-extension": True})
        r = describe(CASES["lv2-eq"], scratch(tmp, "plugin-range.tsv", eq + "plugin\trdfs:range\t" + rng + "\n"),
                     table=scratch(tmp, "lv2-range.json", json.dumps(table)))
        doc = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
        carried = doc.get("extensions", {}).get("lv2", {}).pop("rdfs:range", None)
        check(r.returncode == 0 and carried in (rng, [rng]) and doc == json.load(open(os.path.join(FIELDS, "lv2-eq.json"))),
              "a parameter's rdfs:range is carried as the plugin's extension (%d: %s, %s)"
              % (r.returncode, carried, r.stderr.strip()))

        # one control the descriptor cannot hold does not cost the plugin its descriptor: an LV2 control port that states no
        # lv2:minimum or no lv2:maximum (both optional in LV2; eq10q's gate states neither on its out_vu_ctl meter) is left
        # out of the controls, said on stderr, and the rest is written as it would be
        lv2_rows = open(os.path.join(FIELDS, "lv2-compressor.tsv")).read().splitlines(True)
        want = json.load(open(os.path.join(FIELDS, "lv2-compressor.json")))
        r = describe(CASES["lv2-compressor"], scratch(tmp, "no-range.tsv", "".join(
            l for l in lv2_rows if not l.startswith(("port:11\tlv2:minimum", "port:11\tlv2:maximum")))))
        doc = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
        kept = [c for c in want["controls"] if c["id"] != "gr"]
        check(r.returncode == 0 and [c["id"] for c in doc.get("controls", [])] == [c["id"] for c in kept]
              and "gr" in r.stderr and "left out" in r.stderr,
              "an output control with no range is left out of the controls, said, the descriptor written (%d: %s)"
              % (r.returncode, r.stderr.strip()))
        r = describe(CASES["lv2-compressor"], scratch(tmp, "no-min.tsv", "".join(
            l for l in lv2_rows if not l.startswith("port:5\tlv2:minimum"))))
        doc = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
        check(r.returncode == 0 and "threshold" not in [c["id"] for c in doc.get("controls", [])]
              and "threshold" in r.stderr and "minimum" in r.stderr,
              "an input travel with no minimum is left out too, naming it (%d: %s)" % (r.returncode, r.stderr.strip()))
        # a bundle whose manifest.ttl describes the plugin whole names no other data file (rdfs:seeAlso), as DrumGizmo's
        # does: the data file is the bundle's manifest.ttl, the bundle the one its lv2:binary is in
        r = describe(CASES["lv2-compressor"], scratch(tmp, "manifest-only.tsv", "".join(
            ("plugin\tlv2:binary\tcompressor.lv2/compressor.so\n" if "\trdfs:seeAlso\t" in l else l) for l in lv2_rows)))
        doc = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
        froms = [c.get("source", {}).get("from") for c in doc.get("controls", [])]
        check(r.returncode == 0 and froms and all(f.startswith("compressor.lv2/manifest.ttl#") for f in froms),
              "a plugin its manifest describes whole links its controls to manifest.ttl (%d: %s; %s)"
              % (r.returncode, r.stderr.strip(), froms[:2]))
        r = describe(CASES["lv2-compressor"], scratch(tmp, "no-file.tsv", "".join(
            l for l in lv2_rows if "\trdfs:seeAlso\t" not in l)))
        check(r.returncode == 2 and "rdfs:seeAlso" in r.stderr and not r.stdout,
              "a dump with neither a data file nor a binary in a bundle is still refused (%d: %s)" % (r.returncode, r.stderr.strip()))

        # refusals: each exits 2 and names what it refuses
        lv2 = open(os.path.join(FIELDS, "lv2-compressor.tsv")).read()
        clap = open(os.path.join(FIELDS, "clap-controls.tsv")).read()
        table = format_tables.load("clap")

        def refused(what, target, dump_text, want, table_doc=None):
            t = scratch(tmp, "table.json", json.dumps(table_doc)) if table_doc else None
            r = describe(target, scratch(tmp, "dump.tsv", dump_text), t)
            check(r.returncode == 2 and want in r.stderr and not r.stdout,
                  "%s: refused, exit 2, naming %s (%d: %s)" % (what, want, r.returncode, r.stderr.strip()))

        refused("a field with no row", CASES["lv2-compressor"], lv2 + "port:5\tlv2:furlong\t1\n", "lv2:furlong")
        refused("a dump that names no file", CASES["clap-controls"],
                "".join(l for l in clap.splitlines(True) if "\tclap_entry\t" not in l), "clap_entry")
        refused("a dump of another version", CASES["lv2-compressor"], lv2.replace("--fields 1", "--fields 2", 1),
                "# omx-clap-scan --fields 1")
        refused("a scope of the other format", CASES["lv2-compressor"], lv2 + "param:0\tlv2:name\tx\n", "param:0")
        refused("a value a transform cannot read", CASES["clap-controls"],
                clap + "param:0\tclap_plugin_params.value_to_text\tSine\n", "scale-points refuses")
        refused("a target of the other format", "clap:x.clap#id", lv2, "the table is lv2's",
                format_tables.load("lv2"))
        bad = json.loads(json.dumps(table))
        format_tables.rows(bad, "clap")["CLAP_PORT_MONO"]["word"]["values"] = {"CLAP_PORT_MONO": "stereo"}
        format_tables.rows(bad, "clap")["CLAP_PORT_STEREO"]["word"]["values"] = {"CLAP_PORT_STEREO": "stereo",
                                                                                     "CLAP_PORT_X": "stereo"}
        refused("a lookup not one to one", CASES["clap-controls"], clap, "CLAP_PORT_STEREO: a lookup whose values", bad)
        bad = json.loads(json.dumps(table))
        format_tables.rows(bad, "clap")["clap_param_info.module"]["word"]["transform"] = "module-path"
        refused("a transform outside TRANSFORMS(X)", CASES["clap-controls"], clap, "module-path", bad)

        # a malformed document is refused whole, with the table's own words: text after the value, an unfinished value, no value
        for what, doc in (("text after the document", json.dumps(table) + " x"), ("a document cut short", json.dumps(table)[:-5]),
                          ("an empty document", ""), ("a document that is no object", "[1, 2]")):
            r = describe(CASES["clap-controls"], scratch(tmp, "dump.tsv", clap), scratch(tmp, "malformed.json", doc))
            check(r.returncode == 2 and "the table is not one JSON object" in r.stderr and not r.stdout,
                  "%s in the table: refused, exit 2, as no JSON object (%d: %s)" % (what, r.returncode, r.stderr.strip()))

        # the panel description of omx-clap-scan 0.20.0's dump: every field dropped but a role's, which gives the
        # control its param_id names the meaning the contract directory's role tables say the role plays
        panel_dump = open(os.path.join(FIELDS, "clap-panel.tsv")).read()
        panel_tsv = scratch(tmp, "panel.tsv", clap + panel_dump)
        plain = json.load(open(os.path.join(FIELDS, "clap-controls.json")))
        r = describe(CASES["clap-controls"], panel_tsv, contract_dir=contract_dir(tmp, "none", {}))
        check(r.returncode == 0 and json.loads(r.stdout or "null") == plain,
              "a dump with a panel and no role table installed gives the descriptor without one (%d: %s)"
              % (r.returncode, r.stderr.strip()))
        r = describe(CASES["clap-controls"], panel_tsv)
        got = json.loads(r.stdout or "null") or {}
        want = json.loads(json.dumps(plain))
        for c in want["controls"]:
            if c["id"] == 3:
                c["meaning"] = "wetDryRatio"  # role:4 mix names param 3; the fixture's mix plays wetDryRatio
        check(r.returncode == 0 and got == want,
              "a dump with a panel gives each role's control its meaning from the fixture table, and nothing else "
              "(%d: %s)" % (r.returncode, r.stderr.strip()))
        bad = json.loads(json.dumps(table))
        format_tables.rows(bad, "clap")["omx_clap_panel_role.role"]["word"]["transform"] = "identity"
        refused("a role row made a word by another transform", CASES["clap-controls"], clap + panel_dump,
                "dropped, never a word or the bag", bad)
        bad = json.loads(json.dumps(table))
        format_tables.rows(bad, "clap")["omx_clap_panel_control.widget"] = {
            "from": "omx_clap_ext.h#omx_clap_panel_control.widget",
            "word": {"word": "controls[].meaning", "transform": "role-to-meaning"}}
        refused("another panel row made a word, even by role-to-meaning", CASES["clap-controls"], clap + panel_dump,
                "omx_clap_panel_control.widget", bad)
        for what, dirs, want_err in (
                ("a role declared by two packages", {"a": {"mix": "wetDryRatio"}, "b": {"mix": "gain"}},
                 "contract.role.duplicate"),
                ("a role naming a parameter the plugin lacks", {"a": {"time": "delay"}}, "param id 0")):
            d = contract_dir(tmp, "roles-" + what.replace(" ", "-"), dirs)
            r = describe(CASES["clap-controls"], panel_tsv, contract_dir=d)
            check(r.returncode == 2 and want_err in r.stderr and not r.stdout, "%s: refused, naming %s (%d: %s)"
                  % (what, want_err, r.returncode, r.stderr.strip()))
        twice = scratch(tmp, "twice.tsv", clap + panel_dump + "role:9\tomx_clap_panel_role.role\tthreshold\n"
                        "role:9\tomx_clap_panel_role.index\t0\nrole:9\tomx_clap_panel_role.param_id\t3\n")
        r = describe(CASES["clap-controls"], twice,
                     contract_dir=contract_dir(tmp, "twice", {"a": {"mix": "wetDryRatio", "threshold": "threshold"}}))
        check(r.returncode == 2 and "another role gave it" in r.stderr and not r.stdout,
              "two roles giving one parameter two meanings: refused (%d: %s)" % (r.returncode, r.stderr.strip()))
        r = describe(CASES["clap-controls"], panel_tsv,
                     contract_dir=contract_dir(tmp, "hash", {"a": {"mix": "wetDryRatio"}}, bad_hash=True))
        check(r.returncode == 2 and "does not match its manifest's hash" in r.stderr,
              "a role table that does not match its manifest is refused (%d: %s)" % (r.returncode, r.stderr.strip()))
        refused("a panel field with no row", CASES["clap-controls"], clap + "control:0\tomx_clap_panel_control.colour\tred\n",
                "omx_clap_panel_control.colour")
        refused("a panel scope of the other format", CASES["lv2-compressor"], lv2 + "section:0\tlv2:name\tx\n", "section:0")
        bad = json.loads(json.dumps(table))
        format_tables.rows(bad, "clap")["omx_clap_panel_control.widget"] = {
            "from": "omx_clap_ext.h#omx_clap_panel_control.widget", "extension": True}
        refused("a panel field the table carries", CASES["clap-controls"], clap + panel_dump, "is dropped, never", bad)

        # panel: the scan's panel object for the target's id, byte for byte, null when the plugin serves none
        scan = os.path.join(FIELDS, "clap-panel-scan.json")
        text = open(scan).read()
        start = text.index('"panel":') + len('"panel":')
        depth, end = 0, start
        for end, c in enumerate(text[start:], start):
            depth += c == "{"
            depth -= c == "}"
            if depth == 0:
                break
        # the scan's meters the displays index (100 and 101, never 7), each as the descriptor's meters[] words it
        rows = ['{"id": 100, "symbol": "outL", "kind": "level", "channels": 1, "unit": "dBFS", "min": -60, "max": 6, '
                '"scale": "unknown"}',
                '{"id": 101, "symbol": "gr", "kind": "gain-reduction", "channels": 2, "unit": "dB", "min": -24, "max": 0, '
                '"scale": "unknown"}']
        r = panel(CASES["clap-controls"], ["--json-from", scan])
        check(r.returncode == 0 and r.stdout == '{"plugin": {"format": "clap", "id": "%s"}, "panel": %s, "meters": [%s]}\n'
              % (CASES["clap-controls"].rsplit("#", 1)[1], text[start:end + 1], ", ".join(rows)),
              "the panel is the scan's bytes, a refused table and an escape as written, and the meters its displays "
              "index are rows of the descriptor's meters[] shape (%d: %s)" % (r.returncode, r.stderr.strip()))
        doc = json.loads(r.stdout or "null") or {}
        check(doc.get("panel", {}).get("roles") == {"refused": "too-many", "count": 5000, "max": 4096},
              "a refused table is passed through as refused")
        ok, why = meters_resolved(doc)
        check(ok, "the reply resolves every meter its displays index, with the scan's ids: %s" % why)
        # the same check refuses a reply that does not resolve its own displays (the check is not decoration)
        for what, broken in (("no meters", {k: v for k, v in doc.items() if k != "meters"}),
                             ("a meter dropped", dict(doc, meters=[m for m in doc.get("meters", []) if m.get("id") != 101])),
                             ("a meter no display names", dict(doc, meters=doc.get("meters", []) + [{"id": 7}]))):
            check(not meters_resolved(broken)[0], "a reply with %s does not resolve its displays" % what)
        r = panel("clap:controls.clap#org.example.bare", ["--json-from", scan])
        check(r.returncode == 0 and json.loads(r.stdout or "{}").get("panel", 0) is None
              and json.loads(r.stdout or "{}").get("meters") == [],
              "a plugin that serves no panel: a null panel, no meters (%d: %s)" % (r.returncode, r.stderr.strip()))
        r = panel(CASES["lv2-compressor"], ["--child", "/nonexistent"])
        check(r.returncode == 0 and json.loads(r.stdout or "{}")
              == {"plugin": {"format": "lv2", "id": CASES["lv2-compressor"][4:]}, "panel": None, "meters": []},
              "an LV2 plugin: a null panel and no meters, nothing run (%d: %s)" % (r.returncode, r.stderr.strip()))
        # a display that names a meter the scan does not carry: refused, never a reply naming a meter it does not hold
        for what, broken_text, want in (
                ("a display naming a meter the scan does not carry", text.replace('"meterIds":[100,101]', '"meterIds":[100,102]'), "102"),
                ("a scan that prints no meters for a panel that indexes them", text.replace('"version":"1","meters":[', '"version":"1","nometers":['), "100"),
                ("a meter of a kind the descriptor has no word for", text.replace('"name":"outL","kind":"level"', '"name":"outL","kind":"other"'), "100")):
            r = panel(CASES["clap-controls"], ["--json-from", scratch(tmp, "meters-scan.json", broken_text)])
            check(r.returncode == 2 and want in r.stderr and not r.stdout,
                  "%s: refused, exit 2, naming meter %s (%d: %s)" % (what, want, r.returncode, r.stderr.strip()))
        old = scratch(tmp, "old-scan.json", text.replace('"panel":null', '"name2":null'))
        for what, target, path, want in (
                ("a plugin the scan failed", "clap:controls.clap#org.example.broken", scan, "plugin failed to create"),
                ("a scanner that prints no panel", "clap:controls.clap#org.example.bare", old, "before omx-clap-scan 0.20.0"),
                ("a plugin the scan does not list", "clap:controls.clap#org.example.absent", scan, "lists no plugin"),
                ("a scan that is no JSON", CASES["clap-controls"], scratch(tmp, "bad.json", "{\"files\":["), "no JSON")):
            r = panel(target, ["--json-from", path])
            check(r.returncode == 2 and want in r.stderr and not r.stdout,
                  "%s: refused, exit 2, naming %s (%d: %s)" % (what, want, r.returncode, r.stderr.strip()))
        child = scratch(tmp, "scan-json", "#!/bin/sh\n[ \"$1\" = --json ] && [ \"$2\" = controls.clap ] || exit 9\n"
                        "cat '%s'\n" % scan)
        os.chmod(child, stat.S_IRWXU)
        r = panel(CASES["clap-controls"], ["--child", child])
        check(r.returncode == 0 and json.loads(r.stdout or "{}").get("panel", {}).get("family") == "filter",
              "the child is run as <child> --json <path> (%d: %s)" % (r.returncode, r.stderr.strip()))
        r = panel("clap:missing.clap#x", ["--child", child])
        check(r.returncode == 3 and "made no scan" in r.stderr and not r.stdout,
              "a child that fails: exit 3, no document (%d: %s)" % (r.returncode, r.stderr.strip()))
        # plugin-hostd#414: a file name with a space comes percent-encoded in the uri ("Surge XT.clap" is
        # Surge%20XT.clap); the child opens files, so it is given the file's own name, decoded once
        spaced = scratch(tmp, "scan-json-spaced", "#!/bin/sh\n[ \"$1\" = --json ] && [ \"$2\" = '/x/Surge XT.clap' ] || exit 9\n"
                         "cat '%s'\n" % scan)
        os.chmod(spaced, stat.S_IRWXU)
        r = panel("clap:/x/Surge%20XT.clap#" + CASES["clap-controls"].split("#")[1], ["--child", spaced])
        check(r.returncode == 0 and "panel" in json.loads(r.stdout or "{}"),
              "panel: the child gets the decoded path /x/Surge XT.clap (%d: %s)" % (r.returncode, r.stderr.strip()))
        r = panel("clap:/x/Surge%2XT.clap#" + CASES["clap-controls"].split("#")[1], ["--child", spaced])
        check(r.returncode == 2 and "percent" in r.stderr and not r.stdout,
              "panel: a path that is not percent-encoded is refused, exit 2 (%d: %s)" % (r.returncode, r.stderr.strip()))
        # decoded once, never twice: a file whose own name is a%20b.clap is written a%2520b.clap in the uri
        literal = scratch(tmp, "scan-json-literal", "#!/bin/sh\n[ \"$1\" = --json ] && [ \"$2\" = '/x/a%%20b.clap' ] || exit 9\n"
                          "cat '%s'\n" % scan)
        os.chmod(literal, stat.S_IRWXU)
        r = panel("clap:/x/a%2520b.clap#" + CASES["clap-controls"].split("#")[1], ["--child", literal])
        check(r.returncode == 0 and "panel" in json.loads(r.stdout or "{}"),
              "panel: a%%2520b.clap reaches the child as a%%20b.clap, decoded once (%d: %s)" % (r.returncode, r.stderr.strip()))

        # the child path: a stand-in for omx-clap-scan --fields, run under the runner's limits
        child = scratch(tmp, "omx-clap-scan", "#!/bin/sh\n[ \"$1\" = --fields ] || exit 9\n"
                        "case $2 in lv2:urn:example:compressor) cat '%s' ;; *) echo 'no such plugin' >&2; exit 1 ;; esac\n"
                        % os.path.join(FIELDS, "lv2-compressor.tsv"))
        os.chmod(child, stat.S_IRWXU)
        r = describe(CASES["lv2-compressor"], extra=["--child", child])
        check(r.returncode == 0 and json.loads(r.stdout or "null") == json.load(open(os.path.join(FIELDS, "lv2-compressor.json"))),
              "the child's dump gives the recorded descriptor (%d: %s)" % (r.returncode, r.stderr.strip()))
        r = describe("lv2:urn:example:missing", extra=["--child", child])
        check(r.returncode == 3 and "made no dump" in r.stderr and not r.stdout,
              "a child that fails: exit 3, no descriptor (%d: %s)" % (r.returncode, r.stderr.strip()))
        # which scanner wrote it (omx-contract docs/descriptors.md, scan): the two words the child's --json states for a
        # directory without a plugin, never a word of the prober's. A child that names none gives a descriptor without them
        recorded = json.load(open(os.path.join(FIELDS, "lv2-compressor.json")))

        def named(name, answer):
            """a child that dumps the compressor and answers --json with that; it wants an empty directory there"""
            path = scratch(tmp, name, "#!/bin/sh\nif [ \"$1\" = --json ]; then [ -d \"$2\" ] && [ -z \"$(ls -A \"$2\")\" ] || "
                           "exit 9; echo \"$2\" >>'%s'; printf '%%s' '%s'; exit 0; fi\ncat '%s'\n"
                           % (os.path.join(tmp, "asked"), answer, os.path.join(FIELDS, "lv2-compressor.tsv")))
            os.chmod(path, stat.S_IRWXU)
            return path

        def scanner(child):
            return subprocess.run([PROBE, "describe", "--child", child, "--scanner"], capture_output=True, text=True, timeout=60)

        scratch(tmp, "asked", "")
        words = {"scanner": "omx-clap-scan", "version": "9.9.9 \"x\""}
        child_named = named("omx-clap-scan-named", json.dumps(dict(words, files=[])))
        r = describe(CASES["lv2-compressor"], extra=["--child", child_named])
        doc = json.loads(r.stdout or "null")
        check(r.returncode == 0 and doc == dict(recorded, scan=words),
              "the descriptor names the scanner that made it, and is the recorded one else (%d: %s)" % (r.returncode, r.stderr.strip()))
        errors = [e.message for e in validator.iter_errors(doc)]
        check(errors == [], "it validates against the schema: %s" % errors[:2])
        r = scanner(child_named)
        check(r.returncode == 0 and json.loads(r.stdout or "null") == words, "--scanner prints the same two words (%d: %s%s)"
              % (r.returncode, r.stdout, r.stderr.strip()))
        r = describe(CASES["lv2-compressor"], extra=["--child", child_named, "--pages"])
        check(r.returncode == 0 and '"scan"' not in r.stdout, "--pages writes no descriptor and names no scanner (%d)" % r.returncode)
        r = describe(CASES["lv2-compressor"], os.path.join(FIELDS, "lv2-compressor.tsv"), extra=["--child", child_named])
        check(r.returncode == 0 and json.loads(r.stdout or "null") == recorded,
              "a dump out of a file names no scanner: no child made it (%d)" % r.returncode)
        for what, answer in (("says nothing", ""), ("is cut short", '{"scanner":"omx-clap-scan","ver'),
                             ("has no version", '{"scanner":"omx-clap-scan","files":[]}'),
                             ("has an empty version", '{"scanner":"omx-clap-scan","version":"","files":[]}'),
                             ("states a number", '{"scanner":"omx-clap-scan","version":45,"files":[]}')):
            quiet = named("omx-clap-scan-quiet", answer)
            r = describe(CASES["lv2-compressor"], extra=["--child", quiet])
            check(r.returncode == 0 and json.loads(r.stdout or "null") == recorded,
                  "a child whose preamble %s: a descriptor that names no scanner (%d: %s)" % (what, r.returncode, r.stderr.strip()))
            r = scanner(quiet)
            check(r.returncode == 3 and not r.stdout and "which scanner" in r.stderr,
                  "and --scanner prints nothing, exit 3 (%d: %s)" % (r.returncode, r.stderr.strip()))
        asked = open(os.path.join(tmp, "asked")).read().split()
        check(len(asked) == 12 and not any(os.path.exists(a) for a in asked), "every directory it was asked with is gone: %s" % asked)
        # a dump past 4 MiB is read whole: LSP Multi-Sampler x48's is 4.7 MB (13 068 parameters), and the runner kept the
        # first 4 MiB of it and dropped the rest unsaid, so describe refused a parameter cut in half ("param:11644 is a
        # travel that states no minimum"). Rows the table drops (rdf:type ev:Event) pad the recorded dump past 4 MiB
        # before its ports, so a cut dump states no port
        lines = open(os.path.join(FIELDS, "lv2-compressor.tsv")).read().splitlines(True)
        pad = "plugin\trdf:type\tev:Event\n"
        big = scratch(tmp, "big.tsv", lines[0] + pad * (5 * 1024 * 1024 // len(pad)) + "".join(lines[1:]))
        child_big = scratch(tmp, "omx-clap-scan-big", "#!/bin/sh\n[ \"$1\" = --fields ] || exit 9\ncat '%s'\n" % big)
        os.chmod(child_big, stat.S_IRWXU)
        r = describe(CASES["lv2-compressor"], extra=["--child", child_big])
        check(r.returncode == 0 and json.loads(r.stdout or "null") == json.load(open(os.path.join(FIELDS, "lv2-compressor.json"))),
              "a dump of %d bytes, past 4 MiB, is read whole and gives the recorded descriptor (%d: %s)"
              % (os.path.getsize(big), r.returncode, r.stderr.strip()))
        # past the most the runner keeps of a child's output: refused by name, never read cut
        child_huge = scratch(tmp, "omx-clap-scan-huge", "#!/bin/sh\n[ \"$1\" = --fields ] || exit 9\n"
                             "cat '%s'; yes '%s' | head -c %d\n" % (big, pad.rstrip("\n").replace("\t", "	"), 64 * 1024 * 1024))
        os.chmod(child_huge, stat.S_IRWXU)
        r = describe(CASES["lv2-compressor"], extra=["--child", child_huge])
        check(r.returncode == 3 and "past" in r.stderr and not r.stdout,
              "a dump past the most the runner keeps: exit 3, said, no descriptor (%d: %s)" % (r.returncode, r.stderr.strip()))
        # plugin-hostd#414: describe hands the child the uri with its file name decoded once
        spaced = scratch(tmp, "omx-clap-scan-spaced", "#!/bin/sh\n[ \"$1\" = --fields ] || exit 9\n"
                         "case $2 in 'clap:/x/Surge XT.clap#urn:example:compressor') cat '%s' ;; *) echo \"got $2\" >&2; exit 1 ;; esac\n"
                         % os.path.join(FIELDS, "lv2-compressor.tsv"))
        os.chmod(spaced, stat.S_IRWXU)
        r = describe("clap:/x/Surge%20XT.clap#urn:example:compressor", extra=["--child", spaced, "--log", os.path.join(tmp, "spaced.log")])
        check(r.returncode != 3,
              "describe: the child gets clap:/x/Surge XT.clap#<id>, decoded (%d: %s; child said %s)"
              % (r.returncode, r.stderr.strip(), open(os.path.join(tmp, "spaced.log")).read().strip()
                 if os.path.exists(os.path.join(tmp, "spaced.log")) else ""))
    if failed:
        print("describe: %d failed" % failed)
        sys.exit(1)
    print("describe: ok")


if __name__ == "__main__":
    main()
