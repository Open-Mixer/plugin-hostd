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

/* A format the daemon has never heard of, registered here and nowhere else, goes through add, param_set, pin and remove with
 * no change to the protocol: the table's row is all it needs. And a row with a capability missing is refused by
 * formats_register, with the missing one named, so a half-written format is a red test and not a daemon that starts.
 *
 * The third format is "fake3": uri prefix "fake3:" kept for the worker, one file beside the plugin pinned (as a
 * single-file format does), no layout check, pools allowed, the worker answers the instance verbs. It is served by
 * tests/fake-host, given on the command line. */

#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <plugin-hostd-protocol/errors.h>
#include <plugin-db/pin.h>
#include <plugin-hostd-protocol/surface.h>

#include "conf.h"
#include "formats.h"
#include "pins.h"
#include "supervisor.h"

static int failures, checks;

static void check(int ok, const char *what)
{
    checks++;
    if (!ok)
    {
        failures++;
        printf("FAIL format: %s\n", what);
    }
}

static void check_reply(char *got, const char *want, const char *what)
{
    char text[256];

    checks++;
    if (strcmp(got, want))
    {
        failures++;
        snprintf(text, sizeof(text), "%s: got '%s', wanted '%s'", what, got, want);
        printf("FAIL format: %s\n", text);
    }
    free(got);
}

static char g_worker[PATH_MAX];

static const char *fake3_worker(const conf_t *conf)
{
    (void)conf;
    return g_worker;
}

/* fake3:<path>: the file at <path> is what the host loads; a pin holds its basename */
static int fake3_collect(const char *uri, const char *search, char *root, size_t size, names_t *files)
{
    const char *path = uri + strlen("fake3:"), *slash = strrchr(path, '/');

    (void)search;
    if (!slash)
        return pin_refuse(uri, path, "is not a path");
    snprintf(root, size, "%.*s", (int)(slash - path), path);
    names_add(files, slash + 1);
    return SUCCESS;
}

/* fake3 hands its uris to fake4 while g_route is set: a row reached by another row, as the lv2 row hands its uris to the adapter's */
static int g_route;

static const char *fake3_route(const conf_t *conf, const char *uri)
{
    (void)conf;
    (void)uri;
    return g_route ? "fake4" : NULL;
}

static format_t fake4(void)
{
    format_t f;

    memset(&f, 0, sizeof(f));
    f.name = "fake4";
    f.routed = 1;
    f.worker_prefix = "wp:";
    f.worker = fake3_worker;
    f.pin_collect = fake3_collect;
    f.native_instance_verbs = 1;
    return f;
}

static char *fake3_narrow(const conf_t *conf, const char *dir, const char *const *uris, int n)
{
    (void)conf;
    (void)uris;
    (void)n;
    return strdup(dir);
}

static format_t fake3(void)
{
    format_t f;

    memset(&f, 0, sizeof(f));
    f.name = "fake3";
    f.prefix = "fake3:";
    f.worker = fake3_worker;
    f.pin_collect = fake3_collect;
    f.native_instance_verbs = 1;
    f.route = fake3_route;
    return f;
}

static void rejected_row(const format_t *f, const char *what)
{
    int before = formats_count();

    check(formats_register(f) == -1, what);
    check(formats_count() == before, "a refused row leaves the table as it was");
}

/* lv2://host/a is a plugin's own uri: only a prefix written in front of one is taken off, and once */
static void a_uri_whose_scheme_is_the_prefix_is_whole(void)
{
    static const char *const is[][2] = { { "lv2://host/a", "lv2://host/a" }, { "lv2:lv2://host/a", "lv2://host/a" },
                                         { "lv2:urn:a", "urn:a" }, { "lv2:http://host/a", "http://host/a" }, { "urn:a", "urn:a" } };
    const char *worker_uri;
    size_t n;

    for (n = 0; n < sizeof(is) / sizeof(is[0]); n++)
    {
        check(format_of_uri(is[n][0], &worker_uri) == format_by_name(PHD_FORMAT_LV2), "the uri is an LV2 plugin's");
        check(!strcmp(worker_uri, is[n][1]), is[n][0]);
    }
}

