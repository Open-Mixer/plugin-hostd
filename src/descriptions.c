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

#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#include <omx-contract/check.h>
#include <plugin-hostd-protocol/errors.h>
#include <plugin-hostd-protocol/surface.h>

#include "added.h"
#include "confine.h"
#include "descriptions.h"
#include "descriptions_open.h"
#include "descriptors.h"
#include "formats.h"
#include "proc.h"
#include "proctree.h"
#include "qualify.h"
#include "relay.h"
#include "supervisor.h"

/* the programs of the ask (omx-panel docs/descriptions-store.md, section 7): plugin-qualify's single-plugin call, then
 * omx-panel's, then the three generators of an LV2 plugin's toolkit files */
#define ASK_QUALIFY     "plugin-qualify-sync"
/* one program that failed ends neither the ask nor the wait of the plugin */
#define ASK_FAILED_FMT  "plugin-hostd: %s: a program of the ask failed: "
#define ASK_PANEL       "omx-panel"
static const char *const ASK_GENERATORS[] = { "omx-complement-sync", "omx-modgui-sync", "omx-lv2ui-sync" };
#define ASK_GENERATORS_N (sizeof(ASK_GENERATORS) / sizeof(ASK_GENERATORS[0]))
#define ASK_STEPS_MAX   (2 + ASK_GENERATORS_N)
#define ASK_ARGS_MAX    12

/* What one program of an ask may take, with every process it starts. The time is counted from its start: the qualification
 * measures a plugin in up to 16 cells of 60 s each, and gets twice that less a little; the others read one plugin's files,
 * seconds of work, and get what a loaded box needs at idle priority. A qualification that waits so long for another one's
 * lock (a package's own sync, which measures this plugin too) ends as well.
 * The memory is a part of the machine's: plugin-hostd-probe holds a measured plugin to half of it and records a verdict
 * when it needs more, so the qualification may take that half and an eighth for itself; the others a quarter. */
#define ASK_QUALIFY_MS          (30 * 60 * 1000LL)
#define ASK_OTHER_MS            (10 * 60 * 1000LL)
#define ASK_QUALIFY_EIGHTHS     5
#define ASK_OTHER_EIGHTHS       2
#define ASK_LOOK_MS             1000        /* its memory is read this often */
#define ASK_FINISH_MS           1000        /* at the daemon's end: what SIGTERM is given, then what SIGKILL is */

/* the lowest priority a child is given: nice 19, SCHED_IDLE, and the idle I/O class (linux/ioprio.h) */
#define ASK_NICE                19
#define IOPRIO_WHO_PROCESS      1
#define IOPRIO_CLASS_IDLE       3
#define IOPRIO_CLASS_SHIFT      13

/* the store entry of a plugin as an add named it: what its pages are cut from */
typedef struct KNOWN_T {
    char *uri;
    desc_groups_t *groups;      /* NULL: no grouped verdict, the declared groups */
} known_t;

enum { ASK_WAITING, ASK_QUEUED, ASK_RUNNING, ASK_ENDED };

/** the ask of one key: it waits for the add's scan, then for its turn, runs its programs one after the other, and ends
 * once. One runs at a time, and g_asks is the queue, in the order of the adds: each measures its plugin, and two at once
 * would measure each other, and take the memory of the box between them.
 * @invariant `child-of-one-that-runs`: only an ask that runs has a child (asks_invariant: one of g_asks at most runs). */
typedef struct ASK_T {
    descriptors_key_t key;
    char *uri;                  /* the add's uri: what description_changed names */
    int state;
    char *argv[ASK_STEPS_MAX][ASK_ARGS_MAX];
    int steps, step;
    pid_t pid;
    long long began_ms, looked_ms;  /* the step's start, and when its memory was read last */
    char stopped[160];              /* why the step was stopped; its child is reaped at a later tick */
} ask_t;

static int (*g_opener)(omx_panel_store **out, omx_panel_store_error *err);
static known_t *g_known;
static int g_nknown;
static added_list_t g_added;    /* the adds whose store entry is not read yet */

/* the source of a plugin's description as installed, by the format and the path it was taken of */
typedef struct
{
    char *format, *path;
    char source[65];
} source_t;

/* what the adds that wait are read with. A rack's plugins are added in a row and share a store and often a bundle: opening the
 * store reads the whole contract and a source every Turtle file of the bundle, so both are kept from one add to the next,
 * until none waits and for ADDED_WAIT_MAX_MS at most: a layer or a bundle a writer replaced is read as it is from then on */
