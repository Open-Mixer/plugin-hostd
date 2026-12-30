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

/* src/proc.c's readers of /proc against text written out by hand, in the shape the kernel writes it: a stat line whose
 * command name holds spaces and parentheses, an smaps_rollup with its Pss_ lines, and then the two files of this very
 * process, whose CPU time is spent here and counted by the CPU it used, not by the clock. And the memory of a tree of
 * processes (src/proctree.c), read while its children end. */

#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include "proc.h"
#include "proctree.h"

#define SHARED_MB 64L
#define SHARERS   8

static int failures;

static void check(int ok, const char *what)
{
    if (!ok)
    {
        failures++;
        printf("FAIL proc: %s\n", what);
    }
}

/* a program whose children map the memory it shares with them and end, for ever */
static void share_and_end(void)
{
    const long page = sysconf(_SC_PAGESIZE);
    volatile char *m = mmap(NULL, SHARED_MB << 20, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);

    if (m == MAP_FAILED)
        _exit(1);
    memset((void *)m, 1, SHARED_MB << 20);
    for (;;)
    {
        for (int n = 0; n < SHARERS; n++)
            if (fork() == 0)
            {
                for (long at = 0; at < SHARED_MB << 20; at += page)
                    (void)m[at];
                _exit(0);
            }
        while (wait(NULL) > 0)
            ;
    }
}

/* one reader for the numbers in /proc and for a server's environment: a list that does not fit is no list, since a cut one
 * would name a folder that is not there */
static void test_a_file_of_a_process_is_read_whole_or_not_at_all(void)
{
    static char big[1 << 20];
    char small[8];
    ssize_t n = proc_file(getpid(), "cmdline", big, sizeof(big));
    char *exact = n > 0 ? malloc((size_t)n + 1) : NULL;

    check(n >= (ssize_t)sizeof(small) && big[n] == '\0', "the whole command line is read, with a NUL behind it");
    check(exact && proc_file(getpid(), "cmdline", exact, (size_t)n + 1) == n && !memcmp(exact, big, (size_t)n + 1),
          "it fits where there is room for it and its NUL");
    check(exact && proc_file(getpid(), "cmdline", exact, (size_t)n) == -1, "a file that does not fit is refused by one byte");
    check(proc_file(getpid(), "cmdline", small, sizeof(small)) == -1, "a file that does not fit is refused");
    check(proc_file(2147483000, "cmdline", small, sizeof(small)) == -1, "a process that is not there has no file");
    free(exact);
}

/* the pages of a child that ends between the read of the tree and the read of its share were counted whole: nine
 * programs over the same 64 MB "held" up to 576. Read one after the other while the others end, their shares come to
 * 64 * (1 + 1/2 + ... + 1/9) = 181 MB at the most */
static void test_a_program_that_has_ended_holds_no_memory(void)
{
    const pid_t root = fork();
    long long most = 0, kb;

    if (root == 0)
    {
        setpgid(0, 0);
        share_and_end();
    }
    check(root > 0, "a program is started");
    if (root <= 0)
        return;
    setpgid(root, root);
    for (int look = 0; look < 3000; look++)
        if ((kb = proctree_over_kb(root, (SHARED_MB * 4) << 10)) > most)
            most = kb;
    check(waitpid(root, NULL, WNOHANG) == 0, "the program runs through every look");
    if (most)
        printf("FAIL proc: the tree was said to hold %lld MB\n", most >> 10);
    check(most == 0, "a program that ended while its tree was read holds nothing");
    proctree_kill(root);
    waitpid(root, NULL, 0);
}

static void write_manifest(const char *dir, const char *bundle, const char *text)
{
    char path[PATH_MAX];
    FILE *f;

    snprintf(path, sizeof(path), "%s/%s", dir, bundle);
    mkdir(path, 0755);
    snprintf(path, sizeof(path), "%s/%s/manifest.ttl", dir, bundle);
    f = fopen(path, "w");
    fputs(text, f);
    fclose(f);
}

