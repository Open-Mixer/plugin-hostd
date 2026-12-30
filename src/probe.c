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

/* plugin-hostd-probe: runs a program that loads a plugin (today clap-qualify) under limits, and writes what happened as
 * the probe output (protocol/probe-output.schema.json): facts only, no verdict.
 *
 *   plugin-hostd-probe run [options] <plugin.clap> [<clap id>]
 *   plugin-hostd-probe run [options] lv2:<uri>          plugin-qualify's lv2_measure, its pin pass then its measurement
 *
 * The runner never loads plugin code. It starts the child in its own process group, with the portable limits below
 * applied before the exec, keeps the wall clock, and on the deadline, on a cancel or when the child is done kills the
 * whole tree: the runner is the child subreaper, so a process the plugin started and orphaned, in its own session or
 * not, comes back to it and is found and killed. A child that dies leaves every record it wrote.
 *
 * The child writes its facts on stdout (clap-qualify's one JSON line) and may write step records, one JSON object per
 * line, on file descriptor 3; its stderr goes to the log. Nothing a plugin prints can enter the document.
 *
 * Which scheduler the measured child runs in is the caller's to say, never the runner's rights: with --quiet-machine
 * (nothing plays here, the machine is there for measuring) it runs as the host runs the plugin, SCHED_FIFO at the
 * highest priority the runner may give it (all of it with CAP_SYS_NICE, else its RLIMIT_RTPRIO hard limit). With nothing
 * said audio may be playing, and a measurement at that priority would stand above the audio threads: the child takes no
 * real-time class, gives up one it would inherit, and stays at the lowest priority a caller chose (SCHED_IDLE, a nice).
 * Either way its memory is locked by the lock preload (src/probe_lock.c), and the runner itself, its supervisor and its
 * reading of the pipes take no real-time class. The document says what the kernel reported after the exec
 * (run.realtime) and whether the lock held (run.memoryLock).
 *
 * Limits applied here, on every Linux: the wall clock with the tree kill, RLIMIT_CPU, the memory limit (cgroup memory.max
 * on the measured child, src/probe_cgroup.c; RLIMIT_DATA where the controller is not delegated, and on every other child,
 * and the document lists why), RLIMIT_NOFILE, RLIMIT_FSIZE, RLIMIT_CORE 0, RLIMIT_RTPRIO the granted priority (0 without one), RLIMIT_RTTIME the wall budget,
 * RLIMIT_MEMLOCK its hard limit, PR_SET_NO_NEW_PRIVS, PR_SET_PDEATHSIG and cpu affinity. A limit the
 * set asks for and this version does not apply (cgroup tasks, namespaces, Landlock, seccomp) is listed in the
 * document, never skipped in silence; --require turns it into a refusal.
 *
 * Exit: 0 a document, the run complete, every step ok or not attempted; 1 a document, some step ended otherwise;
 * 2 no document (usage, a required limit unavailable, the output not writable); 3 no such plugin. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/random.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <linux/capability.h>

#include <omx-dsp/definitions.h>
#include <omx-contract/vocabulary.h>
#include <omx-contract/check.h>
#include <plugin-db/pin.h>
#include <plugin-hostd-protocol/surface.h>
#if PHD_PROBE_FORMAT_MAJOR != 2
/* the cost unit is "nsPerSample", omx-contract's RESOURCE_UNITS id: that is format 2 (plugin-hostd#269), so a header
 * of another major would write a document its schema refuses */
#error "plugin-hostd-probe writes probe output format 2: build against a plugin-hostd-protocol whose PHD_PROBE_FORMAT_MAJOR is 2"
#endif

#define RUNNER_NAME "plugin-hostd-probe"
#ifndef PROBE_VERSION
#define PROBE_VERSION "unknown"
#endif
#define LINE_MAX_BYTES (4 * 1024 * 1024)
/* the most of a child's stdout the runner keeps: a field dump is megabytes for a plugin of thousands of parameters (LSP
 * Multi-Sampler x48's is 4.7 MB, 13 068 of them). A child that writes more is said to (run_t.out_over), never read cut */
#define OUT_MAX_BYTES (64 * 1024 * 1024)
#define MAX_STEPS 256
#define MAX_POINTS 64

#include "describe.h"
#include "json.h"
#include "machine.h"
#include "confine.h"
#include "probe_cgroup.h"
#include "probe_lock.h"
#include "probe_words.h"
#include "qualification_words.h"
#include "uri_prefix.h"

#ifndef SCHED_DEADLINE
#define SCHED_DEADLINE 6
#endif
#ifndef SCHED_RESET_ON_FORK
#define SCHED_RESET_ON_FORK 0x40000000
#endif
#ifndef CAP_SYS_NICE
#define CAP_SYS_NICE 23
#endif
#ifndef PROBE_LOCK_PRELOAD
/* the Makefile gives it from LIBEXECDIR, as installed */
#define PROBE_LOCK_PRELOAD "/usr/libexec/plugin-hostd/probe-lock.so"
#endif

/* ---------------------------------------------------------------- options */

typedef struct
{
    const char *child;
    const char *plugin;
    const char *id;
    const char *out;
    const char *log;
    const char *rates;
    const char *cpus;
    const char *reason;
    const char *offer;
    const char *set;
    const char *cgroup_root;
    unsigned quantum, blocks;
    /* the notes a CLAP instrument is timed holding: when it declares no voice capacity, and whatever it declares */
    unsigned probe_notes, hold;
    long wall_s, cpu_s, files;
    long long data_bytes, file_bytes;
    long grace_ms;
    char require[16][32];
    int nrequire;
    /* the caller's word that nothing plays on this machine: only then the measured child takes the real-time grant */
    int quiet_machine;
} options_t;

/* the words a run writes (reasons, outcomes, steps, signals) are the probe domain's, read once at start-up (probe_words_open);
 * the protocol header's lists give the ids, so the word of an id is the domain's word at its place */
static probe_words g_probe;
#define OUT(id) (g_probe.outcome[PROBE_OUTCOME_##id])
#define STEP(id) (g_probe.step[PROBE_STEP_##id])

#define X(id, code, meaning) static const char LIMIT_##id[] __attribute__((unused)) = code;
PHD_PROBE_LIMIT_CODES(X)
#undef X

#define X(id, name, meaning) static const char GRANT_##id[] __attribute__((unused)) = name;
PHD_PROBE_RT_GRANTS(X)
#undef X

/* the child writes the protocol's own words, the codes of the header's lists; the probe writes the probe domain's word at
 * the same place (the two are the same words, tests/probe_domain.py holds them to it) */
static const char *wire_word(const char *const *wire, const char *const *domain, size_t n, const char *code)
{
    size_t i;

    for (i = 0; i < n; i++)
        if (!strcmp(wire[i], code))
            return domain[i];
    return NULL;
}

static const char *child_outcome(const char *code)
{
    static const char *const WIRE[] = {
#define X(id, wire, meaning) wire,
        PHD_PROBE_OUTCOMES(X)
#undef X
    };

    return wire_word(WIRE, g_probe.outcome, sizeof(WIRE) / sizeof(*WIRE), code);
}

static const char *child_step(const char *code)
{
    static const char *const WIRE[] = {
#define X(id, wire, meaning) wire,
        PHD_PROBE_STEPS(X)
#undef X
    };

    return wire_word(WIRE, g_probe.step, sizeof(WIRE) / sizeof(*WIRE), code);
}

static int reason_known(const char *name)
{
    int i;

    for (i = 0; i < PROBE_REASON_COUNT; i++)
        if (!strcmp(g_probe.reason[i], name))
            return 1;
    return 0;
}

/* ---------------------------------------------------------------- the record of a run */

typedef struct
{
    char step[24];
    long rate, quantum;
    long from_rate; /* a reactivation: the rate the instance was activated at before rate (0 none) */
    const char *outcome;
    long elapsed_ms;
    char signal[16];
    int exit_status; /* -1 none */
    char hosting_code[64]; /* the hosting code of a step that says why a figure is absent */
    char detail[1024]; /* a state check's carries its reproducer, a path and an id */
} step_t;

typedef struct
{
    char name[32];
    long long value;
    int has_value;
    char str[64];
    const char *unit;
    const char *by;
} applied_t;

typedef struct
{
    char name[32];
    const char *code;
} unavailable_t;

typedef struct
{
    int cpu;
    char state[32];
    long latency_us;
    int disabled;
    long long usage;
} idle_t;

static step_t g_steps[MAX_STEPS];
static int g_nsteps;
static applied_t g_applied[24];
static int g_napplied;
static unavailable_t g_unavailable[24];
static int g_nunavailable;
#define IDLE_MAX 512
static idle_t g_idle_before[IDLE_MAX], g_idle_after[IDLE_MAX];
static int g_nidle;

static volatile sig_atomic_t g_cancel;

static void on_cancel(int sig)
{
    (void)sig;
    g_cancel = 1;
}

static long now_ms(void)
{
    struct timespec t;

    clock_gettime(CLOCK_MONOTONIC, &t);
    return (long)(t.tv_sec * 1000 + t.tv_nsec / 1000000);
}

static step_t *add_step(const char *step, const char *outcome, long elapsed_ms)
{
    step_t *s;

    if (g_nsteps == MAX_STEPS)
        return &g_steps[MAX_STEPS - 1];
    s = &g_steps[g_nsteps++];
    memset(s, 0, sizeof(*s));
    snprintf(s->step, sizeof(s->step), "%s", step);
    s->outcome = outcome;
    s->elapsed_ms = elapsed_ms;
    s->exit_status = -1;
    return s;
}

static void set_detail(step_t *s, const char *fmt, ...)
{
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(s->detail, sizeof(s->detail), fmt, ap);
    va_end(ap);
}

static void note_applied(const char *name, const char *by, const char *unit, long long value, int has_value, const char *str)
{
    applied_t *a = &g_applied[g_napplied++];

    snprintf(a->name, sizeof(a->name), "%s", name);
    a->by = by;
    a->unit = unit;
    a->value = value;
    a->has_value = has_value;
    snprintf(a->str, sizeof(a->str), "%s", str ? str : "");
}

static void note_unavailable(const char *name, const char *code)
{
    unavailable_t *u = &g_unavailable[g_nunavailable++];

    snprintf(u->name, sizeof(u->name), "%s", name);
    u->code = code;
}

/* ---------------------------------------------------------------- the machine */

static int read_text(const char *path, char *buf, size_t size)
{
    FILE *f = fopen(path, "r");
    size_t n;

    if (f == NULL)
        return -1;
    n = fread(buf, 1, size - 1, f);
    fclose(f);
    buf[n] = '\0';
    while (n && (buf[n - 1] == '\n' || buf[n - 1] == ' '))
        buf[--n] = '\0';
    return 0;
}

/* "0-3,8" into the cpu numbers; returns how many */
static int parse_cpu_list(const char *list, int *cpus, int max)
{
    int n = 0;
    const char *p = list;

    while (*p)
    {
        char *end;
        long a = strtol(p, &end, 10), b;

        if (end == p)
            return -1;
        b = a;
        if (*end == '-')
        {
            p = end + 1;
            b = strtol(p, &end, 10);
            if (end == p)
                return -1;
        }
        for (; a <= b; a++)
            if (n < max && a >= 0 && a < CPU_SETSIZE)
                cpus[n++] = (int)a;
        if (*end == ',')
            end++;
        else if (*end)
            return -1;
        p = end;
    }
    return n;
}

/* the cpu numbers of a set as the shortest list: "0-3,8" */
static void cpu_list_text(const cpu_set_t *set, char *out, size_t size)
{
    int c, first = -1, last = -1;
    size_t len = 0;

    out[0] = '\0';
    for (c = 0; c <= CPU_SETSIZE; c++)
    {
        int in = c < CPU_SETSIZE && CPU_ISSET(c, set);

        if (in && first < 0)
            first = c;
        if (in)
            last = c;
        if (!in && first >= 0)
        {
            len += (size_t)snprintf(out + len, size - len, "%s%d", len ? "," : "", first);
            if (last > first)
                len += (size_t)snprintf(out + len, size - len, "-%d", last);
            first = -1;
        }
        if (len >= size - 16)
            break;
    }
}

static void read_idle(idle_t *rows, int *count, const cpu_set_t *pinned)
{
    int c, n = 0;

    for (c = 0; c < CPU_SETSIZE && n < IDLE_MAX; c++)
    {
        int s;

        if (!CPU_ISSET(c, pinned))
            continue;
        for (s = 0; s < 16 && n < IDLE_MAX; s++)
        {
            char path[160], text[64];
            idle_t *r = &rows[n];

            snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpuidle/state%d/name", c, s);
            if (read_text(path, r->state, sizeof(r->state)) != 0)
                break;
            r->cpu = c;
            snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpuidle/state%d/latency", c, s);
            r->latency_us = read_text(path, text, sizeof(text)) == 0 ? atol(text) : 0;
            snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpuidle/state%d/disable", c, s);
            r->disabled = read_text(path, text, sizeof(text)) == 0 && atoi(text) != 0;
            snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpuidle/state%d/usage", c, s);
            r->usage = read_text(path, text, sizeof(text)) == 0 ? atoll(text) : 0;
            n++;
        }
    }
    *count = n;
}

/* the idle state that counts as deep: its exit latency is above this many microseconds */
#define DEEP_IDLE_US 20

/* the machine domain's band words, read once at start-up (machine_words_open): never in a real-time path */
static machine_words g_machine;
/* the scopes of a field dump (describe), the scan domain's words, read at the start of describe: never in a real-time path */
static scan_words g_scan;

static void put_machine(sb_t *b, const cpu_set_t *pinned, int pinned_by_option)
{
    struct utsname u;
    char text[256], cpus[256], vendor[64] = "", governor[64] = "";
    const char *core_band, *clock_band, *family;
    long ncpu = sysconf(_SC_NPROCESSORS_ONLN), khz = 0;
    int preempt_rt = 0, deep_entered = 0, deep_enabled = 0, i;
    FILE *f;

    uname(&u);
    if ((f = fopen("/proc/cpuinfo", "r")))
    {
        char line[256];

        while (fgets(line, sizeof(line), f))
            if (!strncmp(line, "vendor_id", 9) && (vendor[0] == '\0'))
            {
                const char *v = strchr(line, ':');

                if (v)
                    snprintf(vendor, sizeof(vendor), "%s", v + 2);
                vendor[strcspn(vendor, "\n")] = '\0';
            }
        fclose(f);
    }
    /* the family is the machine domain's MACHINE_FAMILIES word, read at start-up */
    if (strstr(vendor, "Intel"))
        family = g_machine.family[MACHINE_FAMILY_INTEL];
    else if (strstr(vendor, "AMD"))
        family = g_machine.family[MACHINE_FAMILY_AMD];
    else if (!strncmp(u.machine, "aarch64", 7) || !strncmp(u.machine, "arm", 3))
        family = g_machine.family[MACHINE_FAMILY_ARM];
    else
        family = g_machine.family[MACHINE_FAMILY_UNKNOWN];
    if (read_text("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", text, sizeof(text)) == 0)
        khz = atol(text);
    if (read_text("/sys/kernel/realtime", text, sizeof(text)) == 0)
        preempt_rt = atoi(text) == 1;
    /* the bands are the machine domain's MACHINE_CORE_BANDS and MACHINE_CLOCK_BANDS, read at start-up, the daemon's host class too */
    machine_bands(&g_machine, ncpu, khz, &core_band, &clock_band);
    for (i = 0; i < g_nidle; i++)
    {
        if (g_idle_after[i].latency_us > DEEP_IDLE_US && !g_idle_after[i].disabled)
            deep_enabled = 1;
        if (g_idle_after[i].latency_us > DEEP_IDLE_US && g_idle_after[i].usage > g_idle_before[i].usage)
            deep_entered = 1;
    }
    {
        int cpu0 = -1;

        for (i = 0; i < CPU_SETSIZE && cpu0 < 0; i++)
            if (CPU_ISSET(i, pinned))
                cpu0 = i;
        snprintf(text, sizeof(text), "/sys/devices/system/cpu/cpu%d/cpufreq/scaling_governor", cpu0 < 0 ? 0 : cpu0);
        if (read_text(text, governor, sizeof(governor)) != 0)
            governor[0] = '\0';
    }
    cpu_list_text(pinned, cpus, sizeof(cpus));

    sb_printf(b, ",\n  \"machine\": {\n    \"class\": {\"arch\": ");
    sb_str(b, u.machine);
    sb_printf(b, ", \"family\": ");
    sb_str(b, family);
    sb_printf(b, ", \"coreBand\": \"%s\", \"clockBand\": \"%s\", \"preemptRt\": %s, \"cstatesLimited\": %s},\n", core_band, clock_band,
              preempt_rt ? "true" : "false", g_nidle > 0 && !deep_enabled ? "true" : "false");
    sb_printf(b, "    \"profile\": {\"governor\": ");
    if (governor[0])
        sb_str(b, governor);
    else
        sb_put(b, "null", 4);
    sb_printf(b, ", \"turbo\": ");
    if (read_text("/sys/devices/system/cpu/intel_pstate/no_turbo", text, sizeof(text)) == 0)
        sb_printf(b, "%s", atoi(text) ? "false" : "true");
    else if (read_text("/sys/devices/system/cpu/cpufreq/boost", text, sizeof(text)) == 0)
        sb_printf(b, "%s", atoi(text) ? "true" : "false");
    else
        sb_put(b, "null", 4);
    sb_printf(b, ", \"smt\": ");
    if (read_text("/sys/devices/system/cpu/smt/active", text, sizeof(text)) == 0)
        sb_printf(b, "%s", atoi(text) ? "true" : "false");
    else
        sb_put(b, "null", 4);
    sb_printf(b, ", \"preempt\": ");
    if (read_text("/proc/version", text, sizeof(text)) == 0 && strstr(text, "PREEMPT_RT"))
        sb_str(b, "PREEMPT_RT");
    else if (text[0] && strstr(text, "PREEMPT_DYNAMIC"))
        sb_str(b, "PREEMPT_DYNAMIC");
    else if (text[0] && strstr(text, "PREEMPT"))
        sb_str(b, "PREEMPT");
    else
        sb_put(b, "null", 4);
    sb_printf(b, ",\n      \"cpuidle\": [");
    for (i = 0; i < g_nidle; i++)
    {
        sb_printf(b, "%s\n        {\"cpu\": %d, \"state\": ", i ? "," : "", g_idle_after[i].cpu);
        sb_str(b, g_idle_after[i].state);
        sb_printf(b, ", \"latencyUs\": %ld, \"disabled\": %s, \"usageDelta\": %lld}", g_idle_after[i].latency_us,
                  g_idle_after[i].disabled ? "true" : "false",
                  g_idle_after[i].usage > g_idle_before[i].usage ? g_idle_after[i].usage - g_idle_before[i].usage : 0);
    }
    sb_printf(b, "%s],\n", g_nidle ? "\n      " : "");
    /* what the protocol's optimised profile asks (rules of this runner until the protocol document states them): the
     * performance governor, no deep idle state entered while the child ran, and the child pinned */
    {
        int governor_ok = !strcmp(governor, "performance"), pinned_ok = pinned_by_option, meets;
        const char *sep = "";

        meets = governor_ok && !deep_entered && pinned_ok;
        sb_printf(b, "      \"meetsProtocol\": %s, \"unmet\": [", meets ? "true" : "false");
        if (!governor_ok)
            sb_printf(b, "%s\"probe.profile.governor\"", sep), sep = ", ";
        if (deep_entered)
            sb_printf(b, "%s\"probe.profile.deep-idle-entered\"", sep), sep = ", ";
        if (!pinned_ok)
            sb_printf(b, "%s\"probe.profile.not-pinned\"", sep), sep = ", ";
        sb_printf(b, "]},\n");
    }
    sb_printf(b, "    \"pinnedCpus\": \"%s\"\n  }", cpus[0] ? cpus : "0");
}

