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

/* A stereo .clap whose place in a series of plugins is heard at the end of it: out = in / 2 + offset. Two of them in the
 * other order give another sum, so the peak behind a rack says in which order the signal went through its members.
 *   org.plugin-hostd.test.order         parameter 0, offset, 0 to 1, and the whole of the state
 *   org.plugin-hostd.test.order-apart   the same plugin under a second id, for a pin of its own */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <clap/clap.h>

#define ID_ORDER    "org.plugin-hostd.test.order"
#define ID_APART    "org.plugin-hostd.test.order-apart"
#define STATE_MAGIC 0x5048444fu

typedef struct ORDER_T {
    clap_plugin_t plugin;
    double offset;
} order_t;

static const char *const g_features[] = { CLAP_PLUGIN_FEATURE_AUDIO_EFFECT, NULL };

static const clap_plugin_descriptor_t g_descriptors[] = {
    { CLAP_VERSION_INIT, ID_ORDER, "order", "plugin-hostd", "", "", "", "0", "order", g_features },
    { CLAP_VERSION_INIT, ID_APART, "order apart", "plugin-hostd", "", "", "", "0", "order", g_features },
};
#define DESCRIPTORS (sizeof(g_descriptors) / sizeof(g_descriptors[0]))

static uint32_t audio_ports_count(const clap_plugin_t *plugin, bool is_input)
{
    (void)plugin; (void)is_input;
    return 1;
}

static bool audio_ports_get(const clap_plugin_t *plugin, uint32_t index, bool is_input, clap_audio_port_info_t *info)
{
    (void)plugin;
    if (index != 0)
        return false;
    memset(info, 0, sizeof(*info));
    snprintf(info->name, sizeof(info->name), "%s", is_input ? "in" : "out");
    info->flags = CLAP_AUDIO_PORT_IS_MAIN;
    info->channel_count = 2;
    info->port_type = CLAP_PORT_STEREO;
    info->in_place_pair = CLAP_INVALID_ID;
    return true;
}

static const clap_plugin_audio_ports_t g_audio_ports = { audio_ports_count, audio_ports_get };

static uint32_t params_count(const clap_plugin_t *plugin)
{
    (void)plugin;
    return 1;
}

static bool params_get_info(const clap_plugin_t *plugin, uint32_t index, clap_param_info_t *info)
{
    (void)plugin;
    if (index != 0)
        return false;
    memset(info, 0, sizeof(*info));
    info->max_value = 1.0;
    snprintf(info->name, sizeof(info->name), "offset");
    return true;
}

static bool params_get_value(const clap_plugin_t *plugin, clap_id id, double *value)
{
    const order_t *order = plugin->plugin_data;

    if (id != 0)
        return false;
    *value = order->offset;
    return true;
}

static bool params_value_to_text(const clap_plugin_t *plugin, clap_id id, double value, char *out, uint32_t size)
{
    (void)plugin;
    if (id != 0)
        return false;
    snprintf(out, size, "%.4f", value);
    return true;
}

static bool params_text_to_value(const clap_plugin_t *plugin, clap_id id, const char *text, double *value)
{
    (void)plugin;
    if (id != 0)
        return false;
    *value = atof(text);
    return true;
}

static void take_events(order_t *order, const clap_input_events_t *in)
{
    uint32_t i, n = in->size(in);

    for (i = 0; i < n; i++)
    {
        const clap_event_header_t *header = in->get(in, i);
        const clap_event_param_value_t *event = (const clap_event_param_value_t *)header;

        if (header->space_id == CLAP_CORE_EVENT_SPACE_ID && header->type == CLAP_EVENT_PARAM_VALUE && event->param_id == 0)
            order->offset = event->value;
    }
}

static void params_flush(const clap_plugin_t *plugin, const clap_input_events_t *in, const clap_output_events_t *out)
{
    (void)out;
    take_events(plugin->plugin_data, in);
}

static const clap_plugin_params_t g_params = {
    params_count, params_get_info, params_get_value, params_value_to_text, params_text_to_value, params_flush
};

static bool state_save(const clap_plugin_t *plugin, const clap_ostream_t *stream)
{
    const order_t *order = plugin->plugin_data;
    uint32_t magic = STATE_MAGIC;

    return stream->write(stream, &magic, sizeof(magic)) == sizeof(magic)
        && stream->write(stream, &order->offset, sizeof(order->offset)) == (int64_t)sizeof(order->offset);
}

