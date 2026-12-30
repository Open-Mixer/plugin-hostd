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

/** @file formats.h
 * @brief The table of plugin formats: one row per format, and the uri and route lookups over it.
 *
 * The table is a static array with no lock, filled with the built-in rows on first use: its functions are for the
 * daemon's main thread, or for a program of one thread.
 */

#ifndef FORMATS_H
#define FORMATS_H

#include <stddef.h>

#include "conf.h"
#include "names.h"

/** @brief The most rows the table holds. */
#define FORMATS_MAX 8

/**
 * @brief One row of the table: one plugin format.
 *
 * Everything the daemon does differently for a format is a field of its row: the protocol, the supervisor and the pins
 * read the row and never ask which format it is. A format joins with a row and its worker.
 */
typedef struct FORMAT_T {
    /** the word of policy_set, worker_env and worker_list; not PHD_FORMAT_ANY, PHD_WORD_ALL or PHD_WORD_NONE */
    const char *name;
    const char *prefix;             /**< the uri says it is this format with this prefix; NULL for none */
    int strip_prefix;               /**< the worker is given the uri without the prefix */
    int fallback;                   /**< the format of a uri no prefix claims; one format only */
    int routed;                     /**< no uri reaches it by its prefix: another row's `route` hands uris to it */
    const char *worker_prefix;      /**< put before the uri the worker is given, NULL for nothing */
    /** the word of the worker's add that names the uri, written into out of room size; NULL for the uri as it is */
    void (*worker_word)(const char *uri, char *out, size_t size);
    /** the row a uri of this format is run by, as a name of the table, or NULL for this one; malloc'd nothing */
    const char *(*route)(const conf_t *conf, const char *uri);
    /** the worker runs the plugin through an adapter that may refuse it: its instantiation error is
     * OMX_REPLY_PLUGIN_HOSTD_LV2_ADAPTER_REFUSED_RESP */
    int adapter;

    const char *(*worker)(const conf_t *conf);  /**< the program that serves it */
    const char *(*search)(const conf_t *conf);  /**< where its plugins are searched, NULL for nowhere */
    /** the declared plugin search path of the format (the settings' lv2_path or clap_path), the only directories a
     * first-use pin is learned in; NULL: first use learns no pin of the format */
    const char *(*declared)(const conf_t *conf);
    const char *world_env;                      /**< the worker's variable for the search path, NULL for none */
    /** a directory under `dir` that makes the worker's world the union of the n plugins' (one for an own worker, a
     * chain's members for a chain's), malloc'd; NULL when a plugin is not found: never a wider world than the
     * plugins' */
    char *(*narrow_world)(const conf_t *conf, const char *dir, const char *const *uris, int n);

    /** the root and the relative files a host loads for the uri: what a pin holds. SUCCESS, or
     * OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP with the reason on stderr for what cannot be pinned */
    int (*pin_collect)(const char *uri, const char *search, char *root, size_t size, names_t *files);
    /** the one file the host loads the plugin's code from, as a path: what the name of its scanned descriptor hashes.
     * 0, or -1 when it cannot be told; NULL for a format whose plugins get no descriptor */
    int (*binary)(const char *uri, const char *search, char *path, size_t size);
    /** whether a file pin_collect names, by the name it gives it, is text that describes the plugin beside its code (the
     * Turtle of an LV2 bundle): a pin the daemon learned follows a plugin of which only such files changed
     * (plugin-hostd#174); NULL for a format with none, whose learned pins follow nothing */
    int (*pin_text)(const char *name);
    int layout_check;               /**< the worker takes pin_expect before the add and pin_layout after it */
    /** a pinned plugin's pin holds only in a world narrowed to the plugins of its worker (narrow_world) */
    int pinned_own_only;
    /** the worker finds each plugin by walking its world at that plugin's add, so a shared worker's narrowed world grows
     * by the member that joins with no restart, and a pinned plugin of the row may share a chain or a pool
     * (docs/placement.md, Pinned LV2 plugins in a shared worker); 0: a pinned plugin of the row runs alone */
    int world_grows;

    /** the worker is omx-clap-host, which takes --thread-pool: a plugin whose pin grants the pool gets it, in a worker
     * of its own */
    int thread_pool;
    int native_instance_verbs;      /**< the worker answers PHD_INSTANCE_VERBS; 0: the daemon does */
    /** the worker takes OMX_VERB_CHAIN and runs a chain's members in order in one client */
    int native_chain;
    char *(*param_info)(int id, const char *symbol);    /**< the daemon's param_info, needed when it answers */
    /** the daemon's remote_pages when it answers; NULL for a format with no pages: 0 pages */
    char *(*remote_pages)(int id);
    /** the daemon's remote_page_get when it answers; NULL for a format with no pages: invalid-operation for a page */
    char *(*remote_page_get)(int id, int page);
    /* the daemon's property verbs when it answers (a worker that has none of its own, as mod-host); NULL: -902 for each */
    char *(*property_list)(int id);                                         /**< the daemon's property_list */
    char *(*property_info)(int id, int index);                              /**< the daemon's property_info */
    char *(*property_get)(int id, const char *symbol);                      /**< the daemon's property_get */
    char *(*property_set)(int id, const char *symbol, const char *value);   /**< the daemon's property_set */
} format_t;

