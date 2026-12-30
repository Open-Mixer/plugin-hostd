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

#include <assert.h>
#include <ctype.h>
#include <dirent.h>
#include <fcntl.h>
#include <ftw.h>
#include <limits.h>
#include <math.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <plugin-hostd-protocol/errors.h>
#include <plugin-hostd-protocol/mod_host.h>
#include <plugin-db/pin.h>
#include <plugin-hostd-protocol/utils.h>
#include <omx-contract/check.h>

/* mod-host's pseudo port of the host's own bypass, which param_info names no parameter */

#include "descriptors.h"
#include "monitor.h"
#include "observe.h"
#include "fsutil.h"
#include "history.h"
#include "pins.h"
#include "placement.h"
#include "planner.h"
#include "qualcost.h"
#include "relay.h"
#include "supervisor.h"
#include "writer.h"
#include "verbs.h"
#include "words.h"
#include "qualify.h"

#define ATTRIBUTED  (-2)    /* on_death: the culprit is already dealt with, only schedule */
#define POOL_NAMES  32
#define CONNECT_RETRY_MS PHD_CONNECT_RETRY_MS
/** The room for a connect or disconnect line, its NUL included: two port names, which JACK keeps under 400 bytes, twice as
 * long in quotes at the most. */
#define LINK_LINE_SIZE 2080
#define PIN_REFUSED (-3)    /* replay_pin: the pin refused the add, the worker is alive */

typedef struct META_T {
    int crashes;
    int quarantined;
    int64_t deaths[64];
    int ndeaths;
} meta_t;

typedef struct POOLCFG_T {
    char name[40];
    int max;
} poolcfg_t;

static conf_t g_conf;
static worker_t **g_workers;
static int g_nworkers, g_capworkers, g_next_k = 1;
/* how many workers worker_free took out of g_workers, ever: a tick that copied the table knows none of the copy went
 * while this has not moved */
static unsigned long g_workers_freed;
static instance_t *g_inst[MAX_INSTANCE];
/* zero pages until an instance touches its entry, and nothing that can run out */
static meta_t g_meta[MAX_INSTANCE];
static char g_root[PATH_MAX], g_ckpt[PATH_MAX];
static char g_policy[FORMATS_MAX][48];
static poolcfg_t g_pools[POOL_NAMES];
static int g_npools;
static worker_env_t g_env[FORMATS_MAX];
static chain_t *g_chain[MAX_INSTANCE];
static int g_nchains;
/* one past the highest chain number in use: what the tick walks, not the MAX_INSTANCE slots of the table (#367) */
static int g_chain_top;
/* the audio cores as a cpu list, while placement spread found any (docs/placement.md): every new worker is pinned to
 * the whole list, never to one core of it, so the kernel may keep a chain of workers linked in series on a warm core */
static char g_audio_cpus[sizeof(((worker_env_t *)0)->cpus)];
/* the audio cores and the reserved ones together, the mask the workers are given while the reserved cores are lent:
 * while the audio threads outnumber the audio cores (docs/placement.md, Lending the reserved core, plugin-hostd#447) */
static char g_lent_cpus[sizeof(g_audio_cpus)];
static int g_audio_n, g_reserved_n;
/* 1 while the workers the policy pins are on g_lent_cpus, 0 while on g_audio_cpus */
static int g_lent;

/* what plan last answered for a chain: its segments, and the chain of each segment of two or more that runs */
typedef struct PLAN_T {
    int id;
    int n;
    int *ids;                   /* the members, in the order plan was given them */
    chain_t **seg;              /* the segments of two or more members that run, in plan order */
    int nseg;
    char *segments;             /* plan's answer after resp 0 */
    char *reasons;              /* plan_get's second word */
    int replan;                 /* a member was quarantined: the tick plans it again */
    int64_t regroup_ms;         /* when a plan whose group a death split is made again, 0 for never */
    char *graph_line;           /* the last line the live graph's plan of it logged, malloc'd, NULL for none */
    char *graph_segments;       /* the segments the live graph's plan of it gave last, malloc'd, NULL for none */
} plan_t;
static plan_t *g_plan[MAX_INSTANCE];
/* one more each time a worker comes up: a JACK server is there then, so the observer tries to open its client again. The
 * first tick tries too, before there is a worker: jackd takes 20 ms to open a client, and no command waits for it then */
static unsigned g_up_seq = 1;
static unsigned g_observe_seq;
/* when the graph changed last with its links not read yet (observe_tick), 0 when they are */
static int64_t g_links_ms;
/* the daemon's own JACK client (src/observe.h), the observer of the planner design v2.1 slice (a) */
#define PHD_OBSERVER_CLIENT "plugin-hostd"
/* what asked for a plan, as plan_line names it: the plan verb, the daemon's own replan (a quarantine, the regroup
 * timer), the live graph. None is a verb's word: the binary's strings are scanned for the verbs it answers
 * (tests/verbs_declared.py), and a word that ends in a verb's would hide it (the compiler stores "plan" as the tail of
 * "replan") */
#define PHD_PLAN_WHY_PLAN "verb"
#define PHD_PLAN_WHY_REPLAN "again"
#define PHD_PLAN_WHY_GRAPH "graph"
static int g_nplans;
/* one past the highest plan number in use, as g_chain_top is for the chains */
static int g_plan_top;
/* the rack segments past each rack's first (chain_t.racked), in no order: a rack longer than its worker's chain goes on
 * in these (docs/groupings.md, "A rack longer than one chain"); the tick walks them as it walks a plan's segments */
static chain_t **g_rsegs;
static int g_nrsegs, g_caprsegs;

/* the segments a rack with ports=member has at most, <rack>.0 to <rack>.999: a client's name has room for "_999" */
#define RACK_SEGMENTS 1000
/* the numbers those segments' workers know them by, from here on: rack * RACK_SEGMENTS + segment, segment 0 too, the same
 * however often a segment is emptied and opened again. The worker keeps what it was told of a number until it ends, so none
 * of them is ever an ordinary chain's: the rack may be one later, in the same worker */
#define RACK_WIRE_MEMBER_PORTS (INT_MAX / 2)

/** @brief One plugin of a rack (docs/groupings.md): what its add or place asked for. */
typedef struct RACK_MEMBER_T {
    int id;                 /**< the instance */
    int seg;                /**< in a rack with ports=member, the segment it was last put in by name, 0 for none named */
    int refused;            /**< in a rack with ports=member, the code that keeps it out of a segment while it runs own, or 0 */
    char request[48];       /**< the mode its add or place asked for: auto, own, chain, pool or pool:\<name\> */
} rack_member_t;

/**
 * @brief A rack: its members and what rack_set said of it.
 *
 * @invariant `room`: 0 \<= n \<= cap, and m holds cap members.
 */
typedef struct RACK_T {
    rack_member_t *m;       /**< the members, in signal order */
    int n,                  /**< the entries in m */
        cap;                /**< the room allocated for m, in entries */
    char deflt[48];         /**< the rack's placement=, auto until rack_set names another */
    /** ports=member: the JACK client of its segment 0, \<client\>_\<k\> of segment k; empty for a rack whose chain has the
     * outer ports of the chain alone */
    char client[RACK_CLIENT_SIZE];
} rack_t;

static rack_t *g_rack[MAX_INSTANCE];
static int g_rack_of[MAX_INSTANCE];     /* the rack of an instance plus one, 0 for none */
/* 1 while the replay of some member of a rack with ports=member was refused as a member: the tick gives it a worker */
static int g_unfit_due;

/**
 * @brief The instance of a number a controller or a caller gave. A long, as strtol reads it, so that a number too
 *        large is never cut to another instance's.
 *
 * PRE: none.
 * POST: NULL when the number is out of range or no instance has it.
 */
static instance_t *instance_of(long id)
{
    instance_t *i = (id >= 0 && id < MAX_INSTANCE) ? g_inst[id] : NULL;

    OMXC_POST(!i || i->id == id);
    return i;
}

/**
 * @brief Whether two JACK clients' names, a rack's at least one of them, could be one: they are the same, or one is the other
 * with _<digits> after it, the name of a segment.
 *
 * PRE: a and b are not NULL.
 * POST: 0 or 1.
 */
static int clients_meet(const char *a, const char *b)
{
    size_t na = (OMXC_PRE(a != NULL && b != NULL), strlen(a)), nb = strlen(b), n = na < nb ? na : nb;
    const char *rest = na < nb ? b + n : a + n;
    int meet = !strncmp(a, b, n) && (!*rest || (*rest == '_' && rest[1] && rest[1 + strspn(rest + 1, "0123456789")] == '\0'));

    OMXC_POST(!meet || !strncmp(a, b, n));
    return meet;
}

/**
 * @brief Whether a plugin's JACK client would have the name of a rack's with ports=member or of one of its segments, so that a
 * port could be either's.
 *
 * PRE: client is not NULL.
 * POST: 0 or 1. Nothing is changed.
 */
static int client_taken(const char *client)
{
    int k, taken = (OMXC_PRE(client != NULL), 0);

    for (k = 0; k < MAX_INSTANCE && !taken; k++)
        taken = g_rack[k] && g_rack[k]->client[0] && clients_meet(client, g_rack[k]->client);
    OMXC_POST(!taken || client[0]);
    return taken;
}

/* a chain's or a plan's slot set or cleared, and the top of its table kept: the slots at and past the top are empty */
static void chain_slot(int id, chain_t *c)
{
    g_chain[id] = c;
    if (c && id >= g_chain_top)
        g_chain_top = id + 1;
    while (g_chain_top > 0 && !g_chain[g_chain_top - 1])
        g_chain_top--;
}

static void plan_slot(int id, plan_t *p)
{
    g_plan[id] = p;
    if (p && id >= g_plan_top)
        g_plan_top = id + 1;
    while (g_plan_top > 0 && !g_plan[g_plan_top - 1])
        g_plan_top--;
}

/**
 * @brief The entry of an instance in its rack.
 *
 * PRE: none; a number out of range is no member.
 * POST: the entry, whose id is the instance, until the rack changes; or NULL for an instance in no rack.
 */
static rack_member_t *rack_member(int id)
{
    rack_t *r = id >= 0 && id < MAX_INSTANCE && g_rack_of[id] ? g_rack[g_rack_of[id] - 1] : NULL;
    int k;

    for (k = 0; r && k < r->n; k++)
        if (r->m[k].id == id)
            break;
    OMXC_POST(!r || k == r->n || r->m[k].id == id);
    return r && k < r->n ? &r->m[k] : NULL;
}

/**
 * @brief The rack with ports=member of a number.
 *
 * PRE: none; a number out of range is no rack.
 * POST: the rack, its client named, or NULL for one with no such ports. Nothing is changed.
 */
static rack_t *rack_ports(int rack)
{
    rack_t *r = rack >= 0 && rack < MAX_INSTANCE && g_rack[rack] && g_rack[rack]->client[0] ? g_rack[rack] : NULL;

    OMXC_POST(!r || r == g_rack[rack]);
    return r;
}

/**
 * @brief Whether an instance is a member of a rack with ports=member, whichever worker runs it.
 *
 * PRE: 0 <= id < MAX_INSTANCE.
 * POST: 0 or 1. Nothing is changed.
 */
static int in_rack_ports(int id)
{
    int in = (OMXC_PRE(id >= 0 && id < MAX_INSTANCE), g_rack_of[id] && rack_ports(g_rack_of[id] - 1));

    OMXC_POST(!in || g_rack_of[id] > 0);
    return in;
}

static int chain_form(chain_t *c);
static void rack_forget(int id);
static void rack_order(int rack);
static int rack_segment_listed(const chain_t *c);
static void chain_refused(chain_t *c);
static int plan_worker_refused(plan_t *p);
static void plans_replan_for(int id);
static void plans_regroup(int id, int64_t now, int arm);
static void plan_again(int id);
static void observe_tick(int64_t now);
static int chain_capacity(int fmt);
static const char *record_id(const char *uri);

/* a chain as the controller names it: the number chain declared, or <plan>.<k> for segment k of a plan */
static void chain_word(const chain_t *c, char *word, size_t size)
{
    if (c->planned || c->racked)
        snprintf(word, size, "%d" PHD_PLACE_PLAN_SEPARATOR "%d", c->id, c->seg);
    else
        snprintf(word, size, "%d", c->id);
}

static const char *const g_state_states[W_COUNT] = {
#define X(id, name, meaning) name,
    PHD_WORKER_STATES(X)
#undef X
};

/* the instance verbs the ledger keeps; the key compacts repeats of the same setting: the verb and the word key_arg, or,
 * for a pair of verbs that are one setting, key_verb and that word, so the latest of the pair is the one kept */
static const struct { const char *format; int kind; int key_arg; const char *key_verb; } g_recorded[] = {
    { EFFECT_PARAM_SET, KIND_STATE, 2, NULL },
    { EFFECT_PATCH_SET, KIND_STATE, 2, NULL },
    { EFFECT_PRESET_LOAD, KIND_STATE, 0, NULL },
    { EFFECT_BYPASS, KIND_HOST, 1, NULL },
    { EFFECT_PARAM_MON, KIND_HOST, 0, NULL },
    { MONITOR_OUTPUT, KIND_HOST, 2, NULL },
    { PHD_VERB_SHOW_EXTERNAL_UI, KIND_HOST, 1, PHD_VERB_SHOW_EXTERNAL_UI },
    { OMX_VERB_HIDE_EXTERNAL_UI, KIND_HOST, 1, PHD_VERB_SHOW_EXTERNAL_UI },
    { MIDI_LEARN, KIND_HOST, 0, NULL },
    { MIDI_MAP, KIND_HOST, 0, NULL },
    { MIDI_UNMAP, KIND_HOST, 0, NULL },
    { CC_MAP, KIND_HOST, 0, NULL },
    { CC_UNMAP, KIND_HOST, 0, NULL },
    { CC_VALUE_SET, KIND_HOST, 0, NULL },
    { CV_MAP, KIND_HOST, 0, NULL },
    { CV_UNMAP, KIND_HOST, 0, NULL },
};

/* the commands every worker shares that the daemon keeps (PHD_HOST_SETTINGS), and the latest line of each, in the order
 * they were last sent: a transport line after a set_bpm wins over it, and a set_bpm after that wins again */
static const char *const g_host_setting_verbs[] = { EFFECT_SET_BPM, EFFECT_SET_BPB, TRANSPORT, TRANSPORT_SYNC };
#define HOST_SETTINGS (sizeof(g_host_setting_verbs) / sizeof(g_host_setting_verbs[0]))
static char *g_host_settings[HOST_SETTINGS];
static int g_nhost_settings;

/* one event line, whole: a line longer than the stack buffer (a refusal naming every feature it is missing) is written
 * to the heap rather than cut; with no memory for it, the line cut at the buffer is what is said */
static void event(const char *fmt, ...)
{
    char line[1024], *whole = NULL;
    va_list ap;
    int n;

    va_start(ap, fmt);
    n = vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    if (n >= (int)sizeof(line))
    {
        whole = malloc((size_t)n + 1);
        if (whole)
        {
            va_start(ap, fmt);
            vsnprintf(whole, (size_t)n + 1, fmt, ap);
            va_end(ap);
        }
    }
    relay_event(whole ? whole : line);
    free(whole);
}

char *sup_resp(int code)
{
    char buffer[32];

    snprintf(buffer, sizeof(buffer), "resp %d", code);
    return strdup(buffer);
}

char *sup_resp_why(int code, const char *why)
{
    char buffer[PHD_LINE_MAX];

    OMXC_PRE(code < 0 && why != NULL);
    if (!*why)
        return sup_resp(code);
    snprintf(buffer, sizeof(buffer), "resp %d %s", code, why);
    OMXC_POST(sup_reply_code(buffer) == code);
    return strdup(buffer);
}

/** @brief the text of a reply whose value is one quoted word
 *
 * PRE: text is not NULL.
 * POST: the word is written whole, or the return is NULL.
 */
char *sup_resp_word(const char *text)
{
    static const char ok[] = "resp 0 ";
    size_t size, need;
    char *reply;

    OMXC_PRE(text != NULL);
    size = phd_word_quoted(NULL, 0, text) + 1;
    reply = malloc(strlen(ok) + size);
    if (!reply)
        return NULL;
    memcpy(reply, ok, strlen(ok));
    need = phd_word_quoted(reply + strlen(ok), size, text);
    OMXC_POST(need < size);
    (void)need;
    return reply;
}

static int resp_code(const char *reply)
{
    /* an answer there was no memory for is the refusal the controller is given for it */
    if (!reply)
        return ERR_MEMORY_ALLOCATION;
    return strncmp(reply, "resp ", 5) == 0 ? atoi(reply + 5) : -999;
}

int sup_reply_code(const char *reply)
{
    return resp_code(reply);
}

static meta_t *meta_of(int id)
{
    return &g_meta[id];
}

static int recent(int64_t *deaths, int *n, int64_t now)
{
    int i, kept = 0;

    for (i = 0; i < *n; i++)
        if (now - deaths[i] < g_conf.storm_window_ms)
            deaths[kept++] = deaths[i];
    *n = kept;
    return kept;
}

static void note_death(int64_t *deaths, int *n, int64_t now)
{
    recent(deaths, n, now);
    if (*n >= 64)
        memmove(deaths, deaths + 1, 63 * sizeof(*deaths)), *n = 63;
    deaths[(*n)++] = now;
}

/* whether the worker is a packed one, pack:<k>: the chains of several racks that auto placed (the planner design v2.1
 * slice (b)) */
static int pack_place(const worker_t *w)
{
    return !strncmp(w->place, PHD_PLACE_PACK_PREFIX, strlen(PHD_PLACE_PACK_PREFIX));
}

static int valid_place(const char *place)
{
    return !strcmp(place, PHD_PLACE_OWN) ||
           (!strncmp(place, PHD_PLACE_POOL_PREFIX, strlen(PHD_PLACE_POOL_PREFIX)) &&
            phd_pool_name_valid(place + strlen(PHD_PLACE_POOL_PREFIX)));
}

/* ---------------------------------------------------------------- ledger */

/* a line onto a list of entries: a keyed one replaces the entry of its key where it stands. *replaced is the line a keyed
 * entry gave up, NULL when the entry is new; the caller owns it. -1, the list as it was, when memory runs out */
static int entries_add(entry_t **list, int *count, int *cap, const char *line, const char *key, int kind, char **replaced)
{
    char *copy = strdup(line), *key_copy;
    int n;

    *replaced = NULL;
    if (!copy)
        return -1;
    if (key)
        for (n = 0; n < *count; n++)
            if ((*list)[n].key && !strcmp((*list)[n].key, key))
            {
                *replaced = (*list)[n].line;
                (*list)[n].line = copy;
                return 0;
            }
    key_copy = key ? strdup(key) : NULL;
    if (key && !key_copy)
    {
        free(copy);
        return -1;
    }
    if (*count == *cap)
    {
        int grow = *cap ? *cap * 2 : 16;
        entry_t *grown = realloc(*list, grow * sizeof(entry_t));

        if (!grown)
        {
            free(copy);
            free(key_copy);
            return -1;
        }
        *list = grown;
        *cap = grow;
    }
    (*list)[*count].line = copy;
    (*list)[*count].key = key_copy;
    (*list)[*count].kind = kind;
    (*count)++;
    return 0;
}

static int tail_add(instance_t *i, const char *line, const char *key, int kind, char **replaced)
{
    return entries_add(&i->tail, &i->ntail, &i->captail, line, key, kind, replaced);
}

/* an instance's property_set lines, all of them: a preset load replaces the plugin's state, the properties with it */
static void props_drop(instance_t *i)
{
    int n;

    for (n = 0; n < i->nprops; n++)
    {
        free(i->props[n].line);
        free(i->props[n].key);
    }
    i->nprops = 0;
}

static void tail_drop_state(instance_t *i)
{
    int n, kept = 0;

    for (n = 0; n < i->ntail; n++)
    {
        if (i->tail[n].kind == KIND_STATE)
        {
            free(i->tail[n].line);
            free(i->tail[n].key);
        }
        else
            i->tail[kept++] = i->tail[n];
    }
    i->ntail = kept;
}

/* 0, or -1 with the list as it was when memory runs out */
static int conn_add(instance_t *i, const char *line)
{
    char *copy;
    int n;

    for (n = 0; n < i->nconns; n++)
        if (!strcmp(i->conns[n], line))
            return 0;
    copy = strdup(line);
    if (!copy)
        return -1;
    if (i->nconns == i->capconns)
    {
        int cap = i->capconns ? i->capconns * 2 : 8;
        char **grown = realloc(i->conns, cap * sizeof(char *));

        if (!grown)
        {
            free(copy);
            return -1;
        }
        i->conns = grown;
        i->capconns = cap;
    }
    i->conns[i->nconns++] = copy;
    return 0;
}

static void conn_del(instance_t *i, const char *line)
{
    int n;

    for (n = 0; n < i->nconns; n++)
        if (!strcmp(i->conns[n], line))
        {
            free(i->conns[n]);
            i->conns[n] = i->conns[--i->nconns];
            return;
        }
}

static void instance_free(instance_t *i)
{
    int n;

    for (n = 0; n < i->ntail; n++)
    {
        free(i->tail[n].line);
        free(i->tail[n].key);
    }
    for (n = 0; n < i->nconns; n++)
        free(i->conns[n]);
    free(i->tail);
    free(i->conns);
    free(i->uri);
    free(i->add_line);
    free(i->client);
    free(i->sus_line);
    free(i->sus_prev);
    props_drop(i);
    free(i->props);
    free(i->track_info);
    free(i->node_label);
    free(i->byp_uri);
    free(i->byp_place);
    free(i->byp_client);
    free(i);
}

/* whether an entry of the checkpoint directory is instance id's: effect_<id>, or effect_<id>.<anything> */
static int ckpt_entry_of(const char *name, int id)
{
    char prefix[32];
    size_t n = snprintf(prefix, sizeof(prefix), "effect_%d", id);

    return !strncmp(name, prefix, n) && (name[n] == '\0' || name[n] == '.');
}

/**
 * @brief When the checkpoint of an instance was written, by the clock of its file system: a save that wrote it moves
 * this, one the worker refused leaves it.
 *
 * PRE: id is an instance number.
 * POST: the latest change of its entries in the checkpoint directory, in ns since the epoch; 0 when it has none.
 */
static int64_t ckpt_written(int id)
{
    DIR *dir;
    struct dirent *entry;
    int64_t latest = 0;

    OMXC_PRE(id >= 0 && id < MAX_INSTANCE);
    dir = opendir(g_ckpt);
    if (!dir)
        return 0;
    while ((entry = readdir(dir)))
    {
        struct stat sb;

        if (ckpt_entry_of(entry->d_name, id) && fstatat(dirfd(dir), entry->d_name, &sb, AT_SYMLINK_NOFOLLOW) == 0)
        {
            const int64_t at = (int64_t)sb.st_ctim.tv_sec * 1000000000 + sb.st_ctim.tv_nsec;

            if (at > latest)
                latest = at;
        }
    }
    closedir(dir);
    OMXC_POST(latest >= 0);
    return latest;
}

static int rm_entry(const char *path, const struct stat *sb, int flag, struct FTW *ftw)
{
    (void)sb; (void)flag; (void)ftw;
    return remove(path);
}

static void rm_tree(const char *path)
{
    nftw(path, rm_entry, 16, FTW_DEPTH | FTW_PHYS);
}

static void ckpt_forget(int id)
{
    char path[PATH_MAX];
    DIR *dir = opendir(g_ckpt);
    struct dirent *entry;

    if (!dir)
        return;
    while ((entry = readdir(dir)))
        if (ckpt_entry_of(entry->d_name, id))
        {
            snprintf(path, sizeof(path), "%s/%s", g_ckpt, entry->d_name);
            rm_tree(path);
        }
    closedir(dir);
}

/* the checkpoint of one instance alone, linked into dir (under the daemon's own directory): a state_load of dir loads
 * that instance and touches no other the worker holds. 0 when the instance has no checkpoint */
static int ckpt_alone(int id, char *dir, size_t size)
{
    char from[PATH_MAX], to[PATH_MAX];
    DIR *ckpt = opendir(g_ckpt);
    struct dirent *entry;
    int found = 0;

    snprintf(dir, size, "%s/alone-%d", g_root, id);
    rm_tree(dir);
    if (!ckpt)
        return 0;
    if (mkdir(dir, 0700) == 0)
        while ((entry = readdir(ckpt)))
            if (ckpt_entry_of(entry->d_name, id))
            {
                snprintf(from, sizeof(from), "%s/%s", g_ckpt, entry->d_name);
                snprintf(to, sizeof(to), "%s/%s", dir, entry->d_name);
                found |= symlink(from, to) == 0;
            }
    closedir(ckpt);
    if (!found)
        rm_tree(dir);
    return found;
}

/* ---------------------------------------------------------------- workers */

/* room for `n` members; 0, or -1 with the worker as it was when memory runs out */
static int worker_reserve(worker_t *w, int n)
{
    instance_t **grown;
    int cap = w->capinst ? w->capinst : 8;

    if (n <= w->capinst)
        return 0;
    while (cap < n)
        cap *= 2;
    grown = realloc(w->inst, cap * sizeof(instance_t *));
    if (!grown)
        return -1;
    w->inst = grown;
    w->capinst = cap;
    return 0;
}

/* a worker with room for its first member and a row in the table to take, not yet a worker of the daemon: what a move
 * asks for before it takes an instance out of the worker it runs in. NULL when memory runs out */
static worker_t *worker_alloc(int fmt, const char *place)
{
    worker_t *w = calloc(1, sizeof(worker_t));

    if (!w)
        return NULL;
    if (worker_reserve(w, 1) != 0)
    {
        free(w);
        return NULL;
    }
    if (g_nworkers == g_capworkers)
    {
        int cap = g_capworkers ? g_capworkers * 2 : 16;
        worker_t **grown = realloc(g_workers, cap * sizeof(worker_t *));

        if (!grown)
        {
            free(w->inst);
            free(w);
            return NULL;
        }
        g_workers = grown;
        g_capworkers = cap;
    }
    w->fmt = fmt;
    w->fd = -1;
    w->fb_fd = -1;
    w->state = W_BACKOFF;
    snprintf(w->place, sizeof(w->place), "%s", place);
    w->pool = strncmp(place, PHD_PLACE_POOL_PREFIX, strlen(PHD_PLACE_POOL_PREFIX)) == 0;
    return w;
}

/* the worker worker_alloc made joins the daemon's; the room for it is there, unless another joined since */
static int worker_join(worker_t *w)
{
    if (g_nworkers == g_capworkers)
    {
        int cap = g_capworkers ? g_capworkers * 2 : 16;
        worker_t **grown = realloc(g_workers, cap * sizeof(worker_t *));

        if (!grown)
            return -1;
        g_workers = grown;
        g_capworkers = cap;
    }
    w->k = g_next_k++;
    g_workers[g_nworkers++] = w;
    return 0;
}

static void worker_unused(worker_t *w)
{
    free(w->chains);
    free(w->inst);
    free(w);
}

/* whether the worker runs the chain c */
static int worker_runs(const worker_t *w, const struct CHAIN_T *c)
{
    int n;

    for (n = 0; w && c && n < w->nchains; n++)
        if (w->chains[n] == c)
            return 1;
    return 0;
}

/* the worker runs the chain c too, at the end of its chains: 0, or -1 when memory runs out and nothing changed */
static int worker_take_chain(worker_t *w, struct CHAIN_T *c)
{
    if (worker_runs(w, c))
        return 0;
    if (w->nchains == w->capchains)
    {
        int cap = w->capchains ? w->capchains * 2 : 2;
        struct CHAIN_T **grown = realloc(w->chains, cap * sizeof(*grown));

        if (!grown)
            return -1;
        w->chains = grown;
        w->capchains = cap;
    }
    w->chains[w->nchains++] = c;
    return 0;
}

/* the worker runs the chain c no more; the order of the others is kept */
static void worker_drop_chain(worker_t *w, const struct CHAIN_T *c)
{
    int n;

    for (n = 0; w && n < w->nchains; n++)
        if (w->chains[n] == c)
        {
            memmove(&w->chains[n], &w->chains[n + 1], (w->nchains - n - 1) * sizeof(*w->chains));
            w->nchains--;
            return;
        }
}

static worker_t *worker_new(int fmt, const char *place)
{
    worker_t *w = worker_alloc(fmt, place);

    if (w && worker_join(w) != 0)
    {
        worker_unused(w);
        return NULL;
    }
    return w;
}

/* the room is there: worker_new gave a worker room for one, and worker_reserve made it for more */
static void worker_attach(worker_t *w, instance_t *i)
{
    w->inst[w->ninst++] = i;
    i->w = w;
}

static void worker_detach(worker_t *w, instance_t *i)
{
    int n;

    /* the order is kept: a chain's worker holds its members in the chain's order */
    for (n = 0; n < w->ninst; n++)
        if (w->inst[n] == i)
        {
            memmove(&w->inst[n], &w->inst[n + 1], (w->ninst - n - 1) * sizeof(instance_t *));
            w->ninst--;
            break;
        }
    i->w = NULL;
}

/**
 * @brief The narrowed world and the log a worker had under the runtime directory go.
 *
 * PRE: k is a worker's number, and its process has ended, or never started.
 * POST: none: a file that cannot be removed goes with the runtime directory (sup_finish).
 */
static void worker_files_gone(int k)
{
    char path[PATH_MAX];

    OMXC_PRE(k > 0);
    snprintf(path, sizeof(path), "%s/world-w%d", g_root, k);
    rm_tree(path);
    snprintf(path, sizeof(path), "%s/w%d.log", g_root, k);
    unlink(path);
}

/** @brief A worker let go (worker_let_go): its process, asked to end, and the number its files go by. */
typedef struct
{
    pid_t pid;
    int k;
} left_t;
static left_t *g_left;
static int g_nleft, g_capleft;

/**
 * @brief The workers let go whose process has ended are reaped, and their files go.
 *
 * PRE: `wait`: the daemon's end, each is waited for as proc_stop waits; else none is.
 * POST: every worker let go that ended is forgotten; with wait, all are.
 */
static void left_poll(int wait)
{
    int n, status;

    OMXC_PRE(wait == 0 || wait == 1);
    for (n = g_nleft - 1; n >= 0; n--)
    {
        if (wait)
            proc_stop(g_left[n].pid);
        else if (!proc_exited(g_left[n].pid, &status))
            continue;
        proc_stopped_by_us(g_left[n].pid);
        worker_files_gone(g_left[n].k);
        g_left[n] = g_left[--g_nleft];
    }
    OMXC_POST(g_nleft >= 0 && (!wait || g_nleft == 0));
}

/**
 * @brief A worker's own memory, sockets and files go.
 *
 * PRE: w is not NULL and none of its instances counts on it; k is 0 for one whose files stay until its process ends.
 * POST: w is freed and in no table.
 */
static void worker_free(worker_t *w)
{
    int n;

    OMXC_PRE(w != NULL && w->k >= 0);

    for (n = 0; n < g_nworkers; n++)
        if (g_workers[n] == w)
        {
            g_workers[n] = g_workers[--g_nworkers];
            break;
        }
    g_workers_freed++;
    for (n = 0; n < w->nchains; n++)
        if (w->chains[n]->w == w)
            w->chains[n]->w = NULL;
    free(w->chains);
    w->chains = NULL;
    w->nchains = 0;
    if (w->k > 0)
        worker_files_gone(w->k);
    if (w->fd >= 0)
        close(w->fd);
    relay_remove(w->fb_fd);
    for (n = 0; n < w->npend; n++)
        free(w->pend[n]);
    free(w->pend);
    free(w->inst);
    free(w);
    OMXC_POST(g_nworkers >= 0 && g_workers_freed > 0);
}

/* stop the process behind a worker and drop the worker; its instances must already be gone or moved */
static void worker_retire(worker_t *w)
{
    if (w->pid > 0)
        proc_stop(w->pid);
    if (w->leaving_pid > 0)
        proc_stop(w->leaving_pid); /* a death not finished: nobody is left to finish it */
    w->pid = 0;
    w->leaving_pid = 0;
    worker_free(w);
}

/**
 * @brief Drops a worker that gave up its last instance, and asks its process to end without waiting for it: its plugins,
 * ports and clients went with the remove it answered, so nothing it still does is heard, and no name of it is taken.
 *
 * PRE: w is up and has no instance; it answered the remove of its last one.
 * POST: w is freed; its process ended, or was sent SIGTERM, with SIGKILL to follow (proc_term), and is reaped by the tick
 *       (left_poll).
 */
static void worker_let_go(worker_t *w)
{
    OMXC_PRE(w != NULL && w->ninst == 0);
    if (g_nleft == g_capleft)
    {
        const int cap = g_capleft ? g_capleft * 2 : 16;
        left_t *grown = realloc(g_left, (size_t)cap * sizeof(*grown));

        if (grown)
        {
            g_left = grown;
            g_capleft = cap;
        }
    }
    if (g_nleft == g_capleft || w->state != W_UP || w->pid <= 0 || w->leaving_pid > 0)
    {
        worker_retire(w);
        return;
    }
    proc_term(w->pid);
    g_left[g_nleft].pid = w->pid;
    g_left[g_nleft++].k = w->k;
    w->pid = 0;
    w->k = 0;
    worker_free(w);
    OMXC_POST(g_nleft > 0);
}

static const char *bin_of(int fmt)
{
    return format_at(fmt)->worker(&g_conf);
}

/* where the plugins of a format are searched, NULL for nowhere */
static const char *search_of(int fmt)
{
    const format_t *f = format_at(fmt);

    return f->search ? f->search(&g_conf) : NULL;
}

/**
 * The row that runs a uri as an add names it: its format's, or the row that format routes it to.
 *
 * PRE: uri is not NULL.
 * POST: -1 when no format knows the uri, else a row (format_at(<result>) is not NULL).
 */
static int uri_row(const char *uri)
{
    const char *fwd;
    int fmt, row;

    assert(uri != NULL);
    fmt = format_of_uri(uri, &fwd);
    row = fmt < 0 ? -1 : format_route(&g_conf, fmt, fwd);
    assert(row < 0 || format_at(row) != NULL);
    return row;
}

/**
 * The uris of the worker's members of its own row, in order (a CLAP member of an adapter-row chain is found by its
 * path, not in the world), then uri when it is one of that row not among them yet: the one list every narrowed world
 * of a shared worker is built from (a chain's, and a growing pool's or chain's, world_union).
 *
 * PRE: w and n are not NULL; uri may be NULL (no plugin to add).
 * POST: NULL when memory runs out, with *n 0; else a malloc'd list of *n uris, 0 <= *n <= w->ninst + 1.
 */
static const char **member_uris(const worker_t *w, const char *uri, int *n)
{
    const char **uris;
    int k, in = 0;

    assert(w != NULL && n != NULL);
    uris = malloc((w->ninst + 1) * sizeof(char *));
    *n = 0;
    if (!uris)
        return NULL;
    for (k = 0; k < w->ninst; k++)
        if (w->inst[k]->fmt == w->fmt)
        {
            uris[(*n)++] = w->inst[k]->uri;
            in |= uri && !strcmp(w->inst[k]->uri, uri);
        }
    if (uri && !in && uri_row(uri) == w->fmt)
        uris[(*n)++] = uri;
    assert(*n >= 0 && *n <= w->ninst + 1);
    return uris;
}

/* whether one chain's worker runs members of rows a and b: one row, or two rows of one worker program that both run
 * chains in one client (clap and lv2-clap, both omx-clap-host) */
static int chain_rows_together(int a, int b)
{
    const char *pa = bin_of(a), *pb = bin_of(b);

    return a == b || (format_at(a)->native_chain && format_at(b)->native_chain && pa && pb && !strcmp(pa, pb));
}

/**
 * The row a new chain's worker starts on for a first member of the row fmt (planner slice (b), plugin-hostd planner
 * faults 2026-12-15): while pins are read, the row of the same program that narrows its world and grows it by each
 * member (lv2-clap for clap), so a later member of either row joins it without a move, as the chain verb's worker
 * (chain_row_of) holds both; fmt itself when no such row runs the program or pins are not read.
 *
 * PRE: fmt is a row (format_at(fmt) is not NULL).
 * POST: fmt, or a row r != fmt that chain_rows_together(r, fmt) and that narrows and grows its world.
 */
static int chain_start_row(int fmt)
{
    int r;

    assert(format_at(fmt) != NULL);
    if (!g_conf.require_pins || !format_at(fmt)->native_chain || format_at(fmt)->narrow_world)
        return fmt;
    for (r = 0; format_at(r); r++)
        if (r != fmt && chain_rows_together(r, fmt) && format_at(r)->narrow_world && format_at(r)->world_grows &&
            format_at(r)->pinned_own_only)
        {
            assert(chain_rows_together(r, fmt) && format_at(r)->narrow_world);
            return r;
        }
    return fmt;
}

/* the row of a chain's worker: the first member's row that narrows its world (the LV2 members' world is the one to
 * build), else the first member's */
static int chain_row_of(const int *ids, int n)
{
    int k;

    for (k = 0; k < n; k++)
        if (g_inst[ids[k]] && format_at(g_inst[ids[k]]->fmt)->narrow_world)
            return g_inst[ids[k]]->fmt;
    for (k = 0; k < n; k++)
        if (g_inst[ids[k]])
            return g_inst[ids[k]]->fmt;
    return 0;
}

/* whether the worker is shared (a pool's, or a chain's started by its first member's add) and its world is narrowed to
 * the plugins it holds: while pins are read, of a row whose worker walks its world at every add (world_grows) */
static int world_shared_narrowed(const worker_t *w)
{
    const format_t *f = format_at(w->fmt);

    return g_conf.require_pins && f->pinned_own_only && f->world_grows && f->narrow_world && (w->pool || w->nchains);
}

/**
 * The world of the worker's members of its own row, and of uri when it is one of that row that is not among them yet:
 * built again whole in the worker's directory.
 *
 * PRE: w is not NULL and its row narrows its world (format_at(w->fmt)->narrow_world); uri may be NULL.
 * POST: a malloc'd world, or NULL when a bundle is not found, memory runs out, or there is nothing to build (no member
 *       of any row and no uri); nothing else is changed.
 */
static char *world_union(worker_t *w, const char *uri)
{
    const format_t *f;
    char dir[PATH_MAX], *world;
    int n;
    const char **uris;

    assert(w != NULL && format_at(w->fmt) != NULL && format_at(w->fmt)->narrow_world != NULL);
    f = format_at(w->fmt);
    uris = member_uris(w, uri, &n);
    if (!uris)
        return NULL;
    snprintf(dir, sizeof(dir), "%s/world-w%d", g_root, w->k);
    /* no member of its row yet: an empty world while it holds members of the other row (a chain started by a CLAP
     * member on the adapter row, chain_start_row), so an LV2 member that joins later grows it and its pin holds */
    world = n || uri || w->ninst ? f->narrow_world(&g_conf, dir, uris, n) : NULL;
    free(uris);
    assert(world == NULL || n || uri || w->ninst);
    return world;
}

/* a format that can narrow its worker's world gives an own worker the world of the one plugin and a chain's worker the
 * union of its members'; a shared worker whose world grows (world_shared_narrowed) the union of its members' and the
 * plugin it starts with; any other pool, and a plugin the format cannot find, gets the whole search path */
static char *narrow_world(worker_t *w, const char *uri)
{
    const format_t *f = format_at(w->fmt);
    char dir[PATH_MAX], *world;
    const char **uris;
    int n;

    if (!f->narrow_world)
        return NULL;
    if (world_shared_narrowed(w))
        return world_union(w, uri);
    snprintf(dir, sizeof(dir), "%s/world-w%d", g_root, w->k);
    if (w->nchains && w->ninst)
    {
        uris = member_uris(w, NULL, &n);
        if (!uris)
            return NULL;
        world = f->narrow_world(&g_conf, dir, uris, n);
        free(uris);
        return world;
    }
    if (w->pool || !uri)
        return NULL;
    return f->narrow_world(&g_conf, dir, &uri, 1);
}

/* before a plugin of the row `fmt` joins the running worker w: the world of a shared worker that grows is built again
 * with it, and the worker finds it at its add. SUCCESS; -501 for a pinned plugin whose pin would not hold there (a
 * worker of a row whose world is not narrowed to its members, or a bundle not found) */
static int world_admit(worker_t *w, int fmt, const char *uri)
{
    const format_t *f = format_at(fmt);
    char *world;

    if (!g_conf.require_pins || !f->pinned_own_only)
        return SUCCESS;
    if (w->fmt != fmt || !world_shared_narrowed(w))
        return OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    world = world_union(w, uri);
    free(world);
    return world ? SUCCESS : OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
}

/* how many times one start asks for ports before it is a failed spawn */
#define SPAWN_ATTEMPTS 3

static int replay_line_code(worker_t *w, const char *line, int *code);

/* whether the words of a line are the grammar of a mod-host format: as many, a %i a whole number, a %f a number */
static int format_words(const char *format, char **tok, int ntok)
{
    char *copy = strdup(format), *save = NULL, *t;
    int n = 0, ok = 1;

    if (!copy)
        return 0;
    for (t = strtok_r(copy, " ", &save); t && ok; t = strtok_r(NULL, " ", &save), n++)
    {
        char *end;

        if (n >= ntok)
            ok = 0;
        else if (!strcmp(t, "%i"))
            ok = (strtol(tok[n], &end, 10), *tok[n] && !*end);
        else if (!strcmp(t, "%f"))
            ok = (strtod(tok[n], &end), *tok[n] && !*end);
    }
    free(copy);
    return ok && n == ntok;
}

void sup_host_setting(const char *line, char **tok, int ntok)
{
    size_t v;
    char *copy;
    int n;

    for (v = 0; v < HOST_SETTINGS; v++)
        if (verb_is(tok[0], g_host_setting_verbs[v]))
            break;
    if (v == HOST_SETTINGS || !format_words(g_host_setting_verbs[v], tok, ntok))
        return;
    copy = strdup(line);
    if (!copy)
    {
        fprintf(stderr, "plugin-hostd: out of memory, a worker started from now on will not be handed: %s\n", line);
        return;
    }
    for (n = 0; n < g_nhost_settings; n++)
        if (verb_is(g_host_settings[n], g_host_setting_verbs[v]))
        {
            free(g_host_settings[n]);
            memmove(&g_host_settings[n], &g_host_settings[n + 1], (g_nhost_settings - n - 1) * sizeof(char *));
            g_nhost_settings--;
            break;
        }
    if (g_nhost_settings < (int)HOST_SETTINGS)
        g_host_settings[g_nhost_settings++] = copy;
    else
        free(copy);
}

/* a worker that just started is handed the host settings before anything else; its refusal of one is only written */
static int host_settings_replay(worker_t *w)
{
    int n, code;

    for (n = 0; n < g_nhost_settings; n++)
        if (replay_line_code(w, g_host_settings[n], &code) != RPC_OK)
            return -1;
    return 0;
}

/* ---------------------------------------------------------------- core placement (docs/placement.md) */

/* every thread of the daemon on the set; the processes it forks from now on inherit it */
static void pin_self(const cpu_set_t *set)
{
    DIR *dir = opendir("/proc/self/task");
    struct dirent *e;

    if (!dir)
    {
        sched_setaffinity(0, sizeof(*set), set);
        return;
    }
    while ((e = readdir(dir)))
        if (e->d_name[0] >= '0' && e->d_name[0] <= '9')
            sched_setaffinity((pid_t)atoi(e->d_name), sizeof(*set), set);
    closedir(dir);
}

int sup_placement_init(void)
{
    static long capacity[CPU_SETSIZE];
    cpu_set_t allowed, audio, reserved;
    char a[512], r[512];

    g_audio_cpus[0] = '\0';
    g_lent_cpus[0] = '\0';
    g_audio_n = g_reserved_n = g_lent = 0;
    if (!conf_spread(&g_conf))
        return 0;
    if (sched_getaffinity(0, sizeof(allowed), &allowed) != 0)
    {
        perror("placement spread: sched_getaffinity");
        return -1;
    }
    placement_capacities("/sys/devices/system/cpu", &allowed, capacity);
    if (placement_cores(&allowed, g_conf.audio_cores, capacity, &audio, &reserved) != 0)
    {
        placement_list_text(&allowed, a, sizeof(a));
        fprintf(stderr, "audio_cores '%s' is not a cpu list inside the cpus the daemon may run on, %s\n", g_conf.audio_cores, a);
        return -1;
    }
    placement_list_text(&reserved, r, sizeof(r));
    if (placement_list_text(&audio, g_audio_cpus, sizeof(g_audio_cpus)) >= sizeof(g_audio_cpus))
    {
        fprintf(stderr, "placement spread: the audio cores are a cpu list longer than %zu; name fewer in audio_cores\n",
                sizeof(g_audio_cpus) - 1);
        return -1;
    }
    placement_list_text(&allowed, g_lent_cpus, sizeof(g_lent_cpus));
    g_audio_n = CPU_COUNT(&audio);
    g_reserved_n = g_audio_cpus[0] && strlen(g_lent_cpus) < sizeof(g_lent_cpus) - 1 ? CPU_COUNT(&reserved) : 0;
    snprintf(a, sizeof(a), "%s", g_audio_cpus);
    if (!g_audio_cpus[0])
        fprintf(stderr, "placement spread: the daemon may run on one cpu, %s, and no audio core is left: nothing is pinned\n", r);
    else if (!CPU_COUNT(&reserved))
        fprintf(stderr, "placement spread: workers on the audio cores %s; no cpu is left for the daemon, which is not pinned\n", a);
    else
    {
        pin_self(&reserved);
        fprintf(stderr, "placement spread: workers on the audio cores %s, the daemon on %s\n", a, r);
    }
    return 0;
}

/* whether a worker's place is a chain's, chain:<chain> or a plan's segment chain:<plan>.<k> */
static int chain_place(const worker_t *w)
{
    return w->nchains || !strncmp(w->place, PHD_PLACE_CHAIN_PREFIX, strlen(PHD_PLACE_CHAIN_PREFIX)) ||
           !strncmp(w->place, PHD_PLACE_PACK_PREFIX, strlen(PHD_PLACE_PACK_PREFIX));
}

/* the audio threads of a worker: one per JACK client it opens, so one for a chain's worker whose program runs the chain
 * in one client (omx-clap-host), one per instance for any other (a worker of its own, a pool, mod-host's chain) */
static int worker_threads(const worker_t *w)
{
    if (chain_place(w) && format_at(w->fmt)->native_chain)
        return w->nchains > 1 ? w->nchains : 1;
    return w->ninst > 0 ? w->ninst : 1;
}

/* whether the placement policy pins this worker: spread found audio cores and worker_env gave its format no cpus */
static int policy_pins(const worker_t *w)
{
    return g_audio_cpus[0] && !g_env[w->fmt].cpus[0];
}

/* whether a worker runs or is starting, so its threads take a core: a dead one waiting for its respawn does not */
static int worker_live(const worker_t *w)
{
    return w->state == W_UP || w->state == W_STARTING;
}

/**
 * @brief The mask the policy gives a worker now, the reserved cores lent or not, every running worker moved to it.
 *
 * Counts the audio threads of the live workers the policy pins (worker_threads) and, when placement_lend's answer
 * changed since the last count, moves every thread of those workers whose mask was the old one to the new one: a
 * thread pinned otherwise (a CLAP thread pool's helper on one core of its own) is left where it is. stderr says the
 * change. Called before a worker is started, with it counted, and at every tick (docs/placement.md, Lending the
 * reserved core; plugin-hostd#447).
 *
 * @pre placement spread found audio cores (g_audio_cpus not empty), else the answer is "" and nothing moves.
 * @return g_lent_cpus while the audio threads outnumber the audio cores and a reserved core is left to lend, else
 *         g_audio_cpus.
 * @post g_lent == placement_lend(<the count>, g_audio_n, g_reserved_n), and every live worker the policy pins has
 *       been moved to the answer.
 */
static const char *policy_cpus(void)
{
    int n, threads = 0, lend;
    const char *from, *to;

    if (!g_audio_cpus[0])
        return "";
    for (n = 0; n < g_nworkers; n++)
        if (policy_pins(g_workers[n]) && worker_live(g_workers[n]))
            threads += worker_threads(g_workers[n]);
    lend = placement_lend(threads, g_audio_n, g_reserved_n);
    if (lend != g_lent)
    {
        from = g_lent ? g_lent_cpus : g_audio_cpus;
        to = lend ? g_lent_cpus : g_audio_cpus;
        g_lent = lend;
        if (lend)
            fprintf(stderr, "placement spread: %d audio threads on %d audio cores %s: the workers are on %s, the reserved "
                    "cores lent\n", threads, g_audio_n, g_audio_cpus, to);
        else
            fprintf(stderr, "placement spread: %d audio threads on %d audio cores %s: the workers are back on them\n",
                    threads, g_audio_n, g_audio_cpus);
        for (n = 0; n < g_nworkers; n++)
            if (policy_pins(g_workers[n]) && worker_live(g_workers[n]) && g_workers[n]->pid > 0)
                proc_repin(g_workers[n]->pid, from, to);
    }
    return g_lent ? g_lent_cpus : g_audio_cpus;
}

/* one plugin's say in the CLAP thread pool of a chain's worker (plugin-hostd#355), folded into *granted: -1 when its pin
 * says pool=off, which keeps the option away whatever the others say. omx-clap-host's --thread-pool=on serves every member
 * that asks for clap.thread-pool, so the grant of one member is the worker's, and a member its qualification measured
 * off vetoes it. A member that asks without a word in its pin runs its tasks on the helpers as the extension's contract
 * allows any host to: in parallel, at the audio thread's priority (omx-clap-core docs/thread-pool.md) */
static int pool_say(const char *uri, int *granted)
{
    if (!uri)
        return 0;
    if (pins_pool_off(uri))
        return -1;
    *granted |= pins_pool_cores(uri);
    return 0;
}

/* whether a worker is started with the CLAP thread pool: the plugins' qualification's to give, in their pins, while pins
 * are read, and only by a format whose worker takes the option. A worker that holds one plugin alone gets it when that
 * pin grants it; a chain's worker when a member's pin, or uri's (a member about to join, NULL for none), grants it and
 * none says pool=off; a pool's worker (pool:<name>) never: it holds plugins that sit anywhere in the graph */
static int worker_wants_pool(const worker_t *w, const char *uri)
{
    int k, granted = 0;

    if (!g_conf.require_pins || !format_at(w->fmt)->thread_pool)
        return 0;
    if (!chain_place(w))
        return !w->pool && uri && pins_pool_cores(uri);
    for (k = 0; k < w->ninst; k++)
        if (pool_say(w->inst[k]->uri, &granted) < 0)
            return 0;
    return pool_say(uri, &granted) < 0 ? 0 : granted;
}

/* the same of a chain's members as declared now, the quarantined left out: what a worker that runs them all is started
 * with */
static int chain_wants_pool(const chain_t *c)
{
    int k, granted = 0;

    if (!c->n || !g_conf.require_pins || !format_at(chain_row_of(c->ids, c->n))->thread_pool)
        return 0;
    for (k = 0; k < c->n; k++)
        if (g_inst[c->ids[k]] && !meta_of(c->ids[k])->quarantined && pool_say(g_inst[c->ids[k]]->uri, &granted) < 0)
            return 0;
    return granted;
}

/**
 * @brief The file worker k writes what it says to.
 *
 * PRE: file is not NULL and size is above 0.
 * POST: file is the path, cut to size.
 */
static void worker_log(int k, char *file, size_t size)
{
    OMXC_PRE(file != NULL && size > 0);
    snprintf(file, size, "%s/w%d.log", g_root, k);
    OMXC_POST(file[0] != '\0');
}

/**
 * @brief The environment of a worker's process: its format's, with the policy's cpus and the thread pool the pins grant.
 *
 * PRE: w and env are not NULL; uri is the plugin it starts with, or NULL.
 * POST: env is filled, and w->thread_pool says what env does.
 */
static void worker_env_of(worker_t *w, const char *uri, worker_env_t *env)
{
    OMXC_PRE(w != NULL && env != NULL);
    *env = g_env[w->fmt];
    /* the CLAP thread pool is granted by the plugins' qualification, in their pins: to a worker that holds a granting
     * plugin alone, or a chain's worker (worker_wants_pool); a pool's worker keeps the option away */
    w->thread_pool = worker_wants_pool(w, uri);
    env->thread_pool = w->thread_pool;
    /* the policy pins a worker whose format worker_env gave no cpus to all the audio cores, never to one of them: a
     * chain of workers linked in series wakes each next one in turn, and a worker pinned to a core of its own is woken
     * on a cold core at every hop (docs/placement.md, the measurement). The child is pinned before it runs the worker,
     * so every thread it makes is on the audio cores too, and a CLAP thread pool sizes itself from all of them. */
    if (g_audio_cpus[0] && !env->cpus[0])
        snprintf(env->cpus, sizeof(env->cpus), "%s", policy_cpus());
    OMXC_POST(env->thread_pool == w->thread_pool);
}

/**
 * @brief The worker's process started, not connected to: its world is the plugin's own search path where it has one
 * (narrow_world), its environment worker_env_of's.
 *
 * PRE: w is not NULL, has no process and waits for none to leave; world is NULL for the format's search path; ports is not NULL.
 * POST: 0 with w->pid the process and both its ports held; or -1, w->pid 0 and nothing held.
 */
static int worker_spawn(worker_t *w, const char *world, const worker_env_t *env, worker_ports_t *ports)
{
    char logfile[PATH_MAX];
    int rc;

    OMXC_PRE(w != NULL && w->pid <= 0 && w->leaving_pid <= 0 && env != NULL && ports != NULL);
    worker_log(w->k, logfile, sizeof(logfile));
    rc = proc_spawn(&g_conf, bin_of(w->fmt), format_at(w->fmt)->world_env, world ? world : search_of(w->fmt), env, logfile,
                    &w->pid, ports);
    if (rc != 0)
        w->pid = 0;
    OMXC_POST(rc == 0 ? w->pid > 0 : w->pid == 0);
    return rc;
}

/* what a process in wait is told before its worker is made: the plugin's bundle, its chain's client, its place in it */
#define EARLY_ASKED_MAX 3

/* the process of a worker that does not exist yet, which holds no plugin; none while w.pid is 0. Either started by add_in
 * for the worker it is about to make, while the plugin's pin is still being checked, so the time the files take to read is
 * not added to the time a worker takes to start: uri is the plugin then, w the worker as add_in foresees it. Or in wait,
 * uri NULL: started by the tick while no worker runs, so the first plugin of a scene does not wait for a process to start,
 * as it does not with a host that is one process. That one runs in a world of its own that holds nothing yet, of a row
 * whose worker finds each plugin at its add (world_grows). */
static struct
{
    worker_t w;
    const char *uri;
    char *world;
    worker_env_t env;
    worker_ports_t ports;
    /* once it is led (early_lead): w's sockets are its own, and these commands wait for their answers */
    int led;
    int nasked;
    char asked[EARLY_ASKED_MAX][PATH_MAX + 64];
} g_early;
/* a process in wait ended by itself (no sound server): none is started again before a worker came up */
static int g_wait_failed;

/**
 * @brief The process of the worker an add is about to make, started ahead of its pin's check; or, with no uri, one in wait.
 *
 * PRE: uri outlives early_drop, or is NULL for a row whose world grows; fmt is a row; place is an own worker's or a
 *      chain's; none is started.
 * POST: g_early holds the process, or none when it could not be started, which worker_start tries again.
 */
static void early_start(int fmt, const char *place, const char *uri)
{
    char dir[PATH_MAX];

    OMXC_PRE(format_at(fmt) != NULL && (uri || format_at(fmt)->world_grows) && place != NULL && g_early.w.pid <= 0 && !g_early.world);
    memset(&g_early, 0, sizeof(g_early));
    g_early.w.fmt = fmt;
    g_early.w.k = g_next_k;
    snprintf(g_early.w.place, sizeof(g_early.w.place), "%s", place);
    g_early.w.pool = chain_place(&g_early.w);
    g_early.uri = uri;
    snprintf(dir, sizeof(dir), "%s/world-w%d", g_root, g_early.w.k);
    g_early.world = uri ? narrow_world(&g_early.w, uri) : format_at(fmt)->narrow_world(&g_conf, dir, NULL, 0);
    worker_env_of(&g_early.w, uri, &g_early.env);
    if (uri || g_early.world)
        worker_spawn(&g_early.w, g_early.world, &g_early.env, &g_early.ports);
    OMXC_POST(g_early.w.pid >= 0);
}

/**
 * @brief Whether the process started ahead is what w would be started as now, with uri in its world.
 *
 * One started for its add was started as w is, but for the thread pool, which the pins grant now that they are checked. One
 * in wait is asked everything: its world is w's own directory, filled here, and its program is the one installed now.
 *
 * PRE: w is not NULL and has no process; a process is started ahead.
 * POST: 1 when it is; else 0.
 */
static int early_fits(worker_t *w, const char *uri)
{
    worker_env_t env;
    char *world, link_path[64], program[PATH_MAX];
    ssize_t n;
    int fits;

    OMXC_PRE(w != NULL && w->pid <= 0 && g_early.w.pid > 0);
    if (g_early.w.k != w->k)
        return 0;
    worker_env_of(w, uri, &env);
    fits = env.thread_pool == g_early.env.thread_pool;
    if (g_early.uri)
        OMXC_INVARIANT(!fits || (uri && !strcmp(g_early.uri, uri) && g_early.w.fmt == w->fmt && g_early.w.pool == w->pool));
    else if ((fits = fits && g_early.w.fmt == w->fmt && env.nice == g_early.env.nice && !strcmp(env.cpus, g_early.env.cpus) &&
                     !proc_dead(g_early.w.pid)))
    {
        /* a program put in the place of the one it runs (an upgrade) leaves " (deleted)" behind its name */
        snprintf(link_path, sizeof(link_path), "/proc/%d/exe", (int)g_early.w.pid);
        n = readlink(link_path, program, sizeof(program) - 1);
        program[n > 0 ? n : 0] = '\0';
        world = narrow_world(w, uri);
        fits = n > 0 && !strstr(program, " (deleted)") && world && !strcmp(world, g_early.world);
        free(world);
    }
    OMXC_POST(!fits || g_early.env.thread_pool == w->thread_pool);
    return fits;
}

/**
 * @brief One command sent to the process in wait, its answer left for early_take.
 *
 * PRE: the process is connected to; line is a whole command.
 * POST: 0 with the command among those asked; or -1, the process gone.
 */
static int early_ask(const char *line)
{
    OMXC_PRE(g_early.led && line != NULL && g_early.nasked < EARLY_ASKED_MAX && strlen(line) < sizeof(g_early.asked[0]));
    if (proc_send(g_early.w.pid, g_early.w.fd, line) != RPC_OK)
        return -1;
    snprintf(g_early.asked[g_early.nasked], sizeof(g_early.asked[0]), "%s", line);
    g_early.nasked++;
    OMXC_POST(g_early.nasked > 0);
    return 0;
}

static void early_drop(void);

/**
 * @brief The process in wait does what the add to come needs and the plugin's pin has no say in, while the pin is checked:
 * the host settings, the descriptions in the plugin's bundle, and the client of its chain when that has one of its own.
 *
 * None of it runs the plugin's code: bundle_add reads the bundle's data files into the worker's world, and the add that opens
 * the binary is sent only once the pin holds. What it refuses it is asked again with the add, which says so.
 *
 * PRE: a process is in wait, not led; uri is an LV2 plugin's; c is NULL for a plugin in no chain.
 * POST: the process is led, its answers early_take's to read; or none is started ahead.
 */
static void early_lead(const char *uri, int id, const struct CHAIN_T *c)
{
    worker_t *w = &g_early.w;
    char logfile[PATH_MAX], dir[PATH_MAX], line[PATH_MAX + 64];
    int rc;

    OMXC_PRE(uri != NULL && w->pid > 0 && !g_early.uri && !g_early.led);
    worker_log(w->k, logfile, sizeof(logfile));
    w->fd = proc_connect(&g_conf, w->pid, &g_early.ports, logfile, &w->fb_fd);
    g_early.led = w->fd >= 0;
    rc = g_early.led ? host_settings_replay(w) : -1;
    /* a word of the protocol holds no space */
    if (rc == 0 && lv2_bundle_dir(uri, search_of(w->fmt), dir, sizeof(dir)) == 0 && !strchr(dir, ' '))
    {
        snprintf(line, sizeof(line), BUNDLE_ADD, dir);
        rc = early_ask(line);
    }
    if (rc == 0 && c && c->client[0])
    {
        snprintf(line, sizeof(line), OMX_VERB_CHAIN_PORTS_FMT, c->wire, PHD_RACK_PORTS_MEMBER, c->client);
        rc = early_ask(line);
        if (rc == 0)
        {
            snprintf(line, sizeof(line), OMX_VERB_CHAIN_EXPECT " %d %d", id, c->wire);
            rc = early_ask(line);
        }
    }
    if (rc != 0)
        early_drop();
    OMXC_POST(g_early.led == (g_early.w.pid > 0));
}

/**
 * @brief The answers to what the process in wait was asked, read; a refusal is the add's to say.
 *
 * PRE: the process is led.
 * POST: 0 with none left to read; or -1, the process gone or on its way.
 */
static int early_answers(void)
{
    char *reply;
    int n, rc = RPC_OK;

    OMXC_PRE(g_early.led && g_early.w.fd >= 0);
    for (n = 0; n < g_early.nasked && rc == RPC_OK; n++)
    {
        reply = NULL;
        rc = proc_answer(&g_conf, g_early.w.pid, g_early.w.fd, g_early.asked[n], &reply);
        free(reply);
    }
    g_early.nasked = 0;
    OMXC_POST(g_early.nasked == 0);
    return rc == RPC_OK ? 0 : -1;
}

/**
 * @brief The process started ahead becomes w's when it fits: by its number too, which its log and its world's directory
 * are named by.
 *
 * PRE: w and ports are not NULL and w has no process.
 * POST: 1 with w->pid the process and its ports in ports, or its sockets w's when it was led; or 0, and early_drop has the
 *       process to stop.
 */
static int early_take(worker_t *w, const char *uri, worker_ports_t *ports)
{
    OMXC_PRE(w != NULL && ports != NULL && w->pid <= 0);
    if (g_early.w.pid <= 0 || !early_fits(w, uri))
        return 0;
    if (g_early.led)
    {
        if (early_answers() != 0)
            return 0;
        w->fd = g_early.w.fd;
        w->fb_fd = g_early.w.fb_fd;
        g_early.led = 0;
    }
    w->pid = g_early.w.pid;
    *ports = g_early.ports;
    g_early.w.pid = 0;
    free(g_early.world);
    g_early.world = NULL;
    OMXC_POST(w->pid > 0 && g_early.w.pid == 0);
    return 1;
}

/**
 * @brief The process started ahead that no worker took leaves: its add was refused, or the worker is another.
 *
 * PRE: none.
 * POST: none is started ahead.
 */
static void early_drop(void)
{
    if (g_early.w.pid > 0)
    {
        proc_let_go(&g_early.ports);
        if (g_early.led)
        {
            close(g_early.w.fd);
            close(g_early.w.fb_fd);
            g_early.led = 0;
        }
        proc_stop(g_early.w.pid);
        g_early.w.pid = 0;
    }
    free(g_early.world);
    g_early.world = NULL;
    OMXC_POST(g_early.w.pid <= 0 && !g_early.world);
}

/**
 * @brief Keeps one process in wait while no worker runs, of the row an LV2 plugin with no program of its own set runs on.
 *
 * PRE: called from the tick, with no command waiting.
 * POST: none is in wait while a worker runs, but one started for its add.
 */
static void early_wait(void)
{
    int row = format_route(&g_conf, format_by_name(PHD_FORMAT_LV2), "");

    OMXC_PRE(g_nworkers >= 0);
    if (g_early.w.pid > 0 && !g_early.uri && proc_dead(g_early.w.pid))
        g_wait_failed = 1;
    if (g_nworkers > 0 || g_wait_failed)
        early_drop();
    else if (g_early.w.pid <= 0 && row >= 0 && format_at(row)->world_grows && proc_have_binary(bin_of(row)))
    {
        early_drop();
        early_start(row, PHD_PLACE_OWN, NULL);
        g_wait_failed = g_early.w.pid <= 0;
    }
    OMXC_POST(g_nworkers == 0 || g_early.w.pid <= 0);
}

/**
 * @brief The worker's process, started and connected to: its world is the plugin's own search path where it has one (narrow_world)
 * and the controller's host settings are replayed to it.
 *
 * PRE: w is not NULL, has no process and waits for none to leave.
 * POST: 0 with the worker up and both its sockets connected; or a reply code and no process left running.
 */
static int worker_start(worker_t *w, const char *uri)
{
    char logfile[PATH_MAX];
    char *world;
    int attempt, rc, led = 0;
    worker_env_t env;
    worker_ports_t ports;

    OMXC_PRE(w != NULL && w->pid <= 0 && w->leaving_pid <= 0);
    if (!proc_have_binary(bin_of(w->fmt)))
        return OMX_REPLY_PLUGIN_HOSTD_NO_BACKEND_RESP;
    worker_log(w->k, logfile, sizeof(logfile));
    w->state = W_STARTING;
    for (attempt = 0;; attempt++)
    {
        led = attempt == 0 && g_early.led;
        if (attempt > 0 || !early_take(w, uri, &ports))
        {
            led = 0;
            /* the number, the log and the world's directory are w's now */
            early_drop();
            world = narrow_world(w, uri);
            worker_env_of(w, uri, &env);
            rc = worker_spawn(w, world, &env, &ports);
            free(world);
            if (rc != 0)
                return OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP;
        }
        /* one that was led is connected to and has the host settings */
        if (led)
            break;
        w->fd = proc_connect(&g_conf, w->pid, &ports, logfile, &w->fb_fd);
        /* a worker that was gone before it listened may have met a program told the very number of one of its ports, which
         * the daemon's hold does not stop: ask for fresh ones, a bounded few times */
        if (w->fd != PROC_EXITED || attempt + 1 >= SPAWN_ATTEMPTS)
            break;
        w->pid = 0;
    }
    if (w->fd < 0)
    {
        proc_stop(w->pid);
        w->pid = 0;
        return OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP;
    }
    if (!led && host_settings_replay(w) != 0)
    {
        close(w->fd);
        w->fd = -1;
        close(w->fb_fd);
        w->fb_fd = -1;
        proc_stop(w->pid);
        w->pid = 0;
        return OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP;
    }
    proc_env_report(w->pid, &g_env[w->fmt]);
    /* what the worker reports goes to the controller from now on, the lines of its replay among them; with no memory
     * to follow it the relay has closed its feedback socket, and a worker whose reports go nowhere is not started */
    if (relay_add(w->fb_fd) != 0)
    {
        w->fb_fd = -1;
        close(w->fd);
        w->fd = -1;
        proc_stop(w->pid);
        w->pid = 0;
        return OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP;
    }
    w->state = W_UP;
    g_up_seq++;
    g_wait_failed = 0;
    OMXC_INVARIANT(w->pid <= 0 || w->leaving_pid <= 0);
    OMXC_POST(w->pid > 0 && w->fd >= 0 && w->fb_fd >= 0);
    return SUCCESS;
}

static void instances_of(worker_t *w, char *out, size_t size)
{
    int n;
    size_t used = 0;

    out[0] = '\0';
    for (n = 0; n < w->ninst && used + 8 < size; n++)
        used += snprintf(out + used, size - used, "%s%d", n ? "," : "", w->inst[n]->id);
}

static void schedule(worker_t *w, int64_t now)
{
    int n = recent(w->deaths, &w->ndeaths, now), backoff, shift;

    if (n >= g_conf.storm_deaths)
    {
        w->state = W_GIVEN_UP;
        event(PHD_EVENT_SUPERVISOR_GAVE_UP_FMT, w->k, n, g_conf.storm_window_ms);
        return;
    }
    shift = n > 0 ? n - 1 : 0;
    backoff = shift < 16 ? g_conf.backoff_base_ms << shift : g_conf.backoff_max_ms;
    if (backoff > g_conf.backoff_max_ms)
        backoff = g_conf.backoff_max_ms;
    w->backoff_ms = backoff;
    w->next_try_ms = now + backoff;
    w->state = W_BACKOFF;
    event(PHD_EVENT_WORKER_BACKOFF_FMT, w->k, backoff);
}

/* a named culprit leaves its pool for a worker of its own */
static worker_t *move_to_own(instance_t *i, int64_t now, int from_split)
{
    worker_t *own = worker_new(i->fmt, PHD_PLACE_OWN);

    if (!own)
    {
        fprintf(stderr, "plugin-hostd: out of memory, instance %d stays in worker %d\n", i->id, i->w->k);
        return NULL;
    }
    worker_detach(i->w, i);
    worker_attach(own, i);
    own->from_split = from_split;
    own->state = W_BACKOFF;
    own->backoff_ms = g_conf.backoff_base_ms;
    own->next_try_ms = now + g_conf.backoff_base_ms;
    return own;
}

/* every member that is not quarantined runs in the chain's worker */
static int chain_whole(const chain_t *c)
{
    int n;

    for (n = 0; n < c->n; n++)
    {
        instance_t *i = g_inst[c->ids[n]];

        if (i && !meta_of(i->id)->quarantined && (!c->w || i->w != c->w))
            return 0;
    }
    return 1;
}

/* every member that is not quarantined runs in the chain's worker and was replayed there: the chain has formed */
static int chain_running(const chain_t *c)
{
    int n;

    if (!chain_whole(c))
        return 0;
    for (n = 0; n < c->n; n++)
    {
        instance_t *i = g_inst[c->ids[n]];

        if (i && !meta_of(i->id)->quarantined && i->unreplayed)
            return 0;
    }
    return 1;
}

/* a chain begins to form, or forms again: the time is kept from its first attempt until it has formed */
static void chain_forming(chain_t *c)
{
    if (!c->forming_ms)
    {
        c->forming_ms = proc_now_ms();
        c->stall_said = 0;
    }
    c->stall_member = -1;
    c->stall_code = 0;
    snprintf(c->stall_step, sizeof(c->stall_step), "spawn");
}

/* what holds a forming chain: the first member (-1 for none), step and code of this attempt that answered something
 * other than the waiting for its worker; the ones after it follow from it and are not kept */
static void chain_stall_note(chain_t *c, int member, const char *step, int code)
{
    if (!c || !c->forming_ms || c->stall_member >= 0 || c->stall_code != 0)
        return;
    c->stall_member = member;
    c->stall_code = code;
    snprintf(c->stall_step, sizeof(c->stall_step), "%s", step);
}

/* the tick: a chain still forming past chain_form_timeout_ms is said once, with what held it */
static void chain_stall_check(chain_t *c, int64_t now)
{
    char word[24], member[16];

    if (!c || !c->forming_ms || c->stall_said || !g_conf.chain_form_timeout_ms)
        return;
    if (chain_running(c))
    {
        c->forming_ms = 0;
        return;
    }
    if (now - c->forming_ms < g_conf.chain_form_timeout_ms)
        return;
    chain_word(c, word, sizeof(word));
    if (c->stall_member >= 0)
        snprintf(member, sizeof(member), "%d", c->stall_member);
    else
        snprintf(member, sizeof(member), "%s", PHD_WORD_NONE);
    event(PHD_EVENT_CHAIN_STALLED_FMT, word, member, c->stall_step, c->stall_code);
    c->stall_said = 1;
}

/* ---------------------------------------------------------------- the running history */

/* The history is kept by plugin binary: the first code its pin holds (pins_digest). A plugin with no pin (require_pins off,
 * or never pinned) has none, and nothing is kept of it. src/history.c does nothing when the history is off or unavailable. */
static long long utc_now(void)
{
    return (long long)time(NULL);
}

static void hist_quarantine(const char *uri)
{
    char digest[PHD_SHA256_HEX_LEN + 1];

    if (pins_digest(uri, digest) == 0)
        history_quarantine(uri, digest, utc_now());
}

static void hist_crash(const char *uri, int grouped)
{
    char digest[PHD_SHA256_HEX_LEN + 1];

    if (pins_digest(uri, digest) == 0)
        history_crash(uri, digest, grouped, utc_now());
}

static void hist_restart(const char *uri, int grouped)
{
    char digest[PHD_SHA256_HEX_LEN + 1];

    if (pins_digest(uri, digest) == 0)
        history_restart(uri, digest, grouped, utc_now());
}

/* the xruns the worker's process counted since the last time this was asked, and 0 when it counted none, wrote no count
 * yet or restarted. A process writes its count from the start and nothing while it is 0, so the first count seen is
 * where the daemon begins to look, never xruns of the window it arrives in; a count below the last is a counter that began
 * again, and begins the baseline again */
static long hist_xruns(worker_t *w)
{
    unsigned long long count, rose = 0;

    if (w->xr_pid != w->pid)
    {
        w->xr_pid = w->pid;
        w->xr_known = 0;
    }
    if (w->fb_fd < 0 || !relay_xruns(w->fb_fd, &count))
        return 0;
    if (w->xr_known && count > w->xr_base)
        rose = count - w->xr_base;
    w->xr_known = 1;
    w->xr_base = count;
    return rose > (unsigned long long)LONG_MAX ? LONG_MAX : (long)rose;
}

/* the window [hist_start_ms, at_ms] of a worker, its CPU over it as percent of one core, folded into every member */
static void hist_fold(worker_t *w, int64_t at_ms, double cpu1, long long pss_kb)
{
    double seconds = (double)(at_ms - w->hist_start_ms) / 1000.0, pct = 0;
    int n, grouped = w->ninst >= 2;
    long xruns = hist_xruns(w);

    if (seconds > 0 && cpu1 > w->hist_cpu0)
        pct = (cpu1 - w->hist_cpu0) / seconds * 100.0;
    for (n = 0; n < w->ninst; n++)
    {
        char digest[PHD_SHA256_HEX_LEN + 1];

        if (pins_digest(w->inst[n]->uri, digest) == 0)
            history_window(w->inst[n]->uri, digest, grouped, pct, (double)pss_kb / 1024.0, xruns, utc_now());
    }
}

static void hist_begin(worker_t *w, int64_t now)
{
    w->hist_pid = 0;
    if (proc_cpu_seconds(w->pid, &w->hist_cpu0) != 0)
        return;
    hist_xruns(w);              /* what rose before this window is not its */
    w->hist_pid = w->pid;
    w->hist_start_ms = now;
    w->hist_ninst = w->ninst;
    w->hist_half_ms = 0;
}

/* the idle tick of one worker: a window opens when it is up, takes its mid-window sample, and closes after
 * history_window_s; members that came or went open it again, uncounted */
static void hist_tick(worker_t *w, int64_t now)
{
    int64_t window_ms = (int64_t)g_conf.history_window_s * 1000;
    double cpu;
    long long pss = 0;

    if (g_conf.history_window_s <= 0)
        return;
    if (w->state != W_UP || w->pid <= 0)
    {
        w->hist_pid = 0;
        return;
    }
    if (w->hist_pid != w->pid || w->hist_ninst != w->ninst)
    {
        hist_begin(w, now);
        return;
    }
    if (!w->hist_half_ms && now - w->hist_start_ms >= window_ms / 2)
    {
        if (proc_cpu_seconds(w->pid, &w->hist_half_cpu) != 0)
        {
            w->hist_pid = 0;
            return;
        }
        proc_pss_kb(w->pid, &w->hist_half_pss_kb);
        w->hist_half_ms = now;
    }
    if (now - w->hist_start_ms < window_ms)
        return;
    if (proc_cpu_seconds(w->pid, &cpu) != 0)
    {
        w->hist_pid = 0;
        return;
    }
    proc_pss_kb(w->pid, &pss);
    if (w->hist_half_pss_kb > pss)
        pss = w->hist_half_pss_kb;
    hist_fold(w, now, cpu, pss);
    w->hist_half_pss_kb = 0;
    hist_begin(w, now);
}

/* a worker that died: its window counts if it was up for half of it. The dead process is not yet reaped, so its CPU is
 * still readable; when it is not, the mid-window sample stands for the window */
static void hist_death(worker_t *w, int64_t now)
{
    double cpu;
    long long pss = w->hist_half_pss_kb;

    if (g_conf.history_window_s > 0 && w->hist_pid && w->hist_pid == w->pid)
    {
        int64_t window_ms = (int64_t)g_conf.history_window_s * 1000;

        if (now - w->hist_start_ms >= window_ms / 2 && proc_cpu_seconds(w->pid, &cpu) == 0)
            hist_fold(w, now, cpu, pss);
        else if (w->hist_half_ms)
            hist_fold(w, w->hist_half_ms, w->hist_half_cpu, pss);
    }
    w->hist_pid = 0;
    w->hist_half_ms = 0;
    w->hist_half_pss_kb = 0;
}

static void quarantine(instance_t *i, worker_t *w)
{
    meta_t *m = meta_of(i->id);

    if (!m->quarantined)
    {
        m->quarantined = 1;
        event(PHD_EVENT_INSTANCE_QUARANTINED_FMT, i->id, w->k);
        plans_replan_for(i->id);
        hist_quarantine(i->uri);
    }
    /* the culprit of a chain that was split: the others are gathered again, without it, by the tick */
    if (i->chain && !chain_whole(i->chain))
        i->chain->rejoin = 1;
}

/* the verb a worker answered and then died on, inside the suspect window: out of the ledger, so the respawn does not
 * play it again; what it replaced comes back. Returns the instance that sent it, -1 when there is none */
static int drop_suspect(worker_t *w, int64_t now)
{
    instance_t *s = NULL;
    int n, m;

    for (n = 0; n < w->ninst; n++)
    {
        instance_t *i = w->inst[n];

        if (i->sus_line && g_conf.suspect_window_ms > 0 && now - i->sus_ms <= g_conf.suspect_window_ms &&
            (!s || i->sus_seq > s->sus_seq))
            s = i;
    }
    if (!s)
        return -1;
    for (m = s->ntail - 1; m >= 0; m--)
        if (!strcmp(s->tail[m].line, s->sus_line))
            break;
    if (m >= 0)
    {
        if (s->sus_prev)
        {
            free(s->tail[m].line);
            s->tail[m].line = s->sus_prev;
            s->sus_prev = NULL;
        }
        else
        {
            free(s->tail[m].line);
            free(s->tail[m].key);
            memmove(&s->tail[m], &s->tail[m + 1], (s->ntail - m - 1) * sizeof(entry_t));
            s->ntail--;
        }
    }
    event(PHD_EVENT_VERB_DROPPED_SUSPECT_FMT, s->id, (int)(now - s->sus_ms), s->sus_line);
    return s->id;
}

static void clear_suspects(worker_t *w)
{
    int n;

    for (n = 0; n < w->ninst; n++)
    {
        free(w->inst[n]->sus_line);
        free(w->inst[n]->sus_prev);
        w->inst[n]->sus_line = w->inst[n]->sus_prev = NULL;
    }
}

/* how long a worker whose socket went quiet has to exit on its own (it is crashing, or closing) before it is asked to leave.
 * A different quantity from suspect_window_ms: it only happens to share that default's value, so it is not a copy of it */
#define QUIET_EXIT_MS 500
/* how long a worker already asked to leave is waited for before the loop goes on without it: a worker that closes its JACK
 * client and exits does so in a few milliseconds, and its death is then finished here as it always was */
#define LEAVE_QUICK_MS 50

static void death_finish(worker_t *w, int in_flight);

/* the worker's process is gone, or is about to be. One that is not gone is asked to leave (SIGTERM, so it closes its JACK
 * client) and the death is not finished here: the worker waits in W_BACKOFF with its process in leaving_pid, the tick sends
 * SIGKILL when the grace has passed (proc_term_poll) and finishes the death once the process is gone, so a worker that
 * does not leave never holds the loop (one asked to leave is waited for LEAVE_QUICK_MS, enough for a clean exit) and no other worker is served late because of it. The socket and the pid are let go
 * now, so nothing sends it another command, and no respawn starts before it is reaped, so the new process never shares the
 * old one's JACK client name or ports. A worker that is only dying (its socket went quiet because it crashed or is
 * closing) is given QUIET_EXIT_MS to exit, as it always was: its death is then finished here, with its own status. */
static void on_death(worker_t *w, int in_flight)
{
    int64_t now = proc_now_ms();
    int n, wait_ms;

    /* a plan waiting to gather its group again waits for steady running: this death puts it off */
    for (n = 0; n < w->ninst; n++)
        plans_regroup(w->inst[n]->id, now, 0);
    /* the history: the window it was in, and who was in the worker; before the process is reaped */
    hist_death(w, now);
    wait_ms = w->pid > 0 && proc_leaving(w->pid) ? LEAVE_QUICK_MS : QUIET_EXIT_MS;
    for (n = 0; n < wait_ms / 10 && w->pid > 0 && !proc_dead(w->pid); n++)
        usleep(10000);
    if (w->pid > 0 && !proc_dead(w->pid))
    {
        proc_term(w->pid);
        w->leaving_pid = w->pid;
        w->leave_flight = in_flight;
        w->pid = 0;
        if (w->fd >= 0)
            close(w->fd);
        w->fd = -1;
        w->state = W_BACKOFF;
        return;
    }
    death_finish(w, in_flight);
}

/* the tick of a worker that is leaving: finishes its death once the process is gone */
static void leaving_tick(worker_t *w)
{
    if (proc_dead(w->leaving_pid))
        death_finish(w, w->leave_flight);
}

static void death_finish(worker_t *w, int in_flight)
{
    int status = 0, n, done = 0, grouped = w->ninst >= 2, nmembers = w->ninst, ours;
    char ids[1024], how[32];
    int64_t now = proc_now_ms();
    instance_t **members = NULL, *blamed = NULL;
    pid_t pid = w->leaving_pid > 0 ? w->leaving_pid : w->pid;

    w->leaving_pid = 0;
    if (grouped && (members = malloc(nmembers * sizeof(instance_t *))))
        memcpy(members, w->inst, nmembers * sizeof(instance_t *));
    done = proc_exited(pid, &status);
    if (!done)
    {
        /* gone for proc_dead and not for proc_exited cannot happen; a process that is still there is ended */
        kill(pid, SIGKILL);
        waitpid(pid, &status, 0);
    }
    /* before the pid is forgotten: a worker the daemon asked to leave (and that left on SIGTERM, status 0) is no crash */
    ours = proc_stopped_by_us(pid);
    if (WIFSIGNALED(status))
        snprintf(how, sizeof(how), "signal:%d", WTERMSIG(status));
    else
        snprintf(how, sizeof(how), "exit:%d", WEXITSTATUS(status));
    /* what it wrote before it died goes out before the news of its death */
    relay_remove(w->fb_fd);
    w->fb_fd = -1;
    instances_of(w, ids, sizeof(ids));
    event(PHD_EVENT_WORKER_DIED_FMT, w->k, (int)pid, how, ids[0] ? ids : PHD_WORD_NONE);
    if (w->fd >= 0)
        close(w->fd);
    w->fd = -1;
    w->pid = 0;
    while (w->npend)
        free(w->pend[--w->npend]);
    note_death(w->deaths, &w->ndeaths, now);
    /* a kill from outside, or a stop by the daemon itself, says nothing about the last verb */
    if (in_flight == -1 && !ours &&
        !(WIFSIGNALED(status) && (WTERMSIG(status) == SIGKILL || WTERMSIG(status) == SIGTERM)))
        in_flight = drop_suspect(w, now);
    clear_suspects(w);

    if (in_flight != ATTRIBUTED)
    {
        if (!w->pool)
        {
            if (w->ninst == 1)
            {
                meta_of(w->inst[0]->id)->crashes++;
                hist_crash(w->inst[0]->uri, 0);
                if (w->from_split)
                    quarantine(w->inst[0], w);
            }
        }
        else
        {
            instance_t *culprit = NULL;

            for (n = 0; n < w->ninst; n++)
                if (w->inst[n]->id == in_flight)
                    culprit = w->inst[n];
            if (!culprit && w->ninst == 1)
                culprit = w->inst[0];
            if (culprit)
            {
                meta_of(culprit->id)->crashes++;
                hist_crash(culprit->uri, w->ninst >= 2);
                blamed = culprit;
                quarantine(culprit, w);
                move_to_own(culprit, now, 0);
            }
            else if (w->ninst > 1 && pack_place(w) && recent(w->deaths, &w->ndeaths, now) == 1)
            {
                /* a packed worker that died with no culprit (a kill from outside, no verb in flight) starts again as
                 * the pack it was, the same chains in one process: only an attributed crash moves a member out (the
                 * planner design v2.1 slice (b), crash attribution per worker); schedule respawns it */
                fprintf(stderr, "plugin-hostd: %s w%d died with no culprit: its members %s start again together\n",
                        w->place, w->k, ids);
            }
            else if (w->ninst > 1)
            {
                /* the group is split, and the plan that holds it gathers it again after history_regroup_s of steady
                 * running. A pack is split only when it died again with no culprit inside storm_window_ms: alone, the
                 * next death names its culprit */
                if (pack_place(w))
                    fprintf(stderr, "plugin-hostd: %s w%d died again with no culprit: each of its members %s to a "
                            "worker of its own\n", w->place, w->k, ids);
                for (n = 0; n < w->ninst; n++)
                    plans_regroup(w->inst[n]->id, now, 1);
                while (w->ninst && move_to_own(w->inst[0], now, 1))
                    ;
            }
        }
    }
    /* the members of a group that went down with it and were not the culprit */
    for (n = 0; members && n < nmembers; n++)
        if (members[n] != blamed)
            hist_restart(members[n]->uri, 1);
    free(members);
    if (w->ninst == 0)
    {
        worker_free(w);
        return;
    }
    schedule(w, now);
}

/* ---------------------------------------------------------------- checkpoint and replay */

/* how long a checkpoint that is due waits at most while commands come (sup_tick) */
#define SAVE_WAIT_MAX_MS 1000

/**
 * @brief The state of every instance a worker holds, saved by it into the checkpoint directory.
 *
 * A state_save answers one code for all of them: when it refuses, the instances it did save are those whose files it
 * wrote, and each other one keeps the checkpoint it had and, in its ledger, every setting since.
 *
 * PRE: w is not NULL.
 * POST: a worker that was not up is as it was; one that died has its death handled; else w is up, none of its instances
 *       is dirty, and an instance's ledger holds every state verb its checkpoint on disk does not.
 */
static void checkpoint(worker_t *w)
{
    char msg[PATH_MAX + 16], *reply = NULL;
    int rc, n, code;

    OMXC_PRE(w != NULL);
    if (w->state != W_UP)
        return;
    w->save_ms = 0;
    snprintf(msg, sizeof(msg), STATE_SAVE, g_ckpt);
    rc = proc_rpc(&g_conf, w->pid, w->fd, msg, &reply);
    if (rc != RPC_OK)
    {
        on_death(w, -1);
        return;
    }
    code = resp_code(reply);
    free(reply);
    for (n = 0; n < w->ninst; n++)
    {
        instance_t *i = w->inst[n];
        const int64_t before = i->ckpt_ns;

        /* a refused one too: the ledger holds what changed, and the next change asks again */
        i->dirty = 0;
        i->ckpt_ns = ckpt_written(i->id);
        if (code < 0 && i->ckpt_ns == before)
            fprintf(stderr, "plugin-hostd: w%d did not save instance %d: resp %d, its ledger keeps every setting since its "
                    "last checkpoint\n", w->k, i->id, code);
        else if (i->ckpt_ns)
            tail_drop_state(i);
    }
    OMXC_POST(w->state == W_UP);
}

/* one replayed line: the reply is read and dropped, the death is the caller's; *code is the worker's answer */
/* the line that hands a CLAP worker the layout pin of the instance it is about to add */
static const char *pin_expect_line(int id, const char *layout)
{
    static char line[PHD_SHA256_HEX_LEN + 128];

    snprintf(line, sizeof(line), OMX_VERB_PIN_EXPECT " %d %s", id, layout);
    return line;
}

/**
 * @brief A line the daemon sends a worker of its own, and the code the worker answers; a refusal is written to the log.
 *
 * PRE: w is not NULL and runs, connected; line and code are not NULL.
 * POST: the result is RPC_OK, RPC_DIED or RPC_WAS_DEAD; *code is the worker's code, 0 when it gave none. A death is the
 *       caller's to handle.
 */
static int replay_line_code(worker_t *w, const char *line, int *code)
{
    char *reply = NULL;
    int rc;

    OMXC_PRE(w != NULL && line != NULL && code != NULL);
    rc = proc_rpc(&g_conf, w->pid, w->fd, line, &reply);
    *code = 0;
    if (rc == RPC_OK)
    {
        *code = resp_code(reply);
        if (*code < 0)
            fprintf(stderr, "plugin-hostd: w%d refused '%s': %s\n", w->k, line, reply);
        free(reply);
    }
    OMXC_POST(rc == RPC_OK || *code == 0);
    return rc;
}

static int replay_line(worker_t *w, const char *line)
{
    int code;

    return replay_line_code(w, line, &code);
}

/* a jack port is announced to a new client a moment after it is registered: a connect that is refused is asked again
 * by the tick for a few seconds, and dropped after that (the peer is down, and its own replay makes the connection) */
static void pend_add(worker_t *w, const char *line)
{
    char **grown = realloc(w->pend, (w->npend + 1) * sizeof(char *));
    char *copy = strdup(line);

    if (grown)
        w->pend = grown;
    if (!grown || !copy)
    {
        fprintf(stderr, "plugin-hostd: out of memory, a refused connect is not asked again: %s\n", line);
        free(copy);
        return;
    }
    w->pend[w->npend++] = copy;
    w->pend_until_ms = proc_now_ms() + CONNECT_RETRY_MS;
}

static void pend_retry(worker_t *w, int64_t now)
{
    int n = 0;

    while (n < w->npend && w->state == W_UP)
    {
        int code;

        if (replay_line_code(w, w->pend[n], &code) != RPC_OK)
        {
            on_death(w, -1);
            return;
        }
        if (code >= 0 || now > w->pend_until_ms)
        {
            free(w->pend[n]);
            w->pend[n] = w->pend[--w->npend];
        }
        else
            n++;
    }
}

/* the event of a refusal that says the plugin is not the one that was pinned */
static void pin_changed_event(const char *uri, int code)
{
    if (code == OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP)
        event(PHD_EVENT_PIN_CHANGED_FMT, uri, PHD_PIN_CHANGED_FILES);
    else if (code == OMX_REPLY_HOST_PIN_LAYOUT_MISMATCH_RESP)
        event(PHD_EVENT_PIN_CHANGED_FMT, uri, PHD_PIN_CHANGED_LAYOUT);
}

/* a replayed add refused, by its pin or by the worker: announced with the refusal's own code, written with
 * OMX_REPLY_PLUGIN_HOSTD_REPLAY_RESP and the step that refused it, and the worker does not hold the instance until it is replayed again */
static void replay_refused(worker_t *w, instance_t *i, const char *step, int code)
{
    fprintf(stderr, "plugin-hostd: w%d did not replay instance %d: resp %d, its %s resp %d\n", w->k, i->id, OMX_REPLY_PLUGIN_HOSTD_REPLAY_RESP,
            step, code);
    event(PHD_EVENT_REPLAY_REFUSED_FMT, i->id, code);
    pin_changed_event(i->uri, code);
    i->unreplayed = 1;
    chain_stall_note(i->chain, i->id, step, code);
}

/* the pin of a replayed add, checked again: a binary swapped while its worker was down is refused on respawn.
 * RPC_OK, PIN_REFUSED, or the worker's death. */
static int replay_pin(worker_t *w, instance_t *i)
{
    const char *layout = NULL;
    int code, rc;

    i->unreplayed = 0;
    if (!g_conf.require_pins)
        return RPC_OK;
    code = pins_check(format_at(i->fmt), i->uri, search_of(i->fmt), &layout);
    if (code != SUCCESS)
    {
        replay_refused(w, i, "pin", code);
        return PIN_REFUSED;
    }
    if (format_at(i->fmt)->layout_check && layout)
    {
        rc = replay_line_code(w, pin_expect_line(i->id, layout), &code);
        if (rc != RPC_OK)
            return rc;
        if (code < 0)
        {
            replay_refused(w, i, OMX_VERB_PIN_EXPECT, code);
            return PIN_REFUSED;
        }
    }
    return RPC_OK;
}

/**
 * @brief "chain <chain> <instance> ...": the members of the chain c its worker holds and replayed, in order. The chain goes
 * by the number the worker knows it by (chain_t.wire).
 *
 * PRE: w, c and line are not NULL; size holds at least the verb and the number.
 * POST: how many members the line names, 0 when the worker holds none.
 */
static int chain_line(const worker_t *w, const struct CHAIN_T *c, char *line, size_t size)
{
    size_t used;
    int n, count = 0;

    OMXC_PRE(w != NULL && c != NULL && line != NULL && size > 24);
    OMXC_INVARIANT(c->wire == c->id || c->wire >= MAX_INSTANCE);
    used = snprintf(line, size, OMX_VERB_CHAIN " %d", c->wire);
    for (n = 0; n < w->ninst && used + 12 < size; n++)
        if (!w->inst[n]->unreplayed && w->inst[n]->chain == c)
        {
            used += snprintf(line + used, size - used, " %d", w->inst[n]->id);
            count++;
        }
    OMXC_POST(count >= 0 && count <= w->ninst);
    return count;
}

/**
 * @brief The two lines before the add of a member of a chain with a client of its own (ports=member): the chain's client,
 * said again each time since it costs one line and a worker that holds it already changes nothing, then the instance's
 * place in that chain.
 *
 * PRE: w runs, connected; c has a client.
 * POST: the result is RPC_OK, or the worker's death for the caller to handle; *code is the worker's first refusal, 0 or
 *       more when it took both.
 */
static int member_expect(worker_t *w, const struct CHAIN_T *c, int id, int *code)
{
    char line[RACK_CLIENT_SIZE + 64];
    int rc;

    OMXC_PRE(w != NULL && c != NULL && c->client[0] && code != NULL);
    snprintf(line, sizeof(line), OMX_VERB_CHAIN_PORTS_FMT, c->wire, PHD_RACK_PORTS_MEMBER, c->client);
    rc = replay_line_code(w, line, code);
    if (rc == RPC_OK && *code >= 0)
    {
        snprintf(line, sizeof(line), OMX_VERB_CHAIN_EXPECT " %d %d", id, c->wire);
        rc = replay_line_code(w, line, code);
    }
    OMXC_POST(rc == RPC_OK || *code == 0);
    return rc;
}

/**
 * @brief An instance's add as a replay gives it: its pin checked again, its add, its track_info. Before the add of a member
 * whose chain has a client of its own, the worker is told of both (member_expect).
 *
 * PRE: i is one of w's instances.
 * POST: 1 when the worker holds it; 0 when its pin or the worker refused it; -1 when the worker died on it, its death
 *       handled.
 */
static int replay_add(worker_t *w, instance_t *i)
{
    char add[32];
    int code, member = i->chain && i->chain->client[0] && worker_runs(w, i->chain);

    OMXC_PRE(w != NULL && i != NULL && i->w == w);
    snprintf(add, sizeof(add), "%.*s", verb_len(EFFECT_ADD), EFFECT_ADD);
    switch (replay_pin(w, i))
    {
    case RPC_OK:
        break;
    case PIN_REFUSED:
        return 0;
    default:
        on_death(w, i->id);
        return -1;
    }
    i->unfit = 0;
    if (member)
    {
        if (member_expect(w, i->chain, i->id, &code) != RPC_OK)
        {
            on_death(w, i->id);
            return -1;
        }
        if (code < 0)
        {
            replay_refused(w, i, OMX_VERB_CHAIN_PORTS, code);
            i->unfit = code;
            g_unfit_due = 1;
            return 0;
        }
    }
    if (replay_line_code(w, i->add_line, &code) != RPC_OK)
    {
        on_death(w, i->id);
        return -1;
    }
    if (code < 0)
    {
        replay_refused(w, i, add, code);
        /* the worker holds it as a member no more: it goes on in a worker of its own, by the tick or by its place */
        if (member && code == ERR_INVALID_OPERATION)
        {
            i->unfit = code;
            g_unfit_due = 1;
        }
        return 0;
    }
    /* what the respawned worker loaded must be what replay_pin hashed; one that loaded anything else ran it, and goes */
    if (g_conf.require_pins)
    {
        const format_t *f = format_at(i->fmt);
        char binary[PATH_MAX];
        int have = f->binary && f->binary(i->uri, search_of(i->fmt), binary, sizeof(binary)) == 0;

        code = pins_loaded(i->uri, w->pid, have ? binary : NULL);
        if (code != SUCCESS)
        {
            replay_refused(w, i, "pin", code);
            proc_term(w->pid);
            on_death(w, -1);
            return -1;
        }
    }
    /* before the state: what the plugin does on hearing it is overwritten by the state it saved; mod-host
     * has no track_info, so a worker that does not answer the instance verbs never gets it */
    if (i->track_info && format_at(i->fmt)->native_instance_verbs && replay_line(w, i->track_info) != RPC_OK)
    {
        on_death(w, i->id);
        return -1;
    }
    /* its node's label, so a respawned worker's node is named as the client left it (#35) */
    if (i->node_label && format_at(i->fmt)->native_instance_verbs && replay_line(w, i->node_label) != RPC_OK)
    {
        on_death(w, i->id);
        return -1;
    }
    i->ckpt_ns = ckpt_written(i->id);
    OMXC_POST(i->w == w && !i->unreplayed);
    return 1;
}

/* an instance's verb ledger, after the state: the verb tail, then the latest property_set of each symbol, in the order
 * each was first set (R-111). The properties go last: each was set after the last preset load, which drops the ones
 * before it, so after a preset load the tail still holds (an instance that writes no state); -1 when the worker died */
static int replay_tail(worker_t *w, instance_t *i)
{
    int m;

    for (m = 0; m < i->ntail; m++)
        if (replay_line(w, i->tail[m].line) != RPC_OK)
        {
            on_death(w, i->id);
            return -1;
        }
    for (m = 0; m < i->nprops; m++)
        if (replay_line(w, i->props[m].line) != RPC_OK)
        {
            on_death(w, i->id);
            return -1;
        }
    return 0;
}

/**
 * @brief The instance whose own JACK client the port is on, by the client before the port's colon.
 *
 * PRE: port is not NULL.
 * POST: that instance, or NULL for none. Nothing is changed.
 */
static instance_t *by_client(const char *port);

/**
 * @brief The instance a port belongs to, by the client before the port's colon, and the port as the ledger keeps it: a
 * member of a chain with a client of its own has its ports there, <client>:<member>:<port>, and the ledger keeps
 * <member>:<port>, which stays its name wherever it runs. The chains' clients are asked first, and no instance has the name
 * of one (client_taken).
 *
 * PRE: port and own are not NULL.
 * POST: the instance with *own a part of port, or NULL with *own port itself. Nothing is changed.
 */
static instance_t *port_owner(const char *port, const char **own)
{
    instance_t *owner = (OMXC_PRE(port != NULL && own != NULL), NULL);
    int id;

    *own = port;
    for (id = 0; id < MAX_INSTANCE && !owner; id++)
    {
        const char *client = g_inst[id] && g_inst[id]->chain ? g_inst[id]->chain->client : "";
        size_t n = strlen(client), m;

        if (!n || strncmp(port, client, n) || port[n] != ':')
            continue;
        m = strlen(g_inst[id]->client);
        if (strncmp(port + n + 1, g_inst[id]->client, m) || port[n + 1 + m] != ':')
            continue;
        owner = g_inst[id];
        *own = port + n + 1;
    }
    if (!owner)
        owner = by_client(port);
    OMXC_POST(owner || *own == port);
    return owner;
}

/**
 * @brief A port as the graph names it now: a member's under its chain's client while the chain's worker runs it, under its
 * own client while another does; every other port as it was given.
 *
 * PRE: port and out are not NULL; size > 0.
 * POST: out holds the name, cut at size. Nothing else is changed.
 */
static void port_now(const char *port, char *out, size_t size)
{
    const char *own;
    const instance_t *i = (OMXC_PRE(port != NULL && out != NULL && size > 0), port_owner(port, &own));

    if (i && i->chain && i->chain->client[0] && i->w && worker_runs(i->w, i->chain))
        snprintf(out, size, "%s:%s", i->chain->client, own);
    else
        snprintf(out, size, "%s", own);
    OMXC_POST(strlen(out) < size);
}

/**
 * @brief A connect or disconnect line of two ports, each written as the protocol reads it: in quotes when its name has a
 * space.
 *
 * PRE: verb, port_a, port_b and out are not NULL; size > 0.
 * POST: 0 with the whole line in out, or -1 when it has no room there, out empty.
 */
static int link_line(const char *verb, const char *port_a, const char *port_b, char *out, size_t size)
{
    char a[LINK_LINE_SIZE], b[LINK_LINE_SIZE];
    int n = -1;

    OMXC_PRE(verb != NULL && port_a != NULL && port_b != NULL && out != NULL && size > 0);
    if (words_write(port_a, a, sizeof(a)) < sizeof(a) && words_write(port_b, b, sizeof(b)) < sizeof(b))
        n = verb_is(verb, EFFECT_CONNECT) ? snprintf(out, size, EFFECT_CONNECT, a, b) : snprintf(out, size, EFFECT_DISCONNECT, a, b);
    if (n < 0 || (size_t)n >= size)
    {
        out[0] = '\0';
        n = -1;
    }
    OMXC_POST(n < 0 || strlen(out) == (size_t)n);
    return n < 0 ? -1 : 0;
}

/**
 * @brief A line of the ledger's connections as it is to be sent now, its two ports named by port_now. A name of now that
 * has no room in the line leaves it as it is, and the worker answers it.
 *
 * PRE: line is one link_line wrote, of LINK_LINE_SIZE at most; out is not NULL; size >= LINK_LINE_SIZE.
 * POST: out holds the line whole.
 */
static void conn_now(const char *line, char *out, size_t size)
{
    char copy[LINK_LINE_SIZE], a[LINK_LINE_SIZE], b[LINK_LINE_SIZE], *tok[3];

    OMXC_PRE(line != NULL && strlen(line) < LINK_LINE_SIZE && out != NULL && size >= LINK_LINE_SIZE);
    snprintf(copy, sizeof(copy), "%s", line);
    out[0] = '\0';
    if (words_read(copy, tok, 3) == 3)
    {
        port_now(tok[1], a, sizeof(a));
        port_now(tok[2], b, sizeof(b));
        (void)link_line(tok[0], a, b, out, size);
    }
    if (!out[0])
        snprintf(out, size, "%s", line);
    OMXC_POST(out[0] && strlen(out) < size);
}

/**
 * @brief An instance's connections, last: one the worker cannot make yet is asked again by the tick.
 *
 * PRE: w holds i and runs, connected.
 * POST: 0; or -1 when the worker died on it, its death handled.
 */
static int replay_conns(worker_t *w, instance_t *i)
{
    char line[LINK_LINE_SIZE];
    int m, code;

    OMXC_PRE(w != NULL && i != NULL && i->w == w);
    for (m = 0; m < i->nconns; m++)
    {
        conn_now(i->conns[m], line, sizeof(line));
        monitor_for_link(line);
        if (replay_line_code(w, line, &code) != RPC_OK)
        {
            on_death(w, i->id);
            return -1;
        }
        if (code < 0)
            pend_add(w, line);
    }
    OMXC_POST(i->w == w);
    return 0;
}

/**
 * @brief The order of each chain, to a worker that runs one in one client: the members it holds, one line per chain. A chain
 * with a client of its own (ports=member) is given none, the links between its members are its order. A refusal is kept on
 * its chain, which ends as soon as nothing is being replayed.
 *
 * PRE: w is not NULL and runs, connected.
 * POST: RPC_OK, or the worker's death for the caller to handle.
 */
static int chain_order_send(worker_t *w)
{
    char line[PATH_MAX + 16];
    int rc, code, k;

    OMXC_PRE(w != NULL);
    if (!format_at(w->fmt)->native_chain)
        return RPC_OK;
    for (k = 0; k < w->nchains; k++)
    {
        if (w->chains[k]->client[0] || !chain_line(w, w->chains[k], line, sizeof(line)))
            continue;
        rc = replay_line_code(w, line, &code);
        if (rc != RPC_OK)
            return rc;
        if (code < 0)
            w->chains[k]->refused = code;
        OMXC_POST(code < 0 || !w->chains[k]->client[0]);
    }
    return RPC_OK;
}

/* chain_formed: the order the worker runs the chain c in now, the members of it it holds and replayed */
static void chain_formed_one(worker_t *w, struct CHAIN_T *c)
{
    char ids[1024], word[24];
    size_t used = 0;
    int n;

    ids[0] = '\0';
    for (n = 0; n < w->ninst && used + 8 < sizeof(ids); n++)
        if (!w->inst[n]->unreplayed && w->inst[n]->chain == c)
            used += snprintf(ids + used, sizeof(ids) - used, "%s%d", used ? "," : "", w->inst[n]->id);
    chain_word(c, word, sizeof(word));
    event(PHD_EVENT_CHAIN_FORMED_FMT, word, w->k, used ? ids : PHD_WORD_NONE);
    if (chain_running(c))
        c->forming_ms = 0;
}

/* chain_formed of every chain of the worker that its worker did not refuse */
static void chain_formed(worker_t *w)
{
    int k;

    for (k = 0; k < w->nchains; k++)
        if (!w->chains[k]->refused)
            chain_formed_one(w, w->chains[k]);
}

/**
 * @brief A started worker given its instances again: their adds, the order of its chains, the saved state, then each
 * one's ledger and connections.
 *
 * PRE: w runs, connected (worker_start answered SUCCESS); started is when its start began, by proc_now_ms.
 * POST: w is up and holds every instance its pin did not refuse, each reported restored; or it died, its death handled.
 */
static void replay(worker_t *w, int64_t started)
{
    int n, added, any_ckpt = 0, count = 0;
    char msg[PATH_MAX + 16];

    OMXC_PRE(w != NULL && w->pid > 0 && w->fd >= 0);
    for (n = 0; n < w->ninst; n++)
    {
        added = replay_add(w, w->inst[n]);
        if (added < 0)
            return;
        any_ckpt |= added && w->inst[n]->ckpt_ns != 0;
    }
    /* the order of a chain, to a worker that runs one in one client, before the state: the members it holds */
    if (w->nchains && chain_order_send(w) != RPC_OK)
    {
        on_death(w, -1);
        return;
    }
    if (any_ckpt)
    {
        snprintf(msg, sizeof(msg), STATE_LOAD, g_ckpt);
        if (replay_line(w, msg) != RPC_OK)
        {
            on_death(w, -1);
            return;
        }
    }
    for (n = 0; n < w->ninst; n++)
        if (!w->inst[n]->unreplayed && replay_tail(w, w->inst[n]) < 0)
            return;
    for (n = 0; n < w->ninst; n++)
    {
        if (w->inst[n]->unreplayed)
            continue;
        if (replay_conns(w, w->inst[n]) < 0)
            return;
        count++;
    }
    w->state = W_UP;
    g_up_seq++;
    event(PHD_EVENT_WORKER_RESPAWNED_FMT, w->k, (int)w->pid, count, (int)(proc_now_ms() - started));
    for (n = 0; n < w->ninst; n++)
        if (!w->inst[n]->unreplayed)
            event(PHD_EVENT_INSTANCE_RESTORED_FMT, w->inst[n]->id, w->k);
    if (w->nchains)
        chain_formed(w);
    OMXC_POST(w->state == W_UP);
}

static void respawn(worker_t *w)
{
    int64_t started = proc_now_ms();
    int rc = worker_start(w, w->ninst == 1 ? w->inst[0]->uri : NULL);

    if (rc != SUCCESS)
    {
        int k;

        for (k = 0; k < w->nchains; k++)
            chain_stall_note(w->chains[k], -1, "spawn", rc);
        note_death(w->deaths, &w->ndeaths, started);
        schedule(w, started);
        return;
    }
    replay(w, started);
}

static void to_own(instance_t *i);
/**
 * @brief The instance leaves its chain, which goes on without it, and ends when it was the last.
 *
 * PRE: i is an instance of the table.
 * POST: i is in no chain; one that was in none is as it was. No worker is told.
 */
static void chain_leave(instance_t *i);

/**
 * @brief A member its chain's worker refused at a replay goes on in a worker of its own, out of the chain: with ports of
 * its own the chain needs it for no order, and no plugin is lost. Its links are made again there.
 *
 * PRE: i is an instance of the table with unfit set.
 * POST: i is in no chain and unfit is 0; it runs in a worker of its own, or stays where it is when memory ran out.
 */
static void unfit_own(instance_t *i)
{
    OMXC_PRE(i != NULL && i->unfit != 0);
    fprintf(stderr, "plugin-hostd: the chain's worker refused instance %d as a member (resp %d); it runs own\n", i->id, i->unfit);
    if (rack_member(i->id))
        rack_member(i->id)->refused = i->unfit;
    i->unfit = 0;
    chain_leave(i);
    to_own(i);
    OMXC_INVARIANT(i->ntail <= i->captail && i->nconns <= i->capconns && i->nprops <= i->capprops);
    OMXC_POST(!i->chain && !i->unfit);
}

/**
 * the instances whose worker said abi_clobber (PHD_EVENT_ABI_CLOBBER): each is quarantined, so the history and the plans
 * keep it alone from now on, and one that shares its worker or is in a chain moves to a worker of its own with its state
 * saved; the guard of the worker put its registers back, but not the other members' state. Gathered first, moved after:
 * a move retires and makes workers. A report is acted on only while the instance is still on the worker that wrote it.
 * A worker that is not up is read at the tick that finds it up; one that died has its reports dropped with its socket:
 * the crash path quarantines a member it names, and a plugin that clobbers again in its new worker says so again
 *
 * PRE: none.
 * POST: each report read was looked at once; those there was no room for wait for the next tick.
 */
static void abi_isolate(void)
{
    enum { MAX_REPORTS = 256 };
    int ids[MAX_REPORTS], from[MAX_REPORTS];
    int n, k, total = 0;

    OMXC_PRE(g_nworkers >= 0);
    /* almost every tick no worker reported anything: one lock-free read instead of a lock and a walk of every socket
     * for each worker (plugin-hostd#377) */
    if (!relay_reports_waiting())
        return;
    for (n = 0; n < g_nworkers && total < MAX_REPORTS; n++)
        if (g_workers[n]->state == W_UP && g_workers[n]->fb_fd >= 0)
        {
            const int got = relay_abi_clobbers(g_workers[n]->fb_fd, ids + total, MAX_REPORTS - total);

            for (k = 0; k < got; k++)
                from[total + k] = g_workers[n]->k;
            total += got;
        }
    OMXC_POST(total >= 0 && total <= MAX_REPORTS);
    for (k = 0; k < total; k++)
    {
        instance_t *i = instance_of(ids[k]);
        worker_t *w = i ? i->w : NULL;
        int shared;

        if (!w || w->k != from[k])
            continue;
        shared = w->ninst >= 2 || i->chain != NULL;
        if (meta_of(i->id)->quarantined && !shared)
            continue;
        fprintf(stderr, "plugin-hostd: instance %d returned from its plugin with a callee-saved register changed: %s\n",
                i->id, shared ? "it moves to a worker of its own" : "it stays alone");
        quarantine(i, w);
        if (shared)
            to_own(i);
    }
}

/**
 * a value the plugin moved itself is state the last checkpoint does not hold, and no verb of the controller's said so:
 * each instance the worker reported is dirty from now (from the first move, so a plugin that moves all the time is still
 * checkpointed every checkpoint_ms), and the checkpoint a respawn loads carries the value
 *
 * PRE: none.
 * POST: no worker came or went.
 */
static void moved_dirty(void)
{
    enum { MAX_REPORTS = 256 };
    int ids[MAX_REPORTS];
    int n, k;
    const int64_t now = proc_now_ms();
    const unsigned long freed = g_workers_freed;

    OMXC_PRE(g_nworkers >= 0);
    /* as abi_isolate: the workers are asked only when some report waits */
    if (!relay_reports_waiting())
        return;
    for (n = 0; n < g_nworkers; n++)
        if (g_workers[n]->state == W_UP && g_workers[n]->fb_fd >= 0)
        {
            const int got = relay_param_moves(g_workers[n]->fb_fd, ids, MAX_REPORTS);

            for (k = 0; k < got; k++)
            {
                instance_t *i = instance_of(ids[k]);

                if (!i || i->w != g_workers[n] || i->dirty)
                    continue;
                i->dirty = 1;
                i->changed_ms = now;
            }
        }
    OMXC_POST(g_workers_freed == freed);
}

/** What the first add would have read, read while no one waits: the bundles of the LV2 path, and what each worker's program
 * says of itself.
 * PRE: sup_init was called.
 * POST: read once in the daemon's life; the adds answer as they would without it. */
static void ready_tick(void)
{
    static int done;
    int f;

    OMXC_PRE(g_root[0] != '\0');
    if (done)
        return;
    done = 1;
    proc_lv2_look(g_conf.lv2_path);
    for (f = 0; f < formats_count(); f++)
        (void)chain_capacity(f);
    OMXC_POST(done);
}

void sup_tick(int quiet)
{
    int n;
    int64_t now = proc_now_ms();
    worker_t *list[1024];
    int count = g_nworkers < 1024 ? g_nworkers : 1024, exited;
    const unsigned long freed = g_workers_freed;

    /* no pins and no store here (the owner's ruling of 2026-12-03): they are read when a plugin loads (an add, a plan),
     * on pin_reload and on the sync's notice, never by the idle tick, which reopened the store at every turn */
    proc_term_poll();
    left_poll(0);
    moved_dirty();
    /* one waitid for every child: a worker is asked whether it died only when some child did (#368) */
    exited = proc_any_exited();
    memcpy(list, g_workers, count * sizeof(worker_t *));
    for (n = 0; n < count; n++)
    {
        worker_t *w = list[n];
        int i, found = g_workers_freed == freed;

        /* a worker of the copy is looked for in the table only once some worker was freed since the copy was taken: until
         * then every one is still there, and the walk of the table for each (plugin-hostd#377) is skipped */
        for (i = 0; !found && i < g_nworkers; i++)
            found = g_workers[i] == w;
        if (!found)
            continue;
        if (w->state == W_UP && (exited || w->pid <= 0) && proc_dead(w->pid))
            on_death(w, -1);
        else if (w->leaving_pid > 0)
            leaving_tick(w);
        else if (w->state == W_BACKOFF && now >= w->next_try_ms)
            respawn(w);
        else if (w->state == W_UP && w->npend)
            pend_retry(w, now);
    }
    for (n = 0; n < g_nworkers; n++)
    {
        worker_t *w = g_workers[n];
        const int64_t wait_ms = quiet ? 0 : SAVE_WAIT_MAX_MS;
        int i, due = 0;

        if (w->state != W_UP)
            continue;
        for (i = 0; i < w->ninst; i++)
            due |= w->inst[i]->dirty && now - w->inst[i]->changed_ms >= g_conf.checkpoint_ms + wait_ms;
        /* what a preset or a patch asked for (sup_after_reply) */
        due |= w->save_ms && now - w->save_ms >= wait_ms;
        if (due)
            checkpoint(w);
    }
    abi_isolate();
    if (quiet)
        early_wait();
    if (g_unfit_due)
    {
        g_unfit_due = 0;
        for (n = 0; n < MAX_INSTANCE; n++)
            if (g_inst[n] && g_inst[n]->unfit)
                unfit_own(g_inst[n]);
        OMXC_POST(!g_unfit_due);
    }
    /* a worker gone, an instance added to a pool or removed: the reserved cores lent or taken back within a tick */
    (void)policy_cpus();
    for (n = 0; n < g_nworkers; n++)
        hist_tick(g_workers[n], now);
    history_tick(now / 1000);
    /* a plan is made again at a quarantine of a member and when its regroup timer is due, here and never mid-cycle of a
     * worker: before the chains are gathered, so that a segment the new plan dissolves is not formed first */
    for (n = 0; n < g_plan_top; n++)
        if (g_plan[n] && (g_plan[n]->replan || (g_plan[n]->regroup_ms && now >= g_plan[n]->regroup_ms)))
            plan_again(n);
    for (n = 0; n < g_chain_top; n++)
        if (g_chain[n] && g_chain[n]->rejoin)
        {
            g_chain[n]->rejoin = 0;
            if (!chain_whole(g_chain[n]))
                chain_form(g_chain[n]);
        }
    for (n = 0; n < g_nrsegs; n++)
        if (g_rsegs[n]->rejoin)
        {
            g_rsegs[n]->rejoin = 0;
            if (!chain_whole(g_rsegs[n]))
                chain_form(g_rsegs[n]);
        }
    for (n = 0; n < g_plan_top; n++)
    {
        int k;

        /* chain_form retires and makes workers, not segments: the list holds while it runs */
        for (k = 0; g_plan[n] && k < g_plan[n]->nseg; k++)
            if (g_plan[n]->seg[k]->rejoin)
            {
                g_plan[n]->seg[k]->rejoin = 0;
                if (!chain_whole(g_plan[n]->seg[k]))
                    chain_form(g_plan[n]->seg[k]);
            }
    }
    /* a chain still forming past chain_form_timeout_ms is said once, with what held it */
    for (n = 0; n < g_chain_top; n++)
        chain_stall_check(g_chain[n], now);
    for (n = 0; n < g_nrsegs; n++)
        chain_stall_check(g_rsegs[n], now);
    for (n = 0; n < g_plan_top; n++)
    {
        int k;

        for (k = 0; g_plan[n] && k < g_plan[n]->nseg; k++)
            chain_stall_check(g_plan[n]->seg[k], now);
    }
    /* a worker that refused a chain on a respawn or a rejoin: no one is waiting for a reply, the event says it */
    for (n = 0; n < g_chain_top; n++)
        if (g_chain[n] && g_chain[n]->refused)
            chain_refused(g_chain[n]);
    /* from the end: a refused segment leaves the list by the last one taken into its place, already walked */
    for (n = g_nrsegs - 1; n >= 0; n--)
        if (n < g_nrsegs && g_rsegs[n]->refused)
            chain_refused(g_rsegs[n]);
    for (n = 0; n < g_plan_top; n++)
        if (g_plan[n])
            plan_worker_refused(g_plan[n]);
    observe_tick(now);
    ready_tick();
}

/* ---------------------------------------------------------------- init and finish */

void sup_init(const conf_t *conf)
{
    int f;

    g_conf = *conf;
    mkdir(g_conf.state_root, 0755);
    snprintf(g_root, sizeof(g_root), "%s/plugin-hostd", g_conf.state_root);
    mkdir(g_root, 0755);
    snprintf(g_root, sizeof(g_root), "%s/plugin-hostd/%d", g_conf.state_root, (int)getpid());
    rm_tree(g_root);
    mkdir(g_root, 0755);
    snprintf(g_ckpt, sizeof(g_ckpt), "%s/ckpt", g_root);
    mkdir(g_ckpt, 0755);
    for (f = 0; f < FORMATS_MAX; f++)
    {
        snprintf(g_policy[f], sizeof(g_policy[f]), PHD_PLACE_OWN);
        proc_env_clear(&g_env[f]);
    }
    /* a worker program that is not installed is said once, at the start: its row answers its adds no-backend, and the
     * daemon and every other row run as they would with it (mod-host above all, which only an lv2_worker that names it
     * or a benchmark asks for) */
    for (f = 0; f < formats_count(); f++)
        if (!proc_have_binary(bin_of(f)))
            fprintf(stderr, "plugin-hostd: %s is not installed: the %s row answers its adds %d (%s)\n", bin_of(f),
                    format_at(f)->name, OMX_REPLY_PLUGIN_HOSTD_NO_BACKEND_RESP, OMX_REPLY_PLUGIN_HOSTD_NO_BACKEND);
}

const char *sup_root(void)
{
    return g_root;
}

/**
 * @brief Every process of the daemon ends, the one in wait too, and its directory goes. The daemon's own JACK clients are
 * still open, and read what the server says of each worker's end (src/main.c closes them last).
 *
 * PRE: the daemon is to end: no verb is served after it.
 * POST: every process was stopped, within one PROC_TERM_GRACE_MS for all of them, and none is in wait.
 */
void sup_finish(void)
{
    int n;

    OMXC_PRE(g_nworkers >= 0);
    /* all are asked before one is waited for: their grace runs together, so the end takes one of it and not one each */
    proc_term(g_early.w.pid);
    for (n = g_nworkers - 1; n >= 0; n--)
    {
        proc_term(g_workers[n]->pid);
        proc_term(g_workers[n]->leaving_pid);
    }
    early_drop();
    for (n = g_nworkers - 1; n >= 0; n--)
    {
        proc_stop(g_workers[n]->pid);
        proc_stop(g_workers[n]->leaving_pid);
    }
    left_poll(1);
    rm_tree(g_root);
    pins_finish();
    OMXC_POST(g_early.w.pid <= 0);
}

int sup_worker_count(void)
{
    return g_nworkers;
}

/* ---------------------------------------------------------------- verbs */

static instance_t *by_client(const char *port)
{
    const char *colon = (OMXC_PRE(port != NULL), strchr(port, ':'));
    size_t n = colon ? (size_t)(colon - port) : 0;
    instance_t *found = NULL;
    int id;

    for (id = 0; n && id < MAX_INSTANCE && !found; id++)
        if (g_inst[id] && strlen(g_inst[id]->client) == n && !strncmp(g_inst[id]->client, port, n))
            found = g_inst[id];
    OMXC_POST(!found || !strncmp(found->client, port, n));
    return found;
}

static worker_t *pool_worker(int fmt, const char *name, int *full, int *unavailable)
{
    int n, max = g_conf.pool_max;
    char base[48];

    for (n = 0; n < g_npools; n++)
        if (!strcmp(g_pools[n].name, name))
            max = g_pools[n].max;
    snprintf(base, sizeof(base), PHD_PLACE_POOL_PREFIX "%s", name);
    *full = *unavailable = 0;
    for (n = 0; n < g_nworkers; n++)
    {
        worker_t *w = g_workers[n];
        size_t len = strlen(base);

        if (w->fmt != fmt || !w->pool || strncmp(w->place, base, len) != 0 || (w->place[len] && w->place[len] != '#'))
            continue;
        if (w->state == W_GIVEN_UP)
        {
            *unavailable = OMX_REPLY_PLUGIN_HOSTD_GAVE_UP_RESP;
            continue;
        }
        if (w->state != W_UP)
        {
            *unavailable = OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP;
            continue;
        }
        if (w->ninst < max)
            return w;
        *full = 1;
    }
    return NULL;
}

static int pool_siblings(int fmt, const char *name)
{
    int n, count = 0;
    char base[48];
    size_t len;

    snprintf(base, sizeof(base), PHD_PLACE_POOL_PREFIX "%s", name);
    len = strlen(base);
    for (n = 0; n < g_nworkers; n++)
        if (g_workers[n]->fmt == fmt && g_workers[n]->pool && !strncmp(g_workers[n]->place, base, len) &&
            (g_workers[n]->place[len] == '\0' || g_workers[n]->place[len] == '#'))
            count++;
    return count;
}

/* the layout a worker found after init, recorded in the pin that has none yet. A worker that does not know the verb, or
 * a reply that is not a layout, leaves the pin as it is: its files are still checked on every add */
static void learn_layout(worker_t *w, int id, const char *uri)
{
    char line[64], *reply = NULL, *save = NULL, *word;
    int rc;

    snprintf(line, sizeof(line), OMX_VERB_PIN_LAYOUT " %d", id);
    rc = proc_rpc(&g_conf, w->pid, w->fd, line, &reply);
    if (rc == RPC_OK && resp_code(reply) >= 0)
    {
        strtok_r(reply, " \t\r\n", &save);
        strtok_r(NULL, " \t\r\n", &save);
        word = strtok_r(NULL, " \t\r\n", &save);
        if (word)
            pins_set_layout(uri, word);
    }
    free(reply);
}

static char *add(const char *uri, int id, const char *placement, const char *client, int row, int pack);
static char *add_in(const char *uri, int id, const char *placement, const char *client, int row, int pack, chain_t *seg);
static const planner_history_t *plan_history(const char *uri, int quarantined, planner_history_t *h);
static const char *plan_class(int fmt);
static double members_figure(instance_t *const *list, int n, const planner_member_t *add);
static double plan_deadline(void);
static double plan_cost(const char *uri);
/* the qualification store while one plan, one placement or one estimate reads its figures (qualcost_store, which keeps it
 * open between them): the one place the daemon reads what a plugin costs. NULL outside a read, and when the store cannot be
 * opened, which is no figure for any plugin. */
static pqdb *g_qual;
/* the code a chain's worker refused the last add's member with, as a member of the chain (0: no refusal of the kind);
 * set by add() and read by sup_add_placed, which then runs the plugin own (omx-clap#299) */
static int g_chain_refusal;
static int chain_order_send(worker_t *w);
static void chain_formed(worker_t *w);
static void chain_free(chain_t *c);

/* the chain an add names, chain:<number> (#348): its number, -2 when the placement names a chain that is no number, -1
 * when it names none */
static int add_chain_id(const char *placement)
{
    const char *p;
    char *end;
    long v;

    if (!placement || strncmp(placement, PHD_PLACE_CHAIN_PREFIX, strlen(PHD_PLACE_CHAIN_PREFIX)))
        return -1;
    p = placement + strlen(PHD_PLACE_CHAIN_PREFIX);
    if (!*p || !isdigit((unsigned char)*p))
        return -2;
    v = strtol(p, &end, 10);
    return *end || v >= MAX_INSTANCE ? -2 : (int)v;
}

/* the adapter of a worker refused the add of `uri`, for the reason `why`: say so on the feedback port, and the add answers
 * OMX_REPLY_PLUGIN_HOSTD_LV2_ADAPTER_REFUSED_RESP. The plugin is never handed to another host: what our host cannot run is
 * a defect to fix, and which program runs a plugin is the user's choice (lv2_worker, lv2_worker_set), never the daemon's */
/** The event of an adapter's refusal: the code, the lv2_worker, then what the refusal names after the code (the features
 * it is missing), the rest of the worker's reply whole; a refusal that names nothing more is the three words alone.
 * PRE: uri and why are not NULL. POST: the reply of the add, malloc'd: our code, then the adapter's own words; NULL only
 * when memory runs out. */
static char *adapter_refused(const char *uri, const char *why)
{
    size_t code;
    const char *named;
    char *reply;

    OMXC_PRE(uri != NULL && why != NULL);
    code = strcspn(why, " \t");
    named = why + code + strspn(why + code, " \t");

    if (*named)
    {
        char word[PHD_LINE_MAX];

        snprintf(word, sizeof(word), "%.*s", (int)code, why);
        event(PHD_EVENT_LV2_ADAPTER_REFUSED_NAMING_FMT, uri, word, PHD_LV2_WORKER_CLAP_HOST, named);
    }
    else
        event(PHD_EVENT_LV2_ADAPTER_REFUSED_FMT, uri, why, PHD_LV2_WORKER_CLAP_HOST);
    reply = sup_resp_why(OMX_REPLY_PLUGIN_HOSTD_LV2_ADAPTER_REFUSED_RESP, why);
    OMXC_POST(!reply || resp_code(reply) == OMX_REPLY_PLUGIN_HOSTD_LV2_ADAPTER_REFUSED_RESP);
    return reply;
}

/**
 * @brief The member an add put in a chain's worker joins the chain, at its end, and the worker is told the order. A worker
 * that refuses the order (a member not as wide as the head's output) has the member taken out again and the order without
 * it sent again; the add is then refused.
 *
 * PRE: w holds the instance i, which is in no chain; the chain is seg, or the one of the number chain_id, which may be
 *      none yet.
 * POST: 0, or -1 when the member was refused: then its number is free again, and i is gone.
 */
static int add_to_chain(int chain_id, chain_t *seg, worker_t *w, instance_t *i)
{
    chain_t *c = (OMXC_PRE(w != NULL && i != NULL && !i->chain && (seg || (chain_id >= 0 && chain_id < MAX_INSTANCE))),
                  seg ? seg : g_chain[chain_id]);
    const int id = i->id;
    int *ids, rc;
    char line[64], *gone = NULL;

    if (!c)
    {
        c = calloc(1, sizeof(chain_t));
        if (!c)
            goto out_of_memory;
        c->id = c->wire = chain_id;
        chain_slot(chain_id, c);
        g_nchains++;
    }
    ids = realloc(c->ids, (c->n + 1) * sizeof(int));
    if (!ids)
        goto out_of_memory;
    c->ids = ids;
    c->ids[c->n++] = i->id;
    i->chain = c;
    if (worker_take_chain(w, c) != 0)
    {
        c->n--;
        i->chain = NULL;
        goto out_of_memory;
    }
    c->w = w;
    c->refused = 0;
    rc = chain_order_send(w);
    if (rc != RPC_OK)
    {
        on_death(w, -1);
        return 0;
    }
    if (!c->refused)
    {
        chain_formed_one(w, c);
        return 0;
    }
    /* refused: out of the worker and out of the chain, and the order as it was before it */
    g_chain_refusal = c->refused;
    c->refused = 0;
    c->n--;
    i->chain = NULL;
    snprintf(line, sizeof(line), EFFECT_REMOVE, i->id);
    if (proc_rpc(&g_conf, w->pid, w->fd, line, &gone) != RPC_OK)
    {
        free(gone);
        on_death(w, -1);
        return -1;
    }
    free(gone);
    worker_detach(w, i);
    g_inst[i->id] = NULL;
    instance_free(i);
    if (c->n)
    {
        if (chain_order_send(w) != RPC_OK)
            on_death(w, -1);
        else if (c->refused)
            chain_refused(c);   /* the order it took before is refused now too: the chain ends as a refused one does */
    }
    else
    {
        /* nothing joined it: the chain is forgotten, out of its worker's chains and a rack's segment out of its list */
        worker_drop_chain(w, c);
        chain_free(c);
        if (w->ninst == 0)
            worker_retire(w);
    }
    OMXC_POST(g_inst[id] == NULL);
    return -1;
out_of_memory:
    /* no memory to keep the chain's books: the member runs in the worker as a pool's member, outside any chain */
    fprintf(stderr, "plugin-hostd: out of memory, instance %d is in chain %d's worker outside its order\n", i->id, chain_id);
    return 0;
}

/** @brief the add as a worker is given it
 *
 * PRE: line holds size bytes, size > 0; client is NULL for a plugin the worker names itself.
 * POST: line holds the add, cut at size; client is one word of it, in quotes when it holds a space, so the worker's
 *       JACK client has the whole name.
 */
static void add_line_of(const format_t *format, const char *fwd, int id, const char *client, char *line, size_t size)
{
    char word[2 * (PATH_MAX + 512) + 3];    /* every character escaped, the quotes and the NUL */
    char named[512];

    OMXC_PRE(line != NULL && size > 0);
    if (format->worker_word)
        format->worker_word(fwd, word, sizeof(word));
    else
        snprintf(word, sizeof(word), "%s", fwd);
    if (client && words_write(client, named, sizeof(named)) >= sizeof(named))
        snprintf(named, sizeof(named), "%s", client);    /* longer than any name of a JACK client: cut, as JACK cuts it */
    snprintf(line, size, "%.*s %s%s %d%s%s", verb_len(EFFECT_ADD), EFFECT_ADD, format->worker_prefix ? format->worker_prefix : "",
             word, id, client ? " " : "", client ? named : "");
    OMXC_POST(*line != '\0');
}

/* a plugin with no verdict that the operator has not accepted (R-112) */
static int unqualified(const char *uri)
{
    const char *verdict = pins_verdict(uri);

    return (!verdict || !*verdict) && !pins_accepted(uri);
}

/** a plugin with no verdict whose check may still say one, or that crashed its check: its insert is held (R-112).
 * PRE: uri is not NULL.
 * POST: 0 or 1; 0 for a plugin with a verdict, and for one the operator accepted. */
static int waits_for_check(const char *uri)
{
    int waits;

    OMXC_PRE(uri != NULL);
    waits = unqualified(uri) && !qualify_unanswered(uri);
    OMXC_POST(waits == 0 || waits == 1);
    return waits;
}

/** the request is on disk: the service that watches the spool may read it, so it is told now and not before.
 * PRE: arg is the plugin's name, this function's to free. POST: a request nobody waits for any more is not left asked. */
static void qualify_on_disk(void *arg, int err)
{
    char *uri = arg;
    int asked;

    OMXC_PRE(uri != NULL);
    asked = qualify_asked(uri);
    /* a verdict landed while the request was on its way: the file that arrived late is taken away, and nothing is said */
    if (!asked)
        qualify_answered(uri);
    /* the event says that an insert waits; one that plays by an older record does not */
    else if (err == 0 && unqualified(uri))
        event(PHD_EVENT_QUALIFY_REQUESTED_FMT, uri);
    OMXC_POST(asked == qualify_asked(uri));
    free(uri);
}

/** The quick check of a plugin's files as installed asked for, once however often. PRE: fwd is not NULL and has a pin.
 * POST: 0, or -1 when no request could be written; a request made now is one asked for until its check answers. */
static int qualify_ask(const char *fwd)
{
    char *uri;
    int made;

    OMXC_PRE(fwd != NULL && pins_known(fwd));
    uri = strdup(fwd);
    made = uri ? qualify_request(fwd, qualify_on_disk, uri) : -1;
    if (made <= 0)
        free(uri);
    OMXC_POST(made <= 0 || qualify_asked(fwd));
    return made < 0 ? -1 : 0;
}

/** the insert of a plugin with no verdict: the instance is made and no worker holds it, so it passes dry as a killed
 * insert does and its code is loaded by no worker the console listens to; one request for its quick check is in the
 * spool and said once. It goes live by itself: where its verdict places it, alone when its check ended with none or the wait
 * for it is over, or when the operator accepts. Only a check the plugin crashed keeps it held.
 * PRE: uri and fwd are not NULL, and id is a free instance number.
 * POST: the reply, the caller's to free: id, and then g_inst[id] is the held instance and stderr says that no worker
 * runs it; or ERR_MEMORY_ALLOCATION, and then g_inst[id] is as it was. */
static char *add_bypassed(const char *uri, const char *fwd, int fmt, int id, const char *placement, const char *client)
{
    const format_t *format = format_at(fmt);
    instance_t *i = calloc(1, sizeof(instance_t));
    char line[PATH_MAX + 640], name[32];

    OMXC_PRE(uri != NULL && fwd != NULL && id >= 0 && id < MAX_INSTANCE && g_inst[id] == NULL);
    if (!i)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    add_line_of(format, fwd, id, client, line, sizeof(line));
    snprintf(name, sizeof(name), "effect_%d", id);
    i->id = id;
    i->fmt = fmt;
    i->bypassed = 1;
    i->uri = strdup(fwd);
    i->add_line = strdup(line);
    i->client = strdup(client ? client : name);
    i->byp_uri = strdup(uri);
    i->byp_place = strdup(placement ? placement : PHD_PLACE_DEFAULT);
    i->byp_client = client ? strdup(client) : NULL;
    if (!i->uri || !i->add_line || !i->client || !i->byp_uri || !i->byp_place || (client && !i->byp_client))
    {
        instance_free(i);
        return sup_resp(ERR_MEMORY_ALLOCATION);
    }
    g_inst[id] = i;
    /* the add answers and nothing plays: said here, or it looks like a worker that failed without a word */
    fprintf(stderr, "plugin-hostd: %s: no verdict: no worker runs instance %d until its check ends or pin_accept\n", fwd, id);
    if (qualify_hold(fwd) != 0)
        fprintf(stderr, "plugin-hostd: %s: no memory to end its wait; it stays bypassed until its verdict or pin_accept\n", fwd);
    if (qualify_ask(fwd) != 0)
        fprintf(stderr, "plugin-hostd: %s: no qualify request could be written; its check may not come\n", fwd);
    OMXC_POST(g_inst[id] == i && i->bypassed);
    return sup_resp(id);
}

static int g_promoting;

/** a try to make a held insert live was refused: said once for each code, and kept, so that the insert is tried again.
 * PRE: i is held and code is a refusal's, negative.
 * POST: the code is the insert's. */
static void held_refused_say(instance_t *i, int code)
{
    OMXC_PRE(i != NULL && i->bypassed && code < 0);
    if (i->byp_refusal != code)
        fprintf(stderr, "plugin-hostd: instance %d (%s): its add was refused (resp %d); it stays bypassed\n", i->id, i->uri, code);
    i->byp_refusal = code;
    OMXC_POST(i->byp_refusal < 0);
}

/** whether a held insert was refused by something that may be over by now: not by its verdict, which only new pins change.
 * PRE: uri is the plugin's, as an instance holds it, or NULL for any.
 * POST: 0 or 1. */
static int held_refused(const char *uri)
{
    int id, found = 0;

    OMXC_PRE(uri == NULL || *uri != '\0');
    for (id = 0; id < MAX_INSTANCE && !found; id++)
        found = g_inst[id] && g_inst[id]->bypassed && g_inst[id]->byp_refusal && (!uri || !strcmp(g_inst[id]->uri, uri)) &&
                !pins_refuses(g_inst[id]->uri);
    OMXC_POST(found == 0 || found == 1);
    return found;
}

/** the bypassed instances against the pins as they are now: one whose pin holds a verdict, or whom the operator accepted,
 * has its request answered and, when its pin admits it, is added as it was asked: the insert stops passing dry. One that
 * plays by the record of another version has its request answered too, once its own files have a verdict. A refusal
 * leaves it bypassed and listed, said on stderr with its code; nothing here cuts a live instance.
 * PRE: accepted is the uri of the plugin a pin_accept names, as an instance holds it (format_of_uri's), or NULL.
 * POST: SUCCESS, or the code of the first refused add of an instance of `accepted`, negative; the refusal of another
 * plugin's instance is never the result. */
static int bypassed_promote(const char *accepted)
{
    int id, code, refused = SUCCESS;

    OMXC_PRE(accepted == NULL || *accepted != '\0');
    if (g_promoting || !g_conf.require_pins)
        return SUCCESS;
    g_promoting = 1;
    for (id = 0; id < MAX_INSTANCE; id++)
    {
        instance_t *i = g_inst[id];
        const char *layout = NULL;
        char *reply;

        if (!i)
            continue;
        /* the store's record of its files as they are now: the verdict the check it asked for may have written */
        if (i->bypassed)
            pins_resolve(format_at(i->fmt), i->uri, search_of(i->fmt));
        if (!unqualified(i->uri) && !pins_other_version(i->uri) && (i->bypassed || qualify_asked(i->uri)))
            qualify_answered(i->uri);
        if (!i->bypassed || waits_for_check(i->uri))
            continue;
        if ((code = pins_check(format_at(i->fmt), i->uri, search_of(i->fmt), &layout)) != SUCCESS)
        {
            held_refused_say(i, code);
            continue;
        }
        g_inst[id] = NULL;
        reply = add(i->byp_uri, id, i->byp_place, i->byp_client, i->fmt, 0);
        if (g_inst[id] && !g_inst[id]->bypassed)
        {
            instance_free(i);
            free(reply);
            continue;
        }
        /* the add was refused after all: it stays as it was, and whoever accepted the plugin is told the code */
        g_inst[id] = i;
        code = reply ? resp_code(reply) : ERR_MEMORY_ALLOCATION;
        if (code < 0)
            held_refused_say(i, code);
        if (refused == SUCCESS && code < 0 && accepted && !strcmp(i->uri, accepted))
            refused = code;
        free(reply);
    }
    g_promoting = 0;
    OMXC_POST(refused == SUCCESS || (refused < 0 && accepted != NULL));
    return refused;
}

/** An add with a placement word; supervisor.h says more. The plugin's pin, its check and its descriptor each ask for the
 * digest of its files: they are hashed once (pins_hold).
 * PRE: uri is not NULL.
 * POST: the add's reply; none of its digests is kept. Where the plugin plays now, a held insert of it that was refused
 * before was tried again. */
char *sup_add(const char *uri, int id, const char *placement, const char *client)
{
    char *reply;

    OMXC_PRE(uri != NULL);
    pins_hold();
    reply = add(uri, id, placement, client, -1, 0);
    pins_release();
    if (reply && resp_code(reply) >= 0 && g_inst[id] && g_inst[id]->w && held_refused(g_inst[id]->uri))
        (void)bypassed_promote(NULL);
    OMXC_POST(!reply || *reply);
    return reply;
}

/* whether a plugin may share no worker with another chain: its crash history on this host class, or a quarantine of an
 * instance of it (the blast radius, the planner design v2.1 section 1); 1 for such a plugin, else 0 */
static int pack_alone_uri(const char *uri)
{
    planner_history_t h;
    int id;

    if (plan_history(uri, 0, &h) && h.crashed)
        return 1;
    for (id = 0; id < MAX_INSTANCE; id++)
        if (g_inst[id] && meta_of(id)->quarantined && !strcmp(g_inst[id]->uri, uri))
            return 1;
    return 0;
}

/**
 * @brief Whether a plugin's pin keeps it out of every worker that runs another chain: its verdict is isolated, for
 * real-time faults only or for more (docs/planner.md, 2.2 rule 2). One that shares with its own chain at most.
 *
 * PRE: uri is not NULL.
 * POST: 0 or 1; 0 while require_pins is off, when no pin is read. Nothing is changed.
 */
static int pin_isolated(const char *uri)
{
    const char *verdict;
    int isolated;

    OMXC_PRE(uri != NULL);
    verdict = g_conf.require_pins ? pins_verdict(uri) : NULL;
    isolated = verdict && !strcmp(verdict, PHD_PIN_VERDICT_ISOLATED);
    OMXC_POST(!isolated || g_conf.require_pins);
    return isolated;
}

/**
 * @brief Whether an isolated plugin runs in the worker of its own chain: its verdict is for real-time faults only, as the
 * qualification store says it, and it has not crashed here (docs/planner.md, 2.2 rule 2b). One that crashed runs alone.
 *
 * PRE: uri is not NULL.
 * POST: 0 or 1; 1 only for a plugin pin_isolated says 1 for. Nothing is changed.
 */
static int pin_own_chain(const char *uri)
{
    int own;

    OMXC_PRE(uri != NULL);
    own = g_conf.require_pins && pins_own_chain(uri) && !pack_alone_uri(uri);
    OMXC_POST(!own || pin_isolated(uri));
    return own;
}

/**
 * @brief Whether a plugin that joined the worker now would run beside the chain of others with a pin that forbids it.
 *
 * PRE: w and uri are not NULL.
 * POST: 0 or 1; 0 for a worker of one chain or none. Nothing is changed.
 */
static int beside_other_chains(const worker_t *w, const char *uri)
{
    int beside;

    OMXC_PRE(w != NULL && uri != NULL);
    beside = w->nchains > 1 && pin_isolated(uri);
    OMXC_POST(!beside || w->nchains > 1);
    return beside;
}

/**
 * @brief The client a worker stands for in planner_pack_admits: its class, crashed when any plugin it runs may share with no
 * one, isolated when the pin of one keeps every other chain out, and the type set of its first chain's head.
 *
 * PRE: w and c are not NULL; the store is open (g_qual), or there is none.
 * POST: *c is written whole, its cost the figure of the worker's members (planner_figure, docs/planner.md 7(e)), unknown
 *       for a worker with none or when memory runs out. Nothing else is changed.
 */
static void pack_client_of(const worker_t *w, planner_client_t *c)
{
    int n;

    OMXC_PRE(w != NULL && c != NULL);
    memset(c, 0, sizeof(*c));
    c->id = w->k;
    c->klass = plan_class(w->fmt);
    c->types = w->ninst ? w->inst[0]->uri : NULL;
    for (n = 0; n < w->ninst; n++)
    {
        c->crashed |= pack_alone_uri(w->inst[n]->uri) || meta_of(w->inst[n]->id)->quarantined;
        c->isolated |= pin_isolated(w->inst[n]->uri);
    }
    c->cost = members_figure(w->inst, w->ninst, NULL);
    OMXC_POST(c->klass != NULL);
}

/**
 * @brief Whether the worker runs a chain it knows by the number wire (chain_t.wire): its chain lines name a chain by that
 * number alone, so no two chains of one worker have the same.
 *
 * PRE: w is not NULL.
 * POST: 0 or 1; 0 for a worker with no chain. Nothing is changed.
 */
static int worker_runs_wire(const worker_t *w, int wire)
{
    int n, runs = 0;

    OMXC_PRE(w != NULL);
    for (n = 0; n < w->nchains && !runs; n++)
        runs = w->chains[n]->wire == wire;
    OMXC_POST(!runs || w->nchains > 0);
    return runs;
}

/**
 * The packed worker a new chain headed by the plugin uri of the row fmt joins, which that worker is to know by the number
 * wire (chain_t.wire): first one whose chains have the same head plugin (homogeneous workers), else the first that admits
 * it, never one that knows a chain by that number already (worker_runs_wire). Another chain of the same rack is no
 * reason to stay out: each is a client of its own there.
 *
 * PRE: fmt is a row (format_at(fmt) is not NULL); uri is not NULL; wire >= 0.
 * POST: NULL for none (and then a new one is started), else an up or starting worker w of a packed place with
 *       chain_rows_together(w->fmt, fmt) that knows no chain by the number wire; nothing is changed.
 */
static worker_t *pack_worker(int fmt, const char *uri, int wire)
{
    /* the worker's cap is the deadline (docs/planner.md 7(e)): the figures of its members and the new chain's head,
     * added, stay within it */
    planner_pack_settings_t s = { PHD_WORKER_CHAINS_CEILING, plan_deadline() };
    planner_client_t x, f;
    worker_t *found = NULL;
    int n, pass, had = g_qual != NULL;

    assert(format_at(fmt) != NULL && uri != NULL && wire >= 0);
    if (!had)
        g_qual = qualcost_store();
    memset(&x, 0, sizeof(x));
    x.id = -1;
    x.klass = plan_class(fmt);
    /* the new chain holds its head alone so far: the head's own figure, its 95th percentile, is the chain's */
    x.cost = plan_cost(uri);
    x.types = uri;
    x.crashed = pack_alone_uri(uri);
    x.isolated = pin_isolated(uri);
    for (pass = 0; pass < 2 && !found; pass++)
        for (n = 0; n < g_nworkers && !found; n++)
        {
            worker_t *w = g_workers[n];

            if (!chain_rows_together(w->fmt, fmt) || !pack_place(w) || worker_runs_wire(w, wire) ||
                (w->state != W_UP && w->state != W_STARTING))
                continue;
            pack_client_of(w, &f);
            if (!planner_pack_admits(&s, &f, w->nchains, f.cost > 0 ? f.cost : 0, &x))
                continue;
            if (pass == 0 && !(f.types && !strcmp(f.types, uri)))
                continue;
            assert(chain_rows_together(w->fmt, fmt) && !worker_runs_wire(w, wire) &&
                   (w->state == W_UP || w->state == W_STARTING));
            found = w;
        }
    if (!had)
        g_qual = NULL;
    return found;
}

/**
 * @brief The worker that runs another segment of the rack c is a segment of (ports=member) and can run c too, headed by the
 * plugin uri of the row fmt: one process for the rack, so a cut of it costs a client and no worker.
 *
 * PRE: c and uri are not NULL; c has a client; fmt is a row.
 * POST: NULL for none, else a worker that is up, runs a segment of that rack and may run c beside what it holds: no plugin
 *       of either whose pin or crashes keep it alone, and the thread pool uri needs. Nothing is changed.
 */
static worker_t *rack_worker(const chain_t *c, int fmt, const char *uri)
{
    worker_t *found = NULL;
    int n, k;

    OMXC_PRE(c != NULL && c->client[0] && uri != NULL && format_at(fmt) != NULL);
    if (pin_isolated(uri) || pack_alone_uri(uri))
        return NULL;
    for (n = 0; n < g_nworkers && !found; n++)
    {
        worker_t *w = g_workers[n];
        int ours = 0, apart = 0;

        if (w->state != W_UP || w->nchains >= PHD_WORKER_CHAINS_CEILING || !chain_rows_together(w->fmt, fmt) ||
            worker_runs_wire(w, c->wire) || worker_wants_pool(w, uri) != w->thread_pool)
            continue;
        for (k = 0; k < w->nchains; k++)
            ours |= w->chains[k]->client[0] && w->chains[k]->id == c->id;
        for (k = 0; k < w->ninst && ours; k++)
            apart |= pin_isolated(w->inst[k]->uri) || pack_alone_uri(w->inst[k]->uri);
        if (ours && !apart)
            found = w;
    }
    OMXC_POST(!found || (found->state == W_UP && !worker_runs(found, c)));
    return found;
}

/* the add on the row `row`, or on the row the uri is routed to when it is -1 */
static char *add(const char *uri, int id, const char *placement, const char *client, int row, int pack)
{
    return add_in(uri, id, placement, client, row, pack, NULL);
}

/**
 * @brief add_in's work; what it started ahead and did not take is add_in's to stop.
 *
 * PRE: uri is not NULL; row is a format's row, or below 0 for the uri's own; no process is started ahead.
 * POST: the reply of the add, malloc'd, never NULL.
 */
static char *add_checked(const char *uri, int id, const char *placement, const char *client, int row, int pack, chain_t *seg)
{
    const char *fwd;
    int fmt;
    const format_t *format;
    char place[48], line[PATH_MAX + 640], *reply = NULL;
    const char *layout = NULL;
    worker_t *w = NULL;
    meta_t *m;
    int64_t now = proc_now_ms();
    int rc, is_new = 0, full, unavailable, code = ERR_HOST_INSTANTIATION, expected = 0;
    instance_t *i;
    int chain_id = add_chain_id(placement);
    chain_t *c = seg ? seg : chain_id >= 0 ? g_chain[chain_id] : NULL;

    assert(uri != NULL && (row < 0 || format_at(row) != NULL));
    fmt = format_of_uri(uri, &fwd);
    g_chain_refusal = 0;
    /* the format may hand the uri to another row: which worker runs an LV2 plugin is a setting, not the uri's */
    fmt = row >= 0 ? row : format_route(&g_conf, fmt, fwd);
    format = format_at(fmt);
    if (id < 0 || id >= MAX_INSTANCE)
        return sup_resp(ERR_INSTANCE_INVALID);
    if (g_inst[id])
        return sup_resp(ERR_INSTANCE_ALREADY_EXISTS);
    snprintf(place, sizeof(place), "effect_%d", id);
    if (client_taken(client ? client : place))
        return sup_resp(ERR_INVALID_OPERATION);
    /* a plugin upgraded since the pins were read is hosted by the pins as the file says now, not by a restart */
    sup_pins_poll();
    if (chain_id == -2 || (!seg && rack_ports(chain_id)) || (placement && chain_id < 0 && strcmp(placement, PHD_PLACE_DEFAULT) && !valid_place(placement)))
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    /* into a chain's worker (#348): a planned chain is the planner's, a chain whose members run elsewhere is formed by
     * chain, and a worker of another row cannot take the plugin; each is refused here, and the controller adds it own */
    if (chain_id >= 0 && c)
    {
        if (c->planned || (c->n && (!c->w || c->w->state != W_UP)))
            return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
        if (c->n && !chain_rows_together(fmt, chain_row_of(c->ids, c->n)))
            return sup_resp(OMX_REPLY_PLUGIN_HOSTD_CHAIN_MIXED_FORMAT_RESP);
    }
    if (!placement || !strcmp(placement, PHD_PLACE_DEFAULT))
        snprintf(place, sizeof(place), "%s", g_policy[fmt]);
    else
        snprintf(place, sizeof(place), "%s", placement);
    m = meta_of(id);
    if (chain_id >= 0 && m->quarantined)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    if (m->quarantined)
        snprintf(place, sizeof(place), PHD_PLACE_OWN);
    if (!proc_have_binary(bin_of(fmt)))
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_BACKEND_RESP);
    if (recent(m->deaths, &m->ndeaths, now) >= g_conf.storm_deaths)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_GAVE_UP_RESP);
    if (g_conf.require_pins)
    {
        int first_use = conf_pins_first_use(&g_conf);

        /* no worker runs, so this add makes one: a plugin whose pin is read and has a verdict is refused below only when
         * its files changed, and then the process that holds nothing is stopped */
        if (g_nworkers == 0 && g_early.w.pid <= 0 && pins_known(fwd) && !(first_use && unqualified(fwd)))
        {
            if (chain_id >= 0)
                early_start(chain_start_row(fmt), PHD_PLACE_CHAIN_PREFIX, fwd);
            else if (!strcmp(place, PHD_PLACE_OWN))
                early_start(fmt, place, fwd);
        }
        /* the one in wait is this add's: it starts on what the pin does not decide */
        else if (g_nworkers == 0 && g_early.w.pid > 0 && !g_early.uri && pins_known(fwd) && !(first_use && unqualified(fwd)) &&
                 (chain_id >= 0 ? chain_start_row(fmt) == g_early.w.fmt : !strcmp(place, PHD_PLACE_OWN) && fmt == g_early.w.fmt))
            early_lead(fwd, id, c);
        rc = pins_check(format, fwd, search_of(fmt), &layout);
        /* a plugin that has no pin gets one, from the files as they are now; it is not asked about again */
        if (rc == OMX_REPLY_HOST_PIN_ABSENT_RESP && first_use && !pins_known(fwd))
        {
            rc = pins_learn(format, fwd, search_of(fmt), format->declared ? format->declared(&g_conf) : NULL);
            if (rc == SUCCESS)
                rc = pins_check(format, fwd, search_of(fmt), &layout);
        }
        pin_changed_event(fwd, rc);
        if (rc != SUCCESS)
            return sup_resp_why(rc, pins_why(fwd, rc));
        pins_warn(fwd);
        /* the record of another version says how it runs; its files as installed are checked all the same */
        if (first_use && pins_other_version(fwd))
        {
            if (qualify_crashed(fwd))
            {
                fprintf(stderr, "plugin-hostd: %s: it crashed the check of its files as installed: the older record is not used\n", fwd);
                return sup_resp_why(OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP, "it crashed the check of its files as installed");
            }
            /* the wait is what the answer is noted in: the instance plays meanwhile */
            if (qualify_hold(fwd) != 0 || qualify_ask(fwd) != 0)
                fprintf(stderr, "plugin-hostd: %s: no qualify request could be written; the older record stays in use\n", fwd);
        }
        /* R-112: a plugin with no verdict is not instantiated in any worker until its check has ended; with no verdict even
         * then it shares with none, unless it crashed the check */
        if (first_use && unqualified(fwd))
        {
            if (chain_id >= 0 || (placement && !strncmp(placement, PHD_PLACE_POOL_PREFIX, strlen(PHD_PLACE_POOL_PREFIX))))
                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
            if (waits_for_check(fwd))
                return add_bypassed(uri, fwd, fmt, id, placement, client);
            fprintf(stderr, "plugin-hostd: %s: %s; it runs alone, in a worker of its own\n", fwd, qualify_unanswered(fwd));
        }
        /* a pool's world holds every member's files: what a format pins holds only in a world of the plugin's own,
         * unless its worker's world grows by each member (world_grows), where it shares as any plugin does */
        if (format->pinned_own_only && !format->world_grows)
        {
            if (chain_id >= 0 || (placement && !strncmp(placement, PHD_PLACE_POOL_PREFIX, strlen(PHD_PLACE_POOL_PREFIX))))
                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
            snprintf(place, sizeof(place), PHD_PLACE_OWN);
        }
        /* first-use: only a plugin qualified for a shared worker is placed in one, and in its own chain's one that is
         * isolated for real-time faults only */
        else if (first_use && !pins_in_process(fwd) && !(chain_id >= 0 && pin_own_chain(fwd)))
        {
            if (chain_id >= 0 || (placement && !strncmp(placement, PHD_PLACE_POOL_PREFIX, strlen(PHD_PLACE_POOL_PREFIX))))
                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
            snprintf(place, sizeof(place), PHD_PLACE_OWN);
        }
        /* a plugin whose pin grants the CLAP thread pool runs where its worker has it: alone, or in a chain (named
         * above, placed there below), whose worker then has it too (plugin-hostd#355); never in a pool */
        else if (format->thread_pool && pins_pool_cores(fwd))
        {
            if (placement && !strncmp(placement, PHD_PLACE_POOL_PREFIX, strlen(PHD_PLACE_POOL_PREFIX)))
                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
            snprintf(place, sizeof(place), PHD_PLACE_OWN);
        }
    }

    /* its pin, read above, keeps it from the chains of others: a controller that names such a chain adds it own */
    if (chain_id >= 0 && c && c->w && beside_other_chains(c->w, fwd))
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    if (chain_id >= 0 && c && c->w)
        w = c->w;
    else if (c && c->client[0] && (w = rack_worker(c, fmt, fwd)) != NULL)
        ;   /* a rack with ports=member runs its segments in one worker where it can */
    else if (chain_id >= 0 && pack && (w = pack_worker(fmt, fwd, seg ? seg->wire : chain_id)) != NULL)
        ;   /* a rack's new chain auto placed joins a packed worker that admits it, as one more client (section 2.1) */
    else if (chain_id >= 0)
    {
        char word[24];

        /* the chain's first member starts its worker: a pool's, so its world is the whole search path until it has
         * members (narrow_world), and the next members are found in it without a start. A rack's segment is named as
         * a plan's is, chain:<rack>.<k>. A packed one is pack:<k>, k its own number, and takes the chains of other
         * racks too; one started for a plugin that may share with its own chain alone is never that */
        if (seg)
            chain_word(seg, word, sizeof(word));
        else
            snprintf(word, sizeof(word), "%d", chain_id);
        snprintf(place, sizeof(place), PHD_PLACE_CHAIN_PREFIX "%s", word);
        w = worker_new(chain_start_row(fmt), place);
        if (!w)
            return sup_resp(ERR_MEMORY_ALLOCATION);
        if (pack && !pack_alone_uri(fwd) && !pin_isolated(fwd))
            snprintf(w->place, sizeof(w->place), PHD_PLACE_PACK_PREFIX "%d", w->k);
        w->pool = 1;
        is_new = 1;
    }
    else if (!strcmp(place, PHD_PLACE_OWN))
    {
        w = worker_new(fmt, PHD_PLACE_OWN);
        if (!w)
            return sup_resp(ERR_MEMORY_ALLOCATION);
        is_new = 1;
    }
    else
    {
        w = pool_worker(fmt, place + 5, &full, &unavailable);
        if (!w && unavailable && !full)
            return sup_resp(unavailable);
        if (!w)
        {
            char name[64];
            int siblings = pool_siblings(fmt, place + 5);

            if (siblings)
                snprintf(name, sizeof(name), "%s" PHD_POOL_SIBLING_SEPARATOR "%d", place, siblings + 1);
            else
                snprintf(name, sizeof(name), "%s", place);
            w = worker_new(fmt, name);
            if (!w)
                return sup_resp(ERR_MEMORY_ALLOCATION);
            is_new = 1;
        }
    }
    /* room for it in a pool that holds others, before the worker is asked to take it */
    if (worker_reserve(w, w->ninst + 1) != 0)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    /* a running shared worker sees the plugin's files before its add: its world grows by them, or the pin would not hold */
    if (!is_new && (rc = world_admit(w, fmt, fwd)) != SUCCESS)
        return sup_resp(rc);
    if (is_new)
    {
        rc = worker_start(w, fwd);
        if (rc != SUCCESS)
        {
            w->pid = 0;
            worker_free(w);
            return sup_resp(rc);
        }
    }
    rc = RPC_OK;
    if (layout && format->layout_check)
    {
        rc = proc_rpc(&g_conf, w->pid, w->fd, pin_expect_line(id, layout), &reply);
        if (rc == RPC_OK && resp_code(reply) >= 0)
        {
            free(reply);
            reply = NULL;
        }
        else if (rc != RPC_OK)
        {
            /* the worker went with pin_expect on the wire: the add is never forwarded */
            event(PHD_EVENT_VERB_DROPPED_FMT, id, pin_expect_line(id, layout));
            code = OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP;
        }
    }
    /* a member with ports of its own on its chain's client, the first too: a worker that refuses either line cannot run it
     * so, and there is no other way to give it those ports: the caller adds it own */
    if (rc == RPC_OK && !reply && c && c->client[0])
    {
        int refused = 0;

        rc = member_expect(w, c, id, &refused);
        if (rc != RPC_OK)
        {
            event(PHD_EVENT_VERB_DROPPED_FMT, id, OMX_VERB_CHAIN_PORTS);
            code = OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP;
        }
        else if (refused < 0)
        {
            g_chain_refusal = refused;
            if (w->ninst == 0)
                worker_retire(w);
            return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
        }
        expected = 1;
    }
    /* a member after a chain's first joins the walk at its add, in the head's client, with no client of its own
     * (chain_expect): a worker that refuses the verb takes the add and the order line instead, from then on */
    else if (rc == RPC_OK && !reply && c && c->n && c->w == w && !w->no_chain_expect)
    {
        char expect[64];

        snprintf(expect, sizeof(expect), OMX_VERB_CHAIN_EXPECT " %d %d", id, c->wire);
        rc = proc_rpc(&g_conf, w->pid, w->fd, expect, &reply);
        if (rc == RPC_OK)
        {
            expected = resp_code(reply) >= 0;
            w->no_chain_expect = !expected;
            free(reply);
            reply = NULL;
        }
        else
        {
            event(PHD_EVENT_VERB_DROPPED_FMT, id, expect);
            code = OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP;
        }
    }
    add_line_of(format, fwd, id, client, line, sizeof(line));
    if (rc == RPC_OK && !reply)
        rc = proc_rpc(&g_conf, w->pid, w->fd, line, &reply);
    if (rc != RPC_OK)
    {
        /* the worker went with `add` or its pin_expect on the wire: the instance is the suspect, and the event names
         * the plugin it died adding (the pin_expect's own was sent above) */
        if (code != OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP)
            event(PHD_EVENT_VERB_DROPPED_FMT, id, line);
        m->crashes++;
        note_death(m->deaths, &m->ndeaths, now);
        /* the plugin it was adding is not in the worker yet: it joins the members that are */
        hist_crash(fwd, w->ninst >= 1);
        if (w->pool)
        {
            m->quarantined = 1;
            event(PHD_EVENT_INSTANCE_QUARANTINED_FMT, id, w->k);
            hist_quarantine(fwd);
        }
        on_death(w, ATTRIBUTED);
        return sup_resp(code);
    }
    /* the worker could not put it in the chain (a plugin not as wide as the head's output): nothing of it is there, and
     * the controller adds it own */
    if (expected && resp_code(reply) == ERR_INVALID_OPERATION)
    {
        g_chain_refusal = ERR_INVALID_OPERATION;
        free(reply);
        if (w->ninst == 0)
            worker_retire(w);
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    }
    if (resp_code(reply) < 0)
    {
        /* the adapter refuses a plugin with the instantiation error and the hosting.* code after it on the reply line,
         * and what the refusal names after the code (the features it is missing), all of it the reason; the invalid uri
         * is a plugin no bundle of its world holds, which is no refusal and carries no code */
        int refused = format->adapter && resp_code(reply) == ERR_HOST_INSTANTIATION;
        char why[PHD_LINE_MAX] = PHD_WORD_NONE;

        if (refused)
            lv2_refusal_reason(reply, why, sizeof(why));
        pin_changed_event(fwd, resp_code(reply));
        if (w->ninst == 0)
            worker_retire(w);
        if (refused)
        {
            free(reply);
            return adapter_refused(fwd, why);
        }
        return reply;
    }
    /* the worker opened the plugin by path after the daemon hashed it: what it loaded must be what was hashed. A worker
     * that loaded anything else ran that code, so it is stopped, whatever else it held (those are replayed) */
    if (g_conf.require_pins)
    {
        char binary[PATH_MAX];
        int have = format->binary && format->binary(fwd, search_of(fmt), binary, sizeof(binary)) == 0;

        int loaded = pins_loaded(fwd, w->pid, have ? binary : NULL);

        if (loaded != SUCCESS)
        {
            pin_changed_event(fwd, loaded);
            free(reply);
            if (w->ninst == 0)
                worker_retire(w);
            else
            {
                proc_term(w->pid);
                on_death(w, -1);
            }
            return sup_resp_why(loaded, pins_why(fwd, loaded));
        }
    }
    if (g_conf.require_pins && !layout && format->layout_check)
        learn_layout(w, id, fwd);
    i = calloc(1, sizeof(instance_t));
    if (i)
    {
        char name[32];

        snprintf(name, sizeof(name), "effect_%d", id);
        i->id = id;
        i->fmt = fmt;
        i->uri = strdup(fwd);
        i->add_line = strdup(line);
        i->client = strdup(client ? client : name);
    }
    if (!i || !i->uri || !i->add_line || !i->client)
    {
        /* the worker holds a plugin the daemon has no memory to keep the books of: it is taken out again */
        char *gone = NULL;

        if (i)
            instance_free(i);
        snprintf(line, sizeof(line), EFFECT_REMOVE, id);
        if (proc_rpc(&g_conf, w->pid, w->fd, line, &gone) != RPC_OK)
            on_death(w, -1);
        else if (w->ninst == 0)
            worker_retire(w);
        free(gone);
        free(reply);
        return sup_resp(ERR_MEMORY_ALLOCATION);
    }
    g_inst[id] = i;
    worker_attach(w, i);
    if (chain_id >= 0 && add_to_chain(chain_id, seg, w, i) != 0)
    {
        free(reply);
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    }
    /* a member that changes the chain's CLAP thread pool (a grant joins a worker started without it, or a pool=off
     * joins one started with it) forms the chain again, in a worker started as its members now say (#355) */
    c = seg ? seg : chain_id >= 0 ? g_chain[chain_id] : NULL;
    if (c && worker_runs(w, c) && w->state == W_UP && chain_wants_pool(c) != w->thread_pool)
        chain_form(c);
    assert(reply != NULL && g_inst[id] != NULL);
    return reply;
}

/**
 * add, into the rack's chain seg when it is not NULL: placement is then chain:<rack>, which names the rack, and seg the
 * chain of it the member joins, one of its segments (chain_t.racked) or, with ports=member, any of them; the old placement
 * word names no segment, so only sup_add_placed passes one.
 *
 * PRE: uri is not NULL; placement and client may be NULL; row is -1 (the uri's route) or a row. An id out of range or
 *      in use is no precondition: it is refused with its reply.
 * POST: a malloc'd reply line, or NULL when there was no memory even for a refusal (resp_code reads it as one, and the
 *       controller is answered so); on a full success (the last return of add_checked) instance id exists in g_inst and
 *       is attached to a worker. No worker is left in wait.
 */
static char *add_in(const char *uri, int id, const char *placement, const char *client, int row, int pack, chain_t *seg)
{
    char *reply;

    OMXC_PRE(uri != NULL);
    reply = add_checked(uri, id, placement, client, row, pack, seg);
    early_drop();
    OMXC_POST(g_early.w.pid <= 0);
    return reply;
}

static void chain_free(chain_t *c)
{
    int n;

    for (n = 0; n < c->n; n++)
        if (g_inst[c->ids[n]] && g_inst[c->ids[n]]->chain == c)
            g_inst[c->ids[n]]->chain = NULL;
    if (c->w)
        worker_drop_chain(c->w, c);
    if (c->planned)
    {
        plan_t *p = g_plan[c->id];
        int k;

        for (k = 0; p && k < p->nseg; k++)
            if (p->seg[k] == c)
                p->seg[k] = p->seg[--p->nseg];
    }
    else if (c->racked)
    {
        int k;

        /* out of the list by the last one taken into its place: a walk from the end of the list stays whole */
        for (k = 0; k < g_nrsegs; k++)
            if (g_rsegs[k] == c)
            {
                g_rsegs[k] = g_rsegs[--g_nrsegs];
                break;
            }
    }
    else
    {
        chain_slot(c->id, NULL);
        g_nchains--;
    }
    free(c->ids);
    free(c);
}

/* a member that is gone leaves the order; a chain with no member left is forgotten */
static void chain_leave(instance_t *i)
{
    chain_t *c = (OMXC_PRE(i != NULL), i->chain);
    int n, kept = 0;

    if (!c)
        return;
    i->chain = NULL;
    for (n = 0; n < c->n; n++)
        if (c->ids[n] != i->id)
            c->ids[kept++] = c->ids[n];
    c->n = kept;
    if (!c->n)
        chain_free(c);
    OMXC_POST(!i->chain);
}

/* a chain's worker that is up and runs chains is told the order it holds now */
static void chain_tell(worker_t *w)
{
    if (w->state == W_UP && chain_order_send(w) != RPC_OK)
        on_death(w, -1);
}

static char *refuse_worker(worker_t *w)
{
    return sup_resp(w && w->state == W_GIVEN_UP ? OMX_REPLY_PLUGIN_HOSTD_GAVE_UP_RESP : OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP);
}

static int64_t g_sus_seq;

/* 0, or -1 with the ledger as it was when memory runs out */
static int record(instance_t *i, const char *line, char **tok, int ntok)
{
    size_t v;

    for (v = 0; v < sizeof(g_recorded) / sizeof(g_recorded[0]); v++)
        if (verb_is(tok[0], g_recorded[v].format))
        {
            const char *key = NULL;
            char keybuf[160], *prev;

            if (g_recorded[v].key_arg && ntok > g_recorded[v].key_arg)
            {
                snprintf(keybuf, sizeof(keybuf), "%s %s", g_recorded[v].key_verb ? g_recorded[v].key_verb : tok[0],
                         tok[g_recorded[v].key_arg]);
                key = keybuf;
            }
            else if (g_recorded[v].key_arg)
                return 0;
            /* a preset is the plugin's whole state: the state verbs and the properties set before it are superseded */
            if (verb_is(tok[0], EFFECT_PRESET_LOAD))
            {
                tail_drop_state(i);
                props_drop(i);
            }
            if (tail_add(i, line, key, g_recorded[v].kind, &prev) != 0)
                return -1;
            free(i->sus_line);
            free(i->sus_prev);
            i->sus_line = strdup(line);
            i->sus_prev = prev;
            i->sus_ms = proc_now_ms();
            i->sus_seq = ++g_sus_seq;
            if (g_recorded[v].kind == KIND_STATE)
            {
                i->dirty = 1;
                i->changed_ms = proc_now_ms();
            }
            return 0;
        }
    return 0;
}

/* every tail entry keyed as key, gone: the caller's to find none */
static void tail_drop_key(instance_t *i, const char *key)
{
    int n, kept = 0;

    for (n = 0; n < i->ntail; n++)
    {
        if (i->tail[n].key && !strcmp(i->tail[n].key, key))
        {
            free(i->tail[n].line);
            free(i->tail[n].key);
            continue;
        }
        i->tail[kept++] = i->tail[n];
    }
    i->ntail = kept;
}

/* monitor_output_off <instance> <symbol>: the matching monitor_output tail entry, keyed as record() keyed it, is
 * dropped; nothing is added, so a respawn after this does not restore what it ended. 0 whether or not one matched: a
 * symbol never monitored is not the ledger's error to raise, the worker already answered it */
static int ledger_monitor_off(instance_t *i, char **tok, int ntok)
{
    char key[160];

    if (ntok <= 2)
        return 0;
    snprintf(key, sizeof(key), "%.*s %s", verb_len(MONITOR_OUTPUT), MONITOR_OUTPUT, tok[2]);
    tail_drop_key(i, key);
    return 0;
}

/* the ledger keeps param_set_many as the param_set of each of its pairs, so a replay sets each value as a param_set
 * does, and a later param_set of one of them compacts it as it compacts its own */
static int ledger_set_many(instance_t *i, char **tok, int ntok)
{
    char verb[32], one[PHD_LINE_MAX], *words[4];
    size_t n = strcspn(EFFECT_PARAM_SET, " ");
    int k, rc = 0;

    snprintf(verb, sizeof(verb), "%.*s", (int)n, EFFECT_PARAM_SET);
    for (k = 2; k + 1 < ntok && rc == 0; k += 2)
    {
        snprintf(one, sizeof(one), "%s %s %s %s", verb, tok[1], tok[k], tok[k + 1]);
        words[0] = verb, words[1] = tok[1], words[2] = tok[k], words[3] = tok[k + 1];
        rc = record(i, one, words, 4);
    }
    return rc;
}

/* curve_bind <instance> <display> clear | <kind> <family> <term> ...: the display's binding lines, kept in the order
 * they were sent and replayed as they were sent, so the respawned worker binds what the controller bound. Each line is
 * keyed by its display, kind and family: clear, or a line of another kind or family, drops the display's earlier lines
 * (the worker starts its binding again on them), and a line the ledger already holds moves to the end, as it is sent
 * again. What only the host keeps (KIND_HOST): a checkpoint keeps it. 0, or -1 with the ledger as it was when memory runs
 * out. */
static int ledger_curve_bind(instance_t *i, const char *line, char **tok, int ntok)
{
    char display[64], key[256], *prev;
    size_t dlen;
    int n, kept = 0, clear;

    if (ntok < 4)
        return 0;
    clear = !strcmp(tok[3], "clear");
    if (!clear && ntok < 6)
        return 0;
    dlen = (size_t)snprintf(display, sizeof(display), "%s %s ", OMX_VERB_CURVE_BIND, tok[2]);
    if (!clear && snprintf(key, sizeof(key), "%s%s %s", display, tok[3], tok[4]) >= (int)sizeof(key))
        return 0;
    for (n = 0; n < i->ntail; n++)
    {
        const char *k = i->tail[n].key;
        int mine = k && !strncmp(k, display, dlen);

        if (mine && (clear || strcmp(k, key) != 0 || !strcmp(i->tail[n].line, line)))
        {
            free(i->tail[n].line);
            free(i->tail[n].key);
            continue;
        }
        i->tail[kept++] = i->tail[n];
    }
    i->ntail = kept;
    if (clear)
        return 0;
    /* appended unkeyed, then keyed: a display's lines share their key, and tail_add would fold them into one */
    if (tail_add(i, line, NULL, KIND_HOST, &prev) != 0)
        return -1;
    if (!(i->tail[i->ntail - 1].key = strdup(key)))
    {
        free(i->tail[--i->ntail].line);
        return -1;
    }
    return 0;
}

/* the ledger takes the verb of one forwarded line, if it is one it keeps; 0, or -1 when memory runs out */
static int ledger_verb(instance_t *i, const char *line)
{
    char *copy = strdup(line), *tok[PHD_LINE_WORDS_MAX];
    int ntok, rc = 0;

    if (!copy)
        return -1;
    ntok = words_read(copy, tok, PHD_LINE_WORDS_MAX);
    if (ntok < 0)
    {
        free(copy);
        return -1;
    }
    if (ntok && !strcmp(tok[0], OMX_VERB_PARAM_SET_MANY))
        rc = ledger_set_many(i, tok, ntok);
    else if (ntok && !strcmp(tok[0], OMX_VERB_CURVE_BIND))
        rc = ledger_curve_bind(i, line, tok, ntok);
    else if (ntok && !strcmp(tok[0], OMX_VERB_MONITOR_OUTPUT_OFF))
        rc = ledger_monitor_off(i, tok, ntok);
    else if (ntok)
        rc = record(i, line, tok, ntok);
    free(copy);
    return rc;
}

/* 1 when the connection now open set a monitor on this output of this instance and it still stands: the ledger's
 * monitor_output entry is the record, and sup_monitors_disconnect empties it as a connection ends, so one an earlier
 * connection set is not there. An instance that is not up (never added, or removed) holds none */
int sup_monitor_held(int id, const char *symbol)
{
    instance_t *i = instance_of(id);
    char key[160];
    int n, held = 0;

    OMXC_PRE(symbol != NULL);
    if (!i)
        return 0;
    snprintf(key, sizeof(key), "%.*s %s", verb_len(MONITOR_OUTPUT), MONITOR_OUTPUT, symbol);
    for (n = 0; n < i->ntail && !held; n++)
        held = i->tail[n].key && !strcmp(i->tail[n].key, key);
    OMXC_POST(!held || i->ntail > 0);
    return held;
}

/* monitor_output_off the way the connection that set it ends it: every instance's tail is searched for a monitor_output
 * entry (the ledger's own key for one, "monitor_output <symbol>"), the worker told so while it is up (best effort: its
 * answer is not waited on past that), and the tail forgets the line either way, so a respawn after this does not
 * replay it. Called as the connection ends (main.c, beside relay_controller_gone and session_reset), so the next
 * connection starts with none of it, as doc/protocol.md's Monitors rules */
void sup_monitors_disconnect(void)
{
    size_t plen = verb_len(MONITOR_OUTPUT);
    int id;

    for (id = 0; id < MAX_INSTANCE; id++)
    {
        instance_t *i = g_inst[id];
        int n;

        if (!i)
            continue;
        for (n = 0; n < i->ntail; )
        {
            const char *key = i->tail[n].key;
            char sym[128], off[160], drop[160];

            if (!key || strncmp(key, MONITOR_OUTPUT, plen) || key[plen] != ' ')
            {
                n++;
                continue;
            }
            snprintf(sym, sizeof(sym), "%s", key + plen + 1);
            if (i->w && i->w->state == W_UP)
            {
                char *reply;

                snprintf(off, sizeof(off), OMX_VERB_MONITOR_OUTPUT_OFF " %d %s", id, sym);
                reply = sup_call(id, off);
                free(reply);
            }
            snprintf(drop, sizeof(drop), "%.*s %s", (int)plen, MONITOR_OUTPUT, sym);
            tail_drop_key(i, drop);
        }
    }
}

/* the verb the worker died on is not replayed: it never entered the ledger, and the controller is told so */
static char *verb_dropped(instance_t *i, const char *line)
{
    event(PHD_EVENT_VERB_DROPPED_FMT, i->id, line);
    return sup_resp(OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP);
}

/**
 * @brief What the worker's answer to one line comes to, by the rc of proc_rpc or proc_answer.
 *
 * PRE: i has the worker the line was for; line and answered are not NULL; reply is the worker's when rc is RPC_OK.
 * POST: the reply for the controller, malloc'd; *answered is 1 when it is the worker's own, and a worker that died was taken
 *       as dead.
 */
static char *worker_answer(instance_t *i, const char *line, int rc, char *reply, int *answered)
{
    worker_t *w;

    OMXC_PRE(i != NULL && i->w != NULL && line != NULL && answered != NULL && (rc != RPC_OK || reply != NULL));
    w = i->w;
    *answered = 0;
    if (rc == RPC_WAS_DEAD)
    {
        on_death(w, -1);
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP);
    }
    if (rc == RPC_DIED)
    {
        char *dropped = verb_dropped(i, line);

        on_death(w, i->id);
        return dropped;
    }
    OMXC_POST(rc == RPC_OK);
    *answered = 1;
    return reply;
}

/**
 * @brief Gives the line to the worker of the instance, the ledger untouched.
 *
 * PRE: i, line and answered are not NULL.
 * POST: the reply, malloc'd; *answered is 1 when it is the worker's, and 0 when no worker of i was up or it died.
 */
static char *call_worker(instance_t *i, const char *line, int *answered)
{
    worker_t *w;
    char *reply = NULL;
    int rc;

    OMXC_PRE(i != NULL && line != NULL && answered != NULL);
    w = i->w;
    *answered = 0;
    if (!w || w->state != W_UP)
        return refuse_worker(w);
    rc = proc_rpc(&g_conf, w->pid, w->fd, line, &reply);
    reply = worker_answer(i, line, rc, reply, answered);
    OMXC_POST(!*answered || reply != NULL);
    return reply;
}

/**
 * @brief The reply to the controller, once the ledger has the line the worker did.
 *
 * PRE: i and line are not NULL; reply is not NULL when answered is set.
 * POST: reply; or a memory refusal, and reply freed, when the worker did the line and the ledger could not keep it.
 */
static char *called(instance_t *i, const char *line, char *reply, int answered)
{
    OMXC_PRE(i != NULL && line != NULL && (!answered || reply != NULL));
    /* the worker did it and the ledger cannot say so, so a restart would lose it: the controller hears */
    if (answered && resp_code(reply) >= 0 && ledger_verb(i, line) != 0)
    {
        free(reply);
        return sup_resp(ERR_MEMORY_ALLOCATION);
    }
    OMXC_POST(!answered || reply != NULL);
    return reply;
}

char *sup_call(int id, const char *line)
{
    instance_t *i = instance_of(id);
    char *reply;
    int answered;

    OMXC_PRE(line != NULL);
    if (!i)
        return sup_resp(ERR_INSTANCE_NON_EXISTS);
    reply = call_worker(i, line, &answered);
    reply = called(i, line, reply, answered);
    OMXC_POST(!answered || i->w != NULL);
    return reply;
}

/**
 * @brief Sends a worker a line whose answer is read later, kept with the ones before it until sup_ahead_go.
 *
 * PRE: w is up and line is not NULL.
 * POST: its pid; or 0 when the line did not go.
 */
static pid_t send_ahead(worker_t *w, const char *line)
{
    pid_t sent;

    OMXC_PRE(w != NULL && w->state == W_UP && line != NULL);
    if (!w->held)
        proc_hold(w->fd, w->held = 1);
    sent = proc_send(w->pid, w->fd, line) == RPC_OK ? w->pid : 0;
    OMXC_POST(w->held && sent >= 0);
    return sent;
}

void sup_ahead_go(void)
{
    int n;

    for (n = 0; n < g_nworkers; n++)
    {
        worker_t *w = g_workers[n];

        if (w->held && w->state == W_UP)
            proc_hold(w->fd, 0);
        w->held = 0;
        OMXC_INVARIANT(!w->held);
    }
}

pid_t sup_call_worker(int id)
{
    instance_t *i = instance_of(id);
    pid_t pid;

    OMXC_PRE(g_nworkers >= 0);
    pid = i && i->w && i->w->state == W_UP ? i->w->pid : 0;
    OMXC_POST(pid >= 0);
    return pid;
}

pid_t sup_call_send(int id, const char *line)
{
    instance_t *i = instance_of(id);
    worker_t *w = i ? i->w : NULL;
    pid_t sent;

    OMXC_PRE(line != NULL);
    /* a line that did not go is left to sup_call, which finds the worker gone and says so */
    sent = w && w->state == W_UP ? send_ahead(w, line) : 0;
    OMXC_POST(sent == 0 || sent == w->pid);
    return sent;
}

char *sup_call_answer(int id, const char *line, pid_t sent)
{
    instance_t *i = instance_of(id);
    char *reply = NULL;
    int rc, answered;

    OMXC_PRE(line != NULL && sent > 0);
    /* the worker it was sent to died of a line before it: sup_call says so, or gives the line to the one in its place */
    if (!i || !i->w || i->w->state != W_UP || i->w->pid != sent)
        return sup_call(id, line);
    rc = proc_answer(&g_conf, sent, i->w->fd, line, &reply);
    reply = worker_answer(i, line, rc, reply, &answered);
    reply = called(i, line, reply, answered);
    OMXC_POST(!answered || (i->w != NULL && i->w->pid == sent));
    return reply;
}

static char **words(char *copy, int *count);

/* the key a replace-keyed line is kept by in an instance's properties: its verb and its second argument ("patch_set
 * <uri>", as "property_set <symbol>"), malloc'd; NULL for a line with fewer words or no memory */
static char *key_of(const char *line)
{
    char *copy = strdup(line), **word, *key = NULL;
    int count;

    if (!copy)
        return NULL;
    word = words(copy, &count);
    if (word && count > 2)
    {
        size_t size = strlen(word[0]) + strlen(word[2]) + 2;

        if ((key = malloc(size)))
            snprintf(key, size, "%s %s", word[0], word[2]);
    }
    free(word);
    free(copy);
    return key;
}

/* a replace-keyed line the worker took is kept in the instance's properties, the latest per key: 0, or -1 when there is
 * no memory for it */
static int keep_keyed(instance_t *i, const char *line)
{
    char *key = key_of(line), *replaced = NULL;
    int rc = 0;

    if (!key || entries_add(&i->props, &i->nprops, &i->capprops, line, key, KIND_HOST, &replaced) != 0)
        rc = -1;
    free(replaced);
    free(key);
    return rc;
}

char *sup_call_keyed(int id, const char *line, int *answered)
{
    instance_t *i = instance_of(id);
    char *reply;

    OMXC_PRE(line != NULL && answered != NULL);
    *answered = 0;
    if (!i)
        return sup_resp(ERR_INSTANCE_NON_EXISTS);
    reply = call_worker(i, line, answered);
    if (!*answered || resp_code(reply) < 0 || g_inst[id] != i)
        return reply;
    if (keep_keyed(i, line) != 0)
    {
        free(reply);
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
        *answered = 0;
    }
    OMXC_POST(!*answered || i->nprops > 0);
    return reply;
}

char *sup_call_seen(int id, const char *line, const char *prefix, int ms, int *answered, char **seen)
{
    instance_t *i = instance_of(id);
    char *reply;
    int watched;

    OMXC_PRE(line != NULL && prefix != NULL && answered != NULL && seen != NULL);
    *answered = 0;
    *seen = NULL;
    if (!i)
        return sup_resp(ERR_INSTANCE_NON_EXISTS);
    watched = i->w->state == W_UP && i->w->fb_fd >= 0 && relay_watch(i->w->fb_fd, prefix) == 0;
    reply = call_worker(i, line, answered);
    if (watched)
        *seen = relay_watched(*answered && resp_code(reply) >= 0 ? ms : 0);
    OMXC_POST(watched || !*seen);
    return reply;
}

char *sup_remove(int id)
{
    instance_t *i = instance_of(id);
    worker_t *w;
    char line[32], *reply = NULL;
    int rc, removed = 0;

    if (!i)
        return sup_resp(SUCCESS);   /* mod-host's remove of an instance it does not hold is not an error */
    w = i->w;
    if (!w)
    {
        /* bypassed: no worker holds it, and its request stays in the spool, the check is still wanted */
        g_inst[id] = NULL;
        chain_leave(i);
        instance_free(i);
        rack_forget(id);
        return sup_resp(SUCCESS);
    }
    if (w->state == W_UP)
    {
        snprintf(line, sizeof(line), EFFECT_REMOVE, id);
        rc = proc_rpc(&g_conf, w->pid, w->fd, line, &reply);
        if (rc != RPC_OK)
        {
            on_death(w, rc == RPC_DIED ? id : -1);
            /* the worker is gone with the instance in it: the removal stands, whoever else it held is back later */
            if (g_inst[id] == NULL || g_inst[id]->w == NULL)
                return sup_resp(SUCCESS);
            w = i->w;
        }
        else if (resp_code(reply) < 0)
            return reply;
        else
        {
            free(reply);
            removed = 1;
        }
    }
    relay_instance_gone(id);
    worker_detach(w, i);
    g_inst[id] = NULL;
    chain_leave(i);
    ckpt_forget(id);
    instance_free(i);
    rack_forget(id);
    if (w->ninst == 0 && removed)
        worker_let_go(w);
    else if (w->ninst == 0)
        worker_retire(w);
    else if (w->nchains)
        chain_tell(w);
    OMXC_POST(g_inst[id] == NULL);
    return sup_resp(SUCCESS);
}

char *sup_remove_all(void)
{
    int id;

    for (id = 0; id < MAX_INSTANCE; id++)
        if (g_inst[id])
        {
            free(sup_remove(id));
        }
    return sup_resp(SUCCESS);
}

/** @brief A connect or disconnect line taken apart: the instances of its two ports, the line for the ledger and the line
 * for the worker, each port in it by its name of now.
 *
 * @invariant `link-lines-whole`: neither line was cut. */
typedef struct LINK_T
{
    instance_t *a, *b; /* NULL for a port that is no instance's */
    char ledger[LINK_LINE_SIZE], now[LINK_LINE_SIZE];
    const char *line; /* now, or the line as it came when both ports go by the names it says */
} link_t;

/**
 * @brief Takes a connect or disconnect line apart. A port of a rack with ports=member is taken by its name in the graph or
 * by its instance's own client, wherever the instance runs, and the ledger keeps the second.
 *
 * PRE: no argument is NULL; line outlives l.
 * POST: 0 with l filled, and the client mod-monitor is up when a connect names it and a server has room for it; or -1 when
 *       a line has no room: a restart would lose the link, so it is not made.
 */
static int link_read(link_t *l, const char *verb, const char *line, const char *port_a, const char *port_b)
{
    const char *own_a, *own_b;
    char now_a[LINK_LINE_SIZE], now_b[LINK_LINE_SIZE];

    OMXC_PRE(l != NULL && verb != NULL && line != NULL && port_a != NULL && port_b != NULL);
    l->a = port_owner(port_a, &own_a);
    l->b = port_owner(port_b, &own_b);
    l->line = line;
    port_now(port_a, now_a, sizeof(now_a));
    port_now(port_b, now_b, sizeof(now_b));
    /* no name JACK takes is that long */
    if (link_line(EFFECT_CONNECT, own_a, own_b, l->ledger, sizeof(l->ledger)) != 0)
        return -1;
    /* a port that goes by another name now: the line is written again with it, every other line goes as it came */
    if (strcmp(now_a, port_a) || strcmp(now_b, port_b))
    {
        if (link_line(verb, now_a, now_b, l->now, sizeof(l->now)) != 0)
            return -1;
        l->line = l->now;
    }
    if (verb_is(verb, EFFECT_CONNECT))
        monitor_for_link(l->line);
    OMXC_POST(l->ledger[0] != '\0' && l->line[0] != '\0');
    return 0;
}

/**
 * @brief The worker a link's line goes to: the first port's when it is up, else the second's; the first that is up when
 * neither port is an instance's.
 *
 * PRE: l was filled by link_read.
 * POST: a worker that is up, or NULL.
 */
static worker_t *link_worker(const link_t *l)
{
    worker_t *w = NULL;
    int n;

    OMXC_PRE(l != NULL);
    if (l->a && l->a->w && l->a->w->state == W_UP)
        w = l->a->w;
    else if (l->b && l->b->w && l->b->w->state == W_UP)
        w = l->b->w;
    else if (!l->a && !l->b)
        for (n = 0; n < g_nworkers && !w; n++)
            if (g_workers[n]->state == W_UP)
                w = g_workers[n];
    OMXC_POST(!w || w->state == W_UP);
    return w;
}

/**
 * @brief What the worker answered to a link's line, and the ledger of both instances with it.
 *
 * PRE: l and w are not NULL; reply is the worker's answer when rc is RPC_OK, and NULL otherwise.
 * POST: the reply, malloc'd, or a refusal, NULL when there was no memory for the refusal; a connection made is in the
 *       ledger of both its instances.
 */
static char *link_answered(const link_t *l, const char *verb, worker_t *w, int rc, char *reply)
{
    OMXC_PRE(l != NULL && verb != NULL && w != NULL && (rc == RPC_OK) == (reply != NULL));
    if (rc != RPC_OK)
    {
        on_death(w, -1);
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP);
    }
    if (resp_code(reply) >= 0)
    {
        if (verb_is(verb, EFFECT_CONNECT))
        {
            /* connected, and the books cannot say so, so a restart would lose it: the controller hears */
            if ((l->a && conn_add(l->a, l->ledger) != 0) || (l->b && conn_add(l->b, l->ledger) != 0))
            {
                free(reply);
                return sup_resp(ERR_MEMORY_ALLOCATION);
            }
        }
        else
        {
            if (l->a)
                conn_del(l->a, l->ledger);
            if (l->b)
                conn_del(l->b, l->ledger);
        }
    }
    OMXC_POST(reply != NULL);
    return reply;
}

/**
 * @brief Reads a link's line and says which worker it goes to now.
 *
 * PRE: no argument is NULL.
 * POST: a worker that is up, and l is filled; or NULL when the line is no link or no worker takes it.
 */
static worker_t *link_to(link_t *l, const char *verb, const char *line, const char *port_a, const char *port_b)
{
    worker_t *w;

    OMXC_PRE(l && verb && line && port_a && port_b);
    w = link_read(l, verb, line, port_a, port_b) == 0 ? link_worker(l) : NULL;
    OMXC_POST(!w || w->state == W_UP);
    return w;
}

/**
 * @brief The connect and disconnect verbs; supervisor.h says more.
 *
 * PRE: verb, line, port_a and port_b are not NULL.
 * POST: the worker's reply, malloc'd, or a refusal, NULL when there was no memory for the refusal; a connection made is
 *       in the ledger of both its instances. A disconnect the worker answered is never NULL.
 */
char *sup_connect(const char *verb, const char *line, const char *port_a, const char *port_b)
{
    link_t l;
    worker_t *w;
    char *reply = NULL;
    int rc;

    OMXC_PRE(verb && line && port_a && port_b);
    if (link_read(&l, verb, line, port_a, port_b) != 0)
        return sup_resp(ERR_INVALID_OPERATION);
    if (!(w = link_worker(&l)))
        return (l.a || l.b) ? refuse_worker((l.a ? l.a : l.b)->w) : sup_resp(ERR_INVALID_OPERATION);
    rc = proc_rpc(&g_conf, w->pid, w->fd, l.line, &reply);
    reply = link_answered(&l, verb, w, rc, reply);
    OMXC_POST(reply || rc != RPC_OK || verb_is(verb, EFFECT_CONNECT));
    return reply;
}

pid_t sup_connect_worker(const char *verb, const char *line, const char *port_a, const char *port_b)
{
    link_t l;
    worker_t *w;

    OMXC_PRE(verb && line && port_a && port_b);
    w = link_to(&l, verb, line, port_a, port_b);
    OMXC_POST(!w || w->pid > 0);
    return w ? w->pid : 0;
}

pid_t sup_connect_send(const char *verb, const char *line, const char *port_a, const char *port_b)
{
    link_t l;
    worker_t *w;
    pid_t sent;

    OMXC_PRE(verb && line && port_a && port_b);
    w = link_to(&l, verb, line, port_a, port_b);
    /* a line that did not go is left to sup_connect, which says why */
    sent = w ? send_ahead(w, l.line) : 0;
    OMXC_POST(sent == 0 || sent == w->pid);
    return sent;
}

char *sup_connect_answer(const char *verb, const char *line, const char *port_a, const char *port_b, pid_t sent)
{
    link_t l;
    worker_t *w;
    char *reply = NULL;
    int rc;

    OMXC_PRE(verb && line && port_a && port_b && sent > 0);
    /* the worker it was sent to died of a line before it: sup_connect says so, or gives the line to another */
    if (!(w = link_to(&l, verb, line, port_a, port_b)) || w->pid != sent)
        return sup_connect(verb, line, port_a, port_b);
    rc = proc_answer(&g_conf, sent, w->fd, l.line, &reply);
    reply = link_answered(&l, verb, w, rc, reply);
    OMXC_POST(reply || rc != RPC_OK || verb_is(verb, EFFECT_CONNECT));
    return reply;
}

static char *broadcast(const char *line, int fmt);

char *sup_broadcast(const char *line)
{
    return broadcast(line, -1);
}

/* the same, but the answer is that of the first worker of the LV2 world that is up, when one is: a line of mod-host's
 * own that only the LV2 world answers (preset_show <uri>). The world is mod-host's row or omx-clap-host's LV2 adapter
 * row, whichever is up: both read lv2_path, and a controller addressing a bare uri does not know, or care, which of
 * them is running the plugin */
static char *broadcast_lv2(const char *line)
{
    return broadcast(line, format_by_name(PHD_FORMAT_LV2));
}

/* the line to every worker that is up; the answer is the first refusal, else the first answer, or, with fmt >= 0,
 * that of the worker of fmt's world (fmt's row, and any other row that shares its search: the LV2 row and its
 * omx-clap-host adapter row both read lv2_path) that answers it, preferring one of them that does over one that
 * does not: unlike two unrelated formats, which must each answer a broadcast verb on their own plugin, two rows of
 * one world answer the same question, so a member that does not hold the uri (-101, or this fake's -902) must not
 * hide the answer of the member that does */
static char *broadcast(const char *line, int fmt)
{
    char *first = NULL, *reply = NULL, *own = NULL;
    int n, rc, id;
    worker_t *list[1024];
    int count = g_nworkers < 1024 ? g_nworkers : 1024;
    const format_t *target = fmt >= 0 ? format_at(fmt) : NULL;

    memcpy(list, g_workers, count * sizeof(worker_t *));
    for (n = 0; n < count; n++)
    {
        worker_t *w = list[n];

        if (w->state != W_UP)
            continue;
        rc = proc_rpc(&g_conf, w->pid, w->fd, line, &reply);
        if (rc != RPC_OK)
        {
            on_death(w, -1);
            continue;
        }
        if (target && target->search && format_at(w->fmt)->search == target->search)
        {
            if (!own || (resp_code(own) < 0 && resp_code(reply) >= 0))
            {
                free(own);
                own = reply;
            }
            else
                free(reply);
        }
        else if (!first || (resp_code(first) >= 0 && resp_code(reply) < 0))
        {
            free(first);
            first = reply;
        }
        else
            free(reply);
    }
    if (own)
    {
        free(first);
        first = own;
    }
    if (verb_is(line, STATE_LOAD) && first && resp_code(first) >= 0)
        for (id = 0; id < MAX_INSTANCE; id++)
            if (g_inst[id])
            {
                g_inst[id]->dirty = 1;
                g_inst[id]->changed_ms = proc_now_ms();
            }
    return first ? first : sup_resp(SUCCESS);
}

/* the words of a line by mod-host's own tokenizer, quotes and \" read as the worker reads them; the count in *count */
static char **words(char *copy, int *count)
{
    char **word = strarr_split(copy);

    for (*count = 0; word && word[*count]; (*count)++)
        ;
    return word;
}

char *sup_preset_show(const char *line)
{
    char *copy = strdup(line), **word, *end, *reply;
    int count;
    long id;

    if (!copy)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    word = words(copy, &count);
    if (!word)
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
    else if (count == 3)
    {
        id = strtol(word[1], &end, 10);
        reply = *end || end == word[1] || id < -1000000 || id > 1000000 ? sup_resp(ERR_INVALID_OPERATION)
                                                                           : sup_call((int)id, line);
    }
    else if (count == 2)
        reply = broadcast_lv2(line);
    else
        reply = sup_broadcast(line);
    free(word);
    free(copy);
    return reply;
}

const char *sup_instance_uri(int id)
{
    return (id >= 0 && id < MAX_INSTANCE && g_inst[id]) ? g_inst[id]->uri : NULL;
}

const char *sup_instance_search(int id)
{
    return (id >= 0 && id < MAX_INSTANCE && g_inst[id]) ? search_of(g_inst[id]->fmt) : NULL;
}

char *sup_instance_verb(const char *line, int ledger)
{
    char *copy, **word, *end, *reply;
    instance_t *i = NULL;
    int count, window;
    long id;

    OMXC_PRE(line != NULL);
    copy = strdup(line);
    if (!copy)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    word = words(copy, &count);
    window = count > 0 && (!strcmp(word[0], PHD_VERB_SHOW_EXTERNAL_UI) || !strcmp(word[0], OMX_VERB_HIDE_EXTERNAL_UI));
    id = count > 1 ? strtol(word[1], &end, 10) : -1;
    /* no memory to cut the line into words: said as that, not as a command read wrong */
    if (!word)
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
    else if (count < 2 || *end || end == word[1])
        reply = sup_resp(ERR_INVALID_OPERATION);
    else if (!(i = instance_of(id)))
        reply = sup_resp(ERR_INSTANCE_NON_EXISTS);
    else if (!strcmp(word[0], OMX_VERB_TRACK_INFO) && !phd_track_info_valid(word, count))
        reply = sup_resp(ERR_INVALID_OPERATION);
    else if (phd_is_note_verb(word[0]) && !phd_note_valid(word, count))
        reply = sup_resp(ERR_INVALID_OPERATION);
    else if (window && count != 2)
        reply = sup_resp(ERR_INVALID_OPERATION);
    /* the window is the worker's, on the daemon's display session: with none, no worker is asked */
    else if (window && !phd_has_display())
    {
        char refused[64];

        snprintf(refused, sizeof(refused), "resp %d %s", ERR_INVALID_OPERATION, PHD_EXTERNAL_UI_NO_DISPLAY);
        reply = strdup(refused);
    }
    /* sup_call keeps a window verb in the ledger, replayed after the state */
    else if (format_at(i->fmt)->native_instance_verbs)
    {
        reply = sup_call(id, line);
        /* node_label: the latest label is kept, and a label cleared (no words) keeps nothing */
        if (ledger == PHD_LEDGER_REPLACE && !strcmp(word[0], OMX_VERB_NODE_LABEL) && resp_code(reply) >= 0 && g_inst[id] == i)
        {
            char *kept = count > 2 ? strdup(line) : NULL;

            free(i->node_label);
            i->node_label = kept;
            if (count > 2 && !kept)
            {
                free(reply);
                reply = sup_resp(ERR_MEMORY_ALLOCATION);
            }
        }
        if (ledger == PHD_LEDGER_REPLACE && !strcmp(word[0], OMX_VERB_TRACK_INFO) && resp_code(reply) >= 0 && g_inst[id] == i)
        {
            char *kept = strdup(line);

            if (kept)
            {
                free(i->track_info);
                i->track_info = kept;
            }
            else
            {
                free(reply);
                reply = sup_resp(ERR_MEMORY_ALLOCATION);
            }
        }
        /* replace-keyed (property_set): the latest per instance and first argument, apart from the verb tail, which a
         * checkpoint truncates and a property outlives (R-111) */
        if (ledger == PHD_LEDGER_REPLACE_KEYED && count > 2 && resp_code(reply) >= 0 && g_inst[id] == i)
        {
            if (keep_keyed(i, line) != 0)
            {
                free(reply);
                reply = sup_resp(ERR_MEMORY_ALLOCATION);
            }
        }
    }
    /* a format whose worker has none of these: the daemon answers, and nothing goes to the worker but the property verbs
     * the format maps onto lines of the worker's own; mod-host sets no
     * JACK metadata, so an LV2 instance's node takes no label (the lv2-worker level of node_label is absent) */
    else if (!strcmp(word[0], OMX_VERB_NODE_LABEL))
        reply = sup_resp(ERR_INVALID_OPERATION);
    else if (!strcmp(word[0], OMX_VERB_TRACK_INFO))
    {
        char *kept = strdup(line);

        if (kept)
        {
            free(i->track_info);
            i->track_info = kept;
        }
        reply = sup_resp(kept ? SUCCESS : ERR_MEMORY_ALLOCATION);
    }
    else if (!strcmp(word[0], OMX_VERB_REMOTE_PAGES))
        reply = count != 2 ? sup_resp(ERR_INVALID_OPERATION) :
                format_at(i->fmt)->remote_pages ? format_at(i->fmt)->remote_pages(id) : sup_resp(0);
    else if (!strcmp(word[0], OMX_VERB_REMOTE_PAGE_GET) && format_at(i->fmt)->remote_page_get)
    {
        long page = count == 3 ? strtol(word[2], &end, 10) : -1;

        reply = count == 3 && !*end && end != word[2] && page >= 0 && page < INT_MAX ?
                format_at(i->fmt)->remote_page_get(id, (int)page) : sup_resp(ERR_INVALID_OPERATION);
    }
    else if (!strcmp(word[0], OMX_VERB_PARAM_INFO))
        reply = count == 3 ? format_at(i->fmt)->param_info(id, word[2]) : sup_resp(ERR_INVALID_OPERATION);
    else if (!strcmp(word[0], OMX_VERB_PROPERTY_LIST) && format_at(i->fmt)->property_list)
        reply = count == 2 ? format_at(i->fmt)->property_list(id) : sup_resp(ERR_INVALID_OPERATION);
    else if (!strcmp(word[0], OMX_VERB_PROPERTY_INFO) && format_at(i->fmt)->property_info)
    {
        long index = count == 3 ? strtol(word[2], &end, 10) : -1;

        reply = count == 3 && !*end && end != word[2] && index >= 0 && index <= INT_MAX ?
                format_at(i->fmt)->property_info(id, (int)index) : sup_resp(ERR_INVALID_OPERATION);
    }
    else if (!strcmp(word[0], OMX_VERB_PROPERTY_GET) && format_at(i->fmt)->property_get)
        reply = count == 3 ? format_at(i->fmt)->property_get(id, word[2]) : sup_resp(ERR_INVALID_OPERATION);
    else if (!strcmp(word[0], OMX_VERB_PROPERTY_SET) && format_at(i->fmt)->property_set)
        reply = count == 4 ? format_at(i->fmt)->property_set(id, word[2], word[3]) : sup_resp(ERR_INVALID_OPERATION);
    else if (phd_is_note_verb(word[0]))
        reply = sup_resp(OMX_REPLY_HOST_NOTES_BY_JACK_RESP);
    else if (!strcmp(word[0], OMX_VERB_PRESET_LIST) || !strcmp(word[0], OMX_VERB_PRESET_GET))
        reply = sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_PRESET_LIST_RESP);
    else
        reply = sup_resp(ERR_INVALID_OPERATION);
    free(word);
    free(copy);
    OMXC_POST(i || !reply || resp_code(reply) < 0);
    return reply;
}

void sup_after_reply(int id, const char *verb)
{
    instance_t *i = instance_of(id);

    OMXC_PRE(verb != NULL);
    if (i && i->w && i->w->state == W_UP && i->dirty &&
        (verb_is(verb, EFFECT_PRESET_LOAD) || verb_is(verb, EFFECT_PATCH_SET)))
    {
        if (!i->w->save_ms)
            i->w->save_ms = proc_now_ms();
        OMXC_POST(i->w->save_ms > 0);
    }
}

/* what is put goes after what the text holds; when memory runs out the text is freed, *buf is NULL, and every later put
 * does nothing, so a caller asks once, at the end */
static void put(char **buf, size_t *used, size_t *cap, const char *fmt, ...)
{
    va_list ap;
    int n;

    while (*buf)
    {
        va_start(ap, fmt);
        n = vsnprintf(*buf + *used, *cap - *used, fmt, ap);
        va_end(ap);
        if (n >= 0 && (size_t)n < *cap - *used)
        {
            *used += n;
            return;
        }
        {
            char *grown = realloc(*buf, *cap * 2);

            if (!grown)
                free(*buf);
            *buf = grown;
            *cap *= 2;
        }
    }
}

static int by_k(const void *a, const void *b)
{
    return (*(worker_t *const *)a)->k - (*(worker_t *const *)b)->k;
}

char *sup_worker_list(void)
{
    size_t used = 0, cap = 256;
    char *buf = malloc(cap);
    int n, m;
    worker_t **sorted = malloc((g_nworkers + 1) * sizeof(worker_t *));

    if (!buf || !sorted)
    {
        free(buf);
        free(sorted);
        return NULL;
    }
    memcpy(sorted, g_workers, g_nworkers * sizeof(worker_t *));
    qsort(sorted, g_nworkers, sizeof(worker_t *), by_k);
    put(&buf, &used, &cap, "resp %d", g_nworkers);
    for (n = 0; n < g_nworkers; n++)
    {
        worker_t *w = sorted[n];

        put(&buf, &used, &cap, " w%d:%d:%s:%s:", w->k, (int)w->pid, format_at(w->fmt)->name, g_state_states[w->state]);
        /* <core>: no worker is pinned to one core of its own (docs/placement.md), so the field is always none */
        put(&buf, &used, &cap, PHD_WORD_NONE ":");
        put(&buf, &used, &cap, "%s:%s:", w->thread_pool ? PHD_WORKER_POOL_ON : PHD_WORKER_POOL_QUALIFIED, w->place);
        if (!w->ninst)
            put(&buf, &used, &cap, PHD_WORD_NONE);
        for (m = 0; m < w->ninst; m++)
            put(&buf, &used, &cap, "%s%d%s", m ? "," : "", w->inst[m]->id, w->inst[m]->pin_refused ? PHD_WORKER_PIN_REFUSED : "");
    }
    free(sorted);
    return buf;
}

/**
 * @brief The state of an instance held bypassed (R-112), a name of PHD_INSTANCE_STATES: no-verdict while the check of its
 * plugin runs, the pin's refused while its verdict refuses the add (pins_refuses).
 *
 * PRE: i is not NULL. POST: NULL for an instance that is not bypassed, or that no worker holds for another reason.
 */
static const char *held_state(const instance_t *i)
{
    const char *state;

    OMXC_PRE(i != NULL);
    if (!i->bypassed)
        state = NULL;
    else if (unqualified(i->uri))
        state = PHD_INSTANCE_STATE_NO_VERDICT;
    else
        state = pins_refuses(i->uri) ? PHD_PIN_VERDICT_REFUSED : NULL;
    OMXC_POST(!state || i->bypassed);
    return state;
}

char *sup_instance_info(int id)
{
    instance_t *i = instance_of(id);
    const char *held;
    meta_t *m;
    char buffer[160];

    if (!i)
        return sup_resp(ERR_INSTANCE_NON_EXISTS);
    m = meta_of(id);
    if (!i->w)
    {
        /* held bypassed: no worker by design, so the true state, never the -503 of a worker that failed to start */
        if (!(held = held_state(i)))
            return refuse_worker(NULL);
        snprintf(buffer, sizeof(buffer), "resp 0 " PHD_WORD_NONE " 0 %s %d %d", held, m->crashes, m->quarantined);
        return strdup(buffer);
    }
    snprintf(buffer, sizeof(buffer), "resp 0 w%d %d %s %d %d", i->w->k, (int)i->w->pid, g_state_states[i->w->state],
             m->crashes, m->quarantined);
    OMXC_POST(resp_code(buffer) == SUCCESS);
    return strdup(buffer);
}

char *sup_history_get(const char *uri)
{
    char digest[PHD_SHA256_HEX_LEN + 1], *summary, *text;
    const char *bare_uri;

    format_of_uri(uri, &bare_uri);
    if (!history_available())
        return strdup("resp 0 " PHD_WORD_UNAVAILABLE);
    if (pins_digest(bare_uri, digest) != 0 || !(summary = history_summary(bare_uri, digest, utc_now())))
        return strdup("resp 0 " PHD_WORD_NONE);
    text = malloc(strlen(summary) + 8);
    if (text)
        sprintf(text, "resp 0 %s", summary);
    free(summary);
    return text ? text : sup_resp(ERR_MEMORY_ALLOCATION);
}

char *sup_history_clear(const char *uri)
{
    const char *bare_uri = uri;

    if (strcmp(uri, PHD_WORD_ALL))
        format_of_uri(uri, &bare_uri);
    return sup_resp(history_clear(bare_uri) == 0 ? SUCCESS : ERR_INVALID_OPERATION);
}

char *sup_reset(const char *which)
{
    int n, all = !which || !*which || !strcmp(which, PHD_WORD_ALL), found = 0, id;
    int64_t now = proc_now_ms();

    for (n = 0; n < g_nworkers; n++)
    {
        worker_t *w = g_workers[n];
        char name[16];

        snprintf(name, sizeof(name), "w%d", w->k);
        if (!all && strcmp(which, name))
            continue;
        found = 1;
        w->ndeaths = 0;
        if (w->state == W_GIVEN_UP)
        {
            w->state = W_BACKOFF;
            w->next_try_ms = now;
        }
    }
    if (all)
        for (id = 0; id < MAX_INSTANCE; id++)
            g_meta[id].ndeaths = 0;
    return sup_resp(all || found ? SUCCESS : OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_WORKER_RESP);
}

char *sup_quarantine_clear(const char *which)
{
    int id;

    assert(which != NULL);
    if (!strcmp(which, PHD_WORD_ALL))
    {
        for (id = 0; id < MAX_INSTANCE; id++)
        {
            /* the plans that held a member back for its quarantine are made again, by the tick */
            if (g_meta[id].quarantined)
                plans_replan_for(id);
            g_meta[id].quarantined = 0;
        }
        for (id = 0; id < MAX_INSTANCE; id++)
        {
            int k;

            if (g_chain[id])
                g_chain[id]->rejoin = 1;
            for (k = 0; g_plan[id] && k < g_plan[id]->nseg; k++)
                g_plan[id]->seg[k]->rejoin = 1;
        }
        for (id = 0; id < g_nrsegs; id++)
            g_rsegs[id]->rejoin = 1;
        return sup_resp(SUCCESS);
    }
    {
        char *end;
        long v = strtol(which, &end, 10);

        /* the instance is a whole number: a word atoi reads as 0, or 5x as 5, is no instance */
        if (!*which || *end)
            return sup_resp(ERR_INVALID_OPERATION);
        id = v < 0 || v >= MAX_INSTANCE ? -1 : (int)v;
    }
    if (id < 0 || id >= MAX_INSTANCE || (!g_inst[id] && !g_meta[id].quarantined))
        return sup_resp(ERR_INSTANCE_NON_EXISTS);
    if (meta_of(id)->quarantined)
        plans_replan_for(id);
    meta_of(id)->quarantined = 0;
    /* a chain's member goes back to its chain: the tick gathers the chain again */
    if (g_inst[id] && g_inst[id]->chain)
        g_inst[id]->chain->rejoin = 1;
    return sup_resp(SUCCESS);
}

/** the bypassed inserts looked at again after a verb changed the pins.
 * PRE: none is being promoted (the main thread, no verb of its own running inside a promotion).
 * POST: the same; each insert its pin now admits is live, the others stay bypassed. */
void sup_pins_applied(void)
{
    OMXC_PRE(!g_promoting);
    (void)bypassed_promote(NULL);
    OMXC_POST(!g_promoting);
}

/** pin_accept: the plugin's files as they are now are its pin, and its bypassed inserts are added.
 * PRE: uri is not NULL.
 * POST: the reply, malloc'd: success, the pin store's refusal, or the code of the add of an insert of it that was
 * refused, which stays bypassed; NULL only when memory runs out. */
char *sup_pin_accept(const char *uri)
{
    const char *fwd;
    char *reply;
    int fmt, rc;

    OMXC_PRE(uri != NULL);
    fmt = format_of_uri(uri, &fwd);
    if (!g_conf.require_pins || !conf_pins_first_use(&g_conf))
        return sup_resp(ERR_INVALID_OPERATION);
    rc = pins_accept(format_at(fmt), fwd, search_of(fmt));
    if (rc == SUCCESS)
        rc = bypassed_promote(fwd);
    reply = rc == SUCCESS ? sup_resp(rc) : sup_resp_why(rc, pins_why(fwd, rc));
    OMXC_POST(reply == NULL || resp_code(reply) == rc);
    return reply;
}

/* the running instances against the pins just read: one the new pins refuse is not stopped, its worker holds it as it
 * did; it is logged here and marked in worker_list until a pin that holds it is read */
static void pins_recheck(void)
{
    int n, m;

    for (n = 0; n < g_nworkers; n++)
        for (m = 0; m < g_workers[n]->ninst; m++)
        {
            instance_t *i = g_workers[n]->inst[m];
            const char *layout = NULL;
            int code = pins_check(format_at(i->fmt), i->uri, search_of(i->fmt), &layout);

            if (code != SUCCESS && !i->pin_refused)
                fprintf(stderr, "plugin-hostd: instance %d (%s): the reloaded pins refuse it (resp %d); it keeps running\n",
                        i->id, i->uri, code);
            i->pin_refused = code != SUCCESS;
        }
}

/** pin_reload: the pins read again, the live instances held against them, the bypassed inserts they admit added.
 * PRE: none is being promoted.
 * POST: the same; the reply is malloc'd: success, or invalid-operation when pins are not required. */
char *sup_pin_reload(void)
{
    OMXC_PRE(!g_promoting);
    if (!g_conf.require_pins)
        return sup_resp(ERR_INVALID_OPERATION);
    pins_reload();
    pins_recheck();
    (void)bypassed_promote(NULL);
    OMXC_POST(!g_promoting);
    return sup_resp(SUCCESS);
}

/** the pins read again when they changed; supervisor.h says more.
 * PRE: none.
 * POST: 1 when they were read, only while pins are required, else 0. */
int sup_pins_poll(void)
{
    /* a reload reads the store back: not while a write of it waits, or it would read the older one; the next tick looks */
    const int read = g_conf.require_pins && !writer_busy() && pins_changed();

    if (read)
        free(sup_pin_reload());
    OMXC_POST(!read || g_conf.require_pins);
    return read;
}

/** the store looked at again when a check the daemon asked for has ended, as before an add, so that the insert that waits
 * for it goes live: by its verdict, or alone when the check left none and the plugin did not crash it; one that was refused
 * is tried again. Nothing is read, and no file is asked for, on any other tick (the owner's ruling of 2026-12-03).
 * PRE: none is being promoted.
 * POST: the same; a look that had to wait for a write of the pins stays due. */
void sup_check_ended(void)
{
    static int due, over;

    OMXC_PRE(!g_promoting);
    if (qualify_answer_landed())
        due = 1;
    if (qualify_wait_over())
        due = over = 1;
    if (due && !writer_busy())
    {
        due = 0;
        /* a store that did not change was not read, and says nothing of an insert whose wait is over or that was refused */
        if (!sup_pins_poll() && (over || held_refused(NULL)))
            (void)bypassed_promote(NULL);
        over = 0;
    }
    OMXC_POST(!g_promoting);
}

char *sup_policy_set(const char *format, const char *place)
{
    int f;

    if (!valid_place(place))
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    if (!strcmp(format, PHD_FORMAT_ANY))
    {
        for (f = 0; f < formats_count(); f++)
            snprintf(g_policy[f], sizeof(g_policy[f]), "%s", place);
        return sup_resp(SUCCESS);
    }
    f = format_by_name(format);
    if (f < 0)
        return sup_resp(ERR_INVALID_OPERATION);
    snprintf(g_policy[f], sizeof(g_policy[f]), "%s", place);
    return sup_resp(SUCCESS);
}

char *sup_lv2_worker_set(const char *uri, const char *worker)
{
    const char *fwd;

    format_of_uri(uri, &fwd);
    return sup_resp(lv2_worker_pick(fwd, worker) != 0 ? ERR_INVALID_OPERATION : SUCCESS);
}

char *sup_pool_config(const char *name, int max)
{
    int n;

    if (!phd_pool_name_valid(name))
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    if (max < 1)
        return sup_resp(ERR_INVALID_OPERATION);
    for (n = 0; n < g_npools; n++)
        if (!strcmp(g_pools[n].name, name))
        {
            g_pools[n].max = max;
            return sup_resp(SUCCESS);
        }
    if (g_npools == POOL_NAMES)
        return sup_resp(ERR_INVALID_OPERATION);
    snprintf(g_pools[g_npools].name, sizeof(g_pools[g_npools].name), "%s", name);
    g_pools[g_npools++].max = max;
    return sup_resp(SUCCESS);
}

char *sup_worker_env(const char *format, const char *cpus, const char *nice)
{
    int f, lo = 0, hi = formats_count() - 1, n, nice_value = 0;
    worker_env_t env;
    size_t i;

    if (strcmp(format, PHD_FORMAT_ANY))
    {
        lo = hi = format_by_name(format);
        if (lo < 0)
            return sup_resp(ERR_INVALID_OPERATION);
    }
    for (i = 0; strcmp(cpus, PHD_WORD_NONE) && i < strlen(cpus); i++)
        if (!((cpus[i] >= '0' && cpus[i] <= '9') || cpus[i] == ',' || cpus[i] == '-'))
            return sup_resp(ERR_INVALID_OPERATION);
    if (strcmp(nice, PHD_WORD_NONE))
    {
        char *end;
        long v = strtol(nice, &end, 10);

        /* a nice is a whole number from -20 to 19: a word is not nice 0 */
        if (!*nice || *end || v < -20 || v > 19)
            return sup_resp(ERR_INVALID_OPERATION);
        nice_value = (int)v;
    }
    if (strlen(cpus) >= sizeof(env.cpus))
        return sup_resp(ERR_INVALID_OPERATION);
    for (f = lo; f <= hi; f++)
    {
        if (strcmp(cpus, PHD_WORD_NONE))
        {
            /* the format's workers run on these cpus now: the policy no longer places them */
            snprintf(g_env[f].cpus, sizeof(g_env[f].cpus), "%s", cpus);
        }
        if (strcmp(nice, PHD_WORD_NONE))
            g_env[f].nice = nice_value;
        for (n = 0; n < g_nworkers; n++)
            if (g_workers[n]->fmt == f && g_workers[n]->state == W_UP)
            {
                proc_apply_env(g_workers[n]->pid, &g_env[f]);
                proc_env_report(g_workers[n]->pid, &g_env[f]);
            }
    }
    return sup_resp(SUCCESS);
}

/* ---------------------------------------------------------------- chains */

/**
 * @brief An instance out of the process that runs it; the daemon's books keep it where it was.
 *
 * PRE: w is up; id is an instance's number, 0 to MAX_INSTANCE - 1.
 * POST: the worker answered the remove and is up, or it died on it, its death handled (w may be gone); 1 or 0 for that.
 */
static int worker_removes(worker_t *w, int id)
{
    char line[32], *reply = NULL;
    int rc;

    OMXC_PRE(w != NULL && w->state == W_UP && id >= 0 && id < MAX_INSTANCE);
    snprintf(line, sizeof(line), EFFECT_REMOVE, id);
    rc = proc_rpc(&g_conf, w->pid, w->fd, line, &reply);
    free(reply);
    if (rc != RPC_OK)
        on_death(w, -1);
    OMXC_POST(rc != RPC_OK || w->state == W_UP);
    return rc == RPC_OK;
}

/**
 * @brief An instance leaves the worker it is in, which is told to remove it once its state is saved; the worker is
 * retired when it holds no one else.
 *
 * PRE: i is not NULL.
 * POST: i is in no worker.
 */
static void evict(instance_t *i)
{
    worker_t *w = (OMXC_PRE(i != NULL), i->w);
    int removed = 0;

    /* a bypassed insert is in no worker */
    if (!w)
        return;

    if (w->state == W_UP)
        checkpoint(w);
    w = i->w;
    if (w->state == W_UP)
    {
        removed = worker_removes(w, i->id);
        w = i->w;
    }
    relay_instance_gone(i->id);
    worker_detach(w, i);
    if (w->ninst == 0 && removed)
        worker_let_go(w);
    else if (w->ninst == 0)
        worker_retire(w);
    OMXC_POST(i->w == NULL);
}

/* an instance into a fresh worker of its own, started now */
static void to_own(instance_t *i)
{
    worker_t *own;

    if (!i->w)
        return;
    own = worker_new(i->fmt, PHD_PLACE_OWN);

    /* no memory for a new worker: it goes on running where it is */
    if (!own)
    {
        fprintf(stderr, "plugin-hostd: out of memory, instance %d stays in worker %d\n", i->id, i->w ? i->w->k : -1);
        return;
    }
    evict(i);
    worker_attach(own, i);
    respawn(own);
}

/* an instance that the checkpoint of its eviction found quarantined (its worker died saving its state): it is in no
 * worker, and goes where a quarantined instance goes, a worker of its own that starts after the backoff */
static void park_quarantined(instance_t *i, worker_t *own)
{
    if (worker_join(own) != 0)
        fprintf(stderr, "plugin-hostd: out of memory, instance %d has no worker until it is removed or cleared\n", i->id);
    worker_attach(own, i);
    own->state = W_BACKOFF;
    own->backoff_ms = g_conf.backoff_base_ms;
    own->next_try_ms = proc_now_ms() + g_conf.backoff_base_ms;
}

/* the chain's members that are not quarantined, gathered in order in one new worker and replayed there. The memory
 * comes first: a member moves only when it has somewhere to go, so when memory runs out, -1, each stays where it runs and
 * the tick tries again */
static int chain_form(chain_t *c)
{
    char place[48], word[24];
    worker_t *w = NULL;
    int n, wanted = 0, short_of_memory = 0;

    chain_forming(c);
    chain_word(c, word, sizeof(word));
    snprintf(place, sizeof(place), PHD_PLACE_CHAIN_PREFIX "%s", word);
    for (n = 0; n < c->n; n++)
        wanted += g_inst[c->ids[n]] && !meta_of(c->ids[n])->quarantined;
    if (wanted)
    {
        w = worker_new(chain_row_of(c->ids, c->n), place);
        if (w && worker_reserve(w, wanted) != 0)
        {
            worker_free(w);
            w = NULL;
        }
        if (!w)
        {
            chain_stall_note(c, -1, "memory", ERR_MEMORY_ALLOCATION);
            c->rejoin = 1;
            return -1;
        }
        w->pool = 1;
        if (worker_take_chain(w, c) != 0)
        {
            worker_free(w);
            chain_stall_note(c, -1, "memory", ERR_MEMORY_ALLOCATION);
            c->rejoin = 1;
            return -1;
        }
    }
    for (n = 0; n < c->n; n++)
    {
        instance_t *i = g_inst[c->ids[n]];
        worker_t *spare;

        if (!i || meta_of(i->id)->quarantined)
            continue;
        /* evict can find the member quarantined, and then it needs a worker of its own */
        spare = worker_alloc(i->fmt, PHD_PLACE_OWN);
        if (!spare)
        {
            short_of_memory = 1;
            continue;
        }
        evict(i);
        /* its worker may have died in the checkpoint evict took, and quarantined it */
        if (meta_of(i->id)->quarantined)
        {
            park_quarantined(i, spare);
            continue;
        }
        worker_unused(spare);
        worker_attach(w, i);
    }
    if (c->w && c->w != w)
        worker_drop_chain(c->w, c);
    /* every member was found quarantined on its way, or had no memory to move */
    if (w && !w->ninst)
    {
        worker_drop_chain(w, c);
        worker_free(w);
        w = NULL;
    }
    c->w = w;
    c->rejoin = short_of_memory;
    if (w)
        respawn(w);
    return 0;
}

/**
 * @brief Whether a chain declared again takes its new order (c->ids) in the worker that runs it now: that worker is up, no
 * rejoin is pending, and every member that joins it is in a worker that is up, to save its state, is of a format whose
 * world the running worker need not be started again for, and may run beside the other chains that worker runs.
 *
 * PRE: c is not NULL and every id of it is an instance.
 * POST: 0 or 1; 1 only with c->w up. Nothing is changed.
 */
static int chain_in_place(const chain_t *c)
{
    int k;

    OMXC_PRE(c != NULL);
    if (!c->w || c->w->state != W_UP || c->rejoin)
        return 0;
    /* the running worker's CLAP thread pool is fixed at its start: members that change it need a worker of their own */
    if (chain_wants_pool(c) != c->w->thread_pool)
        return 0;
    for (k = 0; k < c->n; k++)
    {
        instance_t *i = g_inst[c->ids[k]];

        if (i->w == c->w || meta_of(i->id)->quarantined)
            continue;
        if (!i->w || i->w->state != W_UP || format_at(i->fmt)->narrow_world || beside_other_chains(c->w, i->uri))
            return 0;
    }
    OMXC_POST(c->w->state == W_UP);
    return 1;
}

/**
 * @brief The members of a chain its worker holds, put in the chain's order into the places they have among the worker's
 * instances: a packed worker runs the chains of other racks too, and their members keep the places they have.
 *
 * PRE: c has a worker, and every member of c it holds is in its list of instances.
 * POST: the list holds the instances it held, each once, the members of c in c's order.
 */
static void chain_reorder(const chain_t *c)
{
    worker_t *w = c->w;
    int k, n = 0;

    OMXC_PRE(w != NULL);
    for (k = 0; k < c->n; k++)
    {
        instance_t *i = g_inst[c->ids[k]];

        if (i->w != w)
            continue;
        while (n < w->ninst && w->inst[n]->chain != c)
            n++;
        OMXC_POST(n < w->ninst);
        w->inst[n++] = i;
    }
}

/**
 * @brief The members of a chain that joins another one in the same worker, out of the chain the worker runs them in: it
 * takes no line that names a member of another chain. Their state is saved, then each is removed there, the last first,
 * so none behind it is given a client of its own on the way. The daemon's books keep them in w, for the replay.
 *
 * PRE: c's worker is up; out holds n of its instances, at least one, in their chain's order.
 * POST: 1 when that worker is up and runs none of them; 0 when it died, its death handled.
 */
static int chain_let_go(const chain_t *c, instance_t **out, int n)
{
    worker_t *w = c->w;
    int k = n, up;

    OMXC_PRE(w != NULL && w->state == W_UP && out != NULL && n > 0);
    checkpoint(w);
    /* a worker freed by its death is no chain's any more, so c is asked first */
    for (up = c->w == w && w->state == W_UP; up && k > 0; k--)
    {
        up = worker_removes(w, out[k - 1]->id);
        relay_instance_gone(out[k - 1]->id);
    }
    OMXC_POST(!up || k == 0);
    return up;
}

/**
 * @brief A chain's new order in the worker that runs it: each member that joins leaves its worker, or the chain it was in
 * there, and is replayed into this one (its add, then the order, then its state alone, its ledger and its connections);
 * no other member is restarted.
 *
 * PRE: chain_in_place(c): the chain's worker is up. join has room for c's members and holds the nj of them that this
 *      worker runs in another chain, in its order.
 * POST: 0 when the worker was given the order and the members that join, its instances of other chains as they were, or
 *       died on them, its death handled; -1 when memory ran out, no member moved and c->rejoin set.
 */
static int chain_update(chain_t *c, instance_t **join, int nj)
{
    worker_t *w = c->w;
    char msg[PATH_MAX + 16], dir[PATH_MAX];
    int k, rc;

    OMXC_PRE(w != NULL && w->state == W_UP && join != NULL && nj >= 0 && nj <= c->n);
    chain_forming(c);
    /* the memory comes first: nothing has moved */
    if (worker_reserve(w, w->ninst + c->n) != 0)
    {
        c->rejoin = 1;
        return -1;
    }
    /* died on it: all are gathered in a worker of their own, as when it had not been up */
    if (nj && !chain_let_go(c, join, nj))
        return chain_form(c);
    for (k = 0; k < c->n; k++)
    {
        instance_t *i = g_inst[c->ids[k]];
        worker_t *spare;

        if (i->w == w || meta_of(i->id)->quarantined)
            continue;
        /* evict can find the member quarantined, and then it needs a worker of its own */
        spare = worker_alloc(i->fmt, PHD_PLACE_OWN);
        if (!spare)
        {
            c->rejoin = 1;
            continue;
        }
        evict(i);
        /* its worker may have died in the checkpoint evict took, and quarantined it: it is not replayed here */
        if (meta_of(i->id)->quarantined)
        {
            park_quarantined(i, spare);
            continue;
        }
        worker_unused(spare);
        worker_attach(w, i);
        join[nj++] = i;
    }
    chain_reorder(c);
    for (k = 0; k < nj; k++)
        if (replay_add(w, join[k]) < 0)
            goto out;
    if (chain_order_send(w) != RPC_OK)
    {
        on_death(w, -1);
        goto out;
    }
    for (k = 0; k < nj; k++)
        if (!join[k]->unreplayed && join[k]->ckpt_ns && ckpt_alone(join[k]->id, dir, sizeof(dir)))
        {
            snprintf(msg, sizeof(msg), STATE_LOAD, dir);
            rc = replay_line(w, msg);
            rm_tree(dir);
            if (rc != RPC_OK)
            {
                on_death(w, join[k]->id);
                goto out;
            }
        }
    for (k = 0; k < nj; k++)
        if (!join[k]->unreplayed && replay_tail(w, join[k]) < 0)
            goto out;
    for (k = 0; k < nj; k++)
    {
        if (join[k]->unreplayed)
            continue;
        if (replay_conns(w, join[k]) < 0)
            goto out;
        event(PHD_EVENT_INSTANCE_RESTORED_FMT, join[k]->id, w->k);
    }
    if (!c->refused)
        chain_formed(w);
out:
    OMXC_POST(nj <= c->n);
    return 0;
}

/**
 * @brief Whether an instance may be in no chain: under first-use, one with no verdict that lets it share. A plugin of any
 * format that has none, and that the operator did not accept, was never checked: it runs alone (#212). A chain's worker sees
 * the union of its members' worlds, so the pin of a format that pins in a world of its own holds there, judged by
 * chain_world_found: only an isolated or a refused verdict keeps it alone (#176, #211). A plugin whose pin grants the CLAP
 * thread pool may share a chain: its worker then has the pool (#355). So may one that is isolated for real-time faults only
 * (pin_own_chain); one that crashed in its chain is still a member of it, in a worker of its own while it is quarantined.
 *
 * PRE: i is an instance of the table.
 * POST: 0 or 1; 0 while require_pins is off. Nothing is changed.
 */
static int must_run_own(const instance_t *i)
{
    const char *verdict = (OMXC_PRE(i != NULL), pins_verdict(i->uri));
    int own;

    own = !pins_in_process(i->uri) &&
          (!format_at(i->fmt)->pinned_own_only || (verdict && (!strcmp(verdict, PHD_PIN_VERDICT_ISOLATED) ||
                                                              !strcmp(verdict, PHD_PIN_VERDICT_REFUSED)))) &&
          !(i->chain ? pins_own_chain(i->uri) : pin_own_chain(i->uri));
    own = g_conf.require_pins && conf_pins_first_use(&g_conf) && (own || unqualified(i->uri));
    OMXC_POST(!own || g_conf.require_pins);
    return own;
}

/* whether a world holding the m uris of the row can be built for one worker, or none needs building */
static int world_found(int row, const char **uris, int m)
{
    const format_t *f = format_at(row);
    char dir[PATH_MAX], *world;
    int found;

    if (!g_conf.require_pins || !f->pinned_own_only)
        return 1;
    if (!f->narrow_world)
        return 0;
    snprintf(dir, sizeof(dir), "%s/world-check", g_root);
    world = f->narrow_world(&g_conf, dir, uris, m);
    rm_tree(dir);
    found = world != NULL;
    free(world);
    return found;
}

/* while require_pins is on, a chain whose worker's row pins in a world of its own forms only if the row can narrow the
 * worker's world to the union of its members of that row: it is built once in a scratch directory, every one found.
 * -1 when memory runs out */
static int chain_world_found(const int *ids, int n)
{
    int row = chain_row_of(ids, n);
    const format_t *f = format_at(row);
    const char **uris;
    int k, m = 0, found;

    if (!g_conf.require_pins || !f->pinned_own_only)
        return 1;
    if (!f->narrow_world)
        return 0;
    uris = malloc(n * sizeof(char *));
    if (!uris)
        return -1;
    for (k = 0; k < n; k++)
        if (g_inst[ids[k]]->fmt == row)
            uris[m++] = g_inst[ids[k]]->uri;
    found = world_found(row, uris, m);
    free(uris);
    return found;
}

/**
 * @brief Whether the instances can be one chain, of members that are in no chain, in c (NULL for a new one) or in from
 * (the chain that joins c, NULL for none); nothing moves.
 *
 * PRE: ids holds n ids, n at least PHD_CHAIN_MEMBERS_MIN.
 * POST: SUCCESS, or the code the chain verb refuses them with.
 */
static int chain_takes(const int *ids, int n, const chain_t *c, const chain_t *from)
{
    int k, m, found;

    OMXC_PRE(ids != NULL && n >= PHD_CHAIN_MEMBERS_MIN);
    for (k = 0; k < n; k++)
    {
        instance_t *i = instance_of(ids[k]);

        if (!i)
            return OMX_REPLY_PLUGIN_HOSTD_CHAIN_UNKNOWN_INSTANCE_RESP;
        for (m = 0; m < k; m++)
            if (ids[m] == ids[k])
                return OMX_REPLY_PLUGIN_HOSTD_CHAIN_DUPLICATE_RESP;
        if (i->chain && i->chain != c && i->chain != from)
            return OMX_REPLY_PLUGIN_HOSTD_CHAIN_INSTANCE_BUSY_RESP;
        /* a member of a rack with ports=member goes where its rack puts it, one that runs own now too */
        if (in_rack_ports(i->id) && !(c && c->client[0] && c->id == g_rack_of[i->id] - 1))
            return OMX_REPLY_PLUGIN_HOSTD_CHAIN_INSTANCE_BUSY_RESP;
        if (!chain_rows_together(i->fmt, g_inst[ids[0]]->fmt))
            return OMX_REPLY_PLUGIN_HOSTD_CHAIN_MIXED_FORMAT_RESP;
        if (must_run_own(i))
            return OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    }
    found = chain_world_found(ids, n);
    if (found < 0)
        return ERR_MEMORY_ALLOCATION;
    if (!found)
        return OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    OMXC_POST(k == n);
    return SUCCESS;
}

/**
 * @brief The members of a chain and their order, new: a member left out goes back to a worker of its own, one that is new
 * joins the chain's worker, from (NULL for none) is forgotten with its members in c.
 *
 * PRE: c is a chain of the tables; chain_takes(ids, n, c, from); rack is the rack whose chains are numbered again in its
 *      order before anything starts, -1 for a chain that keeps its number.
 * POST: SUCCESS; ERR_MEMORY_ALLOCATION with nothing moved, or with the chain the tick's to form again; or
 *       placement-invalid when the worker refused the chain, which then ended. c may be gone after it.
 */
static int chain_declare(chain_t *c, chain_t *from, const int *ids, int n, int rack)
{
    int *held, k, m, id, rc, nj = 0;
    instance_t **join;

    OMXC_PRE(c != NULL && c != from && ids != NULL && n >= PHD_CHAIN_MEMBERS_MIN);
    /* the memory comes first: nothing has moved. The copy too: ids may be c's own */
    held = malloc(n * sizeof(int));
    join = malloc(n * sizeof(instance_t *));
    if (!held || !join)
    {
        free(held);
        free(join);
        return ERR_MEMORY_ALLOCATION;
    }
    memcpy(held, ids, n * sizeof(int));
    id = c->id;
    /* the ones that join and are in c's worker already, before from is forgotten: the worker runs them as another chain */
    for (k = 0; c->w && k < n; k++)
        if (g_inst[held[k]]->w == c->w && g_inst[held[k]]->chain != c)
            join[nj++] = g_inst[held[k]];
    if (from)
        chain_free(from);
    /* a member the new order leaves out goes back to a worker of its own */
    for (k = 0; k < c->n; k++)
    {
        instance_t *i = g_inst[c->ids[k]];

        for (m = 0; m < n && held[m] != c->ids[k]; m++)
            ;
        if (m < n || !i)
            continue;
        i->chain = NULL;
        if (c->w && i->w == c->w)
            to_own(i);
    }
    free(c->ids);
    c->ids = held;
    c->n = n;
    for (k = 0; k < n; k++)
        g_inst[held[k]]->chain = c;
    if (rack >= 0)
        rack_order(rack);
    /* a chain with no memory to form yet is the tick's to try again */
    rc = (chain_in_place(c) ? chain_update(c, join, nj) : chain_form(c)) == 0 ? SUCCESS : ERR_MEMORY_ALLOCATION;
    free(join);
    /* the worker may have died forming it, and the chain have gone with its members */
    if ((g_chain[id] == c || rack_segment_listed(c)) && c->refused)
    {
        chain_refused(c);
        rc = OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    }
    OMXC_POST(rc <= SUCCESS);
    return rc;
}

/**
 * @brief The chain verb; supervisor.h says more.
 *
 * PRE: ids holds n ids.
 * POST: a malloc'd reply, or NULL when memory ran out; a refused chain leaves the chain of that number as it was.
 */
char *sup_chain(int id, const int *ids, int n)
{
    chain_t *c = (id >= 0 && id < MAX_INSTANCE) ? g_chain[id] : NULL;
    int rc;

    OMXC_PRE(ids != NULL);
    if (id < 0 || id >= MAX_INSTANCE || n < PHD_CHAIN_MEMBERS_MIN || rack_ports(id))
        return sup_resp(ERR_INVALID_OPERATION);
    if ((rc = chain_takes(ids, n, c, NULL)) != SUCCESS)
        return sup_resp(rc);
    if (!c)
    {
        c = calloc(1, sizeof(chain_t));
        if (!c)
            return sup_resp(ERR_MEMORY_ALLOCATION);
        c->id = c->wire = id;
        chain_slot(id, c);
        g_nchains++;
    }
    rc = chain_declare(c, NULL, ids, n, -1);
    /* no memory for its members: the chain made for them is forgotten */
    if (rc == ERR_MEMORY_ALLOCATION && g_chain[id] && !g_chain[id]->n)
        chain_free(g_chain[id]);
    OMXC_POST(!g_chain[id] || g_chain[id]->n > 0);
    return sup_resp(rc);
}

/* the chain is forgotten, each member in a worker of its own */
static void chain_end(chain_t *c)
{
    int k;

    for (k = 0; k < c->n; k++)
    {
        instance_t *i = g_inst[c->ids[k]];

        if (!i)
            continue;
        i->chain = NULL;
        /* one already alone, quarantined or split, stays where it is */
        if (c->w && i->w == c->w)
            to_own(i);
    }
    chain_free(c);
}

/* the worker would not run the chain as one (its stderr says why): every member had a client of its own in it, which
 * the chain's place does not say. So the chain ends as chain_clear ends it, and nothing is left to read as formed */
static void chain_refused(chain_t *c)
{
    char word[24];

    chain_word(c, word, sizeof(word));
    fprintf(stderr, "plugin-hostd: chain %s: its worker refused it (resp %d); each member runs in a worker of its own\n", word,
            c->refused);
    event(PHD_EVENT_CHAIN_REFUSED_FMT, word, c->refused);
    chain_end(c);
}

/**
 * @brief The chain_clear verb; supervisor.h says more.
 *
 * PRE: none.
 * POST: a malloc'd reply, or NULL when memory ran out; on resp 0 no chain has the number.
 */
char *sup_chain_clear(int id)
{
    chain_t *c = (id >= 0 && id < MAX_INSTANCE) ? g_chain[id] : NULL;

    /* the chain of a rack with ports=member is the rack's: its members are placed one by one */
    if (rack_ports(id))
        return sup_resp(ERR_INVALID_OPERATION);
    if (!c)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_CHAIN_RESP);
    chain_end(c);
    OMXC_POST(!g_chain[id]);
    return sup_resp(SUCCESS);
}

char *sup_chain_get(int id)
{
    chain_t *c = (id >= 0 && id < MAX_INSTANCE) ? g_chain[id] : NULL;
    size_t used = 0, cap = 64;
    char *buf;
    int k, any = 0;

    if (!c)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_CHAIN_RESP);
    buf = malloc(cap);
    if (!buf)
        return NULL;
    if (c->w)
        put(&buf, &used, &cap, "resp 0 w%d ", c->w->k);
    else
        put(&buf, &used, &cap, "resp 0 " PHD_WORD_NONE " ");
    for (k = 0; k < c->n; k++)
        put(&buf, &used, &cap, "%s%d", k ? "," : "", c->ids[k]);
    put(&buf, &used, &cap, " ");
    /* a worker waiting to restart runs none of its members */
    for (k = 0; c->w && c->w->state == W_UP && !c->refused && k < c->w->ninst; k++)
        if (!c->w->inst[k]->unreplayed)
            put(&buf, &used, &cap, "%s%d", any++ ? "," : "", c->w->inst[k]->id);
    if (!any)
        put(&buf, &used, &cap, PHD_WORD_NONE);
    return buf;
}

/* ---------------------------------------------------------------- plans */

/* the id the qualification records name a plugin by: the CLAP id after the '#' of clap:<path>#<id>, else the uri */
static const char *record_id(const char *uri)
{
    const char *hash = strrchr(uri, '#');

    return hash ? hash + 1 : uri;
}

/* What the planner is told of the history of a plugin: the verdicts and the solo cost of its record on this host
 * class, by the rules of src/history.c, and a crash the daemon has seen itself, a quarantine, which no record of a
 * history that is off or blocked can hold. NULL for neither: a plugin with no history is judged by its pin alone. */
static const planner_history_t *plan_history(const char *uri, int quarantined, planner_history_t *h)
{
    char digest[PHD_SHA256_HEX_LEN + 1];
    const history_rec_t *r = pins_digest(uri, digest) == 0 ? history_find(uri, digest) : NULL;
    int any = 0;

    memset(h, 0, sizeof(*h));
    h->cpu_p95_solo = PLANNER_COST_UNKNOWN;
    if (r)
    {
        h->crashed = history_crashed(r, utc_now());
        h->raises_xruns = history_raises_xruns(r);
        /* percent of one core in the record, a fraction of one in the plan; none while it never ran alone */
        if (r->windows_solo > 0)
            h->cpu_p95_solo = r->cpu_p95_solo / 100.0;
        any = 1;
    }
    if (quarantined)
    {
        h->crashed = 1;
        any = 1;
    }
    return any ? h : NULL;
}

/**
 * @brief What a pin's verdict is to the planner. A grant of the CLAP thread pool keeps no plugin alone: its segment's
 * worker has the pool (#355).
 *
 * PRE: uri is not NULL.
 * POST: a PLANNER_PIN_*; PLANNER_PIN_OWN_CHAIN only where pin_own_chain says so. Nothing is changed.
 */
static int plan_pin(const char *uri)
{
    const char *verdict = (OMXC_PRE(uri != NULL), pins_verdict(uri));
    int pin;

    if (!verdict)
        pin = PLANNER_PIN_NONE;
    else if (!strcmp(verdict, PHD_PIN_VERDICT_IN_PROCESS))
        pin = PLANNER_PIN_IN_PROCESS;
    else if (!strcmp(verdict, PHD_PIN_VERDICT_ISOLATED))
        pin = pin_own_chain(uri) ? PLANNER_PIN_OWN_CHAIN : PLANNER_PIN_ISOLATED;
    else if (!strcmp(verdict, PHD_PIN_VERDICT_REFUSED))
        pin = PLANNER_PIN_REFUSED;
    else
        pin = PLANNER_PIN_NO_VERDICT;
    OMXC_POST(verdict || pin == PLANNER_PIN_NONE);
    return pin;
}

/**
 * @brief The rate the planner reads its figures at: the running server's, through the daemon's own client
 * (docs/planner.md 7(e)); the settings' group_rate when there is no server to read it from.
 *
 * PRE: none.
 * POST: the server's rate while the observer is open, else group_rate; nothing is written.
 */
static int plan_rate(void)
{
    int rate = observe_rate();

    if (rate <= 0)
        rate = g_conf.group_rate;
    OMXC_POST(!(observe_rate() > 0) || rate > 0);
    return rate;
}

/**
 * @brief The quantum the planner reads its figures at, as plan_rate reads the rate; group_quantum with no server.
 *
 * PRE: none.
 * POST: the server's quantum while the observer is open, else group_quantum; nothing is written.
 */
static int plan_quantum(void)
{
    int quantum = observe_quantum();

    if (quantum <= 0)
        quantum = g_conf.group_quantum;
    OMXC_POST(!observe_open() || quantum > 0);
    return quantum;
}

/**
 * @brief The deadline: PHD_DEADLINE_MAX_PERCENT of the period, a declaration and never a setting.
 *
 * PRE: none.
 * POST: a fraction of one core, above 0 and at most 1; nothing is written.
 */
static double plan_deadline(void)
{
    double deadline = PHD_DEADLINE_MAX_PERCENT / 100.0;

    OMXC_POST(deadline > 0 && deadline <= 1);
    return deadline;
}

/**
 * @brief The cost the planner reads for a plugin: its record's 95th percentile at the planner's rate and quantum.
 *
 * PRE: uri is not NULL; the store is open (g_qual), or there is none.
 * POST: a fraction of one core, 0 or more, or PLANNER_COST_UNKNOWN for none; nothing is written.
 */
static double plan_cost(const char *uri)
{
    int rate = plan_rate(), quantum = plan_quantum();
    double cost;

    OMXC_PRE(uri != NULL);
    cost = rate > 0 && quantum > 0 ? qualcost_read(g_qual, record_id(uri), rate, quantum) : PLANNER_COST_UNKNOWN;
    if (cost < 0)
        cost = PLANNER_COST_UNKNOWN;
    OMXC_POST(cost >= 0 || cost == PLANNER_COST_UNKNOWN);
    return cost;
}

/**
 * @brief The median the planner reads for a plugin: its record's block median at the planner's rate and quantum.
 *
 * PRE: uri is not NULL; the store is open (g_qual), or there is none.
 * POST: a fraction of one core as plan_cost counts it, 0 or more, or PLANNER_COST_UNKNOWN for none; nothing is written.
 */
static double plan_median(const char *uri)
{
    int rate = plan_rate(), quantum = plan_quantum();
    double median;

    OMXC_PRE(uri != NULL);
    median = rate > 0 && quantum > 0 ? qualcost_median(g_qual, record_id(uri), rate, quantum) : PLANNER_COST_UNKNOWN;
    if (median < 0)
        median = PLANNER_COST_UNKNOWN;
    OMXC_POST(median >= 0 || median == PLANNER_COST_UNKNOWN);
    return median;
}

/** The class of the planner of a row: the worker program that runs chains in one client, else the row alone.
 * PRE: fmt is a row of the format table.
 * POST: a name that lasts as long as the table and the paths found for it, never NULL. */
static const char *plan_class(int fmt)
{
    const format_t *f = format_at(fmt);
    const char *bin = bin_of(fmt), *name;

    OMXC_PRE(f != NULL);
    name = f->native_chain && bin ? bin : f->name;
    OMXC_POST(name != NULL);
    return name;
}

/**
 * @brief Whether an instance's plugin is a source, its descriptor read until it says.
 *
 * PRE: i is not NULL.
 * POST: 1 or 0, 0 while no descriptor says; an answer a descriptor gave is kept in the instance.
 */
static int instance_source(instance_t *i)
{
    int source;

    OMXC_PRE(i != NULL);
    if (!i->edge && (source = descriptors_source(i->uri)) >= 0)
        i->edge = source ? 1 : -1;
    OMXC_POST(i->edge >= -1 && i->edge <= 1);
    return i->edge == 1;
}

/**
 * @brief What the planner is told of an instance: its worker program's class and chain_members, its pin, whether a world
 * can be built for it, its cost, its median, its history and the edge before it.
 *
 * PRE: i, m and h are not NULL; the store is open (g_qual), or there is none.
 * POST: *m is written whole, with a klass; its history is h or NULL. Nothing else is changed.
 */
static void plan_member(instance_t *i, planner_member_t *m, planner_history_t *h)
{
    OMXC_PRE(i != NULL && m != NULL && h != NULL);
    memset(m, 0, sizeof(*m));
    m->id = i->id;
    m->klass = plan_class(i->fmt);
    m->pin = plan_pin(i->uri);
    m->world_ok = chain_world_found(&m->id, 1);
    m->cost = plan_cost(i->uri);
    m->median = plan_median(i->uri);
    m->chain_members = chain_capacity(i->fmt);
    m->history = plan_history(i->uri, meta_of(i->id)->quarantined, h);
    /* the edge before it, from its descriptor: a source takes no output of the member before it; none known yet is a
     * member in series, the plan of before the edge was read */
    m->sibling = instance_source(i);
    OMXC_POST(m->klass != NULL && (m->history == NULL || m->history == h));
}

/**
 * @brief The figure of n instances run in series, and of one more member after them (planner_figure, docs/planner.md 7(e)).
 *
 * PRE: list holds n instances; add is the member after them, NULL for none; the store is open (g_qual), or there is none.
 * POST: a fraction of one core, 0 or more, or PLANNER_COST_UNKNOWN for no member at all or no memory; nothing is written.
 */
static double members_figure(instance_t *const *list, int n, const planner_member_t *add)
{
    int total = n + (add != NULL), k;
    planner_member_t *m;
    planner_history_t *h;
    double figure = PLANNER_COST_UNKNOWN;

    OMXC_PRE(n >= 0 && (list != NULL || n == 0));
    if (!total)
        return figure;
    m = calloc(total, sizeof(*m));
    h = calloc(total, sizeof(*h));
    if (m && h)
    {
        for (k = 0; k < n; k++)
            plan_member(list[k], &m[k], &h[k]);
        if (add)
            m[n] = *add;
        figure = planner_figure(m, total);
    }
    free(m);
    free(h);
    OMXC_POST(figure >= 0 || figure == PLANNER_COST_UNKNOWN);
    return figure;
}

/* the refusal chain would give the members of a segment of two or more, apart from the ones of the numbers: 0 for none */
static int segment_refusal(const int *ids, int n)
{
    int k;

    for (k = 0; k < n; k++)
    {
        if (!chain_rows_together(g_inst[ids[k]]->fmt, g_inst[ids[0]]->fmt))
            return OMX_REPLY_PLUGIN_HOSTD_CHAIN_MIXED_FORMAT_RESP;
        if (must_run_own(g_inst[ids[k]]))
            return OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    }
    return chain_world_found(ids, n) ? 0 : OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
}

static void plan_free(plan_t *p)
{
    if (!p)
        return;
    free(p->ids);
    free(p->seg);
    free(p->segments);
    free(p->reasons);
    free(p->graph_line);
    free(p->graph_segments);
    free(p);
}

/* a member is alone in a worker of its own, or is made so */
static void make_alone(instance_t *i)
{
    if (i->w && i->w->ninst == 1 && !i->w->pool && !i->w->nchains)
        return;
    to_own(i);
}

/* a text of the planner's, malloc'd */
static char *plan_text(size_t (*format)(const planner_member_t *, const planner_plan_t *, int, char *, size_t),
                       const planner_member_t *m, const planner_plan_t *pp, int refused)
{
    size_t need = format(m, pp, refused, NULL, 0);
    char *text = malloc(need + 1);

    if (text)
        format(m, pp, refused, text, need + 1);
    return text;
}

static size_t segments_text(const planner_member_t *m, const planner_plan_t *pp, int refused, char *buf, size_t size)
{
    (void)refused;
    return planner_format_segments(m, pp, buf, size);
}

/*
 * Whether a worker runs the instance now: its worker is up or starting. A plan never moves such a member (the planner
 * design v2.1 §6, slice (a): a plan is applied to members not yet running, a replay after a crash or a restart; moving
 * a running member is the make-before-break migration of slice (c), and until then a plan's difference from what runs
 * is only logged, plan_diff_log).
 *
 * PRE: none (NULL is no instance).
 * POST: 1 exactly when i is not NULL and i->w is in W_UP or W_STARTING; nothing is written.
 */
static int member_running(const instance_t *i)
{
    return i && i->w && (i->w->state == W_UP || i->w->state == W_STARTING);
}

/* whether any of the n members of ids is running (member_running) */
static int any_running(const int *ids, int n)
{
    int k;

    for (k = 0; k < n; k++)
        if (member_running(g_inst[ids[k]]))
            return 1;
    return 0;
}

/* whether a member of the chain that is not quarantined runs in a worker other than the chain's (a death split it) */
static int split_running(const chain_t *c)
{
    int k;

    for (k = 0; k < c->n; k++)
    {
        const instance_t *i = g_inst[c->ids[k]];

        if (i && !meta_of(i->id)->quarantined && member_running(i) && (!c->w || i->w != c->w))
            return 1;
    }
    return 0;
}

/*
 * The placement that runs the n members of ids now, written as a plan's segments are: members in a row that one chain's
 * worker runs are joined by commas, the others stand apart, segments are joined by semicolons. malloc'd, NULL for no
 * memory.
 *
 * PRE: ids holds n instance ids, each of g_inst.
 * POST: the result names every id once, in the order of ids; nothing is written.
 */
static char *running_segments(const int *ids, int n)
{
    size_t used = 0, cap = 64;
    char *buf = malloc(cap);
    int k;

    if (!buf)
        return NULL;
    buf[0] = '\0';
    for (k = 0; k < n; k++)
    {
        const instance_t *i = g_inst[ids[k]], *prev = k ? g_inst[ids[k - 1]] : NULL;
        int joined = prev && i && i->w && i->w == prev->w && i->chain && i->chain == prev->chain;

        put(&buf, &used, &cap, "%s%d", k ? (joined ? "," : ";") : "", ids[k]);
    }
    return buf;
}

/*
 * The line that sets a plan beside what runs: the observer of the planner design v2.1 slice (a) moves nothing, so this
 * line is the whole of what a plan that would move a running member does. `why` says what asked for the plan
 * (PHD_PLAN_WHY_*). One line, the same words every time:
 *   plugin-hostd: plan <id> <why>: plans <segments> reasons <reasons> runs <segments>, moves nothing
 * malloc'd (without the newline), NULL for no memory; *differ is 1 when the running segments are not the planned ones.
 *
 * PRE: planned and reasons are a plan's texts; ids holds the plan's n members.
 * POST: nothing is written but the result and *differ.
 */
static char *plan_line(int id, const char *why, const char *planned, const char *reasons, const int *ids, int n, int *differ)
{
    char *runs = running_segments(ids, n), *line = NULL;
    size_t used = 0, cap = 128;

    *differ = runs && planned && strcmp(runs, planned) != 0;
    if (runs && planned && reasons && (line = malloc(cap)) != NULL)
        put(&line, &used, &cap, "plugin-hostd: plan %d %s: plans %s reasons %s runs %s, moves nothing", id, why, planned, reasons, runs);
    free(runs);
    return line;
}

/* the plan's line logged when what runs differs from it: a plan that would move a running member and did not. 1 for a
 * line, 0 for none */
static int plan_diff_log(int id, const char *why, const char *planned, const char *reasons, const int *ids, int n)
{
    int differ = 0;
    char *line = plan_line(id, why, planned, reasons, ids, n, &differ);

    if (line && differ)
        fprintf(stderr, "%s\n", line);
    free(line);
    return line && differ;
}

/**
 * @brief The plan p, made over the ids, is applied to the members that are not running (member_running): the running
 * segment of the old plan that did not change is kept, wherever it now stands; an old segment no worker runs is
 * dissolved, and one a worker runs stays as it is; a member that shares with no one and is not running gets a worker of
 * its own; a segment that is new forms in a worker of its own when none of its members is running. A running member is
 * never moved.
 *
 * PRE: p is a new plan with no segment; pp is what the planner made of the ids; old is NULL for a first plan.
 * POST: 0, and p->seg holds the segments of two or more that run, in plan order, then the old ones kept as they run; -1
 *       for no memory, and then nothing moved.
 */
static int plan_apply(plan_t *old, plan_t *p, const planner_plan_t *pp, const int *ids)
{
    chain_t **at = (OMXC_PRE(p != NULL && pp != NULL && ids != NULL && p->nseg == 0), calloc(pp->nseg, sizeof(chain_t *))),
            **was = NULL, **fresh = calloc(pp->nseg, sizeof(chain_t *));
    char *kept = NULL, *formed = calloc(pp->nseg, 1);
    chain_t **held = NULL;
    int k, j, first, nwas = old ? old->nseg : 0, nheld = 0;

    if (nwas)
    {
        was = malloc(nwas * sizeof(chain_t *));
        kept = calloc(nwas, 1);
        held = malloc(nwas * sizeof(chain_t *));
        if (was)
            memcpy(was, old->seg, nwas * sizeof(chain_t *));
    }
    if (!at || !fresh || !formed || (nwas && (!was || !kept || !held)))
        goto no_memory;
    /* the memory comes first: nothing has moved. A segment that turns out to be a running one gives its chain back below */
    for (k = 0; k < pp->nseg; k++)
        if (pp->seg_len[k] > 1)
        {
            chain_t *c = calloc(1, sizeof(chain_t));

            fresh[k] = c;
            if (c)
            {
                c->id = c->wire = p->id;
                c->planned = 1;
                c->seg = k;
                c->n = pp->seg_len[k];
                c->ids = malloc(c->n * sizeof(int));
            }
            if (!c || !c->ids)
                goto no_memory;
        }
    for (k = 0, first = 0; k < pp->nseg; first += pp->seg_len[k++])
        for (j = 0; pp->seg_len[k] > 1 && j < nwas && !at[k]; j++)
            if (!kept[j] && was[j]->n == pp->seg_len[k] && !memcmp(was[j]->ids, ids + first, pp->seg_len[k] * sizeof(int)))
            {
                kept[j] = 1;
                at[k] = was[j];
                at[k]->seg = k;
                if (at[k]->w)
                {
                    char word[24];

                    chain_word(at[k], word, sizeof(word));
                    snprintf(at[k]->w->place, sizeof(at[k]->w->place), PHD_PLACE_CHAIN_PREFIX "%s", word);
                }
            }
    for (j = 0; j < nwas; j++)
        if (!kept[j] && any_running(was[j]->ids, was[j]->n))
        {
            /* a segment a worker runs is not dissolved: its members would move. It stays as it runs, the plan's */
            kept[j] = 1;
            held[nheld++] = was[j];
        }
    for (j = 0; j < nwas; j++)
        if (!kept[j])
        {
            chain_t *c = was[j];

            /* a member the new plan leaves out goes back to a worker of its own, as one chain leaves out does */
            for (k = 0; k < c->n; k++)
            {
                instance_t *i = g_inst[c->ids[k]];
                int in_plan = 0, u;

                for (u = 0; u < p->n; u++)
                    in_plan |= ids[u] == c->ids[k];
                if (i && !in_plan)
                {
                    i->chain = NULL;
                    if (c->w && i->w == c->w)
                        to_own(i);
                }
            }
            chain_free(c);
        }
    free(was);
    free(kept);
    for (k = 0, first = 0; k < pp->nseg; first += pp->seg_len[k++])
        if (pp->seg_len[k] == 1 && !member_running(g_inst[ids[first]]))
            make_alone(g_inst[ids[first]]);
    for (k = 0, first = 0; k < pp->nseg; first += pp->seg_len[k++])
        if (pp->seg_len[k] > 1 && !at[k] && !any_running(ids + first, pp->seg_len[k]))
        {
            chain_t *c = fresh[k];

            memcpy(c->ids, ids + first, c->n * sizeof(int));
            for (j = 0; j < c->n; j++)
                g_inst[c->ids[j]]->chain = c;
            at[k] = c;
            formed[k] = 1;
        }
    for (k = 0; k < pp->nseg; k++)
        if (fresh[k] && at[k] != fresh[k])
        {
            free(fresh[k]->ids);
            free(fresh[k]);
        }
    for (k = 0; k < pp->nseg; k++)
        if (at[k])
            p->seg[p->nseg++] = at[k];
    for (j = 0; j < nheld; j++)
        p->seg[p->nseg++] = held[j];
    OMXC_POST(p->nseg >= nheld && p->nseg <= pp->nseg + nheld);
    /* a segment that did not change but whose members a death split is gathered again: that is what a plan made again
     * after the regroup timer is for. A member that runs outside it is not gathered: it would move */
    for (k = 0; k < pp->nseg; k++)
        if (at[k] && !formed[k] && !chain_whole(at[k]) && !split_running(at[k]))
            formed[k] = 1;
    /* the new plan stands before its segments form: a member that leaves one finds it there */
    plan_slot(p->id, p);
    for (k = 0; k < pp->nseg; k++)
        if (formed[k])
            chain_form(at[k]);
    free(formed);
    free(at);
    free(fresh);
    free(held);
    return 0;

no_memory:
    for (k = 0; fresh && k < pp->nseg; k++)
        if (fresh[k])
        {
            free(fresh[k]->ids);
            free(fresh[k]);
        }
    free(fresh);
    free(was);
    free(kept);
    free(held);
    free(formed);
    free(at);
    return -1;
}

/* a worker refused a segment of the plan: the plan is refused as a whole, as a segment the daemon can see beforehand
 * refuses it, but its members have moved, so every segment ends and each member runs in a worker of its own. The plan is
 * kept to be read back, every member's reason plan-refused:<code>. The code, 0 when no worker refused. */
static int plan_worker_refused(plan_t *p)
{
    const int code = OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    size_t used = 0, cap = 64;
    char *reasons;
    int k, refused = 0;

    for (k = 0; k < p->nseg; k++)
        refused |= p->seg[k]->refused != 0;
    if (!refused)
        return 0;
    while (p->nseg)
    {
        chain_t *c = p->seg[0];

        if (c->refused)
            chain_refused(c);
        else
            chain_end(c);
    }
    reasons = malloc(cap);
    if (reasons)
    {
        reasons[0] = '\0';
        for (k = 0; k < p->n; k++)
            put(&reasons, &used, &cap, "%s%d:%s:%d", k ? "," : "", p->ids[k], planner_reason_word(PLANNER_REASON_PLAN_REFUSED), code);
        free(p->reasons);
        p->reasons = reasons;
        event(PHD_EVENT_PLAN_REASON_FMT, p->id, p->reasons);
    }
    return code;
}

/**
 * @brief The planner's settings, the daemon's.
 *
 * PRE: s is not NULL.
 * POST: every setting of *s is written, its deadline plan_deadline's.
 */
static void plan_settings(planner_settings_t *s)
{
    OMXC_PRE(s != NULL);
    s->require_pins = g_conf.require_pins;
    s->pins_first_use = conf_pins_first_use(&g_conf);
    s->deadline = plan_deadline();
    s->history_unavailable = !history_available();
    OMXC_POST(s->deadline > 0);
}

/** the members are planned and the plan is applied to the members that are not running (plan_apply), or only kept while
 * a segment cannot be formed; the plan before it is dropped, its segments that did not change are the new plan's. What
 * the plan would move and did not is logged (plan_diff_log), `why` naming what asked for it. The members are checked by
 * the caller.
 *
 * PRE: 0 <= id < MAX_INSTANCE; ids holds n instances, 1 <= n <= PLANNER_MEMBERS_MAX; code is writable; no read of the
 *      store is open.
 * POST: the plan g_plan[id] holds, *code the refusal's code or 0; NULL and the memory refusal when there is no memory, the
 *       plan before it standing. No read of the store is open.
 */
static plan_t *plan_run(int id, const int *ids, int n, const char *why, int *code)
{
    plan_t *old = g_plan[id], *p;
    planner_member_t m[PLANNER_MEMBERS_MAX];
    planner_history_t h[PLANNER_MEMBERS_MAX];
    planner_settings_t s;
    planner_plan_t pp;
    int k, first, refused = 0;

    OMXC_PRE(id >= 0 && id < MAX_INSTANCE && ids != NULL && n >= 1 && n <= PLANNER_MEMBERS_MAX && code != NULL);
    OMXC_PRE(g_qual == NULL);
    g_qual = qualcost_store();
    for (k = 0; k < n; k++)
        plan_member(g_inst[ids[k]], &m[k], &h[k]);
    g_qual = NULL;
    plan_settings(&s);
    planner_plan(&s, m, n, &pp);

    /* every segment is checked before any is made: a plan that cannot be formed moves nothing */
    for (k = 0, first = 0; !refused && k < pp.nseg; first += pp.seg_len[k++])
        if (pp.seg_len[k] > 1)
            refused = segment_refusal(ids + first, pp.seg_len[k]);

    p = calloc(1, sizeof(*p));
    if (!p)
    {
        *code = ERR_MEMORY_ALLOCATION;
        return NULL;
    }
    p->id = id;
    p->n = n;
    p->ids = malloc(n * sizeof(int));
    if (p->ids)
        memcpy(p->ids, ids, n * sizeof(int));
    /* a plan that moves nothing keeps the segments of the one before it, which may be more than its own */
    p->seg = calloc((old ? old->nseg : 0) + pp.nseg, sizeof(chain_t *));
    p->segments = plan_text(segments_text, m, &pp, 0);
    p->reasons = plan_text(planner_format_reasons, m, &pp, refused);

    /* no memory for the plan: nothing has moved, and the plan before it stands */
    if (!p->ids || !p->seg || !p->segments || !p->reasons ||
        (!refused && plan_apply(old, p, &pp, ids) != 0))
    {
        plan_free(p);
        *code = ERR_MEMORY_ALLOCATION;
        return NULL;
    }
    if (refused)
    {
        /* nothing moves: the segments that run stay as they are, and the plan is kept to be read back */
        if (old)
        {
            memcpy(p->seg, old->seg, old->nseg * sizeof(chain_t *));
            p->nseg = old->nseg;
        }
        plan_slot(id, p);
    }
    if (!old || strcmp(old->segments, p->segments) || strcmp(old->reasons, p->reasons))
        event(PHD_EVENT_PLAN_REASON_FMT, id, p->reasons);
    if (!refused)
        plan_diff_log(id, why, p->segments, p->reasons, ids, n);
    if (old)
    {
        /* the old plan's list is dropped, not its chains: they are p's now, or were freed */
        old->nseg = 0;
        plan_free(old);
    }
    else
        g_nplans++;
    *code = refused ? refused : plan_worker_refused(p);
    OMXC_POST(g_plan[id] == p && g_qual == NULL);
    return p;
}

/* the cores word of plan and plan_get: the segments with each member replaced by the core of the worker that runs it,
 * which is none for every member, since no worker is pinned to one core of its own (docs/placement.md); malloc'd */
static char *plan_cores(const char *segments)
{
    size_t used = 0, cap = 64;
    char *buf = malloc(cap), *end;
    const char *p = segments;

    if (!buf)
        return NULL;
    buf[0] = '\0';
    while (*p)
    {
        if (*p >= '0' && *p <= '9')
        {
            strtol(p, &end, 10);
            put(&buf, &used, &cap, PHD_WORD_NONE);
            p = end;
        }
        else
            put(&buf, &used, &cap, "%c", *p++);
    }
    return buf;
}

/**
 * The plan of a chain made again from the live graph, logged and applied to nothing (the planner design v2.1, slice
 * (a)): each member's edge to the one before it is the graph's where the snapshot knows both clients (a member the
 * member before it does not feed, while something else feeds it, is a sibling), else the descriptor's (plan_member).
 * The line (plan_line) is logged when it is not the one the graph logged last for this plan.
 *
 * PRE: g_plan[id] is a plan; observe_snapshot ran; no read of the store is open.
 * POST: no worker, chain or plan changes; at most one line on stderr; p->graph_line is the line, when one was made. No read
 *       of the store is open.
 */
static void plan_graph(int id)
{
    plan_t *p = g_plan[id];
    planner_member_t m[PLANNER_MEMBERS_MAX];
    planner_history_t h[PLANNER_MEMBERS_MAX];
    planner_settings_t s;
    planner_plan_t pp;
    char *segments, *reasons, *line;
    int k, differ = 0;

    OMXC_PRE(p != NULL && g_qual == NULL);
    for (k = 0; k < p->n; k++)
        if (!g_inst[p->ids[k]])
            return;
    g_qual = qualcost_store();
    for (k = 0; k < p->n; k++)
    {
        const instance_t *a = k ? g_inst[p->ids[k - 1]] : NULL;
        instance_t *b = g_inst[p->ids[k]];
        int fed;

        plan_member(b, &m[k], &h[k]);
        if (a && a->client && b->client && strcmp(a->client, b->client) != 0 && (fed = observe_feeds(a->client, b->client)) >= 0)
            m[k].sibling = !fed;
    }
    g_qual = NULL;
    plan_settings(&s);
    planner_plan(&s, m, p->n, &pp);
    segments = plan_text(segments_text, m, &pp, 0);
    reasons = plan_text(planner_format_reasons, m, &pp, 0);
    line = plan_line(id, PHD_PLAN_WHY_GRAPH, segments, reasons, p->ids, p->n, &differ);
    if (segments)
    {
        free(p->graph_segments);
        p->graph_segments = strdup(segments);
    }
    if (line && (!p->graph_line || strcmp(line, p->graph_line) != 0))
    {
        fprintf(stderr, "%s\n", line);
        free(p->graph_line);
        p->graph_line = line;
        line = NULL;
    }
    free(line);
    free(segments);
    free(reasons);
    OMXC_POST(g_plan[id] == p && g_qual == NULL);
}

/**
 * The observer's part of the tick: the client is opened at the first tick, and when a worker came up since the last try
 * (a server is there then: no timer, no poll of the server), and when a callback marked the graph changed every plan is
 * made again from the links and logged (plan_graph). Nothing moves. JACK2 holds whoever asks for the links of a graph
 * that is still changing for up to a period (WaitGraphChange), and no command is read meanwhile: so the links are read
 * once the graph has been still for a tick, and never while there is no plan to make from them.
 *
 * PRE: main thread, from sup_tick, at now.
 * POST: no worker, chain or plan changes; a change not looked at yet leaves g_links_ms set.
 */
static void observe_tick(int64_t now)
{
    int n, plans = 0;

    OMXC_PRE(now > 0);
    if (!observe_open() && g_observe_seq != g_up_seq)
    {
        g_observe_seq = g_up_seq;
        observe_start(PHD_OBSERVER_CLIENT);
    }
    if (observe_changed())
        g_links_ms = now;
    OMXC_POST(g_links_ms <= now);
    for (n = 0; n < g_plan_top; n++)
        plans += g_plan[n] != NULL;
    if (!g_links_ms || !plans || now - g_links_ms < g_conf.idle_ms)
        return;
    g_links_ms = 0;
    if (observe_snapshot() < 0)
        return;
    for (n = 0; n < g_plan_top; n++)
        if (g_plan[n])
            plan_graph(n);
}

char *sup_plan(int id, const int *ids, int n)
{
    plan_t *p;
    int k, j, refused;
    char *reply, *cores;
    size_t used = 0, cap = 64;

    OMXC_PRE(ids != NULL || n <= 0);
    if (id < 0 || id >= MAX_INSTANCE || n < PHD_CHAIN_MEMBERS_MIN || n > PLANNER_MEMBERS_MAX)
        return sup_resp(ERR_INVALID_OPERATION);
    for (k = 0; k < n; k++)
    {
        instance_t *i = instance_of(ids[k]);

        if (!i)
            return sup_resp(OMX_REPLY_PLUGIN_HOSTD_CHAIN_UNKNOWN_INSTANCE_RESP);
        for (j = 0; j < k; j++)
            if (ids[j] == ids[k])
                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_CHAIN_DUPLICATE_RESP);
        /* the member of a chain, of a rack with ports=member, or of the plan of another chain, is not this plan's to
         * place */
        if ((i->chain && !(i->chain->planned && i->chain->id == id)) || in_rack_ports(i->id))
            return sup_resp(OMX_REPLY_PLUGIN_HOSTD_CHAIN_INSTANCE_BUSY_RESP);
    }
    p = plan_run(id, ids, n, PHD_PLAN_WHY_PLAN, &refused);
    if (refused)
        return sup_resp(refused);
    cores = plan_cores(p->segments);
    reply = cores ? malloc(cap) : NULL;
    if (reply)
        put(&reply, &used, &cap, "resp 0 %s %s", p->segments, cores);
    free(cores);
    OMXC_POST(g_plan[id] == p);
    return reply;
}

/* the plan of a chain is made again over the members it was given: after a quarantine, which the history now knows, or
 * when the regroup timer is due. A member that is gone, or taken by a chain of the controller's, leaves the plan as it
 * was: it is the controller's to declare again. */
static void plan_again(int id)
{
    plan_t *p = g_plan[id];
    int *ids, k, refused;

    p->replan = 0;
    p->regroup_ms = 0;
    for (k = 0; k < p->n; k++)
    {
        instance_t *i = g_inst[p->ids[k]];

        if (!i || (i->chain && !(i->chain->planned && i->chain->id == id)))
            return;
    }
    ids = malloc(p->n * sizeof(int));
    if (!ids)
    {
        p->replan = 1;
        return;
    }
    memcpy(ids, p->ids, p->n * sizeof(int));
    plan_run(id, ids, p->n, PHD_PLAN_WHY_REPLAN, &refused);
    free(ids);
}

/* every plan that holds the instance is to be made again by the tick */
static void plans_replan_for(int id)
{
    int n, k;

    for (n = 0; n < g_plan_top; n++)
        for (k = 0; g_plan[n] && k < g_plan[n]->n; k++)
            if (g_plan[n]->ids[k] == id)
                g_plan[n]->replan = 1;
}

/* the regroup timer of every plan that holds the instance: armed (arm), or put off when it is already running; a
 * history_regroup_s of 0 keeps it off */
static void plans_regroup(int id, int64_t now, int arm)
{
    int n, k;

    if (g_conf.history_regroup_s <= 0)
        return;
    for (n = 0; n < g_plan_top; n++)
        for (k = 0; g_plan[n] && k < g_plan[n]->n; k++)
            if (g_plan[n]->ids[k] == id && (arm || g_plan[n]->regroup_ms))
                g_plan[n]->regroup_ms = now + (int64_t)g_conf.history_regroup_s * 1000;
}

static int rack_plan(int rack, char **segments, char **reasons, char **running);

/*
 * The host-wide plan (owner ruling 2026-12-08): one record per chain the planner placed, in the order of their numbers,
 * <chain>:<planned>:<running>: every plan, and every rack an auto add placed that no plan of the same number holds
 * (rack_plan; a packed worker's racks among them, the planner design v2.1 slice (b)).
 *
 * PRE: none.
 * POST: "resp <n>" and the n records, malloc'd; NULL for no memory; nothing else is written.
 */
char *sup_plan_get_all(void)
{
    size_t used = 0, cap = 64;
    char *head = malloc(32), *body = malloc(cap), *reply = NULL;
    int n, count = 0, failed = 0;

    if (!head || !body)
    {
        free(head);
        free(body);
        return NULL;
    }
    body[0] = '\0';
    for (n = 0; n < MAX_INSTANCE && !failed; n++)
    {
        const plan_t *p = g_plan[n];
        char *planned = NULL, *runs = NULL;
        int got = 1;

        if (p)
            runs = running_segments(p->ids, p->n);
        else if ((got = rack_plan(n, &planned, NULL, &runs)) == 0)
            continue;
        if (got < 0 || !runs || (!p && !planned))
            failed = 1;
        else
            put(&body, &used, &cap, " %d:%s:%s", n, p ? (p->graph_segments ? p->graph_segments : p->segments) : planned,
                runs);
        free(planned);
        free(runs);
        failed |= !body;
        count++;
    }
    if (!failed)
    {
        snprintf(head, 32, "resp %d", count);
        reply = malloc(strlen(head) + used + 1);
        if (reply)
        {
            strcpy(reply, head);
            strcat(reply, body);
        }
    }
    free(head);
    free(body);
    return reply;
}

/* the plan of a chain: the last plan's, else the plan of a rack an auto add placed (rack_plan), else -532 */
char *sup_plan_get(int id)
{
    plan_t *p = (id >= 0 && id < MAX_INSTANCE) ? g_plan[id] : NULL;
    size_t used = 0, cap = 64;
    char *buf, *cores, *segments = NULL, *reasons = NULL;
    int got = 1;

    if (!p && (got = rack_plan(id, &segments, &reasons, NULL)) == 0)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_PLAN_RESP);
    if (got < 0)
        return NULL;
    cores = plan_cores(p ? p->segments : segments);
    buf = cores ? malloc(cap) : NULL;
    if (buf)
        put(&buf, &used, &cap, "resp 0 %s %s %s", p ? p->segments : segments, p ? p->reasons : reasons, cores);
    free(cores);
    free(segments);
    free(reasons);
    return buf;
}

char *sup_plan_clear(int id)
{
    plan_t *p = (id >= 0 && id < MAX_INSTANCE) ? g_plan[id] : NULL;
    int j;

    if (!p)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_PLAN_RESP);
    while (p->nseg)
    {
        chain_t *c = p->seg[p->nseg - 1];

        for (j = 0; j < c->n; j++)
        {
            instance_t *i = g_inst[c->ids[j]];

            if (!i)
                continue;
            i->chain = NULL;
            /* one already alone, quarantined or split, stays where it is */
            if (c->w && i->w == c->w)
                to_own(i);
        }
        chain_free(c);
    }
    /* the members that share with no one are alone already: a plan that is cleared leaves them where they stand */
    plan_slot(id, NULL);
    g_nplans--;
    plan_free(p);
    return sup_resp(SUCCESS);
}

/* ---------------------------------------------------------------- estimate */

/* the row an add of the uri would run on, and in *fwd the uri as its worker is given it; -1 for none */
static int estimate_row(const char *uri, const char **fwd)
{
    int fmt = format_of_uri(uri, fwd);

    if (fmt < 0 || (fmt = format_route(&g_conf, fmt, *fwd)) < 0)
        return -1;
    return fmt;
}

/* the plugin is installed: its format tells its binary and the binary is there; a format that tells none is believed */
static int estimate_installed(int fmt, const char *uri)
{
    const format_t *f = format_at(fmt);
    char path[PATH_MAX];

    if (!f->binary)
        return 1;
    return f->binary(uri, search_of(fmt), path, sizeof(path)) == 0 && access(path, F_OK) == 0;
}

/* the Pss in bytes of the worker the plugin ran alone in, on this host class, for the binary its pin holds; -1 for none */
static double estimate_ram(const char *uri)
{
    char digest[PHD_SHA256_HEX_LEN + 1];
    const history_rec_t *r = pins_digest(uri, digest) == 0 ? history_find(uri, digest) : NULL;

    return r && r->windows_solo > 0 && r->pss_mb_solo > 0 ? r->pss_mb_solo * 1024.0 * 1024.0 : -1.0;
}

/* what the plugins running now hold, in bytes: the Pss of every worker; -1 when one cannot be read, which is unknown */
static double estimate_ram_used(void)
{
    double bytes = 0;
    int k;

    for (k = 0; k < g_nworkers; k++)
    {
        long long kb;

        if (g_workers[k]->pid <= 0)
            continue;
        if (proc_pss_kb(g_workers[k]->pid, &kb) != 0)
            return -1.0;
        bytes += (double)kb * 1024.0;
    }
    return bytes;
}

/* What these members would add, in bytes, and in *unknown how many have no figure. A plan's segment is one process, so
 * what instances of one plugin share is counted once in a segment: the first instance there takes its whole figure and a
 * later one its own part. Two segments are two processes, each loading it again. Members with no figure add nothing here
 * and are counted, so a client says what is missing rather than read it as 0. */
static double estimate_ram_added(int rate, int quantum, const char *const *uris, const planner_member_t *m, const planner_plan_t *pp,
                                 int n, int *unknown)
{
    double kb = 0;
    int seg, at = 0, placed = 0;

    for (seg = 0; seg < pp->nseg; seg++)
    {
        int first = at, end = at + pp->seg_len[seg];

        for (; at < end; at++, placed++)
        {
            const char *fwd = uris[m[at].id];
            qualcost_memory_t mem;
            int j, shared = 0;

            format_of_uri(uris[m[at].id], &fwd);
            if (qualcost_memory(g_qual, record_id(fwd), rate, quantum, &mem) != 0)
            {
                (*unknown)++;
                continue;
            }
            for (j = first; j < at; j++)
                if (!strcmp(uris[m[j].id], uris[m[at].id]))
                    shared = 1;
            kb += shared ? mem.per_instance_kb : mem.first_kb;
        }
    }
    /* a member that is placed nowhere has no figure either */
    *unknown += n - placed;
    return kb * 1024.0;
}

/* the reason word of a member's code, NULL for a member with a figure */
static const char *estimate_code_reason(int code)
{
    switch (code)
    {
    case OMX_REPLY_PLUGIN_HOSTD_UNKNOWN_PLUGIN_RESP:
        return PHD_ESTIMATE_REASON_UNKNOWN_PLUGIN;
    case OMX_REPLY_PLUGIN_HOSTD_NO_RECORD_RESP:
        return PHD_ESTIMATE_REASON_NO_RECORD;
    case OMX_REPLY_PLUGIN_HOSTD_NO_CELL_RESP:
        return PHD_ESTIMATE_REASON_NO_CELL;
    default:
        return NULL;
    }
}

/* The host's insert verdict on the last member, the candidate, added to the chain the others make: the first reason of
 * PHD_ESTIMATE_REASONS that holds gives it. The candidate's own code first (unknown-plugin refuses, no-record and no-cell
 * are not measured); then the warnings: the CPU, percent of one core, the figure and not its rounded word, over the real-time
 * admission ceiling of one core; what the workers hold now and what the members add over the budget; another member's
 * code; a memory figure missing. None holds: recommend, within. A consumer shows the two words and judges nothing. */
static void estimate_verdict(const int *codes, int n, double cpu_pct, double ram_used, double ram_added,
                             int ram_unknown, const char **verdict, const char **reason)
{
    double budget = (double)g_conf.ram_budget_mb * 1024.0 * 1024.0;
    int k;

    *reason = estimate_code_reason(codes[n - 1]);
    if (*reason)
    {
        *verdict = codes[n - 1] == OMX_REPLY_PLUGIN_HOSTD_UNKNOWN_PLUGIN_RESP ? PHD_ESTIMATE_VERDICT_REFUSE
                                                                             : PHD_ESTIMATE_VERDICT_NOT_MEASURED;
        return;
    }
    *verdict = PHD_ESTIMATE_VERDICT_WARN;
    if (cpu_pct > PHD_ESTIMATE_CPU_CEILING)
        *reason = PHD_ESTIMATE_REASON_CPU_OVER_BUDGET;
    else if (g_conf.ram_budget_mb > 0 && ram_used >= 0 && ram_used + ram_added > budget)
        *reason = PHD_ESTIMATE_REASON_RAM_OVER_BUDGET;
    else
    {
        for (k = 0; k < n - 1 && !*reason; k++)
            *reason = estimate_code_reason(codes[k]);
        if (!*reason && (ram_unknown > 0 || ram_used < 0))
            *reason = PHD_ESTIMATE_REASON_RAM_UNKNOWN;
    }
    if (!*reason)
    {
        *verdict = PHD_ESTIMATE_VERDICT_RECOMMEND;
        *reason = PHD_ESTIMATE_REASON_WITHIN;
    }
}

/** The reply of the estimate verb (supervisor.h).
 *
 * PRE: uris holds n uris, none NULL; no read of the store is open.
 * POST: the reply, or NULL when memory ran out; no read of the store is open.
 */
char *sup_estimate(int rate, int quantum, const char *const *uris, int n)
{
    planner_member_t m[PLANNER_MEMBERS_MAX];
    planner_history_t h[PLANNER_MEMBERS_MAX];
    planner_settings_t s;
    planner_plan_t pp;
    int codes[PLANNER_MEMBERS_MAX];
    const char *verdict, *reason;
    double latency = 0, median_ns = 0, ram = 0;
    int k, planned = 0, unknown = 0, ram_every = 1, workers = 0, ram_unknown = 0;
    size_t used = 0, cap = 128, lused = 0, lcap = 64;
    char ram_word[32], used_word[32], added_word[32], budget_word[32], cpu_word[32], *list, *reply;
    double cpu_pct;
    double ram_used, ram_added = 0;

    OMXC_PRE((uris != NULL || n < 1) && g_qual == NULL);
    if (rate <= 0 || quantum <= 0 || n < 1 || n > PLANNER_MEMBERS_MAX)
        return sup_resp(ERR_INVALID_OPERATION);
    list = malloc(lcap);
    if (!list)
        return NULL;
    list[0] = '\0';
    g_qual = qualcost_store();
    for (k = 0; k < n; k++)
    {
        const char *fwd = uris[k];
        int fmt = estimate_row(uris[k], &fwd), code = 0;
        qualcost_cell_t cell;
        double bytes;

        if (fmt < 0 || !estimate_installed(fmt, fwd))
            code = OMX_REPLY_PLUGIN_HOSTD_UNKNOWN_PLUGIN_RESP;
        else
            switch (qualcost_cell(g_qual, record_id(fwd), rate, quantum, &cell))
            {
            case QUALCOST_CELL_FOUND:
                latency += cell.latency_frames;
                median_ns += cell.median_ns;
                break;
            case QUALCOST_CELL_NO_RECORD:
                code = OMX_REPLY_PLUGIN_HOSTD_NO_RECORD_RESP;
                break;
            default:
                code = OMX_REPLY_PLUGIN_HOSTD_NO_CELL_RESP;
            }
        codes[k] = code;
        if (code)
            put(&list, &lused, &lcap, "%s%d:%d", unknown++ ? "," : "", k, code);
        bytes = fmt < 0 ? -1.0 : estimate_ram(fwd);
        if (bytes < 0)
            ram_every = 0;
        else
            ram += bytes;
        /* a plugin that is not installed is placed nowhere: it cannot be added */
        if (code == OMX_REPLY_PLUGIN_HOSTD_UNKNOWN_PLUGIN_RESP)
            continue;
        memset(&m[planned], 0, sizeof(m[planned]));
        m[planned].id = k;
        m[planned].klass = plan_class(fmt);
        m[planned].pin = plan_pin(fwd);
        m[planned].world_ok = world_found(fmt, &fwd, 1);
        m[planned].cost = plan_cost(fwd);
        m[planned].history = plan_history(fwd, 0, &h[planned]);
        planned++;
    }
    if (planned)
    {
        plan_settings(&s);
        planner_plan(&s, m, planned, &pp);
        workers = pp.nseg;
        ram_added = estimate_ram_added(rate, quantum, uris, m, &pp, n, &ram_unknown);
    }
    else
        ram_unknown = n;
    g_qual = NULL;
    ram_used = estimate_ram_used();
    if (ram_used < 0)
        snprintf(used_word, sizeof(used_word), PHD_WORD_NONE);
    else
        snprintf(used_word, sizeof(used_word), "%.0f", ram_used);
    /* no member has a figure: nothing is known, which is not the same as nothing added */
    if (ram_unknown == n)
        snprintf(added_word, sizeof(added_word), PHD_WORD_NONE);
    else
        snprintf(added_word, sizeof(added_word), "%.0f", ram_added);
    if (g_conf.ram_budget_mb > 0)
        snprintf(budget_word, sizeof(budget_word), "%lld", (long long)g_conf.ram_budget_mb * 1024LL * 1024LL);
    else
        snprintf(budget_word, sizeof(budget_word), PHD_WORD_NONE);
    if (ram_every)
        snprintf(ram_word, sizeof(ram_word), "%.0f", ram);
    else
        snprintf(ram_word, sizeof(ram_word), PHD_WORD_NONE);
    /* a member's cost per block over the block's duration is its nanoseconds per sample times the rate, over 1e9; the
     * verdict weighs the figure, and the reply's word is written from it */
    cpu_pct = median_ns * rate / 1e9 * 100.0;
    snprintf(cpu_word, sizeof(cpu_word), "%.2f", cpu_pct);
    estimate_verdict(codes, n, cpu_pct, ram_used, ram_added, ram_unknown, &verdict, &reason);
    reply = list ? malloc(cap) : NULL;
    if (reply)
        put(&reply, &used, &cap, "resp 0 %.0f %s %s %d %d %s %s %s %s %d %s %s", latency, cpu_word, ram_word, workers,
        unknown, unknown ? list : PHD_WORD_NONE, used_word, added_word, budget_word, ram_unknown, verdict, reason);
    free(list);
    OMXC_POST(g_qual == NULL);
    return reply;
}

/* ---------------------------------------------------------------- racks (the owner's ruling of 2026-11-30) */

/* One add with an optional placement (docs/groupings.md, "Placement: one add command"): add <uri> <instance> to <rack>
 * [place=<mode>]. A rack is a number the controller chooses; its members are the instances added to it, in the order
 * they were added, the signal order. Its chain is the chain of the same number, the one worker every member placed
 * chain runs in, in that order. What persists in the rack is each member's request, the mode its add or place asked
 * for (auto as auto); what it runs in is decided from the request at every add, so a controller that loads a rack again
 * sends the requests rack_get gives and auto is decided again from the qualification store as it is then. */

enum { RACK_BY_AUTO, RACK_BY_PERSON, RACK_BY_RACK };

/* a placement mode: auto, own, chain, pool or pool:<name> */
static int mode_valid(const char *mode)
{
    size_t n = strlen(OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL);

    if (!strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO) || !strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN) ||
        !strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN) || !strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL))
        return 1;
    return !strncmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR, n + 1) &&
           strlen(mode) < sizeof(((rack_member_t *)0)->request) && phd_pool_name_valid(mode + n + 1);
}

static int mode_is(const char *mode, const char *word)
{
    size_t n = strlen(word);

    return !strncmp(mode, word, n) && (!mode[n] || !strcmp(word, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL));
}

static rack_t *rack_at(int rack, int make)
{
    if (rack < 0 || rack >= MAX_INSTANCE)
        return NULL;
    if (!g_rack[rack] && make)
    {
        g_rack[rack] = calloc(1, sizeof(rack_t));
        if (g_rack[rack])
            snprintf(g_rack[rack]->deflt, sizeof(g_rack[rack]->deflt), "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO);
    }
    return g_rack[rack];
}

/**
 * @brief The instance leaves its rack: its remove. With the last member goes the rack's ports=member (rack_set), so that a
 * rack number used again is an ordinary rack unless its controller says otherwise.
 *
 * PRE: id is an instance's number; the instance is in no chain any more. One in no rack is none to forget.
 * POST: the instance is in no rack; a rack with no member left has no client.
 */
static void rack_forget(int id)
{
    rack_t *r = (OMXC_PRE(id >= 0 && id < MAX_INSTANCE), g_rack_of[id]) ? g_rack[g_rack_of[id] - 1] : NULL;
    int k;

    if (!r)
        return;
    for (k = 0; k < r->n; k++)
        if (r->m[k].id == id)
        {
            memmove(&r->m[k], &r->m[k + 1], (r->n - k - 1) * sizeof(rack_member_t));
            r->n--;
            break;
        }
    if (!r->n)
        r->client[0] = '\0';
    g_rack_of[id] = 0;
    OMXC_POST(!in_rack_ports(id) && (r->n || !r->client[0]));
}

/**
 * @brief An instance joins a rack, at its end.
 *
 * PRE: id is an instance's number, in no rack; request is not NULL.
 * POST: 0 with the instance the rack's last member, or -1 when memory ran out, nothing changed.
 */
static int rack_join(int rack, int id, const char *request)
{
    rack_t *r = rack_at(rack, 1);

    OMXC_PRE(id >= 0 && id < MAX_INSTANCE && request != NULL);
    if (!r)
        return -1;
    if (r->n == r->cap)
    {
        rack_member_t *m = realloc(r->m, (r->cap ? 2 * r->cap : 8) * sizeof(rack_member_t));

        if (!m)
            return -1;
        r->m = m;
        r->cap = r->cap ? 2 * r->cap : 8;
    }
    r->m[r->n].id = id;
    r->m[r->n].seg = r->m[r->n].refused = 0;
    snprintf(r->m[r->n].request, sizeof(r->m[r->n].request), "%s", request);
    r->n++;
    OMXC_INVARIANT(r->n >= 0 && r->n <= r->cap);
    g_rack_of[id] = rack + 1;
    OMXC_POST(rack_member(id) == &r->m[r->n - 1]);
    return 0;
}

/**
 * The plan of a rack whose chain the planner placed: an add (or a place) of one of its members asked for auto (the
 * planner design v2.1 slice (b): such a chain runs in a packed worker, and plan_get answers for it as for a plan).
 * planned is what the adds decided: the members in signal order, joined by commas where one chain holds them; reasons
 * are the planner's judgement of the same members (planner_plan, as plan_graph makes it, without the live graph); running
 * is running_segments. A rack of more than PLANNER_MEMBERS_MAX members is read up to that many.
 *
 * PRE: no read of the store is open; any of segments, reasons and running may be NULL for not wanted.
 * POST: 0 when no member of the rack asked for auto, nothing written; 1 with each wanted text malloc'd; -1 for no memory,
 *       nothing left allocated. No worker, chain, plan or rack changes; no read of the store is open.
 */
static int rack_plan(int rack, char **segments, char **reasons, char **running)
{
    const rack_t *r = rack >= 0 && rack < MAX_INSTANCE ? g_rack[rack] : NULL;
    int ids[PLANNER_MEMBERS_MAX], n = 0, k, autos = 0;
    size_t used = 0, cap = 64;
    char *seg = NULL, *rea = NULL, *run = NULL;

    OMXC_PRE(g_qual == NULL);
    for (k = 0; r && k < r->n && n < PLANNER_MEMBERS_MAX; k++)
        if (g_inst[r->m[k].id])
        {
            ids[n++] = r->m[k].id;
            autos |= !strcmp(r->m[k].request, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO);
        }
    if (!autos)
        return 0;
    if (segments && (seg = malloc(cap)))
    {
        seg[0] = '\0';
        for (k = 0; k < n && seg; k++)
        {
            const instance_t *i = g_inst[ids[k]], *prev = k ? g_inst[ids[k - 1]] : NULL;

            put(&seg, &used, &cap, "%s%d", k ? (prev->chain && prev->chain == i->chain ? "," : ";") : "", ids[k]);
        }
    }
    if (reasons)
    {
        planner_member_t m[PLANNER_MEMBERS_MAX];
        planner_history_t h[PLANNER_MEMBERS_MAX];
        planner_settings_t s;
        planner_plan_t pp;

        g_qual = qualcost_store();
        for (k = 0; k < n; k++)
            plan_member(g_inst[ids[k]], &m[k], &h[k]);
        g_qual = NULL;
        plan_settings(&s);
        if (planner_plan(&s, m, n, &pp) == 0)
            rea = plan_text(planner_format_reasons, m, &pp, 0);
    }
    if (running)
        run = running_segments(ids, n);
    if ((segments && !seg) || (reasons && !rea) || (running && !run))
    {
        free(seg);
        free(rea);
        free(run);
        return -1;
    }
    if (segments)
        *segments = seg;
    if (reasons)
        *reasons = rea;
    if (running)
        *running = run;
    OMXC_POST(g_qual == NULL && (!segments || seg) && (!reasons || rea) && (!running || run));
    return 1;
}

/**
 * @brief The placement an instance runs in now, as a reply names it: own, chain or pool:<name> (a full pool's sibling is its
 * pool). A member with ports of its own that runs apart from its chain (quarantined, split) is said to run own: its
 * controller names the next segment by it.
 *
 * PRE: i and out are not NULL; size > 0.
 * POST: out holds the word, cut at size.
 */
static void placed_of(const instance_t *i, char *out, size_t size)
{
    const char *place = (OMXC_PRE(i != NULL && out != NULL && size > 0),
                         i->w ? i->w->place : i->byp_place ? i->byp_place : PHD_PLACE_OWN);
    size_t n = strlen(PHD_PLACE_POOL_PREFIX);

    if ((i->chain && (!i->chain->client[0] || worker_runs(i->w, i->chain))) || !strncmp(place, PHD_PLACE_CHAIN_PREFIX, strlen(PHD_PLACE_CHAIN_PREFIX)))
        snprintf(out, size, "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN);
    else if (!strncmp(place, PHD_PLACE_POOL_PREFIX, n))
        snprintf(out, size, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR "%.*s",
                 (int)strcspn(place + n, PHD_POOL_SIBLING_SEPARATOR), place + n);
    else
        snprintf(out, size, "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN);
    OMXC_POST(*out != '\0');
}

/* what the placement of one plugin is decided as */
typedef struct DECISION_T {
    char placed[48];        /* own, chain or pool:<name>; never auto */
    char reasons[320];      /* words of PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS joined by ',' */
    char why[48];           /* a safety conflict: the reason word that requires own; empty for none */
    int invalid;            /* chain asked for with no rack: -501 */
} decision_t;

static void reason(decision_t *d, const char *word, const char *value)
{
    size_t used = strlen(d->reasons);

    snprintf(d->reasons + used, sizeof(d->reasons) - used, "%s%s%s%s", used ? PHD_PLACE_REASON_SEPARATOR : "", word,
             value ? PHD_PLACE_REASON_VALUE_SEPARATOR : "", value ? value : "");
}

#define CHAIN_CAPABILITY_TIMEOUT_MS 2000
/* omx-clap-host's word for it, in its --capabilities (omx-clap-core src/main.c); the number is the host's */
#define CHAIN_CAPABILITY_WORD "chain_members"
/**
 * @brief How many members a chain's worker of the row fmt holds: the number its program says in --capabilities
 * (chain_members=<n>, omx-clap-host's OMX_CLAP_CHAIN_MEMBERS_MAX).
 *
 * It is read once for each program as installed (its size and time), so an upgrade is read again.
 *
 * PRE: fmt is below FORMATS_MAX; a negative one is no row.
 * POST: 0 or more; 0 for no row, when the program says none, or the row runs no chain in one client, and then the worker's own
 *       refusal is the bound. No copy of the number is kept in this tree.
 */
static int chain_capacity(int fmt)
{
    static struct { char bin[PATH_MAX]; time_t mtime; off_t size; long cap; int read; } cache[FORMATS_MAX];
    const char *bin;
    char path[PATH_MAX];
    struct stat st;
    long cap = 0;

    OMXC_PRE(fmt < FORMATS_MAX);
    if (fmt < 0 || fmt >= FORMATS_MAX || !format_at(fmt)->native_chain)
        return 0;
    bin = bin_of(fmt);
    if (!bin || !proc_have_binary(bin))
        return 0;
    /* a name on the PATH is read where it is found, so its upgrade is seen */
    snprintf(path, sizeof(path), "%s", bin);
    if (!strchr(bin, '/'))
    {
        char *found = NULL, *dirs = getenv("PATH") ? strdup(getenv("PATH")) : NULL, *dir, *save = NULL;

        for (dir = dirs ? strtok_r(dirs, ":", &save) : NULL; dir && !found; dir = strtok_r(NULL, ":", &save))
        {
            snprintf(path, sizeof(path), "%s/%s", dir, bin);
            if (access(path, X_OK) == 0)
                found = path;
        }
        free(dirs);
        if (!found)
            return 0;
    }
    if (stat(path, &st) != 0)
        return 0;
    if (cache[fmt].read && !strcmp(cache[fmt].bin, path) && cache[fmt].mtime == st.st_mtime && cache[fmt].size == st.st_size)
        return (int)cache[fmt].cap;
    if (proc_capability(path, CHAIN_CAPABILITY_WORD, CHAIN_CAPABILITY_TIMEOUT_MS, &cap) != 1 || cap < 0 || cap > INT_MAX)
        cap = 0;
    snprintf(cache[fmt].bin, sizeof(cache[fmt].bin), "%s", path);
    cache[fmt].mtime = st.st_mtime;
    cache[fmt].size = st.st_size;
    cache[fmt].cap = cap;
    cache[fmt].read = 1;
    if (cap)
        fprintf(stderr, "plugin-hostd: %s holds %ld members a chain (its --capabilities)\n", path, cap);
    OMXC_POST(cap >= 0 && cap <= INT_MAX);
    return (int)cap;
}

/* the chain of the rack a member placed chain joins at its end: its last segment, else the chain of its number; NULL for
 * none yet. Pre: rack is a rack's number. Post: a racked segment of that rack, g_chain[rack], or NULL */
static chain_t *rack_tail(int rack)
{
    chain_t *tail = g_chain[rack];
    int k;

    for (k = 0; k < g_nrsegs; k++)
        if (g_rsegs[k]->id == rack && (!tail || !tail->racked || g_rsegs[k]->seg > tail->seg))
            tail = g_rsegs[k];
    return tail;
}

/* whether the rack's last chain holds as many members as a worker of the row fmt takes: the next member opens a
 * segment */
static int rack_tail_full(int rack, int fmt)
{
    chain_t *tail = rack_tail(rack);
    int cap = tail ? chain_capacity(fmt) : 0;

    return cap > 0 && tail->n >= cap;
}

/**
 * @brief Whether an instance is a sibling: it takes no signal from its rack (an instrument), so it stands between no two
 * of its members. One that runs in a chain, as a person may ask, is a member like any other, and so is every member of a
 * rack with ports=member: it is in the segment its add named, and the links say what it hears.
 *
 * PRE: i is an instance of the table.
 * POST: 0 or 1. The descriptor file of a chained member is not read.
 */
static int rack_sibling(instance_t *i)
{
    int sibling;

    OMXC_PRE(i != NULL);
    sibling = !i->chain && !in_rack_ports(i->id) && instance_source(i);
    OMXC_POST(!sibling || !i->chain);
    return sibling;
}

/**
 * @brief Whether a member added now goes on in the rack's last chain: the last member that takes the rack's signal runs
 * in it. One that runs apart (isolated by its pin, too costly, placed own by a person, bypassed) stands between that
 * chain and the new member, and a chain is one client: the new one would be heard before it.
 *
 * PRE: rack is a rack's number, and the rack has a last chain.
 * POST: 0 or 1; 1 in a rack with no such member. No worker, chain or rack changes.
 */
static int rack_goes_on(int rack)
{
    const rack_t *r = (OMXC_PRE(rack >= 0 && rack < MAX_INSTANCE && rack_tail(rack) != NULL), g_rack[rack]);
    int k, on = 1;

    for (k = r ? r->n - 1 : -1; k >= 0; k--)
    {
        instance_t *i = g_inst[r->m[k].id];

        if (!i || rack_sibling(i))
            continue;
        on = i->chain != NULL && i->chain == rack_tail(rack);
        break;
    }
    OMXC_POST(on == 0 || on == 1);
    return on;
}

/**
 * @brief Whether the member uri added now opens the rack's next chain: the last one holds as many members as its worker
 * takes (#390), the member before the new one does not run in it, or its worker runs the chains of other racks too, which
 * the pin of the new one keeps it away from: it starts the next chain in a worker that chain has to itself.
 *
 * PRE: rack is a rack's number; uri is not NULL.
 * POST: 0 or 1; 0 in a rack with no chain. No worker, chain or rack changes.
 */
static int rack_opens(int rack, int fmt, const char *uri)
{
    const chain_t *tail = (OMXC_PRE(rack >= 0 && rack < MAX_INSTANCE && uri != NULL), rack_tail(rack));
    int opens;

    opens = tail && (rack_tail_full(rack, fmt) || !rack_goes_on(rack) || (tail->w && beside_other_chains(tail->w, uri)));
    OMXC_POST(!opens || tail != NULL);
    return opens;
}

/**
 * @brief A new segment of the rack, after its last, with no member: added by add_in, and freed by the caller when no
 * member joined it. Its worker knows it by a number no chain had before, so that it can run beside the rack's others.
 *
 * PRE: rack is a rack's number.
 * POST: NULL when memory runs out, else in g_rsegs, racked, seg one past the tail's (1 after the chain of its number).
 */
static chain_t *rack_segment_new(int rack)
{
    static int wire = MAX_INSTANCE;
    chain_t *tail = (OMXC_PRE(rack >= 0 && rack < MAX_INSTANCE), rack_tail(rack)), *c;

    if (g_nrsegs == g_caprsegs)
    {
        int cap = g_caprsegs ? 2 * g_caprsegs : 8;
        chain_t **grown = realloc(g_rsegs, cap * sizeof(chain_t *));

        if (!grown)
            return NULL;
        g_rsegs = grown;
        g_caprsegs = cap;
    }
    c = calloc(1, sizeof(chain_t));
    if (!c)
        return NULL;
    c->id = rack;
    c->wire = wire;
    wire = wire < RACK_WIRE_MEMBER_PORTS - 1 ? wire + 1 : MAX_INSTANCE;
    c->racked = 1;
    c->seg = tail && tail->racked ? tail->seg + 1 : 1;
    g_rsegs[g_nrsegs++] = c;
    OMXC_POST(c->seg == (tail && tail->racked ? tail->seg + 1 : 1));
    return c;
}

/**
 * @brief Whether c is still a rack's segment in the list: one whose last member was refused is freed with it.
 *
 * PRE: c is not NULL; it is compared only, so it may be a chain that is gone.
 * POST: 0 or 1. No worker, chain or rack changes.
 */
static int rack_segment_listed(const chain_t *c)
{
    int k, listed = 0;

    OMXC_PRE(c != NULL);
    for (k = 0; k < g_nrsegs && !listed; k++)
        listed = g_rsegs[k] == c;
    OMXC_POST(!listed || k > 0);
    return listed;
}

/**
 * @brief Whether c is still a chain of the rack: its first, or a segment in the list.
 *
 * PRE: c is not NULL, compared only; rack is a rack's number.
 * POST: 0 or 1. No worker, chain or rack changes.
 */
static int rack_chain_listed(int rack, const chain_t *c)
{
    int listed = (OMXC_PRE(c != NULL && rack >= 0 && rack < MAX_INSTANCE), g_chain[rack] == c || rack_segment_listed(c));

    OMXC_POST(!listed || g_chain[rack] == c || g_nrsegs > 0);
    return listed;
}

/**
 * @brief The segment seg of a rack with ports=member, opened with no member when there is none: segment 0 is the chain of
 * the rack's number, which chain_get answers for, the others are <rack>.<seg>. Its controller names it, so its place in the
 * rack is its number and never the count of the ones before it.
 *
 * PRE: rack_ports(rack); 0 <= seg < RACK_SEGMENTS.
 * POST: the segment, its client and the number its worker knows it by its own; NULL when memory runs out. One opened with no
 *       member is the caller's to free when none joins it.
 */
static chain_t *rack_run(int rack, int seg)
{
    const rack_t *r = (OMXC_PRE(rack_ports(rack) && seg >= 0 && seg < RACK_SEGMENTS), rack_ports(rack));
    chain_t *c = seg ? NULL : g_chain[rack];
    int k;

    for (k = 0; k < g_nrsegs && seg && !c; k++)
        if (g_rsegs[k]->id == rack && g_rsegs[k]->seg == seg)
            c = g_rsegs[k];
    if (c)
        return c;
    if (seg)
    {
        c = rack_segment_new(rack);
        if (!c)
            return NULL;
        c->seg = seg;
        snprintf(c->client, sizeof(c->client), "%.*s_%d", RACK_CLIENT_SIZE - 5, r->client, seg);
    }
    else
    {
        c = calloc(1, sizeof(chain_t));
        if (!c)
            return NULL;
        c->id = rack;
        snprintf(c->client, sizeof(c->client), "%s", r->client);
        chain_slot(rack, c);
        g_nchains++;
    }
    c->wire = RACK_WIRE_MEMBER_PORTS + rack * RACK_SEGMENTS + seg;
    OMXC_INVARIANT(c->wire >= RACK_WIRE_MEMBER_PORTS);
    OMXC_POST(!c->n && c->client[0] && c->seg == seg);
    return c;
}

/**
 * @brief The chains of a rack numbered in the rack's order, after a place changed them: the first is the rack's own, the
 * one chain_get answers for, the next ones are <rack>.1, <rack>.2 and so on, and a worker of a chain's own is named after
 * it. A first chain of which the rack has no member (a chain verb declared it) stays the first.
 *
 * PRE: rack is a rack's number.
 * POST: the rack's segments are numbered from 1 on, each number once. No plugin moved.
 */
static void rack_order(int rack)
{
    const rack_t *r = (OMXC_PRE(rack >= 0 && rack < MAX_INSTANCE), g_rack[rack]);
    chain_t *first = g_chain[rack], *head = NULL;
    char word[24];
    int k, met = 0, nsegs = 0, next = 1;

    for (k = 0; r && k < r->n; k++)
    {
        chain_t *c = g_inst[r->m[k].id] ? g_inst[r->m[k].id]->chain : NULL;

        met |= c && c == first;
        if (!head && c && c->racked && c->id == rack)
            head = c;
        if (c && c == first && !head)
            head = first;
    }
    if (head && head != first && (!first || met))
    {
        for (k = 0; k < g_nrsegs && g_rsegs[k] != head; k++)
            ;
        if (k < g_nrsegs && first)
        {
            g_rsegs[k] = first;
            first->racked = 1;
        }
        else if (k < g_nrsegs)
        {
            g_rsegs[k] = g_rsegs[--g_nrsegs];
            g_nchains++;
        }
        head->racked = 0;
        head->seg = 0;
        chain_slot(rack, head);
    }
    for (k = 0; k < g_nrsegs; k++)
        if (g_rsegs[k]->id == rack)
        {
            g_rsegs[k]->seg = 0;
            nsegs++;
        }
    for (k = 0; r && k < r->n; k++)
    {
        chain_t *c = g_inst[r->m[k].id] ? g_inst[r->m[k].id]->chain : NULL;

        if (c && c->racked && c->id == rack && !c->seg)
            c->seg = next++;
    }
    for (k = -1; k < g_nrsegs; k++)
    {
        chain_t *c = k < 0 ? g_chain[rack] : g_rsegs[k];

        if (!c || c->id != rack)
            continue;
        if (c->racked && !c->seg)
            c->seg = next++;
        if (!c->w || strncmp(c->w->place, PHD_PLACE_CHAIN_PREFIX, strlen(PHD_PLACE_CHAIN_PREFIX)))
            continue;
        chain_word(c, word, sizeof(word));
        snprintf(c->w->place, sizeof(c->w->place), PHD_PLACE_CHAIN_PREFIX "%s", word);
    }
    OMXC_POST(next == nsegs + 1);
}

/**
 * @brief Whether the member uri heads or continues the replacement of members that are still in the run: a controller that
 * reloads a scene adds the new plugins before it removes the old ones, so for that while the rack lists each twice.
 *
 * PRE: list holds n instances in the order they were added; uri and replaced are not NULL.
 * POST: *replaced is 1 when the run is a replacement: uri is among the n, no plugin is there more than twice with it, and
 *       from the first plugin that is there again on every one is, in whatever order. Then the members before that first
 *       one are returned, 1 to n, to be counted without uri. Otherwise *replaced is 0 and n is returned, to be counted
 *       with uri. A chain that names plugins twice on purpose, A B A or A B A B, is the same list and is read as a
 *       replacement: its figure lacks the second ones until another plugin follows them.
 */
static int replaced_run(instance_t *const *list, int n, const char *uri, int *replaced)
{
    int first = n, k, j;

    OMXC_PRE(uri != NULL && replaced != NULL && (list != NULL || n == 0));
    *replaced = 0;
    for (k = 0; k <= n; k++)
    {
        const char *u = k < n ? list[k]->uri : uri;
        int before = 0;

        for (j = 0; j < k; j++)
            before += !strcmp(list[j]->uri, u);
        if (before > 1 || (!before && *replaced))
        {
            *replaced = 0;
            return n;
        }
        if (before && !*replaced)
        {
            first = k;
            *replaced = 1;
        }
    }
    OMXC_POST(first <= n && (!*replaced || first > 0));
    return first;
}

/**
 * @brief The figure of a rack's serial run (docs/planner.md 7(e)), with the member add in it: every member that takes the
 * rack's signal, whatever worker or segment it runs in, since each waits for the one before it in the same period.
 *
 * PRE: 0 <= rack < MAX_INSTANCE; add is the member uri names, NULL for the run without it; uri is not NULL; self is the
 *      instance uri stands for, -1 for one not in the rack yet; the store is open (g_qual), or there is none.
 * POST: 0 or more, or PLANNER_COST_UNKNOWN for no member at all or when memory runs out. A sibling is not counted, self
 *       is counted once, and so is a plugin that is there twice because it is being replaced (replaced_run).
 */
static double rack_figure(int rack, int self, const char *uri, const planner_member_t *add)
{
    const rack_t *r = (OMXC_PRE(uri != NULL && rack >= 0 && rack < MAX_INSTANCE), g_rack[rack]);
    const chain_t *c = g_chain[rack];
    instance_t **list = calloc((r ? r->n : 0) + (c ? c->n : 0) + 1, sizeof(*list));
    double figure;
    int k, once, replaced, n = 0;

    if (!list)
        return PLANNER_COST_UNKNOWN;
    for (k = 0; r && k < r->n; k++)
    {
        instance_t *i = g_inst[r->m[k].id];

        if (i && i->id != self && !rack_sibling(i))
            list[n++] = i;
    }
    /* the members a chain verb gave the rack's own chain, which the rack does not list */
    for (k = 0; c && k < c->n; k++)
        if (g_inst[c->ids[k]] && c->ids[k] != self && g_rack_of[c->ids[k]] != rack + 1)
            list[n++] = g_inst[c->ids[k]];
    once = replaced_run(list, n, uri, &replaced);
    figure = members_figure(list, once, replaced ? NULL : add);
    free(list);
    OMXC_POST(figure >= 0 || figure == PLANNER_COST_UNKNOWN);
    return figure;
}

/* the pool of the shared worker of the binary the row fmt resolves for fwd, bin<key> (docs/groupings.md, #400): the key
 * the FNV-1a 64 of the binary's resolved path, so two names of one file are one pool. Pre: name holds size bytes. Post:
 * 1 with name a pool name, or 0 when the row resolves no binary for fwd (a format with none, a file not found) */
static int binary_pool(const char *fwd, int fmt, char *name, size_t size)
{
    const format_t *f = format_at(fmt);
    char path[PATH_MAX], real[PATH_MAX];

    if (!f->binary || f->binary(fwd, search_of(fmt), path, sizeof(path)) != 0)
        return 0;
    return snprintf(name, size, PHD_BINARY_POOL_PREFIX "%0*llx", PHD_BINARY_POOL_KEY_DIGITS,
                    (unsigned long long)fs_fnv1a64(FS_FNV1A64_BASIS, realpath(path, real) ? real : path)) < (int)size &&
           phd_pool_name_valid(name);
}

/**
 * The placement of uri (forwarded as fwd, run by the row fmt) for the mode asked for by `by`, in the rack (-1 for none):
 * auto decides from the qualification store, its pin, isolation verdict, history, cost and edge, as the planner judges
 * one member; a mode a person names wins a performance conflict, noted in the reasons, and is refused on a safety one.
 *
 * PRE: fwd and mode are not NULL; d is writable; self is the instance a place moves, -1 for an add; no read of the store
 * is open.
 * POST: under auto in a rack, a sibling (a source by its descriptor: descriptors_source) that no safety or performance
 * reason keeps own is placed pool:rack<rack> and its reasons carry sibling, never chain; its cost is its own, never
 * added to the rack's chain's; a rack with ports=member has none. A plugin whose descriptor is not in place yet is decided as a member in series. Under auto
 * with no rack, one that no safety or performance reason (nor a thread pool its pin grants) keeps own is placed
 * pool:bin<key>, the shared worker of its binary (binary_pool, #400), and its reasons carry shared-binary. One isolated
 * for real-time faults only is placed chain or own, never in a pool: what would put it in one is a safety conflict. No
 * read of the store is open.
 */
static void decide(const char *fwd, int fmt, const char *mode, int by, int rack, int self, decision_t *d)
{
    planner_settings_t s;
    planner_member_t m;
    planner_history_t h;
    char cost_text[32], percent_text[32];
    double figure, deadline = plan_deadline();
    int alone, safety = 0, perf = 0, pin = plan_pin(fwd), pool_cores = format_at(fmt)->thread_pool && pins_pool_cores(fwd);
    int shared = 0, over, apart = 0, isolated;
    const char *day;
    char binary[PHD_POOL_NAME_MAX + 1];
    int sibling = rack >= 0 && !rack_ports(rack) && descriptors_source(fwd) == 1;
    const char *alone_word = NULL;

    OMXC_PRE(fwd != NULL && mode != NULL && d != NULL && g_qual == NULL);
    memset(d, 0, sizeof(*d));
    plan_settings(&s);
    /* the store's verdict of the plugin's files as they are now, before it is read: a plugin no add of this daemon looked
     * up yet has its store pin only from here, and a placement decided on no pin is decided on no verdict (#421) */
    if (s.require_pins)
    {
        pins_resolve(format_at(fmt), fwd, search_of(fmt));
        pin = plan_pin(fwd);
        pool_cores = format_at(fmt)->thread_pool && pins_pool_cores(fwd);
    }
    memset(&m, 0, sizeof(m));
    m.klass = plan_class(fmt);
    m.pin = pin;
    m.world_ok = world_found(fmt, &fwd, 1) > 0;
    g_qual = qualcost_store();
    m.cost = plan_cost(fwd);
    m.median = plan_median(fwd);
    m.chain_members = chain_capacity(fmt);
    m.history = plan_history(fwd, 0, &h);
    m.sibling = sibling;
    /* the figure of the rack's serial run with this member in it (docs/planner.md 7(e)); a sibling takes no signal of the
     * rack, so its cost is never added, and with no rack there is no run */
    figure = rack >= 0 && rack < MAX_INSTANCE && !sibling ? rack_figure(rack, self, fwd, &m) : PLANNER_COST_UNKNOWN;
    over = figure > deadline;
    /* past the deadline with it: the member that takes the run there, and one that is past it alone, runs apart, where
     * its own cost is seen and a crash is its own. That does not keep a late block there: the members in series wait for
     * each other, so it can make the graph late. The members after it stay together, a client each would only add to the
     * run */
    if (over)
        apart = rack_figure(rack, self, fwd, NULL) <= deadline || planner_figure(&m, 1) > deadline;
    g_qual = NULL;
    alone = planner_alone_reason(&s, &m);
    switch (alone)
    {
        case PLANNER_REASON_REFUSED:
        case PLANNER_REASON_VERDICT_ISOLATED:
            safety = 1;
            alone_word = OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_NEEDS_ISOLATION;
            break;
        case PLANNER_REASON_NO_PIN:
        case PLANNER_REASON_NO_VERDICT:
        case PLANNER_REASON_FORMAT_WORLD:
            safety = 1;
            alone_word = OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_NOT_QUALIFIED_SHARED;
            break;
        case PLANNER_REASON_HISTORY_CRASHED:
        case PLANNER_REASON_HISTORY_XRUNS:
            perf = 1;
            alone_word = OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_HISTORY;
            break;
        default:
            break;
    }
    /* its own chain is the one worker it shares: with no rack, as a sibling, which runs beside the chain, or in a pool a
     * person names, it is as any isolated plugin */
    if (!safety && s.require_pins && pin == PLANNER_PIN_OWN_CHAIN &&
        (rack < 0 || mode_is(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL) ||
         (sibling && !strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO))))
    {
        safety = 1;
        perf = 0;
        alone_word = OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_NEEDS_ISOLATION;
    }
    /* a format whose pin holds only in a world of the plugin's own shares no worker while pins are read, unless its
     * shared worker's world grows by each member (docs/placement.md, Pinned LV2 plugins in a shared worker) */
    if (!safety && s.require_pins && format_at(fmt)->pinned_own_only && !format_at(fmt)->world_grows)
    {
        safety = 1;
        alone_word = OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_NOT_QUALIFIED_SHARED;
    }
    /* the rack's serial run past the deadline with this member in it (docs/planner.md 7(e)): a prediction, so never a
     * refusal. The member is placed, and the reasons say what the run would take, rounded up */
    if (over)
        snprintf(percent_text, sizeof(percent_text), "%d", (int)ceil(figure * 100.0));
    if (m.cost != PLANNER_COST_UNKNOWN)
        snprintf(cost_text, sizeof(cost_text), "%.3f", m.cost);

    if (by == RACK_BY_PERSON)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_PERSON_CHOICE, NULL);
    else if (by == RACK_BY_RACK)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_RACK_DEFAULT, NULL);

    if (!strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO))
    {
        /* one with no rack would start a worker of its own: it shares its binary's instead, one load of the file and
         * one entry.init, unless a safety or performance reason, or a thread pool its pin grants (never a pool's),
         * keeps it alone (#400) */
        shared = !safety && !perf && rack < 0 && !(pool_cores && s.require_pins) && binary_pool(fwd, fmt, binary, sizeof(binary));
        if (shared)
            snprintf(d->placed, sizeof(d->placed), OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR
                     "%s", binary);
        else if (safety || perf || apart || rack < 0)
            snprintf(d->placed, sizeof(d->placed), "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN);
        /* a sibling runs beside the chain, one client of its own in the rack's pool, so JACK runs it in parallel */
        else if (sibling)
            snprintf(d->placed, sizeof(d->placed), OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR
                     PHD_RACK_POOL_PREFIX "%d", rack);
        else
            snprintf(d->placed, sizeof(d->placed), "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN);
    }
    else if (mode_is(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN))
        snprintf(d->placed, sizeof(d->placed), "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN);
    else if (mode_is(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN))
    {
        if (rack < 0)
        {
            d->invalid = 1;
            return;
        }
        snprintf(d->placed, sizeof(d->placed), "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN);
    }
    else if (!strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL))
    {
        /* a bare pool is the rack's own, rack<rack>; with no rack, the pool of that word's name */
        if (rack >= 0)
            snprintf(d->placed, sizeof(d->placed), OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR
                     PHD_RACK_POOL_PREFIX "%d", rack);
        else
            snprintf(d->placed, sizeof(d->placed), OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR
                     "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL);
    }
    else
        snprintf(d->placed, sizeof(d->placed), "%s", mode);

    /* a safety conflict: a shared worker the qualification forbids is refused by name, never placed elsewhere */
    if (safety && strcmp(d->placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN))
    {
        snprintf(d->why, sizeof(d->why), "%s", alone_word);
        return;
    }
    /* an older record in use is named by its day, once: by the word of the isolation, or by the pin's */
    day = s.require_pins ? pins_older(fwd) : NULL;
    isolated = safety && !strcmp(alone_word, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_NEEDS_ISOLATION);
    if (!s.require_pins)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_PINS_OFF, NULL);
    else if (pin != PLANNER_PIN_NONE)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_PINNED, isolated ? NULL : day);
    if (safety)
        reason(d, alone_word, isolated ? day : NULL);
    else if (s.require_pins && pin == PLANNER_PIN_IN_PROCESS)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_QUALIFIED_SHARED, NULL);
    if (shared)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_SHARED_BINARY, NULL);
    else if (!safety && !perf && rack < 0 && !strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO))
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_NO_RACK, NULL);
    if (!safety && !perf && sibling && !strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO))
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_SIBLING, NULL);
    /* a performance conflict: auto runs it own; a mode a person named stands, and the reasons say what it costs */
    if (perf)
        reason(d, alone_word, NULL);
    /* a run that passes the deadline with the member: placed, and told what it would take */
    if (over)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_DEADLINE_OVER, percent_text);
    if (m.cost != PLANNER_COST_UNKNOWN)
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_MEASURED_COST, cost_text);
    else
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_COST_UNKNOWN, NULL);
    if (pool_cores && s.require_pins && !mode_is(d->placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL))
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_THREAD_POOL, NULL);
    OMXC_POST(d->placed[0] != '\0' && g_qual == NULL);
}

/* resp -546 <mode> own <reason>: the safety refusal, REFUSED placement <mode>: plugin requires own (<reason>) */
static char *refusal(const char *mode, const decision_t *d)
{
    char buf[160];

    snprintf(buf, sizeof(buf), "resp %d %s %s %s", OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_REFUSED_RESP, mode,
             OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN, d->why);
    return strdup(buf);
}

/* the placement word the add of a decision takes: own, chain:<rack>, pool:<name> */
static void add_place(const decision_t *d, int rack, char *out, size_t size)
{
    size_t n = strlen(OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR);

    if (!strcmp(d->placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN))
        snprintf(out, size, PHD_PLACE_CHAIN_PREFIX "%d", rack);
    else if (!strncmp(d->placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR, n))
        snprintf(out, size, PHD_PLACE_POOL_PREFIX "%s", d->placed + n);
    else
        snprintf(out, size, "%s", PHD_PLACE_OWN);
}

/**
 * @brief The add of a plugin the rack's chain cannot hold, made again own (omx-clap#299).
 *
 * A chain's worker refuses a member it cannot run in series: an instrument, which has no audio input for the walk, or a
 * plugin wider than the walk. That is no safety conflict (those are refused by name before any worker is asked, decide),
 * so the add is not lost: the plugin runs in a worker of its own, and the reasons say why, chain-refused:<code> with the
 * worker's own answer.
 *
 * @param uri the plugin, as the add named it
 * @param id its instance
 * @param client the jack client name the add named, or NULL
 * @param refused the add's reply into the chain, freed here
 * @param d the decision: its reasons gain chain-refused:<code>
 * @return the add's reply own, malloc'd
 * @pre g_chain_refusal is the worker's code; no instance id exists (the refused add left nothing of it)
 * @post on success, instance id exists in a worker of place own; g_chain_refusal is 0
 */
static char *chain_refused_own(const char *uri, int id, const char *client, char *refused, decision_t *d)
{
    char code[16];
    char *reply;

    assert(uri && d && id >= 0);
    snprintf(code, sizeof(code), "%d", g_chain_refusal);
    free(refused);
    if (g_inst[id])
    {
        /* the precondition does not hold: the refused add left an instance, so a second one is not made */
        fprintf(stderr, "plugin-hostd: instance %d is still there after its chain refused it; it is not added own\n", id);
        g_chain_refusal = 0;
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    }
    fprintf(stderr, "plugin-hostd: the chain's worker refused instance %d as a member (resp %s); it runs own\n", id, code);
    reply = add(uri, id, PHD_PLACE_OWN, client, -1, 0);
    if (resp_code(reply) >= 0)
    {
        reason(d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_CHAIN_REFUSED, code);
        if (!g_inst[id] || g_inst[id]->chain)
            fprintf(stderr, "plugin-hostd: instance %d answered own but is not in a worker of its own\n", id);
    }
    g_chain_refusal = 0;
    assert(reply && g_chain_refusal == 0);
    return reply;
}

/**
 * @brief Whether an add or a place may name the segment seg of a rack: none (-1), or one a rack with ports=member has.
 *
 * PRE: none.
 * POST: 0 or 1. Nothing is changed.
 */
static int segment_valid(int rack, int seg)
{
    int valid = seg == -1 || (rack_ports(rack) && seg >= 0 && seg < RACK_SEGMENTS);

    OMXC_POST(!valid || seg < RACK_SEGMENTS);
    return valid;
}

/**
 * @brief An add with a placement, a rack or both, while its files' digests are held (sup_add_placed).
 *
 * PRE: uri is not NULL.
 * POST: a malloc'd reply, or NULL when memory ran out; a segment opened for a member that did not join it is gone.
 */
static char *add_placed(const char *uri, int id, int rack, int named, const char *mode, const char *client)
{
    const char *fwd, *request = mode ? mode : NULL;
    int fmt, by = RACK_BY_PERSON;
    rack_t *r = rack_at(rack, 0);
    chain_t *seg = NULL;
    decision_t d;
    char place[64], *reply, *out;
    int kept_out = 0;
    size_t size;

    OMXC_PRE(uri != NULL);
    fmt = format_of_uri(uri, &fwd);
    if ((rack != -1 && (rack < 0 || rack >= MAX_INSTANCE)) || (mode && !mode_valid(mode)) || !segment_valid(rack, named))
        return sup_resp(ERR_INVALID_OPERATION);
    if (id < 0 || id >= MAX_INSTANCE)
        return sup_resp(ERR_INSTANCE_INVALID);
    if (g_inst[id])
        return sup_resp(ERR_INSTANCE_ALREADY_EXISTS);
    fmt = format_route(&g_conf, fmt, fwd);
    /* no place=: the rack's placement=, auto when it named none */
    if (!request)
    {
        request = r ? r->deflt : OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO;
        by = strcmp(request, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO) ? RACK_BY_RACK : RACK_BY_AUTO;
    }
    else if (!strcmp(request, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO))
        by = RACK_BY_AUTO;
    sup_pins_poll();
    decide(fwd, fmt, request, by, rack, -1, &d);
    if (d.invalid)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    if (d.why[0])
        return refusal(request, &d);
    add_place(&d, rack, place, sizeof(place));
    /* a member placed chain goes on in the rack's last segment, or opens the next one: where that is full, never a
     * member its worker's chain cannot hold (#390), where the member before it runs apart, never a member heard before one
     * it follows (#164), and where its pin keeps it from the other chains of that segment's worker */
    if (rack_ports(rack) && !strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN))
    {
        seg = rack_run(rack, named > 0 ? named : 0);
        if (!seg)
            return sup_resp(ERR_MEMORY_ALLOCATION);
    }
    else if (rack >= 0 && !strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN))
    {
        chain_t *tail = rack_tail(rack);

        if (rack_opens(rack, fmt, fwd))
        {
            seg = rack_segment_new(rack);
            if (!seg)
                return sup_resp(ERR_MEMORY_ALLOCATION);
        }
        else if (tail && tail->racked)
            seg = tail;
    }
    /* the planner design v2.1 slice (b): a rack's chain that auto placed, and no person, starts in a packed worker */
    if (seg && rack_ports(rack) && !format_at(chain_start_row(fmt))->native_chain)
    {
        /* mod-host's row: its worker runs no chain in one client, so no member's ports can be there; nothing is started */
        g_chain_refusal = ERR_INVALID_OPERATION;
        reply = sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    }
    else
        reply = add_in(uri, id, place, client, -1,
                       by == RACK_BY_AUTO && !strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN), seg);
    /* a segment opened for it that it did not join is forgotten, unless the refusal forgot it already */
    if (seg && rack_chain_listed(rack, seg) && !seg->n)
    {
        chain_free(seg);
        OMXC_POST(!rack_chain_listed(rack, seg));
    }
    /* with ports=member the links are the order, so a segment that cannot take it now (its worker is starting again, or
     * runs chains its pin keeps it from) is no reason to refuse the plugin: it runs own, as one its worker refused */
    if (seg && rack_ports(rack) && !g_chain_refusal &&
        (resp_code(reply) == OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP ||
         resp_code(reply) == OMX_REPLY_PLUGIN_HOSTD_CHAIN_MIXED_FORMAT_RESP))
        g_chain_refusal = resp_code(reply);
    if (resp_code(reply) < 0 && g_chain_refusal)
    {
        kept_out = g_chain_refusal;
        reply = chain_refused_own(uri, id, client, reply, &d);
    }
    if (resp_code(reply) < 0)
        return reply;
    /* the request persists in the rack, never the decision: auto stays auto, decided again at the next add */
    if (rack >= 0 && rack_join(rack, id, mode ? mode : by == RACK_BY_RACK ? request : OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO) != 0)
    {
        free(reply);
        free(sup_remove(id));
        return sup_resp(ERR_MEMORY_ALLOCATION);
    }
    if (rack_ports(rack))
    {
        rack_member(id)->seg = named > 0 ? named : 0;
        rack_member(id)->refused = kept_out;
    }
    if (g_inst[id])
        placed_of(g_inst[id], d.placed, sizeof(d.placed));
    size = strlen(reply) + strlen(d.placed) + strlen(d.reasons) + 4;
    out = malloc(size);
    if (!out)
        return reply;
    snprintf(out, size, "%s %s %s", reply, d.placed, d.reasons[0] ? d.reasons : PHD_WORD_NONE);
    free(reply);
    return out;
}

/** An add with a placement, a rack or both; supervisor.h says more. The plugin's place, its pin, its check and its
 * descriptor each ask for the digest of its files: they are hashed once (pins_hold).
 * PRE: uri is not NULL.
 * POST: the add's reply; none of its digests is kept. */
char *sup_add_placed(const char *uri, int id, int rack, int seg, const char *mode, const char *client)
{
    char *reply;

    OMXC_PRE(uri != NULL);
    pins_hold();
    reply = add_placed(uri, id, rack, seg, mode, client);
    pins_release();
    OMXC_POST(!reply || *reply);
    return reply;
}

/**
 * @brief The member of a rack that comes before an instance (step -1) or after it (step 1) in the signal: siblings, which
 * take none, are passed over.
 *
 * PRE: id is an instance of the rack; step is -1 or 1.
 * POST: an instance of the table, or NULL for none. No worker, chain or rack changes.
 */
static const instance_t *rack_neighbour(int rack, int id, int step)
{
    const rack_t *r = (OMXC_PRE(rack >= 0 && rack < MAX_INSTANCE && (step == -1 || step == 1)), g_rack[rack]);
    const instance_t *found = NULL;
    int k;

    for (k = 0; r && k < r->n && r->m[k].id != id; k++)
        ;
    for (k += step; r && k >= 0 && k < r->n && !found; k += step)
        if (g_inst[r->m[k].id] && !rack_sibling(g_inst[r->m[k].id]))
            found = g_inst[r->m[k].id];
    OMXC_POST(!found || found->id != id);
    return found;
}

/**
 * @brief An instance out of its chain, into a worker of its own: the others go on in the chain, and where the instance
 * stood in the middle of a rack's chain, the members behind it run in the rack's next chain from now on, in a worker that
 * starts with them. A chain is one client, so left in one they would all be heard before the instance.
 *
 * PRE: i runs in a chain; rack is its rack, -1 for none.
 * POST: SUCCESS with i in no chain; or the chain verb's code: chain-instance-busy for a plan's segment, nothing moved,
 *       a memory refusal, or placement-invalid when a worker refused the others.
 */
static int place_out(instance_t *i, int rack)
{
    chain_t *c = (OMXC_PRE(i != NULL && i->chain != NULL), i->chain), *rest;
    int id = c->id, *ids, at, k, n, rc = SUCCESS;

    if (c->planned)
        return OMX_REPLY_PLUGIN_HOSTD_CHAIN_INSTANCE_BUSY_RESP;
    /* the memory comes first: nothing has moved */
    ids = malloc(c->n * sizeof(int));
    if (!ids)
        return ERR_MEMORY_ALLOCATION;
    for (at = 0; at < c->n && c->ids[at] != i->id; at++)
        ;
    if (id == rack && at > 0 && at < c->n - 1)
    {
        rest = rack_segment_new(rack);
        if (rest)
            rest->ids = malloc((c->n - at - 1) * sizeof(int));
        if (!rest || !rest->ids)
        {
            if (rest)
                chain_free(rest);
            free(ids);
            return ERR_MEMORY_ALLOCATION;
        }
        rest->n = c->n - at - 1;
        memcpy(rest->ids, c->ids + at + 1, rest->n * sizeof(int));
        for (k = 0; k < rest->n; k++)
            g_inst[rest->ids[k]]->chain = rest;
        c->n = at + 1;
        rack_order(rack);
        /* one with no memory to form yet is the tick's to try again */
        (void)chain_form(rest);
        if (rack_segment_listed(rest) && rest->refused)
            chain_refused(rest);
    }
    /* c may have gone with its worker, as in chain_declare */
    if (g_chain[id] == c || rack_segment_listed(c))
    {
        for (k = n = 0; k < c->n; k++)
            if (c->ids[k] != i->id)
                ids[n++] = c->ids[k];
        if (n)
            rc = chain_declare(c, NULL, ids, n, id == rack ? rack : -1);
        else
            chain_end(c);
    }
    free(ids);
    OMXC_POST(rc != SUCCESS || !i->chain);
    return rc;
}

/**
 * @brief An instance into the chain of its rack that its place in the signal gives: with the member before it and the one
 * after it, whose chains then are one; where that is too long for a worker, or cannot be one chain, with the one before
 * it, with the one after it, or in a chain of its own.
 *
 * PRE: i runs in no chain; rack is its rack.
 * POST: SUCCESS with i in a chain of the rack, or the chain gone with its worker; or the chain verb's code for the last
 *       of these ways, placement-invalid for a member between two of a full chain.
 */
static int place_chain(instance_t *i, int rack)
{
    static const struct { int before, after; } way[] = { { 1, 1 }, { 1, 0 }, { 0, 1 }, { 0, 0 } };
    const instance_t *before = (OMXC_PRE(i != NULL && !i->chain && rack >= 0 && rack < MAX_INSTANCE),
                                rack_neighbour(rack, i->id, -1)), *after = rack_neighbour(rack, i->id, 1);
    chain_t *a = before && before->chain && before->chain->id == rack && !before->chain->planned ? before->chain : NULL;
    chain_t *b = after && after->chain && after->chain->id == rack && !after->chain->planned ? after->chain : NULL;
    chain_t *c = NULL, *opened = NULL;
    int cap = chain_capacity(i->fmt), between = a && a == b, at = 0, k, n, w, rc = OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    int *ids = malloc(((a ? a->n : 0) + (b ? b->n : 0) + 1) * sizeof(int));

    if (!ids)
        return ERR_MEMORY_ALLOCATION;
    if (between)
        b = NULL;
    for (k = 0; a && k < a->n; k++)
        if (a->ids[k] == before->id)
            at = k + 1;
    /* one that stands between two members of one chain has only its place there */
    for (w = between ? 1 : 0; w < (between ? 2 : (int)(sizeof(way) / sizeof(way[0]))); w++)
    {
        chain_t *x = way[w].before ? a : NULL, *y = way[w].after ? b : NULL;

        if ((way[w].before && !a) || (way[w].after && !b))
            continue;
        for (k = n = 0; x && k < at; k++)
            ids[n++] = x->ids[k];
        ids[n++] = i->id;
        for (k = at; x && k < x->n; k++)
            ids[n++] = x->ids[k];
        for (k = 0; y && k < y->n; k++)
            ids[n++] = y->ids[k];
        if (cap > 0 && n > cap)
            continue;
        c = x ? x : y;
        rc = chain_takes(ids, n, c, x ? y : NULL);
        if (rc != SUCCESS && rc != ERR_MEMORY_ALLOCATION)
            continue;
        if (rc == SUCCESS && !c && !(c = opened = rack_segment_new(rack)))
            rc = ERR_MEMORY_ALLOCATION;
        if (rc == SUCCESS)
            rc = chain_declare(c, x ? y : NULL, ids, n, rack);
        break;
    }
    /* no memory for its member: the segment opened for it is forgotten */
    if (opened && rack_segment_listed(opened) && !opened->n)
        chain_free(opened);
    free(ids);
    OMXC_POST(rc <= SUCCESS);
    return rc;
}

/**
 * @brief An instance into a pool's worker: one that runs and has room takes it as a chain's worker takes a member that
 * joins (its add, its state, its ledger, its connections); else a new worker of that pool is started with it.
 *
 * PRE: i is an instance of the table; name is a pool's name.
 * POST: SUCCESS when i went to a worker of the pool, which may have died on it, its death handled; else i runs where it
 *       ran. It is in the table either way.
 */
static int to_pool(instance_t *i, const char *name)
{
    int full, unavailable, rc;
    worker_t *w = (OMXC_PRE(i != NULL && name != NULL), pool_worker(i->fmt, name, &full, &unavailable));
    char place[64], dir[PATH_MAX], msg[PATH_MAX + 16];

    if (!w)
    {
        int siblings = pool_siblings(i->fmt, name);

        if (siblings)
            snprintf(place, sizeof(place), PHD_PLACE_POOL_PREFIX "%s" PHD_POOL_SIBLING_SEPARATOR "%d", name, siblings + 1);
        else
            snprintf(place, sizeof(place), PHD_PLACE_POOL_PREFIX "%s", name);
        w = worker_new(i->fmt, place);
        if (!w)
            return ERR_MEMORY_ALLOCATION;
        evict(i);
        worker_attach(w, i);
        respawn(w);
        return SUCCESS;
    }
    if (worker_reserve(w, w->ninst + 1) != 0)
        return ERR_MEMORY_ALLOCATION;
    /* the running pool sees the plugin's files before it is moved: its world grows by them, or it stays where it runs */
    if ((rc = world_admit(w, i->fmt, i->uri)) != SUCCESS)
        return rc;
    evict(i);
    worker_attach(w, i);
    if (replay_add(w, i) < 0)
        return SUCCESS;
    if (!i->unreplayed && i->ckpt_ns && ckpt_alone(i->id, dir, sizeof(dir)))
    {
        snprintf(msg, sizeof(msg), STATE_LOAD, dir);
        if (replay_line(w, msg) != RPC_OK)
        {
            rm_tree(dir);
            on_death(w, i->id);
            return SUCCESS;
        }
        rm_tree(dir);
    }
    if (!i->unreplayed && replay_tail(w, i) >= 0 && replay_conns(w, i) >= 0)
        event(PHD_EVENT_INSTANCE_RESTORED_FMT, i->id, w->k);
    OMXC_POST(g_inst[i->id] == i);
    return SUCCESS;
}

/**
 * @brief An instance into the segment seg of its rack with ports=member, from another segment or from a worker of its own.
 *
 * PRE: i is an instance of the table; rack_ports(rack); 0 <= seg < RACK_SEGMENTS.
 * POST: SUCCESS with i a member of the segment, in its worker unless the plugin is quarantined; or the code that kept it out,
 *       i then in no chain when a worker refused it, else where it was. A segment opened for it that it did not join is gone.
 */
static int place_in_run(instance_t *i, int rack, int seg)
{
    chain_t *c = (OMXC_PRE(i != NULL && rack_ports(rack) && seg >= 0 && seg < RACK_SEGMENTS), NULL);
    int cap = chain_capacity(i->fmt), k, n, held = 0, rc, *ids = NULL;

    if (!format_at(chain_start_row(i->fmt))->native_chain)
        return ERR_INVALID_OPERATION;
    if (meta_of(i->id)->quarantined)
        return OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    c = rack_run(rack, seg);
    if (!c)
        return ERR_MEMORY_ALLOCATION;
    if (i->chain == c && worker_runs(i->w, c))
        return SUCCESS;
    n = c->n;
    ids = malloc((n + 1) * sizeof(int));
    for (k = 0; ids && k < n; k++)
    {
        ids[k] = c->ids[k];
        held |= ids[k] == i->id;
    }
    if (ids && !held)
        ids[n++] = i->id;
    if (!ids)
        rc = ERR_MEMORY_ALLOCATION;
    else if (cap > 0 && n > cap)
        rc = OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP;
    else
        rc = chain_takes(ids, n, c, i->chain);
    if (rc == SUCCESS)
    {
        /* its old segment goes with it when it was the last there; the worker they shared is told by the move */
        if (i->chain != c)
            chain_leave(i);
        if (!c->w)
        {
            worker_t *w = rack_worker(c, i->fmt, i->uri);

            if (w && worker_take_chain(w, c) == 0)
                c->w = w;
        }
        rc = chain_declare(c, NULL, ids, n, -1);
    }
    free(ids);
    if (rack_chain_listed(rack, c) && !c->n)
        chain_free(c);
    if (rc == SUCCESS && i->unfit)
    {
        rc = i->unfit;
        unfit_own(i);
    }
    OMXC_POST(rc <= SUCCESS);
    return rc;
}

/**
 * @brief An instance of a rack with ports=member out of its segment, to a worker of its own or a pool. The members behind it
 * stay where they are: the links are the order, and which segment runs after it is its controller's to name.
 *
 * PRE: i is an instance of the table; placed is own or pool:<name>.
 * POST: SUCCESS with i in no chain, in the worker placed says or where it ran when memory ran out; or to_pool's code.
 */
static int place_apart(instance_t *i, const char *placed)
{
    const size_t pn = strlen(OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR);
    char now[48];
    int rc = SUCCESS;

    OMXC_PRE(i != NULL && placed != NULL);
    chain_leave(i);
    placed_of(i, now, sizeof(now));
    if (!strncmp(placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR, pn))
        rc = strcmp(now, placed) ? to_pool(i, placed + pn) : SUCCESS;
    /* out of its segment it is said to run own, and it still is in the rack's worker: the worker's place decides */
    else if (i->w && strncmp(i->w->place, PHD_PLACE_OWN, strlen(PHD_PLACE_OWN)))
        to_own(i);
    OMXC_POST(!i->chain);
    return rc;
}

/**
 * @brief The number of the segment an instance runs in, as its worker knows it: a crashed member is of its chain still, and
 * runs in a worker of its own.
 *
 * PRE: i is not NULL.
 * POST: 0 or more, or -1 for an instance that runs in no segment.
 */
static int ran_in(const instance_t *i)
{
    int wire = (OMXC_PRE(i != NULL), i->chain && i->w == i->chain->w ? i->chain->wire : -1);

    OMXC_POST(wire >= -1);
    return wire;
}

/**
 * @brief The place verb; supervisor.h says more.
 *
 * PRE: mode is not NULL.
 * POST: a malloc'd reply, or NULL when memory ran out; the rack keeps the mode of a place that was not refused.
 */
char *sup_place(int id, const char *mode, int to, int seg)
{
    instance_t *i = instance_of(id);
    rack_member_t *member = rack_member(id);
    int rack = member ? g_rack_of[id] - 1 : -1, by, rc = SUCCESS;
    char now[48], *out;
    decision_t d;
    pid_t before;
    int ran, kept_out = 0;
    size_t size;

    OMXC_PRE(mode != NULL);
    if (!mode_valid(mode))
        return sup_resp(ERR_INVALID_OPERATION);
    if (!i)
        return sup_resp(ERR_INSTANCE_NON_EXISTS);
    /* place moves a plugin within its rack: another one, or a segment of a rack that has none, is no place */
    if (to != -1 && (to != rack || !segment_valid(rack, seg)))
        return sup_resp(ERR_INVALID_OPERATION);
    by = strcmp(mode, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO) ? RACK_BY_PERSON : RACK_BY_AUTO;
    decide(i->uri, i->fmt, mode, by, rack, id, &d);
    if (d.invalid)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);
    if (d.why[0])
        return refusal(mode, &d);
    placed_of(i, now, sizeof(now));
    before = i->w ? i->w->pid : 0;
    ran = ran_in(i);
    if (rack_ports(rack))
    {
        int asked = to == -1 ? member->seg : seg > 0 ? seg : 0;

        if (!strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN))
        {
            char code[16];

            rc = place_in_run(i, rack, asked);
            /* auto is never refused for what a segment cannot hold: the plugin runs own, and the reasons say why */
            if (rc != SUCCESS && rc != ERR_MEMORY_ALLOCATION && by == RACK_BY_AUTO)
            {
                snprintf(code, sizeof(code), "%d", rc);
                reason(&d, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_CHAIN_REFUSED, code);
                kept_out = rc;
                rc = place_apart(i, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN);
            }
        }
        else
            rc = place_apart(i, d.placed);
        if (rc != SUCCESS)
            return sup_resp(rc);
        /* a place that was refused names no segment for the next one */
        member->seg = asked;
    }
    else if (strcmp(now, d.placed))
    {
        size_t pn = strlen(OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR);

        if (!strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN))
            rc = place_chain(i, rack);
        else if (i->chain)
            rc = place_out(i, rack);
        if (rc == SUCCESS && !strncmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_POOL PHD_PLACE_MODE_NAME_SEPARATOR, pn))
            rc = to_pool(i, d.placed + pn);
        else if (rc == SUCCESS && strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN) && g_inst[id] && g_inst[id]->w &&
                 strncmp(g_inst[id]->w->place, PHD_PLACE_OWN, strlen(PHD_PLACE_OWN)))
            to_own(g_inst[id]);
        if (rc != SUCCESS)
            return sup_resp(rc);
    }
    i = g_inst[id];
    if (member)
    {
        member->refused = kept_out;
        snprintf(member->request, sizeof(member->request), "%s", mode);
        OMXC_POST(member->request[0] != '\0');
    }
    if (i)
        placed_of(i, d.placed, sizeof(d.placed));
    size = strlen(d.placed) + strlen(d.reasons) + 32;
    out = malloc(size);
    if (!out)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    snprintf(out, size, "resp 0 %s %s %s", d.placed, d.reasons[0] ? d.reasons : PHD_WORD_NONE,
             i && i->w && i->w->pid == before && before && (!rack_ports(rack) || ran_in(i) == ran) ? PHD_PLACE_UNCHANGED : PHD_PLACE_RESTART);
    return out;
}

/**
 * @brief A rack whose members have ports of their own: rack_set <rack> ports=member client=<name>; supervisor.h says more.
 *
 * PRE: client is not NULL.
 * POST: a malloc'd reply, or NULL when memory ran out; on resp 0 rack_ports(rack), its client the name; else nothing changed.
 */
char *sup_rack_set_ports(int rack, const char *client)
{
    size_t n = (OMXC_PRE(client != NULL), strlen(client));
    rack_t *r;
    int k;

    /* a client's name with room for the longest segment's: JACK would cut it, and two segments would have one name */
    if (rack < 0 || rack >= MAX_INSTANCE || !n || n + strlen("_999") >= RACK_CLIENT_SIZE || strpbrk(client, ": \t"))
        return sup_resp(ERR_INVALID_OPERATION);
    if (rack_ports(rack) && !strcmp(rack_ports(rack)->client, client))
        return sup_resp(SUCCESS);
    if ((g_rack[rack] && g_rack[rack]->n) || g_chain[rack])
        return sup_resp(ERR_INVALID_OPERATION);
    for (k = 0; k < g_nrsegs; k++)
        if (g_rsegs[k]->id == rack)
            return sup_resp(ERR_INVALID_OPERATION);
    for (k = 0; k < MAX_INSTANCE; k++)
        if ((k != rack && rack_ports(k) && clients_meet(client, g_rack[k]->client)) ||
            (g_inst[k] && clients_meet(client, g_inst[k]->client)))
            return sup_resp(ERR_INVALID_OPERATION);
    r = rack_at(rack, 1);
    if (!r)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    snprintf(r->client, sizeof(r->client), "%s", client);
    OMXC_POST(rack_ports(rack) == r);
    return sup_resp(SUCCESS);
}

char *sup_rack_set(int rack, const char *mode)
{
    rack_t *r;

    if (!mode_valid(mode))
        return sup_resp(ERR_INVALID_OPERATION);
    r = rack_at(rack, 1);
    if (!r)
        return sup_resp(rack < 0 || rack >= MAX_INSTANCE ? ERR_INVALID_OPERATION : ERR_MEMORY_ALLOCATION);
    snprintf(r->deflt, sizeof(r->deflt), "%s", mode);
    return sup_resp(SUCCESS);
}

char *sup_rack_get(int rack)
{
    rack_t *r;
    char *buf, placed[48];
    size_t used = 0, cap = 256;
    int k, any = 0;

    if (rack < 0 || rack >= MAX_INSTANCE)
        return sup_resp(ERR_INVALID_OPERATION);
    buf = malloc(cap);
    r = g_rack[rack];
    put(&buf, &used, &cap, "resp 0 %s ", r ? r->deflt : OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO);
    for (k = 0; r && k < r->n; k++)
    {
        instance_t *i = g_inst[r->m[k].id];

        if (!i)
            continue;
        placed_of(i, placed, sizeof(placed));
        put(&buf, &used, &cap, "%s%d" PHD_RACK_MEMBER_SEPARATOR "%s" PHD_RACK_MEMBER_SEPARATOR "%s", any ? "," : "",
            r->m[k].id, r->m[k].request, placed);
        any = 1;
    }
    if (!any)
        put(&buf, &used, &cap, PHD_WORD_NONE);
    for (k = any = 0; rack_ports(rack) && k < r->n; k++)
        if (r->m[k].refused && g_inst[r->m[k].id])
        {
            put(&buf, &used, &cap, "%s%d" PHD_RACK_MEMBER_SEPARATOR OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENT_REASONS_CHAIN_REFUSED
                PHD_PLACE_REASON_VALUE_SEPARATOR "%d", any ? "," : " ", r->m[k].id, r->m[k].refused);
            any = 1;
        }
    OMXC_POST(!buf || !strncmp(buf, "resp 0 ", strlen("resp 0 ")));
    return buf ? buf : sup_resp(ERR_MEMORY_ALLOCATION);
}
