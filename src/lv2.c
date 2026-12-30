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


/* The LV2 format: how a bundle's files are found for a pin, how a worker's world is narrowed to one bundle, and what the
 * daemon answers for the instance verbs mod-host does not have. */

#include <assert.h>
#include <ctype.h>
#include <dirent.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

#include <plugin-hostd-protocol/errors.h>
#include <lv2/atom/atom.h>
#include <lv2/core/lv2.h>
#include <lv2/patch/patch.h>
#include <plugin-hostd-protocol/mod_host.h>
#include <plugin-hostd-protocol/surface.h>
#include <plugin-hostd-protocol/utils.h>
#include <omx-contract/check.h>

#include "descriptions.h"
#include "domain_words.h"
#include "formats.h"
#include "pages.h"
#include "pins.h"
#include "proc.h"
#include "supervisor.h"
#include "uri_prefix.h"

#define MANIFEST     "manifest.ttl"
#define MANIFEST_MAX (4 * 1024 * 1024)
#define LV2_BINARY   "http://lv2plug.in/ns/lv2core#binary"
#define RDFS_SEEALSO "http://www.w3.org/2000/01/rdf-schema#seeAlso"
#define LV2_MINOR_VERSION "http://lv2plug.in/ns/lv2core#minorVersion"
#define LV2_MICRO_VERSION "http://lv2plug.in/ns/lv2core#microVersion"
#define LV2_BYPASS_SYMBOL ":bypass"

/* ---------------------------------------------------------------- the manifest's files of a plugin */

/* Turtle as a manifest writes it, enough to find the objects of lv2:binary and rdfs:seeAlso whose subject is the
 * plugin: prefixes, IRIs, prefixed names, "a", literals skipped, nested [ ] and ( ) skipped. A name the pin cannot
 * hold (an absolute IRI outside the bundle, a relative one that climbs out of it, an @base) is kept as it is, and no
 * pinned path matches it. */

enum { T_END, T_IRI, T_NAME, T_PUNCT, T_LITERAL, T_DIRECTIVE };

typedef struct SCAN_T {
    const char *p, *end;
    char prefix[64][2][256];
    int nprefix;
    int based;
    int typed;                  /* the literal just read carries a ^^ datatype, whose name is the next token */
} scan_t;

typedef struct TOKEN_T {
    int kind;
    char text[PATH_MAX];
} token_t;

/* text/size, past a leading UTF-8 BOM: unskipped, it reads as a T_NAME glued to the file's first token, so the first
 * @prefix or @base is never seen as a directive (TAL-NoiseMaker, Vitalium both write one) */
static void scan_start(scan_t *s, const char *text, size_t size)
{
    if (size >= 3 && (unsigned char)text[0] == 0xef && (unsigned char)text[1] == 0xbb && (unsigned char)text[2] == 0xbf)
    {
        text += 3;
        size -= 3;
    }
    s->p = text;
    s->end = text + size;
}

/** past what lies between two tokens: white space, comments, and a '>' that closes no IRI. No token starts with that one,
 * so a scanner that stops at it never moves again, and the daemon's one control loop with it
 *
 * PRE: s->p is not past s->end.
 * POST: s->p is at the text's end or at a character a token starts with.
 */
static void skip_space(scan_t *s)
{
    OMXC_PRE(s->p <= s->end);
    while (s->p < s->end)
    {
        if (*s->p == '#')
            while (s->p < s->end && *s->p != '\n')
                s->p++;
        else if (*s->p == ' ' || *s->p == '\t' || *s->p == '\n' || *s->p == '\r' || *s->p == '>')
            s->p++;
        else
            break;
    }
    OMXC_POST(s->p == s->end || !strchr(" \t\r\n#>", *s->p) || *s->p == '\0');
}

/* past the literal at s->p; *body and *len are its text between the quotes, escapes not undone */
static void skip_literal(scan_t *s, const char **body, size_t *len)
{
    char q = *s->p;
    int triple = s->end - s->p >= 3 && s->p[1] == q && s->p[2] == q;

    s->p += triple ? 3 : 1;
    *body = s->p;
    *len = 0;
    while (s->p < s->end)
    {
        if (*s->p == '\\')
            s->p += 2;
        else if (*s->p == q && (!triple || (s->end - s->p >= 3 && s->p[1] == q && s->p[2] == q)))
        {
            *len = s->p - *body;
            s->p += triple ? 3 : 1;
            break;
        }
        else
            s->p++;
    }
    if (s->p > s->end)
        s->p = s->end;
    if (s->p < s->end && *s->p == '@')
        while (s->p < s->end && *s->p != ' ' && *s->p != '\t' && *s->p != '\n' && !strchr(";,.])", *s->p))
            s->p++;
    else if (s->end - s->p >= 2 && s->p[0] == '^' && s->p[1] == '^')
    {
        s->p += 2;
        s->typed = 1;
    }
}

static void copy_text(token_t *t, const char *from, size_t n)
{
    if (n >= sizeof(t->text))
        n = sizeof(t->text) - 1;
    memcpy(t->text, from, n);
    t->text[n] = '\0';
}

/** the next token of the text
 *
 * PRE: s->p is not past s->end.
 * POST: t is T_END, or the scanner has moved on: a loop over the tokens ends with the text.
 */
static void next(scan_t *s, token_t *t)
{
    const char *start;

    OMXC_PRE(s->p <= s->end);
    skip_space(s);
    start = s->p;
    t->text[0] = '\0';
    if (s->p >= s->end)
        t->kind = T_END;
    else if (*s->p == '<')
    {
        while (s->p < s->end && *s->p != '>')
            s->p++;
        copy_text(t, start + 1, s->p - start - 1);
        if (s->p < s->end)
            s->p++;
        t->kind = T_IRI;
    }
    else if (*s->p == '"' || *s->p == '\'')
    {
        const char *body;
        size_t len, used = 0;

        skip_literal(s, &body, &len);
        /* the text with its escapes undone */
        for (; len && used + 1 < sizeof(t->text); body++, len--)
        {
            char c = *body;

            if (c == '\\' && len > 1)
            {
                body++;
                len--;
                c = *body == 'n' ? '\n' : *body == 't' ? '\t' : *body;
            }
            t->text[used++] = c;
        }
        t->text[used] = '\0';
        t->kind = T_LITERAL;
    }
    else if (strchr(".;,[]()", *s->p))
    {
        copy_text(t, s->p++, 1);
        t->kind = T_PUNCT;
    }
    else
    {
        while (s->p < s->end && !strchr(" \t\r\n<>\"';,[]()#", *s->p))
            s->p++;
        /* a prefixed name never ends with '.': that one ends the statement */
        if (s->p > start + 1 && s->p[-1] == '.')
            s->p--;
        copy_text(t, start, s->p - start);
        t->kind = *start == '@' ? T_DIRECTIVE : T_NAME;
        if (!strcasecmp(t->text, "PREFIX") || !strcasecmp(t->text, "BASE"))
            t->kind = T_DIRECTIVE;
    }
    OMXC_POST(t->kind == T_END ? s->p == s->end : s->p > start);
}

/* a prefixed name or "a" as a full IRI */
static void expand(scan_t *s, token_t *t)
{
    char *colon;
    int n;

    if (t->kind != T_NAME)
        return;
    if (!strcmp(t->text, "a"))
    {
        snprintf(t->text, sizeof(t->text), "http://www.w3.org/1999/02/22-rdf-syntax-ns#type");
        t->kind = T_IRI;
        return;
    }
    colon = strchr(t->text, ':');
    if (!colon)
        return;
    for (n = 0; n < s->nprefix; n++)
        if (strlen(s->prefix[n][0]) == (size_t)(colon - t->text) && !strncmp(s->prefix[n][0], t->text, colon - t->text))
        {
            char full[PATH_MAX];

            snprintf(full, sizeof(full), "%s%s", s->prefix[n][1], colon + 1);
            snprintf(t->text, sizeof(t->text), "%s", full);
            t->kind = T_IRI;
            return;
        }
}

static void directive(scan_t *s, token_t *t)
{
    int sparql = t->text[0] != '@';
    token_t name, iri;

    if (!strcasecmp(t->text + !sparql, "base"))
    {
        s->based = 1;
        next(s, &iri);
    }
    else
    {
        next(s, &name);
        next(s, &iri);
        if (name.kind == T_NAME && iri.kind == T_IRI && s->nprefix < 64 && name.text[0] &&
            name.text[strlen(name.text) - 1] == ':')
        {
            name.text[strlen(name.text) - 1] = '\0';
            snprintf(s->prefix[s->nprefix][0], sizeof(s->prefix[0][0]), "%s", name.text);
            snprintf(s->prefix[s->nprefix][1], sizeof(s->prefix[0][1]), "%s", iri.text);
            s->nprefix++;
        }
    }
    if (!sparql)
    {
        skip_space(s);
        if (s->p < s->end && *s->p == '.')
            s->p++;
    }
}

/* the object of lv2:binary or rdfs:seeAlso as a path in the bundle, or the IRI as written when it is not one. A file://
 * IRI writes the bundle's directory percent-encoded ("my amp.lv2" is my%20amp.lv2): it is decoded once with the
 * protocol's phd_pin_path_decode before it is matched, and the name in the bundle is written back as one pin word */
static void bundle_path(const scan_t *s, const char *bundle, const char *iri, char *out, size_t size)
{
    char file[PATH_MAX + 8], decoded[PATH_MAX * 3];

    snprintf(file, sizeof(file), "file://%s/", bundle);
    if (!strncmp(iri, "file://", 7) && phd_pin_path_decode(iri, decoded, sizeof(decoded)) == 0 &&
        !strncmp(decoded, file, strlen(file)))
    {
        if (phd_pin_path_encode(decoded + strlen(file), out, size) != 0)
            snprintf(out, size, "%s", iri);
        return;
    }
    else if (strchr(iri, ':') || s->based)
    {
        snprintf(out, size, "%s", iri);
        return;
    }
    while (!strncmp(iri, "./", 2))
        iri += 2;
    snprintf(out, size, "%s", iri);
}

