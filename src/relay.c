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

#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include <omx-contract/check.h>
#include <plugin-hostd-protocol/socket.h>
#include <plugin-hostd-protocol/surface.h>

#include "relay.h"

/* a worker line longer than this, with no NUL in it, is not a line of the protocol: it is dropped; the fuzz harness
 * (fuzz/fuzz_reply.c) builds the relay with a smaller one, so its inputs reach the drop */
#ifndef LINE_LIMIT
#define LINE_LIMIT (1024 * 1024)
#endif

/* the room for the lines the controller's socket does not take at once: two of the longest a worker may write, and KEPT_ROOM
 * bytes no worker's line takes, so an event of the daemon's own still finds its place when meters have filled the rest; the
 * fuzz harness builds the relay with less, so its inputs go round the ring */
#ifndef KEPT_ROOM
#define KEPT_ROOM ((size_t)64 * 1024)
#endif
#define QUEUE_ROOM (2 * (size_t)LINE_LIMIT + KEPT_ROOM)
/* how long the end of the daemon waits for the controller to take what is still queued */
#define FINISH_MS 500
/* the feedback connections taken before their controller's turn: any more wait in the kernel's backlog */
#define WAITING_MAX 8

typedef struct SOURCE_T {
    int fd;
    int eof;                    /* the worker closed it: not polled again, closed when the supervisor says so */
    int skip;                   /* the start of the line being read was dropped as too long: drop its end too */
    char *buf;
    size_t used, cap;
    /* the gestures the worker began and has not ended, each its line up to the last word */
    char **held;
    int nheld;
    /* the worker's last xruns line (PHD_EVENT_XRUNS), a cumulative count; counted is 0 until one was read */
    int counted;
    unsigned long long xruns;
    /* the instances the worker said abi_clobber of (PHD_EVENT_ABI_CLOBBER), not yet taken by the supervisor: each once,
     * as many as there are (a pool has no size limit by default) */
    int *abi;
    int nabi, capabi;
    /* the instances whose plugin moved a value of its own (a param_set line the worker wrote: a preset the plugin loaded, an
     * LFO, a knob on its own window), not yet taken by the supervisor: each once. The state the plugin holds now is not the
     * state the last checkpoint saved, so the supervisor checkpoints it */
    int *moved;
    int nmoved, capmoved;
} source_t;

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
/* the one line relay_watch waits for: the first a worker's feedback socket gives that starts with the prefix */
static struct {
    int fd;
    char *prefix;
    char *line;
} g_watch = { -1, NULL, NULL };
static pthread_cond_t g_watch_seen;
static pthread_once_t g_watch_once = PTHREAD_ONCE_INIT;
static pthread_t g_thread;
static int g_thread_up;
static volatile int g_stop;
static int g_listen = -1;
static int g_client = -1;
static int g_client_broken;
/* the lines that wait for the controller's socket, a ring: where its oldest byte is and how many it holds. A line goes in
 * whole or not at all, so nothing here ever waits for a controller that reads slowly or not at all */
static char g_queue[QUEUE_ROOM];
static size_t g_queue_at, g_queue_used;
/* the lines that found no room since the queue was last empty */
static unsigned long g_queue_dropped;
/* the feedback connections that wait for their controller's turn, the oldest first, and whether the controller served now
 * left, or ended its commands, before it opened its own. Only the daemon's main thread reads and writes them */
static int g_waiting[WAITING_MAX];
static int g_nwaiting;
static int g_without;
static int g_wake[2] = { -1, -1 };
static source_t *g_src;
static int g_nsrc, g_capsrc;
/* the abi_clobber and value-move reports kept in every source and not taken yet: the sum of their nabi and nmoved,
 * written under g_lock and read without it, so the supervisor's idle tick asks each worker only when one waits
 * (plugin-hostd#377: asking each of 96 workers every tick was most of the daemon's own CPU) */
static int g_reports;

/* the report count after a change of `delta` reports; g_lock is held */
static void reports_add(int delta)
{
    __atomic_store_n(&g_reports, g_reports + delta, __ATOMIC_RELEASE);
}

/* the report count checked against the sources and set to what they hold, said on stderr when it was not; g_lock is
 * held. Called where every source is walked anyway, so the check costs no walk of its own.
 * post: g_reports == the sum of nabi + nmoved over g_src */
static void reports_check(void)
{
    int i, held = 0;

    for (i = 0; i < g_nsrc; i++)
        held += g_src[i].nabi + g_src[i].nmoved;
    if (held != g_reports)
    {
        fprintf(stderr, "plugin-hostd: relay: %d reports counted, %d held; the count is set to what is held\n", g_reports,
                held);
        __atomic_store_n(&g_reports, held, __ATOMIC_RELEASE);
    }
}

