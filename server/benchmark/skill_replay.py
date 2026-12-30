"""Compare matched, single-skill replays without interpreting script return values."""
import argparse
import json
from pathlib import Path
import re

from .play_pairs import arm, condition, events, matched_trials, read


def execution(path):
    replay = []
    for row in events(path):
        if row.get('phase') != 'execution':
            continue
        if row['kind'] in ('decision', 'skill_written', 'world_act'):
            raise ValueError(f'Unexpected decision or operation during replay: {path}')
        if row['kind'] == 'skill':
            replay.append(row)
        if row['kind'] == 'world_event' and row['event']['kind'] in ('skill_started', 'skill_done'):
            replay.append(row['event'])
    if [r['kind'] for r in replay] != ['skill', 'skill_started', 'skill_done']:
        raise ValueError(f'Expected one fixed replay: {path}')
    call, *lifecycle = replay
    version = call.get('version')
    if (not re.fullmatch('[0-9a-f]{64}', version or '') or call.get('run_id') is None
            or any((e.get('version'), e.get('run_id'), e.get('skill')) !=
                   (version, call['run_id'], call['name']) for e in lifecycle)):
        raise ValueError(f'Missing or inconsistent skill version: {path}')
    return call, lifecycle[-1]


def observations(trial, done):
    """Keep measured counts separate from the skill's own untrusted report."""
    data = dict(final_inventory=trial['final']['inventory'], script_ok=done.get('ok'))
    result = done.get('result')
    if isinstance(result, str):
        data['reported'] = result[:240]
        data['truncated'] = len(result) > 240
    return data


def compare_replays(baseline, candidate, *, include_observations=False):
    expected = condition(read(baseline / 'report.json')['manifest'])

    def load(root):
        name = read(root / 'report.json')['manifest']['workspace']['name']
        return arm([root], expected, name)

    left, old_hash = load(baseline)
    right, new_hash = load(candidate)
    pairs = []
    for key, before, _, after, _ in matched_trials(left, right):
        task, seed, repeat = key
        trace = Path(f'{task}-s{seed}-r{repeat}') / 'trace.jsonl'
        old, old_done = execution(baseline / trace)
        new, new_done = execution(candidate / trace)
        if old['name'] != new['name'] or json.dumps(old['args'], sort_keys=True) != json.dumps(new['args'], sort_keys=True):
            raise ValueError(f'Different invocation: {key}')
        pair = dict(task=task, seed=seed, repeat=repeat, skill=old['name'],
                    before=dict(version=old['version'], status=before['status'], reason=before['reason']),
                    after=dict(version=new['version'], status=after['status'], reason=after['reason']))
        if include_observations:
            pair['initial_inventory'] = before['initial']['inventory']
            pair['before'].update(observations(before, old_done))
            pair['after'].update(observations(after, new_done))
        pairs.append(pair)
    return dict(baseline_workspace=old_hash, candidate_workspace=new_hash, pairs=pairs,
                regressions=sum(p['before']['status'] == 'passed' and p['after']['status'] == 'failed' for p in pairs),
                improvements=sum(p['before']['status'] == 'failed' and p['after']['status'] == 'passed' for p in pairs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--include-observations', action='store_true',
                        help='Include measured inventories and up to 240 characters of untrusted skill output for local review')
    print(json.dumps(compare_replays(**vars(parser.parse_args())), indent=2, ensure_ascii=False))
