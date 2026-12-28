# SPDX-License-Identifier: GPL-3.0-or-later
# The sabotage arms of tests/bind_test.py: each builds the daemon with one guard taken out and the test must fail. Without
# this the test could pass by not reaching anything.
import os, shlex, shutil, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import declared

exe, fake, cc, cflags, objs, libs = sys.argv[1:7]

ARMS = [
    ("the feedback port serves every user",
     [("src/relay.c", "fd = socket_accept(g_listen);", "fd = accept(g_listen, NULL, NULL);")]),
    ("the users of the settings are not served",
     [("src/main.c", "if (socket_serve_user((unsigned int)uid) != 0)", "if (0)")]),
    ("a user nobody knows does not stop the daemon",
     [("src/main.c", "if (serve_client_users(g_conf.client_users) != 0)", "if ((serve_client_users(g_conf.client_users), 0))")]),
    ("the default is every address",
     [("include/plugin-hostd-protocol/surface.h", '#define PHD_DEFAULT_BIND_ADDRESS      "127.0.0.1"', '#define PHD_DEFAULT_BIND_ADDRESS      "0.0.0.0"')]),
    ("the command port listens on every address",
     [("src/main.c", "relay_listen(socket_port, g_conf.bind_address,", "relay_listen(socket_port, \"0.0.0.0\",")]),
    ("the feedback port listens on every address",
     [("src/main.c", "relay_start(feedback_port, g_conf.bind_address) < 0", "relay_start(feedback_port, \"0.0.0.0\") < 0")]),
    ("the option is ignored",
     [("src/main.c", "bind_address = optarg;", "(void)optarg;")]),
    ("a command port that cannot listen does not stop the daemon",
     [("src/main.c", "g_commands < 0 || socket_adopt(g_commands, -1, SOCKET_MSG_BUFFER_SIZE) != 0 ||", "")]),
    ("a feedback port that cannot listen does not stop the daemon",
     [("src/main.c", "relay_start(feedback_port, g_conf.bind_address) < 0", "(relay_start(feedback_port, g_conf.bind_address), 0)")]),
    ("a daemon given no port keeps to the default one",
     [("src/main.c", "if (!port_named && ", "if (0 && ")]),
    ("the feedback port does not follow the command port",
     [("src/main.c", "        feedback_port = socket_port + 1;\n    /* one daemon", "        (void)0;\n    /* one daemon")]),
]

failures = 0
for name, edits in ARMS:
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-bind-sabotage.")
    changed, header = set(), False
    # the sabotaged header is found first, and the headers beside it with it: this tree's, and a copy of
    # plugin-hostd-protocol's, whose protocol.h holds the default
    shutil.copytree("include", os.path.join(tmp, "include"))
    declared.overlay(tmp)
    for path, old, new in edits:
        target = os.path.join(tmp, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        src = open(target if os.path.exists(target) else path).read()
        assert old in src, "%s no longer has: %s" % (path, old)
        open(target, "w").write(src.replace(old, new))
        header = header or path.endswith(".h")
        changed.add(path)
    sources = {o[:-2] + ".c" for o in shlex.split(objs)}
    # a changed header rebuilds what reads the default; every other object is the build's own
    rebuild = {"src/main.c", "src/conf.c"} if header else (changed & sources)
    out = os.path.join(tmp, "plugin-hostd")
    own = []
    for c in sorted(rebuild):
        at = os.path.join(tmp, c) if os.path.exists(os.path.join(tmp, c)) else c
        obj = os.path.join(tmp, os.path.basename(c)[:-2] + ".o")
        subprocess.run([cc, "-I" + os.path.join(tmp, "include"), *shlex.split(cflags), "-Isrc", "-c", "-o", obj, at], check=True)
        own.append(obj)
    kept = [o for o in shlex.split(objs) if o[:-2] + ".c" not in rebuild]
    subprocess.run([cc, *own, *kept, *shlex.split(libs), "-pthread", "-lm", "-o", out], check=True)
    r = subprocess.run([sys.executable, "tests/bind_test.py"], env=dict(os.environ, PLUGIN_HOSTD=out, FAKE_HOST=fake),
                       capture_output=True, text=True)
    if r.returncode == 0:
        print("FAIL %s: tests/bind_test.py passed" % name)
        failures += 1
    else:
        print("ok   %s: tests/bind_test.py fails: %s" % (name, r.stdout.strip().splitlines()[-1]))
sys.exit(1 if failures else 0)
