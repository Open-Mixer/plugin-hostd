#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
# docs/job-proofs.md is this repository's job ledger, in the openmixer ledger's own columns (job | tier | proof | shadow
# probe | strongest evidence today), so openmixer's job-proofs tool reads it unchanged. This holds it, as
# job-proofs-conformance.test.ts holds openmixer's:
#   - a tier-1 row cites `<repo-relative file>:<test name>`; the file must exist and contain that name verbatim, and its
#     evidence cell names the run that shows it as `Run: <workflow file>:<line> <text>`, a line that holds that text;
#   - the owed set is shrink-only: an owed job not in OWED is a new debt and fails; a job that gains a proof leaves OWED;
#   - a proven job in PROVEN may not vanish or fall back to owed: deleting a proof is a failure, not a clean-up.
# Usage: job_proofs.py [root]. The arms below plant each failure in a copy of the ledger and require it to be seen.
import os, re, sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = "docs/job-proofs.md"
HEADER = ["job", "tier", "proof", "shadow probe", "strongest evidence today"]

# the base: edit these only by moving a job from OWED to PROVEN (the set only shrinks)
OWED = {
    "a Zynthian chain plays after plugin-hostd-start.sh",
    "the files a pin holds are the ones plugin-qualify hashes",
}
PROVEN = {
    "a Zynthian chain of omx-plugins members plays in its declared order and keeps playing when a member leaves or crashes",
    "one strip's worker is killed and the other strip's audio never changes",
}


def rows(text):
    """the ledger's rows: (line, cells) of every table row after its header"""
    out, seen = [], False
    for n, line in enumerate(text.splitlines(), 1):
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if [c.lower() for c in cells] == HEADER:
            seen = True
        elif seen and len(cells) == 5 and not set(cells[0]) <= set("-: "):
            out.append((n, cells))
    return out, seen


def faults(text, root):
    rs, seen = rows(text)
    if not seen:
        return ["the ledger has no table headed %s" % " | ".join(HEADER)]
    out, proven, owed = [], set(), set()
    for n, (job, tier, proof, _probe, evidence) in rs:
        m = re.match(r"\D*(\d)", tier)
        if m and m.group(1) == "1":
            proven.add(job)
            f, _, name = proof.partition(":")
            at = os.path.join(root, f)
            if not name or not os.path.isfile(at):
                out.append("line %d: %s: tier 1 cites %r, which is not a file in the tree" % (n, job, f))
            elif name not in open(at, encoding="utf-8").read():
                out.append("line %d: %s: %s holds no test named %r" % (n, job, f, name))
            r = re.search(r"Run: (\S+):(\d+) ([^.]+?)\.", evidence)
            if not r:
                out.append("line %d: %s: tier 1 names no `Run: <workflow>:<line> <text>`" % (n, job))
            else:
                w = os.path.join(root, r.group(1))
                ls = open(w, encoding="utf-8").read().splitlines() if os.path.isfile(w) else []
                if int(r.group(2)) > len(ls) or r.group(3) not in ls[int(r.group(2)) - 1]:
                    out.append("line %d: %s: %s:%s does not hold %r" % (n, job, r.group(1), r.group(2), r.group(3)))
        else:
            owed.add(job)
            if job not in OWED:
                out.append("line %d: %s: a new owed job; the owed set only shrinks" % (n, job))
    for j in sorted(PROVEN - proven):
        out.append("the proven job %r is gone or no longer tier 1" % j)
    return out


def proof_cell(line, edit):
    """the line with its proof cell (third) rewritten by edit(file, test name)"""
    c = line.split("|")
    f, _, n = c[3].strip().partition(":")
    c[3] = " " + edit(f, n) + " "
    return "|".join(c)


def main():
    text = open(os.path.join(ROOT, LEDGER), encoding="utf-8").read()
    got = faults(text, ROOT)
    for g in got:
        print("FAIL " + g)
    if got:
        return 1
    rs, _ = rows(text)
    print("ok   %s: %d rows, %d proven, %d owed" % (LEDGER, len(rs), len(PROVEN), len(OWED)))
    # the arms: each failure planted in a copy of the ledger must be seen, or the check above is decoration
    lines = text.splitlines()
    proven_line = next(l for l in lines if "Run:" in l)
    arms = {
        "an owed job beyond the base": text + "\n| a job nobody listed | 2 — stand-in | — | measured only | none |\n",
        "a proven row removed": text.replace(proven_line + "\n", ""),
        "a proof citing a file that is not there": text.replace(proven_line, proof_cell(proven_line, lambda f, n: "gone-" + f + ":" + n)),
        "a proof citing a test the file does not hold": text.replace(proven_line, proof_cell(proven_line, lambda f, n: f + ":no_such_test")),
        "a run line that does not hold its text": text.replace(proven_line, proven_line.replace("Run: .github/workflows/ci.yml:", "Run: .github/workflows/ci.yml:1", 1)),
    }
    for what, planted in arms.items():
        if planted == text or not faults(planted, ROOT):
            print("FAIL the ledger check does not see %s" % what)
            return 1
        print("ok   sabotage: %s is refused" % what)
    return 0


if __name__ == "__main__":
    sys.exit(main())