/* ---------------------------------------------------------------- the process tree */

/* every process that descends from `root` now, found through /proc (a parent of 0 or 1 ends the chain) */
static int descendants(pid_t root, pid_t *out, int max)
{
    static pid_t pid_of[32768], ppid_of[32768];
    int n = 0, count = 0, i, grew = 1;
    DIR *d = opendir("/proc");
    struct dirent *e;

    if (d == NULL)
        return 0;
    while ((e = readdir(d)) && n < 32768)
    {
        char path[64], line[512];
        FILE *f;
        pid_t pid = (pid_t)atoi(e->d_name);

        if (pid <= 0)
            continue;
        snprintf(path, sizeof(path), "/proc/%d/stat", pid);
        if ((f = fopen(path, "r")) == NULL)
            continue;
        if (fgets(line, sizeof(line), f))
        {
            const char *rp = strrchr(line, ')');
            int ppid = 0;
            char state;

            if (rp && sscanf(rp + 1, " %c %d", &state, &ppid) == 2)
            {
                pid_of[n] = pid;
                ppid_of[n++] = ppid;
            }
        }
        fclose(f);
    }
    closedir(d);
    while (grew)
    {
        grew = 0;
        for (i = 0; i < n; i++)
        {
            int k, known = pid_of[i] == root;

            for (k = 0; k < count && !known; k++)
                known = out[k] == pid_of[i];
            if (known)
                continue;
            if (ppid_of[i] == root)
                known = 1;
            for (k = 0; k < count && !known; k++)
                known = out[k] == ppid_of[i];
            if (known && count < max)
            {
                out[count++] = pid_of[i];
                grew = 1;
            }
        }
    }
    return count;
}

/* kill the child's group and every descendant of the runner, however far from the group it has gone; returns how many
 * processes were found alive besides the child's group's leader */
static int kill_tree(pid_t group, int sig)
{
    pid_t list[512];
    int n = descendants(getpid(), list, 512), i;

    if (group > 0)
        kill(-group, sig);
    for (i = 0; i < n; i++)
        kill(list[i], sig);
    return n;
}

/* reap what the runner has as children for up to `ms`; returns when none is left */
static void reap_all(long ms)
{
    long end = now_ms() + ms;

    for (;;)
    {
        pid_t r = waitpid(-1, NULL, WNOHANG);

        if (r > 0)
            continue;
        if (r < 0 && errno == ECHILD)
            return;
        if (now_ms() >= end)
            return;
        usleep(5000);
    }
}

/* ---------------------------------------------------------------- real time and the memory lock */

/* The measurement's real-time scheduling: chosen in the runner before any child, taken in the measured child before its
 * exec (the policy survives the exec, so every thread the prober starts inherits it), and read back from the kernel. */
typedef struct
{
    int requested;          /* sched_get_priority_max(SCHED_FIFO): what a measurement alone on its machine asks for */
    int chosen;             /* the priority the child asks the kernel for; 0 without a quiet machine or without a grant */
    const char *granted_by; /* GRANT_CAP or GRANT_RLIMIT when chosen, else GRANT_NONE */
    long bound;             /* the RLIMIT_RTPRIO the measured child keeps */
    char reason[200];       /* why nothing was chosen */
    int ran;                /* a measured child was started */
    int refused;            /* its sched_setscheduler failed, with this errno */
    int observed;           /* the kernel answered sched_getscheduler for it after the exec */
    int policy, priority;   /* and what it said */
    int caps_read;          /* the kernel answered for the child's capability sets after the exec */
    int cap_bound;          /* and the child holds none in its permitted or effective set, so it cannot lift its bounds */
} realtime_t;

static realtime_t g_rt;

/* The memory lock: the preload named by --lock-preload, when the bound lets the lock cover the memory limit */
typedef struct
{
    int asked;           /* the preload was given to the measured child */
    rlim_t bound;        /* the RLIMIT_MEMLOCK the measured child gets: the hard limit, RLIM_INFINITY when unbounded */
    int unbounded;       /* the hard limit is RLIM_INFINITY */
    int reported;        /* the preload wrote its report */
    probe_lock_report_t report;
    char reason[PATH_MAX + 128];
} memlock_t;

static memlock_t g_lock;

/* the lock preload, as --lock-preload names it */
static const char *g_lock_preload = PROBE_LOCK_PRELOAD;

/* The qualification words a run writes: the qualification domain (qualification_words.h), read once at start-up, the words
 * of these keys as the domain writes them, held by the open handle for the life of the process. Never read in a real-time
 * path. */
static struct
{
    const char *impulse_onset, *note_onset, *declared_port, *fifo, *none;
} g_qw;

/* open the domain (dirs: the installed directory, or the OMX_CONTRACT_PATH list of this CLI's test entry) and read the words; 0, or the exit status of
 * a refused start-up (78) after the refusal is on stderr by its code and the domain's name */
static int qualification_words_load(const char *dirs)
{
    static omx_domain *domain;
    const struct
    {
        const char **slot;
        const char *item, *key;
    } want[] = {
        { &g_qw.impulse_onset, "QUALIFICATION_MEASUREMENT_LATENCY_METHODS", "impulseOnset" },
        { &g_qw.note_onset, "QUALIFICATION_MEASUREMENT_LATENCY_METHODS", "noteOnset" },
        { &g_qw.declared_port, "QUALIFICATION_MEASUREMENT_LATENCY_METHODS", "declaredPort" },
        { &g_qw.fifo, "QUALIFICATION_RESOURCE_THREAD_SCHEDULING", "fifo" },
        { &g_qw.none, "QUALIFICATION_RESOURCE_THREAD_SCHEDULING", "none" },
    };
    char why[512];
    size_t i;

    if (qw_open(dirs, &domain, why, sizeof(why)) != 0)
    {
        fprintf(stderr, RUNNER_NAME ": %s\n", why);
        return 78;
    }
    for (i = 0; i < sizeof(want) / sizeof(*want); i++)
        if ((*want[i].slot = qw_word(domain, want[i].item, want[i].key)) == NULL)
        {
            fprintf(stderr, RUNNER_NAME ": %s: the domain " QW_DOMAIN " has no word %s in %s\n",
                    omx_domain_code(OMX_CONTRACT_CODE_WORD_UNKNOWN), want[i].key, want[i].item);
            return 78;
        }
    return 0;
}

/* whether this process is in the initial user namespace: its uid_map is the identity map of every uid. In another one
 * (rootless podman, unshare -r, PrivateUsers=yes) CapEff can show a capability the kernel does not honour for
 * sched_setscheduler, which checks it against the initial namespace */
static int in_initial_user_namespace(void)
{
    FILE *f = fopen("/proc/self/uid_map", "r");
    unsigned long long inside, outside, count;
    int n, lines = 0, identity = 0;

    if (f == NULL)
        return 1; /* a kernel without user namespaces has only the initial one */
    while ((n = fscanf(f, "%llu %llu %llu", &inside, &outside, &count)) == 3)
    {
        lines++;
        identity = inside == 0 && outside == 0 && count == 4294967295ULL;
    }
    fclose(f);
    return lines == 1 && identity;
}

/* CAP_SYS_NICE as the kernel honours it for SCHED_FIFO: in the effective set, in the initial user namespace */
static int has_cap_sys_nice(void)
{
    FILE *f = fopen("/proc/self/status", "r");
    char line[256];
    unsigned long long eff = 0;

    if (f == NULL)
        return 0;
    while (fgets(line, sizeof(line), f))
        if (!strncmp(line, "CapEff:", 7))
            eff = strtoull(line + 7, NULL, 16);
    fclose(f);
    return (int)(eff >> CAP_SYS_NICE & 1) && in_initial_user_namespace();
}

/** What the measurement takes. On a quiet machine all of SCHED_FIFO with CAP_SYS_NICE, else the RLIMIT_RTPRIO hard limit,
 * else none (this version does not ask rtkit). On any other nothing, whatever the runner may do: a plugin measured beside
 * playing audio stays below the audio threads.
 * PRE: none.
 * POST: a priority is chosen only on a quiet machine, and a reason stands wherever none is. */
static void realtime_choose(int quiet)
{
    struct rlimit r = { 0, 0 };
    long hard;

    memset(&g_rt, 0, sizeof(g_rt));
    g_rt.requested = sched_get_priority_max(SCHED_FIFO);
    g_rt.granted_by = GRANT_NONE;
    getrlimit(RLIMIT_RTPRIO, &r);
    hard = r.rlim_max == RLIM_INFINITY || r.rlim_max > (rlim_t)g_rt.requested ? g_rt.requested : (long)r.rlim_max;
    if (!quiet)
        snprintf(g_rt.reason, sizeof(g_rt.reason), "no --quiet-machine: audio may be playing here, and the measurement "
                                                   "stays below it");
    else if (has_cap_sys_nice())
    {
        g_rt.chosen = g_rt.requested;
        g_rt.granted_by = GRANT_CAP;
        /* CAP_SYS_NICE does not raise an rlimit: the bound is the hard limit, at most the priority */
        g_rt.bound = hard;
    }
    else if (hard >= 1)
    {
        g_rt.chosen = (int)hard;
        g_rt.granted_by = GRANT_RLIMIT;
        g_rt.bound = hard;
    }
    else
        snprintf(g_rt.reason, sizeof(g_rt.reason), "no CAP_SYS_NICE and an RLIMIT_RTPRIO hard limit of 0; this version "
                                                   "does not ask rtkit");
    OMXC_POST((quiet || g_rt.chosen == 0) && (g_rt.chosen > 0 || g_rt.reason[0] != '\0'));
}

/* whether the measured child gets the lock preload: only when the bound covers the memory limit, since a lock past
 * RLIMIT_MEMLOCK would fail the plugin's own allocations before the memory limit does */
static void memlock_choose(const options_t *o)
{
    struct rlimit r = { 0, 0 };

    memset(&g_lock, 0, sizeof(g_lock));
    getrlimit(RLIMIT_MEMLOCK, &r);
    g_lock.unbounded = r.rlim_max == RLIM_INFINITY;
    /* the hard limit itself, not the memory limit: a lock covers the mapped files and the thread stacks too, which
     * RLIMIT_DATA does not count, so a bound of the memory limit could fail an allocation the memory limit lets through */
    g_lock.bound = r.rlim_max;
    /* a missing preload first: it is the reason on every machine, whatever its bound */
    if (access(g_lock_preload, R_OK) != 0)
        snprintf(g_lock.reason, sizeof(g_lock.reason), "no lock preload at %s", g_lock_preload);
    else if (!g_lock.unbounded && r.rlim_max < (rlim_t)o->data_bytes)
        snprintf(g_lock.reason, sizeof(g_lock.reason), "RLIMIT_MEMLOCK is %llu bytes, below the memory limit of %lld: a "
                 "lock would fail the plugin's own allocations first", (unsigned long long)r.rlim_max, o->data_bytes);
    else
        g_lock.asked = 1;
}

static const char *policy_name(int policy)
{
    switch (policy)
    {
#define X(id, name, meaning) case SCHED_##id: return name;
        PHD_PROBE_SCHED_POLICIES(X)
#undef X
    }
    return NULL;
}

/* run.realtime: the class is what the kernel said after the exec, never what was asked for */
static int realtime_fifo(void)
{
    return g_rt.observed && g_rt.policy == SCHED_FIFO && g_rt.priority >= 1;
}

/* the capability sets the kernel reports for the measured child, once it has exec'd: bound when the permitted and the
 * effective set are empty, whoever the runner is */
static void capabilities_observe(pid_t pid)
{
    char path[64], line[256];
    unsigned long long prm = 0, eff = 0;
    int seen = 0;
    FILE *f;

    snprintf(path, sizeof(path), "/proc/%d/status", (int)pid);
    if ((f = fopen(path, "r")) == NULL)
        return;
    while (fgets(line, sizeof(line), f) != NULL)
    {
        if (sscanf(line, "CapPrm: %llx", &prm) == 1)
            seen |= 1;
        else if (sscanf(line, "CapEff: %llx", &eff) == 1)
            seen |= 2;
    }
    fclose(f);
    if (seen == 3)
    {
        g_rt.caps_read = 1;
        g_rt.cap_bound = prm == 0 && eff == 0;
    }
}

static void put_realtime(sb_t *b)
{
    int fifo = realtime_fifo();

    sb_printf(b, ",\n    \"realtime\": {\"class\": \"%s\", \"priority\": %d, \"requested\": %d, \"grantedBy\": \"%s\"",
              fifo ? g_qw.fifo : g_qw.none, fifo ? g_rt.priority : 0,
              g_rt.requested, fifo ? g_rt.granted_by : GRANT_NONE);
    if (!fifo)
    {
        char why[320];

        if (!g_rt.ran)
            snprintf(why, sizeof(why), "no measured child was started");
        else if (g_rt.reason[0])
            snprintf(why, sizeof(why), "%s", g_rt.reason);
        else if (g_rt.refused)
            snprintf(why, sizeof(why), "the kernel refused SCHED_FIFO %d (%s): %s", g_rt.chosen, g_rt.granted_by, strerror(g_rt.refused));
        else if (!g_rt.observed)
            snprintf(why, sizeof(why), "the kernel could not be asked for the measured child's scheduler");
        else
            snprintf(why, sizeof(why), "the kernel reports the measured child %s at %d", policy_name(g_rt.policy) ? policy_name(g_rt.policy) : "in an unknown policy",
                     g_rt.priority);
        sb_printf(b, ", \"reason\": ");
        sb_str(b, why);
    }
    if (g_rt.caps_read)
        sb_printf(b, ", \"capabilityBound\": %s", g_rt.cap_bound ? "true" : "false");
    if (g_rt.observed && policy_name(g_rt.policy))
        sb_printf(b, ", \"observed\": {\"policy\": \"%s\", \"priority\": %d}", policy_name(g_rt.policy), g_rt.priority);
    sb_printf(b, "}");
}

/* run.memoryLock */
static void put_memory_lock(sb_t *b)
{
    int locked = g_lock.asked && g_lock.reported && g_lock.report.locked;

    sb_printf(b, ",\n    \"memoryLock\": {\"locked\": %s, \"limitBytes\": ", locked ? "true" : "false");
    if (g_lock.unbounded)
        sb_printf(b, "null");
    else
        sb_printf(b, "%llu", (unsigned long long)g_lock.bound);
    if (!locked)
    {
        char why[PATH_MAX + 160];

        if (!g_rt.ran)
            snprintf(why, sizeof(why), "no measured child was started");
        else if (!g_lock.asked)
            snprintf(why, sizeof(why), "%s", g_lock.reason);
        else if (!g_lock.reported)
            snprintf(why, sizeof(why), "the lock preload %s did not report from the measured child", g_lock_preload);
        else
            snprintf(why, sizeof(why), "mlockall(MCL_CURRENT | MCL_FUTURE): %s", strerror(g_lock.report.error));
        sb_printf(b, ", \"reason\": ");
        sb_str(b, why);
    }
    sb_printf(b, "}");
}

/* ---------------------------------------------------------------- limits */

static void put_rlimit(int resource, rlim_t soft, rlim_t hard)
{
    struct rlimit r = { soft, hard };

    if (setrlimit(resource, &r) != 0)
        _exit(120);
}

