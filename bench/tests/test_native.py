"""Tests of the Zynthian engines family and the native hosts (plugin-hostd#387): run with
`python3 -I bench/tests/test_native.py`. No JACK, no Pi: the page parser on a saved copy of zynthian.org/engines, the
diff against the pinned list, the resolution on stand-in lv2ls/dpkg answers, the generated scenarios against the table,
the H0 rows of a stand-in strip-native-bench, and the H5 engine against a stand-in graph."""

import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
ROOT = os.path.dirname(BENCH)
PAGE = os.path.join(HERE, "data", "zynthian-engines.html")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# a copy of bench/ (tests/sabotage.sh) reads the tool of the checkout it was copied from
TOOL = os.environ.get("ENGINES_LIST_TOOL") or os.path.join(ROOT, "tools", "zynthian", "engines-list.py")
el = load("engines_list", TOOL)
bench = load("bench", os.path.join(BENCH, "lib", "bench.py"))
native = bench.native
validate = load("validate", os.path.join(BENCH, "lib", "validate.py"))
SCHEMA = json.load(open(os.path.join(BENCH, "schema", "omx-bench.v1.schema.json")))
ROW_SCHEMA = SCHEMA["properties"]["scenarios"]["items"]


def page():
    with open(PAGE, encoding="utf-8") as f:
        return f.read()


class Page(unittest.TestCase):
    def test_the_saved_page_holds_every_pinned_item_in_its_group(self):
        items = el.parse(page())
        self.assertEqual(len(items), 42)
        groups = {g: sum(1 for i in items if i["group"] == g) for g in ("native", "synth", "midi", "effect")}
        self.assertEqual(groups, {"native": 5, "synth": 17, "midi": 2, "effect": 18})
        by = {i["slug"]: i for i in items}
        self.assertEqual(by["arpeggiator"]["group"], "midi")
        self.assertEqual(by["aeolus"]["group"], "native")
        self.assertEqual(by["ratatouille"]["name"], "Ratatouille - Dual Neural Modeler")
        self.assertEqual({i["slug"] for i in items}, set(el.PINNED))

    def test_a_page_with_no_item_is_refused_not_an_empty_list(self):
        with self.assertRaises(el.Refused):
            el.parse("<html><body>moved</body></html>")

    def test_a_new_item_is_new_and_a_dropped_one_is_kept_and_flagged(self):
        items = [i for i in el.parse(page()) if i["slug"] != "helm"]
        items.append({"slug": "vital", "name": "Vital", "group": "synth"})
        d = {i["slug"]: i["status"] for i in el.diff(items)}
        self.assertEqual(d["helm"], "removed")
        self.assertEqual(d["vital"], "new")
        self.assertEqual(d["dexed"], "listed")

    def test_the_checked_in_family_is_what_the_saved_page_generates(self):
        # bench/scenarios.zynthian.json is generated: a hand edit, or a generator change not regenerated, is red here
        with open(os.path.join(BENCH, "scenarios.zynthian.json")) as f:
            shipped = json.load(f)
        self.assertEqual(json.loads(json.dumps(el.scenarios(el.diff(el.parse(page()))))), shipped)


def fake_run(answers):
    def run(argv, **_kw):
        return types.SimpleNamespace(returncode=0 if tuple(argv) in answers else 1,
                                     stdout=answers.get(tuple(argv), ""))
    return run