static struct
{
    omx_panel_store *store;
    source_t *source;
    int nsource;
    int64_t since_ms;
} g_kept;
static ask_t **g_asks;
static int g_nasks;
static int g_said_absent;
static long long g_limit_ms, g_limit_kb;        /* the test builds' own limits; 0: those above */
static int g_ask_unknown = DESC_ASK_DEFAULT;     /* the setting ask_unknown, as an ask word: auto is DESC_ASK_DEFAULT */

void descriptions_ask_unknown(const char *setting)
{
    g_ask_unknown = !strcmp(setting, PHD_ASK_UNKNOWN_ON) ? DESC_ASK_YES
                    : !strcmp(setting, PHD_ASK_UNKNOWN_OFF) ? DESC_ASK_NO : DESC_ASK_DEFAULT;
}

void descriptions_use_opener(int (*opener)(omx_panel_store **out, omx_panel_store_error *err))
{
    g_opener = opener;
}

/** @brief the test builds' limits of a program of the ask; descriptions_open.h says more
 *
 * PRE: neither is negative.
 * POST: none: a program that runs is held to them from the next tick on.
 */
void descriptions_use_limits(long long ms, long long kb)
{
    OMXC_PRE(ms >= 0 && kb >= 0);
    g_limit_ms = ms;
    g_limit_kb = kb;
}

/* ---------------------------------------------------------------- the store */

static void groups_free(desc_groups_t *g)
{
    size_t n, m;

    if (!g)
        return;
    for (n = 0; n < g->n; n++)
    {
        free(g->group[n].symbol);
        free(g->group[n].name);
        for (m = 0; m < g->group[n].nports; m++)
            free(g->group[n].ports[m]);
        free(g->group[n].ports);
    }
    free(g->group);
    free(g);
}

/* the groups of a grouped verdict, copied; NULL for any other verdict, none, or no memory (the declared groups then) */
static desc_groups_t *groups_copy(const omx_panel_store_entry *e)
{
    desc_groups_t *g;
    size_t n, m;
    int ok = 1;

    if (!e->group_outcome || strcmp(e->group_outcome, "grouped") || e->ngroups == 0)
        return NULL;
    if (!(g = calloc(1, sizeof(*g))) || !(g->group = calloc(e->ngroups, sizeof(*g->group))))
    {
        free(g);
        return NULL;
    }
    g->n = e->ngroups;
    for (n = 0; ok && n < e->ngroups; n++)
    {
        const omx_panel_store_group *in = &e->groups[n];
        desc_group_t *out = &g->group[n];

        ok = (out->symbol = strdup(in->symbol)) && (out->name = strdup(in->name ? in->name : in->symbol)) &&
             (in->nports == 0 || (out->ports = calloc(in->nports, sizeof(*out->ports))));
        for (m = 0; ok && m < in->nports; m++)
            ok = (out->ports[out->nports++] = strdup(in->ports[m])) != NULL;
    }
    if (!ok)
    {
        groups_free(g);
        return NULL;
    }
    return g;
}

/** drops what is kept for the adds that wait
 * PRE: none.
 * POST: nothing is kept: the next read opens the store and takes the source again. */
static void kept_drop(void)
{
    int n;

    if (g_kept.store)
        omx_panel_store_close(g_kept.store);
    for (n = 0; n < g_kept.nsource; n++)
    {
        free(g_kept.source[n].format);
        free(g_kept.source[n].path);
    }
    free(g_kept.source);
    memset(&g_kept, 0, sizeof(g_kept));
    OMXC_POST(!g_kept.store && !g_kept.nsource);
}

/** the store as it is kept, opened when it is not
 * PRE: none.
 * POST: the open store, which kept_drop closes, or NULL for none to read. */
static omx_panel_store *kept_store(void)
{
    omx_panel_store_error err = { NULL, "" };
    int rc;

    if (g_kept.store)
        return g_kept.store;
    rc = g_opener ? g_opener(&g_kept.store, &err)
                  : omx_panel_store_open(geteuid() == 0 ? OMX_PANEL_STORE_SCOPE_SYSTEM : OMX_PANEL_STORE_SCOPE_USER,
                                         &g_kept.store, &err);
    if (rc != OMX_PANEL_STORE_OK)
        g_kept.store = NULL;
    else
        g_kept.since_ms = proc_now_ms();
    OMXC_POST(rc != OMX_PANEL_STORE_OK || g_kept.store != NULL);
    return g_kept.store;
}

