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

/* A worker that is not a plugin host: it answers mod-host's protocol for the verbs the daemon routes, keeps
 * its parameters as text, saves and loads them as state, and dies or hangs on cue.
 *
 *   add <uri> <n> [client]      maps the plugin's code as a host's dlopen does: the .clap of a clap: uri (decoded), or
 *                               every .so of the bundles of LV2_PATH whose manifest names an lv2 uri, read-only, kept
 *                               mapped; FAKE_SWAP_ON_ADD=<a>=<b> exchanges the two paths just before (renameat2
 *                               RENAME_EXCHANGE: a file swapped between the daemon's hash and the load) and
 *                               FAKE_SWAP_BACK exchanges them again after the mapping (the original back in place);
 *                               "crash_on_add" in the uri aborts, "refuse" in it answers -101,
 *                               "nostate" in it makes an instance that never writes state; an lv2: uri is the
 *                               adapter's (mod-host is given it bare), and the fake answers it as omx-clap-host does:
 *                               "adapter_midi", "adapter_missing", "adapter_wide" or "adapter_unrealised" in it is a
 *                               plugin the adapter refuses, "resp -102 <hosting code>" and "<uri>: <hosting code>" on
 *                               stderr ("adapter_missing" names the two buf-size features after its code, as the
 *                               MOD pitch shifters' refusal does, "adapter_long" 24 made-up features, a line longer
 *                               than an event's stack buffer); "adapter_nocode" is a refusal that names no code,
 *                               "resp -102" alone;
 *                               "absent" in it is a plugin no bundle of the world holds, "resp -101" and no code;
 *                               "abort_on_mod_host" in a bare uri aborts, as a plugin that dies in instantiate does
 *   param_set <n> crash <v>     v other than 0 aborts 30 ms after the reply (FAKE_CRASH_AFTER_MS to say another), as a
 *                               plugin does in a callback
 *                               (once only when FAKE_CRASH_ONCE names a file: it is created by the crash)
 *   state_save <dir>            aborts before the reply while the file FAKE_SAVE_CRASH_FILE names exists (only in a worker that holds the instance the file names)
 *   state_save, state_load, preset_load, preset_save    answered FAKE_STATE_MS later, as a plugin with a sample set does
 *   show_external_ui <n>        answered FAKE_WINDOW_MS later, as a window that loads its pictures and its toolkit does
 *   state_save (FAKE_REFUSE_SAVE=<file>) while the file exists, the instance it names (every one when it names none) is
 *                               not saved, its earlier file left as it is, and the answer is
 *                               OMX_REPLY_HOST_STATE_SAVE_FAILED_RESP, the others saved, as omx-clap-host answers for a
 *                               plugin that would not give its state
 *   param_set <n> crashnow <v>  v other than 0 aborts before the reply, with the command on the wire
 *   param_set <n> needs_next <v>  answers -902 unless another line reaches it within 2 s, as only a daemon that does not
 *                               wait for this answer sends
 *   param_set <n> came_with <v>  answers -902 unless another line came in the same read, as only a daemon that keeps the
 *                               lines sent ahead for one packet makes them
 *   param_set <n> takes <ms>    answers that much later
 *   param_set <n> hang <v>      v other than 0 never answers
 *   param_set <n> wedge <v>     v other than 0 never answers and ignores SIGTERM, as a worker stuck in a plugin does
 *   connect <a> <b>             with FAKE_CONNECT_AFTER_MS set, answers -205 until that long after the worker started,
 *                               as a jack client does for a port it has not been told of yet
 *   connect <a>:needs_next <b>  as param_set needs_next; connect <a>:crashnow <b> aborts before the reply
 *   list_connections            "resp 0 <a>><b> ..."
 *   pin_layout <n>              resp 0 <the layout pin>, the layout of the instance n (FAKE_NO_PIN_LAYOUT: the verb
 *                               is unknown, -902)
 *   pin_expect <n> <pin>        the layout pin of the next add of <n>: that add answers OMX_REPLY_HOST_PIN_LAYOUT_MISMATCH_RESP
 *                               when the fake's own layout differs (FAKE_NO_PIN_EXPECT: the verb is unknown, -902;
 *                               FAKE_PIN_EXPECT_HANG: it is never answered)
 *   add (FAKE_REFUSE_ADD=<file>) every add answers -101 while the file exists, as a worker refuses a plugin it cannot
 *                               load: made after the first adds, a chain's worker refuses its replay
 *   FAKE_KEEP_ON=<file>         a worker started while the file exists ignores SIGTERM, as one stuck in a plugin does
 *   FAKE_LEAVE_MS=<ms>          the end takes that long after SIGTERM; a second SIGTERM, the one of the daemon's death too, cuts
 *                               it short
 *   FAKE_LEAVE_HOLD=<file>      a worker asked to end stays while the file exists, whatever SIGTERM it gets
 *   --capabilities              omx-clap-host's words; FAKE_CHAIN_MEMBERS=<n> adds chain_members=<n> and refuses a
 *                               chain line of more members -902, as the host refuses one past its capacity
 *   add <uri slow_add_<ms>...>  answered only after <ms>, as a plugin that is slow to instantiate
 *   chain_expect <n> <chain>    the next add of <n> joins that chain: it answers -902 when FAKE_REFUSE_CHAIN_MEMBER names
 *                               <n>, as a worker does for a plugin not as wide as the head's output (FAKE_NO_CHAIN_EXPECT:
 *                               the verb is unknown, -902)
 *   param_set <n> pages_changed <v>   v other than 0 writes "remote_pages_changed <n>" on the feedback port, as a CLAP
 *                               worker does when its plugin changes its remote pages
 *   param_get <n> ptrace        "resp 0 <errno>" of a ptrace(PTRACE_PEEKUSER) of the fake's own untraced self: ESRCH,
 *                               or EPERM where a seccomp filter refuses ptrace
 *   param_get <n> xruns=<v>     writes "xruns <v>" on the feedback port, v as sent, as a worker does when the JACK xruns it
 *                               counted change (v is the count since the worker started; the fake counts none itself),
 *                               and answers "resp 0 0". A read is no setting, so the daemon's ledger does not keep it and
 *                               a respawned worker does not write it again
 *   param_set <n> long_line <v>   writes a feedback line of v bytes of 'x' (v > 0), then "remote_pages_changed <n>"
 *   param_set <n> abi_clobber <v>  v other than 0 writes "abi_clobber <n> 0x1 x19 process 2" on the feedback port, as
 *                               omx-clap-host does once for a plugin that returned with a callee-saved register changed
 *   param_set <n> abi_clobber_all <v>  v other than 0 writes that line for every instance the fake holds, in one burst,
 *                               so more reports reach the daemon between two of its ticks than any fixed table holds
 *   param_set <n> gesture <v>   v other than 0 writes what a CLAP worker relays when the user turns a knob of the plugin's
 *                               own: "param_gesture <n> 0 begin", "param_set <n> 0 <v>" (v as sent), "param_gesture <n> 0 end", then
 *                               "remote_page_suggest <n> 8", in that order
 *   param_set <n> <any> <v>     sends each line of the file FAKE_SAY names on the feedback port, as written, and removes the
 *                               file: what a plugin says of itself (param_set, patch_set), in the test's own words
 *   param_get <n> moved=<v>     the plugin moves its parameter "0" to v by itself: the fake holds it and writes "param_set <n> 0 <v>" on
 *                               the feedback port; "resp 0 0", and a read is no setting of the controller's
 *   param_set <n> hold <v>      v other than 0 writes "param_gesture <n> 0 begin" and never its end
 *   param_set <n> moves <v>     v other than 0 writes "param_set <n> 0 <v>" (v as sent) and "param_set <n> 0 0.25" on the
 *                               feedback port, with no gesture, as a worker reports a value its plugin moved by itself
 *                               (an LFO, a preset load); no other param_set writes any feedback
 *   preset_list <n>             "resp 2", and preset_get <n> <0|1> one preset each, -902 for any other index; with
 *                               FAKE_PRESET_NEEDS_CLAP_PATH=<dir> set, -104 (ERR_HOST_INVALID_PRESET_URI) unless the
 *                               fake's own CLAP_PATH holds <dir>, as a worker whose preset browsing depends on it does
 *   track_info <n> ...          "resp 0"; the fake keeps nothing of it (FAKE_LOG shows what it was sent)
 *   patch_set <n> <uri> <value>   "resp 0", kept as the parameter "patch:<uri>", \" undone as mod-host undoes it; patch_get <n> <uri> "resp 0", then
 *                               as mod-host relays its plugin's answer, "patch_set <n> <uri> <p|s> <value>" on the feedback
 *                               port (p for a value starting with '/'), or nothing for a uri never set, as a plugin that
 *                               does not answer
 *                               FAKE_PATCH_GET=<value> set, patch_get answers "resp 0 <value>", as omx-clap-host does for
 *                               a plugin that says what it holds
 *   property_list <n>           "resp 1": one property, file, a path the controller may read and write
 *   property_info <n> <i>       "resp 0 file path rw "File"" for 0, OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP for any other index
 *   property_get <n> <s>        "resp 0 "/tmp/fake.wav"" for file, OMX_REPLY_HOST_PROPERTY_ACCESS_RESP for a symbol that starts
 *                               with "writeonly", OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP for any other
 *   property_set <n> <s> <v>    "resp 0", or OMX_REPLY_HOST_PROPERTY_ACCESS_RESP for a symbol that starts with "readonly",
 *                               as a worker answers a property that is not writable; the fake keeps nothing of it
 *   show_external_ui <n>        "resp 0", or for a plugin whose uri holds "nowindow" "resp -404 hosting.window.unsupported",
 *                               as omx-clap-host answers for a plugin with no window it can show; hide_external_ui <n>
 *                               "resp 0"; the fake shows nothing (FAKE_LOG shows what it was sent)
 *   curve_bind <n> <d> clear | <kind> <family> <term> ...   "resp 0": the display's terms by their role and index, a term
 *                               of one replacing it, a line of another kind or family starting them again, clear and
 *                               remove dropping them, as the protocol library keeps a binding; "resp -103" for a term
 *                               whose symbol starts with "nope", before anything is kept
 *   curve_points <n> <d> <p>    "resp 0 1 <d>,<terms>", the number of terms display d holds; "resp -537" when it holds
 *                               none, so a test reads what the binding the worker holds is
 *   note_input <n>              "resp 0 midi_in" for an instance whose uri holds "synth", "resp 0 -" for any other
 *   note_on, note_off, all_notes_off <n> ...   "resp 0" for a synth, OMX_REPLY_HOST_NOTE_QUEUE_FULL_RESP for one whose uri holds
 *                               "synth_full", OMX_REPLY_HOST_NO_NOTE_INPUT_RESP for any other; the fake
 *                               plays nothing (FAKE_LOG shows what it was sent)
 *   chain <chain> <n> ...       "resp 0" when it holds every <n>, -3 when not, -902 while the file FAKE_REFUSE_CHAIN
 *                               names exists, as an omx-clap-host that will not run them as one answers it; -902 too
 *                               for an <n> that stands in another chain, as omx-clap-host answers it: the fake keeps
 *                               which chain each instance stands in and who its head is (remove <head> ends the chain,
 *                               remove <member> takes it out of its chain). It runs nothing in order (FAKE_LOG shows
 *                               what it was sent)
 *   set_bpm, set_bpb, transport, transport_sync   exit with no answer while the file FAKE_DIE_ON_SETTINGS names exists;
 *                               else "resp 0", as mod-host answers them, -902 with FAKE_REFUSE_SETTINGS, as
 *                               omx-clap-host answers them; the fake keeps nothing of them
 *   preset_load, preset_save, preset_show, bundle_add, bundle_remove, midi_learn, midi_map, midi_unmap, cv_map, cv_unmap
 *                               with FAKE_PRESETS_LEARN=answer "resp 0" (-3 for an instance verb of an instance it does
 *                               not hold), as a worker that builds them answers; with FAKE_PRESETS_LEARN=refuse
 *                               "resp -902", as the released omx-clap-host answers them; the fake keeps nothing of
 *                               them (FAKE_LOG shows what it was sent). Without it preset_load is the state verb below
 *                               and the others are unknown, -902. preset_save of mod-host's own five-word grammar
 *                               (<n> <dir> <file name> <label>) writes a standard LV2 pset bundle, <dir>/<file
 *                               name>.lv2/manifest.ttl, labelled as asked (plugin-hostd#3): a standard LV2 preset
 *                               loader reads it back, as it would mod-host's own. With FAKE_PRESETS_LEARN=state, preset_show <uri>
 *                               answers as mod-host does, the preset's state as Turtle and no resp, here a line that
 *                               names the fake's pid; preset_show <instance> <key> answers as with answer
 *   remote_pages <n>            "resp 2", and remote_page_get <n> <0|1> one page each, -902 for any other page
 *   param_info <n> <sym>        for the symbol 0 the worked vector of the param contract, for the symbol 1 -511 (a parameter
 *                               the worker holds no contract for, as the released omx-clap-host answers every one), -103 for any other
 *   monitor_output <n> <sym>    "resp 1", or "resp 0" for the symbol "none"; from then on, every 20 ms, the feedback port
 *                               carries "output_set <n> <sym> <k>", k counting 0, 1, 2 ... for that output of this
 *                               process: a line lost, doubled or out of order shows as a gap or a repeat in k.
 *                               FAKE_FEEDBACK_BURST sends that many lines per output every 20 ms instead of one, and
 *                               a feedback port no one reads then fills and stops the fake, as it stops a real host
 *   monitor_output_off <n> <sym>  "resp 0" always; the matching monitor_output, if any, sends nothing more
 *
 * Its layout is one CLAP parameter whose default is FAKE_LAYOUT_DEFAULT (0.5 without it); "fake-host -L" prints its
 * layout pin; "fake-host -D <file>" prints the digest a pin holds for the file (plugin-db's phd_pin_fd_digest) and its
 * scheme. With FAKE_LOG set, every command received is appended to that file as "<pid> <command>"; with FAKE_STARTS set,
 * the pid of every worker process as it starts.
 * FAKE_WARN_BEFORE_READY=<n> writes n warning lines to stderr before "ready!", as lilv writes one for every entry of
 * a world that is no bundle (plugin-hostd#105: a world of a few dozen stray files buries the marker under 5 KB).
 * FAKE_END_AT_BUNDLE=<file> ends the process told a bundle_add while the file is there, unanswered: its connection first,
 * the process 2 s after; it takes the file away.
 * FAKE_READY_AFTER_MS=<ms> holds the "ready!" line that long after the start: a worker slow to come up, as on a host
 * loaded past its cores, so the daemon's first answer about it is late (plugin-hostd#108).
 */

