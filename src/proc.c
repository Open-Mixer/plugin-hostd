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

#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <linux/sockios.h>
#include <stddef.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <omx-contract/check.h>
#include <plugin-db/vocabulary.h>
#include <plugin-hostd-protocol/mod_host.h>

#include "confine.h"
#include "proc.h"
#include "verbs.h"

#define MANIFEST_MAX (4 * 1024 * 1024)
#define MANIFEST_FILE "manifest.ttl"
/* between two looks for a worker that starts, which the add of its first plugin waits for: a worker listens 5 to 10 ms
 * after its start on a PC */
#define CONNECT_LOOK_US 400

int64_t proc_now_ms(void)
{
    struct timespec t;

    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

void proc_env_clear(worker_env_t *env)
{
    memset(env, 0, sizeof(*env));
    env->nice = INT_MIN;
}

static int parse_cpus(const char *list, cpu_set_t *set)
{
    char copy[128], *tok, *save = NULL;

    CPU_ZERO(set);
    snprintf(copy, sizeof(copy), "%s", list);
    for (tok = strtok_r(copy, ",", &save); tok; tok = strtok_r(NULL, ",", &save))
    {
        int a, b;
        char *dash = strchr(tok, '-');

        a = atoi(tok);
        b = dash ? atoi(dash + 1) : a;
        if (a < 0 || b < a || b >= CPU_SETSIZE)
            return -1;
        while (a <= b)
            CPU_SET(a++, set);
    }
    return 0;
}

static void apply_thread(pid_t tid, const worker_env_t *env)
{
    cpu_set_t set;

    if (env->cpus[0] && parse_cpus(env->cpus, &set) == 0)
        sched_setaffinity(tid, sizeof(set), &set);
    if (env->nice != INT_MIN)
        setpriority(PRIO_PROCESS, tid, env->nice);
}

void proc_apply_env(pid_t pid, const worker_env_t *env)
{
    char path[64];
    DIR *dir;
    struct dirent *entry;

    snprintf(path, sizeof(path), "/proc/%d/task", (int)pid);
    dir = opendir(path);
    if (!dir)
    {
        apply_thread(pid, env);
        return;
    }
    while ((entry = readdir(dir)))
        if (entry->d_name[0] >= '0' && entry->d_name[0] <= '9')
            apply_thread((pid_t)atoi(entry->d_name), env);
    closedir(dir);
}

int proc_repin(pid_t pid, const char *from, const char *to)
{
    char path[64];
    DIR *dir;
    struct dirent *entry;
    cpu_set_t old, new, have;
    int moved = 0;

    if (pid <= 0 || parse_cpus(from, &old) != 0 || parse_cpus(to, &new) != 0)
        return -1;
    snprintf(path, sizeof(path), "/proc/%d/task", (int)pid);
    if (!(dir = opendir(path)))
        return -1;
    while ((entry = readdir(dir)))
    {
        pid_t tid;

        if (entry->d_name[0] < '0' || entry->d_name[0] > '9')
            continue;
        tid = (pid_t)atoi(entry->d_name);
        if (sched_getaffinity(tid, sizeof(have), &have) == 0 && CPU_EQUAL(&have, &old) &&
            sched_setaffinity(tid, sizeof(new), &new) == 0)
            moved++;
    }
    closedir(dir);
    return moved;
}

void proc_env_report(pid_t pid, const worker_env_t *env)
{
    int have;

    if (env->nice == INT_MIN)
        return;
    errno = 0;
    have = getpriority(PRIO_PROCESS, pid);
    if (errno == 0 && have != env->nice)
        fprintf(stderr, "worker_env: worker %d keeps nice %d, the nice %d was not applied (a daemon without privilege cannot lower "
                "a worker's nice below its own)\n", (int)pid, have, env->nice);
}

int proc_output(const char *const argv[], int timeout_ms, char *out, size_t size, int *ended)
{
    size_t used = 0;
    int64_t end = proc_now_ms() + timeout_ms;
    int fds[2], null, status, eof = 0;
    pid_t pid;

    OMXC_PRE(argv != NULL && argv[0] != NULL && out != NULL && size > 1 && ended != NULL);
    *ended = 0;
    out[0] = '\0';
    if (pipe2(fds, O_CLOEXEC) != 0)
        return -1;
    null = open("/dev/null", O_RDWR | O_CLOEXEC);
    pid = fork();
    if (pid == 0)
    {
        prctl(PR_SET_PDEATHSIG, SIGKILL);
        dup2(null >= 0 ? null : fds[1], STDIN_FILENO);
        dup2(fds[1], STDOUT_FILENO);
        if (null >= 0)
            dup2(null, STDERR_FILENO);
        signal(SIGPIPE, SIG_DFL);
        execvp(argv[0], (char *const *)argv);
        _exit(127);
    }
    close(fds[1]);
    if (null >= 0)
        close(null);
    if (pid < 0)
    {
        close(fds[0]);
        return -1;
    }
    /* what it prints, until it closes its end, the buffer is full or the time is up */
    while (used < size - 1)
    {
        struct pollfd p = { fds[0], POLLIN, 0 };
        int64_t left = end - proc_now_ms();
        ssize_t got;

        if (left <= 0 || poll(&p, 1, (int)left) <= 0)
            break;
        got = read(fds[0], out + used, size - 1 - used);
        if (got < 0 && errno == EINTR)
            continue;
        if (got <= 0)
        {
            eof = got == 0;
            break;
        }
        used += (size_t)got;
    }
    out[used] = '\0';
    close(fds[0]);
    /* one that closed its output is ending, and is given what is left of the time to; one still printing, or still
     * running past the time, is ended */
    while (eof && waitpid(pid, &status, WNOHANG) == 0 && proc_now_ms() < end)
        usleep(1000);
    if (waitpid(pid, &status, WNOHANG) == 0)
        kill(pid, SIGKILL);
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR)
        ;
    *ended = eof;
    OMXC_POST(used < size && out[used] == '\0');
    return (int)used;
}

int proc_capability(const char *bin, const char *word, int timeout_ms, long *value)
{
    char out[4096], *line, *save = NULL;
    const char *const argv[] = { bin, "--capabilities", NULL };
    int ended, found = 0;
    size_t wlen;

    OMXC_PRE(bin != NULL && word != NULL && value != NULL && !strpbrk(word, "=\n"));
    wlen = strlen(word);
    if (proc_output(argv, timeout_ms, out, sizeof(out), &ended) < 0)
        return -1;
    for (line = strtok_r(out, "\n", &save); line && !found; line = strtok_r(NULL, "\n", &save))
        if (!strncmp(line, word, wlen) && line[wlen] == '=')
        {
            char *rest;
            long v;

            errno = 0;
            v = strtol(line + wlen + 1, &rest, 10);
            if (!errno && rest != line + wlen + 1 && !*rest && v > 0)
            {
                *value = v;
                found = 1;
            }
        }
    OMXC_POST(found == 0 || *value > 0);
    return found;
}

int proc_have_binary(const char *bin)
{
    char *path, *copy, *dir, *save = NULL;
    char full[PATH_MAX];
    int found = 0;

    if (strchr(bin, '/'))
        return access(bin, X_OK) == 0;
    path = getenv("PATH");
    if (!path)
        return 0;
    copy = strdup(path);
    if (!copy)
        return 0;
    for (dir = strtok_r(copy, ":", &save); dir && !found; dir = strtok_r(NULL, ":", &save))
    {
        snprintf(full, sizeof(full), "%s/%s", dir, bin);
        found = access(full, X_OK) == 0;
    }
    free(copy);
    return found;
}

/**
 * @brief A free loopback port in the socket that holds it, bound and not listening.
 *
 * While it is open the kernel gives the port to nobody who asks for any port, a bind of port 0 or a connect: let go of
 * before the worker listens, it went to another daemon's worker now and then, and that daemon's connection to this
 * worker as well, which the worker took for its controller's (#145). The worker binds the number it is told beside it,
 * with SO_REUSEADDR as omx-clap-host and the mod-host of the OpenMixer channel do, or with SO_REUSEPORT as mod-host's
 * own authors do.
 *
 * PRE: port is not NULL.
 * POST: the socket, *port its number; or -1, *port -1 and nothing held.
 */
