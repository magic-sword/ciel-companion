# -*- coding: utf-8 -*-
"""判断ループ（world_loop.py）の今の様子をアプリへ送る（world.state、topic ciel.event）。

なぜ：世界API（CIEL_WORLD_URL）で遊ぶ経路では goal.state も体の作業も出ず、アプリからは止まって見えた（2026-12-06）。
判断ループの記録（trace）をそのまま受け取り、今していることを 1 つの状態にまとめる。推論の中身・話す言葉・
操作の引数（座標など）は送らない。送るのは段・操作や技の名前・頼みか遊びか・決定の数・その段の経過だけ。

- 変わったときに送り、動いている間は HEARTBEAT 秒ごとに送り直す。アプリは VALID_FOR 秒届かなければ状態不明にする。
- revision は送るたびに 1 増える。stream_id は会話ごと（古い会話の知らせをアプリが捨てられるように）。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Callable

VERSION = 1
VALID_FOR = 6        # 秒。アプリはこれを過ぎたら状態不明にする
HEARTBEAT = 2.0      # 秒

# phase：joining（世界に入っている途中）・idle（博士の言葉を待つ）・deciding（決めている）・acting（操作・技が動いている）
#        checking（確かめている）・waiting（待つと決めた）・writing（技を読む・書く）・reflecting（振り返り）
#        stopped（止めた）・error（判断ループが止まった）・left（世界から出た）
PHASES = ('joining', 'idle', 'deciding', 'acting', 'checking', 'waiting', 'writing', 'reflecting', 'stopped', 'error', 'left')


class WorldView:
    def __init__(self, notify: Callable[[dict], None] | None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.notify, self.clock = notify, clock
        self.stream_id, self.revision = uuid.uuid4().hex, 0
        self.world = ''
        self.phase = 'joining'
        self.purpose = ''        # owner（博士の言葉から）・play（自分から遊ぶ）・''（どちらでもない）
        self.action = ''         # 動いている操作・技の名前（引数は送らない）
        self.kind = ''           # act・skill・wait・check・read_skill・write_skill
        self.step = 0            # この区切りでの決定の数
        self.since = clock()
        self._beat: asyncio.Task | None = None

    # ---- 判断ループの記録から ----

    def on_trace(self, kind: str, data: dict) -> None:
        if kind == 'world_joined':
            self.world = str(data.get('world') or '')
            self.purpose, self.step = '', 0
            self._set('idle', kind='', action='')
        elif kind == 'model_request':
            self._set('reflecting' if data.get('purpose') == 'reflect' else 'deciding', action='')
        elif kind == 'decision':
            d = data.get('do') or {}
            self.step += 1
            k = d.get('kind', '')
            if k == 'act':
                self._set('acting', kind=k, action=str(d.get('action') or ''))
            elif k == 'skill':
                self._set('acting', kind=k, action=str(d.get('name') or ''))
            elif k == 'check':
                self._set('checking', kind=k, action=str(d.get('predicate') or ''))
            elif k == 'wait':
                self._set('waiting', kind=k, action='')
            elif k in ('read_skill', 'write_skill', 'edit_skill'):
                self._set('writing', kind='write_skill' if k == 'edit_skill' else k, action=str(d.get('name') or ''))
            elif k == 'stop':
                self._set('stopped', kind=k, action='')
            elif k == 'end':
                self._set('idle', kind='', action='')
        elif kind == 'world_refused':
            self._set('deciding', action='')
        elif kind == 'world_stop':
            self._set('stopped', action='')
        elif kind == 'play':
            self.purpose = 'play'
            self.step = 0
            self._send()

    # ---- world_voice.py から ----

    def heard(self) -> None:
        """博士の言葉を受け取った（遊びをやめて頼みを先にする）"""
        if self.purpose != 'owner':
            self.purpose = 'owner'
            self.step = 0
            self._send()

    def rest(self) -> None:
        """次の言葉まで休む"""
        quiet = self.purpose != '' and self.phase == 'idle' and not self.kind and not self.action
        self.purpose = ''
        if quiet:
            self._send()
        else:
            self._set('idle', kind='', action='')

    def failed(self) -> None:
        self._set('error', kind='', action='')

    def left(self) -> None:
        self._set('left', kind='', action='')
        self.stop()

    # ---- 送る ----

    def _set(self, phase: str, *, kind: str | None = None, action: str | None = None) -> None:
        changed = phase != self.phase or (kind is not None and kind != self.kind) or (action is not None and action != self.action)
        if phase != self.phase:
            self.since = self.clock()
        self.phase = phase
        if kind is not None:
            self.kind = kind
        if action is not None:
            self.action = action
        if changed:
            self._send()

    def state(self) -> dict:
        return {'v': VERSION, 'type': 'world.state', 'stream_id': self.stream_id, 'revision': self.revision,
                'valid_for_s': VALID_FOR, 'world': self.world, 'phase': self.phase, 'purpose': self.purpose,
                'kind': self.kind, 'action': self.action[:60], 'step': self.step,
                'phase_ms': int(max(0.0, self.clock() - self.since) * 1000)}

    def _send(self) -> None:
        self.revision += 1
        if self.notify is not None:
            try:
                self.notify(self.state())
            except Exception:
                pass

    def start(self) -> None:
        """動いている間、送り直す（アプリが状態の鮮度を確かめられるように）"""
        if self._beat is None:
            self._beat = asyncio.create_task(self._heartbeat())

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT)
            self._send()

    def stop(self) -> None:
        if self._beat is not None:
            self._beat.cancel()
            self._beat = None
