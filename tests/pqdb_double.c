/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/*
 * A test double of the qualification store's reader: the functions of <plugin-hostd/pqdb.h> the daemon calls (those
 * src/pqdb_load.c resolves, the optional one too), over a fixture that states the answers, built as tests/libpqdb-double.so and loaded by the
 * test builds of the daemon in place of libplugin-qualification-db (the Makefile's PQDB_TEST_SONAME). Owner ruling
 * 2026-12-17 (plugin-hostd#26): plugin-hostd owns the interface and its tests read a double of it, so neither its build
 * nor its %check names a package of plugin-qualification-db (the release cycle plugin-hostd <-> plugin-qualification-db).
 * The reader itself, its schema, its migrations and its refusals of a real file are plugin-qualification-db's to test,
 * against this daemon, in its own CI.
 *
 * The fixture is one JSON document (tests/qual_fixture.py writes it), never the store's schema:
 *   {"double": "plugin-hostd/pqdb-double/1", "user_version": N, "word_unknown": false,
 *    "results": [{the fields of pqdb_result by name, "record": <index into records>}, ...],   in the reader's key order
 *    "records": [{"files": [[path, sha256], ...], "unpinnable": 0,
 *                 "verdicts": {"<host>": {"rating": w, "measured": 1, "reasons": [[rating, code], ...], "own_chain": 0}},
 *                 "steps": {"isolated": w, "pool": w}, "step_codes": {"isolated": code}, "history": [[class, [[host, adjusted or null], ...]], ...]}, ...],
 *    "no_figures": [{"format", "uri", "host", "reason", "files": [[path, sha256], ...]}, ...]}
 * What the double answers is what the header says the reader answers, rule for rule: an absent base is an empty one
 * (pqdb_base_absent); a user_version of 0 is no store (qualification-db.not-a-store), another than PQDB_SCHEMA_VERSION
 * is refused as qualification-db.schema-other, word_unknown as qualification-db.word-unknown, every refusal naming the
 * file; pqdb_pin_of follows the header's rule (the host's verdict, the isolated step, the history block, the pool step),
 * with the isolated step as the reader reads it since plugin-qualification-db#131 (it never stands over in-process).
 * A `conditional` verdict is refused by name (qualification-db.double-unsupported): its groupable codes are the
 * qualification domain's, which this double does not read, and an answer it cannot give is never guessed. One whose
 * fixture says "own_chain": 1 is the exception, for the fixture gives the answer: isolated, for real-time faults only
 * (pqdb_own_chain_of), while no step refuses the plugin and the record has no history block of the class: a block of
 * the fixture is one of a plugin that crashed (tests/qual_fixture.py).
 *
 * The file is opened with open(2), so the test shims that count the store's opens (tests/waitid_count.c) see it as
 * they saw the reader's SQLite. NOT the reader: a test of the reader against the daemon belongs to
 * plugin-qualification-db's CI, which runs these tests with PQDB_TEST_SONAME naming the real library.
 */

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cJSON.h>

#include <plugin-hostd/pqdb.h>

#define DOUBLE_FORMAT "plugin-hostd/pqdb-double/1"
#define EXPORT __attribute__((visibility("default")))

enum { S_UNREADABLE = 1, S_NOT_A_STORE, S_SCHEMA_OTHER, S_WORD_UNKNOWN, S_UNSUPPORTED, S_ABSENT };

static const char *const g_codes[] = { NULL,
                                       "qualification-db.unreadable",
                                       "qualification-db.not-a-store",
                                       "qualification-db.schema-other",
                                       "qualification-db.word-unknown",
                                       "qualification-db.double-unsupported",
                                       "qualification-db.absent" };

/* one result as the walk hands it out: the public struct first, so a pqdb_result pointer is one of these */
typedef struct
{
    pqdb_result pub;
    const cJSON *record;
} dresult;

struct pqdb
{
    char path[4096];
    cJSON *doc;          /* NULL: the base was absent at the open */
    struct stat st;      /* the file as opened (absent: st_ino 0) */
    dresult *results;
    int n;
    const char *reason;  /* the last no-figures reason, owned by doc */
};

/* the refusal `status` with err naming the code and the file */
static int refuse(int status, pqdb_error *err, const char *path, const char *why)
{
    if (err)
    {
        err->code = g_codes[status];
        snprintf(err->message, sizeof(err->message), "%s: %s", path ? path : "(none)", why);
    }
    return status;
}

