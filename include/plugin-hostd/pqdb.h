/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/** @file
 * The qualification store's reader and writer (this repository's qualification store spec, sections 6 and 6.1).
 *
 * NEVER IN A REAL-TIME PATH. Every function here allocates, reads files and takes locks. A program reads a plugin's
 * figures when the plugin is added, outside its audio thread, and copies them. A handle is used by one thread at a
 * time; a program with several threads opens one handle each.
 *
 * Errors are strings by name: a refusal gives `pqdb_error.code` (`qualification-db.unreadable`, ... or a code of the
 * contract loader, passed through) and a message naming the file. A status is 0 or non-zero; `pqdb_code(status)`
 * gives the name of a refusal of this library.
 *
 * OWNED BY plugin-hostd (owner ruling 2026-12-17, plugin-hostd#26): the daemon is the consumer that states what it needs
 * of the store, so the interface is its own, shipped in plugin-hostd-devel as <plugin-hostd/pqdb.h>, and
 * plugin-qualification-db implements it ("this repository" above is that one: its store spec, its sections). That breaks
 * the release cycle plugin-hostd <-> plugin-qualification-db: neither the daemon's build nor its tests name a package of
 * the reader (the tests read tests/pqdb_double.c, a double of this interface), and the reader builds on plugin-hostd-devel.
 * Taken verbatim from plugin-qualification-db 4c40c815d (PQDB_SCHEMA_VERSION 7), each function given its PRE/POST line
 * (the contract ratchet: a moved function is a touched one). The include guard is the reader's on
 * purpose: a program that includes both headers while the reader still ships its own gets one definition.
 */
#ifndef PLUGIN_QUALIFICATION_DB_PQDB_H
#define PLUGIN_QUALIFICATION_DB_PQDB_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PQDB_SCHEMA_VERSION 7

typedef struct pqdb pqdb;                          /* an opened base and user layer; opaque */
typedef enum { PQDB_SCOPE_USER, PQDB_SCOPE_SYSTEM } pqdb_scope;

typedef struct { const char *code; char message[256]; } pqdb_error;  /* names the code, the file and the reason */

/* 0, or a refusal (non-zero; err->code names it). Production: the installed base and the scope's user layer; no path, no environment. */
/** PRE: out is not NULL. POST: 0 and *out an open handle (closed with pqdb_close), or non-zero, *out NULL and err (when given) naming the refusal. */
int  pqdb_open(pqdb_scope scope, pqdb **out, pqdb_error *err);
/* TEST AND COMMAND ONLY: the base, the user layer (NULL: none) and the contract directory, given (NULL: the installed one). */
/** PRE: base and out are not NULL. POST: 0 and *out an open handle, or non-zero, *out NULL and err (when given) naming the refusal and the file. */
int  pqdb_open_at(const char *base, const char *user, const char *contract_dir, pqdb **out, pqdb_error *err);
/* TEST AND COMMAND ONLY: where the rehash of a layer from 3 to 4 looks for a record's installed files (spec section 3.8):
   the home a leading ~ stands for, and the CLAP and LV2 search paths, each ':'-separated. A NULL field (or search NULL)
   is the default: the home of getpwuid(geteuid()), the format's default path. The library reads no environment: the
   command and the tests read HOME, CLAP_PATH and LV2_PATH and pass them here. */
typedef struct { const char *home, *clap_path, *lv2_path; } pqdb_search;
/* TEST AND COMMAND ONLY: pqdb_open_at, the rehash searching `search` */
/** PRE: base and out are not NULL. POST: as pqdb_open_at, the rehash having searched `search` (NULL: the defaults). */
int  pqdb_open_at_search(const char *base, const char *user, const char *contract_dir, const pqdb_search *search,
                         pqdb **out, pqdb_error *err);
/* 1 when the open found no base file: the base layer is empty (the store has no base records until the records migration
   ships), and every answer is the user layer's alone. Only ENOENT is absent: a base that exists and cannot be used is a refusal. */
