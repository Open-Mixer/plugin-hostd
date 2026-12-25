# SPDX-License-Identifier: GPL-3.0-or-later
# What plugin-hostd shares with omx-contract and omx-dsp is read from them, never typed again here: the probe runner's
# default rates are omx-dsp's ORACLE_FLOOR_RATES, the parameter scales of the protocol are PARAM_SCALES of the domain param, the same words in
# the same order, and the probe output's shared enums are the words of the contract (the qualification domain, plugin-qualify's, read through the loader). Checked twice: against the installed contract (its data and its C header), and against a scratch
# copy of the header with the values changed, where the runner must follow and the generator must refuse to build.
# The JSON of the protocol is written by plugin-hostd-protocol's generator (its installed source, protocolgen), built here
# against the scratch copies; the probe schema by this tree's tools/protocol-gen.c.
# Usage: contract_derived.py (run from the tree; CC, PKG_CONFIG and PROBE from the environment, or their defaults).
import json, os, re, shutil, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import declared as declared_protocol
import qualification_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# the generator of the protocol's JSON, plugin-hostd-protocol's, and this tree's, which writes the probe schema
JSON_GEN = declared_protocol.variable("protocolgen")
OWN_GEN = os.path.join(ROOT, "tools", "protocol-gen.c")
CC = os.environ.get("CC", "cc")
PKG_CONFIG = os.environ.get("PKG_CONFIG", "pkg-config")
# cJSON's flags are the Makefile's (CJSON_CFLAGS, CJSON_LIBS); run by hand, pkg-config libcjson says the same
CJSON_CFLAGS = os.environ["CJSON_CFLAGS"] if "CJSON_CFLAGS" in os.environ else \
    subprocess.run([PKG_CONFIG, "--cflags", "libcjson"], capture_output=True, text=True, check=True).stdout
CJSON_LIBS = os.environ["CJSON_LIBS"] if "CJSON_LIBS" in os.environ else \
    subprocess.run([PKG_CONFIG, "--libs", "libcjson"], capture_output=True, text=True, check=True).stdout
# the machine domain's loader (omx-contract-domain): the Makefile's DOMAIN_CFLAGS and DOMAIN_LIBS, else pkg-config's
DOMAIN_CFLAGS = (os.environ["DOMAIN_CFLAGS"] if "DOMAIN_CFLAGS" in os.environ else
                 subprocess.run([PKG_CONFIG, "--cflags", "omx-contract-domain"], capture_output=True, text=True, check=True).stdout).split()
DOMAIN_LIBS = (os.environ["DOMAIN_LIBS"] if "DOMAIN_LIBS" in os.environ else
               subprocess.run([PKG_CONFIG, "--libs", "omx-contract-domain"], capture_output=True, text=True, check=True).stdout).split()
# the CLIs read the contract's domains from OMX_CONTRACT_PATH: this checkout's own first, then the installed ones
MACHINE_ENV = dict(os.environ, OMX_CONTRACT_PATH=":".join(
    [os.path.join(ROOT, "contract.d")] + [d for d in os.environ.get("OMX_CONTRACT_PATH", "").split(":") if d] +
    [subprocess.run([PKG_CONFIG, "--variable=contractdir", "omx-contract"], capture_output=True, text=True).stdout.strip()]))
PROBE = os.path.abspath(os.environ.get("PROBE", os.path.join(ROOT, "plugin-hostd-probe")))
failures = 0


def check(cond, what):
    global failures
    if not cond:
        failures += 1
        print("FAIL contract: " + what)


def pkg(*args):
    return subprocess.run([PKG_CONFIG] + list(args) + ["omx-contract"], capture_output=True, text=True, check=True).stdout.strip()


def contract_data(name):
    """an item of omx-contract's own data, as the installed package lays it out (contract.d/omx-contract)"""
    root = os.path.join(pkg("--variable=contractdir"), "omx-contract")
    for f in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        if f.endswith(".json") and f != "MANIFEST.json":
            with open(os.path.join(root, f)) as fh:
                data = json.load(fh)
            if name in data:
                return data[name]
    raise SystemExit("omx-contract declares no %s" % name)


