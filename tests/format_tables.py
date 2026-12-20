# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# The format tables, as the tests read them: omx-clap's domains omx-clap/clap and omx-clap/lv2 (owner ruling 2026-12-17:
# they were this tree's plugin-hostd/clap and plugin-hostd/lv2, and omx-clap-contract 0.42.0 owns them now), each holding
# one item of omx-contract's mapping-table kind, x-kind map (omx-contract#191): x-format the format, and a oneOf of one
# row per source field. They are read where omx-clap-contract installs them, <contractdir>/omx-clap/<format>/<format>.json
# (CONTRACTDIR, else pkg-config's contractdir of omx-contract), or from FORMAT_TABLES_DIR (a directory holding
# <format>/<format>.json, an omx-clap checkout's contract.d/omx-clap). rows() gives them in the data form
# docs/formats.md names them by ({ <source field>: { term, from, word, extension, dropped, doc } }), and an edit of that
# view (a row set or popped, a key of a row set or popped, a word's keys changed) is an edit of the map item.
import json
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ITEMS = {"clap": "OMX_CLAP_CLAP_MAP", "lv2": "OMX_CLAP_LV2_MAP"}


def domains():
    """The directory holding omx-clap's format tables, <format>/<format>.json.
    PRE: FORMAT_TABLES_DIR, CONTRACTDIR or pkg-config's omx-contract names a directory.
    POST: that directory, holding clap/clap.json and lv2/lv2.json; SystemExit naming omx-clap-contract when it does not."""
    d = os.environ.get("FORMAT_TABLES_DIR")
    if not d:
        cdir = os.environ.get("CONTRACTDIR") or subprocess.run(
            [os.environ.get("PKG_CONFIG", "pkg-config"), "--variable=contractdir", "omx-contract"],
            capture_output=True, text=True).stdout.strip()
        d = os.path.join(cdir, "omx-clap") if cdir else ""
    if not d or not all(os.path.isfile(os.path.join(d, f, f + ".json")) for f in ITEMS):
        raise SystemExit("format_tables: no format tables under %r: install omx-clap-contract 0.42.0 or later, or set "
                         "FORMAT_TABLES_DIR to an omx-clap checkout's contract.d/omx-clap" % d)
    return d


# a row's data-form key, and the map row's key it is (omx-contract's rebuild writes them in this order)
KEYS = (("term", "x-term"), ("from", "x-from"), ("word", "x-word"), ("extension", "x-extension"),
        ("dropped", "x-dropped"), ("doc", "description"))
X = dict(KEYS)


def path(fmt):
    """The domain document of a format's table."""
    return os.path.join(domains(), fmt, fmt + ".json")


def load(fmt):
    """The domain document of a format's table, parsed."""
    with open(path(fmt)) as f:
        return json.load(f)


def item(doc, fmt):
    """The item of the table: x-kind map, x-format the format, oneOf its rows."""
    return doc["components"]["schemas"][ITEMS[fmt]]


def map_row(field, row, code):
    """A data-form row as the map row of source field `field` at place `code`."""
    out = {"const": field, "title": field, "x-code": code}
    if "doc" in row:
        out["description"] = row["doc"]
    for k, x in KEYS:
        if k != "doc" and k in row:
            out[x] = row[k]
    return out


class Row(dict):
    """One row in the data form; its keys write through to the map row (a word is the map row's own x-word object)."""

    def __init__(self, m):
        super().__init__((k, m[x]) for k, x in KEYS if x in m)
        self._m = m

    def __setitem__(self, k, v):
        super().__setitem__(k, v)
        self._m[X[k]] = v

    def __delitem__(self, k):
        super().__delitem__(k)
        del self._m[X[k]]

    def pop(self, k, *default):
        if k in self:
            self._m.pop(X[k], None)
        return super().pop(k, *default)

    def update(self, *a, **kw):
        for k, v in dict(*a, **kw).items():
            self[k] = v


class Rows(dict):
    """The rows of a map item in the data form, { <source field>: Row }; setting or popping a row edits the oneOf."""

    def __init__(self, it):
        self._it = it
        super().__init__((m["const"], Row(m)) for m in it["oneOf"])

    def __setitem__(self, k, row):
        ones = self._it["oneOf"]
        at = next((i for i, m in enumerate(ones) if m["const"] == k), None)
        m = map_row(k, row, len(ones) if at is None else at)
        if at is None:
            ones.append(m)
        else:
            ones[at] = m
        super().__setitem__(k, Row(m))

    def pop(self, k, *default):
        if k in self:
            self._it["oneOf"] = [m for m in self._it["oneOf"] if m["const"] != k]
            for i, m in enumerate(self._it["oneOf"]):
                m["x-code"] = i
        return super().pop(k, *default)

    def __delitem__(self, k):
        self.pop(k)


def rows(doc, fmt):
    """The rows of the table, { <source field>: <row> } in the data form, editing the document through."""
    return Rows(item(doc, fmt))