/** PRE: db is an open handle. POST: 1 when the open found no base file, else 0; nothing read or changed. */
int  pqdb_base_absent(const pqdb *db);
/** PRE: none (NULL is no handle). POST: none checked (the handle and every string it gave are freed; NULL does nothing). */
void pqdb_close(pqdb *db);
/** PRE: none. POST: NULL for 0; else the name of a refusal status of this library, or NULL for a status that carries the loader's code. */
const char *pqdb_code(int status);                 /* the name of a refusal: "qualification-db.unreadable" ...; NULL for 0 and for a
                                                      status that carries the loader's own code (err->code) */

/* A query with every field optional: a string of NULL, and a rate or quantum of -1, is "any". 0 is not "any": a zeroed
   query asks for rate 0 and quantum 0 and matches nothing. Start from PQDB_QUERY_ANY and set the fields you filter on:
   pqdb_query q = PQDB_QUERY_ANY; q.sha256 = ...; */
/* positional, in the struct's order: valid C and C++11 (designated initializers are C++20); tests check the fields */
#define PQDB_QUERY_ANY { NULL, NULL, NULL, NULL, NULL, -1, -1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL }
typedef struct {
    const char *sha256, *format, *uri, *offer, *host_class;
    int rate, quantum;
    const char *pkg_format, *pkg_name, *pkg_version, *pkg_release, *pkg_distro, *pkg_arch;
    const char *binary_path;                        /* the main binary's path below its install root, as stored (exact) */
    const char *layer;                              /* "user": the scope's user layer only, no shadowing; "base": the base only;
                                                       NULL: both, merged (section 4). Any other name is refused:
                                                       qualification-db.layer-unknown */
} pqdb_query;

typedef struct {
    const char *layer;                              /* "user" or "base" */
    const char *sha256, *format, *uri, *offer, *host_class, *set;   /* set: NULL in the user layer */
    const char *pkg_format, *pkg_name, *pkg_version, *pkg_release, *pkg_distro, *pkg_arch;  /* NULL: not known */
    const char *binary_path;                        /* the record's, below its install root */
    const char *layout_scheme, *layout_sha256;      /* NULL: the record holds no layout */
    const char *tested_version;                     /* NULL: not known */
    int unpinnable;                                 /* 1 when the record's binary is unpinnable, else 0 */
    int rate, quantum;
    const char *outcome;                            /* the cell's outcome word */
    double cost_median_ns, cost_p_ns;  int cost_p; int has_cost;
    long latency_frames; int has_latency;           /* measured frames, else declared */
    long mem_first_kb, mem_per_instance_kb; int has_memory;
    const char *depth;                              /* how deep the record's run went: a word of QUALIFICATION_DEPTHS (section 3.11) */
    int under_load;                                 /* 1 when the run was measured on a machine under load, else 0 */
} pqdb_result;

/* Calls each(result, ctx) for every result the query matches, user first, a base result only when the user layer has
   no record of its shadow key (section 4), in key order. A non-zero return of each stops the walk and is returned.
   db, q and each are never NULL: a NULL is the caller's fault and aborts on the precondition, it is not a refusal. */
/** PRE: db, q and each are not NULL (a NULL aborts on the precondition). POST: none checked (each was called for every matching result in key order until it returned non-zero; that value, 0, or a refusal status). */
int  pqdb_each(const pqdb *db, const pqdb_query *q, int (*each)(const pqdb_result *, void *), void *ctx);

/* The per-file list of a result's record (what a pin matches on), in its order (ascending by path, bytewise), as
   each(path, sha256, ctx). Every cell of a record gives the same list. The strings are valid until each returns; the
   reader hashes nothing, the caller compares the list with what it hashed. A non-zero return of each stops the walk
   and is returned. 0, or a refusal status. */
/** PRE: db and r (a result of a walk of db) and each are not NULL. POST: none checked (each was called per file of r's record in path order until it returned non-zero; that value, 0, or a refusal status). */
int  pqdb_files(const pqdb *db, const pqdb_result *r, int (*each)(const char *path, const char *sha256, void *), void *ctx);
/* The same list with the scheme each sha256 was taken in (section 3.8): each(path, sha256, scheme, ctx), scheme "file/1"
   or "elf-load/1"; the strings are valid until each returns. A caller compares an entry with the installed file's digest
   in THAT scheme (phd_pin_fd_digest for elf-load/1, phd_pin_fd_digest_file for file/1). A non-zero return of each stops
   the walk and is returned. 0, or a refusal status. Added at 0.1.10; the soname is kept. */
