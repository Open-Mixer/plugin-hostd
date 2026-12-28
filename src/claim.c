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

/* the claim of a sound server: one daemon for each (claim.h) */

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include <omx-contract/check.h>

#include "claim.h"

#ifndef JACK_SONAME
#define JACK_SONAME "libjack.so.0"      /* as src/observe.c loads it: the library the workers use */
#endif

#define CLAIM_DIR "/dev/shm"
#define JACK_SERVER_ENV "JACK_DEFAULT_SERVER"           /* JACK2, common/JackTools.cpp: DefaultServerName */
#define JACK_SERVER_DEFAULT "default"
#define JACK_SHARED_ENV "JACK_PROMISCUOUS_SERVER"       /* one server for every user (JackTools.cpp, shm.c) */
#ifndef PIPEWIRE_SYSTEM_DIR
#define PIPEWIRE_SYSTEM_DIR "/run/pipewire"             /* libpipewire's DEFAULT_SYSTEM_RUNTIME_DIR */
#endif
#define PIPEWIRE_REMOTE_DEFAULT "pipewire-0"
#define HOLDER_LOOKS 20                                 /* a holder writes its port right after it claims */
#define HOLDER_LOOK_NS 10000000L
#define LEAVING_LOOKS 1000                              /* 10 s: each worker of a daemon that ends has 2 s to leave */

static int g_claim = -1;                                /* the file of this process's claim, open until it ends */

/** Whether the client library of this process is PipeWire's, as its version says. PRE: none. POST: 1 or 0 (0 with no
 * library: then the server is named as JACK names it); the library stays loaded, no client is opened. */
static int client_library_is_pipewire(void)
{
    const char *(*version)(void) = NULL;
    void *lib = dlopen(JACK_SONAME, RTLD_NOW | RTLD_LOCAL);
    void *f = lib ? dlsym(lib, "jack_get_version_string") : NULL;
    const char *said;
    int is;

    memcpy(&version, &f, sizeof(version));
    said = version ? version() : NULL;
    is = said && strstr(said, "PipeWire") != NULL;
    OMXC_POST(!is || lib != NULL);
    return is;
}

/** Whether a server listens on this socket. PRE: path is not NULL; one that begins with @ is an abstract one.
 * POST: 1 or 0; the connection made to ask is closed again. */
static int socket_answers(const char *path)
{
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    size_t n;
    int fd, ok;

    OMXC_PRE(path != NULL);
    n = strlen(path);
    if (n >= sizeof(a.sun_path) || (fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0)) < 0)
        return 0;
    memcpy(a.sun_path, path, n);
    if (*path == '@')
        a.sun_path[0] = '\0';
    ok = connect(fd, (struct sockaddr *)&a, (socklen_t)(offsetof(struct sockaddr_un, sun_path) + n + (*path != '@'))) == 0 ||
         errno == EAGAIN;       /* one whose queue is full is there */
    close(fd);
    OMXC_POST(ok == 0 || ok == 1);
    return ok;
}

/** One place a client would look for the socket `name`: its full path into out. PRE: name is not empty; dir is NULL when
 * there is none. POST: 1 with the path, 0 when there is no such place or it does not fit. */
static int socket_at(const char *dir, const char *name, char *out, size_t size)
{
    const int whole = *name == '/' || *name == '@';
    int n;

    OMXC_PRE(name != NULL && *name != '\0' && out != NULL && size > 0);
    if (!whole && !dir)
        return 0;
    n = whole ? snprintf(out, size, "%s", name) : snprintf(out, size, "%s/%s", dir, name);
    OMXC_POST(n > 0);
    return (size_t)n < size;
}

/** The next name of a PIPEWIRE_REMOTE: the whole of it, or the next string of a list ([ "a", "b" ]). PRE: at points into
 * the value. POST: 1 with the name and *at behind it, or 0 at the end. */
