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

/** @file supervisor.h
 * @brief The daemon's supervisor: the instance ledger, the workers that hold the instances, respawn and replay.
 *
 * Every instance the controller adds lives in a worker process. The supervisor keeps, for each instance, the lines
 * that rebuild it (the ledger); when a worker dies it respawns the worker with backoff and replays the ledger into it.
 * Verbs reach the workers through the sup_* functions below. Unless a function says otherwise, a char * result is a
 * reply line ("resp \<code\> ..."), allocated with malloc, and the caller frees it. The supervisor's state is a set of
 * globals with no lock: every function that uses it is for the daemon's main thread only.
 */

#ifndef SUPERVISOR_H
#define SUPERVISOR_H

#include <stdint.h>

#include "conf.h"
#include "formats.h"
#include "proc.h"
#include <plugin-hostd-protocol/surface.h>

/** @brief The number of instance ids: an id is valid from 0 up to, not including, this. */
#define MAX_INSTANCE 10000

/** @brief The states of a worker, one enumerator W_\<id\> for each PHD_WORKER_STATES row, then W_COUNT. */
enum {
/**
 * @brief The enumerator W_\<id\> of one worker state.
 *
 * @param id the state's identifier
 * @param name the word worker_list prints for it (unused here)
 * @param meaning its meaning (unused here)
 */
#define X(id, name, meaning) W_##id,
    PHD_WORKER_STATES(X)
#undef X
    W_COUNT
};

/** @brief What a recorded verb is, for the checkpoint. */
enum {
    KIND_STATE, /**< what the plugin's own state holds and a checkpoint replaces */
    KIND_HOST   /**< what only the host knows and the ledger always keeps */
};

/** @brief One line of an instance's ledger: a verb kept to be replayed into a new worker. */
typedef struct ENTRY_T {
    char *line;                 /**< the verb line as the worker was sent it, malloc'd */
    /** the entry's key, "\<verb\> \<argument\>": a later line with the same key replaces this one; NULL for an entry
     * that is never replaced */
    char *key;
    int kind;                   /**< KIND_STATE or KIND_HOST */
} entry_t;

struct WORKER_T;
struct CHAIN_T;

/**
 * @brief One plugin instance the controller added: what it is, where it runs and what rebuilds it.
 *
 * @invariant `ledger-room`: each list of the ledger (tail, conns, props) holds no more entries than the room allocated for it.
 */
typedef struct INSTANCE_T {
    int id;                     /**< the instance number the controller gave it, 0 to MAX_INSTANCE - 1 */
    int fmt;                    /**< the row of formats.h that hosts it (format_at) */
    char *uri;                  /**< as it goes to a worker, no lv2: prefix */
    char *add_line;             /**< the line as it goes to a worker */
    char *client;               /**< the jack client the worker makes */
    struct WORKER_T *w;         /**< the worker that holds it */
    entry_t *tail;              /**< the ledger: the verbs it took since its add, in order, replayed after the add */
    int ntail,                  /**< the entries in tail */
        captail;                /**< the room allocated for tail, in entries */
    char **conns;               /**< the jack connections made to its ports, each as the connect line, malloc'd */
    int nconns,                 /**< the lines in conns */
        capconns;               /**< the room allocated for conns, in lines */
    int dirty;                  /**< 1 when it took a verb that changes its state since the last checkpoint */
    int64_t changed_ms;         /**< when it last became dirty, on the clock of proc_now_ms */
    /** the last verb it answered and the ledger kept, the suspect of a death that follows soon */
    char *sus_line;
    char *sus_prev;             /**< the ledger line that verb replaced, put back when it is dropped */
    int64_t sus_ms;             /**< when sus_line was kept, on the clock of proc_now_ms */
    int64_t sus_seq;            /**< the order of the verbs across instances, which the millisecond clock cannot give */
    int64_t ckpt_ns;            /**< when the checkpoint of its state on disk was written, in ns by its file system's clock; 0 for none */
    int unreplayed;             /**< its pin refused the add of the last replay: the worker does not hold it */
    int pin_refused;            /**< the pins read again refuse its files; it keeps running, worker_list marks it */
    char *node_label;           /**< the latest node_label with a label it took, replayed after its add */
    char *track_info;           /**< the latest track_info it took, replayed after its add, never to an LV2 worker */
    /** the latest property_set of each symbol, in the order each was first set, replayed after the state and the verb
     * tail; a checkpoint keeps them, a preset load drops them (R-111) */
    entry_t *props;
    int nprops,                 /**< the entries in props */
        capprops;               /**< the room allocated for props, in entries */
    /** the code its chain's worker refused it with as a member at the last replay (a rack with ports=member), 0 for none:
     * it goes on in a worker of its own (unfit_own) */
    int unfit;
    struct CHAIN_T *chain;      /**< the chain it is a member of, NULL for none */
    /** the edge before it, from its plugin's descriptor (descriptors_source): 1 for a source, -1 for one that is none, 0
     * while no descriptor said. The worker runs the plugin it was added with, so what was said once stands */
    int edge;
    int bypassed;               /**< it has no verdict and no worker: its insert passes dry, its quick check is asked for
                                 * (R-112); w is NULL until its verdict is a pass or the user accepted it */
    char *byp_uri;              /**< the uri and the client as the add had them, for the add that makes it live */
    char *byp_place;            /**< the placement the add asked for, PHD_PLACE_DEFAULT when it named none */
    char *byp_client;           /**< the client name the add asked for; NULL when it named none */
    int byp_refusal;            /**< the code the last try to make it live was refused with, 0 for none */
} instance_t;