static const char *str(const cJSON *o, const char *k)
{
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(o, k);

    return cJSON_IsString(v) ? v->valuestring : NULL;
}

static double num(const cJSON *o, const char *k, double dflt)
{
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(o, k);

    return cJSON_IsNumber(v) ? v->valuedouble : dflt;
}

/* reads the whole file through open(2): 0 and *text (malloc'd), or -1 with errno */
static int slurp(const char *path, char **text, struct stat *st)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    char *buf = NULL;
    size_t len = 0;

    if (fd < 0)
        return -1;
    if (fstat(fd, st) != 0)
    {
        close(fd);
        return -1;
    }
    for (;;)
    {
        char *more = realloc(buf, len + 65536 + 1);
        ssize_t got;

        if (!more)
        {
            free(buf);
            close(fd);
            errno = ENOMEM;
            return -1;
        }
        buf = more;
        got = read(fd, buf + len, 65536);
        if (got < 0)
        {
            free(buf);
            close(fd);
            return -1;
        }
        if (got == 0)
            break;
        len += (size_t)got;
    }
    close(fd);
    buf[len] = '\0';
    *text = buf;
    return 0;
}

/* the results of doc as pqdb_result values whose strings point into doc */
static int load_results(pqdb *db)
{
    const cJSON *results = cJSON_GetObjectItemCaseSensitive(db->doc, "results");
    const cJSON *records = cJSON_GetObjectItemCaseSensitive(db->doc, "records");
    const cJSON *r;
    int k = 0;

    db->n = cJSON_GetArraySize(results);
    db->results = calloc(db->n ? (size_t)db->n : 1, sizeof(*db->results));
    if (!db->results)
        return -1;
    cJSON_ArrayForEach(r, results)
    {
        pqdb_result *p = &db->results[k].pub;

        p->layer = str(r, "layer") ? str(r, "layer") : "base";
        p->sha256 = str(r, "sha256");
        p->format = str(r, "format");
        p->uri = str(r, "uri");
        p->offer = str(r, "offer");
        p->host_class = str(r, "host_class");
        p->set = str(r, "set");
        p->pkg_format = str(r, "pkg_format");
        p->pkg_name = str(r, "pkg_name");
        p->pkg_version = str(r, "pkg_version");
        p->pkg_release = str(r, "pkg_release");
        p->pkg_distro = str(r, "pkg_distro");
        p->pkg_arch = str(r, "pkg_arch");
        p->binary_path = str(r, "binary_path");
        p->layout_scheme = str(r, "layout_scheme");
        p->layout_sha256 = str(r, "layout_sha256");
        p->tested_version = str(r, "tested_version");
        p->unpinnable = (int)num(r, "unpinnable", 0);
        p->rate = (int)num(r, "rate", 0);
        p->quantum = (int)num(r, "quantum", 0);
        p->outcome = str(r, "outcome");
        p->has_cost = (int)num(r, "has_cost", 0);
        p->cost_median_ns = num(r, "cost_median_ns", 0);
        p->cost_p_ns = num(r, "cost_p_ns", 0);
        p->cost_p = (int)num(r, "cost_p", 0);
        p->has_latency = (int)num(r, "has_latency", 0);
        p->latency_frames = (long)num(r, "latency_frames", 0);
        p->has_memory = (int)num(r, "has_memory", 0);
        p->mem_first_kb = (long)num(r, "mem_first_kb", 0);
        p->mem_per_instance_kb = (long)num(r, "mem_per_instance_kb", 0);
        p->depth = str(r, "depth");
        p->under_load = (int)num(r, "under_load", 0);
        db->results[k].record = cJSON_GetArrayItem(records, (int)num(r, "record", -1));
        k++;
    }
    return 0;
}

