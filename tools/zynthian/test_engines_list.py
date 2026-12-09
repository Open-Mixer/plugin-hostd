#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""engines-list.py reads its pinned list from the one bench plugin inventory (plugin-qualification-db's
bench-plugins.json, its `zynthian` rows) and carries no plugin table or per-plugin branch of its own
(openmixer-ops audits 2026-12-07 and 2026-12-09, the engines-list and bench-inventory rows).

    python3 -m unittest tools/zynthian/test_engines_list.py
"""
import importlib.util
import json
import os
import re
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "engines-list.py")


def load():
    spec = importlib.util.spec_from_file_location("engines_list", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# the shape of plugin-qualification-db's inventory, three rows of it as they are there
INVENTORY = {
    "schema": "plugin-qualification-bench-plugins/1",
    "plugins": {
        "pianoteq": {"name": "Pianoteq 9", "lv2": "https://www.modartt.com/lv2/Pianoteq9",
                     "match": ["modartt\\.com/lv2/pianoteq"], "needs": "pianoteq",
                     "benches": {"zynthian": {"slug": "pianoteq", "group": "synth", "name": "Pianoteq"},
                                 "desk": {"key": "pianoteq"}}},
        "fluidsynth": {"name": "FluidSynth", "match": ["fluidplug_fluidgm", "fluidplug", "fluidsynth"],
                       "benches": {"zynthian": {"slug": "fluidsynth", "group": "native"}}},
        "calf": {"name": "Calf Studio Gear", "match": ["calf\\.sourceforge\\.net/plugins/"], "collection": True,
                 "exclude": "/(Monosynth|Organ)$", "benches": {"zynthian": {"slug": "calf", "group": "effect"}}},
        "surge": {"name": "Surge XT", "clap": "SurgeXT.clap#org.surge-synth-team.surge-xt",
                  "match": ["surge-?xt"], "benches": {"zynthian": {"slug": "surge", "group": "synth"}}},
        "desk-only": {"name": "Desk only", "match": ["x"], "benches": {"desk": {"key": "x"}}},
    },
}


class OneInventory(unittest.TestCase):
    def test_no_plugin_table_or_branch_in_the_tool(self):
        src = open(TOOL, encoding="utf-8").read()
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        table = re.search(r"(?m)^PINNED\s*=\s*\{", code)
        self.assertIsNone(table, "a pinned plugin table in engines-list.py")
        self.assertEqual(re.findall(r"slug\s*==\s*[\"'][a-z0-9-]+[\"']", code), [],
                         "a branch on one plugin's slug in engines-list.py")

    def test_pinned_from_the_inventory(self):
        m = load()
        p = m.pinned_from(INVENTORY)
        self.assertEqual(sorted(p), ["calf", "fluidsynth", "pianoteq", "surge"])  # desk-only rows are not zynthian's
        self.assertEqual(p["pianoteq"], {"group": "synth", "name": "Pianoteq", "lv2": "modartt\\.com/lv2/pianoteq",
                                         "needs": "pianoteq"})
        self.assertEqual(p["fluidsynth"]["lv2"], ["fluidplug_fluidgm", "fluidplug", "fluidsynth"])
        self.assertEqual(p["fluidsynth"]["name"], "FluidSynth")
        self.assertEqual((p["calf"]["collection"], p["calf"]["exclude"]), (True, "/(Monosynth|Organ)$"))
        self.assertEqual(p["surge"]["clap"], "SurgeXT.clap#org.surge-synth-team.surge-xt")

    def test_needs_is_data(self):
        m = load()
        p = m.pinned_from(INVENTORY)
        self.assertEqual(m.plugin_entry("pianoteq", None, p).get("needs"), "pianoteq")
        self.assertNotIn("needs", m.plugin_entry("surge", None, p))

    def test_inventory_file_read_and_missing_refused(self):
        m = load()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "bench-plugins.json")
            with open(path, "w") as f:
                json.dump(INVENTORY, f)
            self.assertIn("calf", m.load_pinned(path))
            with self.assertRaises(m.Refused):
                m.load_pinned(os.path.join(d, "absent.json"))


if __name__ == "__main__":
    unittest.main()
