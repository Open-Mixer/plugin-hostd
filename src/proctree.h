/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * This file is part of plugin-hostd.
 *
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 */

/** @file proctree.h
 * @brief A child of the daemon with every process it started: what they hold together, and the end of them all.
 *
 * A process belongs to the tree when it is the child, a descendant of it, or in its process group, so the child leads a
 * group of its own (setpgid(0, 0) before its exec): one whose parent ended is found by the group. Both calls read the
 * stat of every process, a few milliseconds: never in a real-time path.
 */

#ifndef PLUGIN_HOSTD_PROCTREE_H
#define PLUGIN_HOSTD_PROCTREE_H

#include <sys/types.h>

/**
 * @brief The resident memory of the tree, each process's added up: a page two of them share counts twice.
 *
 * @param root the child, leader of its process group
 * @return kB; 0 when no process of the tree is left, or none can be read
 */
long long proctree_kb(pid_t root);

/**
 * @brief Ends the tree with SIGKILL. Each process is stopped first, so none starts another that is missed.
 *
 * It waits for nothing: the caller reaps root.
 *
 * @param root the child, leader of its process group, not reaped yet
 */
void proctree_kill(pid_t root);

#endif
