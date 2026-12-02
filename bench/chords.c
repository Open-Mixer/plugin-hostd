/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * bench/chords.c: a JACK client with one MIDI output that plays the same five-note chord again and again, so an
 * instrument under bench/worker_profile.py renders voices while it is measured (plugin-hostd#377). A measurement aid,
 * not a test; built and run by bench/worker-profile.sh.
 *
 *   chords <client name> <period seconds> <held seconds>
 *
 * Every period a note-on of each note of CHORD at velocity 96, a note-off of each after <held> seconds. The notes sit in
 * the middle of the keyboard, outside the keys the Pianoteq demo silences.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */
#include <assert.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#include <jack/jack.h>
#include <jack/midiport.h>

static const unsigned char CHORD[] = {60, 64, 67, 71, 74};
#define CHORD_N (sizeof(CHORD) / sizeof(CHORD[0]))

static jack_port_t *g_out;
static jack_nframes_t g_period, g_held, g_pos;
static volatile sig_atomic_t g_stop;

/* put a note event of every chord note at frame 0 of the block; pre: buf is this block's cleared MIDI buffer */
static void chord(void *buf, unsigned char status)
{
    for (size_t i = 0; i < CHORD_N; i++)
    {
        jack_midi_data_t *ev = jack_midi_event_reserve(buf, 0, 3);

        if (!ev)
            return;
        ev[0] = status;
        ev[1] = CHORD[i];
        ev[2] = status == 0x90 ? 96 : 0;
    }
}

/* the process callback: real-time safe, no allocation; post: g_pos advanced by nframes modulo the period */
static int process(jack_nframes_t nframes, void *arg)
{
    void *buf = jack_port_get_buffer(g_out, nframes);

    (void)arg;
    jack_midi_clear_buffer(buf);
    if (g_pos < nframes)
        chord(buf, 0x90);
    else if (g_pos >= g_held && g_pos - g_held < nframes)
        chord(buf, 0x80);
    g_pos = (g_pos + nframes) % g_period;
    return 0;
}

static void stop(int sig)
{
    (void)sig;
    g_stop = 1;
}

int main(int argc, char **argv)
{
    jack_client_t *c;
    double period, held;
    jack_nframes_t rate;

    if (argc != 4 || (period = atof(argv[2])) <= 0 || (held = atof(argv[3])) <= 0 || held >= period)
    {
        fprintf(stderr, "usage: chords <client name> <period s> <held s>, 0 < held < period\n");
        return 2;
    }
    c = jack_client_open(argv[1], JackNoStartServer, NULL);
    if (!c)
    {
        fprintf(stderr, "chords: no JACK server\n");
        return 1;
    }
    rate = jack_get_sample_rate(c);
    g_period = (jack_nframes_t)(period * rate);
    g_held = (jack_nframes_t)(held * rate);
    assert(g_held < g_period);
    g_out = jack_port_register(c, "out", JACK_DEFAULT_MIDI_TYPE, JackPortIsOutput, 0);
    if (!g_out || jack_set_process_callback(c, process, NULL) || jack_activate(c))
    {
        fprintf(stderr, "chords: the port or the activation failed\n");
        jack_client_close(c);
        return 1;
    }
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    printf("chords ready\n");
    fflush(stdout);
    while (!g_stop)
        pause();
    jack_client_close(c);
    return 0;
}
