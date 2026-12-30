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

#include <dirent.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include <plugin-hostd-protocol/errors.h>
#include <plugin-db/pin.h>
#include <plugin-hostd-protocol/surface.h>
#include <omx-contract/check.h>

#include "descriptors.h"
#include "formats.h"
#include "fsutil.h"
#include "home.h"
#include "pins.h"
#include "qualcost.h"
#include "words.h"
#include "writer.h"

#define SCHEME_MAX   32
#define STORE_NAME   "plugin-hostd/pins"
#define LINE_MAX_PIN (PHD_LINE_MAX * 2)
/* what a line grows by when its layout (omx-layout/1:<sha256>) and a verdict are added */
#define LINE_RESERVE 128
#define PINS_SUFFIX  ".pins"

typedef struct PIN_T {
    char *uri;
    char **path;
    char (*digest)[PHD_SHA256_HEX_LEN + 1];
    int nfiles;
    char scheme[SCHEME_MAX];
    char *layout;
    char verdict[16];           /* one of PHD_PIN_VERDICTS, or empty */
    char pool[8];               /* one of PHD_PIN_POOLS, or empty */
    char reason[160];           /* why the store refuses it (qualcost_pin_t) */
    int crashed;                /* the store refuses it for a crash of the plugin, or for a cause it cannot say (qualcost_pin_t) */
    int own_chain;              /* the store's isolated verdict is for real-time faults only (qualcost_pin_t) */
    char older[11];             /* the day the store's record of another build was measured; "" for a record of these files */
    int other_version;          /* that build is not known to be of the version installed (qualcost_pin_t) */
    int learned;                /* the daemon recorded it: the store keeps it */
    int from_set;               /* a controller's pin_set: a reload keeps it */
} pin_t;

/* The host's pins: the pin store and pin_set, the one table the daemon writes and saves from */
static pin_t *g_pins;
static int g_npins;
static char g_store[PATH_MAX];

/* The packages' pins: the *.pins files of pins_dir, read at start and never written */
static pin_t *g_pkg;
static int g_npkg;

/* The store's pins: what the qualification store's records of a plugin's files give it (pins_resolve), read only, never
 * written, forgotten when the store changes (docs/pins-from-the-store.md). The store is the one the whole daemon keeps
 * open (qualcost_store); g_qual_generation is which one these pins are from */
static pin_t *g_qual;
static int g_nqual;
static unsigned long g_qual_generation;

/* The key of a pin, whichever way a controller wrote the uri: the uri as the worker is given it, and a clap: uri by its
 * path decoded (the key rule of plugin-hostd-protocol's doc/protocol.md, Pins), so "clap:/c/Surge XT.clap#id", quoted, and
 * clap:/c/Surge%20XT.clap#id are one pin. A path that does not decode is its key as written; it is refused where its
 * file is opened. Written into key (size bytes), or the uri itself when it needs no change. */
#define PIN_KEY_MAX (PATH_MAX + 512)
static const char *key_of(const char *uri, char *key, size_t size)
{
    const char *worker_uri;

    format_of_uri(uri, &worker_uri);
    /* the protocol's codec writes the address with its path decoded (phd_clap_address_plain); anything else is its key */
    return phd_clap_address_plain(worker_uri, key, size) == 0 ? key : worker_uri;
}
/* the key of a uri in a buffer of the enclosing block's own: two keys in one expression never share one */
#define bare(uri) key_of((uri), (char[PIN_KEY_MAX]){0}, PIN_KEY_MAX)

/* The last refusal of a pin: its key, its code and its words, for the answer to the controller (pins_why) */
#define WHY_MAX 512
typedef struct { char key[PIN_KEY_MAX]; int code; char words[WHY_MAX]; } why_t;
static why_t g_why;

static int refuse(int code, const char *uri, const char *fmt, ...) __attribute__((format(printf, 3, 4)));

/** The one way a pin is refused: the reason on stderr, and kept for the answer to the controller (pins_why), so that no
 * code leaves without its words. PRE: code is a refusal, uri and fmt are not NULL. POST: code; pins_why(uri, code) is the
 * reason on one line. */
static int refuse(int code, const char *uri, const char *fmt, ...)
{
    va_list words;
    char *c;

    OMXC_PRE(code < 0 && uri != NULL && fmt != NULL);
    va_start(words, fmt);
    vsnprintf(g_why.words, sizeof(g_why.words), fmt, words);
    va_end(words);
    /* a file's name may hold a line end, and a reply is one line */
    for (c = g_why.words; *c; c++)
        if (iscntrl((unsigned char)*c))
            *c = ' ';
    snprintf(g_why.key, sizeof(g_why.key), "%s", bare(uri));
    g_why.code = code;
    fprintf(stderr, "plugin-hostd: %s: %s\n", uri, g_why.words);
    OMXC_POST(g_why.code == code && !strcmp(g_why.key, bare(uri)));
    return code;
}

const char *pins_why(const char *uri, int code)
{
    const char *why;

    OMXC_PRE(uri != NULL);
    why = code < 0 && g_why.code == code && !strcmp(g_why.key, bare(uri)) ? g_why.words : "";
    OMXC_POST(!*why || g_why.code == code);
    return why;
}


static void pin_free(pin_t *p)
{
    int n;

    for (n = 0; n < p->nfiles; n++)
        free(p->path[n]);
    free(p->path);
    free(p->digest);
    free(p->uri);
    free(p->layout);
}

static pin_t *find_in(pin_t *table, int count, const char *uri)
{
    int n;

    for (n = 0; n < count; n++)
        if (!strcmp(table[n].uri, uri))
            return &table[n];
    return NULL;
}

static int refused(const pin_t *p)
{
    return !strcmp(p->verdict, PHD_PIN_VERDICT_REFUSED);
}

/* The plugins the user chose to load although their pin carries verdict=refused, from a pins.d file or the qualification store
 * (pin_accept under first-use). A failed qualification is our advice, not a wall: the user decides. The choice is kept
 * beside the store, one uri per line, and counts only under first-use (g_accepting): strict admits what passed and
 * nothing else. An accepted plugin is admitted with the files its pin holds and is never qualified for a shared
 * worker, so it runs alone. */
static char **g_accepted;
static int g_naccepted;
static int g_accepting;
static char g_accepted_path[PATH_MAX + 16];

static int accepted(const char *uri)
{
    int n;

    if (!g_accepting)
        return 0;
    for (n = 0; n < g_naccepted; n++)
        if (!strcmp(g_accepted[n], uri))
            return 1;
    return 0;
}

/* the package pin of the uri when it carries verdict=refused, whether or not the user accepted it */
static pin_t *pkg_refused(const char *uri)
{
    pin_t *p = find_in(g_pkg, g_npkg, uri);

    return p && refused(p) ? p : NULL;
}

/* the package pin of the uri when it carries verdict=refused and the user has not chosen to load it: nothing of the
 * host's overrides it */
static pin_t *pkg_refusal(const char *uri)
{
    return accepted(uri) ? NULL : pkg_refused(uri);
}

/** the pin that holds for a uri: a package refusal, else a controller's pin_set, else the store's (a refusal of it is
 * overridden by the user's choice where the check reads it, pins_check), else the host's other pins, else the package's. A pin the daemon learned on first use holds
 * no verdict: it is what the daemon hashed for the check it asked for (R-112), so the store's record of those files, or
 * a package pin of the uri that carries a verdict, the service's answer, holds over it. A store's pin read from the record
 * of another version holds over a learned pin alone, never over what a person or a package pinned or the user accepted.
 * PRE: uri is not NULL and carries no format's prefix. POST: a pin of this uri, or NULL when no table has one. */
static pin_t *find(const char *uri)
{
    pin_t *held, *p, *pkg, *q;
    int learned;

    OMXC_PRE(uri != NULL);
    held = pkg_refusal(uri);
    p = find_in(g_pins, g_npins, uri);
    if (!held && p && p->from_set)
        held = p;
    if (!held)
    {
        q = find_in(g_qual, g_nqual, uri);
        pkg = find_in(g_pkg, g_npkg, uri);
        learned = p && p->learned && !*p->verdict;
        if (q && (!q->other_version || (!pkg && (!p || learned) && !accepted(uri))))
            held = q;
        else if (learned && pkg && *pkg->verdict && !accepted(uri))
            held = pkg;
        else
            held = p ? p : pkg;
    }
    OMXC_POST(!held || !strcmp(held->uri, uri));
    return held;
}

/** Whether a pin's verdict of refused refuses the add. One of the qualification store under first-use does not: it says
 * what a check measured (cost, time, memory), and the plugin runs alone in a worker of its own. One whose cause is a crash
 * does (the owner's ruling of 2026-12-28), and so does one a person wrote (pins.d, pin_set), unless the user chose to load
 * the plugin; strict admits what passed and nothing else.
 * PRE: p is a pin of a table here. POST: 1 only for a pin of verdict refused. */
static int refuses(const pin_t *p)
{
    int store, no;

    OMXC_PRE(p != NULL && p->uri != NULL);
    store = p >= g_qual && p < g_qual + g_nqual;
    no = refused(p) && !accepted(p->uri) && !(g_accepting && store && !p->crashed);
    OMXC_POST(!no || refused(p));
    return no;
}

