/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <omx-contract/check.h>
#include <plugin-hostd-protocol/surface.h>

#include "json.h"
#include "qualcost.h"

static int (*g_opener)(pqdb **db, pqdb_error *err);

/* the store qualcost_store keeps open, NULL for none, and how often what is kept was another one (qualcost_generation) */
static pqdb *g_store;
static unsigned long g_generation;

/* what the store kept open answered, kept with it: every add asks the figure of each plugin its rack holds once more and
 * the pin of its own files twice, 0.8 and 1.5 ms each on a Raspberry Pi 5, and the store's rows are the same until its file
 * is another one. The question is one text (qualcost_read's and pin_question's). An answer that came with a refusal of the reader
 * is not one, and is not kept. */
struct answer {
    char *question;
    double cost;            /* a figure's question: the fraction of a core, -1.0 when the store holds no point */
    int found;              /* a pin question: 1 with the pin below, 0 when no record holds the files */
    qualcost_pin_t pin;
};
static struct answer *g_answer;
static int g_nanswer;

/* more questions than plugins of a machine times the grids asked: past it the answers start again */
#define ANSWERS_MAX 4096

pqdb_scope qualcost_scope(void)
{
    return geteuid() == 0 ? PQDB_SCOPE_SYSTEM : PQDB_SCOPE_USER;
}

void qualcost_refusal(int status, const pqdb_error *err, char *out, size_t size)
{
    const char *code = err && err->code ? err->code : pqdb_code(status);

    snprintf(out, size, "%s: %s", code ? code : "qualification-db.refused", err ? err->message : "");
}

void qualcost_use_opener(int (*opener)(pqdb **db, pqdb_error *err))
{
    g_opener = opener;
}

pqdb *qualcost_open(void)
{
    static char last[96];
    pqdb *db = NULL;
    pqdb_error err = { NULL, "" };
    int status = g_opener ? g_opener(&db, &err) : pqdb_open(qualcost_scope(), &db, &err);

    if (status == 0)
    {
        OMXC_POST(db != NULL);
        last[0] = '\0';
        return db;
    }
    /* a store that cannot be read is no figure for any plugin; the refusal is said once by its name, not at every read */
    if (!err.code || strcmp(err.code, last))
    {
        char why[512];

        qualcost_refusal(status, &err, why, sizeof(why));
        fprintf(stderr, "plugin-hostd: the qualification store is not read: %s\n", why);
        snprintf(last, sizeof(last), "%s", err.code ? err.code : "");
    }
    return NULL;
}

void qualcost_close(pqdb *db)
{
    if (db)
        pqdb_close(db);
}

/** The answers kept, forgotten. PRE: none. POST: none is kept. */
static void answers_forget(void)
{
    while (g_nanswer)
        free(g_answer[--g_nanswer].question);
    free(g_answer);
    g_answer = NULL;
    OMXC_POST(g_nanswer == 0);
}

/** What the store kept open answered to this question. PRE: question is not NULL. POST: the answer of that very question,
 * valid until the next answer is kept, or NULL when it was not asked yet. */
static const struct answer *answer_to(const char *question)
{
    const struct answer *a = NULL;
    int n;

    OMXC_PRE(question != NULL);
    for (n = 0; n < g_nanswer && !a; n++)
        if (!strcmp(g_answer[n].question, question))
            a = &g_answer[n];
    OMXC_POST(!a || !strcmp(a->question, question));
    return a;
}

/** Keeps an answer of the store kept open. PRE: question and answer are not NULL (answer_to had none of the question).
 * POST: it is kept, or it is not for want of memory and the store is asked again next time. */
static void answer_keep(const char *question, const struct answer *answer)
{
    struct answer *grown;
    char *copy;

    OMXC_PRE(question != NULL && answer != NULL);
    if (g_nanswer == ANSWERS_MAX)
        answers_forget();
    copy = strdup(question);
    grown = copy ? realloc(g_answer, (size_t)(g_nanswer + 1) * sizeof(*grown)) : NULL;
    if (!grown)
    {
        free(copy);
        return;
    }
    g_answer = grown;
    g_answer[g_nanswer] = *answer;
    g_answer[g_nanswer++].question = copy;
    OMXC_POST(g_nanswer <= ANSWERS_MAX && !strcmp(g_answer[g_nanswer - 1].question, question));
}

/* PRE: none. POST: the store as its file is now, NULL when that cannot be opened; one whose file did not change is not
 * opened again. */
pqdb *qualcost_store(void)
{
    pqdb *kept = pqdb_changed(g_store) ? NULL : g_store;

    if (!kept)
    {
        qualcost_finish();
        g_store = qualcost_open();
        g_generation += g_store != NULL;
    }
    OMXC_POST(!kept || g_store == kept);
    return g_store;
}

/* PRE: none. POST: no store is kept. */
void qualcost_finish(void)
{
    g_generation += g_store != NULL;
    answers_forget();
    qualcost_close(g_store);
    g_store = NULL;
    OMXC_POST(g_store == NULL);
}

/* PRE: none. POST: none: nothing is opened, closed or asked of the store's file. */
unsigned long qualcost_generation(void)
{
    return g_generation;
}

/* the id with each %XX escape of an IRI replaced by its byte, by the protocol's phd_pin_path_decode: LV2 URIs reach the
 * daemon percent-encoded as often as not, and the store holds the URI as plugin-qualify wrote it, in either spelling.
 * An id the codec refuses (a stray %) is its own spelling. */
