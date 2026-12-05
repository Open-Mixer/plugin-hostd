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

/* LD_PRELOAD into the daemon: every waitid is counted by its idtype, P_PID and P_ALL, and every open of the qualification
 * store (pqdb_open, pqdb_open_at), into the file WAITID_COUNT names (three native longs at its start, the file made and
 * sized by the test), so a test can tell how often the daemon asks one child whether it died and how often it opens the
 * store. With WAITID_COUNT unset it changes nothing. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

static long *counts(void)
{
    static long *map;
    static int tried;
    const char *path;
    int fd;

    if (tried)
        return map;
    tried = 1;
    path = getenv("WAITID_COUNT");
    if (!path || !*path || (fd = open(path, O_RDWR | O_CLOEXEC)) < 0)
        return NULL;
    map = mmap(NULL, 3 * sizeof(long), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (map == MAP_FAILED)
        map = NULL;
    return map;
}

/* exported whatever -fvisibility the build uses: an interposer that is hidden interposes nothing */
__attribute__((visibility("default"))) int waitid(idtype_t idtype, id_t id, siginfo_t *info, int options)
{
    static int (*real)(idtype_t, id_t, siginfo_t *, int);
    long *c = counts();

    if (!real)
        real = (int (*)(idtype_t, id_t, siginfo_t *, int))dlsym(RTLD_NEXT, "waitid");
    if (c && idtype == P_PID)
        __atomic_fetch_add(&c[0], 1, __ATOMIC_RELAXED);
    else if (c && idtype == P_ALL)
        __atomic_fetch_add(&c[1], 1, __ATOMIC_RELAXED);
    return real(idtype, id, info, options);
}

/* the store's opens, by their signatures in libplugin-qualification-db's pqdb.h (opaque pointers here: the shim is built
 * with no header of the library, and is loaded into processes that do not link it, which never call these) */
__attribute__((visibility("default"))) int pqdb_open(int scope, void **out, void *err)
{
    static int (*real)(int, void **, void *);
    long *c = counts();

    if (!real)
        real = (int (*)(int, void **, void *))dlsym(RTLD_NEXT, "pqdb_open");
    if (c)
        __atomic_fetch_add(&c[2], 1, __ATOMIC_RELAXED);
    return real(scope, out, err);
}

__attribute__((visibility("default"))) int pqdb_open_at(const char *base, const char *user, const char *contract_dir,
                                                        void **out, void *err)
{
    static int (*real)(const char *, const char *, const char *, void **, void *);
    long *c = counts();

    if (!real)
        real = (int (*)(const char *, const char *, const char *, void **, void *))dlsym(RTLD_NEXT, "pqdb_open_at");
    if (c)
        __atomic_fetch_add(&c[2], 1, __ATOMIC_RELAXED);
    return real(base, user, contract_dir, out, err);
}
