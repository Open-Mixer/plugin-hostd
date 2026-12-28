/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com> */
/* The claim of a sound server (src/claim.c, built into this test): two spellings of one server are one name, two servers
 * are two, and a claim holds one process and goes with it. The client library is a double that says which one it is; the
 * PipeWire servers are sockets this test listens on. With a name, only that test runs. */
#include <signal.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/wait.h>

static char g_system[64];                               /* stands for /run/pipewire */
#define PIPEWIRE_SYSTEM_DIR g_system
#define dlopen(name, how) fake_open()
#define dlsym(lib, name) fake_symbol(lib)
static void *fake_open(void);
static void *fake_symbol(void *lib);
#include "claim.c"
#undef dlopen
#undef dlsym

static const char *g_library;                           /* what the library says it is; NULL for none */
static char g_dir[64], g_other[64];                     /* two runtime directories */
static int g_failed;

static const char *fake_version(void)
{
    return g_library;
}
static void *fake_open(void)
{
    return g_library ? &g_library : NULL;
}
static void *fake_symbol(void *lib)
{
    const char *(*f)(void) = fake_version;
    void *p = NULL;

    if (lib)
        memcpy(&p, &f, sizeof(p));
    return p;
}

#define CHECK(c, ...) \
    do \
    { \
        if (!(c)) \
        { \
            g_failed++; \
            printf("    %s:%d: %s: ", __FILE__, __LINE__, #c); \
            printf(__VA_ARGS__); \
            putchar('\n'); \
        } \
    } while (0)

static const char *const VARS[] = { "JACK_DEFAULT_SERVER", "JACK_PROMISCUOUS_SERVER", "PIPEWIRE_REMOTE",
                                    "PIPEWIRE_RUNTIME_DIR", "XDG_RUNTIME_DIR", NULL };

/* the environment of a test: none of the variables a client library reads */
static void bare(const char *library)
{
    int k;

    for (k = 0; VARS[k]; k++)
        unsetenv(VARS[k]);
    g_library = library;
}

/* the server's name, and whether other users share it */
static const char *server(int *shared)
{
    static char name[2][PATH_MAX + 16];
    static int k;
    int s = -1;

    k = !k;
    CHECK(claim_server(name[k], sizeof(name[k]), &s) == 0, "no name");
    if (shared)
        *shared = s;
    return name[k];
}

#define NAMED(want) \
    do \
    { \
        const char *got = server(NULL); \
        CHECK(strcmp(got, (want)) == 0, "%s, not %s", got, (want)); \
    } while (0)

/* listens on dir/name */
static int listens(const char *dir, const char *name)
{
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);

    snprintf(a.sun_path, sizeof(a.sun_path), "%s/%s", dir, name);
    unlink(a.sun_path);
    CHECK(fd >= 0 && bind(fd, (struct sockaddr *)&a, sizeof(a)) == 0 && listen(fd, 4) == 0, "%s", a.sun_path);
    return fd;
}

static const char *at(const char *dir, const char *name)
{
    static char path[4][256];
    static int k;

    k = (k + 1) % 4;
    snprintf(path[k], sizeof(path[k]), "pipewire:%s/%s", dir, name);
    return path[k];
}

static void a_jack_server_is_named_as_jack_names_it(void)
{
    int shared;

    bare("1.9.22");
    CHECK(strcmp(server(&shared), "jack:default") == 0 && shared == 0, "unset is default, this user's: shared %d", shared);
    setenv("JACK_DEFAULT_SERVER", "default", 1);
    NAMED("jack:default");
    setenv("JACK_DEFAULT_SERVER", "mix", 1);
    NAMED("jack:mix");
    setenv("PIPEWIRE_REMOTE", "other", 1);
    NAMED("jack:mix");
    setenv("JACK_PROMISCUOUS_SERVER", "", 1);
    CHECK(strcmp(server(&shared), "jack:mix") == 0 && shared == 1, "a promiscuous server is every user's: shared %d", shared);
    bare(NULL);
    NAMED("jack:default");
}