static void decode(const char *id, char *out, size_t size)
{
    if (phd_pin_path_decode(id, out, size) != 0)
        snprintf(out, size, "%s", id);
}

/* calls each for every result of the plugin at the rate and quantum (-1: any), in each spelling of its id */
static int each_result(pqdb *db, const char *id, int rate, int quantum, int (*each)(const pqdb_result *, void *), void *ctx)
{
    char plain[PATH_MAX];
    pqdb_query q = PQDB_QUERY_ANY; /* a zeroed query asks for rate 0 and quantum 0 and matches nothing */
    int status;

    if (!db || !id || !*id)
        return 0;
    q.rate = rate;
    q.quantum = quantum;
    q.uri = id;
    if ((status = pqdb_each(db, &q, each, ctx)) != 0)
        return status;
    decode(id, plain, sizeof(plain));
    if (strcmp(plain, id))
    {
        q.uri = plain;
        return pqdb_each(db, &q, each, ctx);
    }
    return 0;
}

struct cost_ctx {
    double best;
};

static int cost_of(const pqdb_result *r, void *ctx)
{
    struct cost_ctx *c = ctx;
    double fraction;

    if (!r->has_cost || r->cost_p_ns < 0)
        return 0;
    fraction = r->cost_p_ns * r->rate / 1e9;
    if (fraction > c->best)
        c->best = fraction;
    return 0;
}

/** One result's median into the walk's, as a fraction of a core. PRE: r is a result of the walk, ctx its struct cost_ctx.
 * POST: 0, the walk goes on; the walk's figure is the larger of what it was and this result's, one with none left out. */
static int median_of(const pqdb_result *r, void *ctx)
{
    struct cost_ctx *c = ctx;
    double fraction;

    OMXC_PRE(r != NULL && c != NULL);
    if (!r->has_cost || r->cost_median_ns < 0)
        return 0;
    fraction = r->cost_median_ns * r->rate / 1e9;
    if (fraction > c->best)
        c->best = fraction;
    OMXC_POST(c->best >= fraction);
    return 0;
}

/** The largest figure a walk of the plugin's results at one rate and quantum gives, asked once of the store kept open.
 * PRE: word names the figure in the kept answers, each takes a result's figure into a struct cost_ctx.
 * POST: a fraction from 0 up, or -1.0 when no result has the figure, the reader refused, or the arguments name none. */
static double figure_read(pqdb *db, const char *id, int rate, int quantum, const char *word,
                          int (*each)(const pqdb_result *, void *))
{
    struct answer a = { .cost = -1.0 };
    struct cost_ctx c = { -1.0 };
    const struct answer *known;
    char question[PATH_MAX + 64];
    int kept;

    OMXC_PRE(word != NULL && each != NULL);
    if (!db || !id || !*id || rate <= 0 || quantum <= 0)
        return -1.0;
    kept = db == g_store &&
           snprintf(question, sizeof(question), "%s\n%d\n%d\n%s", word, rate, quantum, id) < (int)sizeof(question);
    if (kept && (known = answer_to(question)))
        return known->cost;
    if (each_result(db, id, rate, quantum, each, &c) != 0)
        return -1.0;
    a.cost = c.best;
    if (kept)
        answer_keep(question, &a);
    OMXC_POST(c.best == -1.0 || c.best >= 0);
    return c.best;
}

/* PRE: none. POST: a fraction from 0 up, or -1.0. */
double qualcost_read(pqdb *db, const char *id, int rate, int quantum)
{
    double cost = figure_read(db, id, rate, quantum, "cost", cost_of);

    OMXC_POST(cost == -1.0 || cost >= 0);
    return cost;
}

/* PRE: none. POST: a fraction from 0 up, or -1.0. */
double qualcost_median(pqdb *db, const char *id, int rate, int quantum)
{
    double median = figure_read(db, id, rate, quantum, "median", median_of);

    OMXC_POST(median == -1.0 || median >= 0);
    return median;
}

struct cell_ctx {
    int found;
    qualcost_cell_t cell;
};

static int cell_of(const pqdb_result *r, void *ctx)
{
    struct cell_ctx *c = ctx;

    if (!r->has_cost || r->cost_median_ns < 0 || !r->has_latency || r->latency_frames < 0)
        return 0;
    if (!c->found || r->cost_median_ns > c->cell.median_ns)
        c->cell.median_ns = r->cost_median_ns;
    if (!c->found || r->latency_frames > c->cell.latency_frames)
        c->cell.latency_frames = (double)r->latency_frames;
    c->found = 1;
    return 0;
}

static int any_of(const pqdb_result *r, void *ctx)
{
    (void)r;
    *(int *)ctx = 1;
    return 1; /* one is enough: stop the walk */
}

int qualcost_cell(pqdb *db, const char *id, int rate, int quantum, qualcost_cell_t *out)
{
    struct cell_ctx c = { 0, { 0, 0 } };
    int named = 0;

    *out = c.cell;
    if (rate <= 0 || quantum <= 0)
        return QUALCOST_CELL_NO_RECORD;
    each_result(db, id, rate, quantum, cell_of, &c);
    if (c.found)
    {
        *out = c.cell;
        return QUALCOST_CELL_FOUND;
    }
    /* a record that holds the plugin at any grid point names it: no point here, not no record */
    each_result(db, id, -1, -1, any_of, &named);
    return named ? QUALCOST_CELL_NO_POINT : QUALCOST_CELL_NO_RECORD;
}

