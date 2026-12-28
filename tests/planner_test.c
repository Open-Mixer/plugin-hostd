/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * The grouping planner (src/planner.c) on its own, against plans worked out by hand: one test for each reason it gives,
 * the order the rules decide in, the median a member of unknown cost counts as, the text of a plan, and that the same
 * members give the same bytes. tests/sabotage.py breaks one rule at a time and names the test that must go red.
 *
 * Usage: planner-test [<test name>]   one test, or all of them; "ok   <name>" for each that passes, exit 1 if one fails
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <plugin-hostd/vocabulary.h>
#include <plugin-hostd-protocol/surface.h>

#include "planner.h"

static int g_failed;

#include <math.h>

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

#define MEMBERS(a) ((int)(sizeof(a) / sizeof((a)[0])))

/* a member of the CLAP program's chain class with a pin that lets it share and a small cost */
static planner_member_t member(int id)
{
    planner_member_t m = { id, "omx-clap-host", PLANNER_PIN_IN_PROCESS, 1, 0.01, PLANNER_COST_UNKNOWN, 0, NULL, 0 };

    return m;
}

/* a member with both figures of its block: its median and its 95th percentile (cost), fractions of one core */
static planner_member_t figured(int id, double median, double cost)
{
    planner_member_t m = member(id);

    m.median = median;
    m.cost = cost;
    return m;
}

static planner_member_t unknown(int id)
{
    planner_member_t m = member(id);

    m.cost = PLANNER_COST_UNKNOWN;
    return m;
}

static planner_member_t costed(int id, double cost)
{
    planner_member_t m = member(id);

    m.cost = cost;
    return m;
}

/* require_pins, first-use pins, no deadline, the history there */
static planner_settings_t settings(void)
{
    planner_settings_t s = { 1, 1, 0, 0 };

    return s;
}

static char *segments(const planner_member_t *m, const planner_plan_t *p)
{
    static char text[256];

    planner_format_segments(m, p, text, sizeof(text));
    return text;
}

static char *reasons(const planner_member_t *m, const planner_plan_t *p)
{
    static char text[512];

    planner_format_reasons(m, p, 0, text, sizeof(text));
    return text;
}

static int plan(const planner_settings_t *s, const planner_member_t *m, int n, planner_plan_t *p)
{
    memset(p, 0xaa, sizeof(*p));
    return planner_plan(s, m, n, p);
}

/* ---------------------------------------------------------------- the words are the declaration's */

static void the_reasons_are_the_words_of_the_declaration(void)
{
    static const char *const want[] = {
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_REFUSED, OMX_PLUGIN_HOSTD_GROUPING_REASONS_NO_PIN,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_NO_VERDICT, OMX_PLUGIN_HOSTD_GROUPING_REASONS_VERDICT_ISOLATED,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_FORMAT_WORLD, OMX_PLUGIN_HOSTD_GROUPING_REASONS_HISTORY_CRASHED,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_HISTORY_XRUNS, OMX_PLUGIN_HOSTD_GROUPING_REASONS_COST_OVER,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_SIBLING, OMX_PLUGIN_HOSTD_GROUPING_REASONS_FORMAT_MIXED, OMX_PLUGIN_HOSTD_GROUPING_REASONS_GROUP_FULL,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_GROUP_COST, OMX_PLUGIN_HOSTD_GROUPING_REASONS_COST_ASSUMED,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_NO_NEIGHBOUR,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_HISTORY_UNAVAILABLE, OMX_PLUGIN_HOSTD_GROUPING_REASONS_PLAN_REFUSED,
        OMX_PLUGIN_HOSTD_GROUPING_REASONS_DEADLINE_OVER,
    };
    int r;

    CHECK(MEMBERS(want) == PLANNER_REASON_COUNT && OMX_PLUGIN_HOSTD_GROUPING_REASONS_COUNT == PLANNER_REASON_COUNT,
          "the declaration has %u reasons, the planner %d", OMX_PLUGIN_HOSTD_GROUPING_REASONS_COUNT, PLANNER_REASON_COUNT);
    for (r = 0; r < PLANNER_REASON_COUNT; r++)
        CHECK(planner_reason_word(r) && !strcmp(planner_reason_word(r), want[r]), "reason %d is %s, not %s", r,
              planner_reason_word(r), want[r]);
    CHECK(planner_reason_word(PLANNER_REASON_NONE) == NULL && planner_reason_word(PLANNER_REASON_COUNT) == NULL,
          "a number that is no reason has no word");
}

/* ---------------------------------------------------------------- one test per reason */

/* A B C D E with the middle one unfit becomes [A B] [C] [D E]: C is alone for `reason`, the others have nothing to say */
static void unfit_middle(const char *what, planner_member_t c, const planner_settings_t *s, int reason, const char *word)
{
    planner_member_t m[5] = { member(1), member(2), c, member(4), member(5) };
    planner_plan_t p;
    char want[64];

    c.id = 3;
    m[2] = c;
    CHECK(plan(s, m, 5, &p) == 0, "%s: planned", what);
    CHECK(!strcmp(segments(m, &p), "1,2;3;4,5"), "%s: the segments are %s", what, segments(m, &p));
    snprintf(want, sizeof(want), "3:%s", word);
    CHECK(p.reason[2] == reason, "%s: member 3 has reason %d, not %d", what, p.reason[2], reason);
    CHECK(!strcmp(reasons(m, &p), want), "%s: the reasons are %s, not %s", what, reasons(m, &p), want);
    CHECK(p.nseg == 3 && p.seg_len[0] == 2 && p.seg_len[1] == 1 && p.seg_len[2] == 2, "%s: the lengths", what);
}

static void refused_leaves_the_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);

    c.pin = PLANNER_PIN_REFUSED;
    unfit_middle("a refused pin", c, &s, PLANNER_REASON_REFUSED, "refused");
}

static void no_pin_under_strict_leaves_the_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);

    s.pins_first_use = 0;
    c.pin = PLANNER_PIN_NONE;
    unfit_middle("no pin under strict", c, &s, PLANNER_REASON_NO_PIN, "no-pin");
}

static void no_verdict_leaves_the_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);

    c.pin = PLANNER_PIN_NO_VERDICT;
    unfit_middle("a learned pin", c, &s, PLANNER_REASON_NO_VERDICT, "no-verdict");
}

static void a_pin_that_is_gone_under_first_use_has_no_verdict(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);

    c.pin = PLANNER_PIN_NONE;
    unfit_middle("no pin under first-use", c, &s, PLANNER_REASON_NO_VERDICT, "no-verdict");
}

static void verdict_isolated_leaves_the_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);

    c.pin = PLANNER_PIN_ISOLATED;
    unfit_middle("verdict isolated", c, &s, PLANNER_REASON_VERDICT_ISOLATED, "verdict-isolated");
}

static void format_world_leaves_the_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);

    c.world_ok = 0;
    unfit_middle("no world for the format", c, &s, PLANNER_REASON_FORMAT_WORLD, "format-world");
}

/* no cost leaves a member alone (docs/planner.md 2.1, plugin-hostd#163): a member far over the deadline keeps its
 * segment, and the word says what its segment comes to with it */
static void no_cost_leaves_a_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(1), costed(2, 0.9), member(3) };
    planner_plan_t p;

    s.deadline = 0.5;
    CHECK(planner_alone_reason(&s, &m[1]) == PLANNER_REASON_NONE, "a cost alone is a reason");
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3"), "the cost cut the segment: %s", segments(m, &p));
    CHECK(p.reason[1] == PLANNER_REASON_DEADLINE_OVER && p.reason[2] == PLANNER_REASON_DEADLINE_OVER && p.reason[0] == PLANNER_REASON_NONE,
          "the member and the ones after it say deadline-over: %s", reasons(m, &p));
    CHECK(!strcmp(reasons(m, &p), "2:deadline-over,3:deadline-over"), "the reasons are %s", reasons(m, &p));
}

/* a segment whose figure exactly meets the deadline is not over it */
static void a_figure_at_the_deadline_is_not_over(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { costed(1, 0.5), costed(2, 0.0) };
    planner_plan_t p;

    s.deadline = 0.5;
    CHECK(plan(&s, m, 2, &p) == 0 && !strcmp(segments(m, &p), "1,2") && !strcmp(reasons(m, &p), "-"),
          "0.5 against 0.5 says nothing: %s %s", segments(m, &p), reasons(m, &p));
}