EXPORT int pqdb_open_at(const char *base, const char *user, const char *contract_dir, pqdb **out, pqdb_error *err)
{
    pqdb *db;
    char *text = NULL;
    const char *fmt;
    double version;

    (void)contract_dir;
    *out = NULL;
    if (user)
        return refuse(S_UNSUPPORTED, err, user, "the double reads a base and no user layer");
    if (!base || strlen(base) >= sizeof(db->path))
        return refuse(S_UNREADABLE, err, base, "no base path");
    db = calloc(1, sizeof(*db));
    if (!db)
        return refuse(S_UNREADABLE, err, base, "out of memory");
    snprintf(db->path, sizeof(db->path), "%s", base);
    if (slurp(base, &text, &db->st) != 0)
    {
        if (errno == ENOENT)
        {
            /* only ENOENT is absent: an empty base layer, as the reader opens one */
            memset(&db->st, 0, sizeof(db->st));
            *out = db;
            return 0;
        }
        free(db);
        return refuse(S_UNREADABLE, err, base, strerror(errno));
    }
    db->doc = cJSON_Parse(text);
    free(text);
    fmt = str(db->doc, "double");
    if (!db->doc || !fmt || strcmp(fmt, DOUBLE_FORMAT))
    {
        cJSON_Delete(db->doc);
        free(db);
        return refuse(S_NOT_A_STORE, err, base, "not a fixture of " DOUBLE_FORMAT);
    }
    version = num(db->doc, "user_version", -1);
    if (version == 0)
    {
        cJSON_Delete(db->doc);
        free(db);
        return refuse(S_NOT_A_STORE, err, base, "user_version 0: the file is no store");
    }
    if (version != PQDB_SCHEMA_VERSION)
    {
        char why[96];

        snprintf(why, sizeof(why), "user_version %g, the reader reads %d", version, PQDB_SCHEMA_VERSION);
        cJSON_Delete(db->doc);
        free(db);
        return refuse(S_SCHEMA_OTHER, err, base, why);
    }
    if (cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(db->doc, "word_unknown")))
    {
        cJSON_Delete(db->doc);
        free(db);
        return refuse(S_WORD_UNKNOWN, err, base, "a word no item of its domain holds");
    }
    if (load_results(db) != 0)
    {
        cJSON_Delete(db->doc);
        free(db);
        return refuse(S_UNREADABLE, err, base, "out of memory");
    }
    *out = db;
    return 0;
}

/* the test builds open by path only (OMX_QUALIFICATION_TEST_STORE): an open of a scope has no store here */
EXPORT int pqdb_open(pqdb_scope scope, pqdb **out, pqdb_error *err)
{
    (void)scope;
    *out = NULL;
    return refuse(S_ABSENT, err, NULL, "the test double opens a fixture by path (pqdb_open_at), never an installed store");
}

EXPORT int pqdb_base_absent(const pqdb *db)
{
    return db && !db->doc;
}

EXPORT void pqdb_close(pqdb *db)
{
    if (!db)
        return;
    cJSON_Delete(db->doc);
    free(db->results);
    free(db);
}

EXPORT const char *pqdb_code(int status)
{
    return status > 0 && status < (int)(sizeof(g_codes) / sizeof(g_codes[0])) ? g_codes[status] : NULL;
}

/* a query field: NULL is any, else equal */
static int field_ok(const char *want, const char *have)
{
    return !want || (have && !strcmp(want, have));
}

EXPORT int pqdb_each(const pqdb *db, const pqdb_query *q, int (*each)(const pqdb_result *, void *), void *ctx)
{
    int k;

    if (!db || !q || !each)
        abort(); /* the header's precondition: a NULL is the caller's fault */
    if (q->layer && strcmp(q->layer, "base") && strcmp(q->layer, "user"))
        return S_UNSUPPORTED;
    for (k = 0; k < db->n; k++)
    {
        const pqdb_result *r = &db->results[k].pub;
        int ret;

        if (!field_ok(q->sha256, r->sha256) || !field_ok(q->format, r->format) || !field_ok(q->uri, r->uri) ||
            !field_ok(q->offer, r->offer) || !field_ok(q->host_class, r->host_class) ||
            !field_ok(q->pkg_format, r->pkg_format) || !field_ok(q->pkg_name, r->pkg_name) ||
            !field_ok(q->pkg_version, r->pkg_version) || !field_ok(q->pkg_release, r->pkg_release) ||
            !field_ok(q->pkg_distro, r->pkg_distro) || !field_ok(q->pkg_arch, r->pkg_arch) ||
            !field_ok(q->binary_path, r->binary_path) || !field_ok(q->layer, r->layer) ||
            (q->rate != -1 && q->rate != r->rate) || (q->quantum != -1 && q->quantum != r->quantum))
            continue;
        if ((ret = each(r, ctx)) != 0)
            return ret;
    }
    return 0;
}

/* the record of a result the walk handed out, or NULL */
static const cJSON *record_of(const pqdb *db, const pqdb_result *r)
{
    const dresult *d = (const dresult *)r;

    return db && r && d >= db->results && d < db->results + db->n ? d->record : NULL;
}

