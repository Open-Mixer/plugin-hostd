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

/* the plugin folders of the JACK server's own service (server_env.h) */

#include <ctype.h>
#include <dirent.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <omx-contract/check.h>

#include "claim.h"
#include "proc.h"
#include "server_env.h"

#define NAMED_AS_JACK "jack:"                           /* claim_server's word for a server that is jackd's */
#define JACK_SERVER_ENV "JACK_DEFAULT_SERVER"           /* what jackd takes its name from with no -n */
#define JACK_SERVER_DEFAULT "default"
#define JACKD_ARGUMENT_OPTIONS "dXIPLltnpCc"            /* jackd's short options that take a value (common/Jackdmp.cpp) */
#define PROC_FILE_MAX (256 * 1024)                      /* a command line or an environment longer than this is not read */
#define LOOKS_AT_START 100
#define LOOK_NS 10000000L

static const char *const g_taken[] = { "LV2_PATH", "CLAP_PATH" };
#define TAKEN (sizeof(g_taken) / sizeof(g_taken[0]))

/** One file of a process, a list of strings each with its NUL. PRE: pid is a directory of /proc and name is not NULL.
 * POST: the file with one more NUL behind it and its size, the caller's to free; NULL when it cannot be read whole. */
static char *strings_of(const char *pid, const char *name, size_t *size)
{
    char *text = malloc(PROC_FILE_MAX);
    ssize_t n = -1;

    OMXC_PRE(pid != NULL && name != NULL && size != NULL);
    if (text && (n = proc_file((pid_t)atoi(pid), name, text, PROC_FILE_MAX)) < 0)
    {
        free(text);
        text = NULL;
    }
    *size = n > 0 ? (size_t)n : 0;
    OMXC_POST(!text || text[*size] == '\0');
    return text;
}

/** The string behind `at` in a list of strings_of. PRE: at is a string of the list that ends at end. POST: it, or NULL
 * behind the last. */
static const char *next_string(const char *at, const char *end)
{
    OMXC_PRE(at != NULL && at < end);
    at += strlen(at) + 1;
    OMXC_POST(at <= end + 1);
    return at < end ? at : NULL;
}

/** A variable of a process's environment. PRE: env is a list of size bytes. POST: its value inside env, or NULL. */
static const char *env_value(const char *env, size_t size, const char *name)
{
    const char *at = size ? env : NULL;
    size_t n;

    OMXC_PRE(env != NULL && name != NULL && *name != '\0');
    n = strlen(name);
    while (at && (strncmp(at, name, n) != 0 || at[n] != '='))
        at = next_string(at, env + size);
    OMXC_POST(!at || at[n] == '=');
    return at ? at + n + 1 : NULL;
}

/** The name a jackd was started with: -n or --name, before the driver, whose own options come after it and are not the
 * server's. PRE: args is a command line of size bytes. POST: the name inside args, or NULL with none. */
static const char *name_option(const char *args, size_t size)
{
    const char *end = args + size, *at, *name = NULL, *o;

    OMXC_PRE(args != NULL);
    for (at = size ? next_string(args, end) : NULL; at; at = at ? next_string(at, end) : NULL)
    {
        if (!strncmp(at, "--driver", 8))
            break;
        if (!strncmp(at, "--name=", 7))
            name = at + 7;
        else if (!strcmp(at, "--name"))
            name = at = next_string(at, end);
        if (!at || at[0] != '-' || at[1] == '-')
            continue;
        /* several short options in one word; the first that takes a value has the rest of the word, or the next word */
        for (o = at + 1; *o && !strchr(JACKD_ARGUMENT_OPTIONS, *o); o++)
            ;
        if (*o == 'd')
            break;
        if (*o && !o[1])
            at = next_string(at, end);
        if (*o == 'n')
            name = o[1] ? o + 1 : at;
    }
    OMXC_POST(!name || (name > args && name < end));
    return name;
}

/** Whether a process is a JACK server of this user in this pid namespace. PRE: pid is a directory of /proc.
 * POST: 1 or 0; 0 for one whose namespace cannot be read. */
static int is_jackd(const char *pid)
{
    char path[PATH_MAX], comm[32] = "";
    struct stat owner, ours, its;
    FILE *f;
    int here;

    OMXC_PRE(pid != NULL && isdigit((unsigned char)*pid));
    snprintf(path, sizeof(path), "/proc/%s/comm", pid);
    if ((f = fopen(path, "re")) == NULL)
        return 0;
    if (!fgets(comm, sizeof(comm), f))
        comm[0] = '\0';
    fclose(f);
    comm[strcspn(comm, "\n")] = '\0';
    if (strcmp(comm, "jackd") != 0 && strcmp(comm, "jackdbus") != 0)
        return 0;
    snprintf(path, sizeof(path), "/proc/%s", pid);
    if (stat(path, &owner) != 0 || owner.st_uid != geteuid())
        return 0;
    snprintf(path, sizeof(path), "/proc/%s/ns/pid", pid);
    here = stat(path, &its) == 0 && stat("/proc/self/ns/pid", &ours) == 0 && its.st_ino == ours.st_ino && its.st_dev == ours.st_dev;
    OMXC_POST(!here || owner.st_uid == geteuid());
    return here;
}

/** The environment of the server of this name. PRE: name is not NULL. POST: as strings_of gives it, or NULL when no such
 * server runs. */
static char *server_env(const char *name, size_t *size)
{
    DIR *d;
    struct dirent *e;
    char *env = NULL;

    OMXC_PRE(name != NULL && size != NULL);
    if ((d = opendir("/proc")) == NULL)
        return NULL;
    while (!env && (e = readdir(d)) != NULL)
    {
        const char *its;
        size_t n;
        char *args;

        if (!isdigit((unsigned char)e->d_name[0]) || !is_jackd(e->d_name) || (env = strings_of(e->d_name, "environ", size)) == NULL)
            continue;
        args = strings_of(e->d_name, "cmdline", &n);
        its = args ? name_option(args, n) : NULL;
        if (!its)
            its = env_value(env, *size, JACK_SERVER_ENV);
        if (strcmp(its ? its : JACK_SERVER_DEFAULT, name) != 0)
        {
            free(env);
            env = NULL;
        }
        free(args);
    }
    closedir(d);
    OMXC_POST(!env || env[*size] == '\0');
    return env;
}

void server_env_take(void)
{
    const struct timespec look = { 0, LOOK_NS };
    char server[PATH_MAX + 32], *env = NULL;
    const char *value;
    int shared, k, wanted = 0;
    size_t n, size = 0;
    static int asked;

    OMXC_PRE(!asked);
    asked = 1;
    for (n = 0; n < TAKEN; n++)
        wanted += getenv(g_taken[n]) == NULL;
    if (!wanted || claim_server(server, sizeof(server), &shared) != 0 || strncmp(server, NAMED_AS_JACK, strlen(NAMED_AS_JACK)) != 0)
        return;
    /* a service started right after the server's may be there before the server's program is */
    for (k = 0; !(env = server_env(server + strlen(NAMED_AS_JACK), &size)) && getppid() == 1 && k < LOOKS_AT_START; k++)
        nanosleep(&look, NULL);
    for (n = 0; env && n < TAKEN; n++)
        if (!getenv(g_taken[n]) && (value = env_value(env, size, g_taken[n])) != NULL && *value && setenv(g_taken[n], value, 0) == 0)
            fprintf(stderr, "plugin-hostd: %s is the JACK server's: %s\n", g_taken[n], value);
    free(env);
    OMXC_POST(n == 0 || n == TAKEN);
}
