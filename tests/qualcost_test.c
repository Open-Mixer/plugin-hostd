/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * The cost the daemon reads from the qualification store (src/qualcost.c, through <plugin-hostd/pqdb.h> as
 * src/pqdb_load.c loads it), against store fixtures of tests/qual_fixture.py read by the test double of the reader
 * (tests/libpqdb-double.so; plugin-hostd#26), or by the real reader when plugin-qualification-db's CI builds this with
 * PQDB_TEST_SONAME and QUAL_FIXTURE_WRITER naming its own: the figure of the right rate and
 * quantum, the larger of two records, the cell the estimate verb reads, the memory; a record file of the old
 * qualification_dir is read by nothing; and a store that cannot be opened is refused by its qualification-db.* code.
 * tests/sabotage.py breaks one rule at a time.
 *
 * Usage: qualcost-test [<test name>]
 * Compiled with -DQUAL_FIXTURE='"tests/qual_fixture.py"',
 * -DQUALCOST_SOURCE='"src/qualcost.c"' and -DTEST_CONTRACT_TREE='"<the installed machine domain>"'. The build
 * plugin-hostd-tests installs (plugin-hostd-store-tests) has no source to read: it is compiled with no QUALCOST_SOURCE,
 * says that it does not run the one test of the source, and reads the installed contract directory (TEST_CONTRACT_TREE NULL).
 */

#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <plugin-hostd/pqdb.h>

#include "qualcost.h"

static int g_failed;
static char g_dir[256];
static pqdb *g_db;

/* the reader's calls src/qualcost.c makes, linked in front of src/pqdb_load.c's (ld --wrap): how many queries it asked, and
 * one that is refused */
static int g_asked, g_refuse_each, g_refuse_pin, g_refuse_own, g_refuse_verdict;

int __real_pqdb_each(const pqdb *db, const pqdb_query *q, int (*each)(const pqdb_result *, void *), void *ctx);
int __real_pqdb_pin_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class, pqdb_pin *out);
int __real_pqdb_own_chain_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class);
int __real_pqdb_verdict_of(const pqdb *db, const pqdb_result *r, const char *host, pqdb_verdict *out);
void *__real_dlsym(void *handle, const char *name);

int __wrap_pqdb_each(const pqdb *db, const pqdb_query *q, int (*each)(const pqdb_result *, void *), void *ctx)
{
    g_asked++;
    return g_refuse_each && g_refuse_each-- ? 2 : __real_pqdb_each(db, q, each, ctx);
}

int __wrap_pqdb_pin_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class, pqdb_pin *out)
{
    return g_refuse_pin && g_refuse_pin-- ? 2 : __real_pqdb_pin_of(db, r, host, history_class, out);
}

int __wrap_pqdb_own_chain_of(const pqdb *db, const pqdb_result *r, const char *host, const char *history_class)
{
    return g_refuse_own && g_refuse_own-- ? 2 : __real_pqdb_own_chain_of(db, r, host, history_class);
}

int __wrap_pqdb_verdict_of(const pqdb *db, const pqdb_result *r, const char *host, pqdb_verdict *out)
{
    return g_refuse_verdict && g_refuse_verdict-- ? 2 : __real_pqdb_verdict_of(db, r, host, out);
}

/* set in the environment of a run of this program that reads the store as a reader older than pqdb_own_chain_of does */
#define OLDER_READER_ENV "QUALCOST_OLDER_READER"

void *__wrap_dlsym(void *handle, const char *name)
{
    return getenv(OLDER_READER_ENV) && !strcmp(name, "pqdb_own_chain_of") ? NULL : __real_dlsym(handle, name);
}

/* whether the reader these tests load answers which verdicts are for real-time faults only: it is an optional function, so
 * plugin-qualification-db runs them over a reader that has none until its own release has one */
static int reader_says_own_chain(void)
{
    const char *path = getenv(PQDB_SONAME_ENV);
    void *h = dlopen(path && *path ? path : PQDB_SONAME, RTLD_NOW | RTLD_LOCAL);
    int says = h && __real_dlsym(h, "pqdb_own_chain_of") != NULL;

    if (h)
        dlclose(h);
    return says;
}

#define CHECK(cond, ...) \
    do { \
        if (!(cond)) \
        { \
            fprintf(stderr, "FAIL %s:%d: ", __func__, __LINE__); \
            fprintf(stderr, __VA_ARGS__); \
            fprintf(stderr, "\n"); \
            g_failed = 1; \
            return; \
        } \
    } while (0)

/* the fixture <g_dir>/<name>.sqlite from the cells, a space-separated list of qual_fixture.py's arguments */
static void fixture(const char *name, const char *args)
{
    char cmd[2048];

    snprintf(cmd, sizeof(cmd), "python3 %s %s/%s.sqlite %s", QUAL_FIXTURE, g_dir, name, args);
    if (system(cmd) != 0)
    {
        fprintf(stderr, "the fixture %s was not built: %s\n", name, cmd);
        exit(2);
    }
}

/* opens <g_dir>/<name>.sqlite as the base, no user layer; 0, or what pqdb_open_at answers, its error in *err */
static int open_fixture(const char *name, pqdb **db, pqdb_error *err)
{
    char path[512];

    snprintf(path, sizeof(path), "%s/%s.sqlite", g_dir, name);
    return pqdb_open_at(path, NULL, TEST_CONTRACT_TREE, db, err);
}

static void refused_as(const char *name, const char *code)
{
    pqdb *db = NULL;
    pqdb_error err;
    char why[512];
    int status = open_fixture(name, &db, &err);

    if (status == 0)
    {
        pqdb_close(db);
        CHECK(0, "%s opened, and the store is to be refused as %s", name, code);
    }
    qualcost_refusal(status, &err, why, sizeof(why));
    CHECK(!strncmp(why, code, strlen(code)) && why[strlen(code)] == ':', "%s: refused as '%s', not %s", name, why, code);
    CHECK(strstr(why, name) != NULL, "%s: the refusal names the file: '%s'", name, why);
}

