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

/*
 * The daemon's own JACK client (observe.h): the planner design v2.1, slice (a). It has no port and no process callback,
 * so it runs nothing in the audio cycle; it only hears the server say that a link was made or broken and that the graph
 * was ordered again, and the supervision tick reads the links when it next runs.
 */

#include <dlfcn.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

#include <jack/jack.h>
#include <omx-contract/check.h>

#include "observe.h"

#ifndef JACK_SONAME
#define JACK_SONAME "libjack.so.0"
#endif

/* where JACK2 keeps its shared segments, and how their names begin */
#define JACK_SEGMENTS "/dev/shm/jack"

/* the libjack functions the client calls, resolved from JACK_SONAME */
static struct
{
    void *handle;
    jack_client_t *(*client_open)(const char *, jack_options_t, jack_status_t *, ...);
    int (*client_close)(jack_client_t *);
    int (*activate)(jack_client_t *);
    int (*set_port_connect_callback)(jack_client_t *, JackPortConnectCallback, void *);
    int (*set_graph_order_callback)(jack_client_t *, JackGraphOrderCallback, void *);
    const char **(*get_ports)(jack_client_t *, const char *, const char *, unsigned long);
    jack_port_t *(*port_by_name)(jack_client_t *, const char *);
    const char **(*port_get_all_connections)(const jack_client_t *, const jack_port_t *);
    void (*free)(void *);
    jack_nframes_t (*get_sample_rate)(jack_client_t *);
    jack_nframes_t (*get_buffer_size)(jack_client_t *);
    int (*set_buffer_size_callback)(jack_client_t *, JackBufferSizeCallback, void *);
} J;

static jack_client_t *g_client;
static atomic_int g_changed;
/* the server's rate, read when the client opened, and its quantum, which the server may change while the client is up
 * (the callback writes it, the planner reads it: docs/planner.md 7(e), the figures at the running rate and quantum) */
static int g_rate;
static atomic_int g_quantum;
/* the last reason a start failed, so a reason is logged once and not at every try */
static char g_why[160];

/* the snapshot: each connection as the client names of its two ends, and every client that owns a port */
typedef struct EDGE_T {
    char *from, *to;
} edge_t;
static edge_t *g_edge;
static int g_nedge;
static char **g_owner;
static int g_nowner;

/* resolves one function into *slot; 0, or -1 */
static int resolve(void *h, const char *name, void *slot)
{
    void *f = dlsym(h, name);

    if (!f)
        return -1;
    memcpy(slot, &f, sizeof(f));
    return 0;
}

static void say_once(const char *why)
{
    if (strcmp(g_why, why) == 0)
        return;
    snprintf(g_why, sizeof(g_why), "%s", why);
    fprintf(stderr, "plugin-hostd: the live graph is not observed: %s; plans read the descriptors alone\n", why);
}

/**
 * @brief Resolves the libjack functions the client calls, once.
 *
 * PRE: none: a second call finds them resolved.
 * POST: 0 with J.handle set and every function resolved, or -1 with J.handle NULL and the reason said once.
 */
static int load(void)
{
    void *h;

    if (J.handle)
        return 0;
    h = dlopen(JACK_SONAME, RTLD_NOW | RTLD_LOCAL);
    if (!h)
    {
        say_once(JACK_SONAME " cannot be loaded");
        return -1;
    }
    if (resolve(h, "jack_client_open", &J.client_open) || resolve(h, "jack_client_close", &J.client_close) ||
        resolve(h, "jack_activate", &J.activate) ||
        resolve(h, "jack_set_port_connect_callback", &J.set_port_connect_callback) ||
        resolve(h, "jack_set_graph_order_callback", &J.set_graph_order_callback) ||
        resolve(h, "jack_get_ports", &J.get_ports) || resolve(h, "jack_port_by_name", &J.port_by_name) ||
        resolve(h, "jack_port_get_all_connections", &J.port_get_all_connections) || resolve(h, "jack_free", &J.free) ||
        resolve(h, "jack_get_sample_rate", &J.get_sample_rate) || resolve(h, "jack_get_buffer_size", &J.get_buffer_size) ||
        resolve(h, "jack_set_buffer_size_callback", &J.set_buffer_size_callback))
    {
        dlclose(h);
        say_once(JACK_SONAME " lacks a function the observer calls");
        return -1;
    }
    J.handle = h;
    OMXC_POST(J.handle != NULL && J.set_buffer_size_callback != NULL);
    return 0;
}

