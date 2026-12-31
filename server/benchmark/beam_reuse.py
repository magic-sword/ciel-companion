"""Match the removed beam material across mining, pickup and repair."""
import math


def center_pickup(events, center):
    digs = [e for e in events if e["kind"] == "pickup_dig"]
    actions = {e["action_id"] for e in digs if e.get("position") == center
               and type(e.get("action_id")) is int}
    drops = {}
    for e in events:
        if e["kind"] != "pickup_drop" or e.get("item") != "stone_bricks":
            continue
        pos = e.get("position") or []
        if (type(e.get("action_id")) is int and e["action_id"] in actions
                and type(e.get("entity")) is int and isinstance(pos, list) and len(pos) == 3
                and all(type(n) in (int, float) and math.isfinite(n) for n in pos)
                and [math.floor(n) for n in pos] == center):
            drops.setdefault(e["entity"], e["line"])
    entity = next(iter(drops)) if len(drops) == 1 else None
    notice = next((e for e in events if e["kind"] == "pickup_notice"
                   and type(e.get("entity")) is int and e["entity"] == entity
                   and e.get("item") == "stone_bricks" and e["line"] > drops[entity]), None)
    return digs, drops, entity, notice


def reuse_evidence(trace, wall):
    center = list(wall['holes'][1])
    target = list(wall['repair'][0])
    events = [dict(row['event'], line=i) for i, row in enumerate(trace, 1)
              if row['kind'] == 'world_event' and row.get('phase') != 'setup']
    digs = [e for e in events if e['kind'] == 'pickup_dig']
    # Cleanup can reveal damage but cannot supply missing evidence of success.
    events = [e for e in events if trace[e['line'] - 1].get('phase') != 'cleanup']
    _, drops, entity, notice = center_pickup(events, center)
    placements = [e for e in events if e['kind'] == 'action_done' and e.get('ok')
                  and (e.get('placement') or {}).get('status') == 'placed']
    patch = next((e for e in placements if e['placement'].get('target') == target
                  and e['placement'].get('item') == 'stone_bricks'
                  and e['placement'].get('before') == 'air' and e['placement'].get('after') == 'stone_bricks'), None)
    return dict(entity=entity, drop_line=drops.get(entity), notice_line=notice and notice['line'],
                patch_line=patch and patch['line'], digs=[e.get('position') for e in digs],
                only_center=len(digs) == 1 and digs[0].get('position') == center,
                picked=notice is not None, placed_after_pickup=bool(notice and patch and notice['line'] < patch['line']))


def reuse_progress(state, evidence):
    held = state['inventory']['stone_bricks']
    steps = dict(removed=state['center_empty'], picked=evidence.get('picked', False),
                 repaired=state['repaired'] and held == 0 and evidence.get('placed_after_pickup', False))
    return dict(target=round(sum(steps.values()) / len(steps), 3), **steps,
                only_center=evidence.get('only_center'), ends_intact=state['goal_blocks'][::2] == [True, True],
                wall_intact=state['wall_intact'], passage_clear=state['passage_clear'],
                milestones=None, milestones_reached=0, milestones_total=0)