/* omx-modgui-sync writes a bundle that names the plugin and holds only its GUI; it may come first on the path */
static void test_bundle_lookup(void)
{
    static const char *const uri = "http://example.org/fil#stereo";
    static const char *const gui = "<http://example.org/fil#stereo>\n    modgui:gui [ ] .\n";
    static const char *const real =
        "@prefix fil: <http://example.org/fil#> .\nfil:stereo a lv2:Plugin ; lv2:binary <fil.so> .\n";
    char root[] = "/tmp/proc_test.XXXXXX", first[PATH_MAX], second[PATH_MAX], path[PATH_MAX * 2 + 1], *found;

    check(mkdtemp(root) != NULL, "a scratch directory");
    snprintf(first, sizeof(first), "%s/a", root);
    snprintf(second, sizeof(second), "%s/b", root);
    mkdir(first, 0755);
    mkdir(second, 0755);
    write_manifest(first, "omx-modgui-fil.lv2", gui);
    snprintf(path, sizeof(path), "%s:%s", first, second);
    found = proc_find_lv2_bundle(path, uri, NULL);
    check(found && strstr(found, "omx-modgui-fil.lv2"), "with no other bundle, the one that names the plugin");
    free(found);
    write_manifest(second, "fil.lv2", real);
    found = proc_find_lv2_bundle(path, uri, NULL);
    check(found && strstr(found, "/fil.lv2"), "the bundle with the binary, not the GUI bundle earlier on the path");
    free(found);
    write_manifest(first, "aaa-gui.lv2", gui);
    write_manifest(first, "zzz-gui.lv2", gui);
    found = proc_find_lv2_bundle(path, uri, NULL);
    check(found && strstr(found, "/fil.lv2"), "the binary's bundle whichever order the directory lists them");
    free(found);
    check(proc_find_lv2_bundle(path, "http://example.org/other", NULL) == NULL, "a plugin no manifest names has no bundle");
}


/* a plugin found once is found again with one manifest read, not a walk of the path: the daemon looks a plugin up on every
 * add, and a Zynthian's path holds hundreds of bundles. A bundle that moved, or no longer holds the plugin, is not
 * answered from memory; a bundle that only names it (a GUI bundle) is never remembered, so a binary installed later
 * still wins */
static void test_bundle_lookup_remembers(void)
{
    static const char *const uri = "http://example.org/late#mono";
    static const char *const real =
        "@prefix late: <http://example.org/late#> .\nlate:mono a lv2:Plugin ; lv2:binary <late.so> .\n";
    static const char *const other = "<http://example.org/other> a lv2:Plugin ; lv2:binary <o.so> .\n";
    char root[] = "/tmp/proc_test.XXXXXX", dir[PATH_MAX], moved[PATH_MAX * 2], from[PATH_MAX * 2], name[64], *found;
    unsigned long reads;
    int k;

    check(mkdtemp(root) != NULL, "a scratch directory");
    snprintf(dir, sizeof(dir), "%s/lv2", root);
    mkdir(dir, 0755);
    for (k = 0; k < 40; k++)
    {
        snprintf(name, sizeof(name), "other%02d.lv2", k);
        write_manifest(dir, name, other);
    }
    write_manifest(dir, "late.lv2", real);
    found = proc_find_lv2_bundle(dir, uri, NULL);
    check(found && strstr(found, "/late.lv2"), "the plugin's bundle among forty others");
    free(found);
    reads = proc_manifest_reads;
    found = proc_find_lv2_bundle(dir, uri, NULL);
    check(found && strstr(found, "/late.lv2") && proc_manifest_reads - reads == 1,
          "found again with one manifest read, not a walk of the path");
    free(found);
    /* the bundle moves: the remembered one is gone, and the walk finds where it is now */
    snprintf(from, sizeof(from), "%s/late.lv2", dir);
    snprintf(moved, sizeof(moved), "%s/zz-late.lv2", dir);
    check(rename(from, moved) == 0, "the bundle moved");
    found = proc_find_lv2_bundle(dir, uri, NULL);
    check(found && strstr(found, "/zz-late.lv2"), "a moved bundle is found where it is now, not where it was");
    free(found);
    /* the bundle no longer holds the plugin: no bundle, not the remembered one */
    write_manifest(dir, "zz-late.lv2", other);
    found = proc_find_lv2_bundle(dir, uri, NULL);
    check(found == NULL, "a bundle that no longer names the plugin is not answered from memory");
    free(found);
}

/* the data bundles of a plugin are walked for once: while no directory of the path changes no manifest is read again,
 * and a bundle added is found */
static int count_bundle(void *ctx, const char *bundle)
{
    (void)bundle;
    (*(int *)ctx)++;
    return 0;
}

