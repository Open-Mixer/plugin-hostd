/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
 *
 * tests/multiarch_test.c: a plugin installed only in a multiarch LV2 folder, or in lilv's ~/.lv2, is found by the daemon's
 * DEFAULT search (CSD-02). The list is the settings' default (plugin-hostd-protocol's domain search-paths, through
 * conf_defaults and conf_merge_extra, with no LV2_PATH); only the system root is a scratch directory: each "/usr" folder of
 * the list is moved under it, so the proof reads the declared list and not one of this test's. The same list is what
 * plugin-qualify's default scan reads (its tests/search-paths-single.test.ts), so a plugin the host finds is a plugin
 * qualify finds.
 */
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "conf.h"
#include "proc.h"

static int failures;

static void check(int ok, const char *what)
{
    printf("%s %s\n", ok ? "ok  " : "FAIL", what);
    if (!ok)
        failures++;
}

static void make_bundle(const char *dir, const char *name)
{
    char path[PATH_MAX], file[PATH_MAX + 16];
    FILE *f;
    size_t k;

    /* mkdir -p */
    snprintf(path, sizeof(path), "%s", dir);
    for (k = 1; path[k]; k++)
        if (path[k] == '/')
        {
            path[k] = '\0';
            mkdir(path, 0755);
            path[k] = '/';
        }
    mkdir(path, 0755);
    snprintf(path, sizeof(path), "%s/%s", dir, name);
    mkdir(path, 0755);
    snprintf(file, sizeof(file), "%s/manifest.ttl", path);
    f = fopen(file, "w");
    fputs("@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n<http://example.org/multiarch-only> a lv2:Plugin ; lv2:binary <m.so> .\n", f);
    fclose(f);
}

/* the default list with every "/usr" folder moved under root; the ~ folder is already under $HOME (conf_merge_extra) */
static void reroot(const char *list, const char *root, char *out, size_t size)
{
    const char *c = list;
    size_t used = 0;

    out[0] = '\0';
    while (*c)
    {
        size_t n = strcspn(c, ":");

        used += (size_t)snprintf(out + used, size - used, "%s%s%.*s", used ? ":" : "", !strncmp(c, "/usr/", 5) ? root : "", (int)n, c);
        c += n + (c[n] == ':');
    }
}

int main(void)
{
    char root[] = "/tmp/multiarch_test.XXXXXX", dir[PATH_MAX], list[sizeof(((conf_t *)0)->lv2_path) + PATH_MAX], *found;
    const char *uri = "http://example.org/multiarch-only";
    conf_t conf;

    unsetenv("LV2_PATH");
    if (!mkdtemp(root))
        return 1;
    snprintf(dir, sizeof(dir), "%s/home", root);
    mkdir(dir, 0755);
    setenv("HOME", dir, 1);
    conf_defaults(&conf);
    check(conf_merge_extra(&conf) == 0, "the default settings merge");

    /* nothing installed: nothing found (the control: the search is not answering from somewhere else) */
    reroot(conf.lv2_path, root, list, sizeof(list));
    found = proc_find_lv2_bundle(list, uri, NULL);
    check(found == NULL, "positive control: with nothing installed the default search finds no bundle");
    free(found);

    snprintf(dir, sizeof(dir), "%s/usr/lib/aarch64-linux-gnu/lv2", root);
    make_bundle(dir, "multiarch-only.lv2");
    found = proc_find_lv2_bundle(list, uri, NULL);
    check(found && strstr(found, "/usr/lib/aarch64-linux-gnu/lv2/multiarch-only.lv2"),
          "a bundle only in /usr/lib/aarch64-linux-gnu/lv2 is found by the default search");
    free(found);

    snprintf(dir, sizeof(dir), "%s/usr/lib/aarch64-linux-gnu/lv2/multiarch-only.lv2/manifest.ttl", root);
    unlink(dir);
    found = proc_find_lv2_bundle(list, uri, NULL);
    check(found == NULL, "sabotage: its manifest removed, it is no longer found");
    free(found);

    snprintf(dir, sizeof(dir), "%s/home/.lv2", root);
    make_bundle(dir, "multiarch-only.lv2");
    found = proc_find_lv2_bundle(list, uri, NULL);
    check(found && strstr(found, "/home/.lv2/multiarch-only.lv2"), "a bundle only in ~/.lv2 is found, the ~ being $HOME");
    free(found);

    printf("multiarch: %s\n", failures ? "FAILED" : "ok");
    return failures ? 1 : 0;
}