/** PRE: uri is not NULL. POST: 0 when no pin holds for the uri. */
int pins_refuses(const char *uri)
{
    const pin_t *p;
    int no;

    OMXC_PRE(uri != NULL);
    p = find(bare(uri));
    no = p && refuses(p);
    OMXC_POST(!no || p != NULL);
    return no;
}

/** PRE: uri is not NULL. POST: a line is written only for a pin of verdict refused that does not refuse the add. */
void pins_warn(const char *uri)
{
    const pin_t *p;
    int warned;

    OMXC_PRE(uri != NULL);
    p = find(bare(uri));
    warned = p && refused(p) && !refuses(p) && !accepted(p->uri);
    if (p && *p->older && !p->other_version)
        fprintf(stderr, "plugin-hostd: %s: no record of its files as installed: the record of another build of the same version, "
                        "measured %s, is used as theirs (%s)\n", uri, p->older, p->verdict);
    if (p && p->other_version)
        fprintf(stderr, "plugin-hostd: %s: no record of its files as installed: the record of another build of it, measured "
                        "%s, is used until their check ends (%s%s%s); it runs alone in a worker of its own\n", uri, p->older,
                p->verdict, *p->reason ? ": " : "", p->reason);
    else if (warned)
        fprintf(stderr, "plugin-hostd: %s: its pin carries " PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED
                        "%s%s; it runs all the same, alone in a worker of its own\n", uri, *p->reason ? ": " : "", p->reason);
    OMXC_POST(!warned || !pins_refuses(uri));
}

/** PRE: uri is not NULL. POST: a day, or NULL; nothing is read from the store. */
const char *pins_older(const char *uri)
{
    const pin_t *p;

    OMXC_PRE(uri != NULL);
    p = find(bare(uri));
    OMXC_POST(!p || !p->other_version || *p->older);
    return p && *p->older ? p->older : NULL;
}

/** PRE: uri is not NULL. POST: 1 only with a day (pins_older); nothing is read from the store. */
int pins_other_version(const char *uri)
{
    const pin_t *p;

    OMXC_PRE(uri != NULL);
    p = find(bare(uri));
    OMXC_POST(!p || !p->other_version || (*p->older && !p->crashed));
    return p && p->other_version;
}

/* a path of a pin: relative to the bundle, never out of it, none of the separators of pin_set's words, and every
 * escape whole (PHD_PIN_PATH_ESCAPE) */
static int path_valid(const char *path)
{
    const char *c = path;
    char decoded[PATH_MAX];

    if (!*path || *path == '/' || strpbrk(path, PHD_PIN_PATH_EXCLUDED) ||
        phd_pin_path_decode(path, decoded, sizeof(decoded)) != 0)
        return 0;
    while (*c)
    {
        size_t n = strcspn(c, "/");

        if (n == 0 || (n == 2 && !strncmp(c, "..", 2)))
            return 0;
        c += n;
        if (*c == '/')
            c++;
    }
    return c[-1] != '/';
}

static int held(const pin_t *p, const char *path)
{
    int n;

    for (n = 0; n < p->nfiles; n++)
        if (!strcmp(p->path[n], path))
            return n;
    return -1;
}

/** Whether the pin holds a file of this digest, whatever its name. PRE: p and hex are not NULL. POST: 1 when it does, else 0. */
static int held_digest(const pin_t *p, const char *hex)
{
    int n = 0;

    OMXC_PRE(p != NULL && hex != NULL);
    while (n < p->nfiles && strcmp(p->digest[n], hex))
        n++;
    OMXC_POST(n == p->nfiles || !strcmp(p->digest[n], hex));
    return n < p->nfiles;
}

/* a pin from its words; the pin is not in the table yet. `unknown_ok` lets the layout be PHD_PIN_LAYOUT_UNKNOWN */
static int pin_build(pin_t *pin, const char *uri, const char *files, const char *layout, const char *verdict,
                     const char *pool, int unknown_ok)
{
    char *copy = strdup(files), *item, *save = NULL, hex[PHD_SHA256_HEX_LEN + 1];

    memset(pin, 0, sizeof(*pin));
    if (!copy)
        return ERR_MEMORY_ALLOCATION;
    if (unknown_ok && !strcmp(layout, PHD_PIN_LAYOUT_UNKNOWN))
        ;
    else if (phd_pin_layout_parse(layout, pin->scheme, sizeof(pin->scheme), hex) != 0)
        goto invalid;
    if (verdict && (!phd_pin_verdict_valid(verdict) || strlen(verdict) >= sizeof(pin->verdict)))
        goto invalid;
    if (pool && (!phd_pin_pool_valid(pool) || strlen(pool) >= sizeof(pin->pool)))
        goto invalid;
    for (item = strtok_r(copy, PHD_PIN_FILE_SEPARATOR, &save); item; item = strtok_r(NULL, PHD_PIN_FILE_SEPARATOR, &save))
    {
        char *eq = strrchr(item, PHD_PIN_DIGEST_SEPARATOR[0]);

        if (!eq)
            goto invalid;
        *eq = '\0';
        if (!path_valid(item) || !phd_pin_hex_valid(eq + 1) || held(pin, item) >= 0)
            goto invalid;
        {
            char **paths = realloc(pin->path, (pin->nfiles + 1) * sizeof(char *));
            char (*digests)[PHD_SHA256_HEX_LEN + 1];

            if (!paths)
                goto no_memory;
            pin->path = paths;
            digests = realloc(pin->digest, (pin->nfiles + 1) * sizeof(*pin->digest));
            if (!digests)
                goto no_memory;
            pin->digest = digests;
        }
        pin->path[pin->nfiles] = strdup(item);
        if (!pin->path[pin->nfiles])
            goto no_memory;
        memcpy(pin->digest[pin->nfiles], eq + 1, PHD_SHA256_HEX_LEN + 1);
        pin->nfiles++;
    }
    if (!pin->nfiles)
        goto invalid;
    pin->uri = strdup(bare(uri));
    pin->layout = strdup(layout);
    if (!pin->uri || !pin->layout)
        goto no_memory;
    free(copy);
    if (verdict)
        snprintf(pin->verdict, sizeof(pin->verdict), "%s", verdict);
    if (pool)
        snprintf(pin->pool, sizeof(pin->pool), "%s", pool);
    return SUCCESS;

invalid:
    free(copy);
    pin_free(pin);
    return ERR_INVALID_OPERATION;

no_memory:
    free(copy);
    pin_free(pin);
    return ERR_MEMORY_ALLOCATION;
}

/* the pin in the host's table, replacing the one of its uri; -1, the table as it was and the pin still the caller's,
 * when memory runs out */
static int pin_put(pin_t *pin)
{
    pin_t *old = find_in(g_pins, g_npins, pin->uri);

    if (old)
    {
        pin_free(old);
        *old = *pin;
    }
    else
    {
        pin_t *grown = realloc(g_pins, (g_npins + 1) * sizeof(pin_t));

        if (!grown)
            return -1;
        g_pins = grown;
        g_pins[g_npins++] = *pin;
    }
    return 0;
}

/* the pin in the packages' table: of two pins of one uri a refusal wins, else the later one, read from the file later in
 * name order or the later line of one file */
static void pkg_put(pin_t *pin, const char *path, int lineno)
{
    pin_t *old = find_in(g_pkg, g_npkg, pin->uri);

    if (old && refused(old) && !refused(pin))
    {
        fprintf(stderr, "plugin-hostd: %s:%d: %s keeps the " PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED " of an earlier "
                        "pins.d line\n", path, lineno, pin->uri);
        pin_free(pin);
    }
    else if (old)
    {
        pin_free(old);
        *old = *pin;
    }
    else
    {
        g_pkg = realloc(g_pkg, (g_npkg + 1) * sizeof(pin_t));
        g_pkg[g_npkg++] = *pin;
    }
}

/* ---------------------------------------------------------------- the store and the pin lines */

/** the pin store: the configured one, else STORE_NAME in the caller's state folder (home_state_path).
 * PRE: configured is not NULL.
 * POST: g_store, NUL-terminated; empty when nothing is configured and the caller has no state folder. */
static const char *store_path(const char *configured)
{
    OMXC_PRE(configured != NULL);
    if (*configured)
        snprintf(g_store, sizeof(g_store), "%s", configured);
    else
        (void)home_state_path(g_store, sizeof(g_store), STORE_NAME);
    OMXC_POST(memchr(g_store, '\0', sizeof(g_store)) != NULL);
    return g_store;
}

/** @brief writes the line of a pin
 *
 * PRE: p->uri is shorter than LINE_MAX_PIN, the longest line it is read from.
 * POST: the uri is written whole.
 * @param file the stream it is written to.
 * @param[in] p the pin.
 */
static void line_write(FILE *file, const pin_t *p)
{
    char uri[2 * LINE_MAX_PIN + 3];     /* each character escaped, the quotes and the NUL */
    int n;

    OMXC_PRE(strlen(p->uri) < LINE_MAX_PIN);
    /* a uri with a blank in it is one word only in quotes */
    words_write(p->uri, uri, sizeof(uri));
    OMXC_POST(*uri != '\0');
    fprintf(file, "%s %s ", OMX_VERB_PIN_SET, uri);
    for (n = 0; n < p->nfiles; n++)
        fprintf(file, "%s%s" PHD_PIN_DIGEST_SEPARATOR "%s", n ? PHD_PIN_FILE_SEPARATOR : "", p->path[n], p->digest[n]);
    fprintf(file, " %s", p->layout);
    if (*p->verdict)
        fprintf(file, " " PHD_PIN_VERDICT_KEY "%s", p->verdict);
    if (*p->pool)
        fprintf(file, " " PHD_PIN_POOL_KEY "%s", p->pool);
    fprintf(file, "\n");
}