/* the answer carries the reason of the very refusal it is about, on one line whatever a file is called */
static void a_refusal_keeps_its_reason_for_the_answer(void)
{
    int code = pin_refuse("urn:a", "odd\nname.so", "changed");

    check(!strcmp(pins_why("urn:a", code), "odd name.so changed"), "the reason is one line");
    check(!strcmp(pins_why("lv2:urn:a", code), "odd name.so changed"), "the plugin's other spelling has it too");
    check(!*pins_why("urn:b", code), "another plugin has no reason of this one");
    check(!*pins_why("urn:a", code - 1), "nor has another code");
}

/* the reason of an adapter refusal is the whole reply line after the error code: omx-clap-core names the features it
 * is missing after hosting.features.missing, and the reason is that line, never its first word. A line longer than the
 * buffer keeps the whole words that fit, never a word cut */
static void the_refusal_reason_is_the_whole_line(void)
{
    static const char pair[] = "hosting.features.missing http://lv2plug.in/ns/ext/buf-size#fixedBlockLength "
                               "http://lv2plug.in/ns/ext/buf-size#powerOf2BlockLength";
    char why[PHD_LINE_MAX], small[64], line[PHD_LINE_MAX];

    snprintf(line, sizeof(line), "resp -102 %s\n", pair);
    lv2_refusal_reason(line, why, sizeof(why));
    check(strcmp(why, pair) == 0, "the reason is the whole line after the code, each feature it names kept");
    lv2_refusal_reason("resp -102 hosting.features.midi-in-fed-empty\r\n", why, sizeof(why));
    check(strcmp(why, "hosting.features.midi-in-fed-empty") == 0, "a code alone is the reason, the line end left out");
    lv2_refusal_reason("resp -102 hosting.features.missing  a\tb  \n", why, sizeof(why));
    check(strcmp(why, "hosting.features.missing  a\tb") == 0, "the line as the worker wrote it, its trailing blanks left out");
    lv2_refusal_reason("resp -102", why, sizeof(why));
    check(strcmp(why, PHD_WORD_NONE) == 0, "a refusal that names nothing has no reason");
    lv2_refusal_reason("resp -102   \n", why, sizeof(why));
    check(strcmp(why, PHD_WORD_NONE) == 0, "blanks alone are no reason");
    lv2_refusal_reason(line, small, sizeof(small));
    check(strcmp(small, "hosting.features.missing") == 0, "a line too long for the buffer keeps its whole words, no URI cut");
    lv2_refusal_reason("resp -102 http://lv2plug.in/ns/ext/buf-size#powerOf2BlockLength-and-more-than-sixty-four-bytes", small,
                       sizeof(small));
    check(strcmp(small, PHD_WORD_NONE) == 0, "a first word too long for the buffer is no reason rather than a cut one");
}

static void capabilities_are_required(void)
{
    format_t f;

    f = fake3();
    f.name = NULL;
    rejected_row(&f, "a format with no name is refused");
    f = fake3();
    f.name = PHD_FORMAT_ANY;
    rejected_row(&f, "a format named like the word for every format is refused");
    f = fake3();
    f.worker = NULL;
    rejected_row(&f, "a format with no worker is refused");
    f = fake3();
    f.pin_collect = NULL;
    rejected_row(&f, "a format that does not say which files its pin holds is refused");
    f = fake3();
    f.prefix = NULL;
    rejected_row(&f, "a format no uri can reach is refused");
    f = fake3();
    f.native_instance_verbs = 0;
    rejected_row(&f, "a format whose instance verbs nobody answers is refused");
    f = fake3();
    f.narrow_world = fake3_narrow;
    rejected_row(&f, "a format that narrows its world with nowhere to carry it is refused");
    f = fake3();
    f.name = PHD_FORMAT_CLAP;
    rejected_row(&f, "a name that is taken is refused");
    f = fake3();
    f.prefix = "cl";
    rejected_row(&f, "a prefix that another prefix starts with is refused");
    f = fake3();
    f.fallback = 1;
    rejected_row(&f, "a second fallback is refused");
    f = fake4();
    f.prefix = "fake4:";
    rejected_row(&f, "a routed row that also claims uris by a prefix is refused");
    f = fake4();
    f.fallback = 1;
    rejected_row(&f, "a routed row that is also a fallback is refused");
    f = fake4();
    f.worker_prefix = "";
    rejected_row(&f, "a row whose worker is given an empty prefix is refused");
}

static void write_file(const char *path, const char *text)
{
    FILE *file = fopen(path, "w");

    if (file)
    {
        fputs(text, file);
        fclose(file);
    }
}

