/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/* The adds that were answered and whose plugin's files are not read yet: descriptors.c and descriptions.c keep one list
 * each. An add starts neither's reading, so neither its reply nor the command sent after it waits for a plugin's binary
 * to be hashed or for a store to be opened; the loop does that work when no command waits (src/main.c), and whoever asks
 * about the plugin before then has it done first. */

/** @file added.h
 * @brief The declarations of added.h.
 */

#ifndef PLUGIN_HOSTD_ADDED_H
#define PLUGIN_HOSTD_ADDED_H

#include <stdint.h>

/** @brief how long an add waits at most for a moment with no command: a controller that never pauses holds none back
 * longer */
#define ADDED_WAIT_MAX_MS   1000

/** @brief one add that waits */
typedef struct ADDED_T {
    char *uri;                  /**< the plugin as the add named it */
    int ask;                    /**< the add's ask word (descriptions.h); 0 where the list has none */
    int64_t at_ms;              /**< when it was noted (proc_now_ms) */
    struct ADDED_T *next;       /**< the one noted after it, or NULL */
} added_t;

/** @brief the adds that wait; all zero is none
 *
 * @invariant `oldest-first`: each names a plugin, and none was noted before the one ahead of it.
 */
typedef struct ADDED_LIST_T {
    added_t *first;             /**< the oldest, or NULL */
} added_list_t;

/** @brief notes an add; one that waits with the same words already is not noted twice
 *
 * @param[in,out] list the list.
 * @param uri the plugin as the add named it; the list keeps a copy.
 * @param ask the add's ask word.
 * @return 0, or -1 with the list as it was when memory runs out.
 */
int added_note(added_list_t *list, const char *uri, int ask);

/** @brief takes the oldest add of a plugin off the list
 *
 * @param[in,out] list the list.
 * @param uri the plugin, in any form an add or an instance names it; NULL for whichever plugin was added first.
 * @return the add, which the caller gives to added_free, or NULL when none waits.
 */
added_t *added_take(added_list_t *list, const char *uri);

/** @brief takes the oldest add off the list when its plugin's files may be read now
 *
 * @param[in,out] list the list.
 * @param quiet 1 when no command came for a tick: any add may go; 0 for only one that waited ADDED_WAIT_MAX_MS.
 * @return the add, which the caller gives to added_free, or NULL when none may go.
 */
added_t *added_due(added_list_t *list, int quiet);

/** @brief whether an add of a plugin waits
 *
 * @param list the list.
 * @param uri the plugin, in any form an add or an instance names it.
 * @return 1 while one does, else 0.
 */
int added_waits(const added_list_t *list, const char *uri);

/** @brief frees an add that was taken
 *
 * @param added the add, or NULL.
 */
void added_free(added_t *added);

/** @brief drops the adds that wait
 *
 * @param[in,out] list the list.
 */
void added_clear(added_list_t *list);

#endif
