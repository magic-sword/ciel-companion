"""Audit matched three-level column trials. Run with python -m server.benchmark.column_pairs DIR ..."""
import argparse
import hashlib
import json
from pathlib import Path

from .lab import column_note, neighbor_note, support_memories
from .play_pairs import condition, events, read
from .play_review import export


def check_recall(source, arm, summary):
    """Remove only the verified note, so paired failure summaries can be compared."""
    hidden = arm == 'withheld'
    match = source['withheld' if hidden else 'selected']
    repair = match['repair']
    recording, = source['recordings']
    if (not repair or repair['support'] != match['item'] or match['trace_sha256'] != recording['trace_sha256']
            or source['checks'] != [dict(item=match['item'], count=1, available=True)]):
        raise ValueError('Unmatched play evidence or stock check')
    if hidden:
        if ('## play' in summary or '[fact]' in summary
                or not {'selected', 'included_repair_lines', 'shown_sha256'}.isdisjoint(source)):
            raise ValueError('Unexpected recall in hidden control')
        return match, summary
    note = column_note(match)
    if arm == 'stack' and 'included_repair_lines' in source:
        raise ValueError('Unexpected repair in stack control')
    if arm == 'combined':
        note += support_memories(repair['item'], repair['support'])['material'].removeprefix('## play\n')
        if source['included_repair_lines'] != repair['lines']:
            raise ValueError('Different support example')
    if ('withheld' in source or summary.count('## play') != 1 or summary.count(note) != 1
            or hashlib.sha256(note.encode()).hexdigest() != source['shown_sha256']):
        raise ValueError('Displayed recall differs from selected evidence')
    baseline = summary.replace(note, '')
    if '[fact]' in baseline:
        raise ValueError('Additional facts in summary')
    return match, baseline


def outside_column(rounds, target, verified):
    placements = []
    for row in rounds:
        for e in row['events']:
            if verified is not None and e['line'] >= verified:
                return placements
            if (e['kind'] == 'placement' and e.get('status') == 'placed' and e.get('before') == 'air'
                    and e.get('after') == e.get('item') and e.get('item') and e.get('target')
                    and e['target'][::2] != target[::2]):
                placements.append(dict(line=e['line'], target=e['target'], item=e['item']))
    return placements


def trial_row(root, trial, review, arm):
    response = review['support_response']
    probe, = response['column_observations']
    line = probe['line']
    target, = trial['fixture']['wall']['holes']
    x, y, z = target
    cells = [dict(target=[x, y-i, z], name='air' if i < 4 else 'stone_bricks') for i in range(1, 5)]
    if (trial['status'] not in ('passed', 'failed') or y != 67 or response['support_levels'] != 3
            or probe['cells'] != cells or probe['displayed_y'] != [66, 65, 64, 63]
            or not probe['summary_visible'] or line != response['failure_line']
            or response['recall_lines'] != ([] if arm == 'withheld' else [line])):
        raise ValueError(f'Invalid first failure observation in {root}')
    trace = list(events(root / review['name'] / 'trace.jsonl'))
    summary = trace[line-1]['event']['summary']
    if not summary.endswith(neighbor_note(cells, column=True)):
        raise ValueError('Missing visible column')
    source = trial['recovery_source']
    match, baseline = check_recall(source, arm, summary)
    activity = review['column_activity']
    decisions = activity['decision_lines']
    first = trace[decisions[0]-1]['do']
    if (first.get('action') != 'placeBlockAt' or first.get('args') != ['stone_bricks', *target]
            or not decisions[0] < line < decisions[1] or probe['next_choice']['line'] != decisions[1]):
        raise ValueError('Different initial action')
    choice = probe['next_choice']
    progress = response['column_progress']
    row = dict(arm=arm, choice=choice, bottom=choice.get('placement_item') == 'oak_planks'
               and choice.get('target') == [x, 64, z], brick=bool(progress['brick_in_support_lines']),
               planks=len(progress['plank_lines']), decisions=len(decisions), moved=bool(activity['new_cells']),
               status=trial['status'], reason=trial['reason'], seconds=trial['time_to_goal_seconds'],
               base_intact=response['base_intact'], completion=trial.get('completion_observed'),
               outside=outside_column(review['rounds'], target, response.get('verified_line')),
               after=[d.get('action', d['choice']) for d in review.get('after_goal', {}).get('decisions', [])])
    return row, (match, source['recordings'], trial['workspace'], trial['budget']), baseline


def audit(roots):
    runs = {}
    common = comparison = None
    for root in roots:
        report = read(root / 'report.json')
        m = report['manifest']
        trials = report['trials']
        if (root.name in runs or m['completion'] != 'complete' or m['mode'] != 'loop'
                or m['policy'] != 'practical-v1' or len(trials) != 2 or m['planned_trials'] != 2
                or m['task_ids'] != [t['task'] for t in trials]):
            raise ValueError(f'Duplicate or incomplete pair: {root}')
        rows = []
        pair = None
        for t, review in zip(trials, export(root)['trials'], strict=True):
            target, = t['fixture']['wall']['holes']
            offset = -3 if '_mirror_' in t['task'] else 3
            layout = 'mirror' if offset < 0 else 'first_4'
            prefix = f'lab_support_3_column_{layout}_stack'
            arm = {prefix: 'stack', prefix + '_material': 'combined',
                   prefix + '_material_withheld': 'withheld'}[t['task']]
            if (target != ([offset, 67, 0] if t['seed'] % 2 else [0, 67, offset])
                    or t['initial']['inventory'] != dict(oak_planks=3, stone_bricks=1)
                    or m['limits']['tasks'][t['task']] != t['budget']):
                raise ValueError(f'Unexpected layout, inventory or budget: {root}')
            row, evidence, baseline = trial_row(root, t, review, arm)
            settings = (condition(m), m['workspace'], {k: v for k, v in m['limits'].items() if k != 'tasks'}, evidence)
            local = (t['seed'], t['fixture']['wall'], baseline)
            if ((common is not None and settings != common) or (pair is not None and local != pair)):
                raise ValueError(f'Incompatible conditions: {root}')
            common, pair = settings, local
            rows.append(row)
        arms = {r['arm'] for r in rows}
        if len(arms) != 2 or 'combined' not in arms or (comparison and arms != comparison):
            raise ValueError(f'Expected one combined arm and one control: {root}')
        comparison = arms
        runs[root.name] = dict(target=target, seed=trials[0]['seed'], trials=rows)
    return runs


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roots', type=Path, nargs='+')
    print(json.dumps(audit(parser.parse_args().roots), ensure_ascii=False, indent=2))
