# SPDX-License-Identifier: GPL-3.0-or-later
# Who reaches the daemon's ports. By default a program on this machine at 127.0.0.1, and nobody at any other address:
# 127.0.0.2 (also this machine, refused by a port bound to 127.0.0.1 alone, so the arm runs on a host with no network)
# and the machine's address off the loopback when it has one. --bind-address and bind_address in the settings widen it.
# On the loopback address only the daemon's own user, root and the users of client_users are served; a web page's request is
# closed with nothing of it run. Reached means the daemon answers a command there, on the command port, and a feedback connect succeeds.
import os, pwd, re, shutil, socket, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness

EXE = os.path.abspath(os.environ.get("PLUGIN_HOSTD", "./plugin-hostd"))
FAKE = os.path.abspath(os.environ.get("FAKE_HOST", "tests/fake-host"))
# the command port of a daemon that is given none, as its own help says it
DEFAULT_PORT = int(re.search(r"command port \(default (\d+)", subprocess.check_output([EXE, "--help"], text=True)).group(1))

# a user of this machine who is not root, for client_users by name
NAMED = next(u for u in pwd.getpwall() if u.pw_uid not in (0, 1234, 1235, 65534))
PLUGIN = b"http://example.org/plugin"

failed = []


def off_loopback():
    """the address this machine sends from, or None: a UDP connect only picks a route, it sends nothing"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.connect(("192.0.2.1", 9))
            addr = u.getsockname()[0]
    except OSError:
        return None
    return None if addr.startswith("127.") else addr


def answers(address, cmd, fb):
    """whether a command sent to the command port at address is answered. The feedback port is held open meanwhile, as a
    controller holds it: a command waits for its own controller's feedback connection"""
    try:
        with socket.create_connection((address, fb), timeout=2), \
             socket.create_connection((address, cmd), timeout=2) as s:
            s.settimeout(5)
            s.sendall(b"worker_list\0")
            buf = b""
            while b"\0" not in buf:
                c = s.recv(4096)
                if not c:
                    return False
                buf += c
            return buf.startswith(b"resp ")
    except OSError:
        return False


def connects(address, port):
    try:
        socket.create_connection((address, port), timeout=2).close()
        return True
    except OSError:
        return False


def start(tmp, args=(), conf=()):
    with harness.port_pair() as (cmd, fb):
        return start_on(cmd, fb, tmp, args, conf)


def start_on(cmd, fb, tmp, args=(), conf=()):
    path = os.path.join(tmp, "plugin-hostd.conf")
    with open(path, "w") as f:
        for k, v in (("mod_host", FAKE), ("clap_host", FAKE), ("state_root", tmp), ("require_pins", 0), ("pins_dir", ""),
                     ("history_file", tmp + "/history"), ("descriptor_dir", tmp + "/descriptors"),
                     ("probe", tmp + "/no-probe")) + tuple(conf):
            f.write("%s %s\n" % (k, v))
    p = subprocess.Popen([EXE, *(["-n", "-p", str(cmd), "-f", str(fb)] if cmd else []), "-c", path, *args], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, env=harness.private_server(dict(os.environ)))
    p.said = b""
    for line in iter(p.stdout.readline, b""):
        p.said += line
        if line.decode().rstrip("\n") == harness.READY_LINE:
            return p, cmd, fb
    p.wait()
    return p, None, None


def stop(p):
    p.terminate()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def arm(name, reached, refused, args=(), conf=()):
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-bind.")
    p, cmd, fb = start(tmp, args, conf)
    try:
        if cmd is None:
            failed.append("%s: the daemon did not start (exit %s)" % (name, p.returncode))
            return
        for address in reached:
            if not connects(address, fb):
                failed.append("%s: the feedback port does not answer at %s" % (name, address))
            if not answers(address, cmd, fb):
                failed.append("%s: the command port does not answer at %s" % (name, address))
        for address in refused:
            if connects(address, fb):
                failed.append("%s: the feedback port is reached at %s" % (name, address))
            if connects(address, cmd):
                failed.append("%s: the command port is reached at %s" % (name, address))
        print("%s: reached at %s, refused at %s" % (name, reached, refused))
    finally:
        stop(p)
        shutil.rmtree(tmp, ignore_errors=True)


def refused_to_start(name, args=(), conf=()):
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-bind.")
    p, cmd, _ = start(tmp, args, conf)
    if cmd is not None:
        stop(p)
        failed.append("%s: the daemon started" % name)
    elif p.returncode == 0:
        failed.append("%s: the daemon exited 0" % name)
    else:
        print("%s: the daemon refuses to start, exit %d" % (name, p.returncode))
    shutil.rmtree(tmp, ignore_errors=True)


