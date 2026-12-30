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

/** @file proc.h
 * @brief Worker processes: spawn, connect, one command at a time over a socket, stop, and what the kernel says of them.
 */

#ifndef PROC_H
#define PROC_H

#include <sys/stat.h>
#include <sys/types.h>

#include "conf.h"

/** @brief The answer of proc_rpc when the command was sent and a reply read. */
#define RPC_OK          0
/** @brief The answer of proc_rpc when the worker went away while the command was on the wire. */
#define RPC_DIED        (-1)
/** @brief The answer of proc_rpc when the worker had already gone before the command was sent. */
#define RPC_WAS_DEAD    (-2)

/** @brief The cpus, nice value and thread-pool option a format's workers are started with. */
typedef struct WORKER_ENV_T {
    char cpus[128];             /**< cpu list, "" leaves the mask alone */
    int nice;                   /**< INT_MIN leaves it alone */
    /** 1 starts the worker with PHD_WORKER_THREAD_POOL_ON; 0 passes no option, the worker's `qualified` */
    int thread_pool;
} worker_env_t;

/**
 * @brief Sets an environment to "change nothing": no cpu list, nice INT_MIN, thread_pool 0.
 *
 * @param[out] env the environment to fill
 * @pre env is not NULL.
 */
void proc_env_clear(worker_env_t *env);

/**
 * @brief The two loopback ports of a worker that starts, and the sockets that hold them for it until it listens.
 *
 * @invariant `held-by-its-number`: a port that a socket holds has its number here.
 */
typedef struct WORKER_PORTS_T {
    int port;                   /**< its command port, -1 when none was found */
    int fb_port;                /**< its feedback port, -1 when none was found */
    int hold;                   /**< the socket bound to the command port and not listening, -1 for none */
    int fb_hold;                /**< the same of the feedback port */
} worker_ports_t;

/**
 * @brief Starts a worker process on two free loopback ports, its stdout and stderr in a log file.
 *
 * The child runs `bin` as "\<bin\> -n -p \<port\> -f \<fb_port\>" (PHD_WORKER_ARGUMENTS), with
 * PHD_WORKER_THREAD_POOL_ON after them when env->thread_pool is set. Before the exec it takes /dev/null as stdin,
 * the cpus and nice of `env`, and the confinement of proc_confine; it is sent SIGTERM when the daemon dies. A child
 * that cannot be confined or cannot exec exits 127.
 *
 * The daemon holds both ports until proc_connect returns, so that no other program's socket is given one before the
 * worker listens on it. The worker binds them with SO_REUSEADDR or with SO_REUSEPORT.
 *
 * @param conf the configuration (not used)
 * @param bin the worker program, a path or a name on PATH
 * @param world_env the name of the environment variable that carries `world`, or NULL
 * @param world the value of that variable, or NULL; set in the worker's environment only when neither is NULL
 * @param env the cpus, nice and thread-pool option the worker starts with, or NULL for none
 * @param logfile the file that takes its stdout and stderr, made or emptied
 * @param[out] pid the new process, written on 0 only
 * @param[out] ports the ports it was told to bind, held; proc_connect lets go of them
 * @return 0, or -1 when no free ports were found, the log file could not be opened or the fork failed
 * @pre bin, logfile, pid and ports are not NULL.
 * @post on 0 both ports are held; on -1 none is.
 */
int proc_spawn(const conf_t *conf, const char *bin, const char *world_env, const char *world, const worker_env_t *env,
               const char *logfile, pid_t *pid, worker_ports_t *ports);

/**
 * @brief The ports are the worker's own from here on, or nobody's.
 *
 * @param ports the ports proc_spawn gave
 * @pre ports is not NULL.
 * @post nothing holds them any more; the numbers stay.
 */
void proc_let_go(worker_ports_t *ports);

/** @brief The answer of proc_connect when the process was gone before it became ready. */
#define PROC_EXITED (-2)
/**
 * @brief Waits for the worker's socket to accept and its ready marker in the log, then opens its feedback port.
 *
 * PROC_EXITED means it could not run, or could not bind its ports: a program that was told the very number can still take
 * one, so a caller may spawn again on fresh ports. A process found exited is reaped.
 *
 * @param conf the configuration (ready_timeout_ms, the wait it allows)
 * @param pid the worker's process
 * @param ports its ports, as proc_spawn gave them
 * @param logfile its log file
 * @param[out] fb_fd the feedback socket, -1 when the call fails
 * @return the command socket; -1 when it never became ready, PROC_EXITED when the process was gone before it was
 * @pre conf, ports, logfile and fb_fd are not NULL.
 * @post both sockets are connected or none is, and the daemon holds neither port any more.
 */