/* the bytes of the pin's line */
static size_t line_size(const pin_t *p)
{
    char *buf = NULL;
    size_t size = 0;
    FILE *mem = open_memstream(&buf, &size);

    if (!mem)
        return SIZE_MAX;
    line_write(mem, p);
    fclose(mem);
    free(buf);
    return size;
}

/* Lines of the store this version could not parse. They are kept verbatim and written back by every save, so a corrupt
 * line is never dropped by the next save, and the uri they name (when one can be read) is never learned again: the pin
 * that line held is the operator's to repair or remove by hand. A store that could not be read at all blocks every
 * write and every learning for the same reason. */
static char **g_held;
static int g_nheld;
static int g_store_unreadable;

static void held_add(const char *line)
{
    size_t n = strlen(line);

    while (n && (line[n - 1] == '\n' || line[n - 1] == '\r'))
        n--;
    if (!n)
        return;
    g_held = realloc(g_held, (g_nheld + 1) * sizeof(char *));
    g_held[g_nheld] = strndup(line, n);
    g_nheld++;
}

/* the uri a held line names: its first word, or the second after the verb */
static int held_names(const char *line, const char *uri)
{
    char copy[LINE_MAX_PIN], *tok[2];
    int ntok;

    snprintf(copy, sizeof(copy), "%s", line);
    ntok = words_read(copy, tok, 2);
    if (ntok > 1 && !strcmp(tok[0], OMX_VERB_PIN_SET))
        return !strcmp(bare(tok[1]), uri);
    return ntok > 0 && !strcmp(bare(tok[0]), uri);
}

static int uri_held(const char *uri)
{
    int n;

    for (n = 0; n < g_nheld; n++)
        if (held_names(g_held[n], bare(uri)))
            return 1;
    return 0;
}

static void held_free(void)
{
    while (g_nheld)
        free(g_held[--g_nheld]);
    free(g_held);
    g_held = NULL;
    g_store_unreadable = 0;
}

/* the pins the daemon learned, to the store, through the writer (writer.h): a temporary file of its own beside it
 * (mkstemp, so two daemons on one store never share a name), written, fsynced and renamed over it, then the directory
 * fsynced. A failure is announced on stderr, with what it costs, and leaves the pins in memory */
static void store_save(void)
{
    char *bytes = NULL;
    size_t len = 0;
    FILE *file;
    int n;

    if (!*g_store)
        return;
    if (g_store_unreadable)
    {
        fprintf(stderr, "plugin-hostd: the pin store %s could not be read: NOT overwriting it; the pins learned this run "
                        "are NOT persisted until the operator repairs it\n", g_store);
        return;
    }
    /* the bytes of now, handed to the writer: the command loop never waits on the disk */
    if (!(file = open_memstream(&bytes, &len)))
    {
        fprintf(stderr, "plugin-hostd: can't write the pin store %s: out of memory; the pins learned this run are NOT "
                        "persisted and the next start learns them again\n", g_store);
        return;
    }
    for (n = 0; n < g_nheld; n++)
        fprintf(file, "%s\n", g_held[n]);
    for (n = 0; n < g_npins; n++)
        if (g_pins[n].learned)
            line_write(file, &g_pins[n]);
    if (fclose(file) != 0)
    {
        free(bytes);
        return;
    }
    writer_put(g_store, bytes, len, 0, NULL, NULL, "the pin store %s: %s; the pins learned this run are NOT persisted and the next start learns them again");
}

/* ---------------------------------------------------------------- the user's choices */

static void accepted_free(void)
{
    while (g_naccepted)
        free(g_accepted[--g_naccepted]);
    free(g_accepted);
    g_accepted = NULL;
}

static int accepted_add(const char *uri)
{
    char **grown, *copy;
    int n;

    for (n = 0; n < g_naccepted; n++)
        if (!strcmp(g_accepted[n], uri))
            return 0;
    grown = realloc(g_accepted, (g_naccepted + 1) * sizeof(*g_accepted));
    if (!grown)
        return -1;
    g_accepted = grown;
    copy = strdup(uri);
    if (!copy)
        return -1;
    g_accepted[g_naccepted++] = copy;
    return 0;
}

/* forget the user's choice of `uri`, or of every plugin when it is PHD_WORD_ALL; 1 when one was forgotten */
static int accepted_drop(const char *uri)
{
    int n = 0, dropped = 0;

    while (n < g_naccepted)
        if (!strcmp(uri, PHD_WORD_ALL) || !strcmp(g_accepted[n], uri))
        {
            free(g_accepted[n]);
            g_accepted[n] = g_accepted[--g_naccepted];
            dropped = 1;
        }
        else
            n++;
    return dropped;
}

/* the file of the user's choices, beside the store: none when the store has no path */
static const char *accepted_file(void)
{
    if (!*g_store)
        return NULL;
    snprintf(g_accepted_path, sizeof(g_accepted_path), "%s.accepted", g_store);
    return g_accepted_path;
}

static void accepted_read(void)
{
    const char *path = accepted_file();
    char line[PHD_LINE_MAX + 2];
    FILE *file;

    if (!path || !(file = fopen(path, "r")))
        return;
    while (fgets(line, sizeof(line), file))
    {
        line[strcspn(line, "\r\n")] = '\0';
        if (*line && *line != '#' && accepted_add(line) != 0)
            fprintf(stderr, "plugin-hostd: %s: out of memory, the user's choice of %s is not read\n", path, line);
    }
    fclose(file);
}

/* through the writer, as the store is; a failure is said and costs the choice after a restart only */
static void accepted_save(void)
{
    const char *path = accepted_file();
    char *bytes = NULL;
    size_t len = 0;
    FILE *file;
    int n;

    if (!path)
        return;
    if (!(file = open_memstream(&bytes, &len)))
    {
        fprintf(stderr, "plugin-hostd: can't write %s: out of memory; the user's choices are NOT kept past a restart\n", path);
        return;
    }
    fprintf(file, "# plugins the user chose to load although their qualification refused them (pin_accept)\n");
    for (n = 0; n < g_naccepted; n++)
        fprintf(file, "%s\n", g_accepted[n]);
    if (fclose(file) != 0)
    {
        free(bytes);
        return;
    }
    writer_put(path, bytes, len, 0, NULL, NULL, "%s: %s; the user's choices are NOT kept past a restart");
}

void pins_accepting(int on)
{
    g_accepting = on;
}


/* where a file of pin lines goes, and what a line outside the grammar costs there */
typedef enum { LAYER_STORE, LAYER_PKG } layer_t;

/* the optional words after the layout, each once and in either order: verdict=<word>, pool=<word>; their values, NULL for
 * a word that is not there. SUCCESS, or ERR_INVALID_OPERATION for any other word or a repeated one */
/* one line: the words of pin_set, the verb in front or not; a blank or comment line is SUCCESS and records nothing */
static int line_read(char *line, layer_t layer, const char *path, int lineno)
{
    char *tok[8];
    const char *verdict, *pool;
    int ntok = 0, first = 0, rc;
    pin_t pin;

    ntok = words_read(line, tok, 8);
    if (ntok < 0)
        return ERR_MEMORY_ALLOCATION;
    if (ntok == 0 || tok[0][0] == '#')
        return SUCCESS;
    if (!strcmp(tok[0], OMX_VERB_PIN_SET))
        first = 1;
    if (ntok - first < 3 || ntok - first > 5)
        return ERR_INVALID_OPERATION;
    if (pins_words(tok + first + 3, ntok - first - 3, &verdict, &pool) != SUCCESS)
        return ERR_INVALID_OPERATION;
    rc = pin_build(&pin, tok[first], tok[first + 1], tok[first + 2], verdict, pool, 1);
    if (rc != SUCCESS)
        return rc;
    if (layer == LAYER_PKG)
    {
        pkg_put(&pin, path, lineno);
        return SUCCESS;
    }
    pin.learned = layer == LAYER_STORE;
    if (pin_put(&pin) != 0)
    {
        pin_free(&pin);
        return ERR_MEMORY_ALLOCATION;
    }
    return SUCCESS;
}

