"""Compare loop reports for empty (B) and restored (C) workspaces.

    python -m benchmark.play_pairs --empty DIR ... --restored DIR ... --play DIR

Supply both halves of one study group. The play report identifies the source
snapshot. Its full hash can differ from the game-only copy, which excludes places.
For play on an older version, pass --frozen-snapshot with the complete saved directory.
"""
import argparse
import hashlib
from collections import Counter
import json
from pathlib import Path
from statistics import median

from .play_review import mining_evidence, review


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def events(trace):
    with trace.open(encoding='utf8') as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def condition(manifest):
    settings = {key: manifest[key] for key in (
        'git_commit', 'git_dirty', 'source_sha256', 'suite_sha256', 'backend',
        'model_id', 'inference_server', 'minecraft_version', 'actions', 'body_blocked_actions')}
    settings['wall_log_probe'] = manifest.get('wall_log_probe', False)
    return settings


def counts(trace):
    if not trace.is_file() or not trace.stat().st_size:
        raise ValueError(f'Missing trace: {trace}')
    decisions = actions = skills = 0
    output = []
    for row in events(trace):
        if row.get('phase') != 'execution':
            continue
        if row['kind'] == 'decision':
            decisions += 1
            skills += row['do']['kind'] == 'skill'
        if row['kind'] == 'world_event' and row['event']['kind'] == 'action_done':
            actions += 1
            output.append(row['event'].get('output') or '')
    return dict(decisions=decisions, actions=actions, skills=skills,
                underground=any('crafting_table at (5, 59, 7)' in s for s in output),
                obtain_hint=any('!obtainItem' in s for s in output))


def wall_method(rounds, wall):
    """Link placements to skill invocations, independently of the final wall score."""
    events = [e for row in rounds for e in row['events']]
    goal = next((e['line'] for e in events if e['kind'] == 'goal_condition_verified'), None)
    runs = {}
    places = []
    for e in events:
        if e['kind'] == 'skill' and type(e.get('run_id')) is int:
            runs[e['run_id']] = e
        if (e['kind'] != 'placement' or e.get('status') != 'placed'
                or e.get('item') != 'stone_bricks' or e.get('target') not in wall['holes']):
            continue
        run_id = e.get('in_skill')
        run = runs.get(run_id) if type(run_id) is int else None
        entry = dict(line=e['line'], hole=wall['holes'].index(e['target']),
                     method='direct' if run_id is None else 'skill')
        if run:
            entry['call_line'] = run['line']
            # The review links only a matching skill name and version.
            if run.get('source_event') in ('skill_written', 'skill_restored'):
                entry.update(source=run['source_event'], source_line=run['source_line'],
                             version=run['version'])
        places.append(entry)
    return dict(placements=places, verified_line=goal,
                decisions_before_verification=None if goal is None else sum(
                    e['kind'] == 'decision' and e['line'] < goal for e in events))


def arm(roots, expected, workspace, *, scope='game', wall_control=None, include_trace=False):
    trials = {}
    hashes = set()
    for root in roots:
        report = read(root / 'report.json')
        m = report['manifest']
        if (m.get('wall_control') != wall_control or m.get('support_recall')
                or condition(m) != expected or m['mode'] != 'loop' or m['policy'] != 'practical-v1'
                or m['completion'] != 'complete' or m['workspace'] !=
                {'name': workspace, 'scope': scope, 'learn': False}):
            raise ValueError(f'Incompatible or incomplete run: {root}')
        if len(report['trials']) != m['planned_trials']:
            raise ValueError(f'Missing trials: {root}')
        for t in report['trials']:
            key = (t['task'], t['seed'], t['repeat'])
            if key in trials or t['status'] not in ('passed', 'failed'):
                raise ValueError(f'Duplicate or unmeasured trial: {key}')
            if t['workspace']['name'] != workspace or t['workspace']['scope'] != scope:
                raise ValueError(f'Unexpected workspace: {key}')
            hashes.add(t['workspace']['sha256'])
            trace = root / f'{key[0]}-s{key[1]}-r{key[2]}' / 'trace.jsonl'
            stats = counts(trace)
            if include_trace:
                stats['trace'] = trace
            if t['task'].startswith('lab_') and 'removed_items' in t['fixture']:
                # clear_loose_items verifies zero remaining drops before building the fixture.
                fixture = t['fixture'].copy()
                removed = fixture.pop('removed_items')
                if type(removed) is not int or removed < 0:
                    raise ValueError(f'Invalid cleanup count: {key}')
                stats['removed_items'] = removed
                t = dict(t, fixture=fixture)
            if t['task'].startswith('lab_transfer_'):
                stats['completion_observed'] = t.get('completion_observed')
                rounds = review(trace)
                stats.update(mining_evidence(rounds, t))
                if t['task'].startswith('lab_transfer_wall_') and t['fixture'].get('wall'):
                    stats['wall_method'] = wall_method(rounds, t['fixture']['wall'])
            trials[key] = (t, stats)
    if len(hashes) != 1 or not trials:
        raise ValueError('Expected a single fixed workspace across trials')
    return trials, hashes.pop()