/* with no deadline set, no figure is ever over */
static void deadline_zero_is_no_deadline(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { costed(1, 0.9), costed(2, 0.9) };
    planner_plan_t p;

    CHECK(plan(&s, m, 2, &p) == 0 && !strcmp(segments(m, &p), "1,2") && !strcmp(reasons(m, &p), "-"),
          "1.8 under no deadline says nothing: %s %s", segments(m, &p), reasons(m, &p));
}

static void format_mixed_starts_a_new_segment(void)
{
    planner_settings_t s = settings();
    planner_member_t m[4] = { member(1), member(2), member(3), member(4) };
    planner_plan_t p;

    m[2].klass = "mod-host";
    m[3].klass = "mod-host";
    CHECK(plan(&s, m, 4, &p) == 0, "planned");
    CHECK(!strcmp(segments(m, &p), "1,2;3,4"), "a program that does not run the others' chains starts a segment: %s", segments(m, &p));
    CHECK(p.reason[2] == PLANNER_REASON_FORMAT_MIXED && p.reason[0] == PLANNER_REASON_NONE &&
          p.reason[1] == PLANNER_REASON_NONE && p.reason[3] == PLANNER_REASON_NONE, "member 3 says why, the others nothing");
    CHECK(!strcmp(reasons(m, &p), "3:format-mixed"), "the reasons are %s", reasons(m, &p));
}

/* the one count limit of a segment is what its worker program runs in one chain (chain_members of its --capabilities) */
static void group_full_starts_a_new_segment(void)
{
    planner_settings_t s = settings();
    planner_member_t m[5] = { member(1), member(2), member(3), member(4), member(5) };
    planner_plan_t p;
    int k;

    for (k = 0; k < 5; k++)
        m[k].chain_members = 2;
    CHECK(plan(&s, m, 5, &p) == 0, "planned");
    CHECK(!strcmp(segments(m, &p), "1,2;3,4;5"), "two to a segment: %s", segments(m, &p));
    CHECK(p.reason[2] == PLANNER_REASON_GROUP_FULL && p.reason[3] == PLANNER_REASON_NONE &&
          p.reason[4] == PLANNER_REASON_GROUP_FULL, "the members that start a segment say why: %s", reasons(m, &p));
    CHECK(!strcmp(reasons(m, &p), "3:group-full,5:group-full"), "the reasons are %s", reasons(m, &p));
}

static void no_chain_members_is_no_limit(void)
{
    planner_settings_t s = settings();
    planner_member_t m[PLANNER_MEMBERS_MAX];
    planner_plan_t p;
    int k;

    for (k = 0; k < PLANNER_MEMBERS_MAX; k++)
        m[k] = member(k + 1);
    CHECK(plan(&s, m, PLANNER_MEMBERS_MAX, &p) == 0 && p.nseg == 1 && p.seg_len[0] == PLANNER_MEMBERS_MAX,
          "all %d in one segment, not %d", PLANNER_MEMBERS_MAX, p.nseg);
}

/* four of 0.25 under a deadline of 0.6: one segment (a cut would save nothing, the chain runs in series), and the members
 * from the one that passes the deadline on say so */
static void no_cost_cuts_a_segment(void)
{
    planner_settings_t s = settings();
    planner_member_t m[4] = { costed(1, 0.25), costed(2, 0.25), costed(3, 0.25), costed(4, 0.25) };
    planner_plan_t p;

    s.deadline = 0.6;
    CHECK(plan(&s, m, 4, &p) == 0, "planned");
    CHECK(!strcmp(segments(m, &p), "1,2,3,4") && p.nseg == 1, "the cost cut the segment: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "3:deadline-over,4:deadline-over"), "the reasons are %s", reasons(m, &p));
    s.deadline = 1.0;
    CHECK(plan(&s, m, 4, &p) == 0 && !strcmp(reasons(m, &p), "-"), "1.0 holds all four: %s", reasons(m, &p));
}

/* the figure of a run (docs/planner.md 7(e)): the medians add, and the peaks add by the root of the sum of their squares.
 * Three members of median 0.1 and 95th percentile 0.4: 0.3 of medians, three peaks of 0.3 add to sqrt(0.27) = 0.5196, so
 * the figure is 0.8196: under the 1.2 of the percentiles added, over the 0.6 of the medians and one peak */
static void the_figure_adds_the_medians_and_the_peaks_by_their_squares(void)
{
    planner_member_t m[3] = { figured(1, 0.1, 0.4), figured(2, 0.1, 0.4), figured(3, 0.1, 0.4) };
    double f = planner_figure(m, 3);

    CHECK(fabs(f - (0.3 + sqrt(0.27))) < 1e-9, "the figure is %.4f", f);
    CHECK(f < 1.2 && f > 0.6, "under the sum of the percentiles and over the medians plus one peak: %.4f", f);
    CHECK(fabs(planner_figure(m, 1) - 0.4) < 1e-9, "one member's figure is its own 95th percentile: %.4f", planner_figure(m, 1));
    CHECK(planner_figure(m, 0) == 0, "no member is 0");
    /* the peaks fall together seldom: six equal peaks are sqrt(6) of one, not six */
    m[0] = figured(1, 0, 0.1);
    m[1] = figured(2, 0, 0.1);
    m[2] = figured(3, 0, 0.1);
    CHECK(fabs(planner_figure(m, 3) - sqrt(0.03)) < 1e-9, "three peaks of 0.1 are %.4f", planner_figure(m, 3));
}

/* a member with a cost and no median counts its whole cost among the medians and no peak: nothing of it is lost, and a
 * cost under its median is no peak */
static void a_member_with_a_cost_and_no_median_counts_its_whole_cost(void)
{
    planner_member_t m[2] = { costed(1, 0.25), figured(2, 0.3, 0.2) };

    CHECK(fabs(planner_figure(m, 2) - 0.55) < 1e-9, "0.25 whole and 0.3 with no peak: %.4f", planner_figure(m, 2));
}

/* a member of unknown cost counts the median of the known medians of its run and no peak: three known at 1/8, 1/2 and
 * 1/4 add 7/8 with the median 1/4, so two unknown ones make 11/8 (the figures are halves and quarters, so the sums are
 * exact); in a plan the segment stays whole and the member that passes the deadline says so */
static void a_member_of_unknown_cost_counts_as_the_median_of_its_segment(void)
{
    planner_settings_t s = settings();
    planner_member_t m[5] = { figured(1, 0.125, 0.125), figured(2, 0.5, 0.5), figured(3, 0.25, 0.25), unknown(4), unknown(5) };
    planner_plan_t p;

    CHECK(fabs(planner_figure(m, 5) - 1.375) < 1e-9, "11/8: %.4f", planner_figure(m, 5));
    CHECK(fabs(planner_figure(m, 4) - 1.125) < 1e-9, "9/8: %.4f", planner_figure(m, 4));
    s.deadline = 1.25;
    CHECK(plan(&s, m, 5, &p) == 0, "planned");
    CHECK(!strcmp(segments(m, &p), "1,2,3,4,5"), "one segment whatever the figure: %s", segments(m, &p));
    CHECK(p.reason[3] == PLANNER_REASON_COST_ASSUMED && p.reason[4] == PLANNER_REASON_DEADLINE_OVER, "the reasons: %s", reasons(m, &p));
    CHECK(!strcmp(reasons(m, &p), "4:cost-assumed,5:deadline-over"), "the reasons are %s", reasons(m, &p));
}

/* the median of an even number is the mean of the middle two */
static void the_median_of_an_even_number_is_the_mean_of_the_middle_two(void)
{
    planner_member_t m[4] = { figured(1, 0.0625, 0.0625), figured(2, 0.1875, 0.1875), unknown(3), unknown(4) };

    /* 1/16 and 3/16 known: the median is 1/8, so the third makes 3/8 and the fourth 1/2 */
    CHECK(fabs(planner_figure(m, 3) - 0.375) < 1e-9, "3/8: %.4f", planner_figure(m, 3));
    CHECK(fabs(planner_figure(m, 4) - 0.5) < 1e-9, "1/2: %.4f", planner_figure(m, 4));
}

/* a rack or a packed worker may hold more members than one plan: every one of them counts, the last too */
static void a_figure_counts_more_members_than_one_plan_holds(void)
{
    planner_member_t m[PLANNER_MEMBERS_MAX + 38];
    const int n = (int)(sizeof(m) / sizeof(m[0]));
    int k;

    for (k = 0; k < n; k++)
        m[k] = k % 2 ? unknown(k + 1) : figured(k + 1, 0.0078125, 0.0078125);
    /* half of them unknown, each counted the median of the known ones, 1/128 */
    CHECK(fabs(planner_figure(m, n) - n * 0.0078125) < 1e-9, "%d members of 1/128: %.4f", n, planner_figure(m, n));
    m[n - 1] = figured(n, 0.0078125, 0.5078125);
    CHECK(fabs(planner_figure(m, n) - n * 0.0078125 - 0.5) < 1e-9, "the last one's peak counts: %.4f", planner_figure(m, n));
}

/* with no figure known in the segment a member counts for nothing, and says so */
static void members_of_unknown_cost_alone_in_a_segment_count_for_nothing(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { unknown(1), unknown(2), unknown(3) };
    planner_plan_t p;

    s.deadline = 0.01;
    CHECK(planner_figure(m, 3) == 0, "no figure is 0: %.4f", planner_figure(m, 3));
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3"), "no cost, no deadline passed: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "1:cost-assumed,2:cost-assumed,3:cost-assumed"), "each says so: %s", reasons(m, &p));
}

