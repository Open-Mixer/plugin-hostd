/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * plugin-hostd is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * plugin-hostd is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with plugin-hostd.  If not, see <http://www.gnu.org/licenses/>.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/* src/relay.c when memory runs out. The relay is built for this test with its realloc calls renamed to
 * relay_test_realloc (see the Makefile), so the test decides which allocation fails. A worker's feedback socket the
 * relay cannot follow must not stay open and unread: the worker would block on its next write into a full socket. */

#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <linux/sockios.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include <plugin-hostd-protocol/surface.h>

#include "relay.h"

static int failures, checks;

/* how many reallocs succeed before the next one fails; -1 is never */
static volatile int g_fail_after = -1;
/* how many reallocs were refused */
static volatile int g_refused;

void *relay_test_realloc(void *ptr, size_t size);

void *relay_test_realloc(void *ptr, size_t size)
{
    if (g_fail_after == 0)
    {
        __atomic_add_fetch(&g_refused, 1, __ATOMIC_SEQ_CST);
        return NULL;
    }
    if (g_fail_after > 0)
        g_fail_after--;
    return realloc(ptr, size);
}

static void check(int ok, const char *what)
{
    checks++;
    if (!ok)
    {
        failures++;
        printf("FAIL relay: %s\n", what);
    }
}

static int fd_open(int fd)
{
    return fcntl(fd, F_GETFD) != -1 || errno != EBADF;
}

/* the worker's end of its feedback socket: write until the relay's end is gone (EPIPE or ECONNRESET), or until the
 * socket is full and stays full (EAGAIN for `ms`), which is the worker blocked */
static int worker_writes_until(int fd, int ms)
{
    char chunk[4096];
    struct timespec start, now;

    memset(chunk, 'x', sizeof(chunk));
    chunk[sizeof(chunk) - 1] = '\0';
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (;;)
    {
        ssize_t n = send(fd, chunk, sizeof(chunk), MSG_NOSIGNAL | MSG_DONTWAIT);

        if (n < 0 && (errno == EPIPE || errno == ECONNRESET))
            return 0;
        if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK)
            return -2;
        clock_gettime(CLOCK_MONOTONIC, &now);
        if ((now.tv_sec - start.tv_sec) * 1000 + (now.tv_nsec - start.tv_nsec) / 1000000 > ms)
            return -1;
        if (n < 0)
            usleep(1000);
    }
}

/* the relay has read everything the worker wrote to `fd`'s peer, within `ms` */
static int read_within(int fd, int ms)
{
    int waited, queued = -1;

    for (waited = 0; waited <= ms; waited++)
    {
        if (ioctl(fd, SIOCOUTQ, &queued) == 0 && queued == 0)
            return 1;
        usleep(1000);
    }
    return 0;
}

/* no memory for the relay's table (the caller has armed the failure): relay_add says so, and the socket is closed, so the worker is not left writing
 * into a socket no one reads */
static void table_allocation_fails(void)
{
    int sv[2], waited;

    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) != 0)
    {
        check(0, "socketpair");
        return;
    }
    check(relay_add(sv[0]) != 0, "relay_add answers a failure when its table cannot grow");
    /* the thread is refused its poll set too before memory comes back: one refusal is relay_add's, the next its */
    for (waited = 0; waited < 2000 && __atomic_load_n(&g_refused, __ATOMIC_SEQ_CST) < 2; waited++)
        usleep(1000);
    check(g_refused >= 2, "the relay's thread asked for its poll set while there was no memory");
    g_fail_after = -1;
    check(!fd_open(sv[0]), "the feedback socket it could not follow is closed");
    check(worker_writes_until(sv[1], 500) == 0, "the worker's write fails at once instead of filling the socket");
    close(sv[1]);
}

/* positive control: with memory, the socket is followed and stays open, and the worker can write to it */
static void table_allocation_succeeds(int *kept)
{
    int sv[2];

    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) != 0)
    {
        check(0, "socketpair");
        return;
    }
    check(relay_add(sv[0]) == 0, "positive control: relay_add follows a socket when it has the memory");
    check(fd_open(sv[0]), "positive control: the socket it follows stays open");
    check(send(sv[1], "ok", 3, MSG_NOSIGNAL | MSG_DONTWAIT) == 3, "positive control: the worker's write goes through");
    check(read_within(sv[1], 2000), "positive control: the relay's thread, given memory again, reads what the worker wrote");
    kept[0] = sv[0];
    kept[1] = sv[1];
}

/* no memory to read the worker into: the relay stops reading it and says so to the worker, whose writes fail
 * instead of blocking; the socket itself stays the supervisor's to close */
static void read_buffer_allocation_fails(void)
{
    int sv[2];

    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) != 0)
    {
        check(0, "socketpair");
        return;
    }
    /* the table and the thread's poll set have room from the control above, so the next realloc is the read
     * buffer's; reaching it also shows the thread came back once there was memory */
    g_fail_after = 0;
    check(relay_add(sv[0]) == 0, "relay_add follows the socket (its table needs no memory)");
    check(worker_writes_until(sv[1], 2000) == 0, "the worker's writes fail once the relay cannot read it, they do not block");
    g_fail_after = -1;
    check(fd_open(sv[0]), "the socket stays open until the supervisor removes it");
    relay_remove(sv[0]);
    close(sv[1]);
}

/* `lines`, each with its NUL, from the worker's end, read by the relay within `ms` */
static int worker_says(int fd, const char *const *lines, int n, int ms)
{
    int k;

    for (k = 0; k < n; k++)
        if (send(fd, lines[k], strlen(lines[k]) + 1, MSG_NOSIGNAL) != (ssize_t)strlen(lines[k]) + 1)
            return 0;
    return read_within(fd, ms);
}

