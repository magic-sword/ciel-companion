# -*- coding: utf-8 -*-
"""PostgreSQL の記憶から、博士の分だけを中核の記憶（テキスト、core_memory.py）へ書き出す。再設計の段3で 1 回だけ使う。

会話サーバーのコンテナの中で動かす（CIEL_DB_URL がある所）：
  python memory_export.py --out /app/data/memory            # 書き出す（既にファイルがあれば止まる）
  python memory_export.py --out /tmp/x --dry-run            # 数だけ見る

移すもの：博士のメモ（person_notes）・関係（person_relationship）・前に話した日時、シエルの育った好みと記録（ciel_likes・
ciel_like_history）、思い出（memories。シエル自身の出来事とゲームの場所）と、その鍵・埋め込み（索引へ）。
移さないもの：声の特徴、ほかの人、端末の持ち主、版番号、忘れる依頼の記録（処理中のものだけは移す）。
博士は、本番と開発で共有している人（people.shared）。無ければ --person で番号を渡す。
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import numpy as np

import core_memory
from core_memory import Relationship, TextStore, render_hakase, render_likes, render_relationship
from jst import JST


async def read(url: str, person: int | None) -> dict:
    import psycopg
    conn = await psycopg.AsyncConnection.connect(url, autocommit=True)
    try:
        async def rows(sql, *args):
            return await (await conn.execute(sql, args)).fetchall()
        if person is None:
            found = await rows("SELECT id FROM people WHERE origin = 'main' AND shared ORDER BY id")
            if len(found) != 1:
                raise SystemExit(f'博士を 1 人に決められない（共有の人 {len(found)} 人）。--person で番号を渡す')
            person = found[0][0]
        (name, last_seen), = await rows('SELECT name, last_seen_at FROM people WHERE id = %s', person)
        notes = await rows('SELECT n.id, n.text, n.updated_at, i.keys, i.keyed_text, i.embedding::text, i.embedding_model, '
                           'i.embedded_text FROM person_notes n LEFT JOIN note_index i ON i.note_id = n.id '
                           'WHERE n.person_id = %s ORDER BY n.updated_at, n.id', person)
        rel = await rows('SELECT stage, feeling, mood, sessions, stage_sessions FROM person_relationship '
                         'WHERE person_id = %s', person)
        forgets = await rows('SELECT id, request FROM memory_forgets WHERE person_id = %s AND pending ORDER BY id', person)
        likes = await rows('SELECT id, kind, text, why, evidence FROM ciel_likes ORDER BY created_at, id')
        history = await rows('SELECT at, action, like_id, kind, text, why, evidence FROM ciel_like_history ORDER BY at, id')
        memories = await rows('SELECT id, kind, tag, text, keys, importance, occurred_at, world, ref, invalidated_at, '
                              'embedding::text, embedding_model, embedded_text, last_recalled_at, recall_count '
                              'FROM memories ORDER BY id')
    finally:
        await conn.close()
    return dict(person=person, name=name, last_seen=last_seen, notes=notes, relationship=rel[0] if rel else None,
                forgets=forgets, likes=likes, history=history, memories=memories)


def vector(text: str | None):
    return None if text is None else np.asarray(json.loads(text), dtype=np.float32)


def write(data: dict, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    store = TextStore(out, owner_name=data['name'])
    store._write('hakase.md', render_hakase(
        data['name'], [(f'{at.astimezone(JST):%Y-%m-%d}', core_memory._line(t))
                       for _, t, at, *_ in data['notes']]))
    if data['relationship'] is not None:
        store._write('relationship.md', render_relationship(Relationship(*data['relationship'])))
    if data['forgets']:
        store._write('forgets.json', json.dumps([{'id': i, 'request': r, 'pending': True} for i, r in data['forgets']],
                                                ensure_ascii=False, indent=1))
    if data['last_seen'] is not None:
        store._write('seen.json', json.dumps({'last_seen': core_memory._iso(data['last_seen'])}))
    store._write('ciel.md', render_likes([{'id': i, 'kind': k, 'text': t, 'why': w or '', 'evidence': e or []}
                                          for i, k, t, w, e in data['likes']]))
    store._append('likes_history.jsonl', [
        {'at': core_memory._iso(at), 'action': a, 'like_id': i, 'kind': k, 'text': t, 'why': w, 'evidence': e}
        for at, a, i, k, t, w, e in data['history']])
    diary, gone = [], {}
    for (i, kind, tag, text, keys, imp, at, world, ref, inv, emb, model, embedded, recalled, count) in data['memories']:
        row = {'id': i, 'at': core_memory._iso(at), 'kind': kind, 'tag': tag, 'text': core_memory._line(text),
               'importance': imp}
        if world:
            row['world'] = world
        if ref:
            row['ref'] = ref
            if inv is not None:
                gone.setdefault(ref, inv)
        diary.append(row)
        if keys is not None or emb is not None:
            store.index_one(f'mem:{i}', text, keys, vector(emb), model, embedded)
        if count:
            store._db.execute('INSERT OR REPLACE INTO recalls VALUES (?, ?, ?)', (f'mem:{i}', core_memory._iso(recalled), count))
    store._append('diary.jsonl', diary + [{'invalidate_ref': r, 'at': core_memory._iso(t)} for r, t in gone.items()])
    for _, text, _, keys, keyed, emb, model, embedded in data['notes']:
        if keyed == text and (keys is not None or emb is not None):
            store.index_one('note:0', core_memory._line(text), keys, vector(emb), model, embedded)
    store._db.commit()
    store._db.close()
    return counts(data)


def counts(data: dict) -> dict:
    return {'person': data['person'], 'notes': len(data['notes']), 'relationship': data['relationship'] is not None,
            'pending_forgets': len(data['forgets']), 'likes': len(data['likes']), 'like_history': len(data['history']),
            'memories': len(data['memories'])}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', required=True)
    ap.add_argument('--person', type=int)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    url = os.environ.get('CIEL_DB_URL')
    if not url:
        raise SystemExit('CIEL_DB_URL が無い')
    out = Path(args.out)
    if not args.dry_run and out.exists() and any(p.name != 'index.sqlite' for p in out.iterdir()):
        raise SystemExit(f'{out} に既に記憶がある。上書きしない')
    data = asyncio.run(read(url, args.person))
    result = counts(data) if args.dry_run else write(data, out)
    json.dump(result, sys.stdout, ensure_ascii=False)
    print()


if __name__ == '__main__':
    main()
