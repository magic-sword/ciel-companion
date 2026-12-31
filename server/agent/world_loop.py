"""シエルの新しい判断ループ（docs/project/system-redesign-ja.md の段2）。文字だけで、世界API（docs/games/world-api-ja.md）を道具にして遊ぶ。

- 1回の推論で「今すること」を一つと、博士へ話す言葉を決める。ゲームの種類で分岐しない。ゲームの知識は世界の説明書（/docs）から読む。
- 動く操作は世界の側で終わるまで走り、ループは推論せずに出来事を待つ（体の中でLLMがもう一度考える2重のループをやめる）。
- 待っている間に博士の言葉が来たら、待ちを切ってすぐ次を決める。操作は世界の側で走り続け、止めるかどうかもシエルが決める。
- 区切り（頼みが済んだ・止めた・遊びの一回が終わった）で振り返り、作業場（world_workspace.py）を書き直して、
  会話の履歴を捨てて作業場から始め直す（段4）。博士の頼みが無い間は、自分から遊ぶ（play）。
- 技は自分で書くスクリプト。うまくできないと気づいたら `write_skill` で書き、`skill` で動かし、失敗したら
  `read_skill` で読んで直す。スクリプトは世界の側の隔離された所で動く（世界の説明書の「技のスクリプト」）。
"""
import asyncio
from collections import deque
import json
import time

import httpx
import jsonschema

import models
import speech_vocabulary
import world_workspace
from world_play import PlayPolicy
from world_facts import decision_evidence, describe, describe_example, event_fact, skill_example

ROLE = 'mind'
PREDICATES = ['inventory_at_least', 'near_position', 'near_player', 'block_at', 'height_at_least', 'health_at_least']
OUTCOMES = ['done', 'cannot', 'waiting_owner']
# 世界の出来事のうち、動く操作の待ちを切るもの（それ以外は次の決定のときにまとめて渡す）
WAKE = {'died', 'owner_died', 'disconnected'}
MAX_HISTORY = 40

ARG = {'anyOf': [{'type': 'string'}, {'type': 'number'}, {'type': 'boolean'}]}


def check_options(checks, forms):
    """Use only the primitive fields declared by the game. Older worlds send names alone."""
    if not isinstance(forms, dict) or not forms.keys() <= set(checks):
        raise ValueError('Invalid world check arguments')

    def option(names, args):
        return {'type': 'object', 'properties': {
            'kind': {'const': 'check'}, 'predicate': {'enum': names}, 'args': args},
            'required': ['kind', 'predicate', 'args'], 'additionalProperties': False}

    legacy = [name for name in checks if name not in forms]
    options = [option(legacy, {'type': 'string'})] if legacy else []
    for name, variants in forms.items():
        if not isinstance(variants, list) or not variants:
            raise ValueError('Invalid world check variants')
        for fields in variants:
            if not isinstance(fields, dict) or any(
                    not isinstance(k, str) or not k.strip() or v not in ('string', 'integer', 'number', 'boolean')
                    for k, v in fields.items()):
                raise ValueError('Invalid world check fields')
            options.append(option([name], {'type': 'object', 'additionalProperties': False,
                                           'properties': {k: {'type': v} for k, v in fields.items()},
                                           'required': list(fields)}))
    return options


def make_schema(actions, skills=(), coding=True, predicates=None, editable=None, check_args=None):
    """決定の形。動く・調べる操作の名前は、世界が出す一覧（/actions）から閉じた選択肢にする。
    作業場に技があれば、技を動かす `skill`・中身を読む `read_skill` を足す。coding なら技を書く `write_skill` も。"""
    names = sorted({a['name'] for a in actions}) or ['none']
    checks = PREDICATES if predicates is None else predicates
    check = check_options(checks, {} if check_args is None else check_args)
    known = sorted(set(skills))
    skill = ([{'type': 'object', 'properties': {'kind': {'const': 'skill'}, 'name': {'enum': known},
                                                'args': {'type': 'string'}},
               'required': ['kind', 'name', 'args'], 'additionalProperties': False},
              {'type': 'object', 'properties': {'kind': {'const': 'read_skill'}, 'name': {'enum': known}},
               'required': ['kind', 'name'], 'additionalProperties': False}] if known else [])
    if coding and editable in known:
        span = {'type': 'object', 'properties': {
            'start': {'type': 'integer'}, 'end': {'type': 'integer'}, 'code': {'type': 'string'}},
            'required': ['start', 'end', 'code'], 'additionalProperties': False}
        skill.append({'type': 'object', 'properties': {
            'kind': {'const': 'edit_skill'}, 'name': {'enum': [editable]},
            'edits': {'type': 'array', 'items': span}},
            'required': ['kind', 'name', 'edits'], 'additionalProperties': False})
    if coding:
        skill.append({'type': 'object', 'properties': {
            'kind': {'const': 'write_skill'}, 'name': {'type': 'string'}, 'when': {'type': 'string'},
            'args': {'type': 'array', 'items': {'type': 'string'}}, 'code': {'type': 'string'}},
            'required': ['kind', 'name', 'when', 'args', 'code'], 'additionalProperties': False})
    return {
        'type': 'object',
        'properties': {
            'do': {'anyOf': [
                {'type': 'object', 'properties': {'kind': {'const': 'act'}, 'action': {'enum': names},
                                                  'args': {'type': 'array', 'items': ARG}},
                 'required': ['kind', 'action', 'args'], 'additionalProperties': False},
                *check,
                {'type': 'object', 'properties': {'kind': {'const': 'stop'}},
                 'required': ['kind'], 'additionalProperties': False},
                {'type': 'object', 'properties': {'kind': {'const': 'wait'}, 'seconds': {'type': 'integer'}},
                 'required': ['kind', 'seconds'], 'additionalProperties': False},
                {'type': 'object', 'properties': {'kind': {'const': 'end'}, 'outcome': {'enum': OUTCOMES}},
                 'required': ['kind', 'outcome'], 'additionalProperties': False},
                *skill,
            ]},
            'say': {'type': 'string'},
        },
        'required': ['do', 'say'],
        'additionalProperties': False,
    }