/* In the child, once its priority is taken: every capability goes from every set, and every ambient one, so the plugin
 * cannot raise itself past the RLIMIT_RTPRIO, RLIMIT_RTTIME and RLIMIT_MEMLOCK bounds (CAP_SYS_NICE moves the priority,
 * CAP_SYS_RESOURCE the limits). Out of the bounding set too where the runner may drop them, since a process running as
 * root regains its permitted set from it at the exec; a runner without CAP_SETPCAP cannot, and the document says so
 * (run.realtime.capabilityBound, read back from the kernel after the exec). Exits 120 when the sets cannot be cleared. */
static void drop_capabilities(void)
{
    struct __user_cap_header_struct h = { _LINUX_CAPABILITY_VERSION_3, 0 };
    struct __user_cap_data_struct d[_LINUX_CAPABILITY_U32S_3];
    int cap;

    if (prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0) != 0 && errno != EINVAL)
        _exit(120);
    for (cap = 0; prctl(PR_CAPBSET_READ, cap, 0, 0, 0) >= 0; cap++)
        prctl(PR_CAPBSET_DROP, cap, 0, 0, 0);
    memset(d, 0, sizeof(d));
    if (syscall(SYS_capset, &h, d) != 0)
        _exit(120);
}

/** In a child that takes no real-time priority of its own: one its caller runs in, and every process it starts would
 * inherit, is given up for SCHED_OTHER. A caller's SCHED_IDLE, SCHED_BATCH and nice value stay: they keep it below.
 * PRE: none.
 * POST: this process runs in no real-time class; it has exited 120 when the kernel did not let it. */
static void realtime_give_up(void)
{
    const struct sched_param none = { .sched_priority = 0 };
    int policy = sched_getscheduler(0) & ~SCHED_RESET_ON_FORK;

    if (policy == SCHED_FIFO || policy == SCHED_RR)
    {
        if (sched_setscheduler(0, SCHED_OTHER, &none) != 0)
            _exit(120);
        policy = sched_getscheduler(0) & ~SCHED_RESET_ON_FORK;
    }
    OMXC_POST(policy != SCHED_FIFO && policy != SCHED_RR);
}

/* the measured child's cgroup, when the machine gives one */
static probe_cgroup_t g_cgroup;

static void close_cgroup(void)
{
    probe_cgroup_close(&g_cgroup);
}

/** In the child, before the exec: the limits of the set. A measured child with a chosen priority also takes it, last, and
 * writes sched_setscheduler's errno (0 when it took it) on rt_fd; any other child gives up a real-time class.
 * PRE: the options are there, and the cpus to pin to when pin_option asks for them.
 * POST: none: every limit applied and no capability held, or the child has exited 120. */
static void apply_limits(const options_t *o, const cpu_set_t *pinned, int pin_option, int measuring, int rt_fd)
{
    OMXC_PRE(o != NULL && (!pin_option || pinned != NULL));
    setpgid(0, 0);
    prctl(PR_SET_PDEATHSIG, SIGKILL);
    put_rlimit(RLIMIT_CPU, (rlim_t)o->cpu_s, (rlim_t)o->cpu_s + 5);
    /* the measured child's memory is the cgroup's to bound when there is one: RLIMIT_DATA would refuse address space the
     * plugin never touches */
    if (measuring && g_cgroup.dir[0])
    {
        if (probe_cgroup_enter(&g_cgroup) != 0)
            _exit(120);
    }
    else
        put_rlimit(RLIMIT_DATA, (rlim_t)o->data_bytes, (rlim_t)o->data_bytes);
    put_rlimit(RLIMIT_NOFILE, (rlim_t)o->files, (rlim_t)o->files);
    put_rlimit(RLIMIT_FSIZE, (rlim_t)o->file_bytes, (rlim_t)o->file_bytes);
    put_rlimit(RLIMIT_CORE, 0, 0);
    /* the bounds of the measurement are the measured child's: a describe, a panel or an LV2 pin pass keeps what the runner
     * was started with */
    if (measuring)
    {
        put_rlimit(RLIMIT_RTTIME, (rlim_t)o->wall_s * 1000000, (rlim_t)o->wall_s * 1000000);
        put_rlimit(RLIMIT_MEMLOCK, g_lock.bound, g_lock.bound);
    }
    if (pin_option && sched_setaffinity(0, sizeof(*pinned), pinned) != 0)
        _exit(120);
    if (measuring && g_rt.chosen > 0)
    {
        struct rlimit r;
        struct sched_param sp = { .sched_priority = g_rt.chosen };
        int e = 0;

        /* the soft limit up to the hard one, which the grant is, before asking */
        if (getrlimit(RLIMIT_RTPRIO, &r) == 0)
        {
            r.rlim_cur = r.rlim_max;
            setrlimit(RLIMIT_RTPRIO, &r);
        }
        if (sched_setscheduler(0, SCHED_FIFO, &sp) != 0)
            e = errno;
        if (write(rt_fd, &e, sizeof(e)) < 0)
            _exit(120);
        put_rlimit(RLIMIT_RTPRIO, e ? 0 : (rlim_t)g_rt.bound, e ? 0 : (rlim_t)g_rt.bound);
    }
    else
    {
        realtime_give_up();
        put_rlimit(RLIMIT_RTPRIO, 0, 0);
    }
    drop_capabilities();
}

/* the limits of the default set, as the document lists them */
static int list_limits(const options_t *o, int pin_option, const char *cpus)
{
    unsigned i;
    static const char *const NOT_APPLIED[] = { "tasks" };

    note_applied("wall-clock", "supervisor", "s", o->wall_s, 1, NULL);
    note_applied("cpu-time", "rlimit", "s", o->cpu_s, 1, NULL);
    /* the cgroup, else RLIMIT_DATA: a machine that gives no cgroup still has a limit, and the document says which and why */
    switch (probe_cgroup_open(&g_cgroup, o->cgroup_root, o->data_bytes))
    {
    case PROBE_CGROUP_OK:
        atexit(close_cgroup);
        note_applied("memory", "cgroup", "bytes", o->data_bytes, 1, NULL);
        break;
    case PROBE_CGROUP_ABSENT:
        note_applied("memory", "rlimit", "bytes", o->data_bytes, 1, NULL);
        note_unavailable("memory", LIMIT_CGROUP_ABSENT);
        break;
    default:
        note_applied("memory", "rlimit", "bytes", o->data_bytes, 1, NULL);
        note_unavailable("memory", LIMIT_CONTROLLER_NOT_DELEGATED);
    }
    note_applied("files", "rlimit", "count", o->files, 1, NULL);
    note_applied("file-size", "rlimit", "bytes", o->file_bytes, 1, NULL);
    note_applied("core-dump", "rlimit", "bytes", 0, 1, NULL);
    note_applied("rt-priority", "rlimit", NULL, g_rt.chosen > 0 ? g_rt.bound : 0, 1, NULL);
    note_applied("rt-time", "rlimit", "us", (long long)o->wall_s * 1000000, 1, NULL);
    if (g_lock.unbounded)
        note_applied("memory-lock", "rlimit", NULL, 0, 0, "unlimited");
    else
        note_applied("memory-lock", "rlimit", "bytes", (long long)g_lock.bound, 1, NULL);
    if (pin_option)
        note_applied("cpus", "affinity", NULL, 0, 0, cpus);
    note_applied("no-new-privs", "prctl", NULL, 0, 0, NULL);
    for (i = 0; i < sizeof(NOT_APPLIED) / sizeof(*NOT_APPLIED); i++)
        note_unavailable(NOT_APPLIED[i], LIMIT_NOT_IMPLEMENTED);
    for (i = 0; i < (unsigned)o->nrequire; i++)
    {
        int k, met = 0;

        for (k = 0; k < g_napplied; k++)
            if (!strcmp(g_applied[k].name, o->require[i]))
                met = 1;
        if (!met)
        {
            fprintf(stderr, RUNNER_NAME ": --require %s: the limit is not applied by this runner\n", o->require[i]);
            return -1;
        }
    }
    return 0;
}

/** --list-limits: the limits a run would apply on this machine, as the document lists them, one per line.
 * PRE: the options are there.
 * POST: 0, all printed; or 2, a required limit unavailable or stdout not writable. */
static int print_limits(const options_t *o, const char *cpus)
{
    int i, rc;

    OMXC_PRE(o != NULL);
    realtime_choose(o->quiet_machine);
    memlock_choose(o);
    if (list_limits(o, cpus != NULL, cpus) != 0)
        return 2;
    for (i = 0; i < g_napplied; i++)
    {
        const applied_t *ap = &g_applied[i];

        printf("%s\t%s", ap->name, ap->by);
        if (ap->has_value)
            printf("\t%lld%s%s", ap->value, ap->unit ? " " : "", ap->unit ? ap->unit : "");
        else if (ap->str[0])
            printf("\t%s", ap->str);
        printf("\n");
    }
    for (i = 0; i < g_nunavailable; i++)
        printf("%s\tunavailable\t%s\n", g_unavailable[i].name, g_unavailable[i].code);
    printf("realtime\t%s\t%d of %d%s%s\n", g_rt.granted_by, g_rt.chosen, g_rt.requested, g_rt.reason[0] ? "\t" : "", g_rt.reason);
    printf("lock-preload\t%s%s%s\n", g_lock.asked ? "asked" : "not asked", g_lock.reason[0] ? "\t" : "", g_lock.reason);
    rc = fflush(stdout) == 0 ? 0 : 2;
    OMXC_POST(rc == 0 || rc == 2);
    return rc;
}

/* ---------------------------------------------------------------- the run */

typedef struct
{
    pid_t pid;
    int out_fd, steps_fd;
    sb_t out, steps;
    int out_eof, steps_eof;
    int out_over, steps_over; /* the child wrote more than the runner keeps of that stream: what was kept is cut */
    int status, exited;
    int killed_by_deadline, cancelled;
    int leftovers;
    int protocol_error;
    int records; /* step records the child wrote on fd 3: when it wrote any, its line adds none */
    long started_ms;
    int measuring; /* the measured child: real-time priority, the lock preload, and the kernel asked after the exec */
} run_t;

static void set_nonblock(int fd)
{
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
}

/* what the child wrote on `fd` so far, kept in `b` up to `max` bytes; past that the stream is still drained, so the child
 * never blocks on it, and *over says that `b` is cut */
static void pump(int *fd, int *eof, sb_t *b, size_t max, int *over)
{
    char buf[8192];

    while (*fd >= 0 && !*eof)
    {
        ssize_t n = read(*fd, buf, sizeof(buf));

        if (n > 0)
        {
            if (!*over && b->len + (size_t)n <= max)
                sb_put(b, buf, (size_t)n);
            else
                *over = 1;
            continue;
        }
        if (n == 0)
            *eof = 1;
        break;
    }
}

/* the child's step records: lines of JSON on fd 3; one outside the grammar ends the run with probe.child-protocol */
static void take_step_records(run_t *r)
{
    char *line = r->steps.s, *end;
    size_t used = 0;

    // a record that never ends within LINE_MAX_BYTES is outside the grammar, and the bytes past it were not kept
    if (r->steps_over)
        r->protocol_error = 1;
    if (line == NULL)
        return;
    while ((end = memchr(line, '\n', r->steps.len - used)))
    {
        cJSON *n;
        const char *name, *outcome;
        double rate = 0, quantum = 0, elapsed = 0, from_rate = 0;

        *end = '\0';
        n = *line ? jparse(line) : NULL;
        name = jstr(n, "step");
        outcome = jstr(n, "outcome");
        name = name ? child_step(name) : NULL;
        outcome = outcome ? child_outcome(outcome) : NULL;
        if (n == NULL || !cJSON_IsObject(n) || name == NULL || outcome == NULL)
            r->protocol_error = 1;
        else
        {
            step_t *s;

            jnum(n, "rate", &rate);
            jnum(n, "quantum", &quantum);
            jnum(n, "elapsedMs", &elapsed);
            jnum(n, "fromRate", &from_rate);
            s = add_step(name, outcome, (long)elapsed);
            r->records++;
            s->rate = (long)rate;
            s->quantum = (long)quantum;
            s->from_rate = (long)from_rate;
            if (jstr(n, "detail"))
                set_detail(s, "%s", jstr(n, "detail"));
        }
        used += (size_t)(end - line) + 1;
        line = end + 1;
    }
    memmove(r->steps.s, r->steps.s + used, r->steps.len - used);
    r->steps.len -= used;
    r->steps.s[r->steps.len] = '\0';
}

/* clap-qualify's arguments: the rates, the block, the offer, the notes an instrument holds, the file and the id */
static void clap_argv(const options_t *o, char **argv)
{
    int argc = 0;

    argv[argc++] = (char *)o->child;
    argv[argc++] = "--rates";
    argv[argc++] = (char *)o->rates;
    {
        static char block[32], blocks[32];

        snprintf(block, sizeof(block), "%u", o->quantum);
        argv[argc++] = "--block";
        argv[argc++] = block;
        if (o->blocks)
        {
            snprintf(blocks, sizeof(blocks), "%u", o->blocks);
            argv[argc++] = "--blocks";
            argv[argc++] = blocks;
        }
    }
    if (o->offer)
    {
        argv[argc++] = "--offer";
        argv[argc++] = (char *)o->offer;
    }
    {
        static char notes[32], hold[32];

        if (o->probe_notes)
        {
            snprintf(notes, sizeof(notes), "%u", o->probe_notes);
            argv[argc++] = "--probe-notes";
            argv[argc++] = notes;
        }
        if (o->hold)
        {
            snprintf(hold, sizeof(hold), "%u", o->hold);
            argv[argc++] = "--hold";
            argv[argc++] = hold;
        }
    }
    argv[argc++] = (char *)o->plugin;
    if (o->id)
        argv[argc++] = (char *)o->id;
    argv[argc] = NULL;
}

/* how long the runner waits for its own stop after its child died of one */
#define STOP_REACHES_ALL_MS 500

/** Whether the run was stopped and not ended by the plugin. A service manager sends its stop to every process of a service,
 * so the child may die of it before the runner reads its own: a child dead of SIGTERM or SIGINT waits up to
 * STOP_REACHES_ALL_MS for that. A child that ended well before the stop keeps its result.
 * PRE: r is not NULL, r->status is the child's when r->exited. POST: 1 only when the runner itself was told to stop. */
static int stopped_with_child(const run_t *r)
{
    long until = now_ms() + STOP_REACHES_ALL_MS;
    int stopped;

    OMXC_PRE(r != NULL);
    if (r->exited && WIFSIGNALED(r->status) && (WTERMSIG(r->status) == SIGTERM || WTERMSIG(r->status) == SIGINT))
        while (!g_cancel && now_ms() < until)
            usleep(5000);
    stopped = g_cancel && !(r->exited && WIFEXITED(r->status) && WEXITSTATUS(r->status) == 0);
    OMXC_POST(!stopped || g_cancel);
    return stopped;
}

/** Runs the child `argv` under the limits, until it ends, the runner is stopped or `deadline` (ms of now_ms) passes; its log
 * is appended to.
 * PRE: o, argv, pinned and r are not NULL, argv names a program.
 * POST: the child has ended and is reaped (r->exited), r->status is its end, what it left behind was sent a SIGKILL. */