# the parameter scales are omx-contract's domain param (item PARAM_SCALES), read where a reader reads a domain: the
# directories of PARAM_CONTRACT_PATH (the test entry, a ':' list; the Makefile names tests/fixtures/contract.d, the
# interface of the domain until omx-contract 3.21.0 installs it), then the installed contract directory
GOLDEN_SCALES = ["linear", "log", "stepped"]  # omx-contract's PARAM_SCALES at 8155b8d, as protocol.h spells them


def param_scales(dirs=None):
    """the words of PARAM_SCALES, in order, from the first directory that holds the domain param"""
    if dirs is None:
        dirs = [d for d in os.environ.get("PARAM_CONTRACT_PATH", "").split(":") if d] + [pkg("--variable=contractdir")]
    for d in dirs:
        path = os.path.join(d, "param", "param.json")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
            item = doc["components"]["schemas"].get("PARAM_SCALES")
            if item is None:
                raise SystemExit("the domain param of %s holds no PARAM_SCALES" % d)
            return [w["const"] for w in item["oneOf"]]
    raise SystemExit("no directory of %s holds the domain param" % dirs)


# the default rates of a run are omx-dsp's ORACLE_FLOOR_RATES (the sorting pass, V25: the oracle rates left omx-contract),
# read from omx-dsp's package of the contract directory and, in C, from its rendered omx-dsp/definitions.h
GOLDEN_FLOOR = "44100,48000,96000,192000"  # omx-dsp's ORACLE_FLOOR_RATES


def dsp_data(name):
    """an item of omx-dsp's package of the contract directory (contract.d/omx-dsp/**.json)"""
    root = os.path.join(pkg("--variable=contractdir"), "omx-dsp")
    for dirpath, _dirs, files in sorted(os.walk(root)):
        for f in sorted(files):
            if f.endswith(".json") and f != "MANIFEST.json":
                with open(os.path.join(dirpath, f)) as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and name in data:
                    return data[name]
    raise SystemExit("omx-dsp declares no %s" % name)


def dsp_header():
    out = subprocess.run([PKG_CONFIG, "--cflags-only-I", "omx-dsp"], capture_output=True, text=True).stdout.split()
    for flag in out + ["-I/usr/include"]:
        path = os.path.join(flag[2:], "omx-dsp", "definitions.h")
        if flag.startswith("-I") and os.path.exists(path):
            return path
    raise SystemExit("omx-dsp's rendered omx-dsp/definitions.h is not installed (omx-dsp-devel)")


def header(name="numbers.h"):
    for flag in pkg("--cflags").split() + ["-I/usr/include"]:
        if flag.startswith("-I"):
            path = os.path.join(flag[2:], "omx-contract", name)
            if os.path.exists(path):
                return path
    raise SystemExit("omx-contract's C header %s is not installed" % name)


def child_rates(probe, tmp):
    """the --rates the runner hands its child when it is given none"""
    seen = os.path.join(tmp, "argv")
    child = os.path.join(tmp, "child.sh")
    with open(child, "w") as f:
        f.write('#!/bin/sh\nprintf "%%s\\n" "$@" > %s\n' % seen)
    os.chmod(child, 0o755)
    plugin = os.path.join(tmp, "x.clap")
    open(plugin, "w").close()
    subprocess.run([probe, "run", "--child", child, "--wall-s", "5", "--out", os.path.join(tmp, "doc.json"), plugin],
                   capture_output=True, text=True, timeout=60, env=MACHINE_ENV)
    args = open(seen).read().split("\n") if os.path.exists(seen) else []
    return args[args.index("--rates") + 1] if "--rates" in args else None


def help_rates(probe):
    p = subprocess.run([probe], capture_output=True, text=True, timeout=10)
    m = re.search(r"--rates R,R,\.\.\.\s+sample rates \(default ([0-9,]+)\)", p.stderr)
    return m.group(1) if m else None


# the probe runner's sources, as the Makefile's PROBE_SRC names them
PROBE_SRC = re.search(r"^PROBE_SRC = (.*)$", open(os.path.join(ROOT, "Makefile")).read(), re.M).group(1).split()


