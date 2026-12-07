/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/*
 * The qualification store's reader, loaded when it is first asked for (plugin-hostd#454; owner ruling 2026-12-06: the
 * records and plugin-db-qualification are OPTIONAL for plugin-hostd, which qualifies in real time when a verdict is
 * missing, so neither may block its promotion, release or install).
 *
 * The daemon is not linked with libplugin-qualification-db: these definitions of the pqdb_* functions it calls load
 * PQDB_SONAME with dlopen once and pass every call through. When the library is not installed (or lacks a function),
 * pqdb_open and pqdb_open_at refuse with the code qualification-db.absent, which the daemon already reads as "no store":
 * no plugin has a figure or a pin from the store, and an add with no verdict is qualified as it is added. The other
 * functions are only reached with a handle an open gave, so with no library they answer as for an empty store.
 *
 * Pre: none (any thread; the load is done once, under pthread_once). Post: either every function resolves from
 * PQDB_SONAME, or none does and the opens say why by name.
 */

#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>

#include <plugin-qualification-db/pqdb.h>

#ifndef PQDB_SONAME
#define PQDB_SONAME "libplugin-qualification-db.so.0"
#endif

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
} R;
static pthread_once_t g_once = PTHREAD_ONCE_INIT;
static char g_why[200];

#define PQDB_ABSENT "qualification-db.absent"

/* resolves one function into *slot; 0, or -1 with g_why naming it */
static int resolve(void *h, const char *name, void *slot)
{
    void *f = dlsym(h, name);

    if (!f)
    {
        snprintf(g_why, sizeof(g_why), "%s has no %s", PQDB_SONAME, name);
        return -1;
    }
    memcpy(slot, &f, sizeof(f));
    return 0;
}

static void load(void)
{
    void *h = dlopen(PQDB_SONAME, RTLD_NOW | RTLD_LOCAL);

    if (!h)
    {
        const char *e = dlerror();

        snprintf(g_why, sizeof(g_why), "%s", e ? e : PQDB_SONAME ": not found");
        return;
    }
    if (resolve(h, "pqdb_open", &R.open) || resolve(h, "pqdb_open_at", &R.open_at) || resolve(h, "pqdb_close", &R.close) ||
        resolve(h, "pqdb_code", &R.code) || resolve(h, "pqdb_each", &R.each) || resolve(h, "pqdb_files", &R.files) ||
        resolve(h, "pqdb_pin_of", &R.pin_of) || resolve(h, "pqdb_no_figures_of", &R.no_figures_of) ||
        resolve(h, "pqdb_changed", &R.changed))
    {
        dlclose(h);
        return;
    }
    R.handle = h;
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
    return loaded() ? R.open(scope, out, err) : absent(out, err);  /* READER-OPTIONAL-MARK */
}

int pqdb_open_at(const char *base, const char *user, const char *contract_dir, pqdb **out, pqdb_error *err)
{
    return loaded() ? R.open_at(base, user, contract_dir, out, err) : absent(out, err);
}

void pqdb_close(pqdb *db)
{
    if (db && loaded())
        R.close(db);
}

const char *pqdb_code(int status)
{
    if (loaded())
        return R.code(status);
    return status ? PQDB_ABSENT : NULL;
}

int pqdb_each(const pqdb *db, const pqdb_query *q, int (*each)(const pqdb_result *, void *), void *ctx)
{
    return db && loaded() ? R.each(db, q, each, ctx) : 0;
}

int pqdb_files(const pqdb *db, const pqdb_result *r, int (*each)(const char *, const char *, void *), void *ctx)
{
    return db && loaded() ? R.files(db, r, each, ctx) : -1;
}

int pqdb_pin_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class, pqdb_pin *out)
{
    return db && loaded() ? R.pin_of(db, r, host, history_class, out) : -1;
}

int pqdb_no_figures_of(const pqdb *db, const char *format, const char *uri, const char *host, int n,
                       const char *const *path, const char *const *sha256, const char **reason)
{
    return db && loaded() ? R.no_figures_of(db, format, uri, host, n, path, sha256, reason) : 0;
}

int pqdb_changed(const pqdb *db)
{
    return db && loaded() ? R.changed(db) : 0;
}
