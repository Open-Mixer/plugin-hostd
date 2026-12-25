#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tests/spike_engine_test.py [<root>]: the spike engine's patch comes from this repository's own history, never a forge.

tools/zynthian/spike-engine.sh reads the patch at SPIKE_REV, the commit it was last changed at (the patch left the tree on
2026-10-28). Until 2026-12-22 it read it from raw.githubusercontent.com/<the runner's organisation>/plugin-hostd/...: on a
forge whose organisation GitHub does not serve (Open-Mixer-dev, the preflight hosts) that URL answered 404, and the
zynthian-chain job's "Fetch zynthian-ui at spike-engine.sh's commit" step was red on devel, for a file every clone holds.

- the bytes: spike_engine_fetch writes what `git show SPIKE_REV:SPIKE_PATCH_PATH` gives in this checkout;
- no network: the same with every proxy pointed at a closed port and no GITHUB_REPOSITORY_OWNER, rc 0;
- a clone without the commit (depth 1): rc 2, the reason names the path and the commit, no file is left behind;
- a local copy (SPIKE_ENGINE_PATCH set) is taken as it is;
- the workflow: the zynthian-chain job reads no raw.githubusercontent.com URL and calls spike_engine_fetch; nothing under
  tools/zynthian spells SPIKE_PATCH_URL. The scan sees a planted URL before an empty result is trusted.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = "tools/zynthian/spike-engine.sh"
WORKFLOW = ".github/workflows/ci.yml"
NO_NET = {"http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
          "HTTPS_PROXY": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}
failed = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failed.append(what)


def var(root, name):
    text = open(os.path.join(root, SCRIPT), encoding="utf-8").read()
    m = re.search(r"^%s=(\S+)$" % re.escape(name), text, re.M)
    return m.group(1) if m else None


def fetch(root, outdir, env_extra=None, env_drop=()):
    env = {k: v for k, v in os.environ.items() if k not in env_drop}
    env.update(env_extra or {})
    return subprocess.run(["bash", "-c", '. "$1/%s" && spike_engine_fetch "$2"' % SCRIPT, "_", root, outdir],
                          capture_output=True, text=True, env=env, timeout=120)


def main():
    rev, path = var(ROOT, "SPIKE_REV"), var(ROOT, "SPIKE_PATCH_PATH")
    check(bool(rev and path), "the script names SPIKE_REV and SPIKE_PATCH_PATH")
    if not rev:
        return
    path = path or "docs/zynthian/zynthian_engine_plugind.patch"
    shown = subprocess.run(["git", "-C", ROOT, "show", "%s:%s" % (rev, path)], capture_output=True, timeout=60)
    check(shown.returncode == 0 and len(shown.stdout) > 1000, "this checkout holds %s at %s" % (path, rev[:9]))

    with tempfile.TemporaryDirectory() as td:
        # the bytes, read with no network and no organisation in the environment
        out = os.path.join(td, "fetch")
        os.mkdir(out)
        r = fetch(ROOT, out, NO_NET, env_drop=("GITHUB_REPOSITORY_OWNER", "SPIKE_ENGINE_PATCH"))
        check(r.returncode == 0, "spike_engine_fetch rc 0 with no network and no GITHUB_REPOSITORY_OWNER (rc %d: %s)"
              % (r.returncode, r.stderr.strip()[-200:]))
        got = os.path.join(out, "zynthian_engine_plugind.patch")
        check(os.path.isfile(got) and open(got, "rb").read() == shown.stdout,
              "the fetched patch is byte for byte git show %s:%s" % (rev[:9], path))

        # a clone without the commit: refused by name, nothing left behind
        shallow = os.path.join(td, "shallow")
        c = subprocess.run(["git", "clone", "-q", "--depth", "1", "file://" + ROOT, shallow], capture_output=True, text=True, timeout=300)
        if c.returncode != 0:
            check(False, "a depth-1 clone of the checkout can be made (%s)" % c.stderr.strip()[-200:])
        else:
            has = subprocess.run(["git", "-C", shallow, "cat-file", "-e", rev], capture_output=True)
            check(has.returncode != 0, "the depth-1 clone does not hold %s (the arm's premise)" % rev[:9])
            # the script under test (this tree's, committed or not) over the clone's history
            shutil.copy(os.path.join(ROOT, SCRIPT), os.path.join(shallow, SCRIPT))
            out2 = os.path.join(td, "fetch2")
            os.mkdir(out2)
            r2 = fetch(shallow, out2, NO_NET, env_drop=("GITHUB_REPOSITORY_OWNER", "SPIKE_ENGINE_PATCH"))
            check(r2.returncode == 2, "a clone without the commit: rc 2 (rc %d)" % r2.returncode)
            check(path in r2.stderr and rev in r2.stderr, "the refusal names the path and the commit (%s)" % r2.stderr.strip()[-200:])
            check(not os.listdir(out2), "no patch file is left behind by the refusal")

        # a local copy stands
        local = os.path.join(td, "local.patch")
        open(local, "w").write("local\n")
        out3 = os.path.join(td, "fetch3")
        os.mkdir(out3)
        r3 = fetch(ROOT, out3, dict(NO_NET, SPIKE_ENGINE_PATCH=local), env_drop=("GITHUB_REPOSITORY_OWNER",))
        check(r3.returncode == 0 and not os.listdir(out3), "SPIKE_ENGINE_PATCH names a local copy: taken as it is, nothing fetched")

        # the workflow and the tools: no forge URL, the step calls the function
        wf = open(os.path.join(ROOT, WORKFLOW), encoding="utf-8").read()
        job = wf[wf.find("\n  zynthian-chain:"):]
        job = job[:job.find("\n  release-dry-run:")] if "\n  release-dry-run:" in job else job
        check("raw.githubusercontent.com" not in job and "SPIKE_PATCH_URL" not in job,
              "the zynthian-chain job reads the patch from no forge URL")
        check("spike_engine_fetch" in job, "the zynthian-chain job calls spike_engine_fetch")
        tools = os.path.join(ROOT, "tools", "zynthian")
        spelled = [f for f in sorted(os.listdir(tools))
                   if os.path.isfile(os.path.join(tools, f)) and "SPIKE_PATCH_URL" in open(os.path.join(tools, f), "rb").read().decode("utf-8", "replace")]
        check(not spelled, "nothing under tools/zynthian spells SPIKE_PATCH_URL (%s)" % ", ".join(spelled))
        # the scan sees a planted URL
        planted = os.path.join(td, "planted")
        shutil.copytree(tools, planted)
        with open(os.path.join(planted, "planted.sh"), "w") as f:
            f.write("SPIKE_PATCH_URL=https://raw.githubusercontent.com/x/plugin-hostd/y/z.patch\n")
        seen = [f for f in sorted(os.listdir(planted)) if os.path.isfile(os.path.join(planted, f))
                and "SPIKE_PATCH_URL" in open(os.path.join(planted, f), "rb").read().decode("utf-8", "replace")]
        check(seen == ["planted.sh"], "the scan sees a planted SPIKE_PATCH_URL (%s)" % seen)


main()
if failed:
    print("spike_engine_test: %d failed" % len(failed))
    sys.exit(1)
print("spike_engine_test: ok")