/* a verdict's figures: the cost of the right rate and quantum, as a fraction of a core */
static void the_figure_is_the_p95_at_the_rate_and_quantum_as_a_fraction_of_a_core(void)
{
    double c = qualcost_read(g_db, "org.example.a", 48000, 128);

    CHECK(fabs(c - 0.24) < 1e-12, "5000 ns per sample at 48 kHz is 0.24 of a core, not %g", c);
    c = qualcost_read(g_db, "org.example.a", 96000, 64);
    CHECK(fabs(c - 96000.0 / 1e9) < 1e-12, "the other grid point of the record is its own figure: %g", c);
}

static void a_rate_or_quantum_the_store_lacks_is_unknown(void)
{
    CHECK(qualcost_read(g_db, "org.example.a", 44100, 128) == -1.0, "no such rate");
    CHECK(qualcost_read(g_db, "org.example.a", 48000, 256) == -1.0, "no such quantum");
}

static void the_larger_of_two_records_of_one_plugin_stands(void)
{
    double c = qualcost_read(g_db, "org.example.b", 48000, 128);

    CHECK(fabs(c - 0.48) < 1e-12, "10000 ns of one binary beats 2000 ns of the other: %g", c);
}

static void a_plugin_the_store_does_not_name_has_no_figure(void)
{
    CHECK(qualcost_read(g_db, "org.example.nobody", 48000, 128) == -1.0, "no such plugin");
    CHECK(qualcost_read(g_db, NULL, 48000, 128) == -1.0, "no name");
    CHECK(qualcost_read(NULL, "org.example.a", 48000, 128) == -1.0, "no store");
}

static void the_cell_is_the_median_and_the_measured_latency(void)
{
    qualcost_cell_t c;

    CHECK(qualcost_cell(g_db, "org.example.e", 48000, 128, &c) == QUALCOST_CELL_FOUND, "e has the cell");
    CHECK(c.median_ns == 3000 && c.latency_frames == 70, "the median and the measured frames: %g %g", c.median_ns,
          c.latency_frames);
}

static void a_cell_without_a_measured_latency_takes_the_declared_one(void)
{
    qualcost_cell_t c;

    CHECK(qualcost_cell(g_db, "org.example.f", 48000, 128, &c) == QUALCOST_CELL_FOUND, "f has the cell");
    CHECK(c.latency_frames == 32, "the declared frames: %g", c.latency_frames);
}

static void a_point_without_a_latency_or_at_another_rate_is_no_cell(void)
{
    qualcost_cell_t c;

    CHECK(qualcost_cell(g_db, "org.example.g", 48000, 128, &c) == QUALCOST_CELL_NO_POINT, "g has a cost, no latency");
    CHECK(qualcost_cell(g_db, "org.example.a", 48000, 128, &c) == QUALCOST_CELL_NO_POINT, "a has no latency");
    CHECK(qualcost_cell(g_db, "org.example.e", 44100, 128, &c) == QUALCOST_CELL_NO_POINT, "no such rate");
    CHECK(qualcost_cell(g_db, "org.example.e", 48000, 256, &c) == QUALCOST_CELL_NO_POINT, "no such quantum");
}

/* the planner's serial figure needs the median alone: a point whose latency was never measured nor declared has it */
static void the_median_of_a_point_with_no_latency_is_read(void)
{
    double m = qualcost_median(g_db, "org.example.g", 48000, 128);

    CHECK(fabs(m - 0.048) < 1e-12, "1000 ns per sample at 48 kHz: %g", m);
    m = qualcost_median(g_db, "org.example.h", 48000, 128);
    CHECK(fabs(m - 0.096) < 1e-12, "the larger of two records: %g", m);
    CHECK(qualcost_median(g_db, "org.example.g", 44100, 128) == -1.0, "no such rate");
    CHECK(qualcost_median(g_db, "org.example.g", 48000, 256) == -1.0, "no such quantum");
    CHECK(qualcost_median(g_db, "org.example.nobody", 48000, 128) == -1.0, "no such plugin");
    CHECK(qualcost_median(NULL, "org.example.g", 48000, 128) == -1.0, "no store");
}

static void a_plugin_no_record_names_has_no_record(void)
{
    qualcost_cell_t c;

    CHECK(qualcost_cell(g_db, "org.example.nobody", 48000, 128, &c) == QUALCOST_CELL_NO_RECORD, "no such plugin");
}

static void the_larger_of_each_figure_of_two_records_stands(void)
{
    /* h and i hold the same two records with their figures the other way round, so whichever record the store walks
     * first, a figure that kept the first one it met is wrong for one of them */
    static const char *const ids[] = { "org.example.h", "org.example.i" };

    for (size_t k = 0; k < sizeof(ids) / sizeof(ids[0]); k++)
    {
        qualcost_cell_t c;
        qualcost_memory_t m;

        CHECK(qualcost_cell(g_db, ids[k], 48000, 128, &c) == QUALCOST_CELL_FOUND, "%s has the cell", ids[k]);
        CHECK(c.median_ns == 2000 && c.latency_frames == 10, "%s: 2000 ns of one record, 10 frames of the other: %g %g",
              ids[k], c.median_ns, c.latency_frames);
        CHECK(qualcost_memory(g_db, ids[k], 48000, 128, &m) == 0, "%s has memory", ids[k]);
        CHECK(m.first_kb == 100 && m.per_instance_kb == 9,
              "%s: 100 KB first of one record, 9 KB per instance of the other: %g %g", ids[k], m.first_kb,
              m.per_instance_kb);
    }
}

static void the_memory_is_the_first_instance_and_each_one_more(void)
{
    qualcost_memory_t m;

    CHECK(qualcost_memory(g_db, "org.example.e", 48000, 128, &m) == 0, "e has memory");
    CHECK(m.first_kb == 100 && m.per_instance_kb == 10, "firstInstanceKb and perInstanceKb: %g %g", m.first_kb,
          m.per_instance_kb);
}

static void no_memory_figure_is_unknown_and_never_zero(void)
{
    qualcost_memory_t m;

    CHECK(qualcost_memory(g_db, "org.example.a", 48000, 128, &m) == -1, "a holds no memory");
    CHECK(qualcost_memory(g_db, "org.example.e", 44100, 128, &m) == -1, "no such rate");
    CHECK(qualcost_memory(g_db, "org.example.nobody", 48000, 128, &m) == -1, "no such plugin");
}

