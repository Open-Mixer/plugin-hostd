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
#include "json.h"
#include "proc.h"
#include "qualcost.h"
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

/* how long an insert waits for a check at most, counted from its hold, so also while the checks of other plugins run
 * before its own: a check that takes longer, or that nobody starts, leaves the plugin to play alone in a worker of its own */
#define WAIT_MS         (2 * 60 * 1000LL)
/* what ends a wait without a verdict, as the log says it */
#define WAIT_ENDED      "its check ended with no verdict"
#define WAIT_TOO_LONG   "its check has not ended in time"
#define WAIT_NEVER      "it was not checked yet: no check of it started in time"
/* no answer of the runner is longer: a longer file says nothing */
#define ANSWER_MAX      (64 * 1024)

/** one plugin whose insert was held this run, and what became of the wait for its check.
 * @invariant `over-says-why`: a wait that is over, and no other, names what ended it (wait_check). */
typedef struct WAIT_T {
    char *uri;
    long long since_ms;
    enum { WAITING, CRASHED, OVER } state;
    int begun;                  /* the daemon saw its check start */
    const char *why;            /* what ended the wait, for the log; NULL while it is not over */
} wait_t;
static wait_t *g_waits;
static int g_nwaits;
static int g_over;              /* a wait is over that qualify_wait_over has not told */
static long long g_wait_ms = WAIT_MS;

/** the invariant of a wait, called at the end of every function here that changes its state.
 * PRE: w is not NULL.
 * POST: the wait has its uri, and is unchanged. */
static void wait_check(const wait_t *w)
{
    OMXC_PRE(w != NULL);
    OMXC_INVARIANT((w->state == OVER) == (w->why != NULL));
    OMXC_POST(w->uri != NULL);
}

/** the wait of a plugin whose insert was held this run.
 * PRE: uri is not NULL.
 * POST: a wait of that uri, or NULL when it never waited. */
static wait_t *wait_of(const char *uri)
{
    int n;

    OMXC_PRE(uri != NULL);
    for (n = 0; n < g_nwaits; n++)
        if (!strcmp(g_waits[n].uri, uri))
            break;
    OMXC_POST(n == g_nwaits || g_waits[n].uri != NULL);
    return n < g_nwaits ? &g_waits[n] : NULL;
}

/** the longest wait for a check.
 * PRE: ms is not negative.
 * POST: the limit is ms, or the daemon's own for 0. */
void qualify_use_wait(long long ms)
{
    OMXC_PRE(ms >= 0);
    g_wait_ms = ms ? ms : WAIT_MS;
    OMXC_POST(g_wait_ms > 0);
}

/** the insert of a plugin is held: its wait starts, unless it waited before.
 * PRE: uri is not empty.
 * POST: 0 and the uri has a wait, a new one not over; or -1 with no memory. */
int qualify_hold(const char *uri)
{
    wait_t *grown;

    OMXC_PRE(uri != NULL && *uri != '\0');
    if (wait_of(uri))
        return 0;
    if (!(grown = realloc(g_waits, (g_nwaits + 1) * sizeof(*grown))))
        return -1;
    g_waits = grown;
    if (!(grown[g_nwaits].uri = strdup(uri)))
        return -1;
    grown[g_nwaits].since_ms = proc_now_ms();
    grown[g_nwaits].begun = 0;
    grown[g_nwaits].why = NULL;
    grown[g_nwaits++].state = WAITING;
    wait_check(&grown[g_nwaits - 1]);
    OMXC_POST(!qualify_unanswered(uri));
    return 0;
}

/** whether the wait is over with no crash of the plugin, and what ended it.
 * PRE: uri is not NULL.
 * POST: the reason, not empty, or NULL; NULL for a uri that never waited. */
const char *qualify_unanswered(const char *uri)
{
    const wait_t *w;
    const char *why;

    OMXC_PRE(uri != NULL);
    w = wait_of(uri);
    why = w && w->state == OVER ? w->why : NULL;
    OMXC_POST(!why || *why);
    return why;
}

/** a wait is over: the insert goes live alone. One that was over before is told no second time, its reason is the new one.
 * PRE: w is a wait, why is a constant and not empty.
 * POST: w is over. */
static void wait_end(wait_t *w, const char *why)
{
    OMXC_PRE(w != NULL && why != NULL && *why != '\0');
    g_over |= w->state != OVER;
    w->state = OVER;
    w->why = why;
    wait_check(w);
    OMXC_POST(w->state == OVER);
}

/** the check of a plugin starts.
 * PRE: uri is not NULL.
 * POST: its wait knows it; a plugin that never waited is not noted. */
void qualify_check_begun(const char *uri)
{
    wait_t *w;

    OMXC_PRE(uri != NULL);
    if ((w = wait_of(uri)) != NULL)
        w->begun = 1;
    OMXC_POST(!w || w->begun);
}