/** the source of the key's plugin, taken once while it is kept
 * PRE: k is not NULL; the store is kept.
 * POST: 64 digits that kept_drop frees, or NULL when none can be made: it is tried again then. */
static const char *kept_source(const descriptors_key_t *k)
{
    source_t *more, *at;
    int n;

    OMXC_PRE(k != NULL && g_kept.store != NULL);
    for (n = 0; n < g_kept.nsource; n++)
        if (!strcmp(g_kept.source[n].path, k->source) && !strcmp(g_kept.source[n].format, k->format))
            return g_kept.source[n].source;
    if (!*k->source || !(more = realloc(g_kept.source, (size_t)(n + 1) * sizeof(*more))))
        return NULL;
    g_kept.source = more;
    at = &more[n];
    if (omx_panel_store_source(k->format, k->source, at->source) != 0)
        return NULL;
    at->format = strdup(k->format);
    at->path = strdup(k->source);
    if (!at->format || !at->path)
    {
        free(at->format);
        free(at->path);
        return NULL;
    }
    g_kept.nsource++;
    OMXC_POST(strlen(at->source) == 64);
    return at->source;
}

/** The entry of the key, with the plugin's source as installed (3.6: a stale entry is absent): 0 with its layer and its
 * groups (NULL for none), 1 when no layer holds it or no source can be made (a CLAP plugin whose descriptor is not in
 * place), -1 when there is no store to read (no base installed, a layer refused). The store is read as it
 * is kept (g_kept): the caller drops that first when it wants the layers as they are now.
 * PRE: k and layer are not NULL and lsize is more than 0.
 * POST: 0, 1 or -1; the groups are NULL but for a 0. */
static int store_read(const descriptors_key_t *k, char *layer, size_t lsize, desc_groups_t **groups)
{
    omx_panel_store *s = kept_store();
    omx_panel_store_key key = { k->sha256, k->format, k->id };
    omx_panel_store_entry e;
    const char *source;
    int rc;

    OMXC_PRE(k != NULL && layer != NULL && lsize > 0);
    if (groups)
        *groups = NULL;
    if (!s)
        return -1;
    /* no source, no entry: a CLAP plugin whose scan has not written its descriptor yet is held by no entry it can be
     * read by, and is unknown until it is */
    if (!(source = kept_source(k)))
        return 1;
    memset(&e, 0, sizeof(e));
    rc = omx_panel_store_get(s, &key, source, &e);
    if (rc == OMX_PANEL_STORE_OK)
    {
        snprintf(layer, lsize, "%s", e.layer);
        if (groups)
            *groups = groups_copy(&e);
    }
    OMXC_POST(rc == OMX_PANEL_STORE_OK || !groups || !*groups);
    return rc == OMX_PANEL_STORE_OK ? 0 : rc == OMX_PANEL_STORE_NO_ENTRY ? 1 : -1;
}

/** store_read of the layers and the plugin's source as they are now, for an answer given now
 * PRE: as store_read.
 * POST: as store_read, and nothing is kept. */
static int store_read_now(const descriptors_key_t *k, char *layer, size_t lsize, desc_groups_t **groups)
{
    int rc;

    OMXC_PRE(k != NULL && layer != NULL && lsize > 0);
    kept_drop();
    rc = store_read(k, layer, lsize, groups);
    kept_drop();
    OMXC_POST(!g_kept.store);
    return rc;
}

/* the uri as the instance keeps it (the worker's form: an LV2 URI without its lv2: prefix), whichever form the add used */
static const char *worker_form(const char *uri)
{
    const char *fwd = uri;

    format_of_uri(uri, &fwd);
    return fwd;
}

/* what the store holds for the plugin as uri names it, kept for its pages */
static void known_set(const char *add_uri, desc_groups_t *groups)
{
    const char *uri = worker_form(add_uri);
    known_t *grown;
    char *copy;
    int n;

    for (n = 0; n < g_nknown; n++)
        if (!strcmp(g_known[n].uri, uri))
        {
            groups_free(g_known[n].groups);
            g_known[n].groups = groups;
            return;
        }
    if (!groups)
        return;
    if (!(copy = strdup(uri)) || !(grown = realloc(g_known, (size_t)(g_nknown + 1) * sizeof(*g_known))))
    {
        free(copy);
        groups_free(groups);
        return;
    }
    g_known = grown;
    g_known[g_nknown].uri = copy;
    g_known[g_nknown++].groups = groups;
}

static void settle_plugin(const char *uri);

/** @brief the groups the store holds for a plugin; descriptions.h says which
 *
 * PRE: instance_uri is not NULL.
 * POST: the entry of each of the plugin's adds is read.
 */