# <plugin-db/pin.h>: what every build that includes it asks of plugin-db.pc
PIN_CFLAGS = subprocess.run([PKG_CONFIG, "--cflags", "plugin-db"], capture_output=True, text=True, check=True).stdout.split()
PIN_LIBS = subprocess.run([PKG_CONFIG, "--libs", "plugin-db"], capture_output=True, text=True, check=True).stdout.split()
# the C loader of the contract's domains (libomx-contract-domain): the probe and the schema generator read the qualification domain through it
DOMAIN_CFLAGS = subprocess.run([PKG_CONFIG, "--cflags", "omx-contract-domain"], capture_output=True, text=True, check=True).stdout.split()
DOMAIN_LIBS = subprocess.run([PKG_CONFIG, "--libs", "omx-contract-domain"], capture_output=True, text=True, check=True).stdout.split()


def build_probe(include_first, out):
    cmd = [CC, "-I" + include_first, "-I" + os.path.join(ROOT, "include"), "-I" + declared_protocol.include_dir()] + \
          pkg("--cflags").split() + subprocess.run([PKG_CONFIG, "--cflags-only-I", "omx-dsp"], capture_output=True, text=True).stdout.split() + PIN_CFLAGS + CJSON_CFLAGS.split() + DOMAIN_CFLAGS + ["-I" + os.path.join(ROOT, "src"), "-O2", "-std=gnu99", "-D_GNU_SOURCE",
                                     "-DPROBE_VERSION=\"0\"", "-o", out] + \
          [os.path.join(ROOT, f) for f in PROBE_SRC] + PIN_LIBS + ["-lm"] + DOMAIN_LIBS + CJSON_LIBS.split()
    return subprocess.run(cmd, capture_output=True, text=True)


def build_gen(include_first, out, source=JSON_GEN):
    # this tree's generator reads the machine domain through src/domain_words.c
    own = source == OWN_GEN
    cmd = [CC, "-I" + include_first, "-I" + os.path.join(ROOT, "include"), "-I" + declared_protocol.include_dir()] + \
          (["-I" + os.path.join(ROOT, "src")] if own else []) + pkg("--cflags").split() + PIN_CFLAGS + DOMAIN_CFLAGS + \
          ["-std=gnu99", "-o", out, source] + \
          ([os.path.join(ROOT, "src", f) for f in ("domain_words.c", "qualification_words.c")] if own else []) + PIN_LIBS + DOMAIN_LIBS
    return subprocess.run(cmd, capture_output=True, text=True)


def gen_json(gen):
    p = subprocess.run([gen, "json"], capture_output=True, text=True, timeout=30)
    return p.returncode, p.stdout, p.stderr


def gen_methods(gen, contract_path):
    """the latency methods of the probe schema the generator writes from this tree's template, the qualification domain
    read from contract_path (OMX_CONTRACT_PATH, the generator's test entry, first: this tree's contract.d holds the domain too); the installed contract directory follows, for
    the domains the template takes from their owners (plugin-db's address formats)"""
    p = subprocess.run([gen, "probe-schema", os.path.join(ROOT, "protocol", "probe-output.schema.in")], capture_output=True,
                       text=True, timeout=30, env=dict(os.environ, OMX_CONTRACT_PATH=":".join(
                           [contract_path, os.path.join(ROOT, "contract.d")] + qualification_source.search_path())))
    if p.returncode != 0:
        return None
    return json.loads(p.stdout)["$defs"]["point"]["properties"]["latency"]["properties"]["method"]["enum"]


