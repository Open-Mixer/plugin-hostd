# SPDX-License-Identifier: GPL-3.0-or-later
# Break the daemon on purpose, one guard at a time, and require the named test to go red; the unbroken daemon must
# pass the same test first, or a red proves nothing. A guard whose sabotage leaves its test green is decoration.
import json, os, re, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import declared
import sabotage_pool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# the organisation the workflows name (Open-Mixer while OpenMixer is restricted): the runner's, never a default
ORG = os.environ.get("GITHUB_REPOSITORY_OWNER") or sys.exit("sabotage.py: GITHUB_REPOSITORY_OWNER is unset; it names the organisation the workflows use")
PROTOCOL_DIR = os.path.abspath(os.environ.get("PROTOCOL_DIR", os.path.join(ROOT, "..", "plugin-hostd-protocol")))
FAKE = os.path.abspath(os.environ.get("FAKE_HOST", os.path.join(ROOT, "tests", "fake-host")))

# (what is broken, file, text, replacement, the test that must go red[, "jack"]); a "jack" test runs in tests/jack_e2e.sh
# over the real workers and is skipped when OMX_CLAP_HOST is not set; "meters" is a jack test that also needs
# omx-clap-host's FAKE_COMPRESSOR_CLAP and JACK_METER_SOURCE and is skipped without them; "info" one that needs its FAKE_CLAP; "presets" a jack test of tests/preset_round_trip_e2e.py that also needs its instruments (SURGE_CLAP, MDA_PIANO_URI) and is skipped without them; "lv2" is a jack test that also needs mod-host and
# an LV2 bundle (MOD_HOST, LV2_DIR, LV2_URI, LV2_BUNDLE, LV2_PARAM) and is skipped without them; "readme" breaks README.md or BUILDING.md and runs
# tests/readme_build.py, with no daemon to build; "probeschema" breaks protocol/probe-output.schema.json and runs
# tests/probe_schema.py; "relay" breaks src/relay.c and runs tests/relay_test.c; "relayseq" breaks src/relay.c and runs one test of tests/relay_seq_test.c; "history" breaks src/history.c, src/fsutil.c or src/words.c and runs tests/history_test.c; "proc" breaks src/proc.c and runs tests/proc_test.c; "conf" breaks src/conf.c, src/main.c, the search lists or a reader of them and runs tests/conf_test.c and tests/search_paths_once.py; "alloc" breaks src/relay.c, src/lv2.c or src/verbs.c and runs make test-alloc; "contract" breaks the probe runner or the generator and runs tests/contract_derived.py; "consumer" breaks the header and compiles tests/consumer.c against it; "probe" breaks src/probe.c and runs tests/probe_test.py; "nopins" breaks the packaging, a workflow or the scan itself and runs the tree's tests/no_pins.py; "ciguards" breaks a workflow and runs tests/ci_guards.py; "fixtures" breaks the Makefile's SABOTAGE_FIXTURES and runs tests/sabotage_fixtures.py;
# "vocabulary" breaks the probe schema, its template or a copy of omx-contract's omx-vocabulary.schema.json and runs
# tests/vocabulary_derived.py; "pool" breaks tests/sabotage_pool.py or the port range of
# tests/harness.py and runs tests/sabotage_pool_test.py; "placement" breaks src/placement.c and runs tests/placement_test.c;
# "timing" breaks how tests/harness.py reads the load, or a timing proof of tests/daemon_test.py, and runs
# tests/timing_load_test.py (ruling 2026-11-11: a timing proof warns on a loaded node and fails on a quiet one); "jalvfront"
# breaks src/plugin-hostd-jalv and runs tests/jalv_front_test.py, with the daemon and the worker of the checkout;
# "description" breaks when or how an added plugin's files are read and runs tests/description_test.py, which writes its
# stores with the installed omx-panel-db
# The declared protocol is plugin-hostd-protocol's. An arm that breaks one of its headers (include/plugin-hostd-protocol/ and a
# name of PROTOCOL_HEADERS below) breaks a copy of the installed headers in the arm's tree, which -Iinclude finds before
# the installed ones (tests/declared.py, overlay); an arm that breaks the domain plugin-hostd-protocol (the words of the protocol) breaks a copy of the
# installed document, protocol-data/contract.d/plugin-hostd-protocol/plugin-hostd-protocol.json, and renders it into that copy, as plugin-hostd-protocol renders it.
PROTOCOL_HEADERS = set(declared.headers())
PROTOCOL_VERBS = "protocol-data/contract.d/plugin-hostd-protocol/plugin-hostd-protocol.json"


def next_reply_code():
    """the code a word appended to the declared reply codes takes: a code is the word's place in the order, so the
    count of the codes the installed domain declares (omx-contract refuses any other, contract.file.invalid)"""
    try:
        with open(declared.domain_json()) as f:
            return len(json.load(f)["components"]["schemas"]["PLUGIN_HOSTD_PROTOCOL_REPLY_CODES"]["oneOf"])
    except (OSError, KeyError, ValueError):
        return -1  # no domain to read: the arm that appends a code fails on its render, by name


NEXT_REPLY_CODE = next_reply_code()


def protocol_overlay(tree, path):
    """the copy of the declared protocol an arm on path breaks, made in tree; True when one was made"""
    if path == PROTOCOL_VERBS:
        declared.overlay(tree)
        os.makedirs(os.path.dirname(os.path.join(tree, PROTOCOL_VERBS)), exist_ok=True)
        shutil.copy(declared.domain_json(), os.path.join(tree, PROTOCOL_VERBS))
        declared.render_overlay(tree, os.path.join(tree, PROTOCOL_VERBS))
        return True
    if path.startswith("include/plugin-hostd-protocol/") and os.path.basename(path) in PROTOCOL_HEADERS:
        declared.overlay(tree)
        return True
    return False