static void run_child(const options_t *o, char **argv, const cpu_set_t *pinned, int pin_option, run_t *r, long deadline)
{
    int out_pipe[2], steps_pipe[2], status_pipe[2], rt_pipe[2] = { -1, -1 }, lock_pipe[2] = { -1, -1 };
    int devnull;
    int log_fd = -1;

    OMXC_PRE(o != NULL && argv != NULL && argv[0] != NULL && pinned != NULL && r != NULL);
    if (pipe2(out_pipe, O_CLOEXEC) || pipe2(steps_pipe, O_CLOEXEC) || pipe2(status_pipe, O_CLOEXEC))
    {
        perror("pipe");
        exit(2);
    }
    if (r->measuring && (pipe2(rt_pipe, O_CLOEXEC) || pipe2(lock_pipe, O_CLOEXEC)))
    {
        perror("pipe");
        exit(2);
    }
    if (o->log)
        log_fd = open(o->log, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);

    r->started_ms = now_ms();
    r->pid = fork();
    if (r->pid < 0)
    {
        perror("fork");
        exit(2);
    }
    if (r->pid == 0)
    {
        devnull = open("/dev/null", O_RDONLY);
        dup2(devnull, 0);
        dup2(out_pipe[1], 1);
        dup2(log_fd >= 0 ? log_fd : open("/dev/null", O_WRONLY), 2);
        if (steps_pipe[1] != 3)
            dup2(steps_pipe[1], 3);
        fcntl(3, F_SETFD, 0);
        /* the lock preload's report, on the descriptor its variable names */
        if (r->measuring && g_lock.asked)
        {
            if (lock_pipe[1] != PROBE_LOCK_FD)
                dup2(lock_pipe[1], PROBE_LOCK_FD);
            fcntl(PROBE_LOCK_FD, F_SETFD, 0);
        }
        close(status_pipe[0]);
        apply_limits(o, pinned, pin_option, r->measuring, rt_pipe[1]);
        /* confined as a daemon worker is (#61), keeping the step records, the lock report and the exec-failure pipe */
        {
            int keep[3], nkeep = 0;

            keep[nkeep++] = 3;
            if (r->measuring && g_lock.asked)
                keep[nkeep++] = PROBE_LOCK_FD;
            keep[nkeep++] = status_pipe[1];
            if (proc_confine(keep, nkeep) != 0)
                _exit(120);
        }
        execvp(o->child, argv);
        {
            int e = errno;

            if (write(status_pipe[1], &e, sizeof(e)) < 0)
                _exit(127);
        }
        _exit(127);
    }
    close(out_pipe[1]);
    close(steps_pipe[1]);
    close(status_pipe[1]);
    if (r->measuring)
    {
        int e;

        close(rt_pipe[1]);
        close(lock_pipe[1]);
        /* read once the child is gone: whatever the preload wrote is there, and a descendant never makes it wait */
        set_nonblock(lock_pipe[0]);
        g_rt.ran = 1;
        /* the child writes before its exec, or exits before it */
        if (g_rt.chosen > 0 && read(rt_pipe[0], &e, sizeof(e)) == (ssize_t)sizeof(e))
            g_rt.refused = e;
        close(rt_pipe[0]);
    }
    if (log_fd >= 0)
        close(log_fd);
    r->out_fd = out_pipe[0];
    r->steps_fd = steps_pipe[0];
    set_nonblock(r->out_fd);
    set_nonblock(r->steps_fd);
    {
        int e = 0;

        if (read(status_pipe[0], &e, sizeof(e)) == (ssize_t)sizeof(e))
        {
            fprintf(stderr, RUNNER_NAME ": cannot run %s: %s\n", o->child, strerror(e));
            waitpid(r->pid, NULL, 0);
            exit(2);
        }
        close(status_pipe[0]);
    }
    /* the exec is done: what the kernel says the measured child runs at (a child already dead is not yet reaped) */
    if (r->measuring)
    {
        struct sched_param sp;
        int policy = sched_getscheduler(r->pid);

        if (policy >= 0 && sched_getparam(r->pid, &sp) == 0)
        {
            g_rt.observed = 1;
            g_rt.policy = policy & ~SCHED_RESET_ON_FORK;
            g_rt.priority = sp.sched_priority;
        }
        capabilities_observe(r->pid);
    }

    while (!r->exited)
    {
        struct pollfd p[2];
        int np = 0, rc;
        long left = deadline - now_ms();
        pid_t w;

        if (g_cancel)
        {
            r->cancelled = 1;
            break;
        }
        if (left <= 0)
        {
            r->killed_by_deadline = 1;
            break;
        }
        if (!r->out_eof)
            p[np].fd = r->out_fd, p[np++].events = POLLIN;
        if (!r->steps_eof)
            p[np].fd = r->steps_fd, p[np++].events = POLLIN;
        rc = poll(p, (nfds_t)np, np ? (int)(left < 50 ? left : 50) : 20);
        (void)rc;
        pump(&r->out_fd, &r->out_eof, &r->out, OUT_MAX_BYTES, &r->out_over);
        pump(&r->steps_fd, &r->steps_eof, &r->steps, LINE_MAX_BYTES, &r->steps_over);
        take_step_records(r);
        w = waitpid(r->pid, &r->status, WNOHANG);
        if (w == r->pid)
            r->exited = 1;
    }
    if (stopped_with_child(r))
        r->cancelled = 1;
    if (!r->exited)
    {
        /* the deadline or a cancel: the tree gets a SIGTERM, then after the grace a SIGKILL */
        long end;

        kill_tree(r->pid, SIGTERM);
        end = now_ms() + o->grace_ms;
        while (now_ms() < end && waitpid(r->pid, &r->status, WNOHANG) != r->pid)
            usleep(5000);
        if (waitpid(r->pid, &r->status, WNOHANG) == r->pid || kill(r->pid, 0) != 0)
            r->exited = 1;
        if (!r->exited)
        {
            kill_tree(r->pid, SIGKILL);
            waitpid(r->pid, &r->status, 0);
            r->exited = 1;
        }
    }
    pump(&r->out_fd, &r->out_eof, &r->out, OUT_MAX_BYTES, &r->out_over);
    pump(&r->steps_fd, &r->steps_eof, &r->steps, LINE_MAX_BYTES, &r->steps_over);
    take_step_records(r);
    /* whatever the plugin left behind goes now, in its own session or not */
    {
        int pass;

        for (pass = 0; pass < 10; pass++)
        {
            int n = kill_tree(r->pid, SIGKILL);

            if (n == 0)
                break;
            if (pass == 0)
                r->leftovers = n;
            reap_all(50);
        }
        reap_all(200);
    }
    pump(&r->out_fd, &r->out_eof, &r->out, OUT_MAX_BYTES, &r->out_over);
    close(r->out_fd);
    close(r->steps_fd);
    if (r->measuring)
    {
        g_lock.reported = read(lock_pipe[0], &g_lock.report, sizeof(g_lock.report)) == (ssize_t)sizeof(g_lock.report);
        close(lock_pipe[0]);
    }
    OMXC_POST(r->exited);
}

/* ---------------------------------------------------------------- the document */

static void iso_time(time_t t, char *out, size_t size)
{
    struct tm tm;
    char zone[16];

    localtime_r(&t, &tm);
    strftime(out, size, "%Y-%m-%dT%H:%M:%S", &tm);
    strftime(zone, sizeof(zone), "%z", &tm);
    snprintf(out + strlen(out), size - strlen(out), "%.3s:%.2s", zone, zone + 3);
}

/* what the runner was asked to run (run.request): the rates in the order the child was given them, the quantum and the
 * blocks. A crash that a later rate set off is only replayed by the same sequence (lsp-plugins 1.2.26 dies at 44100 Hz
 * after the sequence 44100,48000,96000,192000 and not after 192000,44100 alone, 2026-12-10), so this, with the plugin's
 * file and id, is the reproducer. An LV2 run measures one rate, `lv2_rate`. */
static void put_request(sb_t *b, const options_t *o, long lv2_rate)
{
    const char *p = o->rates;
    int first = 1;

    sb_printf(b, ",\n    \"request\": {\"rates\": [");
    if (lv2_rate > 0)
        sb_printf(b, "%ld", lv2_rate);
    else
        while (p && *p)
        {
            char *end;
            long v = strtol(p, &end, 10);

            if (end == p)
                break;
            sb_printf(b, "%s%ld", first ? "" : ", ", v);
            first = 0;
            p = *end == ',' ? end + 1 : end;
        }
    sb_printf(b, "], \"quantum\": %u", o->quantum);
    if (o->blocks)
        sb_printf(b, ", \"blocks\": %u", o->blocks);
    sb_printf(b, "}");
}

static void put_step(sb_t *b, const step_t *s)
{
    sb_printf(b, "{\"step\": \"%s\"", s->step);
    if (s->rate)
        sb_printf(b, ", \"rate\": %ld", s->rate);
    if (s->from_rate)
        sb_printf(b, ", \"fromRate\": %ld", s->from_rate);
    if (s->quantum)
        sb_printf(b, ", \"quantum\": %ld", s->quantum);
    sb_printf(b, ", \"outcome\": \"%s\", \"elapsedMs\": %ld", s->outcome, s->elapsed_ms);
    if (s->signal[0])
        sb_printf(b, ", \"signal\": \"%s\"", s->signal);
    if (s->exit_status >= 0)
        sb_printf(b, ", \"exitStatus\": %d", s->exit_status);
    if (s->hosting_code[0])
        sb_printf(b, ", \"hostingCode\": \"%s\"", s->hosting_code);
    if (s->detail[0])
    {
        sb_printf(b, ", \"detail\": ");
        sb_str(b, s->detail);
    }
    sb_printf(b, "}");
}

static int outcome_ok(const char *code)
{
    return !strcmp(code, OUT(OK)) || !strcmp(code, OUT(NOT_ATTEMPTED));
}

/* how the child ended, as the step `name`: its outcome, and whether the run may still be complete */
static const char *child_end(const char *name, const options_t *o, const run_t *r, int *complete)
{
    {
        const char *code = OUT(OK);
        step_t *s = add_step(name, OUT(OK), now_ms() - r->started_ms);

        if (r->protocol_error)
            code = OUT(CHILD_PROTOCOL);
        else if (r->cancelled)
            code = OUT(CANCELLED);
        else if (r->killed_by_deadline)
            code = OUT(TIMEOUT);
        else if (WIFSIGNALED(r->status))
        {
            int sig = WTERMSIG(r->status);

            snprintf(s->signal, sizeof(s->signal), "%s", probe_signal_word(&g_probe, sig));
            code = sig == SIGXCPU ? OUT(CPU_LIMIT) : sig == SIGXFSZ ? OUT(OUTPUT_LIMIT) : sig == SIGSYS ? OUT(SANDBOX_DENIED) : OUT(CRASHED);
        }
        else if (WIFEXITED(r->status))
        {
            s->exit_status = WEXITSTATUS(r->status);
            if (s->exit_status == 120)
            {
                code = OUT(ERROR);
                set_detail(s, "a limit could not be applied in the child");
            }
            else if (s->exit_status != 0 && r->out.len == 0)
                code = OUT(ERROR);
        }
        /* the kernel's count, not the signal: a plugin killed at the limit dies of the same SIGKILL as any other */
        if (r->measuring && !r->killed_by_deadline && !r->cancelled && probe_cgroup_oom_kills(&g_cgroup) > 0)
        {
            code = OUT(MEMORY_LIMIT);
            set_detail(s, "the memory limit of %lld bytes was hit; the kernel killed the process tree", o->data_bytes);
        }
        s->outcome = code;
        if (r->killed_by_deadline)
            set_detail(s, "the wall clock of %ld s passed; the process tree was killed", o->wall_s);
        if (r->cancelled)
            set_detail(s, "the runner was told to stop; the process tree was killed");
        if (r->leftovers && !s->detail[0])
            set_detail(s, "%d process(es) left behind were killed", r->leftovers);
        else if (r->leftovers)
            snprintf(s->detail + strlen(s->detail), sizeof(s->detail) - strlen(s->detail), "; %d process(es) left behind were killed", r->leftovers);
        /* a crash keeps the steps before it; the run is complete only when the child finished */
        *complete = !strcmp(code, OUT(OK)) && WIFEXITED(r->status);
        return code;
    }
}

/* an LV2 plugin is named lv2:<uri>, and measured by plugin-qualify's lv2_measure, looked up where plugin-qualify installs
 * it; plugin-qualify is no dependency of this package (it builds against it), so the program is looked for at run time */
#define PROBE_LV2_CHILD "/usr/libexec/plugin-qualify/lv2_measure"
/* both measurements run as plugin-qualify runs them: under its allocation-and-syscall interposer, the file of this name
 * beside the child (none beside it: rtSafety says interposer false, and the rt-safety step says why); an LV2 one also
 * under the noise stimulus */
#define PROBE_INTERPOSER "rt_interpose.so"
#define PROBE_LV2_STIMULUS_ENV "OMX_STIM"
#define PROBE_LV2_STIMULUS "noise"

/* the interposer preloaded into the measuring child, or empty; when empty, why none was */
static char g_interposer[PATH_MAX];
static char g_no_interposer[PATH_MAX + 128];

/* the interposer beside `child`, the child found as execvp finds it (a bare name on PATH): 1 with g_interposer its path,
 * else 0 with g_no_interposer saying where none was found */
static int interposer_beside(const char *child)
{
    char dir[PATH_MAX];
    const char *slash = strrchr(child, '/');

    g_interposer[0] = '\0';
    if (slash)
        snprintf(dir, sizeof(dir), "%.*s", (int)(slash - child), child);
    else
    {
        const char *path = getenv("PATH"), *p;
        int found = 0;

        for (p = path ? path : ""; !found && *p;)
        {
            size_t n = strcspn(p, ":");
            char exe[PATH_MAX];

            snprintf(dir, sizeof(dir), "%.*s", (int)(n ? n : 1), n ? p : ".");
            snprintf(exe, sizeof(exe), "%s/%s", dir, child);
            found = access(exe, X_OK) == 0;
            p += n + (p[n] == ':');
        }
        if (!found)
        {
            snprintf(g_no_interposer, sizeof(g_no_interposer), "%s is not on PATH, so no " PROBE_INTERPOSER " beside it was preloaded", child);
            return 0;
        }
    }
    snprintf(g_interposer, sizeof(g_interposer), "%s/" PROBE_INTERPOSER, dir);
    if (access(g_interposer, R_OK) == 0)
        return 1;
    snprintf(g_no_interposer, sizeof(g_no_interposer), "no " PROBE_INTERPOSER " beside the child in %s", dir[0] ? dir : "/");
    g_interposer[0] = '\0';
    return 0;
}

/* The measured child gets the interposer and the lock preload, and nothing else: a preload the runner was started with (another malloc
 * interposer would hide the allocations) is dropped for the measurement, the record says so, and the runner's own
 * LD_PRELOAD is put back after the child */
static int g_had_preload;
static char g_saved_preload[PATH_MAX * 4];
static char g_dropped_preload[PATH_MAX * 4];

static void preload_for_measurement(const char *child)
{
    const char *was = getenv("LD_PRELOAD");

    char both[PATH_MAX * 2 + 2];

    g_had_preload = was != NULL;
    snprintf(g_saved_preload, sizeof(g_saved_preload), "%s", was ? was : "");
    g_dropped_preload[0] = '\0';
    interposer_beside(child);
    /* beside the interposer, the runner's own lock preload, which interposes nothing */
    snprintf(both, sizeof(both), "%s%s%s", g_interposer, g_interposer[0] && g_lock.asked ? ":" : "",
             g_lock.asked ? g_lock_preload : "");
    if (both[0])
        setenv("LD_PRELOAD", both, 1);
    else
        unsetenv("LD_PRELOAD");
    if (g_lock.asked)
    {
        char fd[16];

        snprintf(fd, sizeof(fd), "%d", PROBE_LOCK_FD);
        setenv(PROBE_LOCK_FD_ENV, fd, 1);
    }
    /* what the runner had and the child does not get is dropped */
    if (g_saved_preload[0] && strcmp(g_saved_preload, g_interposer))
        snprintf(g_dropped_preload, sizeof(g_dropped_preload), "%s", g_saved_preload);
}

static void preload_restore(void)
{
    unsetenv(PROBE_LOCK_FD_ENV);
    if (g_had_preload)
        setenv("LD_PRELOAD", g_saved_preload, 1);
    else
        unsetenv("LD_PRELOAD");
}

/* an rt-safety detail, with the preload that was dropped for the measurement when there was one */
static const char *with_dropped(const char *text)
{
    static char out[512];

    if (!g_dropped_preload[0])
        return text;
    snprintf(out, sizeof(out), "%s; dropped LD_PRELOAD=%s for the measurement", text, g_dropped_preload);
    return out;
}

/* why a child's line says no interposer counted: none was found beside it, or the one preloaded did not load */
static const char *no_interposer_reason(void)
{
    static char text[PATH_MAX + 128];

    if (!g_interposer[0])
        return g_no_interposer[0] ? g_no_interposer : "no interposer was preloaded";
    snprintf(text, sizeof(text), "%s was preloaded and the child says no interposer was loaded", g_interposer);
    return text;
}

static cJSON *first_line(sb_t *out)
{
    if (out->len == 0)
        return NULL;
    out->s[strcspn(out->s, "\n")] = '\0';
    return jparse(out->s);
}

static int has_suffix(const char *s, const char *suffix)
{
    size_t n = strlen(s), m = strlen(suffix);

    return n >= m && !strcmp(s + n - m, suffix);
}

/* The percentile a prober's cost reports: the figures are read from the keys named for the 95th (nsPerSampleP95), so a
 * document that says another percentile is refused, never read as if it were the 95th. Returns the other percentile, or
 * 95 when the document says 95 or says none. */
static double cost_percentile_other(const cJSON *cost)
{
    double percentile;

    if (jnum(cost, "percentile", &percentile) && percentile != 95)
        return percentile;
    return 95;
}

/* the step that says why a run carries no cost: the prober reported a percentile this runner does not read */
static void add_cost_percentile_refusal(const cJSON *cost)
{
    step_t *s = add_step(STEP(COST), OUT(CHILD_PROTOCOL), 0);

    set_detail(s, "the child's cost percentile is %.9g; only 95 is read", cost_percentile_other(cost));
}

/* The step of a figure lv2_measure took at `rate` (its `latency` map, its cost's `perRate`): ok when the child measured
 * it, else not attempted, with the hosting code and the child's reason and words. A child whose line has no such map
 * is outside the child's protocol: a child-protocol step. */
static void add_lv2_figure_step(const char *name, const cJSON *map, long rate, unsigned quantum, const char *hosting_code)
{
    char key[24];
    const cJSON *at;
    double v;
    step_t *s;

    if (map == NULL)
    {
        s = add_step(name, OUT(CHILD_PROTOCOL), 0);
        set_detail(s, "the child's line holds no %s map", name);
        return;
    }
    snprintf(key, sizeof(key), "%ld", rate);
    at = jget(map, key);
    if (!strcmp(name, STEP(LATENCY)) ? jnum(at, "measuredFrames", &v) : jnum(at, "nsPerSampleMedian", &v))
        s = add_step(name, OUT(OK), 0);
    else
    {
        s = add_step(name, OUT(NOT_ATTEMPTED), 0);
        snprintf(s->hosting_code, sizeof(s->hosting_code), "%s", hosting_code);
        set_detail(s, "%s: %s", jstr(at, "unmeasuredReason") ? jstr(at, "unmeasuredReason") : "probe-error",
                   jstr(at, "unmeasuredDetail") ? jstr(at, "unmeasuredDetail") : "the child's line holds no figure at this rate");
    }
    s->rate = rate;
    s->quantum = quantum;
}

static void add_state_restore_step(const cJSON *sr, unsigned quantum);

/** lv2_measure's passes as today's LV2 hosting pass runs them: the pin (--pin, nothing instantiated), then one measurement
 * at `rate` in blocks of the run's quantum, PHD_PROBE_LV2_LIFECYCLES instantiate/destroy cycles and
 * PHD_PROBE_LV2_REPEATS swept rt-safety runs. Each pass is a child of its own under the same limits and the one wall
 * clock. 3 when no bundle holds the plugin (no document); else 0, with *library the pinned file that is the plugin's
 * library, NULL when nothing was pinned.
 * PRE: no argument is NULL and rate is over 0. POST: 3 and nothing measured, or 0 with *outcome a word of the format. */
