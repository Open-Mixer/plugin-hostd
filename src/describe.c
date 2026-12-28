/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/* A field dump through a format table (describe.h, docs/formats.md). The table says what each field becomes; what is
 * left here is the shape of a descriptor: which scope is a control or a port, the LV2 channels gathered into ports, and
 * the defaults docs/formats.md#the-descriptor-describe-writes names. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <ctype.h>
#include <dirent.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <plugin-db/pin.h>
#include <plugin-hostd-protocol/surface.h>
#include <omx-contract/check.h>

#include "describe.h"
#include "pages.h"
#include "transforms.h"
#include "uri_prefix.h"

/* a literal into a string that grows */
#define SBL(b, lit) sb_put(b, lit, sizeof(lit) - 1)

#define DUMP_VERSION_LINE "# omx-clap-scan --fields 1"
#define SCHEMA_URL "https://openmixer.org/schema/omx-contract/v0/omx-contract.schema.json"

/* the scope words of a dump, the scan domain's (describe_scopes): the parser holds what each is, never its name */
static const scan_words *g_scopes;

void describe_scopes(const scan_words *words)
{
    g_scopes = words;
}

/* the scanner that made the dump, as the JSON object a descriptor carries it in (describe_scanner) */
static const char *g_scanner;

/** @brief names the scanner that made the dump; describe.h says more
 *
 * PRE: scan is NULL or not empty.
 * POST: the descriptors written from here on carry it, or none.
 */
void describe_scanner(const char *scan)
{
    OMXC_PRE(scan == NULL || *scan);
    g_scanner = scan;
    OMXC_POST(g_scanner == scan);
}

static const char *scope_word(enum scan_scope s)
{
    return g_scopes != NULL ? g_scopes->scope[s] : "";
}

static char *g_why;
static size_t g_why_size;