enum { WANT_SUBJECT, WANT_PREDICATE, WANT_OBJECT, AFTER_OBJECT };

/* the files the manifest names with lv2:binary and rdfs:seeAlso for the plugin, or with lv2:binary alone when
 * binary_only; whether it sets a base, or -1 when memory ran out and the list is short */
static int manifest_files(const char *text, size_t size, const char *bundle, const char *uri, names_t *names,
                          int binary_only)
{
    scan_t *s = calloc(1, sizeof(scan_t));
    token_t t;
    int state = WANT_SUBJECT, ours = 0, depth = 0, pred = 0, based, short_of_memory = 0;

    if (!s)
        return -1;
    scan_start(s, text, size);
    for (next(s, &t); t.kind != T_END; next(s, &t))
    {
        if (t.kind == T_PUNCT && (t.text[0] == '[' || t.text[0] == '('))
        {
            if (depth++ == 0 && state == WANT_SUBJECT)
                ours = 0;
            continue;
        }
        if (t.kind == T_PUNCT && (t.text[0] == ']' || t.text[0] == ')'))
        {
            if (depth && --depth == 0)
                state = state == WANT_SUBJECT ? WANT_PREDICATE : AFTER_OBJECT;
            continue;
        }
        if (depth)
            continue;
        if (t.kind == T_DIRECTIVE && state == WANT_SUBJECT)
        {
            directive(s, &t);
            continue;
        }
        expand(s, &t);
        if (t.kind == T_PUNCT && t.text[0] == '.')
            state = WANT_SUBJECT;
        else if (t.kind == T_PUNCT && t.text[0] == ';')
            state = WANT_PREDICATE;
        else if (t.kind == T_PUNCT && t.text[0] == ',')
            state = WANT_OBJECT;
        else if (state == WANT_SUBJECT)
        {
            ours = t.kind == T_IRI && !strcmp(t.text, uri);
            state = WANT_PREDICATE;
        }
        else if (state == WANT_PREDICATE)
        {
            pred = t.kind == T_IRI && (!strcmp(t.text, LV2_BINARY) || (!binary_only && !strcmp(t.text, RDFS_SEEALSO)));
            state = WANT_OBJECT;
        }
        else if (state == WANT_OBJECT)
        {
            if (ours && pred)
            {
                char path[PATH_MAX];

                bundle_path(s, bundle, t.text, path, sizeof(path));
                short_of_memory |= names_add(names, path) != 0;
            }
            state = AFTER_OBJECT;
        }
    }
    based = s->based;
    free(s);
    return short_of_memory ? -1 : based;
}


/* the Turtle file `name` of the bundle at `root` into *bytes: 0; -1 when it is no regular file of at most MANIFEST_MAX
 * bytes or cannot be read whole; -2 when memory ran out. The one reader of every Turtle file of a bundle */
static int read_text(const char *root, const char *name, char **bytes, size_t *size)
{
    char full[PATH_MAX * 2];
    struct stat st;
    ssize_t got = 0, r;
    int fd;

    *bytes = NULL;
    snprintf(full, sizeof(full), "%s/%s", root, name);
    fd = open(full, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size > MANIFEST_MAX)
    {
        close(fd);
        return -1;
    }
    *bytes = malloc(st.st_size + 1);
    if (*bytes == NULL)
    {
        close(fd);
        return -2;
    }
    while (got < st.st_size && (r = read(fd, *bytes + got, st.st_size - got)) > 0)
        got += r;
    close(fd);
    *size = got;
    return got == st.st_size ? 0 : -1;
}

/* the manifest of the bundle at `root` into *bytes: 0; -1 when it cannot be read; -2 when memory ran out */
static int read_manifest(const char *root, char **bytes, size_t *size)
{
    return read_text(root, MANIFEST, bytes, size);
}

/* whether `name`, a word the manifest wrote, is a Turtle file inside the bundle: relative, no "..", not the manifest */
static int bundle_ttl(const char *name)
{
    size_t len = strlen(name);

    return len >= 5 && !strcmp(name + len - 4, ".ttl") && strcmp(name, MANIFEST) && !strstr(name, "..") &&
           name[0] != '/' && !strchr(name, ':');
}

/* the plugin binaries the Turtle files of `linked` (the files the manifest links for the plugin) name for it, added to
 * `bins` once each, a name relative to the file that writes it: lilv reads a plugin's lv2:binary there too, and eq10q's
 * sapistaEQv2.lv2, lv2-stereo-mixer (plugin-qualification#274) and Dexed (its manifest names Dexed.ttl and modgui.ttl, and only
 * Dexed.ttl names dexed.so, plugin-hostd#397) name it only there. 0; 1 when a linked file sets a base the daemon does
 * not resolve; -1 when memory ran out */
static int linked_binaries(const char *root, const char *uri, const names_t *linked, names_t *bins)
{
    int n, rc = 0;

    for (n = 0; n < linked->n && rc >= 0; n++)
    {
        char decoded[PATH_MAX], *text = NULL;
        const char *slash = strrchr(linked->name[n], '/');
        size_t size = 0;
        names_t found = { NULL, 0 };
        int k, based;

        if (!bundle_ttl(linked->name[n]) || phd_pin_path_decode(linked->name[n], decoded, sizeof(decoded)))
            continue;
        if (read_text(root, decoded, &text, &size) == 0)
        {
            based = manifest_files(text, size, root, uri, &found, 1);
            if (based < 0)
                rc = -1;
            else if (based)
                rc = rc < 0 ? rc : 1;
            for (k = 0; k < found.n && rc >= 0; k++)
            {
                char word[PATH_MAX * 2];

                /* a relative name in a file of a subdirectory is a name in that subdirectory */
                if (slash && !strchr(found.name[k], ':'))
                    snprintf(word, sizeof(word), "%.*s/%s", (int)(slash - linked->name[n]), linked->name[n], found.name[k]);
                else
                    snprintf(word, sizeof(word), "%s", found.name[k]);
                if (!names_has(bins, word) && names_add(bins, word) != 0)
                    rc = -1;
            }
        }
        names_free(&found);
        free(text);
    }
    return rc;
}

/* the lv2:minorVersion and lv2:microVersion text states for the plugin, as a whole number written bare or as a literal;
 * the ones it does not state are left as they are */
static void text_versions(const char *text, size_t size, const char *uri, long *minor, long *micro)
{
    scan_t *s = calloc(1, sizeof(scan_t));
    token_t t;
    int state = WANT_SUBJECT, ours = 0, depth = 0;
    long *pred = NULL;

    if (!s)
        return;
    scan_start(s, text, size);
    for (next(s, &t); t.kind != T_END; next(s, &t))
    {
        if (t.kind == T_PUNCT && (t.text[0] == '[' || t.text[0] == '('))
        {
            if (depth++ == 0 && state == WANT_SUBJECT)
                ours = 0;
            continue;
        }
        if (t.kind == T_PUNCT && (t.text[0] == ']' || t.text[0] == ')'))
        {
            if (depth && --depth == 0)
                state = state == WANT_SUBJECT ? WANT_PREDICATE : AFTER_OBJECT;
            continue;
        }
        if (depth)
            continue;
        if (t.kind == T_DIRECTIVE && state == WANT_SUBJECT)
        {
            directive(s, &t);
            continue;
        }
        expand(s, &t);
        if (t.kind == T_PUNCT && t.text[0] == '.')
            state = WANT_SUBJECT;
        else if (t.kind == T_PUNCT && t.text[0] == ';')
            state = WANT_PREDICATE;
        else if (t.kind == T_PUNCT && t.text[0] == ',')
            state = WANT_OBJECT;
        else if (state == WANT_SUBJECT)
        {
            ours = t.kind == T_IRI && !strcmp(t.text, uri);
            state = WANT_PREDICATE;
        }
        else if (state == WANT_PREDICATE)
        {
            pred = t.kind != T_IRI ? NULL : !strcmp(t.text, LV2_MINOR_VERSION) ? minor
                                          : !strcmp(t.text, LV2_MICRO_VERSION) ? micro : NULL;
            state = WANT_OBJECT;
        }
        else if (state == WANT_OBJECT)
        {
            char *end;
            long v;

            if (ours && pred && (t.kind == T_NAME || t.kind == T_LITERAL) && t.text[0] >= '0' && t.text[0] <= '9')
            {
                v = strtol(t.text, &end, 10);
                if (*end == '\0')
                    *pred = v;
            }
            state = AFTER_OBJECT;
        }
    }
    free(s);
}

/** The version a bundle's data gives the plugin: its manifest, then each Turtle file the manifest names for it in the
 * bundle, as lilv reads them. PRE: no argument is NULL. POST: a number
 * that none states is as it was, and one that is stated is not negative. */
static void bundle_states_version(const char *bundle, const char *uri, long *minor, long *micro)
{
    names_t names = { NULL, 0 };
    char *manifest = NULL, *text = NULL;
    size_t size = 0;
    long minor_was, micro_was;
    int n;

    OMXC_PRE(bundle != NULL && uri != NULL && minor != NULL && micro != NULL);
    minor_was = *minor;
    micro_was = *micro;
    if (read_manifest(bundle, &manifest, &size) != 0)
    {
        free(manifest);
        return;
    }
    text_versions(manifest, size, uri, minor, micro);
    if (manifest_files(manifest, size, bundle, uri, &names, 0) == 0)
        for (n = 0; n < names.n; n++)
        {
            char decoded[PATH_MAX];
            size_t got = 0;

            if (!bundle_ttl(names.name[n]) || phd_pin_path_decode(names.name[n], decoded, sizeof(decoded)))
                continue;
            if (read_text(bundle, decoded, &text, &got) == 0)
                text_versions(text, got, uri, minor, micro);
            free(text);
            text = NULL;
        }
    names_free(&names);
    free(manifest);
    OMXC_POST((*minor == minor_was || *minor >= 0) && (*micro == micro_was || *micro >= 0));
}