static int run_lv2(const options_t *o, const char *uri, long rate, const cpu_set_t *pinned, int pin_option, long deadline, run_t *r,
                   cJSON **pin, cJSON **measure, const cJSON **library, const char **outcome, int *complete)
{
    char *argv[8], rate_s[24], block_s[24], cycles_s[24], repeats_s[24];
    const cJSON *integrity, *files;
    size_t k;

    OMXC_PRE(o && uri && rate > 0 && pinned && r && pin && measure && library && outcome && complete);
    argv[0] = (char *)o->child;
    argv[1] = "--pin";
    argv[2] = (char *)uri;
    argv[3] = NULL;
    run_child(o, argv, pinned, pin_option, r, deadline);
    *pin = first_line(&r->out);
    if (!r->killed_by_deadline && !r->cancelled && WIFEXITED(r->status) && WEXITSTATUS(r->status) == 3 &&
        !jbool(*pin, "found", 1))
    {
        fprintf(stderr, RUNNER_NAME ": %s%s: %s\n", LV2_PREFIX, uri, OUT(NOT_FOUND));
        return 3;
    }
    *outcome = child_end(STEP(HASH), o, r, complete);
    integrity = jget(*pin, "integrity");
    files = jget(integrity, "files");
    for (k = 0; files && cJSON_IsArray(files) && k < jcount(files); k++)
        if (jstr(jkid(files, k), "path") && !has_suffix(jstr(jkid(files, k), "path"), ".ttl"))
        {
            *library = jkid(files, k);
            break;
        }
    if (!strcmp(*outcome, OUT(OK)) && *library == NULL)
    {
        step_t *s = &g_steps[g_nsteps - 1];
        const char *reason = jstr(integrity, "unmeasuredReason"), *detail = jstr(integrity, "unmeasuredDetail");

        s->outcome = *outcome = reason && !strcmp(reason, "unpinnable") ? OUT(UNPINNABLE) : OUT(ERROR);
        set_detail(s, "%s", detail ? detail : "the child pinned no library of the plugin");
        *complete = 0;
    }
    if (strcmp(*outcome, OUT(OK)))
        return 0;

    snprintf(rate_s, sizeof(rate_s), "%ld", rate);
    snprintf(block_s, sizeof(block_s), "%u", o->quantum);
    snprintf(cycles_s, sizeof(cycles_s), "%d", PHD_PROBE_LV2_LIFECYCLES);
    snprintf(repeats_s, sizeof(repeats_s), "%d", PHD_PROBE_LV2_REPEATS);
    argv[1] = (char *)uri;
    argv[2] = rate_s;
    argv[3] = block_s;
    argv[4] = cycles_s;
    argv[5] = repeats_s;
    argv[6] = NULL;
    preload_for_measurement(o->child);
    setenv(PROBE_LV2_STIMULUS_ENV, PROBE_LV2_STIMULUS, 1);
    memset(r, 0, sizeof(*r));
    r->measuring = 1;
    run_child(o, argv, pinned, pin_option, r, deadline);
    preload_restore();
    *measure = first_line(&r->out);
    if (*measure && jbool(*measure, "instantiated", 0))
    {
        const cJSON *rt = jget(*measure, "rtSafety");
        step_t *s = add_step(STEP(INSTANTIATE), OUT(OK), 0);

        set_detail(s, "read from the child's line");
        s = add_step(STEP(RT_SAFETY), jbool(rt, "interposer", 0) ? OUT(OK) : OUT(NOT_ATTEMPTED), 0);
        s->rate = rate;
        s->quantum = o->quantum;
        set_detail(s, "%s", with_dropped(jbool(rt, "interposer", 0) ? "read from the child's line" : no_interposer_reason()));
        add_lv2_figure_step(STEP(LATENCY), jget(*measure, "latency"), rate, o->quantum, "hosting.latency.unmeasured");
        if (cost_percentile_other(jget(*measure, "cost")) != 95)
            add_cost_percentile_refusal(jget(*measure, "cost"));
        else
            add_lv2_figure_step(STEP(COST), jget(jget(*measure, "cost"), "perRate"), rate, o->quantum,
                                "hosting.cost.unmeasured-at-rate-and-quantum");
        add_state_restore_step(jget(*measure, "stateRestore"), o->quantum);
    }
    else if (*measure && jbool(*measure, "found", 0))
    {
        step_t *s = add_step(STEP(INSTANTIATE), OUT(REFUSED_INSTANTIATION), 0);

        set_detail(s, "the child could not instantiate the plugin");
    }
    *outcome = child_end(STEP(LIFECYCLE), o, r, complete);
    OMXC_POST(*outcome != NULL);
    return 0;
}

/* The step state-restore from the child's `stateRestore` (plugin-qualify's state-restore.h): a state saved with every
 * parameter away from its default, restored into a fresh instance at the same rate and at another, every parameter and a
 * short render compared. Its outcome is the child's word in the probe domain's: lost is probe.state-lost, a death in it
 * probe.crashed (the signal named), a child killed at its bound probe.timeout; the detail names the stage, what did not
 * come back and the one-line reproducer. A line with none, as a memory-only run prints, did not take the check; a word
 * outside the child's grammar is probe.child-protocol. */
static void add_state_restore_step(const cJSON *sr, unsigned quantum)
{
    static const struct
    {
        const char *word;
        int outcome;
    } OUTCOMES[] = {
        {"ok", PROBE_OUTCOME_OK},           {"lost", PROBE_OUTCOME_STATE_LOST},
        {"crashed", PROBE_OUTCOME_CRASHED}, {"timeout", PROBE_OUTCOME_TIMEOUT},
        {"not-attempted", PROBE_OUTCOME_NOT_ATTEMPTED},
    };
    const char *word = jstr(sr, "outcome"), *stage = jstr(sr, "stage"), *detail = jstr(sr, "detail"), *repro = jstr(sr, "reproducer");
    double rate = 0, stage_rate = 0, params = 0, properties = 0;
    step_t *s;
    size_t k;

    if (sr == NULL)
    {
        s = add_step(STEP(STATE_RESTORE), OUT(NOT_ATTEMPTED), 0);
        set_detail(s, "the child's line carries no state check");
        return;
    }
    for (k = 0; word && k < sizeof(OUTCOMES) / sizeof(*OUTCOMES); k++)
        if (!strcmp(word, OUTCOMES[k].word))
            break;
    if (word == NULL || k == sizeof(OUTCOMES) / sizeof(*OUTCOMES))
    {
        s = add_step(STEP(STATE_RESTORE), OUT(CHILD_PROTOCOL), 0);
        set_detail(s, "the child's state check ended in a word outside its grammar: %s", word ? word : "none");
        return;
    }
    s = add_step(STEP(STATE_RESTORE), g_probe.outcome[OUTCOMES[k].outcome], 0);
    jnum(sr, "rate", &rate);
    jnum(sr, "stageRate", &stage_rate);
    jnum(sr, "params", &params);
    jnum(sr, "properties", &properties);
    s->rate = (long)(stage_rate > 0 ? stage_rate : rate);
    s->quantum = quantum;
    if (OUTCOMES[k].outcome == PROBE_OUTCOME_CRASHED && jstr(sr, "signal"))
        snprintf(s->signal, sizeof(s->signal), "%s", jstr(sr, "signal"));
    if (OUTCOMES[k].outcome == PROBE_OUTCOME_OK)
        set_detail(s, "%.0f parameters and %.0f stored properties came back at both rates; render %s", params, properties,
                   jstr(sr, "render") ? jstr(sr, "render") : "not-compared");
    else if (OUTCOMES[k].outcome == PROBE_OUTCOME_NOT_ATTEMPTED)
        set_detail(s, "%s", detail ? detail : "the child did not take the state check");
    else
        set_detail(s, "%s: %s; reproducer: %s", stage ? stage : "unknown stage", detail ? detail : "no detail", repro ? repro : "none");
}

static void put_count(sb_t *b, const cJSON *o, const char *from, const char *to)
{
    double v;

    if (jnum(o, from, &v))
        sb_printf(b, ", \"%s\": %.0f", to, v);
}

/* the rt-safety arm's thread figures, as a point carries them (D20, #63): the threads the plugin started, and what other
 * threads did while the audio thread was armed, a figure and never a verdict; each only when the prober printed it whole */
static void put_thread_figures(sb_t *b, const cJSON *rt)
{
    const cJSON *other = jget(rt, "otherThreads");
    double a, l, s;

    put_count(b, rt, "ownThreads", "ownThreads");
    if (other && jnum(other, "allocationsInRun", &a) && jnum(other, "locksInRun", &l) && jnum(other, "syscallsInRun", &s))
        sb_printf(b, ", \"otherThreads\": {\"allocations\": %.0f, \"locks\": %.0f, \"syscalls\": %.0f}", a, l, s);
}

/* a prober's note sweep, as a point carries it: whether it applied, the dialect it played in, and what process() or run()
 * did while it played when the interposer counted; a sweep the interposer did not count carries no counts */
static void put_note_sweep(sb_t *b, const cJSON *ns)
{
    sb_printf(b, ", \"noteSweep\": {\"applicable\": %s", jbool(ns, "applicable", 0) ? "true" : "false");
    if (jstr(ns, "dialect"))
    {
        sb_printf(b, ", \"dialect\": ");
        sb_str(b, jstr(ns, "dialect"));
    }
    if (jbool(ns, "interposer", 0))
    {
        put_count(b, ns, "allocationsInRun", "allocations");
        put_count(b, ns, "locksInRun", "locks");
        put_count(b, ns, "syscallsInRun", "syscalls");
    }
    sb_printf(b, "}");
}

/* lv2_measure's measurement line: the grid point of its rate and block, with what run() did under the interposer, and
 * its note sweep, and the plugin's behaviour over the pass (lifecycles, threads, the features it requires); a
 * translation, no judgement */
static void put_cost(sb_t *b, const cJSON *cost, const char *rate);
static void put_memory(sb_t *b, const cJSON *cost, const char *rate);

static void put_lv2_measure(sb_t *b, const cJSON *m, long rate, unsigned quantum)
{
    const cJSON *rt = jget(m, "rtSafety"), *ev = jget(rt, "events"), *life = jget(m, "lifecycle"), *th = jget(m, "threads"),
                  *req = jget(m, "requiredFeatures");
    size_t k;

    char key[24];
    const cJSON *lat;
    double decl, meas;

    snprintf(key, sizeof(key), "%ld", rate);
    lat = jget(jget(m, "latency"), key);
    sb_printf(b, ",\n  \"grid\": [\n    {\"rate\": %ld, \"quantum\": %u, \"outcome\": \"%s\"", rate, quantum, OUT(OK));
    /* the figures under the CLAP point's field names: latency (declared, and measured by the impulse or from a note), cost.
     * A response that never came (an instrument whose note did not sound) has no measured figure; what the plugin
     * declares on its latency port is still its own figure, and is kept as such (declared-port), never as a measurement. */
    if (jnum(lat, "declaredFrames", &decl) && jnum(lat, "measuredFrames", &meas))
    {
        int from_note = jstr(lat, "from") && !strcmp(jstr(lat, "from"), "note");

        sb_printf(b, ", \"latency\": {\"declaredFrames\": %.0f, \"measuredFrames\": %.0f, \"method\": \"%s\"%s}", decl, meas,
                  from_note ? g_qw.note_onset : g_qw.impulse_onset,
                  from_note ? ", \"heard\": true" : "");
    }
    else if (jnum(lat, "declaredFrames", &decl) && jstr(lat, "declaredFrom") && !strcmp(jstr(lat, "declaredFrom"), "port"))
        sb_printf(b, ", \"latency\": {\"declaredFrames\": %.0f, \"method\": \"%s\"}", decl, g_qw.declared_port);
    put_cost(b, jget(m, "cost"), key);
    put_memory(b, jget(m, "cost"), key);
    if (rt)
    {
        sb_printf(b, ", \"rtSafety\": {\"interposer\": %s", jbool(rt, "interposer", 0) ? "true" : "false");
        sb_printf(b, ", \"swept\": %s, \"sweepApplicable\": %s", jbool(rt, "swept", 0) ? "true" : "false",
                  jbool(rt, "sweepApplicable", 0) ? "true" : "false");
        put_count(b, rt, "blocks", "blocks");
        put_count(b, rt, "allocationsInRun", "allocations");
        put_count(b, rt, "locksInRun", "locks");
        put_count(b, rt, "syscallsInRun", "syscalls");
        put_thread_figures(b, rt);
        if (ev && cJSON_IsArray(ev))
        {
            sb_printf(b, ", \"events\": [");
            for (k = 0; k < jcount(ev); k++)
            {
                char text[512];
                const char *kind = jstr(jkid(ev, k), "kind"), *module = jstr(jkid(ev, k), "module"), *symbol = jstr(jkid(ev, k), "symbol");

                snprintf(text, sizeof(text), "%s %s %s", kind ? kind : "?", module ? module : "?", symbol ? symbol : "?");
                sb_printf(b, "%s", k ? ", " : "");
                sb_str(b, text);
            }
            sb_printf(b, "]");
        }
        sb_printf(b, "}");
        if (jget(rt, "noteSweep"))
            put_note_sweep(b, jget(rt, "noteSweep"));
    }
    sb_printf(b, "}\n  ],\n  \"behaviour\": {");
    if (life)
    {
        double c = 0, i = 0, f = 0;

        jnum(life, "cycles", &c);
        jnum(life, "instantiated", &i);
        jnum(life, "failed", &f);
        sb_printf(b, "\"lifecycle\": {\"cycles\": %.0f, \"instantiated\": %.0f, \"failed\": %.0f}, ", c, i, f);
    }
    sb_printf(b, "\"threads\": {");
    {
        sb_t t = { 0 };

        put_count(&t, th, "before", "before");
        put_count(&t, th, "afterFirstInstantiate", "afterFirstInstantiate");
        put_count(&t, th, "afterAllFreed", "afterAllFreed");
        sb_printf(b, "%s", t.len > 2 ? t.s + 2 : "");
        free(t.s);
    }
    sb_printf(b, "}, \"features\": {\"required\": [");
    for (k = 0; req && cJSON_IsArray(req) && k < jcount(req); k++)
    {
        sb_printf(b, "%s", k ? ", " : "");
        sb_str(b, jkid(req, k)->valuestring ? jkid(req, k)->valuestring : "");
    }
    sb_printf(b, "]}}");
}

/* the cost at each count of notes the child held (`voiceCurve` of its rate: {held, nsPerSampleMedian, nsPerSampleP95}),
 * in the point's own shape; an entry that is not a whole count of at least one with its two figures is left out, and
 * none left means no curve */
static void put_voice_curve(sb_t *b, const cJSON *curve, double percentile)
{
    size_t taken = 0;
    double held, median, p95;

    if (!curve || !cJSON_IsArray(curve))
        return;
    for (size_t i = 0; i < jcount(curve); i++)
    {
        const cJSON *e = jkid(curve, i);

        if (!jnum(e, "held", &held) || held < 1 || held != (double)(long)held || !jnum(e, "nsPerSampleMedian", &median) ||
            !jnum(e, "nsPerSampleP95", &p95) || median < 0 || p95 < 0)
            continue;
        sb_printf(b, "%s{\"held\": %.0f, \"median\": %.9g, \"percentile\": {\"p\": %.9g, \"value\": %.9g}}",
                  taken++ ? ", " : ", \"voiceCurve\": [", held, median, percentile, p95);
    }
    if (taken)
        sb_printf(b, "]");
}

/* the cost arm's figures at one rate, as that rate's point carries them: nanoseconds per sample, and for an instrument
 * the notes it held and, when the child timed several counts, the cost at each (voiceCurve, plugin-qualification#203); a rate
 * the arm did not time (an unmeasuredReason in place of the figures) gets no cost, never a neighbour's */
static void put_cost(sb_t *b, const cJSON *cost, const char *rate)
{
    const cJSON *at = jget(jget(cost, "perRate"), rate), *voices = jget(at, "voices");
    double median, p95, min, max, blocks, warmup, percentile, held, capacity;

    if (!jnum(at, "nsPerSampleMedian", &median) || !jnum(at, "nsPerSampleP95", &p95) ||
        !jnum(at, "nsPerSampleMin", &min) || !jnum(at, "nsPerSampleMax", &max) || !jnum(at, "blocks", &blocks) ||
        !jnum(cost, "warmupBlocks", &warmup) || !jnum(cost, "percentile", &percentile) || percentile != 95)
        return;
    sb_printf(b, ", \"cost\": {\"unit\": \"nsPerSample\", \"median\": %.9g, \"percentile\": {\"p\": %.9g, \"value\": %.9g}, "
                 "\"min\": %.9g, \"max\": %.9g, \"blocks\": %.0f, \"warmupBlocks\": %.0f",
              median, percentile, p95, min, max, blocks, warmup);
    if (jnum(voices, "held", &held) && jstr(voices, "basis"))
    {
        sb_printf(b, ", \"voices\": {\"held\": %.0f, \"basis\": ", held);
        sb_str(b, jstr(voices, "basis"));
        if (jnum(voices, "capacity", &capacity))
            sb_printf(b, ", \"capacity\": %.0f", capacity);
        sb_printf(b, "}");
    }
    put_voice_curve(b, jget(at, "voiceCurve"), percentile);
    sb_printf(b, "}");
}

/* the footprint the child took at one rate, as that rate's point carries it: what the resident set grew by, in KB, at each
 * step of one instance's life; a figure it could not take stays out, and a reason says why when none could be */
