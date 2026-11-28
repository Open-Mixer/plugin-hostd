# SPDX-License-Identifier: GPL-3.0-or-later
# The probe output (protocol/probe-output.schema.json, generated from <plugin-hostd-protocol/surface.h>) against its four
# fixtures, and against broken copies of the first and of the instrument's: a guard that refuses nothing is decoration, so each
# copy must be refused, and at the path the schema names.
#   probe_schema.py [tree]   tree holds the schema (default: this checkout); the fixtures are always this checkout's
import copy, json, os, sys

try:
    import jsonschema
except ImportError:
    sys.exit("the probe schema test needs python3-jsonschema (dnf install python3-jsonschema, apt install python3-jsonschema)")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TREE = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ROOT
FIXTURES = os.path.join(ROOT, "tests", "fixtures", "probe")
SCHEMA = json.load(open(os.path.join(TREE, "protocol", "probe-output.schema.json")))
failed = 0


def check(cond, what):
    global failed
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failed += 1


def fixture(name):
    return json.load(open(os.path.join(FIXTURES, name + ".json")))


def errors(document):
    validator = jsonschema.Draft202012Validator(SCHEMA)
    return [("/" + "/".join(str(p) for p in e.absolute_path), e.validator) for e in validator.iter_errors(document)]


try:
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    check(True, "the schema is a valid draft 2020-12 schema")
except jsonschema.SchemaError as e:
    check(False, "the schema is a valid draft 2020-12 schema: %s" % e.message)

for name in ("success-msi", "plugin-crash", "memory-limit-refused", "instrument-notes"):
    found = errors(fixture(name))
    check(not found, "%s validates%s" % (name, "" if not found else ": " + str(found[:3])))


def drop(path, key):
    def go(d):
        for p in path:
            d = d[p]
        del d[key]
    return go


def put(path, key, value):
    def go(d):
        for p in path:
            d = d[p]
        d[key] = value
    return go


# (what is broken in a copy of the success document, the path the schema must refuse it at, the keyword that refuses[,
# the fixture broken when it is not the success document])
BROKEN = [
    ("a verdict block added", "/", "not", put([], "verdict", {"class": "in-process"})),
    ("binary.sha256 removed", "/binary", "required", drop(["binary"], "sha256")),
    ("a step outcome that is no code", "/steps/0/outcome", "enum", put(["steps", 0], "outcome", "probe.exploded")),
    ("a format version of another major", "/formatVersion", "pattern", put([], "formatVersion", "3.0")),
    # format 2.0 (plugin-hostd#269): the cost unit is omx-contract's RESOURCE_UNITS id; a 1.x document is not read
    ("a format version of the old major 1", "/formatVersion", "pattern", put([], "formatVersion", "1.4")),
    ("a cost unit spelled ns-per-sample, the 1.x word", "/grid/0/cost/unit", "const",
     put(["grid", 0, "cost"], "unit", "ns-per-sample")),
    ("a cost percentile of 50", "/grid/0/cost/percentile/p", "exclusiveMinimum", None),
    ("an instrument timed holding no note", "/grid/0/cost/voices/held", "minimum",
     put(["grid", 0, "cost", "voices"], "held", 0), "instrument-notes"),
    ("a voice-curve entry with no percentile", "/grid/0/cost/voiceCurve/0", "required",
     put(["grid", 0, "cost"], "voiceCurve", [{"held": 8, "median": 1.5}]), "instrument-notes"),
    ("a voice-curve entry holding no note", "/grid/0/cost/voiceCurve/0/held", "minimum",
     put(["grid", 0, "cost"], "voiceCurve", [{"held": 0, "median": 1.5, "percentile": {"p": 95, "value": 2}}]), "instrument-notes"),
    ("held notes with a basis that is none of the format's", "/grid/1/cost/voices/basis", "enum",
     put(["grid", 1, "cost", "voices"], "basis", "guess"), "instrument-notes"),
    ("held notes that do not say why that many", "/grid/1/cost/voices", "required",
     drop(["grid", 1, "cost", "voices"], "basis"), "instrument-notes"),
    ("a latency taken by a method the format has no name for", "/grid/0/latency/method", "enum",
     put(["grid", 0, "latency"], "method", "note-guess"), "instrument-notes"),
    ("whether the note was heard written as a word", "/grid/2/latency/heard", "type",
     put(["grid", 2, "latency"], "heard", "no"), "instrument-notes"),
    # real time (#225): the class is the kernel's word, and the offer says the class the plugin was measured in
    ("fifo claimed while the kernel reported the child SCHED_OTHER", "/run/realtime/observed/policy", "const",
     put(["run", "realtime", "observed"], "policy", "other")),
    ("fifo claimed with no word from the kernel", "/run/realtime", "required", drop(["run", "realtime"], "observed")),
    ("fifo claimed at priority 0", "/run/realtime/priority", "minimum", put(["run", "realtime"], "priority", 0)),
    ("fifo claimed with no grant", "/run/realtime/grantedBy", "not", put(["run", "realtime"], "grantedBy", "none")),
    ("a grant that is none of the format's", "/run/realtime/grantedBy", "enum", put(["run", "realtime"], "grantedBy", "sudo")),
    ("a measurement in fifo offered as none", "/offer/realtime", "const", put(["offer"], "realtime", "none")),
    ("a measurement without real time that does not say why", "/run/realtime", "required",
     drop(["run", "realtime"], "reason"), "instrument-notes"),
    ("a measurement without real time that claims a priority", "/run/realtime/priority", "const",
     put(["run", "realtime"], "priority", 50), "instrument-notes"),
    ("a measurement without real time offered as fifo", "/offer/realtime", "const", put(["offer"], "realtime", "fifo"),
     "instrument-notes"),
    ("a memory not locked that does not say why", "/run/memoryLock", "required", drop(["run", "memoryLock"], "reason"),
     "instrument-notes"),
]