static void a_pipewire_server_is_the_socket_a_client_connects_to(void)
{
    int own, sys, second, shared;
    char list[160], link_[80];

    bare("3.0.0.0 (using PipeWire 1.4.9)");
    setenv("XDG_RUNTIME_DIR", g_dir, 1);
    /* no server yet: the first that would be tried */
    CHECK(strcmp(server(&shared), at(g_dir, "pipewire-0")) == 0 && shared == 1, "%s, shared %d", server(NULL), shared);
    /* the system's answers and the user's does not */
    sys = listens(g_system, "pipewire-0");
    NAMED(at(g_system, "pipewire-0"));
    own = listens(g_dir, "pipewire-0");
    NAMED(at(g_dir, "pipewire-0"));
    /* two JACK names on one PipeWire are one server */
    setenv("JACK_DEFAULT_SERVER", "mix", 1);
    NAMED(at(g_dir, "pipewire-0"));
    setenv("PIPEWIRE_REMOTE", "", 1);
    NAMED(at(g_dir, "pipewire-0"));
    /* a name, a whole path and a list */
    second = listens(g_dir, "second");
    setenv("PIPEWIRE_REMOTE", "second", 1);
    NAMED(at(g_dir, "second"));
    snprintf(list, sizeof(list), "%s/second", g_dir);
    setenv("PIPEWIRE_REMOTE", list, 1);
    NAMED(at(g_dir, "second"));
    setenv("PIPEWIRE_REMOTE", " [ \"gone\", \"second\" ]", 1);
    NAMED(at(g_dir, "second"));
    /* another way to the same directory */
    snprintf(link_, sizeof(link_), "%s/link", g_other);
    CHECK(symlink(g_dir, link_) == 0, "%s", link_);
    setenv("PIPEWIRE_RUNTIME_DIR", link_, 1);
    setenv("PIPEWIRE_REMOTE", "second", 1);
    NAMED(at(g_dir, "second"));
    setenv("PIPEWIRE_REMOTE", "not-there", 1);
    NAMED(at(g_dir, "not-there"));
    /* PIPEWIRE_RUNTIME_DIR goes before XDG_RUNTIME_DIR */
    setenv("PIPEWIRE_RUNTIME_DIR", g_other, 1);
    unsetenv("PIPEWIRE_REMOTE");
    close(sys);
    NAMED(at(g_other, "pipewire-0"));
    unlink(link_);
    close(own);
    close(second);
}

/* another process that claims `name`; it answers what it was told, and holds it until it is killed. With a child, that
 * child outlives it. */
static pid_t claimer(const char *name, int port, int with_child, int *took)
{
    int p[2];
    pid_t pid;

    CHECK(pipe(p) == 0, "pipe");
    pid = fork();
    if (pid == 0)
    {
        claim_holder_t h;
        int r = claim_take(name, 0, port, &h);

        if (with_child && fork() == 0)
        {
            close(p[1]);
            sleep(5);
            _exit(0);
        }
        if (write(p[1], &r, sizeof(r)) != sizeof(r))
            _exit(1);
        sleep(30);
        _exit(0);
    }
    close(p[1]);
    CHECK(read(p[0], took, sizeof(*took)) == sizeof(*took), "the claimer said nothing");
    close(p[0]);
    return pid;
}

static void forget(const char *name)
{
    char path[PATH_MAX];

    if (claim_path(name, 0, path, sizeof(path)) == 0)
        unlink(path);
}

static void a_claim_holds_one_process_and_goes_with_it(void)
{
    char name[64], text[64] = "", path[PATH_MAX];
    claim_holder_t h = { 0, -1 };
    int took = -1, fd;
    pid_t pid;

    snprintf(name, sizeof(name), "jack:claim-test-%d", (int)getpid());
    pid = claimer(name, 5555, 1, &took);
    CHECK(took == CLAIM_TAKEN, "the first takes it: %d", took);
    CHECK(claim_take(name, 0, 6666, &h) == CLAIM_HELD, "the second does not");
    CHECK(h.pid == pid && h.port == 5555, "it is told process %d and port %d, not %d and 5555", (int)h.pid, h.port, (int)pid);
    /* killed with a child alive: the claim goes at once */
    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
    CHECK(claim_take(name, 0, 7777, &h) == CLAIM_TAKEN, "a killed holder's server is free: %s", strerror(errno));
    CHECK(claim_path(name, 0, path, sizeof(path)) == 0 && (fd = open(path, O_RDONLY)) >= 0 && read(fd, text, sizeof(text) - 1) > 0,
          "%s", path);
    CHECK(strstr(text, " 7777\n") != NULL && strstr(text, "5555") == NULL, "the file says the new holder: %s", text);
    forget(name);
}

