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

    def test_collection_evidence_does_not_count_as_a_choice_or_include_raw_output(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        result = dict(kind="action_done", action_id=7, in_skill=2, output="private", summary="private",
                      collection=dict(block="gold_ore", requested=3, reported=1, status="partial", log="private"),
                      changed={"raw_gold": 1})
        events = [dict(kind="play", t=100), dict(kind="world_event", t=105, event=result)]
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        index = export(self.root)
        self.assertEqual(index["direct_choices"]["decisions"], 0)
        self.assertEqual(index["rounds"][0]["events"][-1],
                         dict(kind="collection", line=2, seconds=5, action_id=7, in_skill=2,
                              block="gold_ore", requested=3, reported=1, status="partial", changed={"raw_gold": 1}))
        self.assertNotIn("private", json.dumps(index))

    def test_continuation_indexes_the_same_action_without_counting_an_extra_choice(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        events = [dict(kind="play", t=1),
                  dict(kind="decision", t=2, do=dict(kind="act", action="collectBlocks", args=["oak_log", 8])),
                  dict(kind="world_continued", t=3, action_id=7, command="private")]
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        index = export(self.root)
        self.assertEqual(index["direct_choices"]["decisions"], 1)
        self.assertEqual(index["rounds"][0]["events"][-1],
                         dict(kind="world_continued", line=3, seconds=2, action_id=7))
        self.assertNotIn("private", json.dumps(index))

    def test_pickup_snapshots_are_separate_from_decisions_and_each_other(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        drop = {"item": "oak_log", "count": 2, "extra": "private"}
        snapshots = [dict(kind="world_event", t=10+i, event=dict(kind="pickup_sample", phase=phase,
                     inventory={"oak_log": count}, nearby=nearby, action_id=7))
                     for i, (phase, count, nearby) in enumerate([
                         ("finish", 6, [drop, {"item": "oak_log", "count": 1}]),
                         ("observe", 6, [drop]), ("before_action", 8, [])])]
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, snapshots)), encoding="utf-8")
        index = export(self.root)
        samples = index["rounds"][0]["events"]
        self.assertEqual([s["nearby_counts"].get("oak_log", 0) for s in samples], [3, 2, 0])
        self.assertEqual(index["direct_choices"]["decisions"], 0)
        self.assertNotIn("private", json.dumps(index))

    def test_world_trace_keeps_dig_route_and_body_time_without_counting_decisions(self):
        trial = dict(task='lab_route_log_near', seed=7101, repeat=0)
        (self.root / 'report.json').write_text(json.dumps(dict(manifest=dict(mode='world'), trials=[trial])))
        directory = self.root / 'lab_route_log_near-s7101-r0'
        directory.mkdir()
        records = [dict(kind='pickup_dig', at=102.003, plugin=False, action_id=2, extra='private'),
                   dict(kind='pickup_drop', at=102.006, entity=7, action_id=2),
                   dict(kind='pickup_approach', at=102.01, entity=7, action_id=2),
                   dict(kind='pickup_arrive', at=102.7, entity=7, action_id=2, bot_position=[2, 74, 0]),
                   dict(kind='pickup_notice', at=103, entity=7, action_id=2),
                   dict(kind='pickup_place', at=103.4, action_id=2, during=3, building=True, block='cobblestone'),
                   dict(kind='action_done', at=104, action_id=2,
                        collection=dict(drop_sync=dict(ms=3, extra='private')))]
        events = [dict(t=100, kind='world_joined', immediate_dig=False)] + [dict(t=105, kind='world_event', event=r) for r in records]
        (directory / 'trace.jsonl').write_text('\n'.join(map(json.dumps, events)))
        row = export(self.root)['trials'][0]['rounds'][0]
        self.assertEqual(row['choices'], {})
        joined, dig, drop, approach, arrive, notice, placed, done = row['events']
        self.assertEqual((placed['block'], placed['building'], placed['during']), ('cobblestone', True, 3))
        self.assertEqual(approach['entity'], arrive['entity'])
        self.assertEqual(arrive['bot_position'], [2, 74, 0])
        self.assertIs(joined['immediate_dig'], False)
        self.assertEqual((dig['seconds'], dig['body_seconds'], dig['plugin']), (5, 2.003, False))
        self.assertEqual(drop['entity'], notice['entity'])
        self.assertEqual(done['drop_sync'], {'ms': 3})
        self.assertNotIn('private', json.dumps(row))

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