/** The same as a proc_lv2_version_fn. PRE: no argument is NULL. POST: no number is negative, 0 for what no file states. */
static void bundle_version(const char *bundle, const char *uri, long *minor, long *micro)
{
    OMXC_PRE(minor != NULL && micro != NULL);
    *minor = *micro = 0;
    bundle_states_version(bundle, uri, minor, micro);
    OMXC_POST(*minor >= 0 && *micro >= 0);
}

/** The uri as the manifest names the plugin: without a prefix. PRE: uri is not NULL. POST: a pointer into uri. */
static const char *bare(const char *uri)
{
    const char *rest;

    OMXC_PRE(uri != NULL);
    rest = uri_after_prefix(uri, LV2_PREFIX);
    OMXC_POST(rest == NULL || rest > uri);
    return rest ? rest : uri;
}

int lv2_bundle_dir(const char *uri, const char *search, char *dir, size_t size)
{
    char *bundle;

    OMXC_PRE(uri != NULL && dir != NULL && size > 0);
    bundle = search ? proc_find_lv2_bundle(search, bare(uri), bundle_version) : NULL;
    OMXC_POST(bundle == NULL || search != NULL);
    if (bundle == NULL)
        return -1;
    snprintf(dir, size, "%s", bundle);
    free(bundle);
    return 0;
}

int lv2_installed_version(const char *uri, const char *search, char *out, size_t size)
{
    char dir[PATH_MAX];
    long minor = -1, micro = -1;
    int known;

    OMXC_PRE(uri != NULL && out != NULL && size > 0);
    if (lv2_bundle_dir(uri, search, dir, sizeof(dir)) == 0)
        bundle_states_version(dir, bare(uri), &minor, &micro);
    known = minor >= 0 && micro >= 0;
    *out = '\0';
    if (known)
        snprintf(out, size, "%ld.%ld", minor, micro);
    OMXC_POST(known == (*out != '\0'));
    return known ? 0 : -1;
}

/* the bundle of lv2_path whose manifest names the plugin, and the manifest with the files it names for it and the
 * binary a linked file names for it (plugin-hostd#433) */
int lv2_pin_collect(const char *uri, const char *search, char *root, size_t size, names_t *files)
{
    names_t names = { NULL, 0 };
    char *bundle = proc_find_lv2_bundle(search, bare(uri), bundle_version), *manifest = NULL;
    size_t manifest_size = 0;
    int n, based, rc = SUCCESS;

    if (!bundle)
        return pin_refuse(uri, MANIFEST, "is in no bundle of lv2_path naming the plugin");
    snprintf(root, size, "%s", bundle);
    free(bundle);
    if (read_manifest(root, &manifest, &manifest_size) != 0)
        return pin_refuse(uri, MANIFEST, "can't be read as a manifest");
    /* the host resolves a base, which the daemon does not, so it cannot know the file the host would load. A name is an
     * IRI: the pin holds it as the manifest writes it, one word, and the daemon decodes it where it opens the file */
    based = manifest_files(manifest, manifest_size, root, bare(uri), &names, 0);
    if (based < 0)
        rc = ERR_MEMORY_ALLOCATION;
    else if (based)
        rc = pin_refuse(uri, MANIFEST, "sets a base the daemon does not resolve");
    if (rc == SUCCESS && names_add(files, MANIFEST) != 0)
        rc = ERR_MEMORY_ALLOCATION;
    for (n = 0; n < names.n && rc == SUCCESS; n++)
    {
        char decoded[PATH_MAX];

        if (phd_pin_path_decode(names.name[n], decoded, sizeof(decoded)) != 0)
            rc = pin_refuse(uri, names.name[n], "is not a percent-encoded name");
        else if (!names_has(files, names.name[n]) && names_add(files, names.name[n]) != 0)
            rc = ERR_MEMORY_ALLOCATION;
    }
    /* and the binary a linked file names for the plugin, where the manifest leaves it there */
    if (rc == SUCCESS)
    {
        names_t bins = { NULL, 0 };

        based = linked_binaries(root, bare(uri), &names, &bins);
        if (based < 0)
            rc = ERR_MEMORY_ALLOCATION;
        else if (based)
            rc = pin_refuse(uri, MANIFEST, "links a file that sets a base the daemon does not resolve");
        for (n = 0; n < bins.n && rc == SUCCESS; n++)
        {
            char decoded[PATH_MAX];

            if (phd_pin_path_decode(bins.name[n], decoded, sizeof(decoded)) != 0)
                rc = pin_refuse(uri, bins.name[n], "is not a percent-encoded name");
            else if (!names_has(files, bins.name[n]) && names_add(files, bins.name[n]) != 0)
                rc = ERR_MEMORY_ALLOCATION;
        }
        names_free(&bins);
    }
    names_free(&names);
    free(manifest);
    return rc;
}

/** whether a name of lv2_pin_collect is a Turtle file's. PRE: name is not NULL. POST: 1 for a name that ends in .ttl, else 0. */
int lv2_pin_text(const char *name)
{
    size_t len;
    int text;

    OMXC_PRE(name != NULL);
    len = strlen(name);
    text = len > strlen(".ttl") && !strcmp(name + len - strlen(".ttl"), ".ttl");
    OMXC_POST(!text || strrchr(name, '.') != NULL);
    return text;
}

/** the one lv2:binary the manifest of the plugin's bundle names for it, or, when the manifest names none, the one the
 * files it links name (plugin-hostd#433)
 *
 * PRE: uri, search and path are not NULL; size is the room in path, more than 0.
 * POST: 0 and path holds the bundle's one binary, or -1 and path is untouched (no bundle, no manifest, or not exactly
 * one binary). */
int lv2_binary(const char *uri, const char *search, char *path, size_t size)
{
    names_t names = { NULL, 0 };
    char *bundle, *manifest = NULL, decoded[PATH_MAX];
    size_t manifest_size = 0;
    int rc = -1;

    assert(uri && search && path && size > 0);
    bundle = proc_find_lv2_bundle(search, bare(uri), bundle_version);
    if (!bundle)
        return -1;
    if (read_manifest(bundle, &manifest, &manifest_size) == 0 &&
        !manifest_files(manifest, manifest_size, bundle, bare(uri), &names, 1) && names.n == 0)
    {
        /* the manifest leaves the binary to a file it links (plugin-qualification#274): the one that file names */
        names_t linked = { NULL, 0 };

        if (!manifest_files(manifest, manifest_size, bundle, bare(uri), &linked, 0))
            linked_binaries(bundle, bare(uri), &linked, &names);
        names_free(&linked);
    }
    if (manifest && names.n == 1 && phd_pin_path_decode(names.name[0], decoded, sizeof(decoded)) == 0)
    {
        snprintf(path, size, "%s/%s", bundle, decoded);
        rc = 0;
    }
    assert(rc == -1 || path[0] != '\0');
    names_free(&names);
    free(manifest);
    free(bundle);
    return rc;
}

/* a link to `bundle` in the world `dir`, named as the bundle unless that name already links elsewhere (a preset bundle
 * may share its plugin bundle's name in another directory of LV2_PATH); once per bundle. 0, or -1 when no link is made */
static int world_link(const char *dir, const char *bundle)
{
    const char *base = strrchr(bundle, '/');
    char link_path[PATH_MAX], target[PATH_MAX];
    int k;

    base = base ? base + 1 : bundle;
    for (k = 0; k < 100; k++)
    {
        ssize_t n;

        if (k == 0)
            snprintf(link_path, sizeof(link_path), "%s/%s", dir, base);
        else
            snprintf(link_path, sizeof(link_path), "%s/%d-%s", dir, k, base);
        n = readlink(link_path, target, sizeof(target) - 1);
        if (n < 0)
            return symlink(bundle, link_path) == 0 ? 0 : -1;
        target[n] = '\0';
        if (!strcmp(target, bundle))
            return 0;
    }
    return -1;
}

static int world_link_preset(void *ctx, const char *bundle)
{
    return world_link(ctx, bundle) != 0;
}

/* an own LV2 worker sees a world of one bundle, a chain's worker the union of its members': a directory holding a link
 * to each bundle that holds one of the URIs, once, and to each bundle of LV2_PATH that names one of them with no binary
 * (its presets: the bundle's own, the user's, a distribution's), so every preset of the plugin lists and loads; NULL when
 * a URI's bundle is not found */
char *lv2_narrow_world(const conf_t *conf, const char *dir, const char *const *uris, int n)
{
    DIR *d;
    struct dirent *e;
    int k;

    mkdir(dir, 0755);
    /* the world is made again whole: a link of an earlier one (a bundle since moved, a member since gone) goes */
    if ((d = opendir(dir)) != NULL)
    {
        while ((e = readdir(d)) != NULL)
            if (e->d_name[0] != '.')
                unlinkat(dirfd(d), e->d_name, 0);
        closedir(d);
    }
    for (k = 0; k < n; k++)
    {
        char *bundle = proc_find_lv2_bundle(conf->lv2_path, uris[k], bundle_version);
        int ok;

        if (!bundle)
            return NULL;
        ok = world_link(dir, bundle) == 0;
        free(bundle);
        if (!ok || proc_lv2_preset_bundles(conf->lv2_path, uris[k], world_link_preset, (void *)dir) < 0)
            return NULL;
    }
    return strdup(dir);
}

