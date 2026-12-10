#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# `make sabotage` builds every fixture its arms' tests read from the checkout. An arm runs its test from the checkout
# (tests/daemon_test.py, tests/probe_test.py, tests/jack_e2e.sh, ...: every script tests/sabotage.py runs from ROOT), and
# each of those scripts is run by a make target whose prerequisites are what it reads: the shims (tests/slow-fsync.so,
# tests/waitid-count.so), the LV2 fixture, the jack helpers. In one job the tests ran first and built them; each shard
# cell of CI runs `make sabotage` with no tests before it (n36 train run 48477860448: every control red on "the slow-fsync
# shim tests/slow-fsync.so is not built"). So: every file prerequisite of a target whose recipe runs such a script is a
# prerequisite of sabotage too, read from make's own database (expanded as make expands it: a variable defined below
# the sabotage rule is empty there, which is how the LV2 fixture was never one of its prerequisites).
# Usage: sabotage_fixtures.py [root]. The scan proves it can see a planted missing fixture before it trusts a clean result.
import os, re, shutil, subprocess, sys, tempfile

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN_FROM_ROOT = re.compile(r'os\.path\.join\(ROOT, "tests", "([\w.-]+\.(?:py|sh))"\)')
SCRIPT_TABLE = re.compile(r'"([\w.-]+\.(?:py|sh))"')


def runners(root):
    """the scripts tests/sabotage.py runs from the checkout: every tests/<script> it joins to ROOT on a line that does not
    copy it into an arm's tree, and the names of its script table ({"nopins": "no_pins.py", ...})"""
    out = set()
    for line in open(os.path.join(root, "tests", "sabotage.py")):
        if "shutil.copy" in line:
            continue
        out.update(RUN_FROM_ROOT.findall(line))
        if re.match(r"^\s*script = \{", line):
            out.update(SCRIPT_TABLE.findall(line))
    return out


def database(root):
    """(prerequisites, recipe text, phony) of every target of make's database for the Makefile of root"""
    p = subprocess.run(["make", "-pRrq", "-C", root, ".sabotage-fixtures-no-such-target"], capture_output=True, text=True,
                       timeout=120)
    prereqs, recipe, phony, cur = {}, {}, set(), None
    for line in p.stdout.split("\n"):
        if line.startswith("\t"):
            if cur is not None:
                recipe[cur] = recipe.get(cur, "") + line + "\n"
            continue
        if line.startswith("#"):
            continue  # make's notes on the target above sit between its line and its recipe
        cur = None
        if not line:
            continue
        m = re.match(r"^([^\s:=#%][^:=]*?):(?!=)\s*(.*)$", line)
        if not m or re.match(r"^[^:]*:\s*[:+?!]?=", line):
            continue
        names, deps = m.group(1).split(), m.group(2).split("|")[0].split()
        if names == [".PHONY"]:
            phony.update(deps)
            continue
        for t in names:
            prereqs.setdefault(t, [])
            prereqs[t] += [d for d in deps if d not in prereqs[t]]
            cur = t
    return prereqs, recipe, phony


def scan(root):
    """every finding as 'what'"""
    prereqs, recipe, phony = database(root)
    if "sabotage" not in prereqs:
        return ["the Makefile has no sabotage target"]
    scripts = runners(root)
    if not scripts:
        return ["tests/sabotage.py runs no script from the checkout: the scan reads nothing"]
    built = {t for t in recipe if t not in phony}
    have = set(prereqs["sabotage"])
    found = []
    for target in sorted(recipe):
        ran = sorted(s for s in scripts if re.search(r"(^|[\s/])tests/" + re.escape(s) + r"\b", recipe[target]))
        if not ran:
            continue
        for dep in prereqs.get(target, []):
            if dep in built and dep not in have:
                found.append("make sabotage does not build %s, which %s builds before it runs tests/%s"
                             % (dep, target, ", tests/".join(ran)))
    return found


def main():
    plant = tempfile.mkdtemp(prefix="sabotage-fixtures.", dir=os.environ.get("TMPDIR") or ROOT)
    try:
        os.makedirs(os.path.join(plant, "tests"))
        open(os.path.join(plant, "tests", "sabotage.py"), "w").write(
            'cmd = [sys.executable, os.path.join(ROOT, "tests", "daemon_test.py")]\n'
            'shutil.copy(os.path.join(ROOT, "tests", "copied.py"), tree)\n')
        rules = ("SHIM = tests/shim.so\n.PHONY: test-daemon sabotage\n"
                 "test-daemon: tests/daemon tests/shim.so tests/daemon.c\n\tpython3 tests/daemon_test.py\n"
                 "test-copied: tests/other.so\n\tpython3 tests/copied.py\n"
                 "tests/daemon tests/shim.so tests/other.so:\n\ttouch $@\n"
                 "sabotage: tests/daemon %s\n\tpython3 tests/sabotage.py\n%s")
        open(os.path.join(plant, "Makefile"), "w").write(rules % ("", ""))
        seen = scan(plant)
        open(os.path.join(plant, "Makefile"), "w").write(rules % ("$(LATE)", "LATE = tests/shim.so\n"))
        late = scan(plant)
        open(os.path.join(plant, "Makefile"), "w").write(rules % ("$(SHIM)", ""))
        clean = scan(plant)
        if len(seen) != 1 or "tests/shim.so" not in seen[0] or late != seen or clean:
            print("FAIL the scan misses a planted fixture sabotage does not build, or refuses one it builds: saw %s, %s, %s"
                  % (seen, late, clean))
            return 1
    finally:
        shutil.rmtree(plant, ignore_errors=True)
    print("ok   the scan sees a planted shim sabotage does not build (or names in a variable defined below it), "
          "and passes it built; a copied script and a source file are no fixture")
    found = scan(ROOT)
    for f in found:
        print("FAIL %s" % f)
    if found:
        return 1
    print("ok   make sabotage builds every fixture of the targets that run its arms' tests (%d scripts)" % len(runners(ROOT)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
