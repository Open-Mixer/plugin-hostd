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
#include <limits.h>
#include <sys/stat.h>
#include <stdio.h>
#include <string.h>

#include <plugin-hostd-protocol/errors.h>
#include <plugin-hostd-protocol/surface.h>
#include <omx-contract/check.h>

#include "formats.h"
#include "pins.h"
#include "words.h"
#include "uri_prefix.h"


static const char *clap_worker(const conf_t *conf)
{
    return conf->clap_host;
}

static const char *lv2_worker_program(const conf_t *conf)
{
    return conf->mod_host;
}

static const char *lv2_search(const conf_t *conf)
{
    return conf->lv2_path;
}

static const char *clap_declared(const conf_t *conf)
{
    return conf->clap_path;
}

/* clap_declared is also .search: an add never searches (it is given the plugin's own path), but the worker's own
 * preset-discovery does, over CLAP_PATH (the clap/entry.h rule); a plugin pinned outside the default (Zynthian's
 * Surge XT, at /usr/local/lib/clap) still browses its presets once the worker is started with CLAP_PATH set to
 * conf->clap_path, which a site's clap_path setting or $CLAP_PATH can hold that directory in */

/* A .clap that is a directory (Cardinal, Ildaeil) is a bundle whose one object the host loads: the one regular .clap file
 * in it, else the one .so. Fills `object` with its name; 0, or -1 when there is none or not exactly one. */
static int bundle_object(const char *dir, char *object, size_t size)
{
    DIR *handle = opendir(dir);
    struct dirent *entry;
    char clap[NAME_MAX + 1] = "", so[NAME_MAX + 1] = "";
    unsigned n_clap = 0, n_so = 0;

    if (!handle)
        return -1;
    while ((entry = readdir(handle)) != NULL)
    {
        const size_t n = strlen(entry->d_name);
        const int is_clap = n > 5 && !strcmp(entry->d_name + n - 5, ".clap");
        const int is_so = n > 3 && !strcmp(entry->d_name + n - 3, ".so");
        char path[PATH_MAX];
        struct stat st;

        if ((!is_clap && !is_so) || snprintf(path, sizeof(path), "%s/%s", dir, entry->d_name) >= (int)sizeof(path) ||
            stat(path, &st) != 0 || !S_ISREG(st.st_mode))
            continue;
        if (is_clap && n_clap++ == 0)
            snprintf(clap, sizeof(clap), "%s", entry->d_name);
        else if (is_so && n_so++ == 0)
            snprintf(so, sizeof(so), "%s", entry->d_name);
    }
    closedir(handle);
    if (n_clap != 1 && !(n_clap == 0 && n_so == 1))
        return -1;
    return snprintf(object, size, "%s", n_clap ? clap : so) >= (int)size ? -1 : 0;
}

/* clap:<path>#<id>: the .clap file is what a host loads, and a pin holds the files beside it that it names. The address
 * is read by the protocol's codec (phd_clap_address_parse: the path decoded, the id after the last '#'). */
int clap_pin_collect(const char *uri, const char *search, char *root, size_t size, names_t *files)
{
    char path[PATH_MAX], *slash;
    const char *id;

    (void)search;
    OMXC_PRE(uri != NULL && root != NULL && size > 0 && files != NULL);
    if (phd_clap_address_parse(uri, path, sizeof(path), &id) != 0)
        return pin_refuse(uri, uri, "is not a percent-encoded path");
    slash = strrchr(path, '/');
    if (!slash)
        return pin_refuse(uri, path, "is not a path");
    /* the pin holds the file name as one word, percent-encoded (PHD_PIN_PATH_ESCAPE) whether the uri wrote it encoded or
     * as it is ("Surge XT.clap" is Surge%20XT.clap); the directory is the one the host opens */
    {
        char name[PATH_MAX], word[PATH_MAX * 3];

        snprintf(name, sizeof(name), "%s", slash + 1);
        if (phd_pin_path_encode(name, word, sizeof(word)) != 0)
            return pin_refuse(uri, slash + 1, "is not a percent-encoded file name");
        *slash = '\0';
        if ((size_t)snprintf(root, size, "%s", path) >= size)
            return pin_refuse(uri, path, "is not a percent-encoded path");
        {
            /* a directory bundle: the pin holds the object inside it, as <bundle>/<object> */
            char dir[PATH_MAX * 2], object[NAME_MAX + 1], oword[PATH_MAX * 3];
            struct stat st;

            if (snprintf(dir, sizeof(dir), "%s/%s", root, name) < (int)sizeof(dir) && stat(dir, &st) == 0 &&
                S_ISDIR(st.st_mode))
            {
                if (bundle_object(dir, object, sizeof(object)) != 0)
                    return pin_refuse(uri, name, "is a directory without exactly one .clap or .so file in it");
                if (phd_pin_path_encode(object, oword, sizeof(oword)) != 0 ||
                    snprintf(dir, sizeof(dir), "%s/%s", word, oword) >= (int)sizeof(dir))
                    return pin_refuse(uri, object, "is not a percent-encoded file name");
                return names_add(files, dir) != 0 ? ERR_MEMORY_ALLOCATION : SUCCESS;
            }
        }
        if (names_add(files, word) != 0)
            return ERR_MEMORY_ALLOCATION;
        return SUCCESS;
    }
}