/* LV2 URIs reach the daemon percent-encoded as often as not; the store holds the URI as plugin-qualify wrote it */
static void a_percent_encoded_iri_finds_the_record_of_its_decoded_spelling(void)
{
    CHECK(fabs(qualcost_read(g_db, "urn:a%20b", 48000, 128) - 0.24) < 1e-12, "encoded id, decoded record");
    CHECK(fabs(qualcost_read(g_db, "urn:a b", 48000, 128) - 0.24) < 1e-12, "the decoded spelling itself");
    CHECK(fabs(qualcost_read(g_db, "urn:a%20c", 48000, 128) - 0.24) < 1e-12, "a record that holds the encoded spelling");
    CHECK(qualcost_read(g_db, "urn:a%2", 48000, 128) == -1.0, "a stray percent is no escape");
}

/* the old directory of record files is read by nothing: a record file there, beside the store, names a plugin the
 * store does not, and that plugin has no figure */
static void a_record_file_of_the_old_qualification_dir_is_not_read(void)
{
    char path[512];
    qualcost_cell_t c;
    FILE *f;

    snprintf(path, sizeof(path), "%s/org.example.old@1.0-aaaaaaaaaaaa.default.qualification.json", g_dir);
    f = fopen(path, "w");
    CHECK(f != NULL, "the record file is written");
    fputs("{\"schema\":\"plugin-qualify.qualification-record/1\",\"plugin\":{\"format\":\"clap\",\"id\":\"org.example.old\"},"
          "\"measurements\":{\"grid\":[{\"rate\":48000,\"quantum\":128,\"outcome\":\"probe.ok\",\"latency\":"
          "{\"measuredFrames\":9},\"cost\":{\"median\":1,\"percentile\":{\"p\":95,\"value\":5000},\"blocks\":1,"
          "\"warmupBlocks\":0}}]}}", f);
    fclose(f);
    CHECK(qualcost_read(g_db, "org.example.old", 48000, 128) == -1.0, "the file's figure is read");
    CHECK(qualcost_cell(g_db, "org.example.old", 48000, 128, &c) == QUALCOST_CELL_NO_RECORD, "the file's cell is read");
}

#ifdef QUALCOST_SOURCE
/* how many times src/qualcost.c holds `needle` */
static int source_count(const char *needle)
{
    char text[1 << 16];
    FILE *f = fopen(QUALCOST_SOURCE, "r");
    const char *at;
    size_t n;
    int count = 0;

    if (!f)
        exit(2);
    n = fread(text, 1, sizeof(text) - 1, f);
    fclose(f);
    text[n] = '\0';
    for (at = strstr(text, needle); at; at = strstr(at + 1, needle))
        count++;
    return count;
}

static int source_holds(const char *needle)
{
    return source_count(needle) > 0;
}

/* no dual read, no fallback (the qualification store spec, section 10): the reader names no directory of records, reads
 * no variable, and takes the one place pqdb_open gives it, never the test entry pqdb_open_at */
static void the_reader_names_no_record_directory_variable_or_test_entry(void)
{
    static const char *const banned[] = { "qualification.json", "qualification_dir", "OMX_QUALIFICATION_DIR", "opendir",
                                          "readdir", "getenv", "pqdb_open_at", "fopen", "memset", "pqdb_query q;", NULL };
    int k;

    for (k = 0; banned[k]; k++)
        CHECK(!source_holds(banned[k]), "src/qualcost.c names '%s'", banned[k]);
    CHECK(source_holds("pqdb_open("), "src/qualcost.c does not open the store through pqdb_open");
    /* a zeroed pqdb_query asks for rate 0 and quantum 0 and matches nothing: every query starts from PQDB_QUERY_ANY */
    CHECK(source_holds("pqdb_query q = PQDB_QUERY_ANY") && source_count("pqdb_query q") == source_count("pqdb_query q = PQDB_QUERY_ANY"),
          "src/qualcost.c does not start every query from PQDB_QUERY_ANY (%d queries, %d from it)", source_count("pqdb_query q"),
          source_count("pqdb_query q = PQDB_QUERY_ANY"));
}
#endif

/* plugin-hostd takes the system scope run as root and the user's otherwise (the rule its qualification_dir had) */
static void the_scope_is_the_system_s_as_root_and_the_user_s_otherwise(void)
{
    CHECK(qualcost_scope() == (geteuid() == 0 ? PQDB_SCOPE_SYSTEM : PQDB_SCOPE_USER), "euid %d", (int)geteuid());
}

static int open_nowhere(pqdb **db, pqdb_error *err)
{
    return open_fixture("nowhere", db, err);
}

/* the header's rule (pqdb_base_absent; the reader from v2026112001 on): a base file that does not exist is an empty base layer, not a refusal, so the
 * daemon opens it and reads every plugin as one with no figure (unqualified) */
static void an_absent_store_opens_empty_and_names_no_plugin(void)
{
    pqdb *db;

    qualcost_use_opener(open_nowhere);
    db = qualcost_open();
    qualcost_use_opener(NULL);
    CHECK(db != NULL, "an absent store opens");
    if (!db)
        return;
    CHECK(qualcost_read(db, "org.example.a", 48000, 128) == -1.0, "a plugin the fixture stores has no figure there");
    qualcost_close(db);
}

static int g_opens;

static int open_kept(pqdb **db, pqdb_error *err)
{
    g_opens++;
    return open_fixture("kept", db, err);
}

/* the fixture `from` renamed over the store "kept", as an update of the store's package puts its new file in place */
static void put_kept(const char *from)
{
    char old[512], new[512];

    snprintf(old, sizeof(old), "%s/%s.sqlite", g_dir, from);
    snprintf(new, sizeof(new), "%s/kept.sqlite", g_dir);
    if (rename(old, new) != 0)
        exit(2);
}

/* an open checks every word the store holds, so the reads of the daemon share one handle: the store is opened again when
 * its file is another one, and not before (#112) */