struct memory_ctx {
    int found;
    qualcost_memory_t memory;
};

static int memory_of(const pqdb_result *r, void *ctx)
{
    struct memory_ctx *c = ctx;

    if (!r->has_memory || r->mem_first_kb < 0 || r->mem_per_instance_kb < 0)
        return 0;
    if (!c->found || r->mem_first_kb > c->memory.first_kb)
        c->memory.first_kb = (double)r->mem_first_kb;
    if (!c->found || r->mem_per_instance_kb > c->memory.per_instance_kb)
        c->memory.per_instance_kb = (double)r->mem_per_instance_kb;
    c->found = 1;
    return 0;
}

int qualcost_memory(pqdb *db, const char *id, int rate, int quantum, qualcost_memory_t *out)
{
    struct memory_ctx c = { 0, { 0, 0 } };

    if (rate > 0 && quantum > 0)
        each_result(db, id, rate, quantum, memory_of, &c);
    *out = c.memory;
    return c.found ? 0 : -1;
}

/* ---------------------------------------------------------------- the pin (pins from the store, section 4) */

static char g_history_class[64];   /* the class the adjusted verdicts are read under; "" is every class */
static char g_platform_class[32];  /* the class of machine an older record must be measured on; "" uses no older record */

/* a record's verdict by how much it asks for: the worst of a plugin's records is the pin's */
enum { RANK_NONE, RANK_IN_PROCESS, RANK_OWN_CHAIN, RANK_ISOLATED, RANK_REFUSED, RANK_UNREAD, RANK_CRASHED };

struct pin_ctx {
    pqdb *db;
    int n;
    char *const *path;
    const char (*digest)[65];
    int found, matched, all_cores;
    int refused;                        /* the reader refused a question, or there was no memory: no answer to keep */
    int rank;                           /* the worst verdict so far: a RANK_* */
    char layout[160];
    char reason[160];                   /* why the worst is a refusal, else "" */
};

struct files_ctx {
    struct pin_ctx *c;
    int at, same;
};

static int file_of(const char *path, const char *sha256, void *ctx)
{
    struct files_ctx *f = ctx;

    if (f->at >= f->c->n || strcmp(path, f->c->path[f->at]) || strcmp(sha256, f->c->digest[f->at]))
        f->same = 0;
    f->at++;
    return f->same ? 0 : 1;
}

/* the rating of a verdict that refuses, as a qualification record spells it */
#define RATING_UNSUITABLE "unsuitable"
/* the step of a record's run that ran the plugin alone in a worker */
#define STEP_ISOLATED "isolated"

/** Whether a reason code says that the plugin crashed: its last word is crashed, alone or followed by where
 * (probe.crashed, hosting.stability.crashed-live-on-this-rig), or its host went away under it: the signal that killed it
 * (omx-clap-host.signal-SIGABRT), or died and died-on-add, an end with no signal seen. crash-unattributed is no crash of the plugin. PRE: none. POST: 0 for no code. */
static int code_is_crash(const char *code)
{
    const char *word = code ? strrchr(code, '.') : NULL;
    int crash = word && (!strcmp(word, ".crashed") || !strncmp(word, ".crashed-", 9) || !strncmp(word, ".signal-", 8) ||
                         !strcmp(word, ".died") || !strcmp(word, ".died-on-add"));

    OMXC_POST(!crash || code != NULL);
    return crash;
}

/** whether a reason code says that the plugin crashed.
 * PRE: none, code may be NULL.
 * POST: 0 or 1; 0 for NULL. */
int qualcost_code_is_crash(const char *code)
{
    const int crash = code_is_crash(code);

    OMXC_POST(!crash || code != NULL);
    return crash;
}

/** Whether the history of this class of machine alone refuses the record, which it does after crashes alone in a worker
 * and for nothing else (plugin-qualify, history.crashed-alone): the pin read under a class no record has, so with no
 * history, does not refuse. PRE: db and r are not NULL, r a result of a walk of db whose pin refuses; refused is not NULL.
 * POST: 0 or 1; *refused is set when the reader refused the question. */
static int history_refuses(const pqdb *db, const pqdb_result *r, int *refused)
{
    pqdb_pin pin;
    int status, history;

    OMXC_PRE(db != NULL && r != NULL && refused != NULL);
    status = pqdb_pin_of(db, r, QUALCOST_HOST_PROFILE, "-", &pin);
    *refused |= status != 0 && status != 1;
    history = status == 0 && (!pin.verdict || strcmp(pin.verdict, PHD_PIN_VERDICT_REFUSED));
    OMXC_POST(!history || status == 0);
    return history;
}

/** The code with which the record's run alone refused the plugin: of the `isolated` steps of its run the first, which is
 * the one its pin was read from. PRE: db and r are not NULL, r a result of a walk of db; code holds size > 0 bytes.
 * POST: 1 with the code in code; 0 with code empty when its run alone did not refuse it, says no code, or its record
 * cannot be read. */
