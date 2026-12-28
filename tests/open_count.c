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
 * internal call, which a preloaded open would not reach.
 *
 * With OPEN_COUNT_HASHES=1 the lines are the files the daemon hashes instead (a SHA-256 of libcrypto that ended over a
 * descriptor, plugin-db's phd_pin_fd_digest), and no open is one. */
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

static int hashes_only(void)
{
    const char *on = getenv("OPEN_COUNT_HASHES");

    return on && *on == '1';
}

static void put(const char *path)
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

static void note(const char *path)
{
    if (!hashes_only())
        put(path);
}

/* the descriptor a file is read through from a place in it (plugin-db's digest: its header first, then its bytes), until a
 * SHA-256 ends: that is the file it was taken of. A digest of words in memory places no descriptor and is no line */
static __thread int g_placed = -1;

__attribute__((visibility("default"))) off_t lseek(int fd, off_t offset, int whence)
{
    static off_t (*real)(int, off_t, int);

    if (!real)
        real = (off_t(*)(int, off_t, int))dlsym(RTLD_NEXT, "lseek");
    g_placed = fd;
    return real(fd, offset, whence);
}

__attribute__((visibility("default"))) int EVP_DigestFinal_ex(void *ctx, unsigned char *md, unsigned int *size)
{
    static int (*real)(void *, unsigned char *, unsigned int *);
    char link[64], path[4096];
    ssize_t n;

    if (!real)
        real = (int (*)(void *, unsigned char *, unsigned int *))dlsym(RTLD_NEXT, "EVP_DigestFinal_ex");
    if (hashes_only() && g_placed >= 0)
    {
        snprintf(link, sizeof(link), "/proc/self/fd/%d", g_placed);
        if ((n = readlink(link, path, sizeof(path) - 1)) > 0)
        {
            path[n] = '\0';
            put(path);
        }
    }
    g_placed = -1;
    return real(ctx, md, size);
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
    return real_open(path, flags, mode);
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
    return real(path, flags, mode);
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
    return real(dir, path, flags, mode);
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