def _strict(schema):
    """OpenAI の strict 形式（const は enum に）。ローカルにも同じ形を渡す。"""
    if isinstance(schema, dict):
        # Field names supplied by games can themselves be schema keywords.
        out = {k: ({name: _strict(field) for name, field in v.items()} if k == 'properties'
                   else _strict(v)) for k, v in schema.items()}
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
    if d['kind'] == 'check' and isinstance(d['args'], str):
        args = json.loads(d['args'] or '{}')
        if not isinstance(args, dict):
            raise ValueError('check args must be an object')
        d['args'] = args
    if d['kind'] == 'skill':
        args = json.loads(d['args'] or '{}')
        if not isinstance(args, dict):
            raise ValueError('skill args must be an object')
        d['args'] = args
    if d['kind'] == 'wait' and not 1 <= d['seconds'] <= 60:
        raise ValueError('wait seconds out of range')
    return d


def decode(text, schema):
    value = json.loads(text or '')
    jsonschema.validate(value, schema)
    decode_do(value['do'], schema)
    return value


def invalid_decision(text, schema, error):
    """Record only a declared operation type, never generated text or arguments."""
    try:
        value = json.loads(text)
    except ValueError:
        return dict(reason='json', operation=None)
    do = value.get('do') if isinstance(value, dict) else None
    kind = do.get('kind') if isinstance(do, dict) else None
    known = [v['properties']['kind']['const'] for v in schema['properties']['do']['anyOf']]
    reason = 'schema' if isinstance(error, jsonschema.ValidationError) else 'arguments'
    return dict(reason=reason, operation=kind if kind in known else None)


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


def world_instructions(text, features):
    """Select local prompt lines before inserting game-provided docs and observations."""
    lines = []
    for line in text.split('\n'):
        if line.startswith('[world:'):
            flag, _, line = line[7:].partition('] ')
            if flag.removeprefix('!') not in features:
                raise ValueError('Unknown world prompt feature')
            if features[flag.removeprefix('!')] == flag.startswith('!'):
                continue
        lines.append(line)
    return '\n'.join(lines)