/** The moment `ms` from now on CLOCK_MONOTONIC.
 * PRE: until is not NULL and ms is not negative.
 * POST: until is a time of day's form: less than a second in tv_nsec. */
static void in_ms(struct timespec *until, int ms)
{
    OMXC_PRE(until != NULL && ms >= 0);
    clock_gettime(CLOCK_MONOTONIC, until);
    until->tv_sec += ms / 1000;
    until->tv_nsec += (long)(ms % 1000) * 1000000L;
    if (until->tv_nsec >= 1000000000L)
    {
        until->tv_sec++;
        until->tv_nsec -= 1000000000L;
    }
    OMXC_POST(until->tv_nsec < 1000000000L);
}

static size_t (*g_prefix)(char *buf, size_t size);

void relay_set_prefix(size_t (*prefix)(char *buf, size_t size))
{
    g_prefix = prefix;
}

/** Ends the wait of the relay's thread, which looks at its sources and the queue again.
 * PRE: none (with no thread there is nobody to wake).
 * POST: none. */
static void wake(void)
{
    char c = 0;

    /* a full pipe means the thread is awake already */
    if (g_wake[1] >= 0 && write(g_wake[1], &c, 1) < 0)
        return;
}

/** The queue holds nothing any more, sent or not; the lines it had no room for are said once. g_lock is held.
 * PRE: none.
 * POST: the queue is empty and counts no dropped line. */
static void queue_empty(void)
{
    if (g_queue_dropped)
        fprintf(stderr, "plugin-hostd: relay: %lu feedback lines were dropped, the controller did not read them in time\n",
                g_queue_dropped);
    g_queue_at = g_queue_used = 0;
    g_queue_dropped = 0;
    OMXC_POST(g_queue_used == 0 && g_queue_dropped == 0);
}

/** `len` bytes behind the others in the queue. g_lock is held.
 * PRE: there is room for them.
 * POST: the queue holds them. */
static void queue_add(const char *bytes, size_t len)
{
    const size_t end = (g_queue_at + g_queue_used) % QUEUE_ROOM;
    const size_t first = QUEUE_ROOM - end < len ? QUEUE_ROOM - end : len;

    OMXC_PRE(len <= QUEUE_ROOM - g_queue_used);
    memcpy(g_queue + end, bytes, first);
    memcpy(g_queue, bytes + first, len - first);
    g_queue_used += len;
    OMXC_POST(g_queue_used <= QUEUE_ROOM);
}

/** What waits for the controller goes to it, as much as its socket takes now and no more: this never waits. g_lock is held.
 * PRE: a controller is connected and no send to it has failed.
 * POST: the queue is empty, or the socket takes nothing more now. A controller that is gone is marked broken: nothing more
 * goes to it until the next one opens its own connection. */
static void queue_flush(void)
{
    OMXC_PRE(g_client >= 0 && !g_client_broken);
    while (g_queue_used > 0)
    {
        const size_t part = QUEUE_ROOM - g_queue_at < g_queue_used ? QUEUE_ROOM - g_queue_at : g_queue_used;
        const ssize_t n = send(g_client, g_queue + g_queue_at, part, MSG_DONTWAIT | MSG_NOSIGNAL);

        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
            break;
        if (n <= 0)
        {
            g_client_broken = 1;
            queue_empty();
            break;
        }
        g_queue_at = (g_queue_at + (size_t)n) % QUEUE_ROOM;
        g_queue_used -= (size_t)n;
        if (g_queue_used == 0)
            queue_empty();
    }
    OMXC_POST(!g_client_broken || g_queue_used == 0);
}

/** One NUL-terminated line to the controller, whole or not at all, given in two parts (the second may be empty) so a line
 * the relay puts together is still one line. Under the session's seq every line is numbered once, also one that is not
 * sent: the gap is how the controller knows. g_lock is held.
 * PRE: both parts are given, an empty one as "".
 * POST: the line is sent or queued whole behind the others when a controller is connected and `kept` bytes of the queue stay
 * free, else it is dropped; the call never waited for the controller. */
