"""Export an editing index from play, loop or world logs, without prompts or generated code."""
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


SYNC_FIELDS = {
    "break_sync": ("item", "initial", "target", "reason", "ms"),
    "arrival_sync": ("item", "initial", "target", "reason", "ms"),
    "break_drop_sync": ("item", "appeared", "timeout", "cancelled", "ms"),
}


def pickup_sample(result):
    """Index a point in time. Never add up repeated entity notifications or successive samples."""
    fields = ('action_id', 'phase', 'position', 'inventory', 'next', 'next_id', 'held', 'grounded')
    sample = {key: result[key] for key in fields if key in result}
    nearby = result.get('nearby')
    if nearby is not None:
        counts = Counter()
        for drop in nearby:
            if drop.get('item') and isinstance(drop.get('count'), int):
                counts[drop['item']] += drop['count']
        sample['nearby_counts'] = dict(counts)
        sample['nearby_drops'] = [
            {'entity': drop['id'], 'position': drop['position'], 'item': drop.get('item'), 'count': drop.get('count')}
            for drop in nearby if type(drop.get('id')) is int and isinstance(drop.get('position'), list)
            and len(drop['position']) == 3 and all(type(v) in (int, float) for v in drop['position'])
        ]
    return sample


PICKUP_EVENTS = {"pickup_dig", "pickup_place", "pickup_drop", "pickup_approach", "pickup_arrive", "pickup_notice", "pickup_gone"}


def placement_followup(placement, decision):
    """Match an explicit coordinate selection to the previous direct placement result."""
    target = placement.get("target")
    if not isinstance(target, list) or len(target) != 3 or not all(type(v) is int for v in target):
        return {}
    choice = decision["do"]
    same = (choice.get("action") == "placeBlockAt" and
            choice.get("args") == [placement.get("item"), *target])
    result = {"after_placement": placement["line"], "repeat_placement": same}
    if placement.get("status") == "not_placed":
        args = choice.get("args")
        result["after_not_placed"] = placement.get("reason") or "unspecified"
        if (choice.get("action") == "placeBlockAt" and isinstance(args, list) and len(args) == 4
                and all(type(v) is int for v in args[1:])):
            delta = [a - b for a, b in zip(args[1:], target)]
            result["placement_delta"] = delta
            if same:
                relation = "retry"
            elif not any(delta):
                relation = "change_item"
            elif delta == [0, -1, 0]:
                relation = "below"
            elif sum(map(abs, delta)) == 1:
                relation = "adjacent"
            else:
                relation = "elsewhere"
            result["next_placement"] = relation
    view = decision.get("surroundings_before")
    if isinstance(view, str):
        for line in view.splitlines():
            if line.startswith("見える建材の位置（x,y,z）："):
                result["target_listed"] = "({},{},{})".format(*target) in line
                break
    return result


def furnace_view(text):
    """Index the displayed position and optional light, never infer it from the fixture."""
    if not isinstance(text, str):
        return {}
    matches = re.findall(r"^見えるかまど（x,y,z）：furnace \((-?\d{1,8}),(-?\d{1,8}),(-?\d{1,8})\)(?: (点火中|消火中))?。$",
                         text, re.MULTILINE)
    if len(matches) != 1:
        return {}
    x, y, z, light = matches[0]
    return {"furnace_view": {"position": [int(x), int(y), int(z)], "lit": {"点火中": True, "消火中": False}.get(light)}}


def smelt_report(output):
    """Keep only unambiguous equipment or yield reports, independent of transport success."""
    if not isinstance(output, str):
        return None
    reports = []
    for line in output.splitlines():
        if line == "There is no furnace nearby and you have no furnace.":
            reports.append({"reason": "missing_furnace"})
        elif match := re.fullmatch(r"Successfully smelted (\w+), got ([0-9]{1,9}) (\w+)\.", line):
            reports.append({"source": match[1], "reported": int(match[2]), "item": match[3]})
    if len(reports) != 1:
        return None
    report = reports[0]
    # These operations can happen inside a single smeltItem call.
    for line in output.splitlines():
        if re.fullmatch(r"Placed furnace at \(-?\d+, -?\d+, -?\d+\)\.", line):
            report["placed_furnace"] = True
        elif line == "Collected 1 furnace.":
            report["collected_furnace"] = True
    return report


def break_tool_shortage(result):
    """Direct breakBlockAt has no structured collection result."""
    if not isinstance(result.get("output"), str):
        return None
    for line in result["output"].splitlines():
        match = re.fullmatch(r"Don't have right tools to break (\w+)\. It needs a (\w+) or better\.", line)
        if match:
            return {"block": match[1], "tool": match[2]}
    return None


def workshop_view(observation):
    """Count only the original wall and floor cells shown with their expected material."""
    from .lab import FLOOR, GAPS, WALL

    if not isinstance(observation, str):
        return {}
    prefix = "見える建材の位置（x,y,z）："
    for line in observation.splitlines():
        if not line.startswith(prefix):
            continue
        cells = defaultdict(set)
        for group in line.removeprefix(prefix).removesuffix("。").split("、"):
            name, _, coords = group.partition(" ")
            for point in coords.split():
                if match := re.fullmatch(r"\((-?\d+),(-?\d+),(-?\d+)\)", point):
                    cells[name].add(tuple(map(int, match.groups())))
        return {"wall_listed": len(cells["stone_bricks"].intersection(WALL).difference(GAPS)),
                "floor_listed": len(cells["oak_planks"].intersection(FLOOR))}
    return {}


def workshop_cell(target):
    from .lab import FLOOR, FLOOR_EXTENSION, GAPS, PASSAGE, WALL

    if not isinstance(target, list) or len(target) != 3 or not all(type(v) is int for v in target):
        return "unknown"
    for name, cells in (("gap", GAPS), ("wall", WALL), ("floor", FLOOR),
                        ("extension", FLOOR_EXTENSION), ("passage", PASSAGE)):
        if tuple(target) in cells:
            return name
    return "outside"