class Resolve(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "calf.lv2"))
        with open(os.path.join(self.dir, "calf.lv2", "manifest.ttl"), "w") as f:
            f.write("<http://calf.sourceforge.net/plugins/Compressor> a lv2:Plugin .\n"
                    "<http://calf.sourceforge.net/plugins/Reverb> a lv2:Plugin .\n"
                    "<http://calf.sourceforge.net/plugins/Monosynth> a lv2:Plugin .\n")
        self.bundle = os.path.join(self.dir, "calf.lv2")
        self.run = fake_run({("dpkg", "-S", self.bundle): "calf-plugins: %s\n" % self.bundle,
                             ("dpkg-query", "-W", "-f", "${Version}", "calf-plugins"): "0.90.3-5",
                             ("dpkg", "-L", "aeolus"): "/usr/bin/aeolus\n/usr/share/aeolus/stops\n"})
        self.uris = ["http://calf.sourceforge.net/plugins/Compressor", "http://calf.sourceforge.net/plugins/Reverb",
                     "http://calf.sourceforge.net/plugins/Monosynth"]

    def resolved(self):
        return {i["slug"]: i for i in el.resolve(el.diff(el.parse(page())), self.uris, [self.dir], self.run)}

    def test_a_collection_is_one_build_per_plugin_its_instruments_left_out(self):
        calf = self.resolved()["calf"]
        self.assertEqual([b["uri"] for b in calf["builds"]], self.uris[:2])
        self.assertEqual(calf["builds"][0]["package"], "calf-plugins")
        self.assertEqual(calf["builds"][0]["version"], "0.90.3-5")
        mono = self.resolved()["calfmonosynth"]
        self.assertEqual([b["uri"] for b in mono["builds"]], [self.uris[2]])

    def test_a_preferred_pattern_wins_and_a_controller_is_no_synth(self):
        uris = ["http://calf.sourceforge.net/plugins/Fluidsynth", "urn:fluidplug:FluidGM",
                "https://github.com/vallsv/setbfree-controller"]
        self.assertEqual(el.matches("fluidsynth", uris), ["urn:fluidplug:FluidGM"])
        self.assertEqual(el.matches("fluidsynth", uris[:1]), uris[:1])
        self.assertEqual(el.matches("setbfree", uris), [])
        self.assertEqual(el.matches("setbfree", uris + ["http://gareus.org/oss/lv2/b_synth"]),
                         ["http://gareus.org/oss/lv2/b_synth"])

    def test_a_native_engine_with_no_build_says_so_with_the_evidence(self):
        aeolus = self.resolved()["aeolus"]
        self.assertEqual(aeolus["hosted"], "no LV2/CLAP build")
        self.assertIn("no URI matches", aeolus["evidence"])
        self.assertIn("dpkg -L aeolus: no lv2 file", aeolus["evidence"])

    def test_the_resolved_family_has_a_row_per_collection_member(self):
        fam = el.scenarios(list(self.resolved().values()))
        ids = [s["id"] for s in fam["scenarios"]]
        self.assertIn("zy-calf-compressor", ids)
        self.assertIn("zy-calf-reverb", ids)
        self.assertEqual(fam["plugins"]["zy-calf-reverb"]["lv2"], self.uris[1])
        self.assertNotIn("unresolved", fam["plugins"]["zy-calf-reverb"])

    def test_the_engines_object_is_valid_in_a_document(self):
        items = list(self.resolved().values())
        items[0] = dict(items[0], hosted={"format": "lv2", "uri": "http://zynaddsubfx.sourceforge.net",
                                          "package": "zynaddsubfx", "version": "3.0.6-6", "extra": 1})
        obj = el.engines_object(items, page(), "from test")
        errors = []
        validate.check(obj, SCHEMA["properties"]["zynthian_engines"], [], errors)
        self.assertEqual(errors, [])
        self.assertEqual(len(obj["sha256"]), 64)

    def test_a_hosted_build_without_its_uri_is_red(self):
        obj = el.engines_object(el.diff(el.parse(page())), page(), "from test")
        obj["items"][0]["hosted"] = {"format": "lv2"}
        errors = []
        validate.check(obj, SCHEMA["properties"]["zynthian_engines"], [], errors)
        self.assertTrue(any(r.endswith(":oneOf") for _, r, _ in errors), errors)


