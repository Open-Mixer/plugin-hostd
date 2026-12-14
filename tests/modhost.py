# SPDX-License-Identifier: GPL-3.0-or-later
# mod-host's protocol as its headers declare it, for the tests that must not spell it: where the build takes the
# headers from (pkg-config when plugin-hostd-protocol is installed, a checkout of it otherwise, as the Makefile does),
# the verb of every command of mod_host.h and the codes of errors.h (both under plugin-hostd-protocol/).
import os, re, subprocess


def include_dir(mod_host_dir):
    """the directory that holds plugin-hostd-protocol's mod_host.h and errors.h"""
    p = subprocess.run([os.environ.get("PKG_CONFIG", "pkg-config"), "--cflags-only-I", "plugin-hostd-protocol"],
                       capture_output=True, text=True)
    if p.returncode == 0:
        for flag in p.stdout.split():
            if os.path.exists(os.path.join(flag[2:], "plugin-hostd-protocol", "mod_host.h")):
                return os.path.join(flag[2:], "plugin-hostd-protocol")
    return os.path.join(mod_host_dir, "include", "plugin-hostd-protocol")


def formats(directory):
    """{macro: format} for every command of mod_host.h"""
    with open(os.path.join(directory, "mod_host.h")) as f:
        return dict(re.findall(r'^#define\s+(\w+)\s+"([^"]*)"', f.read(), re.M))


def commands(directory):
    """{macro: verb} for every command of mod_host.h, the verb being the first word of its format"""
    return {name: fmt.split()[0] for name, fmt in formats(directory).items()}


def errors(directory):
    """{name: code} of errors.h"""
    with open(os.path.join(directory, "errors.h")) as f:
        return {name: int(code) for name, code in re.findall(r"\b(\w+) = (-?\d+)", f.read())}
