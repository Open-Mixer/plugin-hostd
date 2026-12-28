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

/* The smallest child the probe runner's tests can run a plugin with: it takes clap-qualify's arguments, loads the
 * .clap, creates and activates the plugin, writes a step record on file descriptor 3 after each step, runs one block
 * through process() and prints one JSON line of facts. A plugin that crashes, hangs or leaves a process behind in
 * process() (tests/stress_plugin.c, STRESS_FAULT) leaves the records written before.
 *
 * The line carries a latency and a cost for every rate of --rates, of the shapes clap-qualify prints, with figures
 * made from the rate (a median of rate / 1000 ns per sample), so a figure the runner put at another rate's point is
 * seen. PROBE_CHILD_INSTRUMENT makes the plugin an instrument: its latency is taken from a note, its cost holds the
 * notes --hold or --probe-notes give (no count: the rate is not timed) and it has a note sweep, counted under the
 * interposer when PROBE_CHILD_NOTE_ALLOCATIONS gives the allocations it saw. PROBE_CHILD_SILENT_RATE is a rate where
 * the note was not heard, PROBE_CHILD_UNMEASURED_RATE one the cost arm did not time.
 *
 * As clap-qualify does, it says it ran under the interposer only when the interposer is in the process: the symbol of
 * tests/rt_interpose_stub.c, which the runner preloads as the rt_interpose.so beside this program. Then its
 * rtSafety carries counts, PROBE_CHILD_ALLOCATIONS allocations (0 when unset); without it rtSafety says interposer false
 * and has none. Its note sweep says the same of the interposer but prints PROBE_CHILD_NOTE_ALLOCATIONS either way, so a
 * runner that copies counts the interposer did not take is seen. PROBE_CHILD_NO_RECORDS writes no step records, as
 * clap-qualify writes none, so the runner makes its steps from the line. PROBE_CHILD_MEMORY puts a footprint at every
 * rate, its figures made from the rate as the cost's are, and PROBE_CHILD_NO_MEMORY_RATE a reason in place of it at that
 * rate. PROBE_CHILD_HOG_MB touches that many MiB before the plugin runs, so the kernel holds them against the limit.
 * PROBE_CHILD_STATE_RESTORE is the line's stateRestore object, as clap-qualify's state check prints it (none when unset).
 * PROBE_CHILD_CONFINEMENT names a file to write the confinement the process runs under: its NoNewPrivs and Seccomp lines
 * of /proc/self/status and every descriptor it holds, with what each names. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dirent.h>
#include <dlfcn.h>
#include <sched.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <clap/clap.h>

/* the confinement this process runs under, as the runner left it: "<NoNewPrivs line>\n<Seccomp line>\n" then one
 * "fd <n> <what it names>" line a descriptor, read before the report is opened so it is not among them */
static void report_confinement(const char *file)
{
    FILE *f, *st = fopen("/proc/self/status", "r");
    DIR *d;
    struct dirent *e;
    char line[256], text[8192];
    size_t used = 0;

    text[0] = '\0';
    while (st && fgets(line, sizeof(line), st))
        if ((!strncmp(line, "NoNewPrivs:", 11) || !strncmp(line, "Seccomp:", 8)) && used < sizeof(text))
            used += (size_t)snprintf(text + used, sizeof(text) - used, "%s", line);
    if (st)
        fclose(st);
    if ((d = opendir("/proc/self/fd")))
    {
        while ((e = readdir(d)) && used < sizeof(text))
        {
            char link[64], target[512];
            ssize_t n;

            if (e->d_name[0] == '.' || atoi(e->d_name) == dirfd(d))
                continue;
            snprintf(link, sizeof(link), "/proc/self/fd/%s", e->d_name);
            n = readlink(link, target, sizeof(target) - 1);
            target[n > 0 ? n : 0] = '\0';
            used += (size_t)snprintf(text + used, sizeof(text) - used, "fd %s %s\n", e->d_name, target);
        }
        closedir(d);
    }
    if ((f = fopen(file, "w")))
    {
        fputs(text, f);
        fclose(f);
    }
}