class WorldClient:
    """世界APIの呼び手。ゲームによらず同じ。"""

    def __init__(self, url, *, join_key=None, exclude_direct=(), diagnostics=None, craft_items=False):
        self.diagnostics = diagnostics
        self.exclude_direct = tuple(exclude_direct)
        self.craft_items = craft_items
        self.url = url.rstrip('/')
        self.join_key = join_key
        self.token = None
        self.predicates = None
        self.check_args = {}
        self.speech_terms = ()
        self.capabilities = None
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

    async def join(self, exclude=()):
        options = {'exclude': list(exclude)} if exclude else {}
        if self.diagnostics:
            options['diagnostics'] = self.diagnostics
        if self.craft_items:
            options['craft_items'] = True
        if self.exclude_direct:
            options['exclude_direct'] = list(self.exclude_direct)
        status, r = await self._call('POST', '/join', options or None)
        if status != 200:
            return None
        self.token = r['token']
        if self.craft_items and r.get('craft_items') is not True:
            await self.leave()
            raise RuntimeError('World item quantity mode unavailable')
        if self.diagnostics and r.get('diagnostics') != self.diagnostics:
            await self.leave()
            raise RuntimeError('World diagnostics unavailable')
        return r

    async def leave(self):
        if self.token:
            status, result = await self._call('POST', '/leave')
            # Legacy table adapters acknowledge a successful leave with HTTP 200 and {}.
            if status != 200 or not isinstance(result, dict) or (result and result.get('ok') is not True):
                raise RuntimeError('world leave unconfirmed')
            self.token = None
        self.predicates = self.capabilities = None
        self.check_args = {}
        self.speech_terms = ()

    async def observe(self):
        return (await self._call('GET', '/observe'))[1]

    async def actions(self):
        self.predicates = None
        self.check_args = {}
        self.speech_terms = ()
        self.capabilities = None
        status, r = await self._call('GET', '/actions')
        if status != 200:
            raise RuntimeError('world actions unavailable')
        if 'capabilities' in r:
            caps = r['capabilities']
            if not isinstance(caps, list) or not all(isinstance(c, str) and c.strip() for c in caps):
                raise ValueError('Invalid world capabilities')
            if 'skills' in caps and 'workspace' not in caps:
                raise ValueError('Skills require a workspace')
            self.capabilities = frozenset(caps)
            self.predicates = []
        # Omitted checks preserve compatibility with the Minecraft API.
        # An explicit empty list means this world offers no check operation.
        if 'checks' in r:
            checks = r['checks']
            if not isinstance(checks, list) or any(not isinstance(n, str) or not n.strip() for n in checks):
                raise ValueError('Invalid world checks')
            self.predicates = list(dict.fromkeys(checks))
        if 'check_args' in r:
            check_options(self.predicates or [], r['check_args'])
            self.check_args = r['check_args']
        self.speech_terms = speech_vocabulary.terms(r.get('speech_vocabulary')) if self.token else ()
        return r['actions']

    async def act(self, action, args, *, reuse_action_id=None):
        body = {'action': action, 'args': args}
        if reuse_action_id is not None:
            body['reuse_action_id'] = reuse_action_id
        return await self._call('POST', '/act', body)

    async def stop(self):
        return await self._call('POST', '/stop')

    async def run(self, skill, args):
        return await self._call('POST', '/run', {'skill': skill, 'args': args})

    async def check(self, predicate, args):
        return await self._call('POST', '/check', {'predicate': predicate, 'args': args})

    async def events(self, after, wait_ms=0):
        status, r = await self._call('GET', f'/events?after={after}&wait_ms={wait_ms}', timeout=wait_ms / 1000 + 10)
        if status != 200:
            raise RuntimeError('world events unavailable')
        return r

    async def workspace_list(self):
        status, result = await self._call('GET', '/workspace')
        if self.capabilities is None and status == 404:
            # Older adapters omit capability metadata. Probe an absent endpoint only once.
            self.capabilities = frozenset()
            if self.predicates is None:
                self.predicates = []
        return status, result

    async def workspace_read(self, path):
        status, r = await self._call('GET', '/workspace/' + path)
        if status != 200 or not isinstance(r, dict):
            raise RuntimeError(f'workspace read failed: {status}')
        return r

    async def workspace_write(self, path, content, base_version):
        return await self._call('PUT', '/workspace/' + path, {'content': content, 'base_version': base_version})

    async def workspace_append(self, path, records):
        return await self._call('POST', '/workspace/' + path, {'records': records})

    async def close(self):
        await self.http.aclose()


