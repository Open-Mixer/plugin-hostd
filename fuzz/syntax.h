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

/* The declared syntax of <plugin-hostd-protocol/surface.h> (plugin-hostd-protocol's) read as words, the way its generators write it into
 * docs/guide.md and the protocol's JSON: the arguments of a verb ("<uri> <instance> [own | pool:<name> | chain:<chain> | default]"),
 * the shape of its reply ("resp 0 <worker> <pid>"), and mod-host's command formats ("remove %i", "add %s %i ...").
 *
 * An item of a syntax is a run of characters with no space outside <...> and [...]. "a | b" at the top is one word
 * that is a or b; [...] is a word that may be left out, and one holding "..." may repeat without end. */

#ifndef PLUGIN_HOSTD_FUZZ_SYNTAX_H
#define PLUGIN_HOSTD_FUZZ_SYNTAX_H

#include <limits.h>
#include <stddef.h>
#include <string.h>

#define SYNTAX_UNBOUNDED INT_MAX

/* the item that starts at or after *s, its length in *len; NULL when there is none */
static inline const char *syntax_item(const char **s, size_t *len)
{
    const char *p = *s, *start;
    int depth = 0;

    while (*p == ' ')
        p++;
    if (!*p)
        return NULL;
    start = p;
    for (; *p && (depth > 0 || *p != ' '); p++)
    {
        if (*p == '<' || *p == '[')
            depth++;
        else if ((*p == '>' || *p == ']') && depth > 0)
            depth--;
    }
    *len = (size_t)(p - start);
    *s = p;
    return start;
}

static inline int syntax_has(const char *item, size_t len, const char *what)
{
    size_t n = strlen(what), i;

    for (i = 0; i + n <= len; i++)
        if (!memcmp(item + i, what, n))
            return 1;
    return 0;
}

/* the text inside a [...] group as its own syntax, into buf; 0 when it does not fit.
 * PRE: item[0] is '[' and item[len - 1] is ']', buf holds SYNTAX_GROUP_MAX bytes. POST: buf is NUL-terminated on 1. */
#define SYNTAX_GROUP_MAX 512
static inline int syntax_group_inner(const char *item, size_t len, char *buf)
{
    if (len < 2 || len - 2 >= SYNTAX_GROUP_MAX)
        return 0;
    memcpy(buf, item + 1, len - 2);
    buf[len - 2] = '\0';
    return 1;
}

/* the fewest and the most words a declared argument syntax takes: a [...] group is left out whole or written whole,
 * so "[to <rack>]" is two words or none ("add <uri> <instance> [to <rack>] [place=...]", the one add of the ruling of
 * 2026-11-30); a group holding "..." has no most. After a "|" stands the alternative of the word before it, or, when it is
 * the syntax's first word again, a whole second form ("<rack> placement=<mode> | <rack> ports=member client=<name>"): the
 * fewest and the most of both forms.
 * PRE: syntax, min and max are not NULL. POST: 0 <= *min, and *min <= *max unless *max is SYNTAX_UNBOUNDED. */
static inline void syntax_arity(const char *syntax, int *min, int *max)
{
    const char *s = syntax, *item, *first = NULL;
    size_t len, flen = 0;

    *min = *max = 0;
    while ((item = syntax_item(&s, &len)))
    {
        if (!first)
        {
            first = item;
            flen = len;
        }
        if (len == 1 && *item == '|')
        {
            /* the alternative of the word before it: no word of its own */
            item = syntax_item(&s, &len);
            if (item && len == flen && !memcmp(item, first, len))
            {
                int fmin, fmax;

                syntax_arity(item, &fmin, &fmax);
                *min = fmin < *min ? fmin : *min;
                *max = *max == SYNTAX_UNBOUNDED || fmax == SYNTAX_UNBOUNDED ? SYNTAX_UNBOUNDED : fmax > *max ? fmax : *max;
                return;
            }
            continue;
        }
        if (item[0] == '[' && item[len - 1] == ']')
        {
            char inner[SYNTAX_GROUP_MAX];
            int gmin, gmax;

            if (syntax_has(item, len, "...") || !syntax_group_inner(item, len, inner))
                *max = SYNTAX_UNBOUNDED;
            else
            {
                syntax_arity(inner, &gmin, &gmax);
                if (*max != SYNTAX_UNBOUNDED)
                    *max += gmax;
            }
            continue;
        }
        (*min)++;
        if (*max != SYNTAX_UNBOUNDED)
            (*max)++;
    }
}