class Family(unittest.TestCase):
    def table(self):
        with open(os.path.join(BENCH, "scenarios.json")) as f:
            return native.merge_table(json.load(f), os.path.join(BENCH, "scenarios.zynthian.json"))

    def test_the_family_merges_into_the_table_and_names_only_what_it_holds(self):
        t = self.table()
        for s in t["scenarios"]:
            for k in s.get("plugins", []):
                self.assertIn(k, t["plugins"], s["id"])
            if s.get("family"):
                self.assertIn(s["family"], t["modes"], s["id"])
            if s.get("upstream"):
                self.assertTrue(native.engine_spec(t, s["upstream"])["command"])
        for fam, modes in t["modes"].items():
            for m in modes:
                self.assertIn(m["host"], bench.ALL_HOSTS, fam)
                self.assertIn(m["mode"], ROW_SCHEMA["properties"]["mode"]["enum"], fam)

    def test_a_generated_id_that_shadows_a_hand_written_one_is_refused(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"plugins": {}, "modes": {}, "scenarios": [{"id": "idle", "title": "x", "plugins": []}]}, f)
        with open(os.path.join(BENCH, "scenarios.json")) as g:
            with self.assertRaisesRegex(ValueError, "idle"):
                native.merge_table(json.load(g), f.name)

    def test_zynthian_selects_the_family_and_nothing_else(self):
        t = self.table()
        fam = [s["id"] for s in t["scenarios"] if native.in_family(s, "zynthian")]
        self.assertTrue(fam and all(i.startswith("zy-") for i in fam))
        self.assertIn("zy-aeolus-native", fam)

    def test_the_native_hosts_run_only_the_rows_their_family_names(self):
        t = self.table()
        me = types.SimpleNamespace(table=t, args=types.SimpleNamespace(
            hosts=list(bench.ALL_HOSTS), scenarios=["idle", "zy-aeolus-native"], stress="none"))
        rows = bench.Runner.plan(me)
        self.assertEqual(sorted((s["id"], h) for s, h, _, _, _ in rows),
                         sorted([("idle", h) for h in bench.HOSTS] + [("zy-aeolus-native", "H5")]))

    def test_an_unresolved_item_is_unsupported_naming_it(self):
        t = self.table()
        cat = bench.Catalog(t, None)
        with self.assertRaisesRegex(bench.Refused, "Aeolus"):
            cat.for_host("zy-aeolus", "H2")

    def test_chords_are_the_notes_asked(self):
        self.assertEqual(native.chords(1), ["80000", "0", "48", "70000"])
        self.assertEqual(len(native.chords(16)), 1 + 3 * 16)
        for bad in (0, 33, "8"):
            with self.assertRaises(ValueError):
                native.chords(bad)

    def test_a_command_naming_a_value_it_lacks_is_refused_by_name(self):
        with self.assertRaisesRegex(ValueError, "sf2"):
            native.fill(["fluidsynth", "{sf2}"], {"rate": 48000})
        self.assertEqual(native.fill(["x", "-r", "{rate}"], {"rate": 96000}), ["x", "-r", "96000"])

    def test_zynaddsubfx_takes_the_cell_s_block_as_zynthian_does_and_keeps_its_oscillator(self):
        # zynthian_engine_zynaddsubfx.py: `zynaddsubfx -r <rate> -b <blocksize> ...`. zynaddsubfx's -o is the
        # ADsynth oscillator size, not the block: -o {frames} shrank it from 1024 to the block (256 at 48 kHz) and made
        # the native row cheaper than the engine Zynthian runs and than the hosted LV2 row (default 1024)
        argv = native.fill(el.NATIVE["zynaddsubfx"]["command"], {"rate": 48000, "frames": 256})
        self.assertEqual(argv[argv.index("-b") + 1], "256")
        self.assertEqual(argv[argv.index("-r") + 1], "48000")
        self.assertNotIn("-o", argv)


H0_ROW = {"id": "strip16", "title": "16 native strips", "host": "H0", "rate": 48000, "frames": 128,
          "plugins": ["native-strip"], "instances": 16, "status": "ok", "note": "", "dsp_load_avg": 4.2,
          "dsp_load_max": 6.1, "samples": 60, "us_per_lane": 5.0, "period_us": 2666.7, "cycle_end_p50": 80.0,
          "cycle_end_p99": 110.0, "cycle_end_p999": 150.0, "cycle_end_max": 300.0, "misses_per_hour": 0.0,
          "xruns": 0, "rss_mb": 3.1, "pss_mb_total": 1.0, "pss_split": {"engine": 1.0}, "add_ms": None,
          "recover_ms": None}


def strip_script(d, rows, code=0):
    """a stand-in strip-native-bench printing `rows` (a banner line first, which the reader skips)"""
    path = os.path.join(d, "strip-native-bench.sh")
    with open(path, "w") as f:
        f.write("#!/bin/sh\necho 'strip-native-bench: args' \"$@\"\n")
        for r in rows:
            f.write("cat <<'EOF'\n%s\nEOF\n" % json.dumps(r))
        f.write("exit %d\n" % code)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