/** PRE: db, r and each are not NULL. POST: as pqdb_files, each also given the scheme of the digest. */
int  pqdb_files_scheme(const pqdb *db, const pqdb_result *r,
                       int (*each)(const char *path, const char *sha256, const char *scheme, void *), void *ctx);

/* What the last refusal of pqdb_each said (the layer, the record, the column), or NULL; valid until the next call on the
   handle. pqdb_each refuses a figure that is not finite (a REAL of Infinity) as qualification-db.not-a-store. */
/** PRE: db is an open handle. POST: what the last refusal of pqdb_each said, or NULL; valid until the next call on db. */
const char *pqdb_message(const pqdb *db);

/* A number as JSON.stringify writes it (2 for 2.0, 1e-7, 0.1, 0 for -0), under the C locale whatever the program's, as
   pqdb_record_json writes its numbers. 0, or -1 for a value that is not finite or does not fit in `n` bytes. */
/** PRE: out holds n bytes. POST: 0 and out the number as JSON.stringify writes it, or -1 for a value not finite or not fitting. */
int  pqdb_number(double value, char *out, size_t n);

/* The record of a result as one JSON document of `plugin-qualify.qualification-record/1`, as this repository's
   qualification store spec (section 5) has its exporter write it: the same bytes as the Python exporter's, the sentences
   of section 3.5 absent. `*json` is memory the caller frees with free(). 0, or a refusal status with `err` filled; on a
   refusal `*json` is NULL. Every cell of a record gives the same document. */
/** PRE: db, r and json are not NULL. POST: 0 and *json the record's document (the caller frees it), or a refusal status, *json NULL and err filled. */
int  pqdb_record_json(const pqdb *db, const pqdb_result *r, char **json, pqdb_error *err);

/* What a layer holds per plugin (a plugin: a format and a uri), by format in format order, as
   each(format, plugins, offered, not_offered, ctx). `layer` is "user", "base" or NULL (both, merged as section 4). A
   plugin is offered when any of its records has a tier_offered row; two records of one plugin count once. The strings
   are valid until each returns; a non-zero return of each stops the walk and is returned. 0, or a refusal status. */
/** PRE: db and each are not NULL; layer is user, base or NULL. POST: each was called per format until it returned non-zero; that value, 0, or a refusal status. */
int  pqdb_counts(const pqdb *db, const char *layer,
                 int (*each)(const char *format, long plugins, long offered, long not_offered, void *), void *ctx);

/* The verdict of a result's record under one host profile: rating word, measured, qualified, deciding (NULL: none).
   0; 1 when the record has no verdict of that host; a refusal status otherwise. The strings are valid until the next
   pqdb_verdict_of or pqdb_close of the handle. */
typedef struct { const char *rating, *deciding; int measured, qualified; } pqdb_verdict;
/** PRE: db, r, host and out are not NULL. POST: 0 and *out the verdict of host; 1 when the record has none of host; else a refusal status. */
int  pqdb_verdict_of(const pqdb *db, const pqdb_result *r, const char *host, pqdb_verdict *out);
/* Every verdict of a result's record, in the record's order, as each(host, verdict, ctx); the strings are valid until each
   returns. A non-zero return of each stops the walk and is returned. 0, or a refusal status. */
/** PRE: db, r and each are not NULL. POST: each was called per verdict in the record's order until it returned non-zero; that value, 0, or a refusal status. */
int  pqdb_verdicts(const pqdb *db, const pqdb_result *r, int (*each)(const char *host, const pqdb_verdict *, void *), void *ctx);

/* The words of a result's record's pin under one host profile (this repository's qualification store spec, section 3.7,
   the pin a match gives plugin-hostd): `verdict` one of QUALIFICATION_PIN_VERDICTS (`in-process`, `isolated`, `refused`)
   or NULL for none, `pool` `cores` or `off` or NULL for none. The rule, from the stored rows: the host's verdict (not
   measured, `unknown` or none: no word; `unsuitable`: `refused`; `suitable`: `in-process`; `conditional`: `in-process`
   when it has a reason of rating `conditional` and every such reason's code is a groupable one, else `isolated`; the
   groupable codes are the words of the qualification domain's QUALIFICATION_GROUPABLE_CONDITIONAL_CODES, read at open);
   then the record's `isolated` step (`isolated` or `refused` is the word, `not-run` leaves none); then the history
   adjustment as the store records it (the latest block of `history_class`, any class for NULL, that holds a verdict of
   the host: its adjusted word, none for an adjusted null); then the `pool` step (`cores` or `off`, none for a `refused`
   word). 0; 1 when the record gives no whole pin (unpinnable, or no layout), with both words NULL; a refusal status
   otherwise. The words are string constants. */