/* PROBE_CHILD_LIMITS names a file to write what the limits of this process are, as the runner left them */
static void report_limits(const char *file)
{
    FILE *f = fopen(file, "w");
    struct rlimit r;
    cpu_set_t set;
    int sig = 0;

    if (!f)
        return;
    getrlimit(RLIMIT_FSIZE, &r);
    fprintf(f, "{\"fsize\":%llu", (unsigned long long)r.rlim_cur);
    getrlimit(RLIMIT_NOFILE, &r);
    fprintf(f, ",\"nofile\":%llu", (unsigned long long)r.rlim_cur);
    getrlimit(RLIMIT_CPU, &r);
    fprintf(f, ",\"cpu\":%llu", (unsigned long long)r.rlim_cur);
    getrlimit(RLIMIT_DATA, &r);
    fprintf(f, ",\"data\":%llu", (unsigned long long)r.rlim_cur);
    getrlimit(RLIMIT_CORE, &r);
    fprintf(f, ",\"core\":%llu", (unsigned long long)r.rlim_cur);
    getrlimit(RLIMIT_RTPRIO, &r);
    fprintf(f, ",\"rtprio\":%llu", (unsigned long long)r.rlim_cur);
    getrlimit(RLIMIT_RTTIME, &r);
    fprintf(f, ",\"rttime\":%llu", (unsigned long long)r.rlim_cur);
    getrlimit(RLIMIT_MEMLOCK, &r);
    fprintf(f, ",\"memlock\":%llu", (unsigned long long)r.rlim_cur);
    {
        /* the scheduler this process runs in, as the kernel says, and the pages it holds locked */
        struct sched_param sp = { 0 };
        int policy = sched_getscheduler(0) & ~0x40000000;
        long vmlck = -1;
        char line[256];
        FILE *st = fopen("/proc/self/status", "r");
        char nice_sets[64] = "";

        sched_getparam(0, &sp);
        while (st && fgets(line, sizeof(line), st))
            if (!strncmp(line, "VmLck:", 6))
                vmlck = atol(line + 6);
            else if (!strncmp(line, "Cap", 3) && strlen(line) > 7 && line[6] == ':' &&
                     strtoull(line + 7, NULL, 16) >> 23 & 1) /* CAP_SYS_NICE */
            {
                /* the sets that hold it: Inh, Prm, Eff, Bnd, Amb */
                size_t used = strlen(nice_sets);

                snprintf(nice_sets + used, sizeof(nice_sets) - used, "%s%.3s", used ? "," : "", line + 3);
            }
        if (st)
            fclose(st);
        fprintf(f, ",\"cap_sys_nice\":\"%s\"", nice_sets);
        fprintf(f, ",\"policy\":\"%s\",\"priority\":%d,\"vmlck_kb\":%ld",
                policy == SCHED_FIFO ? "fifo" : policy == SCHED_RR ? "rr" : policy == SCHED_OTHER ? "other" :
                policy == SCHED_IDLE ? "idle" : "else",
                sp.sched_priority, vmlck);
    }
    prctl(PR_GET_PDEATHSIG, &sig);
    fprintf(f, ",\"no_new_privs\":%d,\"pdeathsig\":%d,\"own_group\":%s", prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0), sig,
            getpgrp() == getpid() ? "true" : "false");
    sched_getaffinity(0, sizeof(set), &set);
    fprintf(f, ",\"cpus\":%d}\n", CPU_COUNT(&set));
    fclose(f);
}

static long now_ms(void)
{
    struct timespec t;

    clock_gettime(CLOCK_MONOTONIC, &t);
    return (long)(t.tv_sec * 1000 + t.tv_nsec / 1000000);
}

static uint32_t no_events_size(const clap_input_events_t *list)
{
    (void)list;
    return 0;
}

static const clap_event_header_t *no_events_get(const clap_input_events_t *list, uint32_t index)
{
    (void)list; (void)index;
    return NULL;
}

static bool no_events_push(const clap_output_events_t *list, const clap_event_header_t *event)
{
    (void)list; (void)event;
    return true;
}