SABOTAGE = [
    # the writer (docs/durable-writes.md): the loop never waits on the disk
    ('the writer thread is not started: every write is done on the loop again', 'src/main.c',
     '    if (writer_start() != 0)\n        return EXIT_FAILURE;\n', '',
     'a_save_on_a_slow_disk_leaves_every_command_answered_at_once'),
    ('the writer is not started, so a promised write holds the whole loop again', 'src/main.c',
     '    if (writer_start() != 0)\n        return EXIT_FAILURE;\n', '',
     'while_a_promised_write_waits_the_daemon_still_supervises_and_reports_at_once'),
    ('a verb that promises its file answers before the write lands', 'src/verbs.c',
     '        writer_verb_begin(promises_writes(tok[0]));\n', '        writer_verb_begin(0);\n',
     'a_verb_that_promises_its_file_answers_once_the_file_is_on_disk'),
    ('a read of the daemon\'s own files does not wait for the write handed over before it', 'src/verbs.c',
     '        if (reads_files(verb) && writer_busy())\n', '        if (0)\n',
     'a_reload_after_a_learned_pin_reads_the_store_that_holds_it'),
    ('quit does not drain the writer: the writes still queued are dropped', 'src/writer.c',
     '    while (g_outstanding > 0)\n        pthread_cond_wait(&g_idle, &g_lock);\n', '',
     'quit_with_three_writes_waiting_leaves_all_three_on_disk'),
    # a worker killed at rpc_timeout_ms is said first, with where its threads and the daemon's were
    ('a worker killed at rpc_timeout_ms goes unsaid', 'src/proc.c',
     '            say_unanswered(pid, fd, msg, proc_now_ms() - start);\n',
     '            if (0)\n                say_unanswered(pid, fd, msg, proc_now_ms() - start);\n',
     'pool_in_flight_command_names_the_culprit_and_the_pool_stays_a_pool'),
    ('a worker killed at rpc_timeout_ms is said without its threads', 'src/proc.c',
     '    say_threads(worker, sizeof(worker), task);\n', '    worker[0] = \'\\0\';\n',
     'pool_in_flight_command_names_the_culprit_and_the_pool_stays_a_pool'),
    # a plugin the rack's chain cannot hold runs own, never lost (omx-clap#299)
    ('a plugin the chain refuses is lost again', 'src/supervisor.c',
     '    if (resp_code(reply) < 0 && g_chain_refusal)\n        reply = chain_refused_own(uri, id, client, reply, &d);\n', '',
     'a_plugin_the_racks_chain_cannot_hold_runs_own_and_the_reply_says_why'),
    # an add waits add_timeout_ms, never every other command's rpc_timeout_ms (#392)
    ('an add waits rpc_timeout_ms again, as every other command does', 'src/supervisor.c',
     '        rc = proc_rpc_within(w->pid, w->fd, line, add_limit_ms(), &reply);\n',
     '        rc = proc_rpc_within(w->pid, w->fd, line, g_conf.rpc_timeout_ms, &reply);\n',
     'an_add_waits_add_timeout_ms_for_a_slow_instantiation_where_other_commands_wait_rpc_timeout_ms'),
    ('the replay of an add waits rpc_timeout_ms again', 'src/supervisor.c',
     '    if (replay_line_code_within(w, i->add_line, add_limit_ms(), &code) != RPC_OK)\n',
     '    if (replay_line_code_within(w, i->add_line, g_conf.rpc_timeout_ms, &code) != RPC_OK)\n',
     'an_add_waits_add_timeout_ms_for_a_slow_instantiation_where_other_commands_wait_rpc_timeout_ms'),
    # core placement (docs/placement.md)
    ('a new worker is not pinned to the audio cores', 'src/supervisor.c',
     '        snprintf(env.cpus, sizeof(env.cpus), "%s", policy_cpus());\n', '        ;\n',
     'three_workers_on_a_four_core_mask_each_run_on_all_three_audio_cores_and_the_daemon_on_the_reserved_one'),
    ('a new worker is pinned to one audio core of its own, round the cores', 'src/supervisor.c',
     '        snprintf(env.cpus, sizeof(env.cpus), "%s", policy_cpus());\n',
     '        snprintf(env.cpus, sizeof(env.cpus), "%d", w->k % 3 + 1);\n',
     'three_workers_on_a_four_core_mask_each_run_on_all_three_audio_cores_and_the_daemon_on_the_reserved_one'),
    ('the daemon is not kept on the reserved core', 'src/supervisor.c', '        pin_self(&reserved);\n', '',
     'three_workers_on_a_four_core_mask_each_run_on_all_three_audio_cores_and_the_daemon_on_the_reserved_one'),
    # lending the reserved core while the audio threads outnumber the audio cores (plugin-hostd#447)
    ('the reserved core is never lent', 'src/placement.c',
     '    return audio > 0 && reserved > 0 && threads > audio;\n',
     '    return audio > 0 && reserved > 0 && threads > audio + CPU_SETSIZE;\n',
     'the_reserved_core_is_lent_only_while_the_audio_threads_outnumber_the_audio_cores', "placement"),
    ('the running workers are not moved when the reserved core is lent', 'src/supervisor.c',
     '                proc_repin(g_workers[n]->pid, from, to);\n', '                ;\n',
     'a_fourth_audio_thread_on_three_audio_cores_borrows_the_reserved_core_and_gives_it_back'),
    ('the tick never counts again, so the reserved core is never given back', 'src/supervisor.c',
     '    (void)policy_cpus();\n', '',
     'a_fourth_audio_thread_on_three_audio_cores_borrows_the_reserved_core_and_gives_it_back'),
    ('a pool counts one audio thread for all its instances', 'src/supervisor.c',
     '    return w->ninst > 0 ? w->ninst : 1;\n', '    return 1;\n',
     'a_pool_counts_one_audio_thread_per_instance'),
    # the planner gates (plugin-hostd#22): one arm per gate, each red at its own check
    ('gate 1: a rack chain started by a CLAP member stays on the clap row, an LV2 member after it is refused (-501)',
     'src/supervisor.c', '        w = worker_new(chain_start_row(fmt), place);\n', '        w = worker_new(fmt, place);\n',
     'planner_gate_cvp16'),
    ('the adapter row\'s chain starts in the whole search path, the LV2 member joins a world its pin does not hold in',
     'src/supervisor.c', '    world = n || uri || w->ninst ? f->narrow_world(&g_conf, dir, uris, n) : NULL;\n',
     '    world = n ? f->narrow_world(&g_conf, dir, uris, n) : NULL;\n',
     'auto_places_a_rack_of_clap_and_lv2_members_of_one_program_in_one_worker_as_chain_does'),
    ('gate 3: auto runs each member of a rack in a worker of its own', 'src/supervisor.c',
     '        else if (safety || perf || rack < 0)\n            snprintf(d->placed, sizeof(d->placed), "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN);\n',
     '        else if (1)\n            snprintf(d->placed, sizeof(d->placed), "%s", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN);\n',
     'planner_gate_cvc16'),
    ('gate 3: every member auto places opens a segment of the rack, and a rack\'s segments never share a worker',
     'src/supervisor.c',
     '        if (rack_tail_full(rack, fmt))\n            seg = rack_segment_new(rack);\n',
     '        if (1)\n            seg = rack_segment_new(rack);\n',
     'planner_gate_tp10'),
    ('gates 1 and 3: auto reads no isolation verdict and places an isolated member chain (its apply refuses it, -501)', 'src/supervisor.c',
     '        case PLANNER_REASON_REFUSED:\n        case PLANNER_REASON_VERDICT_ISOLATED:\n            safety = 1;\n',
     '        case PLANNER_REASON_REFUSED:\n            safety = 1;\n',
     'planner_gate_grp16'),
    ('gate 4: an auto add of a rack takes 2.5 s', 'src/supervisor.c',
     '    sup_pins_poll();\n    decide(fwd, fmt, request, by, rack, &d);\n',
     '    sup_pins_poll();\n    usleep(2500000);\n    decide(fwd, fmt, request, by, rack, &d);\n',
     'planner_gate_grp16'),
    # pinned LV2 plugins in a shared worker whose world grows by each member (plugin-hostd#421)
    ('a placement is decided before the store gives the plugin its pin', 'src/supervisor.c',
     '        pins_resolve(format_at(fmt), fwd, search_of(fmt));\n', '',
     'pinned_lv2_plugins_share_a_chain_and_a_pool_whose_world_grows_by_each_member'),
    ('a pinned plugin of a row whose world grows still runs alone', 'src/supervisor.c',
     '        if (format->pinned_own_only && !format->world_grows)\n', '        if (format->pinned_own_only)\n',
     'pinned_lv2_plugins_share_a_chain_and_a_pool_whose_world_grows_by_each_member'),
    ('a running shared worker\'s world does not grow by the member that joins', 'src/supervisor.c',
     '    world = world_union(w, uri);\n    free(world);\n    return world ? SUCCESS',
     '    world = (char *)1;\n    (void)world_union;\n    return world ? SUCCESS',
     'pinned_lv2_plugins_share_a_chain_and_a_pool_whose_world_grows_by_each_member'),
    ('a shared worker that grows starts in the whole search path', 'src/supervisor.c',
     '    if (world_shared_narrowed(w))\n        return world_union(w, uri);\n', '',
     'pinned_lv2_plugins_share_a_chain_and_a_pool_whose_world_grows_by_each_member'),
    ('mod-host\'s row shares a worker whose world it loaded once', 'src/supervisor.c',
     '    if (!safety && s.require_pins && format_at(fmt)->pinned_own_only && !format_at(fmt)->world_grows)\n',
     '    if (!safety && s.require_pins && format_at(fmt)->pinned_own_only && format_at(fmt)->world_grows)\n',
     'a_pinned_lv2_plugin_whose_worker_loads_its_world_once_still_runs_alone'),
    ('worker_env cpus are overridden by the policy', 'src/supervisor.c',
     '    if (g_audio_cpus[0] && !env.cpus[0])\n', '    if (g_audio_cpus[0])\n',
     'a_format_given_cpus_by_worker_env_is_not_moved_by_the_policy'),
    ('audio_cores may name a cpu outside the mask', 'src/placement.c',
     '        if (!CPU_EQUAL(&inside, audio))\n            return -1;\n', '',
     'audio_cores_names_the_audio_cores_inside_the_mask_and_the_rest_is_reserved', "placement"),
    ('no cpu is kept for the daemon', 'src/placement.c', '            CPU_CLR(least, audio);\n', '            (void)least;\n',
     'the_default_audio_cores_are_the_mask_less_its_lowest_cpu_which_is_reserved', "placement"),
    ('the reserved cpu is the lowest one again, whatever its capacity', 'src/placement.c',
     '(least < 0 || (capacity && capacity[c] < capacity[least]))', '(least < 0 || (capacity && 0))',
     'on_a_hybrid_cpu_the_reserved_core_is_the_one_of_least_capacity', "placement"),
    ('the maximum frequency is not read where cpu_capacity is missing', 'src/placement.c',
     '{ "cpu_capacity", "cpufreq/cpuinfo_max_freq" }', '{ "cpu_capacity" }',
     'with_no_cpu_capacity_the_maximum_frequency_decides_and_a_partial_capacity_is_not_read', "placement"),
    ('a capacity some cpus lack is read as known', 'src/placement.c',
     '            if (CPU_ISSET(c, allowed) && capacity[c] <= 0)\n                all = 0;\n', '',
     'with_no_cpu_capacity_the_maximum_frequency_decides_and_a_partial_capacity_is_not_read', "placement"),
    ('the first count a worker writes is counted as xruns', 'src/supervisor.c',
     'if (w->xr_known && count > w->xr_base)\n        rose = count - w->xr_base;',
     'if (count > (w->xr_known ? w->xr_base : 0))\n        rose = count - (w->xr_known ? w->xr_base : 0);',
     'a_window_in_which_the_count_of_xruns_rose_is_counted_once_for_the_plugin_alone'),
    ('a worker that wrote no count is read as having counted zero', 'src/supervisor.c',
     'if (w->fb_fd < 0 || !relay_xruns(w->fb_fd, &count))\n        return 0;',
     'if (w->fb_fd < 0)\n        return 0;\n    if (!relay_xruns(w->fb_fd, &count))\n        count = 0;',
     'a_window_in_which_the_count_of_xruns_rose_is_counted_once_for_the_plugin_alone'),
    ('the baseline is not moved to the count a window ended at', 'src/supervisor.c',
     '    w->xr_base = count;\n',
     '',
     'a_window_in_which_the_count_of_xruns_rose_is_counted_once_for_the_plugin_alone'),
    ('a restarted worker keeps the baseline of the one before', 'src/supervisor.c',
     '    if (w->xr_pid != w->pid)\n    {',
     '    if (0)\n    {',
     'a_worker_that_restarts_begins_its_xruns_count_again_and_its_first_count_is_a_baseline_again'),
    ("every member but the first loses the window's xruns", 'src/supervisor.c',
     '(double)pss_kb / 1024.0, xruns, utc_now());',
     '(double)pss_kb / 1024.0, n == 0 ? xruns : 0, utc_now());',
     'the_xruns_of_a_worker_of_two_are_a_window_of_each_member_in_a_group_and_none_alone'),
    ('the xruns of a group are counted as the solo ones', 'src/supervisor.c',
     '    long xruns = hist_xruns(w);\n',
     '    long xruns = hist_xruns(w);\n    grouped = 0;\n',
     'the_xruns_of_a_worker_of_two_are_a_window_of_each_member_in_a_group_and_none_alone'),
    ('a window that opens does not take the count as its baseline', 'src/supervisor.c',
     '    hist_xruns(w);              /* what rose before this window is not its */\n',
     '',
     'xruns_in_a_window_dropped_because_the_members_changed_are_nobodys'),
    ('a line with something after the number is a count', 'src/relay.c',
     "    if (errno != 0 || *end != '\\0')",
     '    if (errno != 0)',
     'a_window_in_which_the_count_of_xruns_rose_is_counted_once_for_the_plugin_alone'),
    ('a line whose number is signed is a count', 'src/relay.c',
     " || *digits < '0' || *digits > '9')",
     ')',
     'a_window_in_which_the_count_of_xruns_rose_is_counted_once_for_the_plugin_alone'),
    ('a number that does not fit is a count', 'src/relay.c',
     '    if (errno != 0 || *end',
     '    if (*end',
     'a_window_in_which_the_count_of_xruns_rose_is_counted_once_for_the_plugin_alone'),
    ("a runner that refuses unshare passes build-and-test with a warning", ".github/workflows/ci.yml",
     '            echo "::error::test-jack did not run: this runner refuses a private user and pid namespace with its own /proc"\n            exit 1\n',
     '            echo "::warning::test-jack SKIPPED"\n', "every if unshare in the workflows fails", "ciguards"),
    ("make sabotage no longer builds the slow-fsync shim its daemon tests read", "Makefile",
     "SABOTAGE_FIXTURES = $(PROG) $(PROG_TEST) $(FAKE) $(OPEN_COUNT) $(SLOW_FSYNC) ",
     "SABOTAGE_FIXTURES = $(PROG) $(PROG_TEST) $(FAKE) $(OPEN_COUNT) ", "make sabotage builds every fixture", "fixtures"),
    ("the guards' matrix drops its last shard", ".github/workflows/ci.yml", "'[0, 1, 2, 3, 4]'", "'[0, 1, 2, 3]'",
     "the sabotage shards, on a pull request too, are cells 0 .. n", "ciguards"),
    ("the ready marker is looked for in the first page of the worker's log only", "src/proc.c",
     "while (!found && (n = read(fd, buffer + held, sizeof(buffer) - 1 - held)) > 0)",
     "while (!found && held == 0 && (n = read(fd, buffer + held, sizeof(buffer) - 1 - held)) > 0)",
     "a_worker_that_warns_more_than_a_page_before_ready_still_starts"),
    ("the workers listen on every address", "src/proc.c",
     'execlp(bin, bin, "-n", "-p", port_arg, "-f", fb_arg, (char *)NULL);',
     'execlp(bin, bin, "-n", "-p", port_arg, "-f", fb_arg, "-b", "0.0.0.0", (char *)NULL);',
     "lv2_worker_is_not_reached_off_the_loopback", "lv2"),
    ("the tick asks every worker whether it died", "src/supervisor.c",
     "    exited = proc_any_exited();\n", "    exited = 1;\n",
     "an_idle_tick_asks_no_worker_whether_it_died_while_no_child_has_exited"),
    ("a child that exited is not seen by the one waitid", "src/proc.c",
     "    return info.si_pid != 0;\n", "    return 0;\n",
     "an_idle_tick_asks_no_worker_whether_it_died_while_no_child_has_exited"),
    ("the verb tail is not replayed", "src/supervisor.c",
     "if (replay_line(w, i->tail[m].line) != RPC_OK)", "if (0 && replay_line(w, i->tail[m].line) != RPC_OK)",
     "own_crash_respawns_only_that_instance_and_replays_it"),
    ("the checkpoint is not loaded", "src/supervisor.c", "    if (any_ckpt)\n", "    if (0 && any_ckpt)\n",
     "replay_is_text_identical_and_state_checkpoint_is_byte_identical"),
    ("connections are not replayed", "src/supervisor.c", "for (m = 0; m < i->nconns; m++)\n    {\n        if (replay_line_code(w, i->conns[m]",
     "for (m = 0; m < 0; m++)\n    {\n        if (replay_line_code(w, i->conns[m]", "connections_are_replayed_and_disconnect_forgets"),
    ("a pool that died in a callback is not split", "src/supervisor.c", "else if (w->ninst > 1)", "else if (0)",
     "pool_callback_crash_splits_the_pool_and_the_culprit_comes_back_own"),
    ("the tick walks the whole chain table once a chain is made", "src/supervisor.c",
     "    if (c && id >= g_chain_top)\n        g_chain_top = id + 1;\n    while (g_chain_top > 0 && !g_chain[g_chain_top - 1])\n        g_chain_top--;\n",
     "    if (c)\n        g_chain_top = MAX_INSTANCE;\n",
     "a_formed_chain_costs_the_idle_tick_next_to_nothing"),
    ("the chain at the top of the table is past the tick's walk", "src/supervisor.c",
     "        g_chain_top = id + 1;\n", "        g_chain_top = id;\n",
     "a_chain_at_the_top_of_the_table_is_still_watched_by_the_tick"),
    ("the top of the chain table falls past the chains in use", "src/supervisor.c",
     "    while (g_chain_top > 0 && !g_chain[g_chain_top - 1])\n", "    while (g_chain_top > 0)\n",
     "a_chain_at_the_top_of_the_table_is_still_watched_by_the_tick"),
    ("the plan at the top of the table is past the tick's walk", "src/supervisor.c",
     "        g_plan_top = id + 1;\n", "        g_plan_top = id;\n",
     "a_member_that_is_quarantined_leaves_its_plan_alone_and_the_segments_that_did_not_change_keep_their_workers"),
    ("the verb the worker died on is put in the ledger and replayed", "src/supervisor.c",
     "    event(PHD_EVENT_VERB_DROPPED_FMT, i->id, line);\n", "    ledger_verb(i, line);\n",
     "the_verb_the_worker_died_on_is_dropped_and_not_replayed"),
    ("the suspect window is zero", "src/supervisor.c", "now - i->sus_ms <= g_conf.suspect_window_ms", "0",
     "a_crash_just_after_the_reply_drops_the_verb_it_answered_and_does_not_crash_again"),
    ("the suspect window never ends", "src/supervisor.c", "now - i->sus_ms <= g_conf.suspect_window_ms", "1",
     "a_crash_well_after_the_reply_replays_the_verb_as_before"),
    ("a kill from outside is judged like a crash", "src/supervisor.c", "!(WIFSIGNALED(status) && (WTERMSIG(status) == SIGKILL || WTERMSIG(status) == SIGTERM))",
     "1", "a_kill_from_outside_inside_the_window_drops_nothing"),
    ("a dropped suspect forgets the value it replaced", "src/supervisor.c", "        if (s->sus_prev)\n", "        if (0)\n",
     "a_dropped_suspect_gives_back_the_value_it_replaced"),
    ("the sender of the suspect is not blamed", "src/supervisor.c", "        in_flight = drop_suspect(w, now);", "        drop_suspect(w, now);",
     "pool_crash_just_after_the_reply_names_the_sender_and_the_pool_stays_a_pool"),
    ("the command in flight is not blamed", "src/supervisor.c", "if (w->inst[n]->id == in_flight)", "if (0)",
     "pool_in_flight_command_names_the_culprit_and_the_pool_stays_a_pool"),
    ("the storm bound never trips for a placement", "src/supervisor.c", "    if (n >= g_conf.storm_deaths)\n    {\n        w->state",
     "    if (0 && n >= g_conf.storm_deaths)\n    {\n        w->state", "crashing_own_instance_is_given_up_alone"),
    ("a failed add is never counted against its instance", "src/supervisor.c",
     "if (recent(m->deaths, &m->ndeaths, now) >= g_conf.storm_deaths)", "if (0)",
     "storm_bound_is_per_placement_and_reset_rearms_it"),
    ("every instance gets a worker of its own", "src/supervisor.c", "if (!strcmp(place, PHD_PLACE_OWN))", "if (1)",
     "placement_own_default_and_pool"),
    ("a quarantined instance goes where the hint says", "src/supervisor.c", "    if (m->quarantined)\n        snprintf(place, sizeof(place), PHD_PLACE_OWN);",
     "", "quarantined_instance_is_placed_own_until_cleared"),
    ("workers outlive a killed daemon", "src/proc.c", "prctl(PR_SET_PDEATHSIG, SIGTERM);", "",
     "sigkill_of_the_daemon_takes_the_workers_with_it"),
    ("a command that takes a uri first is routed by instance", "src/supervisor.c",
     "        reply = broadcast_lv2(line);", "        reply = sup_call(atoi(word[1]), line);",
     "a_command_whose_first_argument_is_a_uri_reaches_every_worker"),
    ("a reply is not passed through", "src/supervisor.c",
     "        return sup_resp(ERR_MEMORY_ALLOCATION);\n    }\n    return reply;\n}\n\nstatic char **words(",
     "        return sup_resp(ERR_MEMORY_ALLOCATION);\n    }\n    free(reply);\n    return sup_resp(0);\n}\n\nstatic char **words(",
     "plain_verbs_pass_through_unchanged"),
    ("a nice the daemon could not apply is not logged", "src/proc.c", "    if (errno == 0 && have != env->nice)\n",
     "    if (0)\n", "a_nice_the_daemon_cannot_apply_is_logged"),
    ("worker_env is not applied to a running worker", "src/supervisor.c", "proc_apply_env(g_workers[n]->pid, &g_env[f]);", ";",
     "worker_env_reaches_new_and_running_workers"),
    ("a refused connect is never asked again", "src/supervisor.c", "        else if (w->state == W_UP && w->npend)\n            pend_retry(w, now);",
     "", "a_connect_the_new_worker_cannot_make_yet_is_asked_again"),
    ("connections are not replayed, so a killed strip never gets its audio back", "src/supervisor.c",
     "for (m = 0; m < i->nconns; m++)\n    {\n        if (replay_line_code(w, i->conns[m]", "for (m = 0; m < 0; m++)\n    {\n        if (replay_line_code(w, i->conns[m]",
     "audio_of_the_other_strip_never_changes_when_one_worker_is_killed", "jack"),
    ("an own lv2 worker keeps the whole bundle set", "src/supervisor.c", "    return f->narrow_world(&g_conf, dir, &uri, 1);",
     "    return NULL;", "lv2_own_worker_sees_one_bundle_and_replays_after_a_kill", "lv2"),
    ("an LV2 strip's parameter writes are not replayed to the respawned mod-host", "src/supervisor.c",
     "    for (m = 0; m < i->ntail; m++)\n        if (replay_line(w, i->tail[m].line) != RPC_OK)",
     "    for (m = 0; m < 0; m++)\n        if (replay_line(w, i->tail[m].line) != RPC_OK)",
     "lv2_own_worker_sees_one_bundle_and_replays_after_a_kill", "lv2"),
    ("the checkpoint is not loaded after a real respawn", "src/supervisor.c", "    if (any_ckpt)\n", "    if (0 && any_ckpt)\n",
     "clap_own_crash_replays_bit_identically_and_the_neighbour_never_notices", "jack"),
    ("add checks no pin", "src/supervisor.c", "rc = pins_check(format, fwd, search_of(fmt), &layout);\n        /* a plugin", "rc = SUCCESS;\n        /* a plugin",
     "an_unpinned_plugin_is_refused_under_strict_and_no_worker_starts"),
    ("a pin in a scheme this version does not know is a pin", "src/pins.c",
     "if (!p || (strcmp(p->layout, PHD_PIN_LAYOUT_UNKNOWN) && strcmp(p->scheme, PHD_PIN_LAYOUT_SCHEME)))", "if (!p)",
     "an_unpinned_plugin_is_refused_under_strict_and_no_worker_starts"),
    ("a file whose digest differs passes", "src/pins.c", "    else if (strcmp(hex, want))\n",
     "    else if (0)\n", "a_swapped_clap_binary_is_refused_before_any_worker_sees_add"),
    ("a pin need not hold the .clap it admits", "src/pins.c", "        if (held(p, files.name[n]) < 0)\n            rc = pin_refuse(uri, files.name[n], \"is named by the plugin", "        if (0)\n            rc = pin_refuse(uri, files.name[n], \"is named by the plugin",
     "a_swapped_clap_binary_is_refused_before_any_worker_sees_add"),
    ("the layout pin is not handed to the CLAP worker", "src/supervisor.c", "    if (layout && format->layout_check)\n", "    if (0)\n",
     "a_changed_layout_is_refused_by_the_worker_and_reaches_the_client"),
    ("a worker's refusal of the layout pin is not a refusal", "src/supervisor.c",
     "        if (rc == RPC_OK && resp_code(reply) >= 0)\n        {\n            free(reply);", "        if (rc == RPC_OK)\n        {\n            free(reply);",
     "a_changed_layout_is_refused_by_the_worker_and_reaches_the_client"),
    ("a worker that does not answer pin_expect is a failed instantiation", "src/supervisor.c",
     "            event(PHD_EVENT_VERB_DROPPED_FMT, id, pin_expect_line(id, layout));\n            code = OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP;\n",
     "            event(PHD_EVENT_VERB_DROPPED_FMT, id, pin_expect_line(id, layout));\n", "a_changed_layout_is_refused_by_the_worker_and_reaches_the_client"),
    ("the pin_expect a worker went with is not named", "src/supervisor.c",
     "            event(PHD_EVENT_VERB_DROPPED_FMT, id, pin_expect_line(id, layout));\n", "",
     "a_changed_layout_is_refused_by_the_worker_and_reaches_the_client"),
    ("the manifest may name a file the pin does not hold", "src/pins.c", "        if (held(p, files.name[n]) < 0)\n            rc = pin_refuse(uri, files.name[n], \"is named by the plugin", "        if (0)\n            rc = pin_refuse(uri, files.name[n], \"is named by the plugin",
     "an_lv2_bundle_is_pinned_by_its_manifest_binary_and_seealso"),
    ("a whole-file digest of before holds for any ELF file", "src/pins.c",
     "phd_pin_fd_digest_file(fd, whole) == 0 && !strcmp(whole, want)", "phd_pin_fd_digest_file(fd, whole) == 0",
     "a_debug_only_rebuild_keeps_the_pin_and_a_pin_of_the_whole_file_holds_for_that_file_alone"),
    ("the manifest's bytes are not compared with the pin", "src/pins.c", "    else if (strcmp(hex, want))\n",
     "    else if (0)\n", "an_lv2_bundle_is_pinned_by_its_manifest_binary_and_seealso"),
    ("a pinned LV2 plugin may ask for a pool", "src/supervisor.c",
     "        if (format->pinned_own_only && !format->world_grows)\n        {\n            if (chain_id >= 0 || (placement && !strncmp(placement, PHD_PLACE_POOL_PREFIX, strlen(PHD_PLACE_POOL_PREFIX))))\n"
     "                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);\n", "        if (format->pinned_own_only && !format->world_grows)\n        {\n", "a_pinned_lv2_plugin_gets_a_worker_of_its_own"),
    ("a pinned LV2 plugin follows a policy into a pool", "src/supervisor.c",
     "            snprintf(place, sizeof(place), PHD_PLACE_OWN);\n        }\n        /* first-use", "        }\n        /* first-use",
     "a_pinned_lv2_plugin_gets_a_worker_of_its_own"),
    ("a pin's path may hold a separator of pin_set's words", "src/pins.c",
     "if (!*path || *path == '/' || strpbrk(path, PHD_PIN_PATH_EXCLUDED) ||", "if (!*path || *path == '/' ||",
     "what_cannot_be_pinned_is_refused_and_never_pinned_in_part"),
    ("a command is cut at its spaces again", "src/verbs.c", "    ntok = words_read(copy, tok, MAX_TOKENS);\n",
     "    {\n        char *sv = NULL, *t;\n\n        ntok = 0;\n        for (t = strtok_r(copy, \" \\t\", &sv); t && ntok < MAX_TOKENS; t = strtok_r(NULL, \" \\t\", &sv))\n            tok[ntok++] = t;\n    }\n",
     "a_plugin_in_a_folder_with_a_space_is_one_quoted_word_in_add_pin_set_and_a_pins_d_line"),
    ("the store writes a uri with a space unquoted", "src/pins.c", "    words_write(p->uri, uri, sizeof(uri));\n",
     "    snprintf(uri, sizeof(uri), \"%s\", p->uri);\n", "a_plugin_in_a_folder_with_a_space_is_one_quoted_word_in_add_pin_set_and_a_pins_d_line"),
    ("a quoted word is written with no escape", "src/words.c", "        return phd_word_quoted(buf, size, word);\n",
     "    {\n        need = strlen(word) + 2;\n        if (need < size)\n        {\n            buf[0] = buf[need - 1] = '\"';\n            memcpy(buf + 1, word, need - 2);\n            buf[need] = '\\0';\n        }\n        return need;\n    }\n", "every_short_word_with_a_blank_a_quote_or_a_backslash_is_written_and_read_back", "history"),
    ("a tab after an escaped backslash and its closing quote is no blank", "src/words.c", " || (quote && p[1] == '\\\\')", "",
     "every_short_word_with_a_blank_a_quote_or_a_backslash_is_written_and_read_back", "history"),
    ("a path with a quote goes to the worker as the controller spelt it", "src/formats.c", 'strpbrk(plain, "\\n\\r")', 'strpbrk(plain, "\\"\\\\\\n\\r")',
     "a_plugin_in_a_folder_with_a_backslash_and_a_quote_is_the_same_plugin_after_the_store_is_read_back"),
    ("a pin line is cut at its spaces again", "src/pins.c", "    ntok = words_read(line, tok, 8);\n",
     "    {\n        char *sv = NULL, *t;\n\n        ntok = 0;\n        for (t = strtok_r(line, \" \\t\\r\\n\", &sv); t && ntok < 8; t = strtok_r(NULL, \" \\t\\r\\n\", &sv))\n            tok[ntok++] = t;\n    }\n",
     "a_plugin_in_a_folder_with_a_space_is_one_quoted_word_in_add_pin_set_and_a_pins_d_line"),
    ("hello reaches the workers", "src/verbs.c", "    if (!strcmp(verb, OMX_VERB_HELLO))\n", "    if (0)\n", "hello_opens_a_session_the_daemon_grants_and_no_worker_hears"),
    ("a tagged line reaches the workers", "src/verbs.c", "    if (verb[0] == '@')\n", "    if (0)\n", "hello_opens_a_session_the_daemon_grants_and_no_worker_hears"),
    ("a refusal goes out without its error word", "src/session.c", "        text = with_word(text);\n", "        (void)with_word;\n", "hello_opens_a_session_the_daemon_grants_and_no_worker_hears"),
    ("an answer goes out without its tag", "src/session.c", "    if (!tag)\n        return text;\n", "    return text;\n", "hello_opens_a_session_the_daemon_grants_and_no_worker_hears"),
    ("a hello that grants seq does not start the numbers again", "src/session.c",
     "    __atomic_store_n(&g_seq, 0, __ATOMIC_SEQ_CST);\n    pos = snprintf", "    pos = snprintf",
     "seq_numbers_every_feedback_line_of_the_session_from_one"),
    ("a feedback line goes out without its number", "src/session.c", "    n = __atomic_add_fetch(&g_seq, 1, __ATOMIC_SEQ_CST);\n",
     "    n = 0;\n", "seq_numbers_every_feedback_line_of_the_session_from_one"),
    ("a new controller inherits the last one's session", "src/main.c", "        session_reset();\n", "",
     "a_new_controller_starts_with_nothing_granted"),
    ("the bulk verbs reach every worker", "src/verbs.c",
     "        return ntok > 2 ? sup_call(atoi(tok[1]), line) : sup_resp(ERR_INVALID_OPERATION);\n",
     "        return ntok > 2 ? sup_broadcast(line) : sup_resp(ERR_INVALID_OPERATION);\n",
     "the_bulk_verbs_reach_only_the_worker_that_holds_the_instance_and_a_set_is_replayed"),
    ("param_set_many is not replayed", "src/supervisor.c",
     "    if (ntok && !strcmp(tok[0], OMX_VERB_PARAM_SET_MANY))\n", "    if (0)\n",
     "the_bulk_verbs_reach_only_the_worker_that_holds_the_instance_and_a_set_is_replayed"),
    ("a pin_set line may be longer than line_max", "src/verbs.c", "|| strlen(line) > PHD_LINE_MAX ||", "|| 0 ||",
     "what_cannot_be_pinned_is_refused_and_never_pinned_in_part"),
    ("a manifest's base is taken for none", "src/lv2.c",
     "        rc = pin_refuse(uri, MANIFEST, \"sets a base the daemon does not resolve\");\n", "        ;\n",
     "what_cannot_be_pinned_is_refused_and_never_pinned_in_part"),
    ("a percent-encoded name is hashed as written", "src/pins.c",
     "    if (phd_pin_path_decode(path, name, sizeof(name)) != 0)\n        return -1;\n",
     "    snprintf(name, sizeof(name), \"%s\", path);\n",
     "an_lv2_binary_named_by_a_percent_encoded_iri_is_pinned_and_checked_by_the_file_it_decodes_to"),
    ("a bare clap: uri is cut at its space again", "src/verbs.c",
     "        uri = phd_add_uri(tok, (unsigned)ntok, joined, sizeof(joined), &at);\n",
     "        uri = tok[1], at = 2;\n        (void)joined;\n",
     "a_clap_file_whose_name_holds_a_space_is_added_bare_quoted_or_encoded_and_pinned_as_one_word"),
    ("a clap file name is pinned as the uri writes it", "src/formats.c",
     "        if (names_add(files, word) != 0)\n", "        if (names_add(files, slash + 1) != 0)\n",
     "a_clap_file_whose_name_holds_a_space_is_added_bare_quoted_or_encoded_and_pinned_as_one_word"),
    ("a pin path's stray escape is taken", "src/pins.c",
     "        phd_pin_path_decode(path, decoded, sizeof(decoded)) != 0)\n", "        !decoded)\n",
     "a_clap_file_whose_name_holds_a_space_is_added_bare_quoted_or_encoded_and_pinned_as_one_word"),
    ("a worker with no display is left to Qt's default platform", "src/main.c", "    phd_headless_qt();\n", "",
     "a_worker_with_no_display_gives_qt_the_offscreen_platform_and_keeps_the_users"),
    ("a pin is keyed by the uri as written again", "src/pins.c",
     "    return phd_clap_address_plain(worker_uri, key, size) == 0 ? key : worker_uri;\n",
     "    (void)key, (void)size;\n    return worker_uri;\n", "a_pin_and_an_add_that_spell_a_clap_path_differently_are_one_pin"),
    ("a clap file's encoded name goes to the worker", "src/formats.c",
     "        .worker_word = clap_worker_word,\n", "",
     "a_clap_file_whose_name_holds_a_space_is_added_pinned_stored_and_described_by_its_percent_encoded_path"),
    ("a plugin with no pin is not given one", "src/supervisor.c", "        if (rc == OMX_REPLY_HOST_PIN_ABSENT_RESP && first_use && !pins_known(fwd))",
     "        if (0)", "first_use_pins_an_unpinned_plugin_and_runs_it_isolated"),
    ("a plugin pinned on first use may share a worker", "src/supervisor.c",
     "        else if (first_use && !pins_in_process(fwd))\n",
     "        else if (0)\n", "first_use_pins_an_unpinned_plugin_and_runs_it_isolated"),
    ("a chain's worker is kept from the thread pool again (#355)", "src/supervisor.c",
     "    if (!chain_place(w))\n        return !w->pool && uri && pins_pool_cores(uri);\n",
     "    if (1)\n        return !w->pool && uri && pins_pool_cores(uri);\n",
     "a_chain_worker_gets_the_thread_pool_when_a_member_grants_it_and_none_says_off"),
    ("a member whose pin says pool=off no longer keeps a chain's worker off", "src/supervisor.c",
     "    if (pins_pool_off(uri))\n        return -1;\n", "",
     "a_chain_worker_gets_the_thread_pool_when_a_member_grants_it_and_none_says_off"),
    ("a granting member joins a running chain and the worker keeps its option", "src/supervisor.c",
     "    if (c && worker_runs(w, c) && w->state == W_UP && chain_wants_pool(c) != w->thread_pool)\n        chain_form(c);\n",
     "    if (c && worker_runs(w, c) && w->state == W_UP && chain_wants_pool(c) != w->thread_pool)\n        ;\n",
     "a_chain_worker_gets_the_thread_pool_when_a_member_grants_it_and_none_says_off"),
    ("a plugin whose pin grants the pool is refused in a chain again", "src/supervisor.c",
     "        else if (first_use && !pins_in_process(fwd))\n",
     "        else if ((first_use && !pins_in_process(fwd)) || (format->thread_pool && pins_pool_cores(fwd)))\n",
     "a_chain_worker_gets_the_thread_pool_when_a_member_grants_it_and_none_says_off"),
    ("a chain or a plan segment refuses a plugin whose pin grants the pool again", "src/supervisor.c",
     "    /* a plugin whose pin grants the CLAP thread pool may share a chain: the chain's worker then has the pool (#355) */\n    return",
     "    if (g_conf.require_pins && format_at(i->fmt)->thread_pool && pins_pool_cores(i->uri))\n        return 1;\n    return",
     "a_chain_worker_gets_the_thread_pool_when_a_member_grants_it_and_none_says_off"),
    ("the planner keeps a plugin whose pin grants the pool alone again", "src/supervisor.c",
     "    if (!strcmp(verdict, PHD_PIN_VERDICT_IN_PROCESS))\n        return PLANNER_PIN_IN_PROCESS;\n",
     "    if (!strcmp(verdict, PHD_PIN_VERDICT_IN_PROCESS))\n        return pins_pool_cores(uri) ? PLANNER_PIN_ISOLATED : PLANNER_PIN_IN_PROCESS;\n",
     "a_chain_worker_gets_the_thread_pool_when_a_member_grants_it_and_none_says_off"),
    ("an add's safety conflict is placed anyway (#354)", "src/supervisor.c",
     "    if (d.why[0])\n        return refusal(request, &d);\n", "",
     "a_safety_conflict_is_refused_by_name_and_moves_nothing"),
    ("a place's safety conflict is moved anyway (#354)", "src/supervisor.c",
     "    if (d.why[0])\n        return refusal(mode, &d);\n", "",
     "place_moves_a_running_plugin_and_says_the_restart"),
    ("a performance conflict overrides the person's choice (#354)", "src/supervisor.c",
     "    /* a safety conflict: a shared worker the qualification forbids is refused by name, never placed elsewhere */\n",
     "    if (perf)\n        snprintf(d->placed, sizeof(d->placed), \"%s\", OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_OWN);\n",
     "a_performance_conflict_keeps_the_persons_choice_and_notes_the_cost"),
    ("the rack keeps the decision, not the request (#354)", "src/supervisor.c",
     "    if (rack >= 0 && rack_join(rack, id, mode ? mode : by == RACK_BY_RACK ? request : OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO) != 0)\n",
     "    if (rack >= 0 && rack_join(rack, id, d.placed) != 0)\n",
     "an_explicit_placement_persists_in_the_rack_and_auto_is_decided_again_at_load"),
    ("an explicit placement is kept as auto (#354)", "src/supervisor.c",
     "    if (rack >= 0 && rack_join(rack, id, mode ? mode : by == RACK_BY_RACK ? request : OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO) != 0)\n",
     "    if (rack >= 0 && rack_join(rack, id, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO) != 0)\n",
     "an_explicit_placement_persists_in_the_rack_and_auto_is_decided_again_at_load"),
    ("auto shares a plugin its verdict isolates (#354)", "src/supervisor.c",
     "        case PLANNER_REASON_REFUSED:\n        case PLANNER_REASON_VERDICT_ISOLATED:\n            safety = 1;\n",
     "        case PLANNER_REASON_REFUSED:\n        case PLANNER_REASON_VERDICT_ISOLATED:\n",
     "an_auto_add_answers_its_placement_and_reason_from_the_qualification_store"),
    ("an alias says nothing of its deprecation (#354)", "src/verbs.c",
     "    fprintf(stderr, \"plugin-hostd: \" PHD_DEPRECATED_WORD", "    if (0) fprintf(stderr, \"plugin-hostd: \" PHD_DEPRECATED_WORD",
     "the_old_placement_words_and_verbs_are_aliases_that_log_their_deprecation"),
    ("a changed plugin is refused and not announced", "src/supervisor.c",
     "    if (code == OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP)\n        event(PHD_EVENT_PIN_CHANGED_FMT, uri, PHD_PIN_CHANGED_FILES);\n",
     "    if (code == OMX_REPLY_PLUGIN_HOSTD_PIN_BINARY_MISMATCH_RESP)\n        ;\n", "a_plugin_changed_after_first_use_is_refused_with_an_event_until_accepted"),
    ("a worker may gain privileges", "src/confine.c", "    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0)\n        return -1;\n", "",
     "a_worker_gets_no_new_privileges_no_daemon_descriptor_and_no_debugging_syscalls"),
    ("a worker keeps the daemon's descriptors", "src/confine.c", "    close_inherited(keep, nkeep);\n    confine_syscalls();\n",
     "    confine_syscalls();\n", "a_worker_gets_no_new_privileges_no_daemon_descriptor_and_no_debugging_syscalls"),
    ("a worker gets no seccomp filter", "src/confine.c", "    close_inherited(keep, nkeep);\n    confine_syscalls();\n",
     "    close_inherited(keep, nkeep);\n", "a_worker_gets_no_new_privileges_no_daemon_descriptor_and_no_debugging_syscalls"),
    ("what the worker loaded is not checked against what was hashed", "src/supervisor.c",
     "        int loaded = pins_loaded(fwd, w->pid, have ? binary : NULL);",
     "        int loaded = have ? SUCCESS : SUCCESS;", "a_binary_swapped_between_the_hash_and_the_load_is_refused"),
    ("the worker's mapping of the binary is not read", "src/pins.c", "        if (!mapped(worker, code))",
     "        if (0)", "a_binary_swapped_between_the_hash_and_the_load_is_refused"),
    ("a pinned path is not compared with the file that was hashed", "src/pins.c",
     "    for (n = 0; n < g_nseen; n++)\n    {\n        const seen_t *s = &g_seen[n];\n",
     "    for (n = 0; 0 && n < g_nseen; n++)\n    {\n        const seen_t *s = &g_seen[n];\n",
     "a_binary_swapped_between_the_hash_and_the_load_is_refused"),
    ("first use learns a pin outside the declared search path", "src/pins.c",
     "        if (!declared || full_path(root, files.name[n], full, sizeof(full)) != 0 || !inside_declared(full, declared))",
     "        if (!declared || full_path(root, files.name[n], full, sizeof(full)) != 0)",
     "first_use_learns_no_pin_outside_the_declared_search_path"),
    ("first use follows the listed file's own links (the old rule: a binary linked out of its bundle is refused)", "src/pins.c",
     "    if (lexical_path(file, listed, sizeof(listed)) != 0)\n        c = NULL;",
     "    if (!realpath(file, listed))\n        c = NULL;",
     "first_use_learns_a_binary_linked_out_of_a_bundle_in_the_search_path_by_the_file_it_resolves_to"),
    ("first use trusts a link put outside the search path that points into it", "src/pins.c",
     "    if (lexical_path(file, listed, sizeof(listed)) != 0)\n        c = NULL;",
     "    if (!realpath(file, listed) && lexical_path(file, listed, sizeof(listed)) != 0)\n        c = NULL;",
     "first_use_learns_no_pin_outside_the_declared_search_path"),
    ("first use takes .. by following it on disk", "src/pins.c",
     "        else if (n == 2 && c[0] == '.' && c[1] == '.')",
     "        else if (0)",
     "first_use_learns_no_pin_outside_the_declared_search_path"),
    ("a link learned by its listed path does not name the file it resolves to", "src/pins.c",
     "        else\n            say_resolved(uri, full);", "        else\n            ;",
     "first_use_learns_a_binary_linked_out_of_a_bundle_in_the_search_path_by_the_file_it_resolves_to"),
    ("pin_accept takes nothing new", "src/pins.c", "    rc = record(format, uri, search, NULL, 0);\n    if (chosen && rc != SUCCESS)",
     "    rc = SUCCESS;\n    if (chosen && rc != SUCCESS)", "a_plugin_changed_after_first_use_is_refused_with_an_event_until_accepted"),
    ("the store is not written", "src/pins.c", "        return ERR_MEMORY_ALLOCATION;\n    }\n    store_save();\n",
     "        return ERR_MEMORY_ALLOCATION;\n    }\n", "first_use_pins_an_unpinned_plugin_and_runs_it_isolated"),
    ("a corrupt line of the store is dropped by the next save", "src/pins.c",
     "        fprintf(file, \"%s\\n\", g_held[n]);\n", "        ;\n",
     "a_corrupt_store_line_is_kept_announced_and_its_plugin_is_not_learned_again"),
    ("a plugin whose store line is corrupt is learned again", "src/pins.c",
     "(g_store_unreadable || uri_held(uri))", "(0)",
     "a_corrupt_store_line_is_kept_announced_and_its_plugin_is_not_learned_again"),
    ("a store that could not be read is learned into", "src/pins.c",
     "(g_store_unreadable || uri_held(uri))", "(uri_held(uri))",
     "a_store_that_cannot_be_written_is_announced_and_a_store_that_cannot_be_read_blocks_learning"),
    ("a format row with no pin_collect is registered", "src/formats.c",
     "    if (!f->pin_collect)\n        return reject(f,", "    if (0)\n        return reject(f,", "format_test", "format"),
    ("a format row with no worker is registered", "src/formats.c",
     "    if (!f->worker)\n        return reject(f,", "    if (0)\n        return reject(f,", "format_test", "format"),
    ("a format row nobody answers the instance verbs for is registered", "src/formats.c",
     "    if (!f->native_instance_verbs && !f->param_info)\n", "    if (0)\n", "format_test", "format"),
    ("the pin rule of a registered format is the first two formats'", "src/supervisor.c",
     "        rc = pins_check(format, fwd, search_of(fmt), &layout);\n        /* a plugin", "        rc = SUCCESS;\n        /* a plugin", "format_test", "format"),
    ("an overlong store line is kept cut at the read buffer", "src/pins.c", "                held_add(line);", "                held_add(strndup(line, LINE_MAX_PIN - 1));",
     "an_overlong_store_line_is_one_held_line_and_its_tail_is_not_a_pin"),
    ("a learned line may be longer than pin_set takes", "src/pins.c", "line_size(&pin) + LINE_RESERVE > PHD_LINE_MAX", "0",
     "a_pin_line_too_long_for_pin_set_is_refused_when_learned"),
    ("a replayed add is not checked again", "src/supervisor.c", "    i->unreplayed = 0;\n    if (!g_conf.require_pins)",
     "    i->unreplayed = 0;\n    if (1)", "a_binary_swapped_while_its_worker_was_down_is_not_replayed"),
    ("the verbs of an instance its pin refused on replay are replayed", "src/supervisor.c",
     "        if (!w->inst[n]->unreplayed && replay_tail(w, w->inst[n]) < 0)",
     "        if (replay_tail(w, w->inst[n]) < 0)", "a_binary_swapped_while_its_worker_was_down_is_not_replayed"),
    ("a worker's refusal of a chain is taken for no failure", "src/supervisor.c",
     "        if (code < 0)\n            w->chains[k]->refused = code;\n", "",
     "a_chain_its_worker_refuses_is_answered_and_each_member_runs_alone"),
    ("a chain its worker refused on a later line goes on", "src/supervisor.c",
     "        if (g_chain[n] && g_chain[n]->refused)\n            chain_refused(g_chain[n]);\n", "        ;\n",
     "a_chain_its_worker_refuses_later_ends_and_the_event_says_so"),
    ("a plan whose segment its worker refused answers as if formed", "src/supervisor.c",
     "    *code = refused ? refused : plan_worker_refused(p);\n", "    *code = refused;\n",
     "a_plan_whose_segment_the_worker_refuses_is_answered_and_every_member_runs_alone"),
    ("a refused replay is not announced", "src/supervisor.c", "    event(PHD_EVENT_REPLAY_REFUSED_FMT, i->id, code);\n", "",
     "a_binary_swapped_while_its_worker_was_down_is_not_replayed"),
    ("a worker's refusal of a replayed add is taken for the instance", "src/supervisor.c",
     "    if (code < 0)\n    {\n        replay_refused(w, i, add, code);\n        return 0;\n    }\n", "",
     "a_layout_pinned_again_while_its_worker_was_down_is_refused_by_the_replayed_add"),
    ("a worker's feedback is not read", "src/supervisor.c", "    if (relay_add(w->fb_fd) != 0)\n", "    if (0)\n",
     "worker_feedback_reaches_the_controller_verbatim_and_in_order"),
    ("the relay writes nothing to the controller", "src/relay.c",
     "            send_line(start, nul - start + 1);\n", "",
     "worker_feedback_reaches_the_controller_verbatim_and_in_order"),
    ("the window verbs are not relayed to the worker", "src/supervisor.c", "    else if (window && !phd_has_display())\n",
     "    else if (window)\n", "the_window_verbs_go_to_the_worker_that_holds_the_instance_and_its_resp_comes_back"),
    ("a daemon with no display relays the window verbs", "src/supervisor.c", "    else if (window && !phd_has_display())\n",
     "    else if (0)\n", "a_daemon_with_no_display_refuses_the_window_verbs_and_sends_the_worker_nothing"),
    ("show_external_ui is not in the ledger", "src/supervisor.c",
     "    { PHD_VERB_SHOW_EXTERNAL_UI, KIND_HOST, 1, PHD_VERB_SHOW_EXTERNAL_UI },\n", "",
     "a_shown_window_is_shown_again_after_a_respawn_and_a_hidden_one_is_not"),
    ("hide_external_ui does not take the show back", "src/supervisor.c",
     "g_recorded[v].key_verb ? g_recorded[v].key_verb : tok[0]", "tok[0]",
     "a_shown_window_is_shown_again_after_a_respawn_and_a_hidden_one_is_not"),
    ("a window verb overwrites the replayed track_info", "src/supervisor.c",
     "ledger == PHD_LEDGER_REPLACE && !strcmp(word[0], OMX_VERB_TRACK_INFO) && ", "ledger == PHD_LEDGER_REPLACE && ",
     "a_shown_window_is_shown_again_after_a_respawn_and_a_hidden_one_is_not"),
    ("monitor_output is not in the ledger", "src/supervisor.c", "    { MONITOR_OUTPUT, KIND_HOST, 2, NULL },\n", "",
     "a_respawned_worker_reports_the_same_outputs_once_each"),
    ("a repeated monitor_output is replayed twice", "src/supervisor.c", "    { MONITOR_OUTPUT, KIND_HOST, 2, NULL },",
     "    { MONITOR_OUTPUT, KIND_HOST, 0, NULL },", "a_respawned_worker_reports_the_same_outputs_once_each"),
    ("a worker is read only while a controller listens", "src/relay.c",
     "            i = (first + j) % g_nsrc;\n            if (!g_src[i].eof)\n",
     "            i = (first + j) % g_nsrc;\n            if (!g_src[i].eof && g_client >= 0)\n",
     "a_worker_is_read_when_no_controller_reads_the_feedback"),
    ("an LV2 instance's track_info and queries go to mod-host", "src/supervisor.c", "    else if (format_at(i->fmt)->native_instance_verbs)\n",
     "    else if (1)\n", "an_lv2_instance_is_answered_by_the_daemon_and_its_worker_never_sees_the_verbs"),
    ("an LV2 worker gets track_info on a replay", "src/supervisor.c",
     "if (i->track_info && format_at(i->fmt)->native_instance_verbs && replay_line(", "if (i->track_info && replay_line(",
     "an_lv2_instance_is_answered_by_the_daemon_and_its_worker_never_sees_the_verbs"),
    ("an LV2 param_info answers -511 for a symbol mod-host does not know", "src/lv2.c",
     "code == ERR_HOST_INVALID_PARAM_SYMBOL ? ERR_HOST_INVALID_PARAM_SYMBOL : OMX_REPLY_HOST_NO_PARAM_CONTRACT_RESP",
     "OMX_REPLY_HOST_NO_PARAM_CONTRACT_RESP", "an_lv2_instance_is_answered_by_the_daemon_and_its_worker_never_sees_the_verbs"),
    ("lv2_worker omx-clap-host does not route to the adapter row", "src/lv2.c",
     "    if (!strcmp(worker, PHD_LV2_WORKER_CLAP_HOST))\n        return PHD_FORMAT_LV2_CLAP;\n", "",
     "lv2_worker_omx_clap_host_runs_the_plugin_in_the_clap_program_on_the_adapter_row"),
    ("the adapter worker is given the uri without its lv2: prefix", "src/formats.c", "        .worker_prefix = LV2_PREFIX,\n", "",
     "lv2_worker_omx_clap_host_runs_the_plugin_in_the_clap_program_on_the_adapter_row"),
    ("a plugin's own lv2 worker is ignored", "src/lv2.c", "    return pick ? pick : conf->lv2_worker;", "    return conf->lv2_worker;",
     "a_plugin_can_be_given_its_own_lv2_worker_and_taken_back"),
    ("lv2_worker_set takes any word", "src/lv2.c", "(!conf_lv2_worker_valid(worker) || strlen(worker) >= CONF_SIZE_WORD)", "strlen(worker) >= CONF_SIZE_WORD",
     "a_plugin_can_be_given_its_own_lv2_worker_and_taken_back"),
    ("the adapter row's worker does not answer the instance verbs", "src/formats.c",
     "        .native_instance_verbs = 1,\n        .adapter = 1,", "        .native_instance_verbs = 0,\n        .param_info = lv2_param_info,\n        .adapter = 1,",
     "the_adapter_row_answers_the_instance_verbs_from_its_worker_and_replays_track_info"),
    ("the adapter row checks the layout", "src/formats.c",
     "        .layout_check = 0,\n        .pinned_own_only = 1,\n        .world_grows = 1,", "        .layout_check = 1,\n        .pinned_own_only = 1,\n        .world_grows = 1,",
     "the_adapter_row_keeps_the_pin_rules_of_the_lv2_row_and_checks_no_layout"),
    ("the adapter row pools pinned plugins", "src/formats.c",
     "        .layout_check = 0,\n        .pinned_own_only = 1,\n        .world_grows = 1,", "        .layout_check = 0,\n        .pinned_own_only = 0,\n        .world_grows = 1,",
     "the_adapter_row_keeps_the_pin_rules_of_the_lv2_row_and_checks_no_layout"),
    ("the adapter row's worker sees every bundle", "src/formats.c",
     "        .narrow_world = lv2_narrow_world,\n        .pin_collect = lv2_pin_collect,\n        .binary = lv2_binary,\n        .layout_check = 0,",
     "        .pin_collect = lv2_pin_collect,\n        .binary = lv2_binary,\n        .layout_check = 0,",
     "the_adapter_row_keeps_the_pin_rules_of_the_lv2_row_and_checks_no_layout"),
    ("the adapter's refusal answers the worker's own error", "src/supervisor.c",
     "PHD_LV2_WORKER_CLAP_HOST);\n    return sup_resp(OMX_REPLY_PLUGIN_HOSTD_LV2_ADAPTER_REFUSED_RESP);",
     "PHD_LV2_WORKER_CLAP_HOST);\n    return sup_resp(ERR_HOST_INSTANTIATION);",
     "a_plugin_the_adapter_refuses_answers_a_named_code_and_the_event_names_the_reason"),
    ("the adapter's reason is not read from its reply", "src/supervisor.c",
     "        if (refused)\n            lv2_refusal_reason(reply, why, sizeof(why));\n", "",
     "a_plugin_the_adapter_refuses_answers_a_named_code_and_the_event_names_the_reason"),
    ("the adapter's reason is the error code, not the word after it", "src/lv2.c", "for (word = 0; word < 2; word++)",
     "for (word = 0; word < 1; word++)", "the_code_of_a_refusal_is_the_one_on_the_reply_of_its_own_add"),
    ("the adapter's reason stops at the hosting code, what the refusal names after it is dropped", "src/lv2.c",
     "    len = strcspn(at, \"\\r\\n\");", "    len = strcspn(at, \" \\t\\r\\n\");",
     "the_code_of_a_refusal_is_the_one_on_the_reply_of_its_own_add"),
    ("an event longer than the stack buffer is cut", "src/supervisor.c",
     "    relay_event(whole ? whole : line);", "    relay_event(line);",
     "a_refusal_naming_more_than_a_kilobyte_is_said_whole"),
    ("a refusal that names no code is given the last code of the worker's log", "src/lv2.c",
     "    if (len > 0 && len < size)\n        snprintf(buf, size, \"%.*s\", (int)len, at);",
     "    if (len > 0 && len < size)\n        snprintf(buf, size, \"%.*s\", (int)len, at);\n"
     "    else\n        snprintf(buf, size, \"hosting.topology.wider-than-strip\");",
     "the_code_of_a_refusal_is_the_one_on_the_reply_of_its_own_add"),
    ("a plugin the adapter does not find is counted as a refusal", "src/supervisor.c",
     "int refused = format->adapter && resp_code(reply) == ERR_HOST_INSTANTIATION;",
     "int refused = format->adapter && (resp_code(reply) == ERR_HOST_INSTANTIATION || resp_code(reply) == ERR_HOST_INVALID_URI);",
     "a_plugin_the_adapter_does_not_find_is_not_found_and_no_refusal"),
    # no fallback to another host: what the adapter refuses or does not find is answered, never handed to mod-host
    ("a refused plugin is handed to mod-host", "src/supervisor.c",
     "            return adapter_refused(fwd, why);\n",
     "            free(adapter_refused(fwd, why));\n            return add(fwd, id, placement, client, format_by_name(PHD_FORMAT_LV2), pack);\n",
     "a_plugin_the_adapter_refuses_is_refused_on_every_add_and_never_handed_to_another_host"),
    ("a plugin the adapter does not find is looked for by mod-host", "src/supervisor.c",
     "            return adapter_refused(fwd, why);\n        }\n        return reply;",
     "            return adapter_refused(fwd, why);\n        }\n        if (format->adapter && resp_code(reply) == ERR_HOST_INVALID_URI)\n"
     "        {\n            free(reply);\n            return add(fwd, id, placement, client, format_by_name(PHD_FORMAT_LV2), pack);\n        }\n        return reply;",
     "a_plugin_the_adapter_refuses_is_refused_on_every_add_and_never_handed_to_another_host"),
    ("without the adapter's program installed mod-host runs the plugin", "src/supervisor.c",
     "    fmt = row >= 0 ? row : format_route(&g_conf, fmt, fwd);\n",
     "    fmt = row >= 0 ? row : format_route(&g_conf, fmt, fwd);\n    if (format_at(fmt)->adapter && !proc_have_binary(bin_of(fmt)))\n"
     "        fmt = format_by_name(PHD_FORMAT_LV2);\n",
     "lv2_worker_default_without_the_adapter_worker_installed"),
    ("lv2_worker auto is a worker again", "src/conf.h",
     "{ PHD_LV2_WORKER_MOD_HOST, PHD_LV2_WORKER_CLAP_HOST }", "{ PHD_LV2_WORKER_MOD_HOST, PHD_LV2_WORKER_CLAP_HOST, \"auto\" }",
     "lv2_worker_auto_is_not_a_worker"),
    # the user's choice of a plugin its package refused
    ("the user's choice is ignored", "src/pins.c", "        if (!strcmp(g_accepted[n], uri))\n            return 1;",
     "        if (0)\n            return 1;",
     "a_user_can_load_a_plugin_its_package_refused_in_a_worker_of_its_own"),
    ("the user's choice counts under strict", "src/pins.c", "    if (!g_accepting)\n        return 0;\n", "",
     "a_user_can_load_a_plugin_its_package_refused_in_a_worker_of_its_own"),
    ("the user's choice is not kept past a restart", "src/pins.c", "        accepted_read();\n", "",
     "a_user_can_load_a_plugin_its_package_refused_in_a_worker_of_its_own"),
    # the pins from the qualification store (docs/pins-from-the-store.md)
    ("the store's pins are never looked at", "src/pins.c",
     "    q = find_in(g_qual, g_nqual, uri);\n", "    q = NULL;\n",
     "under_strict_a_plugin_whose_files_a_store_record_holds_is_admitted_with_no_pin_file"),
    ("a store record of other bytes is the plugin's pin", "src/qualcost.c",
     "        f->same = 0;\n", "        f->same = 1;\n",
     "under_strict_a_plugin_whose_files_a_store_record_holds_is_admitted_with_no_pin_file"),
    ("the store's verdict is not the pin's", "src/pins.c",
     "*got.verdict ? got.verdict : NULL", "NULL",
     "under_first_use_the_store_places_a_plugin_by_its_verdict"),
    ("the store's record is asked for in the format's order of the files", "src/pins.c",
     "files.n, sorted, (const char (*)[65])sorted_hex, &got)", "files.n, files.name, (const char (*)[65])hex, &got)",
     "an_lv2_plugin_whose_files_sort_before_its_manifest_takes_its_pin_from_the_store"),
    ("a store written while the daemon runs is not noticed", "src/pins.c",
     "    if (g_qdb ? pqdb_changed(g_qdb) : (g_qdb = qualcost_open()) != NULL)\n", "    if (0)\n",
     "a_store_record_written_while_the_daemon_runs_makes_the_bypassed_insert_live_R_112"),
    ("the idle tick polls the pins and the store again", "src/supervisor.c",
     "    proc_term_poll();\n    moved_dirty();\n", "    sup_pins_poll();\n    proc_term_poll();\n    moved_dirty();\n",
     "an_idle_daemon_never_opens_the_store_again_and_a_reload_opens_it_once"),
    ("a reload leaves the store's handle closed", "src/pins.c",
     "    g_qdb = qualcost_open();\n    g_signature = signature();\n    g_pins = g_pkg = NULL;\n",
     "    g_signature = signature();\n    g_pins = g_pkg = NULL;\n",
     "an_idle_daemon_never_opens_the_store_again_and_a_reload_opens_it_once"),
    ("auto with no rack runs own again, never its binary's shared worker (#400)", "src/supervisor.c",
     "        shared = !safety && !perf && rack < 0 &&", "        shared = 0 && !safety && !perf && rack < 0 &&",
     "auto_with_no_rack_runs_the_instances_of_one_binary_in_one_worker"),
    ("the binary's pool is keyed by the path as named, not the file it resolves to (#400)", "src/supervisor.c",
     "realpath(path, real) ? real : path)", "(realpath(path, real), path))",
     "auto_with_no_rack_keys_the_shared_worker_by_the_file_and_pool_max_opens_its_sibling"),
    ("a plugin that needs isolation joins its binary's shared worker (#400)", "src/supervisor.c",
     "        shared = !safety && !perf && rack < 0 &&", "        shared = !perf && rack < 0 &&",
     "auto_with_no_rack_runs_the_instances_of_one_binary_in_one_worker"),
    ("a bypassed insert is promoted without the store's record of its files", "src/supervisor.c",
     "        pins_resolve(format_at(i->fmt), i->uri, search_of(i->fmt));\n", "",
     "a_store_record_written_while_the_daemon_runs_makes_the_bypassed_insert_live_R_112"),
    ("pin_file is a setting again", "include/plugin-hostd-protocol/surface.h",
     "    X(pins_dir, path, PHD_DEFAULT_PINS_DIR,", "    X(pin_file, path, \"\", \"\", \"x\") \\\n    X(pins_dir, path, PHD_DEFAULT_PINS_DIR,",
     "a_settings_line_naming_pin_file_is_refused_by_name"),
    ("the daemon's history class is not the store's", "src/qualcost.c",
     "*g_history_class ? g_history_class : NULL", "\"no/such/class\"",
     "the_store_pin_takes_the_history_adjusted_verdict_of_this_class"),
    ("a check that ended with no figures is not read", "src/qualcost.c",
     "        if (got == 1)\n        {\n            fprintf(stderr, \"plugin-hostd: %s: the qualification store holds a check",
     "        if (0)\n        {\n            fprintf(stderr, \"plugin-hostd: %s: the qualification store holds a check",
     "a_quick_check_that_ended_with_no_figures_refuses_its_files_until_pin_accept"),
    ("a store refusal wins over the user's choice", "src/pins.c",
     "PHD_PIN_VERDICT_REFUSED) && !accepted(bare(uri)))", "PHD_PIN_VERDICT_REFUSED))",
     "pin_accept_loads_a_plugin_the_store_refused_alone"),
    ("a refused record of the store wins over the user's choice across a reload", "src/pins.c",
     "PHD_PIN_VERDICT_REFUSED) && !accepted(bare(uri)))", "PHD_PIN_VERDICT_REFUSED))",
     "a_user_can_load_a_plugin_the_store_refused_and_the_choice_outlives_a_reload"),
    ("pin_clear keeps the user's choice", "src/pins.c", "    if (accepted_drop(", "    if (0 && accepted_drop(",
     "a_user_can_load_a_plugin_its_package_refused_in_a_worker_of_its_own"),
    ("the user's choice is recorded with the package's verdict", "src/pins.c",
     "    rc = record(format, uri, search, NULL, 0);\n    if (chosen && rc != SUCCESS)",
     "    rc = record(format, uri, search, NULL, 0);\n    if (rc == SUCCESS && chosen)\n        snprintf(find(bare(uri))->verdict, sizeof(find(bare(uri))->verdict), \"%s\", PHD_PIN_VERDICT_IN_PROCESS);\n    if (chosen && rc != SUCCESS)",
     "a_user_can_load_a_plugin_its_package_refused_in_a_worker_of_its_own"),
    ("a worker program that is not installed is not said at the start", "src/supervisor.c",
     "        if (!proc_have_binary(bin_of(f)))\n            fprintf(stderr,", "        if (0)\n            fprintf(stderr,",
     "without_mod_host_installed_the_daemon_runs_and_says_mod_host_is_not_installed"),
    ("lv2_worker takes any word", "src/conf.c", "    if (!conf_lv2_worker_valid(conf->lv2_worker))", "    if (0)",
     "lv2_worker_must_be_one_of_the_declared_values"),
    ("a routed row that claims uris by a prefix is registered", "src/formats.c",
     "    if (f->routed && (f->prefix || f->fallback))\n        return reject(f,", "    if (0)\n        return reject(f,", "format_test", "format"),
    ("a row with an empty worker prefix is registered", "src/formats.c",
     "    if (f->worker_prefix && !*f->worker_prefix)\n        return reject(f,", "    if (0)\n        return reject(f,", "format_test", "format"),
    ("a row's route is ignored", "src/formats.c", "    return name ? format_by_name(name) : format;", "    return format;", "format_test", "format"),
    ("a routed row's worker is not given its prefix", "src/supervisor.c",
     "format->worker_prefix ? format->worker_prefix : \"\",", "\"\",",
     "lv2_worker_omx_clap_host_runs_the_plugin_in_the_clap_program_on_the_adapter_row"),
    ("track_info's kind is not checked", "include/plugin-hostd-protocol/surface.h",
     "phd_track_kind(count == 5 ? word[4] : NULL) >= 0;", "1;",
     "a_clap_instance_is_routed_to_its_worker_and_its_reply_passed_through"),
    ("track_info is not replayed", "src/supervisor.c",
     "if (i->track_info && format_at(i->fmt)->native_instance_verbs && replay_line(", "if (0 && replay_line(",
     "track_info_is_replayed_once_after_the_add_and_before_the_state"),
    ("a property_set is not replayed", "src/supervisor.c",
     "    for (m = 0; m < i->nprops; m++)\n        if (replay_line(", "    for (m = 0; m < 0; m++)\n        if (replay_line(",
     "property_set_keeps_the_latest_of_each_symbol_and_replays_them_after_the_state"),
    ("the ledger keeps every property_set, not the latest of each symbol", "src/supervisor.c",
     "entries_add(&i->props, &i->nprops, &i->capprops, line, key, KIND_HOST, &replaced)",
     "entries_add(&i->props, &i->nprops, &i->capprops, line, NULL, KIND_HOST, &replaced)",
     "property_set_keeps_the_latest_of_each_symbol_and_replays_them_after_the_state"),
    ("a whole worker line too long to relay is sent", "src/relay.c",
     "if (s->skip || (size_t)(nul - start) > LINE_LIMIT)", "if (s->skip)",
     "a_worker_line_too_long_to_relay_is_dropped_whole"),
    ("the end of a worker line too long to relay is sent as a line", "src/relay.c",
     "            s->skip = 1;\n", "",
     "a_worker_line_too_long_to_relay_is_dropped_whole"),
    ("a worker's remote_pages_changed is not relayed", "src/relay.c",
     "            send_line(start, nul - start + 1);\n", "",
     "remote_pages_changed_from_a_worker_reaches_the_controller"),
    ("a CLAP worker is not told track_info again after a kill", "src/supervisor.c",
     "if (i->track_info && format_at(i->fmt)->native_instance_verbs && replay_line(", "if (0 && replay_line(",
     "clap_track_info_and_remote_pages_reach_the_plugin_through_the_daemon", "info"),
    ("meters behind the daemon never reach the controller", "src/supervisor.c", "    if (relay_add(w->fb_fd) != 0)\n", "    if (0)\n",
     "clap_meters_reach_the_controller_through_the_daemon_and_survive_a_kill", "meters"),
    ("an add the worker died on is not named by an event", "src/supervisor.c",
     "        if (code != OMX_REPLY_PLUGIN_HOSTD_VERB_DROPPED_RESP)\n            event(PHD_EVENT_VERB_DROPPED_FMT, id, line);\n", "",
     "an_add_that_kills_its_worker_answers_its_code_and_is_named_by_an_event"),
    ("a feedback socket the relay has no memory to follow is left open", "src/relay.c",
     "            fprintf(stderr, \"relay: no memory to follow the feedback of fd %d\\n\", fd);\n            close(fd);\n",
     "            fprintf(stderr, \"relay: no memory to follow the feedback of fd %d\\n\", fd);\n", "relay_test", "relay"),
    ("a worker the relay has no memory to read is left to fill its socket", "src/relay.c",
     "                shutdown(s->fd, SHUT_RDWR);\n", "", "relay_test", "relay"),
    ("the relay thread polls a set it had no memory for", "src/relay.c", "        if (cap == 0)\n", "        if (0)\n",
     "relay_test", "relay"),
    # a controller's two connections, and none (docs/guide.md, "One controller")
    ("while no controller is connected nobody supervises", "src/main.c",
     "        idle_cb();\n        poll(&port, 1, g_conf.idle_ms);\n", "        poll(&port, 1, g_conf.idle_ms);\n",
     "a_worker_that_dies_with_no_controller_connected_comes_back"),
    ("while a client has no feedback connection nobody supervises", "src/relay.c",
     "        else if (n == 0)\n            tick();\n", "",
     "a_worker_that_dies_while_a_client_has_no_feedback_connection_comes_back"),
    ("a feedback connection that was closed again is given to the next controller", "src/relay.c",
     "            if (p[i].revents)\n", "            if (0)\n",
     "a_connection_opened_and_closed_on_the_feedback_port_is_not_the_next_controllers"),
    ("a client that left without a feedback connection is still waited for", "src/relay.c",
     "        if (n > 0 && p[0].revents)\n", "        if (0)\n",
     "a_client_that_leaves_without_a_feedback_connection_keeps_no_later_controller_waiting"),
    ("a line to the controller waits until it reads", "src/relay.c",
     "part, MSG_DONTWAIT | MSG_NOSIGNAL)", "part, MSG_NOSIGNAL)",
     "a_controller_that_does_not_read_its_feedback_is_answered_and_every_worker_is_still_read"),
    ("a line to the controller waits until it reads, in the relay alone", "src/relay.c",
     "part, MSG_DONTWAIT | MSG_NOSIGNAL)", "part, MSG_NOSIGNAL)",
     "a_controller_that_reads_nothing_holds_nobody", "relayseq"),
    ("meters fill the room that is kept for the daemon's own events", "src/relay.c",
     "    send_parts(line, len, \"\", 0, KEPT_ROOM);\n", "    send_parts(line, len, \"\", 0, 0);\n",
     "a_controller_that_reads_nothing_holds_nobody", "relayseq"),
    ("what a controller did not read goes to the next one", "src/relay.c",
     "    g_client = -1;\n    queue_empty();\n", "    g_client = -1;\n",
     "what_one_controller_did_not_read_never_reaches_the_next", "relayseq"),
    ("a controller that closed its feedback connection is not known to be gone", "src/relay.c",
     "            g_client_broken = 1;\n            queue_empty();\n            break;\n", "            break;\n",
     "a_controller_that_is_gone_is_sent_nothing_more", "relayseq"),
    ("a connection no file descriptor is free for ends every wait at once", "src/relay.c",
     "{ refused ? -1 : g_listen, POLLIN, 0 }", "{ refused ? g_listen : g_listen, POLLIN, 0 }",
     "a_connection_no_descriptor_is_free_for_stops_no_tick", "relayseq"),
    ("a pin whose verdict is refused admits the add", "src/pins.c",
     "    if (rc == SUCCESS && !strcmp(p->verdict, PHD_PIN_VERDICT_REFUSED) && !accepted(bare(uri)))\n", "    if (0)\n",
     "a_pin_whose_verdict_is_refused_refuses_the_add_with_its_own_code"),
    ("the runner's default rates are typed by hand again", "src/probe.c", ".rates = floor_rates(),",
     ".rates = \"44100,48000,96000,192000\",", "contract", "contract"),
    ("the generator does not hold the scales to the contract's order", "tools/protocol-gen.c",
     "PHD_PARAM_SCALES(X)\n#undef X\n_Static_assert(", "#undef X\n_Static_assert(", "contract", "contract"),
    ("the generator takes a scale word that is not the contract's", "tools/protocol-gen.c",
     "    if (!scales_are_the_contracts())\n        return 1;\n", "", "contract", "contract"),
    ("the generator types the latency methods by hand", "tools/protocol-gen.c", "        out[i].codes = words;\n",
     '        if (i == 0)\n        {\n            static const char *const typed[] = { "impulse-onset", "declared-port", "note-onset" };\n'
     '            words = typed;\n            out[i].count = 3;\n        }\n        out[i].codes = words;\n',
     "contract", "contract"),
    ("the generator writes an empty list for an item the domain lacks", "tools/protocol-gen.c",
     '            return 1;\n        }\n        snprintf(tokens[i]', '        }\n        snprintf(tokens[i]', "contract", "contract"),
    ("two errors share a code", "include/plugin-hostd-protocol/vocabulary.h", "#define OMX_REPLY_HOST_NOTE_QUEUE_FULL_RESP (-517)",
     "#define OMX_REPLY_HOST_NOTE_QUEUE_FULL_RESP (-516)", "consumer", "consumer"),
    ("a gesture the relay has no memory to hold takes the table with it", "src/relay.c",
     "        if (held == NULL)\n            return;\n", "", "alloc_test", "alloc"),
    ("a pick the lv2 table has no memory for takes the table with it", "src/lv2.c",
     "        if (grown == NULL)\n            goto done;\n", "", "alloc_test", "alloc"),
    ("a message there is no memory to copy is read anyway", "src/verbs.c", "    if (!line)\n", "    if (0)\n",
     "alloc_test", "alloc"),
    ("a message there is no memory to split is split anyway", "src/verbs.c", "    if (!copy)\n", "    if (0)\n",
     "alloc_test", "alloc"),
    ("a message there is no memory to split leaks its line", "src/verbs.c",
     "        reply(fd, NULL, NULL, 0);\n        free(line);\n", "        reply(fd, NULL, NULL, 0);\n", "alloc_test", "alloc"),
    ("an answer there is no memory for is sent anyway", "src/verbs.c", "    if (!text)\n", "    if (0)\n", "alloc_test", "alloc"),
    ("the host's pin overrides a pins.d refusal", "src/pins.c", "    pin_t *p = pkg_refusal(uri), *pkg, *q;\n\n    if (p)\n",
     "    pin_t *p = NULL, *pkg, *q;\n\n    if (p)\n", "a_pins_d_refusal_wins_over_any_other_pins_d_pin_and_over_the_host"),
    ("pin_set overrides a pins.d refusal", "src/pins.c", "    if (pkg_refusal(pin.uri))\n", "    if (0)\n", "a_pins_d_refusal_wins_over_any_other_pins_d_pin_and_over_the_host"),
    ("of two pins.d pins of one uri the later wins over a refusal", "src/pins.c",
     "    if (old && refused(old) && !refused(pin))\n", "    if (0)\n", "a_pins_d_refusal_wins_over_any_other_pins_d_pin_and_over_the_host"),
    ("pins.d files are read in reverse name order", "src/pins.c", "    return strcmp((*a)->d_name, (*b)->d_name);",
     "    return strcmp((*b)->d_name, (*a)->d_name);", "a_pins_d_pin_admits_its_plugin_and_of_two_files_the_last_by_name_wins"),
    ("a pins.d file need not end in .pins", "src/pins.c",
     "n > suffix && !strcmp(entry->d_name + n - suffix, PINS_SUFFIX)", "n > 0",
     "a_pins_d_pin_admits_its_plugin_and_of_two_files_the_last_by_name_wins"),
    ("a package pin holds over the host's", "src/pins.c",
     "    return p ? p : pkg;\n}",
     "    return pkg ? pkg : p;\n}",
     "the_host_holds_over_a_pins_d_pin_that_is_not_a_refusal"),
    ("a bad pins.d line ends the reading of its file", "src/pins.c", "            if (learned)\n                held_add(line);\n",
     "            if (layer == LAYER_PKG)\n                break;\n            if (learned)\n                held_add(line);\n",
     "a_bad_pins_d_line_or_file_is_skipped_and_the_rest_is_read"),
    ("a hidden pins.d file is read", "src/pins.c", "entry->d_name[0] != '.' && ", "",
     "a_pins_d_pin_admits_its_plugin_and_of_two_files_the_last_by_name_wins"),
    ("pins_dir is not read", "src/pins.c", "    if (*g_cfg_dir)\n        pkg_read(g_cfg_dir);\n", "",
     "a_pins_d_pin_admits_its_plugin_and_of_two_files_the_last_by_name_wins"),
    ("the build steps are back on the README", "README.md", "Building from source: see [BUILDING.md](BUILDING.md).",
     "Building from source:\n\n    make\n\nsee [BUILDING.md](BUILDING.md).", "README.md runs no build tool", "readme"),
    ("BUILDING.md lost its build command", "BUILDING.md", "    make [PROTOCOL_DIR=<plugin-hostd-protocol checkout>]\n", "",
     "README.md runs no build tool", "readme"),
    ("the spec types a floor on omx-clap-host-tests again", "packaging/plugin-hostd.spec",
     "BuildRequires: omx-clap-host-tests\n", "BuildRequires: omx-clap-host-tests >= 0.34.0\n", "no pin anywhere", "nopins"),
    ("debian/control types a floor on omx-clap-host-tests again", "debian/control",
     " omx-clap-host-tests <!nocheck>,", " omx-clap-host-tests (>= 0.34.0~) <!nocheck>,", "no pin anywhere", "nopins"),
    ("the spec caps omx-clap-host-tests with a ceiling again", "packaging/plugin-hostd.spec",
     "BuildRequires: omx-clap-host-tests\n", "BuildRequires: (omx-clap-host-tests with omx-clap-host-tests < 0.8)\n",
     "no pin anywhere", "nopins"),
    ("debian/control caps omx-clap-host-tests with a ceiling again", "debian/control",
     " omx-clap-host-tests <!nocheck>,", " omx-clap-host-tests <!nocheck>, omx-clap-host-tests (<< 0.8~) <!nocheck>,",
     "no pin anywhere", "nopins"),
    ("the spec caps omx-clap-host-tests with a '<=' ceiling", "packaging/plugin-hostd.spec",
     "BuildRequires: omx-clap-host-tests\n", "BuildRequires: omx-clap-host-tests\nBuildRequires: omx-clap-host-tests <= 0.9\n",
     "no pin anywhere", "nopins"),
    ("the spec caps omx-clap-host-tests with an exact '=' ceiling", "packaging/plugin-hostd.spec",
     "BuildRequires: omx-clap-host-tests\n", "BuildRequires: omx-clap-host-tests\nBuildRequires: omx-clap-host-tests = 0.9.0\n",
     "no pin anywhere", "nopins"),
    ("the spec caps omx-clap-host-tests with a '<' ceiling", "packaging/plugin-hostd.spec",
     "BuildRequires: omx-clap-host-tests\n", "BuildRequires: omx-clap-host-tests\nBuildRequires: omx-clap-host-tests < 0.10\n",
     "no pin anywhere", "nopins"),
    ("debian/control caps omx-clap-host-tests with a '<=' ceiling", "debian/control",
     " omx-clap-host-tests <!nocheck>,", " omx-clap-host-tests <!nocheck>, omx-clap-host-tests (<= 0.9) <!nocheck>,",
     "no pin anywhere", "nopins"),
    ("debian/control caps omx-clap-host-tests with an exact '=' ceiling", "debian/control",
     " omx-clap-host-tests <!nocheck>,", " omx-clap-host-tests <!nocheck>, omx-clap-host-tests (= 0.9.0) <!nocheck>,",
     "no pin anywhere", "nopins"),
    ("debian/control caps omx-clap-host-tests with a '<' ceiling", "debian/control",
     " omx-clap-host-tests <!nocheck>,", " omx-clap-host-tests <!nocheck>, omx-clap-host-tests (< 0.10) <!nocheck>,",
     "no pin anywhere", "nopins"),
    ("the pins scan reads the preflight's .omx-preflight/ again", "tests/no_pins.py",
     'NEVER = {".git", ".omx-preflight"}\n', 'NEVER = {".git"}\n',
     "the scan skips the preflight's .omx-preflight/", "nopins"),
    ("a workflow pins omx-clap-core by a ref variable again", ".github/workflows/ci.yml",
     "permissions:\n  contents: read\n", "permissions:\n  contents: read\n\nenv:\n  OMX_CLAP_HOST_REF: v0.4.0\n",
     "no pin anywhere", "nopins"),
    ("a workflow checks omx-clap-core out again", ".github/workflows/ci.yml",
     "      - uses: Open-Mixer/.github/.github/actions/deps-render@openmixer-v1\n",
     "      - uses: Open-Mixer/.github/.github/actions/deps-render@openmixer-v1\n      - uses: actions/checkout@v4\n        with:\n          repository: %s/omx-clap-core\n" % ORG,
     "no pin anywhere", "nopins"),
    ("the tempo is not handed to a new or a respawned worker", "src/supervisor.c", "    if (host_settings_replay(w) != 0)\n",
     "    if (0)\n", "tempo_and_transport_are_handed_to_a_respawned_worker_before_its_add"),
    ("a repeated host setting does not replace the earlier one", "src/supervisor.c",
     "        if (verb_is(g_host_settings[n], g_host_setting_verbs[v]))\n", "        if (0)\n",
     "tempo_and_transport_are_handed_to_a_respawned_worker_before_its_add"),
    ("a host setting is kept whatever its words", "src/supervisor.c",
     "    if (v == HOST_SETTINGS || !format_words(g_host_setting_verbs[v], tok, ntok))", "    if (v == HOST_SETTINGS)",
     "tempo_and_transport_are_handed_to_a_respawned_worker_before_its_add"),
    ("a worker that refuses the tempo is a failed spawn", "src/supervisor.c",
     "        if (replay_line_code(w, g_host_settings[n], &code) != RPC_OK)",
     "        if (replay_line_code(w, g_host_settings[n], &code) != RPC_OK || code < 0)",
     "a_tempo_the_worker_refuses_is_kept_written_and_the_worker_still_comes_back"),
    ("a note's words are not checked", "src/supervisor.c",
     "    else if (phd_is_note_verb(word[0]) && !phd_note_valid(word, count))\n", "    else if (0)\n",
     "notes_reach_a_clap_worker_unchanged_and_an_effect_refuses_them"),
    ("a negative zero is a number", "include/plugin-hostd-protocol/surface.h", "(word[n] == '0' && (negative || word[n + 1]))",
     "(word[n] == '0' && (word[n + 1]))", "notes_reach_a_clap_worker_unchanged_and_an_effect_refuses_them"),
    ("a note's velocity range is not checked", "include/plugin-hostd-protocol/surface.h",
     "phd_number_in(word[4], on ? 1 : 0, PHD_NOTE_VELOCITY_MAX)", "phd_number_in(word[4], 0, 1000)",
     "notes_reach_a_clap_worker_unchanged_and_an_effect_refuses_them"),
    ("a note on an LV2 instance of mod-host is answered as played", "src/supervisor.c",
     "        reply = sup_resp(OMX_REPLY_HOST_NOTES_BY_JACK_RESP);", "        reply = sup_resp(SUCCESS);",
     "an_lv2_instance_on_mod_host_answers_notes_by_jack_and_mod_host_never_sees_them"),
    ("a note is kept in the ledger and replayed", "src/supervisor.c",
     "    { MIDI_LEARN, KIND_HOST, 0, NULL },\n",
     "    { OMX_VERB_NOTE_ON, KIND_HOST, 1, NULL },\n    { MIDI_LEARN, KIND_HOST, 0, NULL },\n",
     "notes_are_never_replayed"),
    ("a gesture its worker did not end stays held", "src/relay.c",
     "            gestures_end(&g_src[i]);\n            reports_add(-(g_src[i].nabi + g_src[i].nmoved));\n            free(g_src[i].buf);",
     "            reports_add(-(g_src[i].nabi + g_src[i].nmoved));\n            free(g_src[i].buf);",
     "a_gesture_its_worker_did_not_end_is_ended_by_the_daemon_before_worker_died"),
    ("a removed instance's gesture stays held while its worker lives", "src/supervisor.c",
     "    relay_instance_gone(id);\n", "",
     "a_gesture_of_a_removed_instance_is_ended_once_though_its_pool_worker_stays"),
    ("an ended gesture is ended again when its worker dies", "src/relay.c",
     "    else if (!begin && n < s->nheld)\n", "    else if (0)\n",
     "a_gesture_the_value_it_moved_and_a_suggested_page_reach_the_controller_unchanged_and_in_order"),
    ("an LV2 instance's preset list goes to mod-host", "src/supervisor.c",
     "    else if (!strcmp(word[0], OMX_VERB_PRESET_LIST) || !strcmp(word[0], OMX_VERB_PRESET_GET))\n        reply = sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_PRESET_LIST_RESP);",
     "    else if (!strcmp(word[0], OMX_VERB_PRESET_LIST) || !strcmp(word[0], OMX_VERB_PRESET_GET))\n        reply = sup_call(id, line);",
     "presets_are_listed_by_a_clap_worker_and_an_lv2_instance_on_mod_host_answers_no_list"),
    ("the probe's child runs unconfined", "src/probe.c", "            if (proc_confine(keep, nkeep) != 0)\n                _exit(120);\n", "            (void)keep;\n",
     "the_child_runs_confined_as_a_daemon_worker_does", "probe"),
    ("a child of a caller with no HOME runs with none (#414)", "src/confine.c",
     "    if (g_child_home[0] && !home_dir())\n        (void)putenv(g_child_home);\n", "",
     "a_child_gets_its_users_home_when_the_caller_gives_none", "probe"),
    ("the daemon decodes a clap uri before the probe decodes it again (#414)", "src/descriptors.c",
     "    return strdup(target);\n}", "    char plain[PATH_MAX + 512];\n\n    return strdup(clap_plain_target(target, plain, sizeof(plain)) == 0 ? plain : target);\n}",
     "a_clap_file_whose_name_holds_a_space_is_added_pinned_stored_and_described_by_its_percent_encoded_path"),
    ("the probe drops the rt-safety arm's thread figures", "src/probe.c",
     "                        put_thread_figures(&doc, rt);\n", "",
     "the_rt_safety_arm_carries_the_plugins_own_threads_and_what_other_threads_did", "probe"),
    ("the probe document is written only when the child ended well", "src/probe.c", "    if (o.out)\n    {\n        char tmp[PATH_MAX];",
     "    if (o.out && exit_code == 0)\n    {\n        char tmp[PATH_MAX];", "a_crash_keeps_the_steps_before_it", "probe"),
    ("the wall clock never passes", "src/probe.c", "        if (left <= 0)\n        {\n            r->killed_by_deadline = 1;",
     "        if (0)\n        {\n            r->killed_by_deadline = 1;", "a_plugin_that_hangs_ends_at_the_wall_clock_and_the_tree_is_killed", "probe"),
    ("what the plugin left behind is not killed", "src/probe.c", "            int n = kill_tree(r->pid, SIGKILL);",
     "            int n = 0;", "a_process_the_plugin_left_in_its_own_session_is_gone_after_the_run", "probe"),
    ("a machine with no cgroup is not listed", "src/probe.c", "        note_unavailable(\"memory\", LIMIT_CGROUP_ABSENT);\n",
     "", "a_machine_with_no_cgroup_hierarchy_says_so_and_bounds_the_child_with_rlimit_data", "probe"),
    ("a controller not delegated is not listed", "src/probe.c", "        note_unavailable(\"memory\", LIMIT_CONTROLLER_NOT_DELEGATED);\n",
     "", "a_machine_that_does_not_delegate_the_controller_says_so_and_bounds_the_child_with_rlimit_data", "probe"),
    ("the footprint is not copied to the point", "src/probe.c", "                put_memory(&doc, cost, jkey(latency, k));\n", "",
     "a_point_carries_the_footprint_taken_at_its_own_rate_and_a_rate_with_none_says_why", "probe"),
    ("a limit not applied is not listed", "src/probe.c", "        note_unavailable(NOT_APPLIED[i], LIMIT_NOT_IMPLEMENTED);",
     "        (void)NOT_APPLIED;", "every_limit_the_set_asks_for_is_applied_or_listed_unavailable", "probe"),
    ("--require is ignored", "src/probe.c", "        if (!met)\n        {\n            fprintf(stderr, RUNNER_NAME \": --require",
     "        if (0)\n        {\n            fprintf(stderr, RUNNER_NAME \": --require",
     "a_limit_that_was_required_and_is_not_applied_refuses_the_run_and_writes_no_document", "probe"),
    ("the child's file size limit is not set", "src/probe.c", "    put_rlimit(RLIMIT_FSIZE, (rlim_t)o->file_bytes, (rlim_t)o->file_bytes);\n",
     "", "the_limits_reach_the_child", "probe"),
    ("the child may gain privileges", "src/confine.c", "    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0)\n        return -1;\n",
     "", "the_limits_reach_the_child", "probe"),
    ("the child is not made to die with the runner", "src/probe.c", "    prctl(PR_SET_PDEATHSIG, SIGKILL);\n", "",
     "the_limits_reach_the_child", "probe"),
    ("the child is not pinned", "src/probe.c", "    if (pin_option && sched_setaffinity(0, sizeof(*pinned), pinned) != 0)\n        _exit(120);\n",
     "", "the_limits_reach_the_child", "probe"),
    ("an LV2 plugin is pinned and never measured", "src/probe.c", "    if (strcmp(*outcome, OUT(OK)))\n        return 0;\n\n    snprintf(rate_s",
     "    return 0;\n\n    snprintf(rate_s", "an_lv2_plugin_is_pinned_then_measured_at_the_highest_rate", "probe"),
    ("an LV2 plugin no bundle holds gets a document", "src/probe.c", "WEXITSTATUS(r->status) == 3 &&\n        !jbool(*pin, \"found\", 1))",
     "WEXITSTATUS(r->status) == 3 &&\n        0)", "an_lv2_plugin_no_bundle_holds_is_3_and_has_no_document", "probe"),
    ("the LV2 passes run past the wall clock", "src/probe.c", "&pinned, pin_option, t0 + o.wall_s * 1000, &r, &pin_line",
     "&pinned, pin_option, t0 + 3600000, &r, &pin_line", "an_lv2_plugin_that_hangs_ends_at_the_wall_clock", "probe"),
    ("the end of the LV2 measurement is not the run's", "src/probe.c", "    *outcome = child_end(STEP(LIFECYCLE), o, r, complete);\n    return 0;\n}",
     "    *complete = 1;\n    return 0;\n}", "an_lv2_crash_keeps_the_pin_and_names_the_signal", "probe"),
    ("an LV2 plugin of which nothing is pinned is refused with no code", "src/probe.c",
     "RUNNER_NAME \": %s: %s: %s; no document, it would have no binary\\n\", o.plugin, run_outcome,",
     "RUNNER_NAME \": %s: %s%s; no document, it would have no binary\\n\", o.plugin, \"\",",
     "an_lv2_plugin_of_which_nothing_is_pinned_is_refused_by_code_with_no_document", "probe"),
    ("the LV2 measurement runs without the interposer", "src/probe.c",
     "    preload_for_measurement(o->child);\n", "    interposer_beside(o->child);\n",
     "an_lv2_plugin_is_pinned_then_measured_at_the_highest_rate", "probe"),
    ("the CLAP prober runs without the interposer", "src/probe.c",
     "        preload_for_measurement(o.child);\n", "        interposer_beside(o.child);\n",
     "a_clap_child_runs_under_the_interposer_beside_it", "probe"),
    ("the measured child keeps the preload the runner had", "src/probe.c",
     '        setenv("LD_PRELOAD", both, 1);\n    else\n        unsetenv("LD_PRELOAD");\n',
     '        setenv("LD_PRELOAD", g_saved_preload[0] ? g_saved_preload : both, 1);\n    else\n        unsetenv("LD_PRELOAD");\n',
     "a_preload_the_runner_had_is_dropped_for_the_measurement_and_recorded", "probe"),
    ("a dropped preload is not recorded", "src/probe.c",
     '        snprintf(g_dropped_preload, sizeof(g_dropped_preload), "%s", g_saved_preload);\n', "        ;\n",
     "a_preload_the_runner_had_is_dropped_for_the_measurement_and_recorded", "probe"),
    ("a dropped preload is left out of the run's tools", "src/probe.c",
     '        if (g_dropped_preload[0])\n        {\n            sb_printf(&doc, ", \\"droppedPreload\\": ");', '        if (0)\n        {\n            sb_printf(&doc, ", \\"droppedPreload\\": ");',
     "a_preload_the_runner_had_is_dropped_for_the_measurement_and_recorded", "probe"),
    ("the interposer the child gets is called dropped", "src/probe.c",
     "    if (g_saved_preload[0] && strcmp(g_saved_preload, g_interposer))\n", "    if (g_saved_preload[0])\n",
     "a_preload_the_runner_had_is_dropped_for_the_measurement_and_recorded", "probe"),
    ("a bare child is not looked for on PATH", "src/probe.c", "            found = access(exe, X_OK) == 0;\n", "            found = 0;\n",
     "a_bare_clap_child_is_found_on_path_and_runs_under_the_interposer_beside_it", "probe"),
    ("a CLAP point drops the allocations the interposer counted", "src/probe.c",
     '                        if (jnum(rt, "allocationsInRun", &v))\n                            sb_printf(&doc, ", \\"allocations\\": %.0f", v);\n', "",
     "a_clap_child_runs_under_the_interposer_beside_it", "probe"),
    ("a note sweep the interposer did not count keeps the child's counts", "src/probe.c",
     '    if (jbool(ns, "interposer", 0))\n    {\n        put_count', "    if (1)\n    {\n        put_count",
     "a_clap_child_with_no_interposer_beside_it_is_unmeasured_and_says_why", "probe"),
    ("an unmeasured CLAP rt-safety does not say why", "src/probe.c", '                set_detail(x, "%s", with_dropped(no_interposer_reason()));\n',
     '                set_detail(x, "no interposer was loaded");\n', "a_clap_child_with_no_interposer_beside_it_is_unmeasured_and_says_why", "probe"),
    ("an interposer that did not load is named", "src/probe.c",
     '        if (g_interposer[0] && jbool(lv2_uri ? jget(measure_line, "rtSafety") : rt, "interposer", 0))', "        if (g_interposer[0])",
     "an_interposer_that_does_not_load_is_not_named_and_the_record_says_so", "probe"),
    ("the LV2 measurement runs without the noise stimulus", "src/probe.c",
     "    setenv(PROBE_LV2_STIMULUS_ENV, PROBE_LV2_STIMULUS, 1);\n", "",
     "an_lv2_plugin_is_pinned_then_measured_at_the_highest_rate", "probe"),
    ("--probe-notes does not reach the CLAP prober", "src/probe.c", "        if (o->probe_notes)\n        {", "        if (0)\n        {",
     "the_notes_an_instrument_holds_reach_the_clap_child", "probe"),
    ("--hold does not reach the CLAP prober", "src/probe.c", "        if (o->hold)\n        {", "        if (0)\n        {",
     "the_notes_an_instrument_holds_reach_the_clap_child", "probe"),
    ("a point carries no cost", "src/probe.c", "                put_cost(&doc, cost, jkey(latency, k));\n", "",
     "every_point_carries_the_cost_timed_at_its_own_rate", "probe"),
    ("every point carries the first rate's cost", "src/probe.c", "                put_cost(&doc, cost, jkey(latency, k));\n",
     "                put_cost(&doc, cost, jkey(latency, 0));\n", "every_point_carries_the_cost_timed_at_its_own_rate", "probe"),
    ("a rate the prober did not time borrows its neighbour's cost", "src/probe.c", "                put_cost(&doc, cost, jkey(latency, k));\n",
     "                put_cost(&doc, cost, jkey(latency, k ? k - 1 : 0));\n",
     "an_instrument_point_carries_the_notes_it_held_and_an_untimed_rate_has_no_cost", "probe"),
    ("a cost leaves out the notes held", "src/probe.c", '    if (jnum(voices, "held", &held) && jstr(voices, "basis"))', "    if (0)",
     "an_instrument_point_carries_the_notes_it_held_and_an_untimed_rate_has_no_cost", "probe"),
    ("an LV2 point leaves out its note sweep", "src/probe.c",
     '        if (jget(rt, "noteSweep"))\n            put_note_sweep(b, jget(rt, "noteSweep"));\n', "",
     "an_lv2_point_carries_the_note_sweep_and_what_run_did_while_the_notes_played", "probe"),
    ("a note sweep leaves out its allocations", "src/probe.c", '    put_count(b, ns, "allocationsInRun", "allocations");\n', "",
     "a_clap_point_carries_the_note_sweep_counts", "probe"),
    ("a latency from a note is called an impulse's", "src/probe.c", 'from_note ? g_qw.note_onset : g_qw.impulse_onset);',
     'g_qw.impulse_onset);',
     "a_latency_taken_from_a_note_says_so_and_whether_the_note_was_heard", "probe"),
    ("the probe writes a scheduling class it types itself", "src/probe.c", 'fifo ? g_qw.fifo : g_qw.none, fifo ? g_rt.priority : 0',
     'fifo ? "fifo" : "none", fifo ? g_rt.priority : 0', "run.realtime.class is the domain's word", "qualdomain"),
    ("the probe starts on a domain the loader refused", "src/probe.c", '    if (qw_open(dirs, &domain, why, sizeof(why)) != 0)\n',
     '    if (qw_open(dirs, &domain, why, sizeof(why)) != 0 && 0)\n', "an absent domain ends the run", "qualdomain"),
    ("the probe ignores OMX_CONTRACT_PATH", "src/probe.c", 'qualification_words_load(getenv("OMX_CONTRACT_PATH"))', "qualification_words_load(NULL)",
     "run.realtime.class is the domain's word", "qualdomain"),
    ("a missing domain does not name the directories tried", "src/domain_words.c", '"The domain %s is in none of %s.", domain, dirs);',
     '"The domain %s is in none of the directories.", domain);', "no directory holds the domain: exit 78 naming the domain and both directories", "qualdomain"),
    ("the probe takes a word the domain lacks as nothing", "src/probe.c", '        if ((*want[i].slot = qw_word(domain, want[i].item, want[i].key)) == NULL)\n',
     '        if ((*want[i].slot = qw_word(domain, want[i].item, want[i].key)) == NULL && 0)\n', "a domain without a word the probe writes", "qualdomain"),
    ("a note that did not sound is heard", "src/probe.c", 'jbool(jkid(latency, k), "heard", 1) ? "true" : "false"', '"true"',
     "a_latency_taken_from_a_note_says_so_and_whether_the_note_was_heard", "probe"),
    ("the probe schema has no notes held in a cost", "protocol/probe-output.schema.json", '            "voices": {\n', '            "voices-": {\n',
     "instrument-notes validates", "probeschema"),
    ("the probe schema has no note-onset latency", "protocol/probe-output.schema.json", '"declared-port", "note-onset"]', '"declared-port", "note-guess"]',
     "instrument-notes validates", "probeschema"),
    ("the probe schema accepts a verdict", "protocol/probe-output.schema.json", '          "verdict"\n', '          "verdict-"\n',
     "success-msi validates", "probeschema"),
    ("the probe schema does not require binary.sha256", "protocol/probe-output.schema.json",
     '      "required": [\n        "path",\n        "sha256",\n        "files"\n      ],', '      "required": [\n        "path",\n        "files"\n      ],',
     "success-msi validates", "probeschema"),
    ("the probe schema takes any outcome", "protocol/probe-output.schema.json", '"enum": ["probe.ok", "probe.crashed"',
     '"enum": ["probe.exploded", "probe.ok", "probe.crashed"', "success-msi validates", "probeschema"),
    ("the probe schema takes another major", "protocol/probe-output.schema.json", '"pattern": "^2\\\\.[0-9]+$"', '"pattern": "^[0-9]+\\\\.[0-9]+$"',
     "success-msi validates", "probeschema"),
    ("the probe schema takes a percentile of 50", "protocol/probe-output.schema.json", '\n                  "exclusiveMinimum": 50', '\n                  "exclusiveMinimum": 0',
     "success-msi validates", "probeschema"),
    ("the record's class is the grant's, not the kernel's", "src/probe.c",
     "    return g_rt.observed && g_rt.policy == SCHED_FIFO && g_rt.priority >= 1;",
     "    return g_rt.chosen > 0;",
     "a_grant_the_kernel_refuses_is_recorded_as_none_with_the_refusal", "probe"),
    ("the measured child is never given real time", "src/probe.c", "    if (measuring && g_rt.chosen > 0)\n", "    if (0)\n",
     "under_an_rtprio_rlimit_the_measurement_runs_fifo_at_the_rlimit_and_keeps_it_as_its_bound", "probe"),
    ("every child gets the measurement's bounds", "src/probe.c", "    if (measuring)\n    {\n        put_rlimit(RLIMIT_RTTIME",
     "    if (1)\n    {\n        put_rlimit(RLIMIT_RTTIME",
     "a_describe_child_keeps_the_memory_lock_and_rt_time_the_runner_was_started_with", "probe"),
    ("the measured child keeps CAP_SYS_NICE past its exec", "src/probe.c", "        put_rlimit(RLIMIT_RTPRIO, 0, 0);\n    drop_capabilities();\n",
     "        put_rlimit(RLIMIT_RTPRIO, 0, 0);\n    (void)drop_capabilities;\n",
     "the_measured_child_holds_no_cap_sys_nice_past_its_exec", "probe"),
    ("the measured child drops only CAP_SYS_NICE, from its bounding set and its capability sets", "src/probe.c",
     '    for (cap = 0; prctl(PR_CAPBSET_READ, cap, 0, 0, 0) >= 0; cap++)\n        prctl(PR_CAPBSET_DROP, cap, 0, 0, 0);\n    memset(d, 0, sizeof(d));\n    if (syscall(SYS_capset, &h, d) != 0)',
     '    (void)cap;\n    prctl(PR_CAPBSET_DROP, CAP_SYS_NICE, 0, 0, 0);\n    if (syscall(SYS_capget, &h, d) != 0)\n        _exit(120);\n    d[0].effective &= ~(1u << CAP_SYS_NICE);\n    d[0].permitted &= ~(1u << CAP_SYS_NICE);\n    d[0].inheritable &= ~(1u << CAP_SYS_NICE);\n    if (syscall(SYS_capset, &h, d) != 0)',
     "a_root_runner_s_measured_child_keeps_no_capability_either", "probe"),
    ("a user namespace's CAP_SYS_NICE is taken for the kernel's", "src/probe.c",
     "    return (int)(eff >> CAP_SYS_NICE & 1) && in_initial_user_namespace();",
     "    return (int)(eff >> CAP_SYS_NICE & 1) && (in_initial_user_namespace() || 1);",
     "in_a_user_namespace_the_rlimit_is_the_grant_not_the_namespaces_cap_sys_nice", "probe"),
    ("the RLIMIT_RTTIME bound is not applied", "src/probe.c",
     "    put_rlimit(RLIMIT_RTTIME, (rlim_t)o->wall_s * 1000000, (rlim_t)o->wall_s * 1000000);\n", "",
     "the_rt_time_bound_is_the_wall_budget", "probe"),
    ("the lock preload is not given to the measured child", "src/probe.c", "        g_lock.asked = 1;\n", "        g_lock.asked = 0;\n",
     "the_measured_child_locks_its_memory_or_the_record_says_why_not", "probe"),
    ("the probe schema takes fifo whatever the kernel reported", "protocol/probe-output.schema.json",
     '                  "policy": {\n                    "const": "fifo"\n', '                  "policy": {\n                    "const-": "fifo"\n',
     "refused: fifo claimed while the kernel reported the child SCHED_OTHER", "probeschema"),
    ("the generated schema lost a latency method the contract has", "protocol/probe-output.schema.json",
     '"declared-port", "note-onset"]', '"declared-port"]',
     "QUALIFICATION_MEASUREMENT_LATENCY_METHODS at /$defs/point/properties/latency/properties/method is the contract's", "vocabulary"),
    ("the generated schema has the clock bands in an order of its own", "protocol/probe-output.schema.json",
     '"3.5-4.5GHz", "4.5GHz+"]', '"4.5GHz+", "3.5-4.5GHz"]',
     "MACHINE_CLOCK_BANDS at /properties/machine/properties/class/properties/clockBand is the contract's", "vocabulary"),
    ("the machine domain's top clock band is another word than the generated schema's", "contract.d/machine/machine.json",
     '"const": "4.5GHz+"', '"const": "4.6GHz+"',
     "MACHINE_CLOCK_BANDS at /properties/machine/properties/class/properties/clockBand is the contract's", "vocabulary"),
    ("the qualification domain gives its hosts a scheduling class the schema does not have", "contract.d/qualification/qualification.json",
     '            "x-text": "The real-time FIFO scheduling class."\n          }\n',
     '            "x-text": "The real-time FIFO scheduling class."\n          },\n          {"const": "rr", "title": "rr", "x-code": 2, "x-text": "x"}\n',
     "QUALIFICATION_RESOURCE_THREAD_SCHEDULING at /properties/offer/properties/realtime is the contract's", "vocabulary"),
    ("the template types the latency methods by hand again", "protocol/probe-output.schema.in",
     '"enum": [@QUALIFICATION_MEASUREMENT_LATENCY_METHODS@]', '"enum": ["impulse-onset", "declared-port", "note-onset"]',
     "the template types no list of the contract's by hand", "vocabulary"),
    ("the template takes the voice basis from nowhere", "protocol/probe-output.schema.in",
     '"enum": [@QUALIFICATION_MEASUREMENT_VOICE_BASES@]', '"type": "string"',
     "the template takes QUALIFICATION_MEASUREMENT_VOICE_BASES from the contract", "vocabulary"),
    ("a chain declared again is always formed again", "src/supervisor.c",
     "(chain_in_place(c) ? chain_update(c) : chain_form(c))",
     "(0 ? chain_update(c) : chain_form(c))",
     "a_chain_declared_again_keeps_its_running_worker_and_restarts_no_survivor"),
    ("a joining member's state is not loaded", "src/supervisor.c",
     "join[k]->ckpt_ns && ckpt_alone(join[k]->id, dir, sizeof(dir))",
     "0 && ckpt_alone(join[k]->id, dir, sizeof(dir))",
     "a_chain_declared_again_keeps_its_running_worker_and_restarts_no_survivor"),
    ("a joining member's state is loaded with every survivor's", "src/supervisor.c",
     "            snprintf(msg, sizeof(msg), STATE_LOAD, dir);",
     "            snprintf(msg, sizeof(msg), STATE_LOAD, g_ckpt);",
     "a_chain_declared_again_keeps_its_running_worker_and_restarts_no_survivor"),
    ("a joining member's connections are not replayed", "src/supervisor.c",
     "        if (replay_conns(w, join[k]) < 0)\n            goto out;",
     "        if (0)\n            goto out;",
     "a_chain_declared_again_keeps_its_running_worker_and_restarts_no_survivor"),
    ("the running worker does not hold the new order", "src/supervisor.c",
     "        w->inst[n++] = i;\n",
     "        n++;\n",
     "a_chain_declared_again_keeps_its_running_worker_and_restarts_no_survivor"),
    ("a chain's new order is written over the other chains of a packed worker", "src/supervisor.c",
     "        while (n < w->ninst && w->inst[n]->chain != c)\n            n++;\n",
     "",
     "an_order_for_one_chain_of_a_packed_worker_leaves_its_other_chains_as_they_are"),
    ("a chain a member left is written over the other chains of a packed worker", "src/supervisor.c",
     "        while (n < w->ninst && w->inst[n]->chain != c)\n            n++;\n",
     "",
     "a_member_taken_out_of_a_packed_chain_leaves_every_other_member_in_the_worker_once"),
    ("a checkpoint the worker refused is taken as the instance's, and a respawn loses what was set since",
     "src/supervisor.c",
     "        if (code < 0 && i->ckpt_ns == before)\n",
     "        if (0)\n",
     "a_checkpoint_the_worker_refused_loses_no_setting_of_a_respawned_instance"),
    ("a checkpoint the worker refused is taken as the instance's, and a move loses what was set since",
     "src/supervisor.c",
     "        if (code < 0 && i->ckpt_ns == before)\n",
     "        if (0)\n",
     "a_checkpoint_the_worker_refused_loses_no_setting_of_an_instance_that_moves"),
    ("two rows of one program are refused together", "src/supervisor.c",
     "    return a == b || (format_at(a)->native_chain",
     "    return a == b || (0 && format_at(a)->native_chain",
     "a_clap_member_and_an_lv2_member_of_the_adapter_row_form_one_chain"),
    ("a chain's worker is of its first member's row", "src/supervisor.c",
     "        if (g_inst[ids[k]] && format_at(g_inst[ids[k]]->fmt)->narrow_world)\n            return g_inst[ids[k]]->fmt;",
     "        if (0)\n            return g_inst[ids[k]]->fmt;",
     "a_clap_member_and_an_lv2_member_of_the_adapter_row_form_one_chain"),
    ("a chain's world is built from every member's uri", "src/supervisor.c",
     "        if (w->inst[k]->fmt == w->fmt)\n        {\n            uris[(*n)++]",
     "        if (1)\n        {\n            uris[(*n)++]",
     "under_require_pins_a_chain_of_a_clap_and_an_lv2_member_sees_the_lv2_members_bundle_only"),
    ("a chain's world is checked against every member's uri", "src/supervisor.c",
     "        if (g_inst[ids[k]]->fmt == row)\n            uris[m++]",
     "        if (1)\n            uris[m++]",
     "under_require_pins_a_chain_of_a_clap_and_an_lv2_member_sees_the_lv2_members_bundle_only"),
    ("chain_get reports no survivor running while the chain's worker waits to restart", "src/supervisor.c",
     "    for (k = 0; c->w && c->w->state == W_UP && !c->refused && k < c->w->ninst; k++)",
     "    for (k = 0; c->w && !c->refused && k < c->w->ninst; k++)",
     "chain_get_reports_no_survivor_running_while_the_chains_worker_waits_to_restart"),
    ("chain_update does not replay a joiner quarantined by its eviction", "src/supervisor.c",
     "        /* its worker may have died in the checkpoint evict took, and quarantined it: it is not replayed here */\n        if (meta_of(i->id)->quarantined)",
     "        /* its worker may have died in the checkpoint evict took, and quarantined it: it is not replayed here */\n        if (0)",
     "a_joiner_whose_worker_dies_saving_its_state_is_quarantined_and_does_not_join_the_chain"),
    ("chain_form does not gather a member quarantined by its eviction", "src/supervisor.c",
     "        /* its worker may have died in the checkpoint evict took, and quarantined it */\n        if (meta_of(i->id)->quarantined)",
     "        /* its worker may have died in the checkpoint evict took, and quarantined it */\n        if (0)",
     "chain_form_leaves_out_a_member_whose_worker_dies_saving_its_state"),
    ("chain_get reads the running members from the declared order", "src/supervisor.c",
     '            put(&buf, &used, &cap, "%s%d", any++ ? "," : "", c->w->inst[k]->id);',
     '            put(&buf, &used, &cap, "%s%d", any++ ? "," : "", c->ids[k]);',
     "chain_get_reads_a_chain_back_as_declared_and_as_it_runs"),
    ('an unknown member of a chain is refused without its named code', "src/supervisor.c",
     '            return sup_resp(OMX_REPLY_PLUGIN_HOSTD_CHAIN_UNKNOWN_INSTANCE_RESP);\n        for (m = 0; m < k; m++)',
     '            return sup_resp(ERR_INSTANCE_NON_EXISTS);\n        for (m = 0; m < k; m++)',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('an instance named twice is a chain', "src/supervisor.c",
     '            if (ids[m] == ids[k])\n                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_CHAIN_DUPLICATE_RESP);',
     '            if (0)\n                return sup_resp(OMX_REPLY_PLUGIN_HOSTD_CHAIN_DUPLICATE_RESP);',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('a member of another chain joins this one', "src/supervisor.c",
     '        if (i->chain && i->chain != c)\n',
     '        if (0)\n',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('members of two formats are one chain', "src/supervisor.c",
     '        if (!chain_rows_together(i->fmt, g_inst[ids[0]]->fmt))\n',
     '        if (0)\n',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ("a member's state is not saved before it leaves its worker", "src/supervisor.c",
     '    if (w->state == W_UP)\n        checkpoint(w);\n    w = i->w;',
     '    w = i->w;',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ("a chain's worker is not sent the order", "src/supervisor.c",
     '    if (w->nchains && chain_order_send(w) != RPC_OK)',
     '    if (0 && w->nchains && chain_order_send(w) != RPC_OK)',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('mod-host is sent the order of a chain', "src/supervisor.c",
     '    if (!format_at(w->fmt)->native_chain)\n        return RPC_OK;\n    for (k = 0; k < w->nchains; k++)',
     '    for (k = 0; k < w->nchains; k++)',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('chain_formed is never written', "src/supervisor.c",
     '    if (w->nchains)\n        chain_formed(w);\n    OMXC_POST',
     '    if (0)\n        chain_formed(w);\n    OMXC_POST',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('a removed member stays in the chain', "src/supervisor.c",
     '    chain_leave(i);\n    ckpt_forget(id);\n',
     '    ckpt_forget(id);\n',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ("the chain's worker is not told the order after a remove", "src/supervisor.c",
     '    else if (w->nchains)\n        chain_tell(w);\n',
     '',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('a worker loses the order of its instances when one leaves', "src/supervisor.c",
     '            memmove(&w->inst[n], &w->inst[n + 1], (w->ninst - n - 1) * sizeof(instance_t *));\n            w->ninst--;',
     '            w->inst[n] = w->inst[--w->ninst];',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ("a member a new order leaves out stays in the chain's worker", "src/supervisor.c",
     '        i->chain = NULL;\n        if (c->w && i->w == c->w)\n            to_own(i);\n    }\n    free(c->ids);',
     '        i->chain = NULL;\n    }\n    free(c->ids);',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ("chain_clear leaves the members in the chain's worker", "src/supervisor.c",
     '        if (c->w && i->w == c->w)\n            to_own(i);\n    }\n    chain_free(c);',
     '    }\n    chain_free(c);',
     "a_chain_is_declared_over_existing_instances_and_each_refusal_is_named"),
    ('every member of a chain gets a worker of its own', "src/supervisor.c",
     '        worker_unused(spare);\n        worker_attach(w, i);\n    }\n    if (c->w && c->w != w)',
     '        park_quarantined(i, spare);\n    }\n    if (c->w && c->w != w)',
     "a_chain_of_three_runs_in_one_worker_and_its_crashed_member_is_quarantined_while_the_others_go_on_in_order"),
    ("a chain's worker is not judged as a pool, so its culprit takes the others down", "src/supervisor.c",
     '        w->pool = 1;\n        if (worker_take_chain(w, c) != 0)',
     '        if (worker_take_chain(w, c) != 0)',
     "a_chain_of_three_runs_in_one_worker_and_its_crashed_member_is_quarantined_while_the_others_go_on_in_order"),
    ('a cleared member does not go back into its chain', "src/supervisor.c",
     '    if (g_inst[id] && g_inst[id]->chain)\n        g_inst[id]->chain->rejoin = 1;\n',
     '',
     "a_chain_of_three_runs_in_one_worker_and_its_crashed_member_is_quarantined_while_the_others_go_on_in_order"),
    ('a split chain never rejoins around its culprit', "src/supervisor.c",
     '    if (i->chain && !chain_whole(i->chain))\n        i->chain->rejoin = 1;\n',
     '',
     "a_chain_that_dies_naming_no_culprit_is_split_and_rejoins_without_the_one_that_dies_again"),
    ("the declared floor of a chain is two again", "include/plugin-hostd-protocol/surface.h",
     "#define PHD_CHAIN_MEMBERS_MIN    1\n", "#define PHD_CHAIN_MEMBERS_MIN    2\n",
     "a_chain_of_one_runs_in_a_worker_of_its_own_and_a_chain_of_none_is_refused"),
    ("the grammar of chain asks two members, not the declared floor", "src/verbs.c",
     "if (ntok < 2 + PHD_CHAIN_MEMBERS_MIN || !number(tok[1], &id))\n        return sup_resp(ERR_INVALID_OPERATION);\n    for (n = 2; n < ntok; n++)\n        if (!number(tok[n], &ids[n - 2]))\n            return sup_resp(ERR_INVALID_OPERATION);\n    return sup_chain(",
     "if (ntok < 4 || !number(tok[1], &id))\n        return sup_resp(ERR_INVALID_OPERATION);\n    for (n = 2; n < ntok; n++)\n        if (!number(tok[n], &ids[n - 2]))\n            return sup_resp(ERR_INVALID_OPERATION);\n    return sup_chain(",
     "a_chain_of_one_runs_in_a_worker_of_its_own_and_a_chain_of_none_is_refused"),
    ("the supervisor asks two members of a chain, not the declared floor", "src/supervisor.c",
     "|| n < PHD_CHAIN_MEMBERS_MIN)", "|| n < 2)",
     "a_chain_of_one_runs_in_a_worker_of_its_own_and_a_chain_of_none_is_refused"),
    ("midi_learn is broadcast to every worker, not relayed to the instance's", "src/verbs.c",
     "MONITOR_OUTPUT, MIDI_LEARN, MIDI_MAP,", "MONITOR_OUTPUT, MIDI_MAP,",
     "the_preset_bundle_and_learn_verbs_are_relayed_and_the_workers_answer_comes_back"),
    ("the daemon answers bundle_add itself and no worker hears of it", "src/verbs.c",
     "    reply_text = sup_broadcast(line);\n",
     "    reply_text = verb_is(verb, BUNDLE_ADD) ? sup_resp(SUCCESS) : sup_broadcast(line);\n",
     "the_preset_bundle_and_learn_verbs_are_relayed_and_the_workers_answer_comes_back"),
    ("the relay drops the parameter feedback a worker writes", "src/relay.c",
     "                send_line(start, nul - start + 1);\n                gesture_seen(s, start);",
     "                if (strncmp(start, PHD_EVENT_PARAM_SET \" \", 10))\n                    send_line(start, nul - start + 1);\n"
     "                gesture_seen(s, start);",
     "a_value_the_plugin_moved_by_itself_reaches_the_controller_and_a_controllers_value_writes_no_feedback"),
    ("the daemon echoes a controller's param_set as feedback", "src/supervisor.c",
     "    *answered = 0;\n    if (!w || w->state != W_UP)\n        return refuse_worker(w);\n    rc = proc_rpc",
     "    *answered = 0;\n    if (!strncmp(line, \"param_set \", 10))\n        event(\"%s\", line);\n"
     "    if (!w || w->state != W_UP)\n        return refuse_worker(w);\n    rc = proc_rpc",
     "a_value_the_plugin_moved_by_itself_reaches_the_controller_and_a_controllers_value_writes_no_feedback"),
    ("a chain with a pinned LV2 member whose bundle is gone forms in a world without it", "src/supervisor.c",
     "    if (!found)\n        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);\n    /* the memory comes first",
     "    if (0)\n        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_PLACEMENT_INVALID_RESP);\n    /* the memory comes first",
     "under_require_pins_a_chain_of_lv2_members_runs_in_a_world_of_the_union_of_their_bundles"),
    ("a value the plugin moved itself leaves its instance clean, so no checkpoint holds it and a respawn loses it",
     "src/supervisor.c",
     "                if (!i || i->w != g_workers[n] || i->dirty)\n                    continue;\n                i->dirty = 1;",
     "                if (!i || i->w != g_workers[n] || i->dirty)\n                    continue;\n                (void)now;",
     "a_value_the_plugin_moved_itself_survives_a_respawn"),
    ("a chain's LV2 world is narrowed to its first member's bundle, not the union", "src/lv2.c",
     "    for (k = 0; k < n; k++)\n    {\n        char *bundle = proc_find_lv2_bundle(conf->lv2_path, uris[k], bundle_version);",
     "    for (k = 0; k < 1; k++)\n    {\n        char *bundle = proc_find_lv2_bundle(conf->lv2_path, uris[k], bundle_version);",
     "under_require_pins_a_chain_of_lv2_members_runs_in_a_world_of_the_union_of_their_bundles"),
    ("a chain's worker gets the whole lv2_path", "src/supervisor.c",
     "    world = n || uri || w->ninst ? f->narrow_world(&g_conf, dir, uris, n) : NULL;",
     "    world = NULL;",
     "under_require_pins_a_chain_of_lv2_members_runs_in_a_world_of_the_union_of_their_bundles"),
    ("a worker's refusal of the order fails its replay", "src/supervisor.c",
     '            w->chains[k]->refused = code;\n    }\n    return RPC_OK;',
     '            w->chains[k]->refused = code;\n        if (code < 0)\n            return rc + 1;\n    }\n    return RPC_OK;',
     "a_chain_its_worker_refuses_is_answered_and_each_member_runs_alone"),
    ("a descriptor_dir that cannot be written is let through", "src/descriptors.c",
     "    if (make_dirs(dir) != 0 || writable(dir) != 0)\n", "    if (make_dirs(dir) != 0 && 0)\n",
     "a_read_only_directory_stops_the_daemon_with_its_code_and_names_the_key"),
    ("an empty descriptor_dir ignores $XDG_STATE_HOME", "src/home.h",
     "    if (state)\n        made = snprintf(out, size, \"%s/%s\", state, name);",
     "    if (0)\n        made = snprintf(out, size, \"%s/%s\", state, name);",
     "a_missing_key_falls_to_the_documented_default_and_the_key_holds_over_the_variable"),
    ("the binary of an LV2 plugin is looked for among its data files too", "src/lv2.c",
     "(!binary_only && !strcmp(t.text, RDFS_SEEALSO))", "!strcmp(t.text, RDFS_SEEALSO)",
     "an_add_writes_the_descriptor_by_id_version_and_hash_and_descriptor_get_answers_from_it"),
    ("an add scans a binary that already has a descriptor", "src/descriptors.c",
     "    if ((described = lookup(id, hash, path, sizeof(path)) == 0))\n",
     "    if ((described = lookup(id, hash, path, sizeof(path)) == 0 && 0))\n",
     "an_add_writes_the_descriptor_by_id_version_and_hash_and_descriptor_get_answers_from_it"),
    ("a scan that runs is answered absent", "src/descriptors.c",
     "    {\n        s = scan_of(format, id, hash);\n        return resp_missing(s, s ? s->code : SUCCESS);\n",
     "    {\n        s = scan_of(format, id, hash);\n        return resp_missing(s, SUCCESS);\n",
     "a_scan_that_runs_answers_pending_and_one_that_fails_answers_its_code_while_the_add_stands"),
    ("a directory that turns read-only is answered absent", "src/descriptors.c",
     "        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DIR_NOT_WRITABLE_RESP, why);\n        return;\n    }\n    log =",
     "        scan_failed(s, OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP, why);\n        return;\n    }\n    log =",
     "a_directory_that_turns_read_only_makes_the_scan_answer_its_code"),
    # an add's reply waits for no file of the plugin (src/added.h)
    ("an add's scan starts before its reply", "src/descriptors.c",
     "    if (added_note(&g_added, uri, 0) != 0)\n", "    if (1)\n",
     "an_adds_reply_and_the_command_after_it_wait_for_no_file_of_the_plugin", "description"),
    ("an add's store entry is read before its reply", "src/descriptions.c",
     "    if (added_note(&g_added, uri, ask) != 0)\n", "    if (1)\n",
     "an_adds_reply_and_the_command_after_it_wait_for_no_file_of_the_plugin", "description"),
    ("descriptor_get of an added plugin whose scan has not started is answered absent", "src/descriptors.c",
     "    settle_plugin(uri);\n    if (!g_conf || identify(uri, target, sizeof(target), &format, &id, hash) != 0)\n"
     "        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP);\n    if (lookup(",
     "    if (!g_conf || identify(uri, target, sizeof(target), &format, &id, hash) != 0)\n"
     "        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_DESCRIPTOR_ABSENT_RESP);\n    if (lookup(",
     "an_adds_reply_and_the_command_after_it_wait_for_no_file_of_the_plugin", "description"),
    ("a controller that never pauses holds an add's scan back for good", "src/added.c",
     "(quiet || proc_now_ms() - list->first->at_ms >= ADDED_WAIT_MAX_MS)", "quiet",
     "a_controller_that_never_pauses_holds_no_scan_back_and_the_ask_waits_for_it", "description"),
    ("the ask of an add does not wait for a scan that has not started", "src/descriptors.c",
     "    waits = added_waits(&g_added, uri);\n", "    waits = 0;\n",
     "a_controller_that_never_pauses_holds_no_scan_back_and_the_ask_waits_for_it", "description"),
    # the declared verbs (the domain plugin-hostd-protocol) against the daemon on its socket, and the sources against the declaration
    ("a declared format is not the grammar the daemon answers", PROTOCOL_VERBS,
     '"x-format": "chain_get %i",', '"x-format": "chain_get %i %i",', "verbs_declared", "verbs"),
    ("a rendered code is not the one declared, so not the one the daemon answers", "include/plugin-hostd-protocol/vocabulary.h",
     "#define OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_CHAIN_RESP (-522)", "#define OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_CHAIN_RESP (-101)",
     "verbs_declared", "verbs"),
    ("a number the domain host names is named again by the domain plugin-hostd-protocol", PROTOCOL_VERBS,
     '\n        ]\n      },\n      "PLUGIN_HOSTD_PROTOCOL_DAEMON_VERBS": {',
     ',\n          {\n            "const": "reply.plugin-hostd.invalid-operation",\n            "title": "invalidOperation",\n'
     '            "description": "a second name for -902",\n            "x-code": ' + str(NEXT_REPLY_CODE) + ',\n'
     '            "x-text": "The operation is not valid here; choose another.",\n            "x-args": [],\n'
     '            "x-name": "invalidOperation",\n            "x-resp": -902\n          }'
     '\n        ]\n      },\n      "PLUGIN_HOSTD_PROTOCOL_DAEMON_VERBS": {',
     "verbs_declared", "verbs"),
    ("the daemon reads another word than the one the domain host declares for the worker's xruns", "include/plugin-hostd-protocol/surface.h",
     '#define PHD_EVENT_XRUNS                   "xruns"', '#define PHD_EVENT_XRUNS                   "xrun"',
     "verbs_declared", "verbs"),
    ("the handler of a declared verb is deleted", "src/verbs.c",
     "    if (!strcmp(verb, OMX_VERB_CHAIN_GET))\n    {\n        int id;\n\n"
     "        return ntok == 2 && number(tok[1], &id) ? sup_chain_get(id) : sup_resp(ERR_INVALID_OPERATION);\n    }\n",
     "", "verbs_declared", "verbs"),
    ("the daemon answers a verb no declaration holds", "src/verbs.c",
     "    if (!strcmp(verb, OMX_VERB_WORKER_LIST))\n",
     '    if (!strcmp(verb, "verb_sabotage"))\n        return sup_resp(SUCCESS);\n'
     "    if (!strcmp(verb, OMX_VERB_WORKER_LIST))\n", "verbs_declared", "verbs"),
    ("the daemon answers property_set with a code it does not declare", "src/verbs.c",
     "    for (size_t n = 0; n < sizeof(g_instance_info_verbs) / sizeof(g_instance_info_verbs[0]); n++)\n",
     "    if (!strcmp(verb, OMX_VERB_PROPERTY_SET))\n        return sup_resp(OMX_REPLY_PLUGIN_HOSTD_NO_SUCH_CHAIN_RESP);\n"
     "    for (size_t n = 0; n < sizeof(g_instance_info_verbs) / sizeof(g_instance_info_verbs[0]); n++)\n",
     "verbs_declared", "verbs"),
    ("a declared verb is typed by hand in the daemon", "src/verbs.c",
     "if (!strcmp(verb, OMX_VERB_CHAIN_GET))", 'if (!strcmp(verb, "chain_get"))', "verbs_contract", "verbs"),
    ('the history file is left readable by others', 'src/fsutil.c',
     '    if (!err && fsync(fd) != 0)\n',
     '    fchmod(fd, 0644);\n    if (!err && fsync(fd) != 0)\n',
     'the_history_file_is_mode_0600_in_a_private_directory_with_no_temporary_beside_it', "history"),
    ("the history's directories are made world readable", 'src/fsutil.c',
     'mkdir(path, 0700)',
     'mkdir(path, 0755)',
     'the_history_file_is_mode_0600_in_a_private_directory_with_no_temporary_beside_it', "history"),
    ('a line this version cannot read is dropped by the next save', 'src/history.c',
     '            held_add(line, n);\n        }\n        else if (rec_at(',
     '        }\n        else if (rec_at(',
     'a_line_outside_the_grammar_is_kept_verbatim_and_not_read', "history"),
    ('a second line of one binary is dropped by the next save', 'src/history.c',
     '            rec_free(&rec);\n            held_add(line, n);',
     '            rec_free(&rec);',
     'a_second_line_of_one_binary_and_class_is_kept_and_not_read', "history"),
    ('a negative count is read', 'src/history.c',
     "if (!*text || *text == '-' || ",
     "if (!*text || ",
     'a_line_outside_the_grammar_is_kept_verbatim_and_not_read', "history"),
    ('a decimal that is not a number is read', 'src/history.c',
     'if (*end || errno || !isfinite(v))',
     'if (*end || errno)',
     'a_line_outside_the_grammar_is_kept_verbatim_and_not_read', "history"),
    ('a key twice in one line is read', 'src/history.c',
     '(seen & (1u << key)) || ',
     '(seen & 0) || ',
     'a_line_outside_the_grammar_is_kept_verbatim_and_not_read', "history"),
    ('a digest that is not a digest is read', 'src/history.c',
     '!phd_pin_hex_valid(tok[2]))',
     '0)',
     'a_line_outside_the_grammar_is_kept_verbatim_and_not_read', "history"),
    ('a file of another version is read', 'src/history.c',
     'if (n != strlen(PHD_HISTORY_HEADER) || strncmp(line, PHD_HISTORY_HEADER, n))',
     'if (0)',
     'a_file_with_an_unknown_version_or_that_cannot_be_read_blocks_the_history_and_is_never_touched', "history"),
    ('a blocked history is cleared', 'src/history.c',
     '    if (!g_started || g_blocked)\n        return -1;',
     '    if (!g_started)\n        return -1;',
     'a_file_with_an_unknown_version_or_that_cannot_be_read_blocks_the_history_and_is_never_touched', "history"),
    ("the file's header is not written", 'src/history.c',
     '    fprintf(mem, "%s\\n", PHD_HISTORY_HEADER);\n',
     '',
     'a_record_round_trips_through_its_file_value_for_value', "history"),
    ('the pss is written to two decimals', 'src/history.c',
     '"%c%s=%.1f"',
     '"%c%s=%.2f"',
     'a_record_round_trips_through_its_file_value_for_value', "history"),
    ('a restart of a plugin alone is counted', 'src/history.c',
     'history_rec_t *r = grouped ? rec_get(uri, digest) : NULL;',
     'history_rec_t *r = ((void)grouped, rec_get(uri, digest));',
     'a_record_round_trips_through_its_file_value_for_value', "history"),
    ('the cpu estimate moves up and down by one half', 'src/history.c',
     '0.95 * step : -0.05 * step',
     '0.5 * step : -0.5 * step',
     'windows_fold_alone_and_in_a_group_into_their_own_fields', "history"),
    ("a group's window is folded into the plugin's own cpu", 'src/history.c',
     '    if (grouped)\n    {\n        r->windows_grouped++;',
     '    if (!grouped)\n    {\n        r->windows_grouped++;',
     'windows_fold_alone_and_in_a_group_into_their_own_fields', "history"),
    ('a line end or a quote in a uri makes a record', 'src/history.c',
     ' || strpbrk(uri, "\\r\\n\\"")',
     '',
     'a_key_that_is_not_a_plugin_binary_makes_no_record', "history"),
    ('a digest that is not one makes a record', 'src/history.c',
     '|| !phd_pin_hex_valid(digest) ',
     '',
     'a_key_that_is_not_a_plugin_binary_makes_no_record', "history"),
    ('a crash 30 days old no longer counts', 'src/history.c',
     'now - last <= (long long)PHD_HISTORY_KEEP_DAYS',
     'now - last < (long long)PHD_HISTORY_KEEP_DAYS',
     'the_summary_marks_crashes_and_raised_xruns_at_the_declared_margins', "history"),
    ('the xrun margin is not strict', 'src/history.c',
     'return 100 * xg * ws > 100 * xs * wg',
     'return 100 * xg * ws >= 100 * xs * wg',
     'the_summary_marks_crashes_and_raised_xruns_at_the_declared_margins', "history"),
    ('thirty windows are too few', 'src/history.c',
     'if (wg < PHD_HISTORY_MIN_WINDOWS)',
     'if (wg <= PHD_HISTORY_MIN_WINDOWS)',
     'the_summary_marks_crashes_and_raised_xruns_at_the_declared_margins', "history"),
    ('the xrun floor of a plugin that never ran alone is not strict', 'src/history.c',
     'return 100 * xg > (long long)PHD_HISTORY_XRUN_MARGIN_PCT * wg;',
     'return 100 * xg >= (long long)PHD_HISTORY_XRUN_MARGIN_PCT * wg;',
     'the_summary_marks_crashes_and_raised_xruns_at_the_declared_margins', "history"),
    ("another host class's record is read as this one's", 'src/history.c',
     '            !strcmp(g_entry[n].rec.klass, klass))',
     '            klass != NULL)',
     'a_record_of_another_host_class_is_kept_and_never_read_as_this_ones', "history"),
    ('a clear leaves the lines it could not read', 'src/history.c',
     'g_entry[n].raw ? raw_names(g_entry[n].raw, uri) :',
     'g_entry[n].raw ? raw_names(g_entry[n].raw, "") :',
     'clear_removes_a_plugins_lines_of_every_binary_and_class_or_all_of_them_at_once', "history"),
    ('the history is saved at every tick', 'src/history.c',
     'if (g_dirty && now - g_saved_at >= g_save_s)',
     'if (g_dirty)',
     'the_history_is_saved_at_most_once_per_interval_and_at_quit', "history"),
    ('a failed save forgets the change', 'src/history.c',
     '    (void)arg;\n    if (err)\n        g_dirty = 1;\n',
     '    (void)arg;\n    (void)err;\n',
     'a_save_that_fails_leaves_the_old_file_whole_and_is_tried_again', "history"),
    ('the state home is not looked at', 'src/home.h',
     '    if (state)\n        made = snprintf(out, size, "%s/%s", state, name);',
     '    if (0)\n        made = snprintf(out, size, "%s/%s", state, name);',
     'the_default_path_is_the_xdg_state_home_then_home_and_history_file_overrides_both', "history"),
    ('history_file does not override', 'src/history.c',
     '    if (*configured)\n        snprintf(g_path, sizeof(g_path), "%s", configured);\n    else\n',
     '    if (0)\n        snprintf(g_path, sizeof(g_path), "%s", configured);\n    else\n',
     'the_default_path_is_the_xdg_state_home_then_home_and_history_file_overrides_both', "history"),
    ("the stat line's fields are counted from the first parenthesis", 'src/proc.c',
     "const char *p = strrchr(text, ')');",
     "const char *p = strchr(text, ')');",
     "proc_test", "proc"),
    ('utime is read from the field before it', 'src/proc.c',
     'if (field != 14 && field != 15)',
     'if (field != 13 && field != 14)',
     "proc_test", "proc"),
    ('Pss_Anon is taken for Pss', 'src/proc.c',
     'if (!strncmp(p, "Pss:", 4))',
     'if (!strncmp(p, "Pss", 3))',
     "proc_test", "proc"),
    ('a Pss that is not a number is taken for 0', 'src/proc.c',
     'if (end == p + 4 || v < 0 || strncmp(end, " kB", 3))',
     'if (v < 0 || strncmp(end, " kB", 3))',
     "proc_test", "proc"),
    ('CPU time is counted in ticks, not seconds', 'src/proc.c',
     '*seconds = (double)(u + s) / (double)hz;',
     '*seconds = (double)(u + s);',
     "proc_test", "proc"),
    # the packages the daemon does not start beside an older one of (#508)
    ("the daemon starts beside a package older than it needs", 'src/main.c',
     '    if ((opt = floors_check()) != 0)\n        return opt;\n',
     '    floors_check();\n',
     'a_package_older_than_the_daemon_needs_refuses_the_start_and_is_named'),
    ("an older version is not told from a newer one", 'src/floors.c',
     'rc = have < want;',
     'rc = 0;\n        if (have != want)\n            break;',
     'a_package_older_than_the_daemon_needs_refuses_the_start_and_is_named'),
    ("the exact floor is refused", 'src/floors.c',
     '    OMXC_POST(rc == 0 || rc == 1);\n    return rc;',
     '    return rc || (!*version && !*floor);',
     'the_exact_floor_of_every_package_starts_the_daemon_and_a_later_version_too'),
    ("a package that is not installed is passed over", 'src/floors.c',
     '        else if (!found[row][0])\n',
     '        else if (!found[row][0])\n            continue;\n        else if (0)\n',
     'a_package_that_is_not_installed_refuses_the_start_with_its_own_words'),
    ("versions that could not be compared are not mentioned", 'src/floors.c',
     '    if (m == MANAGERS)\n        fprintf(stderr, "plugin-hostd: no package',
     '    if (m == MANAGERS)\n        fprintf(fopen("/dev/null", "w"), "plugin-hostd: no package',
     'versions_no_package_manager_knows_are_said_not_to_be_compared'),
    ("a removed deb counts as installed", 'src/floors.c',
     '                !strcmp(status, "config-files") || !strcmp(status, "half-installed"))',
     '                !strcmp(status, "half-installed"))',
     'a_removed_deb_whose_settings_remain_is_not_installed'),
    # one walk of the LV2 path finds a new plugin's bundle and its data bundles (#422)
    ("the walk for a plugin's bundle keeps none of its data bundles", 'src/proc.c',
     '    if (data_whole)\n        preset_memo_keep(',
     '    if (0)\n        preset_memo_keep(',
     "proc_test", "proc"),
    ("a new plugin's add walks the LV2 path twice", 'src/proc.c',
     '    if (data_whole)\n        preset_memo_keep(',
     '    if (0)\n        preset_memo_keep(',
     'a_new_lv2_plugins_add_reads_each_manifest_of_its_path_once'),
    # the search lists (#212)
    ("the default LV2 list drops Zynthian's /usr/local multiarch folder", 'include/plugin-hostd-protocol/search_paths.h',
     '    ":/usr/local/lib/aarch64-linux-gnu/lv2" \\\n', '',
     "conf_test", "conf"),
    ("the default LV2 list loses the lib64 folders", 'include/plugin-hostd-protocol/search_paths.h',
     '    ":/usr/lib64/lv2" \\\n    ":/usr/local/lib64/lv2"\n', '    ""\n', "conf_test", "conf"),
    ("$CLAP_PATH stands in for the CLAP default", 'src/conf.c',
     'snprintf(conf->clap_path, sizeof(conf->clap_path), "%s:%s", env, PHD_DEFAULT_CLAP_PATH);',
     'snprintf(conf->clap_path, sizeof(conf->clap_path), "%s", env);', "conf_test", "conf"),
    ("lv2_extra is joined with no separator", 'src/conf.c', 'have ? ":" : "", conf->lv2_extra',
     '"", conf->lv2_extra', "conf_test", "conf"),
    ("the settings' invariant is not checked", "src/conf.c", "    OMXC_INVARIANT(terminated);\n    OMXC_POST(terminated);\n",
     "    (void)terminated;\n", "conf_test", "conf"),
    ("a word longer than its setting is taken", "src/conf.c", "    if (strlen(value) >= size)\n        return -1;\n    strcpy(dest, value);\n",
     "    snprintf(dest, size, \"%s\", value);\n", "conf_test", "conf"),
    ("an lv2_extra that does not fit is cut", "src/conf.c",
     "if (have + 1 + strlen(conf->lv2_extra) >= sizeof(conf->lv2_path))", "if (0)", "conf_test", "conf"),
    ("the daemon never merges lv2_extra", 'src/main.c',
     '    snprintf(lv2_path, sizeof(lv2_path), "%s", g_conf.lv2_path);\n    if (conf_merge_extra(&g_conf) != 0 || ',
     '    snprintf(lv2_path, sizeof(lv2_path), "%s", g_conf.lv2_path);\n    if (',
     "the LV2 list searched is lv2_path then lv2_extra", "searchpath"),
    ("the benchmark keeps a list of its own", 'bench/lib/bench.py', '    return _search_paths().search("lv2", env=True)',
     '    return ["/usr/lib/lv2", "/usr/lib64/lv2"]', "conf_test", "conf"),
    ("protocol.h writes the LV2 list again", 'include/plugin-hostd-protocol/surface.h', '#include <plugin-hostd-protocol/search_paths.h>',
     '#include <plugin-hostd-protocol/search_paths.h>\n#undef PHD_DEFAULT_LV2_PATH\n#define PHD_DEFAULT_LV2_PATH "/usr/lib/lv2:/usr/lib64/lv2"', "conf_test", "conf"),
    ('a machine of 8 cores is in the band of 9 to 16', 'src/machine.c',
     'ncpu <= 8 ?',
     'ncpu < 8 ?',
     "the_host_class_is_arch_cores_clock_with_the_contracts_bands_cut_where_the_contract_cuts_them", "history"),
    ('a clock of 2.5 GHz is in the band under it', 'src/machine.c',
     'khz < 2500000 ?',
     'khz <= 2500000 ?',
     "the_host_class_is_arch_cores_clock_with_the_contracts_bands_cut_where_the_contract_cuts_them", "history"),
    ('the class is cores/arch/clock', 'src/machine.c',
     'n = snprintf(out, size, "%s/%s/%s", u.machine, core, clock);',
     'n = snprintf(out, size, "%s/%s/%s", core, u.machine, clock);',
     "the_host_class_is_arch_cores_clock_with_the_contracts_bands_cut_where_the_contract_cuts_them", "history"),
    ('a class that does not fit is cut', 'src/machine.c',
     'return n > 0 && (size_t)n < size ? 0 : -1;',
     'return n > 0 ? 0 : -1;',
     "the_host_class_is_arch_cores_clock_with_the_contracts_bands_cut_where_the_contract_cuts_them", "history"),
    ('the first interval is over before it began', 'src/history.c',
     'if (g_saved_at < 0)\n        g_saved_at = now;',
     'if (g_saved_at < 0)\n        g_saved_at = now - g_save_s;',
     'the_history_is_saved_at_most_once_per_interval_and_at_quit', "history"),
    ('a plugin alone in a worker is counted as a group', 'src/supervisor.c',
     'int n, grouped = w->ninst >= 2;',
     'int n, grouped = w->ninst >= 1;',
     'a_pinned_plugin_leaves_a_record_of_its_windows_alone_and_in_a_group'),
    ('a window never closes', 'src/supervisor.c',
     '    if (now - w->hist_start_ms < window_ms)\n        return;',
     '    if (1)\n        return;',
     'a_pinned_plugin_leaves_a_record_of_its_windows_alone_and_in_a_group'),
    ('the Pss is taken for MiB when it is kB', 'src/supervisor.c',
     '(double)pss_kb / 1024.0',
     '(double)pss_kb',
     'a_pinned_plugin_leaves_a_record_of_its_windows_alone_and_in_a_group'),
    ('a file is written at no save', 'src/supervisor.c',
     '    history_tick(now / 1000);\n',
     '',
     'a_pinned_plugin_leaves_a_record_of_its_windows_alone_and_in_a_group'),
    ('the history is not written at quit', 'src/main.c',
     '    qualcost_finish();\n    history_finish();',
     '    qualcost_finish();',
     'the_history_is_written_when_the_daemon_quits_and_found_again_by_the_next_one'),
    ('a crash of a worker of its own is counted as a crash of a group', 'src/supervisor.c',
     'hist_crash(w->inst[0]->uri, 0);',
     'hist_crash(w->inst[0]->uri, 1);',
     'crashes_restarts_and_quarantines_are_counted_for_the_plugin_that_earned_them'),
    ('the culprit of a pool is counted as a crash alone', 'src/supervisor.c',
     'hist_crash(culprit->uri, w->ninst >= 2);',
     'hist_crash(culprit->uri, 0);',
     'crashes_restarts_and_quarantines_are_counted_for_the_plugin_that_earned_them'),
    ('the culprit is also counted as a restart', 'src/supervisor.c',
     '        if (members[n] != blamed)',
     '        if (1)',
     'crashes_restarts_and_quarantines_are_counted_for_the_plugin_that_earned_them'),
    ('the members of a group that went down are not counted', 'src/supervisor.c',
     '            hist_restart(members[n]->uri, 1);',
     '            ;',
     'crashes_restarts_and_quarantines_are_counted_for_the_plugin_that_earned_them'),
    ('a quarantine is not counted', 'src/supervisor.c',
     '        hist_quarantine(i->uri);\n    }\n    /* the culprit of a chain',
     '    }\n    /* the culprit of a chain',
     'crashes_restarts_and_quarantines_are_counted_for_the_plugin_that_earned_them'),
    ('a window of less than half counts at a death', 'src/supervisor.c',
     'if (now - w->hist_start_ms >= window_ms / 2 && proc_cpu_seconds(w->pid, &cpu) == 0)',
     'if (proc_cpu_seconds(w->pid, &cpu) == 0)',
     'a_worker_that_dies_after_half_a_window_still_counts_it_and_before_half_does_not'),
    ('a death does not close the window it ended', 'src/supervisor.c',
     '    hist_death(w, now);\n    wait_ms = w->pid > 0 && proc_leaving(w->pid) ? LEAVE_QUICK_MS : QUIET_EXIT_MS;',
     '    wait_ms = w->pid > 0 && proc_leaving(w->pid) ? LEAVE_QUICK_MS : QUIET_EXIT_MS;',
     'a_worker_that_dies_after_half_a_window_still_counts_it_and_before_half_does_not'),
    ('a window in which the members changed is counted', 'src/supervisor.c',
     'if (w->hist_pid != w->pid || w->hist_ninst != w->ninst)',
     'if (w->hist_pid != w->pid)',
     'a_window_in_which_the_members_of_a_worker_changed_is_not_counted'),
    ('history_window_s 0 keeps a history', 'src/main.c',
     '    if (conf->history_window_s <= 0)\n        return 0;\n    if (*conf->host_class)',
     '    if (*conf->host_class)',
     'with_history_window_s_zero_nothing_is_kept_and_a_plugin_runs_as_before'),
    ('a blocked history answers history_clear', 'src/supervisor.c',
     'history_clear(bare_uri) == 0 ? SUCCESS : ERR_INVALID_OPERATION',
     'SUCCESS',
     'a_history_file_of_another_version_is_neither_read_nor_overwritten_and_the_daemon_runs_on'),
    ('a blocked history does not say so', 'src/supervisor.c',
     '    if (!history_available())\n        return strdup("resp 0 " PHD_WORD_UNAVAILABLE);\n',
     '',
     'a_history_file_of_another_version_is_neither_read_nor_overwritten_and_the_daemon_runs_on'),
    ('the history is kept under the last file of the pin', 'src/pins.c',
     'memcpy(hex, p->digest[0], PHD_SHA256_HEX_LEN + 1);',
     'memcpy(hex, p->digest[p->nfiles - 1], PHD_SHA256_HEX_LEN + 1);',
     'an_lv2_plugins_record_is_under_the_first_file_its_pin_holds'),
    ('the lv2 prefix is part of the uri history_get is asked for', 'src/supervisor.c',
     '    format_of_uri(uri, &bare_uri);\n    if (!history_available())',
     '    bare_uri = uri;\n    if (!history_available())',
     'an_lv2_plugins_record_is_under_the_first_file_its_pin_holds'),
    ('a host class with white space is taken', 'src/conf.c',
     'if (strpbrk(conf->host_class, " \\t"))',
     'if (0)',
     'the_history_goes_to_the_xdg_state_home_by_default_and_to_the_machines_class_unless_host_class_says_otherwise'),
    ('history_clear of a uri does not strip the lv2 prefix', 'src/supervisor.c',
     '    if (strcmp(uri, PHD_WORD_ALL))\n        format_of_uri(uri, &bare_uri);\n',
     '',
     'an_lv2_plugins_record_is_under_the_first_file_its_pin_holds'),
    ('a refused pin is no reason to stay alone', 'src/planner.c',
     'if (m->pin == PLANNER_PIN_REFUSED)',
     'if (0 && m->pin == PLANNER_PIN_REFUSED)',
     'refused_leaves_the_member_alone', "planner"),
    ('no pin under strict shares', 'src/planner.c',
     'if (m->pin == PLANNER_PIN_NONE && !s->pins_first_use)',
     'if (0 && m->pin == PLANNER_PIN_NONE && !s->pins_first_use)',
     'no_pin_under_strict_leaves_the_member_alone', "planner"),
    ('a pin without a verdict shares under first-use', 'src/planner.c',
     'if ((m->pin == PLANNER_PIN_NONE || m->pin == PLANNER_PIN_NO_VERDICT) && s->pins_first_use)',
     'if (0 && (m->pin == PLANNER_PIN_NONE || m->pin == PLANNER_PIN_NO_VERDICT) && s->pins_first_use)',
     'no_verdict_leaves_the_member_alone', "planner"),
    ('a pin that is gone under first-use shares', 'src/planner.c',
     '(m->pin == PLANNER_PIN_NONE || m->pin == PLANNER_PIN_NO_VERDICT) && s->pins_first_use)',
     '(m->pin == PLANNER_PIN_NO_VERDICT) && s->pins_first_use)',
     'a_pin_that_is_gone_under_first_use_has_no_verdict', "planner"),
    ('a pin without a verdict is alone under strict as well', 'src/planner.c',
     'm->pin == PLANNER_PIN_NO_VERDICT) && s->pins_first_use)',
     'm->pin == PLANNER_PIN_NO_VERDICT))',
     'under_strict_a_pin_without_a_verdict_shares', "planner"),
    ('verdict isolated shares', 'src/planner.c',
     'if (m->pin == PLANNER_PIN_ISOLATED)',
     'if (0 && m->pin == PLANNER_PIN_ISOLATED)',
     'verdict_isolated_leaves_the_member_alone', "planner"),
    ('a format with no world shares', 'src/planner.c',
     'if (!m->world_ok)',
     'if (0)',
     'format_world_leaves_the_member_alone', "planner"),
    ('the world is judged before the verdict', 'src/planner.c',
     '        if (m->pin == PLANNER_PIN_ISOLATED)\n            return PLANNER_REASON_VERDICT_ISOLATED;\n        if (!m->world_ok)\n            return PLANNER_REASON_FORMAT_WORLD;',
     '        if (!m->world_ok)\n            return PLANNER_REASON_FORMAT_WORLD;\n        if (m->pin == PLANNER_PIN_ISOLATED)\n            return PLANNER_REASON_VERDICT_ISOLATED;',
     'the_first_rule_that_matches_decides', "planner"),
    ('the pins are read without require_pins', 'src/planner.c',
     '    if (s->require_pins)\n    {',
     '    if (1)\n    {',
     'without_require_pins_no_pin_is_read', "planner"),
    ('a member over the cost limit shares', 'src/planner.c',
     '        return PLANNER_REASON_COST_OVER;',
     '        return PLANNER_REASON_NONE;',
     'cost_over_leaves_the_member_alone', "planner"),
    ('a cost at the limit is over it', 'src/planner.c',
     'member_cost(m) > s->group_cost_max',
     'member_cost(m) >= s->group_cost_max',
     'a_cost_at_the_limit_is_not_over', "planner"),
    ("a program that runs no chain of the others' joins the segment", 'src/planner.c',
     'if (strcmp(m[first].klass, m[k].klass))',
     'if (0)',
     'format_mixed_starts_a_new_segment', "planner"),
    ('a full segment takes another member', 'src/planner.c',
     'else if (s->group_max > 0 && open >= s->group_max)',
     'else if (0)',
     'group_full_starts_a_new_segment', "planner"),
    ('group_max 0 is a limit of 0', 'src/planner.c',
     'else if (s->group_max > 0 && open >= s->group_max)',
     'else if (open >= s->group_max)',
     'group_max_zero_is_no_limit', "planner"),
    ('a segment over its cost takes another member', 'src/planner.c',
     'else if (s->group_cost_max > 0 && sum + own > s->group_cost_max)',
     'else if (s->group_cost_max > 0 && sum + own > s->group_cost_max * 1e9)',
     'group_cost_starts_a_new_segment', "planner"),
    ('a segment exactly at its cost limit is full', 'src/planner.c',
     'sum + own > s->group_cost_max',
     'sum + own >= s->group_cost_max',
     'the_costs_of_a_segment_add_up', "planner"),
    ('the costs of a segment do not add', 'src/planner.c',
     '                open++;\n                sum += own;',
     '                open++;\n                sum += 0 * own;',
     'the_costs_of_a_segment_add_up', "planner"),
    ('a member of unknown cost counts for nothing', 'src/planner.c',
     'double own = cost == PLANNER_COST_UNKNOWN ? assumed_cost(m, first, open) : cost;',
     'double own = cost == PLANNER_COST_UNKNOWN ? 0 * assumed_cost(m, first, open) : cost;',
     'a_member_of_unknown_cost_counts_as_the_median_of_its_segment', "planner"),
    ('the median of an odd number is the first', 'src/planner.c',
     'return n % 2 ? known[n / 2] :',
     'return n % 2 ? known[0] :',
     'a_member_of_unknown_cost_counts_as_the_median_of_its_segment', "planner"),
    ('the median of an even number is the upper middle', 'src/planner.c',
     '(known[n / 2 - 1] + known[n / 2]) / 2',
     'known[n / 2]',
     'the_median_of_an_even_number_is_the_mean_of_the_middle_two', "planner"),
    ('cost-assumed is never said', 'src/planner.c',
     'out->reason[j] = PLANNER_REASON_COST_ASSUMED;',
     'out->reason[j] = PLANNER_REASON_NONE;',
     'cost_assumed_is_said_of_a_member_that_joined_on_an_assumption', "planner"),
    ('a sibling joins the open segment', 'src/planner.c',
     'if (k > 0 && planner_sibling(&m[k]))',
     'if (0 && k > 0 && planner_sibling(&m[k]))',
     'siblings_never_share_a_segment_property', "planner"),
    ('no member is a sibling', 'src/planner.c',
     'return m->sibling != 0;',
     'return 0 * m->sibling;',
     'parallel_members_are_never_chained', "planner"),
    ('a client with crash history is packed', 'src/planner.c',
     '    return c->pinned || c->isolated || c->crashed;',
     '    return c->pinned || c->isolated;',
     'pack_a_client_with_crash_history_is_alone', "planner"),
    ('the packer reads no ceiling', 'src/planner.c',
     'if (strcmp(first->klass, x->klass) || held >= s->chains_ceiling)',
     'if (strcmp(first->klass, x->klass) || held < 0)',
     'pack_24_strip_channels_take_3_workers_never_1', "planner"),
    ('the packer mixes classes', 'src/planner.c',
     'if (strcmp(first->klass, x->klass) || held >= s->chains_ceiling)',
     'if (held >= s->chains_ceiling)',
     'pack_never_mixes_classes', "planner"),
    ('the packer reads no type set', 'src/planner.c',
     '    if (t)\n        return t < 0;',
     '    if (t && 0)\n        return t < 0;',
     'pack_one_type_set_per_worker_when_each_fills_one', "planner"),
    ('the packer reads no cost limit', 'src/planner.c',
     'if (s->worker_cost_max > 0 && cost + pack_cost(x) > s->worker_cost_max)',
     'if (s->worker_cost_max > 0 && cost < 0 && pack_cost(x) > s->worker_cost_max)',
     'pack_the_cost_limit_opens_a_worker', "planner"),
    ('no-neighbour is never said', 'src/planner.c',
     'out->reason[j] = PLANNER_REASON_NO_NEIGHBOUR;',
     'out->reason[j] = PLANNER_REASON_NONE;',
     'no_neighbour_is_said_of_a_member_alone_for_the_members_around_it', "planner"),
    ('group-full is judged before format-mixed', 'src/planner.c',
     'if (strcmp(m[first].klass, m[k].klass))\n                r = PLANNER_REASON_FORMAT_MIXED;\n            else if (s->group_max > 0 && open >= s->group_max)\n                r = PLANNER_REASON_GROUP_FULL;',
     'if (s->group_max > 0 && open >= s->group_max)\n                r = PLANNER_REASON_GROUP_FULL;\n            else if (strcmp(m[first].klass, m[k].klass))\n                r = PLANNER_REASON_FORMAT_MIXED;',
     'format_mixed_comes_before_group_full_and_group_cost', "planner"),
    ('a plan of too many members is planned', 'src/planner.c',
     'if (n < 1 || n > PLANNER_MEMBERS_MAX)',
     'if (n < 1)',
     'a_plan_of_no_member_or_too_many_is_refused', "planner"),
    ('the planner remembers what it planned before', 'src/planner.c',
     'sum + own > s->group_cost_max',
     'sum + own > s->group_cost_max - ({ static double drift; drift += 0.02; drift; })',
     'the_same_members_give_the_same_bytes', "planner"),
    ('the segments are joined by commas', 'src/planner.c',
     '            put(buf, size, &used, ";");',
     '            put(buf, size, &used, ",");',
     'the_text_of_a_plan_is_the_one_the_bench_parses', "planner"),
    ('no reason is the empty text', 'src/planner.c',
     '        put(buf, size, &used, PHD_WORD_NONE);',
     '        put(buf, size, &used, "");',
     'no_reason_is_a_dash', "planner"),
    ('a refused plan is told another way', 'src/planner.c',
     '"%s%d:%s:%d"',
     '"%s%d:%s=%d"',
     'a_refused_plan_gives_every_member_the_refusal', "planner"),
    ('the reasons are not the declared words', 'src/planner.c',
     'const char *planner_reason_word(int reason)\n{',
     'const char *planner_reason_word(int reason)\n{\n    if (reason == PLANNER_REASON_NO_PIN)\n        return "no_pin";',
     'the_reasons_are_the_words_of_the_declaration', "planner"),
    ('a plugin the history marks crashed shares', 'src/planner.c',
     '    if (m->history->crashed)\n',
     '    if (0 && m->history->crashed)\n',
     'history_crashed_leaves_the_member_alone', "planner"),
    ('a plugin the history marks as raising xruns shares', 'src/planner.c',
     '    if (m->history->raises_xruns)\n',
     '    if (0 && m->history->raises_xruns)\n',
     'history_xruns_leaves_the_member_alone', "planner"),
    ('xruns are said before a crash', 'src/planner.c',
     '    if (m->history->crashed)\n        return PLANNER_REASON_HISTORY_CRASHED;\n    if (m->history->raises_xruns)\n        return PLANNER_REASON_HISTORY_XRUNS;\n',
     '    if (m->history->raises_xruns)\n        return PLANNER_REASON_HISTORY_XRUNS;\n    if (m->history->crashed)\n        return PLANNER_REASON_HISTORY_CRASHED;\n',
     'history_crashed_comes_before_history_xruns', "planner"),
    ('the history is judged before the pin', 'src/planner.c',
     '    int r;\n\n    if (s->require_pins)\n    {\n',
     '    int r = history_reason(m);\n\n    if (r != PLANNER_REASON_NONE)\n        return r;\n    if (s->require_pins)\n    {\n',
     'the_pin_rules_come_before_the_history_rules', "planner"),
    ('the cost is judged before the history', 'src/planner.c',
     '    r = history_reason(m);\n    if (r != PLANNER_REASON_NONE)\n        return r;\n    if (s->group_cost_max > 0 && member_cost(m) != PLANNER_COST_UNKNOWN && member_cost(m) > s->group_cost_max)\n        return PLANNER_REASON_COST_OVER;\n',
     '    if (s->group_cost_max > 0 && member_cost(m) != PLANNER_COST_UNKNOWN && member_cost(m) > s->group_cost_max)\n        return PLANNER_REASON_COST_OVER;\n    r = history_reason(m);\n    if (r != PLANNER_REASON_NONE)\n        return r;\n',
     'the_history_rules_come_before_cost_over', "planner"),
    ('the history is read only while pins are', 'src/planner.c',
     '    r = history_reason(m);\n    if (r != PLANNER_REASON_NONE)\n        return r;\n    if (s->group_cost_max',
     '    r = s->require_pins ? history_reason(m) : PLANNER_REASON_NONE;\n    if (r != PLANNER_REASON_NONE)\n        return r;\n    if (s->group_cost_max',
     'the_history_is_read_without_require_pins', "planner"),
    ('the solo cost is not read', 'src/planner.c',
     '    if (m->history && m->history->cpu_p95_solo > cost)\n',
     '    if (0 && m->history && m->history->cpu_p95_solo > cost)\n',
     'a_member_costs_the_larger_of_its_qualified_cost_and_its_solo_cost', "planner"),
    ('the solo cost replaces the qualified one when it is smaller', 'src/planner.c',
     '    if (m->history && m->history->cpu_p95_solo > cost)\n',
     '    if (m->history && m->history->cpu_p95_solo != cost)\n',
     'a_member_costs_the_larger_of_its_qualified_cost_and_its_solo_cost', "planner"),
    ('the median is made of the qualified costs only', 'src/planner.c',
     '        if (member_cost(&m[k]) != PLANNER_COST_UNKNOWN)\n        {\n            for (j = n++; j > 0 && known[j - 1] > member_cost(&m[k]); j--)\n                known[j] = known[j - 1];\n            known[j] = member_cost(&m[k]);',
     '        if (m[k].cost != PLANNER_COST_UNKNOWN)\n        {\n            for (j = n++; j > 0 && known[j - 1] > m[k].cost; j--)\n                known[j] = known[j - 1];\n            known[j] = m[k].cost;',
     'the_solo_cost_of_a_member_enters_the_median_of_the_unknown_ones', "planner"),
    ('history-unavailable is never said', 'src/planner.c',
     '            if (s->history_unavailable)\n',
     '            if (0 && s->history_unavailable)\n',
     'history_unavailable_is_said_of_every_member_with_nothing_harder_to_say', "planner"),
    ('history-unavailable is not said of a member alone', 'src/planner.c',
     '            if (s->history_unavailable)\n',
     '            if (s->history_unavailable && len > 1)\n',
     'history_unavailable_is_said_of_every_member_with_nothing_harder_to_say', "planner"),
    ('history-unavailable is said over the harder reasons', 'src/planner.c',
     '            if (out->reason[j] != PLANNER_REASON_NONE)\n                continue;\n',
     '            if (out->reason[j] != PLANNER_REASON_NONE && !s->history_unavailable)\n                continue;\n',
     'history_unavailable_is_said_of_every_member_with_nothing_harder_to_say', "planner"),
    ('a quarantine is no crash to the planner', 'src/supervisor.c',
     '    if (quarantined)\n    {\n        h->crashed = 1;',
     '    if (0 && quarantined)\n    {\n        h->crashed = 1;',
     'a_member_that_is_quarantined_leaves_its_plan_alone_and_the_segments_that_did_not_change_keep_their_workers'),
    ('the crash the history holds is not read', 'src/supervisor.c',
     '        h->crashed = history_crashed(r, utc_now());',
     '        h->crashed = 0;',
     'a_plugin_the_history_marks_crashed_stays_alone_for_30_days_and_says_so'),
    ('the xruns the history holds are not read', 'src/supervisor.c',
     '        h->raises_xruns = history_raises_xruns(r);',
     '        h->raises_xruns = 0;',
     'a_plugin_the_history_marks_as_raising_xruns_stays_alone_and_says_so'),
    ('the solo cpu is read as a fraction a hundred times too large', 'src/supervisor.c',
     'h->cpu_p95_solo = r->cpu_p95_solo / 100.0;',
     'h->cpu_p95_solo = r->cpu_p95_solo;',
     'the_solo_cost_the_history_holds_is_the_cost_when_it_is_larger_than_the_qualified_one'),
    ('a plugin that never ran alone has a solo cost', 'src/supervisor.c',
     '        if (r->windows_solo > 0)\n',
     '        if (1)\n',
     'the_solo_cost_the_history_holds_is_the_cost_when_it_is_larger_than_the_qualified_one'),
    ('a history that is blocked or off is not said to be', 'src/supervisor.c',
     '    s->history_unavailable = !history_available();',
     '    s->history_unavailable = 0;',
     'a_history_that_cannot_be_read_or_is_off_plans_as_without_one_and_says_so'),
    ('a quarantine does not make the plan again', 'src/supervisor.c',
     '        plans_replan_for(i->id);\n        hist_quarantine(i->uri);\n',
     '        hist_quarantine(i->uri);\n',
     'a_member_that_is_quarantined_leaves_its_plan_alone_and_the_segments_that_did_not_change_keep_their_workers'),
    ('a quarantine that is cleared does not make the plan again', 'src/supervisor.c',
     '    if (meta_of(id)->quarantined)\n        plans_replan_for(id);\n',
     '',
     'a_member_that_is_quarantined_leaves_its_plan_alone_and_the_segments_that_did_not_change_keep_their_workers'),
    ('every quarantine cleared at once does not make the plan again', 'src/supervisor.c',
     '            if (g_meta[id].quarantined)\n                plans_replan_for(id);\n',
     '',
     'a_member_that_is_quarantined_leaves_its_plan_alone_and_the_segments_that_did_not_change_keep_their_workers'),
    ('the plan that is made again does not keep a segment that did not change: it runs on under its old place', 'src/supervisor.c',
     '            if (!kept[j] && was[j]->n == pp->seg_len[k]',
     '            if (0 && !kept[j] && was[j]->n == pp->seg_len[k]',
     'a_plan_made_again_for_a_quarantine_keeps_a_segment_that_did_not_change_in_its_worker_under_its_new_place'),
    ('a segment that did not change is not gathered again', 'src/supervisor.c',
     '        if (at[k] && !formed[k] && !chain_whole(at[k]) && !split_running(at[k]))',
     '        if (0 && at[k] && !formed[k] && !chain_whole(at[k]) && !split_running(at[k]))',
     'a_plan_over_a_split_group_whose_members_are_down_gathers_it_again_in_the_segment_it_kept'),
    ('the regroup timer is never armed', 'src/supervisor.c',
     '                    plans_regroup(w->inst[n]->id, now, 1);',
     '                    plans_regroup(w->inst[n]->id, now, 0);',
     'a_group_split_by_a_death_with_no_culprit_is_planned_again_after_history_regroup_s_and_logged_not_moved'),
    ('the regroup timer never fires', 'src/supervisor.c',
     '(g_plan[n]->regroup_ms && now >= g_plan[n]->regroup_ms)',
     '(0 && g_plan[n]->regroup_ms && now >= g_plan[n]->regroup_ms)',
     'a_group_split_by_a_death_with_no_culprit_is_planned_again_after_history_regroup_s_and_logged_not_moved'),
    ('the regroup timer fires at once', 'src/supervisor.c',
     'now >= g_plan[n]->regroup_ms',
     '1',
     'a_group_split_by_a_death_with_no_culprit_is_planned_again_after_history_regroup_s_and_logged_not_moved'),
    ('another death does not put the regroup off', 'src/supervisor.c',
     '(arm || g_plan[n]->regroup_ms)',
     '(arm)',
     'another_death_of_a_member_puts_the_regroup_off_by_another_history_regroup_s'),
    ('history_regroup_s 0 regroups at once', 'src/supervisor.c',
     '    if (g_conf.history_regroup_s <= 0)\n        return;\n    for (n = 0; n < g_plan_top',
     '    for (n = 0; n < g_plan_top',
     'history_regroup_s_zero_leaves_a_split_group_apart_and_a_plan_over_its_running_members_moves_nothing'),
    ("a bundle's own file:// IRI is matched as written, not decoded", "src/lv2.c",
     "phd_pin_path_decode(iri, decoded, sizeof(decoded)) == 0 &&",
     "snprintf(decoded, sizeof(decoded), \"%s\", iri) >= 0 &&",
     "a bundle directory with a space: its own file:// IRI names a file of the bundle", "pinfiles"),
    ("--search-path does not know the file set a key: a file value is named env or default", "src/conf.c",
     "        conf->from_file[CONF_STRING_##name] = 1; \\\n", "        ; \\\n",
     "the file is over LV2_PATH, named file", "searchpath"),
    ("--search-path prints lv2_path as the LV2 list searched, without lv2_extra", "src/main.c",
     "    print_list(lv2->declared(conf));", "    print_list(lv2_path);",
     "the LV2 list searched is lv2_path then lv2_extra", "searchpath"),
    ("--search-path leaves ~ as written", "src/home.h",
     "    if (home_is_tilde(entry, n) && home)\n",
     "    if (0)\n",
     "the default CLAP list has ~ expanded", "searchpath"),
    ("a record's id is matched in its own spelling only", "src/qualcost.c",
     "    if (phd_pin_path_decode(id, out, size) != 0)\n", "    if (1)\n",
     "a_percent_encoded_iri_finds_the_record_of_its_decoded_spelling", "qualcost"),
    ('the store is opened for every read', 'src/qualcost.c',
     'pqdb *kept = pqdb_changed(g_store) ? NULL : g_store;',
     'pqdb *kept = NULL;',
     'the_store_kept_is_opened_again_only_when_its_file_changed', "qualcost"),
    ('a store whose file changed is still the one kept', 'src/qualcost.c',
     'pqdb *kept = pqdb_changed(g_store) ? NULL : g_store;',
     'pqdb *kept = g_store;',
     'the_store_kept_is_opened_again_only_when_its_file_changed', "qualcost"),
    ('the daemon opens the store for every read', 'src/qualcost.c',
     'pqdb *kept = pqdb_changed(g_store) ? NULL : g_store;',
     'pqdb *kept = NULL;',
     'the_store_is_opened_once_for_every_read_and_again_only_when_its_file_changed'),
    ("the daemon reads a replaced store's old figures", 'src/qualcost.c',
     'pqdb *kept = pqdb_changed(g_store) ? NULL : g_store;',
     'pqdb *kept = g_store;',
     'the_store_is_opened_once_for_every_read_and_again_only_when_its_file_changed'),
    ('the rate is not read', 'src/qualcost.c',
     '    q.rate = rate;',
     '    q.rate = ((void)rate, -1);',
     'a_rate_or_quantum_the_store_lacks_is_unknown', "qualcost"),
    ('the quantum is not read', 'src/qualcost.c',
     '    q.quantum = quantum;',
     '    q.quantum = ((void)quantum, -1);',
     'a_rate_or_quantum_the_store_lacks_is_unknown', "qualcost"),
    ('the first record of a plugin stands', 'src/qualcost.c',
     'if (fraction > c->best)',
     'if (c->best < 0)',
     'the_larger_of_two_records_of_one_plugin_stands', "qualcost"),
    ('the plugin is not asked for', 'src/qualcost.c',
     '    q.quantum = quantum;\n    q.uri = id;\n',
     '    q.quantum = quantum;\n    q.uri = NULL;\n',
     'a_plugin_the_store_does_not_name_has_no_figure', "qualcost"),
    ('an encoded IRI is not asked for in its decoded spelling', 'src/qualcost.c',
     '        return status;\n    decode(id, plain, sizeof(plain));\n    if (strcmp(plain, id))',
     '        return status;\n    decode(id, plain, sizeof(plain));\n    if (0)',
     'a_percent_encoded_iri_finds_the_record_of_its_decoded_spelling', "qualcost"),
    ('the fraction is nanoseconds over a second', 'src/qualcost.c',
     'fraction = r->cost_p_ns * r->rate / 1e9;',
     'fraction = r->cost_p_ns / 1e9;',
     'the_figure_is_the_p95_at_the_rate_and_quantum_as_a_fraction_of_a_core', "qualcost"),
    ('the cell keeps the first median, not the largest', 'src/qualcost.c',
     'if (!c->found || r->cost_median_ns > c->cell.median_ns)',
     'if (!c->found)',
     'the_larger_of_each_figure_of_two_records_stands', "qualcost"),
    ('the memory keeps the first figure, not the largest', 'src/qualcost.c',
     'if (!c->found || r->mem_first_kb > c->memory.first_kb)',
     'if (!c->found)',
     'the_larger_of_each_figure_of_two_records_stands', "qualcost"),
    ('a plugin the points of which are not this rate is no record', 'src/qualcost.c',
     '    return named ? QUALCOST_CELL_NO_POINT : QUALCOST_CELL_NO_RECORD;',
     '    return QUALCOST_CELL_NO_RECORD;',
     'a_point_without_a_latency_or_at_another_rate_is_no_cell', "qualcost"),
    ('the scope is the user\'s as root and the system\'s otherwise', 'src/qualcost.c',
     '    return geteuid() == 0 ? PQDB_SCOPE_SYSTEM : PQDB_SCOPE_USER;',
     '    return geteuid() != 0 ? PQDB_SCOPE_SYSTEM : PQDB_SCOPE_USER;',
     'the_scope_is_the_system_s_as_root_and_the_user_s_otherwise', "qualcost"),
    ('the production daemon is built with the test seam of the qualification store', 'src/main.c',
     '#ifndef VERSION', '#define OMX_QUALIFICATION_TEST_STORE\n#ifndef VERSION',
     'no_test_seam', "seam"),
    ('a query starts zeroed, which matches nothing', 'src/qualcost.c',
     '    pqdb_query q = PQDB_QUERY_ANY; /* a zeroed', '    pqdb_query q = { 0 }; /* a zeroed',
     'the_reader_names_no_record_directory_variable_or_test_entry', "qualcost"),
    ('the reader names the old directory of record files again', 'src/qualcost.c',
     '    pqdb_error err = { NULL, "" };',
     '    pqdb_error err = { NULL, "" };\n    (void)"qualification_dir";',
     'the_reader_names_no_record_directory_variable_or_test_entry', "qualcost"),
    ('what instances share is counted for each of them', 'src/supervisor.c',
     'kb += shared ? mem.per_instance_kb : mem.first_kb;', 'kb += mem.first_kb;',
     'an_estimate_says_what_is_held_what_the_members_add_with_what_they_share_counted_once_and_the_budget'),
    ('a member with no RAM figure is read as 0', 'src/supervisor.c',
     '                (*unknown)++;\n', '',
     'an_estimate_says_what_is_held_what_the_members_add_with_what_they_share_counted_once_and_the_budget'),
    ('no member with a RAM figure answers 0', 'src/supervisor.c',
     '    if (ram_unknown == n)\n', '    if (0)\n',
     'an_estimate_says_what_is_held_what_the_members_add_with_what_they_share_counted_once_and_the_budget'),
    ('the host makes no insert verdict: every estimate recommends', 'src/supervisor.c',
     '    estimate_verdict(codes, n, cpu_pct, ram_used, ram_added, ram_unknown, &verdict, &reason);',
     '    verdict = PHD_ESTIMATE_VERDICT_RECOMMEND, reason = PHD_ESTIMATE_REASON_WITHIN;',
     'the_insert_verdict_refuses_a_candidate_that_names_no_plugin_installed_here'),
    ('the insert verdict weighs no CPU', 'src/supervisor.c',
     '    if (cpu_pct > PHD_ESTIMATE_CPU_CEILING)', '    if (0)',
     'the_insert_verdict_warns_when_the_cpu_is_over_the_ceiling_of_one_core'),
    ('the insert verdict warns at the CPU ceiling itself', 'src/supervisor.c',
     '    if (cpu_pct > PHD_ESTIMATE_CPU_CEILING)', '    if (cpu_pct >= PHD_ESTIMATE_CPU_CEILING)',
     'the_insert_verdict_is_within_at_the_cpu_ceiling_itself'),
    ('the insert verdict judges the CPU on the word the reply rounds it to', 'src/supervisor.c',
     '    estimate_verdict(codes, n, cpu_pct, ram_used,', '    estimate_verdict(codes, n, strtod(cpu_word, NULL), ram_used,',
     'the_insert_verdict_judges_the_cpu_figure_and_not_the_word_the_reply_rounds_it_to'),
    ('the insert verdict weighs no memory budget', 'src/supervisor.c',
     'ram_used + ram_added > budget)', 'ram_used + ram_added > budget && 0)',
     'the_insert_verdict_warns_when_the_memory_used_and_added_is_over_the_budget'),
    ('the insert verdict reads no missing memory figure', 'src/supervisor.c',
     '(ram_unknown > 0 || ram_used < 0)', '(0)',
     'the_insert_verdict_warns_when_a_memory_figure_is_missing'),
    ('the candidate with no record is judged as measured', 'src/supervisor.c',
     '    *reason = estimate_code_reason(codes[n - 1]);', '    *reason = NULL;',
     'the_insert_verdict_is_not_measured_for_a_candidate_with_no_record'),
    ('the candidate with no cell is not measured as one with no record', 'src/supervisor.c',
     '        return PHD_ESTIMATE_REASON_NO_CELL;', '        return PHD_ESTIMATE_REASON_NO_RECORD;',
     'the_insert_verdict_is_not_measured_for_a_candidate_with_no_cell_at_the_rate'),
    ('another member with no figure is not named', 'src/supervisor.c',
     '        for (k = 0; k < n - 1 && !*reason; k++)', '        for (k = 0; k < 0 && !*reason; k++)',
     'the_insert_verdict_warns_with_the_code_of_another_member_that_has_no_figure'),
    ('the reply drops the verdict', 'src/supervisor.c',
     '"resp 0 %.0f %s %s %d %d %s %s %s %s %d %s %s"', '"resp 0 %.0f %s %s %d %d %s %s %s %s %d %s%.0s"',
     'the_insert_verdict_golden_reply_of_a_candidate_within_every_budget'),
    ('the estimate keeps the last latency, not the sum', 'src/supervisor.c',
     '                latency += cell.latency_frames;',
     '                latency = cell.latency_frames;',
     'an_estimate_adds_up_the_latency_and_the_cpu_of_the_members_and_counts_the_workers_and_the_unknown'),
    ('the estimate keeps the last cost, not the sum', 'src/supervisor.c',
     '                median_ns += cell.median_ns;',
     '                median_ns = cell.median_ns;',
     'an_estimate_adds_up_the_latency_and_the_cpu_of_the_members_and_counts_the_workers_and_the_unknown'),
    ('the estimate counts a worker for every member', 'src/supervisor.c',
     '        workers = pp.nseg;',
     '        workers = planned;',
     'an_estimate_adds_up_the_latency_and_the_cpu_of_the_members_and_counts_the_workers_and_the_unknown'),
    ('the estimate names no member without a figure', 'src/supervisor.c',
     '        if (code)\n            put(&list, &lused, &lcap,',
     '        if (0)\n            put(&list, &lused, &lcap,',
     'an_estimate_adds_up_the_latency_and_the_cpu_of_the_members_and_counts_the_workers_and_the_unknown'),
    ('a member without a RAM figure counts as none', 'src/supervisor.c',
     '        if (bytes < 0)\n            ram_every = 0;\n',
     '        if (bytes < 0)\n            bytes = 0;\n',
     'an_estimate_adds_up_the_ram_of_the_members_only_when_every_one_has_a_figure'),
    ('an auto add reads no edge: a sibling joins the chain or spills own', 'src/supervisor.c',
     'int sibling = rack >= 0 && descriptors_source(fwd) == 1;',
     'int sibling = 0 * (rack >= 0 && descriptors_source(fwd) == 1);',
     'an_auto_add_puts_a_sibling_in_the_racks_pool_never_in_its_chain'),
    ('a plan reads no edge: siblings share a segment', 'src/supervisor.c',
     'm->sibling = descriptors_source(i->uri) == 1;',
     'm->sibling = 0 * descriptors_source(i->uri);',
     'plan_cuts_its_segments_at_a_sibling'),
    ('an instrument block is no source', 'src/describe.c',
     'source = jget(doc, DESCRIBE_KEY_INSTRUMENT) != NULL;',
     'source = 0 * (jget(doc, DESCRIBE_KEY_INSTRUMENT) != NULL);',
     'plan_cuts_its_segments_at_a_sibling'),
    ('a plugin with no main audio input is no source', 'src/describe.c',
     '        if (!source)\n            source = k == jcount(ports);',
     '        if (!source)\n            source = 0 * (k == jcount(ports));',
     'plan_cuts_its_segments_at_a_sibling'),
    ('a plan moves a member that runs: no member is running', 'src/supervisor.c',
     '    return i && i->w && (i->w->state == W_UP || i->w->state == W_STARTING);',
     '    return 0 * (i && i->w);',
     'a_plan_over_running_members_moves_no_worker_and_logs_what_it_would_move'),
    ('plan_get with no chain says the plan runs as planned', 'src/supervisor.c',
     'p->graph_segments ? p->graph_segments : p->segments) : planned,\n                runs);',
     'p->graph_segments ? p->graph_segments : p->segments) : planned,\n                p ? p->segments : planned);',
     'plan_get_with_no_chain_answers_every_plan_beside_what_runs'),
    ('plan_get with no chain is refused', 'src/verbs.c',
     '        if (ntok == 1)\n            return sup_plan_get_all();\n',
     '',
     'plan_get_with_no_chain_answers_every_plan_beside_what_runs'),
    ('an auto rack chain is never packed', 'src/supervisor.c',
     'else if (chain_id >= 0 && pack && (w = pack_worker(fmt, fwd, chain_id)) != NULL)',
     'else if (chain_id >= 0 && 0 && pack && (w = pack_worker(fmt, fwd, chain_id)) != NULL)',
     'auto_chains_of_several_racks_share_a_packed_worker_up_to_the_ceiling'),
    ('a packed worker is told its first chain only', 'src/supervisor.c',
     '        if (!chain_line(w, w->chains[k], line, sizeof(line)))',
     '        if (k > 0 || !chain_line(w, w->chains[k], line, sizeof(line)))',
     'auto_chains_of_several_racks_share_a_packed_worker_up_to_the_ceiling'),
    ("a chain line names the other chains' members", 'src/supervisor.c',
     '        if (!w->inst[n]->unreplayed && w->inst[n]->chain == c)\n        {',
     '        if (!w->inst[n]->unreplayed)\n        {',
     'auto_chains_of_several_racks_share_a_packed_worker_up_to_the_ceiling'),
    ("a rack's segments share a packed worker under one chain number", 'src/supervisor.c',
     'if (!chain_rows_together(w->fmt, fmt) || !pack_place(w) || worker_runs_id(w, chain_id) ||',
     'if (!chain_rows_together(w->fmt, fmt) || !pack_place(w) ||',
     'a_rack_longer_than_its_workers_chain_goes_on_in_a_next_segment'),
    ("a person's chain is packed", 'src/supervisor.c',
     'by == RACK_BY_AUTO && !strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN), seg);',
     '!strcmp(d.placed, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_CHAIN), seg);',
     'a_person_chain_runs_in_a_worker_of_its_own_never_packed'),
    ('a worker holding a crashed plugin admits others', 'src/planner.c',
     '    if (pack_alone(first) || pack_alone(x))\n        return 0;',
     '    if (pack_alone(x))\n        return 0;',
     'pack_admits_never_joins_a_worker_with_crash_history', "planner"),
    ('a packed worker running a plugin with crash history takes new chains', 'src/supervisor.c',
     '        c->crashed = pack_alone_uri(w->inst[n]->uri) || meta_of(w->inst[n]->id)->quarantined;',
     '        c->crashed = 0 * meta_of(w->inst[n]->id)->quarantined;',
     'a_crash_in_a_packed_worker_quarantines_its_member_and_the_next_add_of_it_runs_alone'),
    ('a packed worker that died with no culprit is split', 'src/supervisor.c',
     'else if (w->ninst > 1 && pack_place(w) && recent(w->deaths, &w->ndeaths, now) == 1)',
     'else if (0 && w->ninst > 1 && pack_place(w) && recent(w->deaths, &w->ndeaths, now) == 1)',
     'an_unattributed_crash_of_a_packed_worker_starts_the_pack_again_as_a_pack'),
    ('a pack that dies again with no culprit is never split', 'src/supervisor.c',
     'else if (w->ninst > 1 && pack_place(w) && recent(w->deaths, &w->ndeaths, now) == 1)',
     'else if (w->ninst > 1 && pack_place(w) && recent(w->deaths, &w->ndeaths, now) >= 1)',
     'an_unattributed_crash_of_a_packed_worker_starts_the_pack_again_as_a_pack'),
    ('the host-wide plan_get leaves out the racks auto placed', 'src/supervisor.c',
     'else if ((got = rack_plan(n, &planned, NULL, &runs)) == 0)',
     'else if ((got = 0 * rack_plan(n, &planned, NULL, &runs)) == 0)',
     'plan_get_lists_the_racks_auto_placed_and_answers_the_plan_of_one'),
    ('plan_get of a rack auto placed answers -532', 'src/supervisor.c',
     'if (!p && (got = rack_plan(id, &segments, &reasons, NULL)) == 0)',
     'if (!p && (got = 0 * rack_plan(id, &segments, &reasons, NULL)) == 0)',
     'plan_get_lists_the_racks_auto_placed_and_answers_the_plan_of_one'),
    ('a rack only a person placed is the planner\'s', 'src/supervisor.c',
     'autos |= !strcmp(r->m[k].request, OMX_PLUGIN_HOSTD_PROTOCOL_PLACEMENTS_AUTO);',
     'autos |= 1;',
     'plan_get_lists_the_racks_auto_placed_and_answers_the_plan_of_one'),
    ('a rack\'s planned segments never join a chain', 'src/supervisor.c',
     'k ? (prev->chain && prev->chain == i->chain ? "," : ";") : ""',
     'k ? (prev == i ? "," : ";") : ""',
     'plan_get_lists_the_racks_auto_placed_and_answers_the_plan_of_one'),
    ('a plan again forms every segment again', 'src/supervisor.c',
     'if (!kept[j] && was[j]->n == pp->seg_len[k]',
     'if (0 && !kept[j] && was[j]->n == pp->seg_len[k]',
     'a_plan_again_keeps_the_worker_of_a_segment_that_did_not_change_and_forms_the_ones_that_did'),
    ('a kept segment keeps the name of its old place', 'src/supervisor.c',
     '                    snprintf(at[k]->w->place, sizeof(at[k]->w->place), PHD_PLACE_CHAIN_PREFIX "%s", word);\n',
     '',
     'a_plan_that_keeps_a_segment_in_another_place_renames_its_worker_and_restarts_nothing'),
    ('a member the new plan leaves out stays in the worker of its old segment', 'src/supervisor.c',
     '                    if (c->w && i->w == c->w)\n                        to_own(i);\n                }\n            }\n            chain_free(c);',
     '                }\n            }\n            chain_free(c);',
     'a_member_a_new_plan_leaves_out_goes_from_the_worker_of_its_old_segment_to_one_of_its_own'),
    ("a member of another chain's plan is the plan's to place", 'src/supervisor.c',
     'if (i->chain && !(i->chain->planned && i->chain->id == id))',
     'if (0)',
     'a_plan_is_refused_for_what_chain_refuses_and_moves_nothing'),
    ("plan_clear leaves the members in the segment's worker", 'src/supervisor.c',
     '            if (c->w && i->w == c->w)\n                to_own(i);\n        }\n        chain_free(c);\n    }\n    /* the members that share',
     '        }\n        chain_free(c);\n    }\n    /* the members that share',
     'plan_clear_gives_every_member_a_worker_of_its_own_and_forgets_the_plan'),
    ('a changed plan is not announced', 'src/supervisor.c',
     '        event(PHD_EVENT_PLAN_REASON_FMT, id, p->reasons);',
     '        ;',
     'a_plan_forms_the_runs_that_may_share_and_leaves_the_member_that_may_not_in_a_worker_of_its_own'),
    ("a segment's worker is named for the plan alone", 'src/supervisor.c',
     '    chain_word(c, word, sizeof(word));\n    snprintf(place, sizeof(place), PHD_PLACE_CHAIN_PREFIX "%s", word);',
     '    chain_word(c, word, sizeof(word));\n    snprintf(place, sizeof(place), PHD_PLACE_CHAIN_PREFIX "%d", c->id);',
     'a_plan_forms_the_runs_that_may_share_and_leaves_the_member_that_may_not_in_a_worker_of_its_own'),
    ('a cost is never read from a record', 'src/supervisor.c',
     '? qualcost_read(g_qual, record_id(uri), g_conf.group_rate, g_conf.group_quantum)',
     '? PLANNER_COST_UNKNOWN',
     'the_cost_a_qualification_record_holds_decides_the_segments_and_a_missing_one_is_assumed'),
    ('group_cost_max is read as a fraction already', 'src/supervisor.c',
     's->group_cost_max = g_conf.group_cost_max / 100.0;',
     's->group_cost_max = g_conf.group_cost_max / 10.0;',
     'the_cost_a_qualification_record_holds_decides_the_segments_and_a_missing_one_is_assumed'),
    ('a CLAP plugin is found by its path in the records', 'src/supervisor.c',
     'return hash ? hash + 1 : uri;',
     'return uri;',
     'the_cost_a_qualification_record_holds_decides_the_segments_and_a_missing_one_is_assumed'),
    ('a verdict of isolated is read as none', 'src/supervisor.c',
     '    if (!strcmp(verdict, PHD_PIN_VERDICT_ISOLATED))\n        return PLANNER_PIN_ISOLATED;\n',
     '',
     'a_plan_forms_the_runs_that_may_share_and_leaves_the_member_that_may_not_in_a_worker_of_its_own'),
    ("two arms build in one directory", "tests/sabotage_pool.py", 'return os.path.join(work, "arm%04d" % index)',
     'return os.path.join(work, "arm")', "no_two_arms_share_a_tree", "pool"),
    ("an arm is printed when it is done, not in its place in the table", "tests/sabotage_pool.py",
     "        for arm, future in futures:\n            emit(arm, future.result())\n",
     "        from concurrent.futures import as_completed\n        done = {f: arm for arm, f in futures}\n"
     "        for future in as_completed(done):\n            emit(done[future], future.result())\n",
     "a_slow_arm_does_not_reorder_the_output", "pool"),
    ("the arms that start a jack server may start it together", "tests/sabotage_pool.py", "    if exclusive:\n", "    if False:\n",
     "an_exclusive_arm_never_runs_beside_another_exclusive_arm", "pool"),
    ("every job draws its ports from the same range", "tests/sabotage_pool.py", "str(PORT_BASE + slot * PORTS_PER_SLOT)",
     "str(PORT_BASE)", "arms_running_together_draw_their_ports_from_ranges_of_their_own", "pool"),
    ("the jobs are every core", "tests/sabotage_pool.py", "return max(1, min(cpus, 8))", "return max(1, cpus)",
     "the_number_of_jobs_is_the_cores_to_eight_or_what_is_asked", "pool"),
    ("a range of ports is ignored", "tests/harness.py", 'base = os.environ.get("PLUGIN_HOSTD_TEST_PORT_BASE")',
     'base = None', "a_port_pair_inside_a_range_comes_from_that_range", "pool"),
    ("a shard drops the arms dealt past the last one", "tests/sabotage_pool.py", "% n + 1)", "% (n + 1) + 1)",
     "the_shards_together_are_every_arm_once", "pool"),
    ("a malformed shard runs as a shard", "tests/sabotage_pool.py",
     "if not sep or not k.isdigit() or not n.isdigit() or not 1 <= int(k) <= int(n):", "if not sep:",
     "a_shard_is_k_of_n_or_refused", "pool"),
    # (the text is joined here, so that this line is not a second place it occurs)
    ("the last arm of the table is in no shard", "tests/sabotage.py", "if s " + "== k]",
     "if s == k and index != len(SABOTAGE) - 1]", "the_shards_of_the_real_table_are_the_table", "pool"),
    ("a filter no arm answers to is a run that caught everything", "tests/sabotage.py",
     'if all(' + 'selected(entry, index) == "" for', 'if False and all(selected(entry, index) == "" for',
     "a_filter_that_selects_no_arm_is_red", "pool"),
    # a timing proof reads the load (ruling 2026-11-11): tests/timing_load_test.py, with a fake load
    ("a loaded node is never seen: a timing miss fails there too", "tests/harness.py",
     "            if load > cores:\n", "            if False:\n", "on a loaded node a missed bound and a wait past its bound do not fail the run", "timing"),
    ("the fake load is not read, so a run cannot be told the node is loaded", "tests/harness.py",
     "    if fake:\n", "    if False:\n", "the warning names the miss and the load", "timing"),
    ("every failure on a loaded node warns, not a timing miss alone", "tests/harness.py",
     "        except TimingMiss as e:\n", "        except Fail as e:\n", "a wrong answer fails on a loaded node", "timing"),
    ("a wait past its bound is a plain failure, whatever the load", "tests/harness.py",
     '    raise (TimingMiss if timing else Fail)("timed out waiting for " + what)',
     '    raise Fail("timed out waiting for " + what)', "on a loaded node a missed bound and a wait past its bound do not fail the run", "timing"),
    ("the respawn proof's bound is a plain check again", "tests/daemon_test.py",
     'check_timing(took < 1.0, "the death was said', 'check(took < 1.0, "the death was said',
     "the respawn proof's bound and its waits are timing checks", "timing"),
    ("a pg:group of a port is not read", "src/lv2.c", "    p->group = group ? strdup(group) : NULL;\n", "    p->group = NULL;\n", "an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports"),
    ("a group past 8 ports is not paged on", "src/lv2.c", "            if (taken % PAGE_SLOTS == 0)\n", "            if (taken == 0)\n", "an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports"),
    ("the outputs of a bundle are paged with its inputs", "src/lv2.c", "            if (!q->input || q->hidden || !group_eq(q->group, p->group))",
     "            if (q->hidden || !group_eq(q->group, p->group))", "an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports"),
    ("a notOnGUI port is paged", "src/lv2.c", '    p->hidden = has_property(g, node, NS_PPROPS "notOnGUI");\n', "    p->hidden = 0;\n", "an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports"),
    ("a logarithmic port is answered linear", "src/lv2.c", 'p->logarithmic && p->min > 0 && p->max > 0 ? "log" : "linear"', '"linear"', "an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports"),
    ("a unit with no word is answered as none", "src/lv2.c", "(p->unit_named && !p->unit))", "0)", "an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports"),
    ("the bundle's ports are not read: the daemon asks mod-host", "src/lv2.c", "    ports = ports_of_instance(id, &short_of_memory);\n    if (short_of_memory)\n        return sup_resp(ERR_MEMORY_ALLOCATION);\n    if (ports != NULL)\n    {\n        p = port_named", "    ports = NULL;\n    short_of_memory = 0;\n    if (short_of_memory)\n        return sup_resp(ERR_MEMORY_ALLOCATION);\n    if (ports != NULL)\n    {\n        p = port_named", "an_lv2_instance_answers_remote_pages_from_the_groups_of_its_bundle_and_param_info_from_its_ports"),
    ("preset_show of an instance is broadcast, not sent to its holder", "src/supervisor.c",
     "                                                                           : sup_call((int)id, line);",
     "                                                                           : sup_broadcast(line);",
     "preset_show_of_an_instance_is_answered_by_the_worker_that_holds_it_whatever_another_worker_says"),
    ("preset_show of a uri takes the first answer, not the LV2 worker's", "src/supervisor.c",
     "        reply = broadcast_lv2(line);", "        reply = sup_broadcast(line);",
     "preset_show_of_a_uri_is_answered_as_mod_host_answers_it_by_the_lv2_worker"),
    ("preset_show counts its words blind to quotes", "src/supervisor.c",
     "    word = words(copy, &count);\n    if (!word)\n",
     "    word = words(copy, &count);\n    for (const char *q = line; *q; q++)\n        count += *q == ' ' && q[1] != ' ';\n"
     "    if (!word)\n",
     "preset_show_counts_a_quoted_key_as_one_word_and_asks_the_holder_alone"),
    ("the handler of a declared verb is deleted: plan", "src/verbs.c",
     "    if (!strcmp(verb, OMX_VERB_PLAN))\n    {\n        deprecated(ALIAS_PLAN);\n        return plan_words(tok, ntok);\n    }\n", "",
     "verbs_declared", "verbs"),
    ("a held instance answers instance_info with a dead worker's -503 (plugin-hostd-protocol#221)", "src/supervisor.c",
     "        if (!(held = held_state(i)))\n", "        if (1)\n",
     "a_first_add_with_no_verdict_is_bypassed_and_asks_for_one_check_R_112"),
    ("pin_accept answers resp 0 when the add it made was refused", "src/supervisor.c",
     "        rc = bypassed_promote(fwd);\n", "        (void)bypassed_promote(fwd);\n",
     "pin_accept_answers_the_code_of_the_add_it_made_that_the_worker_refused"),
    ("pin_accept answers the refused add of another plugin", "src/supervisor.c",
     "code < 0 && accepted && !strcmp(i->uri, accepted))", "code < 0 && accepted)",
     "pin_accept_answers_the_code_of_the_add_it_made_that_the_worker_refused"),
    ("a held instance whose check refused it reads as waiting for its check", "src/supervisor.c",
     "        return PHD_PIN_VERDICT_REFUSED;\n", "        return PHD_INSTANCE_STATE_NO_VERDICT;\n",
     "a_refused_verdict_keeps_the_insert_bypassed_until_pin_accept_R_112"),
    # plugin-hostd#424: under first-use a plugin whose code no store record holds is held, with a record of other code too
    ("first-use loads a plugin with no verdict straight into a worker (plugin-hostd#424)", "src/supervisor.c",
     "        if (first_use && unqualified(fwd))\n", "        if (0 && first_use && unqualified(fwd))\n",
     "a_first_add_of_code_no_store_record_holds_is_held_and_asks_for_its_check_R_112"),
    ("under first-use a store record of other code is the plugin's verdict (plugin-hostd#424)", "src/qualcost.c",
     "        f->same = 0;\n", "        f->same = 1;\n",
     "a_first_add_of_code_no_store_record_holds_is_held_and_asks_for_its_check_R_112"),
    # an instrument's saved state loads back through the daemon (#446): a real LV2 (mda Piano) and a real CLAP (Surge XT)
    ("preset_save is not relayed to the worker that holds the instance", "src/verbs.c",
     "    EFFECT_PRESET_LOAD, EFFECT_PRESET_SAVE, EFFECT_BYPASS,", "    EFFECT_PRESET_LOAD, EFFECT_BYPASS,",
     "an_lv2_instrument_saves_and_loads_back_its_values", "presets"),
    ("preset_load is not relayed to the worker that holds the instance", "src/verbs.c",
     "    EFFECT_PRESET_LOAD, EFFECT_PRESET_SAVE, EFFECT_BYPASS,", "    EFFECT_PRESET_SAVE, EFFECT_BYPASS,",
     "a_clap_instrument_saves_and_loads_back_its_values", "presets"),
    ("a client name goes to the worker without its quotes (#102)", "src/supervisor.c", "client ? named : \"\"", "client ? client : \"\"",
     "a_client_name_with_a_space_reaches_the_worker_as_one_word"),
    # plugin-hostd-jalv, jalv's options, commands and lines over a daemon of its own (#96)
    ("plugin-hostd-jalv drops the client's name", "src/plugin-hostd-jalv", "{placement}{quoted(client_name)}\"\n",
     "x\"\n    return line\n", "start", "jalvfront"),
    ("plugin-hostd-jalv ends once it has saved a preset", "src/plugin-hostd-jalv", "listed.count(entry) < 2",
     "listed.count(f\"<{name}>\") == 1", "a_saved_preset_is_listed_once", "jalvfront"),
    ("plugin-hostd-jalv lists a preset saved twice twice", "src/plugin-hostd-jalv", "        if f\"<{name}>\" not in listed:\n",
     "        if name:\n", "a_saved_preset_is_listed_once", "jalvfront"),
    ("plugin-hostd-jalv asks for a placement, and waits for its reasons", "src/plugin-hostd-jalv", "if PLACEMENT.match(client_name) else \"\"",
     "", "no_plugin", "jalvfront"),
    ("plugin-hostd-jalv has a client name taken for a placement", "src/plugin-hostd-jalv", "\"place=own \" if PLACEMENT.match(client_name) else \"\"",
     "\"\"", "a_name_that_starts_as_a_placement", "jalvfront"),
    ("plugin-hostd-jalv reads the LV2 folders before it asks for the plugin", "src/plugin-hostd-jalv", "        name = args.name\n",
     "        name = args.name\n        Plugin(args.uri)\n", "loads_while_it_reads", "jalvfront"),
    ("plugin-hostd-jalv looks from time to time whether its daemon has ended", "src/plugin-hostd-jalv", "                if not select.select([ended], [], [], 4)[0]:\n",
     "                for _ in range(80):\n                    time.sleep(0.05)\n"
     "                    if self.proc.poll() is not None:\n                        break\n                else:\n", "ends_at_once", "jalvfront"),
    ("plugin-hostd-jalv frees what it read before it ends", "src/plugin-hostd-jalv", "    os._exit(status)\n",
     "    sys.exit(status)\n", "ends_at_once", "jalvfront"),
    ("plugin-hostd-jalv waits for ever for a daemon that does not end", "src/plugin-hostd-jalv", "                    self.proc.kill()\n",
     "                    pass\n", "a_daemon_that_does_not_end", "jalvfront"),
    ("plugin-hostd-jalv asks for a pin of its plugin", "src/plugin-hostd-jalv", "require_pins 0\\nask_unknown 0",
     "require_pins 1\\nask_unknown 0", "start", "jalvfront"),
    ("plugin-hostd-jalv names its client in characters JACK has no name with", "src/plugin-hostd-jalv", "re.sub(r\"[^A-Za-z0-9_.-]\", \"_\", plugin.name)",
     "plugin.name", "the_name_without_an_option", "jalvfront"),
    ("plugin-hostd-jalv numbers the ports marked notOnGUI", "src/plugin-hostd-jalv", " and not port.has_property(hidden)",
     "", "numbering", "jalvfront"),
    ("plugin-hostd-jalv numbers the properties in the order they are read", "src/plugin-hostd-jalv", "self.plugin.get_value(self.world.new_uri(predicate)), key=str)",
     "self.plugin.get_value(self.world.new_uri(predicate)), key=str, reverse=True)", "numbering", "jalvfront"),
    ("plugin-hostd-jalv sends a port four digits", "src/plugin-hostd-jalv", "{control.symbol} {value:.9g}",
     "{control.symbol} {value:.4g}", "set_by_index_and_symbol", "jalvfront"),
    ("plugin-hostd-jalv sends a path with a space as two words", "src/plugin-hostd-jalv", "{control.prop} {quoted(text)}",
     "{control.prop} {text}", "set_by_index_and_symbol", "jalvfront"),
    ("plugin-hostd-jalv forgets the value it set a port to", "src/plugin-hostd-jalv", "            self.values[control.symbol] = value\n\n    def set_symbol",
     "\n    def set_symbol", "set_by_index_and_symbol", "jalvfront"),
    ("plugin-hostd-jalv forgets that it bypassed the plugin", "src/plugin-hostd-jalv", "        self.bypassed = bypassed\n",
     "", "bypass", "jalvfront"),
    ("plugin-hostd-jalv takes a control index under 0 from the end", "src/plugin-hostd-jalv", "if 0 <= index < len",
     "if index < len", "wrong_input", "jalvfront"),
    ("plugin-hostd-jalv sends a word that is no number as 0", "src/plugin-hostd-jalv", "        if not match or control.kind == \"text\":\n            error(f\"wrong value type for control `{control.symbol}'\")\n            return\n        value = float(match.group())\n",
     "        value = float(match.group()) if match else 0.0\n", "wrong_input", "jalvfront"),
    ("plugin-hostd-jalv ends plugin-hostd's command at a NUL of its input", "src/plugin-hostd-jalv", "if \"\\0\" in line:",
     "if False:", "a_line_with_a_nul", "jalvfront"),
    ("plugin-hostd-jalv's help lost a command", "src/plugin-hostd-jalv", "  presetn URI       Set preset, never defaulting unset controls\n",
     "", "help_text", "jalvfront"),
    ("plugin-hostd-jalv says a text of the plugin's as 0", "src/plugin-hostd-jalv", "value = math.nan ",
     "value = 0.0 ", "what_the_plugin_moves", "jalvfront"),
    ("plugin-hostd-jalv takes another instance's line for its plugin's", "src/plugin-hostd-jalv", "if len(words) != 4 or words[1] != str(INSTANCE):",
     "if len(words) != 4:", "what_the_plugin_moves", "jalvfront"),
    ("plugin-hostd-jalv repeats a value the plugin says again", "src/plugin-hostd-jalv", "        if line != self.last_line:",
     "        if True:", "the_same_line_once", "jalvfront"),
    ("plugin-hostd-jalv prints the outputs nobody asked for", "src/plugin-hostd-jalv", "            if self.print_outputs:",
     "            if True:", "outputs_only_when_asked", "jalvfront"),
    ("plugin-hostd-jalv prints no output with -p", "src/plugin-hostd-jalv", "            if self.print_outputs:",
     "            if False:", "outputs_as_they_move", "jalvfront"),
    ("plugin-hostd-jalv stops at a wrong -c", "src/plugin-hostd-jalv", "                error(f\"Ignoring invalid value `{assignment}'\")\n",
     "                error(f\"Ignoring invalid value `{assignment}'\")\n                break\n", "controls_on_the_command_line", "jalvfront"),
    ("plugin-hostd-jalv lists a preset without its label", "src/plugin-hostd-jalv", "print(f\"#PRS> {uri} ({label})\", flush=True)\n        elif preset",
     "print(f\"#PRS> {uri}\", flush=True)\n        elif preset", "presets", "jalvfront"),
    ("plugin-hostd-jalv names a preset with a space as the worker does not read it", "src/plugin-hostd-jalv", "return uri.replace(\"%\", \"%25\")",
     "return uri", "load_a_preset", "jalvfront"),
    ("plugin-hostd-jalv forgets what a preset set a port to", "src/plugin-hostd-jalv", "                self.values[control.symbol] = ports[control.symbol]\n",
     "", "load_a_preset", "jalvfront"),
    ("plugin-hostd-jalv says nothing of a path the plugin holds", "src/plugin-hostd-jalv", "                    self.say(\"#CTR>\", control, path)\n",
     "", "a_path_the_plugin_holds", "jalvfront"),
    ("plugin-hostd-jalv repeats the path the plugin holds", "src/plugin-hostd-jalv", " and path not in (self.props.get(control.prop), self.paths.get(control.prop))",
     "", "a_path_the_plugin_holds", "jalvfront"),
    ("plugin-hostd-jalv's preset sets the ports it does not name", "src/plugin-hostd-jalv", "            elif reset and control.symbol",
     "            elif control.symbol", "preset_keeps", "jalvfront"),
    ("plugin-hostd-jalv's presetd leaves the ports it does not name", "src/plugin-hostd-jalv", "            elif reset and control.symbol",
     "            elif False and control.symbol", "presetd_defaults", "jalvfront"),
    ("plugin-hostd-jalv's presetn takes -D", "src/plugin-hostd-jalv", "{\"d\": True, \"n\": False}",
     "{\"d\": True}", "presetn_keeps", "jalvfront"),
    ("plugin-hostd-jalv's -D changes nothing", "src/plugin-hostd-jalv", "preset.group(1), self.reset_first)",
     "preset.group(1), False)", "preset_defaults_with_D", "jalvfront"),
    ("plugin-hostd-jalv says the values of a preset the worker refused", "src/plugin-hostd-jalv", "                raise\n            self.load_new_preset(uri)",
     "                error('refused')\n                props = {}\n                ports = {'gain': 0.5}\n            else:\n                self.load_new_preset(uri)", "a_preset_that_does_not_load", "jalvfront"),
    ("plugin-hostd-jalv keeps the return of a Windows line end", "src/plugin-hostd-jalv", ".rstrip(\"\\r\")",
     "", "lines_as_they_come", "jalvfront"),
    ("plugin-hostd-jalv drops the first half of a line that comes in two", "src/plugin-hostd-jalv", "(pending + chunk).split",
     "chunk.split", "lines_as_they_come", "jalvfront"),
    ("plugin-hostd-jalv ends with its input", "src/plugin-hostd-jalv", "                    watched.remove(source)\n",
     "                    return\n", "the_end_of_the_input_ends_nothing", "jalvfront"),
    ("plugin-hostd-jalv ends by SIGTERM itself", "src/plugin-hostd-jalv", "    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n",
     "", "sigterm_ends_both", "jalvfront"),
    ("plugin-hostd-jalv ends by SIGINT itself", "src/plugin-hostd-jalv", "    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))\n",
     "", "sigint_ends_both", "jalvfront"),
    ("a killed plugin-hostd-jalv leaves its daemon", "src/plugin-hostd-jalv", ", preexec_fn=end_with_parent",
     "", "sigkill_leaves_no_daemon", "jalvfront"),
    ("a killed plugin-hostd-jalv leaves its configuration", "src/plugin-hostd-jalv", "suffix=\".conf\")",
     "suffix=\".conf\", delete=False)", "sigkill_leaves_no_daemon", "jalvfront"),
    ("plugin-hostd-jalv ends with 0 when its plugin died", "src/plugin-hostd-jalv", "        os.kill(os.getpid(), int(number))\n",
     "        return 0\n", "a_plugin_that_dies_by_sigsegv", "jalvfront"),
    ("plugin-hostd-jalv sets the signal no program can set", "src/plugin-hostd-jalv", "        if int(number) != signal.SIGKILL:",
     "        if True:", "a_plugin_that_dies_by_sigkill", "jalvfront"),
    ("plugin-hostd-jalv takes a daemon that ended for a clean end", "src/plugin-hostd-jalv", "                if lines is None:\n                    self.died = \"exit:1\"",
     "                if lines is None:\n                    self.died = \"exit:0\"", "a_daemon_that_dies", "jalvfront"),
    ("plugin-hostd-jalv ends with 0 for a plugin that is not installed", "src/plugin-hostd-jalv", "            raise HostError(f\"failed to find plugin <{args.uri}>\")",
     "            return 0", "no_plugin", "jalvfront"),
    ("plugin-hostd-jalv reads every installed bundle for the plugin of one", "src/plugin-hostd-jalv",
     "            bundles = host.bundles()\n", "", "reads_the_bundles_of_its_plugin_alone", "jalvfront"),
    ("plugin-hostd-jalv numbers a property that the bundles it read do not describe", "src/plugin-hostd-jalv",
     "whole = bundles is None or all(", "whole = True or all(", "a_property_another_bundle_describes", "jalvfront"),
]



def rebuild(tree, jack):
    """the tree's daemon and probe, built again from scratch where the arm's setup built them"""
    if not os.path.isdir(os.path.join(tree, "src")):
        return
    for f in os.listdir(os.path.join(tree, "src")):
        if f.endswith(".o"):
            os.unlink(os.path.join(tree, "src", f))
    if jack in ("verbs", False) or jack == "jack" or os.path.exists(os.path.join(tree, DAEMON_TEST)):
        build(tree)
    if jack in ("verbs", "probe", "qualdomain") or os.path.exists(os.path.join(tree, "plugin-hostd-probe")):
        subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, "plugin-hostd-probe"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                       stdout=subprocess.DEVNULL)


def reply_words_generator(tree):
    """src/reply_words.h and src/floor_rows.h are written at build time (Makefile): the scratch tree holds their generators"""
    os.makedirs(os.path.join(tree, "tools"), exist_ok=True)
    for f in ("reply-words.py", "floor-rows.py"):
        shutil.copy(os.path.join(ROOT, "tools", f), os.path.join(tree, "tools"))


DAEMON_TEST = os.path.join("tests", "plugin-hostd-test")


def build(tree):
    """the tree's test build of the daemon (the Makefile's PROG_TEST: the packaged daemon reads the installed contract directory
    only, the test build the tree's TEST_CONTRACT_TREE, its own domains beside a copy of the installed ones)"""
    reply_words_generator(tree)
    pqdb_double(tree)
    if not os.path.isdir(os.path.join(tree, "contract.d")):
        shutil.copytree(os.path.join(ROOT, "contract.d"), os.path.join(tree, "contract.d"))
    subprocess.run(["make", "-s", "PROTOCOL_DIR=" + PROTOCOL_DIR, DAEMON_TEST], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)


def build_probe(tree):
    # the probe has its own rule in the Makefile (its sources, -Isrc, the contract's flags and defines): build it there
    subprocess.run(["make", "-s", "PROTOCOL_DIR=" + PROTOCOL_DIR, "plugin-hostd-probe"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)


def pin_flags(which):
    """what <plugin-db/pin.h> asks of a program that includes it: plugin-db.pc's --cflags or --libs"""
    return subprocess.run([os.environ.get("PKG_CONFIG", "pkg-config"), which, "plugin-db"], capture_output=True,
                          text=True, check=True).stdout.split()


def run_format_test(tree):
    """tests/format_test.c against the tree's sources; it prints "ok   format_test" when no check failed"""
    os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tests", "format_test.c"), os.path.join(tree, "tests"))
    for f in os.listdir(os.path.join(tree, "src")):
        if f.endswith(".o"):
            os.unlink(os.path.join(tree, "src", f))
    subprocess.run(["make", "-s", "PROTOCOL_DIR=" + PROTOCOL_DIR, "tests/format-test"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)
    env = dict(os.environ, PLUGIN_HOSTD_FORMAT_TEST_DIR=tree)
    p = subprocess.run([os.path.join(tree, "tests", "format-test"), FAKE], env=env, capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout + ("ok   format_test\n" if p.returncode == 0 else "")


def run_relay_test(tree):
    """tests/relay_test.c against the tree's src/relay.c; it prints "ok   relay_test" when no check failed"""
    os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tests", "relay_test.c"), os.path.join(tree, "tests"))
    subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, "tests/relay-test"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)
    p = subprocess.run([os.path.join(tree, "tests", "relay-test")], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + ("ok   relay_test\n" if p.returncode == 0 else "")
def run_contract_test(tree):
    """tests/contract_derived.py against the tree's probe runner and generator; "ok   contract" when it passes"""
    subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, "plugin-hostd-probe"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)
    p = subprocess.run([sys.executable, os.path.join(tree, "tests", "contract_derived.py")], cwd=tree, capture_output=True,
                       text=True, timeout=300, env=dict(os.environ, PROBE=os.path.join(tree, "plugin-hostd-probe")))
    return p.returncode, p.stdout + ("ok   contract\n" if p.returncode == 0 else "")
def run_consumer_test(tree):
    """tests/consumer.c against the tree's header, as a consumer compiles it; "ok   consumer" when it passes"""
    exe = os.path.join(tree, "consumer")
    subprocess.run(["cc", "-I" + os.path.join(tree, "include"), "-I" + declared.include_dir(), "-std=c99", "-Wall",
                    "-Wextra", "-o", exe, os.path.join(ROOT, "tests", "consumer.c")] + pin_flags("--cflags") + pin_flags("--libs"), check=True, stderr=subprocess.PIPE, text=True)
    p = subprocess.run([exe], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + ("ok   consumer\n" if p.returncode == 0 else "")

def run_history_test(tree):
    """tests/history_test.c against the tree's src/history.c; it prints "ok   <group>" for each group that passed"""
    os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tests", "history_test.c"), os.path.join(tree, "tests"))
    subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, "tests/history-test"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)
    # the host class's band words are the machine domain's, read where it is installed (or from OMX_CONTRACT_PATH)
    p = subprocess.run([os.path.join(tree, "tests", "history-test")], capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout


def run_proc_test(tree):
    """tests/proc_test.c against the tree's src/proc.c; it prints "ok   proc_test" when no check failed"""
    os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tests", "proc_test.c"), os.path.join(tree, "tests"))
    subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, "tests/proc-test"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)
    p = subprocess.run([os.path.join(tree, "tests", "proc-test")], capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout


def run_conf_test(tree):
    """tests/conf_test.c against the tree's src/conf.c, then tests/search_paths_once.py over the tree; "ok   conf_test" when
    neither failed"""
    os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tests", "conf_test.c"), os.path.join(tree, "tests"))
    subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, "tests/conf-test"], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)
    p = subprocess.run([os.path.join(tree, "tests", "conf-test")], capture_output=True, text=True, timeout=60)
    q = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "search_paths_once.py"), tree], capture_output=True,
                       text=True, timeout=60)
    out = p.stdout + q.stdout
    code = p.returncode or q.returncode
    # red only by a check that says FAIL: a crash or a missing file is not the guard doing its work
    if code and "FAIL" not in out:
        return 0, out + q.stderr + "no check failed, the test itself broke\n"
    return code, out


def run_alloc_test(tree):
    """make test-alloc: the tables of src/relay.c and src/lv2.c when realloc fails, and the copies and the answer of
    src/verbs.c when memory runs out; prints "ok   alloc_test" when no check failed"""
    for f in ("tests/gesture-alloc-test", "tests/lv2-alloc-test", "tests/lv2-alloc-lv2.o", "tests/verbs-alloc-test"):
        if os.path.exists(os.path.join(tree, f)):
            os.unlink(os.path.join(tree, f))
    p = subprocess.run(["make", "-s", "PROTOCOL_DIR=" + PROTOCOL_DIR, "test-alloc"], cwd=tree, capture_output=True, text=True,
                       timeout=120)
    return p.returncode, p.stdout + p.stderr + ("ok   alloc_test\n" if p.returncode == 0 else "")


def run_verbs_test(tree, name):
    """tests/verbs_declared.py against the tree's daemon and declaration ("ok   verbs_declared"), or the tree's
    tests/verbs_contract.py over its sources ("ok   verbs_contract")"""
    if name == "verbs_contract":
        p = subprocess.run([sys.executable, os.path.join(tree, "tests", "verbs_contract.py")], capture_output=True,
                           text=True, timeout=60, env=dict(os.environ, PROTOCOL_DIR=PROTOCOL_DIR))
    else:
        env = dict(os.environ, PLUGIN_HOSTD=os.path.join(tree, DAEMON_TEST), FAKE_HOST=FAKE,
                   PROBE=os.path.join(tree, "plugin-hostd-probe"))
        if os.path.exists(os.path.join(tree, PROTOCOL_VERBS)):
            env["PLUGIN_HOSTD_DOMAIN"] = os.path.join(tree, PROTOCOL_VERBS)
        p = subprocess.run([sys.executable, os.path.join(tree, "tests", "verbs_declared.py")], env=env, capture_output=True,
                           text=True, timeout=300)
    return p.returncode, p.stdout + p.stderr + ("ok   %s\n" % name if p.returncode == 0 else "")


def run_unit_test(tree, target, source, name):
    """a C unit test of the tree's sources, built by the Makefile's rule for `target`; it runs the one test and prints
    "ok   <name>" when it passes"""
    os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tests", source), os.path.join(tree, "tests"))
    subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, target], cwd=tree, check=True, stderr=subprocess.PIPE, text=True,
                   stdout=subprocess.DEVNULL)
    p = subprocess.run([os.path.join(tree, target), name], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def run_test(tree, name, jack=False):
    if jack == "planner":
        return run_unit_test(tree, "tests/planner-test", "planner_test.c", name)
    if jack == "seam":
        # the production daemon of the tree, built with no test define, and the check of its binary
        subprocess.run(["make", "-s", "-B", "PROTOCOL_DIR=" + PROTOCOL_DIR, "plugin-hostd"], cwd=tree, check=True,
                       stderr=subprocess.PIPE, text=True, stdout=subprocess.DEVNULL)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "no_test_seam.py"), os.path.join(tree, "plugin-hostd")],
                           capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout + p.stderr
    if jack == "qualcost":
        pqdb_double(tree)
        return run_unit_test(tree, "tests/qualcost-test", "qualcost_test.c", name)
    if jack == "pinfiles":
        p = subprocess.run(["sh", os.path.join(ROOT, "tests", "pin_files_test.sh"), os.path.join(tree, DAEMON_TEST)],
                           capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout + p.stderr
    if jack == "searchpath":
        p = subprocess.run(["sh", os.path.join(ROOT, "tests", "search_path_test.sh"), os.path.join(tree, DAEMON_TEST)],
                           capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout + p.stderr
    if jack == "placement":
        return run_unit_test(tree, "tests/placement-test", "placement_test.c", name)
    if jack == "relayseq":
        return run_unit_test(tree, "tests/relay-seq-test", "relay_seq_test.c", name)
    if jack == "verbs":
        return run_verbs_test(tree, name)
    if jack == "consumer":
        return run_consumer_test(tree)
    if jack == "alloc":
        return run_alloc_test(tree)
    if jack == "format":
        return run_format_test(tree)
    if jack == "relay":
        return run_relay_test(tree)
    if jack == "history":
        return run_history_test(tree)
    if jack == "proc":
        return run_proc_test(tree)
    if jack == "conf":
        return run_conf_test(tree)
    if jack == "contract":
        return run_contract_test(tree)
    if jack == "readme":
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "readme_build.py"), tree], capture_output=True,
                           text=True, timeout=60)
        return p.returncode, p.stdout
    if jack == "probe":
        env = dict(os.environ, ONLY=name, PROBE=os.path.join(tree, "plugin-hostd-probe"))
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "probe_test.py")], env=env, capture_output=True, text=True,
                           timeout=300)
        return p.returncode, p.stdout
    if jack == "qualdomain":
        env = dict(os.environ, PROBE=os.path.join(tree, "plugin-hostd-probe"))
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "qualification_domain.py")], env=env, capture_output=True,
                           text=True, timeout=300)
        return p.returncode, p.stdout
    if jack == "probeschema":
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "probe_schema.py"), tree], capture_output=True,
                           text=True, timeout=60)
        return p.returncode, p.stdout
    if jack == "vocabulary":
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "vocabulary_derived.py"), tree], capture_output=True,
                           text=True, timeout=60, env=dict(os.environ, OMX_VOCABULARY=os.path.join(tree, "omx-vocabulary.schema.json")))
        return p.returncode, p.stdout
    if jack == "pool":
        p = subprocess.run([sys.executable, os.path.join(tree, "tests", "sabotage_pool_test.py"), name], capture_output=True,
                           text=True, timeout=120)
        return p.returncode, p.stdout
    if jack == "timing":
        p = subprocess.run([sys.executable, os.path.join(tree, "tests", "timing_load_test.py")], capture_output=True,
                           text=True, timeout=120)
        return p.returncode, p.stdout
    if jack == "jalvfront":
        env = dict(os.environ, ONLY=name, JALV_FRONT=os.path.join(tree, "src", "plugin-hostd-jalv"),
                   PLUGIN_HOSTD=os.path.join(ROOT, DAEMON_TEST), FAKE_HOST=FAKE)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "jalv_front_test.py")], env=env, capture_output=True,
                           text=True, timeout=300)
        return p.returncode, p.stdout
    if jack == "description":
        env = dict(os.environ, ONLY=name, DESCRIPTION_TEST_REQUIRED="1", PLUGIN_HOSTD=os.path.join(tree, DAEMON_TEST), FAKE_HOST=FAKE)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "description_test.py")], env=env, capture_output=True,
                           text=True, timeout=300)
        return p.returncode, p.stdout + p.stderr
    if jack in ("nopins", "ciguards", "fixtures"):
        script = {"nopins": "no_pins.py", "ciguards": "ci_guards.py", "fixtures": "sabotage_fixtures.py"}[jack]
        p = subprocess.run([sys.executable, os.path.join(tree if jack == "nopins" else ROOT, "tests", script), tree], capture_output=True,
                           text=True, timeout=60)
        return p.returncode, p.stdout
    # a sabotaged timing proof is judged as on a quiet node: on a loaded runner its miss would warn and pass, and the
    # arm would read as decoration (ruling 2026-11-11; the load is faked to 0 for the arm and its control alike)
    env = dict(os.environ, ONLY=name, PLUGIN_HOSTD=os.path.join(tree, DAEMON_TEST), FAKE_HOST=FAKE, HOSTD_TEST_LOADAVG="0")
    if jack == "presets":
        # the instruments' round trip runs in the same namespace as the jack tests, its own file of tests/
        env.update(JACK_E2E_PY="preset_round_trip_e2e.py",
                   PLUGIN_HOSTD_PROBE=os.environ.get("PLUGIN_HOSTD_PROBE") or os.path.join(ROOT, "plugin-hostd-probe"))
    cmd = [os.path.join(ROOT, "tests", "jack_e2e.sh")] if jack else [sys.executable, os.path.join(ROOT, "tests", "daemon_test.py")]
    p = subprocess.run(cmd, env=env, cwd=ROOT, capture_output=True, text=True, timeout=300)
    return p.returncode, p.stdout