int proc_connect(const conf_t *conf, pid_t pid, worker_ports_t *ports, const char *logfile, int *fb_fd);

/**
 * @brief How long a worker may take to answer a command: add_timeout_ms for a command that loads or saves or opens
 * a window, never less than rpc_timeout_ms, which is every other command's.
 *
 * An add instantiates the plugin: Guitarix GxDetune takes 16.4 s on a Pi 5 and LSP Multi-Sampler x48 10.7 s. A state or a
 * preset that is loaded reads what an instantiation reads, a sample set or a cartridge, and one that is saved writes it.
 * A window loads its pictures and its fonts, and the first one of a worker starts a toolkit.
 * A worker stopped for being slow at one of them loses the sound of every plugin it holds.
 *
 * @param conf the configuration (rpc_timeout_ms, add_timeout_ms)
 * @param msg the command line
 * @return the limit in ms
 * @pre conf and msg are not NULL.
 * @post the result is conf->rpc_timeout_ms, or conf->add_timeout_ms where that is longer.
 */
int proc_limit_ms(const conf_t *conf, const char *msg);

/**
 * @brief Keeps the lines sent on a connection from now on for one packet, or sends what was kept and ends that.
 *
 * Whoever reads them is then woken once for all of them, not once a line. The kernel keeps a line no longer than 200 ms.
 *
 * @param fd a connected TCP socket; on any other nothing is kept
 * @param hold 1 to keep them, 0 to send them
 * @pre fd is a descriptor, 0 or above.
 * @post with hold 0 every line sent is on its way.
 */
void proc_hold(int fd, int hold);

/**
 * @brief Sends one command, whose reply proc_answer reads.
 *
 * Several may be on the wire of one worker: it answers them in their order. The caller keeps what waits small, so that the
 * send never waits for a worker that does not read.
 *
 * @param pid the worker's process
 * @param fd its command socket
 * @param msg the command line
 * @return RPC_OK, RPC_DIED or RPC_WAS_DEAD
 * @pre msg is not NULL.
 * @post on RPC_OK the whole line is on the wire; on RPC_WAS_DEAD nothing of it is.
 */
int proc_send(pid_t pid, int fd, const char *msg);

/**
 * @brief Reads the reply to the oldest command on the wire, and nothing of the one after it.
 *
 * A worker that does not answer within the command's limit (proc_limit_ms, from this call on), or whose reply there is no
 * memory for, is stopped as proc_term stops it (SIGTERM now, SIGKILL from proc_term_poll once PROC_TERM_GRACE_MS has passed)
 * and counts as having died with the command on the wire. It returns at once: the worker may still be leaving, and it is not
 * reaped here.
 *
 * @param conf the configuration (rpc_timeout_ms and add_timeout_ms, see proc_limit_ms)
 * @param pid the worker's process
 * @param fd its command socket
 * @param msg the command line it was sent
 * @param[out] reply on RPC_OK, the reply, malloc'd; the caller frees it. Not written otherwise
 * @return RPC_OK or RPC_DIED
 * @pre conf, msg and reply are not NULL. A limit of 0 or below waits for no answer.
 * @post on RPC_DIED for want of an answer, the worker was sent SIGTERM once its limit had passed, and no sooner.
 */
int proc_answer(const conf_t *conf, pid_t pid, int fd, const char *msg, char **reply);

/**
 * @brief Sends one command and reads its reply: proc_send, then proc_answer, with no other command on the wire.
 *
 * @param conf the configuration
 * @param pid the worker's process
 * @param fd its command socket
 * @param msg the command line
 * @param[out] reply on RPC_OK, the reply, malloc'd; the caller frees it. Not written otherwise
 * @return RPC_OK, RPC_DIED or RPC_WAS_DEAD
 * @pre conf, msg and reply are not NULL.
 * @post as proc_send's and proc_answer's.
 */
int proc_rpc(const conf_t *conf, pid_t pid, int fd, const char *msg, char **reply);

/**
 * @brief Whether `pid` has exited, without reaping it: the status stays for proc_exited.
 *
 * @param pid the process; 0 or below counts as dead
 * @return 1 when it has exited or is no child of ours, else 0
 */
