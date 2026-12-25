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

/** @file floors.h
 * @brief The packages the daemon runs against, compared with the versions it needs before it starts (plugin-hostd#508).
 *
 * The package manager holds the versions a package asks for only where the packages were installed through it at once: a
 * package put on by hand, or an upgrade of one of them, leaves a daemon beside a library or a contract that is too old,
 * and that daemon started, made no sound and said nothing. The versions needed are packaging/deps.txt's, the packages the
 * ones the spec's plugin-hostd package requires (tools/floor-rows.py).
 */

#ifndef FLOORS_H
#define FLOORS_H

/**
 * @brief Whether the installed packages are new enough for this daemon to start.
 *
 * Asks dpkg-query, then rpm, for the installed version of each package; the first that knows one of them answers for
 * all. Every package that is older than needed, or not installed, is named on one line of stderr, with the version found
 * and the version needed. When no package manager knows any of them (a build from source elsewhere), or none answers,
 * nothing can be compared: one line of stderr says so and the daemon starts.
 *
 * @return 0 to start, 78 (EX_CONFIG) when the daemon must not.
 * PRE: called before the daemon starts a thread or a worker.
 * POST: 0 or 78; each program run is reaped; 78 only after the line that names the packages.
 */
int floors_check(void);

#endif