static int run_alone_code(const pqdb *db, const pqdb_result *r, char *code, size_t size)
{
    pqdb_error err = { 0 };
    char *text = NULL;
    const char *result, *said = NULL;
    const cJSON *steps, *step;
    cJSON *doc = NULL;

    OMXC_PRE(db != NULL && r != NULL && code != NULL && size > 0);
    *code = '\0';
    if (pqdb_record_json(db, r, &text, &err) == 0 && text)
        doc = cJSON_Parse(text);
    steps = jget(jget(doc, "run"), "steps");
    cJSON_ArrayForEach(step, steps)
        if (jstr(step, "step") && !strcmp(jstr(step, "step"), STEP_ISOLATED))
        {
            result = jstr(step, "result");
            said = result && !strcmp(result, PHD_PIN_VERDICT_REFUSED) ? jstr(step, "code") : NULL;
            break;
        }
    if (said)
        snprintf(code, size, "%s", said);
    cJSON_Delete(doc);
    free(text);
    OMXC_POST(strlen(code) < size);
    return *code != '\0';
}

/** The rank of a record whose pin refuses it or whose measured rating is unsuitable, and why in one line. RANK_CRASHED
 * when the cause is a crash of the plugin: the code of its rating, that of its run alone, or its history on this class of
 * machine. RANK_REFUSED for any other cause that was read. RANK_UNREAD when no cause could be read, which may be a crash.
 * PRE: db and r are not NULL, r a result of a walk of db; v is its verdict when status is 0; refused is not NULL; why holds
 * size > 0 bytes. POST: RANK_REFUSED, RANK_UNREAD or RANK_CRASHED, why not empty; *refused is set when the reader refused
 * a question. */
static int refusal_rank(const pqdb *db, const pqdb_result *r, int status, const pqdb_verdict *v, int *refused, char *why,
                        size_t size)
{
    char code[80];
    int unsuitable, alone, rank;
    const char *rating;

    OMXC_PRE(db != NULL && r != NULL && v != NULL && refused != NULL && why != NULL && size > 0);
    rating = status == 0 && v->rating ? v->rating : NULL;
    unsuitable = rating && v->measured && !strcmp(rating, RATING_UNSUITABLE);
    alone = run_alone_code(db, r, code, sizeof(code));
    if (unsuitable && (code_is_crash(v->deciding) || !code_is_crash(code)))
    {
        rank = code_is_crash(v->deciding) ? RANK_CRASHED : RANK_REFUSED;
        snprintf(why, size, "rated %s%s%s%s", rating, v->deciding ? " (" : "", v->deciding ? v->deciding : "",
                 v->deciding ? ")" : "");
    }
    else if (code_is_crash(code) || (alone && rating))
    {
        rank = code_is_crash(code) ? RANK_CRASHED : RANK_REFUSED;
        snprintf(why, size, "rated %s, refused by its run alone (%s)", rating ? rating : "nothing", code);
    }
    else if (rating && history_refuses(db, r, refused))
    {
        rank = RANK_CRASHED;
        snprintf(why, size, "rated %s, refused by its history here", rating);
    }
    else
    {
        rank = RANK_UNREAD;
        snprintf(why, size, "why its record in the qualification store refuses it could not be read");
    }
    OMXC_POST(rank >= RANK_REFUSED && rank <= RANK_CRASHED);
    return rank;
}

/** The rank of a record's verdict: what refusal_rank says of one whose measured rating is unsuitable, whatever its pin
 * says, because a run alone that went well does not take back a crash, and of one whose pin refuses; RANK_OWN_CHAIN for
 * one that is isolated for real-time faults only, as the reader says it (pqdb_own_chain_of). PRE: db and r are not NULL, r
 * a result of a walk of db; verdict is the word of its pin, or NULL; refused is not NULL; why holds size > 0 bytes.
 * POST: a RANK_*, with why it refuses in why from RANK_REFUSED on; *refused is set when the reader refused a question. */
static int rank_of(const pqdb *db, const pqdb_result *r, const char *verdict, int *refused, char *why, size_t size)
{
    int rank = RANK_IN_PROCESS, own, status;
    pqdb_verdict v = { 0 };

    OMXC_PRE(db != NULL && r != NULL && refused != NULL && why != NULL && size > 0);
    status = pqdb_verdict_of(db, r, QUALCOST_HOST_PROFILE, &v);
    *refused |= status != 0 && status != 1;
    if ((status == 0 && v.measured && v.rating && !strcmp(v.rating, RATING_UNSUITABLE)) ||
        (verdict && !strcmp(verdict, PHD_PIN_VERDICT_REFUSED)))
        rank = refusal_rank(db, r, status, &v, refused, why, size);
    else if (!verdict)
        rank = RANK_NONE;
    else if (!strcmp(verdict, PHD_PIN_VERDICT_ISOLATED))
    {
        own = pqdb_own_chain_of(db, r, QUALCOST_HOST_PROFILE, *g_history_class ? g_history_class : NULL);
        *refused |= own != 0 && own != 1;
        rank = own == 1 ? RANK_OWN_CHAIN : RANK_ISOLATED;
    }
    OMXC_POST(rank >= RANK_NONE && rank <= RANK_CRASHED && (rank != RANK_OWN_CHAIN || !strcmp(verdict, PHD_PIN_VERDICT_ISOLATED)));
    return rank;
}

/** The pin a record gives and the rank of its verdict. PRE: db and r are not NULL, r a result of a walk of db; pin and
 * refused are not NULL; why holds size > 0 bytes. POST: the RANK_* and *pin, or -1 for a record that gives no whole pin or
 * a question the reader refused, which sets *refused. */