static void send_parts(const char *first, size_t first_len, const char *second, size_t second_len, size_t kept)
{
    char head[32];
    const size_t head_len = g_prefix ? g_prefix(head, sizeof(head)) : 0;
    const size_t need = head_len + first_len + second_len + kept;
    const int waited = g_queue_used > 0;

    OMXC_PRE(first != NULL && second != NULL);
    if (g_client < 0 || g_client_broken)
        return;
    if (need > QUEUE_ROOM - g_queue_used)
        queue_flush();
    if (g_client_broken)
        return;
    if (need > QUEUE_ROOM - g_queue_used)
    {
        if (g_queue_dropped++ == 0)
            fprintf(stderr, "plugin-hostd: relay: the controller does not read its feedback port: lines are dropped\n");
        return;
    }
    queue_add(head, head_len);
    queue_add(first, first_len);
    queue_add(second, second_len);
    queue_flush();
    /* the thread waits for the socket to take the rest */
    if (!waited && g_queue_used > 0)
        wake();
    OMXC_POST(g_queue_used <= QUEUE_ROOM);
}

/** A line a worker wrote, to the controller as it is. g_lock is held.
 * PRE: line holds len bytes, its NUL among them.
 * POST: as send_parts, with the room of the daemon's own lines kept free. */
static void send_line(const char *line, size_t len)
{
    OMXC_PRE(len > 0 && line[len - 1] == '\0');
    send_parts(line, len, "", 0, KEPT_ROOM);
    OMXC_POST(g_queue_used <= QUEUE_ROOM);
}

/* a param_gesture line the worker wrote: a begin is held until its end; any other line is none of this */
static void gesture_seen(source_t *s, const char *line)
{
    size_t verb = strlen(PHD_EVENT_PARAM_GESTURE);
    const char *last = strrchr(line, ' ');
    int n, begin;

    if (strncmp(line, PHD_EVENT_PARAM_GESTURE, verb) || line[verb] != ' ' || !last || last == line + verb)
        return;
    begin = !strcmp(last + 1, PHD_GESTURE_BEGIN);
    if (!begin && strcmp(last + 1, PHD_GESTURE_END))
        return;
    for (n = 0; n < s->nheld; n++)
        if (strlen(s->held[n]) == (size_t)(last - line) && !strncmp(s->held[n], line, last - line))
            break;
    if (begin && n == s->nheld)
    {
        /* no memory for one more: the table keeps what it holds and this gesture is not remembered */
        char **held = realloc(s->held, (s->nheld + 1) * sizeof(char *));
        char *copy;

        if (held == NULL)
            return;
        s->held = held;
        copy = strndup(line, last - line);
        if (copy != NULL)
            s->held[s->nheld++] = copy;
    }
    else if (!begin && n < s->nheld)
    {
        free(s->held[n]);
        s->held[n] = s->held[--s->nheld];
    }
}

/* an xruns line the worker wrote: the word, a space and one whole number, nothing else; any other line is none of this. A
 * count that does not fit is no count either */
static void xruns_seen(source_t *s, const char *line)
{
    size_t word = strlen(PHD_EVENT_XRUNS);
    const char *digits = line + word + 1;
    unsigned long long count;
    char *end;

    if (strncmp(line, PHD_EVENT_XRUNS, word) || line[word] != ' ' || *digits < '0' || *digits > '9')
        return;
    errno = 0;
    count = strtoull(digits, &end, 10);
    if (errno != 0 || *end != '\0')
        return;
    s->xruns = count;
    s->counted = 1;
}

/* an abi_clobber line the worker wrote: the word, a space and the instance number first; the rest is the controller's to
 * read. The instance is kept for the supervisor until it takes it; past the table, none is kept */
static void abi_seen(source_t *s, const char *line)
{
    size_t word = strlen(PHD_EVENT_ABI_CLOBBER);
    const char *digits = line + word + 1;
    long id;
    char *end;

    if (strncmp(line, PHD_EVENT_ABI_CLOBBER, word) || line[word] != ' ' || !isdigit((unsigned char)*digits))
        return;
    id = strtol(digits, &end, 10);
    if (*end != ' ' || id > INT_MAX)
        return;
    for (int n = 0; n < s->nabi; n++)
        if (s->abi[n] == (int)id)
            return;
    if (s->nabi == s->capabi)
    {
        int cap = s->capabi ? 2 * s->capabi : 16, *grown = realloc(s->abi, (size_t)cap * sizeof(int));

        if (!grown)
        {
            fprintf(stderr, "plugin-hostd: out of memory: the abi_clobber of instance %ld is not kept, it is not isolated\n", id);
            return;
        }
        s->abi = grown;
        s->capabi = cap;
    }
    s->abi[s->nabi++] = (int)id;
    reports_add(1);
}

/* a param_set line the worker wrote: its instance is kept for the supervisor until it takes it; past memory, none is kept
 * (the next move of the same instance says it again) */