/* ---------------------------------------------------------------- the ports of a bundle */

/* What the bundle's Turtle says of a plugin's control ports: the statements of the manifest and of the files it names with
 * rdfs:seeAlso, as subject, predicate and object, read by the tokenizer above. A nested [ ] is a blank node of its own; a
 * ( ) list is skipped. A name is compared as written once its prefix is expanded, so `<#group>` in a port and in the
 * group's own statement are one node. */

#define NS_CORE   "http://lv2plug.in/ns/lv2core#"
#define NS_PPROPS "http://lv2plug.in/ns/ext/port-props#"
#define NS_UNITS  "http://lv2plug.in/ns/extensions/units#"
#define NS_PG     "http://lv2plug.in/ns/ext/port-groups#"
#define NS_RDFS   "http://www.w3.org/2000/01/rdf-schema#"
#define RDF_TYPE  "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
#define TRIPLES_MAX   200000
#define PARSE_DEPTH   16
#define WORD_MAX      255
#define WORD_QUOTED_SIZE (2 * WORD_MAX + 3)     /* every character escaped, the quotes and the NUL */

typedef struct TRIPLE_T {
    char *s, *p, *o;
    int literal;
    int at;                     /* its place in the text: of two objects of one property the first written is read */
} triple_t;

typedef struct GRAPH_T {
    triple_t *t;
    int n, cap, blank;
    int short_of_memory;        /* a statement was dropped because memory ran out */
} graph_t;

/** one statement more
 *
 * PRE: s, p and o are not NULL.
 * POST: none: past TRIPLES_MAX the statement is left out, and with no memory for it g->short_of_memory is set.
 */
static void graph_add(graph_t *g, const char *s, const char *p, const char *o, int literal)
{
    triple_t *grown;

    OMXC_PRE(s != NULL && p != NULL && o != NULL);
    if (g->n >= TRIPLES_MAX)
        return;
    if (g->n == g->cap)
    {
        grown = realloc(g->t, (g->cap ? g->cap * 2 : 256) * sizeof(*g->t));
        if (grown == NULL)
        {
            g->short_of_memory = 1;
            return;
        }
        g->t = grown;
        g->cap = g->cap ? g->cap * 2 : 256;
    }
    g->t[g->n].s = strdup(s);
    g->t[g->n].p = strdup(p);
    g->t[g->n].o = strdup(o);
    if (!g->t[g->n].s || !g->t[g->n].p || !g->t[g->n].o)
    {
        free(g->t[g->n].s);
        free(g->t[g->n].p);
        free(g->t[g->n].o);
        g->short_of_memory = 1;
        return;
    }
    g->t[g->n].literal = literal;
    g->t[g->n].at = g->n;
    g->n++;
}

static void graph_free(graph_t *g)
{
    int n;

    for (n = 0; n < g->n; n++)
    {
        free(g->t[n].s);
        free(g->t[n].p);
        free(g->t[n].o);
    }
    free(g->t);
    memset(g, 0, sizeof(*g));
}

static void parse_pol(scan_t *s, graph_t *g, const char *subject, int depth);

/* the list at the "(" just read, to its ")" */
static void skip_list(scan_t *s)
{
    token_t t;
    int open = 1;

    while (open && (next(s, &t), t.kind != T_END))
        if (t.kind == T_PUNCT && t.text[0] == '(')
            open++;
        else if (t.kind == T_PUNCT && t.text[0] == ')')
            open--;
}

static void parse_object(scan_t *s, graph_t *g, const char *subject, const char *predicate, token_t *t, int depth)
{
    if (t->kind == T_PUNCT && t->text[0] == '[')
    {
        char blank[32];

        snprintf(blank, sizeof(blank), "_:b%d", g->blank++);
        graph_add(g, subject, predicate, blank, 0);
        if (depth < PARSE_DEPTH)
            parse_pol(s, g, blank, depth + 1);
    }
    else if (t->kind == T_PUNCT && t->text[0] == '(')
        skip_list(s);
    else if (t->kind == T_LITERAL)
    {
        graph_add(g, subject, predicate, t->text, 1);
        if (s->typed)
        {
            token_t datatype;

            s->typed = 0;
            next(s, &datatype);
        }
    }
    else if (t->kind == T_IRI || t->kind == T_NAME)
        graph_add(g, subject, predicate, t->text, 0);
}

/* the predicates and objects of one subject, to the "." that ends the statement or the "]" that ends the blank node (a
 * token that is neither a predicate nor a ";" ends it) */
static void parse_pol(scan_t *s, graph_t *g, const char *subject, int depth)
{
    for (;;)
    {
        token_t predicate, object, after;

        next(s, &predicate);
        if (predicate.kind == T_END)
            return;
        if (predicate.kind == T_PUNCT && predicate.text[0] == ';')
            continue;
        if (predicate.kind != T_IRI && predicate.kind != T_NAME)
            return;
        expand(s, &predicate);
        for (;;)
        {
            next(s, &object);
            if (object.kind == T_END)
                return;
            expand(s, &object);
            parse_object(s, g, subject, predicate.text, &object, depth);
            next(s, &after);
            if (after.kind == T_PUNCT && after.text[0] == ',')
                continue;
            if (after.kind == T_PUNCT && after.text[0] == ';')
                break;
            return;
        }
    }
}

/** the statements of one Turtle text, added to g
 *
 * PRE: text is not NULL.
 * POST: none: g->short_of_memory is set when memory ran out.
 */
static void graph_parse(graph_t *g, const char *text, size_t size)
{
    scan_t *s = calloc(1, sizeof(scan_t));
    token_t t;

    OMXC_PRE(text != NULL);
    if (s == NULL)
    {
        g->short_of_memory = 1;
        return;
    }
    scan_start(s, text, size);
    for (next(s, &t); t.kind != T_END; next(s, &t))
    {
        if (t.kind == T_DIRECTIVE)
            directive(s, &t);
        else if (t.kind == T_PUNCT && t.text[0] == '[')
        {
            char blank[32];

            snprintf(blank, sizeof(blank), "_:b%d", g->blank++);
            parse_pol(s, g, blank, 1);
            parse_pol(s, g, blank, 1);
        }
        else if (t.kind == T_PUNCT && t.text[0] == '(')
            skip_list(s);
        else if (t.kind == T_IRI || t.kind == T_NAME)
        {
            expand(s, &t);
            parse_pol(s, g, t.text, 0);
        }
    }
    free(s);
}

/** qsort's order: the statements about one subject together, as they were written
 *
 * PRE: a and b are two statements of one graph.
 * POST: never 0, no two have one place in the text.
 */
static int by_subject(const void *a, const void *b)
{
    const triple_t *x = a, *y = b;
    int d;

    OMXC_PRE(x == y || x->at != y->at);
    d = strcmp(x->s, y->s);
    if (d == 0)
        d = x->at > y->at ? 1 : -1;
    OMXC_POST(d != 0);
    return d;
}

/** where the statements about s begin in a description that has been read (description_read)
 *
 * PRE: s is not NULL.
 * POST: 0 .. g->n; the statement there is about another subject, or there is none, when nothing is said about s.
 */
static int first_about(const graph_t *g, const char *s)
{
    int low = 0, high = g->n;

    OMXC_PRE(s != NULL);
    while (low < high)
    {
        const int middle = low + (high - low) / 2;

        if (strcmp(g->t[middle].s, s) < 0)
            low = middle + 1;
        else
            high = middle;
    }
    OMXC_POST(low >= 0 && low <= g->n);
    return low;
}

/** whether there is a statement n and it is about s
 *
 * PRE: n is not negative; s is not NULL.
 * POST: none.
 */
static int is_about(const graph_t *g, int n, const char *s)
{
    OMXC_PRE(n >= 0 && s != NULL);
    return n < g->n && !strcmp(g->t[n].s, s);
}

/** the object of the first statement of s with the property p
 *
 * PRE: s and p are not NULL.
 * POST: none: the text is the graph's; NULL when there is no such statement.
 */
static const char *first_object(const graph_t *g, const char *s, const char *p)
{
    int n;

    OMXC_PRE(s != NULL && p != NULL);
    for (n = first_about(g, s); is_about(g, n, s); n++)
        if (!strcmp(g->t[n].p, p))
            return g->t[n].o;
    return NULL;
}

/** whether the statement s p o is there
 *
 * PRE: s, p and o are not NULL.
 * POST: 0 or 1.
 */
static int has_object(const graph_t *g, const char *s, const char *p, const char *o)
{
    int n, found = 0;

    OMXC_PRE(s != NULL && p != NULL && o != NULL);
    for (n = first_about(g, s); !found && is_about(g, n, s); n++)
        found = !strcmp(g->t[n].p, p) && !strcmp(g->t[n].o, o);
    OMXC_POST(found == 0 || found == 1);
    return found;
}

static int has_property(const graph_t *g, const char *port, const char *iri)
{
    return has_object(g, port, NS_CORE "portProperty", iri);
}

/* a number the Turtle writes (the object of lv2:minimum and the like), 0 when it is none */
static int number(const char *text, double *out)
{
    char *end;

    if (text == NULL || !*text)
        return 0;
    *out = strtod(text, &end);
    return *end == '\0';
}

typedef struct PORT_T {
    const char *symbol;         /* this and the group's node are the graph's texts */
    const char *group;          /* the group's node, NULL for a port in none; a store group's symbol (descriptions_groups) */
    const char *title;          /* the store group's name, NULL for a declared group: its title is the graph's */
    const char *unit;           /* the unit's word; NULL when the port names a unit with no word */
    int unit_named;             /* the port names a unit */
    long index;
    int input;
    int hidden;
    int integer, toggled, enumeration, logarithmic;
    int ranged;                 /* minimum and maximum are both given */
    double min, max, def;
} port_t;