static void a_line_of_an_earlier_holder_is_not_this_ones(void)
{
    static const char *const LINE[] = { "1 5555\n", "1 leaving\n" };
    struct timespec from, to;
    struct flock lock = { .l_type = F_WRLCK, .l_whence = SEEK_SET };
    char name[64], path[PATH_MAX], c = 0;
    claim_holder_t h = { 0, -1 };
    int fd, p[2];
    pid_t pid;
    size_t k;

    /* a daemon that has the claim and has not written its port yet */
    snprintf(name, sizeof(name), "jack:claim-test-%d-early", (int)getpid());
    CHECK(claim_path(name, 0, path, sizeof(path)) == 0 && (fd = open(path, O_RDWR | O_CREAT, 0600)) >= 0 &&
          close(fd) == 0 && pipe(p) == 0, "%s", path);
    pid = fork();
    if (pid == 0)
    {
        c = (fd = open(path, O_RDWR)) >= 0 && fcntl(fd, F_SETLK, &lock) == 0;
        if (write(p[1], &c, 1) == 1)
            sleep(30);
        _exit(0);
    }
    CHECK(read(p[0], &c, 1) == 1 && c == 1, "the other has the lock");
    for (k = 0; k < sizeof(LINE) / sizeof(LINE[0]); k++)
    {
        CHECK(truncate(path, 0) == 0 && (fd = open(path, O_WRONLY)) >= 0 &&
              write(fd, LINE[k], strlen(LINE[k])) == (ssize_t)strlen(LINE[k]) && close(fd) == 0, "%s", path);
        clock_gettime(CLOCK_MONOTONIC, &from);
        CHECK(claim_take(name, 0, 6666, &h) == CLAIM_HELD && h.pid == pid && h.port == -1, "process %d, port %d",
              (int)h.pid, h.port);
        clock_gettime(CLOCK_MONOTONIC, &to);
        CHECK(to.tv_sec - from.tv_sec < 5, "it is refused at once: the one that was ending is not the holder");
    }
    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
    close(p[0]);
    close(p[1]);
    forget(name);
}

static void a_holder_that_is_ending_is_waited_for(void)
{
    const struct timespec end = { 0, 300000000L };
    char name[64], c = 0;
    claim_holder_t h = { 0, -1 };
    int p[2];
    pid_t pid;

    /* it says that it is ending and has its workers to end first */
    snprintf(name, sizeof(name), "jack:claim-test-%d-leaving", (int)getpid());
    CHECK(pipe(p) == 0, "pipe");
    pid = fork();
    if (pid == 0)
    {
        c = claim_take(name, 0, 5555, &h) == CLAIM_TAKEN;
        if (c)
            claim_leave();
        if (write(p[1], &c, 1) == 1)
            nanosleep(&end, NULL);
        _exit(0);
    }
    CHECK(read(p[0], &c, 1) == 1 && c == 1, "the first has the claim");
    CHECK(kill(pid, 0) == 0 && claim_take(name, 0, 6666, &h) == CLAIM_TAKEN, "the next one has it after the end, not refused");
    waitpid(pid, NULL, 0);
    close(p[0]);
    close(p[1]);
    forget(name);
}

static void two_servers_are_two_claims(void)
{
    char one[64], two[64], path[2][PATH_MAX];
    claim_holder_t h;
    int took[2] = { -1, -1 };
    pid_t a, b;

    /* a slash and its encoding are two names */
    snprintf(one, sizeof(one), "jack:claim-test-%d/x", (int)getpid());
    snprintf(two, sizeof(two), "jack:claim-test-%d%%2Fx", (int)getpid());
    a = claimer(one, 5555, 0, &took[0]);
    b = claimer(two, 5557, 0, &took[1]);
    CHECK(took[0] == CLAIM_TAKEN && took[1] == CLAIM_TAKEN, "both are taken: %d %d", took[0], took[1]);
    CHECK(claim_take(two, 0, 1, &h) == CLAIM_HELD && h.pid == b, "the holder of the second: %d", (int)h.pid);
    CHECK(claim_path(one, 0, path[0], PATH_MAX) == 0 && claim_path(one, 1, path[1], PATH_MAX) == 0 && strcmp(path[0], path[1]),
          "a user's server and one of every user are two files");
    kill(a, SIGKILL);
    kill(b, SIGKILL);
    waitpid(a, NULL, 0);
    waitpid(b, NULL, 0);
    forget(one);
    forget(two);
}

