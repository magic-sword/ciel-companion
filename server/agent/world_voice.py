"""ゲーム中の博士の声を、段2の判断ループ（world_loop.py）へ渡す（docs/project/system-redesign-ja.md の段3）。

game_decision.GameDecision と同じ受け口（supported・handle・consider・on_transcribed・on_user_state・close）を持ち、
世界API（CIEL_WORLD_URL）があるときは agent.py がこちらを使う。

- 博士の言葉は判断ループの入口へ入れる。ループは1回の推論で、話す言葉と世界ですることを決める。
- その言葉への最初の決定の `say` を、この返事として声にする（handle が返す）。
- 操作が終わったあとの決定など、博士の言葉に結び付かない `say` は、決まった文として口（mouth.py）から話す。
- 「止まって」だけの言葉は、推論を待たずに体を止める（game_decision.STOP と同じ言葉）。
"""
import asyncio
import logging
import os

import debug_log
import models
from game_decision import STOP
from world_loop import WorldClient, WorldLoop

log = logging.getLogger('ciel-agent.world_voice')

FIRST_SAY_SECONDS = 30.0   # 博士の言葉への最初の決定を待つ上限（その後の言葉は口から話す）


def world_url() -> str:
    return os.environ.get('CIEL_WORLD_URL', '').strip()


class WorldVoice:
    def __init__(self, url: str, instructions: str, mouth, *, join_key: str | None = None,
                 world=None, client=None) -> None:
        self.world = world or WorldClient(url, join_key=join_key)
        self.mouth = mouth
        self.loop = WorldLoop(self.world, instructions, client=client, on_say=self._said, trace=self._trace)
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
            await self.world.close()
            return False
        self.ready = True
        if models.is_local('mind'):
            self._spawn(self._prepare())
        return True

    async def _prepare(self):
        try:
            await self.loop.prepare()
        except Exception as e:
            log.info('判断ループの準備の推論に失敗：%s', type(e).__name__)

    def supported(self) -> bool:
        return self.ready

    def _trace(self, kind, **data):
        debug_log.record('world_loop', step=kind, **{k: v for k, v in data.items() if k != 'text'})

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
        if item.id in self._items:
            return self._items[item.id]
        text = (item.text_content or '').strip()
        if not text:
            return None
        reply = self._reply = asyncio.get_running_loop().create_future()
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
        """博士の言葉と、走っている操作の出来事が尽きるまで決め続ける。止まったら、次の言葉まで休む"""
        try:
            while True:
                outcome = await self.loop.run()
                debug_log.record('world_loop', step='idle', outcome=outcome)
                if not self.loop.inbox:
                    return outcome
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('判断ループが止まった')
            return 'error'

    async def consider(self, messages, tools, instructions, game=None) -> dict:
        """体の作業の終わり（game_env の作業）は、世界APIでは起きない。操作の終わりは判断ループが自分で受け取る"""
        return {'status': 'skip', 'acted': False, 'say': ''}

    def on_transcribed(self, event, owner=True):
        """「止まって」だけの言葉は、推論を待たずに体を止める（その言葉は、そのあと判断ループにも届く）"""
        if not owner or not getattr(event, 'is_final', False):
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

    async def close(self):
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.ready:
            try:
                await self.loop.close()
            except Exception as e:
                log.info('世界から出られない：%s', type(e).__name__)
        else:
            await self.world.close()
