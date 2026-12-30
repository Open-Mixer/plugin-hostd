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

/* LD_PRELOAD into the daemon: when libjack has waited for one of its threads to end, as jack_client_close does for the
 * thread that reads the server's news before it asks the server to close the client, it goes on JOIN_DELAY_MS later, as
 * on a machine under load. JOIN_MARK (a file) gets one line as each delay begins. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int pthread_join(pthread_t thread, void **ret)
{
    int (*real)(pthread_t, void **) = NULL;
    void *f = dlsym(RTLD_NEXT, "pthread_join");
    const char *ms = getenv("JOIN_DELAY_MS"), *mark = getenv("JOIN_MARK");
    Dl_info caller;
    int rc, fd;

    memcpy(&real, &f, sizeof(real));
    rc = real(thread, ret);
    if (!ms || !mark || !dladdr(__builtin_return_address(0), &caller) || !strstr(caller.dli_fname, "libjack"))
        return rc;
    if ((fd = open(mark, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644)) >= 0)
    {
        if (write(fd, "joined\n", 7) < 0)
            (void)0;
        close(fd);
    }
    usleep((useconds_t)atoi(ms) * 1000);
    return rc;
}