const desc_groups_t *descriptions_groups(const char *instance_uri)
{
    const char *uri;
    int n;

    OMXC_PRE(instance_uri != NULL);
    settle_plugin(instance_uri);
    OMXC_POST(!added_waits(&g_added, instance_uri));
    uri = worker_form(instance_uri);
    for (n = 0; n < g_nknown; n++)
        if (!strcmp(g_known[n].uri, uri))
            return g_known[n].groups;
    return NULL;
}

/* ---------------------------------------------------------------- the ask */

static ask_t *ask_of(const descriptors_key_t *k)
{
    int n;

    for (n = 0; n < g_nasks; n++)
        if (!strcmp(g_asks[n]->key.sha256, k->sha256) && !strcmp(g_asks[n]->key.format, k->format) &&
            !strcmp(g_asks[n]->key.id, k->id))
            return g_asks[n];
    return NULL;
}

/** whether the ask runs, its invariant checked
 * PRE: a is not NULL.
 * POST: 1 when it runs; 0 when it does not, and it has no child then. */
static int ask_runs(const ask_t *a)
{
    OMXC_PRE(a != NULL);
    OMXC_INVARIANT(a->state == ASK_RUNNING || a->pid <= 0);
    OMXC_POST(a->state != ASK_ENDED || a->pid <= 0);
    return a->state == ASK_RUNNING;
}

/** the invariant of g_asks, called at the end of every function here that changes an ask's state or the list
 * PRE: none.
 * POST: one ask at most runs, and no other has a child. */
static void asks_invariant(void)
{
    int n, running = 0;

    for (n = 0; n < g_nasks; n++)
        running += ask_runs(g_asks[n]);
    OMXC_POST(running <= 1);
}

/** the ask that runs
 * PRE: none.
 * POST: an ask in ASK_RUNNING, or NULL when none is. */
static ask_t *ask_running(void)
{
    ask_t *a = NULL;
    int n;

    for (n = 0; n < g_nasks && !a; n++)
        if (g_asks[n]->state == ASK_RUNNING)
            a = g_asks[n];
    OMXC_POST(!a || a->state == ASK_RUNNING);
    return a;
}

/** whether an instance has the ask's plugin still
 * PRE: a is not NULL.
 * POST: 1 or 0. */
static int ask_wanted(const ask_t *a)
{
    const char *uri, *of;
    int id, wanted = 0;

    OMXC_PRE(a != NULL);
    uri = worker_form(a->uri);
    for (id = 0; id < MAX_INSTANCE && !wanted; id++)
        wanted = (of = sup_instance_uri(id)) != NULL && !strcmp(of, uri);
    OMXC_POST(wanted == 0 || wanted == 1);
    return wanted;
}

/** frees an ask
 * PRE: a is not NULL and has no child.
 * POST: none. */
static void ask_free(ask_t *a)
{
    size_t s, w;

    OMXC_PRE(a != NULL && a->pid <= 0);
    for (s = 0; s < ASK_STEPS_MAX; s++)
        for (w = 0; w < ASK_ARGS_MAX; w++)
            free(a->argv[s][w]);
    free(a->uri);
    free(a);
}

/** takes the ask out of the queue as if it had never been made: the plugin's next add asks again
 * PRE: n is an ask's place in g_asks; it does not run.
 * POST: the list is one shorter. */
static void ask_drop(int n)
{
    const int before = g_nasks;

    OMXC_PRE(n >= 0 && n < g_nasks && g_asks[n]->state != ASK_RUNNING);
    ask_free(g_asks[n]);
    memmove(&g_asks[n], &g_asks[n + 1], (size_t)(g_nasks - n - 1) * sizeof(*g_asks));
    g_nasks--;
    asks_invariant();
    OMXC_POST(g_nasks == before - 1);
}

/* one program of the ask, its words copied; the program is left out when it is not installed */
static void step_add(ask_t *a, const char *const *words)
{
    int n;

    if (!proc_have_binary(words[0]))
        return;
    for (n = 0; words[n] && n < ASK_ARGS_MAX - 1; n++)
        a->argv[a->steps][n] = strdup(words[n]);
    a->steps++;
}

/* The programs, for this plugin only, once its scan has ended (its descriptor is the one describe is given): the
 * qualification, the description, and the generators of an LV2 plugin's bundle; a program not installed is skipped. */
