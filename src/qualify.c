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

#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/inotify.h>

#include <omx-contract/check.h>
#include <plugin-hostd-protocol/surface.h>

#include "fsutil.h"
#include "writer.h"
#include "pins.h"
#include "qualify.h"

const char *qualify_dir(void)
{
    static char dir[PATH_MAX];
    char base[PATH_MAX];

    if (!pins_store_dir_of(base, sizeof(base)) || snprintf(dir, sizeof(dir), "%s/" PHD_QUALIFY_SPOOL_DIR, base) >= (int)sizeof(dir))
        return "";
    return dir;
}

/* the name of a request: the uri's characters that are safe, and the FNV-1a of the whole uri so two uris never share one */
static int request_path(const char *uri, char *path, size_t size)
{
    const char *dir = qualify_dir();
    char safe[64];
    /* the basis the request names were first written with (one digit short of FNV's own): a name already spooled
     * keeps its name */
    uint64_t h = fs_fnv1a64(1469598103934665603ULL, uri);
    size_t n, k = 0;

    if (!*dir)
        return -1;
    for (n = 0; uri[n]; n++)
    {
        if (k + 1 < sizeof(safe) && ((uri[n] >= 'a' && uri[n] <= 'z') || (uri[n] >= 'A' && uri[n] <= 'Z') ||
                                     (uri[n] >= '0' && uri[n] <= '9') || uri[n] == '.' || uri[n] == '-'))
            safe[k++] = uri[n];
    }
    safe[k] = '\0';
    return snprintf(path, size, "%s/%s-%016llx" PHD_QUALIFY_REQUEST_SUFFIX, dir, safe, (unsigned long long)h) >= (int)size ? -1 : 0;
}

/* the uris asked this run: a request is written by the writer thread, so the file may not be there yet when the
 * plugin is added again, and it is asked once however often */
static char **g_asked;
static int g_nasked;

int qualify_asked(const char *uri)
{
    int n;

    for (n = 0; n < g_nasked; n++)
        if (!strcmp(g_asked[n], uri))
            return 1;
    return 0;
}

/** the answer's name beside a request: the request's own with the runner's suffix.
 * PRE: request is a request's path, answer holds `size` bytes, more than none.
 * POST: 0 with the path, or -1 when it does not fit. */
static int answer_path(const char *request, char *answer, size_t size)
{
    const size_t stem = strlen(request) - strlen(PHD_QUALIFY_REQUEST_SUFFIX);
    int rc;

    OMXC_PRE(strlen(request) > strlen(PHD_QUALIFY_REQUEST_SUFFIX) && size > 0);
    rc = snprintf(answer, size, "%.*s" QUALIFY_ANSWER_SUFFIX, (int)stem, request) >= (int)size ? -1 : 0;
    OMXC_POST(rc != 0 || strlen(answer) > stem);
    return rc;
}

/* the kernel's word on what lands in the spool; -1 while it is not watched */
static int g_watch = -1;

/** watches the spool for the answers of the checks, once: the kernel says what lands there, so no file is asked for.
 * PRE: dir is the spool's directory, which exists.
 * POST: none: a spool that cannot be watched is said on stderr, and its answers count at the next load. */
static void spool_watch(const char *dir)
{
    static int said;

    OMXC_PRE(dir != NULL && *dir != '\0');
    if (g_watch >= 0)
        return;
    g_watch = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    /* the runner renames an answer into place; one written in place counts once it is whole */
    if (g_watch >= 0 && inotify_add_watch(g_watch, dir, IN_MOVED_TO | IN_CLOSE_WRITE | IN_ONLYDIR) >= 0)
        return;
    if (!said++)
        fprintf(stderr, "plugin-hostd: %s cannot be watched: %s; a verdict counts at the next add, plan or pin_reload\n", dir,
                strerror(errno));
    if (g_watch >= 0)
        close(g_watch);
    g_watch = -1;
}

/** whether a check ended since the last look: its runner put an answer into the spool. What the answer says is not read
 * here: the verdict is the store's.
 * PRE: none.
 * POST: 1 when an answer landed, or when the kernel lost count of what did; else 0. */
