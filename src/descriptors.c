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

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <omx-contract/check.h>
#include <plugin-hostd-protocol/errors.h>
#include <plugin-db/pin.h>
#include <plugin-hostd-protocol/surface.h>

#include "added.h"
#include "describe.h"
#include "confine.h"
#include "descriptors.h"
#include "formats.h"
#include "home.h"
#include "json.h"
#include "pins.h"
#include "proc.h"
#include "supervisor.h"
#include "writer.h"

/* one scan, by the files it describes, in two stages: the descriptor (describe), then, once it is in place, the panel
 * filed under its name (panel). Running while pid > 0; code is the descriptor's SUCCESS or the code it ended with,
 * panel_code the panel's */
typedef struct SCAN_T {
    char format[16];
    char *id;
    char hash[PHD_DESCRIPTOR_HASH_LEN + 1];
    char *uri;
    char *target;
    char name[PATH_MAX];
    char tmp[PATH_MAX];
    char log[PATH_MAX];
    pid_t pid;
    int panel;
    int placing;    /* its file is with the writer: the stage ends when that lands */
    int code, panel_code;
} scan_t;

static conf_t *g_conf;
static scan_t *g_scans;
static int g_nscans;
static unsigned g_seq;
static added_list_t g_added;    /* the adds whose scan is not started yet */

/* the installed scanner by the two words it prints of itself, which a descriptor it wrote carries as `scan` (omx-contract
 * docs/descriptors.md): asked once, by the daemon's start, and read again from every descriptor a scan writes. Empty: not
 * known, and every descriptor counts */
#define SCANNER_WORD_MAX 64
#define SCANNER_ANSWER_MS 3000      /* a scanner that says nothing by then is not known */
typedef struct SCANNER_T { char name[SCANNER_WORD_MAX], version[SCANNER_WORD_MAX]; } scanner_t;
static scanner_t g_scanner;

/* the question of the start: its child until it is reaped, the pipe it answers on until it has, or its time is over */
static struct { pid_t pid; int fd; int64_t until_ms; char text[4 * SCANNER_WORD_MAX]; size_t len; } g_question = { .fd = -1 };

/* ---------------------------------------------------------------- the directories */

/** the default folder of subdir: the caller's state folder (home_state_path), the system one run as root with no
 * XDG_STATE_HOME or for a caller with no state folder of its own (PHD_DIR_DEFAULT_TEXT).
 * PRE: dir holds size bytes, size > 0; subdir is not NULL.
 * POST: dir holds a non-empty path, cut at size. */
static void state_default(char *dir, size_t size, const char *subdir)
{
    OMXC_PRE(dir != NULL && size > 0 && subdir != NULL);
    /* root (a system service) and a caller with no state directory of its own take the system one */
    if ((!home_state_dir() && geteuid() == 0) || home_state_path(dir, size, subdir) != 0)
        snprintf(dir, size, PHD_DIR_SYSTEM_STATE_HOME "/%s", subdir);
    OMXC_POST(dir[0] != '\0');
}

/* the directory and its parents, each made PHD_DIR_MODE when missing; 0, or -1 with errno */
static int make_dirs(const char *path)
{
    char buf[PATH_MAX], *slash;
    struct stat st;

    if (snprintf(buf, sizeof(buf), "%s", path) >= (int)sizeof(buf))
    {
        errno = ENAMETOOLONG;
        return -1;
    }
    for (slash = buf + 1; (slash = strchr(slash, '/')); slash++)
    {
        *slash = '\0';
        if (mkdir(buf, PHD_DIR_MODE) != 0 && errno != EEXIST)
            return -1;
        *slash = '/';
    }
    if (mkdir(buf, PHD_DIR_MODE) != 0 && errno != EEXIST)
        return -1;
    if (stat(buf, &st) != 0)
        return -1;
    if (!S_ISDIR(st.st_mode))
    {
        errno = ENOTDIR;
        return -1;
    }
    return 0;
}

/* whether a file can be made in the directory: a write is tried, which a read-only mount refuses even to root */
static int writable(const char *dir)
{
    char probe[PATH_MAX];
    int fd;

    snprintf(probe, sizeof(probe), "%s/.plugin-hostd-write.%d", dir, (int)getpid());
    fd = open(probe, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd < 0)
        return -1;
    close(fd);
    unlink(probe);
    return 0;
}

static int dir_ready(const char *key, char *dir, size_t size, const char *subdir)
{
    if (!*dir)
        state_default(dir, size, subdir);
    if (make_dirs(dir) != 0 || writable(dir) != 0)
    {
        fprintf(stderr, "plugin-hostd: %s %s: %s: resp %d\n", key, dir, strerror(errno), OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP);
        return OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP;
    }
    return SUCCESS;
}

