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

/** @file planner.h
 * @brief The grouping planner: given plugins in signal order, which runs of consecutive ones may share a worker.
 *
 * The grouping-planner design note, The planner. Every function here is pure and keeps no state: the same members and
 * settings give the same plan, byte for byte; it reads no clock, no file, no pin store and no global, and allocates
 * nothing, so it may be called from any thread. What it is given is gathered by the supervisor (src/supervisor.c),
 * what it answers is applied there.
 */

#ifndef PLANNER_H
#define PLANNER_H

#include <stddef.h>

/** @brief The most members of one plan: the words of a plan line less the verb and the chain. */
#define PLANNER_MEMBERS_MAX 62

/** @brief The cost of a member nobody measured. */
#define PLANNER_COST_UNKNOWN (-1.0)

/** @brief What a member's pin says, as far as the rules read it. */
enum {
    PLANNER_PIN_NONE,           /**< no pin */
    PLANNER_PIN_NO_VERDICT,     /**< a pin without a verdict: one the daemon learned on first use */
    PLANNER_PIN_IN_PROCESS,     /**< a pin whose verdict lets the plugin share a worker */
    PLANNER_PIN_ISOLATED,       /**< a pin whose verdict keeps the plugin alone (verdict-isolated) */
    PLANNER_PIN_REFUSED         /**< a pin that refuses the plugin (refused) */
};

/**
 * @brief The reasons of a plan, in the order of PLUGIN_HOSTD_GROUPING_REASONS (contract.d/plugin-hostd/grouping).
 *
 * The test holds each to its word, which planner_reason_word gives.
 */
enum {
    PLANNER_REASON_NONE = -1,           /**< a member with nothing to say */
    PLANNER_REASON_REFUSED,             /**< alone: pins are required and its pin is PLANNER_PIN_REFUSED */
    PLANNER_REASON_NO_PIN,              /**< alone: pins are required, it has none and the mode is not first-use */
    PLANNER_REASON_NO_VERDICT,          /**< alone: under first-use it has no pin or a pin without a verdict */
    PLANNER_REASON_VERDICT_ISOLATED,    /**< alone: pins are required and its pin is PLANNER_PIN_ISOLATED */
    PLANNER_REASON_FORMAT_WORLD,        /**< alone: pins are required and its world_ok is 0 */
    PLANNER_REASON_HISTORY_CRASHED,     /**< alone: its history says crashed */
    PLANNER_REASON_HISTORY_XRUNS,       /**< alone: its history says raises_xruns */
    PLANNER_REASON_COST_OVER,           /**< alone: its known cost is above group_cost_max */
    PLANNER_REASON_SIBLING,             /**< starts a segment: it takes no output of the member before it */
    PLANNER_REASON_FORMAT_MIXED,        /**< starts a segment: its class is not that of the segment before it */
    PLANNER_REASON_GROUP_FULL,          /**< starts a segment: the one before it holds group_max members */
    PLANNER_REASON_GROUP_COST,          /**< starts a segment: its cost would take the last past group_cost_max */
    PLANNER_REASON_COST_ASSUMED,        /**< shares a segment with a cost nobody measured, while grouping is on */
    PLANNER_REASON_NO_NEIGHBOUR,        /**< a segment of one that no rule above made */
    PLANNER_REASON_HISTORY_UNAVAILABLE, /**< the plan was made without the history, and no rule above spoke */
    PLANNER_REASON_PLAN_REFUSED,        /**< a refused plan: planner_format_reasons writes it, planner_plan never */
    PLANNER_REASON_COUNT                /**< the number of reasons */
};

/**
 * @brief What the history of a plugin on this host class comes to, for the rules that read it.
 *
 * The design note, The history record. The rules are history-crashed, history-xruns, and the cost of a member, which
 * is the larger of the qualified one and cpu_p95_solo. The supervisor fills it from src/history.c, whose rules
 * (history_crashed, history_raises_xruns) are the source of truth, and from the quarantine, which is a crash the
 * daemon has seen itself. A member's history is NULL when there is none, which is neutral: a plugin with none is
 * judged by its pin and its cost.
 */
typedef struct PLANNER_HISTORY_T {
    int crashed;                /**< a crash within history_keep_days, or a quarantine now */
    int raises_xruns;           /**< more xrun windows grouped than alone */
    double cpu_p95_solo;        /**< fraction of one core over the windows run alone, PLANNER_COST_UNKNOWN for none */
} planner_history_t;

/** @brief One member of a plan: what the rules read of one plugin instance. */
typedef struct PLANNER_MEMBER_T {
    int id;                     /**< the instance */
    /** two members share a segment only when their classes are equal strings: the worker program that runs chains in
     * one client, else the row alone; never NULL */
    const char *klass;
    int pin;                    /**< PLANNER_PIN_* */
    /** a world holding this plugin can be built for a shared worker, or none needs building */
    int world_ok;
    /** a fraction of one core at the daemon's rate and quantum, PLANNER_COST_UNKNOWN for none */
    double cost;
    const planner_history_t *history; /**< its history, NULL for none */
    /** the edge before it: 1 when it takes no output of the member before it (a source, an instrument, a member beside
     * the others), 0 when it takes that member's output, which is the default a zeroed member has, so a caller that
     * reads no edge plans as a run in series. A sibling never joins the open segment (the grouping-planner design
     * note, The planner: a chain is one thread whose members run in series, so only a serial edge may be clustered). */
    int sibling;
} planner_member_t;