/* the store keeps a bad line verbatim and blocks its uri; a pins.d file skips it. Either names it on stderr */
static void file_read(const char *path, layer_t layer)
{
    int learned = layer == LAYER_STORE;

    char *line = NULL;
    size_t cap = 0;
    ssize_t len;
    FILE *file = fopen(path, "r");
    int lineno = 0;

    if (!file)
    {
        if (layer == LAYER_PKG)
            fprintf(stderr, "plugin-hostd: can't open the pins.d file %s: %s; its pins are skipped\n", path,
                    strerror(errno));
        else if (errno != ENOENT && errno != ENOTDIR)
        {
            /* a store that exists and can't be opened is not a first run */
            fprintf(stderr, "plugin-hostd: can't read the pin store %s: %s; learning and saving are blocked until it "
                            "is repaired\n", path, strerror(errno));
            g_store_unreadable = 1;
        }
        return;
    }
    while ((len = getline(&line, &cap, file)) >= 0)
    {
        char buf[LINE_MAX_PIN];
        int too_long = (size_t)len >= sizeof(buf);

        lineno++;
        /* a line longer than the buffer is one line: never cut into pieces that parse on their own */
        if (!too_long)
            memcpy(buf, line, len + 1);
        if (too_long || line_read(buf, layer, path, lineno) != SUCCESS)
        {
            fprintf(stderr, "plugin-hostd: %s:%d: not a pin%s%s\n", path, lineno, too_long ? " (the line is too long)" : "",
                    layer == LAYER_PKG ? "; the line is skipped"
                    : "; the line is kept as it is and its plugin is not learned again until the operator repairs or "
                      "removes it");
            if (learned)
                held_add(line);
        }
    }
    free(line);
    if (ferror(file) && layer == LAYER_PKG)
        fprintf(stderr, "plugin-hostd: can't read the pins.d file %s: %s; the pins after line %d are skipped\n", path,
                strerror(errno), lineno);
    else if (ferror(file))
    {
        fprintf(stderr, "plugin-hostd: can't read the pin store %s: %s; learning and saving are blocked until it is "
                        "repaired\n", path, strerror(errno));
        g_store_unreadable = 1;
    }
    fclose(file);
}

/* a *.pins file, by its name: a hidden one (an editor's or a package manager's temporary) is not one */
static int pins_name(const struct dirent *entry)
{
    size_t n = strlen(entry->d_name), suffix = strlen(PINS_SUFFIX);

    return entry->d_name[0] != '.' && n > suffix && !strcmp(entry->d_name + n - suffix, PINS_SUFFIX);
}

/* byte order, whatever the locale */
static int name_order(const struct dirent **a, const struct dirent **b)
{
    return strcmp((*a)->d_name, (*b)->d_name);
}

static void pkg_read(const char *dir)
{
    struct dirent **names;
    char path[PATH_MAX * 2];
    int n, count = scandir(dir, &names, pins_name, name_order);

    if (count < 0)
    {
        if (errno != ENOENT && errno != ENOTDIR)
            fprintf(stderr, "plugin-hostd: can't read the pins directory %s: %s; its pins are skipped\n", dir,
                    strerror(errno));
        return;
    }
    for (n = 0; n < count; n++)
    {
        snprintf(path, sizeof(path), "%s/%s", dir, names[n]->d_name);
        file_read(path, LAYER_PKG);
        free(names[n]);
    }
    free(names);
}

static void pkg_free(void)
{
    while (g_npkg)
        pin_free(&g_pkg[--g_npkg]);
    free(g_pkg);
    g_pkg = NULL;
}

/* where the pins came from at start, and what the files of them looked like then: a reload reads the same places */
static char g_cfg_store[PATH_MAX], g_cfg_dir[PATH_MAX];
static uint64_t g_signature;

static uint64_t mix(uint64_t h, uint64_t v)
{
    return (h ^ v) * 1099511628211ULL;
}

static uint64_t stat_mix(uint64_t h, const char *path)
{
    struct stat st;

    if (stat(path, &st) != 0)
        return mix(h, 1);
    h = mix(h, (uint64_t)st.st_ino);
    h = mix(h, (uint64_t)st.st_size);
    h = mix(h, (uint64_t)st.st_mtim.tv_sec);
    return mix(h, (uint64_t)st.st_mtim.tv_nsec);
}

/* what the pins_dir files are now: inode, size and mtime of each, so a rewrite in place and a rename
 * over it both show. The store is the daemon's own and is not looked at */
static uint64_t signature(void)
{
    uint64_t h = 14695981039346656037ULL;
    struct dirent **names;
    char path[PATH_MAX * 2];
    int n, count;

    if (!*g_cfg_dir)
        return h;
    h = stat_mix(h, g_cfg_dir);
    count = scandir(g_cfg_dir, &names, pins_name, name_order);
    for (n = 0; n < count; n++)
    {
        snprintf(path, sizeof(path), "%s/%s", g_cfg_dir, names[n]->d_name);
        h = stat_mix(mix(h, (uint64_t)n), path);
        free(names[n]);
    }
    if (count >= 0)
        free(names);
    return h;
}

static void load(void)
{
    int n;

    if (*g_cfg_dir)
        pkg_read(g_cfg_dir);
    accepted_free();
    if (*store_path(g_cfg_store))
    {
        file_read(g_store, LAYER_STORE);
        accepted_read();
    }
    for (n = 0; n < g_npins; n++)
        if (pkg_refusal(g_pins[n].uri))
            fprintf(stderr, "plugin-hostd: %s: its pins.d pin carries " PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED
                            ", which the pin of the %s does not override\n", g_pins[n].uri,
                    g_pins[n].learned ? "pin store" : "controller");
}

/* ---------------------------------------------------------------- the store's pins */

static int digest_of(const char *root, const char *path, char hex[PHD_SHA256_HEX_LEN + 1], char whole[PHD_SHA256_HEX_LEN + 1]);

static void qual_drop(const char *uri)
{
    pin_t *p = find_in(g_qual, g_nqual, uri);

    if (p)
    {
        pin_free(p);
        *p = g_qual[--g_nqual];
    }
}

/** The store's pins forgotten, the store itself left as it is. PRE: none. POST: none is kept. */
static void qual_forget(void)
{
    while (g_nqual)
        pin_free(&g_qual[--g_nqual]);
    free(g_qual);
    g_qual = NULL;
    OMXC_POST(g_nqual == 0);
}

/** The store's pins forgotten, to be read at each plugin's next lookup from the store as its file is now.
 * PRE: none. POST: none is kept, and g_qual_generation is the store kept open now: pins_changed says 0 until its file changes. */
static void qual_reset(void)
{
    qual_forget();
    qualcost_store();
    g_qual_generation = qualcost_generation();
    OMXC_POST(g_nqual == 0 && g_qual_generation == qualcost_generation());
}

int pins_resolve(const format_t *format, const char *uri, const char *search)
{
    const char *key, *worker_uri, *id, *store_format;
    char root[PATH_MAX], version[48], (*hex)[PHD_SHA256_HEX_LEN + 1] = NULL, *words = NULL;
    char **sorted = NULL, (*sorted_hex)[PHD_SHA256_HEX_LEN + 1] = NULL;
    names_t files = { NULL, 0 };
    qualcost_pin_t got;
    size_t cap = 1;
    pin_t pin, *grown;
    pqdb *store;
    int n, k, found = 0;

    OMXC_PRE(format != NULL && uri != NULL);
    key = bare(uri);
    qual_drop(key);
    store = qualcost_store();
    if (!store || format->pin_collect(uri, search, root, sizeof(root), &files) != SUCCESS || files.n <= 0)
        goto out;
    hex = calloc((size_t)files.n, sizeof(*hex));
    if (!hex)
        goto out;
    for (n = 0; n < files.n; n++)
    {
        if (digest_of(root, files.name[n], hex[n], NULL) != 0)
            goto out;
        cap += strlen(files.name[n]) + PHD_SHA256_HEX_LEN + 2;
    }
    /* the store lists a record's files ascending by path (store spec 3.7), and the format names them in its own order (an
     * LV2 bundle's manifest.ttl first): the record is asked for in the store's order, so a bundle whose files sort before
     * manifest.ttl is found (#352). The pin keeps the format's order */
    sorted = calloc((size_t)files.n, sizeof(*sorted));
    sorted_hex = calloc((size_t)files.n, sizeof(*sorted_hex));
    if (!sorted || !sorted_hex)
        goto out;
    for (n = 0; n < files.n; n++)
    {
        for (k = n; k > 0 && strcmp(sorted[k - 1], files.name[n]) > 0; k--)
        {
            sorted[k] = sorted[k - 1];
            memcpy(sorted_hex[k], sorted_hex[k - 1], sizeof(sorted_hex[k]));
        }
        sorted[k] = files.name[n];
        memcpy(sorted_hex[k], hex[n], sizeof(sorted_hex[k]));
    }
    /* the store names a plugin by its format word and its id: a CLAP by the id after # (and its .clap by its name), an LV2
     * plugin by its URI */
    format_of_uri(uri, &worker_uri);
    if (!strncmp(worker_uri, PHD_CLAP_URI_PREFIX, strlen(PHD_CLAP_URI_PREFIX)))
    {
        char path[PIN_KEY_MAX];

        /* the id of the address, read by the protocol's codec (the last '#'); an address with none names no plugin */
        if (phd_clap_address_parse(worker_uri, path, sizeof(path), &id) != 0 || !id)
            goto out;
        store_format = "clap";
    }
    else
    {
        id = worker_uri;
        store_format = "lv2";
    }
    k = qualcost_pin(store, store_format, id, !strcmp(store_format, "clap") && files.n == 1 ? files.name[0] : NULL,
                     files.n, sorted, (const char (*)[65])sorted_hex, &got);
    /* no record of these files: the newest one of another build of the same version is trusted as theirs, under strict too;
     * of another version it says, under first-use, how the plugin runs until their own check ends (the owner's rulings of
     * 2026-12-29). An LV2 plugin's bundle states its version, a CLAP's is its descriptor's, known once its scan ran */
    if (k == 0)
    {
        const int known = (!strcmp(store_format, "lv2") ? lv2_installed_version(uri, search, version, sizeof(version))
                                                        : descriptors_version(uri, version, sizeof(version))) == 0;

        k = qualcost_older_pin(store, store_format, id, known ? version : NULL, &got);
        if (k > 0 && got.other_version && !g_accepting)
            k = 0;
    }
    if (k <= 0)
        goto out;
    words = calloc(1, cap);
    if (!words)
        goto out;
    for (n = 0; n < files.n; n++)
        sprintf(words + strlen(words), "%s%s" PHD_PIN_DIGEST_SEPARATOR "%s", n ? PHD_PIN_FILE_SEPARATOR : "", files.name[n],
                hex[n]);
    if (pin_build(&pin, key, words, got.layout, *got.verdict ? got.verdict : NULL, *got.pool ? got.pool : NULL,
                  !strcmp(got.layout, PHD_PIN_LAYOUT_UNKNOWN)) != SUCCESS)
    {
        fprintf(stderr, "plugin-hostd: %s: the qualification store's record of its files is no pin\n", uri);
        goto out;
    }
    grown = realloc(g_qual, (g_nqual + 1) * sizeof(pin_t));
    if (!grown)
    {
        pin_free(&pin);
        goto out;
    }
    g_qual = grown;
    pin.own_chain = got.own_chain;
    pin.crashed = got.crashed;
    pin.other_version = got.other_version;
    snprintf(pin.older, sizeof(pin.older), "%s", got.measured);
    snprintf(pin.reason, sizeof(pin.reason), "%s", got.reason);
    /* a crash refuses the add before pins_warn: its answer names the day */
    if (pin.crashed && *pin.older)
        snprintf(pin.reason, sizeof(pin.reason), "%.90s, in another build of the same version, measured %s", got.reason, pin.older);
    g_qual[g_nqual++] = pin;
    found = 1;
out:
    names_free(&files);
    free(hex);
    free(sorted);
    free(sorted_hex);
    free(words);
    OMXC_POST(found == (find_in(g_qual, g_nqual, bare(uri)) != NULL));
    return found;
}