static void moved_seen(source_t *s, const char *line)
{
    size_t word = strlen(PHD_EVENT_PARAM_SET);
    const char *digits = line + word + 1;
    long id;
    char *end;

    if (strncmp(line, PHD_EVENT_PARAM_SET, word) || line[word] != ' ' || !isdigit((unsigned char)*digits))
        return;
    id = strtol(digits, &end, 10);
    if (*end != ' ' || id > INT_MAX)
        return;
    for (int n = 0; n < s->nmoved; n++)
        if (s->moved[n] == (int)id)
            return;
    if (s->nmoved == s->capmoved)
    {
        int cap = s->capmoved ? 2 * s->capmoved : 16, *grown = realloc(s->moved, (size_t)cap * sizeof(int));

        if (!grown)
            return;
        s->moved = grown;
        s->capmoved = cap;
    }
    s->moved[s->nmoved++] = (int)id;
    reports_add(1);
}

/* a line the watch waits for is kept; g_lock is held */
static void watch_seen(source_t *s, const char *line)
{
    if (g_watch.fd != s->fd || !g_watch.prefix || g_watch.line || strncmp(line, g_watch.prefix, strlen(g_watch.prefix)))
        return;
    g_watch.line = strdup(line);
    if (g_watch.line)
        pthread_cond_broadcast(&g_watch_seen);
}

/** The end of a held gesture, its line up to the last word and the word end, as one line of whatever length and one
 * sequence number; g_lock is held, so nothing is written between the two parts.
 * PRE: held is not NULL.
 * POST: none (as send_parts). */
static void gesture_end(const char *held)
{
    OMXC_PRE(held != NULL);
    send_parts(held, strlen(held), " " PHD_GESTURE_END, sizeof(" " PHD_GESTURE_END), 0);
}

/* a worker that is gone ends every gesture it held, so no control stays held at the controller; g_lock is held */
static void gestures_end(source_t *s)
{
    int n;

    for (n = 0; n < s->nheld; n++)
    {
        gesture_end(s->held[n]);
        free(s->held[n]);
    }
    free(s->held);
    s->held = NULL;
    s->nheld = 0;
}

static void drain(source_t *s);

/* an instance removed ends the gestures it held, once each, whichever worker held them; g_lock is held */
static void gestures_end_instance(source_t *s, int id)
{
    char prefix[48];
    size_t plen;
    int n = 0;

    snprintf(prefix, sizeof(prefix), "%s %d ", PHD_EVENT_PARAM_GESTURE, id);
    plen = strlen(prefix);
    while (n < s->nheld)
    {
        if (strncmp(s->held[n], prefix, plen))
        {
            n++;
            continue;
        }
        gesture_end(s->held[n]);
        free(s->held[n]);
        s->held[n] = s->held[--s->nheld];
    }
}

/* everything the worker has written so far, its complete lines sent in order; g_lock is held */
static void drain(source_t *s)
{
    for (;;)
    {
        ssize_t n;
        char *start, *nul;

        if (s->cap - s->used < 4096)
        {
            size_t cap = s->cap ? s->cap * 2 : 8192;
            char *buf = realloc(s->buf, cap);

            if (buf == NULL)
            {
                /* no memory to read the worker into: read it no more, as for a worker that closed it, and say so to
                 * the worker, whose writes now fail instead of blocking on a full socket; the socket stays open
                 * until the supervisor removes it */
                shutdown(s->fd, SHUT_RDWR);
                s->eof = 1;
                return;
            }
            s->buf = buf;
            s->cap = cap;
        }
        n = recv(s->fd, s->buf + s->used, s->cap - s->used, MSG_DONTWAIT);
        if (n < 0 && errno == EINTR)
            continue;
        if (n == 0 || (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK))
            s->eof = 1;
        if (n <= 0)
            return;
        s->used += n;
        start = s->buf;
        while ((nul = memchr(start, '\0', s->used - (start - s->buf))))
        {
            /* a line too long to relay is dropped whole: its end after a dropped start, or all of it at once */
            if (s->skip || (size_t)(nul - start) > LINE_LIMIT)
                s->skip = 0;
            else
            {
                send_line(start, nul - start + 1);
                gesture_seen(s, start);
                xruns_seen(s, start);
                abi_seen(s, start);
                moved_seen(s, start);
                watch_seen(s, start);
            }
            start = nul + 1;
        }
        s->used -= start - s->buf;
        memmove(s->buf, start, s->used);
        if (s->used > LINE_LIMIT)
        {
            s->used = 0;
            s->skip = 1;
        }
    }
}

/** The relay's thread: it reads every worker's feedback socket as soon as it holds something, and gives the controller what
 * its socket did not take at once.
 * PRE: arg is NULL: the thread takes nothing.
 * POST: g_stop was set. */
