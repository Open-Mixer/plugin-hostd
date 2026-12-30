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

/** @file observe.h
 * @brief The daemon's own JACK client: it watches the live graph, it never makes a link or a move.
 *
 * The planner design v2.1, slice (a) "observe + plan, no moves" (§2.2): the daemon opens ONE JACK client of its own,
 * with no port, and takes the port-connect and the graph-order callbacks. A callback only marks the graph changed; the
 * supervision tick that exists for the watchdog takes the mark (observe_changed), snapshots the connections there
 * (observe_snapshot) and re-plans from them, logging the plan against what runs (no new timer, no poll of the server).
 * The edges between plugin clients are then read from the snapshot (observe_feeds): the live graph refines the
 * descriptor's provisional edge (descriptors_source).
 *
 * libjack is loaded with dlopen (JACK_SONAME, libjack.so.0: JACK2's, or PipeWire's through pw-jack), as the
 * qualification store's reader is (src/pqdb_load.c): a daemon with no libjack, or no server to open a client on, runs as
 * before and plans from the descriptors alone. Everything here is for the daemon's main thread, apart from the two
 * callbacks, which only store to an atomic flag.
 */

#ifndef OBSERVE_H
#define OBSERVE_H

/**
 * @brief Opens the daemon's client on the running server, once; a later call after a failure tries again.
 *
 * @param name the client's name (JackNoStartServer: no server is started for it)
 * @return 1 when the client is open and active (now or from an earlier call), 0 when it is not (no libjack, no server,
 *         no memory), the reason logged once per reason
 * @pre name is not NULL; main thread.
 * @post on 1 the two callbacks are set and the graph is marked changed, so the next observe_changed answers 1.
 */
int observe_start(const char *name);

/**
 * @brief Whether the client is open.
 *
 * @return 1 when observe_start succeeded and observe_finish has not run, 0 otherwise
 * @pre none.
 * @post nothing is written.
 */
int observe_open(void);

/**
 * @brief The sample rate of the running server, as the client read it when it opened.
 *
 * @return the rate in Hz, 0 with no client
 * @pre none.
 * @post nothing is written.
 */
int observe_rate(void);

/**
 * @brief The quantum of the running server, as the client read it when it opened or the server last changed it.
 *
 * @return the quantum in frames, 0 with no client
 * @pre none.
 * @post nothing is written.
 */
int observe_quantum(void);

/**
 * @brief Takes the mark a callback left: whether the graph changed since the last call.
 *
 * @return 1 once for any number of callbacks since the last call, 0 when none fired (and always 0 with no client)
 * @pre main thread.
 * @post the mark is clear.
 */
int observe_changed(void);

/**
 * @brief Reads the connections the server holds now into the snapshot observe_feeds answers from.
 *
 * @return the number of connections read (each from an output port to an input port), or -1 with no client or no memory,
 *         and then the snapshot is empty
 * @pre main thread.
 * @post the snapshot is the server's connections at the call, the earlier one freed.
 */
int observe_snapshot(void);

/**
 * @brief Whether the client named `from` feeds the client named `to` in the last snapshot.
 *
 * @param from the client whose output ports are looked at
 * @param to the client whose input ports are looked at
 * @return 1 when some output port of from connects to some input port of to; 0 when none does, both clients own a port
 *         in the snapshot and some port connects into an input port of to (it is fed, by another); -1 when the snapshot
 *         cannot say: no client, none taken, a client it does not hold, or a to that nothing feeds yet (a member
 *         being wired), and the caller keeps the edge it had
 * @pre from and to are not NULL.
 * @post nothing is written.
 */
int observe_feeds(const char *from, const char *to);

/**
 * @brief Closes the client and frees the snapshot.
 *
 * @pre nothing else calls the observer any more: the daemon's loop and sup_finish are over. Any one thread calls it (the
 *      daemon's is the one that closes its JACK clients, src/main.c).
 * @post observe_open answers 0.
 */
void observe_finish(void);

#endif
