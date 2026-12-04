# -*- coding: utf-8 -*-
"""シエルの中核の記憶（テキストが正本）。博士ひとりのための記憶を、読める・直せるファイルに置く。

置き場所は CIEL_MEMORY_DIR（既定 data/memory）。docs/project/system-redesign-ja.md の「中核の記憶」。

- hakase.md          博士のこと：呼び名と、話の中で覚えたこと（1行1件。古い順）
- relationship.md    博士との関係：親しさの段階・会話の数・気持ち・気分
- ciel.md            出来事から育ったシエルの好み（芯の好みは config/prompts/ciel_self.md）
- diary.jsonl        シエルに本当にあった出来事・思い出（追記だけ。無くなった場所は印の行を足す）
- likes_history.jsonl 好みを足した・変えた・外した記録（追記だけ）
- forgets.json       博士に「忘れて」と頼まれ、まだメモから消していないこと
- seen.json          前に話した日時（版に含めない。話すたびに変わるので）
- index.sqlite       思い出すための索引（鍵・埋め込み・思い出した回数）。消しても作り直せる

今のメモ・関係・好み・日記・思い出しの係（notes.py・relationship.py・growth.py・diary.py・recall.py）は、
PostgreSQL のときと同じ操作（speaker_store.Store と同じ名前）で読み書きする。人は博士ひとり（OWNER_ID）。
声の特徴・ほかの人・端末の持ち主・本番と開発の印は持たない。開発の会話サーバーは写しのディレクトリを使う。
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

log = logging.getLogger('ciel-agent.core_memory')

OWNER_ID = 1
MAX_NOTES = 50
DEFAULT_DIR = Path(__file__).resolve().parent / 'data' / 'memory'
NOTES_HEADING = '## 覚えていること'
INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    key text PRIMARY KEY,          -- mem:<id> か note#<本文の sha1>
    keys text,                     -- 思い出すきっかけの言葉（NULL はまだ書いていない）
    keyed_text text,
    embedding blob,
    embedding_model text,
    embedded_text text
);
CREATE TABLE IF NOT EXISTS recalls (
    id text PRIMARY KEY,
    last_recalled_at text,
    recall_count integer NOT NULL DEFAULT 0
);
"""


@dataclass
class Relationship:
    """シエルが博士をどう思っているか"""
    stage: int = 0            # 親しさの段階（relationship.STAGES。下げない）
    feeling: str = ''         # シエルの気持ち（一人称の短い文）
    mood: str = ''            # 前の会話から続く一時的な気分（次の会話で書き直す）
    sessions: int = 0         # ちゃんと話した会話の数
    stage_sessions: int = 0   # いまの段階になってから、ちゃんと話した会話の数


def doc(text: str, keys: str | None) -> str:
    """埋め込んだ文：本文と鍵（鍵が無ければ本文だけ）"""
    return text + ('\n' + keys if keys else '')


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime | None) -> str | None:
    return None if t is None else t.astimezone(timezone.utc).isoformat()


def _time(s: str | None) -> datetime | None:
    if not s:
        return None
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _line(text: str) -> str:
    return ' '.join(str(text).split())


def _note_key(text: str) -> str:
    return 'note#' + hashlib.sha1(text.encode('utf-8')).hexdigest()


# ---- ファイルの形（人が読んで直せる形） ----

def render_hakase(name: str, notes: list[tuple[str, str]]) -> str:
    """notes は（日付 YYYY-MM-DD, 本文）。古い順"""
    lines = [f'# {name}', '', '博士について、話の中で覚えたこと。1行1件、古い順。直すときは行を書き換える。', '',
             NOTES_HEADING, '']
    lines += [f'- [{d}] {_line(t)}' if d else f'- {_line(t)}' for d, t in notes]
    return '\n'.join(lines) + '\n'


NOTE_LINE = re.compile(r'^- (?:\[(\d{4}-\d{2}-\d{2})\] )?(.+)$')


def parse_hakase(text: str, default_name: str) -> tuple[str, list[tuple[str, str]]]:
    name, notes, inside = default_name, [], False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith('# ') and not line.startswith('## '):
            name = line[2:].strip() or default_name
        elif line.startswith('## '):
            inside = line == NOTES_HEADING
        elif inside:
            m = NOTE_LINE.match(line)
            if m and m.group(2).strip():
                notes.append((m.group(1) or '', m.group(2).strip()))
    return name, notes