# the variables that choose arms (selected)
FILTERS = ("SABOTAGE_ONLY", "SABOTAGE_FILE", "SABOTAGE_KIND")


def selected(entry, index):
    """None when the arm runs, '' when the filters leave it out, else the line that says why it is skipped"""
    what, path, text, repl, name = entry[:5]
    # SABOTAGE_ONLY=<words>: the arms whose test name holds them, for a change that touches a few guards
    if os.environ.get("SABOTAGE_ONLY") and os.environ["SABOTAGE_ONLY"] not in name:
        return ""
    # SABOTAGE_FILE=<path>: the arms that break files whose path starts with it (protocol-data/, include/plugin-hostd-protocol/)
    if os.environ.get("SABOTAGE_FILE") and not path.startswith(os.environ["SABOTAGE_FILE"]):
        return ""
    jack = entry[5] if len(entry) > 5 else False
    # SABOTAGE_KIND=<kind>: only the arms of that kind ("history", "pin", ...)
    if os.environ.get("SABOTAGE_KIND") and os.environ["SABOTAGE_KIND"] != jack:
        return ""
    if name == "a_nice_the_daemon_cannot_apply_is_logged":
        import harness  # the test's own question: under CAP_SYS_NICE (a container given it) the test skips itself
        if not harness.held_cannot_lower():
            return "skip sabotage (this identity has CAP_SYS_NICE, so the test skips itself): %s" % what
    if os.geteuid() == 0 and name in ROOT_WRITES_READ_ONLY:
        return "skip sabotage (root writes a 0500 directory, so the test skips itself): %s" % what
    if jack == "meters" and not (os.environ.get("FAKE_COMPRESSOR_CLAP") and os.environ.get("JACK_METER_SOURCE")):
        return "skip sabotage (no FAKE_COMPRESSOR_CLAP and JACK_METER_SOURCE of omx-clap-host): %s" % what
    if jack == "info" and not os.environ.get("FAKE_CLAP"):
        return "skip sabotage (no FAKE_CLAP of omx-clap-host): %s" % what
    if jack == "presets" and not (os.environ.get("SURGE_CLAP") and os.environ.get("MDA_PIANO_URI")):
        return "skip sabotage (no SURGE_CLAP and MDA_PIANO_URI, make test-preset-round-trip's instruments): %s" % what
    if jack in ("jack", "lv2", "meters", "info", "presets") and not os.environ.get("OMX_CLAP_HOST"):
        return "skip sabotage (no OMX_CLAP_HOST): %s" % what
    if entry[5:] == ("lv2",) and not all(os.environ.get(v) for v in ("MOD_HOST", "LV2_DIR", "LV2_URI", "LV2_BUNDLE", "LV2_PARAM")):
        return "skip sabotage (no LV2 bundle to drive mod-host with): %s" % what
    return None


