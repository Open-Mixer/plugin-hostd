# SPDX-License-Identifier: GPL-3.0-or-later
# Where the declared protocol is read from. It is plugin-hostd-protocol's (0.3.0 or later, before 0.4), never this tree's: the
# headers through pkg-config's Cflags of plugin-hostd-protocol, the JSON documents through its variables, and the
# daemon's verbs from the domain plugin-hostd-protocol of omx-contract's contract directory (plugin-hostd-protocol#26). Without an installed
# plugin-hostd-protocol, a checkout of it at PROTOCOL_DIR (default ../plugin-hostd-protocol) stands in, as the Makefile
# does. A tree's own include/plugin-hostd-protocol/ comes first, so a scratch tree that holds a changed copy of the headers
# (tests/sabotage.py, tests/perturbation.py) is read before the installed ones, as the compiler reads them.
import json
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROTOCOL_DIR = os.path.abspath(os.environ.get("PROTOCOL_DIR", os.path.join(ROOT, "..", "plugin-hostd-protocol")))
PACKAGE = "plugin-hostd-protocol"
PKG_CONFIG = os.environ.get("PKG_CONFIG", "pkg-config")

# the files of the checkout that stand in for each pkg-config variable
CHECKOUT = {
    "protocoljson": "protocol/plugin-hostd.json",
    "modhostjson": "protocol/mod-host.json",
    "protocolschema": "protocol/plugin-hostd.schema.json",
    "table": "protocol/plugin-hostd-protocol.json",
    "grammar": "grammar/plugin-hostd-protocol.abnf",
    "protocoldoc": "doc/protocol.md",
    "protocolgen": "tools/protocol-gen.c",
}


def _pkg(*args):
    p = subprocess.run([PKG_CONFIG] + list(args) + [PACKAGE], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None


def installed():
    return _pkg("--exists") is not None


def variable(name):
    """the installed file a variable of plugin-hostd-protocol.pc names, or the checkout's"""
    if installed():
        v = _pkg("--variable=" + name)
        if v:
            return v
    return os.path.join(PROTOCOL_DIR, CHECKOUT[name])


def include_dir():
    """the include root that holds plugin-hostd-protocol/surface.h and mod_host.h, as the compiler finds them: the
    package's includedir, which pkg-config prints whatever it is (its Cflags drop a system directory such as
    /usr/include, where the headers are since the naming standard), then any -I of its Cflags"""
    if installed():
        roots = [_pkg("--variable=includedir")] + [f[2:] for f in (_pkg("--cflags-only-I") or "").split()]
        for root in roots:
            if root and os.path.exists(os.path.join(root, "plugin-hostd-protocol", "surface.h")):
                return root
    return os.path.join(PROTOCOL_DIR, "include")


def header(name, tree=ROOT):
    """plugin-hostd-protocol/<name>: the tree's own copy when it holds one, else the library's"""
    own = os.path.join(tree, "include", "plugin-hostd-protocol", name)
    return own if os.path.exists(own) else os.path.join(include_dir(), "plugin-hostd-protocol", name)


def read_header(name, tree=ROOT):
    with open(header(name, tree)) as f:
        return f.read()


def headers():
    """the library's plugin-hostd-protocol/ headers: {name: path}"""
    d = os.path.join(include_dir(), "plugin-hostd-protocol")
    return {f: os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".h")}


def contract_dirs():
    dirs = [d for d in os.environ.get("OMX_CONTRACT_PATH", "").split(":") if d]
    p = subprocess.run([PKG_CONFIG, "--variable=contractdir", "omx-contract"], capture_output=True, text=True)
    if p.returncode == 0 and p.stdout.strip():
        dirs.append(p.stdout.strip())
    return dirs


DOMAIN = "plugin-hostd-protocol"


def domain_json():
    """the document of the domain plugin-hostd-protocol, the words of the protocol: PLUGIN_HOSTD_DOMAIN, else the first contract
    directory that holds it, else the checkout's contract.d/plugin-hostd-protocol"""
    if os.environ.get("PLUGIN_HOSTD_DOMAIN"):
        return os.environ["PLUGIN_HOSTD_DOMAIN"]
    for d in contract_dirs():
        f = os.path.join(d, DOMAIN, DOMAIN + ".json")
        if os.path.exists(f):
            return f
    return os.path.join(PROTOCOL_DIR, "contract.d", DOMAIN, DOMAIN + ".json")