static void *relay_thread(void *arg)
{
    struct pollfd *pfd = NULL;
    int cap = 0, first = 0;

    OMXC_PRE(arg == NULL);
    while (!g_stop)
    {
        int n, count = 2, i, j;

        pthread_mutex_lock(&g_lock);
        if (cap < g_nsrc + 2)
        {
            struct pollfd *bigger = realloc(pfd, (g_nsrc + 16) * sizeof(*pfd));

            if (bigger)
            {
                pfd = bigger;
                cap = g_nsrc + 16;
            }
        }
        if (cap == 0)
        {
            /* no memory for even the wake-up: try again in a while */
            pthread_mutex_unlock(&g_lock);
            usleep(10000);
            continue;
        }
        pfd[0].fd = g_wake[0];
        pfd[0].events = POLLIN;
        /* the controller only while something waits for it; poll leaves an fd below 0 out */
        pfd[1].fd = g_queue_used > 0 ? g_client : -1;
        pfd[1].events = POLLOUT;
        /* with no memory for a bigger set, the sources that fit are read this round and the next ones on the next */
        for (j = 0; j < g_nsrc && count < cap; j++)
        {
            i = (first + j) % g_nsrc;
            if (!g_src[i].eof)
            {
                pfd[count].fd = g_src[i].fd;
                pfd[count].events = POLLIN;
                count++;
            }
        }
        first = g_nsrc ? (first + j) % g_nsrc : 0;
        pthread_mutex_unlock(&g_lock);

        n = poll(pfd, count, -1);
        if (n < 0)
            continue;
        if (pfd[0].revents)
        {
            char junk[64];

            while (read(g_wake[0], junk, sizeof(junk)) > 0)
                ;
        }
        pthread_mutex_lock(&g_lock);
        /* another controller may have come since: then this asks its socket, which costs nothing */
        if (pfd[1].revents && g_client >= 0 && !g_client_broken)
            queue_flush();
        for (i = 2; i < count; i++)
        {
            int k;

            if (!pfd[i].revents)
                continue;
            /* the supervisor may have closed it since: only a socket still in the table is read */
            for (k = 0; k < g_nsrc; k++)
                if (g_src[k].fd == pfd[i].fd && !g_src[k].eof)
                {
                    drain(&g_src[k]);
                    break;
                }
        }
        pthread_mutex_unlock(&g_lock);
    }
    free(pfd);
    OMXC_POST(g_stop);
    return NULL;
}

/** The socket relay_listen gives.
 * PRE: address is not NULL.
 * POST: the socket listens, and no connection accepted on it holds a short line back; or -1, none is left open and
 * errno says why, EINVAL for an address that is not one. */
static int listen_on(int port, const char *address)
{
    struct sockaddr_in addr;
    const int one = 1;
    int fd, err;

    OMXC_PRE(address != NULL);
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    errno = EINVAL;
    if (inet_pton(AF_INET, address, &addr.sin_addr) != 1)
        return -1;
    /* it never waits in accept: the callers wait in poll, with their own work to do meanwhile */
    fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0)
        return -1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    /* a connection takes it from the socket it was accepted on: a short answer goes out at once, and not when the client has
     * acknowledged the one before it, which a client that sent several commands together does up to 40 ms later */
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0 && listen(fd, SOMAXCONN) == 0)
        return fd;
    err = errno;
    close(fd);
    errno = err;
    OMXC_POST(errno != 0);
    return -1;
}

/** relay_listen of relay.h.
 * PRE: address and what are not NULL.
 * POST: the socket listens, or -1 is answered, the reason is on stderr and none is left open. */
int relay_listen(int port, const char *address, const char *what)
{
    struct in_addr parsed;
    int fd;

    OMXC_PRE(address != NULL && what != NULL);
    if (inet_pton(AF_INET, address, &parsed) != 1)
    {
        fprintf(stderr, "%s: '%s' is not an IPv4 address\n", what, address);
        return -1;
    }
    fd = listen_on(port, address);
    if (fd < 0)
        perror(what);
    OMXC_POST(fd >= -1);
    return fd;
}

/** Whether another socket has the port of `address`: nothing else that refuses it counts.
 * PRE: address is not NULL.
 * POST: 1 or 0; the socket opened to ask is closed again. */
static int port_taken(int port, const char *address)
{
    int fd;

    OMXC_PRE(address != NULL);
    fd = listen_on(port, address);
    OMXC_POST(fd >= -1);
    if (fd < 0)
        return errno == EADDRINUSE;
    close(fd);
    return 0;
}