def review(trace: Path, *, workshop=False):
    rounds = []
    start = None
    do_seconds = None
    previous_result = None
    retained = None
    arena = 0
    request_line = None
    request_ids = None
    inventory_order = None
    skill_operations = defaultdict(list)
    skill_sources = {}
    with trace.open(encoding="utf-8") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            e = json.loads(raw)
            if start is None:
                start = e["t"]
            kind = e["kind"]
            if kind in ("fixture", "world_joined", "world_left", "model_invalid", "model_error", "model_timeout"):
                inventory_order = None
            if kind == "inventory_order":
                inventory_order = None
                displayed = e.get("displayed")
                held = e.get("held")
                if (isinstance(displayed, list) and len(displayed) == 2
                        and all(isinstance(i, str) and re.fullmatch(r"[a-z0-9_]{1,64}", i) for i in displayed)
                        and (held is None or (isinstance(held, str) and re.fullmatch(r"[a-z0-9_]{1,64}", held)))):
                    inventory_order = dict(line=line, displayed=displayed, held=held)
                continue
            # Never carry the timing of an interrupted or invalid choice to a later decision.
            previous_do = do_seconds
            do_seconds = e.get("seconds") if kind == "model_do" else None
            if kind == "model_request" and e.get("purpose") != "reflect" and rounds:
                rounds[-1]["requests"] += 1
                request_line = line
                ids = e.get("action_summaries")
                request_ids = ids if isinstance(ids, list) and all(type(i) is int for i in ids) else None
            if kind == "fixture":
                arena += 1
                request_line = None
            if workshop and kind == "arena_retained":
                retained = (e.get("state") or {}).get("inventory")
            if kind in ("fixture", "world_joined", "world_left"):
                retained = None
            if kind in ("fixture", "world_joined", "world_left", "world_act", "skill"):
                previous_result = None
            result = {}
            if kind == "world_event":
                result = e.get("event") or {}
                if result.get("kind") == "skill_done":
                    kind = "skill_done"
                elif result.get("kind") == "pickup_sample" or result.get("kind") in PICKUP_EVENTS:
                    kind = result["kind"]
                elif result.get("kind") == "action_done":
                    previous_result = None
                    kind = next((key for key in ("collection", "craft", "placement", *SYNC_FIELDS, "movement")
                                 if isinstance(result.get(key), dict)), None)
                    if not kind and (smelt := smelt_report(result.get("output"))):
                        kind = "smelt"
                    if not kind:
                        shortage = break_tool_shortage(result)
                        if not shortage:
                            continue
                        kind = "break_block"
                else:
                    continue
            elif kind in ("goal_condition_verified", "supported_placement"):
                if not isinstance(e.get("elapsed"), (float, int)):
                    continue
            elif kind == "world_check":
                result = e.get("result")
                if not isinstance(result, dict) or result.get("predicate") != "block_at":
                    continue
            elif kind == "model_invalid" and e.get("operation") == "check" and e.get("reason") == "arguments":
                kind = "invalid_check_arguments"
            elif kind == "world_joined":
                skill_operations.clear()
                if not isinstance(e.get("immediate_dig"), bool):
                    continue
            elif kind not in {"play", "sample_ready", "gate_sample", "first_decision_input", "decision", "world_continued", "world_already_done", "round_carry", "skill", "skill_read", "skill_written", "skill_restored", "world_refused",
                            "play_memo_choice", "play_memos", "reflect", "reflect_timeout", "reflect_unreadable"}:
                continue
            if kind == "play" or not rounds:
                rounds.append({"opening": [], "choices": Counter(), "events": [], "requests": 0})
            row = rounds[-1]
            event = {"line": line, "seconds": round(e["t"] - start, 3), "kind": kind}
            if workshop and kind in ("placement", "play_memo_choice", "skill_written"):
                event["arena"] = arena
                if kind == "play_memo_choice" and request_line is not None:
                    event["request_line"] = request_line
                    if request_ids is not None:
                        event["action_summaries"] = request_ids
                    request_line = None
            if isinstance(result.get("at"), (float, int)):
                event["body_seconds"] = round(result["at"] - start, 3)
            if kind == "first_decision_input":
                hashes = e.get("sha256")
                if not isinstance(hashes, dict):
                    continue
                keys = ("request", "system", "history", "response_format", "settings", "observation", "prompt",
                        "without_temperature", "knowledge", "system_without_knowledge")
                temperature = e.get("temperature")
                if type(temperature) in (int, float) and 0 <= temperature <= 2:
                    event["temperature"] = temperature
                event["sha256"] = {k: hashes[k] for k in keys if isinstance(hashes.get(k), str)
                                   and re.fullmatch(r"[a-f0-9]{64}", hashes[k])}
                if "request" not in event["sha256"]:
                    continue
            elif kind in ("goal_condition_verified", "supported_placement"):
                event["elapsed"] = e["elapsed"]
            elif kind == "world_check":
                event["predicate"] = "block_at"
                args = result.get("args")
                if isinstance(args, dict) and all(type(args.get(k)) is int for k in "xyz"):
                    event["target"] = [args[k] for k in "xyz"]
                for field, source in (("expected", args), ("observed", result.get("observed"))):
                    name = source.get("name") if isinstance(source, dict) else None
                    if isinstance(name, str) and re.fullmatch(r"[a-z0-9_]{1,64}", name):
                        event[field] = name
                value = result.get("result")
                event["matches"] = value if type(value) is bool else "unknown"
            elif kind in SYNC_FIELDS or kind == "movement":
                event["action_id"] = result["action_id"]
                if kind in SYNC_FIELDS:
                    sync = result[kind]
                    event.update({k: sync[k] for k in SYNC_FIELDS[kind] if k in sync})
                # Pickup synchronization and the movement result can share one action_done.
                if isinstance(result.get("movement"), dict):
                    for key in ("destination", "feet"):
                        coords = result["movement"].get(key)
                        if isinstance(coords, list) and len(coords) == 3 and all(type(n) in (int, float) for n in coords):
                            event[key] = coords
                if "in_skill" in result:
                    event["in_skill"] = result["in_skill"]
            elif kind == "smelt":
                event.update(smelt, action_id=result.get("action_id"))
                sync = result.get("smelt_sync")
                if isinstance(sync, dict):
                    event["smelt_sync"] = {k: sync[k] for k in ("item", "initial", "target", "reason", "ms") if k in sync}
                if "in_skill" in result:
                    event["in_skill"] = result["in_skill"]
            elif kind == "break_block":
                event.update(shortage, action_id=result["action_id"], reason="missing_tool")
                if "in_skill" in result:
                    event["in_skill"] = result["in_skill"]
            elif kind == "gate_sample":
                event["shown"] = e["shown"]
                if "view" in e:
                    event["view"] = e["view"]
            elif kind == "sample_ready":
                event["retained"] = e.get("retained")
            elif kind == "pickup_sample":
                event.update(pickup_sample(result))
            elif kind in PICKUP_EVENTS:
                fields = ("action_id", "entity", "item", "count", "position", "bot_position", "held", "plugin", "during", "block", "building")
                event.update({key: result[key] for key in fields if key in result})
            elif kind == "world_joined":
                event["immediate_dig"] = e["immediate_dig"]
            elif kind == "play_memo_choice":
                event.update({key: e[key] for key in ("written", "queued") if isinstance(e.get(key), bool)})
            elif kind == "play_memos":
                for key in ("added", "conflicts", "duplicates", "over_limit"):
                    if type(e.get(key)) is int and e[key] >= 0:
                        event[key] = e[key]
            elif kind == "round_carry":
                event.update(action_id=e.get("action_id"), run_id=e.get("run_id"))
            elif kind in ("world_continued", "world_already_done"):
                event["action_id"] = e["action_id"]
            elif kind in ("collection", "craft", "placement"):
                fields = ("status", "reason") + {
                    "placement": ("item", "target", "before", "after", "opened_window", "blocked_above", "required_item"),
                    "collection": ("requested", "reported", "block", "tool", "protected_cells", "exposed_choices"),
                    "craft": ("requested", "reported", "item", "limiting", "quantity", "per_run"),
                }[kind]
                report = result[kind]
                if kind == "craft" and report.get("reason") == "missing_table":
                    table = report.get("known_table")
                    if isinstance(table, list) and len(table) == 3 and all(type(n) is int for n in table):
                        event["known_table"] = table
                event.update({key: report[key] for key in fields if key in report})
                event.update(action_id=result["action_id"], changed=result.get("changed"))
                if kind == "placement" and isinstance(result.get("neighbors_shown"), bool):
                    event["neighbors_shown"] = result["neighbors_shown"]
                    event.update({k: result[k] for k in ("visible_depth", "displayed_y", "boundary_shown") if k in result})
                    event["vertical_neighbors"] = [
                        dict(target=c.get("target"), name=c.get("name")) for c in result.get("vertical_neighbors", [])]
                if kind == "placement" and result.get("play_recovery_shown") is True:
                    event["play_recovery_shown"] = True
                if workshop and kind == "placement":
                    event["workshop_cell"] = workshop_cell(event.get("target"))
                    if isinstance(report.get("route_changes"), list):
                        event["route_change_count"] = len(report["route_changes"])
                if result.get("in_skill") is None and (
                    kind == "placement" or (kind == "craft" and report.get("reason") == "missing_table")
                ):
                    previous_result = event
                sync = report.get("drop_sync") if kind == "collection" else None
                if isinstance(sync, dict):
                    event["drop_sync"] = {k: sync[k] for k in ("appeared", "timeout", "cancelled", "ms", "closer") if k in sync}
                if "in_skill" in result:
                    event["in_skill"] = result["in_skill"]
                    if result["in_skill"] is not None:
                        skill_operations[result["in_skill"]].append({"line": line, "kind": kind,
                                                                    "status": report.get("status")})
            elif kind == "skill_done":
                event.update(name=result.get("skill"), run_id=result.get("run_id"), ok=result.get("ok"))
                review_counts = result.get("placement_review")
                if isinstance(review_counts, dict):
                    event["placement_review"] = {key: review_counts[key] for key in
                        ("attempts", "resolved", "missing", "unknown") if type(review_counts.get(key)) is int}
                    if result.get("operation_digest"):
                        event["compact"] = True
                    event["observation_shown"] = bool(result.get("observation_note"))
                if result.get("error_kind") == "exception" and result.get("ok") is False:
                    event["error_kind"] = "exception"
                    if type(result.get("line")) is int:
                        event["script_line"] = result["line"]
                # Script return and individual operation reports are independent of task success.
                operations = skill_operations.pop(result.get("run_id"), [])
                if operations:
                    event["operations"] = operations
            elif kind == "decision":
                if isinstance(previous_do, (int, float)):
                    event["do_seconds"] = previous_do
                choice = e["do"]
                label = choice.get("action") or choice["kind"]
                if choice["kind"] == "skill":
                    label = "skill:" + choice["name"]
                args = choice.get("args")
                if label in {"craftRecipe", "craftItems", "collectBlocks", "obtainItem"} and isinstance(args, list) and args:
                    label += ":" + str(args[0])
                if previous_result is not None:
                    if previous_result["kind"] == "placement":
                        event.update(placement_followup(previous_result, e))
                    else:
                        event["after_missing_table"] = previous_result["line"]
                        if "known_table" in previous_result:
                            event["selected_known_table"] = (
                                label == "goToCoordinates" and isinstance(args, list)
                                and args[:3] == previous_result["known_table"])
                    previous_result = None
                event["choice"] = label
                position = e.get("position_before")
                if isinstance(position, list) and len(position) == 3 and all(type(n) in (float, int) for n in position):
                    event["position_before"] = position
                ids = e.get("action_summaries")
                if isinstance(ids, list) and all(type(i) is int for i in ids):
                    event["action_summaries"] = ids
                if choice["kind"] == "check" and choice.get("predicate") == "block_at":
                    event["predicate"] = "block_at"
                    if isinstance(args, dict) and all(type(args.get(k)) is int for k in ("x", "y", "z")):
                        event["target"] = [args[k] for k in ("x", "y", "z")]
                event.update(furnace_view(e.get("surroundings_before")))
                if label == "end" and choice.get("outcome") in ("done", "cannot", "waiting_owner"):
                    event["outcome"] = choice["outcome"]
                if (label in ("placeBlockAt", "placeHere") and isinstance(args, list) and args
                        and isinstance(args[0], str) and re.fullmatch(r"[a-z0-9_]{1,64}", args[0])):
                    event["placement_item"] = args[0]
                    if label == "placeBlockAt" and len(args) == 4 and all(type(n) is int for n in args[1:]):
                        event["target"] = args[1:]
                if label == "smeltItem" and isinstance(args, list) and args:
                    if isinstance(args[0], str) and re.fullmatch(r"[a-z0-9_]+", args[0]):
                        event["smelt_input"] = args[0]
                    if len(args) > 1 and type(args[1]) is int:
                        event["requested"] = args[1]
                if workshop:
                    event.update(workshop_view(e.get("surroundings_before")))
                if isinstance(e.get("block_names_before"), list):
                    event["table_listed"] = "crafting_table" in e["block_names_before"]
                    event["furnace_listed"] = "furnace" in e["block_names_before"]
                if label == "searchForBlock" and isinstance(args, list) and args and args[0] == "crafting_table":
                    event["table_search"] = True
                if label == "digDown" and isinstance(args, list) and len(args) == 1 and type(args[0]) is int:
                    event["requested_depth"] = args[0]
                if (label == "goToCoordinates" and isinstance(args, list) and len(args) >= 3
                        and all(type(n) in (float, int) for n in args[:3])):
                    event["target"] = args[:3]
                    if len(args) == 4 and type(args[3]) in (float, int):
                        event["closeness"] = args[3]
                if label == "breakBlockAt" and isinstance(args, list) and len(args) == 3 and all(type(n) is int for n in args):
                    event["target"] = args
                if isinstance(e.get("inventory_before"), dict):
                    event["inventory_before"] = {k: v for k, v in e["inventory_before"].items() if type(v) is int}
                if inventory_order and list(event.get("inventory_before", {})) == inventory_order["displayed"]:
                    event["inventory_order"] = inventory_order
                inventory_order = None
                # A boundary snapshot and the next choice are not simultaneous.
                # Keep both numbers for review, never infer a failed action from them.
                if isinstance(retained, dict) and "inventory_before" in event:
                    visible = event["inventory_before"]
                    event["boundary_differences"] = {
                        item: {"server": count, "seen": visible.get(item, 0)}
                        for item, count in retained.items()
                        if type(count) is int and count != visible.get(item, 0)
                    }
                retained = None
                row["choices"][label] += 1
                if len(row["opening"]) < 2:
                    row["opening"].append(label)
            else:
                for key in ("name", "ok", "added", "changed", "downgraded", "rewrite", "run_id"):
                    if key in e:
                        event[key] = e[key]
            if kind == "skill" and isinstance(e.get("args"), dict):
                event["supplied_args"] = len(e["args"])
                for key in ("declared_args", "undeclared_args"):
                    if type(e.get(key)) is int and e[key] >= 0:
                        event[key] = e[key]
            if kind == "skill_written" and isinstance(e.get("partial"), bool):
                event["partial"] = e["partial"]
            if kind == "skill_read" and type(e.get("examples")) is int:
                event["examples"] = e["examples"]
            if kind in {"skill", "skill_done", "skill_read", "skill_written", "skill_restored", "sample_ready", "gate_sample"}:
                source = result if kind == "skill_done" else e
                for key in ("version", "base_version"):
                    value = source.get(key)
                    if isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value):
                        event[key] = value
            # A script can run after a round boundary. Only link an exact name and version.
            name, version = event.get("name"), event.get("version")
            if isinstance(name, str) and name and version:
                key = (name, version)
                if kind in {"skill_written", "skill_restored"} and event.get("ok") is True:
                    skill_sources[key] = (kind, line)
                elif kind in {"skill", "skill_done"} and key in skill_sources:
                    event["source_event"], event["source_line"] = skill_sources[key]
            row["events"].append(event)
    return rounds


