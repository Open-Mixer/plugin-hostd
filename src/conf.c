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

#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <arpa/inet.h>
#include <omx-contract/check.h>

#include "conf.h"
#include "home.h"

/** the invariant of conf_t, called at the end of every function here that writes the settings
 * PRE: conf is not NULL.
 * POST: every string setting holds its NUL within its size. */
static void conf_invariant(const conf_t *conf)
{
    int terminated = 1;

    OMXC_PRE(conf != NULL);
#define X(key, size, def, env, meaning) terminated = terminated && memchr(conf->key, '\0', sizeof(conf->key)) != NULL;
    PHD_CONF_STRINGS(X)
#undef X
    OMXC_INVARIANT(terminated);
    OMXC_POST(terminated);
}

void conf_defaults(conf_t *conf)
{
    const char *env;

    OMXC_PRE(conf != NULL);
    memset(conf, 0, sizeof(*conf));
#define X(key, size, def, envname, meaning) \
    env = *(envname) ? getenv(envname) : NULL; \
    snprintf(conf->key, sizeof(conf->key), "%s", env && *env ? env : def);
    PHD_CONF_STRINGS(X)
#undef X
#define X(key, def, unit, meaning) conf->key = def;
    PHD_CONF_INTS(X)
#undef X
    /* CLAP's own rule (search_paths.h): $CLAP_PATH is searched before the rest, not instead of it */
    env = getenv("CLAP_PATH");
    if (env && *env)
        snprintf(conf->clap_path, sizeof(conf->clap_path), "%s:%s", env, PHD_DEFAULT_CLAP_PATH);
    conf_invariant(conf);
    OMXC_POST(memchr(conf->from_file, 1, sizeof(conf->from_file)) == NULL);
}

const char *conf_source(const conf_t *conf, enum conf_string_key key)
{
    static const char *const envname[CONF_STRINGS_N] = {
#define X(name, size, def, env, meaning) env,
        PHD_CONF_STRINGS(X)
#undef X
    };
    const char *name, *value;

    if ((int)key < 0 || key >= CONF_STRINGS_N)
        return "default";
    name = key == CONF_STRING_clap_path ? "CLAP_PATH" : envname[key];
    if (conf->from_file[key])
        return "file";
    value = *name ? getenv(name) : NULL;
    return value && *value ? "env" : "default";
}

/** lv2_path with each "~" or "~/..." folder under $HOME (home_entry), as the CLAP list's are on first use (pins.c): the
 * declared default names lilv's ~/.lv2, and the bundle search opens a folder as written. Without a $HOME the folder stays
 * as written, which no search finds.
 * PRE: list is a NUL-terminated string within its size bytes, size > 0.
 * POST: 0 and list holds the expanded list (unchanged with no $HOME), or -1 when it does not fit and list is unchanged. */
static int expand_home(char *list, size_t size)
{
    const char *c = list;
    char out[sizeof(((conf_t *)0)->lv2_path)];
    size_t used = 0;
    int rc = 0;

    OMXC_PRE(list != NULL && size > 0);
    if (!home_dir())
        goto done;
    while (*c && rc == 0)
    {
        size_t n = strcspn(c, ":");
        int made = home_entry(out + used, sizeof(out) - used, c, n);

        if (made < 0)
        {
            rc = -1;
            break;
        }
        used += (size_t)made;
        c += n;
        if (*c == ':')
        {
            if (used + 1 >= sizeof(out))
                rc = -1;
            else
                out[used++] = ':';
            c++;
        }
    }
    if (rc == 0 && used >= size)
        rc = -1;
    if (rc == 0)
    {
        out[used] = '\0';
        memcpy(list, out, used + 1);
    }
done:
    OMXC_POST((rc == 0 || rc == -1) && strlen(list) < size);
    return rc;
}

int conf_merge_extra(conf_t *conf)
{
    size_t have;
    int rc = 0;

    OMXC_PRE(conf != NULL);
    have = strlen(conf->lv2_path);

    if (*conf->lv2_extra)
    {
        if (have + 1 + strlen(conf->lv2_extra) >= sizeof(conf->lv2_path))
        {
            fprintf(stderr, "lv2_path and lv2_extra together are longer than %zu\n", sizeof(conf->lv2_path) - 1);
            rc = -1;
            goto done;
        }
        snprintf(conf->lv2_path + have, sizeof(conf->lv2_path) - have, "%s%s", have ? ":" : "", conf->lv2_extra);
    }
    if (expand_home(conf->lv2_path, sizeof(conf->lv2_path)) != 0)
    {
        fprintf(stderr, "lv2_path with its ~ folders expanded is longer than %zu\n", sizeof(conf->lv2_path) - 1);
        rc = -1;
    }
done:
    conf_invariant(conf);
    OMXC_POST((rc == 0 || rc == -1) && strlen(conf->lv2_path) < sizeof(conf->lv2_path));
    return rc;
}

static int set_string(char *dest, size_t size, const char *value)
{
    if (strlen(value) >= size)
        return -1;
    strcpy(dest, value);
    return 0;
}

/* an integer setting: a whole number and nothing else, never what atoi makes of a word; 0, or -1 with *out untouched */
static int whole_number(const char *value, int *out)
{
    char *end;
    long v;

    errno = 0;
    v = strtol(value, &end, 10);
    if (!*value || *end || errno || v < INT_MIN || v > INT_MAX)
        return -1;
    *out = (int)v;
    return 0;
}