/* units: the words param_info answers are the standard unit ids plugin-db publishes in its domain lv2 (#215, M5; the
 * unit-id rows of the domain omx-clap/lv2 read the same): a units.lv2 unit, units:<term>, is the word of
 * LV2_UNIT_IDS whose title is the term; an OpenMixer spelling, urn:openmixer:unit#<name>, the word of
 * LV2_OPENMIXER_UNIT_IDS whose title is the name in lower case. The domain is opened once, on the first unit asked for,
 * and kept: its words are the handle's. A domain that cannot be opened is said once on stderr, and every unit then has
 * no word, which param_info answers as no parameter contract */
#define LV2_UNITS_DOMAIN "lv2"
#define NS_OPENMIXER_UNIT "urn:openmixer:unit#"

static const char *g_units_dirs;
static omx_domain *g_units;
static int g_units_tried;

void lv2_units_dirs(const char *dirs)
{
    g_units_dirs = dirs;
}

static const char *unit_word(const char *iri)
{
    const char *item, *name;
    char lower[128];
    omx_domain_word_info w;
    int i, n;

    if (!g_units_tried)
    {
        char why[512];

        g_units_tried = 1;
        if (domain_words_open(LV2_UNITS_DOMAIN, g_units_dirs, &g_units, why, sizeof(why)) != 0)
        {
            fprintf(stderr, "plugin-hostd: the LV2 units read no word, plugin-db's domain " LV2_UNITS_DOMAIN " is not read: %s\n",
                    why);
            g_units = NULL;
        }
    }
    if (g_units == NULL)
        return NULL;
    if (!strncmp(iri, NS_UNITS, strlen(NS_UNITS)))
        item = "LV2_UNIT_IDS", name = iri + strlen(NS_UNITS);
    else if (!strncmp(iri, NS_OPENMIXER_UNIT, strlen(NS_OPENMIXER_UNIT)))
    {
        size_t k;

        name = iri + strlen(NS_OPENMIXER_UNIT);
        if (strlen(name) >= sizeof(lower))
            return NULL;
        for (k = 0; name[k]; k++)
            lower[k] = (char)tolower((unsigned char)name[k]);
        lower[k] = '\0';
        item = "LV2_OPENMIXER_UNIT_IDS", name = lower;
    }
    else
        return NULL;
    n = omx_domain_word_count(g_units, item);
    for (i = 0; i < n; i++)
        if (omx_domain_word_at(g_units, item, i, &w) == 0 && w.title != NULL && !strcmp(w.title, name))
            return w.word;
    return NULL;
}

static int by_index(const void *a, const void *b)
{
    long x = ((const port_t *)a)->index, y = ((const port_t *)b)->index;

    return x < y ? -1 : x > y;
}

/* an LV2 symbol is a C identifier; one that is not, or is too long for a word, names no port */
static int symbol_valid(const char *symbol)
{
    size_t n;

    if (symbol == NULL || !*symbol || strlen(symbol) > WORD_MAX)
        return 0;
    for (n = 0; symbol[n]; n++)
        if (!((symbol[n] >= 'a' && symbol[n] <= 'z') || (symbol[n] >= 'A' && symbol[n] <= 'Z') || symbol[n] == '_' ||
              (n && symbol[n] >= '0' && symbol[n] <= '9')))
            return 0;
    return 1;
}

/** what the graph says of the port `node`
 *
 * PRE: g, node and p are not NULL, and the port has a symbol.
 * POST: p has its symbol; its texts are the graph's.
 */
static void port_read(const graph_t *g, const char *node, port_t *p)
{
    const char *unit;
    double lo, hi, def, index = 0;

    OMXC_PRE(g != NULL && node != NULL && p != NULL);
    memset(p, 0, sizeof(*p));
    p->symbol = first_object(g, node, NS_CORE "symbol");
    p->group = first_object(g, node, NS_PG "group");
    unit = first_object(g, node, NS_UNITS "unit");
    if (number(first_object(g, node, NS_CORE "index"), &index))
        p->index = (long)index;
    p->input = has_object(g, node, RDF_TYPE, NS_CORE "InputPort");
    p->integer = has_property(g, node, NS_CORE "integer");
    p->toggled = has_property(g, node, NS_CORE "toggled");
    p->enumeration = has_property(g, node, NS_CORE "enumeration");
    p->logarithmic = has_property(g, node, NS_PPROPS "logarithmic");
    p->hidden = has_property(g, node, NS_PPROPS "notOnGUI");
    p->unit_named = unit != NULL;
    p->unit = unit ? unit_word(unit) : NULL;
    p->min = p->max = p->def = 0;
    if (number(first_object(g, node, NS_CORE "minimum"), &lo) && number(first_object(g, node, NS_CORE "maximum"), &hi))
    {
        p->ranged = 1;
        p->min = lo;
        p->max = hi;
    }
    else if (p->toggled)
    {
        p->ranged = 1;
        p->max = 1;
    }
    p->def = number(first_object(g, node, NS_CORE "default"), &def) ? def : p->min;
    OMXC_POST(p->symbol != NULL);
}

/* a file the description was read from, by its name in the bundle, and what it was then; all 0 for one that was not there */
typedef struct READ_FILE_T {
    char *name;
    struct stat was;
} read_file_t;

/** the ports of one answer */
typedef struct PORTS_T {
    const graph_t *g;           /* the graph of their texts, good until another description is read */
    int n;
    port_t port[];
} ports_t;

/** The description read last. A controller asks all it wants of one plugin in a row: its pages, each page, each control.
 * Every one of those answers needs the whole bundle, 800 kB of Turtle for a 32-band equaliser, and the daemon's one loop
 * reads it: once, not once for each answer.
 *
 * @invariant `whole-or-none`: a bundle is named only with the description's files, the manifest first, all they say of it
 * in g, and its control ports.
 */
typedef struct DESCRIPTION_T {
    char *bundle, *uri;
    read_file_t *file;
    int nfiles;
    graph_t g;
    port_t *port;               /* the control ports, by index, with the groups the bundle declares */
    int nports;
} description_t;

static description_t g_description;

/** nothing kept any more
 *
 * PRE: none.
 * POST: d names no bundle and holds no memory.
 */
static void description_drop(description_t *d)
{
    int n;

    for (n = 0; n < d->nfiles; n++)
        free(d->file[n].name);
    free(d->file);
    free(d->bundle);
    free(d->uri);
    free(d->port);
    graph_free(&d->g);
    memset(d, 0, sizeof(*d));
    OMXC_INVARIANT(d->bundle != NULL ? d->nfiles > 0 : d->g.n == 0);
    OMXC_POST(d->bundle == NULL && d->file == NULL);
}

/** whether d is the plugin's description in that bundle, and each file it was read from is still the one it was
 *
 * PRE: d, bundle and uri are not NULL.
 * POST: 0 or 1.
 */
static int description_holds(const description_t *d, const char *bundle, const char *uri)
{
    int n, holds;

    OMXC_PRE(d != NULL && bundle != NULL && uri != NULL);
    OMXC_INVARIANT(d->bundle != NULL ? d->nfiles > 0 : d->g.n == 0);
    holds = d->bundle != NULL && !strcmp(d->bundle, bundle) && !strcmp(d->uri, uri);
    for (n = 0; holds && n < d->nfiles; n++)
    {
        const struct stat now = proc_file_now(bundle, d->file[n].name);

        holds = proc_same_file(&now, &d->file[n].was);
    }
    OMXC_POST(holds == 0 || holds == 1);
    return holds;
}

/** the statements of the file `name` into d->g, and the file into the list of those read. What it is, is asked before it is
 * read: one replaced in between is another than the list says, and is read again at the next question
 *
 * PRE: d names its bundle; text and size are not NULL.
 * POST: read_text()'s answer, with *text to be freed by the caller; -2 when memory ran out.
 */
static int description_file(description_t *d, const char *name, char **text, size_t *size)
{
    read_file_t *grown;
    int rc = -2;

    OMXC_PRE(d->bundle != NULL && text != NULL && size != NULL);
    *text = NULL;
    grown = realloc(d->file, (d->nfiles + 1) * sizeof(*grown));
    if (grown != NULL)
    {
        d->file = grown;
        grown[d->nfiles].name = strdup(name);
        grown[d->nfiles].was = proc_file_now(d->bundle, name);
        if (grown[d->nfiles].name != NULL)
        {
            d->nfiles++;
            rc = read_text(d->bundle, name, text, size);
        }
    }
    if (rc == 0)
        graph_parse(&d->g, *text, *size);
    if (d->g.short_of_memory)
        rc = -2;
    OMXC_INVARIANT(d->nfiles > 0 || rc != 0);
    OMXC_POST(rc == 0 || rc == -1 || rc == -2);
    return rc;
}

/** the control ports of the statements in d->g, into d->port
 *
 * PRE: d names its plugin and has no ports yet; the statements are by subject.
 * POST: 0, or -2 when memory ran out.
 */
static int description_ports(description_t *d)
{
    const graph_t *g = &d->g;
    int k, about, rc = 0;

    OMXC_PRE(d->uri != NULL && d->port == NULL && d->nports == 0);
    for (about = 0, k = first_about(g, d->uri); is_about(g, k, d->uri); k++)
        about++;
    if (about > 0 && (d->port = calloc(about, sizeof(*d->port))) == NULL)
        rc = -2;
    for (k = first_about(g, d->uri); rc == 0 && is_about(g, k, d->uri); k++)
    {
        const triple_t *t = &g->t[k];

        if (strcmp(t->p, NS_CORE "port") || t->literal)
            continue;
        if (!symbol_valid(first_object(g, t->o, NS_CORE "symbol")) || !has_object(g, t->o, RDF_TYPE, NS_CORE "ControlPort"))
            continue;
        port_read(g, t->o, &d->port[d->nports++]);
    }
    if (d->nports > 1)
        qsort(d->port, d->nports, sizeof(*d->port), by_index);
    OMXC_INVARIANT(d->nports <= about);
    OMXC_POST(rc == 0 || (rc == -2 && d->nports == 0));
    return rc;
}