static int remote_next(const char **at, int list, char *out, size_t size)
{
    const char *skip = list ? " \t\n,[]\"" : "";
    size_t n;

    OMXC_PRE(at != NULL && *at != NULL && out != NULL && size > 1);
    *at += strspn(*at, skip);
    n = list ? strcspn(*at, skip) : strlen(*at);
    if (n == 0 || n >= size)
        return 0;
    memcpy(out, *at, n);
    out[n] = '\0';
    *at += n;
    OMXC_POST(out[0] != '\0');
    return 1;
}

/** The socket a PipeWire client of this process connects to, in the order libpipewire tries them (module-protocol-native,
 * local-socket.c). PRE: out is not NULL, size is PATH_MAX or more. POST: the first that answers, else the first of all;
 * never empty. */
static void pipewire_socket(char *out, size_t size)
{
    const char *remote = getenv("PIPEWIRE_REMOTE"), *dir[2] = { getenv("PIPEWIRE_RUNTIME_DIR"), PIPEWIRE_SYSTEM_DIR };
    char name[PATH_MAX], path[PATH_MAX];
    int list, k, found = 0;

    OMXC_PRE(out != NULL && size >= PATH_MAX);
    if (!dir[0])
        dir[0] = getenv("XDG_RUNTIME_DIR");
    if (!dir[0])
        dir[0] = getenv("USERPROFILE");
    if (!remote || !*remote)
        remote = PIPEWIRE_REMOTE_DEFAULT;
    list = remote[strspn(remote, " \t\n")] == '[';
    out[0] = '\0';
    while (!found && remote_next(&remote, list, name, sizeof(name)))
        for (k = 0; k < 2 && !found; k++)
        {
            if (!socket_at(dir[k], name, path, sizeof(path)))
                continue;
            found = socket_answers(path);
            if (found || !out[0])
                snprintf(out, size, "%s", path);
        }
    if (!out[0])
        snprintf(out, size, "%s/%s", PIPEWIRE_SYSTEM_DIR, PIPEWIRE_REMOTE_DEFAULT);
    OMXC_POST(out[0] != '\0');
}

/** The one spelling of a path: links and dots of it resolved, or of its directory alone when the file is not there.
 * PRE: path is not NULL, size is PATH_MAX or more. POST: path is what it was when nothing of it could be resolved. */
static void one_spelling(char *path, size_t size)
{
    char real[PATH_MAX], *slash;

    OMXC_PRE(path != NULL && size >= PATH_MAX);
    if (*path == '/' && realpath(path, real))
        snprintf(path, size, "%s", real);
    else if (*path == '/' && (slash = strrchr(path, '/')) != path)
    {
        char name[NAME_MAX + 1];

        snprintf(name, sizeof(name), "%s", slash + 1);
        *slash = '\0';
        if (realpath(path, real) && strlen(real) + strlen(name) + 2 <= size)
            snprintf(path, size, "%s/%s", real, name);
        else
            *slash = '/';
    }
    OMXC_POST(*path != '\0');
}

int claim_server(char *out, size_t size, int *shared)
{
    const char *name = getenv(JACK_SERVER_ENV);
    char path[PATH_MAX];
    int n;

    OMXC_PRE(out != NULL && size > 0 && shared != NULL);
    if (client_library_is_pipewire())
    {
        pipewire_socket(path, sizeof(path));
        one_spelling(path, sizeof(path));
        *shared = 1;
        n = snprintf(out, size, "pipewire:%s", path);
    }
    else
    {
        *shared = getenv(JACK_SHARED_ENV) != NULL;
        n = snprintf(out, size, "jack:%s", name ? name : JACK_SERVER_DEFAULT);
    }
    OMXC_POST(n > 0 && (*shared == 0 || *shared == 1));
    return (size_t)n < size ? 0 : -1;
}

