/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/* What a plugin costs, as plugin-qualify measured it: the figures of the qualification store, read through
 * libplugin-qualification-db (pqdb_open, pqdb_each), one grid point per rate and quantum. The daemon reads them and writes
 * none; a record gates no add. It reads the store and nothing else: no directory of record files, no fallback to one. */

/** @file qualcost.h
 * @brief The declarations of qualcost.h.
 */

#ifndef PLUGIN_HOSTD_QUALCOST_H
#define PLUGIN_HOSTD_QUALCOST_H

#include <stddef.h>

#include <plugin-hostd/pqdb.h>

/** The scope the daemon reads the store in: the system's when it runs as root (a system service), the user's otherwise.
 * @return the scope pqdb_open is given
 */
pqdb_scope qualcost_scope(void);

/** The store of that scope, opened (closed with qualcost_close); the daemon reads the one qualcost_store keeps.
 *
 * PRE: none.
 * POST: an open store, every word of it checked, or NULL.
 * @return the open store, or NULL when it cannot be opened, which is no figure for any plugin; the refusal is said once on
 *         stderr, by its qualification-db.* name
 */
pqdb *qualcost_open(void);

/** Close a store qualcost_open returned.
 * @param db the store, or NULL for none
 */
void qualcost_close(pqdb *db);

/** The store of that scope, kept open from the first call to qualcost_finish: an open checks the schema and every word the
 * store holds, 0.17 s on a Raspberry Pi 5 for a store of 30 MB, so the pins, an add, a plan and an estimate share one.
 * A store whose file changed since it was opened (pqdb_changed: a new one renamed over it, a row written) is closed and
 * opened again here, and one that could not be opened is tried again at every call. What qualcost_read and qualcost_pin
 * read from it is kept with it: a question asked again is answered with no query, until the store is another one.
 *
 * PRE: none; the main thread only, the handle has no lock. Whoever holds the handle of an earlier call reads no more from
 *      it: this one may close it.
 * POST: the store as its file is now, or NULL when it cannot be opened (qualcost_open says why, once).
 * @return the open store, never closed by the caller, or NULL
 */
pqdb *qualcost_store(void);

/** Close the store qualcost_store keeps, at the daemon's end.
 *
 * PRE: none; no store kept is nothing to close.
 * POST: no store is kept; the next qualcost_store opens one.
 */
void qualcost_finish(void);

/** Which store qualcost_store keeps, as a number: another one after each open of a store and each close of the kept one, so
 * whoever holds what a store said (src/pins.c) knows by comparing two of them whether it is still that store's, whoever
 * opened it again in between.
 *
 * PRE: none.
 * POST: none (the store's file is not looked at).
 * @return the number, which only grows; the same as before when qualcost_store kept the store, or found none to open twice
 */
unsigned long qualcost_generation(void);

/** A refusal of pqdb_open as "<code>: <message>", the code by name (err->code, else pqdb_code(status)), the message naming
 * the file.
 * @param status the status pqdb_open answered
 * @param err the error it filled, or NULL
 * @param out where the text goes
 * @param size the size of out
 */
void qualcost_refusal(int status, const pqdb_error *err, char *out, size_t size);

/** Where the store is opened from when it is not the installed one: set only by the test build of the daemon (src/main.c,
 * OMX_QUALIFICATION_TEST_STORE), never by a packaged one.
 * @param opener opens the store, 0 or the refusal pqdb_open_at answers; NULL puts the installed store back
 */
void qualcost_use_opener(int (*opener)(pqdb **db, pqdb_error *err));

/** The cost of the plugin with this id (the CLAP id, or the LV2 URI) at this rate and quantum, as a fraction of one core:
 * the 95th-percentile nanoseconds per sample of the grid point, times the rate, over 1e9. When several records hold the
 * point (a plugin tested in several versions) the largest wins, since the planner must not be optimistic.
 *
 * PRE: none.
 * POST: a fraction from 0 up, or -1.0. From the store qualcost_store keeps, the same as at the first time it was asked.
 * @param db the open store, or NULL for none
 * @param id the CLAP id or the LV2 URI, in either spelling of an IRI
 * @param rate the rate in Hz
 * @param quantum the quantum in frames
 * @return the fraction of one core, or -1.0 when the store holds no point, there is no store, or the arguments are none
 */
double qualcost_read(pqdb *db, const char *id, int rate, int quantum);

