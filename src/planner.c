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
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include <plugin-hostd/plugin_hostd_vocabulary.h>
#include <plugin-hostd/protocol.h>

#include "planner.h"

static const char *const g_reason_words[] = OMX_PLUGIN_HOSTD_GROUPING_REASONS_INIT;

const char *planner_reason_word(int reason)
{
    if (reason < 0 || reason >= PLANNER_REASON_COUNT || (size_t)reason >= sizeof(g_reason_words) / sizeof(g_reason_words[0]))
        return NULL;
    return g_reason_words[reason];
}

/* ---------------------------------------------------------------- what the history says */

/* The cost a member counts for in a segment: the larger of the qualification cost the supervisor read and the member's
 * cpu_p95_solo (the design note, The history record), since a group's worker time cannot be split among its members and
 * only the windows a plugin ran alone say what it costs. A cost nobody measured does not lower the other: when only one
 * is known that one stands. PLANNER_COST_UNKNOWN when neither is. */
static double member_cost(const planner_member_t *m)
{
    double cost = m->cost;

    /* PLANNER_COST_UNKNOWN is below every cost, so a solo cost also stands for a qualified one nobody has */
    if (m->history && m->history->cpu_p95_solo > cost)
        cost = m->history->cpu_p95_solo;
    return cost;
}

/* The reason the history keeps a member alone, or PLANNER_REASON_NONE. A crash is judged before the xruns: it is the
 * stronger evidence. Both only ever make the plan more careful than the pin; a member with no history is neutral. */
static int history_reason(const planner_member_t *m)
{
    if (!m->history)
        return PLANNER_REASON_NONE;
    if (m->history->crashed)
        return PLANNER_REASON_HISTORY_CRASHED;
    if (m->history->raises_xruns)
        return PLANNER_REASON_HISTORY_XRUNS;
    return PLANNER_REASON_NONE;
}

/* ---------------------------------------------------------------- the rules */

/* The rules that leave a member alone, in the order of the design note's table, the first that matches deciding. The
 * pin rules are read only while require_pins is on, as the daemon reads a pin only then. */
static int alone_reason(const planner_settings_t *s, const planner_member_t *m)
{
    int r;

    if (s->require_pins)
    {
        if (m->pin == PLANNER_PIN_REFUSED)
            return PLANNER_REASON_REFUSED;
        if (m->pin == PLANNER_PIN_NONE && !s->pins_first_use)
            return PLANNER_REASON_NO_PIN;
        /* a pin of first use has no verdict, and neither has a pin that was cleared after the add */
        if ((m->pin == PLANNER_PIN_NONE || m->pin == PLANNER_PIN_NO_VERDICT) && s->pins_first_use)
            return PLANNER_REASON_NO_VERDICT;
        if (m->pin == PLANNER_PIN_ISOLATED)
            return PLANNER_REASON_VERDICT_ISOLATED;
        if (!m->world_ok)
            return PLANNER_REASON_FORMAT_WORLD;
    }
    r = history_reason(m);
    if (r != PLANNER_REASON_NONE)
        return r;
    if (s->group_cost_max > 0 && member_cost(m) != PLANNER_COST_UNKNOWN && member_cost(m) > s->group_cost_max)
        return PLANNER_REASON_COST_OVER;
    return PLANNER_REASON_NONE;
}

/* whether a reason is one of the rules that leave a member alone whatever its neighbours */
static int is_alone_reason(int r)
{
    return r >= PLANNER_REASON_REFUSED && r <= PLANNER_REASON_COST_OVER;
}

/* the median of the costs the segment holds that are known; 0 when none is: a member of unknown cost counts as that */
int planner_alone_reason(const planner_settings_t *s, const planner_member_t *m)
{
    return alone_reason(s, m);
}

int planner_sibling(const planner_member_t *m)
{
    return m->sibling != 0;
}

double planner_member_cost(const planner_member_t *m)
{
    return member_cost(m);
}

static double assumed_cost(const planner_member_t *m, int first, int count)
{
    double known[PLANNER_MEMBERS_MAX];
    int k, j, n = 0;

    for (k = first; k < first + count; k++)
        if (member_cost(&m[k]) != PLANNER_COST_UNKNOWN)
        {
            for (j = n++; j > 0 && known[j - 1] > member_cost(&m[k]); j--)
                known[j] = known[j - 1];
            known[j] = member_cost(&m[k]);
        }
    if (!n)
        return 0;
    return n % 2 ? known[n / 2] : (known[n / 2 - 1] + known[n / 2]) / 2;
}

/* planner_plan's postcondition, checked on every plan it answers: the lengths add to n, no member but a segment's first
 * is a sibling, and every sibling after the first member that no rule leaves alone says sibling. A plan that breaks it
 * is a defect of the rules above; it is answered as -1, never applied. */