static void ask_plan(ask_t *a)
{
    const char *bundle = strrchr(a->key.bundle, '/');
    /* plugin-qualify-sync takes an LV2 plugin by its bare uri and a CLAP by clap:<path>#<id>; omx-panel takes lv2:<uri>.
     * Given lv2:<uri>, the qualification matches no plugin, measures nothing, and an insert held for a verdict stays held */
    const char *qualify_target = !strcmp(a->key.format, "lv2") ? a->key.id : a->key.target;
    size_t g;

    {
        const char *w[] = { ASK_QUALIFY, "--plugin", qualify_target, "--under-load", geteuid() == 0 ? "--system" : NULL, NULL };
        step_add(a, w);
    }
    {
        /* the descriptor the scan wrote, when it wrote one: describe finds one itself otherwise */
        const char *w[] = { ASK_PANEL, "describe", "--plugin", a->key.target, "--descriptor", a->key.descriptor,
                            "--sha256", a->key.sha256, "--store", NULL };
        const char *bare[] = { ASK_PANEL, "describe", "--plugin", a->key.target, "--sha256", a->key.sha256, "--store", NULL };

        step_add(a, *a->key.descriptor ? w : bare);
    }
    for (g = 0; bundle && bundle[1] && g < ASK_GENERATORS_N; g++)
    {
        const char *w[] = { ASK_GENERATORS[g], "--only", bundle + 1, NULL };
        step_add(a, w);
    }
}

/** the child of a step: the lowest priority, the first to go when the kernel is out of memory, confined, then the program,
 * at the head of a process group of its own (proctree.h)
 * PRE: a runs, and its step is one of its programs.
 * POST: the child's pid, or -1 when none could be forked. */
static pid_t step_start(ask_t *a)
{
    char log[PATH_MAX];
    int out, null, oom;
    pid_t pid;

    OMXC_PRE(a != NULL && a->state == ASK_RUNNING && a->step < a->steps);
    snprintf(log, sizeof(log), "%s/ask-%s-%s.log", sup_root(), a->key.format, a->key.sha256);
    out = open(log, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    null = open("/dev/null", O_RDWR | O_CLOEXEC);
    pid = fork();
    if (pid == 0)
    {
        struct sched_param idle = { 0 };

        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1)
            _exit(127);
        setpgid(0, 0);
        if ((oom = open("/proc/self/oom_score_adj", O_WRONLY | O_CLOEXEC)) >= 0)
        {
            ssize_t told = write(oom, "1000", 4);   /* a kernel that has none leaves it as it is */

            (void)told;
            close(oom);
        }
        dup2(null, STDIN_FILENO);
        dup2(out >= 0 ? out : null, STDOUT_FILENO);
        dup2(out >= 0 ? out : null, STDERR_FILENO);
        signal(SIGPIPE, SIG_DFL);
        if (setpriority(PRIO_PROCESS, 0, ASK_NICE) != 0 || sched_setscheduler(0, SCHED_IDLE, &idle) != 0 ||
            syscall(SYS_ioprio_set, IOPRIO_WHO_PROCESS, 0, IOPRIO_CLASS_IDLE << IOPRIO_CLASS_SHIFT) != 0)
            _exit(126);
        if (proc_confine(NULL, 0) != 0)
            _exit(127);
        execvp(a->argv[a->step][0], a->argv[a->step]);
        _exit(127);
    }
    if (out >= 0)
        close(out);
    if (null >= 0)
        close(null);
    OMXC_POST(pid != 0);
    return pid;
}

/** the ask ended, whatever its programs did: the key is not asked again while the daemon runs. Its entry is read
 * again, the plugin's next pages are cut from it, and the clients are told when there is one
 * PRE: a is not NULL and its child, if it had one, is reaped.
 * POST: the ask has ended: the next one may run. */
static void ask_end(ask_t *a, const char *why)
{
    descriptors_key_t k;
    desc_groups_t *groups = NULL;
    char layer[16];

    OMXC_PRE(a != NULL);
    a->state = ASK_ENDED;
    a->pid = 0;
    if (why)
        fprintf(stderr, "plugin-hostd: %s: the ask ended: %s\n", a->uri, why);
    if (descriptors_key(a->uri, &k) == 0 && store_read_now(&k, layer, sizeof(layer), &groups) == 0)
    {
        known_set(a->uri, groups);
        {
            char line[PATH_MAX + 64];

            snprintf(line, sizeof(line), PHD_EVENT_DESCRIPTION_CHANGED_FMT, a->uri);
            relay_event(line);
        }
    }
    asks_invariant();
    OMXC_POST(a->state == ASK_ENDED);
}

