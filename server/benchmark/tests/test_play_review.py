import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from server.benchmark.play_review import export, play_choices


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_play_requests_are_not_choices(self):
        manifest = {"mode": "play", "play_conditions": {"keep_arena": True}, "play": {"rounds": 2, "decisions": 3}}
        (self.root / "report.json").write_text(json.dumps({"manifest": manifest}))
        events = [
            {"kind": "play"}, {"kind": "model_request"}, {"kind": "model_request"},
            {"kind": "decision", "do": {"kind": "act", "action": "collectBlocks", "args": ["oak_log", 1]}},
            {"kind": "model_request", "purpose": "reflect"}, {"kind": "reflect", "added": 2},
            {"kind": "play"}, {"kind": "model_request"},
            {"kind": "decision", "do": {"kind": "write", "code": "private"}},
        ]
        (self.root / "trace.jsonl").write_text("\n".join(
            json.dumps(dict(t=100 + i, **e)) for i, e in enumerate(events)))
        result = export(self.root)
        self.assertTrue(result["matches_manifest"])
        self.assertEqual(result["play_conditions"], {"keep_arena": True})
        first, second = result["rounds"]
        self.assertEqual(first["opening"], ["collectBlocks:oak_log"])
        self.assertEqual(second["events"][1]["line"], 9)
        self.assertEqual(second["events"][1]["seconds"], 8)
        self.assertNotIn("private", json.dumps(result))

    def test_preparation_counts_only_direct_choices(self):
        rounds = [{"choices": {"collectBlocks:oak_log": 1, "craftRecipe:stick": 2, "skill:make_stick": 4}},
                  {"choices": {"craftRecipe:stick": 3, "craftRecipe:chest": 1, "end": 1}}]
        self.assertEqual(play_choices(rounds), dict(decisions=12, preparation=6,
                         craft_targets=["chest", "stick"], skill_choices=4))
        self.assertEqual(play_choices([])["decisions"], 0)

    def test_missing_trace_differs_from_no_decision(self):
        trials = [dict(task="a", seed=11, repeat=i) for i in range(2)]
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "loop"}, "trials": trials}))
        trial = self.root / "a-s11-r0"
        trial.mkdir()
        (trial / "trace.jsonl").touch()
        first, second = export(self.root)["trials"]
        self.assertEqual(first["rounds"], [])
        self.assertIsNone(second["rounds"])