/**
 * @brief Writes clap:\<path\>\#\<id\> with its path decoded: one string that is not a word of a line.
 *
 * @param uri the uri
 * @param[out] out the decoded uri
 * @param size the room in out
 * @return 0; -1 when the uri is no clap: uri of an absolute path with an id, its path is not percent-encoded, or the
 *         result does not fit
 * PRE: uri and out are not NULL, size > 0.
 * POST: 0 with out = phd_clap_address_plain(uri) when clap_binary(uri) is 0 and it fits; -1 otherwise.
 */
int clap_plain_target(const char *uri, char *out, size_t size);

/**
 * @brief Adds a row to the table, after the built-in rows that are in it from the start.
 *
 * The row is copied, its strings and functions by pointer. A row without a capability is refused, never
 * half-registered.
 *
 * @param format the row
 * @return its index, or -1 with the missing or wrong field named on stderr, also when the table is full
 * @pre format is not NULL; what its pointers name outlives the table.
 * @note Not thread-safe: the table has no lock.
 */
int formats_register(const format_t *format);

/**
 * @brief The number of rows.
 *
 * @return the count
 * @note Not thread-safe: the table has no lock.
 */
int formats_count(void);
/**
 * @brief A row of the table.
 *
 * @param index the row's index
 * @return the row, owned by the table; NULL for an index out of range
 * @note Not thread-safe: the table has no lock.
 */
const format_t *format_at(int index);

/**
 * @brief The format of a name of the table.
 *
 * @param name the name
 * @return its index, or -1
 * @pre name is not NULL.
 * @note Not thread-safe: the table has no lock.
 */
int format_by_name(const char *name);

/**
 * @brief The format a uri belongs to, and the uri as the worker is given it.
 *
 * The format is the first row whose prefix the uri starts with, else the fallback row. `lv2://host/a` is a whole uri, with
 * no prefix (uri_prefix.h).
 *
 * PRE: uri is not NULL.
 * POST: the index is of the table, or -1; *worker_uri points into uri.
 *
 * @param uri the uri
 * @param[out] worker_uri the uri without the prefix when the format strips it, else the uri itself; a pointer into
 *             uri; may be NULL
 * @return the format's index, or -1 when no prefix claims it and no row is the fallback
 * @note Not thread-safe: the table has no lock.
 */
int format_of_uri(const char *uri, const char **worker_uri);

/**
 * @brief The row that runs the plugin: the format's own, or the one its `route` names.
 *
 * @param conf the configuration
 * @param format the format's index
 * @param uri the uri
 * @return the row's index, `format` itself when the row has no route or is none; -1 when a route names no row
 * @note Not thread-safe: the table has no lock.
 */