/**
 * @brief One worker process, or the place one is to run again: its sockets, its instances and its death record.
 *
 * @invariant `one-process`: a new process is started only once the one that is leaving is gone.
 */
typedef struct WORKER_T {
    int k;                      /**< its number, as "w\<k\>" in worker_list; from 1, never used twice */
    int fmt;                    /**< the row of formats.h it runs */
    pid_t pid;                  /**< its process, meaningful while it runs */
    int fd;                     /**< its command socket, -1 for none */
    int fb_fd;                  /**< its feedback socket, read by the relay */
    int state;                  /**< one of the W_ states */
    int pool;                   /**< 1 when place is a pool */
    /** 1 once the worker refused chain_expect: its chain adds take the add and the order */
    int no_chain_expect;
    int thread_pool;            /**< 1 when the process was started with --thread-pool=on (its pin: pool=cores) */
    char place[48];             /**< own | pool:\<name\> */
    int from_split;             /**< an own worker born of a pool that died without a culprit */
    instance_t **inst;          /**< the instances it holds */
    int ninst,                  /**< the entries in inst */
        capinst;                /**< the room allocated for inst, in entries */
    /** when it died, on the clock of proc_now_ms; only those inside the storm window are kept */
    int64_t deaths[64];
    int ndeaths;                /**< the entries in deaths */
    int backoff_ms;             /**< the wait before its last respawn was scheduled */
    int64_t next_try_ms;        /**< when the tick respawns it, while it is in W_BACKOFF */
    pid_t leaving_pid;          /**< the process of a death not yet finished: the worker stays in W_BACKOFF, not respawned, until it is gone */
    int leave_flight;           /**< the in_flight on_death was called with, applied when the death finishes */
    /** connects a replay could not make yet: the peer port may not be visible to the new client */
    char **pend;
    int npend;                  /**< the lines in pend */
    int64_t pend_until_ms;      /**< when the tick gives up retrying pend */
    /** the chains this worker runs, one JACK client each: one for a chain's worker, up to PHD_WORKER_CHAINS_CEILING for
     * a packed one (pack:\<k\>, the planner design v2.1 slice (b)); a chain's members stand in w->inst in its order */
    struct CHAIN_T **chains;
    int nchains,                /**< the entries in chains */
        capchains;              /**< the room allocated for chains, in entries */
    pid_t hist_pid;             /**< the process the running history's window belongs to, 0 for none (src/history.c) */
    int64_t hist_start_ms;      /**< when the window began, on the clock of proc_now_ms */
    double hist_cpu0;           /**< its CPU seconds when the window began */
    int hist_ninst;             /**< its members then: a window in which they changed is not counted */
    /** the mid-window sample, 0 before it: what a window that ends in a death is counted from */
    int64_t hist_half_ms;
    double hist_half_cpu;       /**< its CPU seconds at the mid-window sample */
    long long hist_half_pss_kb; /**< its PSS in kilobytes at the mid-window sample, 0 before it */
    pid_t xr_pid;               /**< the process xr_base is of */
    int xr_known;               /**< 1 once a count of xr_pid was read, so xr_base is a baseline */
    /** the last xrun count (PHD_EVENT_XRUNS) read from the process: the count the last window ended at and the
     * baseline of the next; the first count a process writes is only that baseline */
    unsigned long long xr_base;
    int64_t save_ms;            /**< proc_now_ms of the first preset or patch answered that no checkpoint holds; 0: none */
    int held;                   /**< lines sent to it wait for sup_ahead_go (proc_hold) */
} worker_t;

/** the size of a JACK client's name with its NUL, jack_client_name_size() of both servers */
#define RACK_CLIENT_SIZE 64

/**
 * @brief The instances a chain verb declared, in order; the ones not quarantined run in its worker.
 *
 * @invariant `own-number`: wire is id, or a number from MAX_INSTANCE on that no other chain has, so a worker that runs
 * several chains of one rack knows them apart.
 */
typedef struct CHAIN_T {
    int id;                     /**< the chain's number: the id of the chain verb, or of the plan it is a segment of */
    int wire;                   /**< the number its worker knows it by, the same as long as the chain is there */
    int *ids;                   /**< the member instance ids, in the order declared */
    int n;                      /**< the entries in ids */
    worker_t *w;                /**< NULL while no worker holds it */
    int rejoin;                 /**< its members are to be gathered in one worker again, by the tick */
    /** the code the worker answered the chain line with, 0 for none: the chain ends at once (in sup_chain, or in the
     * tick when it came on a respawn) */
    int refused;
    /** a segment of a plan, not a chain the controller declared: id is the plan's number, seg the segment's place in
     * the plan, and no row of the table of chains holds it */
    int planned;
    int seg;                    /**< the segment's place in the plan when planned, in the rack when racked */
    /** a rack's segment past its first (docs/groupings.md, "A rack longer than one chain"): id is the rack's number,
     * seg its place from 1, and no row of the table of chains holds it; the rack's first is the chain of its number */
    int racked;
    /** the JACK client its members have their ports on, \<client\>:\<member\>:\<port\>, in a rack with ports=member; empty
     * for a chain with its outer ports alone, whose order the worker is told */
    char client[RACK_CLIENT_SIZE];
    int64_t forming_ms;         /**< when its forming began, on the clock of proc_now_ms; 0 once formed */
    int stall_said;             /**< 1 once the chain_stalled event was said for this attempt */
    int stall_member;           /**< the member that last held its forming; -1 for no one member */
    int stall_code;             /**< the code of the step that held it, 0 for none */
    char stall_step[8];         /**< the step that held it, such as "spawn" or "memory" */
} chain_t;