static int contains(char *text, const char *needle)
{
    int found = strstr(text, needle) != NULL;

    free(text);
    return found;
}

/* the digest of the file at `path`, asked as the daemon asks it */
static int digest(const char *path, char hex[PHD_SHA256_HEX_LEN + 1])
{
    int fd = open(path, O_RDONLY | O_CLOEXEC), rc = -1;
    struct stat st;

    if (fd >= 0 && fstat(fd, &st) == 0)
        rc = pins_fd_digest(fd, &st, hex);
    if (fd >= 0)
        close(fd);
    return rc;
}

/* a digest kept in a hold is given for the very file it was taken of and for no other: another file, a file renamed over it
 * and one whose bytes were replaced in place are hashed */
static void a_digest_kept_in_a_hold_is_of_that_file_as_it_was(const char *root)
{
    char one[PATH_MAX], two[PATH_MAX], hex[PHD_SHA256_HEX_LEN + 1], want[PHD_SHA256_HEX_LEN + 1];
    struct stat before, now;
    int tries;

    snprintf(one, sizeof(one), "%s/kept.one", root);
    snprintf(two, sizeof(two), "%s/kept.two", root);
    write_file(one, "the first");
    write_file(two, "the other");
    pins_hold();
    phd_sha256_hex("the first", 9, want);
    check(digest(one, hex) == 0 && !strcmp(hex, want), "kept digest: a file has its own");
    check(digest(one, hex) == 0 && !strcmp(hex, want), "kept digest: and the same when it is asked again");
    phd_sha256_hex("the other", 9, want);
    check(digest(two, hex) == 0 && !strcmp(hex, want), "kept digest: another file of that size has its own");
    /* the same inode and size: only its change time tells, which a clock of whole ticks moves at the next one */
    stat(one, &before);
    for (tries = 0, now = before; tries < 1000 && now.st_ctim.tv_sec == before.st_ctim.tv_sec &&
                                  now.st_ctim.tv_nsec == before.st_ctim.tv_nsec; tries++)
    {
        usleep(1000);
        write_file(one, "the third");
        stat(one, &now);
    }
    check(now.st_ino == before.st_ino && now.st_size == before.st_size, "kept digest: replaced in place, the same size");
    phd_sha256_hex("the third", 9, want);
    check(digest(one, hex) == 0 && !strcmp(hex, want), "kept digest: a file whose bytes were replaced is hashed again");
    check(rename(two, one) == 0, "kept digest: another file is renamed over it");
    phd_sha256_hex("the other", 9, want);
    check(digest(one, hex) == 0 && !strcmp(hex, want), "kept digest: a file renamed over it has its own");
    pins_release();
    check(digest(one, hex) == 0 && !strcmp(hex, want), "kept digest: with no add being answered a file has its own, and one written a moment ago is kept no longer");
    check(digest(root, hex) == -1, "kept digest: what cannot be read has none");
    unlink(one);
    unlink(two);
}

/* the digest asked for with the fstat of one file and the descriptor of another: the first's when it is kept, else the
 * second's, which tells one kept from one taken again */
static int kept(const char *path, const char *other, const char *hex)
{
    int fd = open(other, O_RDONLY | O_CLOEXEC), rc;
    char got[PHD_SHA256_HEX_LEN + 1] = "";
    struct stat st;

    rc = fd >= 0 && stat(path, &st) == 0 && pins_fd_digest(fd, &st, got) == 0 && !strcmp(got, hex);
    if (fd >= 0)
        close(fd);
    return rc;
}

/* a digest that outlives the add is given for its file unchanged and no other: any one of the device, the inode, the size, the
 * modification time and the change time that differs hashes the file again, and so do bytes replaced in place at the same
 * size with the modification time put back. `old` has a digest that is kept, `other` is another file. */