def refused_when_held(name, which):
    """the port taken by another program: the daemon that cannot listen on it does not start"""
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-bind.")
    with harness.hold_port() as cmd_port, harness.hold_port() as fb_port:
        (cmd_port, fb_port)[which].listen(1)
        p, cmd, _ = start_on(cmd_port.getsockname()[1], fb_port.getsockname()[1], tmp)
        if cmd is not None:
            stop(p)
            failed.append("%s: the daemon started" % name)
        elif p.returncode == 0:
            failed.append("%s: the daemon exited 0" % name)
        else:
            print("%s: the daemon refuses to start, exit %d" % (name, p.returncode))
    shutil.rmtree(tmp, ignore_errors=True)


def default_ports_taken():
    """no port given and the default one another program's: the daemon takes a pair further on and says which"""
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-bind.")
    name = "no port given, the default one held"
    with socket.socket() as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            held.bind(("127.0.0.1", DEFAULT_PORT))
            held.listen(1)
        except OSError:
            pass    # a program of this machine has it: the case all the same
        p, _, _ = start_on(None, None, tmp)
        said = re.search(rb"this daemon's command port is (\d+)", p.said)
        cmd = int(said.group(1)) if said else None
        if p.poll() is not None:
            failed.append("%s: the daemon did not start (exit %s)" % (name, p.returncode))
        elif cmd is None or cmd == DEFAULT_PORT:
            failed.append("%s: the daemon did not say which port it took" % name)
        elif not answers("127.0.0.1", cmd, cmd + 1):
            failed.append("%s: the port it named, %d, does not answer" % (name, cmd))
        else:
            print("%s: the daemon answers on the port it names" % name)
        stop(p)
    shutil.rmtree(tmp, ignore_errors=True)


class As:
    """what runs inside is another user to the kernel: the sockets it makes are that user's"""
    def __init__(self, uid):
        self.uid = uid

    def __enter__(self):
        os.seteuid(self.uid)

    def __exit__(self, *_):
        os.seteuid(0)


def as_user(uid, address, port, send=b""):
    """what a connection of this user gets: "closed", with nothing said to it, or "open" after a second"""
    with As(uid):
        s = socket.create_connection((address, port), timeout=2)
    with s:
        s.settimeout(1)
        try:
            s.sendall(send)
            got = s.recv(4096)
            return "closed" if not got else "answered"
        except socket.timeout:
            return "open"
        except (ConnectionResetError, BrokenPipeError):
            return "closed"


def answers_as(uid, cmd, fb):
    with As(uid):
        return answers("127.0.0.1", cmd, fb)


def users(name, served, refused, args=(), conf=()):
    """the users who are served on both ports, and those whose connection is closed unread, on either port"""
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-bind.")
    p, cmd, fb = start(tmp, args, conf)
    try:
        if cmd is None:
            failed.append("%s: the daemon did not start (exit %s): %s" % (name, p.returncode, p.said))
            return
        for uid in refused:
            got = as_user(uid, "127.0.0.1", cmd, b"add fake:x 77\0")
            if got != "closed":
                failed.append("%s: the command port is %s to user %d" % (name, got, uid))
            # the feedback port is looked at once a controller waits for its own connection there: the connection of
            # the other user is first in the port's queue, and the port is the controller's all the same
            with As(uid):
                other = socket.create_connection(("127.0.0.1", fb), timeout=2)
            with other, socket.create_connection(("127.0.0.1", fb), timeout=2), \
                 socket.create_connection(("127.0.0.1", cmd), timeout=2) as s:
                s.settimeout(5)
                s.sendall(b"worker_list\0")
                try:
                    answered = s.recv(4096) != b""
                except (socket.timeout, ConnectionResetError):
                    answered = False
                if not answered:
                    failed.append("%s: user %d on the feedback port keeps the daemon's own user from it" % (name, uid))
                # while the controller is there: a feedback connection that was taken ends with its controller
                other.settimeout(2)
                try:
                    shut = other.recv(1) == b""
                except ConnectionResetError:
                    shut = True
                except socket.timeout:
                    shut = False
                if not shut:
                    failed.append("%s: the feedback port is open to user %d" % (name, uid))
        # more of them than one look at the port takes, and the controller behind them
        with As(refused[0]):
            crowd = [socket.create_connection(("127.0.0.1", fb), timeout=2) for _ in range(20)]
        if not answers("127.0.0.1", cmd, fb):
            failed.append("%s: twenty connections of a user who is not served keep the controller out" % name)
        for s in crowd:
            s.close()
        for uid in served:
            if not answers_as(uid, cmd, fb):
                failed.append("%s: user %d is not served" % (name, uid))
        if loaded(cmd, fb):
            failed.append("%s: an add of a user who is not served was run" % name)
        print("%s: users %s served, %s refused on both ports" % (name, served, refused))
    finally:
        stop(p)
        shutil.rmtree(tmp, ignore_errors=True)