int pins_init(const char *store, const char *dir)
{
    OMXC_PRE(store != NULL && dir != NULL);
    held_free();
    pkg_free();
    snprintf(g_cfg_store, sizeof(g_cfg_store), "%s", store);
    snprintf(g_cfg_dir, sizeof(g_cfg_dir), "%s", dir);
    g_signature = signature();
    qual_reset();
    load();
    OMXC_POST(g_nqual == 0);
    return 0;
}

static void table_free(pin_t *table, int count)
{
    while (count)
        pin_free(&table[--count]);
    free(table);
}

void pins_reload(void)
{
    pin_t *old_pins = g_pins, *old_pkg = g_pkg;
    int old_npins = g_npins, old_npkg = g_npkg, n;
    char **old_held = g_held;
    int old_nheld = g_nheld;

    qual_reset();
    g_signature = signature();
    g_pins = g_pkg = NULL;
    g_npins = g_npkg = 0;
    g_held = NULL;
    g_nheld = g_store_unreadable = 0;
    load();
    /* a controller's pin_set is not in any file: it holds over what was read, as it held over it at start */
    for (n = 0; n < old_npins; n++)
        if (old_pins[n].from_set && !pkg_refusal(old_pins[n].uri))
        {
            if (pin_put(&old_pins[n]) == 0)
                memset(&old_pins[n], 0, sizeof(old_pins[n]));
            else
                fprintf(stderr, "plugin-hostd: %s: out of memory, its pin_set does not hold over the reload\n", old_pins[n].uri);
        }
    table_free(old_pins, old_npins);
    table_free(old_pkg, old_npkg);
    while (old_nheld)
        free(old_held[--old_nheld]);
    free(old_held);
    OMXC_POST(g_nqual == 0);
}

int pins_changed(void)
{
    int changed;

    /* the store: another file than the one the pins are from, whoever of the daemon saw it first and opened it again, or a
     * store that could not be opened and now can; asked when a plugin loads, never on the idle tick, so a store that fails
     * to open is tried again at the next load only */
    qualcost_store();
    if (qualcost_generation() != g_qual_generation)
        return 1;
    changed = *g_cfg_dir && signature() != g_signature;
    OMXC_POST(changed == 0 || changed == 1);
    return changed;
}

int pins_set(const char *uri, const char *files, const char *layout, const char *verdict, const char *pool)
{
    pin_t pin;
    int rc;

    OMXC_PRE(uri != NULL && files != NULL);
    rc = pin_build(&pin, uri, files, layout, verdict, pool, 0);
    if (rc != SUCCESS)
        return rc;
    if (pkg_refusal(pin.uri))
    {
        rc = refuse(OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP, uri, "its pins.d pin carries " PHD_PIN_VERDICT_KEY
                    PHD_PIN_VERDICT_REFUSED ", which pin_set does not override");
        pin_free(&pin);
        return rc;
    }
    pin.from_set = 1;
    if (pin_put(&pin) != 0)
    {
        pin_free(&pin);
        return ERR_MEMORY_ALLOCATION;
    }
    OMXC_POST(pins_known(uri));
    return SUCCESS;
}

static void own_free(void)
{
    while (g_npins)
        pin_free(&g_pins[--g_npins]);
    free(g_pins);
    g_pins = NULL;
}

int pins_known(const char *uri)
{
    return find(bare(uri)) != NULL;
}

int pins_digest(const char *uri, char hex[PHD_SHA256_HEX_LEN + 1])
{
    const format_t *format;
    const pin_t *p;
    int n = 0;

    OMXC_PRE(uri != NULL && hex != NULL);
    p = find(bare(uri));
    if (!p || p->nfiles < 1)
        return -1;
    format = format_at(format_of_uri(uri, NULL));
    while (format && format->pin_text && n < p->nfiles && format->pin_text(p->path[n]))
        n++;
    if (n == p->nfiles)
        return -1;
    memcpy(hex, p->digest[n], PHD_SHA256_HEX_LEN + 1);
    OMXC_POST(phd_pin_hex_valid(hex));
    return 0;
}

int pins_in_process(const char *uri)
{
    const pin_t *p = find(bare(uri));

    return p && !strcmp(p->verdict, PHD_PIN_VERDICT_IN_PROCESS);
}

int pins_own_chain(const char *uri)
{
    const pin_t *p;
    int own;

    OMXC_PRE(uri != NULL);
    p = find(bare(uri));
    own = p && p->own_chain;
    OMXC_POST(!own || !strcmp(p->verdict, PHD_PIN_VERDICT_ISOLATED));
    return own;
}

int pins_pool_cores(const char *uri)
{
    const pin_t *p = find(bare(uri));

    return p && !strcmp(p->pool, PHD_PIN_POOL_CORES) && strcmp(p->verdict, PHD_PIN_VERDICT_REFUSED);
}

int pins_pool_off(const char *uri)
{
    const pin_t *p = find(bare(uri));

    return p && !strcmp(p->pool, PHD_PIN_POOL_OFF);
}

const char *pins_verdict(const char *uri)
{
    const pin_t *p = find(bare(uri));

    return p ? p->verdict : NULL;
}

int pins_clear(const char *uri)
{
    pin_t *p;
    int learned = 0;

    if (accepted_drop(strcmp(uri, PHD_WORD_ALL) ? bare(uri) : uri))
        accepted_save();
    if (!strcmp(uri, PHD_WORD_ALL))
    {
        for (p = g_pins; p < g_pins + g_npins; p++)
            learned |= p->learned;
        own_free();
        if (learned)
            store_save();
        return SUCCESS;
    }
    /* the host's pin: a package pin is read-only and holds again */
    p = find_in(g_pins, g_npins, bare(uri));
    if (p)
    {
        learned = p->learned;
        pin_free(p);
        *p = g_pins[--g_npins];
        if (learned)
            store_save();
    }
    return SUCCESS;
}

static void seen_free(void);
static void hashed_drop(int all);

void pins_finish(void)
{
    seen_free();
    hashed_drop(1);
    own_free();
    pkg_free();
    accepted_free();
    qual_forget();
    OMXC_POST(g_npins == 0 && g_npkg == 0 && g_nqual == 0);
}

/* ---------------------------------------------------------------- the check */

int pin_refuse(const char *uri, const char *path, const char *why)
{
    int code;

    OMXC_PRE(uri != NULL && path != NULL && why != NULL);
    code = refuse(OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP, uri, "%s %s", path, why);
    OMXC_POST(*pins_why(uri, code));
    return code;
}

/* root/path as a file name: a pin names its files percent-encoded, whatever its path holds of whitespace */
static int full_path(const char *root, const char *path, char *full, size_t size)
{
    char name[PATH_MAX];
    const char *c;
    int slashes = 0, decoded = 0;

    if (phd_pin_path_decode(path, name, sizeof(name)) != 0)
        return -1;
    for (c = path; *c; c++)
        slashes += *c == '/';
    for (c = name; *c; c++)
        decoded += *c == '/';
    if (slashes != decoded)
        return -1;
    return snprintf(full, size, "%s/%s", root, name) >= (int)size ? -1 : 0;
}

/* ---------------------------------------------------------------- what the last check hashed */

/* each file the last pins_check hashed, as the descriptor it hashed was: a worker opens the file again by path, so after
 * its add the path must still be that file, unchanged, and the plugin's code mapped in the worker that very file */
typedef struct
{
    char *path;
    dev_t dev;
    ino_t ino;
    struct timespec mtime, ctime;
    off_t size;
} seen_t;

