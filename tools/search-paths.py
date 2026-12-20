#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Print the plugin search lists, one directory per line, from plugin-hostd-protocol/search_paths.h: the one place they are
written (#212), a header of plugin-hostd-protocol (0.3.0 or later, before 0.4). It is read where the compiler finds it: this tree's
include/ when a scratch copy is there, else pkg-config's plugin-hostd-protocol, else a checkout of it at PROTOCOL_DIR
(default ../plugin-hostd-protocol). Usage: search-paths.py lv2|clap [--existing] [--env]

--env puts the search variable first, as the daemon does for CLAP ($CLAP_PATH is searched before the defaults) and
for LV2 ($LV2_PATH stands in for the defaults); --existing drops what is not a directory; a leading ~ is the home."""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def header_path():
    """The search_paths.h the lists are read from.
    PRE: none (PKG_CONFIG and PROTOCOL_DIR are read from the environment when set).
    POST: the path of the first plugin-hostd-protocol/search_paths.h of this tree's include/, pkg-config's include root
    or PROTOCOL_DIR's include/; with none, the program exits naming the package to install."""
    dirs = [os.path.join(ROOT, "include")]
    try:
        p = subprocess.run([os.environ.get("PKG_CONFIG", "pkg-config"), "--cflags-only-I", "plugin-hostd-protocol"],
                           capture_output=True, text=True)
    except FileNotFoundError:  # no pkg-config installed: the checkout below
        p = None
    if p is not None and p.returncode == 0:
        # its includedir first: its Cflags drop a system directory such as /usr/include, where the headers are
        q = subprocess.run([os.environ.get("PKG_CONFIG", "pkg-config"), "--variable=includedir", "plugin-hostd-protocol"],
                           capture_output=True, text=True)
        dirs += [q.stdout.strip()] if q.returncode == 0 and q.stdout.strip() else []
        dirs += [f[2:] for f in p.stdout.split() if f.startswith("-I")]
    dirs.append(os.path.join(os.environ.get("PROTOCOL_DIR", os.path.join(ROOT, "..", "plugin-hostd-protocol")), "include"))
    for d in dirs:
        path = os.path.join(d, "plugin-hostd-protocol", "search_paths.h")
        if os.path.exists(path):
            assert path.endswith(os.path.join("plugin-hostd-protocol", "search_paths.h")), "the header by its standard path"
            return path
    sys.exit("search-paths.py: no plugin-hostd-protocol/search_paths.h: install plugin-hostd-protocol-devel 0.3.0 or later, before 0.4")


HEADER = header_path()


def default(name):
    text = open(HEADER).read()
    m = re.search(r"#define PHD_DEFAULT_%s_PATH((?:[ \t]*\\?\n?[ \t]*\"[^\"]*\")+)" % name.upper(), text)
    if not m:
        sys.exit("search-paths.py: %s declares no PHD_DEFAULT_%s_PATH" % (HEADER, name.upper()))
    return "".join(re.findall(r'"([^"]*)"', m.group(1))).split(":")


def search(name, env=False, existing=False):
    dirs = default(name)
    var = os.environ.get(name.upper() + "_PATH", "") if env else ""
    given = [d for d in var.split(":") if d]
    # LV2_PATH stands in for the defaults; CLAP_PATH is searched before them
    dirs = given if given and name == "lv2" else given + dirs
    dirs = [os.path.expanduser(d) for d in dirs]
    return [d for d in dirs if not existing or os.path.isdir(d)]


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0] not in ("lv2", "clap") or set(args[1:]) - {"--existing", "--env"}:
        sys.exit(__doc__)
    print("\n".join(search(args[0], "--env" in args, "--existing" in args)))