static void cost_assumed_is_said_of_a_member_that_joined_on_an_assumption(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { costed(1, 0.1), unknown(2), costed(3, 0.1) };
    planner_plan_t p;

    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3"), "one segment: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "2:cost-assumed"), "only the member without a cost says so: %s", reasons(m, &p));
}

static void no_neighbour_is_said_of_a_member_alone_for_the_members_around_it(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(1), member(2), member(3) };
    planner_plan_t p;

    m[1].pin = PLANNER_PIN_ISOLATED;
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1;2;3"), "all alone: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "1:no-neighbour,2:verdict-isolated,3:no-neighbour"),
          "the unfit one says why, its neighbours that they have no one: %s", reasons(m, &p));
    CHECK(plan(&s, m, 1, &p) == 0 && !strcmp(segments(m, &p), "1") && !strcmp(reasons(m, &p), "1:no-neighbour"),
          "a plan of one member is a member with no neighbour: %s", reasons(m, &p));
}

static void a_refused_plan_gives_every_member_the_refusal(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(7), member(8), member(9) };
    planner_plan_t p;
    char text[128];

    CHECK(plan(&s, m, 3, &p) == 0, "planned");
    planner_format_reasons(m, &p, OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP, text, sizeof(text));
    CHECK(!strcmp(text, "7:plan-refused:-501,8:plan-refused:-501,9:plan-refused:-501"), "the reasons are %s", text);
    CHECK(!strncmp(text + 2, planner_reason_word(PLANNER_REASON_PLAN_REFUSED), strlen(planner_reason_word(PLANNER_REASON_PLAN_REFUSED))),
          "and the word is the declared one");
}

/* ---------------------------------------------------------------- the rules together */

static void the_first_rule_that_matches_decides(void)
{
    planner_settings_t s = settings();
    planner_member_t m[1];
    planner_plan_t p;

    s.deadline = 0.1;
    m[0] = costed(1, 0.9);
    m[0].pin = PLANNER_PIN_REFUSED;
    m[0].world_ok = 0;
    CHECK(plan(&s, m, 1, &p) == 0 && p.reason[0] == PLANNER_REASON_REFUSED, "refused before the world and the deadline");
    m[0].pin = PLANNER_PIN_ISOLATED;
    CHECK(plan(&s, m, 1, &p) == 0 && p.reason[0] == PLANNER_REASON_VERDICT_ISOLATED, "isolated before the world and the deadline");
    m[0].pin = PLANNER_PIN_NO_VERDICT;
    CHECK(plan(&s, m, 1, &p) == 0 && p.reason[0] == PLANNER_REASON_NO_VERDICT, "no verdict before isolated and the world");
    m[0].pin = PLANNER_PIN_IN_PROCESS;
    CHECK(plan(&s, m, 1, &p) == 0 && p.reason[0] == PLANNER_REASON_FORMAT_WORLD, "the world before the deadline");
    m[0].world_ok = 1;
    CHECK(plan(&s, m, 1, &p) == 0 && p.reason[0] == PLANNER_REASON_DEADLINE_OVER, "then the deadline, which cuts nothing");
}

/* a member that meets format-mixed and group-full at once is told the first of them */
static void format_mixed_comes_before_group_full(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { costed(1, 0.5), costed(2, 0.5) };
    planner_plan_t p;

    m[0].chain_members = m[1].chain_members = 1;
    CHECK(plan(&s, m, 2, &p) == 0 && p.reason[1] == PLANNER_REASON_GROUP_FULL, "full: %s", reasons(m, &p));
    m[1].klass = "mod-host";
    CHECK(plan(&s, m, 2, &p) == 0 && p.reason[1] == PLANNER_REASON_FORMAT_MIXED, "mixed before full: %s", reasons(m, &p));
}

static void without_require_pins_no_pin_is_read(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(1), member(2), member(3) };
    planner_plan_t p;

    s.require_pins = 0;
    m[0].pin = PLANNER_PIN_REFUSED;
    m[1].pin = PLANNER_PIN_NONE;
    m[2].pin = PLANNER_PIN_ISOLATED;
    m[2].world_ok = 0;
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3"), "pins and worlds are not read: %s", segments(m, &p));
}

/* under strict a pin the daemon did not learn needs no verdict to share: the chain verb lets it */
static void under_strict_a_pin_without_a_verdict_shares(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { member(1), member(2) };
    planner_plan_t p;

    s.pins_first_use = 0;
    m[0].pin = PLANNER_PIN_NO_VERDICT;
    CHECK(plan(&s, m, 2, &p) == 0 && !strcmp(segments(m, &p), "1,2"), "shares: %s", segments(m, &p));
}

static void a_plan_of_unfit_members_is_all_segments_of_one(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(1), member(2), member(3) };
    planner_plan_t p;
    int k;

    for (k = 0; k < 3; k++)
        m[k].pin = PLANNER_PIN_NO_VERDICT;
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1;2;3") && p.nseg == 3, "three alone: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "1:no-verdict,2:no-verdict,3:no-verdict"), "each says why: %s", reasons(m, &p));
}

static void the_plan_keeps_the_signal_order(void)
{
    planner_settings_t s = settings();
    planner_member_t m[4] = { member(40), member(7), member(23), member(1) };
    planner_plan_t p;

    m[1].pin = PLANNER_PIN_ISOLATED;
    CHECK(plan(&s, m, 4, &p) == 0 && !strcmp(segments(m, &p), "40;7;23,1"), "the order given, not the numbers': %s", segments(m, &p));
}

static void a_plan_of_no_member_or_too_many_is_refused(void)
{
    planner_settings_t s = settings();
    planner_member_t m[PLANNER_MEMBERS_MAX + 1];
    planner_plan_t p;
    int k;

    for (k = 0; k <= PLANNER_MEMBERS_MAX; k++)
        m[k] = member(k);
    CHECK(planner_plan(&s, m, 0, &p) == -1, "none");
    CHECK(planner_plan(&s, m, PLANNER_MEMBERS_MAX + 1, &p) == -1, "too many");
    CHECK(planner_plan(&s, m, PLANNER_MEMBERS_MAX, &p) == 0, "the most");
}

/* ---------------------------------------------------------------- the text */

static void the_text_of_a_plan_is_the_one_the_bench_parses(void)
{
    planner_settings_t s = settings();
    planner_member_t m[5] = { member(1), member(2), member(3), member(4), member(5) };
    planner_plan_t p;
    char text[64];
    size_t need;

    m[2].pin = PLANNER_PIN_NO_VERDICT;
    CHECK(plan(&s, m, 5, &p) == 0, "planned");
    snprintf(text, sizeof(text), "resp 0 %s", segments(m, &p));
    CHECK(!strcmp(text, "resp 0 1,2;3;4,5"), "the reply is resp 0 i,i;i: %s", text);
    need = planner_format_segments(m, &p, text, 4);
    CHECK(need == strlen("1,2;3;4,5") && !strcmp(text, "1,2"), "a short buffer is cut and the need said: %zu '%s'", need, text);
    need = planner_format_reasons(m, &p, 0, NULL, 0);
    CHECK(need == strlen("3:no-verdict"), "the reasons can be measured: %zu", need);
}

