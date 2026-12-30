/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/*
 * The qualification store's reader, loaded when it is first asked for (plugin-hostd#454; owner ruling 2026-12-06: the
 * records and plugin-qualification-db are OPTIONAL for plugin-hostd, which qualifies in real time when a verdict is
 * missing, so neither may block its promotion, release or install).
 *
 * The daemon is not linked with libplugin-qualification-db: these definitions of the pqdb_* functions it calls load
 * PQDB_SONAME with dlopen once and pass every call through. When the library is not installed (or lacks a function),
 * pqdb_open and pqdb_open_at refuse with the code qualification-db.absent, which the daemon already reads as "no store":
 * no plugin has a figure or a pin from the store, and an add with no verdict is qualified as it is added. The other
 * functions are only reached with a handle an open gave, so with no library they answer as for an empty store.
 *
 * Three functions are optional by themselves. pqdb_own_chain_of, which a reader older than it does not have: the daemon then
 * hears 0 for every record, so an isolated plugin runs alone. pqdb_verdict_of, which says a record is rated unsuitable and
 * why: the daemon then hears 1, no verdict, and refuses a plugin whose pin refuses it, for the cause may be a crash.
 * pqdb_record_json, which holds the code of the run alone: the daemon then hears 1 and takes that code for unread. No
 * reader is refused for want of them; one line in the log for each that is missing says what that costs.
 *
 * Pre: none (any thread; the load is done once, under pthread_once). Post: either every function but the optional ones
 * resolves from PQDB_SONAME, or none does and the opens say why by name.
 */

#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>

#include <omx-contract/check.h>
#include <plugin-hostd/pqdb.h>

#ifndef PQDB_SONAME
#define PQDB_SONAME "libplugin-qualification-db.so.0"
#endif

/* The test builds only (PQDB_SONAME_ENV, defined by the Makefile's test rules and never by the packaged daemon's, which
 * tests/no_test_seam.py holds): the variable it names, when set, names the reader to load instead of PQDB_SONAME, so the
 * store tests plugin-hostd-tests installs run over the reader a consumer has just built (plugin-hostd-store-tests
 * --reader; owner ruling 2026-12-17, "ship prebuilt tests"). The packaged daemon reads no variable for its reader. */
#ifdef PQDB_SONAME_ENV
#include <stdlib.h>
#endif

/** the reader to load. PRE: none. POST: a non-empty name: the variable's value in a test build that names one, else
 * PQDB_SONAME. */
static const char *reader_soname(void)
{
    const char *name = PQDB_SONAME;
#ifdef PQDB_SONAME_ENV
    const char *named = getenv(PQDB_SONAME_ENV);

    if (named && *named)
        name = named;
#endif
    OMXC_POST(name != NULL && *name != '\0');
    return name;
}

static struct
{
    void *handle;
    int (*open)(pqdb_scope, pqdb **, pqdb_error *);
    int (*open_at)(const char *, const char *, const char *, pqdb **, pqdb_error *);
    void (*close)(pqdb *);
    const char *(*code)(int);
    int (*each)(const pqdb *, const pqdb_query *, int (*)(const pqdb_result *, void *), void *);
    int (*files)(const pqdb *, const pqdb_result *, int (*)(const char *, const char *, void *), void *);
    int (*pin_of)(const pqdb *, const pqdb_result *, const char *, const char *, pqdb_pin *);
    int (*no_figures_of)(const pqdb *, const char *, const char *, const char *, int, const char *const *,
                         const char *const *, const char **);
    int (*changed)(const pqdb *);
    int (*own_chain_of)(const pqdb *, const pqdb_result *, const char *, const char *);     /* NULL: the reader has none */
    int (*verdict_of)(const pqdb *, const pqdb_result *, const char *, pqdb_verdict *);         /* the same */
    int (*record_json)(const pqdb *, const pqdb_result *, char **, pqdb_error *);               /* the same */
} R;
static pthread_once_t g_once = PTHREAD_ONCE_INIT;
static char g_why[200];