static void test_preset_bundles_remembered(void)
{
    static const char *const uri = "http://example.org/piano";
    static const char *const plugin = "<http://example.org/piano> a lv2:Plugin ; lv2:binary <piano.so> .\n";
    static const char *const preset =
        "<p.ttl> a <http://lv2plug.in/ns/ext/presets#Preset> ; lv2:appliesTo <http://example.org/piano> .\n";
    static const char *const other = "<http://example.org/other> a lv2:Plugin ; lv2:binary <o.so> .\n";
    char root[] = "/tmp/proc_test.XXXXXX", dir[PATH_MAX], name[64];
    unsigned long reads;
    int k, seen = 0;

    check(mkdtemp(root) != NULL, "a scratch directory");
    snprintf(dir, sizeof(dir), "%s/lv2", root);
    mkdir(dir, 0755);
    for (k = 0; k < 40; k++)
    {
        snprintf(name, sizeof(name), "other%02d.lv2", k);
        write_manifest(dir, name, other);
    }
    write_manifest(dir, "piano.lv2", plugin);
    write_manifest(dir, "piano-presets.lv2", preset);
    check(proc_lv2_preset_bundles(dir, uri, count_bundle, &seen) == 1 && seen == 1,
          "one data bundle among forty-one, the plugin's own bundle not one of them");
    reads = proc_manifest_reads;
    seen = 0;
    check(proc_lv2_preset_bundles(dir, uri, count_bundle, &seen) == 1 && seen == 1 && proc_manifest_reads == reads,
          "found again with no manifest read while the directory is unchanged");
    write_manifest(dir, "user-presets.lv2", preset);
    seen = 0;
    check(proc_lv2_preset_bundles(dir, uri, count_bundle, &seen) == 2 && seen == 2,
          "a bundle added to the directory is found: the walk is made again");
}

static int g_new_is_lower;

/** a version of a bundle by its directory's name: new.lv2's is the higher, or the lower as the test says */
static void version_by_name(const char *bundle, const char *uri, long *minor, long *micro)
{
    (void)uri;
    *minor = strstr(bundle, "/new.lv2") ? (g_new_is_lower ? 0 : 2) : 1;
    *micro = 0;
}

/* a bundle whose directory is there before its manifest, as every install writes it: a look between the two finds the old
 * bundle, and what comes after changes no directory of the path. The answer is of the bundles as they are, not as that
 * look left them: a pin held against the old bundle's files would admit the new one's code (plugin-hostd#198) */
static void test_a_bundle_seen_half_written(void)
{
    static const char *const uri = "http://example.org/organ";
    static const char *const plugin = "<http://example.org/organ> a lv2:Plugin ; lv2:binary <organ.so> .\n";
    static const char *const preset =
        "<p.ttl> a <http://lv2plug.in/ns/ext/presets#Preset> ; lv2:appliesTo <http://example.org/organ> .\n";
    char root[] = "/tmp/proc_test.XXXXXX", dir[PATH_MAX], half[PATH_MAX * 2], *found;
    struct stat before, after;
    int k, seen = 0;

    check(mkdtemp(root) != NULL, "a scratch directory");
    snprintf(dir, sizeof(dir), "%s/lv2", root);
    mkdir(dir, 0755);
    write_manifest(dir, "organ.lv2", plugin);
    /* first a directory with a manifest opened and not written yet, and one alone, looked at so */
    write_manifest(dir, "new.lv2", "");
    snprintf(half, sizeof(half), "%s/presets.lv2", dir);
    mkdir(half, 0755);
    found = proc_find_lv2_bundle(dir, uri, version_by_name);
    check(found && strstr(found, "/organ.lv2"), "a look while the new bundle's manifest is empty finds the old one");
    free(found);
    /* then one written, and only then the other: each is noticed alone, and no bundle was added by the path's directory */
    check(stat(dir, &before) == 0, "the path's directory");
    write_manifest(dir, "new.lv2", plugin);
    found = proc_find_lv2_bundle(dir, uri, version_by_name);
    check(found && strstr(found, "/new.lv2"), "a manifest written in its place: the new bundle, the higher version");
    free(found);
    for (k = 0; k < 2; k++)
        check(proc_lv2_preset_bundles(dir, uri, count_bundle, &seen) == 0 && seen == 0, "no data bundle, asked twice");
    write_manifest(dir, "presets.lv2", preset);
    check(proc_lv2_preset_bundles(dir, uri, count_bundle, &seen) == 1 && seen == 1, "the data bundle is found once whole");
    check(stat(dir, &after) == 0 && before.st_ctim.tv_sec == after.st_ctim.tv_sec &&
          before.st_ctim.tv_nsec == after.st_ctim.tv_nsec, "a manifest written changes no directory of the path");
    /* the version is in a file the manifest links, which comes after it: the higher one is the one there now */
    free(proc_find_lv2_bundle(dir, uri, version_by_name));      // kept again: presets.lv2 has changed since
    g_new_is_lower = 1;
    check(strstr(found = proc_find_lv2_bundle(dir, uri, version_by_name), "/new.lv2") != NULL,
          "nothing written: the answer is the one kept");
    free(found);
    snprintf(half, sizeof(half), "%s/new.lv2/organ.ttl", dir);
    fclose(fopen(half, "w"));
    found = proc_find_lv2_bundle(dir, uri, version_by_name);
    check(found && strstr(found, "/organ.lv2"), "a file that came into the new bundle: the versions are read again");
    free(found);
    g_new_is_lower = 0;
}