/* ---------------------------------------------------------------- the installed scanner */

/** the installed scanner is the one of the object, as a scanner prints itself or as a descriptor carries it; one without
 * both its words, or with a word longer than any scanner's, makes it not known
 * PRE: none: scan may be NULL, an object that names none.
 * POST: both words of g_scanner are set, or none. */
static void scanner_set(const cJSON *scan)
{
    const char *name = scan ? jstr(scan, "scanner") : NULL, *version = scan ? jstr(scan, "version") : NULL;

    memset(&g_scanner, 0, sizeof(g_scanner));
    if (name && *name && version && *version && strlen(name) < sizeof(g_scanner.name) &&
        strlen(version) < sizeof(g_scanner.version))
    {
        strcpy(g_scanner.name, name);
        strcpy(g_scanner.version, version);
    }
    OMXC_POST(!g_scanner.name[0] == !g_scanner.version[0]);
}

/** asks the probe which scanner is installed, beside the rest of the daemon's start: nothing waits for the answer here
 * PRE: the probe's name is in the configuration, and no question runs.
 * POST: none: with no probe, or no process for it, no question runs and the scanner is not known. */
static void scanner_ask(void)
{
    int answer[2], null;
    pid_t parent = getpid();

    OMXC_PRE(g_conf != NULL && g_question.fd < 0);
    if (!proc_have_binary(g_conf->probe) || pipe2(answer, O_CLOEXEC) != 0)
        return;
    null = open("/dev/null", O_RDWR | O_CLOEXEC);
    g_question.pid = fork();
    if (g_question.pid == 0)
    {
        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() != parent)
            _exit(127);
        if (null >= 0)
        {
            dup2(null, STDIN_FILENO);
            dup2(null, STDERR_FILENO);
        }
        dup2(answer[1], STDOUT_FILENO);
        signal(SIGPIPE, SIG_DFL);
        if (proc_confine(NULL, 0) != 0)
            _exit(127);
        execlp(g_conf->probe, g_conf->probe, "describe", "--scanner", (char *)NULL);
        _exit(127);
    }
    close(answer[1]);
    if (null >= 0)
        close(null);
    if (g_question.pid < 0)
    {
        close(answer[0]);
        g_question.pid = 0;
        return;
    }
    g_question.fd = answer[0];
    g_question.len = 0;
    g_question.until_ms = proc_now_ms() + SCANNER_ANSWER_MS;
}

/** reads the answer about the installed scanner, waiting for it when wait is not 0, SCANNER_ANSWER_MS from the question at
 * most; one that is not there by then is not waited for again
 * PRE: none.
 * POST: 1 with the question over, answered or not; 0 only without a wait, while its answer may still come. */
static int scanner_answered(int wait)
{
    ssize_t n = 1;
    cJSON *scan;

    while (g_question.fd >= 0)
    {
        struct pollfd answer = { g_question.fd, POLLIN, 0 };
        int64_t left = g_question.until_ms - proc_now_ms();
        int ready = poll(&answer, 1, wait && left > 0 ? (int)left : 0);

        if (ready < 0 && errno == EINTR)
            continue;
        if (ready > 0 && g_question.len + 1 < sizeof(g_question.text))
            n = read(g_question.fd, g_question.text + g_question.len, sizeof(g_question.text) - 1 - g_question.len);
        else if (ready == 0 && left > 0)
        {
            /* poll may end a moment before the limit it was given */
            if (wait)
                continue;
            break;
        }
        else
            n = 0;
        if (n > 0)
        {
            g_question.len += (size_t)n;
            continue;
        }
        /* its end, a text longer than any answer, or its time is over: the child is reaped by the tick */
        close(g_question.fd);
        g_question.fd = -1;
        if (ready <= 0)
        {
            kill(g_question.pid, SIGKILL);
            fprintf(stderr, "plugin-hostd: %s names no scanner within %d ms: the descriptors are taken as they are\n", g_conf->probe,
                    SCANNER_ANSWER_MS);
        }
        g_question.text[ready > 0 ? g_question.len : 0] = '\0';
        scan = jparse(g_question.text);
        scanner_set(scan);
        cJSON_Delete(scan);
    }
    OMXC_POST(g_question.fd < 0 || !wait);
    return g_question.fd < 0;
}

/** @brief whether the installed scanner is known, or known not to answer; descriptors.h says more
 *
 * PRE: none.
 * POST: none: it waits for nothing.
 */
int descriptors_ready(void)
{
    return scanner_answered(0);
}

/** @brief resolves descriptor_dir and asks which scanner is installed; descriptors.h says more
 *
 * PRE: conf is not NULL.
 * POST: with SUCCESS the directory is named.
 */