static void the_store_kept_is_opened_again_only_when_its_file_changed(void)
{
    double first, again, after;
    int read_twice, replaced, kept, finished;

    fixture("kept-1", "a,org.example.a,48000,128,1000,5000,-,-,-,-");
    fixture("kept-2", "a,org.example.a,48000,128,1000,10000,-,-,-,-");
    put_kept("kept-1");
    g_opens = 0;
    qualcost_use_opener(open_kept);
    first = qualcost_read(qualcost_store(), "org.example.a", 48000, 128);
    again = qualcost_read(qualcost_store(), "org.example.a", 48000, 128);
    read_twice = g_opens;
    put_kept("kept-2");
    after = qualcost_read(qualcost_store(), "org.example.a", 48000, 128);
    replaced = g_opens;
    qualcost_store();
    kept = g_opens;
    qualcost_finish();
    qualcost_store();
    finished = g_opens;
    qualcost_finish();
    qualcost_use_opener(NULL);
    CHECK(fabs(first - 0.24) < 1e-9 && fabs(again - 0.24) < 1e-9, "the figure is %g, then %g", first, again);
    CHECK(read_twice == 1, "two reads of one store opened it %d times", read_twice);
    CHECK(fabs(after - 0.48) < 1e-9, "the replaced store's figure is %g", after);
    CHECK(replaced == 2, "a replaced store is opened once more: %d opens", replaced);
    CHECK(kept == 2, "and kept: %d opens", kept);
    CHECK(finished == 3, "a finished store is opened by the next read: %d opens", finished);
}

static int open_refused_then_kept(pqdb **db, pqdb_error *err)
{
    g_opens++;
    return open_fixture(g_opens == 1 ? "version0" : "kept", db, err);
}

/* a store that cannot be opened is no figure now, and is not given up: the next read tries it again */
static void a_store_that_failed_to_open_is_tried_again_at_the_next_read(void)
{
    double after;
    int none;

    fixture("kept-1", "a,org.example.a,48000,128,1000,5000,-,-,-,-");
    put_kept("kept-1");
    g_opens = 0;
    qualcost_use_opener(open_refused_then_kept);
    none = qualcost_store() == NULL;
    after = qualcost_read(qualcost_store(), "org.example.a", 48000, 128);
    qualcost_finish();
    qualcost_use_opener(NULL);
    CHECK(none, "a file that is no store gives no store");
    CHECK(fabs(after - 0.24) < 1e-9 && g_opens == 2, "the next read opens it: %g after %d opens", after, g_opens);
}

/* whoever holds what a store said compares two numbers: another one after each open and each close, the same while one
 * store is kept, and while none can be opened */
static void the_generation_is_another_one_for_each_store_opened_and_each_closed(void)
{
    unsigned long start = qualcost_generation(), opened, kept, replaced, broken, none, finished;
    int refused;

    fixture("kept-1", "a,org.example.a,48000,128,1000,5000,-,-,-,-");
    fixture("kept-2", "a,org.example.a,48000,128,1000,10000,-,-,-,-");
    fixture("kept-0", "--user-version 0 a,org.example.a,48000,128,1000,5000,-,-,-,-");
    fixture("kept-1b", "a,org.example.a,48000,128,1000,5000,-,-,-,-");
    put_kept("kept-1");
    qualcost_use_opener(open_kept);
    qualcost_store();
    opened = qualcost_generation();
    qualcost_store();
    kept = qualcost_generation();
    put_kept("kept-2");
    qualcost_store();
    replaced = qualcost_generation();
    put_kept("kept-0");
    refused = qualcost_store() == NULL;
    broken = qualcost_generation();
    qualcost_store();
    qualcost_finish();
    none = qualcost_generation();
    put_kept("kept-1b");
    qualcost_store();
    qualcost_finish();
    finished = qualcost_generation();
    qualcost_use_opener(NULL);
    CHECK(opened != start && kept == opened, "opened: %lu, then %lu, kept: %lu", start, opened, kept);
    CHECK(replaced != opened, "replaced: %lu, then %lu", opened, replaced);
    CHECK(refused && broken != replaced && none == broken, "a store that no longer opens: %lu, then %lu, still none: %lu", replaced,
          broken, none);
    CHECK(finished > none + 1, "opened and closed: %lu, then %lu", none, finished);
}

/* the figure of org.example.<name> at 48000/quantum from the store kept, and how many queries it took */
static double read_kept(const char *name, int quantum, int *asked)
{
    char id[64];
    double c;

    snprintf(id, sizeof(id), "org.example.%s", name);
    g_asked = 0;
    c = qualcost_read(qualcost_store(), id, 48000, quantum);
    *asked = g_asked;
    return c;
}

/* every add asks the figure of each plugin of its rack again: the store kept is asked once for each, for no figure too,
 * and again when it is another store; a refused query is no answer, and a store that is not the one kept is asked every
 * time */
static void a_figure_of_the_store_kept_is_asked_of_it_once(void)
{
    double a, again, other, none, later, after, refused, then;
    int first, second, third, absent, twice, replaced, down, up, loose;

    fixture("kept-1", "a,org.example.a,48000,128,1000,5000,-,-,-,- a,org.example.a,48000,64,1000,20000,-,-,-,-");
    fixture("kept-2", "a,org.example.a,48000,128,1000,10000,-,-,-,-");
    put_kept("kept-1");
    qualcost_use_opener(open_kept);
    a = read_kept("a", 128, &first);
    again = read_kept("a", 128, &second);
    other = read_kept("a", 64, &third);
    none = read_kept("nobody", 128, &absent);
    later = read_kept("nobody", 128, &twice);
    put_kept("kept-2");
    after = read_kept("a", 128, &replaced);
    fixture("kept-1", "a,org.example.a,48000,128,1000,5000,-,-,-,-");
    put_kept("kept-1");
    g_refuse_each = 1;
    refused = read_kept("a", 128, &down);
    then = read_kept("a", 128, &up);
    qualcost_finish();
    qualcost_use_opener(NULL);
    g_asked = 0;
    qualcost_read(g_db, "org.example.a", 48000, 128);
    qualcost_read(g_db, "org.example.a", 48000, 128);
    loose = g_asked;
    CHECK(fabs(a - 0.24) < 1e-9 && first == 1, "the figure is %g after %d queries", a, first);
    CHECK(fabs(again - 0.24) < 1e-9 && second == 0, "asked again it is %g after %d queries", again, second);
    CHECK(fabs(other - 0.96) < 1e-9 && third == 1, "another quantum's is %g after %d queries", other, third);
    CHECK(none == -1.0 && absent == 1 && later == -1.0 && twice == 0, "no figure: %g after %d queries, then %g after %d", none,
          absent, later, twice);
    CHECK(fabs(after - 0.48) < 1e-9 && replaced == 1, "the replaced store's is %g after %d queries", after, replaced);
    CHECK(refused == -1.0 && down == 1 && fabs(then - 0.24) < 1e-9 && up == 1,
          "a refused query is %g after %d, and the next is asked: %g after %d", refused, down, then, up);
    CHECK(loose == 2, "a store that is not the one kept was asked %d times of 2", loose);
}