/** The cost median of the plugin with this id at this rate and quantum, as a fraction of one core, read as qualcost_read
 * reads the 95th percentile. It asks nothing else of the record: a point with a cost and no latency has it, where
 * qualcost_cell answers QUALCOST_CELL_NO_POINT.
 *
 * PRE: none.
 * POST: a fraction from 0 up, or -1.0. From the store qualcost_store keeps, the same as at the first time it was asked.
 * @param db the open store, or NULL for none
 * @param id the CLAP id or the LV2 URI, in either spelling of an IRI
 * @param rate the rate in Hz
 * @param quantum the quantum in frames
 * @return the fraction of one core, or -1.0 when the store holds no point, there is no store, or the arguments are none
 */
double qualcost_median(pqdb *db, const char *id, int rate, int quantum);

/** What the records of a plugin hold at one rate and quantum, as the estimate verb reads them. */
typedef struct QUALCOST_CELL_T {
    double median_ns;       /**< the grid point's cost median, nanoseconds per sample */
    double latency_frames;  /**< its latency: the measured frames, else the declared ones */
} qualcost_cell_t;

/** What the records of a plugin say it holds at one rate and quantum, in KB, as plugin-qualify worked it out from the
 * measured footprint. */
typedef struct QUALCOST_MEMORY_T {
    double first_kb;         /**< one instance and what all its instances share */
    double per_instance_kb;  /**< one more instance beside it */
} qualcost_memory_t;

/** What qualcost_cell answers. */
enum {
    QUALCOST_CELL_FOUND,        /**< a record holds the point with both figures */
    QUALCOST_CELL_NO_RECORD,    /**< no record names the plugin (or there is no store) */
    QUALCOST_CELL_NO_POINT      /**< a record names it, none holds the point with both figures */
};

/** The cell of the plugin with this id at this rate and quantum. When several records hold the point the largest of each
 * figure stands, as qualcost_read takes the largest cost.
 * @param db the open store, or NULL for none
 * @param id the CLAP id or the LV2 URI
 * @param rate the rate in Hz
 * @param quantum the quantum in frames
 * @param out the cell, set for QUALCOST_CELL_FOUND only
 * @return QUALCOST_CELL_FOUND, QUALCOST_CELL_NO_RECORD or QUALCOST_CELL_NO_POINT
 */
int qualcost_cell(pqdb *db, const char *id, int rate, int quantum, qualcost_cell_t *out);

/** The memory of the plugin at this rate and quantum. When several records hold both figures the largest of each stands.
 * @param db the open store, or NULL for none
 * @param id the CLAP id or the LV2 URI
 * @param rate the rate in Hz
 * @param quantum the quantum in frames
 * @param out the memory, set for 0 only
 * @return 0, or -1 when no record holds both figures there, which is unknown and never 0
 */
int qualcost_memory(pqdb *db, const char *id, int rate, int quantum, qualcost_memory_t *out);

/** The host profile the daemon reads verdicts under: omx-clap-host, a word of QUALIFICATION_HOST_PROFILES, the host that
 * runs a plugin under plugin-hostd (its CLAP worker, and its LV2 adapter). */
#define QUALCOST_HOST_PROFILE "omx-clap-host"

/** What the store's records of one installed plugin give its pin (docs/pins-from-the-store.md,
 * section 4).
 * @invariant `other-version-is-no-crash`: a pin from the record of another version is never one of a crash. */
typedef struct QUALCOST_PIN_T {
    char verdict[16];   /**< in-process, isolated, refused, or "" for none */
    char pool[8];       /**< cores, off, or "" for none */
    char layout[160];   /**< the layout pin, \<scheme\>:\<sha256\> */
    int own_chain;      /**< 1 with isolated for real-time faults only: the plugin may run in its own chain's worker */
    char reason[160];        /**< with verdict refused, what refused it: the rating and its deciding code, or the check's
                                  own word; else empty */
    int crashed;        /**< 1 with verdict refused when what refused it is a crash of the plugin, or could not be
                             read and so may be one */
    char measured[40];  /**< of an older record (qualcost_older_pin), when it was measured, as the store writes it; else empty */
    int other_version;  /**< 1 when that older record is not known to be of the version installed */
} qualcost_pin_t;

/** The history class the adjusted verdicts are read under (the host_class setting, else the class of this machine).
 *
 * PRE: none.
 * POST: the next pin is read under this class, whatever was read before.
 * @param klass the class, arch/cores/clock; NULL or "" reads every class's adjustment
 */