/** sets one setting of the file by its name
 * PRE: conf, key and value are not NULL, key and value NUL-terminated.
 * POST: 0 with the setting set, or -1 for a name no row declares, a string that does not fit or a word that is no whole
 *       number, that setting then keeping its value; the invariant of conf_t holds. */
static int set_key(conf_t *conf, const char *key, const char *value)
{
    int rc = -1;

    OMXC_PRE(conf != NULL && key != NULL && value != NULL);
#define X(name, size, def, env, meaning) \
    if (!strcmp(key, #name)) \
    { \
        conf->from_file[CONF_STRING_##name] = 1; \
        rc = set_string(conf->name, sizeof(conf->name), value); \
        goto done; \
    }
    PHD_CONF_STRINGS(X)
#undef X
#define X(name, def, unit, meaning) \
    if (!strcmp(key, #name)) \
    { \
        rc = whole_number(value, &conf->name); \
        goto done; \
    }
    PHD_CONF_INTS(X)
#undef X
done:
    conf_invariant(conf);
    OMXC_POST(rc == 0 || rc == -1);
    return rc;
}

int conf_load(conf_t *conf, const char *path, int required)
{
    char line[PATH_MAX * 2 + 64];
    FILE *file = fopen(path, "r");
    int lineno = 0;

    if (!file)
    {
        if (required)
            fprintf(stderr, "can't open %s\n", path);
        return required ? -1 : 0;
    }
    while (fgets(line, sizeof(line), file))
    {
        char *key = line, *value, *end;

        lineno++;
        /* a line the buffer cannot hold is refused whole: fgets would hand its tail back as a line of its own */
        if (!strchr(line, '\n') && !feof(file))
        {
            fprintf(stderr, "%s:%d: line longer than %zu bytes\n", path, lineno, sizeof(line) - 2);
            fclose(file);
            return -1;
        }
        while (*key == ' ' || *key == '\t')
            key++;
        if (*key == '#' || *key == '\n' || *key == '\0')
            continue;
        value = key;
        while (*value && *value != ' ' && *value != '\t' && *value != '\n')
            value++;
        if (*value)
            *value++ = '\0';
        while (*value == ' ' || *value == '\t')
            value++;
        end = value + strlen(value);
        while (end > value && (end[-1] == '\n' || end[-1] == ' ' || end[-1] == '\t'))
            *--end = '\0';
        if (set_key(conf, key, value) != 0)
        {
            fprintf(stderr, "%s:%d: bad setting '%s'\n", path, lineno, key);
            fclose(file);
            return -1;
        }
    }
    fclose(file);
    return 0;
}

int conf_check(const conf_t *conf)
{
    int ok = 0;

#define X(id, name, meaning) ok |= !strcmp(conf->pin_mode, name);
    PHD_PIN_MODES(X)
#undef X
    if (!ok)
    {
        fprintf(stderr, "pin_mode '%s' is not one of:", conf->pin_mode);
#define X(id, name, meaning) fprintf(stderr, " %s", name);
        PHD_PIN_MODES(X)
#undef X
        fprintf(stderr, "\n");
        return -1;
    }
    ok = 0;
#define X(id, name, meaning) ok |= !strcmp(conf->ask_unknown, name);
    PHD_ASK_UNKNOWN_MODES(X)
#undef X
    if (!ok)
    {
        fprintf(stderr, "ask_unknown '%s' is not one of:", conf->ask_unknown);
#define X(id, name, meaning) fprintf(stderr, " %s", name);
        PHD_ASK_UNKNOWN_MODES(X)
#undef X
        fprintf(stderr, "\n");
        return -1;
    }
    ok = 0;
    if (!conf_lv2_worker_valid(conf->lv2_worker))
    {
        fprintf(stderr, "lv2_worker '%s' is not one of:", conf->lv2_worker);
        conf_lv2_workers_print(stderr);
        fprintf(stderr, "\n");
        return -1;
    }
    ok = 0;
#define X(id, name, meaning) ok |= !strcmp(conf->placement, name);
    PHD_CORE_PLACEMENTS(X)
#undef X
    if (!ok)
    {
        fprintf(stderr, "placement '%s' is not one of:", conf->placement);
#define X(id, name, meaning) fprintf(stderr, " %s", name);
        PHD_CORE_PLACEMENTS(X)
#undef X
        fprintf(stderr, "\n");
        return -1;
    }
    {
        struct in_addr address;

        if (inet_pton(AF_INET, conf->bind_address, &address) != 1)
        {
            fprintf(stderr, "bind_address '%s' is not an IPv4 address\n", conf->bind_address);
            return -1;
        }
    }
    if (strpbrk(conf->host_class, " \t"))
    {
        fprintf(stderr, "host_class '%s' holds white space\n", conf->host_class);
        return -1;
    }
    if (conf->history_window_s < 0 || conf->history_save_s < 0 || conf->history_regroup_s < 0)
    {
        fprintf(stderr, "history_window_s, history_save_s and history_regroup_s are not negative\n");
        return -1;
    }
    return 0;
}

int conf_pins_first_use(const conf_t *conf)
{
    return !strcmp(conf->pin_mode, PHD_PIN_MODE_FIRST_USE);
}

int conf_spread(const conf_t *conf)
{
    return !strcmp(conf->placement, PHD_CORE_PLACEMENT_SPREAD);
}