/* both figures of a plugin are kept: neither is given for the other, whichever was asked first, and each is asked once */
static void the_median_and_the_p95_of_the_store_kept_are_two_answers(void)
{
    double p95, median, again;
    int first, second, third;

    fixture("kept-3", "a,org.example.a,48000,128,1000,5000,-,-,-,-");
    put_kept("kept-3");
    qualcost_use_opener(open_kept);
    p95 = read_kept("a", 128, &first);
    g_asked = 0;
    median = qualcost_median(qualcost_store(), "org.example.a", 48000, 128);
    second = g_asked;
    g_asked = 0;
    again = qualcost_median(qualcost_store(), "org.example.a", 48000, 128);
    third = g_asked;
    qualcost_finish();
    qualcost_use_opener(NULL);
    CHECK(fabs(p95 - 0.24) < 1e-12 && fabs(median - 0.048) < 1e-12 && again == median, "%g, %g, then %g", p95, median, again);
    CHECK(first == 1 && second == 1 && third == 0, "asked %d, %d and %d times", first, second, third);
}

/* the store "kept" with one record of org.example.pin: its file x.clap at 64 times d, suitable, and this word by the history
 * of the class a/2/1000 */
static void put_pins(const char *adjusted)
{
    char cmd[2048];

    snprintf(cmd, sizeof(cmd),
             "python3 -c \"import os, sys; sys.path.insert(0, os.path.dirname('%s')); import qual_fixture as q; "
             "q.build_pins('%s/pins.sqlite', [{'format': 'clap', 'uri': 'org.example.pin', 'files': [('x.clap', 'd' * 64)], "
             "'layout': ('clap-params/1', 'e' * 64), 'rating': 'suitable', "
             "'history': [('a/2/1000', [('omx-clap-host', 1, '%s')])]}])\"",
             QUAL_FIXTURE, g_dir, adjusted);
    if (system(cmd) != 0)
        exit(2);
    put_kept("pins");
}

/* the verdict of the files x.clap at 64 times the digit, from the store kept; "none" for no pin */
static const char *pin_kept(char digit, qualcost_pin_t *pin, int *asked)
{
    char *path[] = { "x.clap" }, digest[1][65];

    memset(digest[0], digit, 64);
    digest[0][64] = '\0';
    g_asked = 0;
    if (qualcost_pin(qualcost_store(), "clap", "org.example.pin", "x.clap", 1, path, (const char (*)[65])digest, pin) <= 0)
        snprintf(pin->verdict, sizeof(pin->verdict), "none");
    *asked = g_asked;
    return pin->verdict;
}

/* an add asks for its plugin's pin twice, and the next add of the plugin again: the store kept is asked once for the same
 * files, for no pin too; again for other files, another history class, another store, and after a refusal */
static void a_pin_of_the_store_kept_is_asked_of_it_once(void)
{
    qualcost_pin_t p[8];
    const char *v[8];
    int asked[8];

    put_pins("isolated");
    qualcost_use_opener(open_kept);
    qualcost_use_history_class("b/2/1000");
    g_refuse_pin = 1;
    v[0] = pin_kept('d', &p[0], &asked[0]);
    v[1] = pin_kept('d', &p[1], &asked[1]);
    v[2] = pin_kept('d', &p[2], &asked[2]);
    v[3] = pin_kept('0', &p[3], &asked[3]);
    v[4] = pin_kept('0', &p[4], &asked[4]);
    qualcost_use_history_class("a/2/1000");
    v[5] = pin_kept('d', &p[5], &asked[5]);
    put_pins("refused");
    v[6] = pin_kept('d', &p[6], &asked[6]);
    qualcost_finish();
    qualcost_use_history_class(NULL);
    qualcost_use_opener(NULL);
    CHECK(!strcmp(v[0], "none") && asked[0] == 1, "a refused question is no pin: %s after %d queries", v[0], asked[0]);
    CHECK(!strcmp(v[1], "in-process") && asked[1] == 1, "and is asked again: %s after %d queries", v[1], asked[1]);
    CHECK(!strcmp(v[2], "in-process") && asked[2] == 0 && !strcmp(p[2].layout, p[1].layout),
          "the same files: %s after %d queries, %s", v[2], asked[2], p[2].layout);
    CHECK(!strcmp(v[3], "none") && asked[3] == 1, "other files: %s after %d queries", v[3], asked[3]);
    CHECK(!strcmp(v[4], "none") && asked[4] == 0, "and asked again: %s after %d queries", v[4], asked[4]);
    CHECK(!strcmp(v[5], "isolated") && asked[5] == 1, "another history class: %s after %d queries", v[5], asked[5]);
    CHECK(!strcmp(v[6], "refused") && asked[6] == 1, "another store: %s after %d queries", v[6], asked[6]);
}

/* the record of another build answers only when it says when it was measured, and a refused question about the files
 * installed is not "no record", so nobody goes on to another build's */
