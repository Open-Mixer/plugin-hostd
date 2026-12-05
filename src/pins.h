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

/** @file pins.h
 * @brief The declarations of pins.h.
 */

#ifndef PINS_H
#define PINS_H

#include <sys/types.h>

#include <plugin-db/plugin_db_constants.h>

#include "formats.h"

/* The pins by URI: policy, like placement, and not in the ledger. Every pin that is kept is kept in the qualification
 * store (plugin-db-qualification's spec, section 3.10; plugin-hostd#429). Three layers. The host's: pin_set, and
 * (pin_mode first-use) the daemon itself, which keeps what it learned in the store's learned pins. The store's records:
 * what the qualification store's records of a plugin's files give it (pins_resolve), read only. The packages': the
 * store's package pins, imported by a package's install scriptlet, read when loading and never written. A package pin of verdict=refused always holds; then a
 * controller's pin_set; then the store's pin; then the host's other pins; then the package's
 * (docs/pins-from-the-store.md). One line format, pin_set's words, for what the daemon hands the store's writer:
 * <uri> <path>=<digest>[,...] <scheme>:<sha256> [verdict=<word>], the verb pin_set in front or not. A file's digest is plugin-db's (pin.h,
 * phd_pin_fd_digest): elf-load/1 of an ELF file, the segments the loader maps, so a debug-only rebuild keeps the pin;
 * file/1, all its bytes, of every other. A digest recorded before the schemes, file/1 of an ELF file, holds for the very
 * file it was taken of, and a learned pin then keeps the file's own (pins_check, docs/guide.md). */

/** @brief reads the pins at start, from the qualification store
 *
 * First the old pin files of the daemon's scope are imported into the store (its writer's import-pins, waited for);
 * then the store is opened and its package pins read, in byte order of (package, uri), of two pins of one uri a refusal
 * winning, else the later; then its learned pins and the user's choices. The store's records are read per plugin
 * (pins_resolve). A learned pin that is no pin is kept verbatim by every save, announced on stderr, and its uri is not
 * learned again; a store that cannot be opened blocks learning and saving; a package pin that is no pin is announced
 * and skipped.
 *
 * @pre pins_accepting and pins_use_writer were called, if at all, before.
 * @post the store's handle is open, or none when it could not be opened (said once).
 * @return 0.
 */
int pins_init(void);

/** @brief the store's writer the daemon hands its pins to: the test build's seam
 *
 * A packaged daemon runs plugin-qualification-db-write of its scope; the test build (OMX_QUALIFICATION_TEST_STORE)
 * names its own command and the words after the verb (the test's layer), so a test's pins land in the test's store.
 *
 * @param command the writer and its leading words, space-separated; NULL or "" is the installed writer.
 * @param args words after the verb and its scope, space-separated; NULL is none.
 * @param import_args more words of the start's import-pins alone (the test's old state directory); NULL is none.
 * @post every later hand-over and the start's import run this command.
 */
void pins_use_writer(const char *command, const char *args, const char *import_args);

/** @brief pin_reload: the pins read again from the places pins_init read, put in at once
 *
 * A controller's pin_set pins are kept.
 *
 */
void pins_reload(void);
/** @brief whether the qualification store is not the one the pins were last read from
 *
 * By pqdb_changed: a layer that is another file than the one opened (the scope's, the base, or the system layer the
 * package pins are read from), or a store that could not be opened and now can. The handle pins_init and pins_reload leave open is what is asked: an
 * unchanged store opens nothing. A store that could not be opened is tried again by each call, so it is called when a
 * plugin loads, never per tick.
 *
 * @return 1 when one changed, 0 otherwise.
 */
int pins_changed(void);

/** @brief the store's pin of a uri, from the files the format loads for it as they are now
 *
 * The files are collected (format->pin_collect) and hashed, and the qualification store's records of the plugin whose
 * file list is exactly them give the pin (qualcost_pin); it replaces the store's earlier pin of the uri, and no record
 * leaves it none. pins_check does this first; a caller that asks pins_verdict before any pins_check does it itself.
 *
 * @param format the plugin's format.
 * @param uri the plugin.
 * @param search the search path the files are found in.
 * @return 1 when the store gives a pin, 0 otherwise.
 */