static int plan_post(const planner_member_t *m, int n, const planner_plan_t *out)
{
    int k, j, at = 0;

    for (k = 0; k < out->nseg; at += out->seg_len[k++])
        for (j = at + 1; j < at + out->seg_len[k] && j < n; j++)
            if (planner_sibling(&m[j]))
                return -1;
    if (at != n)
        return -1;
    for (k = 1; k < n; k++)
        if (planner_sibling(&m[k]) && out->reason[k] != PLANNER_REASON_SIBLING && !is_alone_reason(out->reason[k]))
            return -1;
    return 0;
}

int planner_plan(const planner_settings_t *s, const planner_member_t *m, int n, planner_plan_t *out)
{
    int k, first = 0, open = 0;     /* the open segment: m[first .. first + open) */
    double sum = 0;                 /* what its members' costs add to, the assumed ones included */

    if (n < 1 || n > PLANNER_MEMBERS_MAX)
        return -1;
    memset(out, 0, sizeof(*out));
    for (k = 0; k < n; k++)
        out->reason[k] = PLANNER_REASON_NONE;

    for (k = 0; k < n; k++)
    {
        int r = alone_reason(s, &m[k]);
        double cost = member_cost(&m[k]);

        if (r != PLANNER_REASON_NONE)
        {
            /* it shares with no one: the open segment ends before it, and it is a segment of one */
            if (open)
                out->seg_len[out->nseg++] = open;
            out->seg_len[out->nseg++] = 1;
            out->reason[k] = r;
            first = k + 1;
            open = 0;
            sum = 0;
            continue;
        }
        /* a sibling takes no output of the member before it: it starts a segment of its own, whatever follows, and
         * says so; the first member has nothing before it (the precondition) */
        if (k > 0 && planner_sibling(&m[k]))
        {
            if (open)
                out->seg_len[out->nseg++] = open;
            out->reason[k] = PLANNER_REASON_SIBLING;
            open = 0;
        }
        else if (open)
        {
            double own = cost == PLANNER_COST_UNKNOWN ? assumed_cost(m, first, open) : cost;

            if (strcmp(m[first].klass, m[k].klass))
                r = PLANNER_REASON_FORMAT_MIXED;
            else if (s->group_max > 0 && open >= s->group_max)
                r = PLANNER_REASON_GROUP_FULL;
            else if (s->group_cost_max > 0 && sum + own > s->group_cost_max)
                r = PLANNER_REASON_GROUP_COST;
            if (r == PLANNER_REASON_NONE)
            {
                open++;
                sum += own;
                continue;
            }
            /* it starts a new segment, and says why */
            out->seg_len[out->nseg++] = open;
            out->reason[k] = r;
            first = k;
            open = 0;
            sum = 0;
        }
        if (!open)
        {
            first = k;
            open = 1;
            sum = cost == PLANNER_COST_UNKNOWN ? 0 : cost;
        }
    }
    if (open)
        out->seg_len[out->nseg++] = open;

    /* what the members that said nothing have to say */
    for (k = 0, first = 0; first < out->nseg; first++)
    {
        int len = out->seg_len[first], j;

        for (j = k; j < k + len; j++)
        {
            if (out->reason[j] != PLANNER_REASON_NONE)
                continue;
            /* a plan made without the history says so of every member that has nothing harder to say */
            if (s->history_unavailable)
                out->reason[j] = PLANNER_REASON_HISTORY_UNAVAILABLE;
            else if (len == 1)
                out->reason[j] = PLANNER_REASON_NO_NEIGHBOUR;
            else if (member_cost(&m[j]) == PLANNER_COST_UNKNOWN)
                out->reason[j] = PLANNER_REASON_COST_ASSUMED;
        }
        k += len;
    }
    return plan_post(m, n, out);
}

/* ---------------------------------------------------------------- the text of a plan */

static void put(char *buf, size_t size, size_t *used, const char *fmt, ...)
{
    va_list ap;
    int w;

    va_start(ap, fmt);
    w = vsnprintf(*used < size ? buf + *used : NULL, *used < size ? size - *used : 0, fmt, ap);
    va_end(ap);
    if (w > 0)
        *used += (size_t)w;
}

size_t planner_format_segments(const planner_member_t *m, const planner_plan_t *p, char *buf, size_t size)
{
    size_t used = 0;
    int s, k = 0, j;

    for (s = 0; s < p->nseg; s++)
    {
        if (s)
            put(buf, size, &used, ";");
        for (j = 0; j < p->seg_len[s]; j++, k++)
            put(buf, size, &used, "%s%d", j ? "," : "", m[k].id);
    }
    return used;
}

size_t planner_format_reasons(const planner_member_t *m, const planner_plan_t *p, int refused_code, char *buf, size_t size)
{
    size_t used = 0;
    int k, n = 0, count = 0;

    for (k = 0; k < p->nseg; k++)
        n += p->seg_len[k];
    for (k = 0; k < n; k++)
    {
        if (refused_code)
            put(buf, size, &used, "%s%d:%s:%d", count++ ? "," : "", m[k].id,
                g_reason_words[PLANNER_REASON_PLAN_REFUSED], refused_code);
        else if (p->reason[k] != PLANNER_REASON_NONE)
            put(buf, size, &used, "%s%d:%s", count++ ? "," : "", m[k].id, g_reason_words[p->reason[k]]);
    }
    if (!count)
        put(buf, size, &used, PHD_WORD_NONE);
    return used;
}