static int hold_port(int *port)
{
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    int one = 1, fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);

    OMXC_PRE(port != NULL);
    *port = -1;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (fd >= 0 && setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one)) == 0 &&
        setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &one, sizeof(one)) == 0 &&
        bind(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0 && getsockname(fd, (struct sockaddr *)&addr, &len) == 0)
        *port = ntohs(addr.sin_port);
    else if (fd >= 0)
    {
        close(fd);
        fd = -1;
    }
    OMXC_POST((fd >= 0) == (*port > 0));
    return fd;
}

void proc_let_go(worker_ports_t *ports)
{
    OMXC_PRE(ports != NULL);
    OMXC_INVARIANT((ports->hold < 0 || ports->port > 0) && (ports->fb_hold < 0 || ports->fb_port > 0));
    if (ports->hold >= 0)
        close(ports->hold);
    if (ports->fb_hold >= 0)
        close(ports->fb_hold);
    ports->hold = ports->fb_hold = -1;
    OMXC_POST(ports->hold < 0 && ports->fb_hold < 0);
}

int proc_spawn(const conf_t *conf, const char *bin, const char *world_env, const char *world, const worker_env_t *env,
               const char *logfile, pid_t *pid, worker_ports_t *ports)
{
    char port_arg[16], fb_arg[16];
    pid_t child = -1;
    int log;
    sigset_t ends, before;

    OMXC_PRE(bin != NULL && logfile != NULL && pid != NULL && ports != NULL);
    (void)conf;
    ports->hold = hold_port(&ports->port);
    ports->fb_hold = hold_port(&ports->fb_port);
    snprintf(port_arg, sizeof(port_arg), "%d", ports->port);
    snprintf(fb_arg, sizeof(fb_arg), "%d", ports->fb_port);
    log = open(logfile, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    /* until the exec the child has the daemon's handlers, which end the daemon: a worker told to leave that early (one
     * started ahead of a refused add) holds the signal until it is its own */
    sigemptyset(&ends);
    sigaddset(&ends, SIGTERM);
    sigaddset(&ends, SIGINT);
    pthread_sigmask(SIG_BLOCK, &ends, &before);
    if (log >= 0 && ports->hold >= 0 && ports->fb_hold >= 0)
        child = fork();
    if (child != 0)
        pthread_sigmask(SIG_SETMASK, &before, NULL);
    if (child < 0)
    {
        if (log >= 0)
            close(log);
        proc_let_go(ports);
        OMXC_POST(ports->hold < 0 && ports->fb_hold < 0);
        return -1;
    }
    if (child == 0)
    {
        signal(SIGTERM, SIG_DFL);
        signal(SIGINT, SIG_DFL);
        pthread_sigmask(SIG_SETMASK, &before, NULL);
        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1)
            _exit(127);
        dup2(log, STDOUT_FILENO);
        dup2(log, STDERR_FILENO);
        if (log > STDERR_FILENO)
            close(log);
        /* a worker reads nothing on stdin: not the daemon's, which may be a pipe of whoever started it */
        {
            int null = open("/dev/null", O_RDONLY);

            if (null >= 0 && null != STDIN_FILENO)
            {
                dup2(null, STDIN_FILENO);
                close(null);
            }
        }
        signal(SIGPIPE, SIG_DFL);
        if (world_env && world)
            setenv(world_env, world, 1);
        if (env)
            apply_thread(0, env);
        if (proc_confine(NULL, 0) != 0)
            _exit(127);
        if (env && env->thread_pool)
            execlp(bin, bin, "-n", "-p", port_arg, "-f", fb_arg, PHD_WORKER_THREAD_POOL_ON, (char *)NULL);
        else
            execlp(bin, bin, "-n", "-p", port_arg, "-f", fb_arg, (char *)NULL);
        _exit(127);
    }
    close(log);
    *pid = child;
    OMXC_POST(*pid > 0 && ports->hold >= 0 && ports->fb_hold >= 0);
    return 0;
}

/* whether the worker's log carries the ready marker yet: the whole log, a page at a time, the tail of each page kept in
 * front of the next so that a marker split across two reads is still found. A worker says ready after it has set up
 * its world, and what it says about the world comes first: mod-host's lilv writes a warning line for every entry of
 * LV2_PATH that is no bundle, so a world of a few dozen stray files puts the marker past the first page (#105) */
static int log_has_ready(const char *logfile)
{
    char buffer[4096];
    size_t keep = strlen(PHD_WORKER_READY_MARKER) - 1, held = 0;
    ssize_t n;
    int fd = open(logfile, O_RDONLY), found = 0;

    if (fd < 0)
        return 0;
    while (!found && (n = read(fd, buffer + held, sizeof(buffer) - 1 - held)) > 0)
    {
        held += n;
        buffer[held] = '\0';
        /* a NUL inside the page would stop strstr short of the rest of it */
        for (size_t i = 0; i < held; i++)
            if (buffer[i] == '\0')
                buffer[i] = ' ';
        found = strstr(buffer, PHD_WORKER_READY_MARKER) != NULL;
        if (held > keep)
        {
            memmove(buffer, buffer + held - keep, keep);
            held = keep;
        }
    }
    close(fd);
    return found;
}

/**
 * @brief A connection to a port of this machine, each line of which goes at once.
 *
 * PRE: port is a TCP port.
 * POST: the connected socket, the caller's to close; or -1 with nothing left open.
 */
static int connect_loopback(int port)
{
    struct sockaddr_in addr;
    int fd, one = 1;

    OMXC_PRE(port > 0 && port <= 65535);
    fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    /* several lines may go before the first answer: each at once, not when the worker's kernel acknowledged the one before */
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0)
    {
        close(fd);
        return -1;
    }
    OMXC_POST(fd >= 0);
    return fd;
}

int proc_connect(const conf_t *conf, pid_t pid, worker_ports_t *ports, const char *logfile, int *fb_fd)
{
    int64_t start = proc_now_ms();
    int fd = -1, status, exited = 0;

    OMXC_PRE(conf != NULL && ports != NULL && logfile != NULL && fb_fd != NULL);
    *fb_fd = -1;

    while (*fb_fd < 0 && proc_now_ms() - start < conf->ready_timeout_ms)
    {
        if (proc_exited(pid, &status))
        {
            exited = 1;
            break;
        }
        if (fd < 0)
            fd = connect_loopback(ports->port);
        /* the worker takes the command connection first, then the feedback one: both listen before "ready!" */
        if (fd >= 0 && log_has_ready(logfile))
        {
            *fb_fd = connect_loopback(ports->fb_port);
            if (*fb_fd >= 0)
                break;
        }
        usleep(CONNECT_LOOK_US);
    }
    proc_let_go(ports);
    if (*fb_fd < 0)
    {
        if (fd >= 0)
            close(fd);
        fd = exited ? PROC_EXITED : -1;
    }
    OMXC_POST((fd >= 0) == (*fb_fd >= 0) && ports->hold < 0 && ports->fb_hold < 0);
    return fd;
}

int proc_dead(pid_t pid)
{
    siginfo_t info;

    if (pid <= 0)
        return 1;
    memset(&info, 0, sizeof(info));
    if (waitid(P_PID, pid, &info, WEXITED | WNOHANG | WNOWAIT) < 0)
        return errno == ECHILD;
    return info.si_pid == pid;
}

int proc_any_exited(void)
{
    siginfo_t info;

    memset(&info, 0, sizeof(info));
    if (waitid(P_ALL, 0, &info, WEXITED | WNOHANG | WNOWAIT) < 0)
        return 1;
    return info.si_pid != 0;
}

int proc_exited(pid_t pid, int *status)
{
    pid_t r;

    if (pid <= 0)
        return 1;
    r = waitpid(pid, status, WNOHANG);
    return r == pid || (r < 0 && errno == ECHILD);
}

/* the workers the daemon has sent SIGTERM to and not yet reaped, each with the time its grace ends: a worker that exits
 * on SIGTERM leaves as one that exited, which says nothing about the last verb it was sent */
typedef struct { pid_t pid; int64_t kill_at_ms; } stopped_t;
static stopped_t *g_stopped;
static int g_nstopped, g_cstopped;