static void a_claim_that_cannot_be_made_is_said(void)
{
    char name[NAME_MAX + 40], path[PATH_MAX];
    claim_holder_t h;

    memset(name, 'x', sizeof(name) - 1);
    memcpy(name, "jack:", 5);
    name[sizeof(name) - 1] = '\0';
    errno = 0;
    CHECK(claim_take(name, 0, 5555, &h) == CLAIM_FAILED && errno == ENAMETOOLONG, "a name too long for a file: %s", strerror(errno));
    /* a link in the place of the file is not followed */
    snprintf(name, sizeof(name), "jack:claim-test-%d-link", (int)getpid());
    CHECK(claim_path(name, 0, path, sizeof(path)) == 0 && symlink("/dev/null", path) == 0, "%s", path);
    CHECK(claim_take(name, 0, 5555, &h) == CLAIM_FAILED && errno == ELOOP, "a link: %s", strerror(errno));
    unlink(path);
}

static void the_file_of_every_users_server_can_be_written_by_each(void)
{
    char name[64], path[PATH_MAX];
    struct stat st = { 0 };
    claim_holder_t h;

    snprintf(name, sizeof(name), "jack:claim-test-%d-shared", (int)getpid());
    CHECK(claim_take(name, 1, 5555, &h) == CLAIM_TAKEN && claim_path(name, 1, path, sizeof(path)) == 0 && stat(path, &st) == 0,
          "%s", strerror(errno));
    CHECK((st.st_mode & 0777) == 0666, "mode %o", st.st_mode & 0777);
    unlink(path);
}

static const struct
{
    const char *name;
    void (*run)(void);
} TESTS[] = {
#define T(f) { #f, f }
    T(a_jack_server_is_named_as_jack_names_it), T(a_pipewire_server_is_the_socket_a_client_connects_to),
    T(a_claim_holds_one_process_and_goes_with_it), T(a_line_of_an_earlier_holder_is_not_this_ones),
    T(a_holder_that_is_ending_is_waited_for), T(two_servers_are_two_claims), T(a_claim_that_cannot_be_made_is_said),
    T(the_file_of_every_users_server_can_be_written_by_each),
#undef T
};

int main(int argc, char **argv)
{
    size_t k;
    int run = 0, bad = 0;

    strcpy(g_dir, "/tmp/claim-test.XXXXXX");
    strcpy(g_other, "/tmp/claim-test.XXXXXX");
    strcpy(g_system, "/tmp/claim-test.XXXXXX");
    if (!mkdtemp(g_dir) || !mkdtemp(g_other) || !mkdtemp(g_system))
        return 1;
    for (k = 0; k < sizeof(TESTS) / sizeof(TESTS[0]); k++)
    {
        if (argc > 1 && strcmp(argv[1], TESTS[k].name) != 0)
            continue;
        g_failed = 0;
        TESTS[k].run();
        run++;
        bad += g_failed > 0;
        printf("%s %s\n", g_failed ? "FAIL" : "ok  ", TESTS[k].name);
        fflush(stdout);
    }
    {
        const char *dir[] = { g_dir, g_other, g_system }, *file[] = { "pipewire-0", "second" };
        char path[128];

        for (k = 0; k < 6; k++)
        {
            snprintf(path, sizeof(path), "%s/%s", dir[k / 2], file[k % 2]);
            unlink(path);
        }
        for (k = 0; k < 3; k++)
            rmdir(dir[k]);
    }
    printf("claim tests %s (%d run, %d failed)\n", bad || !run ? "FAILED" : "ok", run, bad);
    return bad || !run;
}