static void a_digest_that_outlives_the_add_is_of_that_very_file(const char *old, const char *other)
{
    static const char *const field[] = { "device", "inode", "size", "modification time", "change time" };
    char hex[PHD_SHA256_HEX_LEN + 1], want[PHD_SHA256_HEX_LEN + 1], said[128];
    struct stat st, was;
    size_t n;

    check(digest(old, hex) == 0 && kept(old, other, hex), "kept digest: the old file's is kept still");
    stat(old, &was);
    for (n = 0; n < sizeof(field) / sizeof(field[0]); n++)
    {
        char got[PHD_SHA256_HEX_LEN + 1] = "";
        int fd = open(other, O_RDONLY | O_CLOEXEC);

        st = was;
        st.st_dev += n == 0;
        st.st_ino += n == 1;
        st.st_size += n == 2;
        st.st_mtim.tv_nsec += n == 3;
        st.st_ctim.tv_nsec += n == 4;
        snprintf(said, sizeof(said), "kept digest: a file whose %s differs is hashed again", field[n]);
        /* the one before took the place of the inode's digest */
        check(digest(old, hex) == 0 && kept(old, other, hex), "kept digest: the old file's is there to be given");
        check(fd >= 0 && pins_fd_digest(fd, &st, got) == 0 && strcmp(got, hex) != 0, said);
        if (fd >= 0)
            close(fd);
    }
    write_file(old, "replaced here!!");
    utimensat(AT_FDCWD, old, (const struct timespec[]){ was.st_atim, was.st_mtim }, 0);
    stat(old, &st);
    check(st.st_ino == was.st_ino && st.st_size == was.st_size && st.st_mtim.tv_sec == was.st_mtim.tv_sec &&
              st.st_mtim.tv_nsec == was.st_mtim.tv_nsec, "kept digest: the bytes replaced leave the inode, the size and the modification time");
    phd_sha256_hex("replaced here!!", 15, want);
    check(digest(old, hex) == 0 && !strcmp(hex, want), "kept digest: a file replaced in place is hashed again");
}

/* a digest outlives the add it was taken for when its file had stood unchanged, and not when it changed a moment before: that
 * one can change again and show the same change time (plugin-hostd#198) */
static void a_digest_outlives_the_add_when_its_file_stood_unchanged(const char *root)
{
    char recent[PATH_MAX], old[PATH_MAX], hex[PHD_SHA256_HEX_LEN + 1];

    snprintf(recent, sizeof(recent), "%s/recent", root);
    snprintf(old, sizeof(old), "%s/old", root);
    write_file(old, "stood unchanged");
    sleep(4);   /* more than the three seconds a file must stand */
    write_file(recent, "written just now");
    pins_hold();
    check(digest(old, hex) == 0 && kept(old, recent, hex), "kept digest: of an old file, while the add is answered");
    pins_release();
    check(kept(old, recent, hex), "kept digest: and for the add after it");
    pins_hold();
    check(digest(recent, hex) == 0 && kept(recent, old, hex), "kept digest: of a file written just now, while the add is answered");
    pins_release();
    check(!kept(recent, old, hex), "kept digest: and not for the add after it");
    check(digest(recent, hex) == 0 && !kept(recent, old, hex), "kept digest: nor when it was asked for with no add being answered");
    a_digest_that_outlives_the_add_is_of_that_very_file(old, recent);
    unlink(recent);
    unlink(old);
}

