/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/*
 * A virtual MIDI 2.0 device that plays a file: an ALSA sequencer client in UMP MIDI 2.0 mode whose one port is
 * connected to <client:port>, and which plays every line "<ms> <w0 hex> <w1 hex>" of <file> through a queue of its
 * own, each packet at its time after the start. Made from omx-clap-core's tests/ump_seq_send.c (plugin-hostd#363),
 * whose sequence is fixed.
 *
 *   ump_play <client:port>|- <file>
 *
 * With "-" it connects to nothing itself: whoever subscribes to its port gets the packets (PipeWire's sequencer bridge
 * takes every new port, and so makes this device a MIDI input of its JACK graph). UMP_PLAY_WAIT_MS (default 0) is how
 * long it waits, its port made, before it starts to play: the time a router needs to take the new keyboard.
 *
 * Prints "start <CLOCK_MONOTONIC seconds>": the time the packet of ms 0 is scheduled at (LEAD ms after the queue
 * starts), so a recorder on the same machine can place the packets in its own time.
 */
#include <alsa/asoundlib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define LEAD_MS 200u

int main(int argc, char **argv)
{
    snd_seq_t *seq;
    snd_seq_addr_t dest;
    struct timespec now, wait;
    unsigned ms, last = 0, w0, w1;
    int port, queue, n = 0;
    FILE *f;

    if (argc != 3 || !(f = fopen(argv[2], "r")))
    {
        fprintf(stderr, "usage: %s <client:port> <file>\n", argv[0]);
        return 2;
    }
    if (snd_seq_open(&seq, "default", SND_SEQ_OPEN_DUPLEX, 0) < 0)
    {
        fprintf(stderr, "ump_play: no ALSA sequencer\n");
        return 1;
    }
    if (snd_seq_set_client_midi_version(seq, SND_SEQ_CLIENT_UMP_MIDI_2_0) < 0)
    {
        fprintf(stderr, "ump_play: the sequencer refuses a UMP client\n");
        return 1;
    }
    snd_seq_set_client_name(seq, "omx-ump-keyboard");
    port = snd_seq_create_simple_port(seq, "out", SND_SEQ_PORT_CAP_READ | SND_SEQ_PORT_CAP_SUBS_READ,
                                      SND_SEQ_PORT_TYPE_MIDI_GENERIC | SND_SEQ_PORT_TYPE_APPLICATION);
    queue = snd_seq_alloc_queue(seq);
    if (port < 0 || queue < 0)
    {
        fprintf(stderr, "ump_play: no port or queue\n");
        return 1;
    }
    if (strcmp(argv[1], "-") == 0)
        ;
    else if (snd_seq_parse_address(seq, &dest, argv[1]) < 0 || snd_seq_connect_to(seq, port, dest.client, dest.port) < 0)
    {
        fprintf(stderr, "ump_play: cannot connect to %s\n", argv[1]);
        return 1;
    }
    if (getenv("UMP_PLAY_WAIT_MS"))
    {
        unsigned w = (unsigned)atoi(getenv("UMP_PLAY_WAIT_MS"));

        wait.tv_sec = w / 1000u;
        wait.tv_nsec = (w % 1000u) * 1000000L;
        nanosleep(&wait, NULL);
    }
    snd_seq_start_queue(seq, queue, NULL);
    snd_seq_drain_output(seq);
    clock_gettime(CLOCK_MONOTONIC, &now);
    printf("start %.6f\n", now.tv_sec + now.tv_nsec / 1e9 + LEAD_MS / 1000.0);
    fflush(stdout);
    while (fscanf(f, "%u %x %x", &ms, &w0, &w1) == 3)
    {
        snd_seq_ump_event_t ev;
        unsigned at_ms = ms + LEAD_MS;
        snd_seq_real_time_t at = { at_ms / 1000u, (at_ms % 1000u) * 1000000u };
        uint32_t words[2] = { w0, w1 };

        memset(&ev, 0, sizeof(ev));
        snd_seq_ev_set_source(&ev, port);
        snd_seq_ev_set_subs(&ev);
        snd_seq_ev_schedule_real(&ev, queue, 0, &at);
        snd_seq_ev_set_ump_data(&ev, words, sizeof(words));
        if (snd_seq_ump_event_output(seq, &ev) < 0)
        {
            fprintf(stderr, "ump_play: packet %d refused\n", n);
            return 1;
        }
        // the output pool is small: hand the kernel what is written every few packets
        if (++n % 16 == 0)
            snd_seq_drain_output(seq);
        if (ms > last)
            last = ms;
    }
    snd_seq_drain_output(seq);
    snd_seq_sync_output_queue(seq);
    wait.tv_sec = (last + LEAD_MS + 300u) / 1000u;
    wait.tv_nsec = ((last + LEAD_MS + 300u) % 1000u) * 1000000L;
    nanosleep(&wait, NULL);
    printf("played %d packets, last at %u ms\n", n, last);
    snd_seq_close(seq);
    return 0;
}