def loaded(cmd, fb):
    """what worker_list says of instance 77, "" when there is none"""
    with socket.create_connection(("127.0.0.1", fb), timeout=2), \
         socket.create_connection(("127.0.0.1", cmd), timeout=2) as s:
        s.settimeout(5)
        s.sendall(b"worker_list\0")
        buf = b""
        while b"\0" not in buf:
            buf += s.recv(4096) or b"\0"
        return "77" if re.search(rb"\b77\b", buf) else ""


def web_page(name, request):
    """a browser that posts to the command port for a web page: the commands in the body are not run"""
    tmp = tempfile.mkdtemp(prefix="plugin-hostd-bind.")
    p, cmd, fb = start(tmp)
    try:
        # the control: the same add as a controller sends it does load
        with socket.create_connection(("127.0.0.1", fb), timeout=2), \
             socket.create_connection(("127.0.0.1", cmd), timeout=2) as s:
            s.settimeout(1)
            s.sendall(request)
            try:
                while s.recv(4096):
                    pass
            except (socket.timeout, ConnectionResetError):
                pass
        there = loaded(cmd, fb)
        if name == "control" and not there:
            failed.append("the add of the web page's body loads nothing from a controller either: the arm proves nothing")
        elif name != "control" and there:
            failed.append("%s: the add in its body was run" % name)
        else:
            print("%s: %s" % ("an add of a controller" if name == "control" else name, "loaded" if there else "nothing of it is run"))
    finally:
        stop(p)
        shutil.rmtree(tmp, ignore_errors=True)


nic = off_loopback()
others = ["127.0.0.2"] + ([nic] if nic else [])
if not nic:
    print("NOT RUN: no address off the loopback on this machine; 127.0.0.2 stands for it")

arm("by default", ["127.0.0.1"], others)
arm("--bind-address 0.0.0.0", ["127.0.0.1"] + others, [], args=("--bind-address", "0.0.0.0"))
arm("-b 0.0.0.0", ["127.0.0.1"] + others, [], args=("-b", "0.0.0.0"))
arm("bind_address 0.0.0.0 in the settings", ["127.0.0.1"] + others, [], conf=(("bind_address", "0.0.0.0"),))
arm("the option over the settings", ["127.0.0.1"], others, args=("-b", "127.0.0.1"), conf=(("bind_address", "0.0.0.0"),))
if nic:
    arm("one named address", [nic], ["127.0.0.1"], args=("-b", nic))
refused_to_start("--bind-address localhost", args=("--bind-address", "localhost"))
refused_to_start("bind_address ::1 in the settings", conf=(("bind_address", "::1"),))
refused_to_start("an address of no interface", args=("-b", "192.0.2.1"))
refused_when_held("the command port held by another program", 0)
refused_when_held("the feedback port held by another program", 1)
default_ports_taken()
refused_to_start("client_users names nobody of this machine", conf=(("client_users", "no-such-user"),))
ADD = b"add %s 77\0" % PLUGIN
web_page("control", ADD)
web_page("a POST with an add in its body", b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n\0" + ADD)
web_page("a GET with an add behind it", b"GET /x HTTP/1.1\r\n\0" + ADD)
if os.geteuid() == 0:
    # a daemon of root, as the JACK service of a machine has it; 65534 is also what a user of another user namespace who is
    # nobody in this one is seen as
    users("by default", [0], [1234, 65534])
    users("client_users 1234", [0, 1234], [1235], conf=(("client_users", "1234"),))
    users("client_users by name", [0, 1235, NAMED.pw_uid], [1234], conf=(("client_users", "1235, " + NAMED.pw_name),))
else:
    print("NOT RUN: the arms of a second user, which need root (a container's is enough)")

if failed:
    print("FAIL %d:\n  %s" % (len(failed), "\n  ".join(failed)))
    sys.exit(1)
print("ok   the ports are reached where they were asked to be and nowhere else")
