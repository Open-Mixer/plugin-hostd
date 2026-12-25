#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tests/qualification_domain_owned.py: the domains `qualification` and `machine` are plugin-qualification's
(plugin-qualification-contract ships <contractdir>/qualification/ and <contractdir>/machine/). plugin-hostd was the owner
of both, and reads them from the installed contract directory like the probe domain: a computer that reads qualification
records needs their words without the daemon.

a. no copy: this checkout holds no contract.d/<domain>/, and the Makefile stages none (no install_<domain>_domain,
   no READ_DOMAINS): the test contract tree and the probe read the installed domains.
d. packaging: the spec and debian/control name no plugin-qualify package ending -contract (the package is pruned from the
   channel; no Breaks, Replaces, Conflicts or Provides stand in for it). plugin-hostd-contract ships neither domain
   (plugin-qualification-contract ships them and carries the moved: relation, and two packages may never ship one path):
   neither the spec's %files -n plugin-hostd-contract nor debian/plugin-hostd-contract.install names one, and the version
   is at least the one that relation lets stand beside plugin-qualification-contract. The daemon and the probe still read
   both from the installed contract directory, so plugin-hostd requires plugin-qualification-contract, at the floor
   packaging/deps.txt declares (a floor-only row, rendered by Open-Mixer/.github's deps-render, never typed), which is at
   least the first version that ships both: the spec's plugin-hostd package and the control's plugin-hostd stanza each
   state it. The build reads them too (%check, the test contract tree): the spec BuildRequires
   plugin-qualification-contract and debian/control Build-Depends on it <!nocheck>.
e. installed files: `make install-contract DESTDIR=<tmp>` (the whole of plugin-hostd-contract) installs neither
   <contractdir>/<domain>/, and the package's MANIFEST.json names no domain: its own domains are nested under its name,
   and a manifest lists the top-level ones.
f. sabotage: arm d over a scratch copy of the packaging with a domain put back in either file list, with the version or
   the floor set back, with the deps.txt row removed, with the spec's requirement removed and with either build
   requirement removed, is refused each time.
g. each domain is in the contract directory the tests read (OMX_CONTRACT_PATH, else the installed one), and its document
   names plugin-qualification as its owner.

Environment: PKG_ROOT (the tree whose packaging arm d reads, default this one), INSTALL_CONTRACT_DIR (the installer, as the Makefile finds it). Exit 0 all green,
1 a FAIL line.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import domain_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failed = 0


def check(cond, what):
    global failed
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failed += 1


# the pruned package's name, built from its parts: this guard asserts it is absent, so the literal never stands in the tree
OLD_PACKAGE = "plugin-qualify" + "-contract"


# the package that ships the domains, the owner their documents name, and the first version that ships both: its moved:
# relation refuses a plugin-hostd-contract below the same number, which installed the machine domain itself
OWNER_PACKAGE = "plugin-qualification-contract"
OWNER = "plugin-qualification"
DOMAINS = ("qualification", "machine")
MOVED_AT = "0.27.0"


def at_least(version, floor):
    """whether the dotted number version is floor or above it"""
    return [int(x) for x in version.split(".")] >= [int(x) for x in floor.split(".")]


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
    installed = read("debian/plugin-hostd-contract.install").split()
    for domain in DOMAINS:
        rep("/" + domain not in contract_files,
            "d. the spec's %%files -n plugin-hostd-contract holds no %s domain" % domain)
        rep(not any("contract.d/" + domain in w for w in installed),
            "d. debian/plugin-hostd-contract.install holds no %s domain" % domain)
    version = re.search(r"^Version:\s*(\S+)$", spec, re.M).group(1)
    rep(at_least(version, MOVED_AT), "d. the version %s is one %s stands beside: %s or above" % (version, OWNER_PACKAGE, MOVED_AT))
    row = deps_floor(root, OWNER_PACKAGE)
    rep(row is not None, "d. packaging/deps.txt declares %s (a floor-only row): %s" % (OWNER_PACKAGE, row))
    if row:
        deb, floor = row
        rep(at_least(floor, MOVED_AT), "d. the floor %s ships both domains: %s or above" % (floor, MOVED_AT))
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
    deb, floor = deps_floor(ROOT, OWNER_PACKAGE) or (OWNER_PACKAGE, MOVED_AT)
    row = "\n%s  %s  " % (OWNER_PACKAGE, deb)
    owned = {"packaging/plugin-hostd.spec": "%{omx_contract_dir}/plugin-hostd/\n",
             "debian/plugin-hostd-contract.install": "usr/share/omx-contract/contract.d/plugin-hostd\n"}
    plants = [("the %s domain back in %s" % (domain, rel), rel, line, line + line.replace("plugin-hostd", domain))
              for domain in DOMAINS for rel, line in owned.items()] + [
        ("the version set back below the move", "packaging/plugin-hostd.spec", "\nVersion: ", "\nVersion: 0.26.9\n#Version: "),
        ("the floor set back below the move", "packaging/deps.txt", row + floor, row + "0.26.0"),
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
    """e: what install-contract (the whole of plugin-hostd-contract) installs holds neither domain."""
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
        check(os.path.isfile(os.path.join(tree, "plugin-hostd", "grouping", "grouping.json")),
              "e. install-contract installs the domain plugin-hostd/grouping (the positive control)")
        for domain in DOMAINS:
            check(not os.path.exists(os.path.join(tree, domain)), "e. install-contract installs no %s domain" % domain)
        manifest = os.path.join(tree, "plugin-hostd", "MANIFEST.json")
        named = json.load(open(manifest, encoding="utf-8")).get("domains") if os.path.isfile(manifest) else "no manifest"
        check(named == [], "e. plugin-hostd's MANIFEST.json lists no top-level domain: %s" % named)


def no_copy():
    """a: this checkout holds no copy of a domain, and the Makefile stages none"""
    with open(os.path.join(ROOT, "Makefile"), encoding="utf-8") as f:
        mk = f.read()
    for domain in DOMAINS:
        check(not os.path.exists(os.path.join(ROOT, "contract.d", domain)), "a. this checkout holds no contract.d/%s/" % domain)
        staged = [w for w in ("contract.d/" + domain, "install_%s_domain" % domain, "READ_DOMAINS") if w in mk]
        check(not staged, "a. the Makefile stages no copy of the %s domain: %s" % (domain, staged))


def owner():
    """g: the document the tests and the build read is plugin-qualification's"""
    for domain in DOMAINS:
        named = domain_source.document(domain)["info"].get("x-owner")
        check(named == OWNER, "g. the %s domain's document names %s as its owner: %s" % (domain, OWNER, named))


def main():
    packaging(os.environ.get("PKG_ROOT", ROOT))
    sabotage_packaging()
    contract_install()
    no_copy()
    owner()
    print("qualification domain owned: %s" % ("FAILED (%d)" % failed if failed else "ok"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