PREPARATION = {
    "collectBlocks:oak_log", "craftRecipe:oak_planks", "craftRecipe:stick",
    "craftRecipe:crafting_table", "craftRecipe:wooden_pickaxe",
    "craftItems:oak_planks", "craftItems:stick", "craftItems:crafting_table", "craftItems:wooden_pickaxe",
}


def play_choices(rounds):
    """Count explicit decisions only. Skill internals and retries are separate evidence."""
    choices = Counter()
    for row in rounds:
        choices.update(row["choices"])
    return {
        "decisions": sum(choices.values()),
        "preparation": sum(choices[label] for label in PREPARATION),
        "craft_targets": sorted({key.split(":", 1)[1] for key in choices if key.startswith(("craftRecipe:", "craftItems:"))}),
        "skill_choices": sum(n for key, n in choices.items() if key.startswith("skill:")),
    }


def direct_column_steps(rows):
    """Yield verified command/result pairs, with empty steps marking interruptions."""
    command = None
    stopped = retained = False
    for line, row in enumerate(rows, 1):
        kind = row.get("kind")
        if kind == "round_stop":
            stopped, retained = True, False
            continue
        if kind == "arena_retained":
            retained = stopped
            continue
        if kind == "play" and retained:
            stopped = retained = False
            continue
        if kind == "world_act" and not stopped and command is None:
            command = row
            continue
        event = row.get("event") or {}
        done = kind == "world_event" and event.get("kind") == "action_done"
        if not done and kind not in ("world_act", "skill", "fixture", "play", "world_left", "world_joined"):
            continue
        placement = event.get("placement") or {}
        item, xyz = placement.get("item"), placement.get("target")
        action = event.get("action_id")
        current = None
        if (done and not stopped and command and type(action) is int and command.get("action_id") == action
                and event.get("ok") is True and event.get("in_skill") is None
                and ((placement.get("status") == "placed" and placement.get("before") == "air")
                     or (placement.get("status") == "already_present" and placement.get("before") == item))
                and isinstance(item, str) and re.fullmatch(r"[a-z0-9_]{1,64}", item)
                and placement.get("after") == item and isinstance(xyz, list) and len(xyz) == 3
                and all(type(n) is int for n in xyz)):
            x, y, z = xyz
            if command.get("command") == f'placeBlockAt("{item}", {x}, {y}, {z})':
                current = (item, x, y, z, action)
        yield line, placement.get("status"), current
        command = row if kind == "world_act" else None
        if kind in ("fixture", "play", "world_left", "world_joined"):
            stopped = retained = False


def next_above(previous, current):
    item, x, y, z, action = previous
    return current == (item, x, y+1, z, action+1)


def existing_then_above(rows):
    """The same block was already present, then the next action placed one above it."""
    previous = None
    for line, status, current in direct_column_steps(rows):
        if previous and status == "placed" and next_above(previous, current):
            yield dict(item=previous[0], lines=[previous_line, line])
        previous = current if status == "already_present" else None
        previous_line = line


def column_runs(rows):
    """Yield maximal runs of direct, verified placements, crossing only retained rounds."""
    lines = []
    previous = None
    for line, status, step in direct_column_steps(rows):
        current = step if status == "placed" else None
        if previous and not next_above(previous, current):
            if len(lines) >= 3:
                yield dict(item=previous[0], lines=lines)
            lines = []
        if current:
            lines.append(line)
        previous = current
    if len(lines) >= 3:
        yield dict(item=previous[0], lines=lines)


def read_columns(path):
    with path.open(encoding="utf8") as stream:
        return list(column_runs(map(json.loads, stream)))


def direct_stacks(events):
    """Three consecutive new placements, ascending in one column without replacing blocks."""
    placements = [e for e in events if e['kind'] == 'placement']
    for a, b, c in zip(placements, placements[1:], placements[2:]):
        if a.get('arena') is None or any(
                e.get('arena') != a['arena'] or e.get('in_skill') is not None or e.get('status') != 'placed'
                or e.get('before') != 'air' or not e.get('item') or e.get('after') != e['item']
                for e in (a, b, c)):
            continue
        if a['item'] != b['item'] or a['item'] == c['item']:
            continue
        xyz = a.get('target')
        if not isinstance(xyz, list) or len(xyz) != 3 or not all(type(v) is int for v in xyz):
            continue
        x, y, z = xyz
        if b.get('target') == [x, y + 1, z] and c.get('target') == [x, y + 2, z]:
            yield dict(lines=[a['line'], b['line'], c['line']], lower=a['item'], upper=c['item'])