/**
 * @brief Takes the configuration and makes the daemon's own directory under state_root.
 *
 * The directory state_root/plugin-hostd/\<pid\> is removed with what it holds and made again, with a ckpt directory in
 * it; no mkdir result is checked. Every format's placement policy is set to own and its worker environment cleared.
 * A format whose worker program is not installed is named once on stderr.
 *
 * @param conf the configuration; copied, the caller keeps it
 * @pre conf is not NULL. Called before any other sup_ function that reads the configuration or the directory.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_init(const conf_t *conf);
/**
 * @brief Sets the placement spread: the audio cores for the workers, and the daemon's threads on the reserved cpus.
 *
 * With the spread off nothing is done. The daemon's threads are moved only when there is both an audio core and a
 * reserved cpu; what was decided is said on stderr.
 *
 * @return 0 (also when the spread is off); -1, with the reason on stderr, when the daemon's cpus cannot be read, when
 *         audio_cores is no cpu list inside them, or when the audio cores make a list too long to keep
 * @pre sup_init was called.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
int sup_placement_init(void);
/**
 * @brief This daemon's own directory under state_root: its checkpoints and the logs of its workers and scans.
 *
 * @return the path, in a buffer of the supervisor that sup_init writes; never freed by the caller
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
const char *sup_root(void);
/**
 * @brief Ends every worker and removes the daemon's directory; the daemon's own JACK clients stay open (src/main.c).
 *
 * Each worker with a process is sent SIGTERM, then each is stopped and reaped as proc_stop does; the directory of
 * sup_root is deleted with what it holds; the pins are closed (pins_finish).
 *
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_finish(void);

/**
 * @brief The text "resp \<code\>": a reply line that holds a code alone.
 *
 * @param code the code
 * @return the text, malloc'd; NULL when memory ran out
 */
char *sup_resp(int code);
/**
 * @brief The text "resp \<code\> \<reason\>": a refusal that says why, after the code a client reads.
 *
 * PRE: code is a refusal; why is not NULL and is one line.
 * POST: the code stands alone when why is empty; a reason longer than a line is cut.
 *
 * @param code the refusal
 * @param why the reason, pins_why's or a worker's
 * @return the text, malloc'd; NULL when memory ran out
 */
char *sup_resp_why(int code, const char *why);
/**
 * @brief The text "resp 0 \"\<text\>\"": a reply line whose value is one quoted word, as phd_word_quoted writes it.
 *
 * @param text the value, NUL-terminated
 * @return the text, malloc'd; NULL when memory ran out
 */
char *sup_resp_word(const char *text);
/**
 * @brief The code of a "resp \<code\> ..." reply.
 *
 * @param reply the reply, or NULL
 * @return the code, read as atoi reads it; ERR_MEMORY_ALLOCATION for NULL (an answer there was no memory for), -999
 *         for text that does not start with "resp "
 */
int sup_reply_code(const char *reply);

/**
 * @brief Adds an instance: picks its worker, starts one if needed, sends the add and records it in the ledger.
 *
 * @param uri the plugin's uri, with its format's prefix; it routes the add to a format's row
 * @param id the instance number, 0 to MAX_INSTANCE - 1 and not in use
 * @param placement own, pool:\<name\>, chain:\<id\> or the default word; NULL is the default
 * @param client the jack client name for the instance, or NULL
 * @return the worker's reply, or a refusal (instance invalid or already existing, placement invalid, no backend, gave
 *         up, a pin refusal, no memory, ...); malloc'd
 * PRE: uri is not NULL.
 * POST: a malloc'd reply; on success the instance is in the ledger and its worker runs it.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_add(const char *uri, int id, const char *placement, const char *client);
/**
 * @brief Adds an instance by the owner's ruling of 2026-11-30: add \<uri\> \<instance\> [to \<rack\>] [place=\<mode\>].
 *
 * The mode is decided as docs/groupings.md says (auto from the qualification store; a person's mode wins a performance
 * conflict and is refused on a safety one) and the reply is resp \<instance\> \<placement\> \<reasons\>. The request
 * persists in the rack, never the decision.
 *
 * @param uri the plugin, as the add names it.
 * @param id the instance number.
 * @param rack the rack, -1 for none.
 * @param seg the segment named after it, to \<rack\>.\<k\>, in a rack with ports=member; -1 for none named.
 * @param mode the place= mode, NULL for none (the rack's placement=, auto when it named none).
 * @param client the jack client name, NULL for none.
 * @return the reply, malloc'd: the add's, the placement and its reasons; -546 \<mode\> own \<reason\> on a safety
 *         conflict; -501 for chain with no rack; -902 for a rack, a segment or a mode that is none, and for a client name,
 *         given or the default one, that is the client of a rack with ports=member or of one of its segments.
 * PRE: uri is not NULL.
 * POST: a malloc'd reply, or NULL when memory ran out; the rack keeps the request, never the decision.
 */