typedef struct { const char *verdict, *pool; } pqdb_pin;
/** PRE: db, r, host and out are not NULL. POST: 0 and *out the pin words by the rule above; 1 when the record gives no whole pin, both words NULL; else a refusal status. */
int  pqdb_pin_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class, pqdb_pin *out);

/* Whether a record whose pin's verdict is `isolated` (pqdb_pin_of of the same arguments) is isolated for real-time faults
   only, so that the plugin may run in the worker of its own chain (plugin-hostd's docs/planner.md, 2.2 rule 2b). 1 when
   all of these hold, from the stored rows: that word is `isolated`; the host's verdict is measured and `conditional`;
   each of its reasons of rating `conditional` has a groupable code or one of the qualification domain's
   QUALIFICATION_OWN_CHAIN_CONDITIONAL_CODES, read at open, and at least one has one of the latter; no reason of it has
   the rating `unknown` or `unsuitable`, so a check that did not end is not among them; and the history block the pin
   takes its adjustment from (the latest of `history_class` that holds a verdict of the host) neither counts a crash of
   the plugin nor moved the verdict; a block that says nothing against the plugin, or none, leaves the answer. 0
   otherwise, for every record under a domain that does not have that item, and for a record that gives no whole pin; a
   refusal status otherwise. plugin-hostd asks it only of a reader that has it: without it every `isolated` plugin runs
   alone. */
/** PRE: db, r and host are not NULL. POST: 1 when the record's pin is isolated for real-time faults only, by the rule above; 0 when not; else a refusal status. */
int  pqdb_own_chain_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class);

/* A quick check that ran and ended with no figures (section 6.0; plugin-hostd's pins-from-the-store spec, section 9
   point 7, decided by the coordinator, the owner to confirm): 1 when a layer holds one of the plugin (format, the CLAP id
   or the LV2 URI) for the host whose file list is exactly these `n` files and SHA-256s, in their order, with `*reason`
   its word of QUALIFICATION_NO_FIGURES_REASONS (valid until the next call on the handle); its pin is verdict=refused.
   The user layer first, then the base. 0 when none, a refusal status otherwise. */
/** PRE: db, format, uri, host are not NULL; path and sha256 hold n entries. POST: 1 and *reason (when given) the word when a layer holds a check with no figures of exactly these files; 0 when none; else a refusal status. */
int  pqdb_no_figures_of(const pqdb *db, const char *format, const char *uri, const char *host, int n,
                        const char *const *path, const char *const *sha256, const char **reason);

/* 1 when a layer the handle opened is no longer the file it opened (device, inode, size or modification time of the file
   or of its -wal), or a layer absent at the open now exists; 0 otherwise. It opens nothing and reads no row: a program
   that keeps a handle asks it, cheaply, whether to open the store again. */
/** PRE: none (NULL is no handle: 0). POST: 0 or 1: 1 when a layer is no longer the file it opened or an absent one now exists, else 0; nothing opened or read. */
int  pqdb_changed(const pqdb *db);

/* ---- The writer (this repository's qualification store spec, section 6.1): the one writer of a layer ----
 *
 * Each call is one transaction. Every word is checked against the items of its column in the installed domains (or in
 * `contract_dir`, TEST AND COMMAND ONLY), and the binary's path, file list and key against the rules of the store,
 * exactly as tools/qualification_db.py checks them. A refusal writes nothing: the status is non-zero, pqdb_code()
 * gives NULL for it, and err->code names it with the module's own names (`word-unknown`, `field-type`,
 * `field-unmapped`, `schema-refused`, `no-figures-reason`, `contract.domain.absent`, ...); err->message says the record,
 * the field and the reason. `layer` is the layer file in place of the scope's (TEST AND COMMAND ONLY; NULL: the
 * scope's). A missing layer is created from the DDL of this library; one at an older user_version is migrated first.
 * The schema is the reader's, PQDB_SCHEMA_VERSION. Added at 0.1.15; the soname is kept. */

