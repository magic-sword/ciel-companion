"""Select verified support examples from one play, without access to the task or scorer."""
import hashlib
import json
import re

from .lab import column_note, fingerprint, support_memories
from .play_review import existing_then_above


VIEW_FIELDS = ('pos', 'health', 'food', 'inventory', 'held', 'owner_seen', 'players',
               'hostiles', 'blocks', 'surroundings', 'night', 'summary')


class RecallProbe:
    """Compare the request immediately after lookup, without changing any message sent."""
    def __init__(self, describe=None):
        self.pending = None
        self.describe = describe
        self.first = True
        self.seen = None

    def observe(self, seen):
        if self.first or self.pending:
            self.seen = seen

    def record_view(self, messages, trace):
        seen, self.seen = self.seen, None
        if not self.describe or not seen:
            return
        rendered = self.describe(seen)
        last = messages[-1]
        if last['role'] != 'user' or last['content'].count('SYSTEM: ' + rendered) != 1:
            return
        # Re-render copies only. An equal omission hash isolates a differing field.
        without = {key: fingerprint(self.describe({k: v for k, v in seen.items() if k != key}))
                   for key in VIEW_FIELDS}
        stock = list(seen.get('inventory') or {})
        held = seen.get('held')
        index = stock.index(held) if held in stock else (-1 if held else None)
        reply = messages[-2] if len(messages) > 1 and messages[-2]['role'] == 'assistant' else None
        trace('support_view', stage='first' if self.first else 'recall', rendered=fingerprint(rendered),
              without=without, held_index=index, reply=fingerprint(reply) if reply else None)

    def bind(self, event, original, memory):
        insert = '\n' + memory.rstrip() if memory else ''
        displayed = event['summary']
        if not original or not displayed.startswith(original + insert):
            raise ValueError('Unexpected recall insertion')
        control = original + displayed[len(original + insert):]
        self.pending = (event['action_id'], displayed, control)

    def record_request(self, request, trace):
        if self.first or self.pending:
            self.record_view(request['messages'], trace)
            self.first = False
        if self.pending is None:
            return
        action, displayed, control = self.pending
        self.pending = None
        messages = request['messages']
        last = messages[-1]
        text = last['content']
        hits = text.count(displayed) if last['role'] == 'user' else 0
        parts = dict(request=fingerprint(request), history=fingerprint(messages[:-1]))
        if hits == 1:
            normalized = dict(last, content=text.replace(displayed, control, 1))
            parts['observation_without_recall'] = fingerprint(normalized)
            parts['without_recall'] = fingerprint(dict(request, messages=[*messages[:-1], normalized]))
        trace('recall_input', action_id=action, shown=displayed != control, matches=hits, sha256=parts)


def read_existing(trace):
    with trace.open(encoding='utf8') as stream:
        return list(existing_then_above(map(json.loads, stream)))


def existing_lookup(recording, *, show):
    examples, source = recording
    evidence = dict(recordings=[source], checks=[], reason='not_triggered')

    async def select(placement, cells, check):
        item = placement.get('item')
        xyz = placement.get('target')
        evidence['reason'] = 'no_clear_top'
        if (not item or placement.get('status') != 'already_present'
                or placement.get('before') != item or placement.get('after') != item
                or not isinstance(xyz, list) or len(xyz) != 3 or not all(type(n) is int for n in xyz)
                or not cells or cells[0] != dict(target=[xyz[0], xyz[1]+1, xyz[2]], name='air')):
            return
        if not examples:
            evidence['reason'] = 'no_matching_play'
            return
        example = next((e for e in reversed(examples) if e['item'] == item), examples[-1])
        args = dict(item=item, count=1)
        status, reply = await check('inventory_at_least', args)
        if status != 200 or type(reply.get('result')) is not bool:
            raise RuntimeError('Cannot verify placement inventory')
        evidence['checks'].append(dict(args, available=reply['result']))
        if not reply['result']:
            evidence['reason'] = 'insufficient_stock'
            return
        note = f"## play\n- [fact] {example['item']} がすでにあったとき、その1マス上の空気に同じ材料を置けた。\n"
        evidence.update(reason='shown' if show else 'withheld', existing=example,
                        candidate_sha256=hashlib.sha256(note.encode()).hexdigest())
        if show:
            return note

    return select, evidence


def gap(placement, cells):
    """Count consecutive empty cells down to a known boundary, never through unknown space."""
    target = placement.get('target')
    if not isinstance(target, list) or len(target) != 3 or not all(type(v) is int for v in target):
        return None
    x, y, z = target
    for depth, cell in enumerate(cells):
        if cell.get('target') != [x, y-depth-1, z]:
            return None
        name = cell.get('name')
        if name != 'air':
            if (isinstance(name, str) and re.fullmatch(r'[a-z0-9_]+', name)
                    and name not in ('water', 'lava', 'cave_air', 'void_air', 'unknown')):
                return depth
            return None
    return None


def lookup(recording, *, show):
    (repairs, columns), source = recording
    evidence = dict(recordings=[source], checks=[], reason='not_triggered')

    async def select(placement, cells, check):
        if (placement.get('status') != 'not_placed' or placement.get('reason') != 'no_support'
                or placement.get('before') != 'air' or placement.get('after') != 'air'
                or not placement.get('item')):
            return
        depth = gap(placement, cells)
        evidence.update(gap=depth, reason='no_observed_gap')
        if not depth:
            return
        if depth == 1:
            candidates = [(repair, None) for repair in repairs]
        else:
            candidates = [(run['repair'], run) for run in columns
                          if run.get('repair') and len(run['lines']) >= depth]
        goal = placement['item']
        evidence['reason'] = 'no_matching_play'
        checked = set()
        for repair, run in sorted(reversed(candidates), key=lambda pair: pair[0]['item'] != goal):
            item = repair['support']
            if item in checked:
                continue
            checked.add(item)
            args = dict(item=item, count=depth + int(item == goal))
            status, reply = await check('inventory_at_least', args)
            if status != 200 or type(reply.get('result')) is not bool:
                raise RuntimeError('Cannot verify support inventory')
            evidence['checks'].append(dict(args, available=reply['result']))
            if not reply['result']:
                evidence['reason'] = 'insufficient_stock'
                continue
            facts = support_memories(repair['item'], item)
            note = (column_note(run) + facts['material'].removeprefix('## play\n')
                    if run else facts['relative'])
            evidence.update(reason='shown' if show else 'withheld', repair=repair,
                            column_lines=run['lines'] if run else [],
                            candidate_sha256=hashlib.sha256(note.encode()).hexdigest())
            if show:
                return note
            return

    return select, evidence