char *sup_add_placed(const char *uri, int id, int rack, int seg, const char *mode, const char *client);
/**
 * @brief Moves a running plugin to the placement a mode gives: place \<instance\> \<mode\> [to \<rack\>[.\<k\>]].
 *
 * @param id the instance.
 * @param mode auto, own, chain, pool or pool:\<name\>.
 * @param rack the rack named after to, its own; -1 for none named.
 * @param seg the segment of it, in a rack with ports=member; -1 for none named: segment 0 when a rack is, else the one it
 *        was last put in.
 * @return resp 0 \<placement\> \<reasons\> restart|unchanged, malloc'd; -546, -501, -1 or -902 as the protocol says, and
 *         the worker's code when it refuses the plugin as a member of the segment.
 * PRE: mode is not NULL.
 * POST: a malloc'd reply; on restart the instance runs where the mode places it, its state, ledger and links replayed. On a
 *       refusal its request and its segment are the ones of before; it runs where it ran, or in a worker of its own when it
 *       was the worker of the segment that refused it.
 */
char *sup_place(int id, const char *mode, int rack, int seg);
/**
 * @brief A rack's default placement: rack_set \<rack\> placement=\<mode\>.
 *
 * @param rack the rack.
 * @param mode the mode later adds to the rack take when they name no place=.
 * @return resp 0, malloc'd; -902 for a rack or a mode that is none.
 */
char *sup_rack_set(int rack, const char *mode);
/**
 * @brief Gives the members of a rack ports of their own: rack_set \<rack\> ports=member client=\<name\>.
 *
 * Its segment 0 runs in the JACK client name, its segment k in name_k; a member's port is \<client\>:\<member\>:\<port\>,
 * and the links between them, made by the controller, are the order they run in. It holds until the last member is removed:
 * the rack is then an ordinary one, and is named again before its next first member to have ports of its own.
 *
 * @param rack the rack, with no member.
 * @param client the name; the same name again changes nothing.
 * @return resp 0, malloc'd; -902 for a rack that is none or has members or a chain, and for a name that is empty, has a
 *         colon or a space, is too long for JACK with its _\<k\>, or is another rack's or an instance's.
 * PRE: client is not NULL.
 * POST: a malloc'd reply, or NULL when memory ran out; a refusal changes nothing.
 */
char *sup_rack_set_ports(int rack, const char *client);
/**
 * @brief A rack read back: rack_get \<rack\>.
 *
 * @param rack the rack.
 * @return resp 0 \<placement\> \<instance\>/\<request\>/\<placed\>,... (- for none); in a rack with ports=member, when a
 * member runs own because no segment could hold it, then \<instance\>/chain-refused:\<code\>,... of each; malloc'd.
 * PRE: none (a rack that is none is refused with -902).
 * POST: a malloc'd reply, or NULL when memory ran out; nothing is changed.
 */
char *sup_rack_get(int rack);

/**
 * @brief Sends a command that names one instance to its worker.
 *
 * When the reply's code is 0 or above the ledger keeps the line if it is a recorded verb; if the ledger cannot, the
 * reply is a memory refusal.
 *
 * @param id the instance
 * @param line the whole verb line
 * @return the worker's reply; instance-non-exists when there is no such instance; gave-up or worker-spawn while its
 *         worker is not up; worker-spawn when the worker was found dead before the line was sent; verb-dropped when
 *         it died with the line on the wire
 * @pre line is not NULL.
 * @post a recorded line the worker did is in the ledger, or the reply is a refusal.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_call(int id, const char *line);
/**
 * @brief The worker a line of the instance goes to now.
 *
 * @param id the instance
 * @return its process; 0 when there is no such instance or its worker is not up
 * @pre none.
 * @post nothing was sent.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
pid_t sup_call_worker(int id);
/**
 * @brief The first half of a sup_call: the line goes to the instance's worker, and its answer waits for sup_call_answer.
 *
 * Until every line sent this way is answered, in the order they were sent, no other command may go to a worker: the
 * supervisor would read the answer of an earlier line as its own. For the same reason all of them go to one worker when one
 * of them is a link: a link whose worker died of an earlier line goes to the worker of its other port. The worker has the
 * line once sup_ahead_go was called, with the others sent before it: it is woken once, and what a tick of it does comes
 * after them all.
 *
 * @param id the instance
 * @param line the whole verb line
 * @return what sup_call_answer asks for; 0 when the line was not sent, which sup_call then says why
 * @pre line is not NULL.
 * @post nothing is recorded, and no worker was restarted.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
pid_t sup_call_send(int id, const char *line);
/**
 * @brief The lines sent with sup_call_send and sup_connect_send go to their workers now.
 *
 * To be called before the first of their answers is read, which would wait for the kernel to give the lines up.
 *
 * @pre none.
 * @post no worker holds lines back.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_ahead_go(void);
/**
 * @brief The second half: the answer sup_call gives, to the oldest line sent and not answered.
 *
 * When the worker died of an earlier line, the later ones were lost with it, and each goes through sup_call: refused while no
 * worker is up, or sent to the one in its place. The controller reads what it reads when it waits for each answer.
 *
 * @param id the instance
 * @param line the line as it was sent
 * @param sent what sup_call_send returned
 * @return as sup_call
 * @pre line is not NULL and sent is above 0.
 * @post as sup_call.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_call_answer(int id, const char *line, pid_t sent);
/**
 * @brief Gives the instance's worker a command, kept out of the verb tail: once the worker did it, the line is kept as
 *        the latest of its key (its verb and second word) in the instance's properties and replayed after the state
 *        (the replace-keyed ledger, R-111).
 *
 * @param id the instance
 * @param line the command as it goes to the worker
 * @param answered set to 1 when the reply is the worker's
 * @return the reply, malloc'd
 * @pre line and answered are not NULL.
 * @post a line the worker did is kept, or the reply is a memory refusal and answered is 0.
 * @note Not thread-safe: call on the daemon's main thread only.
 */
