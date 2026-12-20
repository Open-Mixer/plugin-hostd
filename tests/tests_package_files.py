#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""plugin-hostd-tests: every file make install_tests installs has one owner in each packaging, and the store tests are in it.

Usage: tests_package_files.py <staged root>      the tree `make install_tests DESTDIR=<root> PREFIX=/usr` wrote
       tests_package_files.py --self-test        the comparison on planted lists, both ways

The staged files under /usr/libexec/plugin-hostd are compared with the spec's `%files tests` (its %dir lines and files,
%{_libexecdir} read as /usr/libexec) and with debian/plugin-hostd-tests.install: a file installed and in no list, or
listed and not installed, fails by name. And the runner a consumer calls, plugin-hostd-store-tests, must be among them
(owner ruling 2026-12-17, "ship prebuilt tests"): plugin-qualification-db's CI runs it over the reader it builds.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "packaging", "plugin-hostd.spec")
DEB = os.path.join(ROOT, "debian", "plugin-hostd-tests.install")
PREFIX = "/usr/libexec/plugin-hostd/"
RUNNER = PREFIX + "tests/plugin-hostd-store-tests"


def spec_files(text):
    """the files of the spec's %files tests, as installed paths (its %dir lines are directories and are not files)"""
    m = re.search(r"^%files tests\n(.*?)(?=^%files|^%changelog|\Z)", text, re.M | re.S)
    if not m:
        sys.exit("FAIL %s has no %%files tests" % SPEC)
    out = set()
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "%license", "%doc", "%dir")):
            continue
        out.add(line.replace("%{_libexecdir}", "/usr/libexec"))
    return out


def deb_files(text):
    """the files of debian/plugin-hostd-tests.install, as installed paths"""
    return {"/" + l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")}


def staged(root):
    """the files the install wrote under /usr/libexec/plugin-hostd"""
    out = set()
    for d, _, files in os.walk(os.path.join(root, PREFIX.lstrip("/"))):
        for f in files:
            out.add("/" + os.path.relpath(os.path.join(d, f), root))
    return out


def compare(installed, spec, deb):
    """the reasons the three lists disagree, or the runner is missing; [] when they agree"""
    why = []
    for name, listed in (("the spec's %files tests", spec), ("debian/plugin-hostd-tests.install", deb)):
        why += ["%s is installed and %s does not list it" % (f, name) for f in sorted(installed - listed)]
        why += ["%s lists %s, which make install_tests does not install" % (name, f) for f in sorted(listed - installed)]
    if RUNNER not in installed:
        why.append("%s is not installed: plugin-hostd-tests ships no store tests a reader's CI can run" % RUNNER)
    return why


def self_test():
    """a file in no list, a listed file not installed and a missing runner are each found; agreeing lists are not"""
    good = {RUNNER, PREFIX + "tests/fake-host"}
    assert compare(good, set(good), set(good)) == [], "agreeing lists are reported"
    assert any("does not list it" in w for w in compare(good, {RUNNER}, set(good))), "a file in no list is not found"
    assert any("does not install" in w for w in compare({RUNNER}, set(good), {RUNNER})), "a listed file not installed is not found"
    assert any("ships no store tests" in w for w in compare(good - {RUNNER}, good - {RUNNER}, good - {RUNNER})), \
        "a missing runner is not found"
    text = "%files tests\n%dir %{_libexecdir}/plugin-hostd/tests\n%{_libexecdir}/plugin-hostd/tests/fake-host\n%changelog\n"
    assert spec_files(text) == {PREFIX + "tests/fake-host"}, spec_files(text)
    print("ok   tests_package_files: an unlisted file, a listed file not installed and a missing runner are each found")


def main(argv):
    """compare the staged root named on the command line, or run the self-test"""
    if len(argv) != 2:
        sys.exit(__doc__)
    if argv[1] == "--self-test":
        self_test()
        return
    installed = staged(argv[1])
    if not installed:
        sys.exit("FAIL nothing is staged under %s%s: make install_tests DESTDIR=<root> PREFIX=/usr first" % (argv[1], PREFIX))
    with open(SPEC, encoding="utf-8") as f:
        spec = spec_files(f.read())
    with open(DEB, encoding="utf-8") as f:
        deb = deb_files(f.read())
    why = compare(installed, spec, deb)
    for w in why:
        print("FAIL " + w)
    if why:
        sys.exit(1)
    print("ok   plugin-hostd-tests: the %d installed files have one owner in the spec and in debian, the store tests among them"
          % len(installed))


if __name__ == "__main__":
    main(sys.argv)