/** relay_free_pair of relay.h.
 * PRE: address is not NULL.
 * POST: port, or one of the RELAY_PORT_PAIRS pairs from it on with both ports free. */
int relay_free_pair(int port, const char *address)
{
    int k;

    OMXC_PRE(address != NULL);
    for (k = 0; k < RELAY_PORT_PAIRS; k++)
        if (!port_taken(port + 2 * k, address) && !port_taken(port + 2 * k + 1, address))
            break;
    if (k == RELAY_PORT_PAIRS)
        k = 0;
    OMXC_POST(k >= 0 && k < RELAY_PORT_PAIRS);
    return port + 2 * k;
}

/** relay_start of relay.h.
 * PRE: address is not NULL when port is not 0, and the relay is not running.
 * POST: 0 with the thread running and the port, if any, listening; else -1. */
int relay_start(int port, const char *address)
{
    OMXC_PRE((!port || address != NULL) && !g_thread_up);
    if (pipe2(g_wake, O_NONBLOCK | O_CLOEXEC) != 0)
        return -1;
    if (port)
    {
        g_listen = relay_listen(port, address, "feedback port");
        if (g_listen < 0)
            return -1;
    }
    if (pthread_create(&g_thread, NULL, relay_thread, NULL) != 0)
        return -1;
    g_thread_up = 1;
    OMXC_POST(!port || g_listen >= 0);
    return 0;
}

/** The controller gets what is still queued as long as it takes it, for FINISH_MS at the most. g_lock is held.
 * PRE: the relay's thread has ended.
 * POST: the queue is empty: the controller took the rest, or did not in time. With nothing queued no clock was read. */
static void queue_finish(void)
{
    struct timespec until, now;

    OMXC_PRE(!g_thread_up);
    if (g_queue_used > 0)
    {
        in_ms(&until, FINISH_MS);
        do
        {
            struct pollfd p = { g_client, POLLOUT, 0 };

            if (poll(&p, 1, 10) > 0)
                queue_flush();
            clock_gettime(CLOCK_MONOTONIC, &now);
        } while (g_queue_used > 0 &&
                 (now.tv_sec < until.tv_sec || (now.tv_sec == until.tv_sec && now.tv_nsec < until.tv_nsec)));
    }
    queue_empty();
    OMXC_POST(g_queue_used == 0);
}

/** relay_finish of relay.h.
 * PRE: none (a relay that never started is finished too).
 * POST: no thread, no worker, no controller and no listening socket is left. */
void relay_finish(void)
{
    int i;

    if (g_thread_up)
    {
        g_stop = 1;
        wake();
        pthread_join(g_thread, NULL);
        g_thread_up = 0;
    }
    pthread_mutex_lock(&g_lock);
    for (i = 0; i < g_nsrc; i++)
    {
        close(g_src[i].fd);
        free(g_src[i].buf);
        free(g_src[i].abi);
        free(g_src[i].moved);
        gestures_end(&g_src[i]);
    }
    g_nsrc = 0;
    queue_finish();
    if (g_client >= 0)
        close(g_client);
    g_client = -1;
    while (g_nwaiting > 0)
        close(g_waiting[--g_nwaiting]);
    if (g_listen >= 0)
        close(g_listen);
    g_listen = -1;
    pthread_mutex_unlock(&g_lock);
    OMXC_POST(!g_thread_up && g_nsrc == 0 && g_client < 0 && g_listen < 0);
}

/** Takes the feedback connections that came since the last look, and closes those whose controller has closed them, or its
 * sending side, before its turn: a connection that is dead belongs to nobody who still waits for a line. One of a user who
 * is not served is closed by socket_accept, unread.
 * PRE: the feedback port listens.
 * POST: the waiting list holds what is left, the oldest first. 0, or -1 when a connection is there that cannot be taken now (no
 * file descriptor is free): it stays in the kernel's backlog, and the port stays readable. */
static int waiting_refresh(void)
{
    struct pollfd p[WAITING_MAX];
    int fd = 0, failed = 0, tries = WAITING_MAX, had, i;

    OMXC_PRE(g_listen >= 0);
    /* so many at most in one look, or a user who is not served and connects without end would hold the caller here */
    while (g_nwaiting < WAITING_MAX && tries-- > 0 && (fd >= 0 || errno == EACCES))
    {
        fd = socket_accept(g_listen);
        if (fd >= 0)
            g_waiting[g_nwaiting++] = fd;
        else
            failed = errno == EAGAIN || errno == EWOULDBLOCK || errno == EACCES ? 0 : -1;
    }
    for (had = 0; had < g_nwaiting; had++)
    {
        p[had].fd = g_waiting[had];
        p[had].events = POLLRDHUP;
        p[had].revents = 0;
    }
    if (had > 0 && poll(p, had, 0) > 0)
        for (i = g_nwaiting = 0; i < had; i++)
        {
            if (p[i].revents)
                close(p[i].fd);
            else
                g_waiting[g_nwaiting++] = p[i].fd;
        }
    OMXC_POST(g_nwaiting >= 0 && g_nwaiting <= WAITING_MAX);
    return failed;
}