# the arms that start a jack server of their own: one at a time, whatever the number of jobs
JACK_KINDS = ("jack", "lv2", "meters", "info", "presets")


def run_arm(job):
    """one arm in a tree of its own; returns (the line it prints, 1 if it failed else 0)"""
    index, entry, skipped = job
    if skipped:
        return skipped, 0
    tree = sabotage_pool.arm_tree(work, index)
    try:
        return arm(entry, tree)
    finally:
        sabotage_pool.remove(tree)


def pqdb_double(tree):
    """the test builds (the test daemon, tests/qualcost-test) load the reader's test double, the Makefile's PQDB_DOUBLE,
    built from its source in tests/: the arm's tree holds that source"""
    os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
    if not os.path.exists(os.path.join(tree, "tests", "pqdb_double.c")):
        shutil.copy(os.path.join(ROOT, "tests", "pqdb_double.c"), os.path.join(tree, "tests"))


def makefile(tree):
    """the Makefile into an arm's tree, with the spec it reads VERSION from: src/main.o and src/main-test.o depend on
    packaging/plugin-hostd.spec (the daemon's --version is the spec's Version:), so a tree without it has no rule for them, and
    packaging/deps.txt, whose floors src/floor_rows.h is written from"""
    shutil.copy(os.path.join(ROOT, "Makefile"), tree)
    os.makedirs(os.path.join(tree, "packaging"), exist_ok=True)
    for f in ("plugin-hostd.spec", "deps.txt"):
        shutil.copy(os.path.join(ROOT, "packaging", f), os.path.join(tree, "packaging"))