/* the .clap file of an address, its path decoded by the protocol's codec; an absolute path only */
int clap_binary(const char *uri, const char *search, char *path, size_t size)
{
    const char *id;

    (void)search;
    OMXC_PRE(uri != NULL && path != NULL && size > 0);
    return phd_clap_address_parse(uri, path, size, &id) == 0 && path[0] == '/' ? 0 : -1;
}

/* the worker's word: the address with its path decoded and its id (phd_clap_address_plain), an absolute path only */
int clap_plain_target(const char *uri, char *out, size_t size)
{
    char path[PATH_MAX];

    OMXC_PRE(uri != NULL && out != NULL && size > 0);
    if (clap_binary(uri, NULL, path, sizeof(path)) != 0)
        return -1;
    return phd_clap_address_plain(uri, out, size);
}

/** @brief the word a worker is given for a plugin
 *
 * The worker opens the path it is given: the percent-encoded form is this daemon's, one word in a pin and on the
 * controller's line, and its other names are not the worker's to guess (a file may be named a%20b.clap). The path goes as
 * the one word words_write writes, which the worker's reader (strarr_split) reads back. A path no line can hold (a line
 * end in it) goes as the uri is written, and the worker answers for it.
 *
 * PRE: uri and out are not NULL; size is not 0.
 * POST: out is a word, cut at size only when it is the uri as written.
 */
static void clap_worker_word(const char *uri, char *out, size_t size)
{
    char plain[PATH_MAX + 512];

    OMXC_PRE(uri != NULL && out != NULL && size > 0);
    if (clap_plain_target(uri, plain, sizeof(plain)) != 0 || strpbrk(plain, "\n\r") || words_write(plain, out, size) >= size)
        snprintf(out, size, "%s", uri);
    OMXC_POST(*out != '\0' || !*uri);
}

/* The built-in rows, in the order of PHD_FORMATS. */
static const format_t g_builtin[] = {
    {
        .name = PHD_FORMAT_LV2,
        .prefix = LV2_PREFIX,
        .strip_prefix = 1,
        .fallback = 1,
        .worker = lv2_worker_program,
        .search = lv2_search,
        .declared = lv2_search,
        .world_env = "LV2_PATH",
        .narrow_world = lv2_narrow_world,
        .pin_collect = lv2_pin_collect,
        .binary = lv2_binary,
        .pin_text = lv2_pin_text,
        .route = lv2_route,
        .layout_check = 0,
        .pinned_own_only = 1,
        .native_instance_verbs = 0,
        .param_info = lv2_param_info,
        .remote_pages = lv2_remote_pages,
        .remote_page_get = lv2_remote_page_get,
        .property_list = lv2_property_list,
        .property_info = lv2_property_info,
        .property_get = lv2_property_get,
        .property_set = lv2_property_set,
    },
    {
        .name = PHD_FORMAT_CLAP,
        .prefix = PHD_CLAP_URI_PREFIX,
        .strip_prefix = 0,
        .fallback = 0,
        .worker = clap_worker,
        .search = clap_declared,
        .declared = clap_declared,
        .world_env = "CLAP_PATH",
        .pin_collect = clap_pin_collect,
        .binary = clap_binary,
        .worker_word = clap_worker_word,
        .layout_check = 1,
        .pinned_own_only = 0,
        .native_instance_verbs = 1,
        .native_chain = 1,
        .thread_pool = 1,
    },
    /* LV2 plugins through omx-clap-host's adapter. What differs from the lv2 row: the worker is clap_host, it takes the uri with
     * its lv2: prefix (a bare uri would be nobody's), it answers the instance verbs from the plugin, and an instantiation
     * error of its add is the adapter's refusal. What does not: the adapter opens the bundle through the LV2 world, so the pin
     * holds only in a world narrowed to the plugin's bundle (pinned_own_only, narrow_world, world_env, pin_collect), and the
     * layout is not checked: the pin of an LV2 plugin is the layout of its ports, which is not the layout of the CLAP
     * parameters the adapter presents, so a pin_expect would refuse every pin plugin-qualify wrote. The adapter walks
     * LV2_PATH at every add, so a chain's or a pool's world grows by the member that joins (world_grows), where mod-host
     * loads its world once at its start. */
    {
        .name = PHD_FORMAT_LV2_CLAP,
        .routed = 1,
        .strip_prefix = 0,
        .worker_prefix = LV2_PREFIX,
        .worker = clap_worker,
        .search = lv2_search,
        .declared = lv2_search,
        .world_env = "LV2_PATH",
        .narrow_world = lv2_narrow_world,
        .pin_collect = lv2_pin_collect,
        .binary = lv2_binary,
        .pin_text = lv2_pin_text,
        .layout_check = 0,
        .pinned_own_only = 1,
        .world_grows = 1,
        .native_instance_verbs = 1,
        .adapter = 1,
        .native_chain = 1,
        .thread_pool = 1,
    },
};

