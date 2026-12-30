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

#include <errno.h>
#include <getopt.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <pwd.h>
#include <semaphore.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <omx-contract/check.h>
#include <plugin-hostd-protocol/errors.h>
#include <plugin-hostd-protocol/socket.h>
#include <plugin-hostd-protocol/utils.h>

#include "claim.h"
#include "conf.h"
#include "confine.h"
#include "descriptions.h"
#include "descriptions_open.h"
#include "descriptors.h"
#include "floors.h"
#include "formats.h"
#include "history.h"
#include "home.h"
#include "machine.h"
#include "monitor.h"
#include "observe.h"
#include "pins.h"
#include "proc.h"
#include "qualcost.h"
#include "qualify.h"
#include "relay.h"
#include "server_env.h"
#include "session.h"
#include "supervisor.h"
#include "verbs.h"
#include "writer.h"

/* the version is packaging/plugin-hostd.spec's Version:, passed by the Makefile (-DVERSION): no copy here */
#ifndef VERSION
#error "VERSION is passed by the Makefile from packaging/plugin-hostd.spec"
#endif

#ifndef SOCKET_HAS_USERS
#error "the ports serve the daemon's own user, root and client_users: build against a plugin-hostd-protocol whose socket.h has socket_accept"
#endif

#define SOCKET_DEFAULT_PORT     PHD_DEFAULT_COMMAND_PORT
/* the long options with no short one */
#define OPT_PLACEMENT           256
#define OPT_PIN_FILES           257
#define OPT_SEARCH_PATH         258
#define OPT_CHECK               259
/* the values of a scene come at once, some 20 KB for two dozen plugins: a read that ends inside them ends the lines sent
 * ahead (verbs_flush), and the rest then waits a round trip more */
#define SOCKET_MSG_BUFFER_SIZE  (64 * 1024)
/* how often an answer that waits for the disk is looked at: its write ends long before the next tick may come */
#define ANSWER_WAIT_MS          1
#define SERVICE_FIRST_PORT      5570    /* -p 0: clear of 5555 and 5556, which mod-host has and MOD UI goes to */
#define JACK_CLOSE_SECONDS      2       /* with the workers' 2 s it stays well inside a unit's TimeoutStopSec */

static volatile int running;
static conf_t g_conf;
/* the command port, which the protocol's serving loop accepts from (socket_adopt); the daemon waits on it itself, so its own
 * work goes on while no controller is connected */
static int g_commands = -1;
static int64_t g_command_at;    /* when the last command ended (proc_now_ms) */
static int64_t g_tick_at;       /* when the last whole tick began (proc_now_ms) */
static int g_looking;           /* the socket is waited on for ANSWER_WAIT_MS: an answer waits for the disk */

#ifdef OMX_QUALIFICATION_TEST_STORE
/** Whether the test that started this daemon named the sound server it is for: PLUGIN_HOSTD_TEST_SERVER is set by the one
 * helper that gives a daemon a server of its own (tests/harness.py, private_server) and by the scripts that start a server.
 * PRE: none. POST: 1, or 0 with the reason on stderr: a test build is never started on the server of whoever runs it. */
static int test_names_server(void)
{
    const int named = getenv("PLUGIN_HOSTD_TEST_SERVER") != NULL;

    if (!named)
        fprintf(stderr, "plugin-hostd (test build): the test names no sound server of its own (PLUGIN_HOSTD_TEST_SERVER): "
                "start it through private_server of tests/harness.py\n");
    OMXC_POST(named == 0 || named == 1);
    return named;
}

/* The test build's seam for the qualification store (the Makefile's PROG_TEST and the other test builds of the daemon, never
 * installed or packaged): the store is the file the test names in PLUGIN_HOSTD_TEST_QUALIFICATION_STORE, opened as the base
 * with no user layer, so each test has a store of its own; no variable names no file, which is an absent store: it opens
 * as an empty base layer and every plugin reads as unqualified. It is no
 * setting of the daemon. The packaged daemon opens the store of its scope
 * with pqdb_open and takes no path and no environment variable for it. */
