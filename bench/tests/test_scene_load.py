"""Unit tests of bench/lib/scene_load.py: run with `python3 -I bench/tests/test_scene_load.py`. No JACK server, no host: the
values of a snapshot, the memory that is the server's and the cells where plugin-hostd is not the best decide what the table
says (plugin-hostd#198)."""

import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
import scene_load as sl  # noqa: E402

LV2INFO = """http://example.org/amp
\tPort 0:
\t\tType:        http://lv2plug.in/ns/lv2core#ControlPort
\t\t             http://lv2plug.in/ns/lv2core#InputPort
\t\tSymbol:      gain
\t\tMinimum:     -20.000000
\t\tMaximum:     20.000000
\t\tDefault:     0.000000
\tPort 1:
\t\tType:        http://lv2plug.in/ns/lv2core#ControlPort
\t\t             http://lv2plug.in/ns/lv2core#InputPort
\t\tSymbol:      mode
\t\tMinimum:     0.000000
\t\tMaximum:     3.000000
\t\tDefault:     3.000000
\t\tProperties:  http://lv2plug.in/ns/lv2core#integer
\tPort 2:
\t\tType:        http://lv2plug.in/ns/lv2core#ControlPort
\t\t             http://lv2plug.in/ns/lv2core#InputPort
\t\tSymbol:      hidden
\t\tMinimum:     0.000000
\t\tMaximum:     1.000000
\t\tDefault:     0.000000
\t\tProperties:  http://lv2plug.in/ns/ext/port-props#notOnGUI
\tPort 3:
\t\tType:        http://lv2plug.in/ns/lv2core#ControlPort
\t\t             http://lv2plug.in/ns/lv2core#OutputPort
\t\tSymbol:      meter
\t\tMinimum:     0.000000
\t\tMaximum:     1.000000
\t\tDefault:     0.000000
\tPort 4:
\t\tType:        http://lv2plug.in/ns/lv2core#ControlPort
\t\t             http://lv2plug.in/ns/lv2core#InputPort
\t\tSymbol:      no_range
"""

SMAPS = """7f00-7f10 rw-s 00000000 00:01 5 /dev/shm/jack_default_0
Size:               1000 kB
Pss:                 300 kB
7f10-7f20 rw-p 00000000 00:00 0
Pss:                  70 kB
7f20-7f30 r--p 00000000 00:01 6 /usr/lib/libjack.so
Pss:                   9 kB
"""


class Values(unittest.TestCase):
    def test_only_the_inputs_a_controller_may_set_are_set(self):
        self.assertEqual([p[0] for p in sl.control_inputs(LV2INFO)], ["gain", "mode"])

    def test_values_stay_in_range_whole_where_the_port_is_and_differ_from_the_default(self):
        ports = sl.control_inputs(LV2INFO)
        for k in (1, 2, 50):
            v = sl.values(ports, k)
            self.assertTrue(-20 <= float(v["gain"]) <= 20 and float(v["gain"]) != 0, v)
            self.assertIn(v["mode"], ("0", "1", "2", "3"))
        self.assertNotEqual(sl.values(ports, 1), sl.values(ports, 2))

    def test_a_snapshot_before_the_first_is_refused(self):
        with self.assertRaises(ValueError):
            sl.values(sl.control_inputs(LV2INFO), 0)

    def test_every_value_is_sent_once_in_lines_no_longer_than_the_host_takes(self):
        vals = {"p%d" % k: str(k) for k in range(sl.VALUES_A_LINE + 1)}
        lines = sl.set_lines("H2", 7, vals)
        self.assertEqual([len(x.split()) for x in lines], [2 + 2 * sl.VALUES_A_LINE, 2 + 2])
        words = [w for x in lines for w in x.split()[2:]]
        self.assertEqual(dict(zip(words[::2], words[1::2])), vals)
        self.assertEqual(len(sl.set_lines("H3", 7, vals)), len(vals))


class Memory(unittest.TestCase):
    def test_only_the_servers_segments_are_the_servers(self):
        self.assertEqual(sl.server_share_kb(SMAPS), 300)
        self.assertEqual(sl.server_share_kb(""), 0)


class Verdict(unittest.TestCase):
    def cells(self, **over):
        return dict({c: 10.0 for c, _ in sl.CELLS}, **over)

    def test_every_cell_a_rival_wins_is_named_and_a_tie_is_not(self):
        rows = {("s", "H2"): self.cells(load=20.0), ("s", "H3"): self.cells(load=15.0), ("s", "H4"): self.cells(load=12.0),
                ("s", "base"): self.cells(zs3=1.0)}
        self.assertEqual(sl.best_misses(rows), [("s", "load", 20.0, "H4", 12.0)])

    def test_a_cell_plugin_hostd_did_not_measure_is_a_miss_and_one_a_rival_did_not_is_none(self):
        rows = {("s", "H2"): self.cells(zs3=None), ("s", "H3"): self.cells(load=None)}
        self.assertEqual(sl.best_misses(rows), [("s", "zs3", None, "H3", 10.0)])

    def test_another_scene_is_no_rival(self):
        self.assertEqual(sl.best_misses({("a", "H2"): self.cells(), ("b", "H3"): self.cells(load=1.0)}), [])

    def test_a_failed_run_gives_no_figure(self):
        good = dict(self.cells(), error=None, load_steps={"add": 3.0})
        self.assertEqual(sl.medians([good, {"error": "refused"}])["load"], 10.0)
        self.assertIsNone(sl.medians([{"error": "refused"}])["load"])


class Timed(unittest.TestCase):
    def test_the_benchs_own_listing_is_a_step_and_no_part_of_the_time(self):
        def op(clock):
            clock.run(sl.LISTING, time.sleep, 0.2)
            return clock.run("add", lambda: time.sleep(0.02) or 7)

        ms, steps, out = sl.timed(op)
        self.assertEqual(out, 7)
        self.assertGreaterEqual(steps[sl.LISTING], 200)
        self.assertGreaterEqual(ms, 20)
        self.assertLess(ms, 200)


class Scenes(unittest.TestCase):
    def test_the_scenes_of_the_repository_have_the_plugins_their_names_say(self):
        with open(os.path.join(os.path.dirname(HERE), "scenes.json")) as f:
            scenes = {k: v for k, v in json.load(f).items() if not k.startswith("_")}
        count = {k: sum(len(c) for c in sl.scene_chains(v)) for k, v in scenes.items()}
        self.assertEqual(count, {"one": 1, "band11": 11, "band15": 15, "calf24": 24, "mixed24": 24})

    def test_a_scene_with_an_empty_chain_is_refused(self):
        with self.assertRaises(ValueError):
            sl.scene_chains({"chains": [[]]})


if __name__ == "__main__":
    unittest.main()
