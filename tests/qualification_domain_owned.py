#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tests/qualification_domain_owned.py: the domain `qualification` is plugin-qualification's (the qualification recut's W2,
plugin-qualification#10: plugin-qualification-contract ships <contractdir>/qualification/); plugin-hostd was its owner from
the vocabulary sorting pass (row V5) until then, and now reads it from the installed contract directory like the probe domain.

a. no copy: this checkout holds no contract.d/qualification/, and the Makefile stages none (no install_qualification_domain,
   no READ_DOMAINS): the test contract tree and the probe read the installed domain.
d. packaging: the spec and debian/control name no plugin-qualify package ending -contract (the package is pruned from the channel; no Breaks,
   Replaces, Conflicts or Provides stand in for it). plugin-hostd-contract no longer ships the domain (qualification recut
   W2, plugin-qualification#10: plugin-qualification-contract ships <contractdir>/qualification/ and carries the moved:
   relation, and two packages may never ship one path): neither the spec's %files -n plugin-hostd-contract nor
   debian/plugin-hostd-contract.install names it. The daemon and the probe still read it from the installed contract
   directory, so plugin-hostd requires plugin-qualification-contract, at the floor packaging/deps.txt declares (a
   floor-only row, rendered by Open-Mixer/.github's deps-render, never typed): the spec's plugin-hostd package and the
   control's plugin-hostd stanza each state it. The build reads it too (%check, the test contract tree): the spec
   BuildRequires plugin-qualification-contract and debian/control Build-Depends on it <!nocheck>.
e. installed files: `make install-contract DESTDIR=<tmp>` (the whole of plugin-hostd-contract) installs no
   <contractdir>/qualification/, and the package's MANIFEST.json names no domain qualification.
f. sabotage: arm d over a scratch copy of the packaging with the domain put back in %files, with the deps.txt row
   removed, with the spec's requirement removed and with either build requirement removed, is refused each time.

Environment: PKG_ROOT (the tree whose packaging arm d reads, default this one), INSTALL_CONTRACT_DIR (the installer, as the Makefile finds it). Exit 0 all green,
1 a FAIL line.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failed = 0


def check(cond, what):
    global failed
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failed += 1


# the pruned package's name, built from its parts: this guard asserts it is absent, so the literal never stands in the tree
OLD_PACKAGE = "plugin-qualify" + "-contract"


# the package that ships the domain since the recut's W2 (plugin-qualification#10)
OWNER_PACKAGE = "plugin-qualification-contract"


def deps_floor(root, rpm_name):
    """The floor packaging/deps.txt declares for rpm_name (its deb name, its floor), or None."""
    path = os.path.join(root, "packaging", "deps.txt")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        for line in f:
            w = line.split()
            if w and not w[0].startswith("#") and w[0] == rpm_name and len(w) >= 3:
                return w[1], w[2]
    return None


def packaging(root, report=check):
    """Arm d over the packaging of root; each finding goes to report(cond, what). Returns the number of failures."""
    bad = []

    def rep(cond, what):
        if not cond:
            bad.append(what)
        report(cond, what)

    def read(rel):
        with open(os.path.join(root, rel), encoding="utf-8") as f:
            return f.read()
    spec = read("packaging/plugin-hostd.spec").split("%changelog")[0]
    control = read("debian/control")
    named = [rel for rel, text in (("packaging/plugin-hostd.spec", spec), ("debian/control", control))
             if OLD_PACKAGE in text]
    rep(not named, "d. nothing but the changelogs names %s: %s" % (OLD_PACKAGE, named))
    relations = [line for line in (spec + control).splitlines()
                 if line.split(":")[0].strip() in ("Breaks", "Replaces", "Conflicts", "Provides", "Obsoletes") and "qualif" in line]
    rep(not relations, "d. no Breaks, Replaces, Conflicts, Provides or Obsoletes for the old package: %s" % relations)
    contract_files = spec.split("%files -n plugin-hostd-contract")[-1]
    rep("/qualification" not in contract_files,
        "d. the spec's %files -n plugin-hostd-contract no longer holds the qualification domain")
    rep(not any("contract.d/qualification" in w for w in read("debian/plugin-hostd-contract.install").split()),
        "d. debian/plugin-hostd-contract.install no longer holds the qualification domain")
    row = deps_floor(root, OWNER_PACKAGE)
    rep(row is not None, "d. packaging/deps.txt declares %s (a floor-only row): %s" % (OWNER_PACKAGE, row))
    if row:
        deb, floor = row
        main_pkg = spec.split("%package")[0]
        want = "%s >= %s" % (OWNER_PACKAGE, floor)
        rep(any(line.startswith("Requires:") and want in line for line in main_pkg.splitlines()),
            "d. the spec's plugin-hostd package requires %s" % want)
        stanza = control.split("Package: plugin-hostd\n")[-1].split("\n\n")[0] if "Package: plugin-hostd\n" in control else ""
        depends = " ".join(l for l in stanza.splitlines() if l.startswith("Depends:"))
        rep(re.search(r"(^|[ ,])%s \(>= %s~\)" % (re.escape(deb), re.escape(floor)), depends) is not None,
            "d. debian/control's plugin-hostd Depends on %s (>= %s~)" % (deb, floor))
    rep(re.search(r"^BuildRequires: %s$" % re.escape(OWNER_PACKAGE), spec, re.M) is not None,
        "d. the spec BuildRequires %s (the build's %%check reads the installed domain)" % OWNER_PACKAGE)
    build_depends = control.split("\n\n")[0]
    rep(re.search(r"(^|[ ,])%s <!nocheck>(,|$)" % re.escape(OWNER_PACKAGE), build_depends, re.M) is not None,
        "d. debian/control Build-Depends on %s <!nocheck>" % OWNER_PACKAGE)
    return len(bad)


def sabotage_packaging():
    """f: each planted drift in a scratch copy of the packaging is refused by arm d."""
    quiet = lambda cond, what: None
    plants = [
        ("the domain back in %files -n plugin-hostd-contract", "packaging/plugin-hostd.spec",
         "%{omx_contract_dir}/machine/\n", "%{omx_contract_dir}/machine/\n%{omx_contract_dir}/qualification/\n"),
        ("the domain back in debian/plugin-hostd-contract.install", "debian/plugin-hostd-contract.install",
         "usr/share/omx-contract/contract.d/machine\n",
         "usr/share/omx-contract/contract.d/machine\nusr/share/omx-contract/contract.d/qualification\n"),
        ("the deps.txt row removed", "packaging/deps.txt", "\n" + OWNER_PACKAGE + " ", "\n# " + OWNER_PACKAGE + " "),
        ("the spec's requirement removed", "packaging/plugin-hostd.spec", "Requires: " + OWNER_PACKAGE, "#Requires: " + OWNER_PACKAGE),
        ("the control's requirement removed", "debian/control", OWNER_PACKAGE + " (>=", "x" + OWNER_PACKAGE + " (>="),
        ("the spec's build requirement removed", "packaging/plugin-hostd.spec", "BuildRequires: " + OWNER_PACKAGE + "\n",
         "#BuildRequires: " + OWNER_PACKAGE + "\n"),
        ("the control's build requirement removed", "debian/control", OWNER_PACKAGE + " <!nocheck>", "x" + OWNER_PACKAGE + " <!nocheck>"),
    ]
    for what, rel, old, new in plants:
        with tempfile.TemporaryDirectory(prefix="plugin-hostd-qualification-pkg.") as tmp:
            for d in ("packaging", "debian"):
                shutil.copytree(os.path.join(ROOT, d), os.path.join(tmp, d))
            path = os.path.join(tmp, rel)
            text = open(path, encoding="utf-8").read() if os.path.isfile(path) else ""
            planted = old in text
            if planted:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text.replace(old, new, 1))
            check(planted and packaging(tmp, quiet) > 0, "f. sabotage: %s is refused by arm d" % what)