REL_FIELDS = (('段階', 'stage'), ('ちゃんと話した会話の数', 'sessions'), ('今の段階で話した会話の数', 'stage_sessions'))


def render_relationship(r: Relationship) -> str:
    lines = ['# 博士との関係', '', 'シエルの心の中。段階は 0 はじめまして・1 顔なじみ・2 仲良し・3 大切な人。', '']
    lines += [f'- {label}：{getattr(r, attr)}' for label, attr in REL_FIELDS]
    lines += ['', '## 気持ち', '', r.feeling.strip(), '', '## 気分', '', r.mood.strip(), '']
    return '\n'.join(lines)


def parse_relationship(text: str) -> Relationship:
    r, section, body = Relationship(), None, {'気持ち': [], '気分': []}
    labels = {label: attr for label, attr in REL_FIELDS}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith('## '):
            section = line[3:].strip()
            continue
        if section in body:
            if line:
                body[section].append(line)
            continue
        m = re.match(r'^- (.+?)：\s*(-?\d+)$', line)
        if m and m.group(1) in labels:
            setattr(r, labels[m.group(1)], int(m.group(2)))
    r.feeling, r.mood = ' '.join(body['気持ち']), ' '.join(body['気分'])
    return r


LIKE_HEAD = re.compile(r'^## (\d+)\. (\w+)：(.+)$')


def render_likes(likes: list[dict]) -> str:
    lines = ['# シエルの育った好み', '',
             '出来事から少しずつ育った好み（growth.py が書く）。種類は like（好き）・dislike（ちょっと苦手）・curious（気になる）。', '']
    for like in likes:
        lines += [f"## {like['id']}. {like['kind']}：{_line(like['text'])}", '']
        if like.get('why'):
            lines.append(f"- きっかけ：{_line(like['why'])}")
        for e in like.get('evidence') or []:
            lines.append(f"- 根拠：{e.get('date', '')} #{e.get('id', '')} {_line(e.get('text', ''))}")
        lines.append('')
    return '\n'.join(lines)


EVIDENCE = re.compile(r'^- 根拠：(\S*) #(\d*) ?(.*)$')


def parse_likes(text: str) -> list[dict]:
    likes = []
    for raw in text.splitlines():
        line = raw.strip()
        m = LIKE_HEAD.match(line)
        if m:
            likes.append({'id': int(m.group(1)), 'kind': m.group(2), 'text': m.group(3).strip(), 'why': '', 'evidence': []})
            continue
        if not likes:
            continue
        if line.startswith('- きっかけ：'):
            likes[-1]['why'] = line[len('- きっかけ：'):].strip()
        else:
            m = EVIDENCE.match(line)
            if m:
                likes[-1]['evidence'].append({'id': int(m.group(2)) if m.group(2) else None, 'date': m.group(1),
                                              'text': m.group(3).strip()})
    return likes