def arm(entry, tree):
    what, path, text, repl, name = entry[:5]
    jack = entry[5] if len(entry) > 5 else False
    shutil.rmtree(tree, ignore_errors=True)
    if jack == "readme":
        os.makedirs(tree)
        os.makedirs(os.path.join(tree, "docs"))
        for f in ("README.md", "BUILDING.md", os.path.join("docs", "guide.md")):
            shutil.copy(os.path.join(ROOT, f), os.path.join(tree, f))
    elif jack == "conf":
        # the daemon's sources and the readers of the lists, to the files the checks of tests/search_paths_once.py open
        for d in ("src", "include", "tools", "protocol", "bench"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(tree, d), ignore=shutil.ignore_patterns("*.o", "*.pyc", "__pycache__"))
        makefile(tree)
        os.makedirs(os.path.join(tree, "docs"))
        shutil.copy(os.path.join(ROOT, "docs", "guide.md"), os.path.join(tree, "docs"))
    elif jack in ("history", "proc"):
        for d in ("src", "include"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(tree, d), ignore=shutil.ignore_patterns("*.o"))
        makefile(tree)
    elif jack == "alloc":
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(tree, "src"))
        shutil.copytree(os.path.join(ROOT, "include"), os.path.join(tree, "include"))
        makefile(tree)
        os.makedirs(os.path.join(tree, "tests"))
        for f in ("gesture_alloc_test.c", "lv2_alloc_test.c", "verbs_alloc_test.c"):
            shutil.copy(os.path.join(ROOT, "tests", f), os.path.join(tree, "tests"))
    elif jack in ("probe", "qualdomain"):
        # the probe is built by the Makefile's own rule: its sources, headers and the spec its VERSION is read from
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(tree, "src"))
        shutil.copytree(os.path.join(ROOT, "include"), os.path.join(tree, "include"))
        shutil.copytree(os.path.join(ROOT, "packaging"), os.path.join(tree, "packaging"))
        makefile(tree)
        build_probe(tree)
    elif jack == "probeschema":
        os.makedirs(os.path.join(tree, "protocol"))
        shutil.copy(os.path.join(ROOT, "protocol", "probe-output.schema.json"), os.path.join(tree, "protocol"))
    elif jack == "vocabulary":
        shutil.copytree(os.path.join(ROOT, "protocol"), os.path.join(tree, "protocol"))
        shutil.copytree(os.path.join(ROOT, "contract.d"), os.path.join(tree, "contract.d"))
        datadir = subprocess.run(["pkg-config", "--variable=datadir", "omx-contract"], capture_output=True, text=True,
                                 check=True).stdout.strip()
        shutil.copy(os.path.join(datadir, "omx-vocabulary.schema.json"), tree)
        # the domains of plugin-qualification-contract, the source the generated enums are held to, copied into the tree
        # (an arm breaks the copy, never the source)
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        import domain_source
        for domain in ("machine", "qualification"):
            shutil.copytree(os.path.join(domain_source.source_dir(domain), domain), os.path.join(tree, "contract.d", domain))
    elif jack == "contract":
        for d in ("src", "include", "tools", "protocol"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(tree, d))
        os.makedirs(os.path.join(tree, "tests"))
        for f in ("contract_derived.py", "declared.py", "domain_source.py", "qualification_source.py"):
            shutil.copy(os.path.join(ROOT, "tests", f), os.path.join(tree, "tests"))
        makefile(tree)
    elif jack in ("planner", "qualcost", "placement", "seam", "relayseq"):
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(tree, "src"))
        shutil.copytree(os.path.join(ROOT, "include"), os.path.join(tree, "include"))
        makefile(tree)
        if jack == "qualcost":
            # tests/qualcost-test's other prerequisites: the store fixtures' writer, and the domains of this package its
            # contract tree holds beside the installed ones (the Makefile's $(TEST_CONTRACT_TREE))
            os.makedirs(os.path.join(tree, "tests"), exist_ok=True)
            shutil.copy(os.path.join(ROOT, "tests", "qual_fixture.py"), os.path.join(tree, "tests"))
            shutil.copytree(os.path.join(ROOT, "contract.d"), os.path.join(tree, "contract.d"))
    elif jack == "consumer":
        shutil.copytree(os.path.join(ROOT, "include"), os.path.join(tree, "include"))
    elif jack == "jalvfront":
        os.makedirs(os.path.join(tree, "src"))
        shutil.copy(os.path.join(ROOT, "src", "plugin-hostd-jalv"), os.path.join(tree, "src"))
    elif jack == "nopins":
        # the scan itself too: an arm may break tests/no_pins.py, and the tree's copy is the one that runs
        for f in ("packaging/plugin-hostd.spec", "debian/control", ".github/workflows/ci.yml", "tests/no_pins.py"):
            os.makedirs(os.path.dirname(os.path.join(tree, f)), exist_ok=True)
            shutil.copy(os.path.join(ROOT, f), os.path.join(tree, f))
    elif jack == "pool":
        shutil.copytree(os.path.join(ROOT, "tests", "lib"), os.path.join(tree, "tests", "lib"))
        for f in ("sabotage_pool.py", "sabotage_pool_test.py", "harness.py", "declared.py", "sabotage.py"):
            shutil.copy(os.path.join(ROOT, "tests", f), os.path.join(tree, "tests"))
    elif jack == "timing":
        shutil.copytree(os.path.join(ROOT, "tests", "lib"), os.path.join(tree, "tests", "lib"))
        for f in ("timing_load_test.py", "harness.py", "declared.py", "daemon_test.py", "scan_fixture.py"):
            shutil.copy(os.path.join(ROOT, "tests", f), os.path.join(tree, "tests"))
    elif jack == "ciguards":
        shutil.copytree(os.path.join(ROOT, ".github", "workflows"), os.path.join(tree, ".github", "workflows"))
    elif jack == "fixtures":
        # the Makefile make's database is read from, and the table whose scripts name the targets it holds to it
        os.makedirs(os.path.join(tree, "tests"))
        makefile(tree)
        shutil.copy(os.path.join(ROOT, "tests", "sabotage.py"), os.path.join(tree, "tests"))
    elif jack == "verbs":
        # the declaration, what renders and builds from it, and the tests that read it
        for d in ("contract.d", "src", "include", "tools", "protocol", "tests", "packaging", "fuzz"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(tree, d), ignore=shutil.ignore_patterns("*.o"))
        makefile(tree)
        build(tree)
        build_probe(tree)
    else:
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(tree, "src"))
        shutil.copytree(os.path.join(ROOT, "include"), os.path.join(tree, "include"))
        makefile(tree)
        build(tree)
    # every tree with a daemon source builds src/reply_words.h from the protocol's JSON with the generator
    if os.path.isdir(os.path.join(tree, "src")) and os.path.exists(os.path.join(tree, "Makefile")):
        reply_words_generator(tree)
    if protocol_overlay(tree, path):
        # the tree is built again against the copy of the declared protocol, as it will be against the broken copy
        rebuild(tree, jack)
    code, out = run_test(tree, name, jack)
    # a control that judged nothing on this host (harness.Skip: `SKIP <name>: <why>`) is said as such and counted apart: never
    # a pass of the control, so the broken daemon is never read as "survived" from a test that skipped (#130)
    if "SKIP " + name + ":" in out:
        why = out.split("SKIP " + name + ":", 1)[1].splitlines()[0].strip()
        return ("SKIP sabotage: %s (%s judged nothing here: %s)" % (what, name, why), 0)
    if code != 0 or "ok   " + name not in out:
        return ("FAIL control: %s does not pass on the unbroken daemon:\n%s" % (name, out), 1)
    src = open(os.path.join(tree, path)).read()
    if src.count(text) != 1:
        return ("FAIL %s: the text to break occurs %d times in %s" % (what, src.count(text), path), 1)
    open(os.path.join(tree, path), "w").write(src.replace(text, repl))
    if path == PROTOCOL_VERBS:
        # a changed declaration is rendered, as plugin-hostd-protocol renders it, before the daemon is built from it
        declared.render_overlay(tree, os.path.join(tree, PROTOCOL_VERBS))
    if jack in ("probe", "qualdomain"):
        build_probe(tree)
    elif jack not in ("readme", "nopins", "ciguards", "fixtures", "format", "relay", "history", "proc", "conf", "contract", "consumer", "probeschema", "vocabulary", "alloc",
                      "verbtable", "planner", "qualcost", "placement", "pool", "timing", "seam", "relayseq", "jalvfront"):
        for f in os.listdir(os.path.join(tree, "src")):
            if f.endswith(".o"):
                os.unlink(os.path.join(tree, "src", f))
        build(tree)
    code, out = run_test(tree, name, jack)
    if "SKIP " + name + ":" in out:
        return ("FAIL sabotage not judged: %s (%s skipped on the broken tree: %s)" % (what, name, out.split("SKIP " + name + ":", 1)[1].splitlines()[0].strip()), 1)
    if code == 0:
        return ("FAIL sabotage survived: %s (%s still passes)" % (what, name), 1)
    return ("ok   sabotage caught: %s -> %s red" % (what, name), 0)