static int record_rank(const pqdb *db, const pqdb_result *r, pqdb_pin *pin, int *refused, char *why, size_t size)
{
    int status, rank = -1;

    OMXC_PRE(db != NULL && r != NULL && pin != NULL && refused != NULL && why != NULL && size > 0);
    /* 1 is a record that gives no whole pin, an answer; any other status is a refusal */
    status = pqdb_pin_of(db, r, QUALCOST_HOST_PROFILE, *g_history_class ? g_history_class : NULL, pin);
    if (status == 0)
        rank = rank_of(db, r, pin->verdict, refused, why, size);
    else
        *refused |= status != 1;
    OMXC_POST(rank >= -1 && rank <= RANK_CRASHED && (status == 0) == (rank >= 0));
    return rank;
}

/** One result of the plugin, its record's pin taken into the walk's when its file list is the one asked for. No result is
 * skipped as one of a record already read: two records of one binary differ in their other files, their rate and their
 * verdict, and which of them comes first says nothing.
 * PRE: r is a result of the walk, ctx its struct pin_ctx. POST: 0, the walk goes on; the walk's `refused` is set when the
 * reader refused a question. */
static int pin_of(const pqdb_result *r, void *ctx)
{
    struct pin_ctx *c = ctx;
    struct files_ctx f = { c, 0, 1 };
    pqdb_pin pin;
    char why[sizeof(c->reason)] = "", layout[sizeof(c->layout)];
    int rank, status, order;

    OMXC_PRE(r != NULL && c != NULL && c->db != NULL);
    /* the same files measured on another class of machine say nothing here; a machine of no known class reads them all */
    if (*g_platform_class && (!r->host_class || strcmp(r->host_class, g_platform_class)))
        return 0;
    /* the record is the plugin's when its list is exactly the files hashed: none missing, none beside them */
    status = pqdb_files(c->db, r, file_of, &f);
    if (!f.same)
        return 0; /* file_of stopped the list at another file */
    c->refused |= status != 0;
    if (status != 0 || f.at != c->n)
        return 0;
    if ((rank = record_rank(c->db, r, &pin, &c->refused, why, sizeof(why))) < 0)
        return 0;
    snprintf(layout, sizeof(layout), "%s:%s", r->layout_scheme, r->layout_sha256);
    /* the reason and the layout are of one record: of two that ask for the same, always the same one */
    order = c->found ? rank - c->rank : 1;
    if (!order && !(order = strcmp(why, c->reason)))
        order = strcmp(layout, c->layout);
    if (order > 0)
    {
        c->rank = rank;
        snprintf(c->reason, sizeof(c->reason), "%s", why);
        snprintf(c->layout, sizeof(c->layout), "%s", layout);
    }
    if (rank < RANK_REFUSED && (!pin.pool || strcmp(pin.pool, PHD_PIN_POOL_CORES)))
        c->all_cores = 0;
    if (rank < RANK_REFUSED)
        c->matched++;
    c->found = 1;
    OMXC_POST(c->rank >= rank && c->rank <= RANK_CRASHED);
    return 0;
}

void qualcost_use_history_class(const char *klass)
{
    snprintf(g_history_class, sizeof(g_history_class), "%s", klass ? klass : "");
    /* the pins kept were read under the class before */
    answers_forget();
    OMXC_POST(g_nanswer == 0);
}

void qualcost_use_platform_class(const char *klass)
{
    snprintf(g_platform_class, sizeof(g_platform_class), "%s", klass ? klass : "");
    answers_forget();
    OMXC_POST(g_nanswer == 0);
}

/** The pin of these files as the store answers it now (qualcost_pin says which).
 * PRE: db is open, id is not empty, path and digest hold n entries, n > 0, out and refused are not NULL.
 * POST: 1 and *out the pin, or 0; *refused is 1 when the reader refused a question or there was no memory, so another call
 * may answer otherwise. */
