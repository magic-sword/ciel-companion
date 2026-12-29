"""ゲーム中の博士の声を、段2の判断ループ（world_loop.py）へ渡す（docs/project/system-redesign-ja.md の段3）。

game_decision.GameDecision と同じ受け口（supported・handle・consider・on_transcribed・on_user_state・close）を持ち、
世界API（CIEL_WORLD_URL）があるときは agent.py がこちらを使う。

- 博士の言葉は判断ループの入口へ入れる。ループは1回の推論で、話す言葉と世界ですることを決める。
- その言葉への最初の決定の `say` を、この返事として声にする（handle が返す）。
- 操作が終わったあとの決定など、博士の言葉に結び付かない `say` は、決まった文として口（mouth.py）から話す。
- 「止まって」だけの言葉は、推論を待たずに体を止める（game_decision.STOP と同じ言葉）。
- 頼みが済んだら振り返って作業場を書き直す（段4）。博士の言葉が来たら振り返りをやめて、博士を先にする。
- CIEL_WORLD_PLAY=1 なら、博士の言葉が CIEL_PLAY_IDLE_SECONDS 無い間、自分から遊ぶ。1日（日本時間）の決定の数は
  CIEL_PLAY_DAILY_DECISIONS まで。0 は上限なしで、判断ループがローカルのモデルのときだけ使える（料金がかからない）。
- 今の様子（決めている・動いている・振り返っている など）は world_view.py がアプリへ送る（world.state）。
"""
import asyncio
import logging
import os
from datetime import datetime

import debug_log
import models
from game_decision import STOP
from jst import JST
from world_loop import WorldClient, WorldLoop

log = logging.getLogger('ciel-agent.world_voice')

FIRST_SAY_SECONDS = 30.0   # 博士の言葉への最初の決定を待つ上限（その後の言葉は口から話す）


def world_url() -> str:
    return os.environ.get('CIEL_WORLD_URL', '').strip()


def play_settings() -> tuple[bool, float, int]:
    """（自分から遊ぶか、遊び出すまでの静かな秒数、1日の決定の上限）"""
    on = os.environ.get('CIEL_WORLD_PLAY', '0').strip() == '1'
    idle = float(os.environ.get('CIEL_PLAY_IDLE_SECONDS', '60') or 60)
    limit = int(os.environ.get('CIEL_PLAY_DAILY_DECISIONS', '0') or 0)
    return on, idle, limit