def table_name(job):
    """the name an arm's FAIL line carries: its entry's first field; a module-level function, as the pool's processes
    are sent it (a lambda does not pickle)"""
    return job[1][0]


def report(job, result):
    global failed, skipped
    if isinstance(result, sabotage_pool.Failed):
        result = (str(result), 1)
    line, bad = result
    print(line, flush=True)
    failed += bad
    if line.startswith("SKIP sabotage: "):
        skipped += 1


failed = 0
skipped = 0   # arms whose control judged nothing on this host (harness.Skip): said in the last line, never a pass
# the tests that need a directory root cannot be refused, and so skip themselves as root
ROOT_WRITES_READ_ONLY = ("a_read_only_directory_stops_the_daemon_with_its_code_and_names_the_key",
                         "a_directory_that_turns_read_only_makes_the_scan_answer_its_code")
work = None

def kind(entry):
    return entry[5] if len(entry) > 5 else False


def in_shard(env):
    """the places in the table of the arms SABOTAGE_SHARD=<k>/<n> runs (CI's sabotage matrix: one job per shard); the
    cut reads the table alone, so the n shards together are every arm once (tests/sabotage_pool_test.py)"""
    k, n = sabotage_pool.shard_from(env)
    return [index for index, s in enumerate(sabotage_pool.shards([kind(e) for e in SABOTAGE], n)) if s == k]