/* room for one more: the table grows with the workers stopped and not yet reaped, and has no fixed size, because a
 * dropped entry made a later exit read as a crash. Only an allocation that fails records nothing (the worker is still
 * stopped; its exit is then judged as any other, which is the cost of having no memory and nothing worse). */
static int stopped_room(void)
{
    stopped_t *grown;
    int cap;

    if (g_nstopped < g_cstopped)
        return 1;
    cap = g_cstopped ? g_cstopped * 2 : 16;
    grown = realloc(g_stopped, (size_t)cap * sizeof(stopped_t));
    if (!grown)
        return 0;
    g_stopped = grown;
    g_cstopped = cap;
    return 1;
}

int proc_stopped_by_us(pid_t pid)
{
    int n;

    for (n = 0; n < g_nstopped; n++)
        if (g_stopped[n].pid == pid)
        {
            g_stopped[n] = g_stopped[--g_nstopped];
            return 1;
        }
    return 0;
}

int proc_leaving(pid_t pid)
{
    int n;

    for (n = 0; n < g_nstopped; n++)
        if (g_stopped[n].pid == pid)
            return 1;
    return 0;
}

void proc_term(pid_t pid)
{
    if (proc_dead(pid))
        return;
    if (proc_leaving(pid))
        return;
    if (stopped_room())
    {
        g_stopped[g_nstopped].pid = pid;
        g_stopped[g_nstopped++].kill_at_ms = proc_now_ms() + PROC_TERM_GRACE_MS;
    }
    kill(pid, SIGTERM);
}

void proc_term_poll(void)
{
    int64_t now = proc_now_ms();
    int n;

    for (n = 0; n < g_nstopped; n++)
        if (g_stopped[n].kill_at_ms <= now)
        {
            if (!proc_dead(g_stopped[n].pid))
                kill(g_stopped[n].pid, SIGKILL);
            g_stopped[n].kill_at_ms = INT64_MAX; /* killed once: the entry stays until the process is reaped */
        }
}

void proc_stop(pid_t pid)
{
    int status;

    if (pid <= 0)
        return;
    /* blocking, for a worker nobody serves any more (a retired one, one that failed to start, the daemon's end): the
     * same grace as the loop's, kept here with the signals sent in one place */
    proc_term(pid);
    while (!proc_dead(pid) && proc_leaving(pid))
    {
        proc_term_poll();
        usleep(10000);
    }
    waitpid(pid, &status, 0);
    proc_stopped_by_us(pid); /* reaped here, no on_death follows: the entry must not outlive the pid */
}

/* one thread as the kernel sees it: its id, its state letter, what it waits in (wchan), and the top of its kernel stack
 * when the daemon may read it (root, or ptrace rights) */
static size_t say_thread(char *out, size_t size, const char *task, const char *tid)
{
    char path[PATH_MAX], stat[512], wchan[64] = "-", frame[96] = "", state = '?';
    FILE *f;
    char *close;

    snprintf(path, sizeof(path), "%s/%s/stat", task, tid);
    if ((f = fopen(path, "r")) != NULL)
    {
        if (fgets(stat, sizeof(stat), f) && (close = strrchr(stat, ')')) != NULL && close[1] == ' ')
            state = close[2];
        fclose(f);
    }
    snprintf(path, sizeof(path), "%s/%s/wchan", task, tid);
    if ((f = fopen(path, "r")) != NULL)
    {
        if (!fgets(wchan, sizeof(wchan), f) || !*wchan || !strcmp(wchan, "0"))
            snprintf(wchan, sizeof(wchan), "-");
        fclose(f);
    }
    snprintf(path, sizeof(path), "%s/%s/stack", task, tid);
    if ((f = fopen(path, "r")) != NULL)
    {
        char line[160], *sym;

        if (fgets(line, sizeof(line), f) && (sym = strchr(line, ' ')) != NULL)
        {
            sym[strcspn(sym, "\n")] = '\0';
            snprintf(frame, sizeof(frame), " (%s)", sym + 1);
        }
        fclose(f);
    }
    return (size_t)snprintf(out, size, " %s %c %s%s,", tid, state, wchan, frame);
}

/* the threads of a task directory, each as say_thread has it, into out */
static void say_threads(char *out, size_t size, const char *task)
{
    DIR *dir = opendir(task);
    struct dirent *e;
    size_t used = 0;

    out[0] = '\0';
    if (!dir)
        return;
    while ((e = readdir(dir)) && used + 1 < size)
        if (e->d_name[0] >= '0' && e->d_name[0] <= '9')
        {
            size_t n = say_thread(out + used, size - used, task, e->d_name);

            used = n < size - used ? used + n : size - 1;
        }
    closedir(dir);
    if (used && out[used - 1] == ',')
        out[used - 1] = '\0';
}

/* a worker that did not answer in its limit (proc_limit_ms) is said before it is sent SIGTERM (and SIGKILL if it stays):
 * the command, how long it waited, how much of the command it had not read, where each of its threads was, and the
 * daemon's own threads, so a slow machine and a worker stuck behind something each say which */
static void say_unanswered(pid_t pid, int fd, const char *msg, int64_t waited)
{
    char task[64], worker[1024], daemon[512];
    int unread = -1;

    snprintf(task, sizeof(task), "/proc/%d/task", (int)pid);
    say_threads(worker, sizeof(worker), task);
    say_threads(daemon, sizeof(daemon), "/proc/self/task");
    if (ioctl(fd, SIOCOUTQ, &unread) != 0)
        unread = -1;
    fprintf(stderr, "plugin-hostd: worker %d did not answer '%.80s' in %lld ms, %d bytes of it unread; stopped. its threads:%s; "
                    "the daemon's:%s\n", (int)pid, msg, (long long)waited, unread, worker, daemon);
}

int proc_limit_ms(const conf_t *conf, const char *msg)
{
    static const char *const loads[] = { EFFECT_ADD, STATE_LOAD, STATE_SAVE, EFFECT_PRESET_LOAD, EFFECT_PRESET_SAVE,
                                         PHD_VERB_SHOW_EXTERNAL_UI };
    int limit;
    size_t n;

    OMXC_PRE(conf != NULL && msg != NULL);
    limit = conf->rpc_timeout_ms;
    for (n = 0; n < sizeof(loads) / sizeof(loads[0]); n++)
        if (verb_is(msg, loads[n]) && conf->add_timeout_ms > limit)
            limit = conf->add_timeout_ms;
    OMXC_POST(limit == conf->rpc_timeout_ms || (limit == conf->add_timeout_ms && limit > conf->rpc_timeout_ms));
    return limit;
}

void proc_hold(int fd, int hold)
{
    int value = hold != 0, rc;

    OMXC_PRE(fd >= 0);
    /* a socket that is no TCP one, or whose other end is gone, keeps nothing */
    rc = setsockopt(fd, IPPROTO_TCP, TCP_CORK, &value, sizeof(value));
    OMXC_POST(rc == 0 || errno != EBADF);
}

int proc_send(pid_t pid, int fd, const char *msg)
{
    size_t len;
    int rc = RPC_WAS_DEAD;

    OMXC_PRE(msg != NULL);
    len = strlen(msg) + 1;
    if (!proc_dead(pid))
        rc = send(fd, msg, len, MSG_NOSIGNAL) == (ssize_t)len ? RPC_OK : RPC_DIED;
    OMXC_POST(rc == RPC_OK || rc == RPC_DIED || rc == RPC_WAS_DEAD);
    return rc;
}

/**
 * @brief Reads the next bytes of fd, up to the end of one reply: what follows is the reply to the next command, and stays there.
 *
 * They are acknowledged at once: a worker without TCP_NODELAY holds its next reply until then, 40 ms by default.
 *
 * PRE: to takes size bytes, at least one.
 * POST: as recv, and no byte read lies after a NUL.
 */
static ssize_t recv_reply(int fd, char *to, size_t size)
{
    ssize_t n;
    const char *end;
    int one = 1;

    OMXC_PRE(to != NULL && size > 0);
    n = recv(fd, to, size, MSG_PEEK);
    if (n <= 0)
        return n;
    end = memchr(to, '\0', (size_t)n);
    n = recv(fd, to, end ? (size_t)(end - to) + 1 : (size_t)n, 0);
    setsockopt(fd, IPPROTO_TCP, TCP_QUICKACK, &one, sizeof(one));
    OMXC_POST(n <= 0 || !memchr(to, '\0', (size_t)n - 1));
    return n;
}