/** the statements of a plugin's bundle into d: its manifest's and those of the Turtle files that names. A name is an IRI,
 * decoded where the file is opened: my%20amp.ttl is the file "my amp.ttl"
 *
 * PRE: d holds nothing; bundle and uri are not NULL.
 * POST: 0; -1 when the manifest cannot be read; -2 when memory ran out. With no 0 d holds nothing.
 */
static int description_read(description_t *d, const char *bundle, const char *uri)
{
    names_t names = { NULL, 0 };
    char *text = NULL;
    size_t size = 0;
    int n, rc = -2;

    OMXC_PRE(d->bundle == NULL && d->g.n == 0 && bundle != NULL && uri != NULL);
    d->bundle = strdup(bundle);
    d->uri = strdup(uri);
    if (d->bundle != NULL && d->uri != NULL)
        rc = description_file(d, MANIFEST, &text, &size);
    if (rc == 0 && manifest_files(text, size, bundle, uri, &names, 0) < 0)
        rc = -2;
    free(text);
    for (n = 0; rc == 0 && n < names.n; n++)
    {
        char decoded[PATH_MAX];

        if (!bundle_ttl(names.name[n]) || phd_pin_path_decode(names.name[n], decoded, sizeof(decoded)))
            continue;
        /* a linked file that is not there, or is no Turtle to read, leaves the others' statements */
        if (description_file(d, decoded, &text, &size) == -2)
            rc = -2;
        free(text);
    }
    names_free(&names);
    if (rc == 0 && d->g.n > 1)
        qsort(d->g.t, d->g.n, sizeof(*d->g.t), by_subject);
    if (rc == 0)
        rc = description_ports(d);
    if (rc != 0)
        description_drop(d);
    OMXC_INVARIANT(d->bundle != NULL ? d->nfiles > 0 : d->g.n == 0);
    OMXC_POST(rc == 0 ? d->bundle != NULL : d->bundle == NULL);
    return rc;
}

/** what the instance's bundle says of its plugin: the description kept while it holds, else read again
 *
 * PRE: short_of_memory is not NULL.
 * POST: good until the next call; NULL when the plugin's bundle cannot be found or its manifest read, and with
 * *short_of_memory set when memory ran out.
 */
static const description_t *description_of_instance(int id, int *short_of_memory)
{
    const char *uri = sup_instance_uri(id), *search = sup_instance_search(id);
    char *bundle = NULL;
    int rc = -1;

    OMXC_PRE(short_of_memory != NULL);
    if (uri != NULL && search != NULL)
        bundle = proc_find_lv2_bundle(search, bare(uri), bundle_version);
    if (bundle != NULL && description_holds(&g_description, bundle, bare(uri)))
        rc = 0;
    else if (bundle != NULL)
    {
        description_drop(&g_description);
        rc = description_read(&g_description, bundle, bare(uri));
    }
    free(bundle);
    *short_of_memory = rc == -2;
    OMXC_POST(rc != 0 || g_description.bundle != NULL);
    return rc == 0 ? &g_description : NULL;
}

/** the groups of the plugin's store entry in place of its declared ones (omx-panel docs/descriptions-store.md, section 7):
 * every port leaves its pg:group, and a port a store group names joins that group, titled by its name
 *
 * PRE: ports and groups are not NULL.
 * POST: none: the texts are the store's, good for this answer.
 */
static void store_groups(ports_t *ports, const desc_groups_t *groups)
{
    size_t g, m;
    int n;

    OMXC_PRE(ports != NULL && groups != NULL);
    for (n = 0; n < ports->n; n++)
        ports->port[n].group = NULL;
    for (g = 0; g < groups->n; g++)
        for (m = 0; m < groups->group[g].nports; m++)
            for (n = 0; n < ports->n; n++)
                if (!ports->port[n].group && !strcmp(ports->port[n].symbol, groups->group[g].ports[m]))
                {
                    ports->port[n].group = groups->group[g].symbol;
                    ports->port[n].title = groups->group[g].name;
                }
}

/** the ports of the instance's bundle, the store's groups in place of its own
 *
 * PRE: short_of_memory is not NULL.
 * POST: to be freed by the caller; NULL when they cannot be read, with *short_of_memory set when memory ran out.
 */
static ports_t *ports_of_instance(int id, int *short_of_memory)
{
    const description_t *d;
    const desc_groups_t *groups;
    ports_t *ports;

    OMXC_PRE(short_of_memory != NULL);
    d = description_of_instance(id, short_of_memory);
    if (d == NULL || d->nports == 0)
        return NULL;
    ports = malloc(sizeof(*ports) + d->nports * sizeof(*ports->port));
    if (ports == NULL)
    {
        *short_of_memory = 1;
        return NULL;
    }
    ports->g = &d->g;
    ports->n = d->nports;
    memcpy(ports->port, d->port, d->nports * sizeof(*ports->port));
    groups = descriptions_groups(sup_instance_uri(id));
    if (groups != NULL)
        store_groups(ports, groups);
    OMXC_POST(ports->n > 0 && !*short_of_memory);
    return ports;
}

/** the description's control port of that symbol
 *
 * PRE: d and symbol are not NULL.
 * POST: none: NULL when it has none.
 */
static const port_t *port_named(const description_t *d, const char *symbol)
{
    int n;

    OMXC_PRE(d != NULL && symbol != NULL);
    for (n = 0; n < d->nports; n++)
        if (!strcmp(d->port[n].symbol, symbol))
            return &d->port[n];
    return NULL;
}

/** @brief whether a text can be answered: a reply line, or the NULL of one there was no memory for
 * PRE: none.
 * POST: none.
 */
static int reply_or_null(const char *reply)
{
    return reply == NULL || !strncmp(reply, "resp ", 5);
}

/** @brief a word of the reply: quoted, in the daemon's limit, with no control character
 *
 * PRE: out has WORD_QUOTED_SIZE bytes, room for WORD_MAX characters that are all escaped.
 * POST: out holds the whole word.
 * @param[out] out where the word is written.
 * @param size the bytes out has.
 * @param[in] text the word's text; past WORD_MAX bytes it is cut, and a control character becomes a space.
 */
static void quoted(char *out, size_t size, const char *text)
{
    char clean[WORD_MAX + 1];
    size_t n, need;

    OMXC_PRE(size >= WORD_QUOTED_SIZE);
    for (n = 0; text[n] && n < WORD_MAX; n++)
        clean[n] = (unsigned char)text[n] < 0x20 || text[n] == 0x7f ? ' ' : text[n];
    clean[n] = '\0';
    need = phd_word_quoted(out, size, clean);
    OMXC_POST(need < size);
    (void)need;
}

/** param_info of an LV2 instance, from the control ports of its bundle: the unit and scale its port states, the range and
 * default, and the port's symbol, which is stable across hosts. -103 for what is no control port, and for the host's
 * bypass; -511 for a port whose unit the daemon has no word for or whose range it does not state; ERR_MEMORY_ALLOCATION
 * when there is no memory for the answer. A bundle that cannot be read leaves the answer to mod-host's param_get: -103 for
 * what is no parameter, -511 for a parameter.
 *
 * PRE: symbol is not NULL.
 * POST: a reply line, or NULL when memory ran out.
 */
char *lv2_param_info(int id, const char *symbol)
{
    const description_t *d;
    const port_t *p;
    char line[PATH_MAX], *reply, unit[WORD_QUOTED_SIZE];
    const char *scale;
    int code, short_of_memory;

    OMXC_PRE(symbol != NULL);
    if (!strcmp(symbol, LV2_BYPASS_SYMBOL))
        return sup_resp(ERR_HOST_INVALID_PARAM_SYMBOL);
    d = description_of_instance(id, &short_of_memory);
    if (short_of_memory)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    if (d != NULL && d->nports > 0)
    {
        p = port_named(d, symbol);
        if (p == NULL)
            reply = sup_resp(ERR_HOST_INVALID_PARAM_SYMBOL);
        else if (!p->ranged || (p->unit_named && !p->unit))
            reply = sup_resp(OMX_REPLY_HOST_NO_PARAM_CONTRACT_RESP);
        else
        {
            scale = p->integer || p->toggled || p->enumeration ? "stepped" :
                    p->logarithmic && p->min > 0 && p->max > 0 ? "log" : "linear";
            /* a port that states no unit answers PARAM_UNITS' none, a standard id like every other (#215 D1) */
            quoted(unit, sizeof(unit), p->unit ? p->unit : "none");
            /* no memory for the answer: said as that, not as a port with no contract */
            if (asprintf(&reply, "resp 0 %s %s %.9g %.9g %.9g %d %s", unit, scale, p->min, p->max, p->def,
                         !strcmp(scale, "stepped"), p->symbol) < 0)
                reply = sup_resp(ERR_MEMORY_ALLOCATION);
        }
        OMXC_POST(reply_or_null(reply));
        return reply;
    }
    snprintf(line, sizeof(line), EFFECT_PARAM_GET, id, symbol);
    reply = sup_call(id, line);
    code = sup_reply_code(reply);
    free(reply);
    return sup_resp(code == ERR_HOST_INVALID_PARAM_SYMBOL ? ERR_HOST_INVALID_PARAM_SYMBOL : OMX_REPLY_HOST_NO_PARAM_CONTRACT_RESP);
}

/* the pages of 8 a bundle's groups make: a pg:group gives its control inputs a page (a further page for each 8 past the
 * first, the group's name and the number), the ports in no group one named Controls, the pages in the order their group
 * first appears among the ports */