int descriptors_init(conf_t *conf)
{
    OMXC_PRE(conf != NULL);
    g_conf = conf;
    if (dir_ready("descriptor_dir", conf->descriptor_dir, sizeof(conf->descriptor_dir), PHD_DIR_DESCRIPTORS_SUBDIR))
        return OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP;
    scanner_ask();
    OMXC_POST(conf->descriptor_dir[0] != '\0');
    return SUCCESS;
}

/* ---------------------------------------------------------------- what a plugin's files are */

/* every character outside [A-Za-z0-9._-] as PHD_DESCRIPTOR_SAFE_CHAR, as plugin-qualify's scanners write it */
static void encode(const char *in, char *out, size_t size)
{
    size_t o = 0;

    for (; *in && o + 1 < size; in++)
    {
        unsigned char c = (unsigned char)*in;

        out[o++] = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' ||
                   c == '_' || c == '-' ? (char)c : PHD_DESCRIPTOR_SAFE_CHAR;
    }
    out[o] = '\0';
}

/** The scan's target (describe's clap:<path>#<id> or lv2:<uri>), its format, id and the hash of its binary as it is
 * now.
 * PRE: uri, target, format, id and hash are not NULL, tsize is the size of target; full may be NULL.
 * POST: 0 and all of them hold, or -1 for a plugin whose binary cannot be found or read, or a format with no binary or that
 * describe does not know. */
static int identify_full(const char *uri, char *target, size_t tsize, const char **format, const char **id,
                         char hash[PHD_DESCRIPTOR_HASH_LEN + 1], char full[PHD_SHA256_HEX_LEN + 1])
{
    const char *fwd;
    int fmt = format_of_uri(uri, &fwd), fd, rc = -1;
    const format_t *f = fmt >= 0 ? format_at(fmt) : NULL;
    char binary[PATH_MAX], hex[PHD_SHA256_HEX_LEN + 1];
    struct stat st;

    OMXC_PRE(target != NULL && tsize > 0 && format != NULL && id != NULL && hash != NULL);
    if (!f || !f->binary)
        return -1;
    if (f->prefix && strncmp(fwd, f->prefix, strlen(f->prefix)))
        snprintf(target, tsize, "%s%s", f->prefix, fwd);
    else
        snprintf(target, tsize, "%s", fwd);
    if ((*format = describe_format(target)) == NULL || (*id = describe_id(target)) == NULL)
        return -1;
    if (f->binary(fwd, f->search ? f->search(g_conf) : NULL, binary, sizeof(binary)) != 0)
        return -1;
    if ((fd = open(binary, O_RDONLY | O_CLOEXEC)) < 0)
        return -1;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && pins_fd_digest(fd, &st, hex) == 0)
    {
        snprintf(hash, PHD_DESCRIPTOR_HASH_LEN + 1, "%s", hex);
        if (full)
            snprintf(full, PHD_SHA256_HEX_LEN + 1, "%s", hex);
        rc = 0;
    }
    close(fd);
    OMXC_POST(rc != 0 || (*format != NULL && *id != NULL && strlen(hash) == PHD_DESCRIPTOR_HASH_LEN));
    return rc;
}

static int identify(const char *uri, char *target, size_t tsize, const char **format, const char **id,
                    char hash[PHD_DESCRIPTOR_HASH_LEN + 1])
{
    return identify_full(uri, target, tsize, format, id, hash, NULL);
}

/** the JSON document of the file, or NULL for one that cannot be read or is none
 * PRE: path is not NULL.
 * POST: none: the caller deletes the document. */
static cJSON *read_document(const char *path)
{
    sb_t text = { .keep_going = 1 };
    cJSON *doc;
    int fd;

    OMXC_PRE(path != NULL);
    if ((fd = open(path, O_RDONLY | O_CLOEXEC)) >= 0)
    {
        char buf[65536];
        ssize_t n;

        while ((n = read(fd, buf, sizeof(buf))) > 0)
            sb_put(&text, buf, (size_t)n);
        close(fd);
    }
    doc = text.len ? jparse(text.s) : NULL;
    free(text.s);
    return doc;
}

/** whether the descriptor counts as the plugin's: what another scanner than the installed one wrote, or one that did not say
 * which it was, does not, since what that scanner read wrong stays wrong in it (omx-contract docs/descriptors.md, `scan`). A
 * descriptor no scan wrote is its owner's and always counts
 * PRE: path is not NULL.
 * POST: 1 while the installed scanner is not known. */
