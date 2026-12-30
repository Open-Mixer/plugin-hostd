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

#include <ctype.h>
#include <dirent.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <omx-contract/check.h>

#include "proc.h"
#include "proctree.h"

/* a process that is stopped starts none: a round of proctree_kill that finds a new one is followed by another, and a tree
 * that still grows after this many is killed as it is */
#define KILL_ROUNDS     32

typedef struct PROCESS_T {
    pid_t pid, parent, group;
    long long pages;
    int in;                     /* of the tree */
} process_t;

/** reads one process of /proc
 * PRE: name and p are not NULL.
 * POST: 0 with p filled, or -1 for what is no process, or one that has ended. */
static int process_read(const char *name, process_t *p)
{
    char path[288], text[1024], *end;
    FILE *f;
    size_t n;
    int pid, parent, group, got;

    OMXC_PRE(name != NULL && p != NULL);
    if (!isdigit((unsigned char)*name))
        return -1;
    snprintf(path, sizeof(path), "/proc/%s/stat", name);
    if (!(f = fopen(path, "re")))
        return -1;
    n = fread(text, 1, sizeof(text) - 1, f);
    fclose(f);
    text[n] = '\0';
    /* the name in parentheses may hold anything: the fields count from the last one. 3 is the state, 4 the parent, 5 the
     * process group, 24 the resident pages */
    if (!(end = strrchr(text, ')')) || sscanf(text, "%d", &pid) != 1)
        return -1;
    memset(p, 0, sizeof(*p));
    got = sscanf(end + 1, " %*c %d %d %*d %*d %*d %*u %*u %*u %*u %*u %*u %*u %*d %*d %*d %*d %*d %*d %*u %*u %lld",
                 &parent, &group, &p->pages);
    if (got != 3)
        return -1;
    p->pid = pid;
    p->parent = parent;
    p->group = group;
    OMXC_POST(p->pid > 0);
    return 0;
}

/** the processes of the tree as they are now, malloc'd into *out
 * PRE: root > 0; out is not NULL.
 * POST: how many, each a member; 0 with *out NULL when there is none, or no memory. */
static size_t tree_read(pid_t root, process_t **out)
{
    process_t *all = NULL, *grown, p;
    size_t n = 0, room = 0, k, m, kept = 0;
    struct dirent *e;
    DIR *d;
    int more = 1;

    OMXC_PRE(root > 0 && out != NULL);
    *out = NULL;
    if (!(d = opendir("/proc")))
        return 0;
    while ((e = readdir(d)) != NULL)
    {
        if (process_read(e->d_name, &p) != 0)
            continue;
        if (n == room)
        {
            if (!(grown = realloc(all, (room + 256) * sizeof(*all))))
                break;
            all = grown;
            room += 256;
        }
        p.in = p.pid == root || p.group == root;
        all[n++] = p;
    }
    closedir(d);
    while (more)
        for (more = 0, k = 0; k < n; k++)
            for (m = 0; all[k].in && m < n; m++)
                if (!all[m].in && all[m].parent == all[k].pid)
                    all[m].in = more = 1;
    for (k = 0; k < n; k++)
        if (all[k].in)
            all[kept++] = all[k];
    if (!kept)
    {
        free(all);
        all = NULL;
    }
    *out = all;
    OMXC_POST((kept == 0) == (*out == NULL));
    return kept;
}

/** a process's share of the memory it holds: a page n processes map counts 1/n (Pss)
 * PRE: p is a process as it was read.
 * POST: kB, 0 or more; its resident pages when the kernel gives no share, 0 when it has ended since it was read. */
static long long share_kb(const process_t *p)
{
    char name[16];
    process_t now;
    long long kb = 0;

    OMXC_PRE(p != NULL && p->pages >= 0);
    if (proc_pss_kb(p->pid, &kb) != 0)
    {
        /* one that ended after the tree was read has no share either, and holds nothing: its pages are read again */
        snprintf(name, sizeof(name), "%d", (int)p->pid);
        kb = process_read(name, &now) == 0 && now.pages > 0 ? now.pages * (sysconf(_SC_PAGESIZE) / 1024) : 0;
    }
    OMXC_POST(kb >= 0);
    return kb;
}

/** @brief whether the tree holds more than it may; proctree.h says what counts
 *
 * PRE: root > 0, most_kb > 0.
 * POST: 0, or more than most_kb.
 */
long long proctree_over_kb(pid_t root, long long most_kb)
{
    process_t *tree;
    long long pages = 0, kb = 0;
    size_t n, k;

    OMXC_PRE(root > 0 && most_kb > 0);
    n = tree_read(root, &tree);
    for (k = 0; k < n; k++)
        pages += tree[k].pages;
    /* the shares cost the kernel a walk of every page: asked only of a tree whose resident pages are over */
    if (pages * (sysconf(_SC_PAGESIZE) / 1024) > most_kb)
        for (k = 0; k < n; k++)
            kb += share_kb(&tree[k]);
    free(tree);
    if (kb <= most_kb)
        kb = 0;
    OMXC_POST(kb == 0 || kb > most_kb);
    return kb;
}

/** @brief ends the tree; proctree.h says how
 *
 * PRE: root > 1, and not the caller or its group's leader.
 * POST: none: every process found has SIGKILL sent; root is the caller's to reap.
 */
void proctree_kill(pid_t root)
{
    process_t *tree = NULL, *now;
    size_t n = 0, found, k, m;
    int round, more = 1;

    OMXC_PRE(root > 1 && root != getpid() && root != getpgrp());
    for (round = 0; more && round < KILL_ROUNDS; round++)
    {
        found = tree_read(root, &now);
        for (more = 0, k = 0; k < found; k++)
        {
            for (m = 0; m < n && tree[m].pid != now[k].pid; m++)
                ;
            if (m == n)
            {
                kill(now[k].pid, SIGSTOP);
                more = 1;
            }
        }
        free(tree);
        tree = now;
        n = found;
    }
    for (k = 0; k < n; k++)
        kill(tree[k].pid, SIGKILL);
    /* with no memory for the list the group ends all the same */
    kill(-root, SIGKILL);
    free(tree);
}