typedef struct PAGE_T {
    const char *group;          /* the group's node, NULL for the ports in none */
    int chunk;                  /* 0 for the first page of the group */
    int slot[PAGE_SLOTS];       /* indexes into ports->port, -1 for an empty slot */
} page_t;

static int group_eq(const char *a, const char *b)
{
    return (a == NULL && b == NULL) || (a != NULL && b != NULL && !strcmp(a, b));
}

/* the pages, *count of them; NULL with *count -1 when memory ran out */
static page_t *pages_of(const ports_t *ports, int *count)
{
    page_t *page = NULL;
    int n, k, m, pages = 0;

    *count = 0;
    for (n = 0; n < ports->n; n++)
    {
        const port_t *p = &ports->port[n];
        int seen = 0, taken = 0;

        if (!p->input || p->hidden)
            continue;
        for (k = 0; k < n && !seen; k++)
            seen = ports->port[k].input && !ports->port[k].hidden && group_eq(ports->port[k].group, p->group);
        if (seen)
            continue;
        for (k = 0; k < ports->n; k++)
        {
            const port_t *q = &ports->port[k];
            page_t *grown;

            if (!q->input || q->hidden || !group_eq(q->group, p->group))
                continue;
            if (taken % PAGE_SLOTS == 0)
            {
                grown = realloc(page, (pages + 1) * sizeof(*page));
                if (grown == NULL)
                {
                    free(page);
                    *count = -1;
                    return NULL;
                }
                page = grown;
                page[pages].group = p->group;
                page[pages].chunk = taken / PAGE_SLOTS;
                for (m = 0; m < PAGE_SLOTS; m++)
                    page[pages].slot[m] = -1;
                pages++;
            }
            page[pages - 1].slot[taken % PAGE_SLOTS] = k;
            taken++;
        }
    }
    *count = pages;
    return page;
}

/** remote_pages of an LV2 instance: the pages its bundle's groups make; 0 for a bundle that cannot be read;
 * ERR_MEMORY_ALLOCATION when memory ran out while it was read
 *
 * PRE: none.
 * POST: a reply line, or NULL when memory ran out.
 */
char *lv2_remote_pages(int id)
{
    int short_of_memory, count = 0;
    ports_t *ports = ports_of_instance(id, &short_of_memory);
    page_t *page;
    char *reply = NULL;

    if (ports == NULL)
        return sup_resp(short_of_memory ? ERR_MEMORY_ALLOCATION : 0);
    page = pages_of(ports, &count);
    free(page);
    free(ports);
    if (count < 0 || asprintf(&reply, "resp %d", count) < 0)
        return sup_resp(ERR_MEMORY_ALLOCATION);
    OMXC_POST(reply_or_null(reply));
    return reply;
}

/** remote_page_get of an LV2 instance: -902 for a page that is not one; ERR_MEMORY_ALLOCATION when memory ran out while
 * the bundle was read
 *
 * PRE: none.
 * POST: a reply line, or NULL when memory ran out.
 */
char *lv2_remote_page_get(int id, int index)
{
    int short_of_memory, count = 0, k;
    ports_t *ports = ports_of_instance(id, &short_of_memory);
    page_t *page;
    char name[WORD_QUOTED_SIZE], label[WORD_MAX + 16], slots[PAGE_SLOTS * (WORD_MAX + 1) + 1] = "", *reply = NULL;
    const char *title;

    if (ports == NULL)
        return sup_resp(short_of_memory ? ERR_MEMORY_ALLOCATION : ERR_INVALID_OPERATION);
    page = pages_of(ports, &count);
    if (page == NULL || index < 0 || index >= count)
    {
        free(page);
        free(ports);
        return sup_resp(count < 0 ? ERR_MEMORY_ALLOCATION : ERR_INVALID_OPERATION);
    }
    title = page[index].slot[0] >= 0 ? ports->port[page[index].slot[0]].title : NULL;
    if (page[index].group && !title)
        title = first_object(ports->g, page[index].group, NS_CORE "name");
    if (page[index].group && !title)
        title = first_object(ports->g, page[index].group, NS_RDFS "label");
    if (page[index].group && !title)
        title = first_object(ports->g, page[index].group, NS_CORE "symbol");
    if (!title)
        title = page[index].group ? page[index].group : "Controls";
    if (page[index].chunk)
        snprintf(label, sizeof(label), "%s %d", title, page[index].chunk + 1);
    else
        snprintf(label, sizeof(label), "%s", title);
    quoted(name, sizeof(name), label);
    for (k = 0; k < PAGE_SLOTS; k++)
    {
        strcat(slots, k ? " " : "");
        strcat(slots, page[index].slot[k] < 0 ? "-" : ports->port[page[index].slot[k]].symbol);
    }
    if (asprintf(&reply, "resp 0 %d \"\" %s %s", index, name, slots) < 0)
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
    free(page);
    free(ports);
    OMXC_POST(reply_or_null(reply));
    return reply;
}

/* ---------------------------------------------------------------- the file and text properties of a bundle */

/* What omx-clap-host's LV2 adapter presents as the plugin's properties (org.openmixer.properties/1), read from the bundle
 * so that one console path commands an LV2 instance on either worker: every patch:writable lv2:Parameter whose rdfs:range
 * is atom:Path (a path) or atom:String (a string), in the order of their URIs; its lv2:symbol, else the URI's text after
 * the last '#' (else the last '/') with every character outside [A-Za-z0-9_] as '_' and a leading digit prefixed '_'; its
 * rdfs:label, else its URI; readable too when it is patch:readable. mod-host is given them as its patch_set and patch_get
 * of the property's URI. */

#define LV2_PARAMETER LV2_CORE_PREFIX "Parameter"
/* how long a property_get waits for the patch_set line mod-host relays from the plugin's answer to its patch_get. The
 * plugin answers in its next run() and mod-host writes the line from its output thread, so a running instance answers
 * within a few periods; a second is many hundreds of periods at any rate and quantum the daemon is run with, and it is
 * the longest the daemon's dispatch is held for one read. Past it the value cannot be told: -902 */
#define PROPERTY_GET_MS 1000

typedef struct PROPERTY_T {
    const char *uri;            /* the graph's */
    const char *name;           /* the graph's */
    char *symbol;
    int path, readable;
} property_t;

typedef struct PROPERTIES_T {
    const graph_t *g;           /* the graph of their texts, good until another description is read */
    property_t *p;
    int n;
} properties_t;

/** @brief the properties of one answer let go; the description they were read from stays
 * PRE: props is not NULL.
 * POST: none.
 */
static void properties_free(properties_t *props)
{
    OMXC_PRE(props != NULL);
    for (int n = 0; n < props->n; n++)
        free(props->p[n].symbol);
    free(props->p);
    free(props);
}

static char *symbol_of_uri(const char *uri)
{
    const char *tail = strrchr(uri, '#'), *slash = strrchr(uri, '/');
    size_t n, k;
    char *symbol;

    tail = tail ? tail + 1 : slash ? slash + 1 : uri;
    n = strlen(tail);
    symbol = malloc(n + 2);
    if (!symbol)
        return NULL;
    for (k = 0; k < n; k++)
        symbol[k] = (tail[k] >= 'a' && tail[k] <= 'z') || (tail[k] >= 'A' && tail[k] <= 'Z') ||
                    (tail[k] >= '0' && tail[k] <= '9') || tail[k] == '_' ? tail[k] : '_';
    symbol[n] = '\0';
    if (n == 0 || (symbol[0] >= '0' && symbol[0] <= '9'))
    {
        memmove(symbol + 1, symbol, n + 1);
        symbol[0] = '_';
    }
    return symbol;
}

static int by_uri(const void *a, const void *b)
{
    return strcmp(((const property_t *)a)->uri, ((const property_t *)b)->uri);
}

/** the properties of the instance's bundle
 *
 * PRE: none.
 * POST: none: in the order of their URIs; NULL when the bundle's files cannot be found or read, or memory runs out.
 */
static properties_t *properties_of_instance(int id)
{
    int short_of_memory;
    const description_t *d = description_of_instance(id, &short_of_memory);
    const char *plugin;
    const graph_t *g;
    properties_t *props;

    if (!d || !(props = calloc(1, sizeof(*props))))
        return NULL;
    props->g = g = &d->g;
    plugin = d->uri;
    for (int k = first_about(g, plugin); is_about(g, k, plugin); k++)
    {
        const triple_t *t = &g->t[k];
        const char *symbol, *name;
        property_t *grown;
        int path, seen = 0;

        if (t->literal || strcmp(t->p, LV2_PATCH__writable) ||
            !has_object(g, t->o, RDF_TYPE, LV2_PARAMETER))
            continue;
        path = has_object(g, t->o, NS_RDFS "range", LV2_ATOM__Path);
        if (!path && !has_object(g, t->o, NS_RDFS "range", LV2_ATOM__String))
            continue;
        for (int n = 0; n < props->n && !seen; n++)
            seen = !strcmp(props->p[n].uri, t->o);
        if (seen)
            continue;
        grown = realloc(props->p, (props->n + 1) * sizeof(*grown));
        if (!grown)
        {
            properties_free(props);
            return NULL;
        }
        props->p = grown;
        symbol = first_object(g, t->o, LV2_CORE__symbol);
        name = first_object(g, t->o, NS_RDFS "label");
        grown[props->n].uri = t->o;
        grown[props->n].name = name ? name : t->o;
        grown[props->n].symbol = symbol ? strdup(symbol) : symbol_of_uri(t->o);
        grown[props->n].path = path;
        grown[props->n].readable = has_object(g, plugin, LV2_PATCH__readable, t->o);
        if (!grown[props->n].symbol)
        {
            properties_free(props);
            return NULL;
        }
        props->n++;
    }
    qsort(props->p, props->n, sizeof(*props->p), by_uri);
    return props;
}

