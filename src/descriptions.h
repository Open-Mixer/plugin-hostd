/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/** @file descriptions.h
 * @brief The descriptions store as plugin-hostd reads it, and the ask for a plugin it does not hold.
 *
 * omx-panel docs/descriptions-store.md, section 7. Once an add is answered and no command waits (added.h), or when the
 * plugin's pages are asked for before that, the daemon reads the store entry of the plugin's key (its binary's SHA-256,
 * its format and uri, through libomx-panel-db) with the plugin's source as installed: a grouped
 * verdict's groups replace the declared pg:group for the LV2 pages, and anything else keeps the declared ones. The
 * daemon infers no group. A plugin no layer holds is asked for, once per key while the daemon runs: after the add's
 * scan, plugin-qualify-sync --plugin, omx-panel describe --plugin ... --store and the LV2 generators with that plugin's
 * --only run one after the other as children of the daemon, at nice 19, SCHED_IDLE and the idle I/O class, confined.
 * One ask runs at a time, in the order of the adds: the others wait, and one whose plugin no instance has any more when its
 * turn comes is dropped, to be made again by a later add. A program that fails, or takes more time or memory than it may,
 * is stopped with every process it started and its ask ends, the reason in the log; the plugin keeps its declared groups.
 * When the ask ends the entry is read again and description_changed tells the clients. description_get answers the key.
 * Never in a real-time path: every call reads files and takes locks; the daemon reads after an add and copies what it keeps.
 * This header names no type of the store's library: src/verbs.c and the fuzz harness that builds it include it, and need
 * no omx-panel header (the store's opener is src/descriptions_open.h).
 */

#ifndef PLUGIN_HOSTD_DESCRIPTIONS_H
#define PLUGIN_HOSTD_DESCRIPTIONS_H

#include <stddef.h>

/** @brief A port group of a store entry, copied: its symbol, its name and the symbols of its ports. */
typedef struct DESC_GROUP_T {
    char *symbol;       /**< the group's symbol */
    char *name;         /**< its name, a page's title */
    char **ports;       /**< the symbols of its ports */
    size_t nports;      /**< how many */
} desc_group_t;

/** @brief The groups of a grouped verdict, by display priority. */
typedef struct DESC_GROUPS_T {
    desc_group_t *group;    /**< the groups */
    size_t n;               /**< how many */
} desc_groups_t;

/** @brief add's ask word (plugin-hostd-protocol's PHD_ADD_ASK and PHD_ADD_NO_ASK). */
enum {
    DESC_ASK_DEFAULT = -1,  /**< none given: as ask_unknown says; auto asks when plugin-qualify-sync is installed */
    DESC_ASK_NO = 0,        /**< no-ask */
    DESC_ASK_YES = 1        /**< ask */
};

/**
 * @brief Reads the setting ask_unknown (plugin-hostd-protocol's PHD_ASK_UNKNOWN_MODES): the ask of an add with no last
 *        word. 1 asks as the word ask does, 0 as no-ask, auto as neither.
 *
 * @param setting the setting's word, one conf_check accepted
 */
void descriptions_ask_unknown(const char *setting);

/**
 * @brief The add of uri was answered: its store entry is read, and a plugin no layer holds asked for, at a
 *        descriptions_settle or when it is asked about.
 *
 * @param uri the plugin as the add named it
 * @param ask DESC_ASK_DEFAULT, DESC_ASK_NO or DESC_ASK_YES: the add's last word
 * @note Call after descriptors_add, so the ask waits for the plugin's scan.
 */
void descriptions_add(const char *uri, int ask);

/**
 * @brief Reads the store entry of the oldest add that waits.
 *
 * @param quiet 1 when no command waits; 0 reads only for one that waited ADDED_WAIT_MAX_MS (added.h)
 * @return 1 when an add left the list, else 0
 */
int descriptions_settle(int quiet);

/**
 * @brief The groups the store holds for the plugin, read after its add (now, when it still waits) or at the end of its
 *        ask.
 *
 * @param uri the plugin as the add named it, or as its instance keeps it (sup_instance_uri)
 * @return the groups, valid until the next add or tick; NULL when its entry has no grouped verdict, or no layer holds it
 */
const desc_groups_t *descriptions_groups(const char *uri);

/**
 * @brief description_get \<uri\>: "resp 0 \<sha256\> \<format\> \<uri\> \<layer\>", -529 when no layer holds it, -530
 *        while its ask waits or runs.
 *
 * @param uri the plugin as a client names it
 * @return the reply, malloc'd
 */
char *descriptions_get(const char *uri);

/**
 * @brief Reaps the child of the ask that runs when it ended, and starts its next program or ends the ask; stops one that
 *        takes too long or too much memory; with none running, starts the ask that waited longest.
 */
void descriptions_tick(void);

/** @brief Stops the ask that runs, with every process it started; the asks and the adds that wait ask nothing. */
void descriptions_finish(void);

#endif