/* a new plugin's add looks up its bundle and then its data bundles (the world of its worker): both are found by one walk
 * of the path, each manifest read once, never a walk each (plugin-hostd#422: 1027 manifests read per add from a path of
 * 507 bundles). A walk for the data bundles alone still finds them, and one made since a directory changed walks again */
static void test_one_walk_finds_both(void)
{
    static const char *const uri = "http://example.org/organ";
    static const char *const plugin = "<http://example.org/organ> a lv2:Plugin ; lv2:binary <organ.so> .\n";
    static const char *const preset =
        "<p.ttl> a <http://lv2plug.in/ns/ext/presets#Preset> ; lv2:appliesTo <http://example.org/organ> .\n";
    static const char *const other = "<http://example.org/other> a lv2:Plugin ; lv2:binary <o.so> .\n";
    char root[] = "/tmp/proc_test.XXXXXX", dir[PATH_MAX], name[64], what[128], *found;
    unsigned long reads, looks;
    int k, seen = 0;

    check(mkdtemp(root) != NULL, "a scratch directory");
    snprintf(dir, sizeof(dir), "%s/lv2", root);
    mkdir(dir, 0755);
    for (k = 0; k < 40; k++)
    {
        snprintf(name, sizeof(name), "other%02d.lv2", k);
        write_manifest(dir, name, other);
    }
    write_manifest(dir, "organ.lv2", plugin);
    write_manifest(dir, "organ-presets.lv2", preset);
    reads = proc_manifest_reads;
    found = proc_find_lv2_bundle(dir, uri, NULL);
    check(found && strstr(found, "/organ.lv2"), "the plugin's bundle among forty-one others");
    free(found);
    snprintf(what, sizeof(what), "the walk read each of the 42 manifests once: %lu reads", proc_manifest_reads - reads);
    check(proc_manifest_reads - reads == 42, what);
    reads = proc_manifest_reads;
    looks = proc_path_looks;
    check(proc_lv2_preset_bundles(dir, uri, count_bundle, &seen) == 1 && seen == 1,
          "its one data bundle, found by the walk that found its binary");
    snprintf(what, sizeof(what), "and no manifest read again for them: %lu reads", proc_manifest_reads - reads);
    check(proc_manifest_reads == reads, what);
    check(proc_path_looks == looks, "nor the path's manifests gone over again");
    /* a bundle added since: the walk is made again, and finds it */
    write_manifest(dir, "user-presets.lv2", preset);
    seen = 0;
    check(proc_lv2_preset_bundles(dir, uri, count_bundle, &seen) == 2 && seen == 2,
          "a data bundle added since the walk is found");
    /* the path looked at before anyone asks (plugin-hostd#198): the first lookup reads no manifest */
    write_manifest(dir, "late.lv2", other);
    proc_lv2_look(dir);
    reads = proc_manifest_reads;
    found = proc_find_lv2_bundle(dir, uri, NULL);
    check(found && strstr(found, "/organ.lv2"), "a path looked at before the first lookup: the bundle is found");
    free(found);
    check(proc_manifest_reads == reads, "and no manifest is read for it");
}