EXPORT int pqdb_files(const pqdb *db, const pqdb_result *r, int (*each)(const char *, const char *, void *), void *ctx)
{
    const cJSON *rec = record_of(db, r);
    const cJSON *f;

    if (!rec)
        return -1;
    cJSON_ArrayForEach(f, cJSON_GetObjectItemCaseSensitive(rec, "files"))
    {
        int ret = each(cJSON_GetArrayItem(f, 0)->valuestring, cJSON_GetArrayItem(f, 1)->valuestring, ctx);

        if (ret)
            return ret;
    }
    return 0;
}

/* the verdict of the host in the latest history block of the class (any class for NULL) that holds one, or NULL */
static const cJSON *history_of(const cJSON *rec, const char *host, const char *history_class)
{
    const cJSON *block, *hv, *found = NULL;

    cJSON_ArrayForEach(block, cJSON_GetObjectItemCaseSensitive(rec, "history"))
    {
        if (history_class && strcmp(cJSON_GetArrayItem(block, 0)->valuestring, history_class))
            continue;
        cJSON_ArrayForEach(hv, cJSON_GetArrayItem(block, 1))
            if (!strcmp(cJSON_GetArrayItem(hv, 0)->valuestring, host))
                found = hv;
    }
    return found;
}

/* whether the fixture says that the host's verdict, measured and conditional, is for real-time faults only */
static int says_own_chain(const cJSON *rec, const char *host)
{
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(cJSON_GetObjectItemCaseSensitive(rec, "verdicts"), host);
    const char *rating = str(v, "rating");

    return v && num(v, "measured", 1) && rating && !strcmp(rating, "conditional") && num(v, "own_chain", 0);
}

/* the pin rule of the header (pqdb_pin_of), over the record's stated rows */
EXPORT int pqdb_pin_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class, pqdb_pin *out)
{
    const cJSON *rec = record_of(db, r);
    const cJSON *v, *steps, *found;
    const char *word = NULL, *rating, *step;

    out->verdict = out->pool = NULL;
    if (!rec || !host)
        return S_UNSUPPORTED;
    if (r->unpinnable || !r->layout_scheme || !r->layout_sha256)
        return 1;
    v = cJSON_GetObjectItemCaseSensitive(cJSON_GetObjectItemCaseSensitive(rec, "verdicts"), host);
    rating = str(v, "rating");
    if (v && num(v, "measured", 1) && rating)
    {
        if (!strcmp(rating, "suitable"))
            word = "in-process";
        else if (!strcmp(rating, "unsuitable"))
            word = "refused";
        else if (says_own_chain(rec, host))
            word = "isolated";
        else if (!strcmp(rating, "conditional"))
            return S_UNSUPPORTED; /* the groupable codes are the qualification domain's: not guessed here */
    }
    /* the isolated step: refused stands whatever the verdict gave; isolated says the plugin ran alone, not that it must,
     * so it never stands over the verdict's in-process (store spec 3.7, plugin-qualification-db#131); not-run leaves none */
    steps = cJSON_GetObjectItemCaseSensitive(rec, "steps");
    step = str(steps, "isolated");
    if (step && !strcmp(step, "refused"))
        word = "refused";
    else if (step && !strcmp(step, "isolated"))
        word = word && !strcmp(word, "in-process") ? word : "isolated";
    else if (step)
        word = NULL;
    found = history_of(rec, host, history_class);
    if (found)
    {
        const cJSON *adj = cJSON_GetArrayItem(found, 1);

        word = !cJSON_IsString(adj) ? NULL
               : !strcmp(adj->valuestring, "in-process") ? "in-process"
               : !strcmp(adj->valuestring, "isolated")   ? "isolated"
               : !strcmp(adj->valuestring, "refused")    ? "refused"
                                                         : NULL;
    }
    step = str(steps, "pool");
    if (step && (!word || strcmp(word, "refused")))
        out->pool = !strcmp(step, "cores") ? "cores" : !strcmp(step, "off") ? "off" : NULL;
    out->verdict = word;
    return 0;
}

/* the header's rule of the optional question: the pin above is isolated, and the fixture says for what */
EXPORT int pqdb_own_chain_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class)
{
    pqdb_pin pin;
    int status = pqdb_pin_of(db, r, host, history_class, &pin);

    if (status)
        return status == 1 ? 0 : status;
    return pin.verdict && !strcmp(pin.verdict, "isolated") && says_own_chain(record_of(db, r), host) &&
           !history_of(record_of(db, r), host, history_class);
}

