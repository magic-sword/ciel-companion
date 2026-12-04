# -*- coding: utf-8 -*-
"""会話の区切りの振り返り（docs/project/system-redesign-ja.md の段4、docs/services/core-memory-ja.md）。

博士ひとりの中核の記憶（core_memory.TextStore）で使う。以前は別々に走っていたメモ係（notes.py）・関係係（relationship.py）・
成長係（growth.py）を、会話の終わりの 1 回の推論にまとめる。出来事（diary.py）は推論を使わず、今までどおり起きたときに書く。

- 会話の終わり（flush）：メモ・関係・好みを一度に決める。
- 「忘れて」と頼まれたとき（forget）：すぐ振り返ってメモから消す（関係・好みは会話の終わりに）。
- 会話の途中の「覚えて」（request）は預かって、会話の終わりに書く。会話の中では、話したことが会話そのものに残っている。
決めた内容は、今までの係と同じ決まり（関係の段階の上げ方、好みの根拠の数と間隔、メモの長さ）で確かめてから書く。
notes.NoteTaker と同じ受け口（on_turn・request・forget・on_consent・forgotten・flush）を持ち、道具・記録はそのまま使える。
ログには中身を出さない（数だけ）。
"""
import asyncio
import json
import logging
from datetime import datetime, timezone

import debug_log
import growth
import models
import relationship
from core_memory import OWNER_ID, Relationship
from jst import JST
from memory_jobs import run_memory_job
from notes import MAX_NOTE_CHARS, MODEL

log = logging.getLogger('ciel-agent.core_reflect')

ROLE = 'notes'          # メモ係と同じ推論の役目（本番は文字のモデル、開発・試験はローカル）
CONTEXT_LINES = 80


