/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/*
 * The qualification reader is optional (plugin-hostd#454): built with a PQDB_SONAME no machine has, src/pqdb_load.c
 * refuses every open by name (qualification-db.absent), the daemon's store opener (qualcost_open) gives no store, and
 * every read on no store is "no figure": no cost, no cell, no pin. The daemon then qualifies an add with no verdict.
 */
#include <stdio.h>
#include <string.h>

#include "qualcost.h"

static int failures;

static void check(int ok, const char *what)
{
    printf("%s %s\n", ok ? "ok" : "FAIL", what);
    failures += !ok;
}

int main(void)
{
    pqdb *db = (pqdb *)1;
    pqdb_error err = { NULL, "" };
    int st = pqdb_open(PQDB_SCOPE_USER, &db, &err);

    check(st != 0, "an open with no reader installed is refused");
    check(db == NULL, "  ... and gives no handle");
    check(err.code && !strcmp(err.code, "qualification-db.absent"), "  ... by the name qualification-db.absent");
    check(strstr(err.message, "libplugin-qualification-db-absent.so.0") != NULL, "  ... its message names the library");
    check(!strcmp(pqdb_code(st), "qualification-db.absent"), "pqdb_code names the refusal too");
    st = pqdb_open_at("/nonexistent", NULL, NULL, &db, &err);
    check(st != 0 && db == NULL, "the test opener is refused the same way");
    check(qualcost_open() == NULL, "the daemon's store opener gives no store (a plugin has no verdict from it)");
    check(qualcost_read(NULL, "urn:x", 48000, 128) < 0, "no store: no cost");
    /* pqdb_each(NULL, ...) is the caller's fault, with the reader or without it (pqdb.h: PRE db, q and each are not NULL,
     * checked by src/pqdb_load.c as by the reader since plugin-qualification-db 6fcb8a0c7) */
    check(pqdb_changed(NULL) == 0, "no store: nothing changed");
    qualcost_close(NULL);
    return failures ? 1 : 0;
}