static void record(const char *step, long rate, long quantum, long since)
{
    char line[256];
    int n;

    if (getenv("PROBE_CHILD_NO_RECORDS"))
        return;
    n = snprintf(line, sizeof(line), "{\"step\":\"%s\",\"outcome\":\"probe.ok\",\"elapsedMs\":%ld", step, now_ms() - since);

    if (rate)
        n += snprintf(line + n, sizeof(line) - (size_t)n, ",\"rate\":%ld,\"quantum\":%ld", rate, quantum);
    snprintf(line + n, sizeof(line) - (size_t)n, "}\n");
    if (write(3, line, strlen(line)) < 0)
        _exit(2);
}

/* the per-rate facts of the line, for every rate of --rates */
static void put_rates(const char *rates, long quantum, unsigned notes)
{
    const char *instrument = getenv("PROBE_CHILD_INSTRUMENT"), *note_allocs = getenv("PROBE_CHILD_NOTE_ALLOCATIONS");
    const char *allocs = getenv("PROBE_CHILD_ALLOCATIONS");
    int interposed = dlsym(RTLD_DEFAULT, "plugin_hostd_rt_interpose_stub") != NULL;
    long silent = getenv("PROBE_CHILD_SILENT_RATE") ? atol(getenv("PROBE_CHILD_SILENT_RATE")) : 0;
    long unmeasured = getenv("PROBE_CHILD_UNMEASURED_RATE") ? atol(getenv("PROBE_CHILD_UNMEASURED_RATE")) : 0;
    const char *p;
    char *end;
    long r;

    printf("\"latency\":{");
    for (p = rates; (r = strtol(p, &end, 10)) > 0; p = *end ? end + 1 : end)
        printf("%s\"%ld\":{\"declaredFrames\":0,\"measuredFrames\":%d%s%s}", p == rates ? "" : ",", r, instrument ? 1 : 0,
               instrument ? ",\"from\":\"note\"" : "", instrument && r == silent ? ",\"heard\":false" : "");
    printf("},\"threadViolations\":0,\"processErrors\":0}");
    if (interposed)
    {
        printf(",\"rtSafety\":{\"interposer\":true,\"swept\":false,\"sweepApplicable\":true,\"blocks\":64,\"allocationsInRun\":%ld,"
               "\"locksInRun\":0,\"syscallsInRun\":0,\"events\":[]", allocs ? atol(allocs) : 0L);
        /* the threads the plugin started and what other threads did while the audio thread was armed (D20) */
        if (getenv("PROBE_CHILD_OWN_THREADS"))
            printf(",\"ownThreads\":%ld,\"otherThreads\":{\"allocationsInRun\":%ld,\"locksInRun\":1,\"syscallsInRun\":2}",
                   atol(getenv("PROBE_CHILD_OWN_THREADS")),
                   getenv("PROBE_CHILD_OTHER_ALLOCATIONS") ? atol(getenv("PROBE_CHILD_OTHER_ALLOCATIONS")) : 0L);
        printf("}");
    }
    else
        printf(",\"rtSafety\":{\"interposer\":false}");
    if (instrument && note_allocs)
        printf(",\"noteSweep\":{\"applicable\":true,\"dialect\":\"clap\",\"interposer\":%s,\"allocationsInRun\":%ld,"
               "\"locksInRun\":0,\"syscallsInRun\":0,\"events\":[]}", interposed ? "true" : "false", atol(note_allocs));
    else
        printf(",\"noteSweep\":{\"applicable\":%s%s%s}", instrument ? "true" : "false", instrument ? ",\"dialect\":\"clap\",\"interposer\":" : "",
               instrument ? (interposed ? "true" : "false") : "");
    printf(",\"cost\":{\"stimulus\":\"%s\",\"blockFrames\":%ld,\"warmupBlocks\":64,\"percentile\":%s,\"perRate\":{",
           instrument ? "notes-held" : "noise", quantum, getenv("PROBE_CHILD_PERCENTILE") ? getenv("PROBE_CHILD_PERCENTILE") : "95");
    for (p = rates; (r = strtol(p, &end, 10)) > 0; p = *end ? end + 1 : end)
    {
        double ns = (double)r / 1000;

        printf("%s\"%ld\":{", p == rates ? "" : ",", r);
        if (r == unmeasured)
            printf("\"unmeasuredReason\":\"no-figures\",\"unmeasuredDetail\":\"the test asked for none at this rate\"");
        else if (instrument && !notes)
            printf("\"unmeasuredReason\":\"voices-unknown\",\"unmeasuredDetail\":\"no voice-info and no --probe-notes count to hold\"");
        else
            printf("\"nsPerSampleMedian\":%g,\"nsPerSampleP95\":%g,\"nsPerSampleMin\":%g,\"nsPerSampleMax\":%g,"
                   "\"warmupNsPerSampleMedian\":%g,\"blocks\":256", ns, ns + 1, ns - 1, ns + 4, ns + 2);
        if (instrument && notes)
            printf(",\"voices\":{\"held\":%u,\"basis\":\"probe\"}", notes);
        /* the curve plugin-qualification#203 asks for: the cost at each count up to the notes held, one malformed entry dropped */
        if (instrument && notes && r != unmeasured && getenv("PROBE_CHILD_VOICE_CURVE"))
        {
            static const unsigned counts[] = { 1, 8, 16, 32, 64 };
            const char *sep = "";

            printf(",\"voiceCurve\":[");
            for (unsigned k = 0; k < sizeof counts / sizeof *counts && counts[k] <= notes; k++, sep = ",")
                printf("%s{\"held\":%u,\"nsPerSampleMedian\":%g,\"nsPerSampleP95\":%g}", sep, counts[k], ns + counts[k], ns + counts[k] + 1);
            printf(",{\"held\":\"many\",\"nsPerSampleMedian\":1}]");
        }
        if (getenv("PROBE_CHILD_MEMORY"))
        {
            if (getenv("PROBE_CHILD_NO_MEMORY_RATE") && r == atol(getenv("PROBE_CHILD_NO_MEMORY_RATE")))
                printf(",\"memory\":{\"unmeasuredReason\":\"probe-failed\",\"unmeasuredDetail\":\"the test asked for none at this rate\"}");
            else
                printf(",\"memory\":{\"afterInstantiateKb\":%ld,\"afterActivateKb\":%ld,\"atRestKb\":%ld,\"secondInstanceKb\":%ld}",
                       r / 100, r / 50, r / 40, r / 200);
        }
        printf("}");
    }
    printf("}}");
}