class WorldVoice:
    def __init__(self, url: str, instructions: str, mouth, *, join_key: str | None = None,
                 world=None, client=None, reflect_note: str = '', play_note: str = '', on_memory=None,
                 play: tuple[bool, float, int] | None = None, learn: bool = True, view=None,
                 play_style='baseline', play_instructions='') -> None:
        self.world = world or WorldClient(url, join_key=join_key)
        self.mouth = mouth
        self.view = view   # world_view.WorldView（アプリへ今の様子を送る。無ければ送らない）
        self._loop_options = dict(instructions=instructions, client=client, on_say=self._said, trace=self._trace,
                                  play_style=play_style, play_instructions=play_instructions,
                                  learn=learn, reflect_note=reflect_note, play_note=play_note, on_memory=on_memory)
        self.loop = WorldLoop(self.world, **self._loop_options)
        self._changing = asyncio.Lock()
        self._resting = False
        self.play_on, self.play_idle, self.play_limit = play if play is not None else play_settings()
        self.played: dict[str, int] = {}   # 日付 → 遊びの決定の数
        self.ready = False
        self._runner: asyncio.Task | None = None
        self._reply: asyncio.Future | None = None
        self._items: dict[str, str | None] = {}
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> bool:
        """世界に入り、固定の指示を推論サーバーに読ませておく。入れなければ False（ゲームなしで会話を続ける）"""
        try:
            await self.loop.open()
        except Exception as e:
            log.warning('世界に入れない：%s', type(e).__name__)
            if getattr(self.world, 'token', None):
                try:
                    await self.world.leave()
                except Exception:
                    log.warning('参加に失敗した世界の退出を確認できない')
            await self.world.close()
            if self.view is not None:
                self.view.failed()
            return False
        self.ready = True
        if self.view is not None:
            self.view.start()
        if models.is_local('mind'):
            self._spawn(self._prepare())
        if self._may_play():
            self._runner = self._spawn(self._run())
        return True

    async def _prepare(self):
        try:
            await self.loop.prepare()
        except Exception as e:
            log.info('判断ループの準備の推論に失敗：%s', type(e).__name__)

    def supported(self) -> bool:
        return self.ready

    def speech_terms(self) -> tuple[str, ...]:
        return getattr(self.world, 'speech_terms', ()) if self.ready else ()

    def _trace(self, kind, **data):
        debug_log.record('world_loop', step=kind, **{k: v for k, v in data.items() if k != 'text'})
        if self.view is not None:
            self.view.on_trace(kind, data)

    def _spawn(self, coro):
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    # ---- 話す ----

    def _said(self, text: str) -> None:
        if self._reply is not None and not self._reply.done():
            self._reply.set_result(text)
            return
        if self.mouth is not None:
            self.mouth.say('game', text=text)

    # ---- 博士の言葉 ----

    async def handle(self, item, messages=(), tools=(), note: str = '') -> str | None:
        """博士の言葉を判断ループへ渡し、最初の決定の話す言葉を返す（話すことがなければ空）"""
        if not self.ready:
            return None
        if item.id in self._items:
            return self._items[item.id]
        text = (item.text_content or '').strip()
        if not text:
            return None
        reply = self._reply = asyncio.get_running_loop().create_future()
        if self.view is not None:
            self.view.heard()
        self.loop.hear(text)
        if self._runner is None or self._runner.done():
            self._runner = self._spawn(self._run())
        runner = self._runner
        try:
            done, _ = await asyncio.wait({reply, runner}, timeout=FIRST_SAY_SECONDS,
                                         return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not reply.done():
                reply.cancel()
            self._reply = None
        say = reply.result() if reply in done and not reply.cancelled() else ''
        self._items[item.id] = say
        while len(self._items) > 64:
            del self._items[next(iter(self._items))]
        return say

    async def _run(self):
        """博士の言葉と、走っている操作の出来事が尽きるまで決め続ける。区切りで振り返り、
        遊んでよければ、静かな間は自分から遊ぶ。遊べなければ次の言葉まで休む"""
        try:
            outcome = None
            while True:
                if not self.loop.inbox:
                    outcome = await self._play_or_rest()
                    if outcome is None:
                        if self.view is not None:
                            self.view.rest()
                        return 'idle'
                else:
                    outcome = await self.loop.run()
                debug_log.record('world_loop', step='idle', outcome=outcome)
                if self.loop.inbox:
                    continue
                await self._reflect()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('判断ループが止まった')
            if self.view is not None:
                self.view.failed()
            return 'error'

    async def _reflect(self):
        """振り返る。途中で博士の言葉が来たら、振り返りをやめて博士を先にする（履歴は次の区切りまで残る）"""
        if self.loop.inbox:
            return
        self.loop.heard.clear()
        task = asyncio.ensure_future(self.loop.reflect())
        heard = asyncio.ensure_future(self.loop.heard.wait())
        try:
            done, _ = await asyncio.wait({task, heard}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            heard.cancel()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                debug_log.record('world_loop', step='reflect_deferred')
        if task in done and task.exception() is not None:
            log.warning('振り返りに失敗：%s', type(task.exception()).__name__)

    def _may_play(self) -> bool:
        if not self.play_on:
            return False
        if self.play_limit <= 0:
            return models.is_local('mind')
        return self.played.get(datetime.now(JST).strftime('%Y-%m-%d'), 0) < self.play_limit

    async def _play_or_rest(self):
        """博士の言葉を静かな間だけ待ち、来なければ一回遊ぶ。遊べないなら None（次の言葉まで休む）"""
        if not self._may_play():
            return None
        self.loop.heard.clear()
        if not self.loop.inbox:
            self._resting = True
            try:
                await asyncio.wait_for(self.loop.heard.wait(), self.play_idle)
            except TimeoutError:
                pass
            finally:
                self._resting = False
        if self.loop.inbox:
            return await self.loop.run()
        outcome = await self.loop.play()
        day = datetime.now(JST).strftime('%Y-%m-%d')
        self.played = {day: self.played.get(day, 0) + self.loop.steps}
        debug_log.record('world_loop', step='played', outcome=outcome, decisions=self.loop.steps)
        return outcome

    async def consider(self, messages, tools, instructions, game=None) -> dict:
        """体の作業の終わり（game_env の作業）は、世界APIでは起きない。操作の終わりは判断ループが自分で受け取る"""
        return {'status': 'skip', 'acted': False, 'say': ''}

    def on_transcribed(self, event, owner=True):
        """「止まって」だけの言葉は、推論を待たずに体を止める（その言葉は、そのあと判断ループにも届く）"""
        if not self.ready or not owner or not getattr(event, 'is_final', False):
            return
        if STOP.fullmatch((event.transcript or '').strip()):
            self._spawn(self._stop_now())

    async def _stop_now(self):
        try:
            status, r = await self.world.stop()
            debug_log.record('world_loop', step='fast_stop', stopped=bool(status == 200 and r.get('stopped')))
        except Exception as e:
            log.warning('体を止められない：%s', type(e).__name__)

    def on_user_state(self, event):
        pass

    async def _cancel_tasks(self):
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._runner = None

    async def switch_world(self, url: str, *, join_key=None) -> bool:
        """Trusted host only. Switch between activities, never during an owner request."""
        async with self._changing:
            if (not self.ready or self._reply or self.loop.inbox or
                    (self._runner and not self._runner.done() and not self._resting) or
                    (self.loop.last_end and self.loop.last_end[1] == 'waiting_owner')):
                return False
            self.ready = False
            await self._cancel_tasks()
            try:
                status, state = await self.world.stop()
                if status != 200 or state.get('stopped') is not True or state.get('blocked'):
                    raise RuntimeError('world stop unconfirmed')
                await self.world.leave()
            except Exception as exc:
                log.warning('世界の切替を保留：%s', type(exc).__name__)
                self.ready = True
                return False
            if self.view is not None:
                self.view.left()
            await self.world.close()
            self._items.clear()
            self.world = WorldClient(url, join_key=join_key)
            self.loop = WorldLoop(self.world, **self._loop_options)
            return await self.start()

    async def close(self):
        async with self._changing:
            joined, self.ready = self.ready, False
            if self.view is not None:
                self.view.left()
            await self._cancel_tasks()
            if joined:
                try:
                    await self.loop.close()
                except Exception as e:
                    log.info('世界から出られない：%s', type(e).__name__)
            else:
                await self.world.close()
