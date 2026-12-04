"""シエルの新しい判断ループ（docs/project/system-redesign-ja.md の段2）。文字だけで、世界API（docs/games/world-api-ja.md）を道具にして遊ぶ。

- 1回の推論で「今すること」を一つと、博士へ話す言葉を決める。ゲームの種類で分岐しない。ゲームの知識は世界の説明書（/docs）から読む。
- 動く操作は世界の側で終わるまで走り、ループは推論せずに出来事を待つ（体の中でLLMがもう一度考える2重のループをやめる）。
- 待っている間に博士の言葉が来たら、待ちを切ってすぐ次を決める。操作は世界の側で走り続け、止めるかどうかもシエルが決める。
- 声・記憶・自分から遊ぶことは段3・段4で足す。ここは博士の頼みを受けて世界で動くところまで。
"""
import asyncio
import json
import time

import httpx
import jsonschema

import models

ROLE = 'mind'
PREDICATES = ['inventory_at_least', 'near_position', 'near_player', 'block_at', 'height_at_least', 'health_at_least']
OUTCOMES = ['done', 'cannot', 'waiting_owner']
# 世界の出来事のうち、動く操作の待ちを切るもの（それ以外は次の決定のときにまとめて渡す）
WAKE = {'died', 'owner_died', 'disconnected'}
MAX_HISTORY = 40

ARG = {'anyOf': [{'type': 'string'}, {'type': 'number'}, {'type': 'boolean'}]}


def make_schema(actions):
    """決定の形。動く・調べる操作の名前は、世界が出す一覧（/actions）から閉じた選択肢にする。"""
    names = sorted({a['name'] for a in actions}) or ['none']
    return {
        'type': 'object',
        'properties': {
            'do': {'anyOf': [
                {'type': 'object', 'properties': {'kind': {'const': 'act'}, 'action': {'enum': names},
                                                  'args': {'type': 'array', 'items': ARG}},
                 'required': ['kind', 'action', 'args'], 'additionalProperties': False},
                {'type': 'object', 'properties': {'kind': {'const': 'check'}, 'predicate': {'enum': PREDICATES},
                                                  'args': {'type': 'string'}},
                 'required': ['kind', 'predicate', 'args'], 'additionalProperties': False},
                {'type': 'object', 'properties': {'kind': {'const': 'stop'}},
                 'required': ['kind'], 'additionalProperties': False},
                {'type': 'object', 'properties': {'kind': {'const': 'wait'}, 'seconds': {'type': 'integer'}},
                 'required': ['kind', 'seconds'], 'additionalProperties': False},
                {'type': 'object', 'properties': {'kind': {'const': 'end'}, 'outcome': {'enum': OUTCOMES}},
                 'required': ['kind', 'outcome'], 'additionalProperties': False},
            ]},
            'say': {'type': 'string'},
        },
        'required': ['do', 'say'],
        'additionalProperties': False,
    }


def _strict(schema):
    """OpenAI の strict 形式（const は enum に）。ローカルにも同じ形を渡す。"""
    if isinstance(schema, dict):
        out = {k: _strict(v) for k, v in schema.items()}
        if 'const' in out:
            out['type'], out['enum'] = 'string', [out.pop('const')]
        if 'enum' in out and 'type' not in out:
            out['type'] = 'string'
        return out
    if isinstance(schema, list):
        return [_strict(v) for v in schema]
    return schema


def response_format(schema):
    return {'type': 'json_schema', 'json_schema': {'name': 'world_decision', 'schema': _strict(schema), 'strict': True}}


def decode_do(d, schema):
    jsonschema.validate(d, schema['properties']['do'])
    if d['kind'] == 'check':
        args = json.loads(d['args'] or '{}')
        if not isinstance(args, dict):
            raise ValueError('check args must be an object')
        d['args'] = args
    if d['kind'] == 'wait' and not 1 <= d['seconds'] <= 60:
        raise ValueError('wait seconds out of range')
    return d


def decode(text, schema):
    value = json.loads(text or '')
    jsonschema.validate(value, schema)
    decode_do(value['do'], schema)
    return value


def early_do(text, schema):
    """生成の途中で、`do` が書き終わっていればそれを返す（`say` は後ろに続く）。"""
    at = text.find('"say"')
    if at < 0:
        return None
    prefix = text[:at].rstrip()
    if prefix.endswith(','):
        prefix = prefix[:-1]
    try:
        return decode_do(json.loads(prefix + '}')['do'], schema)
    except (ValueError, KeyError, TypeError, jsonschema.ValidationError):
        return None