int pins_resolve(const format_t *format, const char *uri, const char *search);
/** @brief reads the optional words of a pin line after its layout
 *
 * They are verdict=\<word\> and pool=\<word\>, each once, in either order.
 *
 * @param word the words.
 * @param n how many words.
 * @param[out] verdict the verdict's value, NULL when it is not there.
 * @param[out] pool the pool's value, NULL when it is not there.
 * @return SUCCESS, or ERR_INVALID_OPERATION for another word or a repeated one.
 */
int pins_words(char **word, int n, const char **verdict, const char **pool);

/** @brief pin_set: the host's pin of a uri, replacing an earlier one
 *
 * @param uri the plugin.
 * @param files the files and their digests, \<path\>=\<sha256\>[,...].
 * @param layout the layout pin, \<scheme\>:\<sha256\>.
 * @param verdict NULL, or one of PHD_PIN_VERDICTS.
 * @param pool NULL, or one of PHD_PIN_POOLS.
 * @return SUCCESS; ERR_INVALID_OPERATION for a word outside the grammar; OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP when
 *         the package pin of the uri carries verdict=refused.
 */
int pins_set(const char *uri, const char *files, const char *layout, const char *verdict, const char *pool);

/** @brief pin_clear: removes the host's pin of one uri, or of every one; a package pin holds again
 *
 * @param uri the plugin, or "all".
 * @return SUCCESS.
 */
int pins_clear(const char *uri);

/** @brief whether a uri has a pin
 *
 * @param uri the plugin.
 * @return 1 when it has one, 0 otherwise.
 */
int pins_known(const char *uri);
/** @brief the SHA-256 of the first file the pin of a uri holds, as the pin holds it: the binary the running history is
 * kept under
 *
 * @param uri the plugin.
 * @param[out] hex the digest in hex, NUL-terminated.
 * @return 0; -1 when the uri has no pin.
 */
int pins_digest(const char *uri, char hex[OMX_PLUGIN_DB_PIN_SHA256_HEX_LEN + 1]);
/** @brief whether a uri's pin carries the verdict in-process, qualified to run in a shared worker
 *
 * @param uri the plugin.
 * @return 1 when it does, 0 otherwise or with no pin.
 */
int pins_in_process(const char *uri);
/**
 * @brief Whether the operator chose to load the plugin (pin_accept, first-use only).
 *
 * The choice counts as its verdict, and a check that finishes later does not override it.
 *
 * @param uri the plugin's uri
 * @return nonzero when it was accepted, else 0
 * @note Not thread-safe: call on the daemon's main thread.
 */
int pins_accepted(const char *uri);
/**
 * @brief The n-th file the pin of the uri holds, relative to its bundle, and its SHA-256.
 *
 * @param uri the plugin's uri
 * @param n the file's place in the pin, from 0
 * @param path set to the file's path, relative to the bundle; the pin table's, valid until the pins change
 * @param digest set to the file's SHA-256 in hex; the pin table's, valid until the pins change
 * @return 0, or -1 past the last file or for no pin
 * @note Not thread-safe: call on the daemon's main thread.
 */
int pins_file_at(const char *uri, int n, const char **path, const char **digest);
/** @brief whether the pin of a uri grants it the CLAP thread pool: it carries pool=cores and is not a refusal
 *
 * The pool is the plugin's qualification's to give, never a global switch.
 *
 * @param uri the plugin.
 * @return 1 when it does, 0 otherwise or with no pin.
 */
int pins_pool_cores(const char *uri);
/** @brief whether the pin of a uri says pool=off: its qualification measured the CLAP thread pool not faster or not safe
 *
 * A chain's worker that holds such a plugin keeps no thread pool option, since omx-clap-host's on serves every member
 * that asks (plugin-hostd#355).
 *
 * @param uri the plugin.
 * @return 1 when it does, 0 otherwise or with no pin.
 */