static int descriptor_counts(const char *path)
{
    const char *origin, *name, *version;
    cJSON *doc;
    int counts;

    OMXC_PRE(path != NULL);
    scanner_answered(1);
    if (!g_scanner.name[0])
        return 1;
    doc = read_document(path);
    origin = jstr(doc, "origin");
    name = jstr(jget(doc, "scan"), "scanner");
    version = jstr(jget(doc, "scan"), "version");
    counts = doc && ((origin && strcmp(origin, "scanned")) ||
                     (name && version && !strcmp(name, g_scanner.name) && !strcmp(version, g_scanner.version)));
    cJSON_Delete(doc);
    OMXC_POST(counts || g_scanner.name[0]);
    return counts;
}

/** the descriptor of the binary, by its name's id and hash, into path: one that counts, or, with any, whichever is there
 * PRE: id, hash and path are not NULL; size > 0.
 * POST: 0 with a path that is not empty, or -1 when there is none. */
static int descriptor_find(const char *id, const char *hash, char *path, size_t size, int any)
{
    const char *dir = g_conf->descriptor_dir;
    char prefix[PATH_MAX], suffix[PHD_DESCRIPTOR_HASH_LEN + 8];
    size_t plen, slen;
    struct dirent *e;
    DIR *d;
    int found = -1;

    OMXC_PRE(id != NULL && hash != NULL && path != NULL && size > 0);
    encode(id, prefix, sizeof(prefix) - 1);
    strcat(prefix, "@");
    snprintf(suffix, sizeof(suffix), "-%s.json", hash);
    plen = strlen(prefix);
    slen = strlen(suffix);
    if ((d = opendir(dir)) == NULL)
        return -1;
    while (found && (e = readdir(d)) != NULL)
    {
        size_t len = strlen(e->d_name);

        if (len > plen + slen && !strncmp(e->d_name, prefix, plen) && !strcmp(e->d_name + len - slen, suffix))
        {
            snprintf(path, size, "%s/%s", dir, e->d_name);
            found = any || descriptor_counts(path) ? 0 : -1;
        }
    }
    closedir(d);
    OMXC_POST(found == -1 || (found == 0 && *path));
    return found;
}

/** the descriptor of the binary that counts, by its name's id and hash, into path
 * PRE: id, hash and path are not NULL; size > 0.
 * POST: 0 with a path that is not empty, or -1 when there is none. */
static int lookup(const char *id, const char *hash, char *path, size_t size)
{
    int found;

    OMXC_PRE(id != NULL && hash != NULL && path != NULL && size > 0);
    found = descriptor_find(id, hash, path, size, 0);
    OMXC_POST(found == -1 || (found == 0 && *path));
    return found;
}

static scan_t *scan_of(const char *format, const char *id, const char *hash)
{
    int n;

    for (n = 0; n < g_nscans; n++)
        if (!strcmp(g_scans[n].format, format) && !strcmp(g_scans[n].id, id) && !strcmp(g_scans[n].hash, hash))
            return &g_scans[n];
    return NULL;
}

/* the panel file of a descriptor's name: <descriptor_dir>/panels/<name> */
static void panel_path(const char *name, char *path, size_t size)
{
    snprintf(path, size, "%s/" PHD_PANEL_SUBDIR "/%s", g_conf->descriptor_dir, name);
}

/* ---------------------------------------------------------------- the scan */

static void scan_failed(scan_t *s, int code, const char *why)
{
    fprintf(stderr, "plugin-hostd: %s: the scan wrote no %s (%s), its log %s: resp %d\n", s->uri,
            s->panel ? "panel" : "descriptor", why, s->log, code);
    if (*s->tmp)
        unlink(s->tmp);
    s->tmp[0] = '\0';
    s->pid = 0;
    if (!s->panel)
        s->code = code;
    s->panel_code = code;
}