/** Whether a file is the one seen and unchanged: its device, inode, size, modification time and change time.
 * PRE: s and st are not NULL. POST: none: the answer is the comparison. */
static int seen_still(const seen_t *s, const struct stat *st)
{
    OMXC_PRE(s != NULL && st != NULL);
    return st->st_dev == s->dev && st->st_ino == s->ino && st->st_size == s->size &&
           st->st_mtim.tv_sec == s->mtime.tv_sec && st->st_mtim.tv_nsec == s->mtime.tv_nsec &&
           st->st_ctim.tv_sec == s->ctime.tv_sec && st->st_ctim.tv_nsec == s->ctime.tv_nsec;
}

static seen_t *g_seen;
static int g_nseen, g_seen_cap;
static char *g_seen_uri;

static void seen_reset(const char *uri)
{
    while (g_nseen)
        free(g_seen[--g_nseen].path);
    free(g_seen_uri);
    g_seen_uri = uri ? strdup(uri) : NULL;
}

static void seen_free(void)
{
    seen_reset(NULL);
    free(g_seen);
    g_seen = NULL;
    g_seen_cap = 0;
}

/** The file of a descriptor as it is now, no path in it. PRE: s and st are not NULL. POST: seen_still(s, st). */
static void seen_take(seen_t *s, const struct stat *st)
{
    OMXC_PRE(s != NULL && st != NULL);
    s->dev = st->st_dev;
    s->ino = st->st_ino;
    s->mtime = st->st_mtim;
    s->ctime = st->st_ctim;
    s->size = st->st_size;
    OMXC_POST(seen_still(s, st));
}

/** A file hashed by this pins_check, kept for pins_loaded. PRE: path and st are not NULL. POST: 0 and it is kept, or -1. */
static int seen_add(const char *path, const struct stat *st)
{
    OMXC_PRE(path != NULL && st != NULL);
    if (g_nseen == g_seen_cap)
    {
        int cap = g_seen_cap ? g_seen_cap * 2 : 8;
        seen_t *more = realloc(g_seen, cap * sizeof(seen_t));

        if (!more)
            return -1;
        g_seen = more;
        g_seen_cap = cap;
    }
    if (!(g_seen[g_nseen].path = strdup(path)))
        return -1;
    seen_take(&g_seen[g_nseen], st);
    g_nseen++;
    OMXC_POST(g_nseen <= g_seen_cap);
    return 0;
}

/* ---------------------------------------------------------------- a file hashed once */

/* an add asks for the digest of its plugin's files up to four times, and for that of every plugin its worker and its rack
 * hold already: each digest is kept beside the file it was taken of, by the rule pins_loaded holds a worker's file to. The
 * change time that rule reads moves by the kernel's tick: a file that changed a moment before it was hashed can change again
 * and show the same time, so its digest is kept while the add is answered (pins_hold) and no longer */
typedef struct
{
    seen_t file;
    char hex[PHD_SHA256_HEX_LEN + 1];
    int settled;
} hashed_t;

/* how long a file must have stood unchanged for its digest to outlive the add, far above the coarsest tick of a file
 * system's times (two seconds, FAT's) */
#define SETTLED_S 3

static hashed_t *g_hashed;
static int g_nhashed, g_hold;

/** Whether a file has stood unchanged long enough.
 * PRE: st is not NULL.
 * POST: 1 or 0, 0 for one whose change time is to come. */
static int settled(const struct stat *st)
{
    time_t now;
    int old;

    OMXC_PRE(st != NULL);
    now = time(NULL);
    old = st->st_ctim.tv_sec <= now && now - st->st_ctim.tv_sec >= SETTLED_S;
    OMXC_POST(!old || st->st_ctim.tv_sec <= now);
    return old;
}

/** The digests that do not outlive the add are left out, or with all set every one.
 * PRE: none.
 * POST: only settled ones are left, none with all set. */
static void hashed_drop(int all)
{
    int n, kept = 0;

    for (n = 0; n < g_nhashed; n++)
        if (!all && g_hashed[n].settled)
            g_hashed[kept++] = g_hashed[n];
    g_nhashed = kept;
    if (!kept)
    {
        free(g_hashed);
        g_hashed = NULL;
    }
    OMXC_POST(!all || (!g_nhashed && !g_hashed));
}

/* PRE: no hold is on. POST: a digest taken from here on is kept until pins_release at least. */
void pins_hold(void)
{
    OMXC_PRE(!g_hold);
    g_hold = 1;
    OMXC_POST(g_hold);
}

/* PRE: a hold is on. POST: none is, and only digests of settled files are kept. */
void pins_release(void)
{
    OMXC_PRE(g_hold);
    g_hold = 0;
    hashed_drop(0);
    OMXC_POST(!g_hold);
}

/** Keeps a digest beside its file, in the place of what the same inode held before.
 * PRE: st is not NULL and hex holds a digest.
 * POST: kept, or not for want of memory: it is hashed again then. */
static void hashed_keep(const struct stat *st, const char *hex)
{
    hashed_t *more;
    int n;

    OMXC_PRE(st != NULL && hex != NULL && strlen(hex) == PHD_SHA256_HEX_LEN);
    for (n = 0; n < g_nhashed && (g_hashed[n].file.dev != st->st_dev || g_hashed[n].file.ino != st->st_ino); n++)
        ;
    if (n == g_nhashed)
    {
        if ((more = realloc(g_hashed, (size_t)(n + 1) * sizeof(*more))) == NULL)
            return;
        g_hashed = more;
        g_nhashed++;
    }
    g_hashed[n].file.path = NULL;
    g_hashed[n].settled = settled(st);
    seen_take(&g_hashed[n].file, st);
    memcpy(g_hashed[n].hex, hex, sizeof(g_hashed[n].hex));
    OMXC_POST(n < g_nhashed && seen_still(&g_hashed[n].file, st));
}

/* PRE: fd is open, st is its fstat taken before this call, hex holds a digest. POST: 0 and hex the digest of the file, one
 * kept only while the file is the very one it was taken of; else -1. */
int pins_fd_digest(int fd, const struct stat *st, char hex[OMX_PLUGIN_DB_PIN_SHA256_HEX_LEN + 1])
{
    int n;

    OMXC_PRE(fd >= 0 && st != NULL && hex != NULL);
    for (n = 0; n < g_nhashed; n++)
        if (seen_still(&g_hashed[n].file, st))
        {
            memcpy(hex, g_hashed[n].hex, sizeof(g_hashed[n].hex));
            return 0;
        }
    if (phd_pin_fd_digest(fd, hex) != 0)
        return -1;
    if (g_hold || settled(st))
        hashed_keep(st, hex);
    OMXC_POST(strlen(hex) == PHD_SHA256_HEX_LEN);
    return 0;
}

/* whether /proc/<pid>/maps maps the file `s` hashed: its inode, on its device or at its path (a btrfs subvolume shows
 * stat a device of its own and the maps the filesystem's) */
static int mapped(pid_t pid, const seen_t *s)
{
    char maps[64], line[PATH_MAX + 256], real[PATH_MAX];
    FILE *f;
    int found = 0, have_real = realpath(s->path, real) != NULL;

    snprintf(maps, sizeof(maps), "/proc/%d/maps", (int)pid);
    if (!(f = fopen(maps, "re")))
        return 0;
    while (!found && fgets(line, sizeof(line), f))
    {
        unsigned int maj, min;
        unsigned long long ino;
        int at = 0;
        char *name;

        if (sscanf(line, "%*s %*s %*s %x:%x %llu %n", &maj, &min, &ino, &at) < 3 || !at || (ino_t)ino != s->ino)
            continue;
        name = line + at;
        name[strcspn(name, "\n")] = '\0';
        found = (maj == major(s->dev) && min == minor(s->dev)) || (have_real && !strcmp(name, real));
    }
    fclose(f);
    return found;
}

/** PRE: uri is not NULL. POST: SUCCESS with every file the last pins_check hashed still that file, and `binary`, when named,
 * the one the worker maps; else a pin's refusal. */
int pins_loaded(const char *uri, pid_t worker, const char *binary)
{
    const seen_t *code = NULL;
    struct stat st;
    int n;

    OMXC_PRE(uri != NULL);
    if (!g_seen_uri || strcmp(g_seen_uri, uri))
        return pin_refuse(uri, binary ? binary : "", "was loaded without a check of its pin");
    for (n = 0; n < g_nseen; n++)
    {
        const seen_t *s = &g_seen[n];

        if (stat(s->path, &st) != 0 || !seen_still(s, &st))
            return pin_refuse(uri, s->path, "changed between its hash and the worker's load");
    }
    /* the file the plugin's code is loaded from, by its name (never by what is at the path now): a directory bundle's is
     * the one pinned file inside it */
    if (binary)
    {
        char want[PATH_MAX], real[PATH_MAX];
        size_t len = strlen(binary);
        int dir = stat(binary, &st) == 0 && S_ISDIR(st.st_mode), have = realpath(binary, want) != NULL;

        for (n = 0; n < g_nseen && !code; n++)
            if (dir ? !strncmp(g_seen[n].path, binary, len) && g_seen[n].path[len] == '/'
                    : !strcmp(g_seen[n].path, binary) ||
                      (have && realpath(g_seen[n].path, real) && !strcmp(real, want)))
                code = &g_seen[n];
        if (!code)
            return pin_refuse(uri, binary, "is not a file its pin holds");
        if (!mapped(worker, code))
            return pin_refuse(uri, code->path, "is not the file the worker loaded");
    }
    OMXC_POST(!binary || code != NULL);
    return SUCCESS;
}

