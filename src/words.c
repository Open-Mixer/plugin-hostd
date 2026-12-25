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
#include <plugin-hostd-protocol/utils.h>

#include "words.h"

/** @brief cuts a line into its words, in place; words.h says how
 * PRE: line and tok are not NULL.
 * POST: at most max words, or -1.
 */
int words_read(char *line, char **tok, int max)
{
    char *p, **list;
    int n = 0, quote = 0;

    OMXC_PRE(line != NULL && tok != NULL);
    while (*line == ' ' || *line == '\t' || *line == '\r' || *line == '\n')
        line++;
    /* blanks outside quotes are spaces, which the protocol's reader splits at; inside quotes they are the word's own. An
     * escape is the reader's: \" anywhere, and \\ inside quotes, whose second backslash escapes nothing */
    for (p = line; *p; p++)
    {
        if (*p == '\\' && (p[1] == '"' || (quote && p[1] == '\\')))
            p++;
        else if (*p == '"')
            quote = !quote;
        else if (!quote && (*p == '\t' || *p == '\r' || *p == '\n'))
            *p = ' ';
    }
    if (!*line)
        return 0;
    list = strarr_split(line);
    if (!list)
        return -1;
    for (n = 0; list[n] && n < max; n++)
        tok[n] = list[n];
    free(list);
    OMXC_POST(n <= max || n == 0);
    return n;
}

/** @brief whether a word has to be quoted to be read back as one; words.h says when
 * PRE: word is not NULL.
 * POST: 1 for the empty word.
 */
int words_need_quotes(const char *word)
{
    int need;

    OMXC_PRE(word != NULL);
    need = !*word || strpbrk(word, " \t\r\n\"") != NULL;
    OMXC_POST(*word || need);
    return need;
}

/** @brief a word as it is written in a line: itself, or the protocol's quoted word (phd_word_quoted) when it needs quotes
 * PRE: word is not NULL; buf is not NULL unless size is 0.
 * POST: a return below size is the length of the word in buf; else buf holds the empty string.
 */
size_t words_write(const char *word, char *buf, size_t size)
{
    size_t need;

    OMXC_PRE(word != NULL && (buf != NULL || size == 0));
    if (words_need_quotes(word))
        return phd_word_quoted(buf, size, word);
    need = strlen(word);
    if (need < size)
        memcpy(buf, word, need + 1);
    else if (size)
        buf[0] = '\0';
    OMXC_POST(!size || strlen(buf) == (need < size ? need : 0));
    return need;
}
