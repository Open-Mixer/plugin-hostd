/* SPDX-License-Identifier: GPL-3.0-or-later */

/* The LV2 plugin of the real-worker test of the adapter (tests/lv2_adapter_e2e.py): a mono gain that every LV2 host
 * runs, under these URIs. "gain" is the one omx-clap-host's adapter takes; "atom-in" adds an atom input that supports
 * no MIDI, which the adapter takes too (it feeds the input empty sequences) and mod-host runs with the notes by jack;
 * "fixed-block" requires the host feature buf-size#fixedBlockLength, which the adapter lacks and refuses
 * (hosting.features.missing) and mod-host provides; "based" is "gain" again
 * under http://plugin-hostd.invalid/fixture/based, named in a manifest the test writes with an @base, so lilv finds it
 * and the adapter's search of the manifest text does not (resp -101). "stress" is "gain" that breaks on cue, for the
 * probe runner's LV2 tests (tests/probe_test.py). The ports, by index: 0 in, 1 out, 2 gain (a factor), 3 events
 * (atom-in only). "stereo" is the stereo effect of the LV2 steps of tests/jack_e2e.py, which run it in mod-host: the
 * gain on two channels, ports 0 and 1 in, 2 and 3 out, 4 gain. "controls" is the plugin of the tests of
 * plugin-hostd-jalv: properties and a saved state, with a file of its own in it. */

#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <lv2/atom/atom.h>
#include <lv2/atom/util.h>
#include <lv2/core/lv2.h>
#include <lv2/patch/patch.h>
#include <lv2/state/state.h>
#include <lv2/urid/urid.h>

#define FIXTURE_URI "urn:plugin-hostd:test:"
/* a hierarchical uri, so that a relative <based> resolves against it as an @base */
#define FIXTURE_BASE "http://plugin-hostd.invalid/fixture/"

typedef struct {
    const float *in;
    float *out;
    const float *gain;
} fixture_t;

static LV2_Handle instantiate(const LV2_Descriptor *descriptor, double rate, const char *bundle, const LV2_Feature *const *features)
{
    (void)descriptor;
    (void)rate;
    (void)bundle;
    (void)features;
    return calloc(1, sizeof(fixture_t));
}

static void connect_port(LV2_Handle instance, uint32_t port, void *data)
{
    fixture_t *f = instance;

    if (port == 0)
        f->in = data;
    else if (port == 1)
        f->out = data;
    else if (port == 2)
        f->gain = data;
}

typedef struct {
    const float *in[2];
    float *out[2];
    const float *gain;
} stereo_t;

static LV2_Handle instantiate_stereo(const LV2_Descriptor *descriptor, double rate, const char *bundle, const LV2_Feature *const *features)
{
    (void)descriptor;
    (void)rate;
    (void)bundle;
    (void)features;
    return calloc(1, sizeof(stereo_t));
}

static void connect_port_stereo(LV2_Handle instance, uint32_t port, void *data)
{
    stereo_t *f = instance;

    if (port < 2)
        f->in[port] = data;
    else if (port < 4)
        f->out[port - 2] = data;
    else if (port == 4)
        f->gain = data;
}

static void run_stereo(LV2_Handle instance, uint32_t frames)
{
    stereo_t *f = instance;
    float gain = f->gain ? *f->gain : 1.0f;
    uint32_t c, n;

    for (c = 0; c < 2; c++)
    {
        if (!f->in[c] || !f->out[c])
            continue;
        for (n = 0; n < frames; n++)
            f->out[c][n] = f->in[c][n] * gain;
    }
}

static void run(LV2_Handle instance, uint32_t frames)
{
    fixture_t *f = instance;
    float gain = f->gain ? *f->gain : 1.0f;
    uint32_t n;

    if (!f->in || !f->out)
        return;
    for (n = 0; n < frames; n++)
        f->out[n] = f->in[n] * gain;
}

/* stress: the gain, with the fault STRESS_FAULT names on its first run() in the process, as tests/stress_plugin.c does
 * for CLAP: crash aborts, hang spins forever, fork leaves a process of its own session behind (its pid written to the
 * file STRESS_FORK_PIDFILE names before run() returns) */
