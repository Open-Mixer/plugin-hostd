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

#include <host-errors.h>
#include <plugin-db/pin.h>
#include <plugin-hostd/protocol.h>

#include "formats.h"
#include "fsutil.h"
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
 * written, forgotten when the store changes (docs/pins-from-the-store.md). The handle is kept so
 * a change is noticed by pqdb_changed at every tick, with no restart */
static pin_t *g_qual;
static int g_nqual;
static pqdb *g_qdb;

/* The key of a pin, whichever way a controller wrote the uri: the uri as the worker is given it, and a clap: uri by its
 * path decoded (the key rule of plugin-hostd-protocol's doc/protocol.md, Pins), so "clap:/c/Surge XT.clap#id", quoted, and
 * clap:/c/Surge%20XT.clap#id are one pin. A path that does not decode is its key as written; it is refused where its
 * file is opened. Written into key (size bytes), or the uri itself when it needs no change. */
#define PIN_KEY_MAX (PATH_MAX + 512)
static const char *key_of(const char *uri, char *key, size_t size)
{
    const char *worker_uri, *path, *hash;
    char encoded[PIN_KEY_MAX], decoded[PIN_KEY_MAX];
    size_t len;

    format_of_uri(uri, &worker_uri);
    if (strncmp(worker_uri, PHD_CLAP_URI_PREFIX, strlen(PHD_CLAP_URI_PREFIX)))
        return worker_uri;
    path = worker_uri + strlen(PHD_CLAP_URI_PREFIX);
    hash = strrchr(path, '#');
    len = hash ? (size_t)(hash - path) : strlen(path);
    if (len >= sizeof(encoded) || !memchr(path, PHD_PIN_PATH_ESCAPE[0], len))
        return worker_uri;
    memcpy(encoded, path, len);
    encoded[len] = '\0';
    if (phd_pin_path_decode(encoded, decoded, sizeof(decoded)) != 0 ||
        snprintf(key, size, PHD_CLAP_URI_PREFIX "%s%s", decoded, hash ? hash : "") >= (int)size)
        return worker_uri;
    return key;
}
/* the key of a uri in a buffer of the enclosing block's own: two keys in one expression never share one */
#define bare(uri) key_of((uri), (char[PIN_KEY_MAX]){0}, PIN_KEY_MAX)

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

/* the pin that holds for a uri: a package refusal, else a controller's pin_set, else the store's (a refusal of it is
 * overridden by the user's choice where the check reads it, pins_check), else the host's other pins, else the package's. A pin the daemon learned on first use holds
 * no verdict: it is what the daemon hashed for the check it asked for (R-112), so the store's record of those files, or
 * a package pin of the uri that carries a verdict, the service's answer, holds over it */