int main(int argc, char **argv)
{
    char root[PATH_MAX], plugin[PATH_MAX], uri[PATH_MAX + 16], store[PATH_MAX], files[PATH_MAX + 128], hex[PHD_SHA256_HEX_LEN + 1];
    char layout[PHD_SHA256_HEX_LEN + 64], good_hex[PHD_SHA256_HEX_LEN + 1];
    const char *base = getenv("PLUGIN_HOSTD_FORMAT_TEST_DIR");
    format_t f = fake3();
    conf_t conf;
    int index;

    if (argc != 2 || !base)
    {
        fprintf(stderr, "usage: PLUGIN_HOSTD_FORMAT_TEST_DIR=<scratch> %s <fake-host>\n", argv[0]);
        return 2;
    }
    snprintf(g_worker, sizeof(g_worker), "%s", argv[1]);
    snprintf(root, sizeof(root), "%s/format-test.%d", base, (int)getpid());
    mkdir(root, 0700);
    snprintf(plugin, sizeof(plugin), "%s/plugin.f3", root);
    snprintf(uri, sizeof(uri), "fake3:%s", plugin);
    snprintf(store, sizeof(store), "%s/pins", root);

    capabilities_are_required();
    the_refusal_reason_is_the_whole_line();
    a_digest_kept_in_a_hold_is_of_that_file_as_it_was(root);
    a_digest_outlives_the_add_when_its_file_stood_unchanged(root);

    index = formats_register(&f);
    check(index == formats_count() - 1 && index >= 2, "the third format joins the table");
    check(format_by_name("fake3") == index, "it is found by its name");
    check(format_of_uri(uri, NULL) == index, "its uri reaches it");
    check(format_of_uri("urn:some:lv2", NULL) == format_by_name(PHD_FORMAT_LV2), "a bare uri is still the fallback's");
    a_uri_whose_scheme_is_the_prefix_is_whole();
    a_refusal_keeps_its_reason_for_the_answer();

    conf_defaults(&conf);
    snprintf(conf.state_root, sizeof(conf.state_root), "%s", root);
    snprintf(conf.mod_host, sizeof(conf.mod_host), "%s", g_worker);
    snprintf(conf.clap_host, sizeof(conf.clap_host), "%s", g_worker);
    snprintf(conf.pin_mode, sizeof(conf.pin_mode), "%s", PHD_PIN_MODE_STRICT);
    snprintf(conf.pin_store, sizeof(conf.pin_store), "%s", store);
    conf.require_pins = 1;
    conf.ready_timeout_ms = 4000;
    check(conf_check(&conf) == 0, "the settings are consistent");
    check(pins_init(conf.pin_store, "") == 0, "the pin store starts empty");
    sup_init(&conf);

    write_file(plugin, "third format, build one");
    {
        FILE *file = fopen(plugin, "rb");
        char bytes[64];
        size_t got = file ? fread(bytes, 1, sizeof(bytes), file) : 0;

        if (file)
            fclose(file);
        phd_sha256_hex(bytes, got, good_hex);
    }
    snprintf(hex, sizeof(hex), "%s", good_hex);
    snprintf(layout, sizeof(layout), PHD_PIN_LAYOUT_SCHEME PHD_PIN_SCHEME_SEPARATOR "%s", good_hex);
    snprintf(files, sizeof(files), "plugin.f3" PHD_PIN_DIGEST_SEPARATOR "%s", hex);

    /* add: no pin, no worker */
    check_reply(sup_add(uri, 0, NULL, NULL), "resp -508 no pin", "an unpinned plugin of the new format is refused");
    check(pins_set(uri, files, layout, NULL, NULL) == SUCCESS, "pin: the pin of the new format's plugin is taken");
    check_reply(sup_add(uri, 0, NULL, NULL), "resp 0", "add: the pinned plugin is added");
    check(contains(sup_worker_list(), ":fake3:"), "the worker list names the new format");

    /* param */
    check_reply(sup_call(0, "param_set 0 gain 0.5"), "resp 0", "param: the worker answers a parameter set");

    /* pin: a changed file is refused by the rule of the table's row, with no worker for it */
    write_file(plugin, "third format, build two");
    check_reply(sup_add(uri, 1, NULL, NULL), "resp -509 plugin.f3 differs from its pin", "pin: a changed file of the new format is refused");
    write_file(plugin, "third format, build one");
    check_reply(sup_add(uri, 1, NULL, NULL), "resp 1", "pin: the file back, the add passes");

    /* a row reached by routing: no uri's prefix claims it, another row hands uris to it, and its worker is given them with its prefix */
    f = fake4();
    check(formats_register(&f) == formats_count() - 1, "a routed row joins the table");
    check(format_of_uri("fake4:x", NULL) != format_by_name("fake4"), "no uri reaches a routed row by itself");
    check(format_route(&conf, index, uri) == index, "a row that routes nowhere runs its own uris");
    g_route = 1;
    check(format_route(&conf, index, uri) == format_by_name("fake4"), "a row that routes names the row that runs the uri");
    check_reply(sup_add(uri, 5, NULL, NULL), "resp 5", "add: a routed uri is added to the routed row's worker");
    check(contains(sup_worker_list(), ":fake4:"), "the worker list names the routed row");
    check_reply(sup_remove(5), "resp 0", "remove: the routed instance goes");
    g_route = 0;

    /* policy and environment resolve the new name through the table */
    check_reply(sup_policy_set("fake3", "pool:shared"), "resp 0", "policy: the new format's name is accepted");
    check_reply(sup_worker_env("fake3", "-", "5"), "resp 0", "env: the new format's name is accepted");
    check_reply(sup_policy_set("nothing", "own"), "resp -902", "policy: a name outside the table is refused");

    /* remove */
    check_reply(sup_remove(1), "resp 0", "remove: the second instance goes");
    check_reply(sup_remove(0), "resp 0", "remove: the first instance goes");
    check_reply(sup_worker_list(), "resp 0", "remove: no worker is left");

    sup_finish();
    printf("%d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