static void put_memory(sb_t *b, const cJSON *cost, const char *rate)
{
    static const char *const FIGURES[] = { "afterInstantiateKb", "afterActivateKb", "atRestKb", "notesHeldKb", "secondInstanceKb" };
    const cJSON *mem = jget(jget(jget(cost, "perRate"), rate), "memory");
    const char *basis = jstr(mem, "basis"), *reason = jstr(mem, "unmeasuredReason"), *detail = jstr(mem, "unmeasuredDetail");
    const char *sep = "";
    size_t i;
    double v;

    if (!mem)
        return;
    sb_printf(b, ", \"memory\": {");
    for (i = 0; i < sizeof(FIGURES) / sizeof(*FIGURES); i++)
        if (jnum(mem, FIGURES[i], &v) && v >= 0)
        {
            sb_printf(b, "%s\"%s\": %.0f", sep, FIGURES[i], v);
            sep = ", ";
        }
    if (basis)
    {
        sb_printf(b, "%s\"basis\": ", sep);
        sb_str(b, basis);
        sep = ", ";
    }
    if (reason)
    {
        sb_printf(b, "%s\"unmeasuredReason\": ", sep);
        sb_str(b, reason);
        sep = ", ";
    }
    if (detail)
    {
        sb_printf(b, "%s\"unmeasuredDetail\": ", sep);
        sb_str(b, detail);
    }
    sb_printf(b, "}");
}

/* the rates a run measures at when it is given none: omx-dsp's ORACLE_FLOOR_RATES, every kernel oracle's floor */
static const unsigned g_floor_rates[] = OMX_ORACLE_FLOOR_RATES_INIT;

static const char *floor_rates(void)
{
    static char text[16 * sizeof(g_floor_rates) / sizeof(g_floor_rates[0])];
    size_t n, used = 0;

    for (n = 0; n < sizeof(g_floor_rates) / sizeof(g_floor_rates[0]) && used < sizeof(text); n++)
        used += snprintf(text + used, sizeof(text) - used, "%s%u", n ? "," : "", g_floor_rates[n]);
    return text;
}

static const char *base_name(const char *path)
{
    const char *s = strrchr(path, '/');

    return s ? s + 1 : path;
}

/* ---------------------------------------------------------------- describe */

#ifndef PROBE_CONTRACTDIR
#define PROBE_CONTRACTDIR "/usr/share/omx-contract/contract.d"
#endif
#define DESCRIBE_CHILD "omx-clap-scan"
#ifndef PROBE_PROTOCOL_DOC
#define PROBE_PROTOCOL_DOC "/usr/share/plugin-hostd/probe-protocol.json"
#endif

static int read_file(const char *path, sb_t *b)
{
    char buf[65536];
    ssize_t n;
    int fd = open(path, O_RDONLY | O_CLOEXEC);

    if (fd < 0)
        return -1;
    while ((n = read(fd, buf, sizeof(buf))) > 0)
        sb_put(b, buf, (size_t)n);
    close(fd);
    if (b->s == NULL)
        sb_put(b, "", 0);
    return n < 0 ? -1 : 0;
}

/* plugin-hostd#414: the file of a clap:<path>#<id> uri as the child opens it. The uri writes its file name
 * percent-encoded ("Surge XT.clap" is Surge%20XT.clap, PHD_PIN_PATH_ESCAPE) and the child opens files, so it is given the
 * file's own name, decoded once, here where the uri is read, as the daemon's worker word is (formats.c).
 * Pre: target is a clap target describe_format() accepted (clap:<path>#<id>, both non-empty).
 * Post: 0 and out holds the decoded path, with the uri's prefix and #<id> around it when as_uri; -1 when the path is not
 * percent-encoded or out cannot hold it, why then naming it. */
static int clap_child_target(const char *target, int as_uri, char *out, size_t size, char *why, size_t why_size)
{
    char path[PATH_MAX];
    const char *id;

    /* the address read by the protocol's codec: the path decoded, the id after the last '#' */
    if (phd_clap_address_parse(target, path, sizeof(path), &id) != 0)
    {
        snprintf(why, why_size, "the path of %s is not percent-encoded, or longer than %d bytes", target, PATH_MAX - 1);
        return -1;
    }
    if ((as_uri ? phd_clap_address_plain(target, out, size) : (snprintf(out, size, "%s", path) >= (int)size ? -1 : 0)) != 0)
    {
        snprintf(why, why_size, "the decoded path of %s is too long", target);
        return -1;
    }
    return 0;
}

/* A clap: target the protocol's codec does not read (describe_format() NULL): a refusal that names it, exit 2, never the
 * bare usage text, since the target is the one argument and the user asks why it is not taken.
 * PRE: verb and target are not NULL.
 * POST: 1 with one line on stderr naming verb and target when target starts with clap: and describe_format(target) is NULL;
 *       0 with nothing written otherwise. */
static int clap_target_refused(const char *verb, const char *target)
{
    OMXC_PRE(verb != NULL && target != NULL);
    if (strncmp(target, PHD_CLAP_URI_PREFIX, strlen(PHD_CLAP_URI_PREFIX)) != 0 || describe_format(target) != NULL)
        return 0;
    fprintf(stderr, RUNNER_NAME ": %s: %s: not a clap:<path>#<id> address: its path is not percent-encoded, or it names "
                    "no id\n", verb, target);
    return 1;
}

/** The scanner by the two words it prints as the preamble of its --json run, read from it over an empty folder: what a
 * descriptor of its scan carries as `scan` (omx-contract docs/descriptors.md). It runs under the runner's limits.
 * PRE: o and scan are not NULL, and scan is empty.
 * POST: 0 with the JSON object of the two words in scan; -1 with nothing in it, when the program prints none or could not
 *       run. */
static int scanner_words(const options_t *o, sb_t *scan)
{
    char dir[PATH_MAX];
    const char *tmp = getenv("TMPDIR"), *name, *version;
    char *argv[] = { (char *)o->child, "--json", dir, NULL };
    cpu_set_t none;
    cJSON *doc;
    run_t r;

    OMXC_PRE(o != NULL && scan != NULL && scan->len == 0);
    if (snprintf(dir, sizeof(dir), "%s/" RUNNER_NAME ".XXXXXX", tmp && *tmp ? tmp : "/tmp") >= (int)sizeof(dir) ||
        mkdtemp(dir) == NULL)
        return -1;
    CPU_ZERO(&none);
    memset(&r, 0, sizeof(r));
    run_child(o, argv, &none, 0, &r, now_ms() + o->wall_s * 1000);
    rmdir(dir);
    doc = r.killed_by_deadline || r.cancelled || r.out_over || r.out.s == NULL ? NULL : jparse(r.out.s);
    name = jstr(doc, "scanner");
    version = jstr(doc, "version");
    if (name && *name && version && *version)
    {
        sb_printf(scan, "{\"scanner\": ");
        sb_str(scan, name);
        sb_printf(scan, ", \"version\": ");
        sb_str(scan, version);
        sb_printf(scan, "}");
    }
    cJSON_Delete(doc);
    free(r.out.s);
    OMXC_POST(scan->len == 0 || scan->s[scan->len - 1] == '}');
    return scan->len ? 0 : -1;
}

/** plugin-hostd-probe describe --scanner: the installed scanner's two words, which a reader of descriptors holds beside their
 * `scan`.
 * PRE: o names the child.
 * POST: 0 with the object on stdout, or 3 with the reason on stderr. */
static int describe_scanner_main(const options_t *o)
{
    sb_t scan = { 0 };
    int rc = 0;

    OMXC_PRE(o != NULL && o->child != NULL);
    signal(SIGPIPE, SIG_IGN);
    prctl(PR_SET_CHILD_SUBREAPER, 1);
    if (scanner_words(o, &scan) != 0)
    {
        fprintf(stderr, RUNNER_NAME ": describe: %s --json does not say which scanner it is\n", o->child);
        rc = 3;
    }
    else if (puts(scan.s) == EOF || fflush(stdout) != 0)
        rc = 3;
    free(scan.s);
    OMXC_POST(rc == 0 || rc == 3);
    return rc;
}

/** plugin-hostd-probe describe: the field dump of a plugin, made by omx-clap-scan --fields in a child under the runner's
 * limits or read from a recorded dump, through its format's table (docs/formats.md#the-descriptor-describe-writes): the
 * --table given, else omx-clap's domain omx-clap/<format> where omx-clap-contract installs it.
 * PRE: argc >= 2 and argv holds argc arguments, the program and the verb first.
 * POST: 0 with the descriptor (or its pages) written to stdout; 2, 3 or 78 with the reason on stderr. */
static int describe_main(int argc, char **argv)
{
    options_t o = { .child = DESCRIBE_CHILD, .wall_s = 60, .cpu_s = 50, .files = 256, .data_bytes = 4LL << 30,
                    .file_bytes = 64LL << 20, .grace_ms = 300 };
    const char *table = NULL, *fields = NULL, *contract_dir = NULL, *target, *format;
    char path[PATH_MAX], roles_dir[PATH_MAX], owner_dirs[2 * PATH_MAX + 2], why[512];
    sb_t table_text = { 0 }, dump = { 0 }, out = { 0 }, scan = { 0 };
    int a, pages = 0, scanner = 0;

    OMXC_PRE(argc >= 2 && argv != NULL);
    for (a = 2; a < argc && argv[a][0] == '-';)
    {
        if (!strcmp(argv[a], "--pages") || !strcmp(argv[a], "--scanner"))
        {
            pages |= !strcmp(argv[a], "--pages");
            scanner |= !strcmp(argv[a], "--scanner");
            a += 1;
            continue;
        }
        if (a + 1 >= argc)
            break;
        if (!strcmp(argv[a], "--table")) table = argv[a + 1];
        else if (!strcmp(argv[a], "--fields-from")) fields = argv[a + 1];
        else if (!strcmp(argv[a], "--contract-dir")) contract_dir = argv[a + 1];
        else if (!strcmp(argv[a], "--child")) o.child = argv[a + 1];
        else if (!strcmp(argv[a], "--log")) o.log = argv[a + 1];
        else if (!strcmp(argv[a], "--wall-s")) o.wall_s = atol(argv[a + 1]);
        else
            break;
        a += 2;
    }
    if (scanner && a == argc && o.wall_s > 0)
        return describe_scanner_main(&o);
    if (a + 1 == argc && argv[a][0] != '-' && clap_target_refused("describe", argv[a]))
        return 2;
    if (scanner || a + 1 != argc || argv[a][0] == '-' || (format = describe_format(argv[a])) == NULL || o.wall_s <= 0)
    {
        fprintf(stderr, "usage: " RUNNER_NAME " describe [options] clap:<path>#<id> | lv2:<uri>\n"
                        "       " RUNNER_NAME " describe [--child PROGRAM] --scanner\n"
                        "  --table FILE         the format's table (default " PROBE_CONTRACTDIR
                        "/omx-clap/<format>/<format>.json)\n"
                        "  --fields-from FILE   a recorded field dump, in place of running the child\n"
                        "  --contract-dir DIR   the contract directory whose role tables give a CLAP control its\n"
                        "                       meaning, and whose format owners' domains give a unit or a\n"
                        "                       designation its standard word (default $OMX_CONTRACT_PATH, else\n"
                        "                       " PROBE_CONTRACTDIR "; an owner's domain it lacks is read from there)\n"
                        "  --child PROGRAM      the program that writes the dump (default " DESCRIBE_CHILD ")\n"
                        "  --log FILE           the child's stderr (default discarded)\n"
                        "  --wall-s N           the child's wall clock (default 60)\n"
                        "  --pages              the pages of the descriptor's controls, not the descriptor "
                        "(docs/formats.md#the-pages-describe-pages-writes)\n"
                        "  --scanner            the name and the version of the scanner, as a descriptor of its scan carries\n"
                        "                       them, and no plugin\n");
        return 2;
    }
    target = argv[a];
    {
        char why[512];

        /* the scopes of a dump are the scan domain's words, read at start-up as the machine and probe domains are: a domain
         * that is absent, invalid, too old or short of a scope ends the start-up by name */
        if (scan_words_open(getenv("OMX_CONTRACT_PATH"), &g_scan, why, sizeof(why)) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": describe: %s\n", why);
            return 78;
        }
        describe_scopes(&g_scan);
    }
    if (table == NULL)
    {
        /* the format tables are omx-clap's domains omx-clap/<format> (omx-clap-contract; owner ruling 2026-12-17) */
        snprintf(path, sizeof(path), PROBE_CONTRACTDIR "/omx-clap/%s/%s.json", format, format);
        table = path;
    }
    if (read_file(table, &table_text) != 0)
    {
        fprintf(stderr, RUNNER_NAME ": describe: cannot read the table %s: %s\n", table, strerror(errno));
        return 2;
    }
    if (fields != NULL)
    {
        if (read_file(fields, &dump) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": describe: cannot read the dump %s: %s\n", fields, strerror(errno));
            return 2;
        }
    }
    else
    {
        char child_target[PATH_MAX + 512], cwhy[PATH_MAX + 64];
        char *child_argv[] = { (char *)o.child, "--fields", child_target, NULL };
        cpu_set_t none;
        run_t r;

        if (!strcmp(format, "clap"))
        {
            if (clap_child_target(target, 1, child_target, sizeof(child_target), cwhy, sizeof(cwhy)) != 0)
            {
                fprintf(stderr, RUNNER_NAME ": describe: %s\n", cwhy);
                return 2;
            }
        }
        else if (snprintf(child_target, sizeof(child_target), "%s", target) >= (int)sizeof(child_target))
        {
            fprintf(stderr, RUNNER_NAME ": describe: the uri %s is too long\n", target);
            return 2;
        }

        CPU_ZERO(&none);
        memset(&r, 0, sizeof(r));
        signal(SIGPIPE, SIG_IGN);
        prctl(PR_SET_CHILD_SUBREAPER, 1);
        run_child(&o, child_argv, &none, 0, &r, now_ms() + o.wall_s * 1000);
        if (r.killed_by_deadline || r.cancelled || !WIFEXITED(r.status) || WEXITSTATUS(r.status) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": describe: %s --fields %s made no dump (%s)\n", o.child, target,
                    r.killed_by_deadline ? "the wall clock ran out" : r.cancelled ? "cancelled"
                    : WIFSIGNALED(r.status) ? probe_signal_word(&g_probe, WTERMSIG(r.status)) : "it exited non-zero");
            return 3;
        }
        if (r.out_over)
        {
            fprintf(stderr, RUNNER_NAME ": describe: %s --fields %s made a dump past the %d bytes the runner keeps\n", o.child,
                    target, OUT_MAX_BYTES);
            return 3;
        }
        dump = r.out;
        if (dump.s == NULL)
            sb_put(&dump, "", 0);
        /* a scanner that does not say which it is makes a descriptor all the same, which carries no `scan` */
        if (!pages)
            describe_scanner(scanner_words(&o, &scan) == 0 ? scan.s : NULL);
    }
    /* the contract directory as omx-contract's readers find it (docs/contract-dir.md): the option, the environment, the
     * built-in path */
    if (contract_dir == NULL && (contract_dir = getenv("OMX_CONTRACT_PATH")) != NULL && *contract_dir == '\0')
        contract_dir = NULL;
    /* a package is <contract directory>/<package>/: the directory has no schema-major level */
    snprintf(roles_dir, sizeof(roles_dir), "%s", contract_dir ? contract_dir : PROBE_CONTRACTDIR);
    /* the format owners' domains, whose mappings give a unit-id or designation-meaning row its pairs: that directory
     * first, then the installed one (docs/formats.md, Lookup values the owners publish) */
    snprintf(owner_dirs, sizeof(owner_dirs), "%s:" PROBE_CONTRACTDIR, contract_dir ? contract_dir : PROBE_CONTRACTDIR);
    describe_owners(owner_dirs);
    if ((pages ? describe_pages : describe_dump)(table_text.s, dump.s, target, roles_dir, &out, why, sizeof(why)) != 0)
    {
        fprintf(stderr, RUNNER_NAME ": describe: %s: %s\n", target, why);
        return 2;
    }
    fputs(out.s, stdout);
    {
        int rc = fflush(stdout) == 0 ? 0 : 2;

        OMXC_POST(rc == 0 || rc == 2);
        return rc;
    }
}

/* plugin-hostd-probe panel: the panel a CLAP plugin publishes, the object omx-clap-scan --json prints for it, run in a
 * child under the runner's limits or read from a recorded scan; an LV2 plugin's is null (docs/panel.md) */