static void no_reason_is_a_dash(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { costed(1, 0.1), costed(2, 0.1) };
    planner_plan_t p;

    CHECK(plan(&s, m, 2, &p) == 0 && !strcmp(reasons(m, &p), "-"), "nothing to say is -: %s", reasons(m, &p));
}

/* ---------------------------------------------------------------- the same members, the same plan */

static void the_same_members_give_the_same_bytes(void)
{
    planner_settings_t s = settings();
    planner_member_t a[6] = { costed(10, 0.2), member(11), costed(12, 0.3), costed(13, 0.35), member(14), costed(15, 0.1) };
    planner_member_t b[3] = { member(1), member(2), member(3) };
    planner_plan_t first, again, other;
    char seg[128], why[256], seg2[128], why2[256];
    int round;

    s.deadline = 0.7;
    a[1].pin = PLANNER_PIN_ISOLATED;
    a[4].pin = PLANNER_PIN_NO_VERDICT;
    memset(&first, 0x00, sizeof(first));
    CHECK(planner_plan(&s, a, 6, &first) == 0, "planned");
    planner_format_segments(a, &first, seg, sizeof(seg));
    planner_format_reasons(a, &first, 0, why, sizeof(why));
    for (round = 0; round < 50; round++)
    {
        /* the output starts as other bytes, and other plans were made between: nothing carries over */
        memset(&again, round % 2 ? 0xff : 0x5a, sizeof(again));
        CHECK(planner_plan(&s, b, 3, &other) == 0, "another plan");
        CHECK(planner_plan(&s, a, 6, &again) == 0, "planned again");
        planner_format_segments(a, &again, seg2, sizeof(seg2));
        planner_format_reasons(a, &again, 0, why2, sizeof(why2));
        CHECK(!strcmp(seg, seg2) && !strcmp(why, why2), "round %d: '%s' '%s' against '%s' '%s'", round, seg, why, seg2, why2);
        CHECK(again.nseg == first.nseg && !memcmp(again.seg_len, first.seg_len, sizeof(int) * (size_t)first.nseg) &&
              !memcmp(again.reason, first.reason, sizeof(int) * 6), "round %d: the plan itself differs", round);
    }
    CHECK(!strcmp(seg, "10;11;12,13;14;15"), "and the plan is the worked one: %s (%s)", seg, why);
}

/* ---------------------------------------------------------------- siblings: members side by side, never in series */

static planner_history_t hist(int crashed, int xruns, double cpu);

/* a member that takes no output of the member before it: an instrument, a source, a branch beside the others */
static planner_member_t sib(int id)
{
    planner_member_t m = member(id);

    m.sibling = 1;
    return m;
}

static void planner_sibling_reads_the_edge(void)
{
    planner_member_t a = member(1), b = sib(2);

    CHECK(planner_sibling(&a) == 0 && planner_sibling(&b) == 1, "a serial member is no sibling, a source is one");
}

/* A, B, C side by side: three segments, and the two after the first say sibling (the first has nothing before it) */
static void parallel_members_are_never_chained(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { sib(1), sib(2), sib(3) };
    planner_plan_t p;

    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1;2;3"), "parallel: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "1:no-neighbour,2:sibling,3:sibling"), "the reasons: %s", reasons(m, &p));
    CHECK(p.reason[1] == PLANNER_REASON_SIBLING && p.reason[2] == PLANNER_REASON_SIBLING, "the reason is sibling");
}

/* A B C in series: one segment, exactly as before the edge was read */
static void serial_members_still_share_one_segment(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(1), member(2), member(3) };
    planner_plan_t p;

    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3") && !strcmp(reasons(m, &p), "-"),
          "series: %s %s", segments(m, &p), reasons(m, &p));
}

/* a diamond A->B, A->C, B->D, C->D in signal order A B C D: C takes A's output, not B's, and D takes two, neither alone
 * the member before it, so both are siblings in the list: [A B] [C] [D]. The serial path is kept, the branch is cut and
 * the join is not merged across it. */
static void a_diamond_keeps_its_serial_path_and_cuts_the_branch(void)
{
    planner_settings_t s = settings();
    planner_member_t m[4] = { member(1), member(2), sib(3), sib(4) };
    planner_plan_t p;

    CHECK(plan(&s, m, 4, &p) == 0 && !strcmp(segments(m, &p), "1,2;3;4"), "diamond: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "3:sibling,4:sibling"), "the reasons: %s", reasons(m, &p));
}

/* an instrument then its effects is one chain (clap-core#303's Zynthian chain); a second instrument starts its own */
static void an_instrument_heads_the_chain_of_its_effects(void)
{
    planner_settings_t s = settings();
    planner_member_t a[3] = { sib(1), member(2), member(3) };
    planner_member_t b[5] = { sib(1), member(2), sib(3), member(4), member(5) };
    planner_plan_t p;

    CHECK(plan(&s, a, 3, &p) == 0 && !strcmp(segments(a, &p), "1,2,3") && !strcmp(reasons(a, &p), "-"),
          "instrument, fx, fx: %s %s", segments(a, &p), reasons(a, &p));
    CHECK(plan(&s, b, 5, &p) == 0 && !strcmp(segments(b, &p), "1,2;3,4,5") && !strcmp(reasons(b, &p), "3:sibling"),
          "two instruments, each with its effects: %s %s", segments(b, &p), reasons(b, &p));
}

/* instrument then instrument: two segments, never a chain */
static void two_instruments_are_two_segments(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { sib(1), sib(2) };
    planner_plan_t p;

    CHECK(plan(&s, m, 2, &p) == 0 && !strcmp(segments(m, &p), "1;2") && !strcmp(reasons(m, &p), "1:no-neighbour,2:sibling"),
          "I I: %s %s", segments(m, &p), reasons(m, &p));
}

/* the first member has nothing before it: its edge is read as serial (planner_plan's precondition) */
static void the_first_member_is_never_a_sibling(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { sib(1), member(2) };
    planner_plan_t p;

    CHECK(plan(&s, m, 2, &p) == 0 && !strcmp(segments(m, &p), "1,2") && !strcmp(reasons(m, &p), "-"),
          "a source first heads the segment: %s %s", segments(m, &p), reasons(m, &p));
}

/* eight instruments at 0.5 of a core each under a deadline of 0.6: eight segments for sibling, none over the deadline,
 * since a sibling's cost is never added to a segment it is not in (ZynAddSubFX x8 spilled on that sum, plan-vs-pool) */
static void a_siblings_cost_is_never_added_to_another_segment(void)
{
    planner_settings_t s = settings();
    planner_member_t m[8];
    planner_plan_t p;
    int k;

    for (k = 0; k < 8; k++)
    {
        m[k] = sib(k + 1);
        m[k].cost = 0.5;
    }
    s.deadline = 0.6;
    CHECK(plan(&s, m, 8, &p) == 0 && !strcmp(segments(m, &p), "1;2;3;4;5;6;7;8"), "segments: %s", segments(m, &p));
    for (k = 1; k < 8; k++)
        CHECK(p.reason[k] == PLANNER_REASON_SIBLING, "member %d says %s, not sibling", k + 1, planner_reason_word(p.reason[k]));
}

/* a sibling after a member left alone still says sibling: the add of a rack pools it on that word */
static void a_sibling_after_a_lone_member_says_sibling(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(1), sib(2), member(3) };
    planner_plan_t p;

    m[0].pin = PLANNER_PIN_ISOLATED;
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1;2,3") &&
          !strcmp(reasons(m, &p), "1:verdict-isolated,2:sibling"), "%s %s", segments(m, &p), reasons(m, &p));
}

/* the rules that leave a member alone come before sibling: an isolated source says verdict-isolated */
static void the_alone_rules_come_before_sibling(void)
{
    planner_settings_t s = settings();
    planner_member_t m[3] = { member(1), sib(2), member(3) };
    planner_plan_t p;

    m[1].pin = PLANNER_PIN_ISOLATED;
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1;2;3") &&
          !strcmp(reasons(m, &p), "1:no-neighbour,2:verdict-isolated,3:no-neighbour"), "%s %s", segments(m, &p),
          reasons(m, &p));
}

/* sibling comes before format-mixed: a source of another class says sibling */
static void sibling_comes_before_format_mixed(void)
{
    planner_settings_t s = settings();
    planner_member_t m[2] = { member(1), sib(2) };
    planner_plan_t p;

    m[1].klass = "jalv";
    CHECK(plan(&s, m, 2, &p) == 0 && !strcmp(reasons(m, &p), "1:no-neighbour,2:sibling"), "%s", reasons(m, &p));
}

