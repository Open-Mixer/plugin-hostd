#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Who else is given a port that something is about to listen on (issue 145).

The kernel is asked for any port out of a range of one, the port in question, so it is that one or a refusal and no crowd
of sockets is needed to meet it. As a program it takes a daemon's options and prints "given" and the answer for the ports
after -p and -f: started in the daemon's place it tells whether whoever starts the daemon holds its ports."""
import os
import socket
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness  # noqa: E402

IP_LOCAL_PORT_RANGE = 51   # linux/in.h, Linux 6.3; Python's socket module does not name it


def any_port_out_of(port):
    """a socket the kernel may give no port but this one"""
    s = socket.socket()
    try:
        s.setsockopt(socket.IPPROTO_IP, IP_LOCAL_PORT_RANGE, struct.pack("=I", port << 16 | port))
    except OSError as e:
        s.close()
        raise harness.Skip("the kernel narrows no socket's port range (IP_LOCAL_PORT_RANGE, Linux 6.3): %s" % e.strerror)
    return s


def given(port):
    """who is given the port when the kernel chooses: "bind" for a bind of port 0, "connect" for a connect"""
    got = []
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        for who, ask in (("bind", lambda s: s.bind(("127.0.0.1", 0))), ("connect", lambda s: s.connect(server.getsockname()))):
            with any_port_out_of(port) as s:
                try:
                    ask(s)
                    got.append(who)
                except OSError:
                    pass
    return got


def can_ask():
    """a harness.Skip on a kernel that cannot be asked, for a test that starts this program and reads what it says"""
    any_port_out_of(49152).close()


def of_options(options):
    """the ports after -p and -f among a daemon's options"""
    return [int(options[options.index(o) + 1]) for o in ("-p", "-f")]


if __name__ == "__main__":
    print("given", [given(port) for port in of_options(sys.argv)], flush=True)