def moved_include(scratch, whole=False, move=True):
    """a scratch include directory whose omx-dsp ORACLE_FLOOR_RATES are other rates (32000, 88200), searched before the
    installed headers; whole: with every installed omx-contract/*.h beside it, the layout `make perturb-contract` reads;
    move False: the installed definitions as they are (that layout's control)"""
    os.makedirs(os.path.join(scratch, "omx-contract"), exist_ok=True)
    os.makedirs(os.path.join(scratch, "omx-dsp"), exist_ok=True)
    if whole:
        inc = os.path.dirname(header())
        for f in sorted(os.listdir(inc)):
            if f.endswith(".h"):
                shutil.copy(os.path.join(inc, f), os.path.join(scratch, "omx-contract", f))
    dtext = open(dsp_header()).read()
    if not move:
        with open(os.path.join(scratch, "omx-dsp", "definitions.h"), "w") as f:
            f.write(dtext)
        return
    moved = re.sub(r"(#define OMX_ORACLE_FLOOR_RATES_INIT )\{[^}]*\}", r"\1{ 32000, 88200 }", dtext)
    check(moved != dtext, "positive control: the scratch omx-dsp header's floor was changed")
    with open(os.path.join(scratch, "omx-dsp", "definitions.h"), "w") as f:
        f.write(moved.replace("#define OMX_ORACLE_FLOOR_RATES_COUNT 4u", "#define OMX_ORACLE_FLOOR_RATES_COUNT 2u"))


def declared_list(path, name):
    """the values of `#define <name>_INIT { ... }` in the header at path, as the comma list the probe spells"""
    m = re.search(r"^#define %s_INIT \{([^}]*)\}" % name, open(path).read(), re.M)
    if m is None:
        raise SystemExit("%s defines no %s_INIT" % (path, name))
    return ",".join(v.strip() for v in m.group(1).split(",") if v.strip())