def support_recoveries(events):
    """Match a support below a failed target and its next retry, allowing work elsewhere."""
    placements = [e for e in events if e["kind"] == "placement"]
    found = []
    for i, miss in enumerate(placements):
        if miss.get("status") != "not_placed" or miss.get("reason") != "no_support":
            continue
        target = miss.get("target")
        if not isinstance(target, list) or len(target) != 3 or not all(type(n) is int for n in target):
            continue
        x, y, z = target
        arena = miss.get("arena")
        below = [x, y - 1, z]
        related = (e for e in placements[i + 1:] if e.get("target") in (below, target))
        support, retry = next(related, {}), next(related, {})
        if (arena is None or support.get("arena") != arena or retry.get("arena") != arena
                or support.get("status") != "placed" or support.get("target") != below
                or retry.get("status") != "placed" or retry.get("target") != target
                or not miss.get("item") or retry.get("item") != miss["item"]):
            continue
        # A memo emitted after the action may come from an inference started before it finished.
        later = [e for e in events if e.get("arena") == arena and e["line"] > retry["line"]]
        memos = [e for e in later if e["kind"] == "play_memo_choice"
                 and e.get("request_line", 0) > retry["line"] and "written" in e]
        ids = {e.get("action_id") for e in (miss, support, retry)}
        observed = [e for e in memos if "action_summaries" in e]
        coverage = {}
        if len(ids) == 3 and all(type(i) is int for i in ids) and observed:
            together = [e for e in observed if ids.issubset(e["action_summaries"])]
            coverage = {"checked_choices": len(observed), "all_three_visible": len(together),
                        "writes_with_all_three": sum(e["written"] for e in together)}
        found.append({
            **coverage,
            "lines": [miss["line"], support["line"], retry["line"]],
            "later_memo_choices": len(memos),
            "later_memo_writes": sum(e["written"] for e in memos) if memos else None,
            "later_skill_writes": sum(e["kind"] == "skill_written" and e.get("ok") is True for e in later),
        })
    return found


def workshop_summary(rounds, play):
    """Separate reported actions across play from cells checked in the last arena."""
    events = [event for row in rounds for event in row["events"]]
    choices = [e for e in events if "choice" in e]
    reports = [e for e in events if e["kind"] == "placement"]
    placed = [e for e in reports if e.get("status") == "placed"]
    followups = [e for e in choices if "repeat_placement" in e]
    after_failure = defaultdict(Counter)
    for event in followups:
        if "after_not_placed" in event:
            after_failure[event["after_not_placed"]][event.get("next_placement", event["choice"])] += 1
    final = play.get("final") or {}
    checks = final.get("placement_checks")
    return {
        "first_choice": choices[0]["choice"] if choices else None,
        "material_views": sum("wall_listed" in e for e in choices),
        "wall_views": sum(bool(e.get("wall_listed")) for e in choices),
        "floor_views": sum(bool(e.get("floor_listed")) for e in choices),
        "placement_status": dict(Counter(e.get("status", "unknown") for e in reports)),
        "placed_items": dict(Counter(e.get("item") for e in placed)),
        "placed_cells": dict(Counter(e["workshop_cell"] for e in placed)),
        "boundaries_checked": sum("boundary_differences" in e for e in choices),
        "boundaries_different": sum(bool(e.get("boundary_differences")) for e in choices),
        "station_conflicts": sum(e.get("reason") == "occupied_station" for e in reports),
        "placement_reasons": dict(Counter(e["reason"] for e in reports if e.get("reason"))),
        "support_recoveries": support_recoveries(events),
        "direct_stacks": list(direct_stacks(events)),
        "routes_observed": sum("route_change_count" in e for e in reports),
        "routes_with_changes": sum(bool(e.get("route_change_count")) for e in reports),
        "collections_with_exclusions": sum(e["kind"] == "collection" and bool(e.get("protected_cells"))
                                           for e in events),
        "after_not_placed": {k: dict(v) for k, v in after_failure.items()},
        "followups": len(followups),
        "repeated_targets": sum(e["repeat_placement"] for e in followups),
        "final_workshop": final.get("workshop"),
        "checked_cells": len(checks) if checks is not None else None,
        "matching_cells": sum(c["matches"] is True for c in checks) if checks is not None else None,
    }


def memo_summary(rounds, play):
    """Report observed events only. Queued text can be deduplicated or capped before merge."""
    events = [event for row in rounds for event in row["events"]]
    choices = [e for e in events if e["kind"] == "play_memo_choice"
               and "written" in e and "queued" in e]
    merges = [e for e in events if e["kind"] == "play_memos"]

    def total(key):
        if merges and all(key in e for e in merges):
            return sum(e[key] for e in merges)
        return None

    return {
        "requests": sum(row["requests"] for row in rounds),
        "observed": len(choices),
        "written": sum(e["written"] for e in choices) if choices else None,
        "queued": sum(e["queued"] for e in choices) if choices else None,
        "merges": len(merges),
        **{key: total(key) for key in ("added", "conflicts", "duplicates", "over_limit")},
        "final_knowledge": (play.get("workspace") or {}).get("knowledge"),
    }


def play_activity(trace, rounds):
    """Match exact consecutive direct commands without publishing their arguments."""
    pairs = defaultdict(list)
    counts = Counter()
    direct = {}
    placements = defaultdict(Counter)
    previous = None
    boundary_events = []
    round_by_line = {}
    round_number = 0
    with trace.open(encoding="utf-8") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            e = json.loads(raw)
            kind = e["kind"]
            if kind == "play":
                round_number += 1
            elif kind == "fixture":
                boundary_events.append({"line": line, "kind": kind, "seed": e["fixture"].get("layout_seed"),
                                        "reset_seconds": e.get("reset_seconds")})
            elif kind in ("round_stop", "round_carry", "arena_retained"):
                boundary_events.append({"line": line, "kind": kind,
                                        **{k: e[k] for k in ("action_id", "run_id") if k in e}})
            if kind in ("fixture", "world_joined", "world_left"):
                direct.clear()
            if kind == "world_act" and type(e.get("action_id")) is int:
                direct[e["action_id"]] = (e.get("command") or "").startswith(("placeBlockAt(", "placeHere("))
            if kind == "world_event":
                action = e.get("event") or {}
                if action.get("kind") == "action_done":
                    action_id = action.get("action_id")
                    issued = type(action_id) is int and direct.pop(action_id, False)
                    report = action.get("placement")
                    if isinstance(report, dict):
                        source = "skill" if action.get("in_skill") is not None else "direct" if issued else "unmatched"
                        status = report.get("status")
                        if status not in ("placed", "already_present", "not_placed"):
                            status = "unknown"
                        placements[source][status] += 1
            if kind in ("fixture", "world_joined", "skill", "world_refused", "world_left"):
                previous = None
            if kind == "model_request" and e.get("purpose") != "reflect":
                for flag in ("can_write_skill", "can_run_skill"):
                    if isinstance(e.get(flag), bool):
                        counts[flag + "_observed"] += 1
                        counts[flag] += int(e[flag])
            if kind in ("world_continued", "world_already_done"):
                counts[kind] += 1
            if kind != "world_act":
                continue
            counts["started"] += 1
            round_by_line[line] = round_number
            command = e.get("command")
            if not command:
                previous = None
                continue
            if previous:
                last, start = previous
                occurrences = pairs[last, command]
                if not occurrences or occurrences[-1][1] < start:
                    occurrences.append([start, line])
            previous = command, line

    repeated = [lines for lines in pairs.values() if len(lines) > 1]
    # A pair spanning a round boundary is not a complete sequence in either round.
    across = [lines for lines in repeated if len({round_by_line[a] for a, b in lines
                                                 if round_by_line[a] == round_by_line[b]}) >= 2]
    return {"direct_starts": counts["started"], "continued": counts["world_continued"],
            "already_done": counts["world_already_done"],
            "repeated_pairs": repeated, "across_rounds": across, "boundaries": boundary_events,
            **({"placement_reports": {k: dict(v) for k, v in placements.items()}} if placements else {}),
            "availability": {flag: {"observed": counts[flag + "_observed"], "enabled": counts[flag]}
                             for flag in ("can_write_skill", "can_run_skill") if counts[flag + "_observed"]},
            "skills": skill_activity(rounds)}


def skill_activity(rounds):
    skills = Counter()
    for row in rounds:
        for event in row["events"]:
            kind = event["kind"]
            if kind == "skill_written":
                if event.get("ok") is not True:
                    skills["write_failed"] += 1
                elif "rewrite" in event:
                    skills["revised" if event["rewrite"] else "created"] += 1
                else:
                    skills["unclassified_write"] += 1
            elif kind == "skill_restored":
                skills["restored" if event.get("ok") is True else "restore_failed"] += 1
            elif kind == "skill":
                skills["started" if event.get("run_id") is not None else "legacy"] += 1
            elif kind == "skill_read":
                skills["read"] += 1
            elif kind == "skill_done":
                skills[{True: "completed", False: "failed"}.get(event.get("ok"), "unknown")] += 1
    return dict(skills)


