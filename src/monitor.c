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

/* The client "mod-monitor" (monitor.h says what for). */

#include <dlfcn.h>
#include <jack/jack.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include <omx-contract/check.h>

#include "monitor.h"

#ifndef JACK_SONAME
#define JACK_SONAME "libjack.so.0"
#endif

/* the name and the ports are mod-host's: MOD UI and Zynthian write them */
#define MONITOR_CLIENT "mod-monitor"
/* the feature MOD UI switches as it connects */
#define MOD_UI_FEATURE "processing"
#define MONITOR_SIDES 2
#define MONITOR_PORT_SIZE 64
/* mod-host's own switch: with this file, one side alone is heard on both */
#define MONO_COPY_FILE "/data/jack-mono-copy"

/* the libjack functions the client calls, resolved from JACK_SONAME */
static struct
{
    void *handle;
    jack_client_t *(*client_open)(const char *, jack_options_t, jack_status_t *, ...);
    int (*client_close)(jack_client_t *);
    int (*activate)(jack_client_t *);
    void (*on_shutdown)(jack_client_t *, JackShutdownCallback, void *);
    int (*set_process_callback)(jack_client_t *, JackProcessCallback, void *);
    int (*set_graph_order_callback)(jack_client_t *, JackGraphOrderCallback, void *);
    jack_port_t *(*port_register)(jack_client_t *, const char *, const char *, unsigned long, unsigned long);
    void *(*port_get_buffer)(jack_port_t *, jack_nframes_t);
    int (*port_connected)(const jack_port_t *);
    jack_port_t *(*port_by_name)(jack_client_t *, const char *);
    int (*connect)(jack_client_t *, const char *, const char *);
} J;

static jack_client_t *g_client;
static jack_port_t *g_in[MONITOR_SIDES], *g_out[MONITOR_SIDES];
static atomic_int g_fed[MONITOR_SIDES]; /* whether an input has a connection, kept only for the mono copy */
static atomic_int g_gone;               /* the server the client was opened on has gone */
static int g_mono;
/* the last reason an open failed, so a reason is logged once and not at every link */
static char g_why[160];

/**
 * @brief Finds one libjack function.
 *
 * PRE: h is an open library and slot is a function pointer's place.
 * POST: 0 with the function in slot, or -1 with slot as it was.
 */
static int resolve(void *h, const char *name, void *slot)
{
    void *f;

    OMXC_PRE(h != NULL && name != NULL && slot != NULL);
    f = dlsym(h, name);
    if (!f)
        return -1;
    memcpy(slot, &f, sizeof(f));
    OMXC_POST(memcmp(slot, &f, sizeof(f)) == 0);
    return 0;
}

/**
 * @brief Logs why the client is not up, when the last reason was another.
 *
 * PRE: why is a text shorter than g_why.
 * POST: g_why is why.
 */
static void say_once(const char *why)
{
    OMXC_PRE(why != NULL && strlen(why) < sizeof(g_why));
    if (strcmp(g_why, why) == 0)
        return;
    snprintf(g_why, sizeof(g_why), "%s", why);
    fprintf(stderr, "plugin-hostd: no client " MONITOR_CLIENT ": %s\n", why);
    OMXC_POST(strcmp(g_why, why) == 0);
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
        resolve(h, "jack_activate", &J.activate) || resolve(h, "jack_on_shutdown", &J.on_shutdown) ||
        resolve(h, "jack_set_process_callback", &J.set_process_callback) ||
        resolve(h, "jack_set_graph_order_callback", &J.set_graph_order_callback) ||
        resolve(h, "jack_port_register", &J.port_register) || resolve(h, "jack_port_get_buffer", &J.port_get_buffer) ||
        resolve(h, "jack_port_connected", &J.port_connected) || resolve(h, "jack_port_by_name", &J.port_by_name) ||
        resolve(h, "jack_connect", &J.connect))
    {
        dlclose(h);
        say_once(JACK_SONAME " lacks a function it calls");
        return -1;
    }
    J.handle = h;
    OMXC_POST(J.handle != NULL && J.connect != NULL);
    return 0;
}

/**
 * @brief The audio thread: each input to its output. An input with no connection reads as silence, by JACK's own rule.
 *
 * PRE: the ports are registered.
 * POST: 0, and every output holds this period's sound.
 */
static int on_process(jack_nframes_t frames, void *arg)
{
    const float *in[MONITOR_SIDES];
    int n;

    (void)arg;
    OMXC_RT_PRE(g_in[0] && g_in[1] && g_out[0] && g_out[1]);
    for (n = 0; n < MONITOR_SIDES; n++)
        in[n] = J.port_get_buffer(g_in[n], frames);
    if (g_mono && atomic_load(&g_fed[0]) != atomic_load(&g_fed[1]))
        in[0] = in[1] = in[atomic_load(&g_fed[0]) ? 0 : 1];
    for (n = 0; n < MONITOR_SIDES; n++)
        memcpy(J.port_get_buffer(g_out[n], frames), in[n], sizeof(float) * frames);
    OMXC_RT_POST(n == MONITOR_SIDES);
    return 0;
}

