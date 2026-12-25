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

#include <stdlib.h>
#include <string.h>

#include <omx-contract/check.h>

#include "added.h"
#include "describe.h"
#include "formats.h"
#include "proc.h"

/** the invariant of added_list_t, called at the end of every function here that changes a list
 * PRE: list is not NULL.
 * POST: each add names a plugin, and none was noted before the one ahead of it. */
static void added_invariant(const added_list_t *list)
{
    const added_t *a;
    int ordered = 1;

    OMXC_PRE(list != NULL);
    for (a = list->first; a; a = a->next)
        ordered = ordered && a->uri && (!a->next || a->at_ms <= a->next->at_ms);
    OMXC_INVARIANT(ordered);
    OMXC_POST(ordered);
}

/** what a plugin is told apart by whichever way it is named: its LV2 URI, or the id in a CLAP's address
 * PRE: uri is not NULL.
 * POST: a part of uri, never NULL. */
static const char *plugin_of(const char *uri)
{
    const char *named = uri, *id;

    OMXC_PRE(uri != NULL);
    format_of_uri(uri, &named);
    id = describe_id(named);
    OMXC_POST(named != NULL);
    return id ? id : named;
}

/** the link of the oldest add of uri's plugin (of any plugin, uri NULL), or the list's end
 * PRE: list is not NULL.
 * POST: a link of the list, never NULL; what it points at is NULL when none waits. */
static added_t **link_of(added_list_t *list, const char *uri)
{
    added_t **at;

    OMXC_PRE(list != NULL);
    for (at = &list->first; *at && uri && strcmp(plugin_of((*at)->uri), plugin_of(uri)); at = &(*at)->next)
        ;
    OMXC_POST(at != NULL);
    return at;
}

/** @brief notes an add; added.h says how
 *
 * PRE: list and uri are not NULL.
 * POST: 0 with an add of these words on the list, or -1 with the list as it was.
 */
int added_note(added_list_t *list, const char *uri, int ask)
{
    added_t **at, *a;

    OMXC_PRE(list != NULL && uri != NULL);
    for (at = &list->first; *at; at = &(*at)->next)
        if (!strcmp((*at)->uri, uri) && (*at)->ask == ask)
            return 0;
    if (!(a = calloc(1, sizeof(*a))) || !(a->uri = strdup(uri)))
    {
        free(a);
        return -1;
    }
    a->ask = ask;
    a->at_ms = proc_now_ms();
    *at = a;
    added_invariant(list);
    OMXC_POST(added_waits(list, uri));
    return 0;
}

/** @brief takes an add off the list; added.h says which
 *
 * PRE: list is not NULL.
 * POST: the add answered is on no list.
 */
added_t *added_take(added_list_t *list, const char *uri)
{
    added_t **at, *a;

    OMXC_PRE(list != NULL);
    at = link_of(list, uri);
    a = *at;
    if (a)
    {
        *at = a->next;
        a->next = NULL;
    }
    added_invariant(list);
    OMXC_POST(!a || !a->next);
    return a;
}

/** @brief takes the oldest add when it may go; added.h says when
 *
 * PRE: list is not NULL.
 * POST: the add answered is on no list; with quiet none waits when none is answered.
 */
added_t *added_due(added_list_t *list, int quiet)
{
    added_t *a = NULL;

    OMXC_PRE(list != NULL);
    if (list->first && (quiet || proc_now_ms() - list->first->at_ms >= ADDED_WAIT_MAX_MS))
        a = added_take(list, NULL);
    OMXC_POST(a || !quiet || !list->first);
    return a;
}

/** @brief whether an add of a plugin waits
 *
 * PRE: list and uri are not NULL.
 * POST: 0 or 1; the list is as it was.
 */
int added_waits(const added_list_t *list, const char *uri)
{
    const added_t *a;

    OMXC_PRE(list != NULL && uri != NULL);
    for (a = list->first; a && strcmp(plugin_of(a->uri), plugin_of(uri)); a = a->next)
        ;
    OMXC_POST(!a || a->uri != NULL);
    return a != NULL;
}

/** @brief frees an add that was taken
 *
 * PRE: added is NULL or on no list.
 * POST: none: what it held is freed.
 */
void added_free(added_t *added)
{
    OMXC_PRE(!added || !added->next);
    if (added)
        free(added->uri);
    free(added);
}

/** @brief drops the adds that wait
 *
 * PRE: list is not NULL.
 * POST: none waits.
 */
void added_clear(added_list_t *list)
{
    OMXC_PRE(list != NULL);
    while (list->first)
        added_free(added_take(list, NULL));
    OMXC_POST(!list->first);
}