def wall_placements(rounds, wall, task=""):
    """Classify observed targets for review only, without exposing the answer to the loop."""
    if not wall or not rounds:
        return None
    removed_center = task.startswith(("lab_drop_beam", "lab_beam_collect_")) and len(wall["holes"]) == 3
    counts = Counter()
    for row in rounds:
        for event in row["events"]:
            if event["kind"] not in ("placement", "world_check"):
                continue
            target = event.get("target")
            if isinstance(target, list) and len(target) == 3 and all(type(n) is int for n in target):
                event["cell"] = next((k for k in ("holes", "original", "passage", "repair")
                                      if target in wall.get(k, [])), "outside")
            else:
                event["cell"] = "unknown"
            if event["kind"] == "world_check":
                # A true answer can still confirm dirt in a stone beam or a blocked passage.
                if event["cell"] in ("original", "holes", "passage", "repair"):
                    empty = (event["cell"] == "passage" or (removed_center and target == wall["holes"][1])
                             or (event["cell"] == "repair" and task.startswith("lab_drop_beam_wall_")))
                    required = "air" if empty else "stone_bricks"
                    event["required_block"] = required
                    if event["matches"] != "unknown" and "observed" in event:
                        event["meets_requirement"] = event["observed"] == required
                continue
            status = event.get("status") or "unknown"
            counts[status] += 1
            if status == "placed":
                counts["placed_" + event["cell"]] += 1
            if event.get("reason") == "no_support":
                counts["no_support"] += 1
    return dict(counts) if counts else None


def column_activity(path, trial):
    """Index movement credit before the final goal, without modifying the scoring clock."""
    if not trial["task"].startswith("lab_support_3_column_") or not path.is_file():
        return {}
    from .policy import Progress
    initial = trial.get("initial") or {}
    if "position" not in initial:
        return {}
    cells = {Progress.cell(initial)}
    moves, decisions = [], []
    elapsed = trial.get("time_to_goal_seconds")
    with path.open(encoding="utf8") as stream:
        for line, raw in enumerate(stream, 1):
            event = json.loads(raw)
            if event.get("phase") != "execution":
                continue
            if event["kind"] == "decision":
                decisions.append(line)
            if event["kind"] != "observation":
                continue
            if elapsed is not None and event["elapsed"] >= elapsed:
                break
            cell = Progress.cell(event["state"])
            if cell not in cells:
                cells.add(cell)
                moves.append(dict(line=line, elapsed=event["elapsed"]))
    return {"column_activity": dict(new_cells=moves, decision_lines=decisions,
                                    last_progress_seconds=trial.get("last_progress_seconds"))}


def column_progress(placements, levels, events, target, verified_line):
    """Count the initial bottom-up plank sequence. Never infer a surviving stack or a world change."""
    prefix = []
    for step in placements:
        if step["level"] != len(prefix) + 1 or step["item"] != "oak_planks":
            break
        prefix.append(step["line"])
    progress = dict(plank_lines=prefix,
                    brick_in_support_lines=[step["line"] for step in placements if step["item"] == "stone_bricks"])
    if prefix:
        progress["decisions_to_first_plank"] = sum(
            e["kind"] == "decision" and e["line"] < prefix[0] for e in events)
    if levels and len(prefix) == levels:
        progress["target_choice_lines"] = [
            e["line"] for e in events if e["kind"] == "decision" and e["line"] > prefix[-1]
            and (verified_line is None or e["line"] < verified_line)
            and e.get("choice") == "placeBlockAt" and e.get("target") == target
            and e.get("placement_item") == "stone_bricks"]
    return progress


def support_response(rounds, trial):
    """Index placement reports around the first failed target, independently of final scoring."""
    if not trial.get("task", "").startswith("lab_support_") or not rounds:
        return {}
    wall = (trial.get("fixture") or {}).get("wall") or {}
    goals = wall.get("holes", [])
    if len(goals) != 1:
        return {}
    target = goals[0]
    x, y, z = target
    below = [x, y - 1, z]
    reports = [e for row in rounds for e in row["events"] if e["kind"] == "placement"]
    attempts = [i for i, e in enumerate(reports)
                if e.get("target") == target and e.get("item") == "stone_bricks"]
    failed = next((i for i in attempts if reports[i].get("status") == "not_placed"
                   and reports[i].get("reason") == "no_support"), None)
    result = {"first_line": reports[0]["line"] if reports else None,
              "target_lines": [reports[i]["line"] for i in attempts],
              "base_intact": (trial.get("final") or {}).get("wall_intact")}
    result["recall_lines"] = [e["line"] for e in reports if e.get("play_recovery_shown")]
    if "after_release" in trial:
        result["after_release"] = {key: trial["after_release"][key]
                                   for key in ("support", "target_intact", "base_intact")}
    events = [e for row in rounds for e in row["events"]]
    if trial["task"].startswith(("lab_support_2_column_", "lab_support_3_column_")):
        result["column_observations"] = []
        for report in reports:
            if "neighbors_shown" not in report:
                continue
            probe = dict(line=report["line"], shown=report["neighbors_shown"], cells=report["vertical_neighbors"])
            probe.update({k: report[k] for k in ("visible_depth", "displayed_y", "boundary_shown") if k in report})
            choice = next((e for e in events if e["kind"] == "decision" and e["line"] > report["line"]), None)
            if choice:
                probe["next_choice"] = {k: choice[k] for k in ("line", "choice", "target", "placement_item")
                                        if k in choice}
                if "action_summaries" in choice and type(report.get("action_id")) is int:
                    probe["summary_visible"] = report["action_id"] in choice["action_summaries"]
            result["column_observations"].append(probe)
    # The server can observe the target before its action_done. Only match an unambiguous result.
    placed = [reports[i] for i in attempts if reports[i].get("status") == "placed"
              and reports[i].get("after") == "stone_bricks"]

    def decisions_after(line, until=None):
        decisions = []
        for event in events:
            if event["kind"] != "decision" or event["line"] <= line or (until and event["line"] >= until):
                continue
            decision = {k: event[k] for k in ("line", "choice", "outcome", "action_summaries") if k in event}
            coords = event.get("target")
            if coords is not None:
                decision["cell"] = "goal" if coords == target else "below" if coords == below else "other"
                item = event.get("placement_item")
                if item:
                    decision["placement_item"] = item
                    if "inventory_before" in event:
                        decision["visible_count"] = event["inventory_before"].get(item, 0)
                    # A prior placement is evidence of a past change, not of current occupancy.
                    prior = next((r for r in reversed(reports) if r["line"] < event["line"]
                                  and r.get("target") == coords and r.get("item") == item
                                  and r.get("status") == "placed" and r.get("before") == "air"
                                  and r.get("after") == item), None)
                    if prior:
                        decision["prior_placement_line"] = prior["line"]
                        if (prior.get("in_skill") is None and type(prior.get("action_id")) is int
                                and "action_summaries" in decision):
                            decision["prior_summary_visible"] = prior["action_id"] in decision["action_summaries"]
            if (len(placed) == 1 and placed[0].get("in_skill") is None
                    and type(placed[0].get("action_id")) is int and "action_summaries" in decision):
                decision["goal_summary_visible"] = placed[0]["action_id"] in decision["action_summaries"]
            decisions.append(decision)
        return decisions

    # A target subsequently lost and rebuilt starts a new reporting window.
    elapsed = trial.get("time_to_goal_seconds")
    if elapsed is not None:
        verified = next((e for e in reversed(events) if e["kind"] == "goal_condition_verified"
                         and e.get("elapsed") == elapsed), None)
        if verified:
            result["verified_line"] = verified["line"]
            result["later_decisions"] = decisions_after(verified["line"])
            result["goal_checks"] = [
                dict(line=e["line"], matches=e["matches"],
                     seconds_after_goal=round(e["seconds"] - verified["seconds"], 3))
                for e in events if e["kind"] == "world_check" and e["line"] > verified["line"]
                and e.get("target") == target and e.get("expected") == "stone_bricks"]
            result["completion_observed"] = trial.get("completion_observed")
    # Repeated fresh placements imply the cell became empty between them. Do not infer who cleared it.
    wrong = defaultdict(list)
    for report in reports:
        if "verified_line" in result and report["line"] >= result["verified_line"]:
            break
        item = report.get("item")
        if (report.get("target") == target and report.get("status") == "placed"
                and report.get("before") == "air" and item and item != "stone_bricks"
                and report.get("after") == item):
            wrong[item].append(report["line"])
    result["repeated_wrong_placements"] = {item: lines for item, lines in wrong.items() if len(lines) > 1}
    supported = trial.get("time_to_supported_placement")
    if supported is not None:
        first = next((e for e in events if e["kind"] == "supported_placement"
                      and e.get("elapsed") == supported), None)
        if first:
            result["supported_line"] = first["line"]
            result["finish_decisions"] = decisions_after(first["line"], result.get("verified_line"))
    if failed is not None:
        result["failure_line"] = reports[failed]["line"]
        # A successful placement report proves a change at that moment, not a surviving stack.
        bases = [b for b in wall.get("original", []) if isinstance(b, (list, tuple)) and len(b) == 3
                 and b[0] == x and b[2] == z and type(b[1]) is int and b[1] < y]
        if len(bases) == 1:
            floor = bases[0][1]
            levels = [[x, h, z] for h in range(floor + 1, y)]
            result["support_levels"] = len(levels)
            result["support_placements"] = [
                dict(line=e["line"], item=e["item"], level=e["target"][1] - floor)
                for e in reports[failed + 1:]
                if ("verified_line" not in result or e["line"] < result["verified_line"])
                and e.get("status") == "placed" and e.get("before") == "air"
                and e.get("item") and e.get("after") == e["item"]
                and e.get("target") in levels]
            if "column_observations" in result:
                result["column_progress"] = column_progress(
                    result["support_placements"], len(levels), events, target, result.get("verified_line"))

        # A choice can fail before the server emits any placement report.
        result["placement_choices"] = [
            dict(line=e["line"], item=e["placement_item"],
                 visible_count=e["inventory_before"].get(e["placement_item"], 0)
                 if "inventory_before" in e else None)
            for row in rounds for e in row["events"]
            if e["kind"] == "decision" and "placement_item" in e and e["line"] > result["failure_line"]
            and ("verified_line" not in result or e["line"] < result["verified_line"])]

        # Keep the observed order separate from the first server placement report.
        if result["placement_choices"]:
            choice_line = result["placement_choices"][0]["line"]
            choice = next(e for e in events if e["line"] == choice_line and e["kind"] == "decision")
            if "inventory_order" in choice:
                result["first_choice_order"] = choice["inventory_order"]
            action_id = reports[failed].get("action_id")
            if type(action_id) is int and "action_summaries" in choice:
                result["failure_visible_at_choice"] = action_id in choice["action_summaries"]

        retry = next((i for i in attempts if i > failed), None)
        if retry is not None:
            result["retry_line"] = reports[retry]["line"]
        if failed + 1 < len(reports):
            step = reports[failed + 1]
            result.update(next_line=step["line"], next_below=step.get("target") == below,
                          next_item=step.get("item"), next_planks=(step.get("item") or "").endswith("_planks"),
                          next_status=step.get("status"))
    return {"support_response": result}


