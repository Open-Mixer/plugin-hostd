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

/* Everything this tree generates from <plugin-hostd/protocol.h> (plugin-hostd-protocol's), compiled against it, so the
 * values are the header's own; the protocol's JSON is plugin-hostd-protocol's, written by its own generator:
 *
 *   protocol-gen regions       the name of every region, one per line
 *   protocol-gen probe-schema TEMPLATE   TEMPLATE on stdout with each @PHD_PROBE_...@ token replaced by that list of the header,
 *                              and each @PROBE_<ITEM>@ / @MACHINE_<ITEM>@ / @QUALIFICATION_<ITEM>@ token by the words of that item of the domain
 *   protocol-gen probe-protocol TEMPLATE   the protocol document (probe-protocol.json): TEMPLATE on stdout with its name
 *                              and version from the header, and the grid's rates and quanta from omx-dsp's
 *                              ORACLE_FLOOR_RATES and omx-contract's STANDARD_QUANTA, so no figure of it is typed by hand
 *   protocol-gen splice FILE   FILE on stdout with every generated region replaced; a region is the lines between
 *                              "BEGIN GENERATED protocol:<name>" and "END GENERATED protocol:<name>" */

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <omxcontract/omx_contract_limits.h>
#include <omxdsp/omxdsp_definitions.h>
#include <plugin-hostd/protocol.h>
#include "domain_words.h"
#include "machine.h"
#include "probe_words.h"
#include "qualification_words.h"

/* The parameter scales are omx-contract's PARAM_SCALES, whose words the contract declares for this protocol: the same
 * ids in the same order, or nothing generated from the header builds. The contract renders an id as its word in
 * capitals, which scales_are_the_contracts() checks of every word at run time. */
