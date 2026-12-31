"""Render observations and events without coupling the decision loop to game rules."""
import json


def observation_summary(seen):
    if isinstance(seen, dict) and seen.get('connected') is not False:
        summary = seen.get('summary')
        if isinstance(summary, str) and summary.strip():
            return summary


def visible_block_names(seen):
    return list(seen.get('blocks') or ())[:20]


def decision_evidence(seen, *, diagnostics=False):
    """Record visible inventory counts and, in diagnostic runs, the surroundings shown."""
    if not isinstance(seen, dict) or not seen.get('connected') or observation_summary(seen):
        return {}
    inventory = seen.get('inventory')
    evidence = {'inventory_before': dict(inventory)} if isinstance(inventory, dict) else {}
    pos = seen.get('pos')
    if isinstance(pos, dict) and all(type(pos.get(k)) in (int, float) for k in 'xyz'):
        evidence['position_before'] = [pos[k] for k in 'xyz']
    if isinstance(seen.get('blocks'), dict):
        evidence['block_names_before'] = visible_block_names(seen)
    owner = seen.get('owner_seen') or {}
    if owner.get('name') and isinstance(owner.get('visible'), bool):
        evidence['owner_visible_before'] = owner['visible']
        if owner['visible'] and 'distance' in owner:
            evidence['owner_distance_before'] = owner['distance']
    surroundings = seen.get('surroundings')
    if diagnostics and isinstance(surroundings, str) and surroundings.strip():
        evidence['surroundings_before'] = surroundings
    return evidence


def describe(seen):
    """観測を短い事実の文にする（JSONの記録のまま渡さない）。"""
    return observation_summary(seen) or describe_spatial_observation(seen)


def describe_spatial_observation(seen):
    if not isinstance(seen, dict) or not seen.get('connected'):
        return '体はまだゲームに入っていない。'
    p = seen.get('pos') or {}
    lines = [f"体は x={p.get('x')} y={p.get('y')} z={p.get('z')} にいる。体力 {seen.get('health')}/20、満腹 {seen.get('food')}/20。"]
    inv = seen.get('inventory') or {}
    lines.append('持ち物：' + ('、'.join(f'{k} {v}' for k, v in inv.items()) if inv else 'なし') + '。')
    if seen.get('held'):
        lines.append(f"手に {seen['held']} を持っている。")
    owner = seen.get('owner_seen') or {}
    if owner.get('visible'):
        q = owner['pos']
        lines.append(f"博士（{owner['name']}）は x={q['x']} y={q['y']} z={q['z']}、ここから {owner['distance']} ブロック。")
    elif owner.get('name'):
        lines.append(f"博士（{owner['name']}）は見える所にいない。")
    players = seen.get('players') or []
    if players:
        lines.append('近くのプレイヤー：' + '、'.join(f"{x['name']}（{x['distance']}ブロック）" for x in players) + '。')
    hostiles = seen.get('hostiles') or []
    if hostiles:
        lines.append('近くの敵：' + '、'.join(f"{x['name']}（{x['distance']}ブロック）" for x in hostiles) + '。')
    names = visible_block_names(seen)
    if names:
        lines.append('近くのブロック：' + '、'.join(map(str, names)) + '。')
    surroundings = seen.get('surroundings')
    if isinstance(surroundings, str) and surroundings.strip():
        lines.append(surroundings)
    if seen.get('night'):
        lines.append('今は夜。')
    return '\n'.join(lines)


def event_fact(e, owner):
    summary = e.get('summary')
    if isinstance(summary, str) and summary.strip():
        return summary
    kind = e.get('kind')
    if kind == 'action_done':
        out = e.get('output') or ''
        state = '終わった' if e.get('ok') else f"止まった（{e.get('reason') or '失敗'}）"
        return f"操作 #{e['action_id']} が{state}。結果：{out}".strip()
    if kind == 'skill_done':
        return skill_fact(e)
    if kind == 'chat':
        who = '博士' if e.get('owner') else e.get('who')
        return f"ゲームのチャットで {who} が言った：{e.get('text')}"
    if kind == 'hurt':
        return f"ダメージを受けた（{e.get('amount')}、残り {e.get('health')}）。"
    if kind == 'died':
        return '体が倒れた。'
    if kind == 'owner_died':
        return '博士が倒れた。'
    if kind == 'body_message':
        return f"体の自動の動きが操作を中断した：{e.get('text')}"
    if kind in ('night', 'day'):
        return '夜になった。' if kind == 'night' else '朝になった。'
    if kind in ('player_joined', 'player_left'):
        return f"{e.get('name')} が{'来た' if kind == 'player_joined' else '去った'}。"
    return battle_fact(e)


