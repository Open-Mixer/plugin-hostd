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

/** @file qualify.h
 * @brief The qualify spool (R-112): one request per plugin that has no verdict, written whole beside the pin store.
 *
 * A request is written into the directory beside the pin store and announced on the feedback socket. The daemon runs
 * no probe, queue or judge and loads no plugin code; the service that watches the spool does the check, writes the
 * verdict into the qualification store and puts an answer beside the request. The kernel tells the daemon when that
 * answer lands (inotify): it asks for no file on its tick.
 */

#ifndef QUALIFY_H
#define QUALIFY_H

#include "writer.h"

/** @brief the suffix of the runner's answer to a request, beside it and otherwise of the same name (plugin-qualify-spool) */
#define QUALIFY_ANSWER_SUFFIX ".verdict"

/**
 * @brief The spool's directory, "\<the store's directory\>/qualify" (PHD_QUALIFY_SPOOL_DIR).
 *
 * @return the directory, or "" for a store with no path
 * @note Not thread-safe: call on the daemon's main thread.
 */
const char *qualify_dir(void);

/**
 * @brief Hands the request of a uri to the writer, unless one is asked or waits for its check.
 *
 * The writer writes a temporary file in the directory and renames it over the name, so the command loop never waits
 * on the disk. A request of an earlier run that has its answer already is asked anew: the runner checks no request that
 * has one, and the answer was about the files of then.
 *
 * @param uri the plugin's uri
 * @param done told on the loop when the request is on disk, with err 0 or the errno
 * @param arg passed to done
 * @return 1 when one was handed over, 0 when one was already asked, -1 when it could not be
 * @note Not thread-safe: call on the daemon's main thread.
 */
int qualify_request(const char *uri, writer_done_fn done, void *arg);

/**
 * @brief Whether a request of the uri is asked and not yet answered, on disk or on its way there.
 *
 * @param uri the plugin's uri
 * @return 1 when it is asked, else 0
 * @note Not thread-safe: call on the daemon's main thread.
 */
int qualify_asked(const char *uri);

/**
 * @brief The request of the uri is answered (the verdict landed, or the operator chose): it is removed, with the
 * runner's answer beside it.
 *
 * @param uri the plugin's uri
 * @return 1 when there was one, else 0
 * @note Not thread-safe: call on the daemon's main thread.
 */
int qualify_answered(const char *uri);

/**
 * @brief Whether the check of a request ended since the last call: the kernel said that its answer landed in the spool.
 *
 * No file is asked for: a call is one read of the kernel's list, empty while nothing landed. Of an answer that landed only
 * one thing counts here, whether the plugin crashed its check: the verdict is the store's.
 *
 * @return 1 when an answer landed, else 0
 * @note Not thread-safe: call on the daemon's main thread.
 */
int qualify_answer_landed(void);

/**
 * @brief The insert of a plugin with no verdict is held: it waits for the check from now on, unless it waited before.
 *
 * It waits until the check ends, whatever ended it, and two minutes at most from now, also when its check has not started
 * by then. Only a check the plugin crashed keeps it held.
 *
 * @param uri the plugin's uri
 * @return 0, or -1 with no memory: then the insert waits for a verdict or the operator
 * @note Not thread-safe: call on the daemon's main thread.
 */
int qualify_hold(const char *uri);

/**
 * @brief Whether the wait for the plugin's check is over with no crash of the plugin: with no verdict it runs alone.
 *
 * @param uri the plugin's uri
 * @return what ended it, for the log, a constant; NULL while it waits, when its plugin crashed the check and when it never
 *         waited
 * @note Not thread-safe: call on the daemon's main thread.
 */
const char *qualify_unanswered(const char *uri);

/**
 * @brief The program that checks the plugin starts: a wait that its time ends is told apart from one with no check at all.
 *
 * @param uri the plugin's uri, as an instance holds it
 * @note Not thread-safe: call on the daemon's main thread.
 */
void qualify_check_begun(const char *uri);

/**
 * @brief Whether the plugin crashed the check of its files as they are installed now.
 *
 * A crash of other files, which an update replaced since, is forgotten with its request, so that the new ones are asked for.
 *
 * @param uri the plugin's uri, whose pin holds its files as installed
 * @return 1 when it did, else 0
 * @note Not thread-safe: call on the daemon's main thread.
 */
int qualify_crashed(const char *uri);

/**
 * @brief The program that checks the plugin has ended, or could not run: a wait for it is over.
 *
 * @param uri the plugin's uri, as an instance holds it
 * @note Not thread-safe: call on the daemon's main thread.
 */
void qualify_check_over(const char *uri);

/**
 * @brief Whether a wait ended since the last call: its check did, or its time is up. Reads the clock, and no file.
 *
 * @return 1 when one did, else 0
 * @note Not thread-safe: call on the daemon's main thread.
 */
int qualify_wait_over(void);

/**
 * @brief The longest wait for a check, for the test builds.
 *
 * @param ms milliseconds; 0 for the daemon's own
 */
void qualify_use_wait(long long ms);

#endif
