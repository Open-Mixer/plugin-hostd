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

/** @file claim.h
 * @brief One daemon for each sound server: the daemon claims the server its workers open, and a second one does not start.
 *
 * The daemon says which plugin runs in which worker, and it can only say so for the workers it knows. Two of them on one
 * server put the same plugins on the same cores and give the same names to their clients, so the second one is refused
 * and told the first one's process and port: whoever wanted it connects to that one.
 *
 * The server is named as the client library names it, so two spellings of one server are one claim:
 * - JACK: the server of JACK_DEFAULT_SERVER, and "default" when that is not set, for this user (for every user when
 *   JACK_PROMISCUOUS_SERVER is set).
 * - PipeWire: the socket a client connects to, found as libpipewire finds it (PIPEWIRE_REMOTE, PIPEWIRE_RUNTIME_DIR,
 *   XDG_RUNTIME_DIR, /run/pipewire), as its real path. When no socket answers yet it is the first that would be tried.
 *
 * The claim is a record lock on a file of /dev/shm, where JACK keeps what its clients share. Such a lock is the process's
 * own: no worker inherits it, and the kernel drops it when the daemon ends, however it ends. A daemon that is ending has
 * closed its ports and still has workers on the server: it says so in the file, and the next daemon waits for its end
 * instead of being refused.
 */

#ifndef CLAIM_H
#define CLAIM_H

#include <stddef.h>
#include <sys/types.h>

/** The exit status of a daemon whose sound server has one already: EX_TEMPFAIL. */
#define CLAIM_EXIT_HELD 75

/** Who holds a server. */
typedef struct CLAIM_HOLDER_T {
    pid_t pid;  /**< its process, 0 when it cannot be seen from here (another container) */
    int port;   /**< its command port, -1 when it wrote none */
} claim_holder_t;

/** The answers of claim_take. */
enum {
    CLAIM_TAKEN,    /**< this process holds the server until it ends */
    CLAIM_HELD,     /**< another one does */
    CLAIM_FAILED    /**< the claim could not be made: errno says why */
};

/**
 * @brief The name of the sound server a client of this process would open.
 *
 * @param out where the name goes: "jack:<name>", or "pipewire:<path of the socket>"
 * @param size the size of out
 * @param shared set to 1 when daemons of other users may open the same server, else 0
 * @return 0, or -1 when the name does not fit
 * @pre out and shared are not NULL, size is above 0; called before the daemon starts a thread.
 * @post on 0 out is a name that is not empty; no client is opened and nothing is written.
 */
int claim_server(char *out, size_t size, int *shared);

/**
 * @brief Claims a sound server for this process, until it ends.
 *
 * @param server the name claim_server gave
 * @param shared whether daemons of other users claim it too, as claim_server said
 * @param port the command port this daemon is to be reached at
 * @param holder who holds it already, set with CLAIM_HELD only
 * @return CLAIM_TAKEN, CLAIM_HELD or CLAIM_FAILED
 * @pre server and holder are not NULL, server is not empty; called once.
 * @post the holder is waited for, 10 seconds at most, only when it is ending (claim_leave). On CLAIM_TAKEN every other process that claims this server is refused until this one ends; a child of this
 *       process holds nothing. Otherwise nothing is held.
 */
int claim_take(const char *server, int shared, int port, claim_holder_t *holder);

/**
 * @brief Claims the sound server of this daemon, or says on stderr why it does not start.
 *
 * @param port the command port this daemon is to be reached at
 * @return 0 to start, CLAIM_EXIT_HELD when the server has a daemon, EXIT_FAILURE when it could not be claimed
 * @pre port is not negative; called once, before the daemon opens a store, a port or a worker.
 * @post with 0 the server is this daemon's until it ends; otherwise one line of stderr names the server and, when it is
 *       held, the process and the port of the daemon that has it.
 */
int claim_start(int port);

/**
 * @brief Says that this daemon is ending, so the next one on its server waits for the end instead of being refused.
 *
 * @pre the claim was taken by claim_take or claim_start; the ports are still open, so no one who saw them closed can be
 *      refused.
 * @post the claim is still held, until the process ends.
 */
void claim_leave(void);

#endif