/** relay_await_controller of relay.h.
 * PRE: running and tick are not NULL.
 * POST: the controller's connection is held, or it left without one, or there is no feedback port, or the daemon ends. */
void relay_await_controller(int command_fd, int tick_ms, volatile int *running, void (*tick)(void))
{
    OMXC_PRE(running != NULL && tick != NULL);
    while (*running && g_listen >= 0 && g_client < 0 && !g_without)
    {
        const int refused = waiting_refresh() < 0;
        /* with no file descriptor for the connection that waits, its port is left out for one tick: it would end every wait */
        struct pollfd p[2] = { { command_fd, POLLRDHUP, 0 }, { refused ? -1 : g_listen, POLLIN, 0 } };
        const int n = poll(p, 2, g_nwaiting > 0 ? 0 : tick_ms);

        /* the controller's own end first: the connection that waits is the next one's when this one is gone */
        if (n > 0 && p[0].revents)
            g_without = 1;
        else if (g_nwaiting > 0)
        {
            pthread_mutex_lock(&g_lock);
            g_client = g_waiting[0];
            g_client_broken = 0;
            pthread_mutex_unlock(&g_lock);
            memmove(g_waiting, g_waiting + 1, (size_t)--g_nwaiting * sizeof(g_waiting[0]));
        }
        else if (n == 0)
            tick();
    }
    OMXC_POST(!*running || g_listen < 0 || g_client >= 0 || g_without);
}

/** relay_controller_gone of relay.h.
 * PRE: none.
 * POST: no controller holds the feedback port, and what waited for the one that did is dropped. */
void relay_controller_gone(void)
{
    int waited;

    pthread_mutex_lock(&g_lock);
    waited = g_queue_used > 0;
    if (g_client >= 0)
    {
        if (!g_client_broken)
            queue_flush();
        close(g_client);
    }
    g_client = -1;
    queue_empty();
    pthread_mutex_unlock(&g_lock);
    g_without = 0;
    /* the thread waits for the closed connection to take more, and the controller sees no end before it lets it go */
    if (waited)
        wake();
    OMXC_POST(g_client < 0 && !g_without);
}

/** relay_event of relay.h.
 * PRE: line is not NULL.
 * POST: none (as send_parts). */
void relay_event(const char *line)
{
    OMXC_PRE(line != NULL);
    pthread_mutex_lock(&g_lock);
    send_parts(line, strlen(line) + 1, "", 0, 0);
    pthread_mutex_unlock(&g_lock);
}

int relay_add(int fd)
{
    if (fd < 0)
        return -1;
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
    pthread_mutex_lock(&g_lock);
    if (g_nsrc == g_capsrc)
    {
        int cap = g_capsrc ? g_capsrc * 2 : 16;
        source_t *src = realloc(g_src, cap * sizeof(source_t));

        if (src == NULL)
        {
            /* a socket left open and unread would block the worker on its next write: close it, so the write fails */
            pthread_mutex_unlock(&g_lock);
            fprintf(stderr, "relay: no memory to follow the feedback of fd %d\n", fd);
            close(fd);
            return -1;
        }
        g_src = src;
        g_capsrc = cap;
    }
    memset(&g_src[g_nsrc], 0, sizeof(source_t));
    g_src[g_nsrc++].fd = fd;
    pthread_mutex_unlock(&g_lock);
    wake();
    return 0;
}

int relay_xruns(int fd, unsigned long long *count)
{
    int i, counted = 0;

    pthread_mutex_lock(&g_lock);
    for (i = 0; i < g_nsrc; i++)
        if (g_src[i].fd == fd)
        {
            if (!g_src[i].eof)
                drain(&g_src[i]);
            counted = g_src[i].counted;
            if (counted)
                *count = g_src[i].xruns;
            break;
        }
    pthread_mutex_unlock(&g_lock);
    return counted;
}