/* the idle tick asks the workers for their reports only when relay_reports_waiting says one waits (plugin-hostd#377):
 * it must say so for every report kept, and stop once each was taken, dropped with its instance, or dropped with its
 * socket; a count that stayed up would only cost the walk, one that fell to 0 too soon would lose a report */
static void reports_are_counted(void)
{
    const char *const both[] = { PHD_EVENT_PARAM_SET " 3 gain 0.5", PHD_EVENT_ABI_CLOBBER " 4 rbx" };
    const char *const moved5[] = { PHD_EVENT_PARAM_SET " 5 gain 0.5" };
    const char *const other[] = { PHD_EVENT_XRUNS " 2" };
    int sv[2], ids[4];

    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) != 0)
    {
        check(0, "socketpair");
        return;
    }
    check(!relay_reports_waiting(), "no report waits before a worker wrote one");
    check(relay_add(sv[0]) == 0, "relay_add follows the socket");
    check(worker_says(sv[1], other, 1, 2000) && !relay_reports_waiting(), "a line that is no report is not counted");
    check(worker_says(sv[1], both, 2, 2000) && relay_reports_waiting(), "a value move and an abi_clobber wait");
    check(relay_param_moves(sv[0], ids, 4) == 1 && ids[0] == 3, "the value move is taken");
    check(relay_reports_waiting(), "the abi_clobber still waits once the move was taken");
    check(relay_abi_clobbers(sv[0], ids, 4) == 1 && ids[0] == 4, "the abi_clobber is taken");
    check(!relay_reports_waiting(), "none waits once both were taken");
    check(worker_says(sv[1], moved5, 1, 2000) && relay_reports_waiting(), "a move of instance 5 waits");
    relay_instance_gone(5);
    check(!relay_reports_waiting(), "the report of a removed instance is not counted");
    check(relay_param_moves(sv[0], ids, 4) == 0, "and is not given");
    check(worker_says(sv[1], moved5, 1, 2000) && relay_reports_waiting(), "a move waits again");
    relay_remove(sv[0]);
    check(!relay_reports_waiting(), "the reports of a removed socket are not counted");
    close(sv[1]);
}

/* a listener on 127.0.0.1:port, as another program's; -1 when it is taken */
static int hold(int port)
{
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);

    if (fd >= 0 && (bind(fd, (struct sockaddr *)&a, sizeof(a)) != 0 || listen(fd, 1) != 0))
    {
        close(fd);
        return -1;
    }
    return fd;
}

/* the pair a daemon with no port given takes: passed over for either of its ports, and never past the last pair */
static void free_pair(void)
{
    int fds[2 * RELAY_PORT_PAIRS], base = 0, k, n, tries;

    /* a run of ports that are all free, held here; one another program has starts the search again elsewhere. Below the ports
     * the kernel gives to clients (32768 on): the closed connections of the tests before this one keep many of those taken. */
    for (tries = 0, n = 0; tries < 200 && n < 2 * RELAY_PORT_PAIRS; tries++)
    {
        base = 20000 + (getpid() + tries) % 300 * 2 * RELAY_PORT_PAIRS;
        for (n = 0; n < 2 * RELAY_PORT_PAIRS && (fds[n] = hold(base + n)) >= 0; n++)
            ;
        if (n < 2 * RELAY_PORT_PAIRS)
            for (k = 0; k < n; k++)
                close(fds[k]);
    }
    if (n < 2 * RELAY_PORT_PAIRS)
    {
        check(0, "no run of free ports to test the pairs on");
        return;
    }
    check(relay_free_pair(base, "127.0.0.1") == base, "with every pair taken the first is given, so its refusal is the one told");
    close(fds[2 * RELAY_PORT_PAIRS - 2]);
    check(relay_free_pair(base, "127.0.0.1") == base, "a pair with one port taken is no pair");
    close(fds[2 * RELAY_PORT_PAIRS - 1]);
    check(relay_free_pair(base, "127.0.0.1") == base + 2 * RELAY_PORT_PAIRS - 2, "the last pair is looked at");
    close(fds[2]);
    close(fds[3]);
    check(relay_free_pair(base, "127.0.0.1") == base + 2, "the first free pair is the one given");
    close(fds[0]);
    check(relay_free_pair(base, "127.0.0.1") == base + 2, "a feedback port that is taken passes its pair over");
    close(fds[1]);
    check(relay_free_pair(base, "127.0.0.1") == base, "the pair asked for is given when it is free");
    check(relay_free_pair(base, "192.0.2.1") == base, "an address that is not this machine's is not a taken port");
    for (k = 4; k < 2 * RELAY_PORT_PAIRS - 2; k++)
        close(fds[k]);
}

int main(void)
{
    int kept[2] = { -1, -1 };

    /* no memory from the start: the relay's thread gets none for its poll set either, and must wait for some */
    g_fail_after = 0;
    if (relay_start(0, NULL) != 0)
    {
        printf("FAIL relay: relay_start\n");
        return 1;
    }
    free_pair();
    table_allocation_fails();
    table_allocation_succeeds(kept);
    read_buffer_allocation_fails();
    reports_are_counted();
    if (kept[0] >= 0)
    {
        relay_remove(kept[0]);
        close(kept[1]);
    }
    relay_finish();
    printf("relay: %d checks, %s\n", checks, failures ? "FAILED" : "ok");
    return failures ? 1 : 0;
}