/* the fixture's verdict row: its rating, and the code of its first reason of that rating, which decided it */
EXPORT int pqdb_verdict_of(const pqdb *db, const pqdb_result *r, const char *host, pqdb_verdict *out)
{
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(cJSON_GetObjectItemCaseSensitive(record_of(db, r), "verdicts"), host);
    const cJSON *why;

    memset(out, 0, sizeof(*out));
    if (!v)
        return 1;
    out->rating = str(v, "rating");
    cJSON_ArrayForEach(why, cJSON_GetObjectItemCaseSensitive(v, "reasons"))
        if (!out->deciding && out->rating && !strcmp(cJSON_GetArrayItem(why, 0)->valuestring, out->rating))
            out->deciding = cJSON_GetArrayItem(why, 1)->valuestring;
    out->measured = (int)num(v, "measured", 1);
    return 0;
}

/* the part of the reader's record document the daemon reads: measuredAt, and run.steps, each with its step, result and code.
 * A record of the fixture with json_refused has a document the reader refuses to give */
EXPORT int pqdb_record_json(const pqdb *db, const pqdb_result *r, char **json, pqdb_error *err)
{
    const cJSON *rec = record_of(db, r), *codes = cJSON_GetObjectItemCaseSensitive(rec, "step_codes"), *s;
    cJSON *doc, *steps;

    (void)err;
    *json = NULL;
    if (!rec || num(rec, "json_refused", 0))
        return S_UNSUPPORTED;
    doc = cJSON_CreateObject();
    if (str(rec, "measured_at"))
        cJSON_AddStringToObject(doc, "measuredAt", str(rec, "measured_at"));
    steps = cJSON_AddArrayToObject(cJSON_AddObjectToObject(doc, "run"), "steps");
    cJSON_ArrayForEach(s, cJSON_GetObjectItemCaseSensitive(rec, "steps"))
    {
        cJSON *step = cJSON_CreateObject();

        cJSON_AddStringToObject(step, "step", s->string);
        cJSON_AddStringToObject(step, "result", s->valuestring);
        if (str(codes, s->string))
            cJSON_AddStringToObject(step, "code", str(codes, s->string));
        cJSON_AddItemToArray(steps, step);
    }
    *json = cJSON_PrintUnformatted(doc);
    cJSON_Delete(doc);
    return *json ? 0 : S_UNSUPPORTED;
}

EXPORT int pqdb_no_figures_of(const pqdb *db, const char *format, const char *uri, const char *host, int n,
                              const char *const *path, const char *const *sha256, const char **reason)
{
    pqdb *m = (pqdb *)db;
    const cJSON *nf;

    if (!db || !db->doc)
        return 0;
    cJSON_ArrayForEach(nf, cJSON_GetObjectItemCaseSensitive(db->doc, "no_figures"))
    {
        const cJSON *files = cJSON_GetObjectItemCaseSensitive(nf, "files");
        int k, same = cJSON_GetArraySize(files) == n;

        if (!field_ok(str(nf, "format"), format) || !field_ok(str(nf, "uri"), uri) || !field_ok(str(nf, "host"), host))
            continue;
        for (k = 0; same && k < n; k++)
        {
            const cJSON *f = cJSON_GetArrayItem(files, k);

            same = !strcmp(cJSON_GetArrayItem(f, 0)->valuestring, path[k]) &&
                   !strcmp(cJSON_GetArrayItem(f, 1)->valuestring, sha256[k]);
        }
        if (same)
        {
            m->reason = str(nf, "reason");
            if (reason)
                *reason = m->reason;
            return 1;
        }
    }
    return 0;
}

/* 1 when the base is no longer the file it opened, or one absent at the open now exists */
EXPORT int pqdb_changed(const pqdb *db)
{
    struct stat now;

    if (!db)
        return 0;
    if (stat(db->path, &now) != 0)
        return db->st.st_ino != 0;
    return db->st.st_ino == 0 || now.st_dev != db->st.st_dev || now.st_ino != db->st.st_ino ||
           now.st_size != db->st.st_size || now.st_mtim.tv_sec != db->st.st_mtim.tv_sec ||
           now.st_mtim.tv_nsec != db->st.st_mtim.tv_nsec;
}
