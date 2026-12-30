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

/** @file monitor.h
 * @brief The JACK client "mod-monitor", which a controller of mod-host connects a pedalboard's output to.
 *
 * mod-host makes this client beside its own (its src/monitor/monitor-client.c): in_1 goes to out_1 and in_2 to out_2,
 * and out_1 and out_2 are connected to system:playback_1 and _2. MOD UI ends every pedalboard at mod-monitor:in_1 and
 * in_2, and Zynthian takes a pedalboard's sound from mod-monitor:out_1 and out_2, so with no such client a pedalboard
 * plays into nothing. The compressor, the volume and the mute of mod-host's are set by the serial line of a MOD device
 * and by nothing else, so they have no place here.
 *
 * It is opened when MOD UI announces itself, and at the first connection that names one of its ports: where no controller
 * uses it, it is not in the graph at all. MOD UI's announcement comes before its first pedalboard, so what is to stand
 * between the pedalboard and the card, as Zynthian's mixer, finds the ports in time to be wired there. A client of that name that another program owns is left to it. libjack is loaded with dlopen, as src/observe.c
 * does. Everything here is for the daemon's main thread, apart from the callbacks. */

#ifndef MONITOR_H
#define MONITOR_H

/**
 * @brief Opens the client when a connect line names one of its ports and it is not in the graph.
 *
 * @param line the whole line.
 *
 * PRE: line is not NULL: "connect <port> <port>".
 * POST: with a port of the client's among the two and a server that takes it, the client is up. A failure is said on
 * stderr once for each reason, and the link then fails as one to a port that is not there.
 */
void monitor_for_link(const char *line);

/**
 * @brief Opens the client for a controller that says "feature_enable processing <0|1>" when it is not in the graph.
 *
 * MOD UI says it as it connects, before it loads anything (mod/host.py, init_host), and no other controller says it.
 *
 * @param feature the word behind feature_enable.
 *
 * PRE: feature is not NULL: the word behind feature_enable.
 * POST: with that feature and a server that takes it, the client is up. A failure is said as monitor_for_link says it.
 */
void monitor_for_feature(const char *feature);

/**
 * @brief Whether the client is up.
 *
 * PRE: none. POST: 0 or 1; 0 once the server it was opened on has gone.
 *
 * @return 1 when it is up, else 0.
 */
int monitor_open(void);

/** @brief Closes the client. PRE: none, a client that is not up is fine. POST: monitor_open() is 0. */
void monitor_finish(void);

#endif