/** the file of a pin hashed over one open descriptor, its identity kept for pins_loaded. A digest recorded before the
 * schemes (plugin-db's README, The digest of a file) is the file/1 digest of the whole file, an ELF file's too: when it is
 * that of this very file, the pin holds, and `*migrated` is set with the file's own digest in `want`, which a learned pin
 * (the store's) then keeps; a pin file or a package's pins file is never written, and its digest holds for this file
 * PRE: root, path, want, uri and migrated are not NULL.
 * POST: SUCCESS with `want` the file's own digest or one of before it holds for, else a refusal. */
static int hash_file(const char *root, const char *path, char want[PHD_SHA256_HEX_LEN + 1], const char *uri, int *migrated)
{
    char full[PATH_MAX * 2], hex[PHD_SHA256_HEX_LEN + 1], whole[PHD_SHA256_HEX_LEN + 1];
    struct stat st;
    int fd, rc = SUCCESS;

    OMXC_PRE(root != NULL && path != NULL && want != NULL && uri != NULL && migrated != NULL);
    if (full_path(root, path, full, sizeof(full)) != 0)
        return pin_refuse(uri, path, "is not a file name");
    fd = open(full, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return pin_refuse(uri, path, "is missing");
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode))
        rc = pin_refuse(uri, path, "is not a file");
    else if (pins_fd_digest(fd, &st, hex) != 0)
        rc = pin_refuse(uri, path, "differs from its pin");
    else if (strcmp(hex, want))
    {
        if (phd_pin_fd_is_elf(fd) == 1 && phd_pin_fd_digest_file(fd, whole) == 0 && !strcmp(whole, want))
        {
            fprintf(stderr, "plugin-hostd: %s: %s: its pin holds the digest of the whole file (" PHD_PIN_FILE_SCHEME_FILE
                            "), recorded before " PHD_PIN_FILE_SCHEME_ELF_LOAD ": it is this file, now pinned by %s\n",
                    uri, path, hex);
            memcpy(want, hex, sizeof(hex));
            *migrated = 1;
        }
        else
            rc = pin_refuse(uri, path, "differs from its pin");
    }
    if (rc == SUCCESS && seen_add(full, &st) != 0)
        rc = ERR_MEMORY_ALLOCATION;
    close(fd);
    OMXC_POST(rc != SUCCESS || !strcmp(hex, want));
    return rc;
}

/* ---------------------------------------------------------------- first use */

/** The digest of a plugin's file, and, when `whole` is given, the digest of the whole file of an ELF file, which a pin recorded
 * before the schemes holds (hash_file); "" for a file that is no ELF.
 * PRE: root, path and hex are not NULL.
 * POST: 0 and hex the digest, or -1 for what is no regular file that can be read. */
static int digest_of(const char *root, const char *path, char hex[PHD_SHA256_HEX_LEN + 1], char whole[PHD_SHA256_HEX_LEN + 1])
{
    char full[PATH_MAX * 2];
    struct stat st;
    int fd, rc = -1;

    OMXC_PRE(root != NULL && path != NULL && hex != NULL);
    if (full_path(root, path, full, sizeof(full)) != 0)
        return -1;
    fd = open(full, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode))
        rc = pins_fd_digest(fd, &st, hex);
    if (rc == 0 && whole)
    {
        *whole = '\0';
        if (phd_pin_fd_is_elf(fd) == 1)
            rc = phd_pin_fd_digest_file(fd, whole);
    }
    close(fd);
    OMXC_POST(rc != 0 || strlen(hex) == PHD_SHA256_HEX_LEN);
    return rc;
}

/* `path` with "." and ".." taken out and repeated slashes folded, by its text alone: no link is followed. -1 for a
 * relative path or one that does not fit. */
static int lexical_path(const char *path, char *out, size_t size)
{
    size_t used = 0;
    const char *c = path;

    if (path[0] != '/' || size < 2)
        return -1;
    out[used++] = '/';
    out[used] = '\0';
    while (*c)
    {
        size_t n;

        while (*c == '/')
            c++;
        n = strcspn(c, "/");
        if (n == 0 || (n == 1 && c[0] == '.'))
            ;
        else if (n == 2 && c[0] == '.' && c[1] == '.')
        {
            while (used > 1 && out[used - 1] != '/')
                used--;
            if (used > 1)
                used--;
            out[used] = '\0';
        }
        else
        {
            if (used + (used > 1) + n + 1 > size)
                return -1;
            if (used > 1)
                out[used++] = '/';
            memcpy(out + used, c, n);
            used += n;
            out[used] = '\0';
        }
        c += n;
    }
    return 0;
}

/* whether `under`, a lexical path, is `dir` or below it */
static int below(const char *under, const char *dir)
{
    size_t len = strlen(dir);

    return !strcmp(dir, "/") || (!strncmp(under, dir, len) && (under[len] == '/' || under[len] == '\0'));
}

/** whether `file`, as it is listed (its own links not followed, ".." taken by its text), is inside one directory of the
 * ':'-separated `declared`, each taken as written and as it resolves. A bundle in the search path whose binary is a link
 * out of it (Debian's calf.lv2/calf.so -> /usr/lib/calf/calf.so) is inside; a link put outside the path pointing in is
 * not. A "~" folder is under $HOME (home_entry), and no folder at all with no $HOME.
 * PRE: file is not NULL; declared is NULL or NUL-terminated.
 * POST: 1 when it is inside, else 0. */
static int inside_declared(const char *file, const char *declared)
{
    char listed[PATH_MAX], dir[PATH_MAX], ldir[PATH_MAX], rdir[PATH_MAX];
    const char *c = declared;
    int inside = 0;

    OMXC_PRE(file != NULL);
    if (lexical_path(file, listed, sizeof(listed)) != 0)
        c = NULL;
    while (c && *c && !inside)
    {
        size_t n = strcspn(c, ":");
        int made;

        /* a "~" folder with no $HOME is no folder: it is never inside */
        made = home_is_tilde(c, n) && !home_dir() ? -1 : home_entry(dir, sizeof(dir), c, n);
        if (n && made > 0 && dir[0] == '/')
            inside = (lexical_path(dir, ldir, sizeof(ldir)) == 0 && below(listed, ldir) && strcmp(listed, ldir)) ||
                     (realpath(dir, rdir) && below(listed, rdir) && strcmp(listed, rdir));
        c += n;
        if (*c == ':')
            c++;
    }
    OMXC_POST(inside == 0 || inside == 1);
    return inside;
}

/* a learned file whose listed path is a link: both paths, so what was hashed (the file it resolves to) is on record */
static void say_resolved(const char *uri, const char *full)
{
    char real[PATH_MAX], listed[PATH_MAX];

    if (lexical_path(full, listed, sizeof(listed)) == 0 && realpath(full, real) && strcmp(real, listed))
        fprintf(stderr, "plugin-hostd: %s: %s resolves to %s; learned by its listed path, hashed as the file it resolves to\n",
                uri, listed, real);
}

/** The pin of a uri from the files on disk now, layout unknown, learned; with first_use, only files inside `declared`. With
 * `from`, the pin that does not hold these files any more, only when it still holds their code: every file but the text the format
 * knows (pin_text), an ELF file by any name, has a digest `from` holds, judged on the very bytes the new pin is made of.
 * PRE: format and uri are not NULL; `from` is NULL or a pin of this uri of a format with a pin_text.
 * POST: SUCCESS and the uri's learned pin holds these files (`from` may be gone); else a refusal, and no pin was changed. */