/* the two callbacks: the server's notification thread, never the audio one; they only leave the mark */
static void on_connect(jack_port_id_t a, jack_port_id_t b, int connect, void *arg)
{
    (void)a;
    (void)b;
    (void)connect;
    (void)arg;
    atomic_store(&g_changed, 1);
}

static int on_graph_order(void *arg)
{
    (void)arg;
    atomic_store(&g_changed, 1);
    return 0;
}

/**
 * @brief The server changed its quantum: the planner reads the new one at its next figure.
 *
 * PRE: frames is above 0; called on the server's notification thread, never the audio one.
 * POST: the quantum kept is frames; 0, so the server goes on.
 */
static int on_buffer_size(jack_nframes_t frames, void *arg)
{
    const int quantum = (int)frames;

    (void)arg;
    OMXC_PRE(frames > 0);
    atomic_store(&g_quantum, quantum);
    OMXC_POST(quantum > 0);
    return 0;
}

int observe_rate(void)
{
    int rate = g_client ? g_rate : 0;

    OMXC_POST(rate >= 0 && (g_client || rate == 0));
    return rate;
}

int observe_quantum(void)
{
    int quantum = g_client ? atomic_load(&g_quantum) : 0;

    OMXC_POST(quantum >= 0 && (g_client || quantum == 0));
    return quantum;
}

/**
 * @brief Lets go of the server's shared memory in this process. JACK2 locks every segment it maps, in every client, for
 * the thread of the audio cycle; the observer has no such thread, and locked pages are memory held in the daemon's
 * name. A page the client reads again comes back by itself, for these are maps of the server's own segments.
 *
 * PRE: the client is active, so that every segment it needs is mapped.
 * POST: no page of the segments mapped so far is locked by this process, as far as the kernel let it (a client that comes
 *       later adds its semaphore, one page); nothing is done on a server that maps none (PipeWire).
 */
static void segments_let_go(void)
{
    FILE *maps = fopen("/proc/self/maps", "re");
    char *line = NULL;
    size_t cap = 0;

    OMXC_PRE(J.handle != NULL);
    while (maps && getline(&line, &cap, maps) > 0)
    {
        void *from, *to;

        if (!strstr(line, " " JACK_SEGMENTS) || sscanf(line, "%p-%p", &from, &to) != 2)
            continue;
        OMXC_INVARIANT((char *)to > (char *)from);
        /* dropped only when unlocked: the kernel refuses to drop a locked page */
        if (munlock(from, (size_t)((char *)to - (char *)from)) == 0)
            madvise(from, (size_t)((char *)to - (char *)from), MADV_DONTNEED);
    }
    free(line);
    if (maps)
        fclose(maps);
    OMXC_POST(J.handle != NULL);
}

int observe_start(const char *name)
{
    jack_status_t status = 0;
    jack_client_t *c;

    OMXC_PRE(name != NULL);
    if (g_client)
        return 1;
    if (load() != 0)
        return 0;
    c = J.client_open(name, JackNoStartServer, &status);
    if (!c)
    {
        char why[96];

        snprintf(why, sizeof(why), "no JACK server to open a client on (status 0x%x)", (unsigned)status);
        say_once(why);
        return 0;
    }
    if (J.set_port_connect_callback(c, on_connect, NULL) != 0 || J.set_graph_order_callback(c, on_graph_order, NULL) != 0 ||
        J.set_buffer_size_callback(c, on_buffer_size, NULL) != 0 || J.activate(c) != 0)
    {
        J.client_close(c);
        say_once("the server refused the observer's callbacks");
        return 0;
    }
    g_rate = (int)J.get_sample_rate(c);
    atomic_store(&g_quantum, (int)J.get_buffer_size(c));
    segments_let_go();
    g_client = c;
    g_why[0] = '\0';
    atomic_store(&g_changed, 1);
    fprintf(stderr, "plugin-hostd: the live graph is observed (client %s)\n", name);
    OMXC_POST(observe_open());
    return 1;
}