/** the ask is past a program of it, which ended or could not start: with the check's, the insert that waits for a verdict
 * waits no longer
 * PRE: a runs, has no child, and a program at its step.
 * POST: the ask is at its next program, or past its last. */
static void step_over(ask_t *a)
{
    OMXC_PRE(a != NULL && a->pid <= 0 && a->step < a->steps);
    if (!strcmp(a->argv[a->step][0], ASK_QUALIFY))
        qualify_check_over(worker_form(a->uri));
    a->step++;
    *a->stopped = '\0';
    OMXC_POST(a->step <= a->steps && !*a->stopped);
}

/** starts the ask's next program, or ends the ask when none is left
 * PRE: a runs and has no child.
 * POST: it has a child, or has ended. */
static void ask_next(ask_t *a)
{
    OMXC_PRE(a != NULL && a->state == ASK_RUNNING && a->pid <= 0);
    while (a->step < a->steps)
    {
        if ((a->pid = step_start(a)) > 0)
        {
            a->began_ms = a->looked_ms = proc_now_ms();
            if (!strcmp(a->argv[a->step][0], ASK_QUALIFY))
                qualify_check_begun(worker_form(a->uri));
            asks_invariant();
            OMXC_POST(a->state == ASK_RUNNING);
            return;
        }
        fprintf(stderr, "plugin-hostd: %s: %s could not be started\n", a->uri, a->argv[a->step][0]);
        step_over(a);
    }
    ask_end(a, NULL);
    OMXC_POST(a->state == ASK_ENDED);
}

/** stops the ask's program when it takes more than it may, with every process it started: a later tick reaps it and
 * goes on with the next one
 * PRE: a has a child, which is not reaped.
 * POST: none. */
static void ask_hold(ask_t *a)
{
    const int qualify = !strcmp(a->argv[a->step][0], ASK_QUALIFY);
    const long long now = proc_now_ms();
    const long long ram_kb = (long long)sysconf(_SC_PHYS_PAGES) * (sysconf(_SC_PAGESIZE) / 1024);
    const long long most_ms = g_limit_ms ? g_limit_ms : qualify ? ASK_QUALIFY_MS : ASK_OTHER_MS;
    const long long most_kb = g_limit_kb ? g_limit_kb : ram_kb / 8 * (qualify ? ASK_QUALIFY_EIGHTHS : ASK_OTHER_EIGHTHS);
    long long kb;

    OMXC_PRE(a->state == ASK_RUNNING && a->pid > 0);
    if (*a->stopped)
        return;
    if (now - a->began_ms > most_ms)
        snprintf(a->stopped, sizeof(a->stopped), "%s was stopped: it ran longer than %lld s", a->argv[a->step][0], most_ms / 1000);
    else if (now - a->looked_ms >= ASK_LOOK_MS)
    {
        a->looked_ms = now;
        if (most_kb > 0 && (kb = proctree_over_kb(a->pid, most_kb)) > 0)
            snprintf(a->stopped, sizeof(a->stopped), "%s was stopped: it and its children held %lld MB, and may hold %lld MB",
                     a->argv[a->step][0], kb / 1024, most_kb / 1024);
    }
    if (*a->stopped)
        proctree_kill(a->pid);
}

/** reaps the ask's program when it ended and starts the next one, or ends the ask, however it ended; holds one that runs to its limits
 * PRE: a runs and has a child.
 * POST: it has a child, or has ended. */
static void ask_watch(ask_t *a)
{
    siginfo_t ended = { 0 };
    int status = 0;

    OMXC_PRE(a != NULL && a->state == ASK_RUNNING && a->pid > 0);
    if (waitid(P_PID, (id_t)a->pid, &ended, WEXITED | WNOHANG | WNOWAIT) == 0 && ended.si_pid == 0)
    {
        ask_hold(a);
        return;
    }
    /* what it left running ends with it, before its pid, their group's number, is given back */
    proctree_kill(a->pid);
    waitpid(a->pid, &status, 0);
    a->pid = 0;
    if (*a->stopped)
        fprintf(stderr, ASK_FAILED_FMT "%s\n", a->uri, a->stopped);
    else if (!WIFEXITED(status) || WEXITSTATUS(status) != 0)
        fprintf(stderr, ASK_FAILED_FMT "%s %s %d\n", a->uri, a->argv[a->step][0],
                WIFSIGNALED(status) ? "was killed by signal" : "exited", WIFSIGNALED(status) ? WTERMSIG(status) : WEXITSTATUS(status));
    step_over(a);
    ask_next(a);
    OMXC_POST(a->state == ASK_ENDED || a->pid > 0);
}