class WorldLoop:
    """博士の言葉と世界の出来事を受けて、世界で動き、話す。

    on_say(text)：話す言葉。trace(kind, **data)：記録（ベンチマーク用）。
    learn：区切りで振り返って作業場を書く（False なら読むだけ。作業場を固定して比べるとき）。
    reflect_note・play_note：振り返り・自分から遊ぶときに渡す文（persona の world_reflect・world_play）。
    on_memory(text)：振り返りで書いた、博士と話したくなる出来事（中核の思い出へ）。
    exclude：この受け持ちで使わない世界の操作（例：比べる課題で obtainItem を外す）。coding：技を書いてよいか。
    """

    def __init__(self, world, instructions, *, client=None, on_say=None, trace=None, max_steps=30, clock=time.monotonic,
                 learn=True, reflect_note='', play_note='', on_memory=None, exclude=(), coding=True,
                 play_style='baseline', play_instructions='', partial_edits=False):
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
        self.learn = learn
        self.reflect_note = reflect_note
        self.play_note = self.original_play_note = play_note
        self.policy = PlayPolicy(play_style, play_instructions)
        self.playing = False
        self.reflect_requested = True
        self.memos = []
        self.on_memory = on_memory or (lambda text: None)
        self.book = world_workspace.Workbook()
        self.actions = []
        self.docs = ''
        self.proven = set()       # この区切りで世界が true と答えた check_id
        self.evidence = []        # この区切りの check_id
        self.since_reflect = 0    # 前の振り返りからの決定の数
        self.skill_run = (None, 0)   # 続けて選んだ技（名前と引数）と回数
        self.exclude = list(exclude)
        self.coding = coding
        self.partial_edits = partial_edits
        self.edit_source = None
        self.skill_examples = deque(maxlen=12)
        self.skill_changes: dict[str, world_workspace.SkillChange] = {}
        self.running_skill = None    # 走っている技の (run_id, 名前)

    async def open(self):
        joined = await self.world.join(self.exclude)
        if not joined:
            raise RuntimeError('world_busy')
        self.skill_examples.clear()
        self.skill_changes.clear()
        self.owner = joined.get('owner')
        reusable = joined.get('reusable_actions')
        self.reusable_actions = reusable if isinstance(reusable, list) else []
        self.docs = await self.world.docs()
        self.actions = await self.world.actions()
        await self._load_workspace()
        self.trace('world_joined', world=joined.get('world'), knowledge=len(self.book.items),
                   skills=len(self.book.skills), places=len(self.book.places))

    async def _load_workspace(self):
        """作業場を読み、固定の指示と決定の形を組み直す（会話の始めと、振り返りのあと）"""
        caps = getattr(self.world, 'capabilities', None)
        has_skills = caps is None or 'skills' in caps
        try:
            if caps is None or 'workspace' in caps:
                self.book = await world_workspace.load(self.world, skills=has_skills)
            else:
                self.book = world_workspace.Workbook()
        except Exception as e:
            self.trace('workspace_unreadable', error=type(e).__name__)
            self.book = world_workspace.Workbook()
        names = {a['name'] for a in self.actions}
        self.book.skills = [s for s in self.book.skills if world_workspace.skill_name_ok(s.name, names)]
        text = world_workspace.render(self.book)
        self.has_skills = has_skills and self.book.available
        features = {
            'skills': self.has_skills, 'workspace': self.book.available,
            'checks': getattr(self.world, 'predicates', None) != [],
        }
        features['full'] = all(features.values())
        features['edits'] = self.has_skills and self.coding and self.partial_edits
        self.edit_source = None
        features['write_only'] = features['skills'] and not features['edits']
        self.play_note = world_instructions(self.original_play_note, features)
        system = world_instructions(self.instructions, features).replace('{docs}', self.docs)
        self.system = system.replace('{workspace}', text) if '{workspace}' in system else system
        self._reschema()

    def _reschema(self):
        self.schema = make_schema(self.actions, [s.name for s in self.book.skills], self.coding and self.has_skills,
                                  getattr(self.world, 'predicates', None),
                                  check_args=getattr(self.world, 'check_args', None),
                                  editable=self.edit_source[0] if self.edit_source else None)
        if self.playing:
            self.policy.extend(self.schema, self.learn and self.book.available)
        self.format = response_format(self.schema)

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
            if e.get('kind') == 'skill_done' and self.running_skill and e.get('run_id') == self.running_skill[0]:
                name = self.running_skill[1]
                change = self.skill_changes.get(name)
                if change and e.get('skill') == name and change.version == e.get('version'):
                    if e.get('ok') is True:
                        del self.skill_changes[name]
                    elif e.get('ok') is False and e.get('error_kind') == 'exception' and not e.get('cancelled'):
                        change.failed = True
                example = skill_example(e)
                if example and e.get('skill') == self.running_skill[1]:
                    self.skill_examples.append((e['skill'], e['version'], example))
                self.running_skill = None
            if e.get('in_skill') or e.get('kind') == 'skill_started':
                continue   # 技の中の操作は、技の終わりにまとめて知らせる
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
        if self.running_skill is not None:
            parts.append(f'SYSTEM: 技「{self.running_skill[1]}」はまだ動いている。止めるときは stop。')
        for text in self.inbox:
            parts.append('博士：' + text)
        self.inbox = []
        return '\n\n'.join(parts)

    async def _decide(self, message, *, reminder=''):
        """決める。`do` が書けた時点で返し、話す言葉は続きの生成を待つ rest で受け取る。"""
        if self._rest is not None:
            await asyncio.gather(self._rest, return_exceptions=True)   # 前の返事を履歴へ入れ終える
        self.history.append({'role': 'user', 'content': message})
        self.history = self.history[-MAX_HISTORY:]
        while self.history and self.history[0]['role'] != 'user':
            self.history.pop(0)
        messages = [{'role': 'system', 'content': self.system}, *self.history]
        if reminder:
            # Only the current inference sees the quote, never the saved conversation.
            messages[-1] = {'role': 'user', 'content': message + '\n\n博士の言葉（再掲）：' + reminder}
        client = self.client or models.client_for(ROLE, models.create_client(ROLE))
        started = time.monotonic()
        self.trace('model_request', role=ROLE, model=models.model(ROLE))
        stream = await client.chat.completions.create(**models.options(
            ROLE, model=models.model(ROLE), messages=messages, response_format=self.format,
            max_tokens=4000 if self.coding else 400, temperature=0.2, stream=True, stream_options={'include_usage': True}))
        schema = self.schema  # The play schema may be released before the stream finishes.
        ready = asyncio.get_running_loop().create_future()

        async def consume():
            text, usage = '', None
            try:
                async for chunk in stream:
                    if getattr(chunk, 'usage', None) is not None:
                        usage = chunk.usage
                    if chunk.choices and chunk.choices[0].delta.content:
                        text += chunk.choices[0].delta.content
                        if not ready.done() and (d := early_do(text, schema)) is not None:
                            self.trace('model_do', seconds=round(time.monotonic() - started, 3))
                            ready.set_result(d)
            finally:
                await stream.close()
            models.record(ROLE, models.model(ROLE), usage)
            details = getattr(usage, 'prompt_tokens_details', None)
            self.trace('model_response', seconds=round(time.monotonic() - started, 3),
                       prompt_tokens=getattr(usage, 'prompt_tokens', None),
                       cached_tokens=getattr(details, 'cached_tokens', None))
            self.history.append({'role': 'assistant', 'content': text})
            try:
                decision = decode(text, schema)
            except (ValueError, jsonschema.ValidationError) as error:
                issue = invalid_decision(text, schema, error)
                self.trace('model_invalid', early_do=ready.done(), **issue)
                if issue['reason'] == 'arguments' and issue['operation'] in ('check', 'skill'):
                    self.notes.append(issue['operation'] + r' の args は JSON オブジェクトを文字列にして渡す。例："args":"{\"key\":1}"。キーと値は選んだ操作に合わせる。')
                else:
                    self.notes.append('決定の形が読めなかった。決まった形で一つ書き直す。')
                if not ready.done():
                    ready.set_result(None)
                return ''
            memo = ' '.join(decision.get('remember', '').split())[:160]
            queued = bool(memo and self.playing and not self.inbox)
            if queued:
                self.memos.append(memo)
            if 'remember' in decision:
                self.trace('play_memo_choice', written=bool(memo), queued=queued)
            if not ready.done():
                ready.set_result(decision['do'])
            return decision['say']

        rest = self._rest = asyncio.create_task(consume())
        try:
            await asyncio.wait({ready, rest}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            # asyncio.wait does not cancel its child. A timed-out decision must
            # not finish during reflection or add an answer to the next round.
            rest.cancel()
            await asyncio.gather(rest, return_exceptions=True)
            raise
        if not ready.done():
            rest.result()   # the stream failed before `do`: raise it
        return ready.result(), rest

    async def _speak(self, rest):
        say = await rest
        if say and say.strip():
            self.trace('say', text=say)
            self.on_say(say)

    async def _watch(self, until, seconds):
        reason = await self._wait(until, seconds)
        if seconds is not None:
            self.trace('play_wake', reason=reason, seconds=seconds)

    async def _do(self, d):
        kind = d['kind']
        if kind == 'act':
            command = command_text(d)
            options = {}
            if (self.playing and not self.inbox and self.running is not None and self.running_skill is None
                    and d['action'] in self.reusable_actions and self.commands.get(self.running) == command):
                options['reuse_action_id'] = self.running
            status, r = await self.world.act(d['action'], d['args'], **options)
            if status not in (200, 202):
                self.trace('world_refused', command=command, result=r)
                self.notes.append(f"操作 {command} は受け付けられなかった：{r.get('error') if isinstance(r, dict) else r} {r.get('detail', '') if isinstance(r, dict) else ''}".strip())
                return
            if r.get('query'):
                self.trace('world_query', command=command)
                self.notes.append(f"{command} の答え：{r.get('output')}")
                return
            continued = r.get('reused') is True and r['action_id'] == options.get('reuse_action_id')
            event = 'world_act'
            if continued:
                event = 'world_already_done' if r.get('status') == 'done' else 'world_continued'
            self.trace(event, command=command, action_id=r['action_id'])
            self.commands[r['action_id']] = command
            self.running = r['action_id']
            action = r['action_id']
            await self._watch(lambda events: self.running != action, d.get('next_think_after'))
        elif kind == 'check':
            status, r = await self.world.check(d['predicate'], d['args'])
            self.trace('world_check', result=r)
            if status != 200:
                self.notes.append(f"確かめられなかった：{r.get('error') if isinstance(r, dict) else r}")
            else:
                result = {True: '正しい', False: '違う', 'unknown': '分からない'}.get(r['result'], r['result'])
                if r.get('check_id'):
                    self.evidence.append(r['check_id'])
                    if r['result'] is True:
                        self.proven.add(r['check_id'])
                self.notes.append(f"確かめた（{r['predicate']}、確かめの番号 {r.get('check_id', '')}）：{result}。"
                                  f"見えたこと：{json.dumps(r.get('observed'), ensure_ascii=False)}")
        elif kind == 'stop':
            status, r = await self.world.stop()
            stopped = status == 200 and r.get('stopped') is True and not r.get('blocked')
            self.last_stop = (time.time(), bool(stopped))
            self.trace('world_stop', result=r)
            if stopped:
                self.running = None
                self.running_skill = None
            await self._drain()
            self.notes.append('体は止まった。' if stopped else '体を止められなかった。')
        elif kind == 'wait':
            active = self.playing and (self.running is not None or self.running_skill is not None)
            await self._wait(lambda events: active and self.running is None and self.running_skill is None, d['seconds'])
        elif kind == 'skill':
            await self._skill(d['name'], d['args'], d.get('next_think_after'))
        elif kind == 'read_skill':
            await self._read_skill(d['name'])
        elif kind in ('write_skill', 'edit_skill'):
            await self._write_skill(d)
        if kind != 'skill':
            self.skill_run = (None, 0)

    async def _skill(self, name, args, seconds=None):
        """作業場の技を動かし、終わり（skill_done）か博士の言葉まで待つ"""
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        last, times = self.skill_run
        times = times + 1 if last == key else 1
        self.skill_run = (key, times)
        if times >= world_workspace.SKILL_REPEAT:
            self.trace('skill_repeated', name=name, times=times)
            self.notes.append(f'技「{name}」を同じ引数で{times}回続けて選んだので、今回は動かさなかった。'
                              '結果が変わらないなら、read_skill で中身を読んで直すか、操作を一つずつ選ぶ。')
            return
        status, r = await self.world.run(name, args)
        if status != 202:
            self.trace('world_refused', skill=name, result=r)
            detail = r.get('detail', '') if isinstance(r, dict) else ''
            self.notes.append(f"技「{name}」は動かせなかった：{r.get('error') if isinstance(r, dict) else r} {detail}".strip())
            return
        run_id = r['run_id']
        version = r.get('version')
        self.trace('skill', name=name, args=args, run_id=run_id, version=version,
                   **world_workspace.skill_argument_counts(self.book, name, version, args))
        self.running_skill = (run_id, name)
        await self._watch(lambda events: self.running_skill is None, seconds)

    async def _read_skill(self, name):
        path = world_workspace.skill_path(name)
        r = await self.world.workspace_read(path)
        self.book.versions[path] = r.get('version')
        examples = [example for skill, version, example in self.skill_examples
                    if skill == name and version == r.get('version')][-3:]
        self.trace('skill_read', name=name, version=r.get('version'), examples=len(examples))
        code = r.get('content')
        self.book.sources[path] = code or ''
        self.edit_source = (name, r['version'], code) if code and r.get('version') and self.partial_edits and self.coding else None
        self._reschema()
        self.notes.append(f'技「{name}」の中身（行番号つき）：\n' + '\n'.join(f'{n:>3}| {line}' for n, line in enumerate(
            (code or '').splitlines(), 1)) if code else f'技「{name}」は作業場に無い。')
        if code and examples:
            self.notes.append('この版の直近の実行記録：\n' + '\n'.join(map(describe_example, examples)))

    async def _write_skill(self, d):
        """技を書く・直す。世界の側が文法を確かめ、誤りなら断る"""
        name = (d.get('name') or '').strip().removesuffix('.js')
        if not world_workspace.skill_name_ok(name, {a['name'] for a in self.actions}):
            self.trace('skill_written', name=name, rewrite=False, ok=False, lines=0, error='bad_name')
            self.notes.append(f'技の名前「{name}」は使えない。英小文字・数字・_ の3〜40文字で、操作の名前と違う名前にする。')
            return
        path = world_workspace.skill_path(name)
        base = self.book.versions.get(path)
        partial = d.get('kind') == 'edit_skill'
        if partial:
            try:
                if not self.edit_source or self.edit_source[:2] != (name, base):
                    raise ValueError('read_required')
                code = world_workspace.edit_skill(self.edit_source[2], d['edits'])
            except ValueError as exc:
                self.trace('skill_written', name=name, rewrite=True, partial=True, ok=False, lines=0, error=str(exc))
                self.notes.append(f'技「{name}」の部分変更は未保存（{exc}）。read_skill で行番号を確認できます。')
                return
        else:
            code = world_workspace.skill_code(d.get('when', ''), [a.strip() for a in d.get('args', []) if a.strip()], d.get('code', ''))
        status, r = await self.world.workspace_write(path, code, base)
        old = base is not None
        self.trace('skill_written', name=name, rewrite=old, partial=partial, ok=status == 200,
                   base_version=base, version=r.get('version') if status == 200 else None, lines=code.count('\n'),
                   error=None if status == 200 else (r.get('detail') or r.get('error')) if isinstance(r, dict) else status)
        if status in (200, 409) and self.edit_source and self.edit_source[0] == name:
            self.edit_source = None
            if status == 409:
                self._reschema()
        if status != 200:
            detail = (r.get('detail') or r.get('error')) if isinstance(r, dict) else status
            self.notes.append(f'技「{name}」は書けなかった：{detail}')
            return
        when, args = world_workspace.skill_info(code)
        skill = next((s for s in self.book.skills if s.name == name), None)
        if skill is None:
            self.book.skills.append(world_workspace.Skill(name, when, args, path))
        else:
            skill.when, skill.args = when, args
        version = r.get('version')
        if version != base:
            previous = self.skill_changes.pop(name, None)
            original = (previous.original if previous and previous.version == base
                        else self.book.sources.get(path))
            if base and version and original and original != code:
                self.skill_changes[name] = world_workspace.SkillChange(original, version)
        self.book.sources[path] = code
        self.book.versions[path] = version
        self._reschema()
        self.notes.append(f'技「{name}」を{"直した" if old else "書いた"}。skill で名前と引数（JSON）を渡すと動く。')

    async def run(self, max_steps=None):
        """博士の言葉か出来事が来るたびに決める。end を選んだら、次の言葉まで返る。"""
        self.steps = 0
        latest_words = ''
        while self.steps < (max_steps or self.max_steps):
            if not self.inbox and not self.notes and self.running is None and self.running_skill is None and self.last_end is not None:
                return self.last_end[1]
            if self.playing and (self.running is not None or self.running_skill is not None):
                await self._drain()
            seen = await self.world.observe()
            if self.playing and self.inbox:
                return 'interrupted'
            evidence = decision_evidence(seen, diagnostics=bool(getattr(self.world, 'diagnostics', None)))
            reminder = latest_words
            if self.inbox:
                latest_words = '' if self.playing else '\n'.join(self.inbox)
                reminder = ''
            if reminder:
                evidence['owner_words_repeated'] = True
            d, rest = await self._decide(self._message(seen), reminder=reminder)
            self.steps += 1
            self.since_reflect += 1
            if d is None:
                await rest
                continue
            if self.playing and self.inbox:
                await rest
                return 'interrupted'
            self.trace('decision', do=d, **evidence)
            if self.playing:
                self.policy.recent.append(d.get('action') or d.get('name') or d['kind'])
                if d['kind'] == 'reflect':
                    await self._speak(rest)
                    self.reflect_requested = True
                    return 'reflect'
            if d['kind'] == 'end':
                await self._speak(rest)
                self.last_end = (time.time(), d['outcome'])
                if self.playing:
                    return d['outcome']
                if self.running is not None:
                    # 動いている操作（ついて行くなど）は世界の側で続く。次は博士の言葉か、その終わりで起きる
                    action = self.running
                    await self._wait(lambda events: any(e.get('kind') == 'action_done' and e.get('action_id') == action for e in events))
                    continue
                if self.running_skill is not None:
                    run_id = self.running_skill[0]
                    await self._wait(lambda events: any(e.get('kind') == 'skill_done' and e.get('run_id') == run_id for e in events))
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

    async def play(self, max_steps=12):
        """博士の頼みが無い間、自分で選んだことを一回して end まで進める（長くても max_steps 回の決定で区切る）"""
        if self.inbox and self.policy.timed:
            return await self.run()
        self.last_end = None
        self.notes.append(self.play_note or '博士の頼みは今は無い。好きに遊んでよい。')
        self.trace('play')
        if not self.policy.timed:
            return await self.run(max_steps)
        self.playing = True
        self.reflect_requested = not self.policy.optional
        self.notes.append(self.policy.cue(learn=self.learn and self.book.available))
        self._reschema()
        try:
            result = await self.run(max_steps)
        finally:
            self.playing = False
            self._reschema()
        if self.inbox:
            self.reflect_requested = True
            return await self.run()
        return result

    async def _restore_failed_skills(self):
        # Never undo a concurrent writer. The world archives the rejected revision on PUT.
        for name, change in list(self.skill_changes.items()):
            if not change.failed:
                continue
            try:
                status, result = await self.world.workspace_write(
                    world_workspace.skill_path(name), change.original, change.version)
            except Exception as exc:
                self.trace('skill_restored', name=name, base_version=change.version, ok=False,
                           error=type(exc).__name__)
                continue
            self.trace('skill_restored', name=name, base_version=change.version, ok=status == 200,
                       version=result.get('version') if status == 200 else None,
                       error=None if status == 200 else status)
            if status in (200, 409):
                del self.skill_changes[name]

    async def reflect(self, *, reserve_decisions=0, carry_notes=False):
        """区切りの振り返り。作業場と思い出を書き、会話の履歴を捨てて作業場から始め直す。
        遊びの実験で判断数の上限に達したときだけ、指定があれば直近の履歴を残す。
        書くことが無い・learn が偽なら、履歴を捨てるだけ。戻り値は world_workspace.Applied か None"""
        if self._rest is not None:
            await asyncio.gather(self._rest, return_exceptions=True)
        applied = None
        if self.reflect_requested and self.learn and self.book.available and self.since_reflect and self.history:
            schema = world_workspace.reflection_schema()
            message = 'SYSTEM: ' + (self.notes and '\n'.join(self.notes) + '\n\n' or '') + (self.reflect_note or '振り返る。')
            messages = [{'role': 'system', 'content': self.system}, *self.history, {'role': 'user', 'content': message}]
            client = self.client or models.client_for(ROLE, models.create_client(ROLE))
            started = time.monotonic()
            self.trace('model_request', role=ROLE, model=models.model(ROLE), purpose='reflect')
            r = await client.chat.completions.create(**models.options(
                ROLE, model=models.model(ROLE), messages=messages, max_tokens=3000, temperature=0.2,
                response_format={'type': 'json_schema', 'json_schema': {
                    'name': 'world_reflection', 'schema': _strict(schema), 'strict': True}}))
            models.record(ROLE, models.model(ROLE), getattr(r, 'usage', None))
            self.trace('model_response', seconds=round(time.monotonic() - started, 3), purpose='reflect')
            try:
                value = json.loads(r.choices[0].message.content or '')
                jsonschema.validate(value, schema)
            except (ValueError, jsonschema.ValidationError) as e:
                self.trace('reflect_unreadable', error=type(e).__name__, finish=r.choices[0].finish_reason,
                           chars=len(r.choices[0].message.content or ''))
                value = None
            if value is not None:
                applied = world_workspace.merge(self.book, value, proven=self.proven)
                await world_workspace.save(self.world, self.book, applied, evidence=list(self.evidence))
                self.trace('reflect', added=applied.added, changed=applied.changed, downgraded=applied.downgraded,
                           places=applied.places, conflicts=applied.conflicts, memory=bool(applied.memory))
                if applied.memory:
                    self.on_memory(applied.memory)
        if self.learn and self.book.available and self.memos:
            room = world_workspace.MAX_ADDITIONS - (applied.added if applied else 0)
            known = {item.text for item in self.book.items if item.topic == 'play'}
            fresh = [text for text in dict.fromkeys(self.memos) if text not in known]
            additions = [{'topic': 'play', 'tag': 'hypothesis', 'text': text} for text in fresh[:room]]
            merged = world_workspace.merge(self.book, {'knowledge_add': additions}, proven=set())
            await world_workspace.save(self.world, self.book, merged, evidence=[])
            self.trace('play_memos', added=merged.added, conflicts=len(merged.conflicts),
                       duplicates=len(self.memos) - len(fresh), over_limit=max(0, len(fresh) - room))
            self.memos.clear()
        await self._restore_failed_skills()
        carry = reserve_decisions > 0 and not self.reflect_requested and self.policy.inline and not self.inbox
        # The last operation can complete after the final decision has consumed its notes.
        # Its result still belongs to the next observation if the same arena continues.
        if not (carry and carry_notes):
            self.notes = []
        if carry:
            # Keep the next round's prefix stable: each decision adds an observation and a reply.
            room = MAX_HISTORY - 2 * reserve_decisions
            self.history = self.history[-room:] if room > 0 else []
            self.trace('history_carried', messages=len(self.history), reserve_decisions=reserve_decisions,
                       pending_notes=len(self.notes))
        else:
            self.history = []
        self.reflect_requested = True
        self.proven, self.evidence = set(), []
        self.since_reflect = 0
        self.commands = {k: v for k, v in self.commands.items() if k == self.running}
        await self._load_workspace()
        return applied

    async def close(self):
        try:
            await self.world.stop()
            try:
                if self.running_skill and self.running_skill[1] in self.skill_changes:
                    await self._drain()
            finally:
                await self._restore_failed_skills()
                await self.world.leave()
        finally:
            await self.world.close()