#include <ctype.h>
#include <errno.h>
#include <dirent.h>
#include <getopt.h>
#include <poll.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <sys/time.h>
#include <time.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/ptrace.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#include <plugin-hostd-protocol/errors.h>
#include <plugin-hostd-protocol/mod_host.h>
#include <plugin-db/pin.h>
#include <plugin-hostd-protocol/surface.h>
#include <plugin-hostd-protocol/commands.h>
#include <plugin-hostd-protocol/socket.h>
#include <plugin-hostd-protocol/utils.h>

#include "../src/verbs.h"

#define MAX_INST    10000
#define MAX_PARAMS  32
#define MAX_CONNS   64
#define MAX_OUTPUTS 64

typedef struct INST_T {
    int exists;
    int nostate;
    int synth;
    int full;   /* a synth whose note queue is always full */
    int nowindow;   /* a plugin with no window of its own */
    char client[64];
    char uri[256];
    char name[MAX_PARAMS][64];
    char text[MAX_PARAMS][128];
    int count;
} inst_t;

static char g_expect[MAX_INST][PHD_SHA256_HEX_LEN + 64];
/* the chain chain_expect named for the next add of an instance, plus one: 0 when none */
static int g_chain_expect[MAX_INST];

static inst_t g_inst[MAX_INST];
/* the chain each instance stands in, plus one: 0 when none; and whether it is the chain's head */
static struct { int chain, head; } g_in_chain[MAX_INST];
/* each instance's curve bindings (curve_bind): per display its kind and family and the role.index of each term */
#define CURVE_DISPLAYS 4
#define CURVE_TERMS    256
static struct { char kf[96]; char term[CURVE_TERMS][32]; int n; } g_curve[MAX_INST][CURVE_DISPLAYS];
static struct { int inst; char sym[64]; long k; } g_out[MAX_OUTPUTS];
static int g_nout;
static char g_conns[MAX_CONNS][256];
static int g_nconns;
static volatile int running = 1;
static struct timespec g_start;

static long since_start_ms(void)
{
    struct timespec t;

    clock_gettime(CLOCK_MONOTONIC, &t);
    return (t.tv_sec - g_start.tv_sec) * 1000 + (t.tv_nsec - g_start.tv_nsec) / 1000000;
}

/* the crashes of this fixture are deliberate: the process is made non-dumpable first, so that they leave no
 * core dump and no coredumpctl entry */
static void crash(void)
{
    prctl(PR_SET_DUMPABLE, 0);
    abort();
}

/* FAKE_SAY: the lines of the file it names go out on the feedback port, once */
static void say_file(void)
{
    const char *path = getenv("FAKE_SAY");
    FILE *f = path ? fopen(path, "r") : NULL;
    char line[1024];

    if (!f)
        return;
    while (fgets(line, sizeof(line), f))
    {
        line[strcspn(line, "\n")] = '\0';
        socket_send_feedback(line);
    }
    fclose(f);
    unlink(path);
}

static void crash_alarm(int sig)
{
    (void)sig;
    crash();
}

static void term_signal(int sig)
{
    (void)sig;
    running = 0;
    socket_finish();
}

/**
 * @brief Whether another line is there behind the one being answered: read with it, or come within a time.
 *
 * PRE: msg was read by socket_run from fd.
 * POST: 0 or 1; nothing was read from fd.
 */
static int next_line_comes(int fd, const msg_t *msg, int within_ms)
{
    struct pollfd wire = { fd, POLLIN, 0 };

    /* a line that came with this one stands behind its NUL (socket_run ends what it read with another) */
    return msg->data[msg->data_size + 1] || (within_ms > 0 && poll(&wire, 1, within_ms) == 1);
}