/* the stage's child, <probe> describe|panel <target>, its stdout into a file of the directory it is filed in */
static void scan_start(scan_t *s, int panel)
{
    char dir[PATH_MAX];
    int out, log, null;
    pid_t pid;

    s->panel = panel;
    if (!panel)
        s->code = OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_PENDING_RESP;
    s->panel_code = OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_PENDING_RESP;
    s->tmp[0] = '\0';
    if (panel)
        snprintf(dir, sizeof(dir), "%s/" PHD_PANEL_SUBDIR, g_conf->descriptor_dir);
    else
        snprintf(dir, sizeof(dir), "%s", g_conf->descriptor_dir);
    snprintf(s->log, sizeof(s->log), "%s/scan-%s-%s%s.log", sup_root(), s->format, s->hash, panel ? "-panel" : "");
    if (!proc_have_binary(g_conf->probe))
    {
        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_SCAN_FAILED_RESP, "the probe is not installed");
        return;
    }
    snprintf(s->tmp, sizeof(s->tmp), "%s/.%s.%d.%u.tmp", dir, s->hash, (int)getpid(), g_seq++);
    if (make_dirs(dir) != 0 || (out = open(s->tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600)) < 0)
    {
        char why[PATH_MAX + 64];

        snprintf(why, sizeof(why), "descriptor_dir %s: %s", dir, strerror(errno));
        s->tmp[0] = '\0';
        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP, why);
        return;
    }
    log = open(s->log, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    null = open("/dev/null", O_RDONLY | O_CLOEXEC);
    pid = fork();
    if (pid == 0)
    {
        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1)
            _exit(127);
        dup2(null >= 0 ? null : out, STDIN_FILENO);
        dup2(out, STDOUT_FILENO);
        dup2(log >= 0 ? log : out, STDERR_FILENO);
        signal(SIGPIPE, SIG_DFL);
        if (proc_confine(NULL, 0) != 0)
            _exit(127);
        execlp(g_conf->probe, g_conf->probe, panel ? "panel" : "describe", s->target, (char *)NULL);
        _exit(127);
    }
    close(out);
    if (log >= 0)
        close(log);
    if (null >= 0)
        close(null);
    if (pid < 0)
    {
        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_SCAN_FAILED_RESP, strerror(errno));
        return;
    }
    s->pid = pid;
}

/** the plugin has its descriptor, at path: what is left to scan is its panel, or nothing where that is there too
 * PRE: s and path are not NULL; path names a file in a directory.
 * POST: s->code is SUCCESS. */
static void scan_described(scan_t *s, const char *path)
{
    char panel[PATH_MAX];

    OMXC_PRE(s != NULL && path != NULL && strrchr(path, '/') != NULL);
    snprintf(s->name, sizeof(s->name), "%s", strrchr(path, '/') + 1);
    s->code = SUCCESS;
    panel_path(s->name, panel, sizeof(panel));
    if (access(panel, F_OK) == 0)
        s->panel_code = SUCCESS;
    else
        scan_start(s, 1);
    OMXC_POST(s->code == SUCCESS);
}

/* the target as the probe takes it: the uri as it is written, a CLAP's file name still percent-encoded. The probe decodes
 * it once, where it reads the uri (plugin-hostd#414); decoding it here too would decode a file named a%2520b.clap twice.
 * Pre: target is not NULL. Post: a malloc'd copy of target, or NULL when there is no memory. */
static char *probe_target(const char *target)
{
    return strdup(target);
}

/** starts the scan of the plugin, unless its files have a descriptor with its panel or a scan of them runs
 * PRE: uri is not NULL.
 * POST: none: a plugin whose files cannot be read, or no memory for the scan, starts none. */
static void scan_added(const char *uri)
{
    char target[PATH_MAX + 16], hash[PHD_DESCRIPTOR_HASH_LEN + 1], path[PATH_MAX];
    const char *format, *id;
    scan_t *s;

    char panel[PATH_MAX], *new_uri, *new_target, *new_id;
    int described;

    OMXC_PRE(uri != NULL);
    if (!g_conf || identify(uri, target, sizeof(target), &format, &id, hash) != 0)
        return;
    /* a descriptor in place with its panel is done; one without (written before the panel stage, or its panel stage
     * failed) has only its panel scanned */
    if ((described = lookup(id, hash, path, sizeof(path)) == 0))
    {
        panel_path(strrchr(path, '/') + 1, panel, sizeof(panel));
        if (access(panel, F_OK) == 0)
            return;
    }
    s = scan_of(format, id, hash);
    if (s && (s->pid > 0 || s->placing))
        return;
    /* no memory for its words is no scan this time; the next add of the plugin asks again */
    new_uri = strdup(uri);
    new_target = probe_target(target);
    new_id = s ? NULL : strdup(id);
    if (!new_uri || !new_target || (!s && !new_id))
    {
        free(new_uri);
        free(new_target);
        free(new_id);
        return;
    }
    if (!s)
    {
        scan_t *grown = realloc(g_scans, (size_t)(g_nscans + 1) * sizeof(scan_t));

        if (!grown)
        {
            free(new_uri);
            free(new_target);
            free(new_id);
            return;
        }
        g_scans = grown;
        s = &g_scans[g_nscans++];
        memset(s, 0, sizeof(*s));
        snprintf(s->format, sizeof(s->format), "%s", format);
        snprintf(s->hash, sizeof(s->hash), "%s", hash);
        s->id = new_id;
    }
    free(s->uri);
    s->uri = new_uri;
    free(s->target);
    s->target = new_target;
    if (described)
        scan_described(s, path);
    else
        scan_start(s, 0);
}