static int pin_ask(pqdb *db, const char *format, const char *id, const char *binary, int n, char *const *path,
                   const char (*digest)[65], qualcost_pin_t *out, int *refused)
{
    static const char *const words[] = { [RANK_NONE] = "", [RANK_IN_PROCESS] = PHD_PIN_VERDICT_IN_PROCESS,
                                         [RANK_OWN_CHAIN] = PHD_PIN_VERDICT_ISOLATED, [RANK_ISOLATED] = PHD_PIN_VERDICT_ISOLATED,
                                         [RANK_REFUSED] = PHD_PIN_VERDICT_REFUSED, [RANK_UNREAD] = PHD_PIN_VERDICT_REFUSED,
                                         [RANK_CRASHED] = PHD_PIN_VERDICT_REFUSED };
    struct pin_ctx *c;
    char plain[PATH_MAX];
    pqdb_query q = PQDB_QUERY_ANY;
    int found;

    OMXC_PRE(db != NULL && id != NULL && *id && n > 0 && path != NULL && digest != NULL && out != NULL && refused != NULL);
    *refused = 1;
    c = calloc(1, sizeof(*c));
    if (!c)
        return 0;
    c->db = db;
    c->n = n;
    c->path = path;
    c->digest = digest;
    c->all_cores = 1;
    q.format = format;
    q.binary_path = binary;
    q.uri = id;
    if (pqdb_each(db, &q, pin_of, c) != 0)
        c->refused = 1;
    else
    {
        decode(id, plain, sizeof(plain));
        if (strcmp(plain, id))
        {
            q.uri = plain;
            c->refused |= pqdb_each(db, &q, pin_of, c) != 0;
        }
    }
    /* a quick check that ran and ended with no figures for these very files: a refusal (pins from the store, section 9
     * point 7), whose layout no worker has read. Asked over another refusal too: a crash is the cause to name */
    if (!c->found || c->rank != RANK_CRASHED)
    {
        const char *paths[64], *digests[64], *reason = NULL;
        int k, got = 0;

        for (k = 0; k < n && k < 64; k++)
        {
            paths[k] = path[k];
            digests[k] = digest[k];
        }
        if (n <= 64)
        {
            got = pqdb_no_figures_of(db, format, id, QUALCOST_HOST_PROFILE, n, paths, digests, &reason);
            if (got != 1)
            {
                decode(id, plain, sizeof(plain));
                if (strcmp(plain, id))
                {
                    c->refused |= got != 0;
                    got = pqdb_no_figures_of(db, format, plain, QUALCOST_HOST_PROFILE, n, paths, digests, &reason);
                }
            }
            c->refused |= got != 0 && got != 1;
        }
        if (got == 1 && (!c->found || c->rank < RANK_REFUSED || code_is_crash(reason)))
        {
            fprintf(stderr, "plugin-hostd: %s: the qualification store holds a check of its files that ended with no "
                            "figures (%s)%s\n", id, reason, code_is_crash(reason) ? ": the plugin crashed" : "");
            if (!c->found)
                snprintf(c->layout, sizeof(c->layout), "%s", PHD_PIN_LAYOUT_UNKNOWN);
            snprintf(c->reason, sizeof(c->reason), "a check of its files ended with no figures (%s)", reason);
            c->rank = code_is_crash(reason) ? RANK_CRASHED : RANK_REFUSED;
            c->found = 1;
        }
    }
    found = c->found;
    if (found)
    {
        snprintf(out->verdict, sizeof(out->verdict), "%s", words[c->rank]);
        snprintf(out->pool, sizeof(out->pool), "%s", c->rank < RANK_REFUSED && c->matched && c->all_cores ? PHD_PIN_POOL_CORES : "");
        snprintf(out->layout, sizeof(out->layout), "%s", c->layout);
        snprintf(out->reason, sizeof(out->reason), "%s", c->reason);
        out->own_chain = c->rank == RANK_OWN_CHAIN;
        out->crashed = c->rank >= RANK_UNREAD;
        out->measured[0] = '\0';
    }
    *refused = c->refused;
    OMXC_POST(!found || c->rank < RANK_REFUSED || (!out->pool[0] && out->reason[0]));
    free(c);
    return found;
}

/** The question of a pin as one text, malloc'd: every word that comes from outside has its length before it, so two
 * questions are never one text. PRE: format, id, path and digest are not NULL, both lists hold n entries.
 * POST: the text, or NULL when memory runs out. */
static char *pin_question(const char *format, const char *id, const char *binary, int n, char *const *path,
                          const char (*digest)[65])
{
    size_t size = 128, at;
    char *text;
    int k;

    OMXC_PRE(format != NULL && id != NULL && path != NULL && digest != NULL && n > 0);
    size += strlen(format) + strlen(id) + (binary ? strlen(binary) : 0);
    for (k = 0; k < n; k++)
        size += strlen(path[k]) + sizeof(digest[k]) + 24;
    text = malloc(size);
    if (!text)
        return NULL;
    at = (size_t)snprintf(text, size, "pin\n%s\n%zu:%s\n%d:%s\n%d", format, strlen(id), id, binary ? (int)strlen(binary) : -1,
                          binary ? binary : "", n);
    for (k = 0; k < n; k++)
        at += (size_t)snprintf(text + at, size - at, "\n%zu:%s=%s", strlen(path[k]), path[k], digest[k]);
    OMXC_POST(at < size);
    return text;
}

int qualcost_pin(pqdb *db, const char *format, const char *id, const char *binary, int n, char *const *path,
                 const char (*digest)[65], qualcost_pin_t *out)
{
    struct answer a = { .cost = -1.0 };
    const struct answer *known;
    char *question;
    int refused = 0;

    if (!db || !id || !*id || n <= 0)
        return 0;
    OMXC_PRE(format != NULL && path != NULL && digest != NULL && out != NULL);
    question = db == g_store ? pin_question(format, id, binary, n, path, digest) : NULL;
    if (question && (known = answer_to(question)))
        a = *known;
    else
    {
        a.found = pin_ask(db, format, id, binary, n, path, digest, &a.pin, &refused);
        if (question && !refused)
            answer_keep(question, &a);
    }
    free(question);
    if (a.found)
        *out = a.pin;
    OMXC_POST(a.found == 0 || a.found == 1);
    return a.found || !refused ? a.found : -1;
}

/** The files of one record.
 * @invariant `a-digest-for-every-path`: with n above 0 both lists are there. */
struct older_files {
    char **path;
    char (*digest)[65];
    int n;
};

/** The newest record of a plugin, whatever files it names: of the version asked for, else of any.
 * @invariant `files-of-a-dated-record`: files are held only of a record that says when it was measured. */