/** whether the ask at n is to run still, asked when its scan ended and again when its turn came: one whose plugin no
 * instance has is dropped, one whose files are gone or whose key a layer holds by now ends
 * PRE: n is the place in g_asks of an ask that waits or is queued.
 * POST: 1 with its key as its files are now; 0 when it was dropped or has ended. */
static int ask_stands(int n)
{
    const int before = g_nasks;
    ask_t *a;
    char layer[16];
    int stands = 0;

    OMXC_PRE(n >= 0 && n < g_nasks && g_asks[n]->state < ASK_RUNNING);
    a = g_asks[n];
    if (!ask_wanted(a))
        ask_drop(n);
    else if (descriptors_key(a->uri, &a->key) != 0)
        ask_end(a, "the plugin's files are gone");
    /* a CLAP plugin is read by the descriptor its scan wrote: one a layer holds asks nothing */
    else if (store_read_now(&a->key, layer, sizeof(layer), NULL) == 0)
        ask_end(a, NULL);
    else
        stands = 1;
    OMXC_POST(stands == (g_nasks == before && g_asks[n]->state < ASK_RUNNING));
    return stands;
}

/** reads the store entry of a plugin an add named, and asks for one no layer holds
 * PRE: uri is not NULL; ask is an ask word.
 * POST: none: a plugin whose files cannot be found has no entry and no ask. */
static void entry_added(const char *uri, int ask)
{
    descriptors_key_t k;
    desc_groups_t *groups = NULL;
    ask_t *a, **grown;
    char layer[16];
    int known;

    OMXC_PRE(uri != NULL && ask >= DESC_ASK_DEFAULT && ask <= DESC_ASK_YES);
    if (descriptors_key(uri, &k) != 0)
        return;
    /* an add with no last word asks as ask_unknown says: 1 as the word ask, 0 as no-ask, auto as neither */
    if (ask == DESC_ASK_DEFAULT)
        ask = g_ask_unknown;
    known = store_read(&k, layer, sizeof(layer), &groups);
    known_set(uri, groups);
    /* a known key asks nothing; with no store to read (no base installed) the daemon pages by the declared groups and
     * asks nothing either: no store, no entry an ask could be answered by */
    if (known != 1 || ask == DESC_ASK_NO || ask_of(&k))
        return;
    /* ask_unknown auto: asked when plugin-qualify-sync is installed, and quietly not when it is absent; an add's ask
     * word, or ask_unknown 1, forces it, and is said once when there is nothing to run */
    if (!proc_have_binary(ASK_QUALIFY))
    {
        if (ask == DESC_ASK_YES && !g_said_absent)
        {
            g_said_absent = 1;
            fprintf(stderr, "plugin-hostd: %s: the ask runs no child: " ASK_QUALIFY " is not installed\n", uri);
        }
        return;
    }
    if (!(a = calloc(1, sizeof(*a))) || !(a->uri = strdup(uri)) ||
        !(grown = realloc(g_asks, (size_t)(g_nasks + 1) * sizeof(*g_asks))))
    {
        if (a)
            free(a->uri);
        free(a);
        return;
    }
    g_asks = grown;
    a->key = k;
    a->state = ASK_WAITING;
    g_asks[g_nasks++] = a;
    asks_invariant();
}

/** @brief notes the add; with no memory to note it its entry is read at once
 *
 * PRE: uri is not NULL; ask is an ask word.
 * POST: none: no file of the plugin and no store is read when the add is noted.
 */
void descriptions_add(const char *uri, int ask)
{
    OMXC_PRE(uri != NULL && ask >= DESC_ASK_DEFAULT && ask <= DESC_ASK_YES);
    if (added_note(&g_added, uri, ask) != 0)
        entry_added(uri, ask);
}

/** @brief reads the entry of the oldest add when it may; descriptions.h says when
 *
 * PRE: none.
 * POST: one add at most has left the list.
 */
int descriptions_settle(int quiet)
{
    added_t *a = added_due(&g_added, quiet);
    int left = a != NULL;

    if (g_kept.store && proc_now_ms() - g_kept.since_ms >= ADDED_WAIT_MAX_MS)
        kept_drop();
    if (a)
        entry_added(a->uri, a->ask);
    added_free(a);
    if (!g_added.first)
        kept_drop();
    OMXC_POST(left || !quiet || !g_added.first);
    return left;
}