/** @brief notes the add; with no memory to note it its scan starts at once
 *
 * PRE: uri is not NULL.
 * POST: none: no file of the plugin is read when the add is noted.
 */
void descriptors_add(const char *uri)
{
    OMXC_PRE(uri != NULL);
    if (added_note(&g_added, uri, 0) != 0)
        scan_added(uri);
}

/** @brief starts the scan of the oldest add when it may; descriptors.h says when
 *
 * PRE: none.
 * POST: one add at most has left the list.
 */
int descriptors_settle(int quiet)
{
    added_t *a = added_due(&g_added, quiet);
    int left = a != NULL;

    if (a)
        scan_added(a->uri);
    added_free(a);
    OMXC_POST(left || !quiet || !g_added.first);
    return left;
}

/** starts the scans of the plugin's adds that wait, for whoever asks what they give
 * PRE: uri is not NULL.
 * POST: no add of the plugin waits. */
static void settle_plugin(const char *uri)
{
    added_t *a;

    OMXC_PRE(uri != NULL);
    while ((a = added_take(&g_added, uri)) != NULL)
    {
        scan_added(a->uri);
        added_free(a);
    }
    OMXC_POST(!added_waits(&g_added, uri));
}

/** the scan's stdout as a document of its stage, or NULL: read back; the writer fsyncs it as it puts it in place
 * PRE: s is not NULL.
 * POST: a document is an object that holds a plugin. */
static cJSON *scan_output(scan_t *s)
{
    cJSON *doc;

    OMXC_PRE(s != NULL);
    doc = read_document(s->tmp);
    if (doc && (!cJSON_IsObject(doc) || !jget(doc, "plugin") || (s->panel && !jget(doc, "panel"))))
    {
        cJSON_Delete(doc);
        doc = NULL;
    }
    OMXC_POST(!doc || jget(doc, "plugin") != NULL);
    return doc;
}

/* the writer put a scan's file in place, or could not: the stage it was in ends here, on the loop. A descriptor in
 * place starts the panel stage */
static void placed(void *arg, int err)
{
    int n = (int)(intptr_t)arg;
    scan_t *s;

    if (n < 0 || n >= g_nscans)
        return;
    s = &g_scans[n];
    s->placing = 0;
    if (err)
    {
        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP, strerror(err));
        return;
    }
    s->tmp[0] = '\0';
    unlink(s->log);
    if (s->panel)
        s->panel_code = SUCCESS;
    else
    {
        s->code = SUCCESS;
        scan_start(s, 1);
    }
}

/* the scan's file to be moved into place as final by the writer: the command loop never waits on the disk, and the stage
 * stays pending until it lands. 0, or -1 with the scan failed */
static int scan_file(scan_t *s, const char *final)
{
    s->placing = 1;
    if (writer_place(s->tmp, final, placed, (void *)(intptr_t)(s - g_scans), "%s: %s; the scan's file is not kept") != 0)
    {
        s->placing = 0;
        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP, "too many writes wait");
        return -1;
    }
    return 0;
}

/** the scan's stdout is a descriptor: named for its version and moved into place, over the one another scanner wrote;
 * then the panel stage starts. The panel stage's stdout is the panel, filed under the descriptor's name. The scanner a
 * descriptor names is the installed one from here on: omx-clap can be updated under a daemon that runs. A descriptor that
 * counts and came while the scan ran, its owner's, stays with its panel: the scan's own is dropped
 * PRE: s is a scan whose child has ended with status.
 * POST: no child of the stage is left. */
static void scan_ended(scan_t *s, int status)
{
    char final[PATH_MAX], enc_id[PATH_MAX / 2], enc_version[256], why[64];
    const char *dir = g_conf->descriptor_dir;
    cJSON *doc;
    const char *version;

    OMXC_PRE(s != NULL && s->pid > 0);
    s->pid = 0;
    OMXC_POST(s->pid == 0);
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0)
    {
        if (WIFSIGNALED(status))
            snprintf(why, sizeof(why), "killed by signal %d", WTERMSIG(status));
        else
            snprintf(why, sizeof(why), "the probe exited %d", WEXITSTATUS(status));
        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_SCAN_FAILED_RESP, why);
        return;
    }
    if ((doc = scan_output(s)) == NULL)
    {
        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_SCAN_FAILED_RESP, s->panel ? "its output is no panel" : "its output is no descriptor");
        return;
    }
    if (s->panel)
    {
        cJSON_Delete(doc);
        panel_path(s->name, final, sizeof(final));
        scan_file(s, final);
        return;
    }
    version = jstr(jget(doc, "plugin"), "version");
    encode(s->id, enc_id, sizeof(enc_id));
    encode(version && *version ? version : PHD_DESCRIPTOR_NO_VERSION, enc_version, sizeof(enc_version));
    scanner_answered(1);
    scanner_set(jget(doc, "scan"));
    cJSON_Delete(doc);
    if (lookup(s->id, s->hash, final, sizeof(final)) == 0)
    {
        unlink(s->tmp);
        s->tmp[0] = '\0';
        unlink(s->log);
        scan_described(s, final);
        return;
    }
    snprintf(s->name, sizeof(s->name), "%s@%s-%s.json", enc_id, enc_version, s->hash);
    /* the panel of the descriptor this one replaces goes first: a daemon that ends between the two stages leaves a
     * descriptor without a panel, which the next add scans, and never one with another scan's */
    panel_path(s->name, final, sizeof(final));
    unlink(final);
    snprintf(final, sizeof(final), "%s/%s", dir, s->name);
    scan_file(s, final);
}