int format_route(const conf_t *conf, int format, const char *uri);

/**
 * @brief The pin root and files of a CLAP: the directory of the .clap and the file.
 *
 * The file is held as one percent-encoded word. For a .clap that is a directory the pin holds the one object in it,
 * as \<bundle\>/\<object\>: its one regular .clap file, else its one .so.
 *
 * @param uri clap:\<path\>\#\<id\>
 * @param search not used
 * @param[out] root the directory, decoded
 * @param size the room in root
 * @param[in,out] files the names of the files the pin holds, added to
 * @return SUCCESS, a pin refusal with the reason on stderr, or a memory refusal
 * PRE: uri, root and files are not NULL, size > 0 (that uri is a clap: address is not a PRE: one that is not is refused).
 * POST: SUCCESS with root = the decoded directory of the .clap and one percent-encoded word added to files (the file,
 *       or \<bundle\>/\<object\> of a directory bundle); else a pin refusal (stderr) or ERR_MEMORY_ALLOCATION, files then
 *       holding no new name.
 */
int clap_pin_collect(const char *uri, const char *search, char *root, size_t size, names_t *files);

/**
 * @brief The .clap file of clap:\<path\>\#\<id\>.
 *
 * @param uri the uri
 * @param search not used
 * @param[out] path the file, decoded
 * @param size the room in path
 * @return 0, or -1 when the uri is not an absolute clap: path or the path does not decode
 * PRE: uri and path are not NULL, size > 0; search is not read.
 * POST: 0 exactly when phd_clap_address_parse reads uri into path and path is absolute; nothing else is written.
 */
int clap_binary(const char *uri, const char *search, char *path, size_t size);

/**
 * @brief The LV2 format's binary: the one file the plugin's bundle names as its code.
 *
 * @param uri the plugin's uri, with or without the lv2: prefix
 * @param search the LV2 search path
 * @param[out] path the file, written on 0 only
 * @param size the room in path
 * @return 0, or -1 when the bundle, its manifest or exactly one binary is not found
 * @pre uri, search and path are not NULL.
 * @note Not thread-safe: it uses proc_find_lv2_bundle.
 */
int lv2_binary(const char *uri, const char *search, char *path, size_t size);

/**
 * @brief The LV2 format's text: the Turtle files of a plugin's bundle (format_t's pin_text).
 *
 * @param name a file as lv2_pin_collect names it
 * @return 1 for a name that ends in .ttl, else 0; what the file holds is not looked at
 * PRE: name is not NULL.
 * POST: 0 or 1.
 */
int lv2_pin_text(const char *name);
/**
 * @brief The LV2 format's pin root and files: the bundle's directory, its manifest and the files the manifest names.
 *
 * @param uri the plugin's uri, with or without the lv2: prefix
 * @param search the LV2 search path
 * @param[out] root the bundle's directory
 * @param size the room in root
 * @param[in,out] files the names of the files the pin holds, added to
 * @return SUCCESS, a pin refusal with the reason on stderr, or a memory refusal
 * @pre uri, search, root and files are not NULL.
 * @note Not thread-safe: it uses proc_find_lv2_bundle.
 */
int lv2_pin_collect(const char *uri, const char *search, char *root, size_t size, names_t *files);
/**
 * @brief The directory of the bundle of the search path whose manifest names the plugin.
 *
 * @param uri the plugin's URI, with or without its lv2: prefix
 * @param search the LV2 search path, NULL for a format that searches no folders
 * @param[out] dir the bundle's directory
 * @param size the room in dir
 * @return 0, or -1 when no bundle names the plugin
 * @pre uri and dir are not NULL, and size is not 0.
 * @post dir is a path only when it returns 0; without a search path it returns -1.
 * @note Not thread-safe: it uses proc_find_lv2_bundle.
 */
int lv2_bundle_dir(const char *uri, const char *search, char *dir, size_t size);