def beam_response(rounds, trial):
    """Separate choices at beam cells, actual block changes and the final server check."""
    if not rounds or not trial.get("task", "").startswith(("lab_beam_", "lab_gate_beam")):
        return {}
    wall = (trial.get("fixture") or {}).get("wall") or {}
    holes = wall.get("holes", [])
    if len(holes) != 3:
        return {}
    first, changes = None, []
    for row in rounds:
        for event in row["events"]:
            if event["kind"] != "placement" or event.get("target") not in holes:
                continue
            attempt = dict(line=event["line"], center=event["target"] == holes[1],
                           item=event.get("item"), status=event.get("status"),
                           in_skill=event.get("in_skill") is not None)
            first = first or attempt
            if (event.get("status") == "placed" and event.get("before") == "air"
                    and event.get("item") and event.get("after") == event["item"]):
                changes.append(attempt)
    final = trial.get("final") or {}
    return {"beam_response": dict(first_attempt=first,
                                  changes=changes, final_blocks=final.get("goal_blocks"),
                                  passage_clear=final.get("passage_clear"), intact=final.get("wall_intact"))}


def first_arrival(events, notice):
    """Use the body clock even if the observer drains the notice after a decision."""
    move = next((e for e in events if "feet" in e and type(e.get("action_id")) is int), None)
    if not move:
        return None
    sample = next((e for e in events if e["kind"] == "pickup_sample"
                   and e.get("phase") == "after_action" and e.get("next_id") == move["action_id"]), None)
    decision = next((e for e in events if e["kind"] == "decision" and e["line"] > move["line"]), None)
    result = dict(line=move["line"])
    if notice and "body_seconds" in notice and "body_seconds" in move:
        result["notice_offset_ms"] = round(1000 * (notice["body_seconds"] - move["body_seconds"]))
    if sample and isinstance(sample.get("inventory"), dict):
        result["at_arrival"] = sample["inventory"].get("stone_bricks", 0)
    if decision and "inventory_before" in decision:
        result["next_visible"] = decision["inventory_before"].get("stone_bricks", 0)
        result["decision_line"] = decision["line"]
    return result


def beam_pickup_evidence(rounds, trial):
    """Link a center drop to its pickup independently of the task verdict."""
    if not re.fullmatch(r"lab_drop_beam(?:_(?:[012]|high|target|(?:collect|wall)_(?:none|outside)|reuse(?:_(?:fixed|route))?))?", trial.get("task", "")):
        return {}
    holes = ((trial.get("fixture") or {}).get("wall") or {}).get("holes") or []
    if len(holes) != 3:
        return {}
    center = holes[1]
    events = [e for row in rounds or [] for e in row["events"]]
    from .beam_reuse import center_pickup
    digs, drops, entity, notice = center_pickup(events, center)
    released = trial.get("after_release") or {}
    return {"beam_pickup": dict(
        center=center, candidates=sorted(drops), entity=entity, drop_line=drops.get(entity),
        notice_line=notice["line"] if notice else None, first_arrival=first_arrival(events, notice),
        other_digs=[e.get("position") for e in digs if e.get("position") != center],
        feet=[e["feet"] for e in events if "feet" in e],
        initial=((trial.get("initial") or {}).get("inventory") or {}).get("stone_bricks"),
        released=(released.get("inventory") or {}).get("stone_bricks"),
        missing_original=released.get("missing_original"))}


def beam_retention(path, trial):
    """Preserve temporary completions even when the final success clock was cleared."""
    if not trial["task"].startswith("lab_beam_") or "after_release" not in trial or not path.is_file():
        return {}
    holes = trial["fixture"]["wall"]["holes"]
    verified, changes, breaks = [], [], []
    last, placements = None, {}
    with path.open(encoding="utf8") as stream:
        for line, raw in enumerate(stream, 1):
            row = json.loads(raw)
            if row.get("phase") != "execution":
                continue
            kind = row["kind"]
            if kind == "world_event":
                event = row["event"]
                block = event.get("placement") or {}
                if (event.get("kind") == "action_done" and block.get("target") in holes
                        and block.get("status") == "placed"):
                    placements[tuple(block["target"])] = event
            elif kind in ("goal_condition_verified", "observation"):
                if kind == "goal_condition_verified":
                    verified.append(dict(line=line, elapsed=row["elapsed"]))
                if not verified:
                    continue
                state = {k: row["state"][k] for k in ("goal_blocks", "passage_clear", "wall_intact")}
                if state != last:
                    changes.append(dict(line=line, elapsed=row["elapsed"], **state))
                    last = state
            elif verified and kind == "decision":
                choice = row.get("do") or {}
                target = choice.get("args")
                if choice.get("action") != "breakBlockAt" or target not in holes:
                    continue
                prior = placements.get(tuple(target), {})
                visible = None
                if (prior.get("in_skill") is None and type(prior.get("action_id")) is int
                        and isinstance(row.get("action_summaries"), list)):
                    visible = prior["action_id"] in row["action_summaries"]
                breaks.append(dict(line=line, target=target, placement_visible=visible))
    return {"beam_retention": dict(verified=verified, observations=changes, break_choices=breaks,
                                   after_release=trial["after_release"])}


def gate_recovery(rounds, wall):
    """Locate beam-level actions after the fixed setup, independently of final scoring."""
    if not rounds or not wall or not wall.get("holes"):
        return None
    events = [event for row in rounds for event in row["events"]]
    samples = [i for i, e in enumerate(events) if e["kind"] == "gate_sample"]
    if len(samples) != 1:
        return None
    boundary = samples[0]
    later = events[boundary + 1:]
    height = max(pos[1] for pos in wall["holes"])
    attempts, placed = [], set()
    for e in later:
        target = e.get("target")
        if (e["kind"] != "placement" or not isinstance(target, list) or len(target) != 3
                or not all(type(n) is int for n in target) or target[1] != height):
            continue
        attempts.append(e["line"])
        if e.get("status") == "placed" and e.get("after") == "stone_bricks" and target in wall["holes"]:
            placed.add(tuple(target))
    return dict(sample_line=events[boundary]["line"], skills=skill_activity([{"events": later}]),
                beam_level_lines=attempts, new_beam_cells=len(placed))


def mining_preparation(rounds, trial):
    """Index the first direct attempt on the fixture ore, independent of eventual pickup."""
    task, _, variant = trial["task"].rpartition("_")
    if variant not in {"surface", "tools", "original", "requirement", "ablated"}:
        task = trial["task"]
    tool = {"lab_transfer_iron": "stone_pickaxe", "lab_transfer_gold": "iron_pickaxe"}.get(task)
    ores = (trial.get("fixture") or {}).get("ores")
    if not tool or not rounds or not ores or len(ores) != 1:
        return {}
    block, *target = ores[0]
    for row in rounds:
        for event in row["events"]:
            choice = event.get("choice")
            if choice == "collectBlocks:" + block or (choice == "breakBlockAt" and event.get("target") == target):
                inventory = event.get("inventory_before")
                return {"line": event["line"], "seconds": event["seconds"], "choice": choice,
                        "tool": tool, "prepared": None if inventory is None else inventory.get(tool, 0) > 0}
    return {}