static pin_t *find(const char *uri)
{
    pin_t *p = pkg_refusal(uri), *pkg, *q;

    if (p)
        return p;
    p = find_in(g_pins, g_npins, uri);
    if (p && p->from_set)
        return p;
    q = find_in(g_qual, g_nqual, uri);
    if (q)
        return q;
    pkg = find_in(g_pkg, g_npkg, uri);
    if (p && p->learned && !*p->verdict && pkg && *pkg->verdict && !accepted(uri))
        return pkg;
    return p ? p : pkg;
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

static const char *store_path(const char *configured)
{
    const char *state = getenv("XDG_STATE_HOME"), *home = getenv("HOME");

    if (*configured)
        snprintf(g_store, sizeof(g_store), "%s", configured);
    else if (state && *state)
        snprintf(g_store, sizeof(g_store), "%s/" STORE_NAME, state);
    else if (home && *home)
        snprintf(g_store, sizeof(g_store), "%s/.local/state/" STORE_NAME, home);
    else
        g_store[0] = '\0';
    return g_store;
}

static void line_write(FILE *file, const pin_t *p)
{
    char uri[LINE_MAX_PIN];
    int n;

    /* a uri with a blank in it is one word only in quotes */
    words_write(p->uri, uri, sizeof(uri));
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

static int digest_of(const char *root, const char *path, char hex[PHD_SHA256_HEX_LEN + 1]);

static void qual_drop(const char *uri)
{
    pin_t *p = find_in(g_qual, g_nqual, uri);

    if (p)
    {
        pin_free(p);
        *p = g_qual[--g_nqual];
    }
}

/* the store's pins forgotten and its handle closed: the next lookup opens it as it is now */
static void qual_reset(void)
{
    while (g_nqual)
        pin_free(&g_qual[--g_nqual]);
    free(g_qual);
    g_qual = NULL;
    qualcost_close(g_qdb);
    g_qdb = NULL;
}

int pins_resolve(const format_t *format, const char *uri, const char *search)
{
    const char *key = bare(uri), *worker_uri, *hash, *id, *store_format;
    char root[PATH_MAX], (*hex)[PHD_SHA256_HEX_LEN + 1] = NULL, *words = NULL;
    char **sorted = NULL, (*sorted_hex)[PHD_SHA256_HEX_LEN + 1] = NULL;
    names_t files = { NULL, 0 };
    qualcost_pin_t got;
    size_t cap = 1;
    pin_t pin, *grown;
    int n, k, found = 0;

    qual_drop(key);
    if (!g_qdb)
        g_qdb = qualcost_open();
    if (!g_qdb || format->pin_collect(uri, search, root, sizeof(root), &files) != SUCCESS || files.n <= 0)
        goto out;
    hex = calloc((size_t)files.n, sizeof(*hex));
    if (!hex)
        goto out;
    for (n = 0; n < files.n; n++)
    {
        if (digest_of(root, files.name[n], hex[n]) != 0)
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
        hash = strrchr(worker_uri, '#');
        if (!hash)
            goto out;
        id = hash + 1;
        store_format = "clap";
    }
    else
    {
        id = worker_uri;
        store_format = "lv2";
    }
    if (!qualcost_pin(g_qdb, store_format, id, !strcmp(store_format, "clap") && files.n == 1 ? files.name[0] : NULL,
                      files.n, sorted, (const char (*)[65])sorted_hex, &got))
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
    g_qual[g_nqual++] = pin;
    found = 1;
out:
    names_free(&files);
    free(hex);
    free(sorted);
    free(sorted_hex);
    free(words);
    return found;
}

int pins_init(const char *store, const char *dir)
{
    held_free();
    pkg_free();
    snprintf(g_cfg_store, sizeof(g_cfg_store), "%s", store);
    snprintf(g_cfg_dir, sizeof(g_cfg_dir), "%s", dir);
    g_signature = signature();
    qual_reset();
    g_qdb = qualcost_open();
    load();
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

    /* the store's pins are read again at the next lookup, from the store as it is now */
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
}

int pins_changed(void)
{
    /* the store: another file than the one the handle opened, or a store that could not be opened and now can */
    if (g_qdb ? pqdb_changed(g_qdb) : (g_qdb = qualcost_open()) != NULL)
        return 1;
    return *g_cfg_dir && signature() != g_signature;
}

int pins_set(const char *uri, const char *files, const char *layout, const char *verdict, const char *pool)
{
    pin_t pin;
    int rc = pin_build(&pin, uri, files, layout, verdict, pool, 0);

    if (rc != SUCCESS)
        return rc;
    if (pkg_refusal(pin.uri))
    {
        fprintf(stderr, "plugin-hostd: %s: its pins.d pin carries " PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED
                        ", which pin_set does not override\n", pin.uri);
        pin_free(&pin);
        return OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP;
    }
    pin.from_set = 1;
    if (pin_put(&pin) != 0)
    {
        pin_free(&pin);
        return ERR_MEMORY_ALLOCATION;
    }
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
    const pin_t *p = find(bare(uri));

    if (!p || p->nfiles < 1)
        return -1;
    memcpy(hex, p->digest[0], PHD_SHA256_HEX_LEN + 1);
    return 0;
}

int pins_in_process(const char *uri)
{
    const pin_t *p = find(bare(uri));

    return p && !strcmp(p->verdict, PHD_PIN_VERDICT_IN_PROCESS);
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

void pins_finish(void)
{
    seen_free();
    own_free();
    pkg_free();
    accepted_free();
    qual_reset();
}

/* ---------------------------------------------------------------- the check */

int pin_refuse(const char *uri, const char *path, const char *why)
{
    fprintf(stderr, "plugin-hostd: %s: %s %s\n", uri, path, why);
    return OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP;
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
    struct timespec ctime;
    off_t size;
} seen_t;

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

static int seen_add(const char *path, const struct stat *st)
{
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
    g_seen[g_nseen].dev = st->st_dev;
    g_seen[g_nseen].ino = st->st_ino;
    g_seen[g_nseen].ctime = st->st_ctim;
    g_seen[g_nseen].size = st->st_size;
    g_nseen++;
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

int pins_loaded(const char *uri, pid_t worker, const char *binary)
{
    const seen_t *code = NULL;
    struct stat st;
    int n;

    if (!g_seen_uri || strcmp(g_seen_uri, uri))
        return pin_refuse(uri, binary ? binary : "", "was loaded without a check of its pin");
    for (n = 0; n < g_nseen; n++)
    {
        const seen_t *s = &g_seen[n];

        if (stat(s->path, &st) != 0 || st.st_dev != s->dev || st.st_ino != s->ino || st.st_size != s->size ||
            st.st_ctim.tv_sec != s->ctime.tv_sec || st.st_ctim.tv_nsec != s->ctime.tv_nsec)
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
    return SUCCESS;
}

/* ---------------------------------------------------------------- one digest per file as it is */

/* The digests taken, by the identity of the file each was taken of: device, inode, size, modification and change time.
 * An add hashed each of its plugin's files up to four times (the store's lookup, the placement's, the check and the
 * descriptor's name, #422), and every instance of the same plugin as many again; a file is hashed once now while that
 * identity holds. Any write, truncation, rename over it or chmod moves the change time, which no caller can set, so a
 * changed file is a miss and is hashed again; it is the identity pins_loaded already trusts (docs/threat-model.md). */
#define DIGEST_MEMO 256

typedef struct DIGEST_MEMO_T {
    dev_t dev;
    ino_t ino;
    off_t size;
    struct timespec mtime, ctime;
    char hex[PHD_SHA256_HEX_LEN + 1];
} digest_memo_t;

static digest_memo_t g_digest_memo[DIGEST_MEMO];
static int g_digest_memo_n, g_digest_memo_next;

static int same_file(const digest_memo_t *m, const struct stat *st)
{
    return m->dev == st->st_dev && m->ino == st->st_ino && m->size == st->st_size &&
           m->mtime.tv_sec == st->st_mtim.tv_sec && m->mtime.tv_nsec == st->st_mtim.tv_nsec &&
           m->ctime.tv_sec == st->st_ctim.tv_sec && m->ctime.tv_nsec == st->st_ctim.tv_nsec;
}

int pins_fd_digest(int fd, const struct stat *st, char hex[PHD_SHA256_HEX_LEN + 1])
{
    digest_memo_t *m;
    int k;

    for (k = 0; k < g_digest_memo_n; k++)
        if (same_file(&g_digest_memo[k], st))
        {
            memcpy(hex, g_digest_memo[k].hex, PHD_SHA256_HEX_LEN + 1);
            return 0;
        }
    if (phd_pin_fd_digest(fd, hex) != 0)
        return -1;
    m = &g_digest_memo[g_digest_memo_next];
    g_digest_memo_next = (g_digest_memo_next + 1) % DIGEST_MEMO;
    if (g_digest_memo_n < DIGEST_MEMO)
        g_digest_memo_n++;
    m->dev = st->st_dev;
    m->ino = st->st_ino;
    m->size = st->st_size;
    m->mtime = st->st_mtim;
    m->ctime = st->st_ctim;
    memcpy(m->hex, hex, PHD_SHA256_HEX_LEN + 1);
    return 0;
}

/* the file of a pin hashed over one open descriptor, its identity kept for pins_loaded. A digest recorded before the
 * schemes (plugin-db's README, The digest of a file) is the file/1 digest of the whole file, an ELF file's too: when it is
 * that of this very file, the pin holds, and `*migrated` is set with the file's own digest in `want`, which a learned pin
 * (the store's) then keeps; a pin file or a package's pins file is never written, and its digest holds for this file */
static int hash_file(const char *root, const char *path, char want[PHD_SHA256_HEX_LEN + 1], const char *uri, int *migrated)
{
    char full[PATH_MAX * 2], hex[PHD_SHA256_HEX_LEN + 1], whole[PHD_SHA256_HEX_LEN + 1];
    struct stat st;
    int fd, rc = SUCCESS;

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
    return rc;
}

/* ---------------------------------------------------------------- first use */

static int digest_of(const char *root, const char *path, char hex[PHD_SHA256_HEX_LEN + 1])
{
    char full[PATH_MAX * 2];
    struct stat st;
    int fd, rc = -1;

    if (full_path(root, path, full, sizeof(full)) != 0)
        return -1;
    fd = open(full, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode))
        rc = pins_fd_digest(fd, &st, hex);
    close(fd);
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

/* whether `file`, as it is listed (its own links not followed, ".." taken by its text), is inside one directory of the
 * ':'-separated `declared`, each taken as written and as it resolves. A bundle in the search path whose binary is a link
 * out of it (Debian's calf.lv2/calf.so -> /usr/lib/calf/calf.so) is inside; a link put outside the path pointing in is
 * not. */
static int inside_declared(const char *file, const char *declared)
{
    char listed[PATH_MAX], dir[PATH_MAX], ldir[PATH_MAX], rdir[PATH_MAX];
    const char *c = declared, *home = getenv("HOME");

    if (lexical_path(file, listed, sizeof(listed)) != 0)
        return 0;
    while (c && *c)
    {
        size_t n = strcspn(c, ":");
        int made;

        if (c[0] == '~' && (n == 1 || c[1] == '/'))
            made = home && *home ? snprintf(dir, sizeof(dir), "%s%.*s", home, (int)n - 1, c + 1) : -1;
        else
            made = snprintf(dir, sizeof(dir), "%.*s", (int)n, c);
        if (n && made > 0 && made < (int)sizeof(dir) && dir[0] == '/')
        {
            if (lexical_path(dir, ldir, sizeof(ldir)) == 0 && below(listed, ldir) && strcmp(listed, ldir))
                return 1;
            if (realpath(dir, rdir) && below(listed, rdir) && strcmp(listed, rdir))
                return 1;
        }
        c += n;
        if (*c == ':')
            c++;
    }
    return 0;
}

/* a learned file whose listed path is a link: both paths, so what was hashed (the file it resolves to) is on record */
static void say_resolved(const char *uri, const char *full)
{
    char real[PATH_MAX], listed[PATH_MAX];

    if (lexical_path(full, listed, sizeof(listed)) == 0 && realpath(full, real) && strcmp(real, listed))
        fprintf(stderr, "plugin-hostd: %s: %s resolves to %s; learned by its listed path, hashed as the file it resolves to\n",
                uri, listed, real);
}

/* the pin of a uri from the files on disk now, layout unknown, learned; with `declared`, only files inside it */
static int record(const format_t *format, const char *uri, const char *search, const char *declared, int first_use)
{
    char root[PATH_MAX], hex[PHD_SHA256_HEX_LEN + 1], *words;
    names_t files = { NULL, 0 };
    size_t cap = 1;
    int n, rc = format->pin_collect(uri, search, root, sizeof(root), &files);
    pin_t pin;

    memset(&pin, 0, sizeof(pin));

    if (rc == SUCCESS && (g_store_unreadable || uri_held(uri)))
    {
        fprintf(stderr, "plugin-hostd: %s: %s; not learned\n", uri, g_store_unreadable
                ? "the pin store could not be read" : "its line in the pin store is corrupt");
        rc = OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP;
    }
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
        {
            fprintf(stderr, "plugin-hostd: %s: %s/%s is outside the declared search path (%s); not learned\n", uri, root,
                    files.name[n], declared ? declared : "none");
            rc = OMX_REPLY_HOST_PIN_ABSENT_RESP;
        }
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
        if (digest_of(root, files.name[n], hex) != 0)
            rc = pin_refuse(uri, files.name[n], "is missing or not a file");
        else
            sprintf(words + strlen(words), "%s%s" PHD_PIN_DIGEST_SEPARATOR "%s", n ? PHD_PIN_FILE_SEPARATOR : "",
                    files.name[n], hex);
    }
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
    return SUCCESS;
}

int pins_learn(const format_t *format, const char *uri, const char *search, const char *declared)
{
    return record(format, uri, search, declared, 1);
}

int pins_accept(const format_t *format, const char *uri, const char *search)
{
    const pin_t *p = find(bare(uri));
    int rc, chosen, was_refused;

    if (!p)
        return OMX_REPLY_HOST_PIN_ABSENT_RESP;
    /* its qualification refused it: the user's choice, kept, and the files as they are now its pin with no verdict, so
     * it runs in a worker of its own like any plugin not qualified for a shared one */
    was_refused = pkg_refused(bare(uri)) != NULL || refused(p);
    /* under first-use every pin_accept is the operator's choice (R-112): a plugin with no verdict is bypassed until it has
     * one or the operator accepts it, and the choice is the daemon's alone to write, a verdict never overwrites it */
    chosen = was_refused || g_accepting;
    if (chosen && (!g_accepting || accepted_add(bare(uri)) != 0))
        return g_accepting ? ERR_MEMORY_ALLOCATION : OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP;
    rc = record(format, uri, search, NULL, 0);
    if (chosen && rc != SUCCESS)
        accepted_drop(bare(uri));
    if (chosen)
    {
        accepted_save();
        if (rc == SUCCESS && was_refused)
            fprintf(stderr, "plugin-hostd: %s: its pin carries " PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED
                            "; the user chose to load it, alone in a worker of its own\n", uri);
    }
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

int pins_check(const format_t *format, const char *uri, const char *search, const char **layout)
{
    pin_t *p;

    /* the store's record of the files as they are now, before any other pin is looked at */
    pins_resolve(format, uri, search);
    p = find(bare(uri));
    char root[PATH_MAX];
    names_t files = { NULL, 0 };
    int n, rc, migrated = 0;

    if (!p || (strcmp(p->layout, PHD_PIN_LAYOUT_UNKNOWN) && strcmp(p->scheme, PHD_PIN_LAYOUT_SCHEME)))
    {
        fprintf(stderr, "plugin-hostd: %s: %s\n", uri, p ? "its layout pin is in a scheme this version does not know"
                                                          : "no pin");
        return OMX_REPLY_HOST_PIN_ABSENT_RESP;
    }
    seen_reset(uri);
    /* what the format says the host loads for the plugin, each held by the pin, then every file the pin holds hashed */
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
    /* the verdict is about these very files: only once they are the pinned ones does a refused one refuse the add */
    if (rc == SUCCESS && !strcmp(p->verdict, PHD_PIN_VERDICT_REFUSED) && !accepted(bare(uri)))
    {
        fprintf(stderr, "plugin-hostd: %s: its pin carries " PHD_PIN_VERDICT_KEY PHD_PIN_VERDICT_REFUSED "\n", uri);
        rc = OMX_REPLY_PLUGIN_HOSTD_PIN_REFUSED_RESP;
    }
    if (rc == SUCCESS)
        *layout = strcmp(p->layout, PHD_PIN_LAYOUT_UNKNOWN) ? p->layout : NULL;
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
