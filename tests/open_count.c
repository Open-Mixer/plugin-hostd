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

/* LD_PRELOAD into the daemon: every file it opens under OPEN_COUNT_ROOT is written as one line, `<pid> <path>`, to the
 * file OPEN_COUNT_LOG names (appended, one write each), so a test can tell how often one add reads a manifest or a
 * plugin's binary (plugin-hostd#422). The pid tells the daemon's opens from a worker's, which inherits the preload. With
 * either variable unset it changes nothing. fopen is replaced as well as open: glibc's fopen opens through its own
 * internal call, which a preloaded open would not reach. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int (*real_open)(const char *, int, ...);

static void note(const char *path)
{
    static int fd = -2;
    const char *root = getenv("OPEN_COUNT_ROOT");
    char line[4352];
    int n;

    if (!path || !root || !*root || strncmp(path, root, strlen(root)))
        return;
    if (fd == -2)
    {
        const char *log = getenv("OPEN_COUNT_LOG");

        if (!real_open)
            real_open = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
        fd = log && *log && real_open ? real_open(log, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644) : -1;
    }
    if (fd < 0)
        return;
    n = snprintf(line, sizeof(line), "%d %s\n", (int)getpid(), path);
    if (n > 0 && (size_t)n < sizeof(line) && write(fd, line, (size_t)n) < 0)
        return;
}

/* OPEN_COUNT_READS: the bytes each read(2) of a file opened under OPEN_COUNT_ROOT returned, one line `<pid> <bytes>
 * <path>`, so a test can tell how often a file was read through (hashed) and not only opened */
#define TRACKED_FDS 1024
static char *g_path_of_fd[TRACKED_FDS];

static void track(int fd, const char *path)
{
    const char *root = getenv("OPEN_COUNT_ROOT");

    if (fd < 0 || fd >= TRACKED_FDS)
        return;
    free(g_path_of_fd[fd]);
    g_path_of_fd[fd] = path && root && *root && !strncmp(path, root, strlen(root)) ? strdup(path) : NULL;
}

static void note_read(int fd, ssize_t got)
{
    static int log = -2;
    char line[4352];
    int n;

    if (got <= 0 || fd < 0 || fd >= TRACKED_FDS || !g_path_of_fd[fd])
        return;
    if (log == -2)
    {
        const char *name = getenv("OPEN_COUNT_READS");

        if (!real_open)
            real_open = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
        log = name && *name && real_open ? real_open(name, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644) : -1;
    }
    if (log < 0)
        return;
    n = snprintf(line, sizeof(line), "%d %zd %s\n", (int)getpid(), got, g_path_of_fd[fd]);
    if (n > 0 && (size_t)n < sizeof(line) && write(log, line, (size_t)n) < 0)
        return;
}

__attribute__((visibility("default"))) ssize_t read(int fd, void *buf, size_t size)
{
    static ssize_t (*real)(int, void *, size_t);
    ssize_t got;

    if (!real)
        real = (ssize_t(*)(int, void *, size_t))dlsym(RTLD_NEXT, "read");
    got = real(fd, buf, size);
    note_read(fd, got);
    return got;
}

__attribute__((visibility("default"))) int close(int fd)
{
    static int (*real)(int);

    if (!real)
        real = (int (*)(int))dlsym(RTLD_NEXT, "close");
    track(fd, NULL);
    return real(fd);
}

static mode_t mode_of(int flags, va_list ap)
{
    return (flags & O_CREAT) || (flags & O_TMPFILE) == O_TMPFILE ? (mode_t)va_arg(ap, int) : 0;
}

/* exported whatever -fvisibility the build uses: an interposer that is hidden interposes nothing */
__attribute__((visibility("default"))) int open(const char *path, int flags, ...)
{
    va_list ap;
    mode_t mode;

    va_start(ap, flags);
    mode = mode_of(flags, ap);
    va_end(ap);
    if (!real_open)
        real_open = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
    note(path);
    {
        int fd = real_open(path, flags, mode);

        track(fd, path);
        return fd;
    }
}

__attribute__((visibility("default"))) int open64(const char *path, int flags, ...)
{
    static int (*real)(const char *, int, ...);
    va_list ap;
    mode_t mode;

    va_start(ap, flags);
    mode = mode_of(flags, ap);
    va_end(ap);
    if (!real)
        real = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open64");
    note(path);
    {
        int fd = real(path, flags, mode);

        track(fd, path);
        return fd;
    }
}

__attribute__((visibility("default"))) int openat(int dir, const char *path, int flags, ...)
{
    static int (*real)(int, const char *, int, ...);
    va_list ap;
    mode_t mode;

    va_start(ap, flags);
    mode = mode_of(flags, ap);
    va_end(ap);
    if (!real)
        real = (int (*)(int, const char *, int, ...))dlsym(RTLD_NEXT, "openat");
    note(path);
    {
        int fd = real(dir, path, flags, mode);

        track(fd, path && path[0] == '/' ? path : NULL);
        return fd;
    }
}

__attribute__((visibility("default"))) FILE *fopen(const char *path, const char *how)
{
    static FILE *(*real)(const char *, const char *);

    if (!real)
        real = (FILE * (*)(const char *, const char *)) dlsym(RTLD_NEXT, "fopen");
    note(path);
    return real(path, how);
}

__attribute__((visibility("default"))) FILE *fopen64(const char *path, const char *how)
{
    static FILE *(*real)(const char *, const char *);

    if (!real)
        real = (FILE * (*)(const char *, const char *)) dlsym(RTLD_NEXT, "fopen64");
    note(path);
    return real(path, how);
}