int proc_dead(pid_t pid);

/**
 * @brief Whether any child of this process has exited and is not reaped, in one call for all of them, reaping none.
 *
 * The tick asks this once and asks proc_dead of each worker only when it says 1 (#368).
 *
 * @return 1 when a child has exited, or when it cannot tell (no child at all, an error); 0 when every child still runs
 */
int proc_any_exited(void);

/**
 * @brief Reaps `pid` if it has exited.
 *
 * @param pid the process; 0 or below counts as exited
 * @param[out] status its wait status, written only when the call reaped it
 * @return 1 when it has exited (or is no child of ours), else 0
 * @pre status is not NULL.
 */
int proc_exited(pid_t pid, int *status);

/** How long a worker has to leave on SIGTERM before it is sent SIGKILL. Every worker holds a JACK client, and one that is
 * killed without closing it strands the mutexes of its metadata environment in jackd for good (a pool of a few hundred,
 * nine to a client), so the worker is always asked first and closes the client in its own SIGTERM path. A worker that
 * has not left in two seconds is wedged, and killing it is all that is left. */
#define PROC_TERM_GRACE_MS 2000

/**
 * @brief Asks a worker to leave the way it can close its JACK client: SIGTERM now, and the end of PROC_TERM_GRACE_MS
 * recorded. It does not wait: the supervisor serves the others while this one leaves, calls proc_term_poll on every tick
 * (which sends SIGKILL to one still there when its grace has passed) and reaps it once proc_dead says it is gone. The
 * process is not reaped: its status stays for proc_exited. A process already asked to leave keeps its first deadline.
 *
 * @param pid the process; 0 or below, or one that has already exited, does nothing
 */
void proc_term(pid_t pid);

/**
 * @brief Sends SIGKILL to every worker asked to leave by proc_term whose PROC_TERM_GRACE_MS has passed and that is still
 * there. Called by the supervisor on every tick.
 */
void proc_term_poll(void);

/**
 * @brief Whether proc_term asked this process to leave and it has not been reaped yet; the answer is not cleared.
 *
 * @param pid the process
 * @return 1 when it is leaving, 0 when not
 */
int proc_leaving(pid_t pid);

/**
 * @brief Whether proc_term sent this process a signal: the daemon ended it, it did not die of its own. A worker
 * that exits on SIGTERM leaves with status 0, which looks like no crash at all, so the supervisor asks this before it
 * reads the death as one that blames the last verb. Asking clears the answer, and the process is reaped after.
 *
 * @param pid the process
 * @return 1 when the daemon stopped it, 0 when not
 */
int proc_stopped_by_us(pid_t pid);

/**
 * @brief Stops a worker as proc_term does, waiting for it, and reaps it: SIGKILL after PROC_TERM_GRACE_MS. For a worker
 * nobody serves any more (retired, failed to start, the daemon ending); the supervisor loop never waits like this.
 *
 * @param pid the process; 0 or below does nothing
 */
void proc_stop(pid_t pid);

/**
 * @brief Applies the cpu list and the nice value of `env` to every thread of the process.
 *
 * @param pid the process
 * @param env the environment; a field that leaves things alone is skipped, and so is a cpu list that does not parse
 * @pre env is not NULL.
 */
void proc_apply_env(pid_t pid, const worker_env_t *env);

/**
 * @brief Moves every thread of the process whose cpu mask is the list `from` to the list `to`.
 *
 * A thread pinned to anything else (a CLAP thread pool's helper on one core of its own) keeps its mask, so a policy
 * that changes its mask moves only what it placed (docs/placement.md, Lending the reserved core).
 *
 * @param pid the process; 0 or below does nothing
 * @param from the mask the threads moved have now, a cpu list
 * @param to the mask they are given, a cpu list
 * @pre from and to are not NULL.
 * @return the threads moved, or -1 when a list does not parse or the process has no threads left to read.
 * @post every thread read whose mask was `from` has the mask `to`, unless the kernel refused it.
 */
int proc_repin(pid_t pid, const char *from, const char *to);

/**
 * @brief Logs on stderr a nice of `env` that the worker `pid` does not have.
 *
 * setpriority is refused to a process without privilege that lowers a nice below its own.
 *
 * @param pid the process
 * @param env the environment
 * @pre env is not NULL.
 */
void proc_env_report(pid_t pid, const worker_env_t *env);