/** reads the entries of the plugin's adds that wait, for whoever asks what they give
 * PRE: uri is not NULL.
 * POST: no add of the plugin waits. */
static void settle_plugin(const char *uri)
{
    added_t *a;

    OMXC_PRE(uri != NULL);
    kept_drop();
    while ((a = added_take(&g_added, uri)) != NULL)
    {
        entry_added(a->uri, a->ask);
        added_free(a);
    }
    OMXC_POST(!added_waits(&g_added, uri));
}

/** @brief one step of the asks; descriptions.h says which
 *
 * PRE: none.
 * POST: one ask at most runs, and the one that does has a child.
 */
void descriptions_tick(void)
{
    ask_t *a = ask_running();
    int n;

    if (a)
        ask_watch(a);
    /* a scan that ended: an ask whose key a layer holds with the descriptor it wrote ends now, whatever runs */
    for (n = 0; n < g_nasks; n++)
        if (g_asks[n]->state == ASK_WAITING && !descriptors_busy(g_asks[n]->uri))
        {
            const int before = g_nasks;

            if (ask_stands(n))
                g_asks[n]->state = ASK_QUEUED;
            else if (g_nasks < before)
                n--;        /* dropped: the next one is in its place */
        }
    for (n = 0; n < g_nasks && !ask_running(); n++)
        if (g_asks[n]->state == ASK_QUEUED)
        {
            if (ask_stands(n))
            {
                a = g_asks[n];
                a->state = ASK_RUNNING;
                ask_plan(a);
                ask_next(a);
            }
            break;
        }
    asks_invariant();
    OMXC_POST((a = ask_running()) == NULL || a->pid > 0);
}

/* ---------------------------------------------------------------- description_get */

/** @brief the answer of description_get; descriptions.h says how
 *
 * PRE: uri is not NULL.
 * POST: the entry of each of the plugin's adds is read.
 */
char *descriptions_get(const char *uri)
{
    descriptors_key_t k;
    ask_t *a;
    char layer[16], *reply = NULL;

    OMXC_PRE(uri != NULL);
    settle_plugin(uri);
    OMXC_POST(!added_waits(&g_added, uri));
    if (descriptors_key(uri, &k) != 0)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP);
    if (store_read_now(&k, layer, sizeof(layer), NULL) == 0)
    {
        if (asprintf(&reply, "resp 0 %s %s %s %s", k.sha256, k.format, k.id, layer) < 0)
            return sup_resp(ERR_MEMORY_ALLOCATION);
        return reply;
    }
    a = ask_of(&k);
    /* one that has its turn before it and no instance any more is dropped when that comes */
    return sup_resp(a && (a->state == ASK_RUNNING || (a->state != ASK_ENDED && ask_wanted(a))) ? OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_PENDING_RESP : OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP);
}

/** whether the child ends within ASK_FINISH_MS; it is not reaped
 * PRE: pid is a child's.
 * POST: 1 when it has ended, else 0. */
static int ends_soon(pid_t pid)
{
    const long long until = proc_now_ms() + ASK_FINISH_MS;
    siginfo_t ended = { 0 };

    OMXC_PRE(pid > 0);
    while (waitid(P_PID, (id_t)pid, &ended, WEXITED | WNOHANG | WNOWAIT) == 0 && ended.si_pid == 0 && proc_now_ms() < until)
        usleep(10000);
    OMXC_POST(ended.si_pid == 0 || ended.si_pid == pid);
    return ended.si_pid == pid;
}

/** @brief stops the ask that runs and drops the asks and the adds that wait
 *
 * PRE: none.
 * POST: no ask and no groups are kept and no add waits.
 */
void descriptions_finish(void)
{
    ask_t *a = ask_running();
    int n;

    added_clear(&g_added);
    kept_drop();
    if (a && a->pid > 0)
    {
        /* asked to end, then made to, with every process it started; the daemon's end waits for neither for long */
        kill(a->pid, SIGTERM);
        ends_soon(a->pid);
        proctree_kill(a->pid);
        if (ends_soon(a->pid))
            waitpid(a->pid, NULL, 0);
        a->pid = 0;
    }
    for (n = 0; n < g_nasks; n++)
        ask_free(g_asks[n]);
    free(g_asks);
    g_asks = NULL;
    g_nasks = 0;
    for (n = 0; n < g_nknown; n++)
    {
        free(g_known[n].uri);
        groups_free(g_known[n].groups);
    }
    free(g_known);
    g_known = NULL;
    g_nknown = 0;
    OMXC_POST(!g_added.first && !g_nasks);
}