static int panel_main(int argc, char **argv)
{
    options_t o = { .child = DESCRIBE_CHILD, .wall_s = 60, .cpu_s = 50, .files = 256, .data_bytes = 4LL << 30,
                    .file_bytes = 64LL << 20, .grace_ms = 300 };
    const char *from = NULL, *target, *format;
    char why[512];
    sb_t scan = { 0 }, out = { 0 };
    int a;

    for (a = 2; a + 1 < argc && argv[a][0] == '-'; a += 2)
    {
        if (!strcmp(argv[a], "--json-from")) from = argv[a + 1];
        else if (!strcmp(argv[a], "--child")) o.child = argv[a + 1];
        else if (!strcmp(argv[a], "--log")) o.log = argv[a + 1];
        else if (!strcmp(argv[a], "--wall-s")) o.wall_s = atol(argv[a + 1]);
        else
            break;
    }
    if (a + 1 == argc && argv[a][0] != '-' && clap_target_refused("panel", argv[a]))
        return 2;
    if (a + 1 != argc || argv[a][0] == '-' || (format = describe_format(argv[a])) == NULL || o.wall_s <= 0)
    {
        fprintf(stderr, "usage: " RUNNER_NAME " panel [options] clap:<path>#<id> | lv2:<uri>\n"
                        "  --json-from FILE     a recorded omx-clap-scan --json, in place of running the child\n"
                        "  --child PROGRAM      the program that writes the scan (default " DESCRIBE_CHILD ")\n"
                        "  --log FILE           the child's stderr (default discarded)\n"
                        "  --wall-s N           the child's wall clock (default 60)\n");
        return 2;
    }
    target = argv[a];
    if (from != NULL)
    {
        if (read_file(from, &scan) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": panel: cannot read the scan %s: %s\n", from, strerror(errno));
            return 2;
        }
    }
    else if (!strcmp(format, "clap"))
    {
        char path[PATH_MAX], cwhy[PATH_MAX + 64];
        char *child_argv[] = { (char *)o.child, "--json", path, NULL };
        cpu_set_t none;
        run_t r;

        if (clap_child_target(target, 0, path, sizeof(path), cwhy, sizeof(cwhy)) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": panel: %s\n", cwhy);
            return 2;
        }

        CPU_ZERO(&none);
        memset(&r, 0, sizeof(r));
        signal(SIGPIPE, SIG_IGN);
        prctl(PR_SET_CHILD_SUBREAPER, 1);
        run_child(&o, child_argv, &none, 0, &r, now_ms() + o.wall_s * 1000);
        if (r.killed_by_deadline || r.cancelled || !WIFEXITED(r.status) || WEXITSTATUS(r.status) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": panel: %s --json %s made no scan (%s)\n", o.child, path,
                    r.killed_by_deadline ? "the wall clock ran out" : r.cancelled ? "cancelled"
                    : WIFSIGNALED(r.status) ? probe_signal_word(&g_probe, WTERMSIG(r.status)) : "it exited non-zero");
            return 3;
        }
        if (r.out_over)
        {
            fprintf(stderr, RUNNER_NAME ": panel: %s --json %s made a scan past the %d bytes the runner keeps\n", o.child, path,
                    OUT_MAX_BYTES);
            return 3;
        }
        scan = r.out;
    }
    if (scan.s == NULL)
        sb_put(&scan, "", 0);
    if (describe_panel(scan.s, target, &out, why, sizeof(why)) != 0)
    {
        fprintf(stderr, RUNNER_NAME ": panel: %s: %s\n", target, why);
        return 2;
    }
    fputs(out.s, stdout);
    return fflush(stdout) == 0 ? 0 : 2;
}

/* --protocol FILE: the measurement protocol document (protocol/probe-protocol.json, probe-output-interface §5.5). Nothing
 * that shapes a figure stays a flag beside it: the rates and the block count are the document's, so --rates and --blocks
 * with it are refused, and --quantum names which of its grid's quanta this run measures (one point of the quantum axis
 * per run; walking every quantum in one run is plugin-hostd#364). A document of another name or version is refused,
 * never measured under: run.protocol in the output would name a protocol the figures were not taken by. */
static int protocol_apply(const char *path, options_t *o, int rates_set, int blocks_set, int quantum_set)
{
    static char rates[256];
    sb_t text = { 0 };
    cJSON *doc;
    const cJSON *grid, *list, *item, *name, *version, *blocks;
    size_t used = 0;
    int found = 0, rc = 2;

    if (rates_set || blocks_set)
    {
        fprintf(stderr, RUNNER_NAME ": --protocol fixes the rates and the blocks; --%s is not taken beside it\n",
                rates_set ? "rates" : "blocks");
        return 2;
    }
    if (read_file(path, &text) != 0 || (doc = cJSON_ParseWithOpts(text.s, NULL, 1)) == NULL)
    {
        fprintf(stderr, RUNNER_NAME ": --protocol %s: not a JSON document\n", path);
        free(text.s);
        return 2;
    }
    free(text.s);
    name = cJSON_GetObjectItemCaseSensitive(doc, "name");
    version = cJSON_GetObjectItemCaseSensitive(doc, "version");
    if (!cJSON_IsString(name) || strcmp(name->valuestring, PHD_PROBE_PROTOCOL_NAME) || !cJSON_IsNumber(version) ||
        version->valueint != PHD_PROBE_PROTOCOL_VERSION)
    {
        fprintf(stderr, RUNNER_NAME ": --protocol %s: this runner measures %s version %d, the document is another\n",
                path, PHD_PROBE_PROTOCOL_NAME, PHD_PROBE_PROTOCOL_VERSION);
        goto out;
    }
    grid = cJSON_GetObjectItemCaseSensitive(doc, "grid");
    list = cJSON_GetObjectItemCaseSensitive(grid, "rates");
    if (!cJSON_IsArray(list) || cJSON_GetArraySize(list) == 0)
    {
        fprintf(stderr, RUNNER_NAME ": --protocol %s: no grid.rates\n", path);
        goto out;
    }
    cJSON_ArrayForEach(item, list)
    {
        if (!cJSON_IsNumber(item) || item->valuedouble < 1 || used >= sizeof(rates) - 16)
        {
            fprintf(stderr, RUNNER_NAME ": --protocol %s: grid.rates holds a value that is not a rate\n", path);
            goto out;
        }
        used += (size_t)snprintf(rates + used, sizeof(rates) - used, "%s%d", used ? "," : "", item->valueint);
    }
    list = cJSON_GetObjectItemCaseSensitive(grid, "quanta");
    cJSON_ArrayForEach(item, list)
        if (cJSON_IsNumber(item) && (unsigned)item->valueint == o->quantum)
            found = 1;
    if (!found)
    {
        fprintf(stderr, RUNNER_NAME ": --protocol %s: --quantum %u%s is not one of its grid's quanta\n", path,
                o->quantum, quantum_set ? "" : " (the default)");
        goto out;
    }
    blocks = cJSON_GetObjectItemCaseSensitive(doc, "blocks");
    if (!cJSON_IsNumber(blocks) || blocks->valueint < 1)
    {
        fprintf(stderr, RUNNER_NAME ": --protocol %s: no blocks\n", path);
        goto out;
    }
    o->rates = rates;
    o->blocks = (unsigned)blocks->valueint;
    rc = 0;
out:
    cJSON_Delete(doc);
    return rc;
}

/** PRE: none: argc and argv are the kernel's, and every option is read before it is believed.
 *  POST: none: 0 a complete run, 1 a document with a step that ended early, 2 nothing was run (an option, a file or a limit
 *  that cannot be had, said on stderr), 3 the plugin was not found. */