static void a_record_with_no_date_is_no_older_record_and_a_refused_question_is_not_no_record(void)
{
    char *path[] = { "x.clap" }, digest[1][65] = { "0" };
    qualcost_pin_t pin;
    int dateless, refused, none;

    memset(&pin, 0, sizeof(pin));
    put_pins("in-process");
    qualcost_use_opener(open_kept);
    qualcost_use_platform_class("x86-64");
    dateless = qualcost_older_pin(qualcost_store(), "clap", "org.example.pin", NULL, &pin);
    g_refuse_each = 1;
    refused = qualcost_pin(qualcost_store(), "clap", "org.example.pin", "x.clap", 1, path, (const char (*)[65])digest, &pin);
    none = qualcost_pin(qualcost_store(), "clap", "org.example.pin", "x.clap", 1, path, (const char (*)[65])digest, &pin);
    qualcost_finish();
    qualcost_use_platform_class(NULL);
    qualcost_use_opener(NULL);
    CHECK(dateless == 0, "a record with no date gave a pin: %s", pin.verdict);
    CHECK(refused == -1 && none == 0, "refused %d, then no record %d", refused, none);
}

/* the store "kept" with these records of org.example.pin, x.clap at 64 times d, each of a host class of its own: own is
 * isolated for real-time faults only, crashed is such a one that the history of the class a/2/1000 marks isolated, alone is
 * isolated by that history only */
static void put_records(const char *words)
{
    char cmd[2560];

    snprintf(cmd, sizeof(cmd),
             "python3 -c \"import os, sys; sys.path.insert(0, os.path.dirname('%s')); import qual_fixture as q; "
             "l = lambda c: ('clap-params/1', c * 64); u = lambda w: [('unsuitable', w)]; "
             "h = {'history': [('a/2/1000', [('omx-clap-host', 1, 'isolated')])]}; "
             "k = {'own': q.own_chain_verdict(), 'crashed': dict(q.own_chain_verdict(), **h), "
             "'alone': dict(h, rating='suitable'), 'in-process': {'rating': 'suitable'}, 'refused': {'rating': 'unsuitable'}, "
             "'faulty': {'rating': 'unsuitable', 'steps': [('isolated', 'isolated')]}, "
             "'untried': {'rating': 'unsuitable', 'steps': [('isolated', 'not-run')]}, "
             "'guessed': {'rating': 'unsuitable', 'measured': 0, 'steps': [('isolated', 'isolated')]}, "
             "'cleared': {'rating': 'unknown', 'steps': [('isolated', 'isolated')]}, "
             "'crash-a': {'rating': 'unsuitable', 'reasons': u('probe.crashed'), 'layout': l('a')}, "
             "'signal-f': {'rating': 'unsuitable', 'reasons': u('omx-clap-host.signal-SIGABRT'), 'layout': l('f')}, "
             "'well-f': {'rating': 'suitable', 'layout': l('f')}}; "
             "q.build_pins('%s/pins.sqlite', [dict({'layout': l('e')}, **k[w], format='clap', uri='org.example.pin', "
             "files=[('x.clap', 'd' * 64)], host_class='class-%%d' %% n) for n, w in enumerate('%s'.split())])\"",
             QUAL_FIXTURE, g_dir, words);
    if (system(cmd) != 0)
        exit(2);
    put_kept("pins");
}

/* the pin of a store with these records, read under this history class (NULL: any), as "<verdict> <own_chain>" */
static const char *pin_of_records(const char *words, const char *klass)
{
    static char said[8][40];
    static int at;
    qualcost_pin_t pin;
    int asked;

    memset(&pin, 0, sizeof(pin));
    put_records(words);
    qualcost_use_opener(open_kept);
    qualcost_use_history_class(klass);
    pin_kept('d', &pin, &asked);
    qualcost_finish();
    qualcost_use_history_class(NULL);
    qualcost_use_opener(NULL);
    at = (at + 1) % 8;
    snprintf(said[at], sizeof(said[at]), "%s %d", pin.verdict, pin.own_chain);
    return said[at];
}

/* of two records of the same files that ask for the same, the pin holds the reason and the layout of one of them, the same
 * one in whichever order the store gives them */
static void a_pin_has_the_reason_and_the_layout_of_one_record_whichever_is_read_first(void)
{
    static const struct { const char *words[2], *reason, *layout; } pairs[] = {
        { { "crash-a signal-f", "signal-f crash-a" }, "probe.crashed", "clap-params/1:aaaa" },
        { { "in-process well-f", "well-f in-process" }, "", "clap-params/1:ffff" },
    };
    size_t k;
    int turn, asked;

    for (k = 0; k < 2 * sizeof(pairs) / sizeof(pairs[0]); k++)
    {
        qualcost_pin_t pin;

        memset(&pin, 0, sizeof(pin));
        turn = (int)(k % 2);
        put_records(pairs[k / 2].words[turn]);
        qualcost_use_opener(open_kept);
        pin_kept('d', &pin, &asked);
        qualcost_finish();
        qualcost_use_opener(NULL);
        CHECK(strstr(pin.reason, pairs[k / 2].reason) && !strncmp(pin.layout, pairs[k / 2].layout, 18), "%s: %s, %s",
              pairs[k / 2].words[turn], pin.reason, pin.layout);
    }
}

/* the pin of a plugin whose isolated verdict is for real-time faults only says so, and the pin of no other does: not one the
 * history isolates, in the class that history was kept in */
static void a_pin_says_that_its_isolated_verdict_is_for_real_time_faults_only(void)
{
    const char *own = pin_of_records("own", NULL), *alone = pin_of_records("alone", NULL);
    const char *here = pin_of_records("crashed", "a/2/1000"), *elsewhere = pin_of_records("crashed", "b/2/1000");
    const char *shares = pin_of_records("in-process", NULL), *refused = pin_of_records("refused", NULL);

    CHECK(!strcmp(own, "isolated 1"), "real-time faults only: %s", own);
    CHECK(!strcmp(alone, "isolated 0"), "isolated by its history: %s", alone);
    CHECK(!strcmp(here, "isolated 0"), "real-time faults, and a history in this class: %s", here);
    CHECK(!strcmp(elsewhere, "isolated 1"), "real-time faults, and a history in another class: %s", elsewhere);
    CHECK(!strcmp(shares, "in-process 0") && !strcmp(refused, "refused 0"), "the other words: %s, %s", shares, refused);
}

