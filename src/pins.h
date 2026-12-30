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

#include <sys/stat.h>
#include <sys/types.h>

#include <plugin-db/constants.h>

#include "formats.h"

/* The pins by URI: policy, like placement, and not in the ledger. Three layers. The host's: pin_set, and (pin_mode
 * first-use) the daemon itself, which keeps what it learned in the pin store. The store's:
 * what the qualification store's records of a plugin's files give it (pins_resolve), read only. The packages': the *.pins
 * files of a directory, read at start and never written. A package pin of verdict=refused always holds; then a
 * controller's pin_set; then the store's pin; then the host's other pins; then the package's
 * (docs/pins-from-the-store.md). One line format for the files: <uri> <path>=<digest>[,...]
 * <scheme>:<sha256> [verdict=<word>], the verb pin_set in front or not. A file's digest is plugin-db's (pin.h,
 * phd_pin_fd_digest): elf-load/1 of an ELF file, the segments the loader maps, so a debug-only rebuild keeps the pin;
 * file/1, all its bytes, of every other. A digest recorded before the schemes, file/1 of an ELF file, holds for the very
 * file it was taken of, and a learned pin then keeps the file's own (pins_check, docs/guide.md). */

/** @brief reads the pins at start
 *
 * First the *.pins files of dir in byte order of their names, of two pins of one uri a refusal winning, else the
 * later; then the pin store. The qualification store is opened too, and read per plugin (pins_resolve). A bad line of the
 * pin store is kept verbatim by every save, announced on stderr, and its uri is not learned again; a pin store that cannot
 * be read blocks learning and saving; a bad line or an unreadable file of dir is announced and skipped, and a missing dir
 * holds no pins.
 *
 * PRE: store and dir are not NULL.
 * POST: the pins are those of the two places; the qualification store is open, or could not be opened, and no pin is read
 *       from it yet.
 *
 * @param store the pin store; "" is the XDG default.
 * @param dir the package pins' directory; "" is none.
 * @return 0.
 */
int pins_init(const char *store, const char *dir);

/** @brief pin_reload: the pins read again from the places pins_init read, put in at once
 *
 * A controller's pin_set pins are kept. The qualification store is opened again only when its file changed (qualcost_store).
 *
 * PRE: none (before pins_init the tables it replaces are empty).
 * POST: the pins, the package pins and the held list are those read now; a controller's pin_set pins are kept; the
 *       store's pins are to be looked up in the store as it is now, and pins_changed says 0 until something changes again.
 */
void pins_reload(void);
/** @brief whether the qualification store or a pins_dir file is not the one the pins were last read from
 *
 * The store by the one the daemon keeps open (qualcost_store: a layer that is another file than the one opened, or a store
 * that could not be opened and now can), also when a plan or an estimate saw the change first and opened it again
 * (qualcost_generation); the files by inode, size or mtime. An unchanged store opens nothing. A store that could not be
 * opened is tried again by each call, so it is called when a plugin loads, never per tick.
 *
 * @return 1 when one changed, 0 otherwise.
 * PRE: none.
 * POST: 1 when the store or a pins_dir file changed, else 0; no pin is read, at most the store is opened.
 */
int pins_changed(void);

/** @brief the store's pin of a uri, from the files the format loads for it as they are now
 *
 * The files are collected (format->pin_collect) and hashed, and the qualification store's records of the plugin whose
 * file list is exactly them give the pin (qualcost_pin). With none, a record of another build of the plugin gives it
 * (qualcost_older_pin), beside the digests of the files installed (pins_older): one of the version installed always, one of
 * another version under first-use only. The pin replaces the store's earlier one of the uri, and no record leaves it none.
 * pins_check does this first; a caller that asks pins_verdict before any pins_check does it itself.
 *
 * PRE: format and uri are not NULL.
 * POST: 1 with the store's pin of uri kept (replacing any earlier one) when the store has a record whose file list is
 *       exactly the files format->pin_collect gives, or an older one that is used; 0 with no store pin of uri kept otherwise.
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
 * PRE: uri and files are not NULL.
 * POST: SUCCESS and the uri has this pin, else no pin was changed.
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
/** @brief the SHA-256 of the binary the running history of a uri is kept under, as its pin holds it: its first file that is
 * code, passing over the text the format knows by its name (pin_text)
 *
 * PRE: uri and hex are not NULL.
 * POST: 0 and hex is a digest the pin of the uri holds, or -1 and hex is untouched.
 *
 * @param uri the plugin.
 * @param[out] hex the digest in hex, NUL-terminated.
 * @return 0; -1 when the uri has no pin, or its pin holds text alone.
 */