int proc_answer(const conf_t *conf, pid_t pid, int fd, const char *msg, char **reply)
{
    size_t used = 0, cap = 256;
    char *buffer;
    int64_t start;
    int timeout_ms;

    OMXC_PRE(conf != NULL && msg != NULL && reply != NULL);
    timeout_ms = proc_limit_ms(conf, msg);
    buffer = malloc(cap);
    if (buffer == NULL)
    {
        proc_term(pid);
        return RPC_DIED;
    }
    start = proc_now_ms();
    for (;;)
    {
        struct pollfd pfd = { fd, POLLIN, 0 };
        int left = timeout_ms - (int)(proc_now_ms() - start), ready = 0;
        ssize_t n;

        /* a handled signal cuts the wait short: it is no timeout, the wait goes on for what is left of it */
        if (left > 0 && (ready = poll(&pfd, 1, left)) < 0 && errno == EINTR)
            continue;
        if (left <= 0 || ready <= 0)
        {
            free(buffer);
            say_unanswered(pid, fd, msg, proc_now_ms() - start);
            proc_term(pid);
            return RPC_DIED;
        }
        if (used + 1024 > cap)
        {
            char *bigger = realloc(buffer, cap * 2);

            if (bigger == NULL)
            {
                /* no memory for the rest of the reply: the worker cannot be followed any more, as on a timeout */
                free(buffer);
                proc_term(pid);
                return RPC_DIED;
            }
            buffer = bigger;
            cap *= 2;
        }
        n = recv_reply(fd, buffer + used, cap - used);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
        {
            free(buffer);
            return RPC_DIED;
        }
        used += n;
        if (memchr(buffer, '\0', used))
            break;
    }
    OMXC_POST(memchr(buffer, '\0', used) != NULL);
    *reply = buffer;
    return RPC_OK;
}

int proc_rpc(const conf_t *conf, pid_t pid, int fd, const char *msg, char **reply)
{
    int rc;

    OMXC_PRE(conf != NULL && msg != NULL && reply != NULL);
    rc = proc_send(pid, fd, msg);
    if (rc == RPC_OK)
        rc = proc_answer(conf, pid, fd, msg, reply);
    OMXC_POST(rc != RPC_OK || *reply != NULL);
    return rc;
}

/* a name character of a Turtle prefixed name: the byte after or before one is no boundary */
static int name_char(int c)
{
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_' || c == '-' || c == '.' ||
           c == ':' || (c & 0x80);
}

/* whether the manifest names the plugin as a prefixed name: `@prefix mda: <http://example.org/mda/> .` with the uri
 * http://example.org/mda/Piano is written mda:Piano (mda-lv2's bundles do so, and so do most LV2 manifests) */
static int manifest_prefixed(const char *text, const char *uri)
{
    const char *p = text;

    while ((p = strstr(p, "prefix")) != NULL)
    {
        const char *name, *colon, *open, *close;
        char prefix[128], full[2048];
        size_t n, ns_len, uri_len = strlen(uri);
        const char *at;

        p += 6;
        name = p;
        while (*name == ' ' || *name == '\t')
            name++;
        colon = name;
        while (*colon && *colon != ':' && *colon != ' ' && *colon != '\t' && *colon != '\n' && *colon != '<')
            colon++;
        if (*colon != ':' || (size_t)(colon - name) >= sizeof(prefix))
            continue;
        snprintf(prefix, sizeof(prefix), "%.*s", (int)(colon - name), name);
        open = colon + 1;
        while (*open == ' ' || *open == '\t')
            open++;
        if (*open != '<' || !(close = strchr(open, '>')))
            continue;
        ns_len = (size_t)(close - open - 1);
        if (ns_len == 0 || ns_len >= uri_len || strncmp(open + 1, uri, ns_len) != 0 || strchr(uri + ns_len, '/') ||
            strchr(uri + ns_len, '#'))
            continue;
        n = (size_t)snprintf(full, sizeof(full), "%s:%s", prefix, uri + ns_len);
        if (n >= sizeof(full))
            continue;
        for (at = text; (at = strstr(at, full)) != NULL; at += n)
            if ((at == text || !name_char((unsigned char)at[-1])) && !(name_char((unsigned char)at[n]) && !(at[n] == '.' && !name_char((unsigned char)at[n + 1]))))
                return 1;
    }
    return 0;
}

/* MANIFEST_NAMES when the bundle's manifest names the plugin, and MANIFEST_REALISES when the bundle also holds a plugin
 * binary: in the manifest, or in a Turtle file the manifest links, as lilv reads both (eq10q's sapistaEQv2.lv2 and
 * lv2-stereo-mixer name lv2:binary only in their linked file). A bundle that only adds to a plugin, such as a generated
 * MOD GUI or a GTK UI bridge whose manifest holds a ui:binary, names it too and cannot run it (plugin-qualification#274) */
enum { MANIFEST_NOT, MANIFEST_NAMES, MANIFEST_REALISES };

unsigned long proc_manifest_reads;

/* whether Turtle `text` holds a plugin binary: a "binary" predicate (a prefixed name ending ":binary" or an IRI ending
 * "#binary>", never a word that only contains it, such as a uri) that is not the UI extension's (ui:binary, or its full
 * IRI), which names a UI's library and runs no plugin */
static int holds_plugin_binary(const char *text)
{
    const char *at;

    for (at = text; (at = strstr(at, "binary")) != NULL; at += 6)
    {
        size_t before = (size_t)(at - text);
        int after = (unsigned char)at[6];

        if (before == 0 || (at[-1] != ':' && at[-1] != '#'))
            continue;
        if (at[-1] == ':' ? name_char(after) && after != '.' : after != '>')
            continue;
        if (before >= 3 && !strncmp(at - 3, "ui:", 3) && (before == 3 || !name_char((unsigned char)at[-4])))
            continue;
        if (before >= 14 && !strncmp(at - 14, "extensions/ui#", 14))
            continue;
        return 1;
    }
    return 0;
}

/** the text of the file `name` of `bundle`, malloc'd, and in *seen the file it was read from. Counted as a manifest read
 *
 * PRE: bundle, name and seen are not NULL.
 * POST: a text that ends in a NUL, or NULL when `name` is no regular file of 1 to MANIFEST_MAX bytes or could not be read;
 * *seen is all 0 when the answer says nothing of the file: it could not be opened or read, or memory ran out.
 */
static char *bundle_text(const char *bundle, const char *name, struct stat *seen)
{
    char path[PATH_MAX], *text = NULL;
    size_t got = 0;
    ssize_t n = 0;
    int fd = -1;

    OMXC_PRE(bundle != NULL && name != NULL && seen != NULL);
    memset(seen, 0, sizeof(*seen));
    proc_manifest_reads++;
    if ((size_t)snprintf(path, sizeof(path), "%s/%s", bundle, name) < sizeof(path))
        fd = open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0)
        return NULL;
    if (fstat(fd, seen) == 0 && S_ISREG(seen->st_mode) && seen->st_size > 0 && seen->st_size <= MANIFEST_MAX)
    {
        text = malloc((size_t)seen->st_size + 1);
        while (text && got < (size_t)seen->st_size &&
               ((n = read(fd, text + got, (size_t)seen->st_size - got)) > 0 || (n < 0 && errno == EINTR)))
            got += n > 0 ? (size_t)n : 0;
        if (!text || n < 0)
        {
            free(text);
            text = NULL;
            memset(seen, 0, sizeof(*seen));
        }
        else
            text[got] = '\0';
    }
    close(fd);
    OMXC_POST(!text || text[got] == '\0');
    return text;
}

/** whether a Turtle file the manifest `text` links by a relative IRI (<name.ttl>, inside the bundle: no scheme, no "..")
 * holds a plugin binary
 *
 * PRE: bundle and text are not NULL.
 * POST: none: 0 or 1.
 */