static void set_param(inst_t *i, const char *name, const char *text)
{
    int n;

    for (n = 0; n < i->count; n++)
        if (!strcmp(i->name[n], name))
        {
            snprintf(i->text[n], sizeof(i->text[n]), "%s", text);
            return;
        }
    if (i->count < MAX_PARAMS)
    {
        snprintf(i->name[i->count], sizeof(i->name[0]), "%s", name);
        snprintf(i->text[i->count], sizeof(i->text[0]), "%s", text);
        i->count++;
    }
}

static const char *get_param(inst_t *i, const char *name)
{
    int n;

    for (n = 0; n < i->count; n++)
        if (!strcmp(i->name[n], name))
            return i->text[n];
    return NULL;
}

/* the layout pin of this fake's one parameter, as a host computes it from clap_param_info */
static void layout_pin(char *out, size_t size)
{
    const char *def = getenv("FAKE_LAYOUT_DEFAULT");
    phd_layout_clap_param_t param = { 0, "gain", 0.0, 1.0, def ? atof(def) : 0.5, 0 };
    char hex[PHD_SHA256_HEX_LEN + 1];

    phd_layout_clap_digest(&param, 1, hex);
    snprintf(out, size, PHD_PIN_LAYOUT_SCHEME ":%s", hex);
}

static void log_command(const char *line)
{
    const char *path = getenv("FAKE_LOG");
    FILE *f;

    if (!path || !(f = fopen(path, "a")))
        return;
    fprintf(f, "%d %s\n", (int)getpid(), line);
    fclose(f);
}

/* whether the file FAKE_REFUSE_SAVE names says that instance n is not saved now */
static int save_refused(int n)
{
    const char *path = getenv("FAKE_REFUSE_SAVE");
    FILE *f = path ? fopen(path, "r") : NULL;
    int only = -1;

    if (!f)
        return 0;
    if (fscanf(f, "%d", &only) != 1)
        only = -1;
    fclose(f);
    return only < 0 || only == n;
}

static void state_path(char *out, size_t size, const char *dir, int n)
{
    snprintf(out, size, "%s/effect_%d.fakestate", dir, n);
}

static void answer(int fd, const char *fmt, ...)
{
    char buffer[2048];
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(buffer, sizeof(buffer), fmt, ap);
    va_end(ap);
    socket_send(fd, buffer, strlen(buffer) + 1);
}

/* whether a chain line's members (from its third word) hold the instance */
static int chain_holds(char **tok, int ntok, int instance)
{
    int k;

    for (k = 2; k < ntok; k++)
        if (atoi(tok[k]) == instance)
            return 1;
    return 0;
}

/* whether a file holds a number, one of its words. PRE: none; no path or no file holds none. POST: 0 or 1. */
static int file_names(const char *path, int number)
{
    FILE *f = path ? fopen(path, "r") : NULL;
    int n, found = 0;

    while (f && !found && fscanf(f, "%d", &n) == 1)
        found = n == number;
    if (f)
        fclose(f);
    return found;
}

/* whether a chain line names an instance that stands in another chain than the line's: omx-clap-host refuses it (-902) */
static int chain_takes_from_another(char **tok, int ntok)
{
    int k;

    for (k = 2; k < ntok; k++)
        if (g_in_chain[atoi(tok[k])].chain && g_in_chain[atoi(tok[k])].chain != atoi(tok[1]) + 1)
            return 1;
    return 0;
}

/* whether a chain stands here, named as g_in_chain does: an add that expects one that does not is refused (-902) */
static int chain_stands(int chain)
{
    int k;

    for (k = 0; k < MAX_INST; k++)
        if (g_in_chain[k].chain == chain && g_in_chain[k].head)
            return 1;
    return 0;
}

/* the client a chain's members have their ports on (chain_ports), "" for a chain with none; the declaration stands while
 * the worker runs, as omx-clap-host's does */
#define MAX_PORT_CHAINS 64
static struct { int chain; char client[64]; } g_port_chain[MAX_PORT_CHAINS];
static int g_nport_chain;

/* the client of a chain declared with chain_ports, or NULL; chain is its number.
 * PRE: none. POST: nothing changed. */
static char *chain_ports_client(int chain)
{
    int k;

    for (k = 0; k < g_nport_chain; k++)
        if (g_port_chain[k].chain == chain)
            return g_port_chain[k].client;
    return NULL;
}

/* chain_ports <chain> member <client>: 1 when it is taken, 0 when it is refused (-902): a name no client can have, a chain
 * that runs in its head's client, another name while the chain has members.
 * PRE: tok has 4 words. POST: when taken, the chain's client is the name. */
static int chain_ports_set(char **tok)
{
    char *client = chain_ports_client(atoi(tok[1]));
    int k, members = 0;

    for (k = 0; k < MAX_INST; k++)
        members += g_in_chain[k].chain == atoi(tok[1]) + 1;
    if (strcmp(tok[2], "member") || !tok[3][0] || strchr(tok[3], ':') || strlen(tok[3]) >= sizeof(g_port_chain[0].client))
        return 0;
    if (members && (!client || strcmp(client, tok[3])))
        return 0;
    if (!client && g_nport_chain == MAX_PORT_CHAINS)
        return 0;
    if (!client)
    {
        g_port_chain[g_nport_chain].chain = atoi(tok[1]);
        client = g_port_chain[g_nport_chain++].client;
    }
    snprintf(client, sizeof(g_port_chain[0].client), "%s", tok[3]);
    return 1;
}

/* a chain line that is taken: its members stand in the chain, the first at its head, and the ones it leaves out are alone */
static void chain_set(char **tok, int ntok)
{
    int k;

    for (k = 0; k < MAX_INST; k++)
        if (g_in_chain[k].chain == atoi(tok[1]) + 1)
            g_in_chain[k].chain = g_in_chain[k].head = 0;
    for (k = 2; k < ntok; k++)
    {
        g_in_chain[atoi(tok[k])].chain = atoi(tok[1]) + 1;
        g_in_chain[atoi(tok[k])].head = k == 2;
    }
}

/* an instance that is removed leaves its chain; with the head the chain ends, and each of the others is alone again */
static void chain_leave(int instance)
{
    int k, chain = g_in_chain[instance].chain;

    for (k = 0; k < MAX_INST && g_in_chain[instance].head; k++)
        if (k != instance && g_in_chain[k].chain == chain)
            g_in_chain[k].chain = 0;
    g_in_chain[instance].chain = g_in_chain[instance].head = 0;
}

/* the hosting code omx-clap-host's LV2 adapter refuses a plugin with, by a word in its uri: "" for a refusal that
 * names none, NULL for a plugin it takes */
static const char *adapter_refusal(const char *uri)
{
    static const char *const refusal[][2] = {
        { "adapter_midi", "hosting.features.midi-in-fed-empty" },
        /* omx-clap-core !7: the code, then the URI of each required feature the adapter does not offer, in URI order */
        { "adapter_missing", "hosting.features.missing http://lv2plug.in/ns/ext/buf-size#fixedBlockLength "
                             "http://lv2plug.in/ns/ext/buf-size#powerOf2BlockLength" },
        { "adapter_wide", "hosting.topology.wider-than-strip" },
        { "adapter_unrealised", "hosting.no-realisation" },
        { "adapter_nocode", "" },
    };
    static char lots[1536];
    size_t n;

    /* a refusal naming more than an event's stack buffer holds: the code and 24 features, about 1.3 kB */
    if (strstr(uri, "adapter_long"))
    {
        int k, at = snprintf(lots, sizeof(lots), "hosting.features.missing");

        for (k = 0; k < 24; k++)
            at += snprintf(lots + at, sizeof(lots) - (size_t)at, " http://example.org/ns/fake-feature#required-%02d", k);
        return lots;
    }
    for (n = 0; n < sizeof(refusal) / sizeof(refusal[0]); n++)
        if (strstr(uri, refusal[n][0]))
            return refusal[n][1];
    return NULL;
}

/* what a host's dlopen leaves in /proc/<pid>/maps: the file mapped read-only, never unmapped; of a directory bundle, the
 * .clap or .so inside it */
static void map_file(const char *path)
{
    struct stat st;
    int fd;

    if (stat(path, &st) == 0 && S_ISDIR(st.st_mode))
    {
        DIR *d = opendir(path);
        struct dirent *e;

        while (d && (e = readdir(d)) != NULL)
        {
            size_t n = strlen(e->d_name);
            char inner[4096 + 256];

            if (((n > 5 && !strcmp(e->d_name + n - 5, ".clap")) || (n > 3 && !strcmp(e->d_name + n - 3, ".so"))) &&
                snprintf(inner, sizeof(inner), "%s/%s", path, e->d_name) < (int)sizeof(inner))
                map_file(inner);
        }
        if (d)
            closedir(d);
        return;
    }
    fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size > 0)
        (void)mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
}