/* a plugin rated unsuitable (a crash, a cost over budget) is refused whatever its run alone gave, and says why; a rating
 * that was not measured, or is another one, leaves the word to the run alone */
static void an_unsuitable_rating_stands_over_a_run_alone_that_went_well(void)
{
    CHECK(!strcmp(pin_of_records("faulty", NULL), "refused 0"), "ran well alone");
    CHECK(!strcmp(pin_of_records("untried", NULL), "refused 0"), "its run alone could not run");
    CHECK(!strcmp(pin_of_records("guessed", NULL), "isolated 0"), "not measured");
    CHECK(!strcmp(pin_of_records("cleared", NULL), "isolated 0"), "not known");
}

/* a pin that refuses while the verdict that says why cannot be read: it may be a crash, so it counts as one, in words that
 * say it was not read; it is no answer to keep, and the next add reads the cause */
static void a_refusal_whose_verdict_cannot_be_read_counts_as_a_crash_and_says_so(void)
{
    qualcost_pin_t p[2];
    const char *v[2];
    int asked[2];

    put_pins("refused");
    qualcost_use_opener(open_kept);
    qualcost_use_history_class("a/2/1000");
    g_refuse_verdict = 1;
    v[0] = pin_kept('d', &p[0], &asked[0]);
    v[1] = pin_kept('d', &p[1], &asked[1]);
    qualcost_finish();
    qualcost_use_history_class(NULL);
    qualcost_use_opener(NULL);
    CHECK(!strcmp(v[0], "refused") && p[0].crashed &&
          !strcmp(p[0].reason, "why its record in the qualification store refuses it could not be read"),
          "not read: %s, crashed %d, %s", v[0], p[0].crashed, p[0].reason);
    CHECK(!strcmp(v[1], "refused") && p[1].crashed && !strcmp(p[1].reason, "rated suitable, refused by its history here"),
          "read: %s, crashed %d, %s", v[1], p[1].crashed, p[1].reason);
}

/* several records of the same files: the one that asks for most stands, in any order, and an isolated verdict for more than
 * real-time faults asks for more than one for those alone */
static void the_record_that_asks_for_most_says_whether_a_plugin_shares_its_own_chain(void)
{
    static const char *const want[][2] = { { "own alone", "isolated 0" }, { "alone own", "isolated 0" },
                                           { "own in-process", "isolated 1" }, { "in-process own", "isolated 1" },
                                           { "own refused", "refused 0" }, { "refused own", "refused 0" } };
    size_t n;

    for (n = 0; n < sizeof(want) / sizeof(want[0]); n++)
    {
        const char *got = pin_of_records(want[n][0], "a/2/1000");

        CHECK(!strcmp(got, want[n][1]), "the records %s give %s, not %s", want[n][0], got, want[n][1]);
    }
}

/* a question the reader refuses leaves the plugin alone, and is no answer to keep: the next add asks it again, and that
 * answer is kept whole */
static void a_refused_question_about_real_time_faults_leaves_the_plugin_alone_until_it_is_asked_again(void)
{
    qualcost_pin_t p[3];
    const char *v[3];
    int asked[3], n;

    memset(p, 0, sizeof(p));
    put_records("own");
    qualcost_use_opener(open_kept);
    g_refuse_own = 1;
    for (n = 0; n < 3; n++)
        v[n] = pin_kept('d', &p[n], &asked[n]);
    qualcost_finish();
    qualcost_use_opener(NULL);
    CHECK(!strcmp(v[0], "isolated") && !p[0].own_chain && asked[0] == 1, "refused: %s %d after %d queries", v[0], p[0].own_chain,
          asked[0]);
    CHECK(!strcmp(v[1], "isolated") && p[1].own_chain == 1 && asked[1] == 1, "asked again: %s %d after %d queries", v[1],
          p[1].own_chain, asked[1]);
    CHECK(!strcmp(v[2], "isolated") && p[2].own_chain == 1 && asked[2] == 0, "kept: %s %d after %d queries", v[2],
          p[2].own_chain, asked[2]);
}

/* a reader older than the question is no refused reader: its store still gives the pins, and an isolated one runs alone.
 * The reader is loaded once in a process, so another run of this program reads it with that function missing */
static void a_reader_older_than_the_question_leaves_an_isolated_plugin_alone(void)
{
    char self[256], cmd[400];
    ssize_t n;

    if (getenv(OLDER_READER_ENV))
    {
        const char *own = pin_of_records("own", NULL), *shares = pin_of_records("in-process", NULL);

        CHECK(!strcmp(own, "isolated 0") && !strcmp(shares, "in-process 0"), "an older reader: %s, %s", own, shares);
        return;
    }
    n = readlink("/proc/self/exe", self, sizeof(self) - 1);
    CHECK(n > 0, "this program has no name");
    self[n] = '\0';
    snprintf(cmd, sizeof(cmd), OLDER_READER_ENV "=1 %s %s >&2", self, __func__);
    CHECK(system(cmd) == 0, "the run with an older reader is red");
}

static void a_store_of_another_schema_version_is_refused_as_schema_other(void)
{
    refused_as("version-other", "qualification-db.schema-other");
}

static void a_file_that_is_no_store_is_refused_as_not_a_store(void)
{
    refused_as("version0", "qualification-db.not-a-store");
}

static void a_word_no_domain_item_holds_is_refused_as_word_unknown(void)
{
    refused_as("badword", "qualification-db.word-unknown");
}