/* One record (a JSON document of plugin-qualify.qualification-record/1) into the layer, replacing the layer's record of
   the same shadow key (sha256, format, uri, offer, host_class) whole, and the plugin's records with no figures. Its
   name is its probe file's name without `.<offer>.probe.json`. `depth` and `under_load` are the marks of the run that
   measured it (section 3.11): a quick record of a first use under load is replaced whole by the full one of its key.
   PRE: record is one JSON document; offer and host_class are words of QUALIFICATION_OFFERS and QUALIFICATION_HOST_CLASSES;
        depth is a word of QUALIFICATION_DEPTHS (else word-unknown); under_load is 0 or 1 (else field-type).
   POST: 0 and the record of the key is this one, with its marks and one claim per cell; or a refusal and the layer as it
         was. */
/** PRE: record is one JSON document; offer, host_class and depth are words of their items; under_load is 0 or 1. POST: 0 and the layer's record of the key is this one, or a refusal and the layer as it was. */
int  pqdb_put(pqdb_scope scope, const char *layer, const char *contract_dir, const char *record, const char *offer,
              const char *host_class, const char *depth, int under_load, pqdb_error *err);
/* A quick check that ran and ended with no figures (section 6.0): the `n` files it was about, path[i] and sha256[i] in
   byte order of the path, and its reason. It replaces the plugin's earlier one of that host.
   PRE: reason is a word of QUALIFICATION_NO_FIGURES_REASONS (none: no-figures-reason); format and host words of their
        items; n >= 1; at the time it ended, NULL for now (UTC, YYYY-MM-DDTHH:MM:SSZ).
   POST: 0 and one record with no figures of (format, uri, host), these files; or a refusal and the layer as it was. */
/** PRE: reason is a word of QUALIFICATION_NO_FIGURES_REASONS; n >= 1; path and sha256 hold n entries. POST: 0 and one record with no figures of (format, uri, host), or a refusal and the layer as it was. */
int  pqdb_put_no_figures(pqdb_scope scope, const char *layer, const char *contract_dir, const char *format, const char *uri,
                         const char *host, const char *reason, int n, const char *const *path, const char *const *sha256,
                         const char *at, pqdb_error *err);
/* The layer's record of a shadow key, and its plugin row with its last record. A key the layer does not hold, and a
   layer that is not there, are no error and change nothing; the base is no layer of a scope and is never touched.
   PRE: sha256 is 64 lower-case hex digits (else field-type); format, uri, offer and host_class are given.
   POST: 0 and the layer holds no record of the key; or a refusal and the layer as it was. */
/** PRE: sha256 is 64 lower-case hex digits; format, uri, offer and host_class are given. POST: 0 and the layer holds no record of the key, or a refusal and the layer as it was. */
int  pqdb_delete(pqdb_scope scope, const char *layer, const char *contract_dir, const char *sha256, const char *format,
                 const char *uri, const char *offer, const char *host_class, pqdb_error *err);
/** BUILD ONLY: the `n` records of one set into a base being built (tools/records-db.py), in one transaction: records[i]
   a JSON document whose file in the set is <names[i]>.<offers[i]>.qualification.json, held under the set (set_class,
   set_name) as the base holds it. No record is replaced and no claim written: the builder settles the claims between
   sets and writes the words of the store. A refusal names the record <set_class>/<set_name>/<file name> and sets
   *refused_at (may be NULL) to its index. Every record of the call carries the marks `depth` and `under_load` (section
   3.11): one set is one kind of run.
   PRE: base is a base made from the DDL (store_info.user_layer 0, user_version 0 or PQDB_SCHEMA_VERSION) holding the set;
        depth is a word of QUALIFICATION_DEPTHS (else word-unknown); under_load is 0 or 1 (else field-type).
   POST: 0 and the records in the base in their order, each with the marks; or a refusal and the base as it was. */
int  pqdb_put_base(const char *base, const char *set_class, const char *set_name, const char *contract_dir, int n,
                   const char *const *records, const char *const *names, const char *const *offers, const char *depth,
                   int under_load, int *refused_at, pqdb_error *err);

#ifdef __cplusplus
}
#endif

#endif