char *sup_call_keyed(int id, const char *line, int *answered);

/**
 * @brief The same, the ledger untouched, and the first line the worker writes on its feedback port that starts with
 *        prefix, waited for up to ms once the worker did the command.
 *
 * @param id the instance
 * @param line the command as it goes to the worker
 * @param prefix what the awaited feedback line starts with
 * @param ms how long to wait for it
 * @param answered set to 1 when the reply is the worker's
 * @param seen set to the feedback line, malloc'd, or NULL when none came
 * @return the reply, malloc'd
 * @pre No pointer is NULL.
 * @post seen is NULL when the worker's feedback could not be watched.
 * @note Not thread-safe: call on the daemon's main thread only.
 */
char *sup_call_seen(int id, const char *line, const char *prefix, int ms, int *answered, char **seen);

/**
 * @brief Removes an instance from its worker and from the ledger.
 *
 * A worker that is not up is not asked: the instance leaves the ledger alone. A worker left with no instance is
 * retired: one that answered the removal is asked to end and is not waited for (its JACK clients are closed by then).
 *
 * @param id the instance
 * @return success, also when there is no such instance and when the worker died on the removal; the worker's refusal
 *         when it refuses the removal, the instance then stays
 * PRE: none (any id; one with no instance is a success).
 * POST: a malloc'd reply; on success no instance id is in the ledger.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_remove(int id);
/**
 * @brief Removes every instance, as sup_remove does for each.
 *
 * @return success, whatever each removal answered
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_remove_all(void);
/**
 * @brief Sends a connect or disconnect to the worker of one of the two ports' instances, and keeps it in the ledger.
 *
 * The worker is the one of the instance whose client the first port names when it is up, else the second's when it is
 * up; when neither port names an instance, the first worker that is up. When the reply's code is 0 or above the
 * connection is added to, or for a disconnect removed from, the ledger of each instance that owns a port.
 *
 * @param verb the verb of the line
 * @param line the whole line
 * @param port_a the first port, as "\<client\>:\<port\>"
 * @param port_b the second port
 * @return the worker's reply; gave-up or worker-spawn when a port names an instance and no worker of the two is up;
 *         invalid-operation when neither names one and no worker is up; worker-spawn when the worker died on the
 *         line; a memory refusal when the ledger cannot keep a connect the worker made
 * @pre No argument is NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_connect(const char *verb, const char *line, const char *port_a, const char *port_b);
/**
 * @brief The worker a link goes to now: the first port's when it is up, else the second's.
 *
 * @param verb the verb of the line
 * @param line the whole line
 * @param port_a the first port, as "\<client\>:\<port\>"
 * @param port_b the second port
 * @return its process; 0 when no worker takes it
 * @pre No argument is NULL.
 * @post nothing was sent.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
pid_t sup_connect_worker(const char *verb, const char *line, const char *port_a, const char *port_b);
/**
 * @brief The first half of a sup_connect: the line goes to its worker, and its answer waits for sup_connect_answer.
 *
 * What sup_call_send says of the lines sent and not answered holds for this one: they are answered in the order they went.
 *
 * @param verb the verb of the line
 * @param line the whole line
 * @param port_a the first port, as "\<client\>:\<port\>"
 * @param port_b the second port
 * @return what sup_connect_answer asks for; 0 when the line was not sent, which sup_connect then says why
 * @pre No argument is NULL.
 * @post no ledger is changed, and no worker was restarted.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
pid_t sup_connect_send(const char *verb, const char *line, const char *port_a, const char *port_b);
/**
 * @brief The second half: the answer sup_connect gives, to the oldest line sent and not answered.
 *
 * @param verb the verb of the line
 * @param line the line as it was sent
 * @param port_a the first port
 * @param port_b the second port
 * @param sent what sup_connect_send returned
 * @return as sup_connect; when the worker died of an earlier line, what sup_connect makes of this one
 * @pre No pointer is NULL and sent is above 0.
 * @post as sup_connect.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_connect_answer(const char *verb, const char *line, const char *port_a, const char *port_b, pid_t sent);
/**
 * @brief Sends a line to every worker that is up.
 *
 * After a state load that answered 0 or above every instance is marked dirty.
 *
 * @param line the whole line
 * @return the first refusal, else the first answer; success when no worker answered
 * @pre line is not NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_broadcast(const char *line);
/**
 * @brief Routes a preset_show line.
 *
 * preset_show has two forms, told apart by their number of words as the worker reads them, a quoted word one word
 * (the plugin-hostd protocol's verb table): preset_show \<instance\> \<key\>, plugin-hostd's, is the instance's
 * worker's to answer, as sup_call; preset_show \<uri\>, mod-host's, names no instance and reaches every worker that is
 * up, and its answer is that of a worker whose format searches the LV2 path, one that answers 0 or above before one
 * that refuses, whatever a worker of another format says. A line of any other number of words goes as sup_broadcast.
 *
 * @param line the whole line
 * @return the answer; invalid-operation when the instance word of the three-word form is not a number from -1000000
 *         to 1000000; a memory refusal
 * @pre line is not NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_preset_show(const char *line);
/**
 * @brief Keeps a command every worker shares, to hand it to each worker started from now on.
 *
 * The line is kept when its verb is one of PHD_HOST_SETTINGS and its words fit that verb's format, and it replaces an
 * earlier line of the same verb. Any other line is ignored; with no memory the line is not kept, and stderr says so.
 *
 * @param line the whole line
 * @param tok the line's words
 * @param ntok the number of words
 * @pre line and tok are not NULL; ntok is at least 1.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_host_setting(const char *line, char **tok, int ntok);
/**
 * @brief The instance's uri as it goes to a worker.
 *
 * @param id the instance
 * @return the uri, owned by the supervisor until the instance is removed; NULL for no such instance
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
const char *sup_instance_uri(int id);
/**
 * @brief Where the plugins of the instance's format are searched.
 *
 * @param id the instance
 * @return the search path, owned by the supervisor; NULL for no such instance
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
const char *sup_instance_search(int id);
/**
 * @brief Answers a verb of PHD_INSTANCE_VERBS: sent to the worker of a format that answers them, answered here for
 *        the others.
 *
 * @param line the whole line, "\<verb\> \<instance\> ..."
 * @param ledger PHD_LEDGER_REPLACE to keep the latest node_label and track_info a worker took in the instance; any
 *        other value keeps none of a worker's
 * @return the answer; invalid-operation when the line is malformed or the verb is not one the instance's format
 *         takes; instance-non-exists for an unknown instance; a memory refusal
 * @pre line is not NULL.
 * @post a line that names no instance is refused.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_instance_verb(const char *line, int ledger);

/**
 * @brief The worker list: every worker, sorted by number, with its pid, format, state, place and instances.
 *
 * @return "resp \<count\> w\<k\>:\<pid\>:\<format\>:\<state\>:..." as worker_list prints it, malloc'd; NULL when memory
 *         ran out
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_worker_list(void);
/**
 * @brief What the supervisor knows of one instance: its worker, that worker's pid and state, its crashes and whether
 *        it is quarantined.
 *
 * @param id the instance
 * @return "resp 0 w\<k\> \<pid\> \<state\> \<crashes\> \<quarantined\>"; instance-non-exists for no such instance
 * @pre none.
 * @post the reply is malloc'd; nothing is changed.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_instance_info(int id);
/**
 * @brief Forgets the deaths of one worker or of all.
 *
 * A worker that had given up is put back to wait for its respawn, due now; with all, the deaths of every instance are
 * forgotten as well.
 *
 * @param which "w\<k\>" for one worker, the all word (or NULL, or empty) for all
 * @return success; no-such-worker when "w\<k\>" names none
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_reset(const char *which);
/**
 * @brief Lifts the quarantine of one instance or of all.
 *
 * The plans that held a member back are marked to be made again, and its chain to be gathered again, by the tick.
 *
 * @param which an instance number, read as atoi reads it, or the all word
 * @return success; instance-non-exists for a number out of range or with no instance and no quarantine
 * PRE: which is not NULL.
 * POST: a malloc'd reply; on success the instance (or every one) is out of quarantine.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_quarantine_clear(const char *which);
/**
 * @brief Sets the placement an add without one takes.
 *
 * @param format a format's name, or PHD_FORMAT_ANY for every format
 * @param place own or pool:\<name\>
 * @return success; placement-invalid for another place; invalid-operation for an unknown format
 * @pre Neither argument is NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_policy_set(const char *format, const char *place);
/**
 * @brief Reads the pins again from their files and puts them in at once (pin_reload, and the sync's pin_changed).
 *
 * Instances that run keep running; one whose files the new pins refuse is logged and marked in worker_list.
 *
 * @return success, or invalid-operation when pins are not required or the pins could not be read; the earlier pins
 *         are then left as they are
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_pin_reload(void);
/**
 * @brief Reads the pins again, as sup_pin_reload, when the qualification store or a pins_dir file changed since they
 * were read.
 *
 * Called when a plugin loads (an add, a plan), never by the idle tick (the owner's ruling of 2026-12-03). Nothing is
 * done when pins are not required, and nothing is read while a write of the writer waits; the next load looks again.
 *
 * PRE: none.
 * POST: the pins are the ones on disk when they changed and pins are required; otherwise nothing changes.
 * @return 1 when they were read, and the bypassed inserts looked at with them, else 0
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
int sup_pins_poll(void);
/**
 * @brief Looks at the pins as sup_pins_poll does, once each time a check the daemon asked for has ended.
 *
 * Called on every tick: it costs one read of the kernel's list of what landed in the qualify spool, and reads no file
 * while nothing did.
 *
 * PRE: none is being promoted.
 * POST: the same; the inserts the new verdict admits are live, and one that was refused before was tried again.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_check_ended(void);

/** @brief The pins were changed by a verb: the bypassed inserts are looked at again (R-112). */
void sup_pins_applied(void);