/* a small deterministic generator, so a failing case names its seed and runs again */
static unsigned rnd(unsigned *state)
{
    *state = *state * 1103515245u + 12345u;
    return (*state >> 16) & 0x7fff;
}

/*
 * The invariant, over 10 000 random plans of up to PLANNER_MEMBERS_MAX members (random pins, classes, costs known and
 * unknown, histories, limits and edges):
 *  - every member of a segment but its first is serial: two members share a segment only along an unbroken serial run;
 *  - every sibling after the first member that no earlier rule leaves alone says sibling;
 *  - a sibling cuts and nothing else: the plan is the plans of the serial runs between siblings, each planned alone,
 *    put end to end (the cuts of both are the same), so a plan with no sibling is the plan made before the edge was read.
 */
static void siblings_never_share_a_segment_property(void)
{
    static const char *const klass[] = { "omx-clap-host", "jalv" };
    planner_history_t h[PLANNER_MEMBERS_MAX];
    planner_member_t m[PLANNER_MEMBERS_MAX], run[PLANNER_MEMBERS_MAX];
    planner_plan_t p, q;
    unsigned seed;

    for (seed = 1; seed <= 10000; seed++)
    {
        unsigned st = seed;
        planner_settings_t s = settings();
        int n = 1 + (int)(rnd(&st) % PLANNER_MEMBERS_MAX), k, j, at;
        char cut_p[PLANNER_MEMBERS_MAX + 1] = { 0 }, cut_q[PLANNER_MEMBERS_MAX + 1] = { 0 };

        s.deadline = rnd(&st) % 2 ? 0 : 0.2 + (rnd(&st) % 80) / 100.0;
        s.pins_first_use = (int)(rnd(&st) % 2);
        for (k = 0; k < n; k++)
        {
            m[k] = member(k + 1);
            m[k].klass = klass[rnd(&st) % 8 == 0];
            m[k].chain_members = (int)(rnd(&st) % 5);
            m[k].pin = (int)(rnd(&st) % 16 == 0 ? rnd(&st) % (PLANNER_PIN_REFUSED + 1) : PLANNER_PIN_IN_PROCESS);
            m[k].cost = rnd(&st) % 4 == 0 ? PLANNER_COST_UNKNOWN : (rnd(&st) % 60) / 100.0;
            m[k].median = m[k].cost == PLANNER_COST_UNKNOWN || rnd(&st) % 3 == 0 ? PLANNER_COST_UNKNOWN : m[k].cost * (rnd(&st) % 100) / 100.0;
            h[k] = hist(rnd(&st) % 20 == 0, rnd(&st) % 20 == 0, PLANNER_COST_UNKNOWN);
            m[k].history = rnd(&st) % 3 == 0 ? &h[k] : NULL;
            m[k].sibling = (int)(rnd(&st) % 3 == 0);
        }
        CHECK(planner_plan(&s, m, n, &p) == 0, "seed %u: planned", seed);
        for (k = 0, at = 0; k < p.nseg; at += p.seg_len[k++])
        {
            cut_p[at] = 1;
            for (j = at + 1; j < at + p.seg_len[k]; j++)
                CHECK(!m[j].sibling, "seed %u: member %d, a sibling, shares the segment of member %d", seed, j + 1, at + 1);
        }
        /* the serial runs between siblings, each planned alone: its first member is read as serial */
        for (k = 0; k < n; k = j)
        {
            int len, r, a;

            for (j = k + 1; j < n && !m[j].sibling; j++)
                ;
            len = j - k;
            memcpy(run, m + k, (size_t)len * sizeof(run[0]));
            CHECK(planner_plan(&s, run, len, &q) == 0, "seed %u: the run at %d planned", seed, k + 1);
            for (r = 0, a = k; r < q.nseg; a += q.seg_len[r++])
                cut_q[a] = 1;
        }
        for (k = 1; k < n; k++)
        {
            CHECK(!m[k].sibling || planner_alone_reason(&s, &m[k]) != PLANNER_REASON_NONE ||
                      p.reason[k] == PLANNER_REASON_SIBLING,
                  "seed %u: sibling %d says %s", seed, k + 1, planner_reason_word(p.reason[k]) ? planner_reason_word(p.reason[k]) : "-");
            CHECK(cut_q[k] == cut_p[k], "seed %u: before %d the plan %s and the runs planned alone %s", seed, k + 1,
                  cut_p[k] ? "cuts" : "does not cut", cut_q[k] ? "cut" : "do not");
        }
    }
}

/* ---------------------------------------------------------------- the history */

/* what the supervisor tells the planner of a history: crashed, raises xruns, the solo cost (a fraction of a core) */
static planner_history_t hist(int crashed, int xruns, double cpu)
{
    planner_history_t h = { crashed, xruns, cpu };

    return h;
}

static void history_crashed_leaves_the_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);
    planner_history_t h = hist(1, 0, PLANNER_COST_UNKNOWN);

    c.history = &h;
    unfit_middle("a plugin the history marks crashed", c, &s, PLANNER_REASON_HISTORY_CRASHED, "history-crashed");
}

static void history_xruns_leaves_the_member_alone(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);
    planner_history_t h = hist(0, 1, PLANNER_COST_UNKNOWN);

    c.history = &h;
    unfit_middle("a plugin the history marks as raising xruns", c, &s, PLANNER_REASON_HISTORY_XRUNS, "history-xruns");
}

/* a history that marks nothing is a history that is not there: the same segments, the same reasons */
static void a_history_that_marks_nothing_changes_nothing(void)
{
    planner_settings_t s = settings();
    planner_member_t with[4] = { member(1), member(2), unknown(3), member(4) };
    planner_member_t without[4] = { member(1), member(2), unknown(3), member(4) };
    planner_history_t clean = hist(0, 0, PLANNER_COST_UNKNOWN);
    planner_plan_t a, b;
    int k;

    for (k = 0; k < 4; k++)
    {
        with[k].history = &clean;
        with[k].chain_members = without[k].chain_members = 3;
    }
    CHECK(plan(&s, with, 4, &a) == 0 && plan(&s, without, 4, &b) == 0, "planned");
    CHECK(!strcmp(segments(with, &a), "1,2,3;4") && !strcmp(segments(without, &b), "1,2,3;4"), "the segments: %s, %s",
          segments(with, &a), segments(without, &b));
    CHECK(!strcmp(reasons(with, &a), "3:cost-assumed,4:group-full") && !strcmp(reasons(with, &a), reasons(without, &b)),
          "and the reasons: %s", reasons(with, &a));
}

/* a crash is the stronger evidence, and says so first */
static void history_crashed_comes_before_history_xruns(void)
{
    planner_settings_t s = settings();
    planner_member_t c = member(3);
    planner_history_t h = hist(1, 1, PLANNER_COST_UNKNOWN);

    c.history = &h;
    unfit_middle("both marked", c, &s, PLANNER_REASON_HISTORY_CRASHED, "history-crashed");
}

/* the pin rules decide first: a history can make the plan more careful than the pin, never less, and never says what the
 * pin already said */
static void the_pin_rules_come_before_the_history_rules(void)
{
    planner_settings_t s = settings();
    planner_history_t h = hist(1, 1, PLANNER_COST_UNKNOWN);
    planner_member_t c = member(3);

    c.history = &h;
    c.pin = PLANNER_PIN_ISOLATED;
    unfit_middle("isolated and crashed", c, &s, PLANNER_REASON_VERDICT_ISOLATED, "verdict-isolated");
    c.pin = PLANNER_PIN_NO_VERDICT;
    unfit_middle("no verdict and crashed", c, &s, PLANNER_REASON_NO_VERDICT, "no-verdict");
    c.pin = PLANNER_PIN_IN_PROCESS;
    c.world_ok = 0;
    unfit_middle("no world and crashed", c, &s, PLANNER_REASON_FORMAT_WORLD, "format-world");
}

/* and the history rules before the deadline word: a member the history keeps alone is alone, over the deadline or not */
static void the_history_rules_come_before_the_deadline(void)
{
    planner_settings_t s = settings();
    planner_history_t h = hist(0, 1, PLANNER_COST_UNKNOWN);
    planner_member_t c = costed(3, 0.9);

    s.deadline = 0.5;
    c.history = &h;
    unfit_middle("raises xruns and over the deadline", c, &s, PLANNER_REASON_HISTORY_XRUNS, "history-xruns");
}

