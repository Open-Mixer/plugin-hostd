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

/** @file relay.h
 * @brief The daemon's feedback port, and the workers' feedback read on a thread of its own and written to it.
 *
 * PHD_RELAY in \<plugin-hostd-protocol/surface.h\>. The daemon's own events and the workers' lines share one writer under one
 * lock, so no two lines are ever cut into each other. Unless a function says otherwise it takes that lock and may be
 * called from any thread.
 */

#ifndef RELAY_H
#define RELAY_H

#include <stddef.h>

/**
 * @brief Sets the function that writes what every feedback line starts with; none until set.
 *
 * The function writes the prefix NUL-terminated in buf (the session's "#\<n\> " under seq) and is called under the
 * relay's lock, once for each line sent, also for a line that cannot be sent.
 *
 * @param prefix writes the prefix into buf, of room size, and returns its length; NULL for none
 * @note Not thread-safe: the pointer is set without the lock; call before any worker's socket is added.
 */
void relay_set_prefix(size_t (*prefix)(char *buf, size_t size));

/**
 * @brief A TCP socket that listens on `port` of `address`: the command port's and the feedback port's.
 *
 * It never blocks in accept (the callers wait in poll, beside their own work) and is closed on exec.
 *
 * @param port the port
 * @param address the IPv4 address to listen on
 * @param what what the port is called in a message on stderr
 * @return the socket, or -1 when there is none or the address or the port cannot be taken: the reason is on stderr
 * @pre address and what are not NULL.
 */
int relay_listen(int port, const char *address, const char *what);

/** How many pairs of ports relay_free_pair looks at. */
#define RELAY_PORT_PAIRS 16

/**
 * @brief The first of the pairs port and port + 1, port + 2 and port + 3, ... of which `address` has both free.
 *
 * A daemon that was given no port takes it, so the daemons of two sound servers on one machine need no setting. Nothing
 * holds the pair on return: one that is taken in between is a port relay_listen cannot take.
 *
 * @param port the first pair's command port
 * @param address the IPv4 address to listen on
 * @return the pair's command port; `port` when RELAY_PORT_PAIRS pairs are taken or it is not the ports that refuse, so
 *         relay_listen says the reason
 * @pre address is not NULL.
 * @post no port is held.
 */
int relay_free_pair(int port, const char *address);

/**
 * @brief Listens on `port`, 0 for none, and starts the thread that reads the workers.
 *
 * @param port the feedback port, or 0 for none
 * @param address the IPv4 address to listen on; read when port is not 0
 * @return 0, or -1 when the pipe, the socket, the address, the bind or the thread fails
 * @pre address is not NULL when port is not 0. Called once.
 * @note Not thread-safe: call on the daemon's main thread, before any other relay function but relay_set_prefix.
 */
int relay_start(int port, const char *address);
/**
 * @brief Stops the thread and closes every worker's feedback socket, the controllers' and the listening socket.
 *
 * Every gesture a worker held is ended at the controller before its connection is closed. A controller that has not read
 * everything yet gets half a second for the rest, not more.
 *
 * @note Not thread-safe: call on the daemon's main thread, once no other thread calls the relay.
 */
void relay_finish(void);

/**
 * @brief Waits for the controller served now to open the feedback port, as mod-host does before its first command.
 *
 * The two connections of a controller come alone and nothing in them says whose they are, so the oldest feedback connection
 * that is still open is the controller's. One that was closed before its turn is nobody's: it is dropped, and never given to
 * a controller that would then wait for lines that go nowhere.
 *
 * It returns at once when there is no feedback port or the controller's connection is held already. Else it waits until one
 * is there, until the controller has closed its command connection or its sending side (its commands then run, and no line goes
 * out until it is gone), or until *running goes to 0. The daemon's own work goes on meanwhile: tick is called every tick_ms.
 *
 * @param command_fd the controller's command connection
 * @param tick_ms how long to wait between two calls of tick
 * @param running the daemon's running flag
 * @param tick the daemon's idle tick; it does not call this function
 * @pre running and tick are not NULL.
 * @note Call on the daemon's main thread: the listening socket and the connections that wait are read without the lock.
 */
void relay_await_controller(int command_fd, int tick_ms, volatile int *running, void (*tick)(void));

/**
 * @brief Closes the feedback connection of a controller that went away; the next controller opens its own.
 *
 * What it had not read yet is dropped with it.
 *
 * @note Call on the daemon's main thread, once the controller's command connection is over.
 */
