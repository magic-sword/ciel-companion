"""Audit paired shown/withheld support trials without exporting prompts or generated code."""
import argparse
import json
import re
from pathlib import Path

from .play_pairs import condition, events, read
from .support_recall import VIEW_FIELDS


def digest(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def view_comparison(arms, stage):
    views = []
    for mode in ('shown', 'withheld'):
        matches = [r for r in arms[mode]['views'] if r.get('stage') == stage] if mode in arms else []
        if len(matches) != 1 or not digest(matches[0].get('rendered')):
            return None
        views.append(matches[0])
    left, right = views
    same = left['rendered'] == right['rendered']
    replies = [v.get('reply') for v in views]
    omissions = [v.get('without') for v in views]
    matches = None
    if not same and all(isinstance(d, dict) for d in omissions):
        a, b = omissions
        matches = [k for k in VIEW_FIELDS
                   if digest(a.get(k)) and a[k] == b.get(k)]
    return dict(same=same, omission_matches=matches,
                reply_equal=replies[0] == replies[1] if all(map(digest, replies)) else None)


def evidence(rows, shown):
    """Keep incomplete trials in the comparison, but never match two absent fingerprints."""
    first = [(i, e) for i, e in enumerate(rows) if e['kind'] == 'first_decision_input']
    requests = [(i, e) for i, e in enumerate(rows) if e['kind'] == 'recall_input']
    probes = [(i, r['event']) for i, r in enumerate(rows) if 'vertical_neighbors' in r.get('event', {})]
    if len(first) != 1 or len(requests) != 1 or len(probes) != 1:
        return None, {}
    start, initial = first[0]
    miss, event = probes[0]
    pos, request = requests[0]
    hashes = request['sha256']
    before = [r['do'] for r in rows[start+1:miss] if r['kind'] == 'decision']
    after = [r for r in rows[pos+1:] if r['kind'] == 'decision']
    placement = event.get('placement', {})
    if not (start < miss < pos and before and after and placement.get('reason') == 'no_support'
            and event.get('kind') == 'action_done' and event.get('in_skill') is None
            and len(event['vertical_neighbors']) == 4 and event.get('neighbors_shown') is True
            and request['matches'] == 1 and request['shown'] is shown
            and bool(event.get('play_recovery_shown')) == shown
            and request['action_id'] == event['action_id'] in (after[0].get('action_summaries') or [])
            and digest(initial['sha256'].get('request'))
            and all(digest(hashes.get(k)) for k in ('request', 'history', 'without_recall', 'observation_without_recall'))
            and (hashes['request'] != hashes['without_recall']) == shown):
        return None, {}
    comparable = dict(first=initial['sha256']['request'], actions=before, placement=placement,
                      cells=event['vertical_neighbors'], history=hashes['history'],
                      observation=hashes['observation_without_recall'], normalized=hashes['without_recall'])
    choice = after[0]['do']
    next_block = next((e['event']['placement'] for e in rows[pos+1:]
                       if e.get('event', {}).get('kind') == 'action_done' and e['event'].get('placement')), {})
    return comparable, dict(request_line=pos+1, next_choice=choice.get('action', choice['kind']),
                            next_item=next_block.get('item'), next_target=next_block.get('target'),
                            next_status=next_block.get('status'))


def compare(roots):
    groups = {}
    for root in roots:
        report = read(root / 'report.json')
        m = report['manifest']
        mode = m.get('support_recall')
        if (mode not in ('shown', 'withheld') or m['mode'] != 'loop' or m['policy'] != 'practical-v1'
                or m['completion'] != 'complete' or len(report['trials']) != m['planned_trials']):
            raise ValueError(f'Unexpected or incomplete support run: {root}')
        for trial in report['trials']:
            key = (trial['task'], trial['seed'], trial['repeat'])
            arms = groups.setdefault(key, {})
            if mode in arms:
                raise ValueError(f'Duplicate {mode} trial: {key}')
            path = root / f'{key[0]}-s{key[1]}-r{key[2]}' / 'trace.jsonl'
            rows = list(events(path)) if path.is_file() else []
            data, result = evidence(rows, mode == 'shown')
            views = [r for r in rows if r['kind'] == 'support_view']
            source = dict(trial.get('recovery_source') or {})
            lookup = source.pop('reason', None)
            if (lookup != mode or not digest(source.get('candidate_sha256'))
                    or trial.get('status') not in ('passed', 'failed')):
                data = None
            if data is not None:
                data.update(condition=condition(m), source=source,
                            **{k: trial[k] for k in ('workspace', 'fixture_sha256', 'fixture', 'initial', 'budget')})
            # A trial can finish without a support failure. Preserve the actual selection
            # outcome and compare initial requests independently of any later lookup.
            first = [r['sha256'].get('request') for r in rows if r['kind'] == 'first_decision_input']
            result.update(lookup=lookup, reason=trial['reason'], seconds=trial.get('time_to_goal_seconds'))
            arms[mode] = dict(data=data, result=result, views=views, first=first[0] if len(first) == 1 else None)
    pairs = []
    for (task, seed, repeat), arms in sorted(groups.items()):
        left, right = (arms.get(k, {}).get('data') for k in ('shown', 'withheld'))
        first = [arms.get(k, {}).get('first') for k in ('shown', 'withheld')]
        differences = (['missing_evidence'] if left is None or right is None else
                       [k for k in left if left[k] != right[k]])
        pairs.append(dict(task=task, seed=seed, repeat=repeat, differences=differences,
                          observations={s: view_comparison(arms, s) for s in ('first', 'recall')},
                          first_request_equal=first[0] == first[1] if all(map(digest, first)) else None,
                          **{k: v['result'] for k, v in arms.items()}))
    return pairs


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roots', type=Path, nargs='+')
    print(json.dumps(compare(parser.parse_args().roots), ensure_ascii=False, indent=2))