/**
 * @brief Notes which inputs have a connection, for the mono copy.
 *
 * PRE: the inputs are registered.
 * POST: 0, and g_fed holds 0 or 1 for each input.
 */
static int on_graph_order(void *arg)
{
    int n;

    (void)arg;
    OMXC_PRE(g_in[0] && g_in[1]);
    for (n = 0; n < MONITOR_SIDES; n++)
        atomic_store(&g_fed[n], J.port_connected(g_in[n]) > 0);
    OMXC_POST(n == MONITOR_SIDES);
    return 0;
}

/**
 * @brief The server went.
 *
 * PRE: none.
 * POST: the client counts as down.
 */
static void on_shutdown(void *arg)
{
    (void)arg;
    atomic_store(&g_gone, 1);
    OMXC_POST(!monitor_open());
}

/**
 * @brief Connects the outputs to the first two of the sound card, where mod-host connects its own.
 *
 * PRE: c is active.
 * POST: each output is connected to a playback port the server has; a server with no such port has no connection.
 */
static void connect_playback(jack_client_t *c)
{
    char from[MONITOR_PORT_SIZE], to[MONITOR_PORT_SIZE];
    int n;

    OMXC_PRE(c != NULL && J.connect != NULL);
    for (n = 1; n <= MONITOR_SIDES; n++)
    {
        snprintf(from, sizeof(from), MONITOR_CLIENT ":out_%d", n);
        snprintf(to, sizeof(to), "system:playback_%d", n);
        if (J.port_by_name(c, to))
            J.connect(c, from, to);
    }
    OMXC_POST(n == MONITOR_SIDES + 1);
}

/**
 * @brief Opens the client and connects its outputs.
 *
 * PRE: no client of this process is up.
 * POST: the client is up, or none is and the reason is said once.
 */
static void start(void)
{
    jack_status_t status = 0;
    jack_client_t *c;
    char name[MONITOR_PORT_SIZE];
    int n, ok = 1;

    OMXC_PRE(!g_client);
    if (load() != 0)
        return;
    c = J.client_open(MONITOR_CLIENT, JackNoStartServer | JackUseExactName, &status);
    if (!c)
    {
        /* jackd's libjack puts "server error" in the place of every reason, a taken name included */
        say_once((status & JackNameNotUnique) ? "another program has a client of that name, which is left to it"
                                              : "no JACK server answers, or another program has a client of that name");
        return;
    }
    for (n = 0; n < MONITOR_SIDES; n++)
    {
        snprintf(name, sizeof(name), "in_%d", n + 1);
        g_in[n] = J.port_register(c, name, JACK_DEFAULT_AUDIO_TYPE, JackPortIsInput, 0);
        snprintf(name, sizeof(name), "out_%d", n + 1);
        g_out[n] = J.port_register(c, name, JACK_DEFAULT_AUDIO_TYPE, JackPortIsOutput, 0);
        atomic_store(&g_fed[n], 0);
        ok = ok && g_in[n] && g_out[n];
    }
    g_mono = access(MONO_COPY_FILE, F_OK) == 0;
    atomic_store(&g_gone, 0);
    J.on_shutdown(c, on_shutdown, NULL);
    if (!ok || J.set_process_callback(c, on_process, NULL) != 0 ||
        (g_mono && J.set_graph_order_callback(c, on_graph_order, NULL) != 0) || J.activate(c) != 0)
    {
        J.client_close(c);
        say_once("the server refused its ports or its callbacks");
        return;
    }
    g_client = c;
    g_why[0] = '\0';
    connect_playback(c);
    fprintf(stderr, "plugin-hostd: the client " MONITOR_CLIENT " is up, for the controller that connects to it\n");
    OMXC_POST(monitor_open());
}

/**
 * @brief The client is up, or its reason was said.
 *
 * PRE: a controller uses it.
 * POST: monitor_open(), or g_why says why not.
 */
static void want(void)
{
    OMXC_PRE(!monitor_open() || g_client);
    if (monitor_open())
        return;
    monitor_finish(); /* one whose server has gone is closed before the next is opened */
    start();
    OMXC_POST(monitor_open() || g_why[0]);
}

void monitor_for_link(const char *line)
{
    int named;

    OMXC_PRE(line != NULL);
    named = strstr(line, " " MONITOR_CLIENT ":") != NULL;
    if (named)
        want();
    OMXC_POST(!named || monitor_open() || g_why[0]);
}

void monitor_for_feature(const char *feature)
{
    int mod_ui;

    OMXC_PRE(feature != NULL);
    mod_ui = !strcmp(feature, MOD_UI_FEATURE);
    if (mod_ui)
        want();
    OMXC_POST(!mod_ui || monitor_open() || g_why[0]);
}

int monitor_open(void)
{
    int up = g_client != NULL && !atomic_load(&g_gone);

    OMXC_POST(!up || J.handle != NULL);
    return up;
}

void monitor_finish(void)
{
    OMXC_PRE(!g_client || J.handle != NULL);
    if (g_client)
        J.client_close(g_client);
    g_client = NULL;
    OMXC_POST(!monitor_open());
}
