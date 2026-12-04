# -*- coding: utf-8 -*-
"""博士ひとりの帳簿。声で人を見分けず、聞こえた声はいつも博士として扱う（docs/project/system-redesign-ja.md）。

speakers.SpeakerBook と同じ名前の操作を持ち、turns.py・notes.py・relationship.py・道具から同じように使える。
覚えていること・関係は中核の記憶（core_memory.TextStore）から読み、本人だと分かった最初の発言に添える。
名前の登録・同意・人違い・端末の持ち主・声の登録は持たない（道具の一覧からも外す。agent.py）。
"""
import asyncio
import logging
from datetime import datetime

import relationship
from core_memory import OWNER_ID
from jst import JST
from speakers import Judgment, Known, SessionSpeaker, jst

log = logging.getLogger('ciel-agent.owner')

PUSH_NOTES = 15        # 本人だと分かったら渡すメモの数（最近の分）
GREETING_NOTES = 5     # あいさつに添えるメモの数（最近の分）
SINGLE = '話しているのは、いつも博士ひとりです。'


class NullEncoder:
    """声の特徴を計算しない（turns.py は声の長さだけ測り、判定は博士に決まる）"""

    def embed(self, audio):
        return None


class OwnerBook:
    single_owner = True
    encoder = NullEncoder

    def __init__(self, store) -> None:
        self.store = store                       # core_memory.TextStore。無ければ覚えずに続ける
        self.known: list[Known] = []
        self.owner_id = OWNER_ID
        self.sp = SessionSpeaker(label='博士', person_id=OWNER_ID, name='博士')
        self.speakers = [self.sp]
        self.last: SessionSpeaker | None = None
        self.last_at = -1e9
        self.last_sure = False
        self.current_turns: list = []
        self.name_registrations: dict = {}
        self.enrolling = None
        self.device_known = asyncio.Event()
        self.device_known.set()
        self._versions: dict = {}
        self.on_notes_consent = self.on_split = self.on_merge = None
        self.on_change = self.on_enroll = self.on_enrolled = None
        self.private = None
        self.memory_fixed = False   # 覚えていることを会話の始めに固定の指示へ置いた（session_memory）。発言ごとには渡さない

    # ---- 読み込み ----

    async def load(self) -> None:
        if self.store is not None:
            self.known = [Known(pid, name, [], seen, notes_ok=ok, note_count=n)
                          for pid, name, _, seen, ok, n in await self.store.load_all()]
            if self.known:
                self.sp.name = self.sp.label = self.known[0].name
        else:
            self.known = [Known(OWNER_ID, self.sp.name, [], notes_ok=False)]
        log.info('博士ひとりの帳簿（記憶：%s）', 'あり' if self.store is not None else 'なし')

    async def refresh(self) -> None:
        """記憶が書き換わったら、次の発言で渡し直す"""
        if self.store is None:
            return
        try:
            versions = await self.store.versions()
        except Exception as e:
            log.warning('記憶の版を読めない error=%s', type(e).__name__)
            return
        if versions == self._versions:
            return
        if self._versions:
            self.sp.notes_pushed, self.sp.notes_context = False, ''
            self.sp.relation_context.clear()
        self._versions = versions
        rows = await self.store.load_all()
        seen = self.known[0].last_seen if self.known else None
        self.known = [Known(pid, name, [], seen if seen is not None else s, notes_ok=ok, note_count=n)
                      for pid, name, _, s, ok, n in rows]
        snapshot = await self.store.memory_snapshot(OWNER_ID)
        self.sp.memory_suppressed = snapshot is None or snapshot['blocked']

    @property
    def owner_name(self) -> str:
        return self.known[0].name if self.known else self.sp.name

    # ---- 発言ごとの判定 ----

    def judge(self, e, seconds: float) -> Judgment:
        return Judgment(sp=self.sp, sure=True, seconds=seconds, score=1.0, owner=True)

    def debug_scores(self, e) -> dict:
        return {}

    @staticmethod
    def label(j) -> str:
        if j is None or j.sp is None:
            return '不明'
        return j.sp.name or j.sp.label

    async def identify(self, j, solo: bool = False, push_notes: bool = False) -> str | None:
        parts = await self.identify_parts(j, solo=solo, push_notes=push_notes)
        return None if parts is None else parts[0] + parts[1]

    async def identify_parts(self, j, solo: bool = False, push_notes: bool = False) -> tuple[str, str] | None:
        """（話者の行, 覚えていること・関係）。話者の行は、この会話で初めてのときだけ前に話した日を添える"""
        await self.refresh()
        sp = self.sp
        self.last, self.last_sure = sp, True
        k = self.known[0] if self.known else None
        if k is None or self.store is None:
            return f'[発言者：{sp.name}]', ''
        await self.store.touch(OWNER_ID)
        extra = ''
        if not sp.announced:
            sp.announced = True
            if k.last_seen is not None:
                extra = f'（前に話したのは{jst(k.last_seen)}）'
        if sp.memory_suppressed:
            return f'[発言者：{k.name}{extra}]', ''
        snapshot = await self.store.memory_snapshot(OWNER_ID)
        if snapshot is None or snapshot['blocked']:
            sp.memory_suppressed = True
            return f'[発言者：{k.name}{extra}]', ''
        if self.memory_fixed:
            return f'[発言者：{k.name}{extra}]', ''
        # 覚えていることは、ひとり・身近な人のときだけ渡す（presence_*.md）。人前では聞かれたら道具で読む
        if push_notes and not sp.notes_pushed and snapshot['notes']:
            today = datetime.now(JST).strftime('%Y-%m-%d')
            sp.notes_context = (f'\n[{k.name}さんについて覚えていること（今日は{today}）：'
                                + '／'.join(t for _, t in snapshot['notes'][-PUSH_NOTES:]) + ']')
            sp.notes_pushed = True
        if push_notes not in sp.relation_context:
            sp.relation_context[push_notes] = relationship.context(k.name, snapshot['relationship'], k.last_seen,
                                                                   private=push_notes)
        sp.relation_pushed = True
        memory = sp.notes_context if push_notes else ''
        return f'[発言者：{k.name}{extra}]', memory + sp.relation_context[push_notes]

    async def session_memory(self) -> dict[bool, str]:
        """会話の始めに一度だけ読む、博士について覚えていることと関係。{ひとり・身近な人か: 文}。
        固定の指示に置くと、返事のたびに計算し直さずに済む（推論のキャッシュに載る）。会話の途中で書き足したメモは、
        会話そのものに残っているので、次の会話から入る"""
        await self.refresh()
        k = self.known[0] if self.known else None
        if k is None or self.store is None:
            return {}
        snapshot = await self.store.memory_snapshot(OWNER_ID)
        if snapshot is None or snapshot['blocked']:
            return {}
        today = datetime.now(JST).strftime('%Y-%m-%d')
        notes = (f'[{k.name}さんについて覚えていること（今日は{today}）：'
                 + '／'.join(t for _, t in snapshot['notes'][-PUSH_NOTES:]) + ']') if snapshot['notes'] else ''
        private = relationship.context(k.name, snapshot['relationship'], k.last_seen, private=True).strip()
        out = {True: '\n'.join(x for x in (notes, private) if x),
               False: relationship.context(k.name, snapshot['relationship'], k.last_seen, private=False).strip()}
        self.memory_fixed = True
        return out

    def current_person(self) -> Known | None:
        return self.known[0] if self.last is not None and self.known else None

    def recall_person(self) -> int | None:
        return OWNER_ID if self.store is not None and not self.sp.memory_suppressed else None

    async def greeting_context(self, private: bool) -> str:
        """会話の始めのあいさつに添える、博士のこと"""
        k = self.known[0] if self.known else None
        if k is None:
            return ''
        about = f'[アプリを開いた人：{k.name}'
        if k.last_seen is not None:
            about += f'。前に話したのは{jst(k.last_seen)}'
        about += ']'
        if self.store is None:
            return about
        try:
            snapshot = await self.store.memory_snapshot(OWNER_ID)
        except Exception as e:
            log.warning('あいさつの前に記憶を読めない error=%s', type(e).__name__)
            return about
        if snapshot is None or snapshot['blocked']:
            return about
        notes = [t for _, t in snapshot['notes']][-GREETING_NOTES:]
        if notes:
            about += f'\n[{k.name}さんについて覚えていること：' + '／'.join(notes) + ']'
        return about + relationship.context(k.name, snapshot['relationship'], k.last_seen, private=True)

    # ---- 記憶の道具（memory_service.py） ----

    async def agree_notes(self) -> str:
        return 'もう覚えています。'

    async def recall(self) -> str:
        await self.refresh()
        if self.store is None:
            return '今は記憶を読めません。'
        snapshot = await self.store.memory_snapshot(OWNER_ID)
        if snapshot is None:
            return '今は記憶を読めません。'
        if snapshot['blocked']:
            return '忘れる依頼を処理中なので、以前のメモは読みません。'
        name, rows, r = snapshot['name'], snapshot['notes'], snapshot['relationship']
        feeling = (f'\nシエルの{name}への気持ち（{relationship.STAGES[r.stage]}）：{r.feeling}'
                   if r is not None and r.feeling else '')
        if not rows:
            return f'{name}について、まだ覚えていることはありません。' + feeling
        return f'{name}について覚えていること：\n' + '\n'.join(f'{n}. {t}' for n, (_, t) in enumerate(rows, 1)) + feeling

    # ---- 人の道具とアプリの参加者パネル（博士ひとりなので使わない） ----

    async def speaker_status(self, sp=None) -> dict:
        return {'status': 'owner', 'name': self.owner_name, 'message': SINGLE}

    async def register_name(self, name: str, self_introduction: bool = False, *, confirm_identity: bool = True) -> dict:
        return {'status': 'owner_only', 'message': SINGLE}

    async def confirm_name(self, registration_id: str, confirmed_name: str, remember: bool = False) -> dict:
        return {'status': 'owner_only', 'message': SINGLE}

    async def name(self, label: str, name: str, remember: bool) -> dict:
        return {'status': 'owner_only', 'message': SINGLE}

    async def rename(self, new_name: str) -> str:
        return SINGLE

    async def split(self, name: str = '') -> str:
        return SINGLE

    async def forget(self, name: str) -> str:
        return SINGLE

    def lookup(self, name: str) -> str:
        return SINGLE

    def roster(self) -> dict:
        return {'speakers': [self.owner_name], 'registrations': []}

    def state(self) -> dict:
        return {'type': 'speakers.state', 'speakers': [], 'owner_only': True}

    def notify(self) -> None:
        pass

    def on_data(self, packet) -> None:
        pass
