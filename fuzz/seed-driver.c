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
/* make test-fuzz-seeds: EVERY HARNESS LINKS AND EXITS 0 ON EVERY SEED, IN THE ORDINARY BUILD. The main() a harness
 * gets in place of libFuzzer: each file named on the command line is read whole and handed to LLVMFuzzerTestOneInput
 * once, in order, after the harness's LLVMFuzzerInitialize when it has one. A check that fires aborts the process,
 * as it does under libFuzzer; the SIGABRT handler names the seed that was running first, so the red line of make test
 * says which one. Built with the tree's own compiler and
 * no sanitizer, this is what make test runs. Linking is half of what it proves: a function
 * src/verbs.c calls that fuzz/recorder.c does not answer is a link error here, in the pull request that adds the call,
 * where it was only ever one at the tag's fuzz workflow and at OSS Verify's build (theorem-labs/oss-verify#183).
 *
 * Usage: <harness> <seed>... ; exits 0 when every seed ran, 2 when a file could not be read. */
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);
/* a harness may set itself up once, as libFuzzer lets it (fuzz_protocol registers its command table there) */
__attribute__((weak)) int LLVMFuzzerInitialize(int *argc, char ***argv);

static const char *g_seed = "(none)";

/* async-signal-safe: the seed's path, then the default action. PRE: sig is SIGABRT. POST: does not return. */
static void on_abort(int sig)
{
    static const char head[] = "seed-driver: a check fired on ";
    ssize_t n;

    n = write(2, head, sizeof(head) - 1);
    n = write(2, g_seed, strlen(g_seed));
    n = write(2, "\n", 1);
    (void)n;
    signal(sig, SIG_DFL);
    raise(sig);
}

/* PRE: argv[1..] are seed files. POST: 0 when every seed ran, 2 when one could not be read; an aborting check ends the
 * process with SIGABRT. */
int main(int argc, char **argv)
{
    int i;

    signal(SIGABRT, on_abort);
    if (LLVMFuzzerInitialize)
        LLVMFuzzerInitialize(&argc, &argv);
    for (i = 1; i < argc; i++)
    {
        FILE *f = fopen(argv[i], "rb");
        uint8_t *buf;
        long len;

        if (!f || fseek(f, 0, SEEK_END) < 0 || (len = ftell(f)) < 0 || fseek(f, 0, SEEK_SET) < 0)
        {
            fprintf(stderr, "seed-driver: cannot read %s\n", argv[i]);
            return 2;
        }
        buf = malloc((size_t)len + 1);
        if (!buf || (len > 0 && fread(buf, 1, (size_t)len, f) != (size_t)len))
        {
            fprintf(stderr, "seed-driver: cannot read %s\n", argv[i]);
            return 2;
        }
        fclose(f);
        g_seed = argv[i];
        LLVMFuzzerTestOneInput(buf, (size_t)len);
        free(buf);
    }
    printf("seed-driver: %d seeds, every one exited 0\n", argc - 1);
    return 0;
}