static int open_test_store(pqdb **db, pqdb_error *err)
{
    const char *path = getenv("PLUGIN_HOSTD_TEST_QUALIFICATION_STORE");

    if (!path || !*path)
        path = "/nonexistent/qualification.sqlite";
#ifdef OMX_CONTRACTDIR
    return pqdb_open_at(path, NULL, OMX_CONTRACTDIR, db, err);
#else
    return pqdb_open_at(path, NULL, NULL, db, err);
#endif
}

/* The test build's seam for the descriptions store, beside the qualification store's: the store is the three files of the
 * directory PLUGIN_HOSTD_TEST_DESCRIPTIONS_STORE names (base.sqlite, system.sqlite and user.sqlite, every layer whatever
 * the uid, so a test reads what its writer wrote as root or not), the installed contract directory for the words; no
 * variable names no store, which is an absent one. The packaged daemon opens the store of its scope with
 * omx_panel_store_open and takes no path and no environment variable for it. */
static int open_test_descriptions(omx_panel_store **s, omx_panel_store_error *err)
{
    const char *dir = getenv("PLUGIN_HOSTD_TEST_DESCRIPTIONS_STORE");
    char base[PATH_MAX], sys[PATH_MAX], user[PATH_MAX];

    if (!dir || !*dir)
        dir = "/nonexistent";
    snprintf(base, sizeof(base), "%s/base.sqlite", dir);
    snprintf(sys, sizeof(sys), "%s/system.sqlite", dir);
    snprintf(user, sizeof(user), "%s/user.sqlite", dir);
    return omx_panel_store_open_at(base, sys, user, NULL, s, err);
}

/** a number a test names in the environment of the daemon it starts, beside the stores
 * PRE: name is not NULL.
 * POST: 0 when the test names none, never negative. */
static long long test_number(const char *name)
{
    const char *said;
    long long number;

    OMXC_PRE(name != NULL);
    said = getenv(name);
    number = said ? atoll(said) : 0;
    if (number < 0)
        number = 0;
    OMXC_POST(number >= 0);
    return number;
}
#endif

/** The class of machine whose records may stand in for a plugin's own (qualcost_older_pin): this machine's, or none when it
 * is of no class the store holds. PRE: none. POST: qualcost has it. */
static void pins_platform_class(void)
{
    char klass[32];
    const int known = machine_platform(klass, sizeof(klass)) == 0;

    qualcost_use_platform_class(known ? klass : NULL);
    OMXC_POST(known == (*klass != '\0'));
}

/* the history class the store's adjusted verdicts are read under (pins from the store, ruling 6): the one host_class
 * names, else the class of this machine; none when it cannot be told, and every class's adjustment is read */
static void pins_history_class(const conf_t *conf)
{
    char klass[64];
    machine_words words;
    char why[512];
#ifdef OMX_CONTRACTDIR
    const char *dirs = OMX_CONTRACTDIR;
#else
    const char *dirs = NULL;
#endif

    if (*conf->host_class)
    {
        qualcost_use_history_class(conf->host_class);
        return;
    }
    if (machine_words_open(dirs, &words, why, sizeof(why)) != 0)
        return;
    if (machine_class(&words, klass, sizeof(klass)) == 0)
        qualcost_use_history_class(klass);
    machine_words_close(&words);
}

