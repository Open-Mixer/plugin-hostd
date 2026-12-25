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

/* the installed versions of the packages this daemon runs against, held to the ones it needs (floors.h) */

#include <ctype.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <omx-contract/check.h>

#include "floor_rows.h"
#include "floors.h"
#include "proc.h"

#define ROWS ((int)(sizeof(g_floor_rows) / sizeof(g_floor_rows[0])))
#define REFUSED 78          /* EX_CONFIG, as the daemon's other refusals of its surroundings */
#define ASK_MS 10000        /* a bound for a package manager that hangs, not a time one takes */
#define VERSION_MAX_LEN 64

/* a package manager and its question: each answers "<name> <status> <version>" a line, for the names it knows */
static const struct manager { const char *argv[4]; int deb; } g_managers[] = {
    { { "dpkg-query", "-W", "-f", "${Package} ${db:Status-Status} ${Version}\\n" }, 1 },
    { { "rpm", "-q", "--qf", "%{NAME} installed %{VERSION}\\n" }, 0 },
};
#define MANAGERS ((int)(sizeof(g_managers) / sizeof(g_managers[0])))

/** the row's package as this manager names it.
 * PRE: 0 <= row < ROWS.
 * POST: a non-empty name. */
static const char *package_name(const struct manager *m, int row)
{
    const char *name;

    OMXC_PRE(m != NULL && row >= 0 && row < ROWS);
    name = m->deb ? g_floor_rows[row].deb : g_floor_rows[row].rpm;
    OMXC_POST(name != NULL && *name != '\0');
    return name;
}

/** whether a version is older than a floor: its leading numbers, dot by dot, a missing one 0. What follows them (a
 * Debian revision, a ~rc) is a build of that version, and a Debian epoch before them is none of it.
 * PRE: neither is NULL.
 * POST: 1 or 0. */
static int older(const char *version, const char *floor)
{
    size_t digits;
    int rc = 0;

    OMXC_PRE(version != NULL && floor != NULL);
    digits = strspn(version, "0123456789");
    if (version[digits] == ':')
        version += digits + 1;
    while (!rc && (isdigit((unsigned char)*version) || isdigit((unsigned char)*floor)))
    {
        char *v = (char *)version, *f = (char *)floor;
        unsigned long have = isdigit((unsigned char)*version) ? strtoul(version, &v, 10) : 0;
        unsigned long want = isdigit((unsigned char)*floor) ? strtoul(floor, &f, 10) : 0;

        if (have > want)
            break;
        rc = have < want;
        version = *v == '.' ? v + 1 : "";
        floor = *f == '.' ? f + 1 : "";
    }
    OMXC_POST(rc == 0 || rc == 1);
    return rc;
}

/** the versions one package manager has installed of the rows' packages, "" for one it has not. A package it lists but
 * holds no files of (removed, or never unpacked whole) is not installed.
 * PRE: found holds ROWS versions.
 * POST: the packages installed, 0 when it knows none or gave no whole answer. */
static int installed(const struct manager *m, char found[][VERSION_MAX_LEN])
{
    const char *argv[4 + sizeof(g_floor_rows) / sizeof(g_floor_rows[0]) + 1];
    char out[4096], name[128], status[32], version[VERSION_MAX_LEN], *line, *save = NULL;
    int row, known = 0, ended = 0;

    OMXC_PRE(m != NULL && found != NULL);
    memcpy(argv, m->argv, sizeof(m->argv));
    for (row = 0; row < ROWS; row++)
    {
        argv[4 + row] = package_name(m, row);
        found[row][0] = '\0';
    }
    argv[4 + ROWS] = NULL;
    if (proc_output(argv, ASK_MS, out, sizeof(out), &ended) >= 0 && ended)
        for (line = strtok_r(out, "\n", &save); line; line = strtok_r(NULL, "\n", &save))
        {
            if (sscanf(line, "%127s %31s %63s", name, status, version) != 3 || !strcmp(status, "not-installed") ||
                !strcmp(status, "config-files") || !strcmp(status, "half-installed"))
                continue;
            for (row = 0; row < ROWS; row++)
                if (!strcmp(name, package_name(m, row)))
                {
                    known += found[row][0] == '\0';
                    snprintf(found[row], VERSION_MAX_LEN, "%s", version);
                }
        }
    OMXC_POST(known >= 0 && known <= ROWS);
    return known;
}

/** more text at the end of a line under construction, cut at its size.
 * PRE: line holds a string shorter than size.
 * POST: it still does. */
static void __attribute__((format(printf, 3, 4))) append(char *line, size_t size, const char *fmt, ...)
{
    size_t used;
    va_list ap;

    OMXC_PRE(line != NULL && fmt != NULL && strlen(line) < size);
    used = strlen(line);
    va_start(ap, fmt);
    vsnprintf(line + used, size - used, fmt, ap);
    va_end(ap);
    OMXC_POST(strlen(line) < size);
}

int floors_check(void)
{
    char found[sizeof(g_floor_rows) / sizeof(g_floor_rows[0])][VERSION_MAX_LEN], line[2048] = "";
    int m, row, rc = 0;

    OMXC_PRE(ROWS > 0);
    for (m = 0; m < MANAGERS && !installed(&g_managers[m], found); m++)
        ;
    for (row = 0; row < ROWS; row++)
    {
        const char *floor = g_floor_rows[row].floor, *sep = *line ? "; " : "";

        if (m == MANAGERS)
            append(line, sizeof(line), "%s%s %s", *line ? ", " : "", g_floor_rows[row].rpm, floor);
        else if (!found[row][0])
            append(line, sizeof(line), "%s%s is not installed, %s or later is needed", sep, package_name(&g_managers[m], row), floor);
        else if (older(found[row], floor))
            append(line, sizeof(line), "%s%s %s is installed, %s or later is needed", sep, package_name(&g_managers[m], row),
                   found[row], floor);
    }
    if (m == MANAGERS)
        fprintf(stderr, "plugin-hostd: no package manager answered for the packages this daemon runs against, their versions "
                "were not compared; it needs %s or later\n", line);
    else if (*line)
    {
        fprintf(stderr, "plugin-hostd: not started: %s\n", line);
        rc = REFUSED;
    }
    OMXC_POST(rc == 0 || (rc == REFUSED && *line));
    return rc;
}
