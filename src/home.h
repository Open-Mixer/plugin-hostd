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

/** @file home.h
 * @brief The one place plugin-hostd reads $HOME and $XDG_STATE_HOME (CSD-A5).
 *
 * A "~" entry of a ':' separated folder list (the search lists of plugin-hostd-protocol's search_paths.h, whose leading
 * ~ is the home of whoever reads the list) and the per-user state path were each written out where they were read: three
 * copies of the "~" expansion (conf.c, main.c, pins.c) and three of the state path (descriptors.c, history.c, pins.c),
 * two of which spelled plugin-hostd-protocol's PHD_DIR_USER_STATE_HOME as a literal of their own. They read these.
 * Header only, so every program of the tree that compiles a reader has them without another source on its link line.
 */

#ifndef HOME_H
#define HOME_H

#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>

#include <omx-contract/check.h>
#include <plugin-hostd-protocol/surface.h>

/** @brief the caller's home: $HOME when it is set and not empty
 *
 * @return the home, or NULL when there is none.
 * PRE: none.
 * POST: NULL, or a non-empty string; nothing is written.
 */
static inline const char *home_dir(void)
{
    const char *home = getenv("HOME");

    home = home && *home ? home : NULL;
    OMXC_POST(home == NULL || *home != '\0');
    return home;
}

/** @brief the caller's own state directory: $XDG_STATE_HOME when it is set and not empty
 *
 * @return the directory, or NULL when there is none.
 * PRE: none.
 * POST: NULL, or a non-empty string; nothing is written.
 */
static inline const char *home_state_dir(void)
{
    const char *state = getenv("XDG_STATE_HOME");

    state = state && *state ? state : NULL;
    OMXC_POST(state == NULL || *state != '\0');
    return state;
}

/** @brief whether an entry of a ':' separated list is a "~" one: "~" alone or "~/..."
 *
 * @param entry the entry's first byte.
 * @param n the entry's length, in bytes (the list's ':' not counted).
 * @return 1 when it is, 0 when it is not.
 * PRE: entry holds n readable bytes (it may be NULL when n is 0).
 * POST: 0 or 1; nothing is written.
 */
static inline int home_is_tilde(const char *entry, size_t n)
{
    int tilde;

    OMXC_PRE(entry != NULL || n == 0);
    tilde = n > 0 && entry[0] == '~' && (n == 1 || entry[1] == '/');
    OMXC_POST(tilde == 0 || tilde == 1);
    return tilde;
}

/** @brief an entry of a ':' separated list as a folder: a "~" one under $HOME, any other as written
 *
 * A "~" entry with no $HOME stays as written ("~/.lv2"), which no search finds; a caller that must not open it asks
 * home_is_tilde() and home_dir() first.
 *
 * @param[out] out the folder, NUL-terminated.
 * @param size the size of out, in bytes.
 * @param entry the entry's first byte.
 * @param n the entry's length, in bytes.
 * @return the folder's length, or -1 when it does not fit out.
 * PRE: out holds size bytes, size > 0; entry holds n readable bytes.
 * POST: out holds the folder when the result is not -1.
 */
static inline int home_entry(char *out, size_t size, const char *entry, size_t n)
{
    const char *home;
    int made;

    OMXC_PRE(out != NULL && size > 0 && (entry != NULL || n == 0));
    home = home_dir();
    if (home_is_tilde(entry, n) && home)
        made = snprintf(out, size, "%s%.*s", home, (int)n - 1, entry + 1);
    else
        made = snprintf(out, size, "%.*s", (int)n, entry ? entry : "");
    made = made < 0 || (size_t)made >= size ? -1 : made;
    OMXC_POST(made == -1 || out[made] == '\0');
    return made;
}

/** @brief the per-user state path of a name: $XDG_STATE_HOME/NAME, else $HOME/PHD_DIR_USER_STATE_HOME/NAME
 *
 * @param[out] out the path, NUL-terminated; empty when the result is -1.
 * @param size the size of out, in bytes.
 * @param name the file or folder under the state directory, NUL-terminated.
 * @return 0, or -1 when there is neither variable or the path does not fit out.
 * PRE: out holds size bytes, size > 0; name is not NULL.
 * POST: 0 and out holds a non-empty path, or -1 and out is empty.
 */
static inline int home_state_path(char *out, size_t size, const char *name)
{
    const char *state, *home;
    int made = -1, rc = 0;

    OMXC_PRE(out != NULL && size > 0 && name != NULL);
    state = home_state_dir();
    home = home_dir();
    if (state)
        made = snprintf(out, size, "%s/%s", state, name);
    else if (home)
        made = snprintf(out, size, "%s/" PHD_DIR_USER_STATE_HOME "/%s", home, name);
    if (made < 0 || (size_t)made >= size)
    {
        out[0] = '\0';
        rc = -1;
    }
    OMXC_POST((rc == 0 && out[0] != '\0') || (rc == -1 && out[0] == '\0'));
    return rc;
}

#endif /* HOME_H */