/* the running history, unless history_window_s is 0: under the class of this machine, or the one host_class names */
static int history_start(const conf_t *conf)
{
    char klass[64];

    if (conf->history_window_s <= 0)
        return 0;
    if (*conf->host_class)
        snprintf(klass, sizeof(klass), "%s", conf->host_class);
    else
    {
        machine_words words;
        char why[512];

        /* the band words are the machine domain's, read from the installed contract directory: refused by name when it
         * is absent, invalid or too old, and the daemon does not start. The daemon reads no path and no environment
         * variable for the contract: OMX_CONTRACTDIR is the test build's seam (the Makefile's PROG_TEST, never
         * installed or packaged), a directory the test build was given at compile time */
#ifdef OMX_CONTRACTDIR
        const char *dirs = OMX_CONTRACTDIR;
#else
        const char *dirs = NULL;
#endif
        if (machine_words_open(dirs, &words, why, sizeof(why)) != 0)
        {
            fprintf(stderr, "plugin-hostd: %s\n", why);
            return 78;
        }
        if (machine_class(&words, klass, sizeof(klass)) != 0)
        {
            fprintf(stderr, "plugin-hostd: the host class of this machine does not fit; no history is kept\n");
            machine_words_close(&words);
            return 0;
        }
        machine_words_close(&words);
    }
    history_init(conf->history_file, klass, conf->history_save_s);
    return 0;
}

/** reads the files of one plugin whose add was answered, when no command came for a tick or it has waited long enough: a tick
 * reads for one add, so a command that comes meanwhile waits for one at most.
 * PRE: none.
 * POST: none: what is left waits for the next tick. */
static void added_tick(void)
{
    int quiet = proc_now_ms() - g_command_at >= g_conf.idle_ms;

    OMXC_PRE(g_conf.idle_ms >= 0);
    /* the scan first: the ask of an add waits for it. Both wait for the daemon to know the installed scanner */
    if (descriptors_ready() && !descriptors_settle(quiet))
        descriptions_settle(quiet);
    OMXC_POST(g_command_at <= proc_now_ms());
}

/** Sets how long the socket is waited on before the next look at the daemon's own work: until the next tick, or a moment
 * while an answer waits for the disk, so it goes out when its write has landed and not a tick later.
 * PRE: none.
 * POST: the wait is short exactly while an answer waits. */
static void await_next(void)
{
    const int waiting = verbs_waiting() && g_conf.idle_ms > ANSWER_WAIT_MS;

    OMXC_PRE(g_conf.idle_ms >= 0);
    if (waiting != g_looking)
        socket_set_idle_interval(waiting ? ANSWER_WAIT_MS : g_conf.idle_ms);
    g_looking = waiting;
    OMXC_POST(!g_looking || verbs_waiting());
}

/** One tick of the daemon's own work: it runs while no command is being answered. While an answer waits for the disk it is
 * called far more often, and only looks whether that answer can go until a whole tick is due.
 * PRE: the daemon is initialised.
 * POST: none: on quit `running` is 0 and every write that was handed over has landed. */
static void idle_cb(void)
{
    const int64_t now = proc_now_ms();
    const int looking = g_looking && !g_quitting && now - g_tick_at < g_conf.idle_ms;

    OMXC_PRE(g_conf.idle_ms >= 0);
    /* the writes that ended since the last look, then the answers that waited for them */
    writer_poll();
    verbs_flush();
    await_next();
    if (looking)
        return;
    g_tick_at = now;
    sup_check_ended();
    sup_tick(proc_now_ms() - g_command_at >= g_conf.idle_ms);
    added_tick();
    descriptors_tick();
    descriptions_tick();
    if (g_quitting)
    {
        /* quit: what was handed over lands, and what waited for it is answered, before the daemon goes */
        writer_drain();
        verbs_flush();
        running = 0;
        socket_finish();
    }
    OMXC_POST(!g_quitting || !running);
}

/** The first command of a controller waits for it to open the feedback port too, as mod-host's does; every other goes on at
 * once.
 * PRE: msg is not NULL.
 * POST: none: the command is answered by verbs.h's rules, and the time it ended is kept for the tick (sup_tick, added_tick). */
static void receive(msg_t *msg)
{
    OMXC_PRE(msg != NULL);
    relay_await_controller(msg->sender_id, g_conf.idle_ms, &running, idle_cb);
    verbs_receive(msg);
    g_command_at = proc_now_ms();
}