/* a verdict isolated for real-time faults only shares the worker of its own chain: it is cut from no neighbour, and says
 * nothing. What it is cut by is what cuts any member: a crash here, a sibling; its cost cuts nothing and the word tells */
static void an_own_chain_verdict_shares_the_segment_of_its_neighbours(void)
{
    planner_settings_t s = settings();
    planner_history_t h = hist(1, 0, PLANNER_COST_UNKNOWN);
    planner_member_t m[5] = { member(1), member(2), member(3), member(4), member(5) }, c = costed(3, 0.9);
    planner_plan_t p;

    m[0].pin = m[2].pin = m[4].pin = PLANNER_PIN_OWN_CHAIN;
    CHECK(plan(&s, m, 5, &p) == 0 && !strcmp(segments(m, &p), "1,2,3,4,5") && !strcmp(reasons(m, &p), "-"), "%s %s",
          segments(m, &p), reasons(m, &p));
    c.pin = PLANNER_PIN_OWN_CHAIN;
    s.deadline = 0.5;
    m[2] = c;
    CHECK(plan(&s, m, 5, &p) == 0 && !strcmp(segments(m, &p), "1,2,3,4,5") && p.reason[2] == PLANNER_REASON_DEADLINE_OVER,
          "real-time faults only and over the deadline: in its segment, told: %s %s", segments(m, &p), reasons(m, &p));
    c = member(3);
    c.pin = PLANNER_PIN_OWN_CHAIN;
    c.history = &h;
    unfit_middle("real-time faults only and crashed here", c, &s, PLANNER_REASON_HISTORY_CRASHED, "history-crashed");
}

/* the pins are read only while require_pins is on, the history always: a quarantine needs no pin */
static void the_history_is_read_without_require_pins(void)
{
    planner_settings_t s = settings();
    planner_history_t h = hist(1, 0, PLANNER_COST_UNKNOWN);
    planner_member_t c = member(3);

    s.require_pins = 0;
    c.history = &h;
    unfit_middle("crashed, no pins read", c, &s, PLANNER_REASON_HISTORY_CRASHED, "history-crashed");
}

/* a plan with the member left out of the middle keeps the order: A B C D E with C crashed is [A B] [C] [D E], and the
 * members next to it say nothing, as for any unfit member */
static void a_crashed_member_leaves_its_neighbours_in_their_segments(void)
{
    planner_settings_t s = settings();
    planner_history_t h = hist(1, 0, PLANNER_COST_UNKNOWN);
    planner_member_t m[5] = { member(1), member(2), member(3), member(4), member(5) };
    planner_plan_t p;

    m[1].history = &h;
    CHECK(plan(&s, m, 5, &p) == 0 && !strcmp(segments(m, &p), "1;2;3,4,5"), "the second one alone: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p), "1:no-neighbour,2:history-crashed"), "the reasons: %s", reasons(m, &p));
}

/* the cost of a member is the larger of what plugin-qualify measured and what the plugin did alone on this machine */
static void a_member_costs_the_larger_of_its_qualified_cost_and_its_solo_cost(void)
{
    planner_settings_t s = settings();
    planner_history_t heavy = hist(0, 0, 0.5), light = hist(0, 0, 0.0625);
    planner_member_t m[3] = { costed(1, 0.25), costed(2, 0.25), costed(3, 0.25) };
    planner_plan_t p;

    s.deadline = 0.875;
    CHECK(fabs(planner_figure(m, 3) - 0.75) < 1e-9 && plan(&s, m, 3, &p) == 0 && !strcmp(reasons(m, &p), "-"),
          "0.75 fits 0.875: %s", reasons(m, &p));
    m[1].history = &heavy;
    CHECK(fabs(planner_figure(m, 3) - 1.0) < 1e-9, "the second counts 0.5, not 0.25: %.4f", planner_figure(m, 3));
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3") && !strcmp(reasons(m, &p), "3:deadline-over"),
          "and the third passes the deadline, in one segment: %s %s", segments(m, &p), reasons(m, &p));
    m[1].history = &light;
    CHECK(fabs(planner_figure(m, 3) - 0.75) < 1e-9, "a solo cost under the qualified one does not lower it: %.4f", planner_figure(m, 3));
}

/* a plugin whose qualification nobody has can still be known by the machine it runs on */
static void a_solo_cost_stands_for_a_cost_nobody_qualified(void)
{
    planner_settings_t s = settings();
    planner_history_t known = hist(0, 0, 0.5);
    planner_member_t m[3] = { costed(1, 0.25), unknown(2), costed(3, 0.25) };
    planner_plan_t p;

    s.deadline = 0.875;
    m[1].history = &known;
    CHECK(fabs(planner_figure(m, 3) - 1.0) < 1e-9, "0.25 + 0.5 + 0.25: %.4f", planner_figure(m, 3));
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3") && !strcmp(reasons(m, &p), "3:deadline-over"),
          "over 0.875 on the third, and the member is no longer an assumption: %s %s", segments(m, &p), reasons(m, &p));
    s.deadline = 0.4;
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3"), "no cut for a cost, whatever the deadline: %s", segments(m, &p));
    CHECK(p.reason[1] == PLANNER_REASON_DEADLINE_OVER && p.reason[2] == PLANNER_REASON_DEADLINE_OVER,
          "deadline-over from the solo cost: %s", reasons(m, &p));
}

/* it is also what the median of an unknown member is made from */
static void the_solo_cost_of_a_member_enters_the_median_of_the_unknown_ones(void)
{
    planner_settings_t s = settings();
    planner_history_t known = hist(0, 0, 0.5);
    planner_member_t m[3] = { costed(1, 0.125), unknown(2), unknown(3) };
    planner_plan_t p;

    m[0].history = &known;
    s.deadline = 1.4;
    /* the first counts 0.5 (not 0.125); the unknown ones count 0.5 each: 1.5 is over 1.4 on the third */
    CHECK(fabs(planner_figure(m, 3) - 1.5) < 1e-9, "%.4f", planner_figure(m, 3));
    CHECK(plan(&s, m, 3, &p) == 0 && !strcmp(segments(m, &p), "1,2,3") && !strcmp(reasons(m, &p), "2:cost-assumed,3:deadline-over"),
          "%s %s", segments(m, &p), reasons(m, &p));
}

/* a plan made without the history says so, of every member that has nothing harder to say */
static void history_unavailable_is_said_of_every_member_with_nothing_harder_to_say(void)
{
    planner_settings_t s = settings();
    planner_member_t m[5] = { member(1), unknown(2), member(3), member(4), member(5) };
    planner_plan_t p;

    s.history_unavailable = 1;
    m[2].pin = PLANNER_PIN_ISOLATED;
    CHECK(plan(&s, m, 5, &p) == 0 && !strcmp(segments(m, &p), "1,2;3;4,5"), "the segments: %s", segments(m, &p));
    CHECK(!strcmp(reasons(m, &p),
                  "1:history-unavailable,2:history-unavailable,3:verdict-isolated,4:history-unavailable,5:history-unavailable"),
          "the members that share say it, in place of cost-assumed: %s", reasons(m, &p));
    CHECK(plan(&s, m, 1, &p) == 0 && !strcmp(reasons(m, &p), "1:history-unavailable"), "a lone member too: %s", reasons(m, &p));
}

/* with the history gone the plan is the pins' and the costs': the segments are those of a plugin with no history */
static void a_plan_without_the_history_has_the_segments_of_a_plan_with_none(void)
{
    planner_settings_t s = settings();
    planner_member_t m[6] = { costed(1, 0.2), member(2), costed(3, 0.3), costed(4, 0.35), member(5), costed(6, 0.1) };
    planner_plan_t on, off;
    int k;

    for (k = 0; k < 6; k++)
        m[k].chain_members = 3;
    s.deadline = 0.7;
    m[1].pin = PLANNER_PIN_ISOLATED;
    CHECK(plan(&s, m, 6, &on) == 0, "planned with the history");
    s.history_unavailable = 1;
    CHECK(plan(&s, m, 6, &off) == 0, "planned without it");
    CHECK(on.nseg == off.nseg && !memcmp(on.seg_len, off.seg_len, sizeof(int) * (size_t)on.nseg), "the segments are the same");
    CHECK(!strcmp(segments(m, &on), "1;2;3,4,5;6"), "and they are the worked ones: %s", segments(m, &on));
}