static format_t g_format[FORMATS_MAX];
static int g_count;

static void builtin(void)
{
    size_t n;

    if (g_count)
        return;
    for (n = 0; n < sizeof(g_builtin) / sizeof(g_builtin[0]); n++)
        g_format[g_count++] = g_builtin[n];
}

static int reject(const format_t *f, const char *why)
{
    fprintf(stderr, "plugin-hostd: format %s: %s\n", f->name ? f->name : "(no name)", why);
    return -1;
}

int formats_register(const format_t *f)
{
    int n;

    builtin();
    if (!f->name || !*f->name || !strcmp(f->name, PHD_FORMAT_ANY) || !strcmp(f->name, PHD_WORD_ALL) ||
        !strcmp(f->name, PHD_WORD_NONE))
        return reject(f, "has no name, or one that a verb reads as a word of its own");
    if (g_count == FORMATS_MAX)
        return reject(f, "the table is full");
    if (!f->worker)
        return reject(f, "has no worker program");
    if (!f->pin_collect)
        return reject(f, "has no pin_collect: it does not say which files a pin holds");
    if (!f->prefix && !f->fallback && !f->routed)
        return reject(f, "has no prefix, is not the fallback and is not routed to: no uri could reach it");
    if (f->routed && (f->prefix || f->fallback))
        return reject(f, "is routed to and also claims uris by itself: a uri would reach it two ways");
    if (f->worker_prefix && !*f->worker_prefix)
        return reject(f, "has an empty worker_prefix");
    if (f->prefix && !*f->prefix)
        return reject(f, "has an empty prefix");
    if (f->narrow_world && !f->world_env)
        return reject(f, "narrows its world but names no world_env to carry it");
    if (f->world_grows && (!f->pinned_own_only || !f->narrow_world))
        return reject(f, "grows a shared worker's world but narrows no world to the plugins of its worker");
    if (!f->native_instance_verbs && !f->param_info)
        return reject(f, "does not answer the instance verbs and has no param_info for the daemon to answer with");
    for (n = 0; n < g_count; n++)
    {
        if (!strcmp(g_format[n].name, f->name))
            return reject(f, "is already in the table");
        if (f->fallback && g_format[n].fallback)
            return reject(f, "is a second fallback");
        if (f->prefix && g_format[n].prefix &&
            (!strncmp(f->prefix, g_format[n].prefix, strlen(g_format[n].prefix)) ||
             !strncmp(f->prefix, g_format[n].prefix, strlen(f->prefix))))
            return reject(f, "has a prefix another row's prefix starts with, or the other way round");
    }
    g_format[g_count] = *f;
    return g_count++;
}

int formats_count(void)
{
    builtin();
    return g_count;
}

const format_t *format_at(int index)
{
    builtin();
    return index >= 0 && index < g_count ? &g_format[index] : NULL;
}

int format_by_name(const char *name)
{
    int n;

    builtin();
    for (n = 0; n < g_count; n++)
        if (!strcmp(g_format[n].name, name))
            return n;
    return -1;
}

int format_of_uri(const char *uri, const char **worker_uri)
{
    const char *rest = NULL;
    int n, found = -1;

    OMXC_PRE(uri != NULL);
    builtin();
    for (n = 0; n < g_count && !rest; n++)
    {
        const format_t *f = &g_format[n];

        /* a format whose worker is given the uri whole has an address after its prefix, not a uri of its own */
        if (f->prefix)
            rest = f->strip_prefix ? uri_after_prefix(uri, f->prefix) : strncmp(uri, f->prefix, strlen(f->prefix)) ? NULL : uri;
        if (rest || f->fallback)
            found = n;
    }
    if (worker_uri)
        *worker_uri = rest ? rest : uri;
    OMXC_POST(found < g_count && (!worker_uri || (*worker_uri >= uri && *worker_uri <= uri + strlen(uri))));
    return found;
}

int format_route(const conf_t *conf, int format, const char *uri)
{
    const format_t *f = format_at(format);
    const char *name = f && f->route ? f->route(conf, uri) : NULL;

    return name ? format_by_name(name) : format;
}
