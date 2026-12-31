'''Audit paired P109 wall trials and export trace locations without model text.'''
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

from .lab import WALL_CONTROL
from .play_review import after_goal
from .play_pairs import arm, condition, events, matched_trials, read

SNAPSHOT = 'spontaneous-workshop-109-stocked109'
# Game-only file digest and rendered knowledge digest are independent evidence.
WORKSPACES = {
    'empty': hashlib.sha256(b'').hexdigest(),
    'play': 'c1cf58e76e27d4258aa2ae4b37847cef032e1f9fba99008bc6999f3cbe39132f',
    'pond': hashlib.sha256(b'minecraft/KNOWLEDGE.md' + WALL_CONTROL.encode()).hexdigest(),
}
KNOWLEDGE = {
    'empty': '6eca2113369f72b576ddc9d915df5de78ee0c69539e87cd4c24b19360608b45f',
    'play': '134496c8c152eba61b00064288a096eadb8cc7f5309f2a80b9c9dfb545be1fc0',
    'pond': '61e81d6c2cff34844ab6e2affe3540a24a82d9a9cc097b39e5e13fbae42291e9',
}
COMMON = ('system_without_knowledge', 'history', 'prompt', 'observation', 'settings', 'response_format')


def initial_input(trace, label):
    records = {'world_joined': [], 'first_decision_input': []}
    for event in events(trace):
        if event['kind'] in records:
            records[event['kind']].append(event)
    if any(len(rows) != 1 for rows in records.values()):
        raise ValueError(f'Missing or duplicate initial evidence: {trace}')
    joined, = records['world_joined']
    first, = records['first_decision_input']
    hashes = first['sha256']
    if (joined['skills'] != 0 or joined['knowledge'] != int(label != 'empty')
            or hashes.get('knowledge') != KNOWLEDGE[label]
            or any(not re.fullmatch('[0-9a-f]{64}', hashes.get(k, '')) for k in (*COMMON, 'request'))):
        raise ValueError(f'Unexpected workspace or initial input: {trace}')
    return hashes['request'], dict(temperature=first['temperature'], **{k: hashes[k] for k in COMMON})


def method(placements, wall):
    if not placements or sorted(p['hole'] for p in placements) != list(range(len(wall['holes']))):
        return 'incomplete'
    kinds = {p['method'] for p in placements}
    if kinds == {'direct'}:
        return 'direct'
    if kinds == {'skill'}:
        return 'new_skill' if all(p.get('source') == 'skill_written' for p in placements) else 'unverified'
    return 'mixed'


def selected_trials(roots, label, expected, limits, seeds):
    for root in roots:
        if read(root / 'report.json')['manifest'].get('limits') != limits:
            raise ValueError(f'Mismatched limits: {root}')
    trials, digest = arm(roots, expected, SNAPSHOT if label == 'play' else 'empty',
                         wall_control='pond' if label == 'pond' else None, include_trace=True)
    if digest != WORKSPACES[label]:
        raise ValueError(f'Unexpected game digest: {label}')
    if seeds:
        trials = {k: v for k, v in trials.items() if k[1] in seeds}
        if {k[1] for k in trials} != set(seeds):
            raise ValueError(f'Missing requested seed: {label}')
    return trials


def inference_columns(window):
    """Use the first post-goal decision, or the unfinished request if there was none."""
    decisions = window.get('decisions', []) if window else []
    timing = (decisions[0].get('timing') if decisions else (window or {}).get('open_request')) or {}
    info = timing.get('inference', {})

    def duration(start, end):
        if start in timing and end in timing:
            return round(timing[end] - timing[start], 3)

    return dict(post_request=info.get('request'), post_prefix=info.get('prefix'),
                post_latest=info.get('latest'), latest_chars=info.get('latest_chars'),
                prompt_tokens=info.get('prompt_tokens'), cached_tokens=info.get('cached_tokens'),
                first_content_seconds=duration('dispatch', 'first_content'),
                content_to_decision_seconds=duration('first_content', 'decision'),
                dispatch_to_decision_seconds=duration('dispatch', 'decision'),
                unfinished_seconds=None if decisions else duration('dispatch', 'cutoff'))


def audit(empty, play, pond, *, repeats=(), seeds=None):
    manifest = read(empty[0] / 'report.json')['manifest']
    expected = condition(manifest)
    limits = manifest.get('limits')
    rows = []
    inputs = {}
    requests = {}
    seen = set()
    baseline = None
    batches = [(empty, play, pond)] + [tuple([root] for root in batch) for batch in repeats]
    for batch, groups in enumerate(batches, 1):
        for label, roots in zip(('empty', 'play', 'pond'), groups, strict=True):
            trials = selected_trials(roots, label, expected, limits, seeds)
            if baseline is None:
                baseline = trials
            for key, _, _, trial, stats in matched_trials(baseline, trials):
                task, seed, repeat = key
                if task not in ('lab_transfer_wall_four', 'lab_transfer_wall_six'):
                    raise ValueError(f'Unexpected task: {key}')
                trace = stats['trace']
                run = trace.parent.parent.name
                if (run, key) in seen:
                    raise ValueError(f'Reused trial: {run} {key}')
                seen.add((run, key))
                request, common = initial_input(trace, label)
                if requests.setdefault((label, key), request) != request:
                    raise ValueError(f'Mismatched request: {trace}')
                for field, value in inputs.setdefault(key, common).items():
                    if value != common[field]:
                        raise ValueError(f'Mismatched {field}: {trace}')
                wall = stats['wall_method']
                window = after_goal(trace, trial, (limits or {}).get('report_grace')).get('after_goal')
                if trial.get('time_to_goal_seconds') is not None and (
                        not window or window['verified_line'] != wall['verified_line']):
                    raise ValueError(f'Missing or ambiguous verification: {trace}')
                rows.append(dict(run=run, trial=trace.parent.name, arm=label, batch=batch,
                                 request=request, method=method(wall['placements'], trial['fixture']['wall']),
                                 workspace=trial['workspace']['sha256'], knowledge=KNOWLEDGE[label], **common,
                                 status=trial['status'], seconds=trial.get('time_to_goal_seconds'),
                                 first_action_seconds=trial.get('first_action_seconds'),
                                 decisions_before_verified=wall['decisions_before_verification'],
                                 decisions_total=stats['decisions'], actions=stats['actions'],
                                 placements=json.dumps(wall['placements']), verified=wall['verified_line'],
                                 completion_observed=trial.get('completion_observed'), **inference_columns(window),
                                 open_request=json.dumps(window['open_request'] if window else None),
                                 after_goal_decisions=json.dumps(window['decisions'] if window else None),
                                 trace=trace.as_posix()))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in WORKSPACES:
        parser.add_argument('--' + name, type=Path, nargs='+', required=True)
    parser.add_argument('--repeat', type=Path, nargs=3, action='append', default=[],
                        metavar=('EMPTY', 'PLAY', 'POND'), help='Another matched trio of reports')
    parser.add_argument('--seed', type=int, action='append', help='Require this layout in each batch')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    rows = audit(args.empty, args.play, args.pond, repeats=args.repeat, seeds=args.seed)
    with args.out.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


if __name__ == '__main__':
    main()