/** @brief reaps the scans that ended, and the question about the scanner
 *
 * PRE: none.
 * POST: none: a scan that still runs is looked at again at the next tick.
 */
void descriptors_tick(void)
{
    int n, status;

    if (scanner_answered(0) && g_question.pid > 0 && waitpid(g_question.pid, NULL, WNOHANG) == g_question.pid)
        g_question.pid = 0;
    for (n = 0; n < g_nscans; n++)
        if (g_scans[n].pid > 0 && waitpid(g_scans[n].pid, &status, WNOHANG) == g_scans[n].pid)
            scan_ended(&g_scans[n], status);
}

/* ---------------------------------------------------------------- descriptor_get and panel_get */

/* what a scan ended with, for a file that is not there: a scan that wrote one that is gone since wrote none */
static char *resp_missing(const scan_t *s, int code)
{
    return sup_resp(s && code != SUCCESS ? code : OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP);
}

/** @brief the descriptor of a plugin, or why there is none; descriptors.h says how
 *
 * PRE: uri is not NULL.
 * POST: a path answered is not empty.
 */
char *descriptors_get(const char *uri)
{
    char target[PATH_MAX + 16], hash[PHD_DESCRIPTOR_HASH_LEN + 1], path[PATH_MAX];
    const char *format, *id;
    scan_t *s;

    OMXC_PRE(uri != NULL);
    settle_plugin(uri);
    if (!g_conf || identify(uri, target, sizeof(target), &format, &id, hash) != 0)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP);
    if (lookup(id, hash, path, sizeof(path)) != 0)
    {
        s = scan_of(format, id, hash);
        return resp_missing(s, s ? s->code : SUCCESS);
    }
    OMXC_POST(*path);
    return sup_resp_word(path);
}

/** @brief the panel of a descriptor in place, else what its descriptor answers: no panel without a descriptor
 *
 * PRE: uri is not NULL.
 * POST: a path answered is not empty.
 */
char *descriptors_panel_get(const char *uri)
{
    char target[PATH_MAX + 16], hash[PHD_DESCRIPTOR_HASH_LEN + 1], path[PATH_MAX], panel[PATH_MAX];
    const char *format, *id;
    scan_t *s;

    OMXC_PRE(uri != NULL);
    settle_plugin(uri);
    if (!g_conf || identify(uri, target, sizeof(target), &format, &id, hash) != 0)
        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP);
    s = scan_of(format, id, hash);
    if (lookup(id, hash, path, sizeof(path)) != 0)
        return resp_missing(s, s ? s->code : SUCCESS);
    panel_path(strrchr(path, '/') + 1, panel, sizeof(panel));
    if (access(panel, F_OK) != 0)
        return resp_missing(s, s ? s->panel_code : SUCCESS);
    OMXC_POST(*panel);
    return sup_resp_word(panel);
}

/* ---------------------------------------------------------------- the key of the descriptions store */

int descriptors_key(const char *uri, descriptors_key_t *k)
{
    char target[PATH_MAX + 16], hash[PHD_DESCRIPTOR_HASH_LEN + 1], plain[PATH_MAX + 512];
    const char *format, *id, *fwd;
    const format_t *f;
    int fmt;

    memset(k, 0, sizeof(*k));
    if (!g_conf || identify_full(uri, target, sizeof(target), &format, &id, hash, k->sha256) != 0)
        return -1;
    snprintf(k->format, sizeof(k->format), "%s", format);
    snprintf(k->id, sizeof(k->id), "%s", id);
    snprintf(k->target, sizeof(k->target), "%s", clap_plain_target(target, plain, sizeof(plain)) == 0 ? plain : target);
    if (lookup(id, hash, k->descriptor, sizeof(k->descriptor)) != 0)
        k->descriptor[0] = '\0';
    /* the source of an LV2 plugin is its bundle's TTL, of a CLAP plugin the descriptor its scan wrote */
    if (!strcmp(format, "lv2"))
    {
        fmt = format_of_uri(uri, &fwd);
        f = fmt >= 0 ? format_at(fmt) : NULL;
        if (!f || lv2_bundle_dir(fwd, f->search ? f->search(g_conf) : NULL, k->bundle, sizeof(k->bundle)) != 0)
            return -1;
        snprintf(k->source, sizeof(k->source), "%s", k->bundle);
    }
    else
        snprintf(k->source, sizeof(k->source), "%s", k->descriptor);
    return 0;
}