class TextStore:
    """中核の記憶（テキスト）。speaker_store.Store のうち、記憶の係が使う操作を同じ名前で持つ"""

    def __init__(self, root: Path | str, owner_name: str = '') -> None:
        self.root = Path(root)
        self.owner_name = owner_name or os.environ.get('CIEL_OWNER_NAME', 'ハカセ')
        self._lock = asyncio.Lock()
        self.root.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.root / 'index.sqlite', check_same_thread=False)
        self._db.executescript(INDEX_SCHEMA)
        self._db.commit()

    @classmethod
    async def open(cls, root: Path | str | None = None) -> 'TextStore | None':
        """CIEL_MEMORY_DIR（既定 data/memory）を開く。開けなければ None（その会話は覚えずに続ける）"""
        path = Path(root or os.environ.get('CIEL_MEMORY_DIR') or DEFAULT_DIR)
        try:
            return cls(path)
        except Exception as e:
            log.warning('記憶の置き場所を開けない：%s', type(e).__name__)
            return None

    async def close(self) -> None:
        self._db.close()

    # ---- ファイルの読み書き ----

    def _path(self, name: str) -> Path:
        return self.root / name

    def _read(self, name: str) -> str:
        try:
            return self._path(name).read_text(encoding='utf-8')
        except FileNotFoundError:
            return ''

    def _write(self, name: str, text: str) -> None:
        path = self._path(name)
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, path)

    def _append(self, name: str, rows: list[dict]) -> None:
        with self._path(name).open('a', encoding='utf-8') as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + '\n')

    def _jsonl(self, name: str) -> list[dict]:
        out = []
        for line in self._read(name).splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                log.warning('%s に読めない行がある', name)
        return out

    def _json(self, name: str, default):
        text = self._read(name)
        try:
            return json.loads(text) if text.strip() else default
        except json.JSONDecodeError:
            log.warning('%s を読めない', name)
            return default

    def _hakase(self) -> tuple[str, list[tuple[str, str]]]:
        return parse_hakase(self._read('hakase.md'), self.owner_name)

    def _save_hakase(self, name: str, notes: list[tuple[str, str]]) -> None:
        self._write('hakase.md', render_hakase(name, notes))

    def _relationship(self) -> Relationship | None:
        text = self._read('relationship.md')
        return parse_relationship(text) if text.strip() else None

    def _forgets(self) -> list[dict]:
        return self._json('forgets.json', [])

    def _revision(self) -> str:
        h = hashlib.sha256()
        for name in ('hakase.md', 'relationship.md', 'forgets.json'):
            h.update(self._read(name).encode('utf-8') + b'\0')
        return h.hexdigest()[:16]

    def _last_seen(self) -> datetime | None:
        return _time(self._json('seen.json', {}).get('last_seen'))

    # ---- 博士（人の操作。人は博士ひとり） ----

    async def load_all(self):
        """（番号、名前、声の特徴、最後に話した日時、メモを残す同意、メモの数）。声の特徴は持たない"""
        name, notes = self._hakase()
        return [(OWNER_ID, name, [], self._last_seen(), True, len(notes))]

    async def versions(self) -> dict[int, str]:
        return {OWNER_ID: self._revision()}

    async def touch(self, person_id: int) -> None:
        self._write('seen.json', json.dumps({'last_seen': _iso(_now())}))

    async def set_notes_consent(self, person_id: int) -> None:
        """博士ひとりの記憶なので、同意はいつもある"""

    async def notes(self, person_id: int) -> list[tuple[int, str]]:
        return [(i, t) for i, (_, t) in enumerate(self._hakase()[1], 1)] if person_id == OWNER_ID else []

    async def count_notes(self, person_id: int) -> int:
        return len(self._hakase()[1]) if person_id == OWNER_ID else 0

    async def change_notes(self, person_id: int, add: list[str], update: dict[int, str], delete: list[int]) -> None:
        """メモを足す・書き直す・消す。番号は今の並び（1から）。書き直した物は新しい側へ移る。上限を超えたら古いものから消す"""
        if person_id != OWNER_ID:
            return
        name, notes = self._hakase()
        today = _now().astimezone().strftime('%Y-%m-%d')
        kept, moved = [], []
        for i, note in enumerate(notes, 1):
            if i in delete:
                continue
            if i in update:
                moved.append((today, _line(update[i])))
            else:
                kept.append(note)
        notes = (kept + moved + [(today, _line(t)) for t in add if _line(t)])[-MAX_NOTES:]
        self._save_hakase(name, notes)

    async def relationship(self, person_id: int) -> Relationship | None:
        return self._relationship() if person_id == OWNER_ID else None

    async def save_relationship(self, person_id: int, r: Relationship) -> None:
        if person_id == OWNER_ID:
            self._write('relationship.md', render_relationship(r))

    async def memory_snapshot(self, person_id: int) -> dict | None:
        if person_id != OWNER_ID:
            return None
        async with self._lock:
            name, notes = self._hakase()
            forgets = self._forgets()
            return dict(revision=self._revision(), name=name, consent=True,
                        notes=[[i, t] for i, (_, t) in enumerate(notes, 1)],
                        relationship=self._relationship(), forgets=forgets,
                        blocked=any(f.get('pending') for f in forgets))

    async def apply_notes(self, person_id: int, snapshot: dict, add: list[str],
                          update: dict[int, str], delete: list[int]) -> bool:
        async with self._lock:
            if person_id != OWNER_ID or self._revision() != snapshot['revision']:
                return False
            await self.change_notes(person_id, add, update, delete)
            done = {f['id'] for f in snapshot['forgets'] if f.get('pending')}
            if done:
                self._write('forgets.json', json.dumps([f for f in self._forgets() if f.get('id') not in done],
                                                       ensure_ascii=False, indent=1))
            return True

    async def apply_relationship(self, person_id: int, snapshot: dict, relation: Relationship) -> bool:
        async with self._lock:
            if person_id != OWNER_ID or self._revision() != snapshot['revision'] or snapshot['blocked']:
                return False
            await self.save_relationship(person_id, relation)
            return True

    async def request_forget(self, person_id: int, request: str) -> bool:
        if person_id != OWNER_ID:
            return False
        async with self._lock:
            forgets = self._forgets()
            forgets.append({'id': max((f.get('id', 0) for f in forgets), default=0) + 1,
                            'request': request.strip()[:500], 'pending': True})
            self._write('forgets.json', json.dumps(forgets, ensure_ascii=False, indent=1))
            r = self._relationship()
            if r is not None:   # 古い気持ちの文を、メモから消すまで出さない
                r.feeling, r.mood = '', ''
                self._write('relationship.md', render_relationship(r))
            return True

    # ---- シエル自身の出来事（diary.py） ----

    def _diary(self) -> tuple[list[dict], dict[str, str]]:
        """出来事と、無くなった場所の印（ref → 時刻）"""
        rows, gone = [], {}
        for row in self._jsonl('diary.jsonl'):
            if 'invalidate_ref' in row:
                gone.setdefault(row['invalidate_ref'], row.get('at'))
            elif 'id' in row and 'text' in row:
                rows.append(row)
        return rows, gone

    async def add_ciel_event(self, kind: str, text: str, keep: int, *, memory_kind: str = 'diary',
                             world: str | None = None, ref: str | None = None, importance: int = 3) -> None:
        async with self._lock:
            rows, _ = self._diary()
            row = {'id': max((r['id'] for r in rows), default=0) + 1, 'at': _iso(_now()), 'kind': memory_kind,
                   'tag': kind, 'text': _line(text), 'importance': importance}
            if world:
                row['world'] = world
            if ref:
                row['ref'] = ref
            self._append('diary.jsonl', [row])

    async def invalidate_memories(self, ref: str) -> int:
        """ゲームの場所が無くなった：その場所の記憶に、無くなった印を足す（消さない）"""
        async with self._lock:
            rows, gone = self._diary()
            n = sum(1 for r in rows if r.get('ref') == ref and r.get('kind') == 'game_place')
            if n and ref not in gone:
                self._append('diary.jsonl', [{'invalidate_ref': ref, 'at': _iso(_now())}])
            return n if ref not in gone else 0

    async def ciel_events(self, limit: int) -> list[tuple[int, datetime, str, str]]:
        """新しい順に（番号、日時、種類、文）"""
        rows, _ = self._diary()
        return [(r['id'], _time(r['at']), r.get('tag', ''), r['text']) for r in reversed(rows[-limit:])]

    # ---- 育った好み（growth.py） ----

    async def ciel_likes(self) -> list[tuple[int, str, str, str, list]]:
        return [(x['id'], x['kind'], x['text'], x['why'], x['evidence']) for x in parse_likes(self._read('ciel.md'))]

    async def last_like_change(self) -> datetime | None:
        rows = self._jsonl('likes_history.jsonl')
        return _time(rows[-1].get('at')) if rows else None

    async def change_ciel_like(self, action: str, like_id: int | None, kind: str, text: str, why: str,
                               evidence: list) -> int | None:
        async with self._lock:
            likes = parse_likes(self._read('ciel.md'))
            history = self._jsonl('likes_history.jsonl')
            if action == 'add':
                like_id = max([x['id'] for x in likes] + [h.get('like_id') or 0 for h in history], default=0) + 1
                likes.append({'id': like_id, 'kind': kind, 'text': text, 'why': why, 'evidence': evidence})
            elif action in ('update', 'remove'):
                found = next((x for x in likes if x['id'] == like_id), None)
                if found is None:
                    return None
                if action == 'update':
                    found.update(kind=kind, text=text, why=why, evidence=evidence)
                else:
                    likes.remove(found)
            else:
                raise ValueError(action)
            self._write('ciel.md', render_likes(likes))
            self._append('likes_history.jsonl', [{'at': _iso(_now()), 'action': action, 'like_id': like_id,
                                                   'kind': kind, 'text': text, 'why': why, 'evidence': evidence}])
            return like_id

    # ---- 関連性で思い出す（recall.py） ----

    def _index(self, keys: list[str]) -> dict[str, tuple]:
        if not keys:
            return {}
        out = {}
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            out.update({row[0]: row[1:] for row in self._db.execute(
                'SELECT key, keys, keyed_text, embedding, embedding_model, embedded_text FROM items WHERE key IN ('
                + ','.join('?' * len(part)) + ')', part)})
        return out

    async def recall_candidates(self, model: str, world: str | None, person_id: int | None) -> list:
        from recall import Candidate
        rows, gone = self._diary()
        rows = [r for r in rows if r.get('world') is None or r.get('world') == world]
        index = self._index([f"mem:{r['id']}" for r in rows])
        out = []
        for r in rows:
            keys, _, emb, emb_model, embedded = index.get(f"mem:{r['id']}", (None, None, None, None, None))
            usable = emb is not None and emb_model == model and embedded == doc(r['text'], keys)
            out.append(Candidate(id=f"mem:{r['id']}", kind=r.get('kind', 'diary'), text=r['text'], keys=keys or '',
                                 importance=int(r.get('importance', 3)), at=_time(r['at']), world=r.get('world'),
                                 ref=r.get('ref'), invalidated_at=_time(gone.get(r.get('ref'))) if r.get('ref') else None,
                                 embedding=np.frombuffer(emb, dtype=np.float32).copy() if usable else None))
        if person_id == OWNER_ID:
            _, notes = self._hakase()
            index = self._index([_note_key(t) for _, t in notes])
            for i, (day, text) in enumerate(notes, 1):
                keys, keyed, emb, emb_model, embedded = index.get(_note_key(text), (None, None, None, None, None))
                keys = keys if keyed == text else None
                usable = emb is not None and emb_model == model and embedded == doc(text, keys)
                out.append(Candidate(id=f'note:{i}', kind='note', text=text, keys=keys or '', person_id=OWNER_ID,
                                     at=_time(day + 'T00:00:00+09:00') if day else _now(),
                                     embedding=np.frombuffer(emb, dtype=np.float32).copy() if usable else None))
        return out

    async def mark_recalled(self, ids: list[str]) -> None:
        now = _iso(_now())
        self._db.executemany(
            'INSERT INTO recalls (id, last_recalled_at, recall_count) VALUES (?, ?, 1) ON CONFLICT(id) DO UPDATE SET '
            'last_recalled_at = excluded.last_recalled_at, recall_count = recalls.recall_count + 1',
            [(i, now) for i in ids if i.startswith('mem:')])
        self._db.commit()

    async def unindexed(self, model: str, want_keys: bool, limit: int) -> list[dict]:
        """鍵か埋め込みがまだの記憶・メモ（新しいものから）。keys が None は、鍵をまだ書いていない"""
        rows, _ = self._diary()
        index = self._index([f"mem:{r['id']}" for r in rows])
        out = []
        for r in reversed(rows):
            keys, _, _, emb_model, embedded = index.get(f"mem:{r['id']}", (None, None, None, None, None))
            if (want_keys and keys is None) or emb_model != model or embedded != doc(r['text'], keys):
                out.append({'id': f"mem:{r['id']}", 'text': r['text'], 'keys': keys})
                if len(out) >= limit:
                    return out
        _, notes = self._hakase()
        index = self._index([_note_key(t) for _, t in notes])
        for i in range(len(notes), 0, -1):
            text = notes[i - 1][1]
            keys, keyed, _, emb_model, embedded = index.get(_note_key(text), (None, None, None, None, None))
            keys = keys if keyed == text else None
            if (want_keys and keys is None) or emb_model != model or embedded != doc(text, keys):
                out.append({'id': f'note:{i}', 'text': text, 'keys': keys})
                if len(out) >= limit:
                    break
        return out

    async def set_index(self, id: str, text: str, keys: str, embedding, model: str, doc_text: str) -> None:
        """鍵と埋め込みを索引に残す。メモは本文で引く（並びの番号は書き換えで変わるため）"""
        self.index_one(id, text, keys, embedding, model, doc_text)
        self._db.commit()

    def index_one(self, id: str, text: str, keys: str, embedding, model: str, doc_text: str) -> None:
        table, _ = id.split(':', 1)
        if table == 'mem':
            key = id
        elif table == 'note':
            key = _note_key(text)
        else:
            raise ValueError(id)
        blob = None if embedding is None else np.asarray(embedding, dtype=np.float32).tobytes()
        self._db.execute(
            'INSERT INTO items (key, keys, keyed_text, embedding, embedding_model, embedded_text) VALUES (?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(key) DO UPDATE SET keys = excluded.keys, keyed_text = excluded.keyed_text, '
            'embedding = excluded.embedding, embedding_model = excluded.embedding_model, '
            'embedded_text = excluded.embedded_text', (key, keys, text, blob, model, doc_text))