def percentile_50(d):
    d["grid"][0]["cost"]["percentile"]["p"] = 50


# an unbounded RLIMIT_MEMLOCK is written null, and validates
unlimited = copy.deepcopy(fixture("success-msi"))
unlimited["run"]["memoryLock"]["limitBytes"] = None
check(not errors(unlimited), "a lock under an unlimited RLIMIT_MEMLOCK (limitBytes null) validates: %s" % errors(unlimited)[:3])



def unit_words(node):
    """every word the schema allows under a key named unit (its const and its enum)"""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "unit" and isinstance(v, dict):
                yield from ([v["const"]] if "const" in v else []) + list(v.get("enum", []))
            yield from unit_words(v)
    elif isinstance(node, list):
        for v in node:
            yield from unit_words(v)


# a unit word has no "-" and no "/" (owner order 2026-11-24, omx-contract docs/units.md); the guard proves it sees one
def bad_units(schema):
    return [w for w in unit_words(schema) if "-" in w or "/" in w]


words = list(unit_words(SCHEMA))
check("nsPerSample" in words and not bad_units(SCHEMA), "no unit word of the schema has '-' or '/': %s" % bad_units(SCHEMA))
spoiled = copy.deepcopy(SCHEMA)
spoiled["$defs" if "$defs" in spoiled else "properties"]["unitProbe"] = {"unit": {"const": "ns-per-sample"}}
check(bad_units(spoiled) == ["ns-per-sample"], "the unit guard sees a '-' in a unit word: %s" % bad_units(spoiled))

for what, path, keyword, mutate, *broken in BROKEN:
    d = copy.deepcopy(fixture(broken[0] if broken else "success-msi"))
    (mutate or percentile_50)(d)
    found = errors(d)
    check((path, keyword) in found,
          "refused: %s, at %s by %s%s" % (what, path, keyword, "" if (path, keyword) in found else " (got %s)" % found[:3]))

sys.exit(1 if failed else 0)