static void the_same_members_with_a_history_give_the_same_bytes(void)
{
    planner_settings_t s = settings();
    planner_history_t crashed = hist(1, 0, PLANNER_COST_UNKNOWN), slow = hist(0, 0, 0.4), bad = hist(0, 1, 0.1);
    planner_member_t a[6] = { costed(10, 0.2), member(11), costed(12, 0.3), costed(13, 0.35), member(14), costed(15, 0.1) };
    planner_plan_t first, again;
    char seg[128], why[256], seg2[128], why2[256];
    int round;

    s.deadline = 0.8;
    a[1].history = &crashed;
    a[3].history = &slow;
    a[4].history = &bad;
    s.history_unavailable = 0;
    CHECK(planner_plan(&s, a, 6, &first) == 0, "planned");
    planner_format_segments(a, &first, seg, sizeof(seg));
    planner_format_reasons(a, &first, 0, why, sizeof(why));
    for (round = 0; round < 20; round++)
    {
        memset(&again, round % 2 ? 0xff : 0x5a, sizeof(again));
        CHECK(planner_plan(&s, a, 6, &again) == 0, "planned again");
        planner_format_segments(a, &again, seg2, sizeof(seg2));
        planner_format_reasons(a, &again, 0, why2, sizeof(why2));
        CHECK(!strcmp(seg, seg2) && !strcmp(why, why2), "round %d: '%s' '%s' against '%s' '%s'", round, seg, why, seg2, why2);
    }
    CHECK(!strcmp(seg, "10;11;12,13;14;15") && !strcmp(why, "10:no-neighbour,11:history-crashed,14:history-xruns,15:no-neighbour"),
          "and the plan is the worked one: %s (%s)", seg, why);
}

/* ---------------------------------------------------------------- the packer (slice (b)) */

/* a client of the CLAP program's class, type set "strip", a small known cost */
static planner_client_t client(int id)
{
    planner_client_t c = { id, "omx-clap-host", 0.01, 0, 0, 0, "strip" };

    return c;
}

static planner_pack_settings_t pack_settings(void)
{
    planner_pack_settings_t s = { PHD_WORKER_CHAINS_CEILING, 0 };

    return s;
}

/* the clients of worker w, as a bit set over the first 64 clients */
static unsigned long long held(const planner_pack_t *p, int n, int w)
{
    unsigned long long set = 0;
    int k;

    for (k = 0; k < n && k < 64; k++)
        if (p->worker[k] == w)
            set |= 1ULL << k;
    return set;
}

static int count_in(const planner_pack_t *p, int n, int w)
{
    int k, c = 0;

    for (k = 0; k < n; k++)
        c += p->worker[k] == w;
    return c;
}

static void pack_24_strip_channels_take_3_workers_never_1(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t c[24];
    planner_pack_t p;
    int k;

    for (k = 0; k < 24; k++)
        c[k] = client(k + 1);
    CHECK(planner_pack(&s, c, 24, &p) == 0, "pack refused");
    CHECK(p.nworker == 3, "24 chains under a ceiling of %d: %d workers, want 3", PHD_WORKER_CHAINS_CEILING, p.nworker);
    for (k = 0; k < 3; k++)
        CHECK(count_in(&p, 24, k) == PHD_WORKER_CHAINS_CEILING, "worker %d holds %d", k, count_in(&p, 24, k));
}

static void pack_a_client_with_crash_history_is_alone(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t c[4] = { client(1), client(2), client(3), client(4) };
    planner_pack_t p;

    c[2].crashed = 1;
    CHECK(planner_pack(&s, c, 4, &p) == 0, "pack refused");
    CHECK(p.nworker == 2, "%d workers, want 2: the crashed one alone, the three others together", p.nworker);
    CHECK(count_in(&p, 4, p.worker[2]) == 1, "the crashed client shares its worker");
    CHECK(p.worker[0] == p.worker[1] && p.worker[1] == p.worker[3], "the three others are split");
}

static void pack_pinned_and_isolated_clients_are_alone(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t c[4] = { client(1), client(2), client(3), client(4) };
    planner_pack_t p;

    c[0].pinned = 1;
    c[3].isolated = 1;
    CHECK(planner_pack(&s, c, 4, &p) == 0, "pack refused");
    CHECK(p.nworker == 3, "%d workers, want 3", p.nworker);
    CHECK(count_in(&p, 4, p.worker[0]) == 1, "the pinned client shares its worker");
    CHECK(count_in(&p, 4, p.worker[3]) == 1, "the isolated client shares its worker");
    CHECK(p.worker[1] == p.worker[2], "the two movable clients are split");
}

static void pack_never_mixes_classes(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t c[4] = { client(1), client(2), client(3), client(4) };
    planner_pack_t p;

    c[1].klass = "mod-host";
    c[3].klass = "mod-host";
    CHECK(planner_pack(&s, c, 4, &p) == 0, "pack refused");
    CHECK(p.nworker == 2, "%d workers, want 2", p.nworker);
    CHECK(p.worker[0] == p.worker[2] && p.worker[1] == p.worker[3] && p.worker[0] != p.worker[1],
          "the classes are mixed");
}

static void pack_one_type_set_per_worker_when_each_fills_one(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t c[16];
    planner_pack_t p;
    int k;

    for (k = 0; k < 16; k++)
    {
        c[k] = client(k + 1);
        c[k].types = k % 2 ? "reverb" : "strip";
    }
    CHECK(planner_pack(&s, c, 16, &p) == 0, "pack refused");
    CHECK(p.nworker == 2, "%d workers, want 2", p.nworker);
    for (k = 2; k < 16; k++)
        CHECK(p.worker[k] == p.worker[k % 2], "client %d is not with its type set", k);
}

static void pack_the_cost_limit_opens_a_worker(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t c[4] = { client(1), client(2), client(3), client(4) };
    planner_pack_t p;
    int k;

    s.worker_cost_max = 0.5;
    for (k = 0; k < 4; k++)
        c[k].cost = 0.3;
    CHECK(planner_pack(&s, c, 4, &p) == 0, "pack refused");
    CHECK(p.nworker == 4, "four clients of 0.3 under 0.5: %d workers, want 4", p.nworker);
    for (k = 0; k < 4; k++)
        c[k].cost = k < 2 ? 0.2 : PLANNER_COST_UNKNOWN;
    CHECK(planner_pack(&s, c, 4, &p) == 0, "pack refused");
    CHECK(p.nworker == 1, "0.2 + 0.2 and two unknown under 0.5: %d workers, want 1", p.nworker);
}

static void pack_refuses_what_it_cannot_pack(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t c[1] = { client(1) };
    planner_pack_t p;

    CHECK(planner_pack(&s, c, 0, &p) == -1, "no clients is packed");
    CHECK(planner_pack(&s, c, PLANNER_CLIENTS_MAX + 1, &p) == -1, "too many clients are packed");
    s.chains_ceiling = 0;
    CHECK(planner_pack(&s, c, 1, &p) == -1, "a ceiling of 0 is packed");
}

/* a tiny generator of its own: the property test must give the same cases on every libc */
static unsigned long long g_pack_seed;

static unsigned pack_rand(void)
{
    g_pack_seed = g_pack_seed * 6364136223846793005ULL + 1442695040888963407ULL;
    return (unsigned)(g_pack_seed >> 33);
}

/* the grouping of a pack written as, per client, the smallest index of a client in its worker: equal for equal groups */
static void grouping_of(const planner_pack_t *p, int n, int *g)
{
    int k, j;

    for (k = 0; k < n; k++)
        for (j = 0; j <= k; j++)
            if (p->worker[j] == p->worker[k])
            {
                g[k] = j;
                break;
            }
}