static int linked_binary(const char *bundle, const char *text)
{
    const char *open, *close;

    OMXC_PRE(bundle != NULL && text != NULL);
    for (open = strchr(text, '<'); open && (close = strchr(open, '>')) != NULL; open = strchr(close, '<'))
    {
        char name[PATH_MAX], *linked;
        struct stat seen;
        size_t len = (size_t)(close - open - 1);
        int holds;

        if (len < 5 || len >= sizeof(name) || strncmp(close - 4, ".ttl", 4) || memchr(open + 1, ':', len))
            continue;
        snprintf(name, sizeof(name), "%.*s", (int)len, open + 1);
        if (strstr(name, "..") || !strcmp(name, "manifest.ttl") || !(linked = bundle_text(bundle, name, &seen)))
            continue;
        holds = holds_plugin_binary(linked);
        free(linked);
        if (holds)
            return 1;
    }
    return 0;
}

/* whether Turtle `text` types a subject lv2:Plugin (a prefixed name ending ":Plugin", or the class's full IRI): lilv
 * finds a plugin only where a manifest says so, and reads that plugin's linked files. A data bundle's manifest (a
 * pset:Preset that lv2:appliesTo the plugin) types none, so no file it links can hold the plugin's binary */
static int declares_plugin(const char *text)
{
    const char *at;

    for (at = text; (at = strstr(at, "Plugin")) != NULL; at += 6)
    {
        size_t before = (size_t)(at - text);
        int after = (unsigned char)at[6];

        if (before == 0 || (at[-1] != ':' && at[-1] != '#'))
            continue;
        if (at[-1] == ':' ? name_char(after) && after != '.' : after != '>')
            continue;
        if (at[-1] == '#' && (before < 8 || strncmp(at - 8, "lv2core#", 8)))
            continue;
        return 1;
    }
    return 0;
}

/** what the manifest `text` of `bundle` is to the plugin: MANIFEST_NOT, MANIFEST_NAMES or MANIFEST_REALISES
 *
 * PRE: bundle and uri are not NULL; a NULL text is a bundle with no manifest to read.
 * POST: one of the three.
 */
static int text_names(const char *bundle, const char *text, const char *uri)
{
    char needle[2048];
    int found = MANIFEST_NOT;

    OMXC_PRE(bundle != NULL && uri != NULL);
    snprintf(needle, sizeof(needle), "<%s>", uri);
    if (text && (strstr(text, needle) != NULL || manifest_prefixed(text, uri)))
        found = holds_plugin_binary(text) || (declares_plugin(text) && linked_binary(bundle, text)) ? MANIFEST_REALISES
                                                                                          : MANIFEST_NAMES;
    OMXC_POST(found == MANIFEST_NOT || found == MANIFEST_NAMES || found == MANIFEST_REALISES);
    return found;
}

/** what the bundle is to the plugin by its manifest as the disk holds it now
 *
 * PRE: bundle and uri are not NULL.
 * POST: none: text_names()'s answer.
 */
static int manifest_names(const char *bundle, const char *uri)
{
    struct stat seen;
    char *text;
    int found;

    OMXC_PRE(bundle != NULL && uri != NULL);
    text = bundle_text(bundle, MANIFEST_FILE, &seen);
    found = text_names(bundle, text, uri);
    free(text);
    return found;
}

struct stat proc_file_now(const char *bundle, const char *name)
{
    char full[PATH_MAX];
    struct stat st;

    OMXC_PRE(bundle != NULL && name != NULL);
    if ((size_t)snprintf(full, sizeof(full), "%s/%s", bundle, name) >= sizeof(full) || stat(full, &st) != 0)
        memset(&st, 0, sizeof(st));
    return st;
}