/* every .so of a bundle of LV2_PATH whose manifest names the uri */
static void map_lv2(const char *uri)
{
    const char *path = getenv("LV2_PATH");
    char *copy = path ? strdup(path) : NULL, *dir, *save = NULL;

    for (dir = copy ? strtok_r(copy, ":", &save) : NULL; dir; dir = strtok_r(NULL, ":", &save))
    {
        DIR *d = opendir(dir);
        struct dirent *e;

        while (d && (e = readdir(d)) != NULL)
        {
            char bundle[4096], manifest[4096 + 16], text[65536];
            FILE *f;
            size_t got;

            if (e->d_name[0] == '.' || snprintf(bundle, sizeof(bundle), "%s/%s", dir, e->d_name) >= (int)sizeof(bundle))
                continue;
            snprintf(manifest, sizeof(manifest), "%s/manifest.ttl", bundle);
            if (!(f = fopen(manifest, "r")))
                continue;
            got = fread(text, 1, sizeof(text) - 1, f);
            fclose(f);
            text[got] = '\0';
            if (strstr(text, uri))
            {
                DIR *b = opendir(bundle);
                struct dirent *s;

                while (b && (s = readdir(b)) != NULL)
                {
                    size_t n = strlen(s->d_name);
                    char so[4096 + 256];

                    if (n > 3 && !strcmp(s->d_name + n - 3, ".so") &&
                        snprintf(so, sizeof(so), "%s/%s", bundle, s->d_name) < (int)sizeof(so))
                        map_file(so);
                }
                if (b)
                    closedir(b);
            }
        }
        if (d)
            closedir(d);
    }
    free(copy);
}

static void swap_paths(void)
{
    const char *spec = getenv("FAKE_SWAP_ON_ADD"), *eq = spec ? strchr(spec, '=') : NULL;
    char a[4096];

    if (!eq || (size_t)(eq - spec) >= sizeof(a))
        return;
    snprintf(a, sizeof(a), "%.*s", (int)(eq - spec), spec);
    if (renameat2(AT_FDCWD, a, AT_FDCWD, eq + 1, RENAME_EXCHANGE) != 0)
        perror("fake-host: FAKE_SWAP_ON_ADD");
}

/* the plugin's code mapped, as the add of a host loads it */
static void load_plugin(const char *uri)
{
    char path[4096];
    const char *hash;
    size_t n, k = 0;

    swap_paths();
    /* the worker's word is the address with its path as it is (phd_clap_address_plain); a stray encoded byte is read
     * leniently, a bare '%' kept, as a worker opens the file it is named */
    if (!strncmp(uri, PHD_CLAP_URI_PREFIX, strlen(PHD_CLAP_URI_PREFIX)))
    {
        hash = strrchr(uri, PHD_CLAP_ID_SEPARATOR[0]);
        n = hash ? (size_t)(hash - uri) : strlen(uri);
        for (size_t c = strlen(PHD_CLAP_URI_PREFIX); c < n && k + 1 < sizeof(path); c++)
        {
            if (uri[c] == PHD_IDENTITY_ESCAPE[0] && c + 2 < n && isxdigit((unsigned char)uri[c + 1]) && isxdigit((unsigned char)uri[c + 2]))
            {
                char hex[3] = { uri[c + 1], uri[c + 2], 0 };

                path[k++] = (char)strtol(hex, NULL, 16);
                c += 2;
            }
            else
            {
                /* the tokenizer above keeps a quoted word's escapes: the file is the one the word names */
                if (uri[c] == '\\' && c + 1 < n && (uri[c + 1] == '"' || uri[c + 1] == '\\'))
                    c++;
                path[k++] = uri[c];
            }
        }
        path[k] = '\0';
        map_file(path);
    }
    else
        map_lv2(strncmp(uri, "lv2:", 4) ? uri : uri + 4);
    if (getenv("FAKE_SWAP_BACK"))
        swap_paths();
}