/** @brief The settings a plan is made under. */
typedef struct PLANNER_SETTINGS_T {
    int require_pins;           /**< the pin rules are read only while this is set */
    int pins_first_use;         /**< pin_mode is first-use, else strict */
    int group_max;              /**< most members of a segment, 0 for no limit */
    double group_cost_max;      /**< most the costs of a segment add to, a fraction of one core, 0 for no limit */
    int history_unavailable;    /**< the history is blocked or off: the plan is made without it, and says so */
} planner_settings_t;

/** @brief A plan: the segments, consecutive runs of the members in the order given, and each member's reason. */
typedef struct PLANNER_PLAN_T {
    int nseg;                           /**< the number of segments */
    int seg_len[PLANNER_MEMBERS_MAX];   /**< seg_len[0..nseg) are the lengths of the segments */
    int reason[PLANNER_MEMBERS_MAX];    /**< reason[k] is the reason of member k, PLANNER_REASON_NONE for none */
} planner_plan_t;

/**
 * @brief Whether a member takes no output of the member before it.
 *
 * @param m the member
 * @return 1 for a sibling, 0 for a member in series with the one before it
 * @pre m is not NULL.
 * @post the result is 1 exactly when m->sibling is not 0; nothing is written.
 */
int planner_sibling(const planner_member_t *m);

/**
 * @brief Plans n members into segments.
 *
 * A member a rule leaves alone is a segment of one; a sibling starts a segment of its own (it says sibling, the first
 * member excepted); the others join the segment before them while their class, the group_max and the group_cost_max
 * allow. A sibling's cost is never added to a segment it is not in. In a segment a member of unknown cost counts as the median of the known
 * costs of the members before it in the segment (0 when none is known), and the first member of a segment as 0.
 *
 * @param s the settings
 * @param m the members, in signal order
 * @param n the number of members, 1 to PLANNER_MEMBERS_MAX
 * @param[out] out the plan, written on 0 only
 * @return 0, or -1 for a number of members outside that
 * @pre s, m and out are not NULL; m holds n members, each with a klass. m[0].sibling is read as 0: nothing is before it.
 * @post on 0: the segment lengths add to n; every member of a segment but its first has sibling 0, so two members
 *       share a segment only along an unbroken serial run; every sibling after m[0] that no rule leaves alone says
 *       PLANNER_REASON_SIBLING; with every sibling 0 the plan is the one made before the edge was read.
 */
int planner_plan(const planner_settings_t *s, const planner_member_t *m, int n, planner_plan_t *out);

/**
 * @brief The reason one member would be left alone whatever its neighbours, as planner_plan judges it.
 *
 * A placement decides from it (the add of a rack, src/supervisor.c): its pin, its world, its history and its own cost
 * against group_cost_max, before any neighbour is weighed.
 *
 * @param s the settings
 * @param m the member
 * @return PLANNER_REASON_REFUSED to PLANNER_REASON_COST_OVER, or PLANNER_REASON_NONE when no rule leaves it alone
 * @pre s and m are not NULL.
 */
int planner_alone_reason(const planner_settings_t *s, const planner_member_t *m);

/**
 * @brief The cost the planner counts for a member: its own, or the solo cost of its history when that is higher.
 *
 * @param m the member
 * @return a fraction of one core, PLANNER_COST_UNKNOWN for none
 * @pre m is not NULL.
 */
double planner_member_cost(const planner_member_t *m);

/**
 * @brief The word of a reason: the one of the domain plugin-hostd/grouping.
 *
 * @param reason a PLANNER_REASON_* value
 * @return the word, a constant string; NULL for PLANNER_REASON_NONE, PLANNER_REASON_COUNT and any other value
 */
const char *planner_reason_word(int reason);

/**
 * @brief Writes the segments as plan and plan_get answer them.
 *
 * The members of a segment are joined by commas, the segments by semicolons: "1,2;3". The text is truncated to size
 * as snprintf does; a plan of no segment writes nothing, not even the NUL.
 *
 * @param m the members the plan was made of
 * @param p the plan
 * @param[out] buf the text
 * @param size the room in buf; with 0, buf is not written and may be NULL
 * @return the length the whole text needs, without the NUL
 * @pre m and p are not NULL; m holds as many members as the segments of p add to.
 */
size_t planner_format_segments(const planner_member_t *m, const planner_plan_t *p, char *buf, size_t size);