static int record(const format_t *format, const char *uri, const char *search, const char *declared, int first_use, const pin_t *from)
{
    char root[PATH_MAX], hex[PHD_SHA256_HEX_LEN + 1], whole[PHD_SHA256_HEX_LEN + 1] = "", *words;
    names_t files = { NULL, 0 };
    size_t cap = 1;
    int n, code = 0, rc;
    pin_t pin;

    OMXC_PRE(format != NULL && uri != NULL && (!from || format->pin_text != NULL));
    memset(&pin, 0, sizeof(pin));
    rc = format->pin_collect(uri, search, root, sizeof(root), &files);
    if (rc == SUCCESS && (g_store_unreadable || uri_held(uri)))
        rc = refuse(OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP, uri, "%s; not learned", g_store_unreadable
                    ? "the pin store could not be read" : "its line in the pin store is corrupt");
    if (rc != SUCCESS)
    {
        names_free(&files);
        return rc;
    }
    /* first use trusts the files it finds: only in a directory the settings declare plugins in, never any path an add names */
    for (n = 0; first_use && rc == SUCCESS && n < files.n; n++)
    {
        char full[PATH_MAX * 2];

        if (!declared || full_path(root, files.name[n], full, sizeof(full)) != 0 || !inside_declared(full, declared))
            rc = refuse(OMX_REPLY_HOST_PIN_ABSENT_RESP, uri, "%s/%s is outside the declared search path (%s); not learned", root,
                        files.name[n], declared ? declared : "none");
        else
            say_resolved(uri, full);
    }
    if (rc != SUCCESS)
    {
        names_free(&files);
        return rc;
    }
    for (n = 0; n < files.n; n++)
        cap += strlen(files.name[n]) + PHD_SHA256_HEX_LEN + 2;
    words = calloc(1, cap);
    if (!words)
    {
        names_free(&files);
        return ERR_MEMORY_ALLOCATION;
    }
    for (n = 0; n < files.n && rc == SUCCESS; n++)
    {
        const int read = digest_of(root, files.name[n], hex, from ? whole : NULL) == 0;
        const int is_code = read && from && (!format->pin_text(files.name[n]) || *whole);

        if (!read)
            rc = pin_refuse(uri, files.name[n], "is missing or not a file");
        else if (is_code && !held_digest(from, hex) && !(*whole && held_digest(from, whole)))
            rc = pin_refuse(uri, files.name[n], "is code the pin does not hold");
        else
            sprintf(words + strlen(words), "%s%s" PHD_PIN_DIGEST_SEPARATOR "%s", n ? PHD_PIN_FILE_SEPARATOR : "",
                    files.name[n], hex);
        code += is_code;
    }
    if (rc == SUCCESS && from && !code)
        rc = pin_refuse(uri, root, "names no code");
    if (rc == SUCCESS && pin_build(&pin, uri, words, PHD_PIN_LAYOUT_UNKNOWN, NULL, NULL, 1) != SUCCESS)
        rc = pin_refuse(uri, root, "can't be pinned");
    /* the line must fit what pin_set takes, with room for the layout and the verdict that are added later */
    if (rc == SUCCESS && line_size(&pin) + LINE_RESERVE > PHD_LINE_MAX)
    {
        pin_free(&pin);
        rc = pin_refuse(uri, root, "holds too many files for one pin line");
    }
    names_free(&files);
    free(words);
    if (rc != SUCCESS)
        return rc;
    pin.learned = 1;
    if (pin_put(&pin) != 0)
    {
        pin_free(&pin);
        return ERR_MEMORY_ALLOCATION;
    }
    store_save();
    OMXC_POST(find_in(g_pins, g_npins, bare(uri)) != NULL && find_in(g_pins, g_npins, bare(uri))->learned);
    return SUCCESS;
}

int pins_learn(const format_t *format, const char *uri, const char *search, const char *declared)
{
    int rc;

    OMXC_PRE(format != NULL && uri != NULL);
    rc = record(format, uri, search, declared, 1, NULL);
    OMXC_POST(rc != SUCCESS || pins_known(uri));
    return rc;
}

int pins_accept(const format_t *format, const char *uri, const char *search)
{
    const pin_t *p;
    int rc, chosen, was_refused;

    OMXC_PRE(format != NULL && uri != NULL);
    p = find(bare(uri));
    if (!p)
        return refuse(OMX_REPLY_HOST_PIN_ABSENT_RESP, uri, "no pin to accept");
    /* its qualification refused it: the user's choice, kept, and the files as they are now its pin with no verdict, so
     * it runs in a worker of its own like any plugin not qualified for a shared one */
    was_refused = pkg_refused(bare(uri)) != NULL || refused(p);
    /* under first-use every pin_accept is the operator's choice (R-112): a plugin with no verdict is bypassed until it has
     * one or the operator accepts it, and the choice is the daemon's alone to write, a verdict never overwrites it */
    chosen = was_refused || g_accepting;
    if (chosen && (!g_accepting || accepted_add(bare(uri)) != 0))
        return g_accepting ? ERR_MEMORY_ALLOCATION : refuse(OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP, uri, "its pin carries "
                                                            PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED
                                                            ", accepted under pin_mode " PHD_PIN_MODE_FIRST_USE " only");
    rc = record(format, uri, search, NULL, 0, NULL);
    if (chosen && rc != SUCCESS)
        accepted_drop(bare(uri));
    if (chosen)
    {
        accepted_save();
        if (rc == SUCCESS && was_refused)
            fprintf(stderr, "plugin-hostd: %s: its pin carries " PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED
                            "; the user chose to load it, alone in a worker of its own\n", uri);
    }
    OMXC_POST(rc != SUCCESS || pins_known(uri));
    return rc;
}

int pins_set_layout(const char *uri, const char *layout)
{
    char scheme[SCHEME_MAX], hex[PHD_SHA256_HEX_LEN + 1], *copy;
    pin_t *p = find(bare(uri));

    if (!p || phd_pin_layout_parse(layout, scheme, sizeof(scheme), hex) != 0 || strcmp(scheme, PHD_PIN_LAYOUT_SCHEME))
        return ERR_INVALID_OPERATION;
    copy = strdup(layout);
    if (!copy)
        return ERR_MEMORY_ALLOCATION;
    free(p->layout);
    p->layout = copy;
    snprintf(p->scheme, sizeof(p->scheme), "%s", scheme);
    if (p->learned)
        store_save();
    return SUCCESS;
}

/** What the format says the host loads for the plugin, each file held by the pin, then every file the pin holds hashed.
 * PRE: format, uri and p are not NULL; p is the uri's pin.
 * POST: SUCCESS and the files are the pinned ones, else a refusal; pins_loaded reads what was hashed. */
static int files_check(const format_t *format, const char *uri, const char *search, pin_t *p)
{
    char root[PATH_MAX];
    names_t files = { NULL, 0 };
    int n, rc, migrated = 0;

    OMXC_PRE(format != NULL && uri != NULL && p != NULL);
    seen_reset(uri);
    rc = format->pin_collect(uri, search, root, sizeof(root), &files);
    for (n = 0; n < files.n && rc == SUCCESS; n++)
        if (held(p, files.name[n]) < 0)
            rc = pin_refuse(uri, files.name[n], "is named by the plugin and not held by the pin");
    names_free(&files);
    for (n = 0; n < p->nfiles && rc == SUCCESS; n++)
        rc = hash_file(root, p->path[n], p->digest[n], uri, &migrated);
    /* a learned pin of the whole-file digest of these very files keeps their own digest from now on (the store's
     * migration, never a new measurement) */
    if (rc == SUCCESS && migrated && p->learned)
        store_save();
    OMXC_POST(rc != SUCCESS || g_nseen == p->nfiles);
    return rc;
}

/** Whether a pin may follow its plugin to other files (plugin-hostd#174): one the daemon learned itself, under first-use,
 * with no verdict, which would be of the files it was given for, and of a format that tells text from code.
 * PRE: format and p are not NULL. POST: 1 when it may, which record() asks of the pin it follows from, else 0. */
static int follows(const format_t *format, const pin_t *p)
{
    int may;

    OMXC_PRE(format != NULL && p != NULL);
    may = g_accepting && p->learned && !*p->verdict && format->pin_text != NULL;
    OMXC_POST(!may || !refused(p));
    return may;
}

int pins_check(const format_t *format, const char *uri, const char *search, const char **layout)
{
    pin_t *p;
    int rc;

    OMXC_PRE(format != NULL && uri != NULL && layout != NULL);
    /* the store's record of the files as they are now, before any other pin is looked at */
    pins_resolve(format, uri, search);
    p = find(bare(uri));
    if (!p || (strcmp(p->layout, PHD_PIN_LAYOUT_UNKNOWN) && strcmp(p->scheme, PHD_PIN_LAYOUT_SCHEME)))
        return refuse(OMX_REPLY_HOST_PIN_ABSENT_RESP, uri, "%s", p ? "its layout pin is in a scheme this version does not know"
                                                                   : "no pin");
    rc = files_check(format, uri, search, p);
    if (rc == OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP && follows(format, p))
    {
        const why_t mismatch = g_why;

        if (record(format, uri, search, search, 1, p) == SUCCESS)
        {
            fprintf(stderr, "plugin-hostd: %s: its code is the pinned one, only the text beside it changed: the pin is of "
                            "the files there now\n", uri);
            p = find(bare(uri));
            rc = files_check(format, uri, search, p);
        }
        else
            /* the answer is the mismatch, not what kept the files there now from being learned */
            g_why = mismatch;
    }
    /* the verdict is about these very files: only once they are the pinned ones does a refused one refuse the add */
    if (rc == SUCCESS && refuses(p))
        rc = refuse(OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP, uri, "its pin carries " PHD_PIN_VERDICT_KEY
                    PHD_PIN_VERDICT_REFUSED "%s%s", *p->reason ? ": " : "", p->reason);
    if (rc == SUCCESS)
        *layout = strcmp(p->layout, PHD_PIN_LAYOUT_UNKNOWN) ? p->layout : NULL;
    OMXC_POST(rc != SUCCESS || pins_known(uri));
    return rc;
}

/* ---------------------------------------------------------------- what the qualify request is made of (R-112) */

int pins_accepted(const char *uri)
{
    return accepted(bare(uri));
}

int pins_file_at(const char *uri, int n, const char **path, const char **digest)
{
    const pin_t *p = find(bare(uri));

    if (!p || n < 0 || n >= p->nfiles)
        return -1;
    *path = p->path[n];
    *digest = p->digest[n];
    return 0;
}

const char *pins_store_dir_of(char *dir, size_t size)
{
    char *slash;

    if (!*g_store || snprintf(dir, size, "%s", g_store) >= (int)size)
        return NULL;
    slash = strrchr(dir, '/');
    if (!slash)
        return NULL;
    *slash = '\0';
    return dir;
}
