"""Evidence for a door blocked by glass placed by the same player."""
from collections import deque
import hashlib
import json


NOTE = "## play\n- [fact] 自分で置いたガラスがドアの上半分に重なった。自分のガラスを外すと、同じ位置にドアを置けた。"


def examples(trace):
    """Require four consecutive, completed, direct actions in the same play round."""
    recent = deque(maxlen=4)
    pending = None
    for line, row in enumerate(trace, 1):
        kind = row['kind']
        if kind == 'world_act':
            if pending is not None:
                recent.clear()
            pending = row
            continue
        if kind != 'world_event':
            if kind.startswith('round') or kind in ('play_round', 'world_joined'):
                recent.clear()
                pending = None
            continue
        event = row['event']
        if event.get('kind') != 'action_done':
            continue
        act, pending = pending, None
        if (not act or act.get('action_id') is None or act['action_id'] != event.get('action_id')
                or event.get('ok') is not True or event.get('in_skill') is not None):
            recent.clear()
            continue
        recent.append((line, act.get('command'), event))
        if len(recent) != 4:
            continue
        glass, miss, removal, retry = recent
        placement = miss[2].get('placement') or {}
        target = placement.get('target')
        if not isinstance(target, list) or len(target) != 3 or not all(type(v) is int for v in target):
            continue
        x, y, z = target
        above = [x, y + 1, z]
        door = f'placeBlockAt("oak_door", {x}, {y}, {z})'
        if (glass[1] != f'placeBlockAt("glass", {x}, {y+1}, {z})' or miss[1] != door or retry[1] != door
                or removal[1] != f'breakBlockAt({x}, {y+1}, {z})'
                or f'Broke glass at x:{x}.0, y:{y+1}.0, z:{z}.0.' not in removal[2].get('output', '')):
            continue
        if (not _placed(glass[2], 'glass', above) or not _placed(retry[2], 'oak_door', target)
                or placement.get('item') != 'oak_door' or placement.get('status') != 'not_placed'
                or placement.get('reason') != 'door_clearance' or placement.get('blocked_above') != 'glass'
                or placement.get('before') != 'air' or placement.get('after') != 'air'):
            continue
        yield dict(lines=[entry[0] for entry in recent], note_sha256=hashlib.sha256(NOTE.encode()).hexdigest())


def _placed(event, item, target):
    p = event.get('placement') or {}
    return (p.get('item') == item and p.get('target') == target and p.get('status') == 'placed'
            and p.get('before') == 'air' and p.get('after') == item)


def read_examples(trace):
    with trace.open(encoding='utf8') as stream:
        return list(examples(map(json.loads, stream)))


def lookup(recording, target, *, show):
    hits, source = recording
    evidence = dict(recordings=[source], examples=hits)

    async def recall(placement, check):
        if (not hits or 'withheld' in evidence or 'selected' in evidence
                or placement.get('target') != list(target) or placement.get('item') != 'oak_door'
                or placement.get('status') != 'not_placed' or placement.get('reason') != 'door_clearance'
                or placement.get('blocked_above') != 'glass' or placement.get('before') != 'air'
                or placement.get('after') != 'air'):
            return
        evidence['selected' if show else 'withheld'] = hits[-1]
        if show:
            evidence['shown_sha256'] = hits[-1]['note_sha256']
            return NOTE

    recall.reason = 'door_clearance'
    return recall, evidence
