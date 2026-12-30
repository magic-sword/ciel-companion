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
    return call['name'], json.dumps(call['args'], sort_keys=True), version


def compare_replays(baseline, candidate):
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
        skill, args, old = execution(baseline / trace)
        other, inputs, new = execution(candidate / trace)
        if (skill, args) != (other, inputs):
            raise ValueError(f'Different invocation: {key}')
        pairs.append(dict(task=task, seed=seed, repeat=repeat, skill=skill,
                          before=dict(version=old, status=before['status'], reason=before['reason']),
                          after=dict(version=new, status=after['status'], reason=after['reason'])))
    return dict(baseline_workspace=old_hash, candidate_workspace=new_hash, pairs=pairs,
                regressions=sum(p['before']['status'] == 'passed' and p['after']['status'] == 'failed' for p in pairs),
                improvements=sum(p['before']['status'] == 'failed' and p['after']['status'] == 'passed' for p in pairs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    print(json.dumps(compare_replays(**vars(parser.parse_args())), indent=2))