def contract_install():
    """e: what install-contract (the whole of plugin-hostd-contract) installs holds no qualification domain."""
    with tempfile.TemporaryDirectory(prefix="plugin-hostd-contract-install.") as tmp:
        cmd = ["make", "--no-print-directory", "-C", ROOT, "install-contract", "DESTDIR=" + tmp]
        if os.environ.get("INSTALL_CONTRACT_DIR"):
            cmd.append("INSTALL_CONTRACT_DIR=" + os.environ["INSTALL_CONTRACT_DIR"])
        r = subprocess.run(cmd, capture_output=True, text=True)
        check(r.returncode == 0, "e. make install-contract installs: %s" % (r.stderr.strip().splitlines()[-1:] if r.returncode else ""))
        if r.returncode != 0:
            return
        pc = subprocess.run(["pkg-config", "--variable=contractdir", "omx-contract"], capture_output=True, text=True).stdout.strip() \
            or "/usr/share/omx-contract/contract.d"
        tree = tmp + pc
        check(os.path.isdir(os.path.join(tree, "machine")), "e. install-contract installs the machine domain (the positive control)")
        check(not os.path.exists(os.path.join(tree, "qualification")), "e. install-contract installs no qualification domain")
        manifest = os.path.join(tree, "plugin-hostd", "MANIFEST.json")
        text = open(manifest, encoding="utf-8").read() if os.path.isfile(manifest) else ""
        check(bool(text) and '"qualification"' not in text, "e. plugin-hostd's MANIFEST.json names no domain qualification")


def no_copy():
    """a: this checkout holds no copy of the domain, and the Makefile stages none"""
    check(not os.path.exists(os.path.join(ROOT, "contract.d", "qualification")), "a. this checkout holds no contract.d/qualification/")
    with open(os.path.join(ROOT, "Makefile"), encoding="utf-8") as f:
        mk = f.read()
    staged = [w for w in ("contract.d/qualification", "install_qualification_domain", "READ_DOMAINS") if w in mk]
    check(not staged, "a. the Makefile stages no copy of the domain: %s" % staged)


def main():
    packaging(os.environ.get("PKG_ROOT", ROOT))
    sabotage_packaging()
    contract_install()
    no_copy()
    print("qualification domain owned: %s" % ("FAILED (%d)" % failed if failed else "ok"))
    return 1 if failed else 0


sys.exit(main())