/** The file of a server's claim. PRE: server is a name of claim_server. POST: 0 with a path of CLAIM_DIR whose last part
 * holds no slash and is another one for another server; -1 when it is too long, errno set. */
static int claim_path(const char *server, int shared, char *out, size_t size)
{
    size_t used;
    int n;

    OMXC_PRE(server != NULL && *server != '\0' && out != NULL && size > 0);
    n = shared ? snprintf(out, size, CLAIM_DIR "/plugin-hostd.") :
                 snprintf(out, size, CLAIM_DIR "/plugin-hostd.%lu.", (unsigned long)getuid());
    used = (size_t)n;
    for (; *server && used + 4 < size; server++)
        used += (size_t)(*server == '/' || *server == '%' ? sprintf(out + used, "%%%02X", (unsigned char)*server) :
                                                            sprintf(out + used, "%c", *server));
    if (*server || used - strlen(CLAIM_DIR "/") > NAME_MAX)
    {
        errno = ENAMETOOLONG;
        return -1;
    }
    OMXC_POST(strchr(out + strlen(CLAIM_DIR "/"), '/') == NULL);
    return 0;
}

/** Opens a claim's file, made when it is not there. PRE: path is a path of claim_path. POST: a descriptor no program this
 * process starts keeps, or -1 with errno; one that daemons of other users claim too can be written by them. */
static int claim_open(const char *path, int shared)
{
    int fd;

    OMXC_PRE(path != NULL);
    /* without O_CREAT first: the kernel refuses to "create" another user's file of a sticky directory */
    fd = open(path, O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0 && errno == ENOENT)
    {
        fd = open(path, O_RDWR | O_CLOEXEC | O_NOFOLLOW | O_CREAT, 0600);
        if (fd >= 0 && shared)
            (void)fchmod(fd, 0666);
    }
    OMXC_POST(fd < 0 || (fcntl(fd, F_GETFD) & FD_CLOEXEC));
    return fd;
}

/** Who holds the claim of this file. PRE: fd is open and another process held its lock a moment ago. POST: what the lock
 * and the file say, 0 and -1 for what they do not. */
static claim_holder_t claim_holder(int fd)
{
    const struct timespec look = { 0, HOLDER_LOOK_NS };
    struct flock lock = { .l_type = F_WRLCK, .l_whence = SEEK_SET };
    claim_holder_t h = { 0, -1 };
    char text[64];
    int k, pid, port;

    OMXC_PRE(fd >= 0);
    if (fcntl(fd, F_GETLK, &lock) == 0 && lock.l_type != F_UNLCK && lock.l_pid > 0)
        h.pid = lock.l_pid;
    for (k = 0; k < HOLDER_LOOKS && h.port < 0; k++)
    {
        ssize_t n = pread(fd, text, sizeof(text) - 1, 0);

        text[n > 0 ? n : 0] = '\0';
        /* the line of an earlier holder is not this one's */
        if (sscanf(text, "%d %d\n", &pid, &port) == 2 && (h.pid == 0 || pid == h.pid))
            h.port = port;
        else
            nanosleep(&look, NULL);
    }
    OMXC_POST(h.pid >= 0);
    return h;
}

/** Whether the holder of this file said that it is ending. PRE: fd is open. POST: 1 only when the process that has the
 * lock is the one that said so. */
static int claim_is_left(int fd)
{
    struct flock lock = { .l_type = F_WRLCK, .l_whence = SEEK_SET };
    char text[64];
    ssize_t n;
    int pid = 0, end = 0;

    OMXC_PRE(fd >= 0);
    n = pread(fd, text, sizeof(text) - 1, 0);
    text[n > 0 ? n : 0] = '\0';
    if (sscanf(text, "%d leaving%n", &pid, &end) != 1 || end == 0)
        return 0;
    if (fcntl(fd, F_GETLK, &lock) != 0)
        return 0;
    OMXC_POST(end > 0);
    /* 0: a holder of another container; no lock: it has just ended */
    return lock.l_type == F_UNLCK || lock.l_pid <= 0 || lock.l_pid == pid;
}