def matched_trials(left, right):
    if left.keys() != right.keys():
        raise ValueError('Unpaired tasks, seeds or repeats')
    for key, (before, lc) in left.items():
        after, rc = right[key]
        if ('removed_items' in lc) != ('removed_items' in rc):
            raise ValueError(f'Mismatched fixture cleanup metadata: {key}')
        for field in ('fixture_sha256', 'fixture', 'initial', 'budget'):
            if before[field] != after[field]:
                raise ValueError(f'Mismatched {field}: {key}')
        yield key, before, lc, after, rc


def compare(empty, restored, play, *, frozen_snapshot=None):
    m = read(play / 'report.json')['manifest']
    if m['mode'] != 'play' or m['completion'] != 'complete' or m['workspace']['name'] != 'empty':
        raise ValueError('Expected independent play from an empty workspace')
    saved = m['workspace']['saved']
    expected = condition(m)
    if frozen_snapshot is not None:
        # Only the producer version may differ. Both evaluation arms must still match.
        from .play import digest
        if not frozen_snapshot.is_dir() or digest(frozen_snapshot) != saved['sha256']:
            raise ValueError('Frozen snapshot does not match the play report')
        if not empty:
            raise ValueError('Missing empty baseline')
        evaluation = condition(read(empty[0] / 'report.json')['manifest'])
        for key in ('git_commit', 'source_sha256'):
            expected[key] = evaluation[key]
    b, empty_hash = arm(empty, expected, 'empty')
    c, game_hash = arm(restored, expected, saved['name'])
    expected_game = saved.get('game_sha256')
    if frozen_snapshot is not None:
        frozen_game = digest(frozen_snapshot, game_only=True)
        if expected_game is not None and expected_game != frozen_game:
            raise ValueError('Frozen snapshot game hash disagrees with the play report')
        expected_game = frozen_game
    if empty_hash != hashlib.sha256(b'').hexdigest() or (expected_game is not None and game_hash != expected_game):
        raise ValueError('Evaluation workspaces do not match the saved game or empty baseline')
    pairs = []
    for key, left, lc, right, rc in matched_trials(b, c):
        outcome = ''.join(label for label, trial in [('B', left), ('C', right)]
                          if trial['status'] == 'passed') or 'neither'
        row = dict(task=key[0], seed=key[1], repeat=key[2], outcome=outcome)
        for label, trial, stats in [('B', left, lc), ('C', right, rc)]:
            row[label] = dict(**stats, seconds=trial['time_to_goal_seconds'],
                              progress=trial['progress'], reason=trial['reason'])
        if outcome == 'BC':
            row['seconds_change'] = round(row['C']['seconds'] - row['B']['seconds'], 3)
            row['actions_change'] = rc['actions'] - lc['actions']
        pairs.append(row)
    play_counts = counts(play / 'trace.jsonl')
    warnings = [flag for flag in ('underground', 'obtain_hint')
                if play_counts[flag] or any(p[k][flag] for p in pairs for k in ('B', 'C'))]
    if game_hash == empty_hash:
        warnings.append('identical_game_workspaces')
    if expected_game is None:
        warnings.append('unverified_game_hash')
    return dict(condition=expected, play_condition=condition(m), snapshot=saved, game_hash=game_hash, empty_hash=empty_hash,
                play_counts=play_counts, warnings=warnings,
                pairs=pairs, summary=summarize(pairs))


def summarize(pairs):
    both = [p for p in pairs if p['outcome'] == 'BC']
    return dict(outcomes=dict(Counter(p['outcome'] for p in pairs)),
                median_seconds_change=median(p['seconds_change'] for p in both) if both else None,
                median_actions_change=median(p['actions_change'] for p in both) if both else None)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--empty', type=Path, nargs='+', required=True)
    parser.add_argument('--restored', type=Path, nargs='+', required=True)
    parser.add_argument('--play', type=Path, required=True)
    parser.add_argument('--frozen-snapshot', type=Path, help='Verify a fixed workspace produced by an earlier source version')
    print(json.dumps(compare(**vars(parser.parse_args())), indent=2, ensure_ascii=False))