/**
 * @brief Writes the reasons as plan_get answers them.
 *
 * \<instance\>:\<reason word\> joined by commas for the members that have a reason, PHD_WORD_NONE when no member has
 * one. A refused plan (refused_code is not 0) gives every member \<instance\>:plan-refused:\<refused_code\>, the
 * word being that of PLANNER_REASON_PLAN_REFUSED. The text is truncated to size as snprintf does.
 *
 * @param m the members the plan was made of
 * @param p the plan
 * @param refused_code the code the plan was refused with, 0 for a plan that was not
 * @param[out] buf the text
 * @param size the room in buf; with 0, buf is not written and may be NULL
 * @return the length the whole text needs, without the NUL
 * @pre m and p are not NULL; m holds as many members as the segments of p add to; each reason of p is one
 *      planner_plan writes.
 */
size_t planner_format_reasons(const planner_member_t *m, const planner_plan_t *p, int refused_code, char *buf, size_t size);

/* ---------------------------------------------------------------- the packer (planner design v2.1, slice (b)) */

/** @brief The most clients (chains) one pack takes: a chain per instance at most. */
#define PLANNER_CLIENTS_MAX 256

/**
 * @brief One client to pack: a chain of one or more members that runs as one JACK client (the planner design v2.1
 * section 1). The packer decides only which clients share a worker process; it never changes what a client computes.
 */
typedef struct PLANNER_CLIENT_T {
    int id;                     /**< the client (its chain), unique in one call */
    /** two clients share a worker only when their classes are equal strings: one format, one worker program; never NULL */
    const char *klass;
    double cost;                /**< the sum of its members' costs, a fraction of one core, PLANNER_COST_UNKNOWN for none */
    /** a placement a person or a controller's policy chose (own, chain, pool:\<name\>, a rack's placement=): never
     * packed with another client; the supervisor keeps it where it was put */
    int pinned;
    /** an isolation pin (verdict-isolated, a quarantine, a pool=cores thread-pool grant): a worker of its own */
    int isolated;
    /** a member with crash history on this host class and server (crashes_solo + crashes_grouped + quarantines > 0
     * within history_keep_days): a worker of its own and no client beside it (the blast radius, ruled 2026-12-08) */
    int crashed;
    /** the type set of its members, a key equal for equal sets (the vocabulary, section 3); NULL for none. Clients of
     * one type set prefer one worker (homogeneous workers), a soft preference */
    const char *types;
} planner_client_t;

/** @brief The hard limits a pack is made under. */
typedef struct PLANNER_PACK_SETTINGS_T {
    int chains_ceiling;         /**< most clients of one worker (PHD_WORKER_CHAINS_CEILING), at least 1 */
    /** most the known costs of one worker's clients add to, a fraction of one core; 0 for no limit (slice (e) gives it
     * from the deadline). A client of unknown cost counts 0: admitted provisionally (cost-assumed, section 2.1) */
    double worker_cost_max;
} planner_pack_settings_t;

/** @brief A pack: the worker of each client, numbered from 0 in the order the packer opened them. */
typedef struct PLANNER_PACK_T {
    int nworker;                        /**< the number of workers */
    int worker[PLANNER_CLIENTS_MAX];    /**< worker[k] is the worker of client k, 0 to nworker - 1 */
} planner_pack_t;

/**
 * @brief Packs n clients into workers: bin-packing under the hard constraints, the soft preference after them.
 * A pinned, isolated or crashed client gets a worker of its own, opened first, in the order given. The others go
 * first-fit decreasing by cost (unknown as 0, ties by id): into the first open worker of the same type set that
 * admits it, else the first open worker that admits it, else a new one. A worker admits a client when its class is
 * the worker's, it holds fewer than chains_ceiling clients, and, with worker_cost_max, the known costs stay within it.
 * @param s the limits
 * @param c the clients
 * @param n the number of clients, 1 to PLANNER_CLIENTS_MAX
 * @param[out] out the pack, written on 0 only
 * @return 0, or -1 for n outside that or a chains_ceiling below 1
 * @pre s, c and out are not NULL; every client has a klass; the ids are distinct.
 * @post on 0: every worker holds clients of one class only, at most chains_ceiling of them, their known costs within
 *       worker_cost_max when it is set; a pinned, isolated or crashed client is alone in its worker; the same clients
 *       in any order give the same grouping (which clients share a worker); no two workers could be merged under the
 *       limits when both hold only clients of one type set.
 */
int planner_pack(const planner_pack_settings_t *s, const planner_client_t *c, int n, planner_pack_t *out);

/**
 * @brief Whether a worker admits one more client under the hard limits of planner_pack: the rule planner_pack packs by,
 * and the one the supervisor places a new add by (the planner design v2.1 section 2.1: a new chain goes to the first
 * open worker with room under the hard limits, else a new one).
 * @param s the limits
 * @param first a client of the worker, standing for its class and its isolation: a worker any of whose clients is
 *        pinned, isolated or crashed is passed with that one
 * @param held the clients the worker runs
 * @param cost the known costs of its clients, added
 * @param x the client to place
 * @return 1 when x may join the worker, else 0
 * @pre s, first and x are not NULL and have a klass.
 * @post 1 exactly when neither first nor x is pinned, isolated or crashed, their classes are equal, held is below
 *       chains_ceiling and, with worker_cost_max, cost plus the known cost of x stays within it.
 */
int planner_pack_admits(const planner_pack_settings_t *s, const planner_client_t *first, int held, double cost,
                        const planner_client_t *x);

#endif