#define PQDB_ABSENT "qualification-db.absent"

/** resolves one function into *slot. PRE: h is an open library, name and slot are not NULL. POST: 0 and *slot the
 * function, or -1 with g_why naming the library and the function. */
static int resolve(void *h, const char *name, void *slot)
{
    void *f;

    OMXC_PRE(h != NULL && name != NULL && slot != NULL);
    f = dlsym(h, name);
    if (!f)
    {
        snprintf(g_why, sizeof(g_why), "%s has no %s", reader_soname(), name);
        OMXC_POST(g_why[0] != '\0');
        return -1;
    }
    memcpy(slot, &f, sizeof(f));
    return 0;
}

/* the functions a reader may lack, and what the daemon does without each */
static const struct
{
    const char *name;
    void *slot;
    const char *cost;
} g_optional[] = {
    { "pqdb_own_chain_of", &R.own_chain_of,
      "a plugin isolated for real-time faults only runs alone, in a worker of its own, and takes more memory" },
    { "pqdb_verdict_of", &R.verdict_of, "a plugin rated unsuitable is known by its pin alone, not by its rating" },
    { "pqdb_record_json", &R.record_json, "why a plugin's run alone was refused is not read, and may be a crash" },
};

/** The optional functions resolved. PRE: h is an open library. POST: each slot holds the reader's function, or NULL when it
 * has none, which one line in the log says with its cost. */
static void resolve_optional(void *h)
{
    unsigned n, missing = 0;

    OMXC_PRE(h != NULL);
    for (n = 0; n < sizeof(g_optional) / sizeof(*g_optional); n++)
    {
        void *f = dlsym(h, g_optional[n].name);

        memcpy(g_optional[n].slot, &f, sizeof(f));
        missing += !f;
        if (!f)
            fprintf(stderr, "plugin-hostd: the qualification store's reader %s has no %s: %s\n", reader_soname(),
                    g_optional[n].name, g_optional[n].cost);
    }
    OMXC_POST((missing == 0) == (R.own_chain_of && R.verdict_of && R.record_json));
}

/** PRE: none (run once, under pthread_once). POST: R.handle is set exactly when every function but the optional ones
 * resolved; else g_why says why. */
static void load(void)
{
    const char *soname = reader_soname();
    void *h = dlopen(soname, RTLD_NOW | RTLD_LOCAL);

    if (!h)
    {
        const char *e = dlerror();

        snprintf(g_why, sizeof(g_why), "%s%s", e ? e : soname, e ? "" : ": not found");
        OMXC_POST(R.handle == NULL && g_why[0] != '\0');
        return;
    }
    if (resolve(h, "pqdb_open", &R.open) || resolve(h, "pqdb_open_at", &R.open_at) || resolve(h, "pqdb_close", &R.close) ||
        resolve(h, "pqdb_code", &R.code) || resolve(h, "pqdb_each", &R.each) || resolve(h, "pqdb_files", &R.files) ||
        resolve(h, "pqdb_pin_of", &R.pin_of) || resolve(h, "pqdb_no_figures_of", &R.no_figures_of) ||
        resolve(h, "pqdb_changed", &R.changed))
    {
        dlclose(h);
        OMXC_POST(R.handle == NULL && g_why[0] != '\0');
        return;
    }
    resolve_optional(h);
    R.handle = h;
    OMXC_POST(R.handle != NULL);
}

static int loaded(void)
{
    pthread_once(&g_once, load);
    return R.handle != NULL;
}

/* the refusal of an open with no reader: the code by name, the message naming the library and why */
static int absent(pqdb **out, pqdb_error *err)
{
    if (out)
        *out = NULL;
    if (err)
    {
        err->code = PQDB_ABSENT;
        /* the message names why (at most 255 bytes, a long dlerror cut): the store-less meaning is the code's */
        snprintf(err->message, sizeof(err->message), "the qualification store's reader is not installed: %.200s", g_why);
    }
    return 1;
}