/** @brief the version of the installed plugin, as the qualification store writes it (tested_version):
 * lv2:minorVersion.lv2:microVersion
 *
 * PRE: uri and out are not NULL, size is not 0.
 * POST: 0 and out holds the version; -1 and out is "" when the bundle does not state both numbers.
 * @param uri the plugin's URI, with or without its prefix
 * @param search the folders searched, as for lv2_pin_collect
 * @param out the version
 * @param size the size of out
 * @return 0, or -1 for a version not known
 */
int lv2_installed_version(const char *uri, const char *search, char *out, size_t size);
/**
 * @brief Makes the narrowed world of an LV2 worker: one bundle for an own worker, the union of a chain's members'.
 *
 * `dir` is made if it is not there and emptied of what does not start with a dot. It then holds a link to each bundle
 * that holds one of the URIs, once, and to each bundle of LV2_PATH that names one of them with no binary (its presets:
 * the bundle's own, the user's, a distribution's), so every preset of the plugin lists and loads.
 *
 * @param conf the configuration (lv2_path)
 * @param dir the directory to make the world in
 * @param uris the plugins' uris, without the lv2: prefix
 * @param n the number of uris
 * @return a copy of dir, malloc'd; NULL when a URI's bundle is not found, a link cannot be made or memory ran out
 * @pre conf and dir are not NULL; uris holds n uris.
 * @note Not thread-safe: it uses proc_find_lv2_bundle.
 */
char *lv2_narrow_world(const conf_t *conf, const char *dir, const char *const *uris, int n);
/**
 * @brief Answers param_info of an LV2 instance, from the control ports of its bundle.
 *
 * The unit and scale its port states, the range and default, and the port's symbol, which is stable across hosts. -103
 * for what is no control port, and for the host's bypass; -511 for a port whose unit the daemon has no word for or
 * whose range it does not state. A bundle that cannot be read leaves the answer to mod-host's param_get: -103 for what
 * is no parameter, -511 for a parameter. Memory that runs out while the bundle is read is answered as that, never as a
 * bundle that cannot be read.
 *
 * @param id the instance
 * @param symbol the port's symbol
 * @return the reply line, malloc'd; ERR_MEMORY_ALLOCATION, or NULL, when memory ran out
 * @pre symbol is not NULL.
 * @note Not thread-safe: it reads the supervisor's state; call on the daemon's main thread only.
 */
char *lv2_param_info(int id, const char *symbol);

/**
 * @brief Where plugin-db's domain lv2 is read from, whose unit mappings give a port's unit its standard id (#215, M5).
 *
 * @param dirs a ':' list of contract directories, the first that holds the domain wins; NULL for the installed one.
 *             Kept, not copied. The domain is opened on the first unit lv2_param_info reads.
 */
void lv2_units_dirs(const char *dirs);
/**
 * @brief Answers remote_pages of an LV2 instance: the pages its bundle's groups make.
 *
 * @param id the instance
 * @return "resp \<count\>", malloc'd; 0 pages for a bundle that cannot be read; ERR_MEMORY_ALLOCATION, or NULL, when
 *         memory ran out
 * @note Not thread-safe: it reads the supervisor's state; call on the daemon's main thread only.
 */
char *lv2_remote_pages(int id);
/**
 * @brief Answers remote_page_get of an LV2 instance.
 *
 * @param id the instance
 * @param page the page's number
 * @return the page's reply line, malloc'd; invalid-operation for a bundle that cannot be read or a page that is not
 *         one; ERR_MEMORY_ALLOCATION, or NULL, when memory ran out
 * @note Not thread-safe: it reads the supervisor's state; call on the daemon's main thread only.
 */
char *lv2_remote_page_get(int id, int page);
/**
 * @brief Answers property_list of an LV2 instance: how many properties its bundle declares.
 *
 * @param id the instance
 * @return "resp \<count\>", malloc'd; 0 for a bundle that cannot be read; ERR_MEMORY_ALLOCATION, or NULL, when memory
 *         ran out
 * @note Not thread-safe: it reads the supervisor's state; call on the daemon's main thread only.
 */