void qualcost_use_history_class(const char *klass);

/** The pin the store gives the files of an installed plugin: every record of the plugin (format, id, and for a CLAP the
 * main binary's name) from this machine's platform class, or from any when that is not known, whose file list is exactly these files and digests, read through pqdb_pin_of under
 * QUALCOST_HOST_PROFILE and the history class (qualcost_use_history_class). Of several, the worst verdict stands (refused
 * for a crash over refused over isolated over isolated for real-time faults only, pqdb_own_chain_of, over in-process over
 * none), and the pool word only when every one that gives a verdict other than refused says it. A quick check of exactly
 * these files that ended with no figures (pqdb_no_figures_of) is a refusal, its layout unknown when no record gives one; it is said on stderr,
 * once for the store qualcost_store keeps.
 *
 * A refused pin says why (reason).
 *
 * PRE: with a store, an id and n > 0: format, path, digest and out are not NULL, and both lists hold n entries.
 * POST: 1 and *out the pin, or 0 and *out as it was. From the store qualcost_store keeps, the same as at the first time it
 *       was asked, unless the reader refused then.
 * @param db the open store, or NULL for none
 * @param format the store's format word: clap or lv2
 * @param id the CLAP id or the LV2 URI, in either spelling of an IRI
 * @param binary for a CLAP, the .clap file's name as the pin holds it; NULL for an LV2 plugin
 * @param n how many files
 * @param path the files, relative to the bundle, as the pin holds them
 * @param digest their SHA-256s in hex
 * @param out the pin, set when 1 is returned
 * @return 1 when a record holds exactly these files and gives a whole pin, 0 when none does, -1 when none was found and
 *         the reader refused a question, so that one may be there
 */
int qualcost_pin(pqdb *db, const char *format, const char *id, const char *binary, int n, char *const *path,
                 const char (*digest)[65], qualcost_pin_t *out);

/** The class of machine an older record must have been measured on (machine_platform).
 *
 * PRE: none.
 * POST: the next older record is looked for in this class, whatever was read before.
 * @param klass a word of QUALIFICATION_HOST_CLASSES; NULL or "" uses no older record
 */
void qualcost_use_platform_class(const char *klass);

/** The pin the newest record of a plugin gives, whatever build of it was measured: for a plugin whose files as installed
 * have no record (qualcost_pin says 0). Only a record of the platform class counts, and only the newest: of the version
 * installed when there is one, else of any. Of two measured at one time, the one that asks for more. The order in which the
 * store gives them never decides.
 *
 * A record whose measuredAt begins with no day, YYYY-MM-DD, ranks below every one that says its day, of any version, and
 * gives no pin. When it is of the version installed and refuses the plugin, no record that asks for less gives one either, and
 * the log says why; one that went well, or of another version, changes nothing. A record the reader refuses to give is not guessed: no older record gives a pin then.
 *
 * A record of the same version (the store's tested_version) gives its pin whole, a crash too, as one of the installed files
 * does; only the layout is unknown, a digest of the files that were measured. A version that the record or the caller does
 * not know, or of zeros alone (0.0, 0.0.0), is no same version.
 *
 * A record of another version says how the plugin runs alone and nothing more: isolated for one that was measured, whatever
 * its verdict, and refused with its reason for one past a limit. No own chain, no thread pool, the layout unknown. A record
 * that a crash refuses, or a cause that could not be read, gives no pin. Neither does one of any version with no verdict.
 * A quick check of another build that ended with no figures is not seen: the reader answers for files it is given (pqdb_no_figures_of), and those are not known.
 *
 * PRE: with a store and an id: format and out are not NULL.
 * POST: 1 and *out the pin, its measured not empty, and its crashed 0 for another version; or 0 and *out as it was.
 * @param db the open store, or NULL for none
 * @param format the store's format word: clap or lv2
 * @param id the CLAP id or the LV2 URI, in either spelling of an IRI
 * @param version the version installed, as the store writes tested_version; NULL for one not known
 * @param out the pin, set when 1 is returned
 * @return 1 when such a record gives a pin, 0 otherwise
 */
int qualcost_older_pin(pqdb *db, const char *format, const char *id, const char *version, qualcost_pin_t *out);

/**
 * @brief Whether a reason code of a check says that the plugin crashed.
 *
 * @param code the code, "probe.crashed" for one, or NULL
 * @return 1 for a crash of the plugin, 0 for every other code and for none
 */
int qualcost_code_is_crash(const char *code);

#endif