/** Has the two ports serve the users client_users names, beside the daemon's own and root.
 * PRE: names is not NULL: names or numbers with commas between them, white space around them left out.
 * POST: 0 with every one of them served; or -1, and stderr names the one that is no user of this machine, or is one too many. */
static int serve_client_users(const char *names)
{
    char list[sizeof(g_conf.client_users)], *rest = list, *name, *end;

    OMXC_PRE(names != NULL);
    snprintf(list, sizeof(list), "%s", names);
    while ((name = strsep(&rest, ",")) != NULL)
    {
        const struct passwd *user;
        unsigned long uid;

        name += strspn(name, " \t");
        name[strcspn(name, " \t")] = '\0';
        if (!*name)
            continue;
        errno = 0;
        uid = strtoul(name, &end, 10);
        if (name[0] < '0' || name[0] > '9' || *end || errno || uid >= (uid_t)-1)
        {
            user = getpwnam(name);
            if (!user)
            {
                fprintf(stderr, "client_users: '%s' is not a user of this machine\n", name);
                return -1;
            }
            uid = user->pw_uid;
        }
        if (socket_serve_user((unsigned int)uid) != 0)
        {
            fprintf(stderr, "client_users names more than %d users\n", SOCKET_USERS_MAX);
            return -1;
        }
    }
    OMXC_POST(rest == NULL);
    return 0;
}

/** Waits until a controller has connected to the command port; meanwhile the daemon reaps, respawns and checkpoints as it does
 * under a controller: the sound goes on without one.
 * PRE: the command port is open.
 * POST: 1 with a connection to accept, 0 when the daemon ends. */
static int wait_for_controller(void)
{
    struct pollfd port = { g_commands, POLLIN, 0 };

    OMXC_PRE(g_commands >= 0);
    while (running && port.revents == 0)
    {
        idle_cb();
        poll(&port, 1, g_conf.idle_ms);
    }
    OMXC_POST(!running || port.revents != 0);
    return running;
}

static void term_signal(int sig)
{
    (void)sig;
    running = 0;
    socket_finish();
}

/* --pin-files: the files a pin of `uri` must hold, as an add collects them before it hashes them (pins_check), so a
 * qualifier takes the list from here and never works it out again (plugin-qualification#228). "root <dir>" then one
 * "file <name>" a line, names relative to the root; 0, 1 when the plugin's files cannot be collected (the reason on
 * stderr), 2 for a uri of no format. */
static int print_pin_files(const char *uri)
{
    const char *fwd = uri;
    const int fmt = format_of_uri(uri, &fwd);
    const format_t *format = format_at(fmt);
    char root[PATH_MAX];
    names_t files = { NULL, 0 };
    int n, rc;

    if (!format || !format->pin_collect)
    {
        fprintf(stderr, "plugin-hostd: %s: no format of this daemon takes it\n", uri);
        return 2;
    }
    rc = format->pin_collect(fwd, format->search ? format->search(&g_conf) : NULL, root, sizeof(root), &files);
    if (rc == SUCCESS)
    {
        printf("root %s\n", root);
        for (n = 0; n < files.n; n++)
            printf("file %s\n", files.name[n]);
    }
    names_free(&files);
    return rc == SUCCESS ? EXIT_SUCCESS : EXIT_FAILURE;
}

/** a ':'-separated list as the daemon reads it, each "~" or "~/..." entry under $HOME as first use expands it
 * (home_entry), on one line of stdout; empty entries dropped.
 * PRE: none (a NULL list prints an empty line).
 * POST: one line written, its entries in the list's order. */
static void print_list(const char *list)
{
    const char *c = list;
    char dir[PATH_MAX];
    int first = 1, entries = 0;

    while (c && *c)
    {
        size_t n = strcspn(c, ":");

        if (n)
        {
            if (!first)
                putchar(':');
            if (home_entry(dir, sizeof(dir), c, n) >= 0)
                fputs(dir, stdout);
            else
                printf("%.*s", (int)n, c);
            first = 0;
            entries++;
        }
        c += n;
        if (*c == ':')
            c++;
    }
    putchar('\n');
    OMXC_POST(entries == 0 || !first);
}

