"""Select verified support examples from one play, without access to the task or scorer."""
import hashlib
import re

from .lab import column_note, pair_columns, support_examples, support_memories
from .play_review import read_columns, review


def read_examples(trace):
    events = [event for row in review(trace, workshop=True) for event in row['events']]
    repairs = list(support_examples(events))
    return repairs, pair_columns(read_columns(trace), repairs)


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