/**
 * @brief A function that reads the version the data of `bundle` gives the plugin `uri`.
 *
 * The version is the plugin's lv2:minorVersion and lv2:microVersion; proc_find_lv2_bundle sets both to 0 before the
 * call, so one that is not stated may be left alone. It looks up no bundle itself: the lookup that asks it is not over.
 *
 * @param bundle the bundle's directory
 * @param uri the plugin's uri
 * @param[out] minor the minor version
 * @param[out] micro the micro version
 */
typedef void (*proc_lv2_version_fn)(const char *bundle, const char *uri, long *minor, long *micro);

/**
 * @brief The bundle of LV2_PATH that is the plugin `uri`, by plugin-db's declared rule (PLUGIN_DB_BUNDLE_RULES,
 *        newest-version).
 *
 * Of the bundles that realise it (the manifest names it, and it or a Turtle file it links holds a plugin binary, never
 * only a ui:binary; or, when none does, that name it), the highest version `version` reads
 * (none read, NULL, is all of version 0), and of equal versions the first in the path, each directory's bundles in
 * byte order of their names. A bundle found realising the plugin is remembered by search path and uri, and answered
 * again with only its manifest read while no directory of the path has changed. A plugin not looked up before is found
 * in the texts of the path's manifests, kept from the last lookup: the path is listed again when a directory of it has
 * changed, and a manifest read again when its file is another one than the text was read from.
 *
 * @param lv2_path the search path
 * @param uri the plugin's uri
 * @param version reads a bundle's version, or NULL for none
 * @return the bundle's directory, malloc'd; NULL if none, or when memory ran out
 * PRE: lv2_path and uri are not NULL.
 * POST: the answer is the one the path's manifests give now; the caller frees it.
 * @note Not thread-safe: what is remembered has no lock; the daemon calls it on its main thread only.
 */
char *proc_find_lv2_bundle(const char *lv2_path, const char *uri, proc_lv2_version_fn version);
/**
 * @brief Hands every data bundle of the plugin `uri` to `fn`, until `fn` answers non-zero.
 *
 * A data bundle is a bundle of LV2_PATH whose manifest names `uri` and holds no binary (a preset bundle, the user's
 * or one a distribution ships, a MOD GUI). They come in the path's order, the bundles of a directory in byte order of
 * their names. They are remembered by search path and uri, and while no directory of the path has changed since (no
 * bundle added or removed) they are handed on again with no manifest looked at.
 *
 * @param lv2_path the search path
 * @param uri the plugin's uri
 * @param fn called for each bundle with `ctx` and the bundle's directory; non-zero stops the walk
 * @param ctx handed to `fn`
 * @return how many bundles, or -1 when stopped or short of memory
 * PRE: lv2_path, uri and fn are not NULL.
 * POST: `fn` had each of them once, or the answer is -1.
 * @note Not thread-safe: what is remembered has no lock; the daemon calls it on its main thread only.
 */
int proc_lv2_preset_bundles(const char *lv2_path, const char *uri, int (*fn)(void *ctx, const char *bundle), void *ctx);
/**
 * @brief Reads the bundles of the search path and their manifests, for the lookups to come: no lookup is the first then.
 *
 * @param lv2_path the LV2 search path
 * PRE: lv2_path is not NULL.
 * POST: the lookups answer as they would without it; short of memory nothing is kept.
 */
void proc_lv2_look(const char *lv2_path);
/** @brief How many manifests, and files they link, the lookups have read: what a test counts to see none read twice. */
extern unsigned long proc_manifest_reads;
/** @brief How many times a lookup went over every bundle of a path: what a test counts to see one done for two answers. */
extern unsigned long proc_path_looks;

/**
 * @brief The file `name` of `bundle` as it is now: what proc_same_file tells a file from another by.
 *
 * @param bundle the bundle's directory
 * @param name the file's name in it
 * @return its stat; all 0 when it is not there
 * PRE: bundle and name are not NULL.
 * POST: none.
 */
struct stat proc_file_now(const char *bundle, const char *name);

/**
 * @brief Whether a file is still the one it was: not another in its place, and not written to.
 *
 * By its device, inode, size and change time, which no one sets by hand.
 *
 * @param a one reading of proc_file_now
 * @param b the other
 * @return 1 when they are of the same file unchanged, or both of none; 0 otherwise
 * PRE: a and b are not NULL.
 * POST: none.
 */
int proc_same_file(const struct stat *a, const struct stat *b);

