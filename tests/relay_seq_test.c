/* SPDX-License-Identifier: GPL-3.0-or-later */
/* src/relay.c with the relay built into the test itself, so it hands the controller's socket and the prefix in and reads what
 * comes out: under the session's seq extension every line carries one number at its start, also the one line of an ended
 * gesture; and a controller that does not read, that is gone or that is late never holds the relay.
 * relay-seq-test [name] runs every test or the one named. */

#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <unistd.h>

#include "../src/relay.c"

/* a test that waits for a controller has failed: the signal ends it, and the run with it */
#define TEST_SECONDS 20
/* a worker's line and one of the daemon's own, the longer: where the first finds no room, neither does the second */
#define METER "output_set 3 meter 0.5"
#define EVENT "worker_died 1 4711 signal 11 clap:net.example.plugin"

static int g_failed, g_checks;
static unsigned g_seq;

static void check(int ok, const char *what)
{
    g_checks++;
    if (!ok)
    {
        g_failed++;
        printf("FAIL relay seq: %s\n", what);
    }
}

/* the session's seq prefix: "<n> ", one number per line */
static size_t seq_prefix(char *buf, size_t size)
{
    return (size_t)snprintf(buf, size, "%u ", ++g_seq);
}

/* a controller of its own: its end is sv[0], the relay's sv[1]; the numbers start again */
static void controller(int sv[2], size_t (*prefix)(char *buf, size_t size))
{
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) != 0)
    {
        perror("socketpair");
        exit(2);
    }
    g_client = sv[1];
    g_client_broken = 0;
    g_seq = 0;
    relay_set_prefix(prefix);
}

/* whether the controller has exactly `want` and its NUL to read, and nothing after it */
static int got_line(int fd, const char *want)
{
    char got[256];
    ssize_t n = recv(fd, got, sizeof(got), MSG_DONTWAIT);

    return n == (ssize_t)strlen(want) + 1 && !memcmp(got, want, (size_t)n) && recv(fd, got, 1, MSG_DONTWAIT) < 0;
}

static void every_line_is_numbered_once(void)
{
    int sv[2];

    /* positive control: a line of one part is numbered once */
    controller(sv, seq_prefix);
    send_line("param_gesture 3 gain begin", sizeof("param_gesture 3 gain begin"));
    check(got_line(sv[0], "1 param_gesture 3 gain begin"), "positive control: one line, one number");

    /* an ended gesture is one line: numbered once, before its words, and the next line takes the next number */
    gesture_end("param_gesture 3 gain");
    check(got_line(sv[0], "2 param_gesture 3 gain end"), "an ended gesture is one line with one sequence number");
    send_line("xruns 0", sizeof("xruns 0"));
    check(got_line(sv[0], "3 xruns 0"), "the line after an ended gesture takes the next number: none was spent twice");

    /* without the extension, the same line, unnumbered */
    relay_set_prefix(NULL);
    gesture_end("param_gesture 4 drive");
    check(got_line(sv[0], "param_gesture 4 drive end"), "without seq, an ended gesture is the same line unnumbered");
    relay_controller_gone();
    close(sv[0]);
}

/* what the controller reads once it reads: every line whole and in order, `lost` the one number missing, `event` the one
 * line that is the daemon's own */
static void read_all(int fd, unsigned lost, unsigned event)
{
    static char buf[64 * 1024];
    size_t used = 0;
    unsigned next = 1, whole = 1, last = 0;

    for (;;)
    {
        char *line = buf, *nul;
        ssize_t n;

        /* what the relay's thread does when the socket takes more */
        queue_flush();
        n = recv(fd, buf + used, sizeof(buf) - used, MSG_DONTWAIT);
        if (n <= 0)
            break;
        used += (size_t)n;
        while ((nul = memchr(line, '\0', used - (size_t)(line - buf))))
        {
            char want[128];

            if (next == lost)
                next++;
            snprintf(want, sizeof(want), "%u %s", next, next == event ? EVENT : METER);
            whole = whole && !strcmp(line, want);
            last = next++;
            line = nul + 1;
        }
        used -= (size_t)(line - buf);
        memmove(buf, line, used);
    }
    check(whole && used == 0, "every line the controller reads is whole, in order, with its own number");
    check(last == event, "nothing is missing but the line that found no room");
    check(g_queue_used == 0 && g_queue_dropped == 0, "the queue is empty once the controller has read it");
}