/* the bundle of the plugin `uri` on `path` is `want` there (none: NULL), and the lookup read `reads` manifests */
static void check_lookup(const char *path, const char *uri, const char *want, unsigned long reads, const char *what)
{
    const unsigned long before = proc_manifest_reads;
    char *found = proc_find_lv2_bundle(path, uri, NULL), text[512];
    const char *name = found ? strrchr(found, '/') + 1 : NULL;

    snprintf(text, sizeof(text), "%s: %s, wanted %s; %lu manifests read, wanted %lu", what, name ? name : "none",
             want ? want : "none", proc_manifest_reads - before, reads);
    check((want ? name && !strcmp(name, want) && !strncmp(found, path, strlen(path)) : !name) &&
          proc_manifest_reads - before == reads, text);
    free(found);
}

/* `text` in the manifest that is there, written over in its place, and its change time another one: a file system's clock
 * may be coarser than the time between two writes */
static void write_over(const char *dir, const char *bundle, const char *text)
{
    char path[PATH_MAX];
    struct stat was, now;

    snprintf(path, sizeof(path), "%s/%s/manifest.ttl", dir, bundle);
    check(stat(path, &was) == 0, "the manifest is there");
    do
    {
        usleep(1000);
        write_manifest(dir, bundle, text);
    } while (stat(path, &now) == 0 && now.st_ctim.tv_sec == was.st_ctim.tv_sec && now.st_ctim.tv_nsec == was.st_ctim.tv_nsec);
}

/* a plugin looked up for the first time is found in the manifests the last lookup read (plugin-hostd#173: ten new plugins
 * read the 931 manifests of a Zynthian's path ten times), and the answer is the disk's: a manifest written over, taken
 * away or put in a bundle that had none is read, and it alone; a bundle added, another path and a directory that cannot be
 * listed are listed again */
static void test_a_new_plugin_reads_no_manifest_again(void)
{
    static const char *const text = "<http://example.org/p%02d> a lv2:Plugin ; lv2:binary <p.so> .\n";
    char root[] = "/tmp/proc_test.XXXXXX", dir[PATH_MAX], second[PATH_MAX], path[PATH_MAX * 2 + 1], name[64], uri[64];
    char manifest[128];
    struct timespec times[2];
    struct stat st;
    FILE *file;
    int k, seen = 0;
    unsigned long reads;

    check(mkdtemp(root) != NULL, "a scratch directory");
    snprintf(dir, sizeof(dir), "%s/lv2", root);
    snprintf(second, sizeof(second), "%s/second", root);
    mkdir(dir, 0755);
    mkdir(second, 0755);
    for (k = 0; k < 40; k++)
    {
        snprintf(name, sizeof(name), "p%02d.lv2", k);
        snprintf(manifest, sizeof(manifest), text, k);
        write_manifest(dir, name, manifest);
    }
    snprintf(path, sizeof(path), "%s/bare.lv2", dir);
    mkdir(path, 0755);
    check_lookup(dir, "http://example.org/p00", "p00.lv2", 41, "the first plugin");
    for (k = 1; k < 20; k++)
    {
        snprintf(uri, sizeof(uri), "http://example.org/p%02d", k);
        snprintf(name, sizeof(name), "p%02d.lv2", k);
        check_lookup(dir, uri, name, 0, "each plugin after it");
    }
    reads = proc_manifest_reads;
    check(proc_lv2_preset_bundles(dir, "http://example.org/p20", count_bundle, &seen) == 0 && proc_manifest_reads == reads,
          "a plugin's data bundles are looked for in the same manifests");
    check_lookup(dir, "http://example.org/none", NULL, 0, "a plugin that is not there");
    write_over(dir, "p21.lv2", "<http://example.org/q21> a lv2:Plugin ; lv2:binary <p.so> .\n");
    check_lookup(dir, "http://example.org/q21", "p21.lv2", 1, "the plugin of a manifest written over, its size the same");
    check_lookup(dir, "http://example.org/p21", NULL, 0, "the plugin it named before");
    write_manifest(dir, "bare.lv2", "<http://example.org/bare> a lv2:Plugin ; lv2:binary <p.so> .\n");
    check_lookup(dir, "http://example.org/bare", "bare.lv2", 1, "the plugin of a bundle that had no manifest");
    snprintf(path, sizeof(path), "%s/p22.lv2/manifest.ttl", dir);
    check(unlink(path) == 0, "a manifest taken away");
    check_lookup(dir, "http://example.org/p22", NULL, 1, "its plugin");
    write_manifest(dir, "added.lv2", "<http://example.org/added> a lv2:Plugin ; lv2:binary <p.so> .\n");
    check_lookup(dir, "http://example.org/added", "added.lv2", 42, "the plugin of a bundle added");
    /* an archive unpacked over the directory gives it the archive's time again: the directory changed all the same */
    check(stat(dir, &st) == 0, "the directory's time");
    write_manifest(dir, "unpacked.lv2", "<http://example.org/unpacked> a lv2:Plugin ; lv2:binary <p.so> .\n");
    times[0] = st.st_atim;
    times[1] = st.st_mtim;
    check(utimensat(AT_FDCWD, dir, times, 0) == 0, "the directory's time set back");
    check_lookup(dir, "http://example.org/unpacked", "unpacked.lv2", 43, "the plugin of a bundle unpacked with its directory's time");
    /* the same directory by another name: the bundle is answered under the name asked */
    snprintf(path, sizeof(path), "%s/link", root);
    check(symlink(dir, path) == 0, "a link to the directory");
    check_lookup(path, "http://example.org/p24", "p24.lv2", 43, "a plugin on a path that is a link to the last one");
    write_manifest(second, "other.lv2", "<http://example.org/p23> a lv2:Plugin ; lv2:binary <p.so> .\n");
    check_lookup(second, "http://example.org/p23", "other.lv2", 1, "the plugin on another path");
    check_lookup(dir, "http://example.org/p23", "p23.lv2", 43, "the same plugin on the first path");
    /* a file where a directory of the path should be: what it holds is not known, so nothing is kept of the path */
    snprintf(path, sizeof(path), "%s/file", root);
    file = fopen(path, "w");
    check(file != NULL, "a file on the path");
    if (file)
        fclose(file);
    snprintf(path, sizeof(path), "%s:%s/file", second, root);
    check_lookup(path, "http://example.org/one", NULL, 1, "a plugin on a path that cannot all be listed");
    check_lookup(path, "http://example.org/two", NULL, 1, "the next one, the path listed again");
}