/** Takes the lock of a claim's file; one whose holder is ending is waited for. PRE: fd is open. POST: 0 with the lock
 * taken, else -1 with errno, at once when the holder is not ending. */
static int claim_lock(int fd)
{
    const struct timespec look = { 0, HOLDER_LOOK_NS };
    /* a record lock and not flock: flock's goes with the open file, which a child has until its exec */
    struct flock lock = { .l_type = F_WRLCK, .l_whence = SEEK_SET };
    int k, rc, why;

    OMXC_PRE(fd >= 0);
    for (k = 0; (rc = fcntl(fd, F_SETLK, &lock)) != 0; k++)
    {
        why = errno;
        if ((why != EACCES && why != EAGAIN) || k == LEAVING_LOOKS || !claim_is_left(fd))
        {
            errno = why;
            break;
        }
        nanosleep(&look, NULL);
    }
    OMXC_POST(rc == 0 || rc == -1);
    return rc;
}

int claim_take(const char *server, int shared, int port, claim_holder_t *holder)
{
    char path[PATH_MAX], text[64];
    int fd, n, why;

    OMXC_PRE(server != NULL && *server != '\0' && holder != NULL);
    if (claim_path(server, shared, path, sizeof(path)) != 0 || (fd = claim_open(path, shared)) < 0)
        return CLAIM_FAILED;
    if (claim_lock(fd) != 0)
    {
        why = errno;
        if (why == EACCES || why == EAGAIN)
            *holder = claim_holder(fd);
        close(fd);
        errno = why;
        return why == EACCES || why == EAGAIN ? CLAIM_HELD : CLAIM_FAILED;
    }
    /* the descriptor stays open: closing any descriptor of the file would drop the lock */
    n = snprintf(text, sizeof(text), "%d %d\n", (int)getpid(), port);
    if (ftruncate(fd, 0) != 0 || pwrite(fd, text, (size_t)n, 0) != n)
    {
        why = errno;
        close(fd);
        errno = why;
        return CLAIM_FAILED;
    }
    g_claim = fd;
    OMXC_POST(fcntl(fd, F_GETFD) >= 0);
    return CLAIM_TAKEN;
}

void claim_leave(void)
{
    char text[64];
    int n = snprintf(text, sizeof(text), "%d leaving\n", (int)getpid());

    OMXC_PRE(g_claim >= 0);
    /* over the line that is there and never an empty file: a line that could not be written is a start refused, as before */
    if (pwrite(g_claim, text, (size_t)n, 0) == n)
        (void)!ftruncate(g_claim, n);
    OMXC_POST(fcntl(g_claim, F_GETFD) >= 0);
}

int claim_start(int port)
{
    char server[PATH_MAX + 16];
    claim_holder_t holder = { 0, -1 };
    int shared = 0, took;

    OMXC_PRE(port >= 0);
    errno = ENAMETOOLONG;
    took = claim_server(server, sizeof(server), &shared) == 0 ? claim_take(server, shared, port, &holder) : CLAIM_FAILED;
    if (took == CLAIM_HELD)
        fprintf(stderr, "plugin-hostd: the sound server %s has its plugin-hostd already: process %d, command port %d. One "
                "daemon serves every program on a server: connect to that one\n", server, (int)holder.pid, holder.port);
    else if (took == CLAIM_FAILED)
        fprintf(stderr, "plugin-hostd: the sound server %s could not be claimed in " CLAIM_DIR ": %s\n", server, strerror(errno));
    OMXC_POST(took == CLAIM_TAKEN || took == CLAIM_HELD || took == CLAIM_FAILED);
    return took == CLAIM_TAKEN ? EXIT_SUCCESS : took == CLAIM_HELD ? CLAIM_EXIT_HELD : EXIT_FAILURE;
}