int main(int argc, char **argv)
{
    const char *rates = "48000", *path = NULL, *id = NULL;
    unsigned notes = 0, hold = 0;
    long rate, quantum = 256, t0 = now_ms();
    void *lib;
    const clap_plugin_entry_t *entry;
    const clap_plugin_factory_t *factory;
    const clap_plugin_t *plugin;
    static float in_l[4096], in_r[4096], out_l[4096], out_r[4096];
    float *in_ch[2] = { in_l, in_r }, *out_ch[2] = { out_l, out_r };
    int a;

    for (a = 1; a < argc; a++)
    {
        if (!strcmp(argv[a], "--rates") && a + 1 < argc)
            rates = argv[++a];
        else if (!strcmp(argv[a], "--block") && a + 1 < argc)
            quantum = atol(argv[++a]);
        else if (!strcmp(argv[a], "--probe-notes") && a + 1 < argc)
            notes = (unsigned)atoi(argv[++a]);
        else if (!strcmp(argv[a], "--hold") && a + 1 < argc)
            hold = (unsigned)atoi(argv[++a]);
        else if ((!strcmp(argv[a], "--blocks") || !strcmp(argv[a], "--offer")) && a + 1 < argc)
            a++;
        else if (!path)
            path = argv[a];
        else
            id = argv[a];
    }
    if (!path || quantum < 1 || quantum > 4096)
        return 2;
    if (getenv("PROBE_CHILD_LIMITS"))
        report_limits(getenv("PROBE_CHILD_LIMITS"));
    if (getenv("PROBE_CHILD_CONFINEMENT"))
        report_confinement(getenv("PROBE_CHILD_CONFINEMENT"));
    if (getenv("PROBE_CHILD_HOG_MB"))
    {
        size_t bytes = (size_t)atol(getenv("PROBE_CHILD_HOG_MB")) << 20;
        char *hog = malloc(bytes);

        if (hog)
            memset(hog, 1, bytes);
        if (hog && hog[bytes / 2] != 1)
            return 1;
    }
    /* PROBE_CHILD_ARGV names a file to write the arguments the runner gave, one to a line */
    if (getenv("PROBE_CHILD_ARGV"))
    {
        FILE *f = fopen(getenv("PROBE_CHILD_ARGV"), "w");

        for (a = 1; f && a < argc; a++)
            fprintf(f, "%s\n", argv[a]);
        if (f)
            fclose(f);
    }
    /* PROBE_CHILD_ENV names a file to write the environment the runner gave, one variable to a line */
    if (getenv("PROBE_CHILD_ENV"))
    {
        extern char **environ;
        FILE *f = fopen(getenv("PROBE_CHILD_ENV"), "w");
        char **e;

        for (e = environ; f && *e; e++)
            fprintf(f, "%s\n", *e);
        if (f)
            fclose(f);
    }
    rate = atol(rates);
    lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    entry = lib ? dlsym(lib, "clap_entry") : NULL;
    if (!entry || !entry->init(path))
        return 2;
    factory = entry->get_factory(CLAP_PLUGIN_FACTORY_ID);
    if (!factory || factory->get_plugin_count(factory) == 0)
        return 2;
    if (!id)
        id = factory->get_plugin_descriptor(factory, 0)->id;
    {
        static clap_host_t host = { CLAP_VERSION_INIT, NULL, "probe-child", "plugin-hostd", "", "0", NULL, NULL, NULL, NULL };

        plugin = factory->create_plugin(factory, &host, id);
    }
    if (!plugin || !plugin->init(plugin))
        return 2;
    record("instantiate", 0, 0, t0);
    plugin->activate(plugin, (double)rate, 1, (uint32_t)quantum);
    plugin->start_processing(plugin);
    record("latency", rate, quantum, t0);
    /* PROBE_CHILD_REACTIVATE_CRASH=<from>,<to>: the record a prober writes as the plugin dies on activating the one instance
     * again at <to> after <from> (clap-qualify's crash record), then the death itself */
    if (getenv("PROBE_CHILD_REACTIVATE_CRASH"))
    {
        long from = atol(getenv("PROBE_CHILD_REACTIVATE_CRASH")), to = atol(strchr(getenv("PROBE_CHILD_REACTIVATE_CRASH"), ',') + 1);
        char line[320];

        snprintf(line, sizeof(line), "{\"step\":\"reactivate\",\"outcome\":\"probe.crashed\",\"elapsedMs\":%ld,\"rate\":%ld,"
                 "\"fromRate\":%ld,\"quantum\":%ld,\"detail\":\"deactivate, then activate at %ld Hz after %ld Hz\"}\n",
                 now_ms() - t0, to, from, quantum, to, from);
        if (write(3, line, strlen(line)) < 0)
            _exit(2);
        abort();
    }
    {
        clap_audio_buffer_t in = { in_ch, NULL, 2, 0, 0 }, out = { out_ch, NULL, 2, 0, 0 };
        clap_input_events_t events_in = { NULL, no_events_size, no_events_get };
        clap_output_events_t events_out = { NULL, no_events_push };
        clap_process_t p = { 0, (uint32_t)quantum, NULL, &in, &out, 1, 1, &events_in, &events_out };

        plugin->process(plugin, &p);
    }
    plugin->stop_processing(plugin);
    plugin->deactivate(plugin);
    plugin->destroy(plugin);
    printf("{\"id\":\"%s\",\"format\":\"clap\",\"hostExtensions\":[],", id);
    if (getenv("PROBE_CHILD_STATE_RESTORE"))
        printf("\"stateRestore\":%s,", getenv("PROBE_CHILD_STATE_RESTORE"));
    printf("\"clap\":{\"headlessOk\":true,");
    put_rates(rates, quantum, hold ? hold : notes);
    printf("}\n");
    return 0;
}