/* --search-path (plugin-qualification#9): the directories the daemon searches with these settings, from the code it searches
 * with, so a qualifier scans exactly them. One "<key> TAB <source> TAB <value>" a line: lv2_path and clap_path with their
 * source (file, env, default), lv2_extra (file, or default for none), then lv2 and clap, the lists as searched (lv2_path
 * followed by lv2_extra; "~" expanded) under the source "effective". */
static int print_search_path(const conf_t *conf, const char *lv2_path)
{
    const format_t *lv2 = format_at(format_by_name(PHD_FORMAT_LV2)), *clap = format_at(format_by_name(PHD_FORMAT_CLAP));

    if (!lv2 || !lv2->declared || !clap || !clap->declared)
    {
        fprintf(stderr, "plugin-hostd: no LV2 or CLAP format to ask where it searches\n");
        return EXIT_FAILURE;
    }
    printf("lv2_path\t%s\t", conf_source(conf, CONF_STRING_lv2_path));
    print_list(lv2_path);
    printf("lv2_extra\t%s\t", conf_source(conf, CONF_STRING_lv2_extra));
    print_list(conf->lv2_extra);
    printf("clap_path\t%s\t", conf_source(conf, CONF_STRING_clap_path));
    print_list(conf->clap_path);
    printf("lv2\teffective\t");
    print_list(lv2->declared(conf));
    printf("clap\teffective\t");
    print_list(clap->declared(conf));
    return EXIT_SUCCESS;
}

/** The thread that closes the daemon's JACK clients. PRE: arg is a semaphore. POST: both are closed and it is posted. */
static void *close_jack_clients(void *arg)
{
    OMXC_PRE(arg != NULL);
    monitor_finish();
    observe_finish();
    OMXC_POST(!observe_open() && !monitor_open());
    sem_post(arg);
    return NULL;
}

/** The daemon's own JACK clients are closed, last of all it has.
 *
 * jack_client_close of JACK2 ends the thread that reads the server's news, and then waits for the server to answer. The
 * server has one thread for both: when much changes at that moment (the ports of a mixer or of many plugins going) the
 * news fills the socket nobody reads, the server waits on it, and each waits for the other, with every other client of
 * that server, until this process is gone. So the wait has a limit, and the caller ends the process at it.
 *
 * PRE: the workers have ended and no verb is served after it.
 * POST: 1 with both closed; 0 when the server did not answer in JACK_CLOSE_SECONDS: then the clients are the thread's. */
static int jack_clients_closed(void)
{
    static sem_t done; /* the thread may outlive this call */
    struct timespec until;
    pthread_t closer;
    int closed;

    OMXC_PRE(sup_worker_count() == 0 || !running);
    if (sem_init(&done, 0, 0) != 0 || pthread_create(&closer, NULL, close_jack_clients, &done) != 0)
        return 0;
    pthread_detach(closer);
    clock_gettime(CLOCK_REALTIME, &until);
    until.tv_sec += JACK_CLOSE_SECONDS;
    while ((closed = sem_timedwait(&done, &until)) != 0 && errno == EINTR)
        ;
    OMXC_POST(closed == 0 || closed == -1);
    return closed == 0;
}

/** The daemon: its options, the checks that may refuse the start, then the controller's connections until a signal ends it.
 * PRE: argv holds argc arguments and a NULL after them, the program's name first.
 * POST: 0 after a run a signal ended or an option that only prints; else the refusal is on stderr and the status is not
 * 0. */