static bool state_load(const clap_plugin_t *plugin, const clap_istream_t *stream)
{
    order_t *order = plugin->plugin_data;
    uint32_t magic = 0;
    double offset;

    if (stream->read(stream, &magic, sizeof(magic)) != sizeof(magic) || magic != STATE_MAGIC)
        return false;
    if (stream->read(stream, &offset, sizeof(offset)) != (int64_t)sizeof(offset))
        return false;
    order->offset = offset;
    return true;
}

static const clap_plugin_state_t g_state = { state_save, state_load };

static bool plugin_init(const clap_plugin_t *plugin)
{
    (void)plugin;
    return true;
}

static void plugin_destroy(const clap_plugin_t *plugin)
{
    free(plugin->plugin_data);
}

static bool plugin_activate(const clap_plugin_t *plugin, double sample_rate, uint32_t min_frames, uint32_t max_frames)
{
    (void)plugin; (void)sample_rate; (void)min_frames; (void)max_frames;
    return true;
}

static bool plugin_start_processing(const clap_plugin_t *plugin)
{
    (void)plugin;
    return true;
}

static void plugin_nothing(const clap_plugin_t *plugin)
{
    (void)plugin;
}

static clap_process_status plugin_process(const clap_plugin_t *plugin, const clap_process_t *process)
{
    order_t *order = plugin->plugin_data;
    const clap_audio_buffer_t *in = &process->audio_inputs[0];
    clap_audio_buffer_t *out = &process->audio_outputs[0];
    uint32_t c, n;

    take_events(order, process->in_events);
    for (c = 0; c < out->channel_count; c++)
        for (n = 0; n < process->frames_count; n++)
            out->data32[c][n] = in->data32[c][n] * 0.5f + (float)order->offset;
    return CLAP_PROCESS_CONTINUE;
}

static const void *plugin_get_extension(const clap_plugin_t *plugin, const char *id)
{
    (void)plugin;
    if (!strcmp(id, CLAP_EXT_AUDIO_PORTS))
        return &g_audio_ports;
    if (!strcmp(id, CLAP_EXT_PARAMS))
        return &g_params;
    if (!strcmp(id, CLAP_EXT_STATE))
        return &g_state;
    return NULL;
}

static uint32_t factory_get_plugin_count(const clap_plugin_factory_t *factory)
{
    (void)factory;
    return DESCRIPTORS;
}

static const clap_plugin_descriptor_t *factory_get_plugin_descriptor(const clap_plugin_factory_t *factory, uint32_t index)
{
    (void)factory;
    return index < DESCRIPTORS ? &g_descriptors[index] : NULL;
}

static const clap_plugin_t *factory_create_plugin(const clap_plugin_factory_t *factory, const clap_host_t *host, const char *plugin_id)
{
    order_t *order;
    size_t k;

    (void)factory; (void)host;
    for (k = 0; k < DESCRIPTORS && strcmp(plugin_id, g_descriptors[k].id); k++)
        ;
    if (k == DESCRIPTORS || !(order = calloc(1, sizeof(*order))))
        return NULL;
    order->plugin.desc = &g_descriptors[k];
    order->plugin.plugin_data = order;
    order->plugin.init = plugin_init;
    order->plugin.destroy = plugin_destroy;
    order->plugin.activate = plugin_activate;
    order->plugin.deactivate = plugin_nothing;
    order->plugin.start_processing = plugin_start_processing;
    order->plugin.stop_processing = plugin_nothing;
    order->plugin.reset = plugin_nothing;
    order->plugin.process = plugin_process;
    order->plugin.get_extension = plugin_get_extension;
    order->plugin.on_main_thread = plugin_nothing;
    return &order->plugin;
}

static const clap_plugin_factory_t g_factory = {
    factory_get_plugin_count, factory_get_plugin_descriptor, factory_create_plugin
};

static bool entry_init(const char *path)
{
    (void)path;
    return true;
}

static void entry_deinit(void)
{
}

static const void *entry_get_factory(const char *factory_id)
{
    return !strcmp(factory_id, CLAP_PLUGIN_FACTORY_ID) ? &g_factory : NULL;
}

CLAP_EXPORT const clap_plugin_entry_t clap_entry = {
    CLAP_VERSION_INIT, entry_init, entry_deinit, entry_get_factory
};