class StripNative(unittest.TestCase):
    def runner(self, path):
        return types.SimpleNamespace(args=types.SimpleNamespace(native_strip_bench=path, window=60),
                                     blank_row=lambda *a: bench.Runner.blank_row(None, *a))

    def scenario(self):
        return {"id": "strip16", "title": "16 omx-strip instances", "plugins": ["omx-strip"], "repeat": 16}

    def test_no_path_is_unsupported_and_says_so(self):
        r = native.strip_row(self.runner(None), bench, self.scenario(), None, 48000, 128)
        self.assertEqual(r["status"], "unsupported")
        self.assertIn("--native-strip-bench", r["note"])

    def test_the_cell_row_is_taken_with_the_scenario_s_id(self):
        d = tempfile.mkdtemp()
        other = dict(H0_ROW, rate=96000)
        r = native.strip_row(self.runner(strip_script(d, [other, H0_ROW])), bench, self.scenario(), None, 48000, 128)
        self.assertEqual(r["status"], "ok", r["note"])
        self.assertEqual((r["host"], r["rate"], r["us_per_lane"], r["title"]),
                         ("H0", 48000, 5.0, "16 omx-strip instances"))
        errors = []
        validate.check(r, ROW_SCHEMA, [], errors)
        self.assertEqual(errors, [])

    def test_a_row_that_breaks_the_schema_fails_naming_the_rule(self):
        d = tempfile.mkdtemp()
        r = native.strip_row(self.runner(strip_script(d, [dict(H0_ROW, dsp_load_avg=-1)])), bench, self.scenario(),
                             None, 48000, 128)
        self.assertEqual(r["status"], "failed")
        self.assertIn("dsp_load_avg:minimum", r["note"])

    def test_a_row_of_another_host_fails(self):
        d = tempfile.mkdtemp()
        r = native.strip_row(self.runner(strip_script(d, [dict(H0_ROW, host="H2")])), bench, self.scenario(), None,
                             48000, 128)
        self.assertEqual(r["status"], "failed")
        self.assertIn("not H0", r["note"])

    def test_no_row_for_the_cell_fails(self):
        d = tempfile.mkdtemp()
        r = native.strip_row(self.runner(strip_script(d, [H0_ROW])), bench, self.scenario(), None, 192000, 128)
        self.assertEqual(r["status"], "failed")
        self.assertIn("no row for 16 strips at 192000/128", r["note"])

    def test_an_exit_that_is_not_zero_fails_with_it(self):
        d = tempfile.mkdtemp()
        r = native.strip_row(self.runner(strip_script(d, [H0_ROW], code=3)), bench, self.scenario(), None, 48000, 128)
        self.assertEqual(r["status"], "failed")
        self.assertIn("exited 3", r["note"])

    def test_the_argv_is_the_contract(self):
        self.assertEqual(native.strip_argv("/x", 96, 192000, 256, 60),
                         ["/x", "--lanes", "96", "--rate", "192000", "--frames", "256", "--seconds", "60"])
        with self.assertRaises(ValueError):
            native.strip_argv("/x", 0, 48000, 128, 60)