struct older_ctx {
    pqdb *db;
    const char *version;                /* the version installed, NULL for not known */
    int same;                           /* the record held is of that version */
    char measured[sizeof(((qualcost_pin_t *)0)->measured)]; /* when it was measured, "" for none yet */
    int rank;                           /* its record_rank */
    struct older_files files;
    int refused;                        /* as pin_ctx's */
    int undated;                        /* the worst refusal of that version whose record says no day: a RANK_*, or 0 */
    char undated_why[sizeof(((struct pin_ctx *)0)->reason)]; /* and why it refuses, else "" */
};

/** The files of a record forgotten. PRE: f is not NULL. POST: it holds none. */
static void older_files_free(struct older_files *f)
{
    OMXC_PRE(f != NULL);
    OMXC_INVARIANT(f->n == 0 || (f->path && f->digest));
    while (f->n)
        free(f->path[--f->n]);
    free(f->path);
    free(f->digest);
    f->path = NULL;
    f->digest = NULL;
    OMXC_POST(f->n == 0);
}

/** One file of a record kept. PRE: ctx is a struct older_files. POST: 0 and it is the last of them; 1 for no memory. */
static int older_file(const char *path, const char *sha256, void *ctx)
{
    struct older_files *f = ctx;
    char **paths, (*digests)[65];

    OMXC_PRE(path != NULL && sha256 != NULL && f != NULL);
    if ((paths = realloc(f->path, (size_t)(f->n + 1) * sizeof(*paths))))
        f->path = paths;
    if ((digests = realloc(f->digest, (size_t)(f->n + 1) * sizeof(*digests))))
        f->digest = digests;
    if (!paths || !digests || !(paths[f->n] = strdup(path)))
        return 1;
    snprintf(digests[f->n++], sizeof(*digests), "%s", sha256);
    OMXC_POST(!strcmp(f->path[f->n - 1], path));
    return 0;
}

/** Two lists of files in one order that is always the same. PRE: a and b are not NULL. POST: 0 for equal lists, else below
 * or above 0. */
static int older_files_order(const struct older_files *a, const struct older_files *b)
{
    int k, order;

    OMXC_PRE(a != NULL && b != NULL);
    order = (a->n > b->n) - (a->n < b->n);
    for (k = 0; !order && k < a->n; k++)
        if (!(order = strcmp(a->path[k], b->path[k])))
            order = strcmp(a->digest[k], b->digest[k]);
    OMXC_POST(order || a->n == b->n);
    return order;
}

/** Whether two versions are known to be the same. A version of zeros and dots alone, 0.0 of an LV2 and 0.0.0 of a CLAP, is
 * what a plugin that counts no versions ships: it tells no build from another. PRE: none, NULL is a version not known.
 * POST: 1 for two equal texts that are more than zeros and dots, else 0. */
static int same_version(const char *installed, const char *tested)
{
    int same = installed && tested && installed[strspn(installed, "0.")] && !strcmp(installed, tested);

    OMXC_POST(!same || *installed);
    return same;
}

/** Whether a record says when it was measured: a text that begins with a day, YYYY-MM-DD, and fits. A store is written
 * outside the daemon, so any other text may stand there. PRE: none, NULL is a record that says nothing. POST: 1 only for a
 * text that is not empty and shorter than size. */
static int says_when(const char *measured, size_t size)
{
    static const char shape[] = "dddd-dd-dd";
    int k, says = measured && strlen(measured) < size;

    for (k = 0; says && shape[k]; k++)
        says = shape[k] == 'd' ? measured[k] >= '0' && measured[k] <= '9' : measured[k] == shape[k];
    OMXC_POST(!says || (*measured && strlen(measured) < size));
    return says;
}

/** A record of the version installed that says no day: when it refuses the plugin the walk notes it, the worst of them and of
 * two alike always the same one. It is no older record, but it is a reason to trust none that asks for less. One that went
 * well says nothing. PRE: r is a result of the walk c. POST: undated is 0, or a refusal with its reason; the walk's `refused`
 * is set when the reader refused a question. */
static void older_undated(struct older_ctx *c, const pqdb_result *r)
{
    pqdb_pin pin;
    char why[sizeof(c->undated_why)] = "";
    int rank;

    OMXC_PRE(c != NULL && c->db != NULL && r != NULL);
    /* a record that gives no whole pin may still say that the plugin crashed */
    if ((rank = record_rank(c->db, r, &pin, &c->refused, why, sizeof(why))) < 0)
        rank = rank_of(c->db, r, NULL, &c->refused, why, sizeof(why));
    if (rank >= RANK_REFUSED && (rank > c->undated || (rank == c->undated && strcmp(why, c->undated_why) > 0)))
    {
        c->undated = rank;
        snprintf(c->undated_why, sizeof(c->undated_why), "%s", why);
    }
    OMXC_INVARIANT(c->undated ? c->undated >= RANK_REFUSED && *c->undated_why : !*c->undated_why);
    OMXC_POST(rank < RANK_REFUSED || c->undated >= rank);
}

/** One result of the plugin: its record is the walk's when it is of the version installed and the one held is not; else when
 * it was measured later; of one time, when it asks for more, then by its files, so that the order the store is read in never
 * decides. A record that does not say when it was measured ranks below every one that does, of whatever version, and is
 * passed over, a refusal of the version installed noted (older_undated). PRE: r is a result of the walk, ctx its struct older_ctx. POST: 0, the walk goes on; the record it holds, if
 * any, says when it was measured; the walk's `refused` is set when the reader refused a question. */