def battle_fact(e):
    kind = e.get('kind')
    if kind == 'turn_started':
        return f"戦いの {e.get('turn')} ターン目が始まった。"
    if kind == 'log' and isinstance(e.get('lines'), list):
        return '\n'.join(line for line in e['lines'] if isinstance(line, str))
    if kind == 'battle_ended':
        return {'Won': '戦いに勝った。', 'Lost': '戦いに負けた。'}.get(e.get('outcome'))
    if kind == 'signal':
        return f"{e.get('name')} の合図：{e.get('target')}を{e.get('signal')}。"
    return None


def _observation_note(event):
    note = event.get('observation_note')
    return note[:800] if isinstance(note, str) else ''


def skill_example(event):
    """Compact, session-only observations. A returned string is not a verified outcome."""
    if event.get('kind') != 'skill_done' or not event.get('version') or event.get('cancelled'):
        return None
    before, after = event.get('inventory_before'), event.get('inventory_after')
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    sample = {'acts': event.get('acts'), 'actions': [str(t.get('action', ''))[:64] for t in (event.get('trail') or [])[-6:]]}
    if note := _observation_note(event):
        sample['observation_note'] = note
    for label, counts in [('before', before), ('after', after)]:
        sample[label] = {key: value for key, value in list(counts.items())[:16] if type(value) is int}
        if len(counts) > 16:
            sample[label + '_omitted'] = len(counts) - 16
    result = event.get('result') if event.get('ok') else event.get('error')
    if isinstance(result, str):
        sample['reported' if event.get('ok') else 'error'] = result[:240] + ('…' if len(result) > 240 else '')
    return sample


def describe_example(sample):
    def items(label):
        counts = '、'.join(f'{k} {v}' for k, v in sample[label].items()) or 'なし'
        omitted = sample.get(label + '_omitted')
        return counts + (f'（ほか{omitted}件）' if omitted else '')

    text = f"開始時の持ち物は{items('before')}。終了時は{items('after')}。操作は{sample['acts']}回。"
    if sample['actions']:
        text += '末尾の操作は' + '、'.join(sample['actions']) + '。'
    text += _observation_note(sample)
    if 'reported' in sample:
        text += '技の戻り値は' + json.dumps(sample['reported'], ensure_ascii=False) + '。'
    if 'error' in sample:
        text += '実行エラーは' + json.dumps(sample['error'], ensure_ascii=False) + '。'
    return text


def skill_fact(e):
    """技の終わりを、次の決定へ渡す文にする（結果・誤りの行・ログ）"""
    name = e.get('skill')
    if e.get('ok'):
        head = f"技「{name}」が終わった（操作{e.get('acts', 0)}回、{e.get('seconds')}秒）。戻り値：{json.dumps(e.get('result'), ensure_ascii=False)}"
    elif e.get('cancelled'):
        head = f"技「{name}」を途中で止めた（{e.get('error')}）。"
    else:
        at = f"{e['line']}行目、" if e.get('line') else ''
        head = f"技「{name}」が失敗した（{at}{e.get('error')}。操作{e.get('acts', 0)}回）。"
    digest = e.get('operation_digest')
    if e.get('ok') and isinstance(digest, str) and digest.strip():
        return digest + '\n' + head
    if note := _observation_note(e):
        head = note + '\n' + head
    logs = e.get('logs') or []
    view = e.get('log_view')
    if e.get('ok') and isinstance(view, list) and all(isinstance(line, str) for line in view):
        logs = view
    trail = e.get('trail') or []
    steps = [f"- {t.get('action')}({', '.join(json.dumps(a, ensure_ascii=False) for a in t.get('args') or [])})："
             f"{t.get('output') or t.get('error') or ''}{'' if t.get('ok', True) else '（失敗）'}"
             f"{'（持ち物 ' + json.dumps(t['changed'], ensure_ascii=False) + '）' if t.get('changed') else '（持ち物の増減なし）' if 'changed' in t else ''}"
             for t in trail]
    return (head + ('\n技の中の操作と結果：\n' + '\n'.join(steps) if steps else '')
            + ('\nログ：\n' + '\n'.join(logs[-10:]) if logs else ''))