/* own_chain: a test of what the reader says with its optional function, which judges nothing over a reader without it */
static const struct { const char *name; void (*fn)(void); int own_chain; } g_tests[] = {
#define T(f) { #f, f, 0 }
#define T_OWN(f) { #f, f, 1 }
    T(the_figure_is_the_p95_at_the_rate_and_quantum_as_a_fraction_of_a_core),
    T(a_rate_or_quantum_the_store_lacks_is_unknown),
    T(the_larger_of_two_records_of_one_plugin_stands),
    T(a_plugin_the_store_does_not_name_has_no_figure),
    T(the_cell_is_the_median_and_the_measured_latency),
    T(a_cell_without_a_measured_latency_takes_the_declared_one),
    T(a_point_without_a_latency_or_at_another_rate_is_no_cell),
    T(the_median_of_a_point_with_no_latency_is_read),
    T(a_plugin_no_record_names_has_no_record),
    T(the_larger_of_each_figure_of_two_records_stands),
    T(the_memory_is_the_first_instance_and_each_one_more),
    T(no_memory_figure_is_unknown_and_never_zero),
    T(a_percent_encoded_iri_finds_the_record_of_its_decoded_spelling),
    T(a_record_file_of_the_old_qualification_dir_is_not_read),
#ifdef QUALCOST_SOURCE
    T(the_reader_names_no_record_directory_variable_or_test_entry),
#endif
    T(the_scope_is_the_system_s_as_root_and_the_user_s_otherwise),
    T(an_absent_store_opens_empty_and_names_no_plugin),
    T(the_store_kept_is_opened_again_only_when_its_file_changed),
    T(a_store_that_failed_to_open_is_tried_again_at_the_next_read),
    T(the_generation_is_another_one_for_each_store_opened_and_each_closed),
    T(a_figure_of_the_store_kept_is_asked_of_it_once),
    T(the_median_and_the_p95_of_the_store_kept_are_two_answers),
    T(a_pin_of_the_store_kept_is_asked_of_it_once),
    T(a_record_with_no_date_is_no_older_record_and_a_refused_question_is_not_no_record),
    T(a_pin_has_the_reason_and_the_layout_of_one_record_whichever_is_read_first),
    T_OWN(a_pin_says_that_its_isolated_verdict_is_for_real_time_faults_only),
    T(an_unsuitable_rating_stands_over_a_run_alone_that_went_well),
    T(a_refusal_whose_verdict_cannot_be_read_counts_as_a_crash_and_says_so),
    T_OWN(the_record_that_asks_for_most_says_whether_a_plugin_shares_its_own_chain),
    T_OWN(a_refused_question_about_real_time_faults_leaves_the_plugin_alone_until_it_is_asked_again),
    T(a_reader_older_than_the_question_leaves_an_isolated_plugin_alone),
    T(a_store_of_another_schema_version_is_refused_as_schema_other),
    T(a_file_that_is_no_store_is_refused_as_not_a_store),
    T(a_word_no_domain_item_holds_is_refused_as_word_unknown),
#undef T
#undef T_OWN
};

int main(int argc, char **argv)
{
    size_t n, ran = 0, skipped = 0;
    int bad = 0;
    char cmd[300];
    pqdb_error err;
    char dir[] = "/tmp/qualcost-test.XXXXXX";

    if (!mkdtemp(dir))
        return 2;
    snprintf(g_dir, sizeof(g_dir), "%s", dir);
    /* cells: sha256 (a hex digit, 64 times), uri, rate, quantum, median, p95, declared, measured, firstKb, perKb */
    fixture("good",
            "a,org.example.a,48000,128,1000,5000,-,-,-,- a,org.example.a,96000,64,1,1,-,-,-,- "
            "b,org.example.b,48000,128,1,2000,-,-,-,- c,org.example.b,48000,128,1,10000,-,-,-,- "
            "e,org.example.e,48000,128,3000,6000,64,70,100,10 "
            "f,org.example.f,48000,128,1000,2000,32,-,-,- "
            "9,org.example.g,48000,128,1000,2000,-,-,-,- "
            "d,org.example.h,48000,128,1000,2000,0,10,100,5 f,org.example.h,48000,128,2000,3000,0,5,80,9 "
            "d,org.example.i,48000,128,2000,3000,0,5,80,9 f,org.example.i,48000,128,1000,2000,0,10,100,5 "
            "a,'urn:a b',48000,128,1000,5000,-,-,-,- "
            "b,urn:a%20c,48000,128,1000,5000,-,-,-,-");
    /* another version than the one the library reads: its header's PQDB_SCHEMA_VERSION plus one, never a number kept here */
    {
        char args[256];

        snprintf(args, sizeof(args), "--user-version %d a,org.example.a,48000,128,1000,5000,-,-,-,-", PQDB_SCHEMA_VERSION + 1);
        fixture("version-other", args);
    }
    fixture("version0", "--user-version 0 a,org.example.a,48000,128,1000,5000,-,-,-,-");
    fixture("badword", "--bad-word a,org.example.a,48000,128,1000,5000,-,-,-,-");
    {
        char path[512];

        snprintf(path, sizeof(path), "%s/good.sqlite", g_dir);
        if (pqdb_open_at(path, NULL, TEST_CONTRACT_TREE, &g_db, &err) != 0)
        {
            fprintf(stderr, "the good fixture does not open: %s\n", err.message);
            return 2;
        }
    }
#ifndef QUALCOST_SOURCE
    if (argc <= 1)
        printf("not run here: the_reader_names_no_record_directory_variable_or_test_entry, a fact of src/qualcost.c's source "
               "(plugin-hostd's own make test-planner runs it)\n");
#endif
    for (n = 0; n < sizeof(g_tests) / sizeof(g_tests[0]); n++)
    {
        if (argc > 1 && strcmp(argv[1], g_tests[n].name))
            continue;
        if (g_tests[n].own_chain && !reader_says_own_chain())
        {
            printf("SKIP %s: the reader of these tests has no pqdb_own_chain_of\n", g_tests[n].name);
            skipped++;
            continue;
        }
        g_failed = 0;
        g_tests[n].fn();
        ran++;
        if (g_failed)
            bad++;
        else
            printf("ok   %s\n", g_tests[n].name);
    }
    pqdb_close(g_db);
    snprintf(cmd, sizeof(cmd), "rm -rf %s", g_dir);
    if (system(cmd) != 0)
        bad++;
    if (!ran && !skipped)
        return 2;
    printf("qualcost tests %s (%zu run, %zu skipped, %d failed)\n", bad ? "FAILED" : "ok", ran, skipped, bad);
    return bad ? 1 : 0;
}