void relay_controller_gone(void);

/**
 * @brief Sends one line of the daemon's own, an event, to the controller.
 *
 * The line goes whole, with its NUL, or not at all: nothing is sent when no controller holds the feedback port or a
 * send to it has failed. The call never waits for the controller: what its socket does not take at once is kept, in order,
 * and goes out as soon as the controller reads. One that does not read loses the lines there is no more room for: the
 * workers' first, the daemon's own events only when they too have filled what is kept for them. Under seq the numbers of the
 * lost lines are missing.
 *
 * @param line the line
 * @pre line is not NULL.
 */
void relay_event(const char *line);

/**
 * @brief Takes a worker's feedback socket: it is set non-blocking and read from now on.
 *
 * @param fd the socket
 * @return 0; -1 for an fd below 0, or when there is no memory to follow it: the socket is closed then, so the worker's
 *         writes fail instead of blocking, and the caller no longer holds it
 */
int relay_add(int fd);

/**
 * @brief Closes a worker's feedback socket: what the worker wrote before it is read and sent first.
 *
 * Every gesture the worker held is ended at the controller. An fd below 0 does nothing; an fd the relay does not
 * follow is closed all the same.
 *
 * @param fd the socket
 */
void relay_remove(int fd);

/**
 * @brief The last xruns count (PHD_EVENT_XRUNS) the worker of this feedback socket wrote, read up to now.
 *
 * The count is the worker's own, cumulative since it started.
 *
 * @param fd the worker's feedback socket
 * @param[out] count the count, written on 1 only
 * @return 1, or 0 when it has written none since the socket was added (a worker that counted no xrun writes none) or
 *         the relay does not follow the socket
 * @pre count is not NULL.
 */
int relay_xruns(int fd, unsigned long long *count);

/**
 * @brief The instances the worker of this feedback socket said abi_clobber of (PHD_EVENT_ABI_CLOBBER) since the last
 *        call.
 *
 * Only what the relay's thread has read so far is given. Each is given once, and what did not fit waits for the next
 * call. An instance removed meanwhile (relay_instance_gone) is not given.
 *
 * @param fd the worker's feedback socket
 * @param[out] ids up to max instance ids
 * @param max the room in ids
 * @return the number written to ids
 * @pre ids holds room for max ids.
 */
int relay_abi_clobbers(int fd, int *ids, int max);

/**
 * @brief The instances whose plugin moved a value of its own since the last call, as relay_abi_clobbers gives them.
 *
 * A plugin moved a value when the worker of this feedback socket wrote a PHD_EVENT_PARAM_SET line for the instance.
 *
 * @param fd the worker's feedback socket
 * @param[out] ids up to max instance ids, each once; what did not fit waits for the next call
 * @param max the room in ids
 * @return the number written to ids
 * @pre ids holds room for max ids.
 */
int relay_param_moves(int fd, int *ids, int max);

/**
 * @brief Whether any worker's abi_clobber or value-move report waits to be taken by relay_abi_clobbers or
 *        relay_param_moves.
 *
 * It takes no lock and walks no socket, so an idle tick asks it first and asks each worker only when it says 1
 * (plugin-hostd#377). A report the relay's thread reads after it answered 0 is seen at the next call.
 *
 * @return 1 when one waits, 0 when none does
 * @post 0 means every relay_abi_clobbers and relay_param_moves would have returned 0 at the moment it read the count.
 */
int relay_reports_waiting(void);

/**
 * @brief Arms the one watch there is on a feedback socket: the first line its worker writes from now on that starts with
 *        prefix (a watch armed before is dropped). The line still goes to the controller.
 *
 * @param fd the worker's feedback socket
 * @param prefix what the watched line starts with
 * @return 0, or -1 when there is no memory to watch
 */
int relay_watch(int fd, const char *prefix);

/**
 * @brief Waits for the watched line, then disarms the watch.
 *
 * @param ms how long to wait; 0 only disarms
 * @return the line, malloc'd, or NULL when none came
 */
char *relay_watched(int ms);

/**
 * @brief Ends at the controller every gesture a removed instance held, once, whichever worker the instance was on.
 *
 * What each worker wrote so far is read and sent first, and the abi_clobber and value-move reports of the instance
 * that were not taken yet are dropped.
 *
 * @param id the instance
 */
void relay_instance_gone(int id);

#endif