int pins_digest(const char *uri, char hex[OMX_PLUGIN_DB_PIN_SHA256_HEX_LEN + 1]);
/** @brief whether a uri's pin carries the verdict in-process, qualified to run in a shared worker
 *
 * @param uri the plugin.
 * @return 1 when it does, 0 otherwise or with no pin.
 */
int pins_in_process(const char *uri);
/** @brief whether a uri's pin is isolated for real-time faults only, so the plugin may run in the worker of its own chain
 * (docs/planner.md, 2.2 rule 2b)
 *
 * Only a pin of the qualification store says it (qualcost_pin). A pin somebody wrote, by pin_set or in a file, says
 * isolated and means alone.
 *
 * PRE: uri is not NULL.
 * POST: 1 only when the pin that holds for uri is the store's and its verdict is isolated.
 *
 * @param uri the plugin.
 * @return 1 when it is, 0 otherwise or with no pin.
 */
int pins_own_chain(const char *uri);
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
 * @brief Whether the verdict of the uri's pin refuses its add.
 *
 * A pin of verdict=refused that a person wrote does until the plugin is accepted (pins_accepted), and so does one of the
 * qualification store whose cause is a crash. Any other of the store does under strict; under first-use it is a warning:
 * the plugin runs alone.
 *
 * @param uri the plugin's uri, not NULL
 * @return nonzero when it does, else 0
 * @note Not thread-safe: call on the daemon's main thread.
 */
int pins_refuses(const char *uri);
/** @brief The day the record behind a uri's pin was measured, when that record is of another build of the plugin.
 *
 * Such a record is used while the files as installed have none (docs/verdicts.md): one of the version installed as theirs,
 * one of another version until their check ends (pins_other_version). A pin a person wrote and the user's choice
 * (pins_accepted) hold over both, a package's over the second.
 *
 * @param uri the plugin's uri, not NULL
 * @return the day, YYYY-MM-DD, valid until the pins are read again; NULL when the pin that holds is no such one
 */
const char *pins_older(const char *uri);

/** @brief whether that older record is not known to be of the version installed, so that a check of the files is due
 *
 * PRE: uri is not NULL.
 * POST: 1 only when pins_older gives a day.
 * @param uri the plugin's uri
 * @return 1 for the record of another version, or of a version the store or the plugin does not state; else 0
 */
int pins_other_version(const char *uri);
/** @brief Says on stderr that a plugin the qualification store refuses is loaded all the same, and why it was refused; and
 * that a plugin runs by the record of another build of it.
 * @param uri the plugin's uri, not NULL, which pins_check admitted
 * @post nothing is changed; a plugin whose pin carries no refusal and is of its own files, or that the user accepted,
 *       writes no line */
void pins_warn(const char *uri);
/**
 * @brief The n-th file the pin of the uri holds, relative to its bundle, and its SHA-256.
 *
 * @param uri the plugin's uri
 * @param n the file's place in the pin, from 0
 * @param path set to the file's path, relative to the bundle; the pin store's, valid until the pins change
 * @param digest set to the file's SHA-256 in hex; the pin store's, valid until the pins change
 * @return 0, or -1 past the last file or for no pin
 * @note Not thread-safe: call on the daemon's main thread.
 */
int pins_file_at(const char *uri, int n, const char **path, const char **digest);
/**
 * @brief The directory the pin store lives in. The qualify spool is beside it.
 *
 * @param dir where the directory is written
 * @param size the room in dir
 * @return dir, or NULL for a store with no path or a directory that does not fit
 * @note Not thread-safe: call on the daemon's main thread.
 */
const char *pins_store_dir_of(char *dir, size_t size);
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
 * PRE: format and uri are not NULL.
 * POST: SUCCESS and the uri has a pin of the files as they are now, else no pin was changed.
 */