int relay_abi_clobbers(int fd, int *ids, int max)
{
    int i, n = 0;

    pthread_mutex_lock(&g_lock);
    for (i = 0; i < g_nsrc; i++)
        if (g_src[i].fd == fd)
        {
            /* the relay thread reads the worker; reading it here too would read a worker no controller listens to */
            for (n = 0; n < g_src[i].nabi && n < max; n++)
                ids[n] = g_src[i].abi[n];
            /* what did not fit waits for the next call */
            memmove(g_src[i].abi, g_src[i].abi + n, (size_t)(g_src[i].nabi - n) * sizeof(int));
            g_src[i].nabi -= n;
            reports_add(-n);
            break;
        }
    pthread_mutex_unlock(&g_lock);
    return n;
}

int relay_param_moves(int fd, int *ids, int max)
{
    int i, n = 0;

    pthread_mutex_lock(&g_lock);
    for (i = 0; i < g_nsrc; i++)
        if (g_src[i].fd == fd)
        {
            for (n = 0; n < g_src[i].nmoved && n < max; n++)
                ids[n] = g_src[i].moved[n];
            memmove(g_src[i].moved, g_src[i].moved + n, (size_t)(g_src[i].nmoved - n) * sizeof(int));
            g_src[i].nmoved -= n;
            reports_add(-n);
            break;
        }
    pthread_mutex_unlock(&g_lock);
    return n;
}

int relay_reports_waiting(void)
{
    return __atomic_load_n(&g_reports, __ATOMIC_ACQUIRE) > 0;
}

static void watch_init(void)
{
    pthread_condattr_t attr;

    pthread_condattr_init(&attr);
    pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
    pthread_cond_init(&g_watch_seen, &attr);
    pthread_condattr_destroy(&attr);
}

int relay_watch(int fd, const char *prefix)
{
    char *copy = strdup(prefix);

    pthread_once(&g_watch_once, watch_init);
    if (!copy)
        return -1;
    pthread_mutex_lock(&g_lock);
    free(g_watch.prefix);
    free(g_watch.line);
    g_watch.fd = fd;
    g_watch.prefix = copy;
    g_watch.line = NULL;
    pthread_mutex_unlock(&g_lock);
    return 0;
}

/** relay_watched of relay.h.
 * PRE: ms is not negative.
 * POST: no watch is armed; the line answered is the caller's to free. */
char *relay_watched(int ms)
{
    struct timespec until;
    char *line;
    int i;

    OMXC_PRE(ms >= 0);
    pthread_once(&g_watch_once, watch_init);
    in_ms(&until, ms);
    pthread_mutex_lock(&g_lock);
    for (i = 0; ms > 0 && !g_watch.line && i < g_nsrc; i++)
        if (g_src[i].fd == g_watch.fd && !g_src[i].eof)
            drain(&g_src[i]);
    while (ms > 0 && g_watch.prefix && !g_watch.line)
        if (pthread_cond_timedwait(&g_watch_seen, &g_lock, &until) == ETIMEDOUT)
            break;
    line = g_watch.line;
    free(g_watch.prefix);
    g_watch.fd = -1;
    g_watch.prefix = NULL;
    g_watch.line = NULL;
    OMXC_POST(g_watch.prefix == NULL && g_watch.line == NULL);
    pthread_mutex_unlock(&g_lock);
    return line;
}

void relay_instance_gone(int id)
{
    int i;

    pthread_mutex_lock(&g_lock);
    for (i = 0; i < g_nsrc; i++)
    {
        if (!g_src[i].eof)
            drain(&g_src[i]);
        gestures_end_instance(&g_src[i], id);
        /* a report of the removed instance is not one of whatever takes its number next */
        for (int n = 0; n < g_src[i].nabi; n++)
            if (g_src[i].abi[n] == id)
            {
                g_src[i].abi[n--] = g_src[i].abi[--g_src[i].nabi];
                reports_add(-1);
            }
        for (int n = 0; n < g_src[i].nmoved; n++)
            if (g_src[i].moved[n] == id)
            {
                g_src[i].moved[n--] = g_src[i].moved[--g_src[i].nmoved];
                reports_add(-1);
            }
    }
    reports_check();
    pthread_mutex_unlock(&g_lock);
}

void relay_remove(int fd)
{
    int i;

    if (fd < 0)
        return;
    pthread_mutex_lock(&g_lock);
    for (i = 0; i < g_nsrc; i++)
        if (g_src[i].fd == fd)
        {
            if (!g_src[i].eof)
                drain(&g_src[i]);
            gestures_end(&g_src[i]);
            reports_add(-(g_src[i].nabi + g_src[i].nmoved));
            free(g_src[i].buf);
            free(g_src[i].abi);
            free(g_src[i].moved);
            g_src[i] = g_src[--g_nsrc];
            break;
        }
    reports_check();
    close(fd);
    pthread_mutex_unlock(&g_lock);
    wake();
}
