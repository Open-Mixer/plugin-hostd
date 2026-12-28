#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The installed units of the daemon are units systemd takes with nothing to say, and do not start it again after an exit
that says trying again changes nothing.

Usage: service_units.py <installed tree> <daemon>

The tree is what `make install_units DESTDIR=<tree>` wrote, so what is read is what a package ships. systemd-analyze looks for
the program a unit starts, so each unit is read in a copy that names <daemon>, beside a stand-in of each sound server's
unit. The exit statuses come from the headers that declare them: a status that changes there and not in a unit is a restart loop.
"""
import os, re, subprocess, sys, tempfile

tree, daemon = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
failed = []


def declared(path, pattern):
    return re.search(pattern, open(path).read()).group(1)


FINAL = {declared("src/claim.h", r"#define CLAIM_EXIT_HELD (\d+)"), declared("src/floors.h", r"@return 0 to start, (\d+)")}

for scope in ("user", "system"):
    found = [os.path.join(d, "plugin-hostd.service") for d, _, files in os.walk(tree)
             if d.endswith("/systemd/" + scope) and "plugin-hostd.service" in files]
    if len(found) != 1:
        failed.append("%s: installed %d times" % (scope, len(found)))
        continue
    text = open(found[0]).read()
    held = set(" ".join(re.findall(r"^RestartPreventExitStatus=(.*)$", text, re.M)).split())
    if not FINAL <= held:
        failed.append("%s: started again after exit status %s" % (scope, ", ".join(sorted(FINAL - held))))
    with tempfile.TemporaryDirectory(prefix="plugin-hostd-units.") as tmp:
        copy = os.path.join(tmp, "plugin-hostd.service")
        with open(copy, "w") as f:
            f.write(re.sub(r"^ExecStart=\S+", lambda m: "ExecStart=" + daemon, text, flags=re.M))
        for server in set(re.findall(r"\S+\.service", " ".join(re.findall(r"^(?:After|BindsTo|PartOf)=(.*)$", text, re.M)))):
            with open(os.path.join(tmp, server), "w") as f:
                f.write("[Service]\nExecStart=/bin/true\n")
        r = subprocess.run(["systemd-analyze", "--" + scope, "--man=no", "--recursive-errors=no", "verify", copy],
                           capture_output=True, text=True, env=dict(os.environ, XDG_RUNTIME_DIR=tmp, SYSTEMD_UNIT_PATH=tmp + ":"))
        # an unknown setting is a line and no failure, so any line about the unit is one here
        said = [l for l in (r.stdout + r.stderr).splitlines() if "plugin-hostd.service" in l]
        if r.returncode or said:
            failed.append("%s: systemd-analyze verify, exit %d: %s" % (scope, r.returncode, "; ".join(said) or r.stderr.strip()))

if failed:
    print("FAIL %d:\n  %s" % (len(failed), "\n  ".join(failed)))
    sys.exit(1)
print("ok   systemd takes both units, and %s end them" % " and ".join(sorted(FINAL)))
