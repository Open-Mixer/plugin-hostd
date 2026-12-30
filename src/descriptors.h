/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/* The scanned descriptors of the plugins a controller adds: descriptor_dir, the scan an add runs
 * in a child of its own, and descriptor_get; the panel the same scan files under the descriptor's name, and panel_get.
 * A descriptor describes a plugin; it gates no load, so no add waits for its scan or is refused by it, and no command
 * sent after the add waits for the scan to start (added.h). */

/** @file descriptors.h
 * @brief The declarations of descriptors.h.
 */

#ifndef PLUGIN_HOSTD_DESCRIPTORS_H
#define PLUGIN_HOSTD_DESCRIPTORS_H

#include <limits.h>

#include "conf.h"

/** @brief resolves descriptor_dir, makes it when missing and tries a write in it
 *
 * An empty setting is the default of protocol.h. The resolved paths are written back into conf, which is kept for
 * the scans. The probe is asked which scanner is installed; its answer is not waited for here (descriptors_ready).
 *
 * @param[in,out] conf the configuration; it must outlive the scans.
 * @return SUCCESS, or OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP with the key, the path and why on stderr.
 */
int descriptors_init(conf_t *conf);

/** @brief whether it is known which scanner is installed, or that the probe does not say
 *
 * A descriptor another scanner wrote does not count: the plugin is scanned again (omx-contract docs/descriptors.md, `scan`).
 * Until the answer is there the adds keep waiting for their scans, so that no add's tick waits for it; descriptor_get and
 * panel_get wait for it, three seconds from the daemon's start at most.
 *
 * @return 1 when it is, else 0
 */
int descriptors_ready(void);

/** @brief notes a plugin whose add was answered: its scan starts at a descriptors_settle, or when it is asked about
 *
 * The scan starts unless the plugin's files have a descriptor of the installed scanner or a scan of them runs.
 *
 * @param uri the plugin.
 */
void descriptors_add(const char *uri);

/** @brief starts the scan of the oldest add that waits
 *
 * @param quiet 1 when no command waits; 0 starts only one that waited ADDED_WAIT_MAX_MS (added.h).
 * @return 1 when an add left the list, else 0.
 */
int descriptors_settle(int quiet);

/** @brief reaps the scans that ended: a descriptor is named and moved into place, a failure is recorded */
void descriptors_tick(void);

/** @brief the answer of descriptor_get
 *
 * @param uri the plugin.
 * @return resp 0 "<path>", or the code of protocol.h; malloc'd, the caller frees it.
 */
char *descriptors_get(const char *uri);

/** @brief the answer of panel_get
 *
 * @param uri the plugin.
 * @return resp 0 "<path>" of the panel filed under the descriptor's name, or the code of protocol.h; malloc'd, the
 *         caller frees it.
 */
char *descriptors_panel_get(const char *uri);

/**
 * @brief The key a plugin is held by in the descriptions store (omx-panel docs/descriptions-store.md, 3.1), and what its
 *        derivation reads.
 */
typedef struct DESCRIPTORS_KEY_T {
    char sha256[64 + 1];                    /**< the SHA-256 of the plugin's binary, 64 lowercase hex digits */
    char format[16];                        /**< the format word of the key: lv2 or clap */
    char id[PATH_MAX];                      /**< the uri of the key: the LV2 URI, the CLAP id */
    char target[PATH_MAX + 16];             /**< the plugin as the probe and the ask's programs take it */
    char descriptor[PATH_MAX];              /**< the descriptor its scan wrote, "" when none is in place */
    char bundle[PATH_MAX];                  /**< the LV2 bundle's directory, "" for a CLAP plugin */
    char source[PATH_MAX];                  /**< what its source is made from (3.6): the bundle, else the descriptor */
} descriptors_key_t;

/**
 * @brief The key of the plugin of uri as its files are now.
 *
 * @param uri the plugin as an add names it
 * @param[out] k the key
 * @return 0, or -1 for a plugin whose binary (or LV2 bundle) cannot be found
 */
int descriptors_key(const char *uri, descriptors_key_t *k);

/**
 * @brief Whether the scan of the plugin's files is to start, runs, or its file waits to be put in place.
 *
 * @param uri the plugin as an add names it
 * @return 1 while it does, else 0
 */
int descriptors_busy(const char *uri);

/**
 * @brief Whether the plugin is a source by its descriptor: an instrument, or no audio input of the main role.
 *
 * The descriptor in place is read now (no cache: a plugin whose file changed has another); a plugin whose scan has not
 * written one is unknown, which the planner reads as a member in series, its plan of before the edge was read.
 *
 * @param uri the plugin as an add names it
 * @return 1 for a source, 0 for a plugin that takes a main audio input, -1 for none known (no descriptor in place yet,
 *         an unreadable one, or a plugin whose files cannot be found)
 * @pre uri is not NULL.
 * @post nothing is started or written: no scan, no file.
 */
int descriptors_source(const char *uri);

/**
 * @brief The version the plugin's descriptor states (plugin.version), read from the descriptor of its files as they are now.
 *
 * @param uri the plugin as an add names it
 * @param[out] out the version, "" when none is known
 * @param size the size of out
 * @return 0, or -1 for none known: no descriptor in place yet, or one that states no version
 * @pre uri and out are not NULL, size is not 0.
 * @post nothing is started or written: no scan, no file.
 */
int descriptors_version(const char *uri, char *out, size_t size);

/** @brief stops the scans still running and removes what they were writing; the adds that wait start none */
void descriptors_finish(void);

#endif