def command_text(d):
    return f"{d['action']}({', '.join(json.dumps(a, ensure_ascii=False) for a in d['args'])})"


class WorldClient:
    """世界APIの呼び手。ゲームによらず同じ。"""

    def __init__(self, url, *, join_key=None):
        self.url = url.rstrip('/')
        self.join_key = join_key
        self.token = None
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(40, connect=5), trust_env=False)

    async def _call(self, method, path, body=None, timeout=None):
        auth = self.token or (self.join_key if path == '/join' else None)
        r = await self.http.request(method, self.url + path, json=body, timeout=timeout,
                                    headers={'authorization': 'Bearer ' + auth} if auth else {})
        try:
            value = r.json() if r.headers.get('content-type', '').startswith('application/json') else r.text
        except ValueError:
            value = r.text
        return r.status_code, value

    async def docs(self):
        status, text = await self._call('GET', '/docs')
        if status != 200:
            raise RuntimeError('world docs unavailable')
        return text

    async def join(self):
        status, r = await self._call('POST', '/join')
        if status != 200:
            return None
        self.token = r['token']
        return r

    async def leave(self):
        if self.token:
            await self._call('POST', '/leave')
            self.token = None

    async def observe(self):
        return (await self._call('GET', '/observe'))[1]

    async def actions(self):
        status, r = await self._call('GET', '/actions')
        if status != 200:
            raise RuntimeError('world actions unavailable')
        return r['actions']

    async def act(self, action, args):
        return await self._call('POST', '/act', {'action': action, 'args': args})

    async def stop(self):
        return await self._call('POST', '/stop')

    async def check(self, predicate, args):
        return await self._call('POST', '/check', {'predicate': predicate, 'args': args})

    async def events(self, after, wait_ms=0):
        status, r = await self._call('GET', f'/events?after={after}&wait_ms={wait_ms}', timeout=wait_ms / 1000 + 10)
        if status != 200:
            raise RuntimeError('world events unavailable')
        return r

    async def close(self):
        await self.http.aclose()


def describe(seen):
    """観測を短い事実の文にする（JSONの記録のまま渡さない）。"""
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
    blocks = seen.get('blocks') or {}
    if blocks:
        names = list(blocks)[:20] if isinstance(blocks, dict) else list(blocks)[:20]
        lines.append('近くのブロック：' + '、'.join(map(str, names)) + '。')
    if seen.get('night'):
        lines.append('今は夜。')
    return '\n'.join(lines)


def event_fact(e, owner):
    kind = e.get('kind')
    if kind == 'action_done':
        out = e.get('output') or ''
        state = '終わった' if e.get('ok') else f"止まった（{e.get('reason') or '失敗'}）"
        return f"操作 #{e['action_id']} が{state}。結果：{out}".strip()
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
    return None