int pins_learn(const format_t *format, const char *uri, const char *search, const char *declared);

/** @brief pin_accept: the same collection as pins_learn for a uri that has a pin, which it replaces
 *
 * The layout is unknown again and the verdict gone; over a package pin it is the host's that then holds. A pin of
 * verdict=refused is replaced only while pins_accepting is on: the user's choice, kept, and the plugin then runs
 * alone in a worker of its own.
 *
 * @param format the plugin's format.
 * @param uri the plugin.
 * @param search the search path the files are found in.
 * @return SUCCESS, or what pins_learn answers when the files cannot be collected; OMX_REPLY_HOST_PIN_ABSENT_RESP when
 *         there is no pin to replace; OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP for a refused pin while pins_accepting
 *         is off; ERR_MEMORY_ALLOCATION when the choice cannot be kept.
 * PRE: format and uri are not NULL.
 * POST: SUCCESS and the uri has a pin of the files as they are now, else no pin was changed.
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
 * then every file the pin names is hashed over one open descriptor. A pin the daemon learned, with no verdict, is learned
 * again when only files the format calls text changed (format->pin_text) and pins_accepting is on: every other file has a
 * digest the pin held (plugin-hostd#174, docs/guide.md, Pins).
 *
 * @param format the plugin's format.
 * @param uri the plugin.
 * @param search the search path the files are found in.
 * @param[out] layout the layout pin "\<scheme\>:\<sha256\>" (the table's, valid until the next pin verb), or NULL while
 *             the pin's layout is unknown.
 * @return SUCCESS; OMX_REPLY_HOST_PIN_ABSENT_RESP; OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP;
 *         OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP for the pinned files under a verdict that refuses them
 *         (pins_refuses).
 * PRE: format, uri and layout are not NULL.
 * POST: SUCCESS and every file the uri's pin holds was hashed and is the pinned one, with *layout set; else a refusal, and
 *       *layout is as it was.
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

/** @brief from here to pins_release every file is hashed once (pins_fd_digest), one that changed a moment ago too: the
 * span in which one add is answered
 *
 * PRE: no hold is on.
 * POST: a digest taken from here on is kept, beside the device, inode, size and change time of its file.
 */
void pins_hold(void);

/** @brief ends a pins_hold; the digests of files that changed a moment before they were hashed are not kept
 *
 * PRE: a hold is on.
 * POST: none is, and every digest kept is of a file that had stood unchanged.
 */
void pins_release(void);

/** @brief the digest of a file (plugin-db's phd_pin_fd_digest), taken once while the file does not change
 *
 * One kept is given back only while the descriptor's file is the one it was taken of, unchanged: its device,
 * inode, size and change time, the rule pins_loaded holds a worker's file to. With no hold, a file that
 * changed less than three seconds ago is hashed every time: it can change again and show the same change time.
 *
 * @param fd the file, open for reading.
 * @param st its fstat.
 * @param hex takes the digest.
 * @return 0, or -1 when the file cannot be read.
 * PRE: fd is open for reading, st is its fstat, taken before this call; hex is not NULL.
 * POST: 0 and hex the digest; -1 when the file cannot be read.
 */
int pins_fd_digest(int fd, const struct stat *st, char hex[OMX_PLUGIN_DB_PIN_SHA256_HEX_LEN + 1]);

/** @brief why a pin was refused, for the answer that carries the code
 *
 * The words of the last refusal, when it was of this plugin and with this code; the line stderr has.
 *
 * PRE: uri is not NULL.
 * POST: one line, or "" when the last refusal was another.
 *
 * @param uri the plugin.
 * @param code the refusal's code.
 * @return the reason, valid until the next refusal; never NULL.
 */
const char *pins_why(const char *uri, int code);

/** @brief a refusal of a pin, with the reason on stderr and for pins_why
 *
 * PRE: uri, path and why are not NULL.
 * POST: the code, and pins_why gives "path why" for it.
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

/** @brief frees every pin and what pins_init read
 *
 * PRE: none.
 * POST: no pin is kept. The qualification store stays open: it is not the pins' alone (qualcost_finish).
 */
void pins_finish(void);

#endif