static void fault_once(void)
{
    static int done;
    const char *fault = getenv("STRESS_FAULT");
    int ready[2];
    char c;

    if (done || !fault)
        return;
    done = 1;
    if (!strcmp(fault, "crash"))
        abort();
    if (!strcmp(fault, "hang"))
        for (;;)
            ;
    if (!strcmp(fault, "fork") && pipe(ready) == 0)
    {
        if (fork() == 0)
        {
            const char *pidfile = getenv("STRESS_FORK_PIDFILE");

            setsid();
            if (pidfile)
            {
                FILE *f = fopen(pidfile, "w");

                if (f)
                {
                    fprintf(f, "%d\n", (int)getpid());
                    fclose(f);
                }
            }
            close(ready[1]);
            sleep(60);
            _exit(0);
        }
        close(ready[1]);
        while (read(ready[0], &c, 1) > 0)
            ;
        close(ready[0]);
    }
}

static void run_stress(LV2_Handle instance, uint32_t frames)
{
    fault_once();
    run(instance, frames);
}

static void cleanup(LV2_Handle instance)
{
    free(instance);
}

/* "controls": the gain, and what a preset holds besides ports. Its state names the file it was given by an abstract path,
 * and a file the plugin makes at each save (the note's text), which it reads back at the restore: the port "level"
 * reads how many bytes it found there. Ports: 0 in, 1 out, 2 control, 3 gain, 4 trim, 5 level, 6 mode. */
#define CONTROLS_URI FIXTURE_URI "controls"
#define CONTROLS_TEXT 512

typedef struct {
    const float *in, *gain;
    float *out, *level;
    const LV2_Atom_Sequence *control;
    LV2_URID_Map *map;
    LV2_URID atom_float, atom_path, atom_string, patch_set, patch_property, patch_value;
    LV2_URID amount, file, note, made;
    float value;                /* the amount */
    float found;                /* the bytes of its own file the last restore read */
    char path[CONTROLS_TEXT];   /* the file, "" for none */
    char text[CONTROLS_TEXT];   /* the note */
} controls_t;

static LV2_URID urid(controls_t *c, const char *uri)
{
    return c->map->map(c->map->handle, uri);
}

/* the data of a feature, NULL when the host does not give it */
static void *feature(const LV2_Feature *const *features, const char *uri)
{
    for (; features && *features; features++)
        if (!strcmp((*features)->URI, uri))
            return (*features)->data;
    return NULL;
}

static LV2_Handle instantiate_controls(const LV2_Descriptor *descriptor, double rate, const char *bundle, const LV2_Feature *const *features)
{
    controls_t *c = calloc(1, sizeof(*c));

    (void)descriptor;
    (void)rate;
    (void)bundle;
    if (!c || !(c->map = feature(features, LV2_URID__map)))
    {
        free(c);
        return NULL;
    }
    c->atom_float = urid(c, LV2_ATOM__Float);
    c->atom_path = urid(c, LV2_ATOM__Path);
    c->atom_string = urid(c, LV2_ATOM__String);
    c->patch_set = urid(c, LV2_PATCH__Set);
    c->patch_property = urid(c, LV2_PATCH__property);
    c->patch_value = urid(c, LV2_PATCH__value);
    c->amount = urid(c, CONTROLS_URI "#amount");
    c->file = urid(c, CONTROLS_URI "#file");
    c->note = urid(c, CONTROLS_URI "#note");
    c->made = urid(c, CONTROLS_URI "#made");
    c->value = 0.25f;
    return c;
}

static void connect_port_controls(LV2_Handle instance, uint32_t port, void *data)
{
    controls_t *c = instance;

    if (port == 0)
        c->in = data;
    else if (port == 1)
        c->out = data;
    else if (port == 2)
        c->control = data;
    else if (port == 3)
        c->gain = data;
    else if (port == 5)
        c->level = data;
}

static void run_controls(LV2_Handle instance, uint32_t frames)
{
    controls_t *c = instance;
    uint32_t i;

    if (c->control)
        LV2_ATOM_SEQUENCE_FOREACH(c->control, ev)
        {
            const LV2_Atom_Object *obj = (const LV2_Atom_Object *)&ev->body;
            const LV2_Atom *property = NULL, *value = NULL;
            LV2_URID key;

            if (obj->body.otype != c->patch_set)
                continue;
            lv2_atom_object_get(obj, c->patch_property, &property, c->patch_value, &value, 0);
            if (!property || !value)
                continue;
            key = ((const LV2_Atom_URID *)property)->body;
            if (key == c->amount && value->type == c->atom_float)
                c->value = ((const LV2_Atom_Float *)value)->body;
            else if ((key == c->file || key == c->note) && value->size <= CONTROLS_TEXT)
                snprintf(key == c->file ? c->path : c->text, CONTROLS_TEXT, "%.*s", (int)value->size, (const char *)(value + 1));
        }
    for (i = 0; i < frames; i++)
        c->out[i] = c->in[i] * *c->gain;
    *c->level = c->found;
}