/**
 * @brief Makes the plugin's files as they are now its pin (pin_accept); only under pin_mode first-use.
 *
 * @param uri the plugin's uri
 * @return success, the refusal of the pin store, invalid-operation when pins are not required or the mode is not
 *         first-use, or the code of the add of a bypassed instance of it that was refused after all: the pin is
 *         accepted, the instance stays bypassed
 * @pre uri is not NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_pin_accept(const char *uri);
/**
 * @brief Sets how many workers a named pool may hold.
 *
 * @param name the pool's name
 * @param max the most workers, at least 1
 * @return success; placement-invalid for a bad name; invalid-operation for max below 1 or when the table of pools is
 *         full
 * @pre name is not NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_pool_config(const char *name, int max);
/**
 * @brief Sets the worker of one LV2 plugin, for its adds from now on (lv2_worker_set).
 *
 * @param uri the plugin's uri
 * @param worker the worker's word, or PHD_WORD_NONE to take the override back
 * @return success, or invalid-operation when the worker cannot be picked
 * @pre Neither argument is NULL.
 * @note Not thread-safe: the override table has no lock; call on the daemon's main thread only.
 */
char *sup_lv2_worker_set(const char *uri, const char *worker);
/**
 * @brief Sets the cpus and the nice value of a format's workers.
 *
 * The workers of the format that are up take the new environment at once, and those started later.
 *
 * @param format a format's name, or PHD_FORMAT_ANY for every format
 * @param cpus a cpu list of digits, commas and dashes, shorter than 128 bytes, or PHD_WORD_NONE to leave it
 * @param nice -20 to 19, read as atoi reads it, or PHD_WORD_NONE to leave it
 * @return success; invalid-operation for an unknown format, a bad list or a nice out of range
 * @pre No argument is NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_worker_env(const char *format, const char *cpus, const char *nice);
/**
 * @brief Declares a chain: the instances ids, in order, run in one worker.
 *
 * A chain of the same number is replaced, and a member the new order leaves out goes back to a worker of its own.
 *
 * @param id the chain's number, 0 to MAX_INSTANCE - 1
 * @param ids the member instance ids, in order
 * @param n the number of members, at least PHD_CHAIN_MEMBERS_MIN
 * @return success; invalid-operation for a bad id or too few members; chain-unknown-instance, chain-duplicate,
 *         chain-instance-busy, chain-mixed-format or placement-invalid when the members cannot be one chain;
 *         placement-invalid when the worker refuses the chain, which then ends; a memory refusal
 * @pre ids holds n ids.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_chain(int id, const int *ids, int n);
/**
 * @brief Forgets a chain, each member that runs in its worker moved to a worker of its own.
 *
 * @param id the chain's number
 * @return success; no-such-chain when there is none
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_chain_clear(int id);
/**
 * @brief The chain's worker, its members as declared and the ones its worker runs, each in order (chain_get).
 *
 * @param id the chain's number
 * @return "resp 0 \<w\<k\>|none\> \<declared ids\> \<running ids|none\>", none being PHD_WORD_NONE; no-such-chain when
 *         there is none; NULL when memory ran out
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_chain_get(int id);
/**
 * @brief Plans the instances ids, in signal order, into segments (src/planner.c).
 *
 * Applied as chains of place chain:\<id\>.\<k\> and workers of their own while grouping is on, answered and kept while
 * it is off. sup_plan_get reads the last plan back, sup_plan_clear gives each member a worker of its own.
 *
 * @param id the plan's number, 0 to MAX_INSTANCE - 1
 * @param ids the member instance ids, in signal order
 * @param n the number of members, from PHD_CHAIN_MEMBERS_MIN to PLANNER_MEMBERS_MAX
 * @return "resp 0 \<segments\> \<cores\>"; invalid-operation for a bad id or count; chain-unknown-instance,
 *         chain-duplicate or chain-instance-busy for a member that cannot be planned; the planner's refusal; NULL when
 *         memory ran out
 * PRE: ids holds n ids.
 * POST: on resp 0 the plan is kept under its number, and applied while grouping is on; a refusal changes nothing.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_plan(int id, const int *ids, int n);
/**
 * @brief Reads the last plan of a number back.
 *
 * @param id the plan's number
 * @return "resp 0 \<segments\> \<reasons\> \<cores\>"; no-such-plan when there is none; NULL when memory ran out
 * PRE: none (any id; one with no plan is no-such-plan).
 * POST: nothing changes: no worker, chain or plan.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_plan_get(int id);
/**
 * @brief The host-wide plan: plan_get with no chain (owner ruling 2026-12-08, no new word).
 *
 * One record per plan, in plan number order, \<chain\>:\<planned\>:\<running\>: the segments the plan gives now
 * (the live graph's when the observer re-planned it since the last plan, else the plan verb's) and the segments that
 * run, members one chain's worker runs joined by commas. Where the two differ the daemon would move members; slice (a)
 * of the planner moves none (the planner design v2.1).
 *
 * @return "resp \<n\> \<record\> ...", "resp 0" for no plan; NULL when memory ran out
 * PRE: none (the daemon's main thread, as the note says).
 * POST: nothing changes: no worker, chain or plan.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_plan_get_all(void);
/**
 * @brief Forgets a plan and its segments, each member in a worker of its own.
 *
 * @param id the plan's number
 * @return success; no-such-plan when there is none
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_plan_clear(int id);

/**
 * @brief Estimates what n plugins, in signal order, would cost at a rate and quantum (estimate).
 *
 * The figures come from the qualification records and the history, and the workers are how many plan would place the
 * plugins in; nothing is loaded and nothing moves.
 *
 * @param rate the sample rate, above 0
 * @param quantum the block size in frames, above 0
 * @param uris the plugins' uris, in signal order
 * @param n the number of uris, from 1 to PLANNER_MEMBERS_MAX
 * @return "resp 0 \<latency\> \<cpu percent\> \<ram\> \<workers\> \<unknown count\> \<unknown list\> \<ram used\>
 *         \<ram added\> \<ram budget\> \<ram unknown\> \<verdict\> \<reason\>", the verdict the host's insert verdict on
 *         the last uri, the candidate (PHD_ESTIMATE_VERDICTS, PHD_ESTIMATE_REASONS); invalid-operation for a count, a rate or a quantum out of
 *         range; NULL when memory ran out
 * @pre uris holds n uris, none NULL.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
char *sup_estimate(int rate, int quantum, const char *const *uris, int n);

/**
 * @brief The history summary of the binary the uri's pin holds, on this host class (history_get, src/history.c).
 *
 * @param uri the plugin's uri
 * @return "resp 0 \<summary\>"; "resp 0 " and PHD_WORD_UNAVAILABLE when there is no history; "resp 0 " and
 *         PHD_WORD_NONE when the plugin has no pin digest or no summary; a memory refusal
 * @pre uri is not NULL.
 * @note Not thread-safe: the history and the pins have no lock; call on the daemon's main thread only.
 */
