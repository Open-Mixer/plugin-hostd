"""Unit tests of bench/lib/worker_profile.py: run with `python3 -I bench/tests/test_worker_profile.py`. No PipeWire, no
host: the scenarios, the mapping classes, the per-block arithmetic and the perf stat reader decide every number of a
profile row (plugin-hostd#377)."""

import importlib.util
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(os.path.dirname(HERE), "lib")
sys.path.insert(0, LIB)
spec = importlib.util.spec_from_file_location("worker_profile", os.path.join(LIB, "worker_profile.py"))
wp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wp)


class Scenarios(unittest.TestCase):
    def test_strips_are_one_rack_of_omx_strip(self):
        s = wp.scenario("strip96", "/c")
        self.assertEqual(len(s), 96)
        self.assertEqual({r for _, r in s}, {1})
        self.assertEqual(s[0][0], "clap:/c/omx-strip.clap#org.openmixer.strip")

    def test_grp16_is_sixteen_racks_of_five(self):
        s = wp.scenario("grp16", "/c")
        self.assertEqual(len(s), 80)
        self.assertEqual([r for _, r in s[:6]], [1, 1, 1, 1, 1, 2])

    def test_zyn_instruments_rack_alone_effects_together(self):
        s = wp.scenario("zyn", "/c")
        n = len(wp.ZYN_INSTRUMENTS)
        self.assertEqual([r for _, r in s[:n]], list(range(1, n + 1)))
        self.assertEqual({r for _, r in s[n:]}, {n + 1})
        self.assertIn("clap:/c/SurgeXT.clap#", s[1][0])
        self.assertFalse(any(" " in u for u, _ in s), "an add line is split at spaces")


class Arithmetic(unittest.TestCase):
    def test_mapping_classes(self):
        self.assertEqual(wp.mapping_class("[heap]", ""), "heap")
        self.assertEqual(wp.mapping_class("[stack]", ""), "stack")
        self.assertEqual(wp.mapping_class("", ""), "anon")
        self.assertEqual(wp.mapping_class("/usr/lib64/libcrypto.so.3.5.1", "/usr/lib64/libcrypto.so.3.5.1"), "libcrypto.so")
        self.assertEqual(wp.mapping_class("/w/clap/omx-strip.clap", "/w/clap/omx-strip.clap"), "omx-strip.clap")

    def test_per_block_divides_by_blocks_and_skips_new_threads(self):
        a = {1: ("main", 1000, 10)}
        b = {1: ("main", 5000, 30), 2: ("late", 99, 9)}
        t = wp.per_block(a, b, 4, {1: 400})
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]["cpu_us_per_block"], 1.0)
        self.assertEqual(t[0]["wakes_per_block"], 5.0)
        self.assertEqual(t[0]["insn_per_block"], 100)

    def test_instructions_sums_both_pmus_of_a_hybrid_cpu(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write("# started\n\nomx-clap-host-12,1000,,cpu_atom/instructions/u,1,100.00,,\n"
                    "omx-clap-host-12,500,,cpu_core/instructions/u,1,100.00,,\n"
                    "data-loop.0-13,<not counted>,,cpu_core/instructions/u,0,0.00,,\n")
        try:
            self.assertEqual(wp.instructions(f.name), {12: 1500})
        finally:
            os.unlink(f.name)
        self.assertEqual(wp.instructions("/nonexistent"), {})

    def test_pct(self):
        self.assertEqual(wp.pct([], 0.5), 0.0)
        self.assertEqual(wp.pct([3, 1, 2], 0.5), 2)
        self.assertEqual(wp.pct([1, 2, 3, 4], 0.99), 4)


if __name__ == "__main__":
    unittest.main()