/** the check of a plugin ended: a wait for it is over.
 * PRE: uri is not NULL.
 * POST: no wait of the uri is open; one that a crash ended stays so. */
void qualify_check_over(const char *uri)
{
    wait_t *w;

    OMXC_PRE(uri != NULL);
    if ((w = wait_of(uri)) != NULL && w->state != CRASHED)
        wait_end(w, WAIT_ENDED);
    OMXC_POST(!w || w->state != WAITING);
}

/** what the runner's answers say of the plugins whose insert is held: the check of one ended, by a crash of the plugin or
 * without. The verdict of an answer that stored one is the store's, which is read before a wait that is over counts. The
 * last answer holds: a crash that comes after the wait was over keeps the plugin's next insert held, and a live one plays on
 * PRE: none.
 * POST: no wait whose answer could be read is still open; with no memory nothing changed. */
static void answers_read(void)
{
    char path[PATH_MAX], answer[PATH_MAX], *text;
    cJSON *o;
    FILE *f;
    size_t len;
    int n;

    if (!(text = malloc(ANSWER_MAX)))
        return;
    for (n = 0; n < g_nwaits; n++)
    {
        if (request_path(g_waits[n].uri, path, sizeof(path)) != 0 ||
            answer_path(path, answer, sizeof(answer)) != 0 || !(f = fopen(answer, "re")))
            continue;
        len = fread(text, 1, ANSWER_MAX - 1, f);
        fclose(f);
        text[len] = '\0';
        o = jparse(text);
        if (qualcost_code_is_crash(jstr(o, "reason")))
        {
            g_waits[n].state = CRASHED;
            g_waits[n].why = NULL;
            wait_check(&g_waits[n]);
        }
        else
            wait_end(&g_waits[n], WAIT_ENDED);
        cJSON_Delete(o);
    }
    OMXC_POST(g_over == 0 || g_over == 1);
    free(text);
}

/** whether a wait ended since the last call; one past its limit ends here.
 * PRE: the limit is more than none.
 * POST: 0 or 1; no open wait is past the limit. */
int qualify_wait_over(void)
{
    const long long now = g_nwaits ? proc_now_ms() : 0;
    int n, over;

    OMXC_PRE(g_wait_ms > 0);
    for (n = 0; n < g_nwaits; n++)
        if (g_waits[n].state == WAITING && now - g_waits[n].since_ms >= g_wait_ms)
            wait_end(&g_waits[n], g_waits[n].begun ? WAIT_TOO_LONG : WAIT_NEVER);
    over = g_over;
    g_over = 0;
    OMXC_POST(over == 0 || over == 1);
    return over;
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
 * into the verdict, which is the store's: only whether the check of a held insert ended without one (answers_read).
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
    if (landed)
        answers_read();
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
    return writer_put(path, body, len, 0, done, arg, "the qualify request %s: %s; the runner is not asked for its check") == 0 ? 1 : -1;
}

/** the request of the uri is answered: it goes, with the answer the runner put beside it.
 * PRE: uri is a plugin's uri, not empty.
 * POST: 1 when there was a request, else 0; the uri is asked no more. */
int qualify_answered(const char *uri)
{
    char path[PATH_MAX], answer[PATH_MAX];
    int n, there;
    wait_t *w;

    OMXC_PRE(uri != NULL && *uri != '\0');
    if ((w = wait_of(uri)) != NULL)
    {
        free(w->uri);
        *w = g_waits[--g_nwaits];
    }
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

/** whether the plugin crashed the check of its files as installed.
 * PRE: uri is a plugin's uri, not empty.
 * POST: 1 with the wait and its request kept, or 0; a crash of files that are no longer installed is forgotten. */
int qualify_crashed(const char *uri)
{
    const wait_t *w;
    const char *file, *digest;
    char path[PATH_MAX], *text;
    size_t len = 0;
    FILE *f;
    int n, same = 1;

    OMXC_PRE(uri != NULL && *uri != '\0');
    w = wait_of(uri);
    if (!w || w->state != CRASHED)
        return 0;
    /* the request names the files that were checked; one that cannot be read leaves the crash as it is */
    if (request_path(uri, path, sizeof(path)) == 0 && (f = fopen(path, "re")) != NULL)
    {
        if ((text = malloc(ANSWER_MAX)) != NULL)
        {
            len = fread(text, 1, ANSWER_MAX - 1, f);
            text[len] = '\0';
            for (n = 0; len > 0 && len < ANSWER_MAX - 1 && same && pins_file_at(uri, n, &file, &digest) == 0; n++)
                same = strstr(text, digest) != NULL;
            free(text);
        }
        fclose(f);
    }
    if (!same)
        qualify_answered(uri);
    OMXC_POST(same == (wait_of(uri) != NULL));
    return same;
}