class CoreReflector:
    def __init__(self, book, store, diary, history, instructions: str, core: str, client=None) -> None:
        self.book = book            # owner.OwnerBook
        self.store = store          # core_memory.TextStore
        self.diary = diary          # diary.Diary（この会話で新しい出来事があったか）
        self.history = history      # conversation.Conversation
        self.instructions = instructions
        self.core = core            # config/prompts/ciel_self.md（好みの芯）
        self._client = client
        self._requested: list[str] = []
        self._forgets: list[str] = []
        self.forgotten: dict[int, list[str]] = {}
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self.turns = 0              # この会話で博士が話した回数

    @property
    def client(self):
        if self._client is None:
            self._client = models.create_client(ROLE)
        return self._client

    # ---- notes.NoteTaker と同じ受け口 ----

    def on_turn(self, turn) -> None:
        if turn.role == 'user' and turn.text and turn.owner is not None and turn.owner.person_id == OWNER_ID:
            self.turns += 1

    def on_consent(self, pid: int) -> None:
        pass

    def request(self, pid: int, note: str) -> None:
        note = note.strip()[:MAX_NOTE_CHARS]
        if note and pid == OWNER_ID:
            self._requested.append(note)
            log.info('振り返り：覚えることを 1 件預かった')

    def forget(self, pid: int, what: str) -> None:
        what = what.strip()[:MAX_NOTE_CHARS]
        if not what or pid != OWNER_ID:
            return
        self._forgets.append(what)
        self.forgotten.setdefault(pid, []).append(what)
        log.info('振り返り：忘れる依頼を 1 件預かった。すぐメモから消す')
        t = asyncio.create_task(self._reflect(end=False))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def flush(self) -> str:
        """会話の終わりの振り返り。何をしたかを返す（テストとログのため）"""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.diary is not None:
            await self.diary.drain()
        try:
            return await self._reflect(end=True)
        except Exception as e:   # 書けなくても、会話の後片付けは続ける（次の会話で書き直せる）
            log.warning('振り返りに失敗：%s', type(e).__name__)
            return 'failed'

    # ---- 振り返り ----

    async def _reflect(self, end: bool) -> str:
        async with self._lock:
            for _ in range(3):
                result = await run_memory_job('reflect_core', lambda: self._once(end))
                if result != 'conflict':
                    return result
            log.info('振り返り：同時更新のため今回は保存を見送る')
            return 'conflict'

    async def _once(self, end: bool) -> str:
        store, k = self.store, (self.book.known[0] if self.book.known else None)
        if store is None or k is None:
            return 'skip'
        lines = self.history.personal_lines()[-CONTEXT_LINES:] if self.history is not None else []
        requested, forgets = list(self._requested), list(self._forgets)
        if not requested and not forgets and not (end and self.turns):
            return 'skip'
        snapshot = await store.memory_snapshot(OWNER_ID)
        if snapshot is None:
            return 'skip'
        current = snapshot['relationship']
        first = current is None
        r = current or Relationship()
        counted = end and self.turns >= relationship.MIN_TURNS
        stage_sessions = r.stage_sessions + (1 if counted else 0)
        can_up = (end and not first and r.stage < len(relationship.STAGES) - 1
                  and stage_sessions >= relationship.STAGE_UP_SESSIONS[r.stage])
        likes = await store.ciel_likes()
        events = await store.ciel_events(growth.EVENTS)
        grow_ok = await self._may_grow(end, events)
        request = {
            'today': datetime.now(JST).strftime('%Y-%m-%d（%a）'),
            'person': snapshot['name'],
            'end': end,
            'existing_notes': [{'id': i, 'text': t} for i, t in snapshot['notes']],
            'requested_notes': requested,
            'forget_requests': list(dict.fromkeys([*self.forgotten.get(OWNER_ID, []), *forgets,
                                                  *(f['request'] for f in snapshot['forgets'])])),
            'conversation': [{'speaker': who, 'is_person': o is not None and o.person_id == OWNER_ID, 'text': text}
                             for o, who, text in lines],
            'relationship': {
                'first': first,
                'stages': [f'{i}：{s}' for i, s in enumerate(relationship.STAGES)],
                'current': None if first else {'stage': r.stage, 'feeling': r.feeling, 'mood': r.mood},
                'can_stage_up': can_up,
                'days_since_last_talk': (datetime.now(timezone.utc) - k.last_seen).days if k.last_seen else None,
            },
            'growth': {
                'may_change': grow_ok,
                'core': self.core,
                'likes': [{'id': i, 'kind': kd, 'text': t, 'why': w} for i, kd, t, w, _ in likes],
                'events': [{'id': i, 'date': f'{at.astimezone(JST):%Y-%m-%d}', 'text': text} for i, at, _, text in events],
            },
        }
        resp = await models.client_for(ROLE, self.client).chat.completions.create(**models.options(
            ROLE, model=MODEL, reasoning_effort='low', response_format={'type': 'json_object'},
            messages=[{'role': 'system', 'content': self.instructions},
                      {'role': 'user', 'content': json.dumps(request, ensure_ascii=False)}]))
        models.record(ROLE, models.LOCAL_MODEL if models.is_local(ROLE) else MODEL, getattr(resp, 'usage', None))
        result = json.loads(resp.choices[0].message.content or '{}')
        if not isinstance(result, dict):
            result = {}

        # メモ（notes.py と同じ確かめ方）
        notes = result.get('notes') if isinstance(result.get('notes'), dict) else {}
        valid = {i for i, _ in snapshot['notes']}
        add = [t.strip()[:MAX_NOTE_CHARS] for t in notes.get('add', []) if isinstance(t, str) and t.strip()]
        update = {int(u['id']): u['text'].strip()[:MAX_NOTE_CHARS] for u in notes.get('update', [])
                  if isinstance(u, dict) and u.get('id') in valid and isinstance(u.get('text'), str) and u['text'].strip()}
        delete = [int(i) for i in notes.get('delete', []) if i in valid and i not in update]
        if not await store.apply_notes(OWNER_ID, snapshot, add, update, delete):
            return 'conflict'
        self._requested = self._requested[len(requested):]
        self._forgets = self._forgets[len(forgets):]
        k.note_count = await store.count_notes(OWNER_ID)
        done = [f'メモ 足す{len(add)}・直す{len(update)}・消す{len(delete)}']
        if not end:
            log.info('振り返り（途中）：%s', done[0])
            return 'notes'

        # 関係（relationship.py と同じ決まり）。メモを書いたあとの版で書く
        if self.turns >= 2 or OWNER_ID in self.forgotten:
            rel = result.get('relationship') if isinstance(result.get('relationship'), dict) else {}
            snap2 = await store.memory_snapshot(OWNER_ID)
            before = r.stage
            if counted:
                r.sessions += 1
                r.stage_sessions += 1
            if first:
                stage = rel.get('stage')
                r.stage = min(max(stage, 0), relationship.FIRST_MAX_STAGE) if isinstance(stage, int) else 0
                r.stage_sessions = 0
            elif can_up and rel.get('stage_up') is True:
                r.stage += 1
                r.stage_sessions = 0
            feeling, mood = rel.get('feeling'), rel.get('mood')
            if isinstance(feeling, str) and feeling.strip():
                r.feeling = feeling.strip()[:relationship.MAX_FEELING_CHARS]
            if isinstance(mood, str):
                r.mood = mood.strip()[:relationship.MAX_MOOD_CHARS]
            if snap2 is not None and await store.apply_relationship(OWNER_ID, snap2, r):
                done.append(f'関係 段階{before}→{r.stage}')

        # 好み（growth.py と同じ決まり）
        change = result.get('like_change') if isinstance(result.get('like_change'), dict) else {}
        if grow_ok and change.get('action') not in (None, 'none'):
            problem = growth.check(change, likes, events)
            debug_log.record('growth', change=change, rejected=problem)
            if problem is None:
                action = change['action']
                old = next((like for like in likes if like[0] == change.get('id')), None)
                kind = change.get('kind') if action != 'remove' else old[1]
                text = change['text'].strip()[:growth.TEXT_CHARS] if action != 'remove' else old[2]
                why = (change.get('why') or '').strip()[:growth.WHY_CHARS] if action != 'remove' else old[3]
                evidence = [{'id': i, 'date': f'{at.astimezone(JST):%Y-%m-%d}', 'text': t}
                            for i, at, _, t in events if i in change['evidence']]
                await store.change_ciel_like(action, change.get('id'), kind, text, why, evidence)
                done.append(f'好み {action}')
            else:
                done.append(f'好み 見送り（{problem}）')
        log.info('振り返り：%s', '、'.join(done))
        return 'done'

    async def _may_grow(self, end: bool, events) -> bool:
        """好みを見直してよいか（新しい出来事があり、前に変えてから十分たち、根拠になる出来事がある）"""
        if not end or self.diary is None or self.diary.added == 0 or len(events) < growth.MIN_EVIDENCE:
            return False
        last = await self.store.last_like_change()
        return last is None or datetime.now(timezone.utc) - last >= growth.MIN_INTERVAL