class WorldLoop:
    """博士の言葉と世界の出来事を受けて、世界で動き、話す。

    on_say(text)：話す言葉（声へは段3でつなぐ）。trace(kind, **data)：記録（ベンチマーク用）。
    """

    def __init__(self, world, instructions, *, client=None, on_say=None, trace=None, max_steps=30, clock=time.monotonic):
        self.world = world
        self.instructions = instructions
        self.client = client
        self.on_say = on_say or (lambda text: None)
        self.trace = trace or (lambda kind, **data: None)
        self.max_steps = max_steps
        self.clock = clock
        self.system = None
        self.owner = None
        self.history = []
        self.inbox = []           # 博士の言葉
        self.notes = []           # 次の決定へ渡す事実
        self.cursor = 0
        self.running = None       # 走っている動く操作の action_id
        self.commands = {}        # action_id → 操作の文
        self.heard = asyncio.Event()
        self.last_stop = None     # (時刻, 止まったか)
        self.last_end = None      # (時刻, outcome)
        self._rest = None         # 前の決定の、話す言葉の生成
        self.steps = 0

    async def open(self):
        joined = await self.world.join()
        if not joined:
            raise RuntimeError('world_busy')
        self.owner = joined.get('owner')
        docs = await self.world.docs()
        self.system = self.instructions.replace('{docs}', docs)
        self.schema = make_schema(await self.world.actions())
        self.format = response_format(self.schema)
        self.trace('world_joined', world=joined.get('world'))

    async def prepare(self):
        """固定の指示（人格と説明書）を推論サーバーに先に読ませる。依頼の時計が動く前に1回だけ。"""
        client = self.client or models.client_for(ROLE, models.create_client(ROLE))
        started = time.monotonic()
        await client.chat.completions.create(**models.options(
            ROLE, model=models.model(ROLE), max_tokens=1,
            messages=[{'role': 'system', 'content': self.system}, {'role': 'user', 'content': 'SYSTEM: 準備'}]))
        self.trace('model_prepare', seconds=round(time.monotonic() - started, 3))

    def hear(self, text):
        """博士の言葉。待っている操作より先に扱う。"""
        self.inbox.append(text)
        self.heard.set()

    async def _drain(self, wait_ms=0):
        r = await self.world.events(self.cursor, wait_ms)
        for e in r['events']:
            self.trace('world_event', event=e)
            if e.get('kind') == 'chat' and e.get('owner'):
                self.inbox.append(e.get('text') or '')
                continue
            if e.get('kind') == 'action_done' and e.get('action_id') == self.running:
                self.running = None
            fact = event_fact(e, self.owner)
            if fact:
                self.notes.append(fact)
        self.cursor = r['next']
        return r['events']

    async def _wait(self, until, seconds=None):
        """until(events) が真になるか、博士の言葉か、期限まで。推論はしない。"""
        deadline = None if seconds is None else self.clock() + seconds
        while True:
            if self.inbox:
                return 'heard'
            left = None if deadline is None else deadline - self.clock()
            if left is not None and left <= 0:
                return 'timeout'
            self.heard.clear()
            poll = asyncio.ensure_future(self._drain(int(min(15, left if left is not None else 15) * 1000)))
            woke = asyncio.ensure_future(self.heard.wait())
            try:
                done, _ = await asyncio.wait({poll, woke}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                # Also when the loop itself is cancelled: leave no request running unread.
                woke.cancel()
                if not poll.done():
                    poll.cancel()
                    await asyncio.gather(poll, return_exceptions=True)
            if poll not in done:
                return 'heard'
            events = poll.result()
            if until(events) or any(e.get('kind') in WAKE for e in events):
                return 'event'

    def _message(self, seen):
        parts = []
        if self.notes:
            parts.append('SYSTEM: ' + '\n'.join(self.notes))
            self.notes = []
        parts.append('SYSTEM: ' + describe(seen))
        if self.running is not None:
            parts.append(f'SYSTEM: 操作 #{self.running}（{self.commands.get(self.running, "")}）はまだ動いている。止めるときは stop。')
        for text in self.inbox:
            parts.append('博士：' + text)
        self.inbox = []
        return '\n\n'.join(parts)

    async def _decide(self, message):
        """決める。`do` が書けた時点で返し、話す言葉は続きの生成を待つ rest で受け取る。"""
        if self._rest is not None:
            await asyncio.gather(self._rest, return_exceptions=True)   # 前の返事を履歴へ入れ終える
        self.history.append({'role': 'user', 'content': message})
        self.history = self.history[-MAX_HISTORY:]
        while self.history and self.history[0]['role'] != 'user':
            self.history.pop(0)
        messages = [{'role': 'system', 'content': self.system}, *self.history]
        client = self.client or models.client_for(ROLE, models.create_client(ROLE))
        started = time.monotonic()
        self.trace('model_request', role=ROLE, model=models.model(ROLE))
        stream = await client.chat.completions.create(**models.options(
            ROLE, model=models.model(ROLE), messages=messages, response_format=self.format,
            max_tokens=400, temperature=0.2, stream=True, stream_options={'include_usage': True}))
        ready = asyncio.get_running_loop().create_future()

        async def consume():
            text, usage = '', None
            try:
                async for chunk in stream:
                    if getattr(chunk, 'usage', None) is not None:
                        usage = chunk.usage
                    if chunk.choices and chunk.choices[0].delta.content:
                        text += chunk.choices[0].delta.content
                        if not ready.done() and (d := early_do(text, self.schema)) is not None:
                            self.trace('model_do', seconds=round(time.monotonic() - started, 3))
                            ready.set_result(d)
            finally:
                await stream.close()
            models.record(ROLE, models.model(ROLE), usage)
            self.trace('model_response', seconds=round(time.monotonic() - started, 3))
            self.history.append({'role': 'assistant', 'content': text})
            try:
                decision = decode(text, self.schema)
            except (ValueError, jsonschema.ValidationError):
                self.notes.append('決定の形が読めなかった。決まった形で一つ書き直す。')
                if not ready.done():
                    ready.set_result(None)
                return ''
            if not ready.done():
                ready.set_result(decision['do'])
            return decision['say']

        rest = self._rest = asyncio.create_task(consume())
        await asyncio.wait({ready, rest}, return_when=asyncio.FIRST_COMPLETED)
        if not ready.done():
            rest.result()   # the stream failed before `do`: raise it
        return ready.result(), rest

    async def _speak(self, rest):
        say = await rest
        if say and say.strip():
            self.trace('say', text=say)
            self.on_say(say)

    async def _do(self, d):
        kind = d['kind']
        if kind == 'act':
            command = command_text(d)
            status, r = await self.world.act(d['action'], d['args'])
            if status not in (200, 202):
                self.trace('world_refused', command=command, result=r)
                self.notes.append(f"操作 {command} は受け付けられなかった：{r.get('error') if isinstance(r, dict) else r} {r.get('detail', '') if isinstance(r, dict) else ''}".strip())
                return
            if r.get('query'):
                self.trace('world_query', command=command)
                self.notes.append(f"{command} の答え：{r.get('output')}")
                return
            self.trace('world_act', command=command, action_id=r['action_id'])
            self.commands[r['action_id']] = command
            self.running = r['action_id']
            action = r['action_id']
            await self._wait(lambda events: any(e.get('kind') == 'action_done' and e.get('action_id') == action for e in events))
        elif kind == 'check':
            status, r = await self.world.check(d['predicate'], d['args'])
            self.trace('world_check', result=r)
            if status != 200:
                self.notes.append(f"確かめられなかった：{r.get('error') if isinstance(r, dict) else r}")
            else:
                result = {True: '正しい', False: '違う', 'unknown': '分からない'}.get(r['result'], r['result'])
                self.notes.append(f"確かめた（{r['predicate']}）：{result}。見えたこと：{json.dumps(r.get('observed'), ensure_ascii=False)}")
        elif kind == 'stop':
            status, r = await self.world.stop()
            stopped = status == 200 and r.get('stopped')
            self.last_stop = (time.time(), bool(stopped))
            self.trace('world_stop', result=r)
            self.running = None
            await self._drain()
            self.notes.append('体は止まった。' if stopped else '体を止められなかった。')
        elif kind == 'wait':
            await self._wait(lambda events: False, d['seconds'])

    async def run(self):
        """博士の言葉か出来事が来るたびに決める。end を選んだら、次の言葉まで返る。"""
        while self.steps < self.max_steps:
            if not self.inbox and not self.notes and self.running is None and self.last_end is not None:
                return self.last_end[1]
            seen = await self.world.observe()
            d, rest = await self._decide(self._message(seen))
            self.steps += 1
            if d is None:
                await rest
                continue
            self.trace('decision', do=d)
            if d['kind'] == 'end':
                await self._speak(rest)
                self.last_end = (time.time(), d['outcome'])
                if self.running is not None:
                    # 動いている操作（ついて行くなど）は世界の側で続く。次は博士の言葉か、その終わりで起きる
                    action = self.running
                    await self._wait(lambda events: any(e.get('kind') == 'action_done' and e.get('action_id') == action for e in events))
                    continue
                if not self.inbox:
                    return d['outcome']
                continue
            self.last_end = None
            # 体は、話す言葉を書き終えるのを待たずに動く
            speaking = asyncio.create_task(self._speak(rest))
            try:
                await self._do(d)
            finally:
                await speaking
            if d['kind'] == 'stop':
                # 止まったら、博士の次の言葉まで待つ（止まった知らせは、そのとき一緒に渡す）
                return 'stopped'
        return 'step_budget'

    async def wait_for_owner(self):
        """end のあと、博士の次の言葉か世界の出来事まで推論せずに待つ。"""
        await self._wait(lambda events: any(e.get('kind') in WAKE for e in events))

    async def close(self):
        try:
            await self.world.stop()
            await self.world.leave()
        finally:
            await self.world.close()