static LV2_State_Status save_controls(LV2_Handle instance, LV2_State_Store_Function store, LV2_State_Handle handle, uint32_t flags,
                                      const LV2_Feature *const *features)
{
    const uint32_t pod = LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE;
    controls_t *c = instance;
    LV2_State_Map_Path *names = feature(features, LV2_STATE__mapPath);
    LV2_State_Make_Path *make = feature(features, LV2_STATE__makePath);
    char *made = make ? make->path(make->handle, "made.txt") : NULL;
    char *name;
    FILE *f;

    (void)flags;
    store(handle, c->amount, &c->value, sizeof(c->value), c->atom_float, pod);
    store(handle, c->note, c->text, strlen(c->text) + 1, c->atom_string, pod);
    if (names && c->path[0] && (name = names->abstract_path(names->handle, c->path)))
    {
        store(handle, c->file, name, strlen(name) + 1, c->atom_path, pod);
        free(name);
    }
    if (names && made && (f = fopen(made, "w")))
    {
        fputs(c->text, f);
        fclose(f);
        if ((name = names->abstract_path(names->handle, made)))
            store(handle, c->made, name, strlen(name) + 1, c->atom_path, pod);
        free(name);
    }
    free(made);
    return LV2_STATE_SUCCESS;
}

static LV2_State_Status restore_controls(LV2_Handle instance, LV2_State_Retrieve_Function retrieve, LV2_State_Handle handle, uint32_t flags,
                                         const LV2_Feature *const *features)
{
    controls_t *c = instance;
    LV2_State_Map_Path *names = feature(features, LV2_STATE__mapPath);
    const void *value;
    uint32_t type, given;
    size_t size;
    char *path;
    FILE *f;

    (void)flags;
    if ((value = retrieve(handle, c->amount, &size, &type, &given)) && type == c->atom_float)
        c->value = *(const float *)value;
    if ((value = retrieve(handle, c->note, &size, &type, &given)))
        snprintf(c->text, sizeof(c->text), "%s", (const char *)value);
    if (names && (value = retrieve(handle, c->file, &size, &type, &given)) && (path = names->absolute_path(names->handle, value)))
    {
        snprintf(c->path, sizeof(c->path), "%s", path);
        free(path);
    }
    c->found = 0.0f;
    if (names && (value = retrieve(handle, c->made, &size, &type, &given)) && (path = names->absolute_path(names->handle, value)))
    {
        if ((f = fopen(path, "r")))
        {
            while (fgetc(f) != EOF)
                c->found += 1.0f;
            fclose(f);
        }
        free(path);
    }
    return LV2_STATE_SUCCESS;
}

static const void *extension_controls(const char *uri)
{
    static const LV2_State_Interface state = { save_controls, restore_controls };

    return strcmp(uri, LV2_STATE__interface) ? NULL : &state;
}

static const LV2_Descriptor DESCRIPTORS[] = {
    { FIXTURE_URI "gain", instantiate, connect_port, NULL, run, NULL, cleanup, NULL },
    { FIXTURE_URI "atom-in", instantiate, connect_port, NULL, run, NULL, cleanup, NULL },
    { FIXTURE_URI "fixed-block", instantiate, connect_port, NULL, run, NULL, cleanup, NULL },
    { FIXTURE_URI "stress", instantiate, connect_port, NULL, run_stress, NULL, cleanup, NULL },
    { FIXTURE_URI "stereo", instantiate_stereo, connect_port_stereo, NULL, run_stereo, NULL, cleanup, NULL },
    { CONTROLS_URI, instantiate_controls, connect_port_controls, NULL, run_controls, NULL, cleanup, extension_controls },
    { FIXTURE_BASE "based", instantiate, connect_port, NULL, run, NULL, cleanup, NULL },
};

LV2_SYMBOL_EXPORT const LV2_Descriptor *lv2_descriptor(uint32_t index)
{
    return index < sizeof(DESCRIPTORS) / sizeof(DESCRIPTORS[0]) ? &DESCRIPTORS[index] : NULL;
}