/** @brief whether the plugin is a source by the descriptor in place, whichever scanner wrote it: an add asks before its scan
 * has written a newer one, and an answer that came and went with it would change the rack's plan
 *
 * PRE: uri is not NULL.
 * POST: 1, 0 or -1.
 */
int descriptors_source(const char *uri)
{
    char target[PATH_MAX + 16], hash[PHD_DESCRIPTOR_HASH_LEN + 1], path[PATH_MAX];
    const char *format, *id;
    char *text = NULL;
    size_t len = 0;
    FILE *f;
    int source = -1;

    OMXC_PRE(uri != NULL);
    if (!g_conf || identify(uri, target, sizeof(target), &format, &id, hash) != 0 ||
        descriptor_find(id, hash, path, sizeof(path), 1) != 0)
        return -1;
    if ((f = fopen(path, "r")) == NULL)
        return -1;
    /* a descriptor is a small file the daemon wrote itself; it is read whole, as describe wrote it */
    if (getdelim(&text, &len, '\0', f) > 0)
        source = describe_is_source(text);
    free(text);
    fclose(f);
    OMXC_POST(source >= -1 && source <= 1);
    return source;
}

/** @brief the version the descriptor in place states; descriptors.h says more
 *
 * PRE: uri and out are not NULL, size is not 0.
 * POST: 0 and out is not empty, or -1 and it is "".
 */
int descriptors_version(const char *uri, char *out, size_t size)
{
    char target[PATH_MAX + 16], hash[PHD_DESCRIPTOR_HASH_LEN + 1], path[PATH_MAX];
    const char *format, *id, *version;
    cJSON *doc = NULL;

    OMXC_PRE(uri != NULL && out != NULL && size > 0);
    *out = '\0';
    if (g_conf && identify(uri, target, sizeof(target), &format, &id, hash) == 0 &&
        descriptor_find(id, hash, path, sizeof(path), 1) == 0)
        doc = read_document(path);
    version = jstr(jget(doc, "plugin"), "version");
    /* one that does not fit is not known: a part of it could be another version's */
    if (version && strlen(version) < size)
        snprintf(out, size, "%s", version);
    cJSON_Delete(doc);
    OMXC_POST(strlen(out) < size);
    return *out ? 0 : -1;
}

/** @brief whether a scan of the plugin runs or is to start; descriptors.h says more
 *
 * PRE: uri is not NULL.
 * POST: 1 while an add of the plugin waits.
 */
int descriptors_busy(const char *uri)
{
    char target[PATH_MAX + 16], hash[PHD_DESCRIPTOR_HASH_LEN + 1];
    const char *format, *id;
    scan_t *s = NULL;
    int waits, busy;

    OMXC_PRE(uri != NULL);
    waits = added_waits(&g_added, uri);
    if (!waits && g_conf && identify(uri, target, sizeof(target), &format, &id, hash) == 0)
        s = scan_of(format, id, hash);
    busy = waits || (s && (s->pid > 0 || s->placing));
    OMXC_POST(busy || !waits);
    return busy;
}

/** @brief stops the scans and the question about the scanner, and drops the adds that wait
 *
 * PRE: none.
 * POST: no scan is kept and no add waits.
 */
void descriptors_finish(void)
{
    int n;

    if (g_question.fd >= 0)
        close(g_question.fd);
    g_question.fd = -1;
    if (g_question.pid > 0)
    {
        kill(g_question.pid, SIGKILL);
        waitpid(g_question.pid, NULL, 0);
        g_question.pid = 0;
    }
    added_clear(&g_added);
    for (n = 0; n < g_nscans; n++)
    {
        if (g_scans[n].pid > 0)
        {
            kill(g_scans[n].pid, SIGTERM);
            waitpid(g_scans[n].pid, NULL, 0);
        }
        if (*g_scans[n].tmp)
            unlink(g_scans[n].tmp);
        free(g_scans[n].id);
        free(g_scans[n].uri);
        free(g_scans[n].target);
    }
    free(g_scans);
    g_scans = NULL;
    g_nscans = 0;
    OMXC_POST(!g_added.first);
}