int proc_same_file(const struct stat *a, const struct stat *b)
{
    OMXC_PRE(a != NULL && b != NULL);
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino && a->st_size == b->st_size &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

/** the change times of the directories of lv2_path, in order, into *out (malloc'd): tv_sec -1 for one that is not there.
 * Not their modification times, which an unpacked archive sets back to its own
 *
 * PRE: lv2_path and out are not NULL.
 * POST: how many directories; -1 short of memory, and *out is untouched.
 */
static int path_dir_times(const char *lv2_path, struct timespec **out)
{
    char *copy, *dir, *save = NULL;
    struct timespec *t = NULL, *grown;
    int n = 0;

    OMXC_PRE(lv2_path != NULL && out != NULL);
    copy = strdup(lv2_path);
    if (!copy)
        return -1;
    for (dir = strtok_r(copy, ":", &save); dir; dir = strtok_r(NULL, ":", &save))
    {
        struct stat st;

        if (!(grown = realloc(t, (n + 1) * sizeof(*t))))
        {
            free(t);
            free(copy);
            return -1;
        }
        t = grown;
        if (stat(dir, &st) == 0)
            t[n] = st.st_ctim;
        else
            t[n].tv_sec = -1, t[n].tv_nsec = 0;
        n++;
    }
    free(copy);
    *out = t;
    OMXC_POST(n >= 0);
    return n;
}

/** whether two readings of one path's directory times are the same: no bundle was added or removed between them
 *
 * PRE: a holds na times and b nb; a count of -1 is a reading that could not be made, the same as no other.
 * POST: none: 0 or 1.
 */
static int same_times(const struct timespec *a, int na, const struct timespec *b, int nb)
{
    int k;

    OMXC_PRE((a != NULL || na <= 0) && (b != NULL || nb <= 0));
    if (na < 0 || na != nb)
        return 0;
    for (k = 0; k < na; k++)
        if (a[k].tv_sec != b[k].tv_sec || a[k].tv_nsec != b[k].tv_nsec)
            return 0;
    return 1;
}

/** whether the entry of a directory is a bundle, by its name
 *
 * PRE: none: scandir's entry.
 * POST: none: 0 or 1.
 */
static int bundle_name(const struct dirent *entry)
{
    size_t n = strlen(entry->d_name);

    return n >= 5 && strcmp(entry->d_name + n - 4, ".lv2") == 0;
}

/** the bundles of one directory in byte order of their names: the order the rule takes them in, not readdir's
 *
 * PRE: none: scandir's entries.
 * POST: none: strcmp's answer.
 */
static int byte_order(const struct dirent **a, const struct dirent **b)
{
    return strcmp((*a)->d_name, (*b)->d_name);
}

/* the bundles of the search path last looked at, its directories in order and the bundles of one directory in byte order,
 * each with its manifest's text. A plugin not looked up before is found in these texts: the path is listed again only when
 * a directory of it has changed, and a manifest read again only when its file is not the one it was read from (another in
 * its place, or written to), so the answer is the one a new walk would give. A Zynthian's path holds 931 bundles and
 * 1.8 MB of manifests. The daemon's lookups run on its one control thread. */
static struct
{
    char *path;                 // NULL: nothing is kept
    struct timespec *dirs;      // as path_dir_times gave them before the path was listed
    int ndirs;                  // -1: a directory could not be listed, so the next lookup lists the path again
    struct manifest
    {
        char *bundle, *text;    // text NULL: no manifest to read
        struct stat seen;       // the file the text is of, all 0 when there was none
        struct stat dir;        // of an unfinished bundle its directory, taken before anything but the manifest was read
        int unfinished;         // whether the bundle may still be being written (walk_unfinished)
    } *bundle;
    int n;
} g_walk;

unsigned long proc_path_looks;

/** nothing kept of the path any more
 *
 * PRE: none.
 * POST: g_walk is of no path and holds no memory.
 */
static void walk_drop(void)
{
    int k;

    for (k = 0; k < g_walk.n; k++)
    {
        free(g_walk.bundle[k].bundle);
        free(g_walk.bundle[k].text);
    }
    free(g_walk.bundle);
    free(g_walk.dirs);
    free(g_walk.path);
    memset(&g_walk, 0, sizeof(g_walk));
    OMXC_POST(g_walk.path == NULL && g_walk.n == 0);
}

/** the bundles of the directory `dir` of the path and their manifests, behind those g_walk holds
 *
 * PRE: dir is not NULL; g_walk is of the path `dir` is of.
 * POST: 0; -1 short of memory. A directory that is there and cannot be listed is one of no bundles, and g_walk.ndirs is
 * -1: no later lookup takes that for an answer.
 */
static int walk_add_dir(const char *dir)
{
    struct dirent **list = NULL;
    struct manifest *grown;
    int n, k, known, whole = 1;

    OMXC_PRE(dir != NULL && g_walk.path != NULL);
    n = scandir(dir, &list, bundle_name, byte_order);
    known = n >= 0 || errno == ENOENT;
    if (!known)
        g_walk.ndirs = -1;
    if (n > 0 && (grown = realloc(g_walk.bundle, (size_t)(g_walk.n + n) * sizeof(*grown))) != NULL)
        g_walk.bundle = grown;
    else
        whole = n <= 0;
    for (k = 0; k < n; k++)
    {
        char bundle[PATH_MAX];
        struct manifest *m = whole ? &g_walk.bundle[g_walk.n] : NULL;

        snprintf(bundle, sizeof(bundle), "%s/%s", dir, list[k]->d_name);
        free(list[k]);
        if (m && (m->bundle = strdup(bundle)) != NULL)
        {
            m->text = bundle_text(bundle, MANIFEST_FILE, &m->seen);
            g_walk.n++;
        }
        else
            whole = 0;
    }
    free(list);
    OMXC_POST(known || g_walk.ndirs == -1);
    return whole ? 0 : -1;
}

/* a manifest this young when it is read may be of a bundle that is still being written: a package's files come one after
 * another, the manifest before the Turtle that holds the version */
#define UNFINISHED_S 60

/** whether a file's last change is so recent that its bundle may still be being written; one in the future is
 *
 * PRE: st is not NULL.
 * POST: none: 0 or 1.
 */
static int young(const struct stat *st, time_t now)
{
    OMXC_PRE(st != NULL);
    return st->st_ctim.tv_sec > now - UNFINISHED_S;
}

/** says of each bundle g_walk holds whether it may still be being written, and of such a one what its directory is now: a
 * bundle's directory is there before its manifest, and what is then written into it changes no directory of the path
 *
 * PRE: every bundle g_walk holds has its manifest as it was read.
 * POST: a bundle without a manifest is unfinished.
 */
static void walk_unfinished(void)
{
    const time_t now = time(NULL);
    int k;

    for (k = 0; k < g_walk.n; k++)
    {
        struct manifest *m = &g_walk.bundle[k];

        OMXC_PRE(m->bundle != NULL);
        /* no manifest: its time is 0, and it is no less unfinished for that */
        m->unfinished = !m->text || young(&m->seen, now);
        if (m->unfinished)
            m->dir = proc_file_now(m->bundle, ".");
        OMXC_POST(m->text || m->unfinished);
    }
}

/** g_walk is made the bundles of lv2_path as they are now, and their manifests; dirs and ndirs are path_dir_times() of it,
 * taken just before: a bundle added while the path is read changes them, and the next lookup lists it again
 *
 * PRE: lv2_path is not NULL; dirs holds ndirs times.
 * POST: 0 and g_walk is of lv2_path; -1 short of memory, and g_walk is of no path.
 */
static int walk_of(const char *lv2_path, const struct timespec *dirs, int ndirs)
{
    char *copy = NULL, *dir, *save = NULL;
    int k, whole = 1;

    OMXC_PRE(lv2_path != NULL && (dirs != NULL || ndirs <= 0));
    proc_path_looks++;
    if (g_walk.path && !strcmp(g_walk.path, lv2_path) && same_times(g_walk.dirs, g_walk.ndirs, dirs, ndirs))
        for (k = 0; k < g_walk.n; k++)
        {
            struct manifest *m = &g_walk.bundle[k];
            const struct stat now = proc_file_now(m->bundle, MANIFEST_FILE);

            if (proc_same_file(&now, &m->seen))
                continue;
            free(m->text);
            m->text = bundle_text(m->bundle, MANIFEST_FILE, &m->seen);
        }
    else
    {
        walk_drop();
        g_walk.path = strdup(lv2_path);
        g_walk.dirs = malloc((size_t)(ndirs > 0 ? ndirs : 1) * sizeof(*dirs));
        g_walk.ndirs = ndirs;
        copy = strdup(lv2_path);
        whole = g_walk.path && g_walk.dirs && copy && ndirs >= 0;
        if (whole && ndirs > 0)
            memcpy(g_walk.dirs, dirs, (size_t)ndirs * sizeof(*dirs));
        for (dir = whole ? strtok_r(copy, ":", &save) : NULL; dir && whole; dir = strtok_r(NULL, ":", &save))
            whole = walk_add_dir(dir) == 0;
        free(copy);
        if (!whole)
            walk_drop();
    }
    walk_unfinished();
    OMXC_POST(whole ? !strcmp(g_walk.path, lv2_path) : !g_walk.path);
    return whole ? 0 : -1;
}

void proc_lv2_look(const char *lv2_path)
{
    struct timespec *now = NULL;
    int ndirs;

    OMXC_PRE(lv2_path != NULL);
    ndirs = path_dir_times(lv2_path, &now);
    (void)walk_of(lv2_path, now, ndirs);
    free(now);
    OMXC_POST(!g_walk.path || !strcmp(g_walk.path, lv2_path));
}

/* the rule proc_find_lv2_bundle applies is plugin-db's one declared bundle rule, newest-version: a second rule declared
 * there is a choice this lookup does not make yet */
_Static_assert(OMX_PLUGIN_DB_BUNDLE_RULES_COUNT == 1u, "plugin-db declares one bundle rule, newest-version");

/* more unfinished bundles than this and the answer is not kept: the next lookup looks at every manifest, which costs the
 * same */
#define UNFINISHED_MAX 64

/** the bundles of a look at the path that were unfinished then: an answer is kept with them, and only while each is as it was
 *
 * @invariant `unfinished-has-its-bundles`: a list of n > 0 bundles has them.
 */
struct unfinished_list
{
    struct unfinished
    {
        char *bundle;
        struct stat manifest, dir;
    } *bundle;
    int n;
};

/** the list's memory given back
 *
 * PRE: l is not NULL.
 * POST: the list holds nothing.
 */
static void unfinished_free(struct unfinished_list *l)
{
    OMXC_PRE(l != NULL);
    OMXC_INVARIANT(l->n == 0 || l->bundle != NULL);
    while (l->n > 0)
        free(l->bundle[--l->n].bundle);
    free(l->bundle);
    l->bundle = NULL;
    OMXC_POST(l->n == 0);
}

/** the unfinished bundles of the path g_walk is of, into l
 *
 * PRE: l is not NULL and holds nothing.
 * POST: 0 and l holds every one of them; -1 when they are more than UNFINISHED_MAX or there is no memory, and l is empty.
 */
static int unfinished_take(struct unfinished_list *l)
{
    int k, n = 0;

    OMXC_PRE(l != NULL && l->n == 0 && l->bundle == NULL);
    for (k = 0; k < g_walk.n; k++)
        n += g_walk.bundle[k].unfinished;
    if (n == 0)
        return 0;
    if (n > UNFINISHED_MAX || !(l->bundle = calloc((size_t)n, sizeof(*l->bundle))))
        return -1;
    for (k = 0; k < g_walk.n; k++)
    {
        const struct manifest *m = &g_walk.bundle[k];

        if (!m->unfinished)
            continue;
        if (!(l->bundle[l->n].bundle = strdup(m->bundle)))
        {
            unfinished_free(l);
            return -1;
        }
        l->bundle[l->n].manifest = m->seen;
        l->bundle[l->n++].dir = m->dir;
    }
    OMXC_POST(l->n == n);
    return 0;
}

/** whether every bundle of the list is as it was: no manifest came or changed, and no file came into it or left it. A bundle
 * that is as it was and has become old enough leaves the list: a look now would call it finished
 *
 * PRE: l is not NULL.
 * POST: 1 for an empty list, else 0 or 1; every bundle without a manifest stays in it.
 */
static int unfinished_same(struct unfinished_list *l)
{
    const time_t now = time(NULL);
    int k;

    OMXC_PRE(l != NULL && (l->n == 0 || l->bundle != NULL));
    for (k = 0; k < l->n; k++)
    {
        const struct stat manifest = proc_file_now(l->bundle[k].bundle, MANIFEST_FILE);
        const struct stat dir = proc_file_now(l->bundle[k].bundle, ".");

        if (!proc_same_file(&manifest, &l->bundle[k].manifest) || !proc_same_file(&dir, &l->bundle[k].dir))
            return 0;
        if (manifest.st_ino == 0 || young(&manifest, now))
            continue;
        free(l->bundle[k].bundle);
        l->bundle[k--] = l->bundle[--l->n];
    }
    OMXC_INVARIANT(l->n == 0 || l->bundle != NULL);
    return 1;
}

/* the bundles found holding a plugin's binary, by search path and uri: a repeat lookup reads that one manifest again
 * and looks at no other. Only an answer that holds the binary is kept, only while its manifest still holds it, and
 * only while no directory of the path has changed since (no bundle added or removed: a newer version installed beside
 * it is found as a walk finds it), and only while each bundle that was unfinished then is as it was: a look between a new
 * bundle's directory and its manifest finds the old one, and nothing that comes after changes the path's directory. The
 * daemon's lookups run on its one control thread. */
#define BUNDLE_MEMO_MAX 4096
static struct bundle_memo
{
    char *path, *uri, *bundle;
    struct timespec *dirs;      // each directory of the path when the bundle was found, as path_dir_times gives them
    int ndirs;
    struct unfinished_list open;        // the bundles of the path that were unfinished then
} g_bundle_memo[BUNDLE_MEMO_MAX];
static int g_bundle_memos;

static struct bundle_memo *bundle_memo_find(const char *lv2_path, const char *uri)
{
    int k;

    for (k = 0; k < g_bundle_memos; k++)
        if (!strcmp(g_bundle_memo[k].uri, uri) && !strcmp(g_bundle_memo[k].path, lv2_path))
            return &g_bundle_memo[k];
    return NULL;
}

/** remembers a bundle that holds the plugin's binary, with the path's directory times `dirs` it takes over; with no
 * memory for it, no times or too many unfinished bundles, nothing is remembered and the next lookup walks the path
 *
 * PRE: lv2_path, uri and bundle are texts, and g_walk is of lv2_path; ndirs is -1 when there are no times.
 * POST: none: whether it is remembered shows in nothing but the next lookup's time.
 */
static void bundle_memo_keep(const char *lv2_path, const char *uri, const char *bundle, struct timespec *dirs, int ndirs)
{
    struct unfinished_list open = { NULL, 0 };
    struct bundle_memo *m;
    char *copy;

    OMXC_PRE(lv2_path && uri && bundle);
    m = bundle_memo_find(lv2_path, uri);
    copy = ndirs < 0 || unfinished_take(&open) != 0 ? NULL : strdup(bundle);
    if (!copy)
    {
        unfinished_free(&open);
        free(dirs);
        return;
    }
    if (m)
    {
        free(m->bundle);
        free(m->dirs);
        unfinished_free(&m->open);
        m->open = open;
        m->bundle = copy;
        m->dirs = dirs;
        m->ndirs = ndirs;
        return;
    }
    if (g_bundle_memos == BUNDLE_MEMO_MAX)
    {
        unfinished_free(&open);
        free(copy);
        free(dirs);
        return;
    }
    m = &g_bundle_memo[g_bundle_memos];
    m->path = strdup(lv2_path);
    m->uri = strdup(uri);
    if (!m->path || !m->uri)
    {
        free(m->path);
        free(m->uri);
        unfinished_free(&open);
        free(copy);
        free(dirs);
        return;
    }
    m->bundle = copy;
    m->dirs = dirs;
    m->ndirs = ndirs;
    m->open = open;
    g_bundle_memos++;
}

/* the best candidate so far, and its version once a second candidate made it needed */
struct candidate
{
    char *bundle;
    long minor, micro;
    int versioned;
};

/* `bundle` against the best so far: it replaces it only with a higher version, so of equal versions the first stays */
static void candidate_offer(struct candidate *c, const char *bundle, const char *uri, proc_lv2_version_fn version)
{
    long minor = 0, micro = 0;
    char *copy;

    if (!c->bundle)
    {
        c->bundle = strdup(bundle);
        c->versioned = 0;
        return;
    }
    if (!c->versioned)
    {
        c->minor = c->micro = 0;
        if (version)
            version(c->bundle, uri, &c->minor, &c->micro);
        c->versioned = 1;
    }
    if (version)
        version(bundle, uri, &minor, &micro);
    if (minor < c->minor || (minor == c->minor && micro <= c->micro) || !(copy = strdup(bundle)))
        return;
    free(c->bundle);
    c->bundle = copy;
    c->minor = minor;
    c->micro = micro;
}

#define PRESET_MEMO_MAX 1024

/** bundles found, by directory: whole is 0 when one of them is missing for want of memory
 *
 * @invariant `list-has-its-bundles`: a list of n > 0 bundles has them.
 */
struct bundle_list
{
    char **bundle;
    int n, whole;
};

/** the bundle behind those of the list; a list that misses one takes no more
 *
 * PRE: l and bundle are not NULL.
 * POST: the list holds it, or is not whole.
 */
static void list_add(struct bundle_list *l, const char *bundle)
{
    char **grown;

    OMXC_PRE(l != NULL && bundle != NULL);
    OMXC_INVARIANT(l->n == 0 || l->bundle != NULL);
    grown = l->whole ? realloc(l->bundle, (size_t)(l->n + 1) * sizeof(*grown)) : NULL;
    if (grown)
        l->bundle = grown;
    if (grown && (grown[l->n] = strdup(bundle)) != NULL)
        l->n++;
    else
        l->whole = 0;
    OMXC_POST(!l->whole || l->n > 0);
}

/** the list's memory given back
 *
 * PRE: l is not NULL.
 * POST: the list holds nothing.
 */
static void list_free(struct bundle_list *l)
{
    OMXC_PRE(l != NULL);
    OMXC_INVARIANT(l->n == 0 || l->bundle != NULL);
    while (l->n > 0)
        free(l->bundle[--l->n]);
    free(l->bundle);
    l->bundle = NULL;
    OMXC_POST(l->n == 0);
}

static void preset_memo_keep(const char *lv2_path, const char *uri, struct bundle_list *data, const struct timespec *dirs,
                             int ndirs);

char *proc_find_lv2_bundle(const char *lv2_path, const char *uri, proc_lv2_version_fn version)
{
    struct candidate real = { NULL, 0, 0, 0 }, named = { NULL, 0, 0, 0 };
    struct bundle_list data = { NULL, 0, 1 };
    struct bundle_memo *m;
    struct timespec *now = NULL;
    int ndirs, k;

    OMXC_PRE(lv2_path != NULL && uri != NULL);
    m = bundle_memo_find(lv2_path, uri);
    ndirs = path_dir_times(lv2_path, &now);
    if (m && same_times(now, ndirs, m->dirs, m->ndirs) && unfinished_same(&m->open) &&
        manifest_names(m->bundle, uri) == MANIFEST_REALISES)
    {
        free(now);
        return strdup(m->bundle);
    }
    if (walk_of(lv2_path, now, ndirs) != 0)
    {
        free(now);
        return NULL;
    }
    /* plugin-db's one rule (OMX_PLUGIN_DB_BUNDLE_RULES_NEWEST_VERSION): of the candidates, the realising bundles or, when
     * none realises the plugin, the ones that name it, the highest lv2:minorVersion then lv2:microVersion; of equal
     * versions the first in the path, its directories in order and the bundles of one directory in byte order */
    for (k = 0; k < g_walk.n; k++)
    {
        const char *bundle = g_walk.bundle[k].bundle;

        switch (text_names(bundle, g_walk.bundle[k].text, uri))
        {
        case MANIFEST_REALISES:
            candidate_offer(&real, bundle, uri, version);
            break;
        case MANIFEST_NAMES:
            /* a manifest may leave the binary to a file it links: those that name the plugin, when none holds one */
            candidate_offer(&named, bundle, uri, version);
            /* and every one of them is a data bundle of the plugin, which its worker's world links (#422) */
            list_add(&data, bundle);
            break;
        }
    }
    /* the look at every manifest found the data bundles too: they are kept as the look for them keeps them, so a new
     * plugin's add looks once (#422). A list short of one for want of memory is kept by no one */
    if (data.whole)
        preset_memo_keep(lv2_path, uri, &data, now, ndirs);
    list_free(&data);
    if (real.bundle)
    {
        free(named.bundle);
        bundle_memo_keep(lv2_path, uri, real.bundle, now, ndirs);
        return real.bundle;
    }
    free(now);
    OMXC_POST(!named.bundle || *named.bundle);
    return named.bundle;
}

/** the data bundles of a plugin by search path and uri, as the last walk found them, with the time each directory of the
 * path was last changed then: a bundle added to or removed from a directory changes it, so while none has changed the
 * same bundles are answered, and no manifest is looked at but those of the bundles that were unfinished then. A memo that cannot be kept is no memo: the next call looks.
 *
 * @invariant `found-with-its-times`: a memo that holds bundles holds the times they were found at.
 */
struct preset_memo
{
    char *path, *uri;
    struct bundle_list data;
    struct timespec *dirs;      // each directory of the path, in order: its st_ctim, or tv_sec -1 when it is not there
    int ndirs;
    struct unfinished_list open;        // the bundles of the path that were unfinished then
};
static struct preset_memo g_preset_memo[PRESET_MEMO_MAX];
static int g_preset_memos;

/** the memo holds no answer: the next call looks
 *
 * PRE: m is not NULL.
 * POST: m holds no bundle and no times; its path and uri stay.
 */
static void preset_memo_clear(struct preset_memo *m)
{
    OMXC_PRE(m != NULL);
    OMXC_INVARIANT(m->data.n == 0 || m->dirs != NULL);
    list_free(&m->data);
    unfinished_free(&m->open);
    free(m->dirs);
    m->dirs = NULL;
    m->ndirs = 0;
    OMXC_POST(m->data.n == 0 && m->dirs == NULL);
}

int proc_lv2_preset_bundles(const char *lv2_path, const char *uri, int (*fn)(void *ctx, const char *bundle), void *ctx)
{
    struct preset_memo *m = NULL;
    struct bundle_list data = { NULL, 0, 1 };
    struct timespec *now = NULL;
    int ndirs, k, found;

    OMXC_PRE(lv2_path != NULL && uri != NULL && fn != NULL);
    ndirs = path_dir_times(lv2_path, &now);
    for (k = 0; k < g_preset_memos && !m; k++)
        if (!strcmp(g_preset_memo[k].uri, uri) && !strcmp(g_preset_memo[k].path, lv2_path))
            m = &g_preset_memo[k];
    if (m && m->dirs && same_times(now, ndirs, m->dirs, m->ndirs) && unfinished_same(&m->open))
    {
        free(now);
        for (k = 0; k < m->data.n; k++)
            if (fn(ctx, m->data.bundle[k]) != 0)
                return -1;
        return m->data.n;
    }
    if (walk_of(lv2_path, now, ndirs) != 0)
        data.whole = 0;
    /* a manifest that names the plugin and holds no binary: presets, a MOD GUI, data for it; never code */
    for (k = 0; k < g_walk.n && data.whole; k++)
        if (text_names(g_walk.bundle[k].bundle, g_walk.bundle[k].text, uri) == MANIFEST_NAMES)
            list_add(&data, g_walk.bundle[k].bundle);
    for (k = 0; k < data.n && data.whole && fn(ctx, data.bundle[k]) == 0; k++)
        ;
    found = data.whole && k == data.n ? data.n : -1;
    /* kept with the times read before the look: a bundle added since changes them, and the next call looks again */
    if (data.whole)
        preset_memo_keep(lv2_path, uri, &data, now, ndirs);
    list_free(&data);
    free(now);
    OMXC_POST(found >= -1);
    return found;
}

/** keeps the data bundles found for the plugin with the path's directory times read before they were looked for (dirs,
 * ndirs: copied), as proc_lv2_preset_bundles answers them back
 *
 * PRE: lv2_path, uri and data are not NULL; data is whole; dirs holds ndirs times.
 * POST: data holds nothing: its bundles are the memo's, or are given back when they cannot be kept.
 */
static void preset_memo_keep(const char *lv2_path, const char *uri, struct bundle_list *data, const struct timespec *dirs,
                             int ndirs)
{
    struct preset_memo *m = NULL;
    struct timespec *copy;
    int k;

    OMXC_PRE(lv2_path != NULL && uri != NULL && data != NULL && data->whole && (dirs != NULL || ndirs <= 0));
    copy = ndirs > 0 ? malloc((size_t)ndirs * sizeof(*copy)) : NULL;
    for (k = 0; k < g_preset_memos && !m; k++)
        if (!strcmp(g_preset_memo[k].uri, uri) && !strcmp(g_preset_memo[k].path, lv2_path))
            m = &g_preset_memo[k];
    if (!m && g_preset_memos < PRESET_MEMO_MAX && copy)
    {
        m = &g_preset_memo[g_preset_memos];
        memset(m, 0, sizeof(*m));
        if ((m->path = strdup(lv2_path)) && (m->uri = strdup(uri)))
            g_preset_memos++;
        else
        {
            free(m->path);
            m = NULL;
        }
    }
    /* no times to hold it by: a memo that is kept is one that would answer a walk's question, or none at all */
    if (m)
        preset_memo_clear(m);
    if (m && copy && unfinished_take(&m->open) == 0)
    {
        memcpy(copy, dirs, (size_t)ndirs * sizeof(*copy));
        m->data = *data;
        m->dirs = copy;
        m->ndirs = ndirs;
        data->bundle = NULL;
        data->n = 0;
        OMXC_INVARIANT(m->data.n == 0 || m->dirs != NULL);
    }
    else
        free(copy);
    list_free(data);
    OMXC_POST(data->bundle == NULL && data->n == 0);
}

int proc_parse_stat(const char *text, long long *utime, long long *stime)
{
    const char *p = strrchr(text, ')');
    char copy[1024], *save = NULL, *t, *end;
    int field = 3;

    if (!p || strlen(p + 1) >= sizeof(copy))
        return -1;
    snprintf(copy, sizeof(copy), "%s", p + 1);
    /* the words after the name: state is field 3, utime field 14, stime field 15 */
    for (t = strtok_r(copy, " \n", &save); t; t = strtok_r(NULL, " \n", &save), field++)
    {
        if (field != 14 && field != 15)
            continue;
        long long v = strtoll(t, &end, 10);

        if (end == t || *end || v < 0)
            return -1;
        if (field == 14)
            *utime = v;
        else
        {
            *stime = v;
            return 0;
        }
    }
    return -1;
}

int proc_parse_pss(const char *text, long long *kb)
{
    const char *p = text;

    /* "Pss:" at the start of a line: not Pss_Anon, Pss_File or Pss_Shmem */
    while (p && *p)
    {
        if (!strncmp(p, "Pss:", 4))
        {
            char *end;
            long long v = strtoll(p + 4, &end, 10);

            if (end == p + 4 || v < 0 || strncmp(end, " kB", 3))
                return -1;
            *kb = v;
            return 0;
        }
        p = strchr(p, '\n');
        if (p)
            p++;
    }
    return -1;
}

ssize_t proc_file(pid_t pid, const char *name, char *buf, size_t size)
{
    char path[64];
    size_t held = 0;
    ssize_t n = 0;
    int fd;

    OMXC_PRE(name != NULL && buf != NULL && size > 0);
    snprintf(path, sizeof(path), "/proc/%d/%s", (int)pid, name);
    if ((fd = open(path, O_RDONLY | O_CLOEXEC)) < 0)
        return -1;
    while (held < size && (n = read(fd, buf + held, size - held)) > 0)
        held += (size_t)n;
    close(fd);
    if (n < 0 || held == size)
        return -1;
    buf[held] = '\0';
    OMXC_POST(held < size);
    return (ssize_t)held;
}

int proc_cpu_seconds(pid_t pid, double *seconds)
{
    char text[1024];
    long long u = 0, s = 0;
    long hz = sysconf(_SC_CLK_TCK);

    OMXC_PRE(seconds != NULL);
    if (hz <= 0 || proc_file(pid, "stat", text, sizeof(text)) <= 0 || proc_parse_stat(text, &u, &s) != 0)
        return -1;
    *seconds = (double)(u + s) / (double)hz;
    OMXC_POST(*seconds >= 0);
    return 0;
}

int proc_pss_kb(pid_t pid, long long *kb)
{
    char text[4096];

    OMXC_PRE(kb != NULL);
    if (proc_file(pid, "smaps_rollup", text, sizeof(text)) <= 0 || proc_parse_pss(text, kb) != 0)
        return -1;
    OMXC_POST(*kb >= 0);
    return 0;
}
