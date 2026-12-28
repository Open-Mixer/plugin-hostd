#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# The ports tests/harness.py hands out stay with the test until what was started on them listens (issue 145): no bind of
# port 0 and no connect of a program beside it is given one meanwhile (tests/ports_given.py asks the kernel).
import os, socket, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import harness, ports_given
from harness import check
from ports_given import given

def a_port_pair_is_given_to_nobody_else_until_its_block_ends():
    with harness.port_pair() as ports:
        check(ports[0] != ports[1], "two ports: %s" % (ports,))
        held = [given(port) for port in ports]
        check(held == [[], []], "while they are held they went to: %s" % held)
    freed = [given(port) for port in ports]
    check(freed == [["bind", "connect"]] * 2, "once let go they go to whoever asks, not to: %s" % freed)


def a_held_port_goes_to_the_one_program_told_its_number():
    with harness.hold_port() as held, socket.socket() as told, socket.socket() as second:
        for s in (told, second):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        told.bind(held.getsockname())
        told.listen(1)
        held.close()
        check(given(told.getsockname()[1]) == [], "it is the listener's own once the holder is gone")
        try:
            second.bind(told.getsockname())
        except OSError:
            return
        check(False, "a second program bound the port the first one listens on")


def the_daemon_is_started_while_its_ports_are_held():
    ports_given.can_ask()
    tmp = harness.scratch_path("plugin-hostd-ports.")
    # it stands for the daemon: it asks who else would be given its two ports before it binds them
    with open(tmp + ".py", "w") as f:
        f.write("#!%s\n" % sys.executable + "import signal, socket, sys\nsys.path.insert(0, %r)\nimport ports_given\n" % HERE +
                "ports = ports_given.of_options(sys.argv)\nprint('given', [ports_given.given(p) for p in ports])\n"
                "listeners = [socket.create_server(('127.0.0.1', p)) for p in ports]\n"
                "print(%r, flush=True)\nsignal.pause()\n" % harness.READY_LINE)
    os.chmod(tmp + ".py", 0o700)
    d = harness.Daemon(tmp + ".py", tmp + ".py")
    try:
        check("given [[], []]" in d.log().splitlines(), "at its start its ports were given to: %s" % d.log())
    finally:
        d.proc.kill()
        d.close()
        os.unlink(tmp + ".py")


TESTS = [a_port_pair_is_given_to_nobody_else_until_its_block_ends, a_held_port_goes_to_the_one_program_told_its_number,
         the_daemon_is_started_while_its_ports_are_held]

if __name__ == "__main__":
    sys.exit(harness.run_tests([(t.__name__, t) for t in TESTS]))
