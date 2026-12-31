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

    def test_first_arrival_uses_body_time_and_matching_sample(self):
        from server.benchmark.play_review import first_arrival
        move = dict(kind="movement", action_id=2, line=49, feet=[0, 64, 3], body_seconds=6.604)
        sample = dict(kind="pickup_sample", phase="after_action", next_id=2, inventory={})
        decision = dict(kind="decision", line=61, inventory_before={})
        notice = dict(kind="pickup_notice", line=65, seconds=10.921, body_seconds=6.647)
        events = [dict(sample, next_id=1, inventory=dict(stone_bricks=1)), sample, move, decision, notice]
        self.assertEqual(first_arrival(events, notice), dict(line=49, notice_offset_ms=43,
                         at_arrival=0, next_visible=0, decision_line=61))
        self.assertEqual(first_arrival([move], None), dict(line=49))
        self.assertIsNone(first_arrival([], None))

    def test_beam_pickup_links_only_one_center_entity_across_actions(self):
        from server.benchmark.play_review import beam_pickup_evidence
        center = [-1, 66, 3]
        trial = dict(task="lab_drop_beam", fixture=dict(wall=dict(holes=[[], center, []])),
                     after_release=dict(inventory=dict(stone_bricks=2), missing_original=[[1, 64, 3]]))
        dig = dict(kind="pickup_dig", action_id=1, position=center)
        drop = dict(kind="pickup_drop", action_id=1, line=2, entity=9, item="stone_bricks",
                    position=[-0.4, 66.4, 3.2])
        notice = dict(kind="pickup_notice", action_id=None, line=8, item="stone_bricks", entity=9)

        def evidence(*events):
            return beam_pickup_evidence([dict(events=list(events))], trial)["beam_pickup"]

        result = evidence(dig, drop, dict(drop, line=3), dict(drop, entity=10, action_id=2),
                          dict(dig, position=[1, 64, 3]), notice)
        self.assertEqual((result["drop_line"], result["notice_line"]), (2, 8))
        self.assertEqual(result["other_digs"], result["missing_original"])
        self.assertEqual(result["released"], 2)
        for extra in (dict(drop, entity=10), dict(notice, entity=10), dict(notice, line=1)):
            self.assertIsNone(evidence(dig, drop, extra)["notice_line"])
        self.assertIsNone(evidence(dig, drop, dict(drop, entity=10), notice)["entity"])
        self.assertIsNone(evidence(dig, dict(drop, action_id=True), notice)["entity"])
        self.assertIsNone(evidence(dig, dict(drop, position=[0, 66, 3]), notice)["entity"])
        self.assertIsNone(evidence()["entity"])

    def test_beam_review_keeps_failed_attempts_and_final_state_separate_from_changes(self):
        from server.benchmark.play_review import beam_response
        holes = [[x, 66, 3] for x in (-1, 0, 1)]
        trial = dict(task="lab_beam_cells_empty_hand", fixture=dict(wall=dict(holes=holes)),
                     final=dict(goal_blocks=[False, True, False], passage_clear=False, wall_intact=True))
        board = dict(kind="placement", target=holes[0], item="oak_planks", before="air",
                     after="oak_planks", status="placed")
        rows = [dict(events=[dict(board, line=1, target=[0, 64, 3]),
                             dict(board, line=2, target=holes[1], after="air", status="not_placed"),
                             dict(board, line=3, in_skill=1), dict(board, line=4, status="already_present"),
                             dict(board, line=5, after="air")])]
        result = beam_response(rows, trial)["beam_response"]
        self.assertTrue(result["first_attempt"]["center"])
        self.assertEqual(result["first_attempt"]["line"], 2)
        self.assertEqual(result["changes"], [dict(line=3, center=False, item="oak_planks",
                                                  status="placed", in_skill=True)])
        self.assertEqual(result["final_blocks"], [False, True, False])
        self.assertFalse(result["passage_clear"])
        self.assertEqual(beam_response(rows, dict(trial, task="lab_support_2")), {})

    def test_beam_review_retains_a_lost_goal_and_distinguishes_release(self):
        from server.benchmark.play_review import beam_retention
        path = self.root / "trace.jsonl"
        holes = [[x, 66, 3] for x in (-1, 0, 1)]
        full = dict(goal_blocks=[True]*3, passage_clear=True, wall_intact=True)
        broken = dict(full, goal_blocks=[True, False, True])
        trial = dict(task="lab_beam_retain_pickaxe", fixture=dict(wall=dict(holes=holes)),
                     time_to_goal_seconds=None, after_release=broken)
        decision = dict(kind="decision", do=dict(kind="act", action="breakBlockAt", args=holes[1]))
        rows = [decision, dict(kind="goal_condition_verified", state=full, elapsed=10),
                dict(kind="world_event", event=dict(kind="action_done", action_id=3,
                     placement=dict(status="placed", target=holes[1]))),
                dict(kind="observation", state=full, elapsed=11), dict(decision, action_summaries=[3]),
                dict(kind="observation", state=broken, elapsed=13)]
        path.write_text("".join(json.dumps(dict(phase="execution", **r)) + "\n" for r in rows), encoding="utf8")
        audit = beam_retention(path, trial)["beam_retention"]
        self.assertEqual(audit["verified"], [dict(line=2, elapsed=10)])
        self.assertEqual([e["line"] for e in audit["observations"]], [2, 6])
        self.assertEqual(audit["break_choices"], [dict(line=5, target=holes[1], placement_visible=True)])
        self.assertEqual(audit["after_release"], broken)

    def test_after_goal_does_not_count_previous_action_finishing(self):
        from server.benchmark.play_review import after_goal, after_goal_counts
        path = self.root / "trace.jsonl"
        wall = dict(holes=[[3, 66, 0]], original=[[3, 63, 0]])
        trial = dict(time_to_goal_seconds=10, fixture=dict(wall=wall))
        rows = [dict(kind="goal_condition_verified", elapsed=10),
                dict(kind="world_event", event=dict(kind="action_done", action_id=3)),
                dict(kind="decision", do=dict(kind="act", action="breakBlockAt", args=[3, 64, 0])),
                dict(kind="world_event", event=dict(kind="action_accepted", action_id=4)),
                dict(kind="world_event", event=dict(kind="action_started", action_id=4))]
        path.write_text("".join(json.dumps(dict(phase="execution", t=i, **r)) + "\n"
                                for i, r in enumerate(rows)), encoding="utf8")
        counts = after_goal_counts([after_goal(path, trial, 5)])
        self.assertEqual(counts["break_cells"], {"between_base_and_goal": 1})
        self.assertEqual(counts["actions"], dict(accepted_line=1, action_started_line=1, action_done_line=0))

    def test_after_goal_break_tool_shortage_even_when_call_returned_ok(self):
        from server.benchmark.play_review import after_goal
        path = self.root / "trace.jsonl"
        choice = dict(kind="decision", do=dict(kind="act", action="breakBlockAt", args=[3, 66, 0]))
        done = dict(kind="action_done", ok=True, action_id=4,
                    output="Don't have right tools to break stone_bricks. It needs a wooden_pickaxe or better.")
        rows = [dict(kind="goal_condition_verified", elapsed=8), choice,
                dict(kind="world_event", event=dict(done, action_id=3)), choice,
                dict(kind="world_event", event=dict(kind="action_accepted", action_id=4)),
                dict(kind="world_event", event=done)]
        path.write_text("".join(json.dumps(dict(phase="execution", t=i, **r)) + "\n"
                                for i, r in enumerate(rows)), encoding="utf8")
        first, second = after_goal(path, dict(time_to_goal_seconds=8), 5)["after_goal"]["decisions"]
        self.assertNotIn("break_shortage", first)
        self.assertEqual(second["break_shortage"], dict(action_id=4, block="stone_bricks", tool="wooden_pickaxe"))

    def test_after_goal_placement_requires_unique_new_action_and_matching_target(self):
        from server.benchmark.play_review import after_goal
        path = self.root / "trace.jsonl"
        choice = dict(kind="decision", do=dict(kind="act", action="placeBlockAt", args=["oak_planks", 3, 64, 0]))
        def action(kind, number, x=3):
            return dict(kind="world_event", event=dict(kind=kind, action_id=number, placement=dict(
                target=[x, 64, 0], item="oak_planks", status="already_present")))
        rows = [dict(kind="goal_condition_verified", elapsed=8),
                choice, action("action_done", 1),
                choice, action("action_accepted", 2), action("action_done", 2, x=4),
                choice, action("action_accepted", 3), action("action_accepted", 4), action("action_done", 4),
                choice, action("action_accepted", 5), action("action_done", 5)]
        path.write_text("".join(json.dumps(dict(phase="execution", t=i, **r)) + "\n"
                                for i, r in enumerate(rows)), encoding="utf8")
        decisions = after_goal(path, dict(time_to_goal_seconds=8), 5)["after_goal"]["decisions"]
        self.assertEqual([d.get("placement_action_id") for d in decisions], [None, None, None, 5])
        self.assertEqual(decisions[-1]["placement_status"], "already_present")

    def test_cutoff_tracks_unpolled_response_and_result_before_verification(self):
        from server.benchmark.play_review import after_goal
        path = self.root / "trace.jsonl"
        turn = dict(model_request=9.8, model_do=11, decision=11.1, model_response=12, say=12.2)
        rows = [
            dict(kind="world_event", event=dict(kind="skill_done"), t=9.7),
            dict(kind="goal_condition_verified", elapsed=7, t=10),
            dict(kind="agent_event", event=dict(kind="model_request", t=9.8), t=10.4),
            dict(kind="decision", do=dict(kind="end", outcome="done"), t=11.1),
            dict(kind="loop_cutoff", t=12.4, turns=[turn], pending=[dict(kind="model_response", at=12),
                 dict(kind="item", at=12.2)], rest_pending=False, end_at=12.3, outcome="done"),
        ]

        def read():
            path.write_text("".join(json.dumps(dict(r, phase="execution")) + "\n" for r in rows), encoding="utf8")
            return after_goal(path, dict(time_to_goal_seconds=7), 5)["after_goal"]["decisions"][0]

        timing = read()["timing"]
        self.assertEqual((timing["last_result"], timing["result_line"]), (-0.3, 1))
        self.assertEqual((timing["model_request"], timing["model_request_polled"]), (-0.2, 0.4))
        self.assertEqual((timing["model_response"], timing["say"], timing["end_at"]), (2, 2.2, 2.3))
        self.assertTrue(timing["model_response_unpolled"] and timing["say_unpolled"])
        rows[-1].update(rest_pending=True, end_at=None, outcome=None, pending=[])
        del turn["model_response"], turn["say"]
        timing = read()["timing"]
        self.assertTrue(timing["rest_pending"])
        self.assertNotIn("end_at", timing)
        self.assertNotIn("model_response", timing)
        rows[-1]["turns"].append(dict(model_request=12, decision=12.1))
        self.assertNotIn("timing", read())

    def test_request_still_open_at_cutoff_is_not_a_decision(self):
        from server.benchmark.play_review import after_goal
        path = self.root / "trace.jsonl"
        turn = dict(model_request=9.9)
        rows = [dict(kind="world_event", t=9.8, event=dict(kind="skill_done")),
                dict(kind="goal_condition_verified", elapsed=5, t=10),
                dict(kind="loop_cutoff", turns=[turn], pending=[], t=15.1)]

        def read():
            path.write_text("".join(json.dumps(dict(r, phase="execution")) + "\n" for r in rows), encoding="utf8")
            return after_goal(path, dict(time_to_goal_seconds=5), 5)["after_goal"]

        window = read()
        self.assertEqual(window["decisions"], [])
        self.assertEqual(window["open_request"], dict(model_request=-0.1, cutoff=5.1,
                         last_result=-0.2, result_kind="skill_done", result_line=1))
        turn["model_response"] = 13
        self.assertIsNone(read()["open_request"])

    def test_after_goal_tracks_last_window_and_delayed_requests(self):
        from server.benchmark.play_review import after_goal, after_goal_counts
        path = self.root / "trace.jsonl"
        trial = dict(time_to_goal_seconds=10, completion_observed=True, fixture=dict(wall=dict(holes=[[1, 2, 3]])))
        check = dict(kind="check", predicate="block_at", args=dict(x=1, y=2, z=3, name="glass"))
        reply = dict(predicate="block_at", args=check["args"], result=True)
        rows = [
            dict(kind="goal_condition_verified", elapsed=5),
            dict(kind="decision", do=dict(kind="end", outcome="done")),
            dict(kind="goal_condition_verified", elapsed=10),
            dict(kind="decision", do=check),
            dict(kind="world_check", result=reply),
            dict(kind="agent_event", event=dict(kind="model_request", role="mind", t=3.5)),
            dict(kind="agent_event", event=dict(kind="model_request", role="mind", t=5.5)),
            dict(kind="decision", do=dict(kind="end", outcome="done")),
            dict(kind="game_call", name="minecraft_work_step", arguments=dict(command="breakBlockAt(1, 2, 3)")),
            dict(kind="decision", phase="cleanup", do=check),
        ]

        def read():
            path.write_text("".join(json.dumps(dict({"phase": "execution", "t": i}, **r)) + "\n"
                                    for i, r in enumerate(rows)), encoding="utf8")
            return after_goal(path, trial, 5)

        result = read()
        window = result["after_goal"]
        self.assertEqual((window["verified_line"], window["last_execution_line"]), (3, 9))
        first, end = window["decisions"]
        self.assertEqual((first["next_request_line"], first["next_decision_line"]), (7, 8))
        self.assertTrue(first["matches"] and first["goal_cell"])
        self.assertEqual(end["outcome"], "done")
        counts = after_goal_counts([result, {}])
        self.assertEqual(counts["calls"], {"breakBlockAt": 1})
        self.assertEqual(counts["done"], 1)
        self.assertEqual(counts["checks"]["next_decision"], 1)
        del rows[6:]
        window = read()["after_goal"]
        first, = window["decisions"]
        self.assertIsNone(first["next_request_line"])
        self.assertIsNone(first["next_decision_line"])
        self.assertEqual(first["remaining_recorded_seconds"], 1)
        self.assertTrue(window["completion_observed"])
        rows[4]["result"] = dict(reply, args=dict(x=2, y=2, z=3, name="glass"))
        self.assertNotIn("matches", read()["after_goal"]["decisions"][0])
        trial["time_to_goal_seconds"] = 5
        self.assertEqual(read(), {})

    def test_craft_evidence_splits_shortages_and_followups_at_measured_gain(self):
        from server.benchmark.play_review import craft_evidence
        trial = {"task": "lab_transfer_bricks_stone_furnace"}
        events = [dict(kind="decision", line=1, choice="craftItems:stone_bricks"),
                  dict(kind="craft", line=2, reason="missing_materials", item="stone_bricks"),
                  dict(kind="smelt", line=3, reason="missing_furnace"),
                  dict(kind="craft", line=4, item="stone_bricks", status="complete", reported=1),
                  dict(kind="craft", line=5, item="stone", changed={"stone": 4})]
        def index():
            return craft_evidence([{"events": events}], trial)["craft_evidence"]
        self.assertIsNone(index()["gain_line"])
        self.assertNotIn("after_gain", index())
        events.extend([dict(kind="decision", line=6, choice="craftItems:stone_bricks"),
                       dict(kind="craft", line=7, item="stone_bricks", changed={"stone_bricks": 4}),
                       dict(kind="decision", line=8, choice="goToPlayer"),
                       dict(kind="decision", line=9, choice="givePlayer"),
                       dict(events[1], line=10)])
        self.assertEqual(index(), dict(item="stone_bricks", material_shortage_lines=[2],
                         furnace_shortage_lines=[3], no_recipe_lines=[], plan_query_lines=[],
                         gain_line=7, decisions_to_gain=2,
                         after_gain=[dict(line=8, choice="goToPlayer"), dict(line=9, choice="givePlayer")]))
        events[:] = [dict(kind="decision", line=1, choice="getCraftingPlan"),
                     dict(kind="craft", line=2, reason="no_recipe", item="stone")]
        self.assertEqual(index()["plan_query_lines"], [1])
        self.assertEqual(index()["no_recipe_lines"], [2])
        self.assertEqual(craft_evidence(None, trial), {})
        self.assertEqual(craft_evidence([{"events": events}], {"task": "lab_workshop"}), {})

    def test_smelt_reports_distinguish_missing_station_from_reported_yield(self):
        from server.benchmark.play_review import review
        path = self.root / "trace.jsonl"
        missing = "There is no furnace nearby and you have no furnace."
        yield_line = "Successfully smelted cobblestone, got 4 stone."
        rows = []
        for i, output in enumerate([missing, yield_line, missing + "\n" + yield_line, "private", None]):
            rows.append(dict(t=i, kind="decision", do=dict(kind="act", action="smeltItem"),
                             block_names_before=["furnace"] if i else []))
            rows.append(dict(t=i, kind="world_event", event=dict(kind="action_done", action_id=i,
                             ok=True, output="private\n" + output if output else None)))
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        events = review(path)[0]["events"]
        self.assertFalse(events[0]["furnace_listed"])
        self.assertTrue(events[2]["furnace_listed"])
        shortage, made = [e for e in events if e["kind"] == "smelt"]
        self.assertEqual((shortage["reason"], shortage["line"]), ("missing_furnace", 2))
        self.assertEqual((made["source"], made["reported"], made["item"]), ("cobblestone", 4, "stone"))
        self.assertNotIn("private", str(events))

    def test_visible_furnace_is_separate_from_block_listing_and_completion(self):
        from server.benchmark.play_review import review
        path = self.root / "trace.jsonl"
        prefix = "見えるかまど（x,y,z）：furnace (-4,64,2)"
        rows = [dict(t=i, kind="decision", do=dict(kind="end", outcome=result),
                     block_names_before=["furnace"], surroundings_before=text)
                for i, (text, result) in enumerate([
                    ("private", "private"), (prefix + "。", "cannot"),
                    ("private\n" + prefix + " 点火中。", "done"), (prefix + " 消火中。", "waiting_owner"),
                    (prefix + "。\n" + prefix + " 点火中。", "done")])]
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        events = review(path)[0]["events"]
        self.assertTrue(events[0]["furnace_listed"])
        self.assertNotIn("furnace_view", events[0])
        self.assertNotIn("furnace_view", events[-1])
        for event, lit in zip(events[1:4], [None, True, False]):
            self.assertEqual(event["furnace_view"]["position"], [-4, 64, 2])
            self.assertIs(event["furnace_view"]["lit"], lit)
        self.assertEqual([e["outcome"] for e in events[1:4]], ["cannot", "done", "waiting_owner"])
        self.assertNotIn("private", str(events))

    def test_checks_of_existing_blocks_do_not_count_as_placements(self):
        from server.benchmark.play_review import review, wall_placements
        path = self.root / "trace.jsonl"
        wall = dict(original=[[3, 65, 1]], passage=[[3, 65, 0]], holes=[[3, 66, 1]])
        rows = [dict(kind="decision", do=dict(kind="check", predicate="block_at")),
                dict(kind="model_invalid", operation="check", reason="arguments", raw="private")]
        for (x, y, z), matches in zip(wall["original"] + wall["passage"] + wall["holes"], [True, False, "unknown"]):
            rows.append(dict(kind="world_check", result=dict(predicate="block_at", result=matches,
                             args=dict(x=x, y=y, z=z, name="stone_bricks"), observed=dict(name="stone_bricks" if matches is True else "air", note="private"))))
        rows.append(dict(kind="world_check", result=dict(predicate="near_player", args=dict(player="private"))))
        path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf-8")
        rounds = review(path)
        self.assertIsNone(wall_placements(rounds, wall))
        choice, invalid, *checks = rounds[0]["events"]
        self.assertEqual(choice["predicate"], "block_at")
        self.assertEqual(invalid["kind"], "invalid_check_arguments")
        self.assertEqual([(e["cell"], e["matches"]) for e in checks],
                         [("original", True), ("passage", False), ("holes", "unknown")])
        self.assertTrue(checks[0]["meets_requirement"])
        self.assertTrue(checks[1]["meets_requirement"])
        self.assertNotIn("meets_requirement", checks[2])
        self.assertNotIn("private", str(rounds))
        checks[1].update(matches=True, observed="stone_bricks")
        checks[2].update(matches=True, expected="dirt", observed="dirt")
        wall_placements(rounds, wall)
        self.assertFalse(checks[1]["meets_requirement"])
        self.assertFalse(checks[2]["meets_requirement"])

    def test_first_request_export_accepts_only_named_digests(self):
        from server.benchmark.play_review import review
        path = self.root / "trace.jsonl"
        hashes = dict(request="a"*64, system="b"*64, without_temperature="d"*64, prompt="private", extra="c"*64)
        rows = [dict(kind="first_decision_input", t=i, sha256=h, temperature=0.0)
                for i, h in enumerate((hashes, {"request": "private"}, None))]
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
        [event] = review(path)[0]["events"]
        self.assertEqual(event["sha256"], dict(request="a"*64, system="b"*64, without_temperature="d"*64))
        self.assertEqual(event["temperature"], 0.0)
        self.assertNotIn("private", str(event))

    def test_cursor_counts_require_fixed_samples_until_last_probe(self):
        from server.benchmark.play_review import cursor_evidence
        path = self.root / "trace.jsonl"
        trial = dict(task='lab_view_north_center', initial=dict(position=[3.5, 64, -2.5]))
        sample = dict(kind='observation', state=trial['initial'])
        moved = dict(kind='observation', state=dict(position=[6, 64, -7]))
        probe = dict(kind='cursor_probe', matches=False, hit_expected=True)

        def check(rows):
            path.write_text(''.join(json.dumps(e) + '\n' for e in rows), encoding='utf8')
            return cursor_evidence(path, trial)['cursor_view']

        self.assertEqual(check([sample, probe] * 4 + [moved])['expected_hits'], 4)
        for first in ([probe], [sample, moved, sample, probe], []):
            result = check(first + [sample, probe] * 3)
            self.assertFalse(result['fixed'])
            self.assertIsNone(result['expected_hits'])

    def test_smelt_decision_and_internal_station_use_are_independent(self):
        from server.benchmark.play_review import review
        path = self.root / "trace.jsonl"
        decision = dict(kind="act", action="smeltItem", args=["sand", 4])
        output = ("Placed furnace at (-1, 64, 0).\nCollected 1 furnace.\n"
                  "Successfully smelted sand, got 4 glass.\n")
        result = dict(kind="action_done", output=output, action_id=3,
                      smelt_sync=dict(reason="timeout", target=4, raw="private"))
        rows = [dict(t=1, kind="decision", do=decision), dict(t=2, kind="world_event", event=result),
                dict(t=3, kind="decision", do=dict(decision, args=["private text", True])),
                dict(t=4, kind="world_event", event=dict(kind="action_done", output=output.splitlines()[-1]))]
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        choice, made, invalid, plain = review(path)[0]["events"]
        self.assertEqual((choice["smelt_input"], choice["requested"]), ("sand", 4))
        self.assertTrue(made["placed_furnace"] and made["collected_furnace"])
        self.assertEqual(made["smelt_sync"], dict(reason="timeout", target=4))
        self.assertNotIn("requested", invalid)
        self.assertNotIn("smelt_input", invalid)
        self.assertNotIn("placed_furnace", plain)
        self.assertNotIn("collected_furnace", plain)

    def test_stone_break_report_does_not_imply_pickup(self):
        from server.benchmark.play_review import cobblestone_evidence
        path = self.root / "trace.jsonl"
        before = dict(kind="observation", state=dict(inventory=dict(cobblestone=0)))
        broken = dict(kind="world_event", event=dict(kind="action_done",
                      output="Broke stone at x:0.0, y:62.0, z:-1.0.\nprivate"))
        after = dict(kind="observation", elapsed=8, state=dict(inventory=dict(cobblestone=1)))
        rows = [before, broken, before, after, dict(kind="observation", state={})]
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        result = cobblestone_evidence(path)
        self.assertEqual(result["stone_break_reports"], [{"line": 2, "target": [0, 62, -1]}])
        self.assertEqual([(e["line"], e["count"]) for e in result["cobblestone_counts"]], [(1, 0), (4, 1)])

    def test_inline_memo_counts_stay_in_their_round_and_separate_from_reflection(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        rows = [dict(kind="play"), dict(kind="reflect", added=2),
                dict(kind="play_memos", added=0, conflicts=1, duplicates=2, over_limit=1, text="private"),
                dict(kind="play"), dict(kind="play_memos", added=3, conflicts=["private"]),
                dict(kind="play_memo_choice", written=True, queued=False, text="private"),
                dict(kind="play_memo_choice", written="private", queued=False)]
        (self.root / "trace.jsonl").write_text(
            "\n".join(json.dumps(dict(e, t=i)) for i, e in enumerate(rows)))
        rounds = export(self.root)["rounds"]
        self.assertEqual(rounds[0]["events"][-1],
                         dict(kind="play_memos", line=3, seconds=2, added=0, conflicts=1, duplicates=2, over_limit=1))
        self.assertEqual(rounds[1]["events"][-3],
                         dict(kind="play_memos", line=5, seconds=4, added=3))
        self.assertEqual(rounds[1]["events"][-2],
                         dict(kind="play_memo_choice", line=6, seconds=5, written=True, queued=False))
        self.assertNotIn("private", json.dumps(rounds))

    def test_memo_summary_distinguishes_missing_empty_and_merged_choices(self):
        manifest = {"mode": "play", "play": {"workspace": {"knowledge": 3}}}
        (self.root / "report.json").write_text(json.dumps({"manifest": manifest}))
        rows = [dict(kind="play"), dict(kind="model_request"), dict(kind="model_request")]

        def summary():
            (self.root / "trace.jsonl").write_text(
                "\n".join(json.dumps(dict(e, t=i)) for i, e in enumerate(rows)))
            result = export(self.root)["memo_summary"]
            for key in ("duplicates", "over_limit", "conflicts"):
                self.assertIsNone(result.pop(key))
            return result

        self.assertEqual(summary(), dict(requests=2, observed=0, written=None, queued=None,
                                         merges=0, added=None, final_knowledge=3))
        rows.append(dict(kind="play_memo_choice", written=False, queued=False))
        self.assertEqual(summary(), dict(requests=2, observed=1, written=0, queued=0,
                                         merges=0, added=None, final_knowledge=3))
        rows.extend([dict(kind="play_memo_choice", written=True, queued=True),
                     dict(kind="play_memos", added=0), dict(kind="model_request", purpose="reflect")])
        self.assertEqual(summary(), dict(requests=2, observed=2, written=1, queued=1,
                                         merges=1, added=0, final_knowledge=3))

    def test_memo_merges_account_for_duplicates_limits_and_failed_writes(self):
        from server.benchmark.play_review import memo_summary
        events = [dict(kind="play_memos", added=1, duplicates=2, over_limit=0, conflicts=1),
                  dict(kind="play_memos", added=6, duplicates=0, over_limit=2, conflicts=0)]
        result = memo_summary([dict(events=events, requests=12)], {"workspace": {"knowledge": 6}})
        self.assertEqual(result, dict(requests=12, observed=0, written=None, queued=None, merges=2,
                                      added=7, duplicates=2, over_limit=2, conflicts=1, final_knowledge=6))

    def test_workshop_tracks_only_listed_original_materials_and_classifies_placement_results(self):
        manifest = dict(mode="play", task_ids=["lab_workshop"])
        (self.root / "report.json").write_text(json.dumps({"manifest": manifest}))
        decision = dict(kind="decision", do=dict(kind="wait"))
        view = ("private (-3,63,1)\n見える建材の位置（x,y,z）："
                "stone_bricks (-1,64,3) (-1,64,3) (-1,65,3) (-3,63,0)、oak_planks (-2,63,0) (-2,63,1)。")
        rows = [dict(decision, surroundings_before=view), decision]
        cells = [[-1, 65, 3], [-1, 64, 3], [-3, 63, 1], [-2, 63, 1], [0, 64, 3], [12, 64, 0], None]
        for i, target in enumerate(cells):
            rows.append(dict(kind="world_event", event=dict(kind="action_done", action_id=i,
                             placement=dict(target=target, status="not_placed"))))
        trace = self.root / "trace.jsonl"
        trace.write_text("\n".join(json.dumps(dict(e, t=i)) for i, e in enumerate(rows)))
        events = export(self.root)["rounds"][0]["events"]
        self.assertEqual((events[0]["wall_listed"], events[0]["floor_listed"]), (1, 1))
        self.assertNotIn("wall_listed", events[1])
        self.assertEqual([e["workshop_cell"] for e in events[2:]],
                         ["gap", "wall", "floor", "extension", "passage", "outside", "unknown"])
        self.assertNotIn("private", json.dumps(events))
        for task in ("lab_workshop_stocked", "lab_workshop_few_planks"):
            manifest["task_ids"] = [task]
            (self.root / "report.json").write_text(json.dumps({"manifest": manifest}))
            self.assertEqual(events, export(self.root)["rounds"][0]["events"])
        manifest["task_ids"] = ["lab_valley"]
        (self.root / "report.json").write_text(json.dumps({"manifest": manifest}))
        other = export(self.root)["rounds"][0]["events"]
        self.assertNotIn("wall_listed", other[0])
        self.assertNotIn("workshop_cell", other[2])

    def test_workshop_distinguishes_unobserved_routes_and_routes_without_changes(self):
        manifest = dict(mode="play", task_ids=["lab_workshop_stocked"])
        (self.root / "report.json").write_text(json.dumps({"manifest": manifest}))
        rows = [dict(kind="play", t=0)]
        for i, fields in enumerate(({}, {"route_changes": []}, {"route_changes": [{"private": 1}]}), 1):
            report = dict(target=[0, 70, 1], item="oak_planks", status="not_placed", reason="no_build_route", **fields)
            rows.append(dict(kind="world_event", t=i, event=dict(kind="action_done", action_id=i, placement=report)))
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
        index = export(self.root)
        summary = index["workshop_summary"]
        self.assertEqual(summary["routes_observed"], 2)
        self.assertEqual(summary["routes_with_changes"], 1)
        self.assertEqual(summary["placement_reasons"], {"no_build_route": 3})
        self.assertNotIn("private", json.dumps(index))

    def test_history_boundary_never_infers_delivery_from_a_missing_id_list(self):
        from server.benchmark.play_review import history_boundaries
        result = dict(kind="action_done", action_id=9, summary="private")
        event = dict(kind="world_event", event=result)
        request = dict(kind="model_request")
        boundary = dict(kind="history_carried", pending_notes=1)
        rows = [event, request, event, dict(event, event=dict(result, in_skill=4)), boundary,
                dict(kind="arena_retained"), dict(request, action_summaries=[8, 9]), request,
                event, boundary, request, event, boundary, dict(request, action_summaries=[]),
                event, boundary, dict(kind="fixture"), dict(request, action_summaries=[9])]
        path = self.root / "trace.jsonl"
        path.write_text("\n".join(map(json.dumps, rows)))
        results = history_boundaries(path)
        self.assertEqual(results[0], dict(line=5, pending_notes=1, result_lines=[3], summary_ids=[9],
                                          next_request=7, visible_ids=[9]))
        self.assertEqual([r["visible_ids"] for r in results], [[9], None, [], None])
        self.assertIsNone(results[-1]["next_request"])
        self.assertNotIn("private", str(results))

    def test_inventory_boundary_only_pairs_the_first_choice_of_a_retained_workshop(self):
        manifest = dict(mode="play", task_ids=["lab_workshop_stocked"])
        (self.root / "report.json").write_text(json.dumps({"manifest": manifest}))
        retained = dict(kind="arena_retained", state=dict(inventory=dict(oak_planks=0, glass=8)))
        choice = dict(kind="decision", do=dict(kind="wait"), inventory_before=dict(oak_planks=20, glass=8))
        play = dict(kind="play")
        rows = [play, retained, play, choice, choice, retained, play,
                dict(choice, inventory_before=dict(glass=8)), retained, dict(kind="fixture", fixture={}), play, choice]
        (self.root / "trace.jsonl").write_text(
            "\n".join(json.dumps(dict(row, t=i)) for i, row in enumerate(rows)))
        index = export(self.root)
        summary = index["workshop_summary"]
        self.assertEqual((summary["boundaries_checked"], summary["boundaries_different"]), (2, 1))
        self.assertEqual(index["rounds"][1]["events"][1]["boundary_differences"],
                         {"oak_planks": {"server": 0, "seen": 20}})

    def test_workshop_reports_do_not_require_or_imply_a_final_match(self):
        from server.benchmark.play_review import workshop_summary
        placed = dict(kind="placement", item="glass", status="placed", workshop_cell="outside")
        decision = dict(kind="decision", choice="placeBlockAt", wall_listed=2, floor_listed=0)
        rows = [dict(events=[decision, placed, dict(decision, repeat_placement=True),
                             dict(placed, status="already_present"), placed,
                             dict(placed, status="not_placed", reason="occupied_station"),
                             dict(kind="collection", protected_cells=4), dict(kind="collection")])]
        old = workshop_summary(rows, {})
        self.assertIsNone(old["checked_cells"])
        self.assertIsNone(old["matching_cells"])
        result = workshop_summary(rows, dict(final=dict(placement_checks=[dict(matches=False)])))
        self.assertEqual(result["station_conflicts"], 1)
        self.assertEqual(result["placement_reasons"], {"occupied_station": 1})
        self.assertEqual(result["routes_observed"], 0)
        self.assertEqual(result["collections_with_exclusions"], 1)
        self.assertEqual(result["placed_items"], {"glass": 2})
        self.assertEqual(result["placed_cells"], {"outside": 2})
        self.assertEqual((result["checked_cells"], result["matching_cells"]), (1, 0))
        self.assertEqual((result["wall_views"], result["floor_views"]), (2, 0))
        self.assertEqual((result["followups"], result["repeated_targets"]), (1, 1))

    def test_support_recovery_tracks_later_requests_across_retained_rounds_only(self):
        from server.benchmark.play_review import review, workshop_summary
        def place(item, y, status="placed", **extra):
            report = dict(item=item, target=[2, y, 0], status=status, **extra)
            return dict(kind="world_event", event=dict(kind="action_done", action_id=y, placement=report))
        miss = place("oak_stairs", 68, "not_placed", reason="no_support")
        support = place("oak_planks", 67)
        retry = place("oak_stairs", 68)
        request = dict(kind="model_request")
        memo = dict(kind="play_memo_choice", written=True, queued=True, text="private")
        def recover(rows):
            trace = self.root / "trace.jsonl"
            trace.write_text("\n".join(json.dumps(dict(e, t=i)) for i, e in enumerate(rows)))
            rounds = review(trace, workshop=True)
            self.assertNotIn("private", str(rounds))
            return workshop_summary(rounds, {})["support_recoveries"]
        rows = [dict(kind="play"), miss, support, place("glass", 66), request, retry, memo]
        self.assertIsNone(recover(rows)[0]["later_memo_writes"])
        later = [dict(kind="arena_retained"), dict(kind="play"), request, dict(memo, written=False),
                 request, memo, dict(kind="skill_written", ok=True), dict(kind="fixture"), request, memo]
        self.assertEqual(recover(rows + later), [dict(lines=[2, 3, 6], later_memo_choices=2,
                         later_memo_writes=1, later_skill_writes=1)])
        retry["event"]["action_id"] = 69
        visible = [dict(request, action_summaries=[67, 68, 69]), dict(memo, written=False),
                   dict(request, action_summaries=[67, 69]), memo]
        checked = recover(rows + visible)[0]
        self.assertEqual(checked["checked_choices"], 2)
        self.assertEqual(checked["all_three_visible"], 1)
        self.assertEqual(checked["writes_with_all_three"], 0)
        for event in [dict(kind="fixture"), place("glass", 68), place("glass", 67), miss]:
            self.assertFalse(recover([miss, support, event, retry]))

    def test_failed_placement_followups_compare_geometry_without_inferring_intent(self):
        from server.benchmark.play_review import placement_followup, workshop_summary
        report = dict(kind="placement", item="glass", target=[-1, 68, 0], line=3,
                      status="not_placed", reason="no_support")
        choices = []
        for item, target, relation in [
                ("glass", [-1, 68, 0], "retry"), ("oak_planks", [-1, 68, 0], "change_item"),
                ("oak_planks", [-1, 67, 0], "below"), ("glass", [-2, 68, 0], "adjacent"),
                ("glass", [-2, 67, 0], "elsewhere")]:
            decision = dict(do=dict(action="placeBlockAt", args=[item, *target]))
            event = placement_followup(report, decision)
            self.assertEqual(event["next_placement"], relation)
            choices.append(dict(event, kind="decision", choice="placeBlockAt"))
        wait = placement_followup(dict(report, reason="no_build_route"), dict(do=dict(kind="wait")))
        self.assertNotIn("next_placement", wait)
        choices.append(dict(wait, kind="decision", choice="wait"))
        result = workshop_summary([dict(events=choices)], {})["after_not_placed"]
        self.assertEqual(result["no_build_route"], {"wait": 1})
        self.assertEqual(result["no_support"], dict(retry=1, change_item=1, below=1, adjacent=1, elsewhere=1))
        self.assertNotIn("after_not_placed", placement_followup(dict(report, status="placed"), decision))

    def test_placement_followup_uses_next_decision_and_only_material_coordinates(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        result = dict(kind="action_done", action_id=4, placement=dict(
            item="oak_planks", target=[7, 64, 5], status="placed"))
        placed = dict(kind="world_event", event=result)
        action = dict(kind="act", action="placeBlockAt", args=["oak_planks", 7, 64, 5])
        decision = dict(kind="decision", do=action)
        view = "private (7,64,5)\n見える建材の位置（x,y,z）：oak_planks (17,64,5)。"
        rows = [dict(kind="play"), placed, dict(decision, surroundings_before=view), decision,
                placed, dict(kind="play"), dict(decision, surroundings_before=view.replace("17,", "7,"),
                                               do=dict(kind="end")),
                placed, decision, placed, dict(kind="fixture", fixture={}), decision,
                dict(placed, event=dict(result, in_skill=2)), decision]
        (self.root / "trace.jsonl").write_text(
            "\n".join(json.dumps(dict(e, t=i), ensure_ascii=False) for i, e in enumerate(rows)), encoding="utf8")
        rounds = export(self.root)["rounds"]
        followups = [e for r in rounds for e in r["events"] if "after_placement" in e]
        self.assertEqual([(e["after_placement"], e["line"], e["repeat_placement"], e.get("target_listed"))
                          for e in followups], [(2, 3, True, False), (5, 7, False, True), (8, 9, True, None)])
        self.assertNotIn("private", json.dumps(rounds))

    def test_skill_versions_join_edits_to_executions_without_source(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        rows = [dict(kind="skill_written", base_version="a"*64, version="b"*64, code="private"),
                dict(kind="skill", run_id=7, version="b"*64, args={"private": "private"},
                     declared_args=0, undeclared_args=1),
                dict(kind="world_event", event=dict(kind="skill_done", run_id=7, version="b"*64, ok=True)),
                dict(kind="skill_restored", base_version="b"*64, version="a"*64, ok=True),
                dict(kind="skill_read", version="private", examples=2)]
        (self.root / "trace.jsonl").write_text("\n".join(json.dumps(dict(row, t=i)) for i, row in enumerate(rows)))
        events = export(self.root)["rounds"][0]["events"]
        self.assertEqual(events[0]["base_version"], "a"*64)
        self.assertEqual(events[-1]["examples"], 2)
        self.assertEqual(events[1]["supplied_args"], 1)
        self.assertEqual(events[1]["declared_args"], 0)
        self.assertEqual(events[1]["undeclared_args"], 1)
        self.assertEqual([e.get("version") for e in events], ["b"*64]*3 + ["a"*64, None])
        self.assertNotIn("private", json.dumps(events))

    def test_gate_recovery_separates_setup_attempts_and_distinct_beam_placements(self):
        from server.benchmark.play_review import gate_recovery
        wall = dict(holes=[[3, 65, 1], [3, 66, 1], [3, 66, 0]])
        def block(line, target, status="placed", after="stone_bricks"):
            return dict(line=line, kind="placement", target=target, status=status, after=after)
        rows = [dict(kind="skill_written", ok=True, rewrite=True), block(2, [3, 66, 0])]
        rounds = [dict(events=rows)]
        self.assertIsNone(gate_recovery(rounds, wall))
        rows.append(dict(kind="gate_sample", line=3))
        rounds.append(dict(events=[dict(kind="skill_read"), block(5, [3, 65, 1]),
                                   block(6, [2, 66, 1]), block(7, [3, 66, 1]), block(8, [3, 66, 1]),
                                   block(9, [3, 66, 0], "already_present"),
                                   block(10, [3, 66, 0], after="dirt"), block(11, None)]))
        self.assertEqual(gate_recovery(rounds, wall),
                         dict(sample_line=3, skills={"read": 1}, beam_level_lines=[6, 7, 8, 9, 10],
                              new_beam_cells=1))
        rows.append(dict(kind="gate_sample", line=4))
        self.assertIsNone(gate_recovery(rounds, wall))

    def test_column_activity_excludes_visited_cells_and_after_goal_movement(self):
        from server.benchmark.play_review import column_activity
        trial = dict(task="lab_support_3_column_first_4", initial=dict(position=[0, 64, 0]),
                     time_to_goal_seconds=6, last_progress_seconds=6)
        path = self.root / "trace.jsonl"
        rows = [dict(kind="decision")]
        rows.extend(dict(kind="observation", state=dict(position=[x, 64, 0]), elapsed=i)
                    for i, x in enumerate([0, 1, -1, -2, 0, 2, 4, 6], 1))
        rows.append(dict(kind="decision"))
        path.write_text("\n".join(json.dumps(dict(phase="execution", **e)) for e in rows), encoding="utf8")
        self.assertEqual(column_activity(path, trial)["column_activity"], dict(
            new_cells=[dict(line=4, elapsed=3)], decision_lines=[1], last_progress_seconds=6))
        trial["time_to_goal_seconds"] = None
        activity = column_activity(path, trial)["column_activity"]
        self.assertEqual(activity["decision_lines"], [1, 10])
        self.assertEqual([m["elapsed"] for m in activity["new_cells"]], [3, 6, 7, 8])

    def test_column_progress_separates_scaffold_material_choice_and_final_score(self):
        from server.benchmark.play_review import column_progress
        target = [0, 67, 3]
        steps = [dict(line=i*2, item="oak_planks", level=i) for i in (1, 2, 3)]
        events = [dict(line=i, kind="decision", target=target, placement_item="stone_bricks",
                       choice="placeBlockAt") for i in (1, 7, 10)]
        self.assertEqual(column_progress(steps, 3, events, target, 9),
                         dict(plank_lines=[2, 4, 6], brick_in_support_lines=[], decisions_to_first_plank=1, target_choice_lines=[7]))
        self.assertEqual(column_progress(steps, 3, [], target, None)["target_choice_lines"], [])
        self.assertEqual(column_progress(steps[1:], 3, events, target, None)["plank_lines"], [])
        steps[-1]["item"] = "stone_bricks"
        self.assertEqual(column_progress(steps, 3, events, target, None),
                         dict(plank_lines=[2, 4], brick_in_support_lines=[6], decisions_to_first_plank=1))

    def test_column_probe_distinguishes_withheld_from_missing(self):
        from server.benchmark.play_review import review, support_response
        path = self.root / "trace.jsonl"
        trial = dict(task="lab_support_2_column_hidden", fixture=dict(wall=dict(holes=[[3, 66, 0]])))
        cells = [dict(target=[3, 64, 0], name="air"), dict(target=[3, 63, 0], name="stone_bricks")]
        hit = dict(kind="action_done", action_id=2, placement=dict(item="oak_planks", target=[3, 65, 0],
                   status="not_placed", reason="no_support"))
        rows = [dict(kind="decision", do=dict(kind="act", action="stats")),
                dict(kind="world_event", event=hit),
                dict(kind="decision", action_summaries=[1, 2], do=dict(kind="act", action="placeBlockAt",
                                                                     args=["oak_planks", 2, 65, 0]))]

        def probes():
            path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf8")
            return support_response(review(path), trial)["support_response"]["column_observations"]

        self.assertEqual(probes(), [])
        hit.update(neighbors_shown=False, vertical_neighbors=cells)
        self.assertEqual(probes(), [dict(line=2, shown=False, cells=cells, summary_visible=True,
                                         next_choice=dict(line=3, choice="placeBlockAt", target=[2, 65, 0],
                                                          placement_item="oak_planks"))])
        rows[-1]["do"] = dict(kind="act", action="stats")
        self.assertEqual(probes()[0]["next_choice"], dict(line=3, choice="stats"))

    def test_support_choices_include_unreported_attempts_before_verified_goal(self):
        from server.benchmark.play_review import review, support_response
        path = self.root / "trace.jsonl"
        trial = dict(task="lab_support_1_birch_transfer", time_to_goal_seconds=8,
                     fixture=dict(wall=dict(holes=[[3, 65, 0]])))
        oak = dict(kind="decision", inventory_before={"birch_planks": 1},
                   do=dict(kind="act", action="placeHere", args=["oak_planks"]))
        rows = [oak, dict(kind="world_event", event=dict(kind="action_done", action_id=1, placement=dict(
                    item="stone_bricks", target=[3, 65, 0], status="not_placed", reason="no_support"))),
                oak, dict(kind="decision", do=oak["do"]),
                dict(oak, do=dict(kind="act", action="placeBlockAt", args=["birch_planks", 3, 64, 0])),
                dict(kind="goal_condition_verified", elapsed=8), oak]
        path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf8")
        response = support_response(review(path), trial)["support_response"]
        self.assertEqual(response["placement_choices"], [
            dict(line=3, item="oak_planks", visible_count=0),
            dict(line=4, item="oak_planks", visible_count=None),
            dict(line=5, item="birch_planks", visible_count=1)])
        self.assertNotIn("next_item", response)

    def test_support_placements_use_the_fixture_base_and_exclude_later_edits(self):
        from server.benchmark.play_review import support_response
        wall = dict(holes=[[4, 72, 3]], original=[[4, 69, 3]])
        trial = dict(task="lab_support_2_birch_transfer", time_to_goal_seconds=30,
                     fixture=dict(wall=wall))
        board = dict(kind="placement", target=[4, 70, 3], item="birch_planks", status="placed",
                     before="air", after="birch_planks")
        miss = dict(board, target=[4, 72, 3], item="stone_bricks", status="not_placed",
                    reason="no_support", after="air")
        events = [board, miss, dict(board, target=[5, 70, 3]), dict(board, after="air"),
                  dict(board, before="stone"), board, dict(board, target=[4, 71, 3]),
                  dict(kind="goal_condition_verified", elapsed=30), board]
        rows = [dict(events=[dict(e, line=i) for i, e in enumerate(events, 1)])]
        result = support_response(rows, trial)["support_response"]
        self.assertEqual(result["support_levels"], 2)
        self.assertEqual(result["support_placements"], [
            dict(line=6, item="birch_planks", level=1), dict(line=7, item="birch_planks", level=2)])

    def test_repeated_placement_choice_tracks_last_matching_change_and_visible_stock(self):
        from server.benchmark.play_review import support_response
        trial = dict(task="lab_support_2_empty_hand", time_to_goal_seconds=8,
                     fixture=dict(wall=dict(holes=[[3, 66, 0]])))
        board = dict(kind="placement", item="oak_planks", target=[3, 64, 0], before="air",
                     after="oak_planks", status="placed", action_id=2)
        choice = dict(kind="decision", choice="placeBlockAt", target=board["target"],
                      placement_item="oak_planks", action_summaries=[2, 3])
        events = [board, dict(board, target=[3, 65, 0], action_id=3),
                  dict(kind="goal_condition_verified", elapsed=8),
                  dict(choice, inventory_before={}), dict(board, status="already_present", action_id=4),
                  dict(choice, action_summaries=[4]), dict(choice, placement_item="stone_bricks"),
                  dict(board, in_skill="build", action_id=5), choice]
        rows = [dict(events=[dict(e, line=i) for i, e in enumerate(events, 1)])]
        first, again, other, skill = support_response(rows, trial)["support_response"]["later_decisions"]
        self.assertEqual(first["prior_placement_line"], 1)
        self.assertTrue(first["prior_summary_visible"])
        self.assertEqual(first["visible_count"], 0)
        self.assertNotIn("visible_count", again)
        self.assertFalse(again["prior_summary_visible"])
        self.assertNotIn("prior_placement_line", other)
        self.assertNotIn("prior_summary_visible", skill)

    def test_support_after_release_is_separate_from_intent_and_visible_result(self):
        from server.benchmark.play_review import review, support_response
        path = self.root / "trace.jsonl"
        trial = dict(task="lab_support_1_birch_planks_keep", time_to_goal_seconds=8,
                     after_release=dict(support="birch_planks", target_intact=True, base_intact=True),
                     fixture=dict(wall=dict(holes=[[3, 65, 0]])))
        rows = [dict(kind="goal_condition_verified", elapsed=8),
                dict(kind="world_event", event=dict(kind="action_done", action_id=3, placement=dict(
                    item="stone_bricks", target=[3, 65, 0], status="placed", after="stone_bricks"))),
                dict(kind="decision", action_summaries=[3], do=dict(kind="act", action="breakBlockAt",
                                                                   args=[3, 64, 0])),
                dict(kind="decision", action_summaries=[], do=dict(kind="check", predicate="block_at",
                                                                   args=dict(x=3, y=65, z=0))),
                dict(kind="decision", do=dict(kind="act", action="placeBlockAt", args=["birch_planks", 3, 64, 0]))]
        path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf8")
        result = support_response(review(path), trial)["support_response"]
        self.assertEqual(result["after_release"], trial["after_release"])
        decisions = result["later_decisions"]
        self.assertEqual([d["cell"] for d in decisions], ["below", "goal", "below"])
        self.assertTrue(decisions[0]["goal_summary_visible"])
        self.assertFalse(decisions[1]["goal_summary_visible"])
        self.assertNotIn("goal_summary_visible", decisions[2])

    def test_support_removal_decisions_are_separate_from_reporting(self):
        from server.benchmark.play_review import review, support_response
        path = self.root / "trace.jsonl"
        rows = [dict(kind="supported_placement", elapsed=3),
                dict(kind="decision", do=dict(kind="act", action="breakBlockAt", args=[3, 64, 0])),
                dict(kind="goal_condition_verified", elapsed=7),
                dict(kind="decision", do=dict(kind="end", outcome="done"))]
        path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf8")
        trial = dict(task="lab_support_1_birch_planks_remove", fixture=dict(wall=dict(holes=[[3, 65, 0]])),
                     time_to_supported_placement=3, time_to_goal_seconds=7)
        result = support_response(review(path), trial)["support_response"]
        self.assertEqual(result["finish_decisions"], [dict(line=2, choice="breakBlockAt", cell="below")])
        self.assertEqual(result["later_decisions"], [dict(line=4, choice="end", outcome="done")])
        trial["time_to_goal_seconds"] = None
        result = support_response(review(path), trial)["support_response"]
        self.assertNotIn("later_decisions", result)
        self.assertEqual([e["line"] for e in result["finish_decisions"]], [2, 4])

    def test_support_choice_matches_displayed_order_and_failure_visibility(self):
        from server.benchmark.play_review import review, support_response
        path = self.root / "trace.jsonl"
        trial = dict(task="lab_support_1_stock_1_stone_bricks", fixture=dict(wall=dict(holes=[[3, 65, 0]])))
        miss = dict(kind="world_event", event=dict(kind="action_done", action_id=1, placement=dict(
            item="stone_bricks", target=[3, 65, 0], status="not_placed", reason="no_support")))
        order = dict(kind="inventory_order", displayed=["stone_bricks", "birch_planks"], held="birch_planks")
        decision = dict(kind="decision", inventory_before=dict(stone_bricks=1, birch_planks=1),
                        action_summaries=[1], do=dict(kind="act", action="placeBlockAt",
                                                     args=["birch_planks", 3, 64, 0]))

        def response(*rows):
            path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf8")
            return support_response(review(path), trial)["support_response"]

        result = response(miss, order, decision)
        self.assertEqual(result["first_choice_order"], dict(line=2, displayed=order["displayed"], held="birch_planks"))
        self.assertTrue(result["failure_visible_at_choice"])
        self.assertFalse(response(miss, order, dict(decision, action_summaries=[]))["failure_visible_at_choice"])
        self.assertNotIn("first_choice_order", response(miss, order, dict(kind="model_invalid"), decision))
        self.assertNotIn("first_choice_order", response(miss, order, dict(decision, do=dict(kind="check")), decision))
        self.assertNotIn("first_choice_order", response(miss, dict(order, displayed=order["displayed"][::-1]), decision))
        self.assertNotIn("first_choice_order", response(miss, dict(order, held="private text"), decision))

    def test_goal_checks_only_include_target_replies_after_last_verification(self):
        from server.benchmark.play_review import review, support_response
        path = self.root / "trace.jsonl"
        trial = dict(task="lab_support_1_stone_bricks_remove", time_to_goal_seconds=7,
                     fixture=dict(wall=dict(holes=[[3, 65, 0]])))

        def check(y=65, name="stone_bricks", matches=True):
            return dict(kind="world_check", result=dict(predicate="block_at", result=matches,
                                                        args=dict(x=3, y=y, z=0, name=name)))

        rows = [check(), dict(kind="goal_condition_verified", elapsed=7),
                check(y=64), check(name="birch_planks"), check(matches=False), check()]
        path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf8")
        response = support_response(review(path), trial)["support_response"]
        self.assertEqual(response["goal_checks"], [
            dict(line=5, matches=False, seconds_after_goal=3), dict(line=6, matches=True, seconds_after_goal=4)])

    def test_repeated_wrong_placements_only_count_fresh_changes_at_the_goal(self):
        from server.benchmark.play_review import support_response
        trial = dict(task="lab_support_1_stock_1_stone_bricks", time_to_goal_seconds=10,
                     fixture=dict(wall=dict(holes=[[3, 65, 0]])))
        board = dict(kind="placement", status="placed", target=[3, 65, 0],
                     item="birch_planks", before="air", after="birch_planks")
        events = [board, dict(board, status="already_present"), dict(board, target=[3, 64, 0]),
                  dict(board, before="glass"), dict(board, after="air"), board,
                  dict(kind="goal_condition_verified", elapsed=10), board]
        rounds = [dict(events=[dict(e, line=i) for i, e in enumerate(events, 1)])]
        response = support_response(rounds, trial)["support_response"]
        self.assertEqual(response["repeated_wrong_placements"], {"birch_planks": [1, 6]})

    def test_support_reporting_window_starts_at_last_verified_goal(self):
        from server.benchmark.play_review import review, support_response
        path = self.root / "trace.jsonl"
        rows = [dict(kind="goal_condition_verified", elapsed=1.25, state="private"),
                dict(kind="decision", do=dict(kind="act", action="placeHere")),
                dict(kind="goal_condition_verified", elapsed=5.0, state="private"),
                dict(kind="decision", action_summaries=[2, 3], do=dict(kind="check", predicate="block_at")),
                dict(kind="decision", do=dict(kind="end", outcome="done"))]
        path.write_text("\n".join(json.dumps(dict(t=i, **r)) for i, r in enumerate(rows)), encoding="utf8")
        rounds = review(path)
        trial = dict(task="lab_support_1_recall", fixture=dict(wall=dict(holes=[[3, 65, 0]])))
        self.assertNotIn("verified_line", support_response(rounds, trial)["support_response"])
        trial.update(time_to_goal_seconds=5.0, completion_observed=True)
        result = support_response(rounds, trial)["support_response"]
        self.assertEqual(result["verified_line"], 3)
        self.assertEqual(result["later_decisions"], [dict(line=4, choice="check", action_summaries=[2, 3]),
                         dict(line=5, choice="end", outcome="done")])
        self.assertTrue(result["completion_observed"])
        self.assertNotIn("private", str(rounds))

    def test_support_response_separates_attempts_from_results_and_retries(self):
        from server.benchmark.play_review import support_response
        trial = dict(task="lab_support_2", fixture=dict(wall=dict(holes=[[3, 66, 0]])),
                     final=dict(wall_intact=True))
        miss = dict(kind="placement", target=[3, 66, 0], item="stone_bricks",
                    status="not_placed", reason="no_support", line=8, play_recovery_shown=True)
        events = [miss, dict(kind="decision", line=9)]
        def response():
            return support_response([dict(events=events)], trial)["support_response"]
        self.assertNotIn("next_line", response())
        self.assertEqual(response()["recall_lines"], [8])
        miss.pop("play_recovery_shown")
        events.append(dict(miss, line=20, item="oak_planks", target=[3, 65, 0]))
        self.assertTrue(response()["next_below"])
        self.assertTrue(response()["next_planks"])
        events[-1]["item"] = "birch_planks"
        self.assertTrue(response()["next_planks"])
        self.assertEqual(response()["next_item"], "birch_planks")
        events[-1]["item"] = "stone_bricks"
        self.assertFalse(response()["next_planks"])
        events[-1]["item"] = "oak_planks"
        self.assertEqual(response()["next_status"], "not_placed")
        self.assertNotIn("retry_line", response())
        events.extend([dict(miss, line=25, item="oak_planks"), dict(miss, line=30)])
        self.assertEqual(response()["retry_line"], 30)
        self.assertEqual(response()["target_lines"], [8, 30])
        self.assertTrue(response()["base_intact"])
        events[0] = dict(miss, status="placed", reason=None)
        self.assertEqual(response()["failure_line"], 30)
        self.assertNotIn("next_line", response())

    def test_beam_removal_and_wall_repair_have_distinct_required_cells(self):
        from server.benchmark.play_review import wall_placements
        center, patch = [0, 66, 3], [2, 64, 1]
        wall = dict(holes=[[-1, 66, 3], center, [1, 66, 3]], repair=[patch], original=[], passage=[])
        checks = [dict(kind="world_check", target=t, observed=name, matches=True)
                  for t, name in [(center, "air"), (patch, "stone_bricks")]]
        rows = [dict(events=checks + [dict(kind="placement", status="placed", target=patch)])]
        self.assertEqual(wall_placements(rows, wall, "lab_drop_beam_reuse"), dict(placed=1, placed_repair=1))
        self.assertTrue(all(c["meets_requirement"] for c in checks))
        wall_placements(rows, wall, "lab_drop_beam_wall_none")
        self.assertFalse(checks[1]["meets_requirement"])
        wall_placements(rows, wall, "lab_gate_beam")
        self.assertFalse(checks[0]["meets_requirement"])

    def test_gate_target_labels_do_not_count_already_present_as_new_construction(self):
        from server.benchmark.play_review import wall_placements
        wall = dict(holes=[[3, 66, 1]], passage=[[3, 64, 0]], original=[[3, 63, 1]])
        rows = [dict(kind="placement", target=t, status=s) for t, s in (
            ([3, 66, 1], "placed"), ([3, 66, 1], "already_present"), ([3, 67, 1], "placed"),
            ([3, 64, 0], "not_placed"), ([3, 63, 1], "already_present"), (None, "unknown"))]
        rows[3]["reason"] = "no_support"
        counts = wall_placements([dict(events=rows)], wall)
        self.assertEqual(counts, dict(placed=2, placed_holes=1, placed_outside=1, already_present=2,
                                      not_placed=1, no_support=1, unknown=1))
        self.assertEqual([r["cell"] for r in rows], ["holes", "holes", "outside", "passage", "original", "unknown"])
        self.assertIsNone(wall_placements([dict(events=[])], wall))

    def test_placement_status_is_separate_from_command_and_script_completion(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        placement = dict(item="stone_bricks", target=[3, 65, 2], before="air", after="air",
                         status="not_placed", reason="no_support")
        rows = [dict(kind="action_done", action_id=3, ok=True, in_skill=8, placement=placement, output="private"),
                dict(kind="skill_done", run_id=8, ok=True, observation_note="private",
                     placement_review=dict(attempts=1, resolved=0, missing=1, unknown=0, pending=["private"]))]
        (self.root / "trace.jsonl").write_text("\n".join(json.dumps(dict(kind="world_event", t=i, event=e))
                                                       for i, e in enumerate(rows)))
        report, done = export(self.root)["rounds"][0]["events"]
        self.assertEqual({k: report[k] for k in placement}, placement)
        self.assertTrue(done["ok"])
        self.assertTrue(done["observation_shown"])
        self.assertEqual(done["placement_review"]["missing"], 1)
        self.assertNotIn("private", json.dumps(done))
        self.assertEqual(done["operations"], [dict(line=1, kind="placement", status="not_placed")])
        self.assertNotIn("output", report)

    def test_trace_links_only_exact_skill_revisions_across_rounds(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        def row(kind, name="gate", version="a", **kwargs):
            return dict(kind=kind, name=name, version=version*64, **kwargs)
        rows = [row("skill_written", ok=True), row("skill_written", ok=False), dict(kind="play"),
                row("skill", run_id=1), row("skill", name="wall"), row("skill", version="b"),
                dict(kind="world_event", event=dict(kind="skill_done", skill="gate", version="a"*64)),
                row("skill_restored", ok=True), row("skill", run_id=2)]
        (self.root / "trace.jsonl").write_text("\n".join(json.dumps(dict(row, t=i)) for i, row in enumerate(rows)))
        events = export(self.root)["rounds"][-1]["events"]
        links = [(e["line"], e["source_line"], e["source_event"]) for e in events if "source_line" in e]
        self.assertEqual(links, [(4, 1, "skill_written"), (7, 1, "skill_written"), (9, 8, "skill_restored")])

    def test_recovery_is_separate_from_a_model_edit_and_preserves_the_exception_line(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        rows = [dict(kind="world_event", event=dict(kind="skill_done", ok=False, line=8,
                                                     error_kind="exception", error="private")),
                dict(kind="skill_restored", ok=True), dict(kind="skill_restored", ok=False)]
        (self.root / "trace.jsonl").write_text("\n".join(json.dumps(dict(row, t=i)) for i, row in enumerate(rows)))
        index = export(self.root)
        event = index["rounds"][0]["events"][0]
        self.assertEqual((event["line"], event["script_line"], event["error_kind"]), (1, 8, "exception"))
        self.assertEqual(index["activity"]["skills"], {"failed": 1, "restored": 1, "restore_failed": 1})
        self.assertNotIn("private", json.dumps(index))

    def test_movement_keeps_destination_feet_and_next_visible_position_separate(self):
        from server.benchmark.play_review import review
        path = self.root / "trace.jsonl"
        for sync in ({}, dict(arrival_sync=dict(ms=50))):
            rows = [dict(t=1, kind="decision", do=dict(kind="act", action="goToCoordinates", args=[0, 64, -3, 1])),
                    dict(t=2, kind="world_event", event=dict(kind="action_done", action_id=1, output="private",
                         movement=dict(destination=[0, 64, -3], feet=[0, 64, -2], extra="private"), **sync)),
                    dict(t=3, kind="decision", do=dict(kind="act", action="placeHere", args=["oak_planks"]),
                         position_before=[0.5, 64, -1.4], action_summaries=[1])]
            path.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
            move, done, place = review(path)[0]["events"]
            self.assertEqual((move["closeness"], move["target"]), (1, done["destination"]))
            self.assertEqual(done["feet"], [0, 64, -2])
            self.assertEqual(done.get("ms"), 50 if sync else None)
            self.assertEqual(place["position_before"], [0.5, 64, -1.4])
            self.assertNotIn("position_before", move)
            self.assertNotIn("private", json.dumps(done))

    def test_pickup_waits_are_not_choices_and_keep_body_clock(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        rows = [dict(t=1, kind="decision", do=dict(kind="act", action="goToCoordinates", args=[0.5, 62, 1.5, 1]))]
        for i, name in enumerate(("arrival_sync", "break_sync", "break_drop_sync"), 1):
            event = dict(kind="action_done", action_id=i, at=1 + i, output="private")
            event[name] = dict(ms=50, extra="private", **({"appeared": 1} if i == 3 else {"reason": "updated"}))
            rows.append(dict(t=2 + i, kind="world_event", event=event))
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
        row = export(self.root)["rounds"][0]
        self.assertEqual(row["choices"], {"goToCoordinates": 1})
        move, arrival, gain, drop = row["events"]
        self.assertEqual(move["target"], [0.5, 62, 1.5])
        self.assertEqual((arrival["kind"], arrival["body_seconds"], arrival["seconds"]), ("arrival_sync", 1, 2))
        self.assertEqual((gain["reason"], drop["appeared"], drop["ms"]), ("updated", 1, 50))
        self.assertNotIn("private", json.dumps(row))

    def test_tool_shortage_preserves_action_kind_without_exporting_raw_output(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        message = "Don't have right tools to break gold_ore. It needs a iron_pickaxe or better."
        events = [dict(output="private " + message), dict(output=message + "\nprivate"),
                  dict(collection=dict(block="gold_ore", reason="missing_tool", tool="iron_pickaxe"))]
        rows = [dict(t=i, kind="world_event", event=dict(kind="action_done", action_id=i, ok=True, **event))
                for i, event in enumerate(events)]
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
        index = export(self.root)
        results = index["rounds"][0]["events"]
        self.assertEqual([(r["kind"], r["line"]) for r in results], [("break_block", 2), ("collection", 3)])
        for result in results:
            self.assertEqual(result["reason"], "missing_tool")
            self.assertEqual(result["tool"], "iron_pickaxe")
        self.assertNotIn("private", json.dumps(index))

    def test_dig_down_choice_records_requested_depth_and_order_only(self):
        trial = dict(task="lab_transfer_iron", seed=1, repeat=0, fixture=dict(ores=[["iron_ore", 1, 63, 2]]))
        (self.root / "report.json").write_text(json.dumps(dict(manifest=dict(mode="loop"), trials=[trial])))
        folder = self.root / "lab_transfer_iron-s1-r0"
        folder.mkdir()
        rows = [dict(t=i, kind="decision", do=dict(kind="act", action=action, args=args))
                for i, (action, args) in enumerate([("digDown", [20]), ("collectBlocks", ["iron_ore", 1]),
                                                    ("digDown", ["private"])])]
        for count, timing in [(1, [None]), (3, [True, False])]:
            (folder / "trace.jsonl").write_text("\n".join(map(json.dumps, rows[:count])))
            trial_view = export(self.root)["trials"][0]
            digs = trial_view["dig_down_choices"]
            self.assertEqual([d["before_first_ore"] for d in digs], timing)
            self.assertEqual(digs[0]["requested_depth"], 20)
            self.assertNotIn("private", json.dumps(trial_view))

    def test_first_ore_attempt_excludes_search_other_cells_and_later_retries(self):
        trial = dict(task="lab_transfer_gold", seed=1, repeat=0, fixture=dict(ores=[["gold_ore", 8, 63, -12]]))
        (self.root / "report.json").write_text(json.dumps(dict(manifest=dict(mode="loop"), trials=[trial])))
        folder = self.root / "lab_transfer_gold-s1-r0"
        folder.mkdir()
        rows = [dict(t=i, kind="decision", do=dict(kind="act", action=action, args=args))
                for i, (action, args) in enumerate([("searchForBlock", ["gold_ore", 32]),
                                                    ("breakBlockAt", [8, 62, -12]),
                                                    ("breakBlockAt", [8, 63, -12]),
                                                    ("collectBlocks", ["gold_ore", 1])])]
        rows[-1]["inventory_before"] = {"iron_pickaxe": 1}
        for inventory, expected in [(None, None), ({}, False), ({"iron_pickaxe": 1}, True)]:
            if inventory is not None:
                rows[2]["inventory_before"] = inventory
            (folder / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
            attempt = export(self.root)["trials"][0]["first_ore_attempt"]
            self.assertEqual(attempt["line"], 3)
            self.assertIs(attempt["prepared"], expected)

    def test_mining_evidence_distinguishes_tool_gains_from_craft_requests_and_other_ores(self):
        from server.benchmark.play_review import mining_evidence
        trial = dict(task="lab_transfer_gold_ablated", fixture=dict(ores=[["gold_ore", 8, 63, -12]]),
                     completion_observed=False)
        events = [dict(kind="decision", choice="craftItems:iron_pickaxe", line=1),
                  dict(kind="craft", item="iron_pickaxe", changed=None, line=2),
                  dict(kind="decision", choice="collectBlocks:gold_ore", line=3, seconds=1, inventory_before={}),
                  dict(kind="collection", block="gold_ore", reason="missing_tool", line=4),
                  dict(kind="break_block", block="iron_ore", reason="missing_tool", line=5),
                  dict(kind="craft", item="iron_pickaxe", changed={"iron_pickaxe": 1}, line=6)]
        evidence = mining_evidence([dict(events=events)], trial)
        self.assertFalse(evidence["first_ore_attempt"]["prepared"])
        self.assertEqual(evidence["tool_craft_gain_lines"], [6])
        self.assertEqual(evidence["ore_tool_shortage_lines"], [4])
        self.assertFalse(evidence["completion_observed"])
        self.assertEqual(mining_evidence(None, trial), {})

    def test_loop_separates_missing_trace_from_no_restores(self):
        trials = [dict(task=t, seed=1, repeat=0) for t in ("present", "missing")]
        (self.root / "report.json").write_text(json.dumps(dict(manifest=dict(mode="loop"), trials=trials)))
        trial = self.root / "present-s1-r0"
        trial.mkdir()
        (trial / "trace.jsonl").write_text(json.dumps(dict(t=0, kind="skill_restored", ok=True)))
        present, missing = export(self.root)["trials"]
        self.assertEqual(present["skills"], {"restored": 1})
        self.assertIsNone(missing["skills"])

    def test_fixed_example_and_action_generation_are_separate_from_choice_count(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        rows = [dict(kind="play"), dict(kind="sample_ready", version="a"*64, retained=False),
                dict(kind="model_do", seconds=18.482), dict(kind="decision", do=dict(kind="write_skill", code="private")),
                dict(kind="model_do", seconds=2), dict(kind="model_invalid"), dict(kind="decision", do=dict(kind="end"))]
        (self.root / "trace.jsonl").write_text("\n".join(json.dumps(dict(row, t=i)) for i, row in enumerate(rows)))
        index = export(self.root)
        self.assertEqual(index["direct_choices"]["decisions"], 2)
        events = index["rounds"][0]["events"]
        self.assertFalse(events[1]["retained"])
        self.assertEqual(events[2]["do_seconds"], 18.482)
        self.assertNotIn("do_seconds", events[3])
        self.assertNotIn("private", json.dumps(index))

    def test_quantity_choices_are_counted_like_recipe_runs(self):
        self.assertEqual(play_choices([{'choices': {'craftItems:stick': 2, 'craftItems:wooden_axe': 1}}]),
                         dict(decisions=3, preparation=2, craft_targets=['stick', 'wooden_axe'], skill_choices=0))

    def test_script_return_keeps_partial_operations_separate_across_rounds(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        def world(**event):
            return dict(kind="world_event", event=event)

        def craft(run):
            return world(kind="action_done", in_skill=run, action_id=1, craft={"status": "partial"})

        done = world(kind="skill_done", run_id=1, skill="make", ok=True, result="private")
        rows = [dict(kind="play"), dict(kind="decision", do={"kind": "skill", "name": "make", "args": "private"},
                                       inventory_before={"stick": 4, "other": "private"}),
                craft(1), craft(2), dict(kind="play"), done, dict(kind="world_joined"), dict(done, event={
                    "kind": "skill_done", "run_id": 2, "ok": True})]
        (self.root / "trace.jsonl").write_text("\n".join(json.dumps(dict(row, t=i)) for i, row in enumerate(rows)))
        index = export(self.root)
        first, second = index["rounds"]
        self.assertEqual(first["events"][1]["inventory_before"], {"stick": 4})
        self.assertTrue(second["events"][1]["ok"])
        self.assertEqual(second["events"][1]["operations"], [{"line": 3, "kind": "craft", "status": "partial"}])
        self.assertNotIn("operations", second["events"][2])
        self.assertNotIn("private", json.dumps(index))

    def test_table_evidence_distinguishes_observation_from_recall(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        search = dict(kind="decision", do=dict(kind="act", action="searchForBlock", args=["crafting_table", 32]))
        def shortage(coords):
            return dict(kind="world_event", event=dict(kind="action_done", action_id=1,
                        craft=dict(reason="missing_table", known_table=coords)))
        rows = [dict(search, block_names_before=["private", "crafting_table"]), shortage([1, 64, 1]),
                dict(search, block_names_before=[]), shortage(["private", 0, 0]), search,
                shortage([1, 64, 1]), dict(kind="decision", do=dict(kind="act", action="goToCoordinates",
                                                                 args=[1, 64, 1, 2])), search]
        (self.root / "trace.jsonl").write_text("\n".join(json.dumps(dict(row, t=i)) for i, row in enumerate(rows)))
        events = export(self.root)["rounds"][0]["events"]
        self.assertTrue(events[0]["table_listed"])
        self.assertEqual(events[1]["known_table"], [1, 64, 1])
        self.assertFalse(events[2]["table_listed"])
        self.assertTrue(events[2]["table_search"])
        self.assertFalse(events[2]["selected_known_table"])
        self.assertNotIn("selected_known_table", events[4])
        self.assertTrue(events[6]["selected_known_table"])
        self.assertEqual(events[6]["after_missing_table"], 6)
        self.assertNotIn("after_missing_table", events[7])
        self.assertNotIn("known_table", events[3])
        self.assertNotIn("table_listed", events[4])
        self.assertNotIn("private", json.dumps(events))

    def test_recipe_runs_and_item_delta_are_distinct_from_decisions(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        result = dict(kind="action_done", action_id=8, in_skill=3, summary="private", output="private",
                      craft=dict(item="oak_planks", requested=2, reported=1, status="partial",
                                 reason="missing_materials", limiting="oak_log", log="private"),
                      changed={"oak_planks": 4, "oak_log": -1})
        events = [dict(kind="play", t=100), dict(kind="world_event", t=105, event=result)]
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        index = export(self.root)
        self.assertEqual(index["direct_choices"]["decisions"], 0)
        event = index["rounds"][0]["events"][-1]
        self.assertEqual((event["kind"], event["reported"], event["limiting"], event["in_skill"]),
                         ("craft", 1, "oak_log", 3))
        self.assertEqual(event["changed"], result["changed"])
        self.assertNotIn("private", json.dumps(index))

    def test_collection_evidence_does_not_count_as_a_choice_or_include_raw_output(self):
        (self.root / "report.json").write_text(json.dumps({"manifest": {"mode": "play"}}))
        result = dict(kind="action_done", action_id=7, in_skill=2, output="private", summary="private",
                      collection=dict(block="gold_ore", requested=3, reported=1, status="partial", protected_cells=2, log="private"),
                      changed={"raw_gold": 1})
        events = [dict(kind="play", t=100), dict(kind="world_event", t=105, event=result)]
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        index = export(self.root)
        self.assertEqual(index["direct_choices"]["decisions"], 0)
        self.assertEqual(index["rounds"][0]["events"][-1],
                         dict(kind="collection", line=2, seconds=5, action_id=7, in_skill=2,
                              block="gold_ore", requested=3, reported=1, status="partial", protected_cells=2, changed={"raw_gold": 1}))
        self.assertNotIn("private", json.dumps(index))

    def test_pairs_across_resets_exclude_commands_split_by_reset(self):
        (self.root / 'report.json').write_text(json.dumps({'manifest': {'mode': 'play'}}))
        initial = dict(kind='fixture', fixture=dict(layout_seed=7101))
        a = dict(kind='world_act', command='first')
        b = dict(kind='world_act', command='second')
        rows = [initial, dict(kind='play'), a, b, a, dict(kind='round_stop', action_id=3),
                dict(initial, reset_seconds=1.25), dict(kind='play'), b, a, b]
        (self.root / 'trace.jsonl').write_text('\n'.join(json.dumps(dict(t=i, **row))
                                                        for i, row in enumerate(rows)))
        activity = export(self.root)['activity']
        self.assertEqual(activity['across_rounds'], [[[3, 4], [10, 11]], [[4, 5], [9, 10]]])
        self.assertEqual(activity['boundaries'][1]['action_id'], 3)
        self.assertEqual(activity['boundaries'][2]['reset_seconds'], 1.25)
        self.assertEqual(activity['boundaries'][2]['seed'], 7101)

    def test_placement_reports_link_direct_starts_only_within_the_session(self):
        from server.benchmark.play_review import play_activity
        path = self.root / 'trace.jsonl'
        start = dict(kind='world_act', command='placeBlockAt("private", 3, 64, 1)', action_id=1)
        def done(status, **fields):
            return dict(kind='world_event', event=dict(kind='action_done', action_id=1,
                        placement=dict(status=status), **fields))
        rows = [start, dict(kind='round_carry'), done('placed'), done('placed'),
                start, dict(kind='world_joined'), done('private'), done('not_placed', in_skill=2),
                dict(start, command='placeHere("stone")'), done('already_present')]
        path.write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')
        reports = play_activity(path, [])['placement_reports']
        self.assertEqual(reports, dict(direct=dict(placed=1, already_present=1), skill=dict(not_placed=1),
                                       unmatched=dict(placed=1, unknown=1)))

    def test_repeated_commands_and_skill_edits_are_separate(self):
        (self.root / 'report.json').write_text(json.dumps({'manifest': {'mode': 'play'}}))
        first = dict(kind='world_act', command='collectBlocks("private", 3)')
        second = dict(kind='world_act', command='craftRecipe("private", 1)')
        rows = [dict(kind='play'), first, dict(kind='world_continued', action_id=1), second,
                first, second, first, dict(kind='skill', run_id=1, name='make'),
                dict(kind='world_event', event=dict(kind='skill_done', run_id=1, skill='make',
                                                    ok=False, trail='private')), second,
                dict(kind='skill_written', name='make', rewrite=False, ok=True),
                dict(kind='skill_read', name='make'),
                dict(kind='skill_written', name='make', rewrite=True, ok=True),
                dict(kind='skill_written', name='make', rewrite=True, ok=False)]
        rows.extend([dict(kind='skill', steps=['private']), dict(kind='world_joined')] + [first] * 3)
        rows.extend([dict(kind='world_already_done', action_id=4, command='private'),
                     dict(kind='model_request', can_write_skill=True, can_run_skill=False),
                     dict(kind='model_request', purpose='reflect', can_write_skill=True),
                     dict(kind='model_request')])
        (self.root / 'trace.jsonl').write_text('\n'.join(json.dumps(dict(t=i, **row))
                                                        for i, row in enumerate(rows)))
        index = export(self.root)
        self.assertNotIn('private', json.dumps(index))
        self.assertEqual(index['activity'], dict(direct_starts=9, continued=1, already_done=1,
                         availability={'can_write_skill': dict(observed=1, enabled=1),
                                       'can_run_skill': dict(observed=1, enabled=0)},
                         across_rounds=[], boundaries=[], repeated_pairs=[[[2, 4], [5, 6]], [[4, 5], [6, 7]]],
                         skills=dict(created=1, revised=1, write_failed=1, read=1, started=1, failed=1, legacy=1)))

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
        drop = {"id": 9, "position": [1, 64, 2], "item": "oak_log", "count": 2, "extra": "private"}
        snapshots = [dict(kind="world_event", t=10+i, event=dict(kind="pickup_sample", phase=phase,
                     inventory={"oak_log": count}, nearby=nearby, action_id=7))
                     for i, (phase, count, nearby) in enumerate([
                         ("finish", 6, [drop, {"item": "oak_log", "count": 1}]),
                         ("observe", 6, [dict(drop, position=[1.2, 64, 2])]), ("before_action", 8, [])])]
        (self.root / "trace.jsonl").write_text("\n".join(map(json.dumps, snapshots)), encoding="utf-8")
        index = export(self.root)
        samples = index["rounds"][0]["events"]
        self.assertEqual([s["nearby_counts"].get("oak_log", 0) for s in samples], [3, 2, 0])
        self.assertEqual([[d["entity"] for d in s["nearby_drops"]] for s in samples], [[9], [9], []])
        self.assertEqual(samples[1]["nearby_drops"][0]["position"], [1.2, 64, 2])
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

    def test_workshop_index_exports_a_single_stack_without_commands(self):
        manifest = dict(mode="play", task_ids=["lab_workshop_stocked"], play=dict(rounds=1, decisions=0))
        (self.root / "report.json").write_text(json.dumps(dict(manifest=manifest)))
        rows = [dict(kind="play")]
        for i in range(4):
            y = 68 + i
            rows.extend([dict(kind="world_act", command=f'placeBlockAt("oak_planks", 1, {y}, 2)', action_id=i),
                         dict(kind="world_event", event=dict(kind="action_done", action_id=i, ok=True,
                             placement=dict(item="oak_planks", status="placed", before="air", after="oak_planks",
                                            target=[1, y, 2])))])
        (self.root / "trace.jsonl").write_text("\n".join(
            json.dumps(dict(t=i, **row)) for i, row in enumerate(rows)))
        self.assertEqual(export(self.root)["column_runs"], [dict(item="oak_planks", lines=[3, 5, 7, 9])])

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