class Engine(unittest.TestCase):
    """NativeEngine against a stand-in graph: the engine's client appears a poll after its start"""

    def bm(self, graphs, which=True):
        calls = []
        seq = iter(graphs)
        last = {"g": {}}

        def ports(_env):
            last["g"] = next(seq, last["g"])
            return last["g"]

        def run(argv, _env):
            calls.append(argv)
            return ""
        m = types.SimpleNamespace(shutil=types.SimpleNamespace(which=lambda _p: which), ports=ports, run=run,
                                  READY_LIMIT_S=2.0, Refused=bench.Refused, Failed=bench.Failed,
                                  client_ports=bench.client_ports, descendants=lambda _p: [], alive=lambda _p: True)
        return m, calls

    def procs(self):
        spawned = []

        def spawn(argv, name, env=None):
            spawned.append(argv)
            return types.SimpleNamespace(poll=lambda: None, pid=4242, returncode=None)
        return types.SimpleNamespace(spawn=spawn, stop=lambda p: None), spawned

    def test_the_engine_starts_filled_for_the_cell_and_gets_the_chords(self):
        eng_g = {"zynaddsubfx": {"audio_out": ["zynaddsubfx:out_1", "zynaddsubfx:out_2"],
                                 "midi_in": ["zynaddsubfx:midi_input"]}}
        bm, calls = self.bm([{}, eng_g, dict(eng_g, seq5={"midi_out": ["seq5:out"]})])
        procs, spawned = self.procs()
        spec = {"command": ["zynaddsubfx", "-o", "{frames}", "-r", "{rate}"], "vars": {}, "midi": True}
        e = native.NativeEngine(spec, bm, procs, {}, 96000, 128, 8, "zy-zynaddsubfx-native")
        self.assertEqual(e.start(), "zynaddsubfx")
        self.assertEqual(spawned[0], ["zynaddsubfx", "-o", "128", "-r", "96000"])
        self.assertEqual(spawned[1][:2], ["jack_midiseq", "seq5"])
        self.assertEqual(len(spawned[1]), 2 + 1 + 3 * 8)
        self.assertIn(["jack_connect", "seq5:out", "zynaddsubfx:midi_input"], calls)

    def test_a_missing_program_is_unsupported(self):
        bm, _ = self.bm([{}], which=False)
        procs, _ = self.procs()
        with self.assertRaisesRegex(bench.Refused, "aeolus is not installed"):
            native.NativeEngine({"command": ["aeolus"]}, bm, procs, {}, 48000, 128, 1).start()

    def test_an_engine_that_never_shows_a_client_fails_naming_it(self):
        bm, _ = self.bm([{}])
        procs, _ = self.procs()
        with self.assertRaisesRegex(bench.Failed, "no JACK client"):
            native.NativeEngine({"command": ["aeolus"]}, bm, procs, {}, 48000, 128, 1).start()


class EnginesListCli(unittest.TestCase):
    def test_from_a_saved_page_writes_the_family_and_prints_the_object(self):
        d = tempfile.mkdtemp()
        out = os.path.join(d, "fam.json")
        p = subprocess.run([sys.executable, "-I", TOOL,
                            "--from", PAGE, "--out", out], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        obj = json.loads(p.stdout)
        self.assertEqual(len(obj["items"]), 42)
        self.assertIn("listed 42, new 0, removed 0", p.stderr)
        with open(out) as f:
            self.assertEqual(len(json.load(f)["scenarios"]), 62)  # 60 + Sfizz on 8 channels, Pianoteq on 4

    def test_an_unreadable_page_exits_2(self):
        p = subprocess.run([sys.executable, "-I", TOOL,
                            "--from", "/nonexistent", "--out", "/dev/null"], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 2)



class NativeWindow(unittest.TestCase):
    """measure_window reads the xrun counters as the host rows do: window_xruns answers (xruns, counters, note); the
    native window unpacked two and every H5 row of the Pi 5 run of 4 December failed with "too many values to
    unpack (expected 2)" (FluidSynth and setBfree started and played)"""

    def test_the_window_of_a_native_engine_reads_three_values(self):
        bm = types.SimpleNamespace(
            Failed=bench.Failed, samples=lambda pids: {1: {"rss": 2048, "pss": 1024, "ticks": 5, "vol": 1, "invol": 0}},
            jack_log_xruns=bench.jack_log_xruns, jack_log_xrun_lines=lambda p, o: (0, 0, o),
            window_xruns=bench.window_xruns, alive=lambda p: True, process_set=lambda c, a: [], CLK_TCK=100)
        runner = types.SimpleNamespace(probe=types.SimpleNamespace(count=lambda: 0), jack_log=None, jack_log_end=0,
                                       dsp_window=lambda w: [1.0, 2.0], args=types.SimpleNamespace(window=2))
        r, notes = {}, []
        native.measure_window(runner, bm, lambda: [1], r, 48000, 256, notes)
        self.assertEqual(r["xruns"], 0)
        self.assertEqual(r["dsp_load_avg"], 1.5)
        self.assertIn("xruns_clients", r)

if __name__ == "__main__":
    unittest.main()