if __name__ == "__main__":
    shard = in_shard(os.environ)
    # SABOTAGE_LIST=1: the size of the table, then the places of the shard's arms, one a line, and nothing run
    if os.environ.get("SABOTAGE_LIST"):
        print("\n".join(["of %d" % len(SABOTAGE)] + [str(index) for index in shard]))
        sys.exit(0)
    # a run that breaks nothing proves nothing: filters no arm of the table answers to are a mistake in the filters
    if all(selected(entry, index) == "" for index, entry in enumerate(SABOTAGE)):
        print("sabotage FAILED: no arm selected by %s" % " ".join("%s=%s" % (v, os.environ[v]) for v in FILTERS if v in os.environ))
        sys.exit(1)
    # every arm of the shard in the order of the table; the arms run SABOTAGE_JOBS at a time (default: the cores, at
    # most 8; 1 is one after the other) and print in that order whichever finishes first
    plan = []
    for index in shard:
        entry = SABOTAGE[index]
        why = selected(entry, index)
        if why is None:
            plan.append((index, entry, None))
        elif why:
            plan.append((index, entry, why))
    work = tempfile.mkdtemp(prefix="plugin-hostd-sabotage.")
    try:
        sabotage_pool.run(plan, run_arm, sabotage_pool.jobs_from(os.environ), report,
                          exclusive=lambda job: not job[2] and (job[1][5] if len(job[1]) > 5 else False) in JACK_KINDS,
                          label=table_name)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    k, n = sabotage_pool.shard_from(os.environ)
    if n > 1:
        print("sabotage shard %d/%d: %d of the table's %d arms" % (k, n, len(shard), len(SABOTAGE)))
    judged_nothing = " (%d arm%s judged nothing here: SKIP lines above)" % (skipped, "" if skipped == 1 else "s") if skipped else ""
    print(("sabotage FAILED (%d)" % failed if failed else "sabotage ok") + judged_nothing)
    sys.exit(1 if failed else 0)
