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

/** @file conf.h
 * @brief The declarations of conf.h.
 */

#ifndef CONF_H
#define CONF_H

#include <limits.h>
#include <stdio.h>
#include <string.h>

#include <plugin-hostd-protocol/surface.h>

/** @brief the size, in bytes with its NUL, of a string setting of size word */
#define CONF_SIZE_WORD 32
/** @brief the size, in bytes with its NUL, of a string setting of size path */
#define CONF_SIZE_PATH PATH_MAX
/** @brief the size, in bytes with its NUL, of a string setting of size pathlist, a list of paths */
#define CONF_SIZE_PATHLIST (PATH_MAX * 2)

/** @brief the type of a string setting of size word: PHD_CONF_STRINGS names a size, conf_<size>_t is its type */
typedef char conf_word_t[CONF_SIZE_WORD];
/** @brief the type of a string setting of size path */
typedef char conf_path_t[CONF_SIZE_PATH];
/** @brief the type of a string setting of size pathlist */
typedef char conf_pathlist_t[CONF_SIZE_PATHLIST];

/** @brief the string settings by their place in PHD_CONF_STRINGS; CONF_STRINGS_N counts them */
enum conf_string_key {
/** @brief one PHD_CONF_STRINGS row as its key, CONF_STRING_<key> */
#define X(key, size, def, env, meaning) CONF_STRING_##key,
    PHD_CONF_STRINGS(X)
#undef X
    CONF_STRINGS_N
};

/** @brief the settings: each of PHD_CONF_STRINGS as a string of its size, each of PHD_CONF_INTS as an int
 *
 * @invariant `strings-terminated`: every string setting holds its NUL within its size.
 */
typedef struct CONF_T {
/** @brief one PHD_CONF_STRINGS row as its member, a string of its size (conf_<size>_t) */
#define X(key, size, def, env, meaning) conf_##size##_t key;
    PHD_CONF_STRINGS(X)
#undef X
/** @brief one PHD_CONF_INTS row as its member, an int in its unit */
#define X(key, def, unit, meaning) int key;
    PHD_CONF_INTS(X)
#undef X
    unsigned char from_file[CONF_STRINGS_N];  /**< 1 where the settings file set that string setting, by its key */
} conf_t;

/** @brief where a string setting's value came from
 *
 * @param conf the settings.
 * @param key the setting.
 * @return "file" when the settings file set it, else "env" when its variable (or, for clap_path, CLAP_PATH) is set
 *         and not empty, else "default".
 */
const char *conf_source(const conf_t *conf, enum conf_string_key key);

/** @brief sets every setting to its default, or to its variable's value when that is set and not empty
 *
 * clap_path is CLAP_PATH followed by the default when CLAP_PATH is set and not empty.
 *
 * PRE: conf is not NULL.
 * POST: the invariant of conf_t holds, and no setting counts as set by the file.
 *
 * @param[out] conf the settings.
 */
void conf_defaults(conf_t *conf);
/** @brief reads a settings file over the defaults: one "key value" per line, '#' starts a comment
 *
 * @pre conf_defaults set conf.
 * @param[in,out] conf the settings.
 * @param path the file.
 * @param required 1 when the path was asked for: a missing file is an error only then.
 * @return 0; -1 for a missing required file or a bad setting, with the reason on stderr.
 */
int conf_load(conf_t *conf, const char *path, int required);
/** @brief appends lv2_extra to lv2_path, so it is searched after it, and puts each ~ folder of lv2_path under $HOME
 * (the declared default names lilv's ~/.lv2); once, after the file
 *
 * PRE: conf is not NULL, and its lv2_path and lv2_extra are NUL-terminated within their arrays.
 * POST: 0 with lv2_path = lv2_path[:lv2_extra] (the ':' only between two non-empty lists) and each ~ folder under $HOME;
 *       -1 with the reason on stderr when that does not fit lv2_path, lv2_path then holding the list before the expansion.
 *
 * @param[in,out] conf the settings.
 * @return 0; -1 when the two together, or the expanded list, do not fit lv2_path, with the reason on stderr.
 */
int conf_merge_extra(conf_t *conf);

/** @brief whether the settings are consistent
 *
 * pin_mode is one of PHD_PIN_MODES, ask_unknown one of PHD_ASK_UNKNOWN_MODES,
 * lv2_worker one of conf_lv2_workers, placement one of PHD_CORE_PLACEMENTS, bind_address an IPv4 address, host_class
 * holds no white space, and history_window_s, history_save_s and history_regroup_s are not negative.
 *
 * @param conf the settings.
 * @return 0, or -1 with the reason on stderr.
 */
int conf_check(const conf_t *conf);
/** @brief whether pin_mode is first-use
 *
 * @param conf the settings.
 * @return 1 when it is, 0 otherwise.
 */
int conf_pins_first_use(const conf_t *conf);
/** @brief whether placement is spread
 *
 * @param conf the settings.
 * @return 1 when it is, 0 otherwise.
 */
int conf_spread(const conf_t *conf);

/** @brief the programs a user can name to run LV2 plugins (lv2_worker, lv2_worker_set): mod-host or omx-clap-host
 *
 * A plugin one of them refuses is reported with its code and never handed to the other: the user chooses the
 * program, the daemon does not. There is no third word that picks one for the user.
 */
static const char *const conf_lv2_workers[] = { PHD_LV2_WORKER_MOD_HOST, PHD_LV2_WORKER_CLAP_HOST };

/** @brief whether a word names one of conf_lv2_workers
 *
 * @param word the word, NUL-terminated.
 * @return 1 when it does, 0 otherwise.
 */
static inline int conf_lv2_worker_valid(const char *word)
{
    size_t n;

    for (n = 0; n < sizeof(conf_lv2_workers) / sizeof(*conf_lv2_workers); n++)
        if (!strcmp(word, conf_lv2_workers[n]))
            return 1;
    return 0;
}

/** @brief prints the words of conf_lv2_workers, each after a blank
 *
 * @param out the stream written.
 */
static inline void conf_lv2_workers_print(FILE *out)
{
    size_t n;

    for (n = 0; n < sizeof(conf_lv2_workers) / sizeof(*conf_lv2_workers); n++)
        fprintf(out, " %s", conf_lv2_workers[n]);
}

#endif