def follows(inc, gen):
    """make perturb-contract: the probe and the generator built with inc before the installed headers carry inc's
    ORACLE_FLOOR_RATES and STANDARD_QUANTA, the two values of omx-dsp this tree reads, and nothing else.
    PRE: inc holds omx-dsp/definitions.h; gen is an executable file.
    POST: 0 when every check held, else 1."""
    assert os.path.isfile(os.path.join(inc, "omx-dsp", "definitions.h")), "PRE: %s holds no omx-dsp/definitions.h" % inc
    assert os.access(gen, os.X_OK), "PRE: %s is no executable" % gen
    floor = declared_list(os.path.join(inc, "omx-dsp", "definitions.h"), "OMX_ORACLE_FLOOR_RATES")
    quanta = declared_list(os.path.join(inc, "omx-dsp", "definitions.h"), "OMX_STANDARD_QUANTA")
    moved = [n for n, h, v in (("ORACLE_FLOOR_RATES", dsp_header(), floor), ("STANDARD_QUANTA", dsp_header(), quanta))
             if declared_list(h, "OMX_" + n) != v]
    print("perturb-contract: %s moved: %s" % (inc, ", ".join(moved) if moved else
          "none of the values this tree reads (ORACLE_FLOOR_RATES, STANDARD_QUANTA): nothing here can go red"))
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-perturb.")
    try:
        check(help_rates(PROBE) == floor, "the probe's usage names the declared floor %s: %s" % (floor, help_rates(PROBE)))
        check(child_rates(PROBE, tmp) == floor, "the runner's child gets the declared floor %s: %s" % (floor, child_rates(PROBE, tmp)))
        p = subprocess.run([gen, "probe-protocol", os.path.join(ROOT, "protocol", "probe-protocol.json.in")],
                           capture_output=True, text=True, timeout=30)
        check(p.returncode == 0, "the generator writes the probe protocol: rc %d %s" % (p.returncode, p.stderr[-200:]))
        if p.returncode == 0:
            doc = json.loads(p.stdout)
            grid = doc["grid"]
            check(",".join(map(str, grid["rates"])) == floor, "the probe protocol's rates are the declared floor %s: %s" % (floor, grid["rates"]))
            check(",".join(map(str, grid["quanta"])) == quanta, "the probe protocol's quanta are the declared %s: %s" % (quanta, grid["quanta"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("perturb-contract: %s" % ("FAILED (%d)" % failures if failures else "ok"))
    code = 1 if failures else 0
    assert (code == 0) == (failures == 0), "POST: exit %d with %d failures" % (code, failures)
    return code


def main():
    floor = ",".join(str(r) for r in dsp_data("ORACLE_FLOOR_RATES")["values"])
    check(floor == GOLDEN_FLOOR, "(a) omx-dsp's ORACLE_FLOOR_RATES are the golden %s: %s" % (GOLDEN_FLOOR, floor))
    scales = param_scales()
    check(scales == GOLDEN_SCALES, "(a) the domain param's PARAM_SCALES are the golden %s: %s" % (GOLDEN_SCALES, scales))
    with open(declared_protocol.variable("protocoljson")) as f:
        declared = [s["name"] for s in json.load(f)["param_scales"]]
    check(declared == scales, "the protocol's parameter scales %s are omx-contract's PARAM_SCALES %s" % (declared, scales))
    # (c) a scratch domain param without log: the read gives two words, and the protocol's scales are no longer the domain's
    sab = tempfile.mkdtemp(prefix="plugin-hostd-param.")
    try:
        src = next(os.path.join(d, "param", "param.json") for d in
                   [d for d in os.environ.get("PARAM_CONTRACT_PATH", "").split(":") if d] + [pkg("--variable=contractdir")]
                   if os.path.isfile(os.path.join(d, "param", "param.json")))
        with open(src, encoding="utf-8") as f:
            doc = json.load(f)
        doc["components"]["schemas"]["PARAM_SCALES"]["oneOf"] = [w for w in doc["components"]["schemas"]["PARAM_SCALES"]["oneOf"] if w["const"] != "log"]
        os.makedirs(os.path.join(sab, "param"))
        with open(os.path.join(sab, "param", "param.json"), "w") as f:
            json.dump(doc, f)
        short = param_scales([sab])
        check(short == ["linear", "stepped"] and short != declared,
              "(c) a scratch domain param without log is what the read gives, and the protocol's scales differ from it: %s" % short)
    finally:
        shutil.rmtree(sab, ignore_errors=True)

    tmp = tempfile.mkdtemp(prefix="plugin-hostd-contract.")
    try:
        check(child_rates(PROBE, tmp) == floor, "the runner's child gets omx-dsp's ORACLE_FLOOR_RATES %s by default, "
              "not %s" % (floor, child_rates(PROBE, tmp)))
        check(help_rates(PROBE) == floor, "the runner's usage names the same default: %s" % help_rates(PROBE))

        # (c) a scratch omx-dsp header whose floor is other rates: the runner built against it follows, with no edit of its own
        scratch = os.path.join(tmp, "include")
        moved_include(scratch)
        text = open(header()).read()
        built = build_probe(scratch, os.path.join(tmp, "probe"))
        check(built.returncode == 0, "the runner builds against the scratch omx-dsp header: %s" % built.stderr[-400:])
        if built.returncode == 0:
            check(child_rates(os.path.join(tmp, "probe"), tmp) == "32000,88200",
                  "a moved floor moves the runner's default: %s" % child_rates(os.path.join(tmp, "probe"), tmp))

        # the generator builds against the contract as it is and writes its scales; it refuses a word of the
        # protocol's own that is not the contract's, and a contract whose scales are in another order
        built = build_gen(os.path.dirname(os.path.dirname(header())), os.path.join(tmp, "gen"))
        check(built.returncode == 0, "positive control: the generator builds against the contract: %s" % built.stderr[-400:])
        if built.returncode == 0:
            rc, out, err = gen_json(os.path.join(tmp, "gen"))
            check(rc == 0 and [x["name"] for x in json.loads(out)["param_scales"]] == scales,
                  "positive control: the generator writes the contract's scales: rc %d %s" % (rc, err[-200:]))
        # protocol.h is plugin-hostd-protocol's: a changed copy of its headers, read before the installed ones
        own = os.path.dirname(declared_protocol.overlay(os.path.join(tmp, "own")))
        proto = os.path.join(own, "plugin-hostd-protocol", "surface.h")
        ptext = open(proto).read()
        renamed = ptext.replace('X(LOG, "log", ', 'X(LOG, "logarithmic", ')
        check(renamed != ptext, "positive control: the scratch protocol.h's word was changed")
        with open(proto, "w") as f:
            f.write(renamed)
        # this tree's generator of its pages: plugin-hostd-protocol's generator of the JSON holds no scale word of its own any
        # more (PHD_PARAM_SCALES is written there from the domain param, M1), so only this tree's cross-check is left to refuse
        for source, mode in ((OWN_GEN, "regions"),):
            exe = os.path.join(tmp, "gen-renamed-" + mode)
            built = build_gen(own, exe, source)
            if built.returncode == 0:
                p = subprocess.run([exe, mode], capture_output=True, text=True, timeout=30)
                check(p.returncode != 0 and "PARAM_SCALES" in p.stderr and p.stdout == "",
                      "%s writes nothing for a scale word that is not the contract's: rc %d %r"
                      % (source, p.returncode, p.stderr[-200:]))
            else:
                check(0, "%s builds with a renamed word, to refuse it when it runs: %s" % (source, built.stderr[-300:]))
        swapped = text.replace("OMX_PARAM_SCALES_LOG = 1", "OMX_PARAM_SCALES_LOG = 2").replace(
            "OMX_PARAM_SCALES_STEPPED = 2", "OMX_PARAM_SCALES_STEPPED = 1")
        check(swapped != text, "positive control: the scratch header's scales were swapped")
        with open(os.path.join(scratch, "omx-contract", "numbers.h"), "w") as f:
            f.write(swapped)
        for source in (OWN_GEN,):
            built = build_gen(scratch, os.path.join(tmp, "gen-swapped"), source)
            check(built.returncode != 0 and "PARAM_SCALES" in built.stderr,
                  "%s refuses scales the contract orders otherwise: rc %d %s" % (source, built.returncode, built.stderr[-300:]))

        # a scratch qualification domain (plugin-qualify's document, read through the loader) whose latency methods have a
        # word more: the probe schema the generator writes has it too; a domain without the item is refused by name
        built = build_gen(os.path.dirname(os.path.dirname(header())), os.path.join(tmp, "gen-domain"), OWN_GEN)
        check(built.returncode == 0, "the schema generator builds against the loader: %s" % built.stderr[-400:])
        if built.returncode == 0:
            item = "QUALIFICATION_MEASUREMENT_LATENCY_METHODS"
            have = qualification_source.words(item)
            check(gen_methods(os.path.join(tmp, "gen-domain"), qualification_source.fixture(tmp, None, "as-installed")) == have,
                  "the probe schema's latency methods are the installed domain's %s" % have)

            def grow(doc):
                words = doc["components"]["schemas"][item]["oneOf"]
                # the loader holds a word's x-code to its index: the new word takes the next one
                words.append({"const": "x-onset", "title": "xOnset", "x-code": len(words), "x-text": "x"})
            grown = qualification_source.fixture(tmp, grow, "grown")
            methods = gen_methods(os.path.join(tmp, "gen-domain"), grown)
            check(methods is not None and methods[-1:] == ["x-onset"],
                  "a word the domain adds to the latency methods is in the probe schema: %s" % methods)

            def drop(doc):
                del doc["components"]["schemas"][item]
            bare = qualification_source.fixture(tmp, drop, "bare")
            p = subprocess.run([os.path.join(tmp, "gen-domain"), "probe-schema", os.path.join(ROOT, "protocol", "probe-output.schema.in")],
                               capture_output=True, text=True, timeout=30, env=dict(os.environ, OMX_CONTRACT_PATH=":".join([bare, os.path.join(ROOT, "contract.d")] + qualification_source.search_path())))  # the probe and plugin-db domains are the installed ones
            check(p.returncode != 0 and p.stdout == "" and item in p.stderr,
                  "the generator refuses a domain that lacks %s, by name: rc %d %r" % (item, p.returncode, p.stderr[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("contract: %s" % ("FAILED (%d)" % failures if failures else "ok"))
    return 1 if failures else 0


if __name__ == "__main__":
    # --follows <inc> <gen>: make perturb-contract's check; --moved-include / --unmoved-include <dir>: its self-test's
    # include directories
    if sys.argv[1:2] == ["--follows"] and len(sys.argv) == 4:
        sys.exit(follows(sys.argv[2], sys.argv[3]))
    if sys.argv[1:2] in (["--moved-include"], ["--unmoved-include"]) and len(sys.argv) == 3:
        moved_include(sys.argv[2], whole=True, move=sys.argv[1] == "--moved-include")
        sys.exit(1 if failures else 0)
    sys.exit(main())