/* the fewest and the most arguments of a mod-host command format, "<verb> %i %s ...": a %-word each, "..." for a tail
 * of any length */
static inline void syntax_format_arity(const char *format, int *min, int *max)
{
    const char *s = format, *item;
    size_t len;

    *min = *max = 0;
    syntax_item(&s, &len);
    while ((item = syntax_item(&s, &len)))
    {
        if (len == 3 && !memcmp(item, "...", 3))
            *max = SYNTAX_UNBOUNDED;
        else
        {
            (*min)++;
            if (*max != SYNTAX_UNBOUNDED)
                (*max)++;
        }
    }
}

/* a reply of the declared shape: the template with every <...> written as 1 and every [...] group left out, into buf
 * (the shortest reply of the shape); the length, or -1 when it does not fit */
static inline int syntax_instantiate(const char *shape, char *buf, size_t size)
{
    size_t o = 0;
    int depth = 0, group = 0;

    for (; *shape; shape++)
    {
        char c = *shape;

        if (c == '[')
        {
            group++;
            continue;
        }
        if (c == ']' && group > 0)
        {
            group--;
            continue;
        }
        if (group > 0)
            continue;
        if (c == '<')
        {
            if (depth++ == 0)
                c = '1';
            else
                continue;
        }
        else if (c == '>' && depth > 0)
        {
            depth--;
            continue;
        }
        else if (depth > 0)
            continue;
        /* the one space a left-out group leaves behind */
        if (c == ' ' && (o == 0 || buf[o - 1] == ' '))
            continue;
        if (o + 1 >= size)
            return -1;
        buf[o++] = c;
    }
    while (o > 0 && buf[o - 1] == ' ')
        o--;
    buf[o] = '\0';
    return (int)o;
}

/* the words of a reply from *reply on against the items of a shape: a literal item is spelled the same, an item holding
 * a <...> is any one word, a [...] group is every one of its words or none ("resp <instance> [<placement> <reasons>]"
 * is "resp 0" or "resp 0 own rack-default"), and a group holding "..." is any number of words. *reply moves past what
 * matched; 0 when an item is not met.
 * PRE: shape and *reply are NUL-terminated. POST: on 1, *reply points past the words the shape took. */
static inline int syntax_match_items(const char *shape, const char **reply)
{
    const char *s = shape, *item;
    size_t len;

    while ((item = syntax_item(&s, &len)))
    {
        size_t w = strcspn(*reply, " ");

        if (item[0] == '[' && item[len - 1] == ']')
        {
            char inner[SYNTAX_GROUP_MAX];
            const char *at = *reply;

            if (syntax_has(item, len, "...") || !syntax_group_inner(item, len, inner))
            {
                /* any number of words, the rest of the reply among them */
                *reply += strlen(*reply);
                return 1;
            }
            if (w == 0)
                continue;
            if (!syntax_match_items(inner, &at))
                return 0;
            *reply = at;
            continue;
        }
        if (w == 0)
            return 0;
        if (!syntax_has(item, len, "<") && (w != len || memcmp(item, *reply, len)))
            return 0;
        *reply += w;
        if (**reply == ' ' && (*reply)[1])
            (*reply)++;
        else if (**reply)
            return 0;
    }
    return 1;
}

/* whether a reply has the declared shape: its words are the shape's items, by syntax_match_items, and nothing more */
static inline int syntax_reply_matches(const char *shape, const char *reply)
{
    return syntax_match_items(shape, &reply) && *reply == '\0';
}

#endif