/* whether a program that is told the port binds it, with this one socket option and no other; 0 for none */
static int binds(int port, int option)
{
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    int one = 1, bound, fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);

    if (option)
        setsockopt(fd, SOL_SOCKET, option, &one, sizeof(one));
    bound = bind(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0;
    close(fd);
    return bound;
}

/* whether the kernel gives the port to another daemon that holds one for its own worker: a socket with both options that
 * asks for any port, out of a range of this one alone. -1 on a kernel that narrows no socket's range (before Linux 6.3) */
static int given(int port)
{
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    uint32_t range = (uint32_t)port << 16 | (uint32_t)port;
    int one = 1, got = -1, fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);

    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &one, sizeof(one));
    if (setsockopt(fd, IPPROTO_IP, 51 /* IP_LOCAL_PORT_RANGE */, &range, sizeof(range)) == 0)
        got = bind(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0;
    close(fd);
    return got;
}

/* a worker's ports are nobody else's from the moment they are chosen until the daemon is connected to the worker or gives
 * it up (issue 145): let go of in between, they went to another daemon's worker now and then. /bin/true stands for a
 * worker that never listens */
static void test_a_workers_ports_are_held_for_it(void)
{
    conf_t conf = { .ready_timeout_ms = 20000 };
    worker_ports_t ports;
    pid_t pid = 0;
    int fb_fd = 0, k;

    check(proc_spawn(&conf, "true", NULL, NULL, NULL, "/dev/null", &pid, &ports) == 0 && pid > 0, "a process is started");
    check(ports.port > 0 && ports.fb_port > 0 && ports.port != ports.fb_port, "two ports");
    for (k = 0; k < 2; k++)
    {
        int port = k ? ports.fb_port : ports.port;

        check(given(port) != 1, "another daemon is not given a held port");
        check(binds(port, SO_REUSEADDR), "a worker that binds with SO_REUSEADDR gets the port it is told");
        check(binds(port, SO_REUSEPORT), "and so does one that binds with SO_REUSEPORT");
    }
    check(proc_connect(&conf, pid, &ports, "/dev/null", &fb_fd) == PROC_EXITED && fb_fd == -1, "the process was gone before it listened");
    check(ports.hold == -1 && ports.fb_hold == -1 && binds(ports.port, 0) && binds(ports.fb_port, 0), "then nobody holds its ports");
    check(given(ports.port) != 0 && given(ports.fb_port) != 0, "and they go to whoever asks");
    check(proc_spawn(&conf, "true", NULL, NULL, NULL, "/no/such/folder/log", &pid, &ports) == -1, "a log that cannot be made");
    check(ports.hold == -1 && ports.fb_hold == -1 && binds(ports.port, 0) && binds(ports.fb_port, 0), "leaves no port held");
}

