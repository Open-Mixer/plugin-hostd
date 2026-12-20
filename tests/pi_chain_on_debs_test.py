#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""tests/pi_chain_on_debs_test.py [<root>]: the zynthian-chain job puts this run's debs on the Zynthian and ALWAYS takes
them away (plugin-hostd#11), and its workflow runs on the Pi's own runner, in host mode.

- the workflow: zynthian-chain runs-on host-rpi, has no container, no matrix and no dnf, and runs the chain through
  tools/zynthian/pi-chain-on-debs.sh; nothing in it removes the bench lock /root/pi-busy.
- the script, against a fake helper, fake dpkg and fake apt (a state directory stands for the Zynthian's packages):
    * dry run: the helper is never executed, its calls are printed;
    * green: the debs are installed through the helper, the command runs, the previous versions come back;
    * the command fails: the restore still runs and the failure status is the command's;
    * the install half-fails: the restore still runs;
    * a signal: the restore still runs;
    * a package the channel lacks: the job fails naming it, nothing is installed;
    * a bench holds the lock (helper exit 75): the job fails naming the bench, the lock file is untouched;
    * the installed daemon is not this run's bytes: red;
    * a restore that does not read back equal: red even when the command passed.
- the sabotage: the same script with the restore trap taken out leaves the new version on the Zynthian after a failed
  command, and the failed-command arm above sees it (so the arm is not decoration).
"""
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "tools", "zynthian", "pi-chain-on-debs.sh")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "ci.yml")
failures = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def job_text():
    text = open(WORKFLOW).read()
    m = re.search(r"^  zynthian-chain:\n(.*?)(?=^  [a-z][a-z0-9-]*:\n)", text, re.S | re.M)
    return m.group(1) if m else ""


def workflow_checks():
    job = job_text()
    check(bool(job), "ci.yml has a zynthian-chain job")
    check(re.search(r"^    runs-on: host-rpi\s*$", job, re.M) is not None, "zynthian-chain runs-on the Pi's runner label host-rpi")
    check(not re.search(r"^    container:", job, re.M), "zynthian-chain is host mode: no container")
    check(not re.search(r"^    strategy:", job, re.M), "zynthian-chain has no matrix: one Pi, one cell")
    check(not re.search(r"\bdnf\b|fedora|\.rpm\b|rpm -", job), "zynthian-chain has no Fedora or rpm fallback")
    check("tools/zynthian/pi-chain-on-debs.sh" in job, "zynthian-chain installs and restores through pi-chain-on-debs.sh")
    check("plugin-hostd-ci-debs-trixie-arm64" in job, "zynthian-chain takes the arm64 debs of this run's deb job")
    check(not re.search(r"\b(rm|unlink)\b[^\n]*pi-busy", job), "zynthian-chain never removes the bench lock")
    check(not re.search(r"sudo (?!-n /usr/local/sbin/omx-zynthian-debs)", job), "zynthian-chain calls no sudo but the helper")
    body = open(SCRIPT).read()
    check(not re.search(r"\b(rm|unlink)\b[^\n]*pi-busy", body), "the script never removes the bench lock")
    check(not re.search(r"\bsudo\b(?! -n /usr/local/sbin/omx-zynthian-debs)", body.replace("`sudo -n /usr/local/sbin/omx-zynthian-debs`", "")),
          "the script names no sudo but the helper")


FAKE_HELPER = r"""#!/usr/bin/env bash
# the fake helper: the Zynthian's packages are files in $FAKE/pkgs (name -> version)
echo "$*" >> "$FAKE/helper.log"
case "$1" in
  install)
    [ -e "$FAKE/lock" ] && exit 75
    [ -e "$FAKE/install-fails" ] && { echo "half" > "$FAKE/pkgs/plugin-hostd"; exit 1; }
    shift 2
    for s in "$@"; do
      case "$s" in
        *plugin-hostd-contract_*.deb) echo "9.9-new" > "$FAKE/pkgs/plugin-hostd-contract" ;;
        *plugin-hostd_*.deb) echo "9.9-new" > "$FAKE/pkgs/plugin-hostd" ;;
        *) [ -e "$FAKE/pkgs/$s" ] || echo "1.0-chan" > "$FAKE/pkgs/$s" ;;
      esac
    done ;;
  restore)
    [ -e "$FAKE/restore-broken" ] && exit 0
    while IFS== read -r p v; do
      if [ "$v" = - ]; then rm -f "$FAKE/pkgs/$p"; else echo "$v" > "$FAKE/pkgs/$p"; fi
    done < "$2" ;;
