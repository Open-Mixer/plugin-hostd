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
 * store, into the file WAITID_COUNT names (three native longs at its start, the file made and
 * sized by the test), so a test can tell how often the daemon asks one child whether it died and how often it opens the
 * store (its file, by path). With WAITID_COUNT unset it changes nothing. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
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

/* the store's opens: the daemon loads the store's reader with dlopen (src/pqdb_load.c, plugin-hostd#454), so its pqdb_open
 * is no symbol a preload can interpose; the reader's SQLite opens the store's file by path, through libc's open, and
 * that is counted: every open of the path PLUGIN_HOSTD_TEST_QUALIFICATION_STORE names, by any of the four entries */
static void count_store(const char *path)
{
    const char *store = getenv("PLUGIN_HOSTD_TEST_QUALIFICATION_STORE");
    long *c;

    if (path && store && *store && !strcmp(path, store) && (c = counts()))
        __atomic_fetch_add(&c[2], 1, __ATOMIC_RELAXED);
}

#define OPEN_MODE(flags, mode)                                                                                          \
    do                                                                                                                  \
    {                                                                                                                   \
        va_list ap;                                                                                                     \
        va_start(ap, flags);                                                                                            \
        mode = (flags & (O_CREAT | O_TMPFILE)) ? va_arg(ap, mode_t) : 0;                                                \
        va_end(ap);                                                                                                     \
    } while (0)

__attribute__((visibility("default"))) int open(const char *path, int flags, ...)
{
    static int (*real)(const char *, int, ...);
    mode_t mode;

    OPEN_MODE(flags, mode);
    if (!real)
        real = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
    count_store(path);
    return real(path, flags, mode);
}

__attribute__((visibility("default"))) int open64(const char *path, int flags, ...)
{
    static int (*real)(const char *, int, ...);
    mode_t mode;

    OPEN_MODE(flags, mode);
    if (!real)
        real = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open64");
    count_store(path);
    return real(path, flags, mode);
}

__attribute__((visibility("default"))) int openat(int dirfd, const char *path, int flags, ...)
{
    static int (*real)(int, const char *, int, ...);
    mode_t mode;

    OPEN_MODE(flags, mode);
    if (!real)
        real = (int (*)(int, const char *, int, ...))dlsym(RTLD_NEXT, "openat");
    count_store(path);
    return real(dirfd, path, flags, mode);
}

__attribute__((visibility("default"))) int openat64(int dirfd, const char *path, int flags, ...)
{
    static int (*real)(int, const char *, int, ...);
    mode_t mode;

    OPEN_MODE(flags, mode);
    if (!real)
        real = (int (*)(int, const char *, int, ...))dlsym(RTLD_NEXT, "openat64");
    count_store(path);
    return real(dirfd, path, flags, mode);
}