/**
 * @brief Whether `bin` is executable, by path or on PATH.
 *
 * @param bin the program; a name with a slash is a path
 * @return non-zero when it is
 * @pre bin is not NULL.
 */
int proc_have_binary(const char *bin);

/**
 * @brief What a program prints on its standard output.
 *
 * Runs argv (found on PATH when its name holds no '/'; stdin /dev/null, stderr dropped), reads what it prints until it
 * ends its output, out is full or timeout_ms is over, and ends it if it has not ended by then.
 *
 * @param argv the program and its arguments, NULL last
 * @param timeout_ms how long the program may take
 * @param[out] out what it printed, a string
 * @param size the size of out
 * @param[out] ended 1 when out holds all it printed, 0 when it was cut by the time or by size
 * @return the length of out (0 for a program that is not there: it prints nothing), -1 when none could be started
 * PRE: argv, argv[0], out and ended are not NULL; size is over 1.
 * POST: out is a string shorter than size; the child is reaped before the return, on every path.
 */
int proc_output(const char *const argv[], int timeout_ms, char *out, size_t size, int *ended);

/**
 * @brief One number a worker program declares in its --capabilities, word=\<number\> on a line of its own.
 *
 * Runs `bin --capabilities` (stdin /dev/null, stderr dropped), reads at most 4 KB of what it prints for at most
 * timeout_ms, and ends it if it has not ended by then. A program that does not know the option, or prints no such line,
 * declares nothing: the caller keeps no copy of the number either way.
 *
 * @param bin the program, as proc_have_binary takes it
 * @param word the word before the '=', such as "chain_members"
 * @param timeout_ms how long the program may take
 * @param[out] value the number, untouched unless 1 is returned
 * @return 1 when a line word=\<n\> with n > 0 was printed, 0 when none was, -1 when the program could not be run
 * PRE: bin, word and value are not NULL; word holds no '=' and no newline.
 * POST: the child is reaped before the return, on every path.
 */
int proc_capability(const char *bin, const char *word, int timeout_ms, long *value);

/**
 * @brief The monotonic clock, in milliseconds.
 *
 * @return the time
 */
int64_t proc_now_ms(void);

/**
 * @brief utime and stime of the text of /proc/\<pid\>/stat, in clock ticks.
 *
 * They are read from the fields after the last ')', since the command name before it may hold spaces and parentheses.
 *
 * @param text the text of /proc/\<pid\>/stat
 * @param[out] utime the user time; may be written when the call fails
 * @param[out] stime the system time, written on 0 only
 * @return 0, or -1 when the text is not what the kernel writes
 * @pre No argument is NULL.
 */
int proc_parse_stat(const char *text, long long *utime, long long *stime);
/**
 * @brief The Pss line of the text of /proc/\<pid\>/smaps_rollup, in kB.
 *
 * @param text the text of /proc/\<pid\>/smaps_rollup
 * @param[out] kb the value, written on 0 only
 * @return 0, or -1 when there is no Pss line in the form the kernel writes
 * @pre kb is not NULL.
 */
int proc_parse_pss(const char *text, long long *kb);
/**
 * @brief One file of a process under /proc, whole and with a NUL behind it.
 *
 * @param pid the process
 * @param name the file, as "stat" or "environ"
 * @param[out] buf where it goes
 * @param size the bytes of buf, one of them the NUL's
 * @return the bytes read, 0 for an empty file; -1 when it cannot be read or does not fit, and buf then holds nothing to use
 * @pre name and buf are not NULL and size is above 0.
 * @post The file is closed; on 0 or more, buf[result] is NUL.
 */
ssize_t proc_file(pid_t pid, const char *name, char *buf, size_t size);
/**
 * @brief Seconds of CPU (utime + stime) the process has used.
 *
 * @param pid the process
 * @param[out] seconds the CPU time, written on 0 only
 * @return 0, or -1 when the process or the file is gone, or its text is not what the kernel writes
 * @pre seconds is not NULL.
 * @post On 0 *seconds is 0 or more; on -1 it is as it was.
 */
int proc_cpu_seconds(pid_t pid, double *seconds);
/**
 * @brief The Pss of the process, in kB.
 *
 * @param pid the process
 * @param[out] kb the value, written on 0 only
 * @return 0, or -1 when the process or the file is gone, or it holds no Pss line
 * @pre kb is not NULL.
 * @post On 0 *kb is 0 or more; on -1 it is as it was.
 */
int proc_pss_kb(pid_t pid, long long *kb);

#endif