int main(int argc, char **argv)
{
    static const struct option long_options[] = {
        {"socket-port", required_argument, 0, 'p'},
        {"feedback-port", required_argument, 0, 'f'},
        {"bind-address", required_argument, 0, 'b'},
        {"config", required_argument, 0, 'c'},
        {"placement", required_argument, 0, OPT_PLACEMENT},
        {"pin-files", required_argument, 0, OPT_PIN_FILES},
        {"search-path", no_argument, 0, OPT_SEARCH_PATH},
        {"check", required_argument, 0, OPT_CHECK},
        {"nofork", no_argument, 0, 'n'},
        {"version", no_argument, 0, 'V'},
        {"help", no_argument, 0, 'h'},
        {0, 0, 0, 0}
    };
    int opt, opt_index = 0, socket_port = SOCKET_DEFAULT_PORT, feedback_port = 0, nofork = 0, feedback_named = 0, find_pair = 1, first_port;
    const char *config = getenv("PLUGIN_HOSTD_CONF"), *placement = NULL, *pin_files = NULL, *bind_address = NULL;
    int search_path = 0;
    const char *check = NULL;
    char lv2_path[sizeof(g_conf.lv2_path)];
    char default_config[4096];
    struct sigaction sig;

    OMXC_PRE(argc > 0 && argv != NULL && argv[argc] == NULL);
    /* plugin-db's domain lv2 gives an LV2 port's unit its standard id: the installed contract directory, or the test
     * build's (OMX_CONTRACTDIR, as for the machine domain) */
#ifdef OMX_CONTRACTDIR
    lv2_units_dirs(OMX_CONTRACTDIR);
#else
    lv2_units_dirs(NULL);
#endif
    /* the workers, the probe and the scanners run with no window: with no display, Qt is given one that needs none, so
     * a Qt-linked plugin does not abort as it is instantiated; every process the daemon starts inherits it */
    phd_headless_qt();
    /* a plugin may need a HOME, and a unit may start the daemon with none (#414): each child gets its user's */
    (void)proc_child_home_prepare();
    while ((opt = getopt_long(argc, argv, "np:f:b:c:Vh", long_options, &opt_index)) != -1)
    {
        switch (opt)
        {
            case 'n':
                nofork = 1;
                break;
            case 'p':
                /* 0: any pair but mod-host's, for a service beside programs that start a mod-host of their own */
                find_pair = !strcmp(optarg, "0");
                socket_port = find_pair ? SERVICE_FIRST_PORT : atoi(optarg);
                break;
            case 'f':
                feedback_port = atoi(optarg);
                feedback_named = 1;
                break;
            case 'b':
                bind_address = optarg;
                break;
            case 'c':
                config = optarg;
                break;
            case OPT_PLACEMENT:
                placement = optarg;
                break;
            case OPT_PIN_FILES:
                pin_files = optarg;
                break;
            case OPT_SEARCH_PATH:
                search_path = 1;
                break;
            case OPT_CHECK:
                check = optarg;
                break;
            case 'V':
                printf("%s version: %s\n", argv[0], VERSION);
                return EXIT_SUCCESS;
            case 'h':
            default:
                printf("Usage: %s [-n] [-p <port>] [-f <port>] [-b <address>] [-c <file>] [--placement=spread|none]\n"
                       "  -p, --socket-port=<port>       command port (default %d, or the next free pair;\n"
                       "                                 0: the first free pair from %d on)\n"
                       "  -f, --feedback-port=<port>     feedback port (default port+1 unless -n)\n"
                       "  -b, --bind-address=<address>   IPv4 address both ports listen on (default " PHD_DEFAULT_BIND_ADDRESS ",\n"
                       "                                 this machine alone; 0.0.0.0 is every address); over the file\n"
                       "  -c, --config=<file>            settings, one \"key value\" per line\n"
                       "      --placement=spread|none    pin the workers across the audio cores, or nothing; over the file\n"
                       "      --pin-files=<uri>          print the files a pin of the plugin holds, as an add checks them, and exit\n"
                       "      --search-path              print the LV2 and CLAP directories the daemon searches with these settings, and\n"
                       "                                 where each list comes from (file, env, default), and exit\n"
                       "      --check=<file>             read the settings file as the daemon would, say whether it starts with it, and\n"
                       "                                 exit: 0 for a file it takes, 1 (the line and the setting on stderr) for one it\n"
                       "                                 refuses, such as one naming a setting it does not know\n"
                       "  -n, --nofork                   accepted; the daemon never forks\n"
                       "  -V, --version                  print program version and exit\n"
                       "  -h, --help                     print this help and exit\n",
                       argv[0], SOCKET_DEFAULT_PORT, SERVICE_FIRST_PORT);
                return opt == 'h' ? EXIT_SUCCESS : EXIT_FAILURE;
        }
    }
    if (!feedback_port && !nofork)
        feedback_port = socket_port + 1;
    /* the plugin folders of the box, where the JACK server's service alone names them; then the settings, which read them */
    server_env_take();
    conf_defaults(&g_conf);

    /*
     * --check: the settings file alone, read and checked as the start reads and checks it, and nothing started. The
     * release check runs it over every settings file a package set ships (planner design v2.1 §6: a retired setting is
     * refused at once, so a set whose shipped file names one must not be released).
     * PRE: check names a file. POST: 0 when conf_load, conf_merge_extra and conf_check take it, 1 otherwise, with the
     * refusal on stderr; no socket, no worker, no file written.
     */
    if (check)
    {
        if (conf_load(&g_conf, check, 1) != 0 || conf_merge_extra(&g_conf) != 0 || conf_check(&g_conf) != 0)
        {
            fprintf(stderr, "%s: refused\n", check);
            return EXIT_FAILURE;
        }
        printf("%s: ok\n", check);
        return EXIT_SUCCESS;
    }

    if (config)
    {
        if (conf_load(&g_conf, config, 1) != 0)
            return EXIT_FAILURE;
    }
    else
    {
        const char *home = getenv("XDG_CONFIG_HOME"), *user = getenv("HOME");

        if (home && *home)
            snprintf(default_config, sizeof(default_config), "%s/plugin-hostd.conf", home);
        else
            snprintf(default_config, sizeof(default_config), "%s/.config/plugin-hostd.conf", user ? user : "");
        if (conf_load(&g_conf, default_config, 0) != 0)
            return EXIT_FAILURE;
    }

    /* the option is over the file */
    if (placement && snprintf(g_conf.placement, sizeof(g_conf.placement), "%s", placement) >= (int)sizeof(g_conf.placement))
    {
        fprintf(stderr, "--placement '%s' is too long\n", placement);
        return EXIT_FAILURE;
    }
    if (bind_address && snprintf(g_conf.bind_address, sizeof(g_conf.bind_address), "%s", bind_address) >= (int)sizeof(g_conf.bind_address))
    {
        fprintf(stderr, "--bind-address '%s' is too long\n", bind_address);
        return EXIT_FAILURE;
    }
    snprintf(lv2_path, sizeof(lv2_path), "%s", g_conf.lv2_path);
    if (conf_merge_extra(&g_conf) != 0 || conf_check(&g_conf) != 0)
        return EXIT_FAILURE;
    if (search_path)
        return print_search_path(&g_conf, lv2_path);
    if (pin_files)
        return print_pin_files(pin_files);
    /* beside a package older than this daemon needs it does not start: no store, no port, no worker (floors.h) */
    if ((opt = floors_check()) != 0)
        return opt;
#ifdef OMX_QUALIFICATION_TEST_STORE
    if (!test_names_server())
        return EXIT_FAILURE;
#endif
    /* the daemon of another sound server may have the first ports: one that was given none takes the next free pair */
    first_port = socket_port;
    if (find_pair && (socket_port = relay_free_pair(first_port, g_conf.bind_address)) != first_port && feedback_port && !feedback_named)
        feedback_port = socket_port + 1;
    /* one daemon for each sound server: beside another one it does not start either (claim.h) */
    if ((opt = claim_start(socket_port)) != 0)
        return opt;
    if (socket_port != first_port)
        fprintf(stderr, "plugin-hostd: port %d or %d is taken: this daemon's command port is %d\n", first_port, first_port + 1,
                socket_port);
    /* the directories of what an add gathers are made, or the daemon does not start: never a silent fallback */
#ifdef OMX_QUALIFICATION_TEST_STORE
    qualcost_use_opener(open_test_store);
    descriptions_use_opener(open_test_descriptions);
    descriptions_use_limits(test_number("PLUGIN_HOSTD_TEST_ASK_MS"), test_number("PLUGIN_HOSTD_TEST_ASK_KB"));
    qualify_use_wait(test_number("PLUGIN_HOSTD_TEST_HOLD_MS"));
#endif
    if (descriptors_init(&g_conf) != 0)
        return EXIT_FAILURE;
    descriptions_ask_unknown(g_conf.ask_unknown);
    pins_accepting(conf_pins_first_use(&g_conf));
    pins_history_class(&g_conf);
    pins_platform_class();
    if (g_conf.require_pins && pins_init(g_conf.pin_store, g_conf.pins_dir) != 0)
        return EXIT_FAILURE;

    /* the writer before anything is written: the command loop never waits on the disk */
    if (writer_start() != 0)
        return EXIT_FAILURE;
    if ((opt = history_start(&g_conf)) != 0)
        return opt;
    signal(SIGPIPE, SIG_IGN);
    sup_init(&g_conf);
    /* the audio cores and the daemon's own: before the sockets and the relay, so every thread starts where it stays */
    if (sup_placement_init() != 0)
        return EXIT_FAILURE;
    /* the feedback port is the relay's: the daemon's events and the workers' lines go out on it through one writer.
     * Both return once the port listens, and a port that cannot is a daemon that does not start. */
    if (serve_client_users(g_conf.client_users) != 0)
        return EXIT_FAILURE;
    g_commands = relay_listen(socket_port, g_conf.bind_address, "command port");
    if (g_commands < 0 || socket_adopt(g_commands, -1, SOCKET_MSG_BUFFER_SIZE) != 0 ||
        relay_start(feedback_port, g_conf.bind_address) < 0)
        return EXIT_FAILURE;
    relay_set_prefix(session_feedback_prefix);
    socket_set_receive_cb(receive);
    socket_set_idle_cb(idle_cb);
    socket_set_idle_interval(g_conf.idle_ms);

    /* before the handlers: a SIGTERM that arrives right after them must end the loop, not be undone by this */
    running = 1;
    memset(&sig, 0, sizeof(sig));
    sig.sa_handler = term_signal;
    sig.sa_flags = SA_RESTART;
    sigemptyset(&sig.sa_mask);
    sigaction(SIGTERM, &sig, NULL);
    sigaction(SIGINT, &sig, NULL);

    printf("%s\n", PHD_READY_LINE);
    fflush(stdout);

    while (wait_for_controller())
    {
        socket_run(0);
        /* the answers of a controller that is gone go to nobody; its writes still land */
        verbs_drop();
        relay_controller_gone();
        /* a monitor ends with the connection that set it: the next controller starts with none of them */
        sup_monitors_disconnect();
        /* the next controller starts with nothing granted */
        session_reset();
    }

    claim_leave();
    socket_finish();
    /* every write lands before the state its ends report to is freed; the history's last one lands before the exit */
    writer_drain();
    descriptions_finish();
    descriptors_finish();
    sup_finish();
    qualcost_finish();
    history_finish();
    writer_finish();
    relay_finish();
    if (!jack_clients_closed())
    {
        /* the server is held by the client that does not close: the kernel closes its socket, and nothing is left to do */
        fprintf(stderr, "plugin-hostd: the JACK server does not answer the end of this daemon's clients: it ends without\n");
        fflush(NULL);
        _exit(EXIT_SUCCESS);
    }
    OMXC_POST(!running && !observe_open() && !monitor_open());
    return 0;
}