char *lv2_property_list(int id);
/**
 * @brief Answers property_info of an LV2 instance: one property's symbol, kind (path or string), access and name.
 *
 * @param id the instance
 * @param index the property's place in the list, from 0
 * @return the reply line, malloc'd; OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP for a bundle that cannot be read or an
 *         index that is no property; NULL when memory ran out
 * @note Not thread-safe: it reads the supervisor's state; call on the daemon's main thread only.
 */
char *lv2_property_info(int id, int index);
/**
 * @brief Answers property_get of an LV2 instance: mod-host's patch_get of the property's URI.
 *
 * The plugin answers with a patch:Set, which mod-host writes on its feedback port. A plugin that does not answer within
 * PROPERTY_GET_MS is -902: the value it holds cannot be told.
 *
 * @param id the instance
 * @param symbol the property's symbol
 * @return the reply line, malloc'd; NULL when memory ran out
 * @pre symbol is not NULL.
 * @note Not thread-safe: it reads the supervisor's state and waits on mod-host; call on the daemon's main thread only.
 */
char *lv2_property_get(int id, const char *symbol);
/**
 * @brief Answers property_set of an LV2 instance: mod-host's patch_set of the property's URI, the value one quoted word.
 *
 * mod-host's reader cannot carry a value holding a backslash or a quote: such a value is -108 and mod-host hears
 * nothing. The set mod-host took is kept in the replace-keyed ledger, by the URI.
 *
 * @param id the instance
 * @param symbol the property's symbol
 * @param value the value to set
 * @return the reply line, malloc'd; NULL when memory ran out
 * @pre symbol and value are not NULL.
 * @note Not thread-safe: it reads and writes the supervisor's state; call on the daemon's main thread only.
 */
char *lv2_property_set(int id, const char *symbol, const char *value);

/**
 * @brief Which LV2 row runs a uri: by the lv2_worker_set override of the uri, else by the lv2_worker setting.
 *
 * A plugin the row's worker refuses stays refused: it is never moved to the other row.
 *
 * @param conf the configuration (lv2_worker)
 * @param uri the plugin's uri, as lv2_worker_pick was given it
 * @return PHD_FORMAT_LV2_CLAP when the worker in force is PHD_LV2_WORKER_CLAP_HOST, else NULL for the lv2 row itself
 * @pre conf and uri are not NULL.
 * @note Not thread-safe: the table of overrides has no lock; call on the daemon's main thread only.
 */
const char *lv2_route(const conf_t *conf, const char *uri);
/**
 * @brief Sets the worker of one uri, or takes the override back with PHD_WORD_NONE (lv2_worker_set).
 *
 * @param uri the plugin's uri
 * @param worker the worker's word, or PHD_WORD_NONE
 * @return 0; -1 for a word that is no worker, or when there is no memory to record it
 * @pre Neither argument is NULL.
 * @post On 0 the override of uri is worker, none for PHD_WORD_NONE; on -1 the table is as it was.
 * @note Not thread-safe: the table of overrides has no lock; call on the daemon's main thread only.
 */
int lv2_worker_pick(const char *uri, const char *worker);
/**
 * @brief Reads the reason an adapter's refusal carries after the error code on its reply line: the hosting.* code and
 * what the refusal names after it (the required features it does not offer), the whole rest of the line.
 *
 * @param reply the adapter's reply line, "resp \<code\> \<hosting code\> [\<what it names\> ...]"
 * @param[out] buf the line after the error code, its line end and trailing blanks left out; when it does not fit, its
 * whole words that do; PHD_WORD_NONE when there is none or not even its first word fits
 * @param size the room in buf
 * PRE: reply and buf are not NULL, size > 0.
 * POST: buf is NUL-terminated within size: the rest of reply after its first two words, its line end and trailing blanks
 *       left out, cut back to whole words that fit; PHD_WORD_NONE (cut to size) when nothing is left or fits.
 */
void lv2_refusal_reason(const char *reply, char *buf, size_t size);

#endif