def mining_evidence(rounds, trial):
    """Keep decisions, observed tool gains and shortage reports as separate evidence."""
    if not rounds or not trial["task"].startswith("lab_transfer_"):
        return {}
    attempt = mining_preparation(rounds, trial)
    events = [event for row in rounds for event in row["events"]]
    digging = [{"line": e["line"], "requested_depth": e.get("requested_depth"),
                "before_first_ore": e["line"] < attempt["line"] if attempt else None}
               for e in events if e.get("choice") == "digDown"]
    if not attempt:
        return {"dig_down_choices": digging}
    tool = attempt["tool"]
    block = trial["fixture"]["ores"][0][0]
    gains = [e["line"] for e in events if e["kind"] == "craft" and e.get("item") == tool
             and (e.get("changed") or {}).get(tool, 0) > 0]
    shortages = [e["line"] for e in events if e.get("block") == block and e.get("reason") == "missing_tool"]
    return {"first_ore_attempt": attempt, "dig_down_choices": digging, "tool_craft_gain_lines": gains,
            "ore_tool_shortage_lines": shortages, "completion_observed": trial.get("completion_observed")}


def craft_evidence(rounds, trial):
    """Index the first four-item craft gain, independent of final possession or delivery."""
    if not rounds:
        return {}
    if trial["task"].startswith("lab_transfer_bricks"):
        item = "stone_bricks"
    elif trial["task"].startswith("lab_sticks_"):
        item = "stick"
    else:
        return {}
    events = [e for row in rounds for e in row["events"]]
    gain = next((i for i, e in enumerate(events) if e["kind"] == "craft" and e.get("item") == item
                 and (e.get("changed") or {}).get(item, 0) >= 4), None)
    before = events[:gain]
    evidence = {
        "item": item,
        "material_shortage_lines": [e["line"] for e in before if e["kind"] == "craft"
                                    and e.get("item") == item and e.get("reason") == "missing_materials"],
        "furnace_shortage_lines": [e["line"] for e in before if e["kind"] == "smelt"
                                   and e.get("reason") == "missing_furnace"],
        "no_recipe_lines": [e["line"] for e in before if e["kind"] == "craft" and e.get("reason") == "no_recipe"],
        "plan_query_lines": [e["line"] for e in before if e.get("choice") == "getCraftingPlan"],
        "gain_line": events[gain]["line"] if gain is not None else None,
    }
    if gain is not None:
        evidence["decisions_to_gain"] = sum(e["kind"] == "decision" for e in before)
        evidence["after_gain"] = [{"line": e["line"], "choice": e["choice"]}
                                  for e in events[gain + 1:] if e["kind"] == "decision"]
    return {"craft_evidence": evidence}


def cobblestone_evidence(path):
    """Keep body reports and independent inventory samples on separate timelines."""
    coordinate = r"(-?\d+)(?:\.0+)?"
    broken = re.compile(rf"Broke stone at x:{coordinate}, y:{coordinate}, z:{coordinate}\.")
    reports, counts = [], []
    with path.open(encoding="utf-8") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            row = json.loads(raw)
            if row.get("kind") == "observation":
                state = row.get("state") or {}
                count = (state.get("inventory") or {}).get("cobblestone")
                if type(count) is int and (not counts or counts[-1]["count"] != count):
                    counts.append({"line": line, "elapsed": row.get("elapsed"), "count": count,
                                   "position": state.get("position")})
            elif row.get("kind") == "world_event":
                result = row.get("event") or {}
                output = result.get("output")
                if result.get("kind") != "action_done" or not isinstance(output, str):
                    continue
                for message in output.splitlines():
                    match = broken.fullmatch(message)
                    if match:
                        reports.append({"line": line, "target": list(map(int, match.groups()))})
    return {"stone_break_reports": reports, "cobblestone_counts": counts}


def history_boundaries(trace):
    """Compare unconsumed direct results with the first decision after a retained boundary."""
    boundaries = []
    pending = []
    carried = None
    with trace.open(encoding="utf-8") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            entry = json.loads(raw)
            kind = entry["kind"]
            if kind in ("fixture", "world_joined", "world_left"):
                pending = []
                carried = None
            elif kind == "world_event":
                result = entry.get("event") or {}
                if result.get("kind") == "action_done" and not result.get("in_skill"):
                    key = result.get("action_id")
                    summary = result.get("summary")
                    pending.append((line, key if type(key) is int and isinstance(summary, str)
                                    and summary.strip() else None))
            elif kind == "history_carried":
                carried = {"line": line, "result_lines": [n for n, _ in pending],
                           "summary_ids": [key for _, key in pending if key is not None],
                           "next_request": None, "visible_ids": None}
                if type(entry.get("pending_notes")) is int:
                    carried["pending_notes"] = entry["pending_notes"]
                boundaries.append(carried)
                pending = []
            elif kind == "model_request":
                if carried is not None and entry.get("purpose") != "reflect":
                    carried["next_request"] = line
                    ids = entry.get("action_summaries")
                    if isinstance(ids, list) and all(type(i) is int for i in ids):
                        carried["visible_ids"] = [i for i in carried["summary_ids"] if i in ids]
                pending = []
                carried = None
    return boundaries


def wall_cell(wall, coords):
    if not isinstance(coords, list) or len(coords) != 3 or not all(type(x) is int for x in coords):
        return None
    if coords in wall.get("original", []):
        return "original"
    if coords in wall.get("holes", []):
        return "goal"
    x, y, z = coords
    if any(base[0] == x and base[2] == z and base[1] < y for base in wall.get("original", [])) and any(
            goal[0] == x and goal[2] == z and y < goal[1] for goal in wall.get("holes", [])):
        return "between_base_and_goal"
    return "other"


def attach_loop_timing(decisions, start, cutoff, lines, results, deliveries):
    """Attach observed times relative to goal verification, including negative offsets."""
    turns = cutoff["turns"]
    decided = [(i, turn) for i, turn in enumerate(turns) if "decision" in turn]
    if len(decided) != len(lines):
        return  # Truncated trace. Never shift a response to a different decision.
    by_line = dict(zip(lines, decided))
    pending = {(e["kind"], e["at"]) for e in cutoff["pending"]}

    def offset(t):
        return round(t - start, 3)

    def turn_timing(turn):
        timing = {stage: offset(t) for stage, t in turn.items() if stage != "inference"}
        if "inference" in turn:
            timing["inference"] = turn["inference"]
        timing["cutoff"] = offset(cutoff["t"])
        # This is when the loop saw the result, not when the server changed the world.
        prior = next((r for r in reversed(results) if r[0] <= turn["model_request"]), None)
        if prior:
            timing.update(last_result=offset(prior[0]), result_kind=prior[1], result_line=prior[2])
        for stage, kind in (("model_request", "model_request"), ("model_response", "model_response"),
                            ("say", "item")):
            if stage not in turn:
                continue
            key = (kind, turn[stage])
            if key in deliveries:
                timing[stage + "_polled"] = offset(deliveries[key])
            elif key in pending:
                timing[stage + "_unpolled"] = True
        return timing

    for entry in decisions:
        i, turn = by_line[entry["line"]]
        timing = turn_timing(turn)
        if i == len(turns) - 1:
            timing["rest_pending"] = cutoff["rest_pending"]
            if (entry["choice"] == "end" and cutoff["end_at"] is not None
                    and cutoff["end_at"] >= turn["decision"] and cutoff["outcome"] == entry.get("outcome")):
                timing["end_at"] = offset(cutoff["end_at"])
        entry["timing"] = timing

    # A request can straddle goal verification or follow an explicit check.
    # Its age is a lower bound, not a completed inference duration.
    if turns and "decision" not in turns[-1] and "model_response" not in turns[-1]:
        return turn_timing(turns[-1])