static void pack_invariants_property(void)
{
    static const char *klass[] = { "omx-clap-host", "mod-host" };
    static const char *types[] = { "strip", "reverb", "delay", NULL };
    int seed;

    for (seed = 1; seed <= 10000; seed++)
    {
        planner_pack_settings_t s = pack_settings();
        planner_client_t c[40], r[40];
        planner_pack_t p, q;
        int n, k, j, w, g1[40], g2[40], map[40];
        double sum;

        g_pack_seed = (unsigned long long)seed;
        n = 1 + (int)(pack_rand() % 40);
        s.chains_ceiling = 1 + (int)(pack_rand() % 9);
        s.worker_cost_max = pack_rand() % 3 ? 0 : 0.2 + (pack_rand() % 80) / 100.0;
        for (k = 0; k < n; k++)
        {
            c[k] = client(k + 1);
            c[k].klass = klass[pack_rand() % 2];
            c[k].types = types[pack_rand() % 4];
            c[k].cost = pack_rand() % 5 ? (pack_rand() % 30) / 100.0 : PLANNER_COST_UNKNOWN;
            c[k].crashed = pack_rand() % 10 == 0;
            c[k].pinned = pack_rand() % 15 == 0;
            c[k].isolated = pack_rand() % 15 == 0;
        }
        CHECK(planner_pack(&s, c, n, &p) == 0, "seed %d: pack refused", seed);
        for (w = 0; w < p.nworker; w++)
        {
            int in = count_in(&p, n, w), first = -1;

            CHECK(in > 0, "seed %d: worker %d is empty", seed, w);
            CHECK(in <= s.chains_ceiling, "seed %d: worker %d holds %d over the ceiling %d", seed, w, in,
                  s.chains_ceiling);
            sum = 0;
            for (k = 0; k < n; k++)
            {
                if (p.worker[k] != w)
                    continue;
                if (first < 0)
                    first = k;
                CHECK(!strcmp(c[k].klass, c[first].klass), "seed %d: worker %d mixes classes", seed, w);
                CHECK(!(c[k].crashed || c[k].pinned || c[k].isolated) || in == 1,
                      "seed %d: client %d (crashed %d pinned %d isolated %d) shares worker %d", seed, c[k].id,
                      c[k].crashed, c[k].pinned, c[k].isolated, w);
                if (c[k].cost > 0)
                    sum += c[k].cost;
            }
            CHECK(!s.worker_cost_max || in == 1 || sum <= s.worker_cost_max + 1e-9,
                  "seed %d: worker %d costs %.2f over %.2f", seed, w, sum, s.worker_cost_max);
        }
        /* the same clients in reverse give the same grouping */
        for (k = 0; k < n; k++)
            r[k] = c[n - 1 - k];
        CHECK(planner_pack(&s, r, n, &q) == 0, "seed %d: reversed pack refused", seed);
        for (k = 0; k < n; k++)
            map[k] = q.worker[n - 1 - k];
        memcpy(q.worker, map, sizeof(int) * n);
        grouping_of(&p, n, g1);
        grouping_of(&q, n, g2);
        for (k = 0; k < n; k++)
            CHECK(g1[k] == g2[k], "seed %d: client %d is grouped otherwise in reverse", seed, c[k].id);
        (void)j;
        (void)held;
    }
}

static void pack_admits_never_joins_a_worker_with_crash_history(void)
{
    planner_pack_settings_t s = pack_settings();
    planner_client_t w = client(1), x = client(2);

    CHECK(planner_pack_admits(&s, &w, 1, 0, &x), "a worker with room refuses a client like it");
    w.crashed = 1;
    CHECK(!planner_pack_admits(&s, &w, 1, 0, &x), "a worker running a plugin with crash history admits another chain");
    w.crashed = 0;
    x.crashed = 1;
    CHECK(!planner_pack_admits(&s, &w, 1, 0, &x), "a client with crash history joins a worker");
    x.crashed = 0;
    CHECK(!planner_pack_admits(&s, &w, s.chains_ceiling, 0, &x), "a full worker admits one more");
}

static const struct { const char *name; void (*fn)(void); } g_tests[] = {
#define T(f) { #f, f }
    T(the_reasons_are_the_words_of_the_declaration),
    T(refused_leaves_the_member_alone),
    T(no_pin_under_strict_leaves_the_member_alone),
    T(no_verdict_leaves_the_member_alone),
    T(a_pin_that_is_gone_under_first_use_has_no_verdict),
    T(verdict_isolated_leaves_the_member_alone),
    T(an_own_chain_verdict_shares_the_segment_of_its_neighbours),
    T(format_world_leaves_the_member_alone),
    T(no_cost_leaves_a_member_alone),
    T(a_figure_at_the_deadline_is_not_over),
    T(deadline_zero_is_no_deadline),
    T(format_mixed_starts_a_new_segment),
    T(group_full_starts_a_new_segment),
    T(no_chain_members_is_no_limit),
    T(no_cost_cuts_a_segment),
    T(the_figure_adds_the_medians_and_the_peaks_by_their_squares),
    T(a_member_with_a_cost_and_no_median_counts_its_whole_cost),
    T(a_member_of_unknown_cost_counts_as_the_median_of_its_segment),
    T(the_median_of_an_even_number_is_the_mean_of_the_middle_two),
    T(a_figure_counts_more_members_than_one_plan_holds),
    T(members_of_unknown_cost_alone_in_a_segment_count_for_nothing),
    T(cost_assumed_is_said_of_a_member_that_joined_on_an_assumption),
    T(no_neighbour_is_said_of_a_member_alone_for_the_members_around_it),
    T(a_refused_plan_gives_every_member_the_refusal),
    T(the_first_rule_that_matches_decides),
    T(format_mixed_comes_before_group_full),
    T(without_require_pins_no_pin_is_read),
    T(under_strict_a_pin_without_a_verdict_shares),
    T(a_plan_of_unfit_members_is_all_segments_of_one),
    T(the_plan_keeps_the_signal_order),
    T(a_plan_of_no_member_or_too_many_is_refused),
    T(the_text_of_a_plan_is_the_one_the_bench_parses),
    T(no_reason_is_a_dash),
    T(the_same_members_give_the_same_bytes),
    T(history_crashed_leaves_the_member_alone),
    T(history_xruns_leaves_the_member_alone),
    T(a_history_that_marks_nothing_changes_nothing),
    T(history_crashed_comes_before_history_xruns),
    T(the_pin_rules_come_before_the_history_rules),
    T(the_history_rules_come_before_the_deadline),
    T(the_history_is_read_without_require_pins),
    T(a_crashed_member_leaves_its_neighbours_in_their_segments),
    T(a_member_costs_the_larger_of_its_qualified_cost_and_its_solo_cost),
    T(a_solo_cost_stands_for_a_cost_nobody_qualified),
    T(the_solo_cost_of_a_member_enters_the_median_of_the_unknown_ones),
    T(history_unavailable_is_said_of_every_member_with_nothing_harder_to_say),
    T(a_plan_without_the_history_has_the_segments_of_a_plan_with_none),
    T(the_same_members_with_a_history_give_the_same_bytes),
    T(planner_sibling_reads_the_edge),
    T(parallel_members_are_never_chained),
    T(serial_members_still_share_one_segment),
    T(a_diamond_keeps_its_serial_path_and_cuts_the_branch),
    T(an_instrument_heads_the_chain_of_its_effects),
    T(two_instruments_are_two_segments),
    T(the_first_member_is_never_a_sibling),
    T(a_siblings_cost_is_never_added_to_another_segment),
    T(a_sibling_after_a_lone_member_says_sibling),
    T(the_alone_rules_come_before_sibling),
    T(sibling_comes_before_format_mixed),
    T(siblings_never_share_a_segment_property),
    T(pack_24_strip_channels_take_3_workers_never_1),
    T(pack_a_client_with_crash_history_is_alone),
    T(pack_pinned_and_isolated_clients_are_alone),
    T(pack_never_mixes_classes),
    T(pack_one_type_set_per_worker_when_each_fills_one),
    T(pack_the_cost_limit_opens_a_worker),
    T(pack_refuses_what_it_cannot_pack),
    T(pack_invariants_property),
    T(pack_admits_never_joins_a_worker_with_crash_history),
#undef T
};

int main(int argc, char **argv)
{
    size_t n, ran = 0;
    int bad = 0;

    for (n = 0; n < sizeof(g_tests) / sizeof(g_tests[0]); n++)
    {
        if (argc > 1 && strcmp(argv[1], g_tests[n].name))
            continue;
        g_failed = 0;
        g_tests[n].fn();
        ran++;
        if (g_failed)
            bad++;
        else
            printf("ok   %s\n", g_tests[n].name);
    }
    if (!ran)
    {
        fprintf(stderr, "no test named %s\n", argc > 1 ? argv[1] : "");
        return 2;
    }
    printf("planner tests %s (%zu run, %d failed)\n", bad ? "FAILED" : "ok", ran, bad);
    return bad ? 1 : 0;
}