# the data form of a domain's items, rebuilt by omx-contract's own reader (domainDataFiles of the installed command's
# lib/domain.mjs, the rebuild render --with-domain runs): the file of each x-file, as the package's own table would be
REBUILD = """
import { readFileSync } from 'node:fs';
const [clidir, name, path] = process.argv.slice(1);
const { domainDataFiles } = await import('file://' + clidir + '/lib/domain.mjs');
process.stdout.write(JSON.stringify(domainDataFiles(name, JSON.parse(readFileSync(path, 'utf8')))));
"""


def rebuild(name, path):
    """the data files omx-contract's reader rebuilds from the domain <name> at <path>: {x-file: text}; the reader's
    refusal is raised with its words"""
    clidir = subprocess.run([PKG_CONFIG, "--variable=clidir", "omx-contract"], capture_output=True, text=True).stdout.strip() \
        or "/usr/lib/omx-contract"
    r = subprocess.run(["node", "--input-type=module", "-e", REBUILD, clidir, name, path], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("omx-contract's reader refuses the domain %s at %s: %s" % (name, path, r.stderr.strip()[-300:]))
    return json.loads(r.stdout)


def verbs():
    """the daemon's verbs, reply codes and extensions in their data form (kind, since, doc, then codes, verbs or words;
    "requires"), as omx-contract rebuilds them from the domain plugin-hostd-protocol"""
    return json.loads(rebuild(DOMAIN, domain_json())["verbs.json"])


def overlay(tree):
    """copy the library's plugin-hostd-protocol/ headers into tree/include/plugin-hostd-protocol/, where -Iinclude finds them
    before the installed ones"""
    dest = os.path.join(tree, "include", "plugin-hostd-protocol")
    os.makedirs(dest, exist_ok=True)
    for name, path in headers().items():
        with open(path) as src, open(os.path.join(dest, name), "w") as out:
            out.write(src.read())
    return dest


def render_overlay(tree, domain):
    """the words of a changed copy of the domain plugin-hostd-protocol (domain, a file under a contract.d/plugin-hostd-protocol of its own)
    rendered as omx-contract renders them for plugin-hostd-protocol, into the overlay of tree (overlay() first): the
    headers the daemon is then built against"""
    import shutil
    import tempfile
    work = tempfile.mkdtemp(prefix="plugin-hostd-render.")
    try:
        # the installed contract directories as they are, but for the domain, which the copy replaces: the render reads the
        # domain at --with-domain and not the directory of that name
        others = os.path.join(work, "others")
        os.makedirs(others)
        for d in contract_dirs():
            for entry in sorted(os.listdir(d)) if os.path.isdir(d) else []:
                # a package's directory with no manifest and no document is this checkout's contract.d/plugin-hostd/ (its
                # nested domains alone): no package to the render, which reads the installed one
                if not os.path.exists(os.path.join(d, entry, "MANIFEST.json")) and \
                        not os.path.exists(os.path.join(d, entry, entry + ".json")):
                    continue
                if not os.path.exists(os.path.join(others, entry)):
                    os.symlink(os.path.join(d, entry), os.path.join(others, entry))
        env = dict(os.environ, OMX_CONTRACT_PATH=others)
        # and the domains it requires that the protocol owns too (host, hosting-verb: the words of both hosts, ruling R5),
        # as installed: the protocol renders its header from them together
        with open(domain) as f:
            requires = json.load(f).get("info", {}).get("x-requires") or []
        beside = []
        for name in requires:
            path = os.path.join(others, name, name + ".json")
            if os.path.isfile(path):
                with open(path) as f:
                    if json.load(f).get("info", {}).get("x-owner") == PACKAGE:
                        beside += ["--with-domain", os.path.join(others, name)]
        subprocess.run([os.environ.get("OMX_CONTRACT", "omx-contract"), "render", "--target", "c", "--package", PACKAGE,
                        "--installed", "--with-domain", os.path.dirname(domain)] + beside +
                       ["--out", os.path.join(tree, "include")],
                       env=env, check=True, stderr=subprocess.PIPE, text=True, stdout=subprocess.DEVNULL)
    finally:
        shutil.rmtree(work, ignore_errors=True)
