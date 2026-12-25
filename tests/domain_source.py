# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# Where the tests find a domain this checkout does not own (qualification and machine, plugin-qualification-contract's):
# the document <contractdir>/<domain>/<domain>.json in the first directory of $OMX_CONTRACT_PATH (a ':' list) that holds
# it, else in the installed contract directory (pkg-config omx-contract). A test that changes a word writes a scratch copy
# with fixture() and points the loader at it; the source is never edited.
import json
import os
import shutil
import subprocess

PKG_CONFIG = os.environ.get("PKG_CONFIG", "pkg-config")


def search_path():
    listed = [d for d in os.environ.get("OMX_CONTRACT_PATH", "").split(":") if d]
    installed = subprocess.run([PKG_CONFIG, "--variable=contractdir", "omx-contract"], capture_output=True, text=True).stdout.strip()
    return listed + ([installed] if installed else [])


def source_dir(domain):
    """the contract directory that holds the domain"""
    for d in search_path():
        if os.path.exists(os.path.join(d, domain, domain + ".json")):
            return d
    raise SystemExit("the domain %s is in none of %s: install plugin-qualification-contract, or put a contract directory "
                     "holding it in OMX_CONTRACT_PATH" % (domain, search_path()))


def document(domain):
    with open(os.path.join(source_dir(domain), domain, domain + ".json")) as f:
        return json.load(f)


def fixture(root, domain, edit=None, name="fixture", text=None):
    """a scratch contract directory root/<name> holding the domain, its catalogs, and edit(document) applied, or text
    written in place of the document; its path"""
    out = os.path.join(root, name)
    shutil.copytree(os.path.join(source_dir(domain), domain), os.path.join(out, domain))
    doc = document(domain)
    if edit:
        edit(doc)
    with open(os.path.join(out, domain, domain + ".json"), "w") as f:
        f.write(json.dumps(doc, indent=2) if text is None else text)
    return out


def words(domain, item):
    return [e["const"] for e in document(domain)["components"]["schemas"][item]["oneOf"]]


def rename_word(item, old, new):
    def edit(doc):
        for e in doc["components"]["schemas"][item]["oneOf"]:
            if e["const"] == old:
                e["const"] = new
                return
        raise SystemExit("%s has no word %s" % (item, old))
    return edit
