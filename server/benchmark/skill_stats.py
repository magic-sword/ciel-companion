"""How the loop wrote, ran and fixed its own skills, counted from the traces of a result directory.

    python -m benchmark.skill_stats <results/smoke-...>

- written / rewritten / refused: write_skill and edit_skill decisions (refused: the world found the code wrong, or the name was bad).
- runs: skill runs and how they ended (ok, failed, cancelled).
- fixes: a failed run of a skill, then a rewrite of the same skill, then a run of it. fixed: that next run ended ok.
"""
import json
import argparse
from pathlib import Path


def item_delta(run, item):
    """Only complete action trails can establish the recorded net inventory change."""
    trail = run.get('trail')
    if not isinstance(trail, list) or len(trail) != run.get('acts') or run.get('cancelled'):
        return None
    if any(not isinstance(step.get('changed'), dict) for step in trail):
        return None
    return sum(step['changed'].get(item, 0) for step in trail)


def trace_stats(lines, *, skill=None, item=None) -> dict:
    out = {'written': 0, 'rewritten': 0, 'refused': 0, 'read': 0, 'repeated': 0,
           'runs': 0, 'ok': 0, 'failed': 0, 'cancelled': 0, 'fix_attempts': 0, 'fixed': 0, 'skills': []}
    if bool(skill) != bool(item):
        raise ValueError('Specify both skill and item')
    if item:
        out.update(item_gain=0, no_item_gain=0, unknown_delta=0, gain_after_rewrite=0)
    prior_miss = rewritten = False
    failed_last = set()        # skills whose last run failed
    rewritten_after = set()    # failed skills rewritten since, waiting for their next run
    for e in lines:
        kind = e.get('kind')
        if kind == 'play':
            prior_miss = rewritten = False
        if kind == 'skill_written':
            if not e.get('ok'):
                out['refused'] += 1
                continue
            out['rewritten' if e.get('rewrite') else 'written'] += 1
            if e['name'] not in out['skills']:
                out['skills'].append(e['name'])
            if item and e['name'] == skill and e.get('rewrite') and prior_miss:
                rewritten = True
            if e['name'] in failed_last:
                rewritten_after.add(e['name'])
        elif kind == 'skill_read':
            out['read'] += 1
        elif kind == 'skill_repeated':
            out['repeated'] += 1
        elif kind == 'world_event' and e.get('event', {}).get('kind') == 'skill_done':
            d = e['event']
            out['runs'] += 1
            ended = 'ok' if d.get('ok') else 'cancelled' if d.get('cancelled') else 'failed'
            out[ended] += 1
            name = d.get('skill')
            if item and name == skill:
                delta = item_delta(d, item)
                if delta is None:
                    out['unknown_delta'] += 1
                elif delta > 0:
                    out['item_gain'] += 1
                    out['gain_after_rewrite'] += int(rewritten)
                else:
                    out['no_item_gain'] += 1
                prior_miss = delta is not None and delta <= 0
                rewritten = False
            if name in rewritten_after:
                rewritten_after.discard(name)
                out['fix_attempts'] += 1
                out['fixed'] += ended == 'ok'
            if ended == 'failed':
                failed_last.add(name)
            elif ended == 'ok':
                failed_last.discard(name)
    return out


def directory_stats(root: Path, *, skill=None, item=None) -> dict:
    trials = {}
    for trace in sorted(root.glob('*/trace.jsonl')) + list(root.glob('trace.jsonl')):
        with trace.open(encoding='utf-8') as f:
            trials[trace.parent.name] = trace_stats((json.loads(line) for line in f if line.strip()), skill=skill, item=item)
    keys = [k for k in next(iter(trials.values()), {}) if k != 'skills']
    total = {k: sum(t[k] for t in trials.values()) for k in keys}
    return {'trials': trials, 'total': total}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--gain', nargs=2, metavar=('SKILL', 'ITEM'))
    args = parser.parse_args()
    skill, item = args.gain or (None, None)
    print(json.dumps(directory_stats(args.root, skill=skill, item=item), ensure_ascii=False, indent=1))
