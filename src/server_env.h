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

/** @file server_env.h
 * @brief The plugin folders the JACK server's own service names, for a daemon that was given none.
 *
 * On a box whose JACK server is a service, the plugin folders of the box stand in that service's environment (LV2_PATH in
 * Zynthian's jack2.service). A daemon that is a service of its own does not inherit it, and its plugins are the ones
 * that box plays: it reads them where they are, in the environment of the running server it is the daemon of.
 */

#ifndef SERVER_ENV_H
#define SERVER_ENV_H

/**
 * @brief Gives this process the LV2_PATH and the CLAP_PATH of its JACK server, each one it has none of itself.
 *
 * The server is the jackd or jackdbus of this process's user, in its pid namespace, that has the name claim_server gives.
 * PipeWire's is left alone: a session's daemon has the session's environment. A server that is not there, or whose
 * environment names no folder, changes nothing. A process the service manager started looks for one second for a server
 * that is only just starting.
 *
 * PRE: called once, before the settings are read (conf_defaults) and before a second thread runs: it writes the
 * environment.
 * POST: a variable that was set is as it was; one that was not is the server's, said on stderr, or still not set.
 */
void server_env_take(void);

#endif
