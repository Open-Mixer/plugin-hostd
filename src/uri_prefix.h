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

/** @file uri_prefix.h
 * @brief What a uri is without the format word written in front of it: the one rule of `lv2:`.
 */

#ifndef URI_PREFIX_H
#define URI_PREFIX_H

#include <string.h>

#include <omx-contract/check.h>

/** The word in front of an LV2 plugin's uri: lv2:\<uri\>. */
#define LV2_PREFIX "lv2:"

/** @brief the uri after a format's prefix, when the prefix is written in front of a uri of its own
 *
 * `lv2:urn:a` is the plugin `urn:a` with its format said. `lv2://host/a` is a whole uri whose scheme has the format's
 * name (Perfomix has such a one): nothing was written in front of it, and it may itself be prefixed, `lv2:lv2://host/a`.
 *
 * PRE: uri and prefix are not NULL, and prefix is not empty.
 * POST: NULL when the uri has no such prefix, else a pointer into uri past it.
 *
 * @param uri the uri as it was written
 * @param prefix the prefix with its colon
 * @return the uri without the prefix, or NULL when it has none
 */
static inline const char *uri_after_prefix(const char *uri, const char *prefix)
{
    size_t n;
    const char *rest;

    OMXC_PRE(uri != NULL && prefix != NULL && *prefix != '\0');
    n = strlen(prefix);
    rest = strncmp(uri, prefix, n) || !strncmp(uri + n, "//", 2) ? NULL : uri + n;
    OMXC_POST(rest == NULL || rest == uri + n);
    return rest;
}

#endif