int main(int argc, char **argv)
{
    options_t o = { .child = "clap-qualify", .rates = floor_rates(), .quantum = 512, .reason = NULL,
                    .set = "default", .cgroup_root = PROBE_CGROUP_ROOT, .wall_s = 600, .cpu_s = 540, .files = 256, .data_bytes = 4LL << 30,
                    .file_bytes = 64LL << 20, .grace_ms = 300 };
    int a = 1, pin_option = 0, exit_code = 0, i, rc;
    cpu_set_t pinned;
    char realpath_buf[PATH_MAX], sha[PHD_SHA256_HEX_LEN + 1], cpus_text[256] = "", run_id[96], started[40];
    struct stat st;
    time_t started_at;
    long t0;
    run_t r;
    sb_t doc = { 0 };
    cJSON *line = NULL;
    const char *run_outcome = OUT(OK);
    /* an LV2 plugin, lv2:<uri>: the runner runs lv2_measure's passes, the pin then the measurement */
    const char *lv2_uri = NULL;
    cJSON *pin_line = NULL, *measure_line = NULL;
    const cJSON *lv2_library = NULL;
    long lv2_rate = 0;
    int child_set = 0, list_only = 0, rates_set = 0, blocks_set = 0, quantum_set = 0;
    const char *protocol = NULL;
    int complete = 1, fd;

    /* the scan and the measured child may need a HOME the caller did not give (Surge XT, #414) */
    (void)proc_child_home_prepare();
    if (argc >= 2 && !strcmp(argv[1], "describe"))
        return describe_main(argc, argv);
    if (argc >= 2 && !strcmp(argv[1], "panel"))
        return panel_main(argc, argv);
    if (argc < 2 || strcmp(argv[1], "run"))
    {
        fprintf(stderr, "usage: " RUNNER_NAME " run [options] <plugin.clap> [<clap id>]\n"
                        "       " RUNNER_NAME " run [options] lv2:<uri>\n"
                        "       " RUNNER_NAME " describe [options] clap:<path>#<id> | lv2:<uri>\n"
                        "       " RUNNER_NAME " panel [options] clap:<path>#<id> | lv2:<uri>\n"
                        "  --child PROGRAM      the program that loads the plugin (default clap-qualify; " PROBE_LV2_CHILD " for lv2:)\n"
                        "  --rates R,R,...      sample rates (default %s)\n"
                        "  --quantum N          block size in frames (default 512)     --blocks N   blocks per rate\n"
                        "  --protocol FILE      the measurement protocol (" PROBE_PROTOCOL_DOC "): its rates and blocks, --quantum one of its quanta\n"
                        "  --offer EXT,...      host extensions to offer on top of the child's own\n"
                        "  --probe-notes N      notes a CLAP instrument declaring no voice capacity is timed holding\n"
                        "  --hold N             notes a CLAP instrument is timed holding, whatever it declares\n"
                        "  --out FILE           the document, written atomically (default stdout)\n"
                        "  --log FILE           the child's stderr (default discarded)\n"
                        "  --reason WHY         add, rescan, binary-changed, on-request, auto-measure, reference, ci\n"
                        "  --wall-s N  --cpu-s N  --data-bytes N  --files N  --file-bytes N  --grace-ms N\n"
                        "  --cgroup-root DIR  the cgroup v2 hierarchy the memory limit is set in (default " PROBE_CGROUP_ROOT ")\n"
                        "  --cpus LIST          pin the child to these cpus (\"0-3,8\")\n"
                        "  --quiet-machine      nothing plays on this machine: measure at the highest real-time priority the\n"
                        "                       runner may give; without it the plugin is measured below every audio thread\n"
                        "  --require LIMIT      refuse to run unless the limit is applied (repeatable)\n"
                        "  --lock-preload FILE  the library that locks the measured child's memory (default " PROBE_LOCK_PRELOAD ")\n"
                        "  $OMX_CONTRACT_PATH   test and development only: a ':' list of directories, the first holding the\n"
                        "                       machine and qualification domain is read instead of the installed contract\n"
                        "                       directory\n"
                        "  --list-limits        print the limits a run would apply here, one per line, and exit\n", floor_rates());
        return 2;
    }
    for (a = 2; a < argc; a++)
    {
        const char *k = argv[a];
        const char *v = a + 1 < argc ? argv[a + 1] : NULL;

        if (k[0] != '-')
            break;
        if (!strcmp(k, "--list-limits"))
        {
            list_only = 1;
            continue;
        }
        if (!strcmp(k, "--quiet-machine"))
        {
            o.quiet_machine = 1;
            continue;
        }
        if (v == NULL)
        {
            fprintf(stderr, RUNNER_NAME ": %s needs a value\n", k);
            return 2;
        }
        a++;
        if (!strcmp(k, "--child")) o.child = v, child_set = 1;
        else if (!strcmp(k, "--rates")) o.rates = v, rates_set = 1;
        else if (!strcmp(k, "--quantum")) o.quantum = (unsigned)atoi(v), quantum_set = 1;
        else if (!strcmp(k, "--blocks")) o.blocks = (unsigned)atoi(v), blocks_set = 1;
        else if (!strcmp(k, "--protocol")) protocol = v;
        else if (!strcmp(k, "--offer")) o.offer = v;
        else if (!strcmp(k, "--probe-notes") || !strcmp(k, "--hold"))
        {
            char *end;
            long n = strtol(v, &end, 10);

            /* how many the prober can hold is the prober's to say: a count it refuses ends its run as any refusal does */
            if (*end || n < 1 || n > INT_MAX)
            {
                fprintf(stderr, RUNNER_NAME ": %s takes a positive count of notes\n", k);
                return 2;
            }
            *(k[2] == 'p' ? &o.probe_notes : &o.hold) = (unsigned)n;
        }
        else if (!strcmp(k, "--out")) o.out = v;
        else if (!strcmp(k, "--log")) o.log = v;
        else if (!strcmp(k, "--reason")) o.reason = v;
        else if (!strcmp(k, "--wall-s")) o.wall_s = atol(v);
        else if (!strcmp(k, "--cpu-s")) o.cpu_s = atol(v);
        else if (!strcmp(k, "--data-bytes")) o.data_bytes = atoll(v);
        else if (!strcmp(k, "--cgroup-root")) o.cgroup_root = v;
        else if (!strcmp(k, "--files")) o.files = atol(v);
        else if (!strcmp(k, "--file-bytes")) o.file_bytes = atoll(v);
        else if (!strcmp(k, "--grace-ms")) o.grace_ms = atol(v);
        else if (!strcmp(k, "--cpus")) o.cpus = v;
        else if (!strcmp(k, "--lock-preload")) g_lock_preload = v;
        else if (!strcmp(k, "--require"))
        {
            if (o.nrequire == 16)
                return 2;
            snprintf(o.require[o.nrequire++], sizeof(o.require[0]), "%s", v);
        }
        else
        {
            fprintf(stderr, RUNNER_NAME ": unknown option %s\n", k);
            return 2;
        }
    }
    if (protocol && protocol_apply(protocol, &o, rates_set, blocks_set, quantum_set) != 0)
        return 2;
    if (list_only && o.quantum && o.wall_s > 0 && o.cpu_s > 0)
        return print_limits(&o, o.cpus);
    if (a >= argc || o.quantum == 0 || o.wall_s <= 0 || o.cpu_s <= 0)
    {
        fprintf(stderr, RUNNER_NAME ": a plugin file and positive limits are needed\n");
        return 2;
    }
    if ((rc = qualification_words_load(getenv("OMX_CONTRACT_PATH"))) != 0)
        return rc;
    {
        char why[512];

        /* OMX_CONTRACT_PATH is this CLI's test entry: a ':' list whose first directory holding the domain wins, else the
         * installed contract directory; a domain that is absent, invalid or too old ends the start-up by name */
        if (machine_words_open(getenv("OMX_CONTRACT_PATH"), &g_machine, why, sizeof(why)) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": %s\n", why);
            return 78;
        }
        /* the words a run writes are the probe domain's, refused the same way */
        if (probe_words_open(getenv("OMX_CONTRACT_PATH"), &g_probe, why, sizeof(why)) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": %s\n", why);
            return 78;
        }
    }
    o.plugin = argv[a++];
    if (a < argc)
        o.id = argv[a++];
    if (o.reason == NULL)
        o.reason = g_probe.reason[PROBE_REASON_ON_REQUEST];
    if (!reason_known(o.reason))
    {
        fprintf(stderr, RUNNER_NAME ": --reason %s is not one of the reasons of the format\n", o.reason);
        return 2;
    }
    lv2_uri = uri_after_prefix(o.plugin, LV2_PREFIX);
    if (lv2_uri)
    {
        char *end;

        if (!child_set)
            o.child = PROBE_LV2_CHILD;
        /* today's LV2 pass measures at the highest rate asked for */
        for (end = (char *)o.rates; *end;)
        {
            long v = strtol(end, &end, 10);

            if (v > lv2_rate)
                lv2_rate = v;
            if (*end == ',')
                end++;
            else if (*end)
                break;
        }
        if (!*lv2_uri || lv2_rate <= 0)
        {
            fprintf(stderr, RUNNER_NAME ": %s: an LV2 plugin is lv2:<uri>, measured at a positive rate\n", o.plugin);
            return 2;
        }
    }
    else if (stat(o.plugin, &st) != 0 || !S_ISREG(st.st_mode) || realpath(o.plugin, realpath_buf) == NULL)
    {
        fprintf(stderr, RUNNER_NAME ": %s: " "%s\n", o.plugin, OUT(NOT_FOUND));
        return 3;
    }
    fd = lv2_uri ? -1 : open(realpath_buf, O_RDONLY | O_CLOEXEC);
    if (!lv2_uri && (fd < 0 || phd_pin_fd_digest(fd, sha) != 0))
    {
        fprintf(stderr, RUNNER_NAME ": %s: cannot be read\n", realpath_buf);
        return 2;
    }
    if (fd >= 0)
        close(fd);

    sched_getaffinity(0, sizeof(pinned), &pinned);
    if (o.cpus)
    {
        int list[CPU_SETSIZE], n = parse_cpu_list(o.cpus, list, CPU_SETSIZE), k;
        cpu_set_t want;

        if (n <= 0)
        {
            fprintf(stderr, RUNNER_NAME ": --cpus %s is not a cpu list\n", o.cpus);
            return 2;
        }
        CPU_ZERO(&want);
        for (k = 0; k < n; k++)
            CPU_SET(list[k], &want);
        pinned = want;
        pin_option = 1;
    }
    cpu_list_text(&pinned, cpus_text, sizeof(cpus_text));
    realtime_choose(o.quiet_machine);
    memlock_choose(&o);
    if (list_limits(&o, pin_option, cpus_text) != 0)
        return 2;

    signal(SIGPIPE, SIG_IGN);
    {
        struct sigaction sa = { .sa_handler = on_cancel };

        sigaction(SIGTERM, &sa, NULL);
        sigaction(SIGINT, &sa, NULL);
    }
    prctl(PR_SET_CHILD_SUBREAPER, 1);

    started_at = time(NULL);
    iso_time(started_at, started, sizeof(started));
    {
        struct tm tm;
        char compact[24];
        unsigned salt = 0;

        gmtime_r(&started_at, &tm);
        strftime(compact, sizeof(compact), "%Y%m%dT%H%M%SZ", &tm);
        /* no host name: the id leaves the machine in the document */
        if (getrandom(&salt, sizeof(salt), 0) != (ssize_t)sizeof(salt))
            salt = (unsigned)now_ms();
        snprintf(run_id, sizeof(run_id), "%s-%x-%08x", compact, (unsigned)getpid(), salt);
    }

    t0 = now_ms();
    if (o.log)
    {
        int lfd = open(o.log, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);

        if (lfd >= 0)
            close(lfd);
    }
    memset(&r, 0, sizeof(r));
    read_idle(g_idle_before, &g_nidle, &pinned);
    if (lv2_uri)
    {
        if (run_lv2(&o, lv2_uri, lv2_rate, &pinned, pin_option, t0 + o.wall_s * 1000, &r, &pin_line, &measure_line,
                    &lv2_library, &run_outcome, &complete) == 3)
            return 3;
        if (lv2_library == NULL)
        {
            /* the document needs a binary with its digest and none can be named: refused by its code, never a guess */
            fprintf(stderr, RUNNER_NAME ": %s: %s: %s; no document, it would have no binary\n", o.plugin, run_outcome,
                    g_nsteps && g_steps[g_nsteps - 1].detail[0] ? g_steps[g_nsteps - 1].detail : "nothing was pinned");
            return 2;
        }
    }
    else
    {
        char *argv_child[32];

        add_step(STEP(HASH), OUT(OK), now_ms() - t0);
        clap_argv(&o, argv_child);
        /* the CLAP prober counts under the interposer beside it, as the LV2 measurement does */
        preload_for_measurement(o.child);
        r.measuring = 1;
        run_child(&o, argv_child, &pinned, pin_option, &r, t0 + o.wall_s * 1000);
        preload_restore();
        run_outcome = child_end(STEP(LIFECYCLE), &o, &r, &complete);
    }
    read_idle(g_idle_after, &g_nidle, &pinned);
    if (g_rt.refused)
        for (i = 0; i < g_napplied; i++)
            if (!strcmp(g_applied[i].name, "rt-priority"))
                g_applied[i].value = 0;

    /* the child's facts, when it printed them */
    if (!lv2_uri && r.out.len > 0)
    {
        r.out.s[strcspn(r.out.s, "\n")] = '\0';
        line = jparse(r.out.s);
    }

    /* the document */
    {
        const char *plugin_id = line ? jstr(line, "id") : NULL;
        const cJSON *clap = jget(line, "clap"), *integ = jget(line, "integrity"), *rt = jget(line, "rtSafety"),
                      *notes = jget(line, "noteSweep"), *latency = jget(clap, "latency"), *ext = jget(line, "hostExtensions"),
                      *cost = jget(line, "cost");
        const char *layout_sha = NULL, *unmeasured = NULL;
        int firstpoint = 1;
        size_t k;

        if (integ)
        {
            const cJSON *layout = jget(integ, "layout");

            layout_sha = jstr(layout, "sha256");
            unmeasured = jstr(integ, "unmeasuredReason");
        }
        /* what the child's line says about the plugin, as steps and grid points */
        if (line && clap && r.records == 0)
        {
            step_t *s = add_step(STEP(INSTANTIATE), jbool(clap, "headlessOk", 0) ? OUT(OK) : OUT(REFUSED_INSTANTIATION), 0);

            set_detail(s, "read from the child's line");
            if (!jbool(clap, "headlessOk", 0) || (unmeasured && !strcmp(unmeasured, "refused-instantiation")))
                s->outcome = OUT(REFUSED_INSTANTIATION);
            else if (unmeasured && !strcmp(unmeasured, "not-installed"))
                s->outcome = OUT(NOT_FOUND);
            if (latency)
                for (k = 0; k < jcount(latency); k++)
                {
                    double decl = 0, meas = 0;
                    step_t *l = add_step(STEP(LATENCY), OUT(OK), 0);

                    l->rate = atol(jkey(latency, k));
                    l->quantum = o.quantum;
                    set_detail(l, "read from the child's line");
                    jnum(jkid(latency, k), "declaredFrames", &decl);
                    jnum(jkid(latency, k), "measuredFrames", &meas);
                }
            if (rt && jbool(rt, "interposer", 0))
            {
                step_t *x = add_step(STEP(RT_SAFETY), OUT(OK), 0);

                set_detail(x, "%s", with_dropped("counts are totals over every rate, read from the child's line"));
            }
            else if (rt)
            {
                step_t *x = add_step(STEP(RT_SAFETY), OUT(NOT_ATTEMPTED), 0);

                set_detail(x, "%s", with_dropped(no_interposer_reason()));
            }
            {
                int counted = jbool(notes, "applicable", 0) && jbool(notes, "interposer", 0);
                step_t *x = add_step(STEP(NOTE_SWEEP), counted ? OUT(OK) : OUT(NOT_ATTEMPTED), 0);

                if (!jbool(notes, "applicable", 0))
                    set_detail(x, "no note input");
                else if (counted)
                    set_detail(x, "counts are totals over every rate, read from the child's line");
                else
                    set_detail(x, "the notes played uncounted: %s", no_interposer_reason());
            }
            add_state_restore_step(jget(line, "stateRestore"), o.quantum);
        }
        /* a cost the child timed under a percentile other than the 95th is not read: the run says so */
        if (line && clap && cost_percentile_other(cost) != 95)
            add_cost_percentile_refusal(cost);
        for (i = 0; i < g_nsteps; i++)
            if (!outcome_ok(g_steps[i].outcome) && !strcmp(run_outcome, OUT(OK)))
            {
                run_outcome = g_steps[i].outcome;
                complete = 0;
            }

        sb_printf(&doc, "{\n  \"format\": \"%s\",\n  \"formatVersion\": \"%d.%d\",\n  \"run\": {\n", PHD_PROBE_FORMAT, PHD_PROBE_FORMAT_MAJOR,
                  PHD_PROBE_FORMAT_MINOR);
        sb_printf(&doc, "    \"id\": ");
        sb_str(&doc, run_id);
        sb_printf(&doc, ",\n    \"startedAt\": \"%s\",\n    \"elapsedMs\": %ld,\n    \"complete\": %s,\n    \"outcome\": \"%s\",\n", started,
                  now_ms() - t0, complete ? "true" : "false", run_outcome);
        if (r.cancelled)
            sb_printf(&doc, "    \"cancelledBy\": \"client\",\n");
        sb_printf(&doc, "    \"reason\": \"%s\",\n    \"protocol\": {\"name\": \"%s\", \"version\": %d},\n", o.reason, PHD_PROBE_PROTOCOL_NAME,
                  PHD_PROBE_PROTOCOL_VERSION);
        sb_printf(&doc, "    \"tools\": {\"runner\": \"" RUNNER_NAME " %s\", \"child\": ", PROBE_VERSION);
        sb_str(&doc, base_name(o.child));
        /* the interposer is named when it was preloaded and the child says it counted under it */
        if (g_interposer[0] && jbool(lv2_uri ? jget(measure_line, "rtSafety") : rt, "interposer", 0))
        {
            sb_printf(&doc, ", \"interposer\": ");
            sb_str(&doc, base_name(g_interposer));
        }
        if (g_dropped_preload[0])
        {
            sb_printf(&doc, ", \"droppedPreload\": ");
            sb_str(&doc, g_dropped_preload);
        }
        sb_printf(&doc, "},\n    \"via\": \"runner\"");
        put_request(&doc, &o, lv2_uri ? lv2_rate : 0);
        put_realtime(&doc);
        put_memory_lock(&doc);
        sb_printf(&doc, "\n  },\n  \"plugin\": {\"format\": \"%s\", \"id\": ", lv2_uri ? "lv2" : "clap");
        if (lv2_uri)
        {
            const cJSON *integ_lv2 = jget(pin_line, "integrity"), *files = jget(integ_lv2, "files");

            sb_str(&doc, lv2_uri);
            if (jstr(pin_line, "version"))
            {
                sb_printf(&doc, ", \"version\": ");
                sb_str(&doc, jstr(pin_line, "version"));
            }
            /* the plugin's library is the binary; every file of the pin is listed, each with its digest */
            sb_printf(&doc, "},\n  \"binary\": {\"path\": ");
            sb_str(&doc, jstr(lv2_library, "path"));
            sb_printf(&doc, ", \"sha256\": ");
            sb_str(&doc, jstr(lv2_library, "sha256"));
            sb_printf(&doc, ", \"files\": [");
            for (k = 0; files && k < jcount(files); k++)
            {
                sb_printf(&doc, "%s{\"path\": ", k ? ", " : "");
                sb_str(&doc, jstr(jkid(files, k), "path") ? jstr(jkid(files, k), "path") : "");
                sb_printf(&doc, ", \"sha256\": ");
                sb_str(&doc, jstr(jkid(files, k), "sha256") ? jstr(jkid(files, k), "sha256") : "");
                sb_printf(&doc, "}");
            }
            sb_printf(&doc, "]");
            layout_sha = jstr(jget(integ_lv2, "layout"), "sha256");
        }
        else
        {
            sb_str(&doc, plugin_id ? plugin_id : o.id ? o.id : base_name(realpath_buf));
            sb_printf(&doc, "},\n  \"binary\": {\"path\": ");
            sb_str(&doc, realpath_buf);
            sb_printf(&doc, ", \"sha256\": \"%s\", \"files\": [{\"path\": ", sha);
            sb_str(&doc, base_name(o.plugin));
            sb_printf(&doc, ", \"sha256\": \"%s\"}]", sha);
        }
        if (layout_sha && strlen(layout_sha) == PHD_SHA256_HEX_LEN)
            sb_printf(&doc, ", \"layout\": {\"scheme\": \"%s\", \"sha256\": \"%s\"}", PHD_PIN_LAYOUT_SCHEME, layout_sha);
        if (unmeasured && !strcmp(unmeasured, "unpinnable"))
        {
            const char *detail = jstr(integ, "unmeasuredDetail");

            sb_printf(&doc, ", \"unpinnable\": ");
            sb_str(&doc, detail ? detail : "the files cannot be pinned");
        }
        sb_printf(&doc, "}");
        put_machine(&doc, &pinned, pin_option);
        sb_printf(&doc, ",\n  \"offer\": {\"id\": \"%s\"", o.offer ? "custom" : "default");
        if (ext && cJSON_IsArray(ext))
        {
            sb_printf(&doc, ", \"clapExtensions\": [");
            for (k = 0; k < jcount(ext); k++)
            {
                sb_printf(&doc, "%s", k ? ", " : "");
                sb_str(&doc, jkid(ext, k)->valuestring ? jkid(ext, k)->valuestring : "");
            }
            sb_printf(&doc, "]");
        }
        sb_printf(&doc, ", \"realtime\": \"%s\"},\n  \"limits\": {\"set\": ",
                  realtime_fifo() ? g_qw.fifo : g_qw.none);
        sb_str(&doc, o.set);
        sb_printf(&doc, ",\n    \"applied\": [");
        for (i = 0; i < g_napplied; i++)
        {
            const applied_t *ap = &g_applied[i];

            sb_printf(&doc, "%s\n      {\"limit\": \"%s\"", i ? "," : "", ap->name);
            if (ap->has_value)
                sb_printf(&doc, ", \"value\": %lld", ap->value);
            else if (ap->str[0])
            {
                sb_printf(&doc, ", \"value\": ");
                sb_str(&doc, ap->str);
            }
            if (ap->unit)
                sb_printf(&doc, ", \"unit\": \"%s\"", ap->unit);
            sb_printf(&doc, ", \"by\": \"%s\"}", ap->by);
        }
        sb_printf(&doc, "\n    ],\n    \"unavailable\": [");
        for (i = 0; i < g_nunavailable; i++)
            sb_printf(&doc, "%s\n      {\"limit\": \"%s\", \"code\": \"%s\"}", i ? "," : "", g_unavailable[i].name, g_unavailable[i].code);
        sb_printf(&doc, "%s]\n  },\n  \"steps\": [", g_nunavailable ? "\n    " : "");
        for (i = 0; i < g_nsteps; i++)
        {
            sb_printf(&doc, "%s\n    ", i ? "," : "");
            put_step(&doc, &g_steps[i]);
        }
        sb_printf(&doc, "\n  ]");
        /* the grid: one point per rate the child reported a latency for, with the cost the child timed at that rate */
        if (latency && jcount(latency))
        {
            sb_printf(&doc, ",\n  \"grid\": [");
            for (k = 0; k < jcount(latency) && k < MAX_POINTS; k++)
            {
                double decl = 0, meas = 0;
                int from_note;

                jnum(jkid(latency, k), "declaredFrames", &decl);
                jnum(jkid(latency, k), "measuredFrames", &meas);
                /* an instrument has no input for the impulse: its onset is measured from a note, which may not sound */
                from_note = jstr(jkid(latency, k), "from") && !strcmp(jstr(jkid(latency, k), "from"), "note");
                sb_printf(&doc, "%s\n    {\"rate\": %ld, \"quantum\": %u, \"outcome\": \"%s\", \"latency\": {\"declaredFrames\": %.0f, "
                                "\"measuredFrames\": %.0f, \"method\": \"%s\"",
                          k ? "," : "", atol(jkey(latency, k)), o.quantum, OUT(OK), decl, meas,
                          from_note ? g_qw.note_onset : g_qw.impulse_onset);
                if (from_note)
                    sb_printf(&doc, ", \"heard\": %s", jbool(jkid(latency, k), "heard", 1) ? "true" : "false");
                sb_printf(&doc, "}");
                put_cost(&doc, cost, jkey(latency, k));
                put_memory(&doc, cost, jkey(latency, k));
                if (firstpoint && rt)
                {
                    double v = 0;
                    const cJSON *ev = jget(rt, "events");

                    sb_printf(&doc, ", \"rtSafety\": {\"interposer\": %s", jbool(rt, "interposer", 0) ? "true" : "false");
                    if (jbool(rt, "interposer", 0))
                    {
                        sb_printf(&doc, ", \"swept\": %s, \"sweepApplicable\": %s", jbool(rt, "swept", 0) ? "true" : "false",
                                  jbool(rt, "sweepApplicable", 0) ? "true" : "false");
                        if (jnum(rt, "blocks", &v))
                            sb_printf(&doc, ", \"blocks\": %.0f", v);
                        if (jnum(rt, "allocationsInRun", &v))
                            sb_printf(&doc, ", \"allocations\": %.0f", v);
                        if (jnum(rt, "locksInRun", &v))
                            sb_printf(&doc, ", \"locks\": %.0f", v);
                        if (jnum(rt, "syscallsInRun", &v))
                            sb_printf(&doc, ", \"syscalls\": %.0f", v);
                        if (jnum(clap, "threadViolations", &v))
                            sb_printf(&doc, ", \"threadViolations\": %.0f", v);
                        if (jnum(clap, "processErrors", &v))
                            sb_printf(&doc, ", \"processErrors\": %.0f", v);
                        put_thread_figures(&doc, rt);
                        if (ev && cJSON_IsArray(ev))
                        {
                            size_t e;

                            sb_printf(&doc, ", \"events\": [");
                            for (e = 0; e < jcount(ev); e++)
                            {
                                sb_printf(&doc, "%s", e ? ", " : "");
                                sb_str(&doc, jkid(ev, e)->valuestring ? jkid(ev, e)->valuestring : "");
                            }
                            sb_printf(&doc, "]");
                        }
                    }
                    sb_printf(&doc, "}");
                    if (notes)
                        put_note_sweep(&doc, notes);
                    firstpoint = 0;
                }
                sb_printf(&doc, "}");
            }
            sb_printf(&doc, "\n  ]");
        }
        if (lv2_uri && measure_line && jbool(measure_line, "instantiated", 0))
            put_lv2_measure(&doc, measure_line, lv2_rate, o.quantum);
        if (WIFSIGNALED(r.status) && !r.killed_by_deadline && !r.cancelled)
        {
            sb_printf(&doc, ",\n  \"crash\": {\"signal\": \"%s\"}", probe_signal_word(&g_probe, WTERMSIG(r.status)));
        }
        if (o.log)
        {
            struct stat ls;
            char lsha[PHD_SHA256_HEX_LEN + 1];
            int lfd = open(o.log, O_RDONLY | O_CLOEXEC);

            if (lfd >= 0 && fstat(lfd, &ls) == 0 && phd_pin_fd_digest(lfd, lsha) == 0)
            {
                sb_printf(&doc, ",\n  \"logs\": [{\"name\": \"stderr\", \"path\": ");
                sb_str(&doc, o.log);
                sb_printf(&doc, ", \"sha256\": \"%s\", \"bytes\": %lld}]", lsha, (long long)ls.st_size);
            }
            if (lfd >= 0)
                close(lfd);
        }
        sb_printf(&doc, "\n}\n");
    }

    for (i = 0; i < g_nsteps; i++)
        if (!outcome_ok(g_steps[i].outcome))
            exit_code = 1;
    if (!complete)
        exit_code = 1;

    if (o.out)
    {
        char tmp[PATH_MAX];
        FILE *f;

        snprintf(tmp, sizeof(tmp), "%s.%d.tmp", o.out, (int)getpid());
        f = fopen(tmp, "w");
        if (f == NULL || fwrite(doc.s, 1, doc.len, f) != doc.len || fclose(f) != 0 || rename(tmp, o.out) != 0)
        {
            fprintf(stderr, RUNNER_NAME ": cannot write %s: %s\n", o.out, strerror(errno));
            unlink(tmp);
            return 2;
        }
    }
    else
        fwrite(doc.s, 1, doc.len, stdout);
    rc = exit_code;
    return rc;
}