static void receive(msg_t *msg)
{
    /* as many words as a line holds (PHD_LINE_WORDS_MAX): a curve_bind of a third of a 32-band EQ is 49 */
    char *line = strndup(msg->data, msg->data_size), *copy = strdup(line), *tok[PHD_LINE_WORDS_MAX], *t;
    int ntok = 0, fd = msg->sender_id, n, k;
    const char *verb, *presets_learn = getenv("FAKE_PRESETS_LEARN");

    log_command(line);
    /* a quoted word is one word, as mod-host's tokenizer reads it; inside it \" and \\ are escapes, as the protocol's
     * splitter reads a quoted-escaped value, so an escaped quote does not end it (the word keeps its escapes) */
    for (t = copy; t && ntok < PHD_LINE_WORDS_MAX;)
    {
        t += strspn(t, " \t\n");
        if (!*t)
            break;
        if (*t == '"')
        {
            tok[ntok++] = ++t;
            while (*t && *t != '"')
                t += (*t == '\\' && (t[1] == '"' || t[1] == '\\')) ? 2 : 1;
            if (!*t)
                t = NULL;
        }
        else
        {
            tok[ntok++] = t;
            t += strcspn(t, " \t\n");
            if (!*t)
                break;
        }
        if (t)
            *t++ = '\0';
    }
    if (!ntok)
    {
        answer(fd, "resp -902");
        goto out;
    }
    verb = tok[0];
    if (verb_is(verb, BUNDLE_ADD) && getenv("FAKE_END_AT_BUNDLE") && unlink(getenv("FAKE_END_AT_BUNDLE")) == 0)
    {
        /* its connection ends before its process does, as with one the kernel still writes a core of */
        shutdown(fd, SHUT_RDWR);
        sleep(2);
        _exit(1);
    }
    /* hello and a tagged line are answered by the protocol library, as a worker built on it answers them */
    if (verb_is(verb, OMX_VERB_HELLO) || verb[0] == '@')
    {
        protocol_parse(msg);
        goto out;
    }
    n = ntok > 1 ? atoi(tok[1]) : -1;

    if ((verb_is(verb, STATE_SAVE) || verb_is(verb, STATE_LOAD) || verb_is(verb, EFFECT_PRESET_LOAD) ||
         verb_is(verb, EFFECT_PRESET_SAVE)) && getenv("FAKE_STATE_MS"))
        usleep((useconds_t)atol(getenv("FAKE_STATE_MS")) * 1000);
    if (verb_is(verb, PHD_VERB_SHOW_EXTERNAL_UI) && getenv("FAKE_WINDOW_MS"))
        usleep((useconds_t)atol(getenv("FAKE_WINDOW_MS")) * 1000);
    if (verb_is(verb, OMX_VERB_PIN_EXPECT) && getenv("FAKE_NO_PIN_EXPECT"))
        answer(fd, "resp -902");
    else if (verb_is(verb, OMX_VERB_PIN_EXPECT) && getenv("FAKE_PIN_EXPECT_HANG"))
        sleep(60);
    else if (verb_is(verb, OMX_VERB_PIN_EXPECT) && ntok == 3 && n >= 0 && n < MAX_INST)
    {
        snprintf(g_expect[n], sizeof(g_expect[n]), "%s", tok[2]);
        answer(fd, "resp 0");
    }
    else if (verb_is(verb, OMX_VERB_CHAIN_EXPECT) && getenv("FAKE_NO_CHAIN_EXPECT"))
        answer(fd, "resp -902");
    else if (verb_is(verb, OMX_VERB_CHAIN_EXPECT) && ntok == 3 && n >= 0 && n < MAX_INST)
    {
        g_chain_expect[n] = atoi(tok[2]) + 1;
        answer(fd, "resp 0");
    }
    /* FAKE_NO_CHAIN_PORTS: a host older than the verb */
    else if (!strcmp(verb, OMX_VERB_CHAIN_PORTS))
        answer(fd, !getenv("FAKE_NO_CHAIN_PORTS") && ntok == 4 && chain_ports_set(tok) ? "resp 0" : "resp -902");
    else if (verb_is(verb, OMX_VERB_PIN_LAYOUT) && getenv("FAKE_NO_PIN_LAYOUT"))
        answer(fd, "resp -902");
    else if (verb_is(verb, OMX_VERB_PIN_LAYOUT) && ntok == 2 && n >= 0 && n < MAX_INST && g_inst[n].exists)
    {
        char mine[PHD_SHA256_HEX_LEN + 64];

        layout_pin(mine, sizeof(mine));
        answer(fd, "resp 0 %s", mine);
    }
    else if (verb_is(verb, EFFECT_ADD) && ntok >= 3)
    {
        int id = atoi(tok[2]), expected = 0;
        char mine[PHD_SHA256_HEX_LEN + 64];

        layout_pin(mine, sizeof(mine));
        /* an expectation is spent by the add it was sent for */
        if (id >= 0 && id < MAX_INST)
        {
            expected = g_chain_expect[id];
            g_chain_expect[id] = 0;
        }
        /* a plugin that aborts in instantiate on mod-host (a Qt body with no display): the adapter refuses it first */
        if (strstr(tok[1], "crash_on_add") || (strncmp(tok[1], "lv2:", 4) && strstr(tok[1], "abort_on_mod_host")))
            crash();
        /* slow_add_<ms> in the uri: the instantiation takes that long before the add is answered, as GxDetune's 16 s
         * on a Pi 5 (plugin-hostd#392) */
        if (strstr(tok[1], "slow_add_"))
            usleep((useconds_t)atoi(strstr(tok[1], "slow_add_") + strlen("slow_add_")) * 1000u);
        if (!strncmp(tok[1], "lv2:", 4) && adapter_refusal(tok[1]))
        {
            /* what omx-clap-host does for a plugin its LV2 adapter cannot run: the code on stderr and after the error */
            const char *code = adapter_refusal(tok[1]);

            fprintf(stderr, "%s: %s\n", tok[1] + 4, *code ? code : "its parameters cannot be read");
            fflush(stderr);
            if (*code)
                answer(fd, "resp %d %s", ERR_HOST_INSTANTIATION, code);
            else
                answer(fd, "resp %d", ERR_HOST_INSTANTIATION);
        }
        else if (!strncmp(tok[1], "lv2:", 4) && strstr(tok[1], "absent"))
        {
            /* and for a uri no bundle on its LV2_PATH holds: the invalid uri, with no code */
            fprintf(stderr, "%s: no bundle on the LV2 path holds it\n", tok[1] + 4);
            fflush(stderr);
            answer(fd, "resp %d", ERR_HOST_INVALID_URI);
        }
        else if (strstr(tok[1], "refuse") || (getenv("FAKE_REFUSE_ADD") && access(getenv("FAKE_REFUSE_ADD"), F_OK) == 0))
            answer(fd, "resp -101");
        else if (expected && getenv("FAKE_REFUSE_CHAIN_MEMBER") && atoi(getenv("FAKE_REFUSE_CHAIN_MEMBER")) == id)
            answer(fd, "resp -902");
        else if (id >= 0 && id < MAX_INST && g_expect[id][0] && strcmp(g_expect[id], mine))
        {
            g_expect[id][0] = '\0';
            answer(fd, "resp %d", OMX_REPLY_HOST_PIN_LAYOUT_MISMATCH_RESP);
        }
        else if (id < 0 || id >= MAX_INST || g_inst[id].exists)
            answer(fd, "resp -2");
        /* FAKE_REFUSE_PORT_MEMBER=<file>: the instances it names are refused as members of a chain_ports chain */
        else if (expected && chain_ports_client(expected - 1) && file_names(getenv("FAKE_REFUSE_PORT_MEMBER"), id))
            answer(fd, "resp -902");
        else if (expected && !chain_ports_client(expected - 1) && !chain_stands(expected))
            answer(fd, "resp -902");
        else
        {
            load_plugin(tok[1]);
            memset(&g_inst[id], 0, sizeof(inst_t));
            g_inst[id].exists = 1;
            g_in_chain[id].chain = expected;
            g_expect[id][0] = '\0';
            g_inst[id].nostate = strstr(tok[1], "nostate") != NULL;
            snprintf(g_inst[id].uri, sizeof(g_inst[id].uri), "%s", tok[1]);
            g_inst[id].synth = strstr(tok[1], "synth") != NULL;
            g_inst[id].full = strstr(tok[1], "synth_full") != NULL;
            g_inst[id].nowindow = strstr(tok[1], "nowindow") != NULL;
            snprintf(g_inst[id].client, sizeof(g_inst[id].client), "%s", ntok > 3 ? tok[3] : "");
            answer(fd, "resp %d", id);
        }
    }
    else if (!strcmp(verb, OMX_VERB_CURVE_BIND) && ntok > 3 && n >= 0 && n < MAX_INST && g_inst[n].exists &&
             atoi(tok[2]) >= 0 && atoi(tok[2]) < CURVE_DISPLAYS)
    {
        int d = atoi(tok[2]), t, j;
        char kf[96];

        for (k = 5; k < ntok; k++)
            if (strstr(tok[k], "=nope"))
                break;
        if (k < ntok)
            answer(fd, "resp -103");
        else if (!strcmp(tok[3], "clear"))
        {
            g_curve[n][d].n = 0;
            answer(fd, "resp 0");
        }
        else if (ntok < 6)
            answer(fd, "resp -902");
        else
        {
            snprintf(kf, sizeof(kf), "%s %s", tok[3], tok[4]);
            if (strcmp(kf, g_curve[n][d].kf) != 0)
                g_curve[n][d].n = 0;
            snprintf(g_curve[n][d].kf, sizeof(g_curve[n][d].kf), "%s", kf);
            for (k = 5; k < ntok; k++)
            {
                char role[32];

                snprintf(role, sizeof(role), "%.*s", (int)strcspn(tok[k], "="), tok[k]);
                for (t = 0; t < g_curve[n][d].n && strcmp(g_curve[n][d].term[t], role); t++)
                    ;
                if (t == g_curve[n][d].n && t < CURVE_TERMS)
                    j = g_curve[n][d].n++, snprintf(g_curve[n][d].term[j], sizeof(g_curve[n][d].term[j]), "%s", role);
            }
            answer(fd, "resp 0");
        }
    }
    else if (!strcmp(verb, OMX_VERB_CURVE_POINTS) && ntok == 4 && n >= 0 && n < MAX_INST && g_inst[n].exists &&
             atoi(tok[2]) >= 0 && atoi(tok[2]) < CURVE_DISPLAYS)
    {
        if (g_curve[n][atoi(tok[2])].n == 0)
            answer(fd, "resp -537");
        else
            answer(fd, "resp 0 1 %d,%d", atoi(tok[2]), g_curve[n][atoi(tok[2])].n);
    }
    else if (verb_is(verb, EFFECT_REMOVE) && ntok == 2)
    {
        if (n == -1)
            memset(g_curve, 0, sizeof(g_curve));
        else if (n >= 0 && n < MAX_INST)
            memset(g_curve[n], 0, sizeof(g_curve[n]));
        if (n == -1)
        {
            memset(g_inst, 0, sizeof(g_inst));
            memset(g_in_chain, 0, sizeof(g_in_chain));
        }
        else if (n >= 0 && n < MAX_INST && g_inst[n].exists)
        {
            g_inst[n].exists = 0;
            chain_leave(n);
        }
        else
        {
            answer(fd, "resp -3");
            goto out;
        }
        for (k = 0; k < g_nout; k++)
            if (n == -1 || g_out[k].inst == n)
                g_out[k--] = g_out[--g_nout];
        answer(fd, "resp 0");
    }
    else if (!strcmp(verb, OMX_VERB_CHAIN) && getenv("FAKE_REFUSE_CHAIN") && access(getenv("FAKE_REFUSE_CHAIN"), F_OK) == 0)
        answer(fd, "resp -902");
    /* FAKE_REFUSE_CHAIN_MEMBER=<instance>: a chain line holding that member is refused, as a worker refuses a member not
     * as wide as the head's output, and every other chain line is taken */
    else if (!strcmp(verb, OMX_VERB_CHAIN) && getenv("FAKE_REFUSE_CHAIN_MEMBER") && chain_holds(tok, ntok, atoi(getenv("FAKE_REFUSE_CHAIN_MEMBER"))))
        answer(fd, "resp -902");
    /* FAKE_CHAIN_MEMBERS=<n>: a chain line of more members is refused, as omx-clap-host refuses one past
     * OMX_CLAP_CHAIN_MEMBERS_MAX */
    else if (!strcmp(verb, OMX_VERB_CHAIN) && getenv("FAKE_CHAIN_MEMBERS") && ntok - 2 > atoi(getenv("FAKE_CHAIN_MEMBERS")))
        answer(fd, "resp -902");
    else if (!strcmp(verb, OMX_VERB_CHAIN))
    {
        int held = ntok >= 3;

        for (k = 2; k < ntok; k++)
            held &= atoi(tok[k]) >= 0 && atoi(tok[k]) < MAX_INST && g_inst[atoi(tok[k])].exists;
        if (!held)
            answer(fd, "resp -3");
        else if (chain_ports_client(atoi(tok[1])) || chain_takes_from_another(tok, ntok))
            answer(fd, "resp -902");
        else
        {
            chain_set(tok, ntok);
            answer(fd, "resp 0");
        }
    }
    else if (verb_is(verb, EFFECT_SET_BPM) || verb_is(verb, EFFECT_SET_BPB) || verb_is(verb, TRANSPORT) ||
             verb_is(verb, TRANSPORT_SYNC))
    {
        if (getenv("FAKE_DIE_ON_SETTINGS") && access(getenv("FAKE_DIE_ON_SETTINGS"), F_OK) == 0)
            _exit(1);
        answer(fd, getenv("FAKE_REFUSE_SETTINGS") ? "resp -902" : "resp 0");
    }
    else if (presets_learn && !strcmp(presets_learn, "state") && verb_is(verb, EFFECT_PRESET_SHOW) && ntok == 2)
    {
        /* mod-host's answer: the state lilv writes for the preset, with no resp before it */
        char state[128];

        snprintf(state, sizeof(state), "@prefix fake: <urn:fake:pid:%d> .", (int)getpid());
        answer(fd, state);
    }
    else if (presets_learn && (!strcmp(presets_learn, "answer") || !strcmp(presets_learn, "state")) &&
             verb_is(verb, EFFECT_PRESET_SHOW) && ntok == 3 &&
             isdigit((unsigned char)tok[1][0]))
        /* the instance form: one line of JSON, as docs/presets.md declares it (mod-host's form, a uri, answers resp 0) */
        answer(fd, n >= 0 && n < MAX_INST && g_inst[n].exists
                       ? "resp 0 {\"name\":\"Warm\",\"loadKey\":\"warm\",\"location\":\"file:///presets/warm.json\"}"
                       : "resp -3");
    else if (presets_learn && (verb_is(verb, EFFECT_PRESET_SHOW) || verb_is(verb, BUNDLE_ADD) ||
                               verb_is(verb, BUNDLE_REMOVE)))
        answer(fd, strcmp(presets_learn, "answer") ? "resp -902" : "resp 0");
    else if (presets_learn && !strcmp(presets_learn, "answer") && verb_is(verb, EFFECT_PRESET_SAVE) && ntok == 5 &&
             n >= 0 && n < MAX_INST && g_inst[n].exists)
    {
        /* plugin-hostd#3: preset_save <n> <dir> <file name> <label>, mod-host's own grammar: an LV2 worker writes a
         * standard pset bundle, never org.openmixer.preset (docs/presets.md); the fake writes the minimal shape a
         * standard LV2 preset loader reads back, so a daemon test can check the bundle the daemon's relay produced
         * with lilv, not by string matching */
        char bundle[512], manifest[560];
        FILE *f;

        mkdir(tok[2], 0755);
        snprintf(bundle, sizeof(bundle), "%s/%s.lv2", tok[2], tok[3]);
        mkdir(bundle, 0755);
        snprintf(manifest, sizeof(manifest), "%s/manifest.ttl", bundle);
        if ((f = fopen(manifest, "w")))
        {
            fprintf(f,
                    "@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n"
                    "@prefix pset: <http://lv2plug.in/ns/ext/presets#> .\n"
                    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                    "<> a pset:Preset ;\n"
                    "    rdfs:label \"%s\" .\n",
                    tok[4]);
            fclose(f);
        }
        /* the preset's own file, in the lines omx-clap-host writes it: plugin-hostd-jalv puts its label in */
        snprintf(manifest, sizeof(manifest), "%s/%s.ttl", bundle, tok[3]);
        if ((f = fopen(manifest, "w")))
        {
            fprintf(f,
                    "@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n"
                    "@prefix pset: <http://lv2plug.in/ns/ext/presets#> .\n"
                    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n\n"
                    "<>\n\ta pset:Preset ;\n\tlv2:appliesTo <%s> ;\n\trdfs:label \"%s\" ;\n"
                    "\tlv2:port [ lv2:symbol \"gain\" ; pset:value 1.0 ] .\n",
                    g_inst[n].uri, tok[4]);
            fclose(f);
        }
        answer(fd, "resp 0");
    }
    else if (presets_learn &&
             (verb_is(verb, EFFECT_PRESET_LOAD) || verb_is(verb, EFFECT_PRESET_SAVE) || verb_is(verb, MIDI_LEARN) ||
              verb_is(verb, MIDI_MAP) || verb_is(verb, MIDI_UNMAP) || verb_is(verb, CV_MAP) || verb_is(verb, CV_UNMAP)))
        answer(fd, strcmp(presets_learn, "answer")                           ? "resp -902"
                   : n >= 0 && n < MAX_INST && g_inst[n].exists ? "resp 0"
                                                                : "resp -3");
    else if (n >= 0 && n < MAX_INST && !g_inst[n].exists && !verb_is(verb, STATE_SAVE) && !verb_is(verb, STATE_LOAD) &&
             !verb_is(verb, EFFECT_CONNECT) && !verb_is(verb, EFFECT_DISCONNECT) && strcmp(verb, "list_connections") &&
             !verb_is(verb, QUIT))
        answer(fd, "resp -3");
    else if (verb_is(verb, EFFECT_PARAM_SET) && ntok == 4)
    {
        if (!strcmp(tok[2], "hang") && strcmp(tok[3], "0"))
            sleep(60);
        if (!strcmp(tok[2], "wedge") && strcmp(tok[3], "0"))
        {
            signal(SIGTERM, SIG_IGN);
            for (;;)
                pause();
        }
        if (!strcmp(tok[2], "crashnow") && atof(tok[3]) != 0.0)
            crash();
        if (!strcmp(tok[2], "takes"))
            usleep(atoi(tok[3]) * 1000);
        if ((!strcmp(tok[2], "needs_next") && !next_line_comes(fd, msg, 2000)) ||
            (!strcmp(tok[2], "came_with") && !next_line_comes(fd, msg, 0)))
        {
            answer(fd, "resp -902");
            return;
        }
        set_param(&g_inst[n], tok[2], tok[3]);
        say_file();
        if (!strcmp(tok[2], "pages_changed") && atof(tok[3]) != 0.0)
        {
            char event[64];

            snprintf(event, sizeof(event), PHD_EVENT_REMOTE_PAGES_CHANGED_FMT, n);
            socket_send_feedback(event);
        }
        if (!strcmp(tok[2], "abi_clobber_all") && atof(tok[3]) != 0.0)
        {
            char event[96];

            for (int k = 0; k < MAX_INST; k++)
                if (g_inst[k].exists)
                {
                    snprintf(event, sizeof(event), PHD_EVENT_ABI_CLOBBER " %d 0x1 x19 process 2", k);
                    socket_send_feedback(event);
                }
        }
        if (!strcmp(tok[2], PHD_EVENT_ABI_CLOBBER) && atof(tok[3]) != 0.0)
        {
            char event[96];

            snprintf(event, sizeof(event), PHD_EVENT_ABI_CLOBBER " %d 0x1 x19 process 2", n);
            socket_send_feedback(event);
        }
        if (!strcmp(tok[2], "long_line") && atof(tok[3]) > 0.0)
        {
            size_t size = (size_t)atof(tok[3]);
            char *line = malloc(size + 1), event[64];

            memset(line, 'x', size);
            line[size] = '\0';
            socket_send_feedback(line);
            free(line);
            snprintf(event, sizeof(event), PHD_EVENT_REMOTE_PAGES_CHANGED_FMT, n);
            socket_send_feedback(event);
        }
        if (!strcmp(tok[2], "gesture") && atof(tok[3]) != 0.0)
        {
            char event[128];

            snprintf(event, sizeof(event), PHD_EVENT_PARAM_GESTURE_FMT, n, "0", PHD_GESTURE_BEGIN);
            socket_send_feedback(event);
            snprintf(event, sizeof(event), EFFECT_PARAM_SET, n, "0", tok[3]);
            socket_send_feedback(event);
            snprintf(event, sizeof(event), PHD_EVENT_PARAM_GESTURE_FMT, n, "0", PHD_GESTURE_END);
            socket_send_feedback(event);
            snprintf(event, sizeof(event), PHD_EVENT_REMOTE_PAGE_SUGGEST_FMT, n, 8u);
            socket_send_feedback(event);
        }
        if (!strcmp(tok[2], "moves") && atof(tok[3]) != 0.0)
        {
            char event[128];

            snprintf(event, sizeof(event), PHD_EVENT_PARAM_SET_FMT, n, "0", tok[3]);
            socket_send_feedback(event);
            snprintf(event, sizeof(event), PHD_EVENT_PARAM_SET_FMT, n, "0", "0.25");
            socket_send_feedback(event);
        }
        if (!strcmp(tok[2], "hold") && atof(tok[3]) != 0.0)
        {
            char event[128];

            snprintf(event, sizeof(event), PHD_EVENT_PARAM_GESTURE_FMT, n, "0", PHD_GESTURE_BEGIN);
            socket_send_feedback(event);
        }
        if (!strcmp(tok[2], "crash") && atof(tok[3]) != 0.0)
        {
            const char *once = getenv("FAKE_CRASH_ONCE");

            if (once && access(once, F_OK) == 0)
                ;
            else
            {
                const char *after = getenv("FAKE_CRASH_AFTER_MS");
                long ms = after ? atol(after) : 30;
                struct itimerval timer = { { 0, 0 }, { ms / 1000, (ms % 1000) * 1000 } };

                if (once)
                    close(open(once, O_CREAT | O_WRONLY, 0644));
                signal(SIGALRM, crash_alarm);
                setitimer(ITIMER_REAL, &timer, NULL);
            }
        }
        answer(fd, "resp 0");
    }
    else if (verb_is(verb, EFFECT_PARAM_GET) && ntok == 3 && !strcmp(tok[2], "ptrace"))
        /* what a plugin that pokes at a process gets: ESRCH from an untraced self, EPERM under the worker's filter */
        answer(fd, "resp 0 %d", ptrace(PTRACE_PEEKUSER, getpid(), NULL, NULL) == -1 ? errno : 0);
    else if (verb_is(verb, EFFECT_PARAM_GET) && ntok == 3 && !strncmp(tok[2], "xruns=", 6))
    {
        char event[128];

        snprintf(event, sizeof(event), PHD_EVENT_XRUNS " %s", tok[2] + 6);
        socket_send_feedback(event);
        answer(fd, "resp 0 0");
    }
    else if (verb_is(verb, EFFECT_PARAM_GET) && ntok == 3 && !strncmp(tok[2], "moved=", 6))
    {
        /* the plugin moves its parameter "0" by itself: it holds the value and says so on the feedback port, and no
         * setting of the controller's is in it (a read, so the daemon's ledger keeps nothing of it) */
        char event[128];

        set_param(&g_inst[n], "0", tok[2] + 6);
        snprintf(event, sizeof(event), PHD_EVENT_PARAM_SET_FMT, n, "0", tok[2] + 6);
        socket_send_feedback(event);
        answer(fd, "resp 0 0");
    }
    else if (verb_is(verb, EFFECT_PARAM_GET) && ntok == 3)
    {
        const char *value = get_param(&g_inst[n], tok[2]);

        if (value)
            answer(fd, "resp 0 %s", value);
        else
            answer(fd, "resp -103");
    }
    else if (!strcmp(verb, OMX_VERB_PARAM_GET_MANY) && ntok > 2)
    {
        char out[2048] = "resp 0";

        /* every value, as param_get answers each, or the first refusal alone */
        for (k = 2; k < ntok; k++)
        {
            const char *value = get_param(&g_inst[n], tok[k]);

            if (!value)
                break;
            snprintf(out + strlen(out), sizeof(out) - strlen(out), " %s", value);
        }
        if (k < ntok)
            answer(fd, "resp -103");
        else
            answer(fd, "%s", out);
    }
    else if (!strcmp(verb, OMX_VERB_PARAM_SET_MANY) && ntok > 2)
    {
        /* all or nothing, as a worker built on the library sets them: every pair checked first (a symbol starting
         * with "nope" is one the plugin does not have), then every value set */
        char *end;

        for (k = 2; k < ntok; k += 2)
        {
            if (!strncmp(tok[k], "nope", 4))
                break;
            if (k + 1 >= ntok || (strtod(tok[k + 1], &end), *end != '\0'))
                break;
        }
        if (k < ntok)
            answer(fd, "resp %d %d", !strncmp(tok[k], "nope", 4) ? -103 : -902, (k - 2) / 2 + 1);
        else
        {
            for (k = 2; k + 1 < ntok; k += 2)
                set_param(&g_inst[n], tok[k], tok[k + 1]);
            answer(fd, "resp 0");
        }
    }
    else if (verb_is(verb, EFFECT_BYPASS) && ntok == 3)
    {
        set_param(&g_inst[n], ":bypass", tok[2]);
        answer(fd, "resp 0");
    }
    else if (verb_is(verb, EFFECT_PRESET_LOAD) && ntok == 3)
    {
        const char *bypass = get_param(&g_inst[n], ":bypass");
        char keep[128] = "";

        if (bypass)
            snprintf(keep, sizeof(keep), "%s", bypass);
        g_inst[n].count = 0;
        if (keep[0])
            set_param(&g_inst[n], ":bypass", keep);
        set_param(&g_inst[n], "preset", tok[2]);
        answer(fd, "resp 0");
    }
    else if (verb_is(verb, MONITOR_OUTPUT) && ntok == 3)
    {
        int found = !strcmp(tok[2], "none");

        for (k = 0; k < g_nout && !found; k++)
            found = g_out[k].inst == n && !strcmp(g_out[k].sym, tok[2]);
        if (!found && g_nout < MAX_OUTPUTS)
        {
            g_out[g_nout].inst = n;
            snprintf(g_out[g_nout].sym, sizeof(g_out[0].sym), "%s", tok[2]);
            g_out[g_nout++].k = 0;
        }
        answer(fd, "resp %d", strcmp(tok[2], "none") ? 1 : 0);
    }
    else if (!strcmp(verb, OMX_VERB_MONITOR_OUTPUT_OFF) && ntok == 3)
    {
        for (k = 0; k < g_nout; k++)
            if (g_out[k].inst == n && !strcmp(g_out[k].sym, tok[2]))
            {
                g_out[k--] = g_out[--g_nout];
                break;
            }
        answer(fd, "resp 0");
    }
    else if (!strcmp(verb, OMX_VERB_TRACK_INFO))
        answer(fd, "resp 0");
    else if (!strcmp(verb, OMX_VERB_PROPERTY_LIST) && ntok == 2)
        answer(fd, "resp 1");
    else if (!strcmp(verb, OMX_VERB_PROPERTY_INFO) && ntok == 3)
        answer(fd, strcmp(tok[2], "0") ? "resp %d" : "resp 0 file path rw \"File\"", OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP);
    else if (!strcmp(verb, OMX_VERB_PROPERTY_GET) && ntok == 3)
    {
        if (!strcmp(tok[2], "file"))
            answer(fd, "resp 0 \"/tmp/fake.wav\"");
        else
            answer(fd, "resp %d", strncmp(tok[2], "writeonly", 9) ? OMX_REPLY_HOST_PROPERTY_SYMBOL_INVALID_RESP
                                                                   : OMX_REPLY_HOST_PROPERTY_ACCESS_RESP);
    }
    else if (!strcmp(verb, OMX_VERB_PROPERTY_SET) && ntok >= 4)
        answer(fd, "resp %d", strncmp(tok[2], "readonly", 8) ? 0 : OMX_REPLY_HOST_PROPERTY_ACCESS_RESP);
    else if (!strcmp(verb, PHD_VERB_SHOW_EXTERNAL_UI) && ntok == 2)
        answer(fd, g_inst[n].nowindow ? "resp %d hosting.window.unsupported" : "resp 0", ERR_EXTERNAL_UI_UNAVAILABLE);
    else if (!strcmp(verb, OMX_VERB_HIDE_EXTERNAL_UI) && ntok == 2)
        answer(fd, "resp 0");
    else if (!strcmp(verb, OMX_VERB_NOTE_INPUT) && ntok == 2)
        answer(fd, "resp 0 %s", g_inst[n].synth ? "midi_in" : PHD_NO_NOTE_INPUT);
    else if (!strcmp(verb, OMX_VERB_NOTE_ON) || !strcmp(verb, OMX_VERB_NOTE_OFF) || !strcmp(verb, OMX_VERB_ALL_NOTES_OFF))
        answer(fd, "resp %d", !g_inst[n].synth ? OMX_REPLY_HOST_NO_NOTE_INPUT_RESP : g_inst[n].full ? OMX_REPLY_HOST_NOTE_QUEUE_FULL_RESP : 0);
    else if (!strcmp(verb, OMX_VERB_REMOTE_PAGES) && ntok == 2)
        answer(fd, "resp 2");
    else if (!strcmp(verb, OMX_VERB_REMOTE_PAGE_GET) && ntok == 3 && !strcmp(tok[2], "0"))
        answer(fd, "resp 0 7 \"Main\" \"Page \\\"A\\\"\" 0 2 - - - - - -");
    else if (!strcmp(verb, OMX_VERB_REMOTE_PAGE_GET) && ntok == 3 && !strcmp(tok[2], "1"))
        answer(fd, "resp 0 8 \"\" \"Two\" 2 - - - - - - -");
    else if (!strcmp(verb, OMX_VERB_REMOTE_PAGE_GET) && ntok == 3)
        answer(fd, "resp -902");
    else if (!strcmp(verb, OMX_VERB_PRESET_LIST) && ntok == 2)
    {
        /* plugin-hostd#3: a plugin pinned outside the worker's own preset search (Zynthian's Surge XT, at
         * /usr/local/lib/clap) browses nothing until CLAP_PATH holds that directory; FAKE_PRESET_NEEDS_CLAP_PATH
         * stands for that directory, and the fake answers as a worker whose CLAP_PATH does not hold it does */
        const char *need = getenv("FAKE_PRESET_NEEDS_CLAP_PATH"), *have = getenv("CLAP_PATH");

        answer(fd, need && (!have || !strstr(have, need)) ? "resp %d" : "resp 2", ERR_HOST_INVALID_PRESET_URI);
    }
    else if (!strcmp(verb, OMX_VERB_PRESET_GET) && ntok == 3 && !strcmp(tok[2], "0"))
        answer(fd, "resp 0 \"file:///presets/warm.clap-preset\" \"Warm\"");
    else if (!strcmp(verb, OMX_VERB_PRESET_GET) && ntok == 3 && !strcmp(tok[2], "1"))
        answer(fd, "resp 0 urn:fake:bright \"Bright \\\"B\\\"\"");
    else if (!strcmp(verb, OMX_VERB_PRESET_GET) && ntok == 3)
        answer(fd, "resp -902");
    else if (!strcmp(verb, OMX_VERB_PARAM_INFO) && ntok == 3)
        answer(fd, !strcmp(tok[2], "0") ? "resp 0 ms linear 1 2000 350 1 time_ms" : !strcmp(tok[2], "1") ? "resp -511" : "resp -103");
    else if (verb_is(verb, EFFECT_PATCH_SET) && ntok == 4)
    {
        char key[80], *r, *w;

        /* mod-host's reader undoes \" in a quoted word, and nothing else */
        for (r = w = tok[3]; *r; r++)
            if (!(r[0] == '\\' && r[1] == '"'))
                *w++ = *r;
        *w = '\0';
        snprintf(key, sizeof(key), "patch:%s", tok[2]);
        set_param(&g_inst[n], key, tok[3]);
        answer(fd, "resp 0");
    }
    else if (verb_is(verb, EFFECT_PATCH_GET) && ntok == 3)
    {
        char key[80], *typed = NULL, *event = NULL;
        const char *value;

        snprintf(key, sizeof(key), "patch:%s", tok[2]);
        value = get_param(&g_inst[n], key);
        if (getenv("FAKE_PATCH_GET") && asprintf(&typed, "resp 0 %s", getenv("FAKE_PATCH_GET")) > 0)
        {
            answer(fd, typed);
            value = NULL;
        }
        else
            answer(fd, "resp 0");
        /* mod-host's line on the feedback port: its patch_set, the atom type before the value */
        if (value && asprintf(&typed, "%c %s", value[0] == '/' ? 'p' : 's', value) > 0 &&
            asprintf(&event, EFFECT_PATCH_SET, n, tok[2], typed) > 0)
            socket_send_feedback(event);
        free(typed);
        free(event);
    }
    else if (verb_is(verb, STATE_SAVE) && ntok == 2)
    {
        int refused = 0;

        /* FAKE_SAVE_CRASH_FILE names a file: while it exists, a state_save aborts before the reply, as a plugin that
         * dies in its state callback does; with an instance number in the file, only a worker that holds it */
        if (getenv("FAKE_SAVE_CRASH_FILE"))
        {
            FILE *f = fopen(getenv("FAKE_SAVE_CRASH_FILE"), "r");
            int only = -1;

            if (f)
            {
                if (fscanf(f, "%d", &only) != 1)
                    only = -1;
                fclose(f);
                if (only < 0 || (only < MAX_INST && g_inst[only].exists))
                    crash();
            }
        }
        mkdir(tok[1], 0755);
        for (k = 0; k < MAX_INST; k++)
        {
            char path[1024];
            FILE *f;
            int p;

            if (!g_inst[k].exists || g_inst[k].nostate)
                continue;
            if (save_refused(k))
            {
                refused = 1;
                continue;
            }
            state_path(path, sizeof(path), tok[1], k);
            f = fopen(path, "w");
            if (!f)
                continue;
            for (p = 0; p < g_inst[k].count; p++)
                if (g_inst[k].name[p][0] != ':')
                    fprintf(f, "%s %s\n", g_inst[k].name[p], g_inst[k].text[p]);
            fclose(f);
        }
        answer(fd, "resp %d", refused ? OMX_REPLY_HOST_STATE_SAVE_FAILED_RESP : 0);
    }
    else if (verb_is(verb, STATE_LOAD) && ntok == 2)
    {
        for (k = 0; k < MAX_INST; k++)
        {
            char path[1024], name[64], text[128], bypass[128] = "";
            const char *b;
            FILE *f;

            if (!g_inst[k].exists)
                continue;
            state_path(path, sizeof(path), tok[1], k);
            f = fopen(path, "r");
            if (!f)
                continue;
            b = get_param(&g_inst[k], ":bypass");
            if (b)
                snprintf(bypass, sizeof(bypass), "%s", b);
            g_inst[k].count = 0;
            if (bypass[0])
                set_param(&g_inst[k], ":bypass", bypass);
            while (fscanf(f, "%63s %127s", name, text) == 2)
                set_param(&g_inst[k], name, text);
            fclose(f);
        }
        answer(fd, "resp 0");
    }
    else if (verb_is(verb, EFFECT_CONNECT) && ntok == 3 && getenv("FAKE_CONNECT_AFTER_MS") &&
             since_start_ms() < atol(getenv("FAKE_CONNECT_AFTER_MS")))
        answer(fd, "resp -205");
    else if (verb_is(verb, EFFECT_CONNECT) && ntok == 3 && strstr(tok[1], ":needs_next") && !next_line_comes(fd, msg, 2000))
        answer(fd, "resp -902");
    else if (verb_is(verb, EFFECT_CONNECT) && ntok == 3)
    {
        if (strstr(tok[1], ":crashnow"))
            crash();
        if (g_nconns < MAX_CONNS)
            snprintf(g_conns[g_nconns++], sizeof(g_conns[0]), "%s>%s", tok[1], tok[2]);
        answer(fd, "resp 0");
    }
    else if (verb_is(verb, EFFECT_DISCONNECT) && ntok == 3)
    {
        char want[256];

        snprintf(want, sizeof(want), "%s>%s", tok[1], tok[2]);
        for (k = 0; k < g_nconns; k++)
            if (!strcmp(g_conns[k], want))
            {
                memcpy(g_conns[k], g_conns[--g_nconns], sizeof(g_conns[0]));
                break;
            }
        answer(fd, "resp 0");
    }
    else if (!strcmp(verb, "list_connections"))
    {
        char out[2048] = "resp 0";

        for (k = 0; k < g_nconns; k++)
            snprintf(out + strlen(out), sizeof(out) - strlen(out), " %s", g_conns[k]);
        answer(fd, "%s", out);
    }
    else if (verb_is(verb, QUIT))
    {
        answer(fd, "resp 0");
        running = 0;
        socket_finish();
    }
    else
        answer(fd, "resp -902");
out:
    free(copy);
    free(line);
}