static int older_of(const pqdb_result *r, void *ctx)
{
    struct older_ctx *c = ctx;
    struct older_files files = { 0 }, held;
    pqdb_error err = { 0 };
    pqdb_pin pin;
    char *text = NULL, why[sizeof(((struct pin_ctx *)0)->reason)];
    const char *measured;
    cJSON *doc = NULL;
    int same, order, rank = -1;

    OMXC_PRE(r != NULL && c != NULL && c->db != NULL);
    same = same_version(c->version, r->tested_version);
    if (same < c->same)
        return 0;
    if (pqdb_record_json(c->db, r, &text, &err) != 0 || !text || !(doc = cJSON_Parse(text)))
        c->refused = 1;
    measured = jstr(doc, "measuredAt");
    if (says_when(measured, sizeof(c->measured)))
    {
        /* a date of ISO 8601 in UTC sorts as its text does */
        order = same > c->same ? 1 : strcmp(measured, c->measured);
        if (order >= 0)
        {
            rank = record_rank(c->db, r, &pin, &c->refused, why, sizeof(why));
            c->refused |= pqdb_files(c->db, r, older_file, &files) != 0;
            if (!order && !(order = rank - c->rank))
                order = older_files_order(&files, &c->files);
        }
        if (order > 0)
        {
            c->same = same;
            c->rank = rank;
            snprintf(c->measured, sizeof(c->measured), "%s", measured);
            held = c->files;
            c->files = files;
            files = held;
        }
        older_files_free(&files);
    }
    else if (doc && same)
        older_undated(c, r);
    cJSON_Delete(doc);
    free(text);
    OMXC_INVARIANT(c->files.n == 0 || *c->measured);
    OMXC_POST(!c->same || *c->measured);
    return 0;
}

/** What qualcost_older_pin answers, asked of the store now. PRE: db is open, format and id are not empty, a platform class
 * is set, out and refused are not NULL. POST: as pin_ask's. */
static int older_ask(pqdb *db, const char *format, const char *id, const char *version, qualcost_pin_t *out, int *refused)
{
    struct older_ctx c = { .db = db, .version = version };
    char plain[PATH_MAX];
    pqdb_query q = PQDB_QUERY_ANY;
    int found = 0, held;

    OMXC_PRE(db != NULL && format != NULL && id != NULL && *g_platform_class && out != NULL && refused != NULL);
    q.format = format;
    q.host_class = g_platform_class;
    q.uri = id;
    c.refused |= pqdb_each(db, &q, older_of, &c) != 0;
    decode(id, plain, sizeof(plain));
    if (strcmp(plain, id))
    {
        q.uri = plain;
        c.refused |= pqdb_each(db, &q, older_of, &c) != 0;
    }
    *refused = c.refused;
    /* a refusal of the version installed that says no day may be the newest word on it: only a record of that version that
     * asks for as much stands over it, else the plugin is left to its check */
    held = c.undated && !(c.same && c.rank >= c.undated);
    if (held && !c.refused)
        fprintf(stderr, "plugin-hostd: %s: no older record is used: one of the version installed refuses it and does not say "
                        "when it was measured (%s)\n", id, c.undated_why);
    if (!c.refused && !held && c.files.n > 0)
        found = pin_ask(db, format, id, NULL, c.files.n, c.files.path, (const char (*)[65])c.files.digest, out, refused);
    /* of the same version the record holds as it is. Of another, a crash and a cause nobody could read say nothing for the
     * files installed; what is left says how the plugin runs alone, and nothing of sharing a worker or of the thread pool.
     * The layout is of the files that were measured, so it is never the pin's: it would refuse the ones installed */
    found = found && !*refused && *out->verdict && (c.same || !out->crashed);
    if (found && !c.same)
    {
        if (strcmp(out->verdict, PHD_PIN_VERDICT_REFUSED))
            snprintf(out->verdict, sizeof(out->verdict), "%s", PHD_PIN_VERDICT_ISOLATED);
        out->own_chain = 0;
        out->pool[0] = '\0';
    }
    if (found)
    {
        out->other_version = !c.same;
        snprintf(out->layout, sizeof(out->layout), "%s", PHD_PIN_LAYOUT_UNKNOWN);
        snprintf(out->measured, sizeof(out->measured), "%s", c.measured);
    }
    older_files_free(&c.files);
    OMXC_POST(!found || (*out->measured && (c.same || (!out->crashed && strcmp(out->verdict, PHD_PIN_VERDICT_IN_PROCESS)))));
    return found;
}

int qualcost_older_pin(pqdb *db, const char *format, const char *id, const char *version, qualcost_pin_t *out)
{
    struct answer a = { .cost = -1.0 };
    const struct answer *known;
    char question[PATH_MAX + 64];
    int refused = 0, whole;

    if (!db || !id || !*id || !*g_platform_class)
        return 0;
    OMXC_PRE(format != NULL && out != NULL);
    whole = db == g_store && snprintf(question, sizeof(question), "older\n%s\n%s\n%s", format, id, version ? version : "") < (int)sizeof(question);
    if (whole && (known = answer_to(question)))
        a = *known;
    else
    {
        a.found = older_ask(db, format, id, version, &a.pin, &refused);
        if (whole && !refused)
            answer_keep(question, &a);
    }
    if (a.found)
        *out = a.pin;
    OMXC_INVARIANT(!a.found || !out->other_version || !out->crashed);
    OMXC_POST(!a.found || *out->measured);
    return a.found;
}