int qualify_answer_landed(void)
{
    char events[4096] __attribute__((aligned(__alignof__(struct inotify_event))));
    const size_t suffix = strlen(QUALIFY_ANSWER_SUFFIX);
    int landed = 0, gone = 0;
    ssize_t got = 0, at;

    while (g_watch >= 0 && (got = read(g_watch, events, sizeof(events))) > 0)
        for (at = 0; at < got;)
        {
            const struct inotify_event *e = (const struct inotify_event *)(events + at);
            /* the name is padded with NULs; an event of the directory itself has none */
            const size_t len = e->len ? strlen(e->name) : 0;

            if ((e->mask & IN_Q_OVERFLOW) || (len > suffix && !strcmp(e->name + len - suffix, QUALIFY_ANSWER_SUFFIX)))
                landed = 1;
            /* the directory was removed: the next request makes it, and watches it, again */
            if (e->mask & IN_IGNORED)
                gone = 1;
            at += (ssize_t)(sizeof(*e) + e->len);
        }
    if (gone)
    {
        close(g_watch);
        g_watch = -1;
    }
    OMXC_POST(landed == 0 || landed == 1);
    return landed;
}

/** the request of a uri handed to the writer, unless one is asked or waits for its check.
 * PRE: uri is a plugin's uri, not empty.
 * POST: 1 when one was handed over and no answer lies beside it, 0 when one was asked before, -1 when it could not be. */
int qualify_request(const char *uri, writer_done_fn done, void *arg)
{
    char path[PATH_MAX], answer[PATH_MAX], dir[PATH_MAX], *body, **grown;
    size_t cap = 4096, len;
    const char *file, *digest;
    int n;

    OMXC_PRE(uri != NULL && *uri != '\0');
    if (request_path(uri, path, sizeof(path)) != 0 || answer_path(path, answer, sizeof(answer)) != 0)
        return -1;
    snprintf(dir, sizeof(dir), "%s/", qualify_dir());
    /* the directory is made here, with no sync: the command loop never waits on the disk, the file is the writer's */
    if (fs_mkdir_parents(dir) != 0)
        return -1;
    spool_watch(dir);
    if (qualify_asked(uri) || (access(path, F_OK) == 0 && access(answer, F_OK) != 0))
        return 0;
    /* an answer from before is about the files of then, and the runner runs no request that has one: both go, the request
     * first, so that the runner never meets the old request with no answer */
    if ((unlink(path) != 0 && errno != ENOENT) || (unlink(answer) != 0 && errno != ENOENT))
        return -1;
    for (n = 0; pins_file_at(uri, n, &file, &digest) == 0; n++)
        cap += strlen(file) + strlen(digest) + 16;
    body = malloc(cap);
    grown = realloc(g_asked, (g_nasked + 1) * sizeof(char *));
    if (!body || !grown || !(grown[g_nasked] = strdup(uri)))
    {
        free(body);
        if (grown)
            g_asked = grown;
        return -1;
    }
    g_asked = grown;
    g_nasked++;
    len = (size_t)snprintf(body, cap, PHD_QUALIFY_REQUEST_URI " %s\n", uri);
    for (n = 0; len < cap && pins_file_at(uri, n, &file, &digest) == 0; n++)
        len += (size_t)snprintf(body + len, cap - len, PHD_QUALIFY_REQUEST_FILE " %s %s\n", file, digest);
    OMXC_POST(qualify_asked(uri));
    /* writer_put owns body from here; its done is told on the loop once the request is on disk */
    return writer_put(path, body, len, 0, done, arg, "the qualify request %s: %s; the plugin stays bypassed with no check asked for") == 0 ? 1 : -1;
}

/** the request of the uri is answered: it goes, with the answer the runner put beside it.
 * PRE: uri is a plugin's uri, not empty.
 * POST: 1 when there was a request, else 0; the uri is asked no more. */
int qualify_answered(const char *uri)
{
    char path[PATH_MAX], answer[PATH_MAX];
    int n, there;

    OMXC_PRE(uri != NULL && *uri != '\0');
    /* asked again if it is added again and has no verdict then */
    for (n = 0; n < g_nasked; n++)
        if (!strcmp(g_asked[n], uri))
        {
            free(g_asked[n]);
            g_asked[n] = g_asked[--g_nasked];
            break;
        }
    if (request_path(uri, path, sizeof(path)) != 0)
        return 0;
    there = unlink(path) == 0;
    if (answer_path(path, answer, sizeof(answer)) == 0)
        (void)unlink(answer);
    OMXC_POST(!qualify_asked(uri));
    return there;
}