int observe_open(void)
{
    return g_client != NULL;
}

int observe_changed(void)
{
    return g_client && atomic_exchange(&g_changed, 0);
}

/* a port's client: the name before the first colon, malloc'd */
static char *client_of(const char *port)
{
    const char *colon = strchr(port, ':');

    return colon ? strndup(port, (size_t)(colon - port)) : strdup(port);
}

static void snapshot_free(void)
{
    int k;

    for (k = 0; k < g_nedge; k++)
    {
        free(g_edge[k].from);
        free(g_edge[k].to);
    }
    for (k = 0; k < g_nowner; k++)
        free(g_owner[k]);
    free(g_edge);
    free(g_owner);
    g_edge = NULL;
    g_owner = NULL;
    g_nedge = g_nowner = 0;
}

/* adds a client to the owners, once; -1 for no memory */
static int owner_add(const char *port)
{
    char *c = client_of(port), **grown;
    int k;

    if (!c)
        return -1;
    for (k = 0; k < g_nowner; k++)
        if (!strcmp(g_owner[k], c))
        {
            free(c);
            return 0;
        }
    grown = realloc(g_owner, (g_nowner + 1) * sizeof(char *));
    if (!grown)
    {
        free(c);
        return -1;
    }
    g_owner = grown;
    g_owner[g_nowner++] = c;
    return 0;
}

int observe_snapshot(void)
{
    const char **all, **outs;
    int k, failed = 0;

    snapshot_free();
    if (!g_client)
        return -1;
    all = J.get_ports(g_client, NULL, NULL, 0);
    for (k = 0; all && all[k] && !failed; k++)
        failed = owner_add(all[k]) != 0;
    if (all)
        J.free(all);
    outs = failed ? NULL : J.get_ports(g_client, NULL, NULL, JackPortIsOutput);
    for (k = 0; outs && outs[k] && !failed; k++)
    {
        jack_port_t *port = J.port_by_name(g_client, outs[k]);
        const char **to = port ? J.port_get_all_connections(g_client, port) : NULL;
        int j;

        for (j = 0; to && to[j] && !failed; j++)
        {
            edge_t *grown = realloc(g_edge, (g_nedge + 1) * sizeof(edge_t));

            if (!grown)
            {
                failed = 1;
                break;
            }
            g_edge = grown;
            g_edge[g_nedge].from = client_of(outs[k]);
            g_edge[g_nedge].to = client_of(to[j]);
            g_nedge++;
            failed = !g_edge[g_nedge - 1].from || !g_edge[g_nedge - 1].to;
        }
        if (to)
            J.free(to);
    }
    if (outs)
        J.free(outs);
    if (failed)
    {
        snapshot_free();
        return -1;
    }
    return g_nedge;
}

static int owns(const char *client)
{
    int k;

    for (k = 0; k < g_nowner; k++)
        if (!strcmp(g_owner[k], client))
            return 1;
    return 0;
}

int observe_feeds(const char *from, const char *to)
{
    int k, fed = 0;

    if (!g_client || !owns(from) || !owns(to))
        return -1;
    for (k = 0; k < g_nedge; k++)
        if (!strcmp(g_edge[k].to, to) && strcmp(g_edge[k].from, to) != 0)
        {
            if (!strcmp(g_edge[k].from, from))
                return 1;
            fed = 1;
        }
    return fed ? 0 : -1;
}

void observe_finish(void)
{
    OMXC_PRE(!g_client || J.handle != NULL);
    snapshot_free();
    if (g_client)
        J.client_close(g_client);
    g_client = NULL;
    g_rate = 0;
    atomic_store(&g_quantum, 0);
    OMXC_POST(!observe_open() && g_nedge == 0 && g_nowner == 0);
}