static const property_t *property_named(const properties_t *props, const char *symbol)
{
    for (int n = 0; n < props->n; n++)
        if (!strcmp(props->p[n].symbol, symbol))
            return &props->p[n];
    return NULL;
}

/* mod-host's answer to a patch verb as the property verb's: its refusal of the URI is the symbol's, a ring with no room
 * for the set is the queue's; a reply that is the daemon's own (the worker was not up, or died on it) as it is */
static char *property_reply(char *reply, int answered, int full)
{
    int code = sup_reply_code(reply);

    if (!answered)
        return reply;
    free(reply);
    if (code >= 0)
        return sup_resp(SUCCESS);
    if (code == ERR_INSTANCE_NON_EXISTS)
        return sup_resp(ERR_INSTANCE_NON_EXISTS);
    if (code == ERR_HOST_INVALID_URI)
        return sup_resp(OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP);
    if (full && code == ERR_MEMORY_ALLOCATION)
        return sup_resp(OMX_REPLY_HOST_PROPERTY_QUEUE_FULL_RESP);
    return sup_resp(ERR_INVALID_OPERATION);
}

/* property_list of an LV2 instance: 0 for a bundle that cannot be read */
char *lv2_property_list(int id)
{
    properties_t *props = properties_of_instance(id);
    char *reply = NULL;

    if (props == NULL)
        return sup_resp(0);
    if (asprintf(&reply, "resp %d", props->n) < 0)
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
    properties_free(props);
    return reply;
}

/** @brief property_info of an LV2 instance: -106 for an index that is no property's
 *
 * PRE: none.
 * POST: a reply line, or NULL when memory ran out.
 */
char *lv2_property_info(int id, int index)
{
    properties_t *props = properties_of_instance(id);
    char name[WORD_QUOTED_SIZE], *reply = NULL;
    const property_t *p;

    if (props == NULL || index < 0 || index >= props->n)
    {
        if (props)
            properties_free(props);
        return sup_resp(OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP);
    }
    p = &props->p[index];
    quoted(name, sizeof(name), p->name);
    if (asprintf(&reply, "resp 0 %s %s %s %s", p->symbol, p->path ? "path" : "string", p->readable ? "rw" : "w", name) < 0)
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
    properties_free(props);
    OMXC_POST(reply_or_null(reply));
    return reply;
}

/** property_set of an LV2 instance: mod-host's patch_set of the property's URI, the value one quoted word. mod-host's
 * reader has no escape for a backslash and none it undoes reliably for a quote, so a value holding either is one its line
 * cannot carry: -108, and mod-host hears nothing. The set mod-host took is the replace-keyed ledger's, by the URI
 *
 * PRE: symbol and value are not NULL.
 * POST: a reply line, or NULL when memory ran out.
 */
char *lv2_property_set(int id, const char *symbol, const char *value)
{
    properties_t *props;
    const property_t *p;
    char *word = NULL, *line = NULL, *reply;
    int answered;

    OMXC_PRE(symbol != NULL && value != NULL);
    props = properties_of_instance(id);
    p = props ? property_named(props, symbol) : NULL;
    if (p == NULL)
        reply = sup_resp(OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP);
    else if (!phd_utf8_valid(value) || (p->path && value[0] != '/') || strpbrk(value, "\"\\"))
        reply = sup_resp(OMX_REPLY_HOST_PROPERTY_VALUE_INVALID_RESP);
    else if (asprintf(&word, "\"%s\"", value) < 0 || asprintf(&line, EFFECT_PATCH_SET, id, p->uri, word) < 0)
    {
        line = NULL;
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
    }
    else
        reply = property_reply(sup_call_keyed(id, line, &answered), answered, 1);
    free(word);
    free(line);
    if (props)
        properties_free(props);
    OMXC_POST(reply_or_null(reply));
    return reply;
}

/** property_get of an LV2 instance: mod-host's patch_get of the property's URI; the plugin answers with a patch:Set, which
 * mod-host writes on its feedback port as "patch_set <instance> <uri> <atom type> <value>", the value to the line's end.
 * A plugin that does not answer within PROPERTY_GET_MS is -902: the value it holds cannot be told
 *
 * PRE: symbol is not NULL.
 * POST: a reply line, or NULL when memory ran out.
 */
char *lv2_property_get(int id, const char *symbol)
{
    properties_t *props;
    const property_t *p;
    char *line = NULL, *prefix = NULL, *seen = NULL, *reply;
    int answered;

    OMXC_PRE(symbol != NULL);
    props = properties_of_instance(id);
    p = props ? property_named(props, symbol) : NULL;
    if (p == NULL)
        reply = sup_resp(OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP);
    else if (!p->readable)
        reply = sup_resp(OMX_REPLY_HOST_PROPERTY_ACCESS_RESP);
    else if (asprintf(&line, EFFECT_PATCH_GET, id, p->uri) < 0 || asprintf(&prefix, EFFECT_PATCH_SET, id, p->uri, "") < 0)
    {
        line = prefix = NULL;
        reply = sup_resp(ERR_MEMORY_ALLOCATION);
    }
    else
    {
        /* mod-host writes no feedback after a data_finish until its controller says output_data_ready; the daemon owns
         * the mod-host session, so it says it for this read, and a console that never acks reads the value back too */
        free(sup_call(id, OUTPUT_DATA_READY));
        reply = sup_call_seen(id, line, prefix, PROPERTY_GET_MS, &answered, &seen);
        if (!answered || sup_reply_code(reply) < 0)
            reply = property_reply(reply, answered, 0);
        else if (!seen)
        {
            free(reply);
            reply = sup_resp(ERR_INVALID_OPERATION);
        }
        else
        {
            const char *type = seen + strlen(prefix), *value = strchr(type, ' ');

            free(reply);
            reply = sup_resp_word(value ? value + 1 : type + strlen(type));
            if (!reply)
                reply = sup_resp(ERR_MEMORY_ALLOCATION);
        }
    }
    free(line);
    free(prefix);
    free(seen);
    if (props)
        properties_free(props);
    OMXC_POST(reply_or_null(reply));
    return reply;
}

/* ---------------------------------------------------------------- which worker runs a plugin */

typedef struct PICK_T {
    char *uri;
    conf_word_t worker;
} pick_t;

static pick_t *g_pick;
static int g_npick;
static const char *picked(const char *uri)
{
    int n;

    for (n = 0; n < g_npick; n++)
        if (!strcmp(g_pick[n].uri, uri))
            return g_pick[n].worker;
    return NULL;
}

static const char *worker_in_force(const conf_t *conf, const char *uri)
{
    const char *pick = picked(uri);

    return pick ? pick : conf->lv2_worker;
}

const char *lv2_route(const conf_t *conf, const char *uri)
{
    const char *worker = worker_in_force(conf, uri);

    if (!strcmp(worker, PHD_LV2_WORKER_CLAP_HOST))
        return PHD_FORMAT_LV2_CLAP;
    return NULL;
}

int lv2_worker_pick(const char *uri, const char *worker)
{
    const char *kept;
    int n, rc = -1;

    OMXC_PRE(uri != NULL && worker != NULL);
    if (strcmp(worker, PHD_WORD_NONE) && (!conf_lv2_worker_valid(worker) || strlen(worker) >= CONF_SIZE_WORD))
        goto done;
    for (n = 0; n < g_npick; n++)
        if (!strcmp(g_pick[n].uri, uri))
            break;
    if (!strcmp(worker, PHD_WORD_NONE))
    {
        if (n < g_npick)
        {
            free(g_pick[n].uri);
            g_pick[n] = g_pick[--g_npick];
        }
        rc = 0;
        goto done;
    }
    if (n == g_npick)
    {
        pick_t *grown = realloc(g_pick, (g_npick + 1) * sizeof(*g_pick));
        char *copy;

        /* no memory for one more: the table keeps what it holds and this override is refused */
        if (grown == NULL)
            goto done;
        g_pick = grown;
        copy = strdup(uri);
        if (copy == NULL)
            goto done;
        g_pick[n].uri = copy;
        g_npick++;
    }
    snprintf(g_pick[n].worker, sizeof(g_pick[n].worker), "%s", worker);
    rc = 0;
done:
    kept = picked(uri);
    OMXC_POST(rc != 0 || (strcmp(worker, PHD_WORD_NONE) ? kept != NULL && !strcmp(kept, worker) : kept == NULL));
    return rc;
}

/* the adapter answers its refusal "resp <code> <hosting code> [<what it names> ...]": the rest of the line after the
 * code, whole (omx-clap-core names the required features it does not offer after hosting.features.missing), its line
 * end and trailing blanks left out; PHD_WORD_NONE when there is none. A rest longer than the buffer keeps its whole words
 * that fit, never a word cut */
void lv2_refusal_reason(const char *reply, char *buf, size_t size)
{
    const char *at = reply;
    size_t len;
    int word;

    OMXC_PRE(reply != NULL && buf != NULL && size > 0);
    snprintf(buf, size, "%s", PHD_WORD_NONE);
    for (word = 0; word < 2; word++)
    {
        at += strspn(at, " \t");
        at += strcspn(at, " \t\r\n");
    }
    at += strspn(at, " \t");
    len = strcspn(at, "\r\n");
    while (len > 0 && (at[len - 1] == ' ' || at[len - 1] == '\t'))
        len--;
    /* too long for the buffer: back to the end of the last whole word that fits */
    while (len >= size)
    {
        while (len > 0 && at[len - 1] != ' ' && at[len - 1] != '\t')
            len--;
        while (len > 0 && (at[len - 1] == ' ' || at[len - 1] == '\t'))
            len--;
    }
    if (len > 0 && len < size)
        snprintf(buf, size, "%.*s", (int)len, at);
}
