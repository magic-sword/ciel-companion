"""How the loop wrote, ran and fixed its own skills, counted from the traces of a result directory.

    python -m benchmark.skill_stats <results/smoke-...>

- written / rewritten / refused: write_skill decisions (refused: the world found the code wrong, or the name was bad).
- runs: skill runs and how they ended (ok, failed, cancelled).
- fixes: a failed run of a skill, then a rewrite of the same skill, then a run of it. fixed: that next run ended ok.
"""
import json
import sys
from pathlib import Path


def trace_stats(lines) -> dict:
    out = {'written': 0, 'rewritten': 0, 'refused': 0, 'read': 0, 'repeated': 0,
           'runs': 0, 'ok': 0, 'failed': 0, 'cancelled': 0, 'fix_attempts': 0, 'fixed': 0, 'skills': []}
    failed_last = set()        # skills whose last run failed
    rewritten_after = set()    # failed skills rewritten since, waiting for their next run
    for e in lines:
        kind = e.get('kind')
        if kind == 'skill_written':
            if not e.get('ok'):
                out['refused'] += 1
                continue
            out['rewritten' if e.get('rewrite') else 'written'] += 1
            if e['name'] not in out['skills']:
                out['skills'].append(e['name'])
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
            if name in rewritten_after:
                rewritten_after.discard(name)
                out['fix_attempts'] += 1
                out['fixed'] += ended == 'ok'
            if ended == 'failed':
                failed_last.add(name)
            elif ended == 'ok':
                failed_last.discard(name)
    return out


def directory_stats(root: Path) -> dict:
    trials = {}
    for trace in sorted(root.glob('*/trace.jsonl')):
        with trace.open(encoding='utf-8') as f:
            trials[trace.parent.name] = trace_stats(json.loads(line) for line in f if line.strip())
    keys = [k for k in next(iter(trials.values()), {}) if k != 'skills']
    total = {k: sum(t[k] for t in trials.values()) for k in keys}
    return {'trials': trials, 'total': total}


if __name__ == '__main__':
    print(json.dumps(directory_stats(Path(sys.argv[1])), ensure_ascii=False, indent=1))
