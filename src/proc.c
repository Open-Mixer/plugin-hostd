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

#include "confine.h"
#include "proc.h"

#define MANIFEST_MAX (4 * 1024 * 1024)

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

static int free_port(int other)
{
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    int fd = socket(AF_INET, SOCK_STREAM, 0), port = -1;

    if (fd < 0)
        return -1;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0 && getsockname(fd, (struct sockaddr *)&addr, &len) == 0)
        port = ntohs(addr.sin_port);
    close(fd);
    /* the kernel may hand the same ephemeral port out twice in a row */
    return port == other ? free_port(other) : port;
}

int proc_spawn(const conf_t *conf, const char *bin, const char *world_env, const char *world, const worker_env_t *env,
               const char *logfile, pid_t *pid, int *port, int *fb_port)
{
    char port_arg[16], fb_arg[16];
    pid_t child;
    int log;

    (void)conf;
    *port = free_port(-1);
    *fb_port = *port < 0 ? -1 : free_port(*port);
    if (*port < 0 || *fb_port < 0)
        return -1;
    snprintf(port_arg, sizeof(port_arg), "%d", *port);
    snprintf(fb_arg, sizeof(fb_arg), "%d", *fb_port);
    log = open(logfile, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (log < 0)
        return -1;
    child = fork();
    if (child < 0)
    {
        close(log);
        return -1;
    }
    if (child == 0)
    {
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

static int connect_loopback(int port)
{
    struct sockaddr_in addr;
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);

    if (fd < 0)
        return -1;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0)
    {
        close(fd);
        return -1;
    }
    return fd;
}

int proc_connect(const conf_t *conf, pid_t pid, int port, int fb_port, const char *logfile, int *fb_fd)
{
    int64_t start = proc_now_ms();
    int fd = -1, status, exited = 0;

    *fb_fd = -1;

    while (proc_now_ms() - start < conf->ready_timeout_ms)
    {
        if (proc_exited(pid, &status))
        {
            exited = 1;
            break;
        }
        if (fd < 0)
            fd = connect_loopback(port);
        /* the worker takes the command connection first, then the feedback one: both listen before "ready!" */
        if (fd >= 0 && log_has_ready(logfile))
        {
            *fb_fd = connect_loopback(fb_port);
            if (*fb_fd >= 0)
                return fd;
        }
        usleep(2000);
    }
    if (fd >= 0)
        close(fd);
    return exited ? PROC_EXITED : -1;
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

/* a worker that did not answer in its limit (rpc_timeout_ms, add_timeout_ms for an add) is said before it is sent SIGTERM (and SIGKILL if it stays): the command, how long it waited, how much
 * of the command it had not read, where each of its threads was, and the daemon's own threads, so a slow machine and a
 * worker stuck behind something each say which */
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

int proc_rpc(const conf_t *conf, pid_t pid, int fd, const char *msg, char **reply)
{
    return proc_rpc_within(pid, fd, msg, conf->rpc_timeout_ms, reply);
}

int proc_rpc_within(pid_t pid, int fd, const char *msg, int timeout_ms, char **reply)
{
    size_t len = strlen(msg) + 1, used = 0, cap = 256;
    char *buffer;
    int64_t start;

    if (proc_dead(pid))
        return RPC_WAS_DEAD;
    if (send(fd, msg, len, MSG_NOSIGNAL) != (ssize_t)len)
        return RPC_DIED;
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
        n = recv(fd, buffer + used, cap - used, 0);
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
    *reply = buffer;
    return RPC_OK;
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

/* the text of the file `name` of `bundle`, malloc'd, when it is a regular file of at most MANIFEST_MAX bytes; NULL
 * otherwise. Counted as a manifest read */
static char *bundle_text(const char *bundle, const char *name)
{
    char path[PATH_MAX];
    FILE *file;
    long size;
    char *text;
    size_t got;

    if ((size_t)snprintf(path, sizeof(path), "%s/%s", bundle, name) >= sizeof(path))
        return NULL;
    proc_manifest_reads++;
    if (!(file = fopen(path, "rb")))
        return NULL;
    if (fseek(file, 0, SEEK_END) != 0 || (size = ftell(file)) <= 0 || size > MANIFEST_MAX || fseek(file, 0, SEEK_SET) != 0 ||
        !(text = malloc((size_t)size + 1)))
    {
        fclose(file);
        return NULL;
    }
    got = fread(text, 1, (size_t)size, file);
    fclose(file);
    text[got] = '\0';
    return text;
}

/* whether a Turtle file the manifest `text` links by a relative IRI (<name.ttl>, inside the bundle: no scheme, no "..")
 * holds a plugin binary */
static int linked_binary(const char *bundle, const char *text)
{
    const char *open, *close;

    for (open = strchr(text, '<'); open && (close = strchr(open, '>')) != NULL; open = strchr(close, '<'))
    {
        char name[PATH_MAX], *linked;
        size_t len = (size_t)(close - open - 1);
        int holds;

        if (len < 5 || len >= sizeof(name) || strncmp(close - 4, ".ttl", 4) || memchr(open + 1, ':', len))
            continue;
        snprintf(name, sizeof(name), "%.*s", (int)len, open + 1);
        if (strstr(name, "..") || !strcmp(name, "manifest.ttl") || !(linked = bundle_text(bundle, name)))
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

static int manifest_names(const char *bundle, const char *uri)
{
    char path[PATH_MAX], *text, needle[2048];
    FILE *file;
    long size;
    size_t got;
    int found;

    snprintf(path, sizeof(path), "%s/manifest.ttl", bundle);
    proc_manifest_reads++;
    file = fopen(path, "rb");
    if (!file)
        return 0;
    fseek(file, 0, SEEK_END);
    size = ftell(file);
    if (size <= 0 || size > MANIFEST_MAX)
    {
        fclose(file);
        return 0;
    }
    rewind(file);
    text = malloc(size + 1);
    if (!text)
    {
        fclose(file);
        return 0;
    }
    got = fread(text, 1, size, file);
    fclose(file);
    text[got] = '\0';
    snprintf(needle, sizeof(needle), "<%s>", uri);
    found = MANIFEST_NOT;
    if (strstr(text, needle) != NULL || manifest_prefixed(text, uri))
        found = holds_plugin_binary(text) || (declares_plugin(text) && linked_binary(bundle, text)) ? MANIFEST_REALISES
                                                                                          : MANIFEST_NAMES;
    free(text);
    return found;
}

static int path_dir_times(const char *lv2_path, struct timespec **out);

/* the rule proc_find_lv2_bundle applies is plugin-db's one declared bundle rule, newest-version: a second rule declared
 * there is a choice this lookup does not make yet */
_Static_assert(OMX_PLUGIN_DB_BUNDLE_RULES_COUNT == 1u, "plugin-db declares one bundle rule, newest-version");

/* the bundles found holding a plugin's binary, by search path and uri: a repeat lookup reads that one manifest again
 * instead of walking the path. Only an answer that holds the binary is kept, only while its manifest still holds it, and
 * only while no directory of the path has changed since (no bundle added or removed: a newer version installed beside
 * it is found as a walk finds it). The daemon's lookups run on its one control thread. */
#define BUNDLE_MEMO_MAX 4096
static struct bundle_memo
{
    char *path, *uri, *bundle;
    struct timespec *dirs;      // each directory of the path when the bundle was found, as path_dir_times gives them
    int ndirs;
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

/* remembers a bundle that holds the plugin's binary, with the path's directory times `dirs` it takes over; with no
 * memory for it, or no times, nothing is remembered and the next lookup walks the path */
static void bundle_memo_keep(const char *lv2_path, const char *uri, const char *bundle, struct timespec *dirs, int ndirs)
{
    struct bundle_memo *m = bundle_memo_find(lv2_path, uri);
    char *copy = ndirs < 0 ? NULL : strdup(bundle);

    if (!copy)
    {
        free(dirs);
        return;
    }
    if (m)
    {
        free(m->bundle);
        free(m->dirs);
        m->bundle = copy;
        m->dirs = dirs;
        m->ndirs = ndirs;
        return;
    }
    if (g_bundle_memos == BUNDLE_MEMO_MAX)
    {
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
        free(copy);
        free(dirs);
        return;
    }
    m->bundle = copy;
    m->dirs = dirs;
    m->ndirs = ndirs;
    g_bundle_memos++;
}

/* whether the path's directories have the times the memo was kept with */
static int bundle_memo_current(const struct bundle_memo *m, const struct timespec *now, int ndirs)
{
    int k;

    if (!m->dirs || ndirs < 0 || ndirs != m->ndirs)
        return 0;
    for (k = 0; k < ndirs; k++)
        if (now[k].tv_sec != m->dirs[k].tv_sec || now[k].tv_nsec != m->dirs[k].tv_nsec)
            return 0;
    return 1;
}

/* the bundles of one directory, in byte order of their names: the order the rule takes them in, not readdir's */
static int bundle_name(const struct dirent *entry)
{
    size_t n = strlen(entry->d_name);

    return n >= 5 && strcmp(entry->d_name + n - 4, ".lv2") == 0;
}

static int byte_order(const struct dirent **a, const struct dirent **b)
{
    return strcmp((*a)->d_name, (*b)->d_name);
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

static void preset_memo_keep(const char *lv2_path, const char *uri, char **bundles, int n, const struct timespec *dirs,
                             int ndirs);

char *proc_find_lv2_bundle(const char *lv2_path, const char *uri, proc_lv2_version_fn version)
{
    struct bundle_memo *m = bundle_memo_find(lv2_path, uri);
    struct candidate real = { NULL, 0, 0, 0 }, named = { NULL, 0, 0, 0 };
    struct timespec *now = NULL;
    int ndirs = path_dir_times(lv2_path, &now), ndata = 0, data_whole = 1;
    char *copy, *dir, *save = NULL, **data = NULL;

    if (m && bundle_memo_current(m, now, ndirs) && manifest_names(m->bundle, uri) == MANIFEST_REALISES)
    {
        free(now);
        return strdup(m->bundle);
    }
    copy = strdup(lv2_path);
    if (!copy)
    {
        free(now);
        return NULL;
    }
    /* plugin-db's one rule (OMX_PLUGIN_DB_BUNDLE_RULES_NEWEST_VERSION): of the candidates, the realising bundles or, when
     * none realises the plugin, the ones that name it, the highest lv2:minorVersion then lv2:microVersion; of equal
     * versions the first in the path, its directories in order and the bundles of one directory in byte order */
    for (dir = strtok_r(copy, ":", &save); dir; dir = strtok_r(NULL, ":", &save))
    {
        struct dirent **list;
        int n = scandir(dir, &list, bundle_name, byte_order), k;

        for (k = 0; k < n; k++)
        {
            char bundle[PATH_MAX];

            snprintf(bundle, sizeof(bundle), "%s/%s", dir, list[k]->d_name);
            free(list[k]);
            switch (manifest_names(bundle, uri))
            {
            case MANIFEST_REALISES:
                candidate_offer(&real, bundle, uri, version);
                break;
            case MANIFEST_NAMES:
            {
                char **grown = data_whole ? realloc(data, (ndata + 1) * sizeof(char *)) : NULL;

                /* a manifest may leave the binary to a file it links: those that name the plugin, when none holds one */
                candidate_offer(&named, bundle, uri, version);
                /* and every one of them is a data bundle of the plugin, which its worker's world links (#422) */
                if (grown)
                    data = grown;
                if (grown && (data[ndata] = strdup(bundle)) != NULL)
                    ndata++;
                else
                    data_whole = 0;
                break;
            }
            }
        }
        if (n >= 0)
            free(list);
    }
    free(copy);
    /* the walk read every manifest the walk for the data bundles reads, and classed each as it does: what it found of
     * them is kept as that walk keeps it, so a new plugin's add walks the path once, not twice (#422). A list short of
     * one for want of memory is kept by no one */
    if (data_whole)
        preset_memo_keep(lv2_path, uri, data, ndata, now, ndirs);
    else
    {
        while (ndata > 0)
            free(data[--ndata]);
        free(data);
    }
    if (real.bundle)
    {
        free(named.bundle);
        bundle_memo_keep(lv2_path, uri, real.bundle, now, ndirs);
        return real.bundle;
    }
    free(now);
    return named.bundle;
}

/* the data bundles of a plugin by search path and uri, as the last walk found them, with the time each directory of the
 * path was last changed then: a bundle added to or removed from a directory changes it, so while none has changed the
 * walk would find the same bundles, and no manifest is read. A memo that cannot be kept is no memo: the next call walks. */
#define PRESET_MEMO_MAX 1024
static struct preset_memo
{
    char *path, *uri;
    char **bundles;
    int n;
    struct timespec *dirs;      // each directory of the path, in order: its st_mtim, or tv_sec -1 when it is not there
    int ndirs;
} g_preset_memo[PRESET_MEMO_MAX];
static int g_preset_memos;

/* the change times of the directories of lv2_path into *out (malloc'd), their count, or -1 short of memory */
static int path_dir_times(const char *lv2_path, struct timespec **out)
{
    char *copy = strdup(lv2_path), *dir, *save = NULL;
    struct timespec *t = NULL, *grown;
    int n = 0;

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
            t[n] = st.st_mtim;
        else
            t[n].tv_sec = -1, t[n].tv_nsec = 0;
        n++;
    }
    free(copy);
    *out = t;
    return n;
}

static void preset_memo_clear(struct preset_memo *m)
{
    int k;

    for (k = 0; k < m->n; k++)
        free(m->bundles[k]);
    free(m->bundles);
    free(m->dirs);
    m->bundles = NULL;
    m->dirs = NULL;
    m->n = m->ndirs = 0;
}

struct preset_walk
{
    char **bundles;
    int n, short_of_memory;
};

static int preset_walk_keep(void *ctx, const char *bundle)
{
    struct preset_walk *w = ctx;
    char **grown = realloc(w->bundles, (w->n + 1) * sizeof(char *));

    if (!grown || !(grown[w->n] = strdup(bundle)))
    {
        if (grown)
            w->bundles = grown;
        w->short_of_memory = 1;
        return 1;
    }
    w->bundles = grown;
    w->n++;
    return 0;
}

/* every bundle of LV2_PATH whose manifest names the plugin and holds no binary, by a walk of the path */
static int preset_bundles_walk(const char *lv2_path, const char *uri, int (*fn)(void *ctx, const char *bundle), void *ctx)
{
    char *copy = strdup(lv2_path), *dir, *save = NULL;
    int found = 0, stop = 0;

    if (!copy)
        return -1;
    for (dir = strtok_r(copy, ":", &save); dir && !stop; dir = strtok_r(NULL, ":", &save))
    {
        DIR *d = opendir(dir);
        struct dirent *entry;

        if (!d)
            continue;
        while (!stop && (entry = readdir(d)))
        {
            size_t n = strlen(entry->d_name);
            char bundle[PATH_MAX];

            if (n < 5 || strcmp(entry->d_name + n - 4, ".lv2") != 0)
                continue;
            snprintf(bundle, sizeof(bundle), "%s/%s", dir, entry->d_name);
            /* a manifest that names the plugin and holds no binary: presets, a MOD GUI, data for it; never code */
            if (manifest_names(bundle, uri) == MANIFEST_NAMES)
            {
                found++;
                stop = fn(ctx, bundle) != 0;
            }
        }
        closedir(d);
    }
    free(copy);
    return stop ? -1 : found;
}

int proc_lv2_preset_bundles(const char *lv2_path, const char *uri, int (*fn)(void *ctx, const char *bundle), void *ctx)
{
    struct preset_memo *m = NULL;
    struct preset_walk w = { NULL, 0, 0 };
    struct timespec *now = NULL;
    int ndirs = path_dir_times(lv2_path, &now), k, same;

    for (k = 0; k < g_preset_memos && !m; k++)
        if (!strcmp(g_preset_memo[k].uri, uri) && !strcmp(g_preset_memo[k].path, lv2_path))
            m = &g_preset_memo[k];
    same = m && m->dirs && ndirs == m->ndirs;
    for (k = 0; same && k < ndirs; k++)
        same = now[k].tv_sec == m->dirs[k].tv_sec && now[k].tv_nsec == m->dirs[k].tv_nsec;
    if (same)
    {
        free(now);
        for (k = 0; k < m->n; k++)
            if (fn(ctx, m->bundles[k]) != 0)
                return -1;
        return m->n;
    }
    if (preset_bundles_walk(lv2_path, uri, preset_walk_keep, &w) < 0 || w.short_of_memory)
    {
        for (k = 0; k < w.n; k++)
            free(w.bundles[k]);
        free(w.bundles);
        free(now);
        /* no memory for the list: the walk again, handing each bundle on as it is found */
        return preset_bundles_walk(lv2_path, uri, fn, ctx);
    }
    for (k = 0; k < w.n && fn(ctx, w.bundles[k]) == 0; k++)
        ;
    same = k < w.n ? -1 : w.n;
    /* kept with the times the walk began with: a bundle added during it changes them, and the next call walks */
    preset_memo_keep(lv2_path, uri, w.bundles, w.n, now, ndirs);
    free(now);
    return same;
}

/* keeps the data bundles a walk found for the plugin (bundles, n: taken over, freed when they cannot be kept) with the
 * path's directory times the walk began with (dirs, ndirs: copied), as proc_lv2_preset_bundles answers them back */
static void preset_memo_keep(const char *lv2_path, const char *uri, char **bundles, int n, const struct timespec *dirs,
                             int ndirs)
{
    struct preset_memo *m = NULL;
    struct timespec *copy = ndirs > 0 ? malloc((size_t)ndirs * sizeof(*copy)) : NULL;
    int k;

    for (k = 0; k < g_preset_memos && !m; k++)
        if (!strcmp(g_preset_memo[k].uri, uri) && !strcmp(g_preset_memo[k].path, lv2_path))
            m = &g_preset_memo[k];
    if (!m && g_preset_memos < PRESET_MEMO_MAX && ndirs > 0 && copy)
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
    if (!m || !copy)
    {
        /* no times to hold it by: a memo that is kept is one that would answer a walk's question, or none at all */
        if (m)
            preset_memo_clear(m);
        for (k = 0; k < n; k++)
            free(bundles[k]);
        free(bundles);
        free(copy);
        return;
    }
    memcpy(copy, dirs, (size_t)ndirs * sizeof(*copy));
    preset_memo_clear(m);
    m->bundles = bundles;
    m->n = n;
    m->dirs = copy;
    m->ndirs = ndirs;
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

static int read_proc(pid_t pid, const char *name, char *buf, size_t size)
{
    char path[64];
    int fd, n;

    snprintf(path, sizeof(path), "/proc/%d/%s", (int)pid, name);
    if ((fd = open(path, O_RDONLY | O_CLOEXEC)) < 0)
        return -1;
    n = read(fd, buf, size - 1);
    close(fd);
    if (n <= 0)
        return -1;
    buf[n] = '\0';
    return 0;
}

int proc_cpu_seconds(pid_t pid, double *seconds)
{
    char text[1024];
    long long u = 0, s = 0;
    long hz = sysconf(_SC_CLK_TCK);

    if (hz <= 0 || read_proc(pid, "stat", text, sizeof(text)) != 0 || proc_parse_stat(text, &u, &s) != 0)
        return -1;
    *seconds = (double)(u + s) / (double)hz;
    return 0;
}

int proc_pss_kb(pid_t pid, long long *kb)
{
    char text[4096];

    return read_proc(pid, "smaps_rollup", text, sizeof(text)) == 0 ? proc_parse_pss(text, kb) : -1;
}