enum {
#define X(id, name, meaning) PHD_SCALE_AT_##id,
    PHD_PARAM_SCALES(X)
#undef X
    PHD_SCALE_COUNT
};
#define X(id, name, meaning) \
    _Static_assert((int)PHD_SCALE_AT_##id == (int)OMX_PARAM_SCALES_##id, "PHD_PARAM_SCALES: " #id " is not where omx-contract's PARAM_SCALES has it");
PHD_PARAM_SCALES(X)
#undef X
_Static_assert((unsigned)PHD_SCALE_COUNT == OMX_PARAM_SCALES_COUNT, "PHD_PARAM_SCALES: not as many scales as omx-contract's PARAM_SCALES");

static int scales_are_the_contracts(void)
{
    int ok = 1;
    size_t n;

#define X(id, name, meaning) \
    for (n = 0; n <= strlen(name); n++) \
        if (toupper((unsigned char)name[n]) != #id[n]) \
        { \
            fprintf(stderr, "protocol-gen: PHD_PARAM_SCALES: the word \"%s\" is not omx-contract's PARAM_SCALES id " #id "\n", name); \
            ok = 0; \
            break; \
        }
    PHD_PARAM_SCALES(X)
#undef X
    return ok;
}

#define PATH_MAX_DOC 512

/* a JSON string, for the probe schema's lists */
static void jstr(const char *s)
{
    putchar('"');
    for (; *s; s++)
    {
        if (*s == '"' || *s == '\\')
            putchar('\\');
        putchar(*s);
    }
    putchar('"');
}

/* ---------------------------------------------------------------- regions */

/* one cell of a markdown table: a '|' inside it must not end the cell */
static void cell(const char *s)
{
    for (; *s; s++)
    {
        if (*s == '|')
            putchar('\\');
        putchar(*s);
    }
}

static void row(const char *first, const char *second, const char *third, const char *fourth)
{
    putchar('|');
    cell(first);
    putchar('|');
    cell(second);
    putchar('|');
    cell(third);
    if (fourth)
    {
        putchar('|');
        cell(fourth);
    }
    printf("|\n");
}

/* a key the protocol still declares and the daemon no longer reads: the qualification store is read through
 * libplugin-qualification-db, which takes no directory from the settings, so the key is accepted and does nothing, and the
 * documents do not name it. The protocol drops the declaration; the entry here goes with it. */
static int ignored_key(const char *key)
{
    return !strcmp(key, "qualification_dir");
}

static void region_config(void)
{
    char buffer[PATH_MAX_DOC];

    row(" key ", " default ", " meaning ", NULL);
    printf("|---|---|---|\n");
#define X(key, size, def, env, meaning) \
    if (!ignored_key(#key)) \
    { \
        if (*(env)) \
            snprintf(buffer, sizeof(buffer), " `$" env "`, else `%s` ", def); \
        else \
            snprintf(buffer, sizeof(buffer), " `%s` ", def); \
        row(" `" #key "` ", buffer, " " meaning " ", NULL); \
    }
    PHD_CONF_STRINGS(X)
#undef X
#define X(key, def, unit, meaning) \
    snprintf(buffer, sizeof(buffer), " %d %s ", def, unit); \
    row(" `" #key "` ", buffer, " " meaning " ", NULL);
    PHD_CONF_INTS(X)
#undef X
}

static void region_constants(void)
{
    char buffer[PATH_MAX_DOC];

    row(" name ", " value ", " meaning ", NULL);
    printf("|---|---|---|\n");
#define X(name, value, unit, meaning) \
    snprintf(buffer, sizeof(buffer), " %d %s ", value, unit); \
    row(" `" #name "` ", buffer, " " meaning " ", NULL);
    PHD_CONSTANTS(X)
#undef X
}

/* the host verb table: a row per verb, a column per profile */
static void region_host_verbs(void)
{
    printf("| verb | sent by");
#define X(id, name, meaning) printf(" | %s", name);
    PHD_HOST_PROFILES(X)
#undef X
    printf(" |\n|---|---");
#define X(id, name, meaning) printf("|---");
    PHD_HOST_PROFILES(X)
#undef X
    printf("|\n");
#define X(name, source, lv2, clap, console, zynthian) \
    printf("| `%s` | %s | %s | %s | %s | %s |\n", name, PHD_HOST_VERB_SOURCE_##source, PHD_LEVEL_##lv2, PHD_LEVEL_##clap, \
           PHD_LEVEL_##console, PHD_LEVEL_##zynthian);
    PHD_HOST_VERBS(X)
#undef X
    printf("\nThe profiles: ");
    {
        const char *sep = "";
#define X(id, name, meaning) printf("%s`%s`, %s", sep, name, meaning); sep = "; ";
        PHD_HOST_PROFILES(X)
#undef X
    }
    printf(". `%s` is answered as its grammar says; `%s` is answered, or refused with -902, and never misread; `%s` "
           "is refused on purpose, and no client of the profile may need it.\n", PHD_LEVEL_REQUIRED, PHD_LEVEL_OPTIONAL,
           PHD_LEVEL_ABSENT);
}

static void region_placement(void)
{
    printf("The placement of an `add` is `%s`. `%s` is a worker for that instance alone; `%s<name>` is the pool's worker, "
           "opened on first use and capped by `%s`, and a full pool opens `<name>%s2`, `<name>%s3`, and so on; `%s` is "
           "the policy of `%s`. A pool name matches `%s`.\n",
           PHD_PLACEMENT_SYNTAX, PHD_PLACE_OWN, PHD_PLACE_POOL_PREFIX, OMX_VERB_POOL_CONFIG, PHD_POOL_SIBLING_SEPARATOR,
           PHD_POOL_SIBLING_SEPARATOR, PHD_PLACE_DEFAULT, OMX_VERB_POLICY_SET, PHD_POOL_NAME_PATTERN);
}

static void region_verbs(void)
{
    const char *sep = "";
    char args[PATH_MAX_DOC], reply[PATH_MAX_DOC];

    row(" verb ", " arguments ", " reply ", " meaning ");
    printf("|---|---|---|---|\n");
#define X(id, name, arguments, rep, meaning) \
    snprintf(args, sizeof(args), *(arguments) ? " `%s` " : " none ", arguments); \
    snprintf(reply, sizeof(reply), " `%s` ", rep); \
    row(" `" name "` ", args, reply, " " meaning " ");
    PHD_VERBS(X)
#undef X
    printf("\nA `<state>` is ");
#define X(id, name, meaning) printf("%s`%s` (%s)", sep, name, meaning); sep = ", ";
    PHD_WORKER_STATES(X)
#undef X
    printf(".\n");
}

static void region_instance_verbs(void)
{
    const char *sep = "";
    char args[PATH_MAX_DOC], reply[PATH_MAX_DOC];

    row(" verb ", " arguments ", " reply ", " meaning ");
    printf("|---|---|---|---|\n");
#define X(id, name, arguments, rep, ledger, meaning) \
    snprintf(args, sizeof(args), " `%s` ", arguments); \
    snprintf(reply, sizeof(reply), " `%s` ", rep); \
    row(" `" name "` ", args, reply, " " meaning " ");
    PHD_INSTANCE_VERBS(X)
#undef X
    printf("\nThe ledger keeps the latest ");
#define X(id, name, arguments, rep, ledger, meaning) \
    if (PHD_LEDGER_##ledger == PHD_LEDGER_REPLACE) { printf("%s`%s`", sep, name); sep = ", "; }
    PHD_INSTANCE_VERBS(X)
#undef X
    printf(" of an instance and replays it after the add; the others are never replayed. A `<scale>` is ");
    sep = "";
#define X(id, name, meaning) printf("%s`%s` (%s)", sep, name, meaning); sep = ", ";
    PHD_PARAM_SCALES(X)
#undef X
    printf(". A string word is at most %d bytes of UTF-8 with no control character.\n", PHD_STRING_MAX);
}

static void region_errors(void)
{
    char code[PATH_MAX_DOC];

    row(" code ", " name ", " meaning ", NULL);
    printf("|---|---|---|\n");
#define X(id, resp, meaning) \
    snprintf(code, sizeof(code), " `%d` ", resp); \
    row(code, " `" #resp "` ", " " meaning " ", NULL);
    PHD_ERRORS(X)
#undef X
}

static void region_events(void)
{
    char fields[PATH_MAX_DOC];

    row(" event ", " fields ", " meaning ", NULL);
    printf("|---|---|---|\n");
#define X(name, fld, meaning) \
    snprintf(fields, sizeof(fields), " `%s` ", fld); \
    row(" `" name "` ", fields, " " meaning " ", NULL);
    PHD_EVENTS(X)
#undef X
}

static void region_pin_limits(void)
{
#define X(id, meaning) printf("- %s.\n", meaning);
    PHD_PIN_LIMITS(X)
#undef X
}

static void roff_escape(const char *s);

static void region_relay(void)
{
    printf("Every worker is started as `<program> %s`.\n\n", PHD_WORKER_ARGUMENTS);
#define X(id, meaning) printf("- %s.\n", meaning);
    PHD_RELAY(X)
#undef X
}

static void region_host_settings(void)
{
#define X(id, meaning) printf("- %s.\n", meaning);
    PHD_HOST_SETTINGS(X)
#undef X
}

static void region_man_host_settings(void)
{
#define X(id, meaning) printf(".IP \\(bu 2\n"); roff_escape(meaning); printf(".\n");
    PHD_HOST_SETTINGS(X)
#undef X
}

static void region_man_relay(void)
{
#define X(id, meaning) printf(".IP \\(bu 2\n"); roff_escape(meaning); printf(".\n");
    PHD_RELAY(X)
#undef X
}

static void region_readiness(void)
{
    printf("It prints `%s` once both ports accept.\n", PHD_READY_LINE);
}

/* what instance_info answers for an instance held bypassed (R-112): every word and code from the declaration */
static void region_held_instance(void)
{
    printf("While an instance is held, `%s` answers its true state, `resp 0 %s 0 %s 0 0` while its check runs and "
           "`resp 0 %s 0 %s 0 0` once the check refused it (the protocol's `instance_states`), never a dead worker's "
           "`%d`: a controller that connects after `%s` asks and reads it.\n",
           OMX_VERB_INSTANCE_INFO, PHD_WORD_NONE, PHD_INSTANCE_STATE_NO_VERDICT, PHD_WORD_NONE, PHD_PIN_VERDICT_REFUSED,
           OMX_REPLY_PLUGIN_HOSTD_WORKER_SPAWN_RESP, PHD_EVENT_QUALIFY_REQUESTED);
}

static void region_worker_ready(void)
{
    printf("- print a line ending `%s` on stdout once its socket accepts;\n", PHD_WORKER_READY_MARKER);
}

static void roff_escape(const char *s)
{
    for (; *s; s++)
    {
        if (*s == '-')
            putchar('\\');
        putchar(*s);
    }
}

static void region_man_keys(void)
{
    const char *sep = "";

    printf(".RI \\(dq key \" value\" \\(dq\nper line: ");
#define X(key, size, def, env, meaning) if (!ignored_key(#key)) { printf("%s" #key, sep); sep = ", "; }
    PHD_CONF_STRINGS(X)
#undef X
#define X(key, def, unit, meaning) printf("%s" #key, sep); sep = ", ";
    PHD_CONF_INTS(X)
#undef X
    printf(".\n");
}

/* the directories of what an add gathers: each key with its default, and what the daemon does with them */
static void region_man_dirs(void)
{
    char buffer[256];

#define X(key, size, def, env, meaning) \
    if (!strcmp(#key, "descriptor_dir")) \
    { \
        printf(".TP\n.B " #key "\n"); \
        roff_escape(meaning); \
        printf(".\n"); \
        if (*(env)) \
            printf("The variable\n.B $" env "\nstands in for the empty default; the key in the settings file holds over it.\n"); \
    }
    PHD_CONF_STRINGS(X)
#undef X
    printf(".PP\nA missing directory is made, mode %04o, with its parents. One that cannot be made or written stops the "
           "daemon before it is ready: stderr names the key and the path with resp ", PHD_DIR_MODE);
    snprintf(buffer, sizeof(buffer), "%d", OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP);
    roff_escape(buffer);
    printf(".\n.PP\nThe answered\n.B add\nof a plugin whose files have no descriptor yet runs\n.I probe\n.B describe\n"
           "in a child of its own and files its stdout as\n.IR \"");
    roff_escape(PHD_DESCRIPTOR_NAME_SYNTAX);
    printf("\" ,\nwritten once; the add never waits for it.\n.B " OMX_VERB_DESCRIPTOR_GET "\n.I uri\n"
           "answers the file's path, or ");
    snprintf(buffer, sizeof(buffer), "%d (none), %d (the scan runs), %d (the scan wrote nothing)",
             OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP, OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_PENDING_RESP,
             OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_SCAN_FAILED_RESP);
    roff_escape(buffer);
    printf(".\nOnce the descriptor is in place the same scan runs\n.I probe\n.B panel\nand files the plugin's panel as\n"
           ".IR \"");
    roff_escape(PHD_PANEL_NAME_SYNTAX);
    printf("\" ,\nunder the descriptor's name;\n.B " OMX_VERB_PANEL_GET "\n.I uri\nanswers its path, with the same codes.\n");
}

static void region_man_ready(void)
{
    printf(".B ");
    roff_escape(PHD_READY_LINE);
    printf("\n");
}

static void region_man_pin_limits(void)
{
#define X(id, meaning) printf(".IP \\(bu 2\n"); roff_escape(meaning); printf(".\n");
    PHD_PIN_LIMITS(X)
#undef X
}

static void region_man_port(void)
{
    printf("Command port (default %d).\n", PHD_DEFAULT_COMMAND_PORT);
}

static const struct {
    const char *name;
    void (*emit)(void);
} REGIONS[] = {
    { "config", region_config }, { "constants", region_constants }, { "placement", region_placement },
    { "verbs", region_verbs }, { "instance-verbs", region_instance_verbs }, { "host-verbs", region_host_verbs }, { "errors", region_errors }, { "events", region_events },
    { "pin-limits", region_pin_limits }, { "man-pin-limits", region_man_pin_limits },
    { "readiness", region_readiness }, { "held-instance", region_held_instance }, { "worker-ready", region_worker_ready },
    { "man-keys", region_man_keys }, { "man-dirs", region_man_dirs }, { "man-ready", region_man_ready }, { "man-port", region_man_port },
    { "relay", region_relay }, { "man-relay", region_man_relay }, { "host-settings", region_host_settings },
    { "man-host-settings", region_man_host_settings },
};

static int splice(const char *path)
{
    char line[4096], name[64];
    FILE *file = fopen(path, "r");
    size_t n;
    int skipping = 0;

    if (!file)
    {
        perror(path);
        return 1;
    }
    while (fgets(line, sizeof(line), file))
    {
        const char *b = strstr(line, "BEGIN GENERATED protocol:"), *e = strstr(line, "END GENERATED protocol:");

        if (skipping)
        {
            if (!e)
                continue;
            skipping = 0;
        }
        else if (b)
        {
            b += strlen("BEGIN GENERATED protocol:");
            /* a name may hold '-': it ends at a space, a newline or the closing of a comment */
            for (n = 0; b[n] && b[n] != ' ' && b[n] != '\n' && n < sizeof(name) - 1; n++)
                name[n] = b[n];
            name[n] = '\0';
            for (n = 0; n < sizeof(REGIONS) / sizeof(*REGIONS); n++)
                if (!strcmp(name, REGIONS[n].name))
                    break;
            if (n == sizeof(REGIONS) / sizeof(*REGIONS))
            {
                fprintf(stderr, "%s: no generated region '%s'\n", path, name);
                return 1;
            }
            fputs(line, stdout);
            REGIONS[n].emit();
            skipping = 1;
            continue;
        }
        fputs(line, stdout);
    }
    fclose(file);
    if (skipping)
    {
        fprintf(stderr, "%s: a generated region is not closed\n", path);
        return 1;
    }
    return 0;
}

/* ---------------------------------------------------------------- probe output schema */

/* the code or name of each entry of a PHD_PROBE_* list: the second argument of X(id, code, meaning) */
static const char *const PROBE_LIMIT_NAMES[] = {
#define X(id, code, meaning) code,
    PHD_PROBE_LIMIT_NAMES(X)
#undef X
};
static const char *const PROBE_LIMIT_MECHANISMS[] = {
#define X(id, code, meaning) code,
    PHD_PROBE_LIMIT_MECHANISMS(X)
#undef X
};
static const char *const PROBE_LIMIT_CODES[] = {
#define X(id, code, meaning) code,
    PHD_PROBE_LIMIT_CODES(X)
#undef X
};
static const char *const PROBE_PROFILE_CODES[] = {
#define X(id, code, meaning) code,
    PHD_PROBE_PROFILE_CODES(X)
#undef X
};
static const char *const PROBE_RT_GRANTS[] = {
#define X(id, code, meaning) code,
    PHD_PROBE_RT_GRANTS(X)
#undef X
};
static const char *const PROBE_SCHED_POLICIES[] = {
#define X(id, code, meaning) code,
    PHD_PROBE_SCHED_POLICIES(X)
#undef X
};

#define PROBE_LIST(token, list) { "@" token "@", list, sizeof(list) / sizeof(*list) }

/* the items of the qualification domain the probe output shares: the token is the item's own name */
static const char *const QUALIFICATION_ITEMS[] = {
    "QUALIFICATION_MEASUREMENT_LATENCY_METHODS",
    "QUALIFICATION_MEASUREMENT_VOICE_BASES",
    "QUALIFICATION_RESOURCE_THREAD_SCHEDULING",
};
#define N_QUALIFICATION_ITEMS (sizeof(QUALIFICATION_ITEMS) / sizeof(*QUALIFICATION_ITEMS))

typedef struct
{
    const char *token;
    const char *const *codes;
    size_t count;
} probe_list_t;

/* the items of the machine domain (plugin-hostd's own) the probe output shares: the token is the item's own name */
static const char *const MACHINE_ITEMS[] = {
    "MACHINE_FAMILIES",
    "MACHINE_CORE_BANDS",
    "MACHINE_CLOCK_BANDS",
};
#define N_MACHINE_ITEMS (sizeof(MACHINE_ITEMS) / sizeof(*MACHINE_ITEMS))

/* the items of plugin-db's own domain the probe output shares: the address-format words of a plugin, owned by plugin-db
 * (its domain `plugin-db`, since 0.4.7), the token the item's own name */
#define PLUGIN_DB_DOMAIN "plugin-db"
static const char *const PLUGIN_DB_ITEMS[] = {
    "PLUGIN_DB_ADDRESS_FORMATS",
};
#define N_PLUGIN_DB_ITEMS (sizeof(PLUGIN_DB_ITEMS) / sizeof(*PLUGIN_DB_ITEMS))

/* the items of the probe domain (plugin-hostd's own) the probe output shares: the words a run writes */
static const char *const PROBE_ITEMS[] = {
    "PROBE_REASONS",
    "PROBE_OUTCOMES",
    "PROBE_STEPS",
    "PROBE_SIGNALS",
};
#define N_PROBE_ITEMS (sizeof(PROBE_ITEMS) / sizeof(*PROBE_ITEMS))

/* The words of items of a domain, read through the loader (OMX_CONTRACT_PATH: the generator's test entry, a ':' list whose
 * first directory holding the domain wins; else the installed directory): out[i] is the list of items[i], its token the
 * item's own name between '@'. One read for any domain, so another reader of a domain reuses it. Returns 0, or 1 after the
 * refusal (the domain, or an item it lacks, by name) is on stderr. */
static int domain_lists(const char *domain, const char *const *items, size_t n, probe_list_t *out,
                        char (*tokens)[96])
{
    omx_domain *d = NULL;
    char why[512];
    size_t i;

    if (domain_words_open(domain, getenv("OMX_CONTRACT_PATH"), &d, why, sizeof(why)) != 0)
    {
        fprintf(stderr, "protocol-gen: %s\n", why);
        return 1;
    }
    for (i = 0; i < n; i++)
    {
        const char **words;

        if (domain_words_list(d, items[i], &words, &out[i].count) != 0)
        {
            fprintf(stderr, "protocol-gen: %s: the domain %s has no item %s\n",
                    omx_domain_code(OMX_CONTRACT_CODE_ITEM_UNKNOWN), domain, items[i]);
            return 1;
        }
        snprintf(tokens[i], sizeof(tokens[i]), "@%s@", items[i]);
        out[i].token = tokens[i];
        out[i].codes = words;
    }
    return 0;
}

/* TEMPLATE on stdout with each @PHD_PROBE_...@ token replaced by the quoted codes of that list of the header, each
 * @MACHINE_<ITEM>@ token by the quoted words of that item of the machine domain and each @QUALIFICATION_<ITEM>@ token
 * by the quoted words of that item of the qualification domain and each @PLUGIN_DB_<ITEM>@ token by the
 * words of plugin-db's domain, so the schema's enumerations are the
 * declarations' own; each domain is read through the loader from OMX_CONTRACT_PATH (the generator's test entry: a ':'
 * list, the first directory holding it wins), else from the installed contract directory, and refused by name when it is
 * absent, invalid, too old or lacks an item; a token the template holds and the generator does not know is an error */
static int probe_schema(const char *path)
{
    probe_list_t LISTS[] = {
        PROBE_LIST("PHD_PROBE_LIMIT_NAMES", PROBE_LIMIT_NAMES),
        PROBE_LIST("PHD_PROBE_LIMIT_MECHANISMS", PROBE_LIMIT_MECHANISMS),
        PROBE_LIST("PHD_PROBE_LIMIT_CODES", PROBE_LIMIT_CODES),
        PROBE_LIST("PHD_PROBE_PROFILE_CODES", PROBE_PROFILE_CODES),
        PROBE_LIST("PHD_PROBE_RT_GRANTS", PROBE_RT_GRANTS),
        PROBE_LIST("PHD_PROBE_SCHED_POLICIES", PROBE_SCHED_POLICIES),
        { NULL, NULL, 0 }, { NULL, NULL, 0 }, { NULL, NULL, 0 }, { NULL, NULL, 0 }, { NULL, NULL, 0 },
        { NULL, NULL, 0 }, { NULL, NULL, 0 }, { NULL, NULL, 0 }, { NULL, NULL, 0 }, { NULL, NULL, 0 },
        { NULL, NULL, 0 },
    };
    /* the six lists of the headers, then one slot for each item of the domains below: a miscounted slot is a build error */
    _Static_assert(sizeof(LISTS) / sizeof(*LISTS) ==
                       6 + N_PROBE_ITEMS + N_MACHINE_ITEMS + N_QUALIFICATION_ITEMS + N_PLUGIN_DB_ITEMS,
                   "LISTS holds the six header lists and one slot for each item of the probe, machine, qualification and "
                   "plugin-db domains");
    char probe_tokens[N_PROBE_ITEMS][96];
    char machine_tokens[N_MACHINE_ITEMS][96];
    char qualification_tokens[N_QUALIFICATION_ITEMS][96];
    char plugin_db_tokens[N_PLUGIN_DB_ITEMS][96];
    size_t probe_first = sizeof(LISTS) / sizeof(*LISTS) - N_PLUGIN_DB_ITEMS - N_QUALIFICATION_ITEMS - N_MACHINE_ITEMS -
                         N_PROBE_ITEMS;
    size_t machine_first = sizeof(LISTS) / sizeof(*LISTS) - N_PLUGIN_DB_ITEMS - N_QUALIFICATION_ITEMS - N_MACHINE_ITEMS;
    size_t qualification_first = sizeof(LISTS) / sizeof(*LISTS) - N_PLUGIN_DB_ITEMS - N_QUALIFICATION_ITEMS;
    size_t plugin_db_first = sizeof(LISTS) / sizeof(*LISTS) - N_PLUGIN_DB_ITEMS;
    FILE *f;
    char line[512];

    if (domain_lists(PROBE_DOMAIN, PROBE_ITEMS, N_PROBE_ITEMS, LISTS + probe_first, probe_tokens) != 0 ||
        domain_lists(MACHINE_DOMAIN, MACHINE_ITEMS, N_MACHINE_ITEMS, LISTS + machine_first,
                     machine_tokens) != 0 ||
        domain_lists(QW_DOMAIN, QUALIFICATION_ITEMS, N_QUALIFICATION_ITEMS, LISTS + qualification_first,
                     qualification_tokens) != 0 ||
        domain_lists(PLUGIN_DB_DOMAIN, PLUGIN_DB_ITEMS, N_PLUGIN_DB_ITEMS, LISTS + plugin_db_first,
                     plugin_db_tokens) != 0)
        return 1;
    f = fopen(path, "r");
    if (f == NULL)
    {
        perror(path);
        return 1;
    }
    while (fgets(line, sizeof(line), f))
    {
        char *at = strchr(line, '@');
        size_t n;

        if (at == NULL)
        {
            fputs(line, stdout);
            continue;
        }
        for (n = 0; n < sizeof(LISTS) / sizeof(*LISTS); n++)
        {
            size_t k, len = strlen(LISTS[n].token);

            if (strncmp(at, LISTS[n].token, len))
                continue;
            fwrite(line, 1, (size_t)(at - line), stdout);
            for (k = 0; k < LISTS[n].count; k++)
            {
                printf("%s", k ? ", " : "");
                jstr(LISTS[n].codes[k]);
            }
            fputs(at + len, stdout);
            break;
        }
        if (n == sizeof(LISTS) / sizeof(*LISTS))
        {
            fprintf(stderr, "%s: no list of the headers is called %s", path, at);
            fclose(f);
            return 1;
        }
    }
    fclose(f);
    return 0;
}

/* the protocol document of a measurement (probe-output-interface §5.5): its grid is the declared rates and quanta,
 * written in from the headers at build; a token the template names and this function does not know is refused */
static const unsigned g_grid_rates[] = OMX_ORACLE_FLOOR_RATES_INIT;
static const unsigned g_grid_quanta[] = OMX_STANDARD_QUANTA_INIT;
_Static_assert(sizeof(g_grid_rates) / sizeof(*g_grid_rates) == OMX_ORACLE_FLOOR_RATES_COUNT,
               "the grid's rates are every one of ORACLE_FLOOR_RATES");
_Static_assert(sizeof(g_grid_quanta) / sizeof(*g_grid_quanta) == OMX_STANDARD_QUANTA_COUNT,
               "the grid's quanta are every one of STANDARD_QUANTA");

static void put_unsigned_list(const unsigned *v, size_t n)
{
    size_t k;

    for (k = 0; k < n; k++)
        printf("%s%u", k ? ", " : "", v[k]);
}

static int probe_protocol(const char *path)
{
    FILE *f = fopen(path, "r");
    char line[1024];

    if (f == NULL)
    {
        perror(path);
        return 1;
    }
    while (fgets(line, sizeof(line), f))
    {
        char *at;

        for (at = line; (at = strchr(at, '@')) != NULL;)
        {
            static const char *const TOKENS[] = { "@PHD_PROBE_PROTOCOL_NAME@", "@PHD_PROBE_PROTOCOL_VERSION@",
                                                  "@OMX_ORACLE_FLOOR_RATES@", "@OMX_STANDARD_QUANTA@" };
            size_t t, len = 0;

            fwrite(line, 1, (size_t)(at - line), stdout);
            for (t = 0; t < sizeof(TOKENS) / sizeof(*TOKENS); t++)
                if (!strncmp(at, TOKENS[t], len = strlen(TOKENS[t])))
                    break;
            if (t == 0)
                printf("%s", PHD_PROBE_PROTOCOL_NAME);
            else if (t == 1)
                printf("%d", PHD_PROBE_PROTOCOL_VERSION);
            else if (t == 2)
                put_unsigned_list(g_grid_rates, sizeof(g_grid_rates) / sizeof(*g_grid_rates));
            else if (t == 3)
                put_unsigned_list(g_grid_quanta, sizeof(g_grid_quanta) / sizeof(*g_grid_quanta));
            else
            {
                fprintf(stderr, "%s: no value of the headers is called %s", path, at);
                fclose(f);
                return 1;
            }
            memmove(line, at + len, strlen(at + len) + 1);
            at = line;
        }
        fputs(line, stdout);
    }
    fclose(f);
    return 0;
}

int main(int argc, char **argv)
{
    if (!scales_are_the_contracts())
        return 1;
    if (argc == 3 && !strcmp(argv[1], "splice"))
        return splice(argv[2]);
    if (argc == 3 && !strcmp(argv[1], "probe-schema"))
        return probe_schema(argv[2]);
    if (argc == 3 && !strcmp(argv[1], "probe-protocol"))
        return probe_protocol(argv[2]);
    if (argc == 2 && !strcmp(argv[1], "regions"))
    {
        size_t n;

        for (n = 0; n < sizeof(REGIONS) / sizeof(*REGIONS); n++)
            puts(REGIONS[n].name);
        return 0;
    }
    fprintf(stderr, "usage: protocol-gen regions | splice FILE | probe-schema TEMPLATE | probe-protocol TEMPLATE\n");
    return 2;
}