char *sup_history_get(const char *uri);
/**
 * @brief Clears the history lines of one uri or all of them (history_clear).
 *
 * @param uri the plugin's uri, or PHD_WORD_ALL
 * @return success, or invalid-operation when the history could not be cleared
 * @pre uri is not NULL.
 * @note Not thread-safe: the history has no lock; call on the daemon's main thread only.
 */
char *sup_history_clear(const char *uri);

/**
 * @brief The idle tick: reap the dead, respawn the due, checkpoint the quiet.
 *
 * Also reads the pins again if they changed, runs the history windows, makes the plans again that are due, gathers the
 * chains that are to rejoin, says a chain that stays forming past its timeout and ends a chain its worker refused.
 *
 * A checkpoint is the worker's for the time it takes, and the commands of a scene wait for it: a due one is taken when no
 * command came for a tick, SAVE_WAIT_MAX_MS after it was due at most. The ledger holds what it is to save until then.
 *
 * @param quiet 1 when no command came for a tick; 0 for only the checkpoints that waited SAVE_WAIT_MAX_MS.
 * PRE: none (the daemon's main thread, as the note says).
 * POST: every dead worker is reaped and every due one respawned or given up; the due plans, gatherings and checkpoints
 *       are done; a member its chain's worker refused at a replay runs own.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_tick(int quiet);

/**
 * @brief Asks for a checkpoint of what a preset or patch just changed, after its reply has gone to the controller.
 *
 * A checkpoint saves every instance of a worker, so a scene that loads one preset after the other gets one for all of them:
 * the tick takes it at the first moment with no command for a tick, SAVE_WAIT_MAX_MS after the first at most (sup_tick).
 * Until then the instance's ledger holds the verb. It is asked for when the verb is a preset load or a patch set, the
 * instance is dirty and its worker is up; nothing is done otherwise.
 *
 * @param id the instance
 * @param verb the verb that was answered
 * @pre verb is not NULL.
 * @post a state load on a running worker has the time its save waits from.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_after_reply(int id, const char *verb);

/**
 * @brief The number of workers, whatever their state.
 *
 * @return the count
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
int sup_worker_count(void);

/**
 * @brief Ends every monitor_output the ledgers hold, as the connection that set them ends (monitor_output_off).
 *
 * As doc/protocol.md's Monitors rules: the worker is told while it is up, and the ledger forgets the line either way,
 * so a respawn after this does not replay it.
 *
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
void sup_monitors_disconnect(void);

/**
 * @brief Whether the ledger of an instance holds a monitor on one of its outputs.
 *
 * sup_monitors_disconnect empties the monitors as a connection ends, so one that is held was set by the connection
 * now open.
 *
 * @param id the instance
 * @param symbol the output's port symbol
 * @return 1 when the instance's ledger holds the monitor_output entry, else 0, also for an instance that does not exist
 * @pre symbol is not NULL.
 * @post 1 only for an instance with a line in its tail.
 * @note Not thread-safe: the supervisor's state has no lock; call on the daemon's main thread only.
 */
int sup_monitor_held(int id, const char *symbol);

#endif