int main(void)
{
    long long u = -1, s = -1, kb = -1;
    double cpu = 0, later;
    volatile unsigned long spin = 0;
    unsigned long spun;

    test_bundle_lookup();
    test_bundle_lookup_remembers();
    test_preset_bundles_remembered();
    test_one_walk_finds_both();
    test_a_bundle_seen_half_written();
    test_a_new_plugin_reads_no_manifest_again();
    test_a_workers_ports_are_held_for_it();
    check(proc_parse_stat("1234 (plain) S 1 1234 1234 0 -1 4194560 100 0 0 0 7 3 0 0 20 0 1 0 100 1000000 50\n", &u, &s) == 0 &&
          u == 7 && s == 3, "utime 7 and stime 3 of a plain stat line");
    u = s = -1;
    check(proc_parse_stat("42 (my (odd) name) R 1 42 42 0 -1 4194560 9 0 1 0 123456 654321 0 0 20 0 1 0 100 1000000 50\n", &u, &s) == 0 &&
          u == 123456 && s == 654321, "a name with spaces and parentheses does not move the fields");
    check(proc_parse_stat("42 (x) R 1 42", &u, &s) == -1, "a line that ends before stime is refused");
    check(proc_parse_stat("42 (x) R 1 42 42 0 -1 4194560 9 0 1 0 abc 5 0\n", &u, &s) == -1, "a utime that is not a number is refused");
    check(proc_parse_stat("no name here", &u, &s) == -1, "a line with no name is refused");

    check(proc_parse_pss("Rss: 900 kB\nPss_Anon: 99 kB\nPss_File: 7 kB\nPss: 1234 kB\n", &kb) == 0 && kb == 1234,
          "Pss, not Pss_Anon or Pss_File");
    kb = -1;
    check(proc_parse_pss("Pss_Anon: 99 kB\nPss_File: 7 kB\n", &kb) == -1, "no Pss line: refused");
    check(proc_parse_pss("Pss: kB\n", &kb) == -1, "a Pss that is not a number is refused");

    check(proc_cpu_seconds(getpid(), &cpu) == 0, "this process's CPU time is read");
    /* spin in batches, reading the CPU time between them; a reader that never sees it grow ends the loop at the bound */
    for (int batch = 0; batch < 3000 && proc_cpu_seconds(getpid(), &later) == 0 && later < cpu + 0.03; batch++)
        for (int n = 0; n < 1000000; n++)
            spin++;
    spun = spin;
    check(spun > 0, "the loop ran");
    check(later >= cpu + 0.03, "the CPU time of a process that spins grows by what it spun");
    {
        struct rusage ru;
        double own;

        getrusage(RUSAGE_SELF, &ru);
        own = ru.ru_utime.tv_sec + ru.ru_utime.tv_usec / 1e6 + ru.ru_stime.tv_sec + ru.ru_stime.tv_usec / 1e6;
        proc_cpu_seconds(getpid(), &later);
        check(later > own - 0.05 && later < own + 0.05, "the CPU time is in seconds, and is what getrusage says of this process");
    }
    if (proc_pss_kb(getpid(), &kb) == 0)
        check(kb > 100 && kb < 100000000, "this process's Pss is a believable number of kB");
    else
        printf("skip proc: no smaps_rollup for this process\n");
    check(proc_cpu_seconds(2147483000, &cpu) == -1, "a process that is not there answers -1");
    test_a_file_of_a_process_is_read_whole_or_not_at_all();
    test_a_program_that_has_ended_holds_no_memory();
    if (failures)
        printf("proc: %d failed\n", failures);
    else
        printf("ok   proc_test\n");
    return failures ? 1 : 0;
}