/* ---------------------------------------------------------------- the packer (planner design v2.1, slice (b)) */

/* a client that must have a worker of its own: a person's placement, an isolation pin, crash history */
static int pack_alone(const planner_client_t *c)
{
    return c->pinned || c->isolated || c->crashed;
}

static double pack_cost(const planner_client_t *c)
{
    return c->cost > 0 ? c->cost : 0;
}

static int same_types(const char *a, const char *b)
{
    return a == b || (a && b && !strcmp(a, b));
}

/* whether client a is packed before client b: by type set (the set holding the costliest client first), then by
 * cost, larger first, then by id; a total order, so any order of the same clients packs the same. set_cost[k] is the
 * largest cost of client k's type set */
static int pack_before(const planner_client_t *c, const double *set_cost, int a, int b)
{
    const planner_client_t *x = &c[a], *y = &c[b];
    int t;

    if (set_cost[a] != set_cost[b])
        return set_cost[a] > set_cost[b];
    t = strcmp(x->types ? x->types : "", y->types ? y->types : "");
    if (t)
        return t < 0;
    if (pack_cost(x) != pack_cost(y))
        return pack_cost(x) > pack_cost(y);
    return x->id < y->id;
}

/* sorts the n indices of idx by pack_before, or by id when by_id: an insertion sort, n is at most
 * PLANNER_CLIENTS_MAX, and no qsort, whose comparator would need the clients in a global */
static void pack_sort(const planner_client_t *c, const double *set_cost, int *idx, int n, int by_id)
{
    int k, j, v;

    for (k = 1; k < n; k++)
    {
        v = idx[k];
        for (j = k; j > 0 && (by_id ? c[v].id < c[idx[j - 1]].id : pack_before(c, set_cost, v, idx[j - 1])); j--)
            idx[j] = idx[j - 1];
        idx[j] = v;
    }
}

int planner_pack_admits(const planner_pack_settings_t *s, const planner_client_t *first, int held, double cost,
                        const planner_client_t *x)
{
    assert(s && first && x && first->klass && x->klass);
    if (pack_alone(first) || pack_alone(x))
        return 0;
    if (strcmp(first->klass, x->klass) || held >= s->chains_ceiling)
        return 0;
    if (s->worker_cost_max > 0 && cost + pack_cost(x) > s->worker_cost_max)
        return 0;
    return 1;
}

int planner_pack(const planner_pack_settings_t *s, const planner_client_t *c, int n, planner_pack_t *out)
{
    int order[PLANNER_CLIENTS_MAX], alone[PLANNER_CLIENTS_MAX];
    int held[PLANNER_CLIENTS_MAX], first[PLANNER_CLIENTS_MAX];
    double cost[PLANNER_CLIENTS_MAX], set_cost[PLANNER_CLIENTS_MAX];
    int nmov = 0, nalone = 0, k, j, w, nw = 0;

    assert(s && c && out);
    if (n < 1 || n > PLANNER_CLIENTS_MAX || s->chains_ceiling < 1)
        return -1;
    for (k = 0; k < n; k++)
    {
        set_cost[k] = 0;
        for (j = 0; j < n; j++)
            if (!pack_alone(&c[j]) && same_types(c[j].types, c[k].types) && pack_cost(&c[j]) > set_cost[k])
                set_cost[k] = pack_cost(&c[j]);
        if (pack_alone(&c[k]))
            alone[nalone++] = k;
        else
            order[nmov++] = k;
    }
    pack_sort(c, set_cost, alone, nalone, 1);
    pack_sort(c, set_cost, order, nmov, 0);
    /* the clients that may share no worker, each in one of its own, opened first */
    for (j = 0; j < nalone; j++)
    {
        out->worker[alone[j]] = nw;
        held[nw] = 1;
        first[nw] = alone[j];
        cost[nw++] = pack_cost(&c[alone[j]]);
    }
    for (j = 0; j < nmov; j++)
    {
        const planner_client_t *x = &c[order[j]];
        int pick = -1, pass;

        /* pass 0: a worker of the same type set; pass 1: any worker that admits it */
        for (pass = 0; pass < 2 && pick < 0; pass++)
            for (w = nalone; w < nw && pick < 0; w++)
            {
                const planner_client_t *f = &c[first[w]];

                if (!planner_pack_admits(s, f, held[w], cost[w], x))
                    continue;
                if (pass == 0 && !same_types(f->types, x->types))
                    continue;
                pick = w;
            }
        if (pick < 0)
        {
            pick = nw++;
            held[pick] = 0;
            first[pick] = order[j];
            cost[pick] = 0;
        }
        out->worker[order[j]] = pick;
        held[pick]++;
        cost[pick] += pack_cost(x);
    }
    out->nworker = nw;
    return 0;
}