int pqdb_open(pqdb_scope scope, pqdb **out, pqdb_error *err)
{
    int st;

    OMXC_PRE(out != NULL);
    st = loaded() ? R.open(scope, out, err) : absent(out, err);  /* READER-OPTIONAL-MARK */
    OMXC_POST(st != 0 || *out != NULL);
    return st;
}

int pqdb_open_at(const char *base, const char *user, const char *contract_dir, pqdb **out, pqdb_error *err)
{
    int st;

    OMXC_PRE(base != NULL && out != NULL);
    st = loaded() ? R.open_at(base, user, contract_dir, out, err) : absent(out, err);
    OMXC_POST(st != 0 || *out != NULL);
    return st;
}

void pqdb_close(pqdb *db)
{
    if (db && loaded())
        R.close(db);
}

const char *pqdb_code(int status)
{
    const char *name = loaded() ? R.code(status) : status ? PQDB_ABSENT : NULL;

    OMXC_POST(status != 0 || name == NULL);
    return name;
}

int pqdb_each(const pqdb *db, const pqdb_query *q, int (*each)(const pqdb_result *, void *), void *ctx)
{
    OMXC_PRE(db != NULL && q != NULL && each != NULL);
    return db && loaded() ? R.each(db, q, each, ctx) : 0;
}

int pqdb_files(const pqdb *db, const pqdb_result *r, int (*each)(const char *, const char *, void *), void *ctx)
{
    OMXC_PRE(db != NULL && r != NULL && each != NULL);
    return db && loaded() ? R.files(db, r, each, ctx) : -1;
}

int pqdb_pin_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class, pqdb_pin *out)
{
    int st;

    OMXC_PRE(db != NULL && r != NULL && host != NULL && out != NULL);
    st = db && loaded() ? R.pin_of(db, r, host, history_class, out) : -1;
    OMXC_POST(st != 1 || (out->verdict == NULL && out->pool == NULL));
    return st;
}

int pqdb_own_chain_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class)
{
    int st;

    OMXC_PRE(db != NULL && r != NULL && host != NULL);
    st = !db || !loaded() ? -1 : R.own_chain_of ? R.own_chain_of(db, r, host, history_class) : 0;
    OMXC_POST(st != 1 || R.own_chain_of != NULL);
    return st;
}

int pqdb_verdict_of(const pqdb *db, const pqdb_result *r, const char *host, pqdb_verdict *out)
{
    int st;

    OMXC_PRE(db != NULL && r != NULL && host != NULL && out != NULL);
    st = loaded() && R.verdict_of ? R.verdict_of(db, r, host, out) : 1;
    OMXC_POST(st != 0 || R.verdict_of != NULL);
    return st;
}

int pqdb_record_json(const pqdb *db, const pqdb_result *r, char **json, pqdb_error *err)
{
    int st;

    OMXC_PRE(db != NULL && r != NULL && json != NULL && err != NULL);
    *json = NULL;
    st = loaded() && R.record_json ? R.record_json(db, r, json, err) : 1;
    OMXC_POST(st != 0 || R.record_json != NULL);
    return st;
}

int pqdb_no_figures_of(const pqdb *db, const char *format, const char *uri, const char *host, int n,
                       const char *const *path, const char *const *sha256, const char **reason)
{
    int got;

    OMXC_PRE(db != NULL && format != NULL && uri != NULL && host != NULL && (n <= 0 || (path != NULL && sha256 != NULL)));
    got = db && loaded() ? R.no_figures_of(db, format, uri, host, n, path, sha256, reason) : 0;
    OMXC_POST(got != 1 || reason == NULL || *reason != NULL);
    return got;
}

int pqdb_changed(const pqdb *db)
{
    int changed = db && loaded() ? R.changed(db) : 0;

    OMXC_POST(changed == 0 || changed == 1);
    return changed;
}