esac
"""

FAKE_BIN = {
    "dpkg-query": r"""#!/usr/bin/env bash
p=${@: -1}; [ -e "$FAKE/pkgs/$p" ] && tr -d '\n' < "$FAKE/pkgs/$p" || exit 1
""",
    "dpkg": 'echo arm64\n',
    "apt-cache": r"""#!/usr/bin/env bash
p=${@: -1}
if [ -e "$FAKE/absent-$p" ]; then echo "$p:"; echo "  Candidate: (none)"; else echo "$p:"; echo "  Candidate: 1.0-chan"; fi
""",
    "dpkg-deb": r"""#!/usr/bin/env bash
case "$1" in
  -f) echo 9.9-new ;;
  --fsys-tarfile) tar -C "$FAKE/debroot" -cf - ./usr/bin/plugin-hostd ;;
esac
""",
}


class Rig:
    def __init__(self, sabotaged=False):
        self.dir = tempfile.mkdtemp(prefix="pi-chain-test.")
        self.fake = os.path.join(self.dir, "fake")
        self.bin = os.path.join(self.dir, "bin")
        for d in (self.fake + "/pkgs", self.bin, self.fake + "/debroot/usr/bin", self.dir + "/debs"):
            os.makedirs(d)
        for name, body in FAKE_BIN.items():
            self.write(os.path.join(self.bin, name), body if body.startswith("#!") else "#!/usr/bin/env bash\n" + body)
        self.write(os.path.join(self.dir, "helper"), FAKE_HELPER)
        for deb in ("plugin-hostd_9.9-new_arm64.deb", "plugin-hostd-contract_9.9-new_all.deb"):
            open(os.path.join(self.dir, "debs", deb), "w").close()
        self.binary = os.path.join(self.dir, "plugin-hostd")
        open(self.binary, "w").write("new build\n")
        shutil.copy(self.binary, self.fake + "/debroot/usr/bin/plugin-hostd")
        for p, v in (("plugin-hostd", "1.0-old"), ("omx-clap-host", "0.20-old")):
            open(os.path.join(self.fake, "pkgs", p), "w").write(v + "\n")
        self.script = SCRIPT
        if sabotaged:
            src = open(SCRIPT).read()
            src2 = src.replace("trap finish EXIT\n", "")
            assert src2 != src, "the sabotage found no EXIT trap to take out"
            self.script = os.path.join(self.dir, "sabotaged.sh")
            self.write(self.script, src2)
        self.lock = os.path.join(self.dir, "pi-busy")

    @staticmethod
    def write(path, body):
        open(path, "w").write(body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def pkg(self, name):
        try:
            return open(os.path.join(self.fake, "pkgs", name)).read().strip()
        except OSError:
            return None

    def env(self):
        e = dict(os.environ)
        e.update(PATH=self.bin + ":" + e["PATH"], FAKE=self.fake, OMX_ZYNTHIAN_HELPER=os.path.join(self.dir, "helper"),
                 OMX_DAEMON_BIN=self.binary, TMPDIR=self.dir)
        return e

    def run(self, *args, cmd=("true",), sig=None):
        argv = ["bash", self.script, *args, os.path.join(self.dir, "debs"), "--", *cmd]
        p = subprocess.Popen(argv, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if sig:
            # the command waits for the signal; the marker says it is running (an event, never a fixed sleep)
            marker = os.path.join(self.dir, "running")
            while not os.path.exists(marker):
                if p.poll() is not None:
                    break
                try:
                    p.wait(timeout=0.02)
                except subprocess.TimeoutExpired:
                    pass
            p.send_signal(sig)
        out, _ = p.communicate(timeout=60)
        return p.returncode, out

    def clean(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def helper_log(self):
        try:
            return open(os.path.join(self.fake, "helper.log")).read()
        except OSError:
            return ""


def script_checks():
    r = Rig()
    rc, out = r.run("--dry-run")
    check(rc == 0 and "DRY-RUN helper: install" in out and "DRY-RUN helper: restore" in out and r.helper_log() == "",
          "dry run: the helper's calls are printed and the helper is never executed")
    check(r.pkg("plugin-hostd") == "1.0-old", "dry run: the Zynthian is untouched")
    r.clean()

    r = Rig()
    rc, out = r.run(cmd=("bash", "-c", 'test "$(cat %s/fake/pkgs/plugin-hostd)" = 9.9-new' % r.dir))
    check(rc == 0, "green: the command saw this run's daemon installed (rc=%s)" % rc)
    check(r.pkg("plugin-hostd") == "1.0-old" and r.pkg("omx-clap-host") == "0.20-old", "green: the previous versions are back")
    check(r.pkg("plugin-hostd-contract") is None and r.pkg("omx-plugins-clap") is None, "green: a package that was absent is absent again")
    check("install " in r.helper_log() and "restore " in r.helper_log(), "green: both went through the helper")
    r.clean()

    r = Rig()
    rc, out = r.run(cmd=("bash", "-c", "exit 7"))
    check(rc == 7 and r.pkg("plugin-hostd") == "1.0-old", "the command fails: its status is the job's, and the restore still ran")
    r.clean()

    r = Rig()
    open(os.path.join(r.fake, "install-fails"), "w").close()
    rc, out = r.run()
    check(rc != 0 and r.pkg("plugin-hostd") == "1.0-old", "a half-failed install is restored")
    r.clean()

    r = Rig()
    rc, out = r.run(cmd=("bash", "-c", "touch %s/running; exec sleep 600" % r.dir), sig=signal.SIGTERM)
    check(rc != 0 and r.pkg("plugin-hostd") == "1.0-old", "a signal: the restore still ran (rc=%s)" % rc)
    r.clean()

    r = Rig()
    open(os.path.join(r.fake, "absent-omx-plugins-lv2"), "w").close()
    rc, out = r.run()
    check(rc != 0 and "no Debian package omx-plugins-lv2" in out and r.helper_log() == "",
          "a package the channel lacks fails the job by name and installs nothing")
    r.clean()

    r = Rig()
    open(os.path.join(r.fake, "lock"), "w").close()
    rc, out = r.run()
    check(rc == 75 and "bench holds" in out and r.pkg("plugin-hostd") == "1.0-old", "a bench holds the lock: the job yields (75)")
    check(os.path.exists(os.path.join(r.fake, "lock")), "the bench's lock is still there")
    r.clean()

    r = Rig()
    open(r.binary, "w").write("an older binary\n")
    rc, out = r.run()
    check(rc != 0 and "not the binary of this run's deb" in out and r.pkg("plugin-hostd") == "1.0-old",
          "the daemon on the host is not this run's bytes: red, restored")
    r.clean()

    r = Rig()
    open(os.path.join(r.fake, "restore-broken"), "w").close()
    rc, out = r.run()
    check(rc != 0 and "differs from what it had before" in out, "a restore that does not read back equal is red though the command passed")
    r.clean()

    r = Rig(sabotaged=True)
    rc, out = r.run(cmd=("bash", "-c", "exit 7"))
    check(r.pkg("plugin-hostd") == "9.9-new", "sabotage: without the restore trap the new version stays on the Zynthian")
    r.clean()


if not os.path.exists(SCRIPT):
    check(False, "tools/zynthian/pi-chain-on-debs.sh exists")
else:
    workflow_checks()
    script_checks()
if failures:
    print("%d FAILED" % len(failures))
    sys.exit(1)
print("pi_chain_on_debs_test: all passed")