int pins_pool_off(const char *uri);
/** @brief the verdict of a uri's pin as the pin line spells it, one of PHD_PIN_VERDICTS
 *
 * @param uri the plugin.
 * @return the verdict, "" for a pin without one, NULL when there is no pin; valid until the next pin verb.
 */
const char *pins_verdict(const char *uri);

/** @brief first use: the files the format loads for a uri, hashed, recorded with an unknown layout and written to the
 * store
 *
 * Only files that resolve inside a directory of declared are learned.
 *
 * @param format the plugin's format.
 * @param uri the plugin.
 * @param search the search path the files are found in.
 * @param declared the format's declared search path, ':'-separated, a leading ~ the home.
 * @return SUCCESS; OMX_REPLY_HOST_PIN_ABSENT_RESP when a file lies outside declared, or declared is NULL (nothing is
 *         recorded, the uri stays unpinned); OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP when they cannot be
 *         collected (nothing is recorded).
 */
int pins_learn(const format_t *format, const char *uri, const char *search, const char *declared);

/** @brief pin_accept: the same collection as pins_learn for a uri that has a pin, which it replaces
 *
 * The layout is unknown again and the verdict gone; over a package pin it is the host's that then holds. A pin of
 * verdict=refused is replaced only while pins_accepting is on: the user's choice, kept in the qualification store, and
 * the plugin then runs alone in a worker of its own.
 *
 * @param format the plugin's format.
 * @param uri the plugin.
 * @param search the search path the files are found in.
 * @return SUCCESS, or what pins_learn answers when the files cannot be collected; OMX_REPLY_HOST_PIN_ABSENT_RESP when
 *         there is no pin to replace; OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP for a refused pin while pins_accepting
 *         is off; ERR_MEMORY_ALLOCATION when the choice cannot be kept.
 */
int pins_accept(const format_t *format, const char *uri, const char *search);

/** @brief records the layout a worker found after init, for a pin that has none
 *
 * @param uri the plugin.
 * @param layout the layout pin, \<scheme\>:\<sha256\>.
 * @return SUCCESS; ERR_INVALID_OPERATION with no pin or for a layout that is not omx-layout/1; ERR_MEMORY_ALLOCATION.
 */
int pins_set_layout(const char *uri, const char *layout);

/** @brief the pin and the binary of an add, before any worker sees it
 *
 * The uri's pin must hold every file the format says the host loads for it (format->pin_collect, searched in search);
 * then every file the pin names is hashed over one open descriptor.
 *
 * @param format the plugin's format.
 * @param uri the plugin.
 * @param search the search path the files are found in.
 * @param[out] layout the layout pin "\<scheme\>:\<sha256\>" (the table's, valid until the next pin verb), or NULL while
 *             the pin's layout is unknown.
 * @return SUCCESS; OMX_REPLY_HOST_PIN_ABSENT_RESP; OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP;
 *         OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP for the pinned files under a verdict of refused.
 */
int pins_check(const format_t *format, const char *uri, const char *search, const char **layout);

/** @brief checks, after a worker answered an add the last pins_check admitted, that it loaded what the pin checked
 *
 * Every file that check hashed is still, at its path, the file it hashed (device, inode, size and change time as the
 * hashed descriptor had them: a file renamed, replaced or written since changes one), and the worker maps binary as
 * that very inode.
 *
 * @param uri the plugin.
 * @param worker the worker that answered the add.
 * @param binary the file the plugin's code is loaded from; NULL for none.
 * @return SUCCESS, or OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP: the worker loaded something the pin did not
 *         check.
 */
int pins_loaded(const char *uri, pid_t worker, const char *binary);

/** @brief a refusal of a pin, with the reason on stderr
 *
 * @param uri the plugin.
 * @param path the file refused.
 * @param why the reason.
 * @return OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP.
 */
int pin_refuse(const char *uri, const char *path, const char *why);

/** @brief whether the user's choice (pin_accept of a plugin whose pin carries verdict=refused) counts
 *
 * On under pin_mode first-use only; set before pins_init.
 *
 * @param on 1 when it counts, 0 otherwise.
 */
void pins_accepting(int on);

/** @brief frees every pin and what pins_init read */
void pins_finish(void);

#endif