/* every monitored output, once a tick (FAKE_FEEDBACK_BURST times), its counter the value */
static void idle(void)
{
    const char *burst = getenv("FAKE_FEEDBACK_BURST");
    int n, times = burst ? atoi(burst) : 1, t;
    char line[256];

    for (n = 0; n < g_nout; n++)
        for (t = 0; t < times; t++)
        {
            snprintf(line, sizeof(line), OUTPUT_SET, g_out[n].inst, g_out[n].sym, (float)g_out[n].k++);
            socket_send_feedback(line);
        }
}

int main(int argc, char **argv)
{
    int opt, port = 5555, fb_port = 0;
    struct sigaction sig;

    clock_gettime(CLOCK_MONOTONIC, &g_start);
    /* omx-clap-host's --thread-pool=<qualified|off|on>: any other word is refused, as the host refuses it */
    static const struct option longs[] = {{"thread-pool", required_argument, NULL, 't'},
                                          {"capabilities", no_argument, NULL, 'C'}, {NULL, 0, NULL, 0}};

    while ((opt = getopt_long(argc, argv, "np:f:LD:", longs, NULL)) != -1)
        if (opt == 'C')
        {
            /* omx-clap-host's words, and with FAKE_CHAIN_MEMBERS=<n> the most members of a chain, chain_members=<n> */
            printf("chain_expect\nmono_in_stereo\nmixed_width\n%s", getenv("FAKE_NO_CHAIN_PORTS") ? "" : "member_ports\n");
            if (getenv("FAKE_CHAIN_MEMBERS"))
                printf("chain_members=%s\n", getenv("FAKE_CHAIN_MEMBERS"));
            return 0;
        }
        else if (opt == 't')
        {
            if (strcmp(optarg, "qualified") && strcmp(optarg, "off") && strcmp(optarg, "on"))
                return EXIT_FAILURE;
        }
        else if (opt == 'p')
            port = atoi(optarg);
        else if (opt == 'f')
            fb_port = atoi(optarg);
        else if (opt == 'D')
        {
            char hex[PHD_SHA256_HEX_LEN + 1];
            int fd = open(optarg, O_RDONLY | O_CLOEXEC);
            const char *scheme = fd < 0 ? NULL : phd_pin_fd_scheme(fd);

            if (!scheme || phd_pin_fd_digest(fd, hex) != 0)
                return EXIT_FAILURE;
            printf("%s %s\n", hex, scheme);
            close(fd);
            return 0;
        }
        else if (opt == 'L')
        {
            char pin[PHD_SHA256_HEX_LEN + 64];

            layout_pin(pin, sizeof(pin));
            printf("%s\n", pin);
            return 0;
        }
    /* the daemon holds a worker's ports against whoever asks for any port, not against a program that is told the number: a
     * worker that finds one taken exits before it listens. FAKE_BIND_FAIL_ONCE=<file> is that, once; FAKE_BIND_FAIL_ALWAYS, always */
    /* before the start is told: whoever reads it may count on what SIGTERM does */
    memset(&sig, 0, sizeof(sig));
    sig.sa_handler = getenv("FAKE_KEEP_ON") && access(getenv("FAKE_KEEP_ON"), F_OK) == 0 ? SIG_IGN : term_signal;
    sigemptyset(&sig.sa_mask);
    sigaction(SIGTERM, &sig, NULL);
    if (getenv("FAKE_STARTS"))
    {
        FILE *starts = fopen(getenv("FAKE_STARTS"), "a");

        if (starts)
        {
            fprintf(starts, "%d\n", (int)getpid());
            fclose(starts);
        }
    }
    if (getenv("FAKE_BIND_FAIL_ALWAYS"))
        return EXIT_FAILURE;
    if (getenv("FAKE_BIND_FAIL_ONCE") && access(getenv("FAKE_BIND_FAIL_ONCE"), F_OK) != 0)
    {
        FILE *mark = fopen(getenv("FAKE_BIND_FAIL_ONCE"), "w");

        if (mark)
            fclose(mark);
        return EXIT_FAILURE;
    }
    if (socket_start(port, fb_port, 4096) < 0)
        return EXIT_FAILURE;
    socket_set_receive_cb(receive);
    protocol_add_hello();
    socket_set_idle_cb(idle);
    socket_set_idle_interval(20);
    if (getenv("FAKE_WARN_BEFORE_READY"))
    {
        int n = atoi(getenv("FAKE_WARN_BEFORE_READY")), i;

        for (i = 0; i < n; i++)
            fprintf(stderr, "load_dir_entry(): warning: Skipping non-directory `/a/world/of/stray/files/entry-%d.c' within path entry\n", i);
        fflush(stderr);
    }
    if (getenv("FAKE_READY_AFTER_MS"))
    {
        long ms = atol(getenv("FAKE_READY_AFTER_MS"));
        struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };

        while (nanosleep(&ts, &ts) == -1 && errno == EINTR)
            ;
    }
    printf("fake-host ready!\n");
    fflush(stdout);
    while (running)
        socket_run(0);
    socket_finish();
    /* FAKE_LEAVE_MS: the end takes that long after the signal, as a real worker's plugins and libraries can take */
    if (getenv("FAKE_LEAVE_MS"))
        usleep((useconds_t)atoi(getenv("FAKE_LEAVE_MS")) * 1000u);
    while (getenv("FAKE_LEAVE_HOLD") && access(getenv("FAKE_LEAVE_HOLD"), F_OK) == 0)
        usleep(10000);
    return 0;
}