static void a_controller_that_reads_nothing_holds_nobody(void)
{
    int sv[2];
    unsigned sent = 0;

    controller(sv, seq_prefix);
    while (g_queue_dropped == 0 && sent < QUEUE_ROOM)
    {
        send_line(METER, sizeof(METER));
        sent++;
    }
    check(g_queue_dropped == 1, "a worker's line that finds no room is dropped, and the call comes back");
    relay_event(EVENT);
    check(g_queue_dropped == 1, "an event of the daemon's own still finds its place when meters have filled the rest");
    read_all(sv[0], sent, sent + 1);
    relay_controller_gone();
    close(sv[0]);
}

static void what_one_controller_did_not_read_never_reaches_the_next(void)
{
    int sv[2];

    controller(sv, NULL);
    while (g_queue_used < 4096)
        send_line(METER, sizeof(METER));
    relay_controller_gone();
    close(sv[0]);
    controller(sv, NULL);
    send_line("xruns 0", sizeof("xruns 0"));
    check(got_line(sv[0], "xruns 0"), "the next controller reads its own lines and none of the last one's");
    relay_controller_gone();
    close(sv[0]);
}

static void a_controller_that_is_gone_is_sent_nothing_more(void)
{
    int sv[2];

    controller(sv, NULL);
    while (g_queue_used < 4096)
        send_line(METER, sizeof(METER));
    close(sv[0]);
    send_line(METER, sizeof(METER));
    check(g_client_broken && g_queue_used == 0, "a controller that closed its feedback connection is known to be gone");
    send_line(METER, sizeof(METER));
    check(g_queue_used == 0, "nothing is kept for a controller that is gone");
    relay_controller_gone();
}

static volatile int g_running = 1;
static struct rlimit g_files;
static int g_ticks;

/* the daemon's idle work: at the third tick it has a file descriptor free again */
static void tick_that_frees_one(void)
{
    if (++g_ticks == 3)
        setrlimit(RLIMIT_NOFILE, &g_files);
}

static void a_connection_no_descriptor_is_free_for_stops_no_tick(void)
{
    struct sockaddr_in at;
    socklen_t len = sizeof(at);
    struct rlimit none;
    int command[2], late, lowest;

    g_listen = relay_listen(0, "127.0.0.1", "relay-seq-test");
    late = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (g_listen < 0 || late < 0 || getsockname(g_listen, (struct sockaddr *)&at, &len) != 0 ||
        connect(late, (struct sockaddr *)&at, len) != 0 || socketpair(AF_UNIX, SOCK_STREAM, 0, command) != 0 ||
        getrlimit(RLIMIT_NOFILE, &g_files) != 0)
    {
        perror("a feedback port and its controller");
        exit(2);
    }
    /* every number below the lowest that is free is in use: with that one the limit, accept has none to give */
    lowest = dup(0);
    close(lowest);
    none = g_files;
    none.rlim_cur = (rlim_t)lowest;
    if (lowest < 0 || setrlimit(RLIMIT_NOFILE, &none) != 0)
    {
        perror("no file descriptor free");
        exit(2);
    }
    relay_await_controller(command[1], 1, &g_running, tick_that_frees_one);
    check(g_ticks == 3, "the daemon's own work goes on while the controller's connection cannot be taken");
    check(g_client >= 0, "the connection is taken once a file descriptor is free");
    relay_controller_gone();
    close(late);
    close(command[0]);
    close(command[1]);
    close(g_listen);
    g_listen = -1;
}

static const struct {
    const char *name;
    void (*fn)(void);
} g_tests[] = {
    { "every_line_is_numbered_once", every_line_is_numbered_once },
    { "a_controller_that_reads_nothing_holds_nobody", a_controller_that_reads_nothing_holds_nobody },
    { "what_one_controller_did_not_read_never_reaches_the_next", what_one_controller_did_not_read_never_reaches_the_next },
    { "a_controller_that_is_gone_is_sent_nothing_more", a_controller_that_is_gone_is_sent_nothing_more },
    { "a_connection_no_descriptor_is_free_for_stops_no_tick", a_connection_no_descriptor_is_free_for_stops_no_tick },
};

int main(int argc, char **argv)
{
    size_t n, ran = 0;
    int bad = 0;

    for (n = 0; n < sizeof(g_tests) / sizeof(g_tests[0]); n++)
    {
        if (argc > 1 && strcmp(argv[1], g_tests[n].name))
            continue;
        g_failed = 0;
        alarm(TEST_SECONDS);
        g_tests[n].fn();
        alarm(0);
        ran++;
        if (g_failed)
            bad++;
        else
            printf("ok   %s\n", g_tests[n].name);
        fflush(stdout);
    }
    if (!ran)
    {
        fprintf(stderr, "no test named %s\n", argc > 1 ? argv[1] : "");
        return 2;
    }
    printf("relay seq: %d checks, %s\n", g_checks, bad ? "FAILED" : "ok");
    return bad ? 1 : 0;
}