static int refuse(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static int refuse(const char *fmt, ...)
{
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(g_why, g_why_size, fmt, ap);
    va_end(ap);
    return -1;
}

/* ---------------------------------------------------------------- the words describe writes */

typedef enum { W_STR, W_NUM, W_BOOL, W_HANDLE, W_LIST, W_POINTS, W_GROUP } wtype_t;

static const struct
{
    const char *word;
    wtype_t type;
} WORDS[] = {
    { "plugin.id", W_STR }, { "plugin.name", W_STR }, { "plugin.vendor", W_STR }, { "plugin.version", W_STR },
    { "plugin.doc", W_STR }, { "plugin.features", W_LIST },
    { "controls[].id", W_HANDLE }, { "controls[].name", W_STR }, { "controls[].kind", W_STR },
    { "controls[].travel.min", W_NUM }, { "controls[].travel.max", W_NUM }, { "controls[].travel.default", W_NUM },
    { "controls[].travel.unit", W_STR }, { "controls[].travel.scale", W_STR }, { "controls[].group", W_GROUP },
    { "controls[].labels", W_POINTS }, { "controls[].meaning", W_STR }, { "controls[].hidden", W_BOOL },
    { "controls[].readonly", W_BOOL }, { "controls[].automatable", W_BOOL }, { "controls[].symbol", W_STR },
    { "controls[].travel.step", W_NUM },
    { "meters[].id", W_HANDLE }, { "meters[].symbol", W_STR }, { "meters[].kind", W_STR }, { "meters[].channels", W_NUM },
    { "meters[].min", W_NUM }, { "meters[].max", W_NUM },
    { "ports[].id", W_HANDLE }, { "ports[].name", W_STR }, { "ports[].kind", W_STR }, { "ports[].direction", W_STR },
    { "ports[].role", W_STR }, { "ports[].channels", W_NUM }, { "ports[].layout", W_STR }, { "ports[].dialects", W_LIST },
    { "needs.transport", W_BOOL }, { "needs.tempo", W_BOOL }, { "needs.extensions.required", W_LIST },
    { "needs.extensions.optional", W_LIST }, { "latency.reports", W_BOOL }, { "instrument.voices", W_NUM },
    { "source.from", W_STR },
};

static int word_index(const char *word)
{
    size_t i;

    for (i = 0; i < sizeof(WORDS) / sizeof(WORDS[0]); i++)
        if (!strcmp(WORDS[i].word, word))
            return (int)i;
    return -1;
}

/* ---------------------------------------------------------------- the table */

enum { C_WORD, C_EXTENSION, C_DROPPED };

typedef struct
{
    const char *key;
    const char *term; /* the term link it covers, <TERMS item>#<term>, or NULL for a row with x-from */
    int cls;
    int word; /* WORDS index */
    const transforms_entry_t *t;
    transforms_data_t d;
} row_t;

/* the role tables of the contract directory: each role, the meaning it plays (a JSON literal) and its package */
typedef struct
{
    const char **role, **meaning, **package;
    size_t n;
} roles_t;

typedef struct
{
    const char *format;
    row_t *rows;
    size_t n;
    roles_t roles;
} table_t;

/* a JSON value as the literal a transform reads and writes */
static char *literal(const cJSON *v)
{
    sb_t b = { 0 };

    if (cJSON_IsString(v))
        sb_str(&b, v->valuestring);
    else if (cJSON_IsBool(v))
        sb_printf(&b, "%s", cJSON_IsTrue(v) ? "true" : "false");
    else if (cJSON_IsNumber(v))
    {
        int prec;
        char tmp[40];

        for (prec = 15; prec <= 17; prec++)
        {
            snprintf(tmp, sizeof(tmp), "%.*g", prec, v->valuedouble);
            if (strtod(tmp, NULL) == v->valuedouble)
                break;
        }
        sb_printf(&b, "%s", tmp);
    }
    else
        return NULL;
    return b.s;
}

/* ---------------------------------------------------------------- the role tables (omx-contract docs/contract-dir.md) */

static int read_all(const char *path, sb_t *b)
{
    char buf[65536];
    ssize_t n;
    int fd = open(path, O_RDONLY | O_CLOEXEC);

    if (fd < 0)
        return -1;
    while ((n = read(fd, buf, sizeof(buf))) > 0)
        sb_put(b, buf, (size_t)n);
    close(fd);
    if (b->s == NULL)
        sb_put(b, "", 0);
    return n < 0 ? -1 : 0;
}

/* one package's files, as its MANIFEST.json lists them, each checked against its hash: every roleMeanings item's roles
 * join r. A role a second time, in this package or another, is refused (contract.role.duplicate) */
static int load_package_roles(const char *dir, const char *package, roles_t *r)
{
    char path[4096], hex[PHD_SHA256_HEX_LEN + 1];
    sb_t text = { 0 };
    cJSON *manifest, *files;
    size_t i, j, k, q;

    snprintf(path, sizeof(path), "%s/%s/MANIFEST.json", dir, package);
    if (read_all(path, &text) != 0)
        return 0; /* no manifest: no package of the directory */
    if ((manifest = jparse(text.s)) == NULL || (files = jget(manifest, "files")) == NULL || !cJSON_IsObject(files))
        return refuse("the contract directory's %s/MANIFEST.json lists no files", package);
    for (i = 0; i < jcount(files); i++)
    {
        const char *file = jkey(files, i), *want = cJSON_IsString(jkid(files, i)) ? jkid(files, i)->valuestring : "";
        sb_t body = { 0 };
        cJSON *doc;
        int fd;

        if (strlen(file) < 5 || strcmp(file + strlen(file) - 5, ".json"))
            continue;
        snprintf(path, sizeof(path), "%s/%s/%s", dir, package, file);
        if ((fd = open(path, O_RDONLY | O_CLOEXEC)) < 0)
            return refuse("the contract directory's %s/%s, which its manifest lists, cannot be read", package, file);
        k = phd_pin_fd_digest(fd, hex) == 0 && !strcmp(hex, want);
        close(fd);
        if (!k)
            return refuse("the contract directory's %s/%s does not match its manifest's hash", package, file);
        if (read_all(path, &body) != 0 || (doc = jparse(body.s)) == NULL || !cJSON_IsObject(doc))
            return refuse("the contract directory's %s/%s is no JSON object", package, file);
        for (j = 0; j < jcount(doc); j++)
        {
            const cJSON *item = jkid(doc, j), *roles;

            if (!cJSON_IsObject(item) || !jstr(item, "kind") || strcmp(jstr(item, "kind"), "roleMeanings"))
                continue;
            if ((roles = jget(item, "roles")) == NULL || !cJSON_IsObject(roles))
                return refuse("%s/%s: the roleMeanings item %s holds no roles", package, file, jkey(doc, j));
            for (k = 0; k < jcount(roles); k++)
            {
                const char *role = jstr(jkid(roles, k), "role"), *meaning = jstr(jkid(roles, k), "meaning");
                sb_t lit = { 0 };

                if (role == NULL || meaning == NULL)
                    return refuse("%s/%s: the role %s states no role or no meaning", package, file, jkey(roles, k));
                for (q = 0; q < r->n; q++)
                    if (!strcmp(r->role[q], role))
                        return refuse("contract.role.duplicate: the role %s is declared by %s and by %s", role,
                                      r->package[q], package);
                sb_str(&lit, meaning);
                r->role = realloc(r->role, (r->n + 1) * sizeof(char *));
                r->meaning = realloc(r->meaning, (r->n + 1) * sizeof(char *));
                r->package = realloc(r->package, (r->n + 1) * sizeof(char *));
                r->role[r->n] = strdup(role), r->meaning[r->n] = lit.s, r->package[r->n++] = strdup(package);
            }
        }
    }
    return 0;
}

/* every package of the contract directory's major (<contract dir>/<major>): no directory, or one with no role table,
 * gives no role */
static int load_roles(const char *dir, roles_t *r)
{
    struct dirent *de;
    DIR *d;
    int rc = 0;

    if (dir == NULL)
        return 0;
    if ((d = opendir(dir)) == NULL)
        return 0;
    while (rc == 0 && (de = readdir(d)) != NULL)
        if (de->d_name[0] != '.')
            rc = load_package_roles(dir, de->d_name, r);
    closedir(d);
    return rc;
}

/* ---------------------------------------------------------------- the owners' mappings (docs/formats.md, Lookup values
 * the owners publish) */

static const char *g_owner_dirs;

void describe_owners(const char *dirs)
{
    g_owner_dirs = dirs;
}

/* the domain document of a format owner, <dir>/<domain>/<domain>.json from the first directory of the list that holds
 * it, read once: its $id names the domain and its info.x-owner the owner. NULL, refused, when none holds it, or the
 * first that does holds what is no such document */
static const cJSON *owner_domain(const char *domain, const char *owner)
{
    static struct
    {
        const char *domain;
        cJSON *doc;
    } seen[4];
    static size_t nseen;
    const char *dirs = g_owner_dirs, *next;
    char path[4096], id[512];
    size_t i;

    for (i = 0; i < nseen; i++)
        if (!strcmp(seen[i].domain, domain))
            return seen[i].doc;
    for (; dirs != NULL && *dirs; dirs = next ? next + 1 : NULL)
    {
        sb_t text = { 0 };
        cJSON *doc;
        int len;

        next = strchr(dirs, ':');
        len = next ? (int)(next - dirs) : (int)strlen(dirs);
        if (len == 0)
            continue;
        snprintf(path, sizeof(path), "%.*s/%s/%s.json", len, dirs, domain, domain);
        if (access(path, F_OK) != 0)
            continue;
        if (read_all(path, &text) != 0 || (doc = jparse(text.s)) == NULL || !cJSON_IsObject(doc))
        {
            free(text.s);
            refuse("%s's domain %s (%s) is no JSON object", owner, domain, path);
            return NULL;
        }
        free(text.s);
        snprintf(id, sizeof(id), "https://openmixer.org/contract/%s", domain);
        if (!jstr(doc, "$id") || strcmp(jstr(doc, "$id"), id) || !jstr(jget(doc, "info"), "x-owner") ||
            strcmp(jstr(jget(doc, "info"), "x-owner"), owner))
        {
            refuse("%s is not the domain %s of %s ($id, info.x-owner)", path, domain, owner);
            return NULL;
        }
        if (nseen < sizeof(seen) / sizeof(seen[0]))
            seen[nseen].domain = domain, seen[nseen++].doc = doc;
        return doc;
    }
    refuse("no contract directory holds %s's domain %s (%s)", owner, domain, g_owner_dirs ? g_owner_dirs : "none given");
    return NULL;
}

/* an item of an owner's domain, or NULL, refused */
static const cJSON *owner_item(const char *domain, const char *owner, const char *item)
{
    const cJSON *doc = owner_domain(domain, owner), *it;

    if (doc == NULL)
        return NULL;
    if ((it = jget(jget(jget(doc, "components"), "schemas"), item)) == NULL || !cJSON_IsObject(it))
        refuse("%s's domain %s holds no item %s", owner, domain, item);
    return it;
}

/* whether a word of an owner's item names the term link `term` (<TERMS item>#<term>) in its x-from */
static int names_term(const cJSON *word, const char *term)
{
    const cJSON *from = jget(word, "x-from");
    const char *hash = strchr(term, '#'), *ref;
    size_t i, n = (size_t)(hash - term);

    for (i = 0; from != NULL && cJSON_IsArray(from) && i < jcount(from); i++)
        if ((ref = jstr(jkid(from, i), "$ref")) != NULL && jstr(jkid(from, i), "x-term") &&
            !strcmp(jstr(jkid(from, i), "x-term"), hash + 1) && strlen(ref) > n && ref[strlen(ref) - n - 1] == '/' &&
            !strncmp(ref + strlen(ref) - n, term, n))
            return 1;
    return 0;
}

static void add_pair(transforms_data_t *d, const char *from, const cJSON *to)
{
    const char **f = (const char **)d->from, **t = (const char **)d->to;

    f = realloc(f, (d->n + 1) * sizeof(char *)), t = realloc(t, (d->n + 1) * sizeof(char *));
    f[d->n] = from, t[d->n] = literal(to);
    d->from = f, d->to = t, d->n++;
}

/* a unit-id or designation-meaning row's pairs, read from the mapping the format's owner publishes: 0, or refused */
static int owner_pairs(const table_t *t, row_t *r, const char *tr)
{
    const cJSON *it;
    size_t k;

    if (!strcmp(t->format, "clap"))
    {
        /* omx-clap's OMX_PARAM_CONTRACT_UNIT_IDS, a sheet: each code of the extension's unit to its standard id */
        const cJSON *v;

        if (strcmp(tr, "unit-id"))
            return refuse("row %s: a CLAP table reads no designation", r->key);
        if ((it = owner_item("omx-param-contract", "omx-clap", "OMX_PARAM_CONTRACT_UNIT_IDS")) == NULL)
            return -1;
        if ((v = jget(it, "x-value")) == NULL || !cJSON_IsObject(v))
            return refuse("omx-clap's OMX_PARAM_CONTRACT_UNIT_IDS holds no sheet value");
        for (k = 0; k < jcount(v); k++)
            if (cJSON_IsString(jkid(v, k)))
                add_pair(&r->d, jkey(v, k), jkid(v, k));
    }
    else
    {
        /* plugin-db's domain lv2: the word whose x-from names the row's term; the field units:unit, whose values are the
         * urn:openmixer:unit spellings, reads every word of LV2_OPENMIXER_UNIT_IDS by its x-uri */
        const char *item = !strcmp(tr, "unit-id") ? "LV2_UNIT_IDS" : "LV2_DESIGNATION_MEANINGS";
        const cJSON *words;

        if (r->term == NULL)
            return refuse("row %s: %s reads the owner's word for the row's term, and the row has none", r->key, tr);
        if (!strcmp(tr, "unit-id") && !strcmp(r->term, "LV2_UNITS_TERMS#unit"))
            item = "LV2_OPENMIXER_UNIT_IDS";
        if ((it = owner_item("lv2", "plugin-db", item)) == NULL)
            return -1;
        if ((words = jget(it, "oneOf")) == NULL || !cJSON_IsArray(words))
            return refuse("plugin-db's %s holds no words", item);
        for (k = 0; k < jcount(words); k++)
        {
            const cJSON *w = jkid(words, k), *c = jget(w, "const");

            if (!cJSON_IsString(c))
                continue;
            if (!strcmp(item, "LV2_OPENMIXER_UNIT_IDS") && jstr(w, "x-uri"))
                add_pair(&r->d, jstr(w, "x-uri"), c);
            else if (strcmp(item, "LV2_OPENMIXER_UNIT_IDS") && names_term(w, r->term))
                add_pair(&r->d, r->key, c);
        }
    }
    if (r->d.n == 0)
        return refuse("row %s: the owner's mapping holds no pair for %s (a unit with no standard id is a dropped row "
                      "naming its ruling)", r->key, r->term ? r->term : r->key);
    for (k = 0; k < r->d.n; k++)
        if (r->d.to[k] == NULL)
            return refuse("row %s: the owner's mapping gives a value that is no string", r->key);
    if (transforms_lookup_check(&r->d) != 0)
        return refuse("row %s: the owner's mapping is not one to one", r->key);
    return 0;
}

/** A format table, the map item of omx-clap's domain omx-clap/clap or omx-clap/lv2, parsed into t: its format and one row
 * per source field, each row's class, word, transform and pairs (docs/formats.md).
 * PRE: text and t are not NULL.
 * POST: 0 with t->format "clap" or "lv2" and t->n rows, each with its source field; -1 with the refusal named (refuse()). */
static int load_table(const char *text, table_t *t)
{
    cJSON *doc, *items, *item = NULL, *rows;
    size_t i, k;

    OMXC_PRE(text != NULL && t != NULL);
    doc = jparse(text);

    if (doc == NULL || !cJSON_IsObject(doc))
        return refuse("the table is not one JSON object");
    /* the table is the map item of a domain (omx-clap/clap, omx-clap/lv2): components.schemas holds one item
     * whose x-kind is map (omx-contract's mapping-table kind), its x-format the format and its oneOf one row per source
     * field (const the field, x-term or x-from, x-word, x-extension or x-dropped) */
    items = jget(jget(doc, "components"), "schemas");
    for (i = 0; items != NULL && cJSON_IsObject(items) && i < jcount(items) && item == NULL; i++)
        if (cJSON_IsObject(jkid(items, i)) && jstr(jkid(items, i), "x-kind") && !strcmp(jstr(jkid(items, i), "x-kind"), "map"))
            item = jkid(items, i);
    if (item == NULL || (rows = jget(item, "oneOf")) == NULL || !cJSON_IsArray(rows) || jcount(rows) == 0)
        return refuse("the table holds no map item with rows");
    t->format = jstr(item, "x-format");
    if (t->format == NULL || (strcmp(t->format, "clap") && strcmp(t->format, "lv2")))
        return refuse("the table's format is neither clap nor lv2");
    t->rows = calloc(jcount(rows), sizeof(row_t));
    t->n = jcount(rows);
    for (i = 0; i < jcount(rows); i++)
    {
        row_t *r = &t->rows[i];
        const cJSON *row = jkid(rows, i), *w = jget(row, "x-word");

        if ((r->key = jstr(row, "const")) == NULL)
            return refuse("row %zu of the map has no const, its source field", i);
        r->term = jstr(row, "x-term");
        if (w != NULL)
        {
            const char *word = jstr(w, "word"), *tr = jstr(w, "transform");
            const cJSON *values = jget(w, "values");
            double factor;

            r->cls = C_WORD;
            if (word == NULL || (r->word = word_index(word)) < 0)
                return refuse("row %s: describe writes no word %s", r->key, word ? word : "(none)");
            if (tr == NULL || (r->t = transforms_find(tr)) == NULL)
                return refuse("row %s: transform %s is not in TRANSFORMS(X)", r->key, tr ? tr : "(none)");
            r->d.key = r->key;
            if (!strcmp(tr, "role-to-meaning"))
            {
                /* its data is the contract directory's role tables, never the table's own */
                if (strcmp(word, "controls[].meaning") || jget(w, "values") != NULL)
                    return refuse("row %s: role-to-meaning writes controls[].meaning from the contract directory's "
                                  "role tables, with no values of its own", r->key);
                r->d.from = t->roles.role, r->d.to = t->roles.meaning, r->d.n = t->roles.n;
            }
            if (!strcmp(tr, "unit-id") || !strcmp(tr, "designation-meaning"))
            {
                /* its data is the mapping the format's owner publishes, never the table's own */
                if (values != NULL)
                    return refuse("row %s: %s reads the owner's published mapping, with no values of its own", r->key, tr);
                if (owner_pairs(t, r, tr) != 0)
                    return -1;
            }
            if (jnum(w, "factor", &factor))
                r->d.factor = factor;
            if (values != NULL && cJSON_IsObject(values))
            {
                const char **from = calloc(jcount(values), sizeof(char *)), **to = calloc(jcount(values), sizeof(char *));

                for (k = 0; k < jcount(values); k++)
                {
                    from[k] = jkey(values, k);
                    if ((to[k] = literal(jkid(values, k))) == NULL)
                        return refuse("row %s: a lookup value is no string, number or boolean", r->key);
                }
                r->d.from = from, r->d.to = to, r->d.n = jcount(values);
                if (transforms_lookup_check(&r->d) != 0)
                    return refuse("row %s: a lookup whose values are not one to one", r->key);
            }
            else if (!strcmp(tr, "lookup"))
                return refuse("row %s: a lookup with no values", r->key);
        }
        else if (jget(row, "x-extension") != NULL)
            r->cls = C_EXTENSION;
        else if (jget(row, "x-dropped") != NULL)
            r->cls = C_DROPPED;
        else
            return refuse("row %s: no class", r->key);
    }
    OMXC_POST(t->format != NULL && t->n > 0 && t->rows[0].key != NULL);
    return 0;
}

static const row_t *find_row(const table_t *t, const char *key)
{
    size_t i;

    for (i = 0; i < t->n; i++)
        if (!strcmp(t->rows[i].key, key))
            return &t->rows[i];
    return NULL;
}

/* ---------------------------------------------------------------- what the dump says, per scope */

typedef struct
{
    int word;
    char *value; /* a JSON literal */
} assign_t;

typedef struct
{
    char scope[48];
    char kind; /* 'g' the descriptor, 'p' a CLAP param, 'i' 'o' CLAP audio in/out, 'n' 'N' note in/out, 'l' an LV2 port,
                * 'm' a CLAP meter */
    long index;
    assign_t *a;
    size_t n, cap;
    int latency; /* a record of this scope set latency.reports */
} entry_t;

typedef struct
{
    char *key;
    char **v;
    size_t n;
} bag_t;

/* a declared panel's role:<index> scope: the meaning its role plays (a JSON literal, NULL for none) and the param id
 * it names, the control whose meaning it is */
typedef struct
{
    char scope[48];
    char *meaning, *param_id;
} role_t;

typedef struct
{
    entry_t *e;
    size_t n;
    bag_t *bag;
    size_t nbag;
    role_t *roles;
    size_t nroles;
} scan_t;

static role_t *role_of(scan_t *s, const char *scope)
{
    size_t i;

    for (i = 0; i < s->nroles; i++)
        if (!strcmp(s->roles[i].scope, scope))
            return &s->roles[i];
    s->roles = realloc(s->roles, (s->nroles + 1) * sizeof(role_t));
    memset(&s->roles[s->nroles], 0, sizeof(role_t));
    snprintf(s->roles[s->nroles].scope, sizeof(s->roles[s->nroles].scope), "%s", scope);
    return &s->roles[s->nroles++];
}

static entry_t *entry(scan_t *s, const char *scope, char kind, long index)
{
    size_t i;

    for (i = 0; i < s->n; i++)
        if (!strcmp(s->e[i].scope, scope))
            return &s->e[i];
    s->e = realloc(s->e, (s->n + 1) * sizeof(entry_t));
    memset(&s->e[s->n], 0, sizeof(entry_t));
    snprintf(s->e[s->n].scope, sizeof(s->e[s->n].scope), "%s", scope);
    s->e[s->n].kind = kind;
    s->e[s->n].index = index;
    return &s->e[s->n++];
}

static void assign(entry_t *e, int word, const char *value)
{
    if (e->n == e->cap)
    {
        e->cap = e->cap ? e->cap * 2 : 8;
        e->a = realloc(e->a, e->cap * sizeof(assign_t));
    }
    e->a[e->n].word = word;
    e->a[e->n++].value = strdup(value);
}

/* the last value of a word, or NULL */
static const char *get(const entry_t *e, const char *word)
{
    int w = word_index(word);
    size_t i;

    for (i = e->n; i-- > 0;)
        if (e->a[i].word == w)
            return e->a[i].value;
    return NULL;
}

/* a travel's scale: an explicit pprops:logarithmic (log) wins over the stepped lv2:integer gives, whichever record the
 * dump lists first, so the result does not follow the scanner's node order (plugin-hostd#142, docs/formats.md) */
static const char *scale_of(const entry_t *e)
{
    int w = word_index("controls[].travel.scale");
    const char *last = NULL;
    size_t i;

    for (i = e->n; i-- > 0;)
        if (e->a[i].word == w)
        {
            if (!strcmp(e->a[i].value, "\"log\""))
                return e->a[i].value;
            if (last == NULL)
                last = e->a[i].value;
        }
    return last;
}

/* a control's kind: travel is what lv2:ControlPort makes any control port, and a more specific kind (toggle, choice,
 * trigger) another record of the same port gives wins over it, whichever record the dump lists first: omx-clap-scan
 * lists a port's records by field, so rdf:type lv2:ControlPort comes after lv2:portProperty lv2:toggled */
static const char *kind_of(const entry_t *e)
{
    int w = word_index("controls[].kind");
    const char *last = NULL;
    size_t i;

    for (i = e->n; i-- > 0;)
        if (e->a[i].word == w)
        {
            if (strcmp(e->a[i].value, "\"travel\""))
                return e->a[i].value;
            if (last == NULL)
                last = e->a[i].value;
        }
    return last;
}

static void carry(scan_t *s, const char *scope, const char *field, const char *value)
{
    char key[256];
    size_t i;
    bag_t *b = NULL;

    if (!strcmp(scope, scope_word(SCAN_SCOPE_PLUGIN)))
        snprintf(key, sizeof(key), "%s", field);
    else
        snprintf(key, sizeof(key), "%s/%s", scope, field);
    for (i = 0; i < s->nbag && b == NULL; i++)
        if (!strcmp(s->bag[i].key, key))
            b = &s->bag[i];
    if (b == NULL)
    {
        s->bag = realloc(s->bag, (s->nbag + 1) * sizeof(bag_t));
        b = &s->bag[s->nbag++];
        memset(b, 0, sizeof(*b));
        b->key = strdup(key);
    }
    b->v = realloc(b->v, (b->n + 1) * sizeof(char *));
    b->v[b->n++] = strdup(value);
}

/* a literal checked against its word's type, a number made a string where the word is one; NULL when it does not fit */
static char *typed(int word, const char *v)
{
    sb_t b = { 0 };
    int str = v[0] == '"', num = !str && v[0] != 't' && v[0] != 'f' && v[0] != '[';

    switch (WORDS[word].type)
    {
    case W_STR:
    case W_LIST:
        if (num)
        {
            sb_str(&b, v);
            return b.s;
        }
        return str ? strdup(v) : NULL;
    case W_NUM: return num ? strdup(v) : NULL;
    case W_BOOL: return !strcmp(v, "true") || !strcmp(v, "false") ? strdup(v) : NULL;
    case W_HANDLE: return str || num ? strdup(v) : NULL;
    case W_POINTS:
    case W_GROUP: return v[0] == '[' ? strdup(v) : NULL;
    }
    return NULL;
}

static int apply(scan_t *s, entry_t *e, const row_t *r, const char *field, const char *value)
{
    char out[4096], *v;
    int rc = r->t->inbound(&r->d, value, out, sizeof(out));
    entry_t *to = e;

    if (rc == TRANSFORMS_REFUSED)
        return refuse("%s %s %s: %s refuses the value", e->scope, field, value, r->t->name);
    if (rc == TRANSFORMS_NONE)
    {
        carry(s, e->scope, field, value);
        return 0;
    }
    if ((v = typed(r->word, out)) == NULL)
        return refuse("%s %s %s: %s gives %s, which %s does not take", e->scope, field, value, r->t->name, out,
                      WORDS[r->word].word);
    if (strncmp(WORDS[r->word].word, "controls[]", 10) && strncmp(WORDS[r->word].word, "ports[]", 7)
        && strncmp(WORDS[r->word].word, "meters[]", 8))
    {
        to = &s->e[0];
        if (!strcmp(WORDS[r->word].word, "latency.reports"))
            e->latency = 1;
    }
    else if (e->kind == 'g')
    {
        /* a field whose row is a control's or a port's word, said of the plugin: lv2:symbol on the plugin is lv2core's
         * own (mda Piano's `lv2:symbol "Piano"`), and no control or port is meant. Carried as the plugin's extension */
        free(v);
        carry(s, e->scope, field, value);
        return 0;
    }
    if (!strcmp(r->key, "pg:subGroupOf"))
    {
        /* one level above the group read so far: the path is read outermost first */
        const char *below = get(e, "controls[].group");
        sb_t b = { 0 };

        if (below == NULL || below[0] != '[' || v[0] != '[')
            return refuse("%s %s %s: a pg:subGroupOf with no pg:group before it", e->scope, field, value);
        sb_printf(&b, "[%.*s, %s", (int)strlen(v) - 2, v + 1, below + 1);
        free(v);
        v = b.s;
    }
    assign(to, r->word, v);
    free(v);
    return 0;
}

/* one record: its value's row when that row is a word or a drop, else its field's row (docs/formats.md) */
static int record(scan_t *s, const table_t *t, entry_t *e, const char *field, const char *value)
{
    const row_t *vr = find_row(t, value), *fr;

    if (vr != NULL && vr->cls == C_WORD)
        return apply(s, e, vr, field, value);
    if (vr != NULL && vr->cls == C_DROPPED)
        return 0;
    if ((fr = find_row(t, field)) == NULL)
        return refuse("%s %s: the field has no row in the %s table", e->scope, field, t->format);
    if (fr->cls == C_WORD)
        return apply(s, e, fr, field, value);
    if (fr->cls == C_EXTENSION)
        carry(s, e->scope, field, value);
    return 0;
}

static int parse_scope(const char *format, const char *scope, char *kind, long *index)
{
    /* what the parser makes of each scope: the entry's kind and the format it is read in. The word is the domain's. */
    static const struct
    {
        enum scan_scope scope;
        char kind;
        const char *format;
    } SCOPES[] = { { SCAN_SCOPE_PARAM, 'p', "clap" },    { SCAN_SCOPE_AUDIO_IN, 'i', "clap" }, { SCAN_SCOPE_AUDIO_OUT, 'o', "clap" },
                   { SCAN_SCOPE_NOTE_IN, 'n', "clap" },  { SCAN_SCOPE_NOTE_OUT, 'N', "clap" }, { SCAN_SCOPE_PORT, 'l', "lv2" },
                   { SCAN_SCOPE_METER, 'm', "clap" },
                   { SCAN_SCOPE_SECTION, 'd', "clap" },  { SCAN_SCOPE_CONTROL, 'd', "clap" },  { SCAN_SCOPE_ROLE, 'd', "clap" },
                   { SCAN_SCOPE_DISPLAY, 'd', "clap" },  { SCAN_SCOPE_PLACEMENT_DEFAULT, 'd', "clap" } };
    const char *colon = strchr(scope, ':');
    size_t i;
    char *end;

    if (g_scopes == NULL)
        return -1;
    if (!strcmp(scope, scope_word(SCAN_SCOPE_PLUGIN)))
    {
        *kind = 'g', *index = -1;
        return 0;
    }
    if (!strcmp(scope, scope_word(SCAN_SCOPE_PANEL)) && !strcmp(format, "clap"))
    {
        *kind = 'd', *index = -1;
        return 0;
    }
    if (colon == NULL)
        return -1;
    for (i = 0; i < sizeof(SCOPES) / sizeof(SCOPES[0]); i++)
        if (strlen(scope_word(SCOPES[i].scope)) == (size_t)(colon - scope)
            && !strncmp(scope, scope_word(SCOPES[i].scope), (size_t)(colon - scope))
            && !strcmp(SCOPES[i].format, format))
        {
            *index = strtol(colon + 1, &end, 10);
            if (end == colon + 1 || *end || *index < 0)
                return -1;
            *kind = SCOPES[i].kind;
            return 0;
        }
    return -1;
}

/* each role that plays a meaning gives it to the CLAP parameter whose id its param_id names: a role naming no
 * parameter, and two roles giving one parameter two meanings, are refused */
static int resolve_roles(scan_t *s)
{
    size_t i, j;

    for (i = 0; i < s->nroles; i++)
    {
        const role_t *ro = &s->roles[i];
        entry_t *to = NULL;
        const char *had;
        char *end;
        double want;

        if (ro->meaning == NULL)
            continue;
        if (ro->param_id == NULL)
            return refuse("%s names no param_id", ro->scope);
        want = strtod(ro->param_id, &end);
        for (j = 0; j < s->n && to == NULL; j++)
        {
            const char *id = s->e[j].kind == 'p' ? get(&s->e[j], "controls[].id") : NULL;

            if (id && *end == '\0' && id[0] != '"' && strtod(id, NULL) == want)
                to = &s->e[j];
        }
        if (to == NULL)
            return refuse("%s names param id %s, which no parameter has", ro->scope, ro->param_id);
        if ((had = get(to, "controls[].meaning")) != NULL && strcmp(had, ro->meaning))
            return refuse("%s gives %s the meaning %s, and another role gave it %s", ro->scope, to->scope, ro->meaning,
                          had);
        assign(to, word_index("controls[].meaning"), ro->meaning);
    }
    return 0;
}

static int read_dump(const table_t *t, const char *text, scan_t *s)
{
    char *copy = strdup(text), *line, *save = NULL;
    int n = 0;

    entry(s, "descriptor", 'g', -1);
    for (line = strtok_r(copy, "\n", &save); line; line = strtok_r(NULL, "\n", &save))
    {
        char *scope = line, *field, *value, kind;
        long index;
        size_t len = strlen(line);

        if (len && line[len - 1] == '\r')
            line[len - 1] = '\0';
        if (n++ == 0)
        {
            if (strcmp(line, DUMP_VERSION_LINE))
                return refuse("the dump does not start with '%s'", DUMP_VERSION_LINE);
            continue;
        }
        if (*line == '\0')
            continue;
        if ((field = strchr(scope, '\t')) == NULL || (value = strchr(field + 1, '\t')) == NULL)
            return refuse("dump line %d is not <scope> TAB <field> TAB <value>", n);
        *field++ = '\0';
        *value++ = '\0';
        if (parse_scope(t->format, scope, &kind, &index) != 0)
            return refuse("dump line %d: %s is no %s scope", n, scope, t->format);
        /* the panel description: a scope of no entry, each field's row a drop (docs/formats.md#what-a-table-drops),
         * but for a role's: a word through role-to-meaning, the meaning of the control its param_id names */
        if (kind == 'd')
        {
            const row_t *r = find_row(t, field);
            int role_scope = !strncmp(scope, scope_word(SCAN_SCOPE_ROLE), strlen(scope_word(SCAN_SCOPE_ROLE)))
                             && scope[strlen(scope_word(SCAN_SCOPE_ROLE))] == ':';

            if (r == NULL)
                return refuse("%s %s: the field has no row in the %s table", scope, field, t->format);
            if (role_scope && r->cls == C_WORD && !strcmp(r->t->name, "role-to-meaning"))
            {
                char out[256];
                role_t *ro = role_of(s, scope);
                int rc = r->t->inbound(&r->d, value, out, sizeof(out));

                if (rc == TRANSFORMS_REFUSED)
                    return refuse("%s %s %s: role-to-meaning refuses the value", scope, field, value);
                free(ro->meaning);
                ro->meaning = rc == TRANSFORMS_OK ? strdup(out) : NULL;
            }
            else if (r->cls != C_DROPPED)
                return refuse("%s %s: a field of the panel description is dropped, never a word or the bag, but for a "
                              "role through role-to-meaning", scope, field);
            if (role_scope && !strcmp(field, "omx_clap_panel_role.param_id"))
            {
                role_t *ro = role_of(s, scope);

                free(ro->param_id);
                ro->param_id = strdup(value);
            }
            continue;
        }
        if (record(s, t, kind == 'g' ? entry(s, scope_word(SCAN_SCOPE_PLUGIN), 'g', -1) : entry(s, scope, kind, index), field, value))
            return -1;
    }
    if (n == 0)
        return refuse("the dump is empty");
    return resolve_roles(s);
}

/* ---------------------------------------------------------------- the descriptor */

static int lit_true(const char *v)
{
    return v && !strcmp(v, "true");
}

static void put_list(sb_t *b, const entry_t *e, const char *word)
{
    int w = word_index(word), k = 0;
    size_t i, j;

    SBL(b, "[");
    for (i = 0; i < e->n; i++)
    {
        int seen = 0;

        if (e->a[i].word != w)
            continue;
        for (j = 0; j < i; j++)
            seen |= e->a[j].word == w && !strcmp(e->a[j].value, e->a[i].value);
        if (seen)
            continue;
        sb_printf(b, "%s%s", k++ ? ", " : "", e->a[i].value);
    }
    SBL(b, "]");
}

static int has_list(const entry_t *e, const char *word)
{
    return get(e, word) != NULL;
}

static int list_has(const entry_t *e, const char *word, const char *lit)
{
    int w = word_index(word);
    size_t i;

    for (i = 0; i < e->n; i++)
        if (e->a[i].word == w && !strcmp(e->a[i].value, lit))
            return 1;
    return 0;
}

/* a link, <path>#<symbol>: the path of a string literal with each character a link cannot hold made _ and no empty
 * segment, and the symbol */
static void put_link(sb_t *b, const char *path_lit, const char *symbol)
{
    cJSON *v = jparse(path_lit);
    const char *p = v && cJSON_IsString(v) ? v->valuestring : "";
    int seg = 0, any = 0;

    SBL(b, "\"");
    for (; *p; p++)
    {
        if (*p == '/')
        {
            seg = 0;
            continue;
        }
        if (!seg && any)
            SBL(b, "/");
        seg = any = 1;
        sb_put(b, isalnum((unsigned char)*p) || strchr("_+.-", *p) ? p : "_", 1);
    }
    if (!any)
        SBL(b, "plugin");
    sb_printf(b, "#%s\"", symbol);
}

typedef struct
{
    double v;
    char *label;
} point_t;

static int by_value(const void *a, const void *b)
{
    double x = ((const point_t *)a)->v, y = ((const point_t *)b)->v;

    return x < y ? -1 : x > y;
}

static int by_index(const void *a, const void *b)
{
    long x = (*(entry_t *const *)a)->index, y = (*(entry_t *const *)b)->index;

    return x < y ? -1 : x > y;
}

/* a travel that states no minimum or no maximum (LV2 makes both optional; eq10q's gate states neither on its out_vu_ctl
 * meter), which no descriptor control can hold: "minimum" or "maximum" for the one it lacks, NULL for any other control */
static const char *travel_lacks(const entry_t *e)
{
    const char *kind = kind_of(e);

    if (kind == NULL || strcmp(kind, "\"travel\""))
        return NULL;
    if (get(e, "controls[].travel.min") == NULL)
        return "minimum";
    return get(e, "controls[].travel.max") == NULL ? "maximum" : NULL;
}

static int put_control(sb_t *b, const entry_t *e, const char *format, const char *from, int first)
{
    const char *id = get(e, "controls[].id"), *name = get(e, "controls[].name"), *kind = kind_of(e);
    const char *def = get(e, "controls[].travel.default"), *min = get(e, "controls[].travel.min");
    const char *max = get(e, "controls[].travel.max"), *v;
    int w = word_index("controls[].labels");
    point_t pts[256];
    size_t np = 0, i;

    if (id == NULL)
        return refuse("%s states no id", e->scope);
    for (i = 0; i < e->n && np < 256; i++)
        if (e->a[i].word == w)
        {
            cJSON *p = jparse(e->a[i].value);

            if (p && cJSON_IsArray(p) && jcount(p) == 2 && cJSON_IsNumber(jkid(p, 0)) && cJSON_IsString(jkid(p, 1)))
                pts[np].v = jkid(p, 0)->valuedouble, pts[np++].label = jkid(p, 1)->valuestring;
        }
    if (np)
        kind = "\"choice\"";
    if (kind == NULL)
        kind = "\"travel\"";
    /* a scanned parameter's kind by omx-contract's one rule (its docs/descriptors.md, "A scanned CLAP parameter's
     * kind", held by share/omx-contract/clap-kind-vectors.json: tests/describe_clap_kind_vectors_test.py): the table's
     * words give an enumeration (a choice) and the toggle or trigger a format states; else a parameter whose merged scale
     * is stepped (the contract entry's word, else the stepped flag's), from 0 to 1, with a step of 1 (the contract's when
     * it states one; stepped means whole positions, so 1 is implied) is a toggle; else a travel. Through the table alone
     * CLAP_PARAM_IS_STEPPED made it a stepped travel, and a plugin's switch was refused as drawn over a travel */
    if (!strcmp(kind, "\"travel\"") && min && max && (v = scale_of(e)) != NULL && !strcmp(v, "\"stepped\"")
        && strtod(min, NULL) == 0 && strtod(max, NULL) == 1
        && ((v = get(e, "controls[].travel.step")) == NULL || strtod(v, NULL) == 1))
        kind = "\"toggle\"";
    sb_printf(b, "%s\n    {\"id\": %s, \"name\": ", first ? "" : ",", id);
    if (name)
        sb_printf(b, "%s", name);
    else if (id[0] == '"')
        sb_printf(b, "%s", id);
    else
        sb_printf(b, "\"%s\"", id);
    if ((v = get(e, "controls[].symbol")) != NULL)
        sb_printf(b, ", \"symbol\": %s", v);
    sb_printf(b, ", \"kind\": %s", kind);
    if (!strcmp(kind, "\"choice\""))
    {
        char ids[256][64];
        double dv = def ? strtod(def, NULL) : pts[0].v;
        size_t j, d = 0;

        if (np == 0)
            return refuse("%s is a choice with no points", e->scope);
        qsort(pts, np, sizeof(point_t), by_value);
        for (i = 0; i < np; i++)
        {
            size_t o = 0;
            const char *p;
            int dup = 0;

            for (p = pts[i].label; *p && o < sizeof(ids[0]) - 1; p++)
                if (isalnum((unsigned char)*p))
                    ids[i][o++] = *p;
            ids[i][o] = '\0';
            for (j = 0; j < i; j++)
                dup |= !strcmp(ids[i], ids[j]);
            if (o == 0 || dup)
                snprintf(ids[i], sizeof(ids[i]), "v%zu", i);
            if (pts[i].v == dv)
                d = i;
        }
        SBL(b, ", \"ids\": [");
        for (i = 0; i < np; i++)
            sb_printf(b, "%s\"%s\"", i ? ", " : "", ids[i]);
        SBL(b, "], \"labels\": [");
        for (i = 0; i < np; i++)
        {
            if (i)
                SBL(b, ", ");
            sb_str(b, pts[i].label);
        }
        SBL(b, "], \"values\": [");
        for (i = 0; i < np; i++)
            sb_printf(b, "%s%.17g", i ? ", " : "", pts[i].v);
        sb_printf(b, "], \"default\": \"%s\"", ids[d]);
    }
    else if (!strcmp(kind, "\"toggle\""))
        /* the nearer of its two positions: on from 0.5 up (the rule's toggle-default-at-half vector) */
        sb_printf(b, ", \"default\": %s", def && strtod(def, NULL) >= 0.5 ? "true" : "false");
    else if (!strcmp(kind, "\"travel\""))
    {
        const char *unit = get(e, "controls[].travel.unit"), *scale = scale_of(e);

        /* a travel with no minimum or no maximum never reaches here: write_descriptor leaves it out (travel_lacks) */
        sb_printf(b, ", \"travel\": {\"min\": %s, \"max\": %s, \"unit\": %s", min, max, unit ? unit : "\"unknown\"");
        if (def)
            sb_printf(b, ", \"default\": %s", def);
        /* a step of 0 is a continuous travel: no step */
        if ((v = get(e, "controls[].travel.step")) != NULL && strtod(v, NULL) != 0)
            sb_printf(b, ", \"step\": %s", v);
        sb_printf(b, ", \"scale\": %s}",scale ? scale : !strcmp(format, "lv2") ? "\"linear\"" : "\"unknown\"");
    }
    if ((v = get(e, "controls[].group")) != NULL)
        sb_printf(b, ", \"group\": %s", v);
    v = get(e, "controls[].meaning");
    sb_printf(b, ", \"meaning\": %s", v ? v : "\"unknown\"");
    if (lit_true(get(e, "controls[].hidden")))
        sb_printf(b, ", \"hidden\": true");
    v = get(e, "ports[].direction");
    if (lit_true(get(e, "controls[].readonly")) || (v && !strcmp(v, DESCRIBE_LIT(DESCRIBE_PORT_DIRECTION_OUT))))
        sb_printf(b, ", \"readonly\": true");
    if (lit_true(get(e, "controls[].automatable")))
        sb_printf(b, ", \"automatable\": true");
    if (!strcmp(format, "lv2"))
    {
        cJSON *sym = jparse(id);

        SBL(b, ", \"source\": {\"from\": ");
        put_link(b, from, sym && cJSON_IsString(sym) ? sym->valuestring : "port");
        SBL(b, "}");
    }
    SBL(b, "}");
    return 0;
}

/* a port: an entry, or for LV2 a run of channels n entries long */
static int put_port(sb_t *b, entry_t *const *run, size_t n, int first)
{
    const entry_t *e = run[0];
    const char *id = get(e, "ports[].id"), *name = get(e, "ports[].name"), *kind = get(e, "ports[].kind");
    const char *dir = get(e, "ports[].direction"), *role = get(e, "ports[].role"), *layout = get(e, "ports[].layout");
    const char *group = get(e, "controls[].group"), *channels = get(e, "ports[].channels");
    char num[24];

    if (e->kind == 'l')
    {
        id = get(e, "controls[].id");
        name = group ? NULL : get(e, "controls[].name");
    }
    else
    {
        kind = e->kind == 'i' || e->kind == 'o' ? DESCRIBE_LIT(DESCRIBE_PORT_KIND_AUDIO) : DESCRIBE_LIT(DESCRIBE_PORT_KIND_NOTE);
        dir = e->kind == 'i' || e->kind == 'n' ? DESCRIBE_LIT(DESCRIBE_PORT_DIRECTION_IN) : DESCRIBE_LIT(DESCRIBE_PORT_DIRECTION_OUT);
    }
    if (id == NULL || dir == NULL)
        return refuse("%s states no %s", e->scope, id ? "direction" : "id");
    sb_printf(b, "%s\n    {\"id\": %s, \"name\": ", first ? "" : ",", id);
    if (name)
        sb_printf(b, "%s", name);
    else if (group)
    {
        cJSON *g = jparse(group);

        sb_str(b, g && cJSON_IsArray(g) && jcount(g) ? jkid(g, jcount(g) - 1)->valuestring : "port");
    }
    else
        sb_printf(b, "%s", id[0] == '"' ? id : "\"port\"");
    sb_printf(b, ", \"kind\": %s, \"direction\": %s", kind, dir);
    if (!strcmp(kind, DESCRIBE_LIT(DESCRIBE_PORT_KIND_AUDIO)))
    {
        if (e->kind == 'l')
        {
            snprintf(num, sizeof(num), "%zu", n);
            channels = num;
            layout = n == 1 ? "\"mono\"" : n == 2 ? "\"stereo\"" : NULL;
        }
        sb_printf(b, ", \"role\": %s", role ? role : e->kind == 'l' ? DESCRIBE_LIT(DESCRIBE_PORT_ROLE_MAIN) : DESCRIBE_LIT(DESCRIBE_PORT_ROLE_AUX));
        if (channels)
            sb_printf(b, ", \"channels\": %s", channels);
        if (layout)
            sb_printf(b, ", \"layout\": %s", layout);
    }
    if (!strcmp(kind, DESCRIBE_LIT(DESCRIBE_PORT_KIND_NOTE)) && has_list(e, "ports[].dialects"))
    {
        SBL(b, ", \"dialects\": ");
        put_list(b, e, "ports[].dialects");
    }
    SBL(b, "}");
    return 0;
}

static int same_run(const entry_t *a, const entry_t *b)
{
    const char *keys[] = { "ports[].kind", "ports[].direction", "ports[].role", "controls[].group" };
    size_t i;

    for (i = 0; i < sizeof(keys) / sizeof(keys[0]); i++)
    {
        const char *x = get(a, keys[i]), *y = get(b, keys[i]);

        if ((x == NULL) != (y == NULL) || (x && strcmp(x, y)))
            return 0;
    }
    return 1;
}

/* ---------------------------------------------------------------- meters */

/* a meter's kind as the descriptor words it, or NULL for a kind it has no word for (CLAP_METER_KIND_OTHER) */
static const char *meter_kind(const entry_t *e)
{
    return get(e, "meters[].kind");
}

/* the k-th output symbol of a meter, unquoted: its symbol, or <symbol>_<k> for a meter of more than one channel */
static void meter_output(const entry_t *e, long k, char *out, size_t size)
{
    const char *sym = get(e, "meters[].symbol"), *ch = get(e, "meters[].channels");
    int n = (int)strlen(sym) - 2;

    if (ch && strtol(ch, NULL, 10) > 1)
        snprintf(out, size, "%.*s_%ld", n, sym + 1, k);
    else
        snprintf(out, size, "%.*s", n, sym + 1);
}

static long meter_channels(const entry_t *e)
{
    const char *ch = get(e, "meters[].channels");

    return ch ? strtol(ch, NULL, 10) : 0;
}

/* omx-clap-core's rule (doc/reference.md): no two meters derive one output symbol, and no meter's answers to a
 * parameter's symbol; such a plugin is refused, naming the symbol and both */
static int check_meters(entry_t *const *meters, size_t nm, entry_t *const *controls, size_t nc)
{
    size_t i, j, c;
    long k, l;
    char a[96], o[96];

    for (i = 0; i < nm; i++)
        for (k = 0; k < meter_channels(meters[i]); k++)
        {
            meter_output(meters[i], k, a, sizeof(a));
            for (c = 0; c < nc; c++)
            {
                const char *sym = get(controls[c], "controls[].symbol");

                if (sym && (int)strlen(sym) - 2 == (int)strlen(a) && !strncmp(sym + 1, a, strlen(a)))
                    return refuse("%s: the output symbol %s answers to %s's symbol too", meters[i]->scope, a,
                                  controls[c]->scope);
            }
            for (j = 0; j < i; j++)
                for (l = 0; l < meter_channels(meters[j]); l++)
                {
                    meter_output(meters[j], l, o, sizeof(o));
                    if (!strcmp(a, o))
                        return refuse("%s: the output symbol %s is %s's too", meters[i]->scope, a, meters[j]->scope);
                }
        }
    return 0;
}

/* one meter row, the shape of meters[] (omx-contract docs/descriptors.md): a gain reduction in dB, a level in dBFS
 * (clap.meters/1's kinds); clap.meters/1 states no scale, so the scale is unknown as an unstated CLAP scale is. The
 * descriptor's meters[] and the panel file's meters are both written here, so a reader reads one shape. id, min and
 * max are JSON numbers, sym and kind JSON strings, each as its literal */
static void meter_row(sb_t *b, const char *id, const char *sym, const char *kind, long channels, const char *min,
                      const char *max)
{
    sb_printf(b, "{\"id\": %s, \"symbol\": %s, \"kind\": %s, \"channels\": %ld, \"unit\": \"%s\", \"min\": %s, "
                 "\"max\": %s, \"scale\": \"unknown\"}",
              id, sym, kind, channels, !strcmp(kind, "\"gain-reduction\"") ? "dB" : "dBFS", min, max);
}

/* one item of meters[] */
static int put_meter(sb_t *b, const entry_t *e, int first)
{
    const char *id = get(e, "meters[].id"), *sym = get(e, "meters[].symbol"), *kind = meter_kind(e);
    const char *min = get(e, "meters[].min"), *max = get(e, "meters[].max");

    if (id == NULL || sym == NULL)
        return refuse("%s states no %s", e->scope, id ? "name" : "id");
    if (meter_channels(e) < 1)
        return refuse("%s states no channel", e->scope);
    if (min == NULL || max == NULL)
        return refuse("%s states no display %s", e->scope, min ? "maximum" : "minimum");
    sb_printf(b, "%s\n    ", first ? "" : ",");
    meter_row(b, id, sym, kind, meter_channels(e), min, max);
    return 0;
}

/* an LV2 plugin whose bundle's manifest.ttl describes it whole names no other data file (rdfs:seeAlso), as DrumGizmo's
 * does: its data file is that manifest, in the bundle its binary is in (the dump's lv2:binary, <bundle directory>/<file>).
 * The literal written into `buf`, or NULL when the binary names no file of a bundle */
static const char *manifest_of(const scan_t *s, char *buf, size_t size)
{
    const char *binary = NULL, *slash;
    sb_t lit = { 0 };
    size_t i;

    for (i = 0; i < s->nbag; i++)
        if (!strcmp(s->bag[i].key, "lv2:binary") && s->bag[i].n == 1)
            binary = s->bag[i].v[0];
    if (binary == NULL || strstr(binary, "://") || binary[0] == '/' || (slash = strchr(binary, '/')) == NULL
        || strchr(slash + 1, '/') || slash == binary)
        return NULL;
    sb_printf(&lit, "%.*s/manifest.ttl", (int)(slash - binary), binary);
    buf[0] = '\0';
    if (lit.s)
    {
        sb_t q = { 0 };

        sb_str(&q, lit.s);
        if (q.s && strlen(q.s) < size)
            snprintf(buf, size, "%s", q.s);
        free(q.s);
    }
    free(lit.s);
    return buf[0] ? buf : NULL;
}

/** writes the descriptor of the scan's records
 * PRE: s holds the global record at least; target is the address of a plugin of t's format.
 * POST: 0 with a text in b, or -1 with the reason in g_why. */
static int write_descriptor(const table_t *t, scan_t *s, const char *target, sb_t *b)
{
    entry_t *g = &s->e[0], *plugin = NULL, **controls = calloc(s->n, sizeof(entry_t *)), **ports = calloc(s->n, sizeof(entry_t *));
    entry_t **meters = calloc(s->n, sizeof(entry_t *));
    size_t i, nc = 0, np = 0, nm = 0;
    const char *v, *from, *uri = !strcmp(t->format, "lv2") ? target + 4 : NULL;
    char manifest[PATH_MAX + 32];
    int first;

    OMXC_PRE(t != NULL && s != NULL && s->n > 0 && target != NULL && b != NULL);
    for (i = 1; i < s->n; i++)
    {
        entry_t *e = &s->e[i];

        if (e->kind == 'g')
            plugin = e;
        else if (e->kind == 'p')
            controls[nc++] = e;
        else if (e->kind == 'm')
        {
            /* a meter of a kind the descriptor has no word for is no item: its kind record is in the bag */
            if (meter_kind(e) != NULL)
                meters[nm++] = e;
        }
        else if (e->kind != 'l')
            ports[np++] = e;
        else if (get(e, "controls[].kind") && !e->latency)
            controls[nc++] = e;
        else if (get(e, "ports[].kind") && !get(e, "controls[].kind"))
            ports[np++] = e;
    }
    (void)plugin;
    qsort(controls, nc, sizeof(entry_t *), by_index);
    if ((from = get(g, "source.from")) == NULL && uri)
        from = manifest_of(s, manifest, sizeof(manifest));
    if (from == NULL)
        return refuse("the dump states no %s", uri ? "data file (rdfs:seeAlso)" : "file (clap_entry)");
    if (uri == NULL && (v = get(g, "plugin.id")) == NULL)
        return refuse("the dump states no plugin id (clap_plugin_descriptor.id)");
    sb_printf(b, "{\n  \"$schema\": \"%s\",\n  \"origin\": \"scanned\",\n", SCHEMA_URL);
    if (g_scanner)
        sb_printf(b, "  \"scan\": %s,\n", g_scanner);
    SBL(b, "  \"plugin\": {\"id\": ");
    if (uri)
        sb_str(b, uri);
    else
        sb_printf(b, "%s", get(g, "plugin.id"));
    sb_printf(b, ", \"format\": \"%s\"", t->format);
    if (uri)
    {
        SBL(b, ", \"uri\": ");
        sb_str(b, uri);
    }
    if ((v = get(g, "plugin.name")) == NULL)
        return refuse("the dump states no plugin name");
    sb_printf(b, ", \"name\": %s", v);
    if ((v = get(g, "plugin.vendor")) != NULL)
        sb_printf(b, ", \"vendor\": %s", v);
    if ((v = get(g, "plugin.version")) != NULL)
        sb_printf(b, ", \"version\": %s", v);
    if ((v = get(g, "plugin.doc")) != NULL)
        sb_printf(b, ", \"doc\": %s", v);
    if (!has_list(g, "plugin.features"))
        assign(g, word_index("plugin.features"), "\"audio-effect\"");
    SBL(b, ", \"features\": ");
    put_list(b, g, "plugin.features");
    SBL(b, "},\n  \"controls\": [");
    /* one control the descriptor cannot hold is left out of it, named on stderr, and the plugin keeps its descriptor
     * (validate per entry): the instance still runs it at the value the plugin gives it */
    for (i = 0, first = 1; i < nc; i++)
    {
        const char *lacks = travel_lacks(controls[i]);

        if (lacks)
        {
            const char *sym = get(controls[i], "controls[].id");

            fprintf(stderr, "describe: %s: %s (%s) is a travel that states no %s: left out of the controls\n", target,
                    controls[i]->scope, sym ? sym : "no id", lacks);
            continue;
        }
        if (put_control(b, controls[i], t->format, from, first))
            return -1;
        first = 0;
    }
    sb_printf(b, "%s,\n  \"ports\": [", first ? "]" : "\n  ]");
    if (!strcmp(t->format, "lv2"))
    {
        qsort(ports, np, sizeof(entry_t *), by_index);
        for (i = 0, first = 1; i < np; first = 0)
        {
            size_t n = 1;
            const char *kind = get(ports[i], "ports[].kind");

            while (kind && !strcmp(kind, DESCRIBE_LIT(DESCRIBE_PORT_KIND_AUDIO)) && i + n < np && ports[i + n]->index == ports[i + n - 1]->index + 1
                   && same_run(ports[i], ports[i + n]))
                n++;
            if (put_port(b, &ports[i], n, first))
                return -1;
            i += n;
        }
    }
    else
    {
        static const char ORDER[] = "ionN";
        const char *o;

        for (o = ORDER, first = 1; *o; o++)
        {
            entry_t *run[1];

            qsort(ports, np, sizeof(entry_t *), by_index);
            for (i = 0; i < np; i++)
                if (ports[i]->kind == *o)
                {
                    run[0] = ports[i];
                    if (put_port(b, run, 1, first))
                        return -1;
                    first = 0;
                }
        }
    }
    sb_printf(b, "%s", np ? "\n  ]" : "]");
    if (nm)
    {
        qsort(meters, nm, sizeof(entry_t *), by_index);
        SBL(b, ",\n  \"meters\": [");
        for (i = 0; i < nm; i++)
            if (put_meter(b, meters[i], i == 0))
                return -1;
        if (check_meters(meters, nm, controls, nc))
            return -1;
        SBL(b, "\n  ]");
    }
    if (list_has(g, "plugin.features", DESCRIBE_LIT(DESCRIBE_KEY_INSTRUMENT)))
    {
        v = get(g, "instrument.voices");
        SBL(b, ",\n  " DESCRIBE_LIT(DESCRIBE_KEY_INSTRUMENT) ": {");
        if (v)
            sb_printf(b, "\"voices\": %s, ", v);
        sb_printf(b, "\"polyphonic\": %s}", v && strtod(v, NULL) > 1 ? "true" : "false");
    }
    if (get(g, "needs.transport") || get(g, "needs.tempo") || get(g, "needs.extensions.required")
        || get(g, "needs.extensions.optional"))
    {
        const char *sep = "";

        SBL(b, ",\n  \"needs\": {");
        if (lit_true(get(g, "needs.transport")))
            sb_printf(b, "%s\"transport\": true", sep), sep = ", ";
        if (lit_true(get(g, "needs.tempo")))
            sb_printf(b, "%s\"tempo\": true", sep), sep = ", ";
        if (get(g, "needs.extensions.required") || get(g, "needs.extensions.optional"))
        {
            const char *sep2 = "";

            sb_printf(b, "%s\"extensions\": {", sep);
            if (get(g, "needs.extensions.required"))
            {
                SBL(b, "\"required\": ");
                put_list(b, g, "needs.extensions.required");
                sep2 = ", ";
            }
            if (get(g, "needs.extensions.optional"))
            {
                sb_printf(b, "%s\"optional\": ", sep2);
                put_list(b, g, "needs.extensions.optional");
            }
            SBL(b, "}");
        }
        SBL(b, "}");
    }
    sb_printf(b, ",\n  \"latency\": {\"reports\": %s}", lit_true(get(g, "latency.reports")) ? "true" : "false");
    if (uri == NULL)
    {
        SBL(b, ",\n  \"source\": {\"from\": ");
        put_link(b, from, "clap_entry");
        SBL(b, "}");
    }
    if (s->nbag)
    {
        sb_printf(b, ",\n  \"extensions\": {\"%s\": {", t->format);
        for (i = 0; i < s->nbag; i++)
        {
            size_t k;

            sb_printf(b, "%s\n    ", i ? "," : "");
            sb_str(b, s->bag[i].key);
            SBL(b, ": ");
            if (s->bag[i].n == 1)
                sb_str(b, s->bag[i].v[0]);
            else
            {
                SBL(b, "[");
                for (k = 0; k < s->bag[i].n; k++)
                {
                    if (k)
                        SBL(b, ", ");
                    sb_str(b, s->bag[i].v[k]);
                }
                SBL(b, "]");
            }
        }
        SBL(b, "\n  }}");
    }
    SBL(b, "\n}\n");
    OMXC_POST(b->len > 0);
    return 0;
}

/* ---------------------------------------------------------------- the entry points */

const char *describe_format(const char *target)
{
    const char *rest, *id, *format = NULL;
    char path[PATH_MAX];

    OMXC_PRE(target != NULL);
    /* a CLAP target is an address with an id, read by the protocol's codec */
    if (phd_clap_address_parse(target, path, sizeof(path), &id) == 0 && id)
        format = "clap";
    else if ((rest = uri_after_prefix(target, LV2_PREFIX)) != NULL && *rest)
        format = "lv2";
    OMXC_POST(format == NULL || !strncmp(target, format, strlen(format)));
    return format;
}

const char *describe_id(const char *target)
{
    const char *format, *id = NULL;
    char path[PATH_MAX];

    OMXC_PRE(target != NULL);
    format = describe_format(target);
    if (format != NULL && strcmp(format, "clap"))
        id = uri_after_prefix(target, LV2_PREFIX);
    else if (format != NULL && phd_clap_address_parse(target, path, sizeof(path), &id) != 0)
        id = NULL;
    OMXC_POST((id == NULL) == (format == NULL));
    return id;
}

int describe_dump(const char *table_text, const char *dump_text, const char *target, const char *roles_dir, sb_t *out,
                  char *why, size_t why_size)
{
    table_t t = { 0 };
    scan_t s = { 0 };
    const char *format = describe_format(target);

    g_why = why, g_why_size = why_size;
    if (format == NULL)
        return refuse("%s is neither clap:<path>#<id> nor lv2:<uri>", target);
    if (load_roles(roles_dir, &t.roles))
        return -1;
    if (load_table(table_text, &t))
        return -1;
    if (strcmp(t.format, format))
        return refuse("%s is a %s plugin, and the table is %s's", target, format, t.format);
    if (read_dump(&t, dump_text, &s))
        return -1;
    return write_descriptor(&t, &s, target, out);
}

/* the plugin of the scan's files whose id is the target's: files[].plugins[], or NULL */
static const cJSON *scanned_plugin(const cJSON *scan, const char *id, size_t *file, size_t *plugin)
{
    const cJSON *files = jget(scan, "files"), *plugins;
    const char *pid;
    size_t f, p;

    for (f = 0; files && cJSON_IsArray(files) && f < jcount(files); f++)
        for (p = 0, plugins = jget(jkid(files, f), "plugins"); plugins && cJSON_IsArray(plugins) && p < jcount(plugins); p++)
            if ((pid = jstr(jkid(plugins, p), "id")) != NULL && !strcmp(pid, id))
            {
                *file = f, *plugin = p;
                return jkid(plugins, p);
            }
    return NULL;
}

/* a display's meter id, a whole number from 0 to UINT32_MAX (clap_id), or -1 for one that is none or no such number */
static long long meter_id_of(const cJSON *v)
{
    if (!cJSON_IsNumber(v) || v->valuedouble < 0 || v->valuedouble > 4294967295.0 || v->valuedouble != (double)(long long)v->valuedouble)
        return -1;
    return (long long)v->valuedouble;
}

/* whether a display of the panel names the meter id in its meterIds (a null id names none) */
static int meter_indexed(const cJSON *panel, long long id)
{
    const cJSON *displays = jget(panel, "displays");
    size_t i, k;

    for (i = 0; displays && cJSON_IsArray(displays) && i < jcount(displays); i++)
    {
        const cJSON *ids = jget(jkid(displays, i), "meterIds");

        for (k = 0; ids && cJSON_IsArray(ids) && k < jcount(ids); k++)
            if (meter_id_of(jkid(ids, k)) == id)
                return 1;
    }
    return 0;
}

/* one of the scan's meters (omx-clap-scan --json: {id, name, kind, flags, channels, min, max}) as a row of the
 * descriptor's meters[], read as describe reads the same fields of the dump (data/formats/clap.json): the id, min and
 * max as they are, the name through output-symbol, the kind by its word (gain-reduction or level; describe refuses any
 * other), the flags dropped */
static int panel_meter(sb_t *out, const cJSON *m, long long id, const char *plugin_id)
{
    const cJSON *kind = jget(m, "kind"), *ch = jget(m, "channels");
    const char *name = jstr(m, "name");
    char sym[256], ids[24], *min = literal(jget(m, "min")), *max = literal(jget(m, "max"));
    int rc = 0;

    snprintf(ids, sizeof(ids), "%lld", id);
    if (name == NULL || transforms_output_symbol(NULL, name, sym, sizeof(sym)) != TRANSFORMS_OK)
        rc = refuse("meter %s of %s: its name gives no output symbol", ids, plugin_id);
    else if (!cJSON_IsString(kind) || (strcmp(kind->valuestring, "gain-reduction") && strcmp(kind->valuestring, "level")))
        rc = refuse("meter %s of %s: a kind the descriptor has no word for", ids, plugin_id);
    else if (!cJSON_IsNumber(ch) || ch->valuedouble < 1 || ch->valuedouble != (double)(long)ch->valuedouble)
        rc = refuse("meter %s of %s states no channel", ids, plugin_id);
    else if (min == NULL || max == NULL || !cJSON_IsNumber(jget(m, "min")) || !cJSON_IsNumber(jget(m, "max")))
        rc = refuse("meter %s of %s states no display %s", ids, plugin_id, min && cJSON_IsNumber(jget(m, "min")) ? "maximum" : "minimum");
    else
    {
        char kw[32];

        snprintf(kw, sizeof(kw), "\"%s\"", kind->valuestring);
        meter_row(out, ids, sym, kw, (long)ch->valuedouble, min, max);
    }
    free(min);
    free(max);
    return rc;
}

/* ,"meters": [...] of the panel file (plugin-hostd-protocol's PHD_PANEL_FILE_KEYS): the plugin's clap.meters/1 meters
 * the panel's displays index, in the scan's order, each a row of the descriptor's meters[] shape with the same id and
 * values, so the file resolves its own displays and a reader reads one meter shape. A display naming a meter id no
 * meter of the scan carries is refused: the file never names a meter it does not hold. */
static int panel_meters(const cJSON *plugin, const cJSON *panel, const char *id, sb_t *out)
{
    const cJSON *meters = jget(plugin, "meters"), *displays = jget(panel, "displays");
    size_t i, k, n = meters && cJSON_IsArray(meters) ? jcount(meters) : 0, put = 0;

    for (i = 0; displays && cJSON_IsArray(displays) && i < jcount(displays); i++)
    {
        const cJSON *ids = jget(jkid(displays, i), "meterIds");

        for (k = 0; ids && cJSON_IsArray(ids) && k < jcount(ids); k++)
        {
            const cJSON *v = jkid(ids, k);
            long long want = meter_id_of(v);
            size_t m;

            if (cJSON_IsNull(v))
                continue;
            if (want < 0)
                return refuse("the panel of %s: display %zu names a meter id that is no clap_id", id, i);
            for (m = 0; m < n && meter_id_of(jget(jkid(meters, m), "id")) != want; m++)
                ;
            if (m == n)
                return refuse("the panel of %s: display %zu names meter %lld, which the scan's meters do not carry%s",
                              id, i, want, meters ? "" : " (the scan prints no meters)");
        }
    }
    SBL(out, ", \"meters\": [");
    for (i = 0; i < n; i++)
    {
        long long mid = meter_id_of(jget(jkid(meters, i), "id"));

        if (mid < 0 || !meter_indexed(panel, mid))
            continue;
        if (put++)
            SBL(out, ", ");
        if (panel_meter(out, jkid(meters, i), mid, id) != 0)
            return -1;
    }
    SBL(out, "]");
    return 0;
}

int describe_panel(const char *scan_json, const char *target, sb_t *out, char *why, size_t why_size)
{
    const char *format = describe_format(target), *id = describe_id(target), *error;
    const cJSON *plugin, *panel;
    cJSON *scan;
    size_t file = 0, nth = 0, len = 0;
    const char *raw;

    g_why = why, g_why_size = why_size;
    if (format == NULL)
        return refuse("%s is neither clap:<path>#<id> nor lv2:<uri>", target);
    SBL(out, "{\"plugin\": {\"format\": ");
    sb_str(out, format);
    SBL(out, ", \"id\": ");
    sb_str(out, id);
    SBL(out, "}, \"panel\": ");
    /* the panel description is a CLAP extension: an LV2 plugin serves none */
    if (!strcmp(format, "lv2"))
    {
        SBL(out, "null, \"meters\": []}\n");
        return 0;
    }
    if ((scan = jparse(scan_json)) == NULL || !cJSON_IsObject(scan))
    {
        cJSON_Delete(scan);
        return refuse("the scan's output is no JSON object");
    }
    if ((plugin = scanned_plugin(scan, id, &file, &nth)) == NULL)
    {
        cJSON_Delete(scan);
        return refuse("the scan lists no plugin %s", id);
    }
    if ((panel = jget(plugin, "panel")) == NULL)
    {
        error = jstr(plugin, "error");
        refuse("the scan states no panel for %s (%s)", id, error ? error : "a scanner before omx-clap-scan 0.20.0");
        cJSON_Delete(scan);
        return -1;
    }
    /* the panel's bytes as the scan wrote them */
    {
        const jstep_t path[] = { { "files", 0 }, { NULL, file }, { "plugins", 0 }, { NULL, nth }, { "panel", 0 } };

        if ((raw = jraw(scan_json, path, sizeof(path) / sizeof(path[0]), &len)) == NULL)
        {
            cJSON_Delete(scan);
            return refuse("the scan's panel of %s is not where it was read", id);
        }
    }
    sb_put(out, raw, len);
    if (panel_meters(plugin, panel, id, out) != 0)
    {
        cJSON_Delete(scan);
        return -1;
    }
    SBL(out, "}\n");
    cJSON_Delete(scan);
    return 0;
}

/* ---------------------------------------------------------------- the pages */

/* two controls' group arrays, read as docs/formats.md#the-descriptor-describe-writes writes them: both absent, or
 * both arrays of the same strings in the same order */
static int group_eq_json(const cJSON *a, const cJSON *b)
{
    size_t i, n;

    if (a == NULL || b == NULL)
        return a == b;
    if (!cJSON_IsArray(a) || !cJSON_IsArray(b) || (n = jcount(a)) != jcount(b))
        return 0;
    for (i = 0; i < n; i++)
    {
        const cJSON *x = jkid(a, i), *y = jkid(b, i);

        if (!cJSON_IsString(x) || !cJSON_IsString(y) || strcmp(x->valuestring, y->valuestring))
            return 0;
    }
    return 1;
}

typedef struct
{
    const cJSON *group;
    const cJSON **param;
    size_t n, cap;
} page_t;

int describe_pages(const char *table_text, const char *dump_text, const char *target, const char *roles_dir,
                   sb_t *out, char *why, size_t why_size)
{
    sb_t desc = { 0 };
    cJSON *doc;
    const cJSON *controls;
    page_t *page = NULL;
    size_t npage = 0, nc, i, k;
    int rc;

    g_why = why, g_why_size = why_size;
    if ((rc = describe_dump(table_text, dump_text, target, roles_dir, &desc, why, why_size)) != 0)
    {
        free(desc.s);
        return rc;
    }
    doc = jparse(desc.s);
    free(desc.s);
    if (doc == NULL || (controls = jget(doc, "controls")) == NULL || !cJSON_IsArray(controls))
    {
        cJSON_Delete(doc);
        return refuse("%s: the descriptor states no controls", target);
    }
    nc = jcount(controls);
    for (i = 0; i < nc; i++)
    {
        const cJSON *group = jget(jkid(controls, i), "group");
        size_t seen, taken;

        for (seen = 0, k = 0; k < i && !seen; k++)
            seen = group_eq_json(jget(jkid(controls, k), "group"), group);
        if (seen)
            continue;
        for (taken = 0, k = 0; k < nc; k++)
        {
            const cJSON *c = jkid(controls, k);

            if (!group_eq_json(jget(c, "group"), group))
                continue;
            if (taken % PAGE_SLOTS == 0)
            {
                page_t *grown = realloc(page, (npage + 1) * sizeof(*page));

                if (grown == NULL)
                {
                    free(page);
                    cJSON_Delete(doc);
                    return refuse("out of memory");
                }
                page = grown;
                memset(&page[npage], 0, sizeof(*page));
                page[npage].group = group;
                npage++;
            }
            {
                page_t *p = &page[npage - 1];

                if (p->n == p->cap)
                {
                    p->cap = p->cap ? p->cap * 2 : PAGE_SLOTS;
                    p->param = realloc(p->param, p->cap * sizeof(*p->param));
                }
                p->param[p->n++] = jget(c, "id");
            }
            taken++;
        }
    }
    SBL(out, "{\"pages\": [");
    for (i = 0; i < npage; i++)
    {
        sb_printf(out, "%s{\"group\": ", i ? ", " : "");
        if (page[i].group == NULL)
            SBL(out, "null");
        else
        {
            SBL(out, "[");
            for (k = 0; k < jcount(page[i].group); k++)
            {
                char *lit = literal(jkid(page[i].group, k));

                sb_printf(out, "%s%s", k ? ", " : "", lit ? lit : "null");
                free(lit);
            }
            SBL(out, "]");
        }
        SBL(out, ", \"params\": [");
        for (k = 0; k < page[i].n; k++)
        {
            char *lit = literal(page[i].param[k]);

            sb_printf(out, "%s%s", k ? ", " : "", lit ? lit : "null");
            free(lit);
        }
        SBL(out, "]}");
        free(page[i].param);
    }
    free(page);
    SBL(out, "]}\n");
    cJSON_Delete(doc);
    return 0;
}

int describe_is_source(const char *text)
{
    cJSON *doc = jparse(text), *ports = doc ? jget(doc, DESCRIBE_KEY_PORTS) : NULL;
    int source = -1;
    size_t k;

    if (doc && cJSON_IsObject(doc) && cJSON_IsArray(ports))
    {
        source = jget(doc, DESCRIBE_KEY_INSTRUMENT) != NULL;
        for (k = 0; !source && k < jcount(ports); k++)
        {
            const cJSON *port = jkid(ports, k);
            const char *kind = jstr(port, "kind"), *dir = jstr(port, "direction"), *role = jstr(port, "role");

            if (kind && dir && role && !strcmp(kind, DESCRIBE_PORT_KIND_AUDIO) && !strcmp(dir, DESCRIBE_PORT_DIRECTION_IN) &&
                !strcmp(role, DESCRIBE_PORT_ROLE_MAIN))
                break;
        }
        /* no main audio input found: the walk ran off the end */
        if (!source)
            source = k == jcount(ports);
    }
    cJSON_Delete(doc);
    return source;
}