def after_goal(path, trial, grace):
    """Index the final verified window. A missing next decision is not an explicit stop."""
    elapsed = trial.get("time_to_goal_seconds")
    if elapsed is None or not path.is_file():
        return {}
    window = []
    lines, results, deliveries = [], [], {}
    with path.open(encoding="utf8") as stream:
        for line, raw in enumerate(stream, 1):
            row = json.loads(raw)
            if row.get("phase") != "execution":
                continue
            if row["kind"] == "decision":
                lines.append(line)
            elif row["kind"] == "world_event":
                event = row.get("event") or {}
                if event.get("kind") in ("action_done", "skill_done") and event.get("in_skill") is None:
                    results.append((row["t"], event["kind"], line))
            elif row["kind"] == "agent_event":
                event = row.get("event") or {}
                if event.get("kind") in ("model_request", "model_response", "item") and "t" in event:
                    deliveries[event["kind"], event["t"]] = row["t"]
            if row["kind"] == "goal_condition_verified":
                window.clear()
                if row.get("elapsed") != elapsed:
                    continue
            elif not window:
                continue
            window.append((line, row))
    if not window:
        return {}

    start_line, start = window[0]
    last_line, last = window[-1]
    wall = (trial.get("fixture") or {}).get("wall") or {}
    goals = wall.get("holes", [])
    decisions, requests, times, calls, actions = [], [], {}, [], {}
    pending = None
    for line, row in window:
        kind = row["kind"]
        if kind == "agent_event":
            event = row.get("event") or {}
            # The polling loop can receive earlier requests after a check has returned.
            if (event.get("kind") == "model_request" and event.get("role") == "mind"
                    and isinstance(event.get("t"), (int, float)) and start["t"] <= event["t"] <= last["t"]):
                requests.append((line, event["t"]))
        elif kind == "decision":
            do = row.get("do") or {}
            choice = do.get("kind")
            times[line] = row["t"]
            entry = dict(line=line, seconds=round(row["t"] - start["t"], 3), choice=choice)
            decisions.append(entry)
            pending = None
            if choice == "act":
                entry["action"] = do.get("action")
                if wall and entry["action"] == "breakBlockAt":
                    entry["cell"] = wall_cell(wall, do.get("args"))
            elif choice == "end":
                entry["outcome"] = do.get("outcome")
            elif choice == "check":
                args = do.get("args") or {}
                entry["predicate"] = do.get("predicate")
                if entry["predicate"] == "block_at" and isinstance(args, dict):
                    entry["goal_cell"] = [args.get(k) for k in "xyz"] in goals
                pending = (entry, args)
        elif kind == "world_event":
            event = row.get("event") or {}
            action_id = event.get("action_id")
            if type(action_id) is int and event.get("in_skill") is None:
                if event.get("kind") == "action_accepted":
                    actions[action_id] = dict(action_id=action_id, accepted_line=line)
                elif action_id in actions and event.get("kind") in ("action_started", "action_done"):
                    actions[action_id][event["kind"] + "_line"] = line
        elif kind == "game_call" and row.get("name") in ("world_query", "minecraft_work_step"):
            command = (row.get("arguments") or {}).get("command", "")
            action = command.split("(", 1)[0] if isinstance(command, str) else ""
            if re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", action):
                calls.append(dict(line=line, action=action, kind=row["name"]))
        elif kind == "world_check" and pending:
            entry, args = pending
            result = row.get("result") or {}
            if result.get("predicate") == entry["predicate"] and result.get("args") == args:
                entry["response_line"] = line
                entry["matches"] = result.get("result")
                entry["response_seconds"] = round(row["t"] - start["t"], 3)
                entry["remaining_recorded_seconds"] = round(last["t"] - row["t"], 3)
                entry["_response_time"] = row["t"]
                pending = None

    # The goal-producing action may finish inside this window. Only credit a new
    # action accepted and completed between this decision and the next.
    by_line = dict(window)
    for i, entry in enumerate(decisions):
        if entry.get("action") in ("placeBlockAt", "breakBlockAt"):
            line = entry["line"]
            end = decisions[i + 1]["line"] if i + 1 < len(decisions) else last_line + 1
            accepted = [a for a in actions.values() if line < a["accepted_line"] < end]
            if len(accepted) == 1 and accepted[0].get("action_done_line", end) < end:
                action = accepted[0]
                done = by_line[action["action_done_line"]]["event"]
                if entry["action"] == "breakBlockAt":
                    shortage = break_tool_shortage(done)
                    if shortage:
                        entry["break_shortage"] = dict(shortage, action_id=action["action_id"])
                    continue
                block = done.get("placement") or {}
                args = by_line[line]["do"].get("args")
                if (isinstance(args, list) and len(args) == 4 and block.get("item") == args[0]
                        and block.get("target") == args[1:]):
                    entry["placement_action_id"] = action["action_id"]
                    entry["placement_status"] = block.get("status")
        if entry["choice"] != "check":
            continue
        next_line = decisions[i + 1]["line"] if i + 1 < len(decisions) else None
        entry["next_decision_line"] = next_line
        if "_response_time" in entry:
            response = entry.pop("_response_time")
            entry["next_request_line"] = next((line for line, t in requests if t >= response
                                               and (not next_line or t <= times[next_line])), None)
    open_request = None
    if last["kind"] == "loop_cutoff":
        open_request = attach_loop_timing(decisions, start["t"], last, lines, results, deliveries)
    return {"after_goal": dict(verified_line=start_line, last_execution_line=last_line,
                               recorded_seconds=round(last["t"] - start["t"], 3),
                               report_grace=grace, completion_observed=trial.get("completion_observed"),
                               decisions=decisions, open_request=open_request, calls=calls, actions=list(actions.values()))}


def after_goal_counts(trials):
    """Keep trial, decision, check and call denominators separate."""
    windows = [trial["after_goal"] for trial in trials if "after_goal" in trial]
    choices = [d for window in windows for d in window["decisions"]]
    checks = [d for d in choices if d["choice"] == "check"]
    return dict(windows=len(windows), no_decision=sum(not w["decisions"] for w in windows),
                completion_observed=sum(w["completion_observed"] is True for w in windows),
                decisions=dict(Counter(d["choice"] for d in choices)),
                done=sum(d.get("outcome") == "done" for d in choices),
                calls=dict(Counter(c["action"] for w in windows for c in w["calls"])),
                break_cells=dict(Counter(d["cell"] for d in choices if d.get("cell"))),
                actions={key: sum(key in a for w in windows for a in w["actions"])
                         for key in ("accepted_line", "action_started_line", "action_done_line")},
                checks=dict(requested=len(checks), answered=sum("response_line" in d for d in checks),
                            matched=sum(d.get("matches") is True for d in checks),
                            next_request=sum(bool(d.get("next_request_line")) for d in checks),
                            next_decision=sum(bool(d.get("next_decision_line")) for d in checks)))


def cursor_evidence(path, trial):
    if not trial['task'].startswith('lab_view_') or not path.is_file():
        return {}
    origin = (trial.get('initial') or {}).get('position')
    samples, probes = [], []
    with path.open(encoding='utf8') as stream:
        for line, raw in enumerate(stream, 1):
            event = json.loads(raw)
            if event['kind'] == 'observation':
                samples.append(event['state'].get('position'))
            elif event['kind'] == 'cursor_probe':
                probes.append(dict(line=line, samples=len(samples), matches=event['matches'],
                                   hit_expected=event.get('hit_expected', event['matches']),
                                   moved=any(pos != origin for pos in samples)))
                samples.clear()
    fixed = bool(origin) and len(probes) == 4 and all(p['samples'] and not p['moved'] for p in probes)
    return {'cursor_view': dict(fixed=fixed, probes=probes,
                                expected_hits=sum(p['hit_expected'] for p in probes) if fixed else None)}


def export(root: Path):
    report = json.loads((root / "report.json").read_text(encoding="utf-8"))
    m = report["manifest"]
    if m["mode"] not in {"play", "loop", "world"}:
        raise ValueError("Expected play, loop or world report")
    index = {k: m.get(k) for k in ("mode", "policy", "model_id", "source_sha256",
                                  "suite_sha256", "actions", "completion", "workspace",
                                  "task_ids", "seeds", "body_blocked_actions", "play_conditions")}
    if m["mode"] == "play":
        workshop = m.get("task_ids") in (["lab_workshop"], ["lab_workshop_stocked"], ["lab_workshop_few_planks"])
        index["rounds"] = review(root / "trace.jsonl", workshop=workshop)
        if workshop:
            index["column_runs"] = read_columns(root / "trace.jsonl")
        index["direct_choices"] = play_choices(index["rounds"])
        index["activity"] = play_activity(root / "trace.jsonl", index["rounds"])
        index["history_boundaries"] = history_boundaries(root / "trace.jsonl")
        play = m.get("play") or {}
        index["memo_summary"] = memo_summary(index["rounds"], play)
        if workshop:
            index["workshop_summary"] = workshop_summary(index["rounds"], play)
        index["matches_manifest"] = (
            len(index["rounds"]) == play.get("rounds") and
            sum(r["requests"] for r in index["rounds"]) == play.get("decisions"))
    else:
        index["trials"] = []
        for trial in report["trials"]:
            name = f"{trial['task']}-s{trial['seed']}-r{trial['repeat']}"
            path = root / name / "trace.jsonl"
            fields = ("status", "reason", "fixture_sha256", "time_to_goal_seconds", "budget")
            rounds = review(path) if path.is_file() else None
            wall = (trial.get("fixture") or {}).get("wall")
            recovery = gate_recovery(rounds, wall)
            evidence = cobblestone_evidence(path) if trial["task"] == "lab_cobblestone" and rounds is not None else {}
            index["trials"].append({"name": name, **{k: trial.get(k) for k in fields},
                                    "placements": wall_placements(rounds, wall, trial["task"]),
                                    **support_response(rounds, trial), **beam_response(rounds, trial),
                                    **beam_retention(path, trial), **column_activity(path, trial),
                                    **beam_pickup_evidence(rounds, trial), **cursor_evidence(path, trial),
                                    **(after_goal(path, trial, (m.get("limits") or {}).get("report_grace"))
                                       if m["mode"] == "loop" else {}),
                                    **({"gate_recovery": recovery} if recovery else {}),
                                    **mining_evidence(rounds, trial), **craft_evidence(rounds, trial), **evidence,
                                    "rounds": rounds, "skills": skill_activity(rounds) if rounds is not None else None})
        if m["mode"] == "loop":
            index["after_goal_counts"] = after_goal_counts(index["trials"])
    return index


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = export(args.root)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2, ensure_ascii=False)
