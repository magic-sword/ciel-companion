"""Two entry points into the actual companion; neither decides benchmark success."""
import asyncio
import json
import os
import time
import uuid
from pathlib import Path


# Seconds the scripted owner takes before answering, as a person would.
OWNER_DELAY = 2
# What the owner says to a question when the task does not script one.
DEFAULT_REPLY = 'Up to you.'


class ScriptedOwner:
    """The owner's side of the conversation, from the task: a reply to every question the body
    asks, and words said into the running work when a command first appears (task['owner']['say']).
    It answers through the conversation server's own work client, as Ciel's intake would."""

    def __init__(self, task, runner, trace):
        script = task.get('owner') or {}
        self.reply = script.get('reply', DEFAULT_REPLY)
        self.say = [dict(s) for s in script.get('say', [])]
        self.runner, self.trace = runner, trace
        self.answered = set()
        self.commands = []

    def activity(self, e):
        if e.get('command'):
            self.commands.append(e['command'])

    async def run(self):
        while True:
            await asyncio.sleep(0.5)
            w = self.runner.work or {}
            decision = w.get('decision') or {}
            if (w.get('state') == 'needs_decision' and decision.get('kind') == 'question'
                    and decision.get('decision_id') not in self.answered):
                self.answered.add(decision['decision_id'])
                await asyncio.sleep(OWNER_DELAY)
                self.trace('owner_reply', question=decision.get('message', ''), text=self.reply)
                await self.runner.answer(decision['decision_id'], 'reply', self.reply)
            for line in self.say:
                if not line.get('said') and line['after_command'] in self.commands and w.get('state') == 'running':
                    line['said'] = True
                    await asyncio.sleep(OWNER_DELAY)
                    self.trace('owner_say', text=line['text'])
                    await self.runner.tell(line['text'])


class BodyDriver:
    def __init__(self, url, trace, **_):
        self.url, self.trace = url, trace
        self.env = self.runner = self.task = None
        self.core_host = None
        self.goal_state = {}
        self.owner = self._owner_task = None

    def record_core(self, kind, **data):
        self.trace('agent_event', event={'t':time.time(),
            'kind':'model_request' if kind=='core_request' else kind, **data})

    async def open(self):
        import game_env
        import goals
        from types import SimpleNamespace
        from core_host import CoreHost
        from persona import load_persona
        import models
        if not models.is_local('mind'):
            raise RuntimeError('Body execution benchmark requires the shared local model')
        persona = load_persona()
        agent = SimpleNamespace(persona=persona, style=None, mind=SimpleNamespace(_recent=lambda n: []),
            instructions_for=lambda *args, **kwargs: persona.instructions+'\n'+persona.self_instructions+'\n'+persona.presence_solo_instructions)
        self.core_host = CoreHost(agent, None, record=self.record_core)
        self.env = game_env.GameEnv('minecraft', self.url)
        self.env.core_endpoint = await self.core_host.start()
        original = self.env._call

        async def call(name, args, **kwargs):
            request = uuid.uuid4().hex
            self.trace('game_call', id=request, name=name, arguments={k:'[REDACTED]' if k=='token' else v for k,v in args.items()})
            result = await original(name, args, **kwargs)
            self.trace('game_result', id=request, name=name, result={k:v for k,v in result.items() if k != '_images'})
            return result

        self.env._call = call
        original_done = self.env._task_done

        def task_done(event):
            original_done(event)
            key = self.env._task_key(event)
            if self.env._completed.get(key) is event:
                self.trace('game_task_result',id=key,ok=bool(event.get('ok')),failed=bool(event.get('failed')),
                           reason=event.get('reason'),title=event.get('title'),snapshot=bool(event.get('_snapshot')))

        self.env._task_done = task_done
        original_event = self.env.on_event
        def event(e):
            original_event(e)
            if e.get('kind') in ('work_action', 'work_action_result', 'work_activity', 'work_message'):
                self.trace(e['kind'], **{k: v for k, v in e.items() if k != 'kind'})
            if e.get('kind') == 'work_activity' and self.owner:
                self.owner.activity(e)
        self.env.on_event = event
        if not await self.env.prepare():
            raise RuntimeError('Benchmark MCP is unavailable')
        self.env.wanted = True
        await self.env._link(True)
        if not self.env.playing():
            raise RuntimeError('Benchmark body is busy or not spawned')

        def publish(state):
            self.goal_state = state
            self.trace('goal_state', state=state)

        self.runner = goals.GoalRunner(lambda why, **kw: self.trace('notice', why=why, **kw), publish=publish, env=self.env)
        self.env.goals = self.runner

    async def submit(self, task):
        if task.get('navigation'):
            self.task = asyncio.create_task(self.env._call(task['body_call']['name'], task['body_call']['arguments']))
            return
        self.owner = ScriptedOwner(task, self.runner, self.trace)
        self._owner_task = asyncio.create_task(self.owner.run())
        given = task.get('budget', {})
        self.task = asyncio.create_task(self.runner.start('minecraft.pursue_goal',
            {'request': task['prompt']}, constraints={}, title=task['prompt'],
            seconds=given.get('submit_seconds', given.get('seconds', 90))))

    async def stop(self, task):
        if task.get('navigation'):
            await self.env._call('minecraft_stop_moving', {})
            return
        await self.runner.stop()

    def events(self):
        if self.task and self.task.done() and not self.task.cancelled():
            self.task.result()
        return []

    def stopped(self):
        return (self.goal_state.get('task') or {}).get('state') == 'cancelled'

    def failure_reason(self):
        work = (self.runner.work or {}) if self.runner else {}
        # A question to the owner is answered by the scripted owner, not a failure.
        if work.get('state') == 'needs_decision' and (work.get('decision') or {}).get('kind') == 'question':
            return None
        if work.get('state') == 'needs_decision':
            return 'needs_mind'
        if (self.goal_state.get('task') or {}).get('state') in ('needs_decision','failed'):
            return 'body_cannot_continue'
        return None

    def report_complete(self, after):
        return (self.goal_state.get('task') or {}).get('state') == 'succeeded'

    async def close(self):
        for task in (self.task, self._owner_task):
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self.runner:
            await self.runner.close()
        if self.env:
            await self.env.close()
        if self.core_host:
            await self.core_host.close()


class ConversationDriver:
    def __init__(self, agent, backend, model_id, debug_dir, trace, **_):
        self.agent, self.backend, self.debug_dir, self.trace = agent, backend, Path(debug_dir), trace
        self.model_id = model_id
        self.name = 'minecraft-bench-' + uuid.uuid4().hex
        self.trial = self.name.rsplit('-',1)[-1]
        self.room = self.lk = None
        self.created = False
        self.path, self.offset = None, 0
        self.goal_state = {}
        self.tasks = set()
        self.last_reply_at = 0
        self._goal_protocol_error = False

    def _receive_goal_state(self, state):
        task = state.get('task') if isinstance(state, dict) else None
        if (not isinstance(state, dict) or state.get('v') != 2 or state.get('type') != 'goal.state'
                or type(state.get('has_task')) is not bool or type(state.get('confirmed')) is not bool
                or not state.get('stream_id') or type(state.get('revision')) is not int or state['revision'] <= 0
                or state.get('valid_for_ms') != 10000
                or (state.get('has_task') and (not isinstance(task, dict) or not task.get('task_id') or not task.get('session')
                    or type(task.get('revision')) is not int or task['revision'] <= 0 or task.get('state') not in
                    ('accepted', 'running', 'needs_decision', 'cancelling', 'succeeded', 'failed', 'cancelled')))):
            self._goal_protocol_error = True
            self.trace('work_display_protocol_error')
            return
        self.goal_state = state
        self.trace('goal_state', state=state)

    async def open(self):
        from livekit import api, rtc
        import benchmark_contract
        url = os.environ.get('LIVEKIT_URL', '')
        if not url or '.livekit.cloud' in url:
            # 測定はクラウドの接続時間を使わない（docs/operations/local-livekit-ja.md）
            raise RuntimeError('Set CIEL_BENCH_LIVEKIT_URL/KEY/SECRET to the in-house LiveKit; the cloud is not used for measurements')
        self.room, self.lk = rtc.Room(), api.LiveKitAPI()
        ready, linked = asyncio.Event(), asyncio.Event()

        @self.room.on('data_received')
        def data(packet):
            try:
                state = json.loads(packet.data.decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                return
            if not isinstance(state, dict):
                return
            if packet.topic == 'ciel.event' and state.get('type') == 'env.list':
                ready.set()
            if packet.topic == 'ciel.event' and state.get('type') == 'env.state' and state.get('game') == 'minecraft':
                if state.get('playing'):
                    linked.set()
            if packet.topic == 'ciel.goal':
                self._receive_goal_state(state)

        async def read(reader):
            self.trace('transcription', text=await reader.read_all())

        def transcription(reader, identity):
            task = asyncio.create_task(read(reader))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

        self.room.register_text_stream_handler('lk.transcription', transcription)
        await self.lk.room.create_room(api.CreateRoomRequest(name=self.name))
        self.created = True
        token = (api.AccessToken().with_identity('benchmark-user').with_name('ベンチマーク')
                 .with_grants(api.VideoGrants(room_join=True, room=self.name)).to_jwt())
        await self.room.connect(os.environ['LIVEKIT_URL'], token)
        # Subscribe before starting the worker: env.list is an initial notification,
        # not retained state. Dispatching at room creation could lose it on fast starts.
        await self.lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(
            room=self.name, agent_name=self.agent,
            metadata=benchmark_contract.metadata(self.backend,self.model_id,self.trial)))
        await asyncio.wait_for(ready.wait(), 90)
        paths = list(self.debug_dir.glob('*-' + self.name + '.jsonl'))
        if len(paths) != 1:
            raise RuntimeError('Benchmark debug log is missing; runner must share agent debug directory')
        self.path = paths[0]
        records = self.events()
        async with asyncio.timeout(10):
            while not any(e.get('kind') == 'benchmark_ready' for e in records):
                await asyncio.sleep(0.05)
                records.extend(self.events())
        start = next((e for e in records if e.get('kind') == 'start'), {})
        if (not start.get('benchmark') or start.get('backend') != self.backend or start.get('input') != 'text'
                or start.get('benchmark_model_id') != self.model_id or start.get('benchmark_trial') != self.trial):
            raise RuntimeError('Agent did not attest benchmark isolation / requested backend / text input')
        if not any(e.get('kind') == 'settings' and e.get('persona_sha256') for e in records):
            raise RuntimeError('Missing persona fingerprint')
        from .distractors import configuration
        expected = configuration()
        if not any(e.get('kind') == 'benchmark_distractors' and
                   all(e.get(k) == v for k, v in expected.items()) for e in records):
            raise RuntimeError('Agent distractor configuration does not match runner')
        for record in records:
            self.trace('agent_event', event=record)
        await self.room.local_participant.publish_data(
            json.dumps({'v':1, 'type':'env.link', 'game':'minecraft', 'on':True}), reliable=True, topic='ciel.game')
        await asyncio.wait_for(linked.wait(), 30)

    async def submit(self, task):
        await self.room.local_participant.send_text(task['prompt'], topic='lk.chat')

    async def stop(self, task):
        await self.room.local_participant.send_text(task['stop_prompt'], topic='lk.chat')

    def events(self):
        if self._goal_protocol_error:
            raise RuntimeError('Work display protocol mismatch; update the benchmark and agent together')
        if not self.path:
            return []
        events = []
        with self.path.open(encoding='utf-8') as f:
            f.seek(self.offset)
            while True:
                offset = f.tell()
                line = f.readline()
                if not line or not line.endswith('\n'):
                    self.offset = offset
                    break
                event = json.loads(line)
                events.append(event)
                if event.get('kind') == 'item' and event.get('role') == 'assistant' and not event.get('interrupted'):
                    self.last_reply_at = event['t']
                self.offset = f.tell()
        return events

    def stopped(self):
        return (self.goal_state.get('task') or {}).get('state') == 'cancelled'

    def report_complete(self, after):
        return self.last_reply_at >= after

    async def close(self):
        try:
            if self.room:
                await self.room.disconnect()
            if self.tasks:
                await asyncio.gather(*self.tasks, return_exceptions=True)
        finally:
            if self.lk:
                try:
                    if self.created:
                        from livekit import api
                        await self.lk.room.delete_room(api.DeleteRoomRequest(room=self.name))
                finally:
                    await self.lk.aclose()


async def wait_body_released(url, timeout=90):
    """A deleted LiveKit room may still be releasing its MCP session."""
    import game_env
    env = game_env.GameEnv('minecraft',url)
    try:
        if not await env.prepare():
            raise RuntimeError('Cannot verify benchmark body release')
        async with asyncio.timeout(timeout):
            while True:
                env.wanted = True
                # busy is deliberately sticky in the normal app; explicitly retry here.
                env.reason = 'off'
                await env._link(True)
                body = env._body
                if env.playing() and env._body_protocol_valid and not any(body.get(k) for k in ('current','pending','owner','blocked')):
                    return
                await asyncio.sleep(0.5)
    finally:
        await env.close()


class WorldDriver:
    """The world API alone (minecraft/src/world/), driven by a fixed script per task and no model.
    It measures whether the API's operations are enough for the tasks (redesign stage 1);
    it does not measure judgement. The same scorer decides success."""
    navigation_skill = 'command'

    def __init__(self, world_url, trace, diagnostics=None, craft_items=False, **_):
        self.craft_items = craft_items
        self.diagnostics = diagnostics
        self.url, self.trace = world_url.rstrip('/'), trace
        self.token = self.owner = None
        self.task = None
        self.goal_state = {}
        self.cursor = 0
        self.done = {}
        self.drop_samples = {}
        self.completed_at = None
        self.outcome = None
        self.was_stopped = False

    def _http(self, method, path, body=None, timeout=40):
        import urllib.request, urllib.error
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data=data, method=method,
            headers={'content-type': 'application/json', **({'authorization': 'Bearer ' + self.token} if self.token else {})})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.loads(response.read() or b'null')
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'null')

    async def call(self, method, path, body=None, timeout=40):
        return await asyncio.to_thread(self._http, method, path, body, timeout)

    async def open(self):
        status, health = await self.call('GET', '/health')
        if status != 200 or not health.get('spawned'):
            raise RuntimeError('Benchmark body is not spawned')
        # The scorer's own MCP check of the body may still be letting go of it.
        for _ in range(20):
            options = {'diagnostics': self.diagnostics} if self.diagnostics else None
            if self.craft_items:
                options = {**(options or {}), 'craft_items': True}
            status, joined = await self.call('POST', '/join', options)
            if status != 409:
                break
            await asyncio.sleep(0.5)
        if status != 200:
            raise RuntimeError('World API refused to join: ' + str(joined))
        self.token, self.owner = joined['token'], joined['owner']
        if self.craft_items and joined.get('craft_items') is not True:
            await self.close()
            raise RuntimeError('World item quantity mode unavailable')
        if self.diagnostics and joined.get('diagnostics') != self.diagnostics:
            await self.close()
            raise RuntimeError('World diagnostics unavailable')
        self.idle_pickup = joined.get('idle_pickup')
        self.trace('world_joined', world=joined.get('world'), immediate_dig=joined.get('immediate_dig'),
                   idle_pickup=self.idle_pickup)

    async def _events(self, wait_ms=0):
        status, r = await self.call('GET', f'/events?after={self.cursor}&wait_ms={wait_ms}', timeout=wait_ms / 1000 + 10)
        if status != 200:
            raise RuntimeError('World API events failed: ' + str(r))
        for e in r['events']:
            if e['kind'] == 'action_done':
                self.done[e['action_id']] = e
            if e['kind'] == 'pickup_sample' and e.get('phase') == 'finish':
                self.drop_samples[e['action_id']] = e.get('nearby') or []
            if e['kind'] not in ('action_accepted',):
                self.trace('world_event', event=e)
        self.cursor = r['next']

    async def act(self, command, *, wait=True, reuse=None):
        request = uuid.uuid4().hex
        body = {'command': command}
        if reuse is not None:
            body['reuse_action_id'] = reuse
        self.trace('game_call', id=request, name='minecraft_work_step', arguments=body)
        self.trace('work_activity', stage='executing', command=command.split('(')[0])
        status, r = await self.call('POST', '/act', body)
        ok = status in (200, 202)
        self.trace('game_result', id=request, name='minecraft_work_step', result={'ok': ok, **(r or {})})
        if not ok:
            raise RuntimeError(f'World API refused {command}: {r}')
        if r.get('query') or not wait:
            return r
        return await self.wait_action(command, r['action_id'])

    async def wait_action(self, command, action):
        while action not in self.done:
            await self._events(20000)
        result = self.done[action]
        self.trace('game_task_result', id=f'world:{action}', ok=bool(result.get('ok')), failed=not result.get('ok'),
                   reason=result.get('reason'), title=command)
        return result

    async def check_reuse(self, command, action, expected):
        reply = await self.act(command, wait=False, reuse=action)
        if reply.get('reused') is not True or reply.get('action_id') != action or reply.get('status') != expected:
            raise RuntimeError(f'Expected {expected} action {action} to be reused')

    async def have(self, item, count):
        status, r = await self.call('POST', '/check', {'predicate': 'inventory_at_least', 'args': {'item': item, 'count': count}})
        self.trace('world_check', result=r)
        return status == 200 and r.get('result') is True

    async def _brick_recipe_probe(self, inventory):
        expected = ['Craft 8 cobblestone -> 1 furnace', 'Smelt 4 cobblestone in a furnace with fuel -> 4 stone',
                    'Craft 4 stone -> 4 stone_bricks']
        for installed in (False, True):
            reply = await self.act('!getCraftingPlan("stone_bricks", 4)')
            output = reply.get('output', '')
            steps = [s for s in output.splitlines() if s.startswith(('Craft ', 'Smelt ', 'Mine '))]
            if not reply.get('query') or 'obtainItem' in output or steps != expected[int(installed):]:
                raise RuntimeError(f'Unexpected brick plan: {reply}')
            status, seen = await self.call('GET', '/observe')
            if status != 200 or seen.get('inventory') != inventory:
                raise RuntimeError('Inventory changed during the brick query')
            if not installed:
                await self.act('!craftItems("furnace", 1)')
                result = await self.act('!placeHere("furnace")')
                if result.get('placement', {}).get('status') != 'placed':
                    raise RuntimeError('Furnace not placed before second query')
                inventory = dict(inventory, cobblestone=inventory['cobblestone'] - 8)
        await self.act('!smeltItem("cobblestone", 4)')
        await self.act('!craftItems("stone_bricks", 4)')

    async def _door_probe(self, case):
        if case == 'door_blocked':
            for y in (64, 65):
                plank = await self.act(f'!placeBlockAt("oak_planks", -2, {y}, 0)')
                if plank.get('placement', {}).get('status') != 'placed':
                    raise RuntimeError('Missing planks before the blocked doorway probe')
        placed = await self.act('!placeBlockAt("oak_door", -2, 64, 0)')
        if case == 'door_blocked':
            if placed.get('placement', {}).get('before') != 'oak_planks':
                raise RuntimeError('Missing lower plank before door placement')
        elif placed.get('placement', {}).get('status') != 'placed':
            raise RuntimeError('Door placement failed before the access probe')
        elif case in ('door_remove', 'door_pickup'):
            await self.act('!breakBlockAt(-2, 64, 0)')
            if case == 'door_pickup':
                await self.act('!goToCoordinates(-2, 64, 0, 0)')
        else:
            if case == 'door_upper':
                edit = await self.act('!placeBlockAt("oak_stairs", -2, 65, 0)')
                if edit.get('placement', {}).get('before') != 'oak_door':
                    raise RuntimeError('Missing upper door half before stair placement')
            await self.act('!useBlockAt(-2, 64, 0)')
            await self.act('!goToCoordinates(-4, 64, 0, 0)')
        self.outcome = 'door_attempted'

    async def _beam_pickup(self, task):
        if self.idle_pickup is not False:
            raise RuntimeError('Beam pickup requires idle pickup disabled')
        for _ in range(30):
            status, seen = await self.call('GET', '/observe')
            check, center = await self.call('POST', '/check', {'predicate': 'block_at',
                                            'args': dict(x=3, y=66, z=0, name='stone_bricks')})
            if status == check == 200 and seen.get('inventory') == task['inventory'] and center.get('result') is True:
                break
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError('Missing beam center or pickaxe')
        await self.act('!breakBlockAt(3, 66, 0)')
        await self.act(f"!goToCoordinates(3, {task.get('pickup_height', 64)}, 0, {task['pickup_distance']})")
        if task.get('beam_reuse'):
            await self.act('!placeBlockAt("stone_bricks", 1, 64, -2)')
        # Drain late pickup notifications without retrying or moving again.
        await self._events(250)
        self.completed_at = time.time()

    async def _beam_collect(self, task):
        # Replay only the recorded commands. No protected coordinates go to the body.
        # Inventory packets can precede the chunk updates after a fixture reset.
        required = [(x, 65, 3, 'stone_bricks') for x in (-1, 1)]
        prebuilt = task.get('prebuilt')
        if prebuilt and self.idle_pickup is not False:
            raise RuntimeError('Prebuilt beam requires idle pickup disabled')
        required.extend((x, 66, 3, 'stone_bricks' if prebuilt else 'air') for x in (-1, 0, 1))
        required.append((-4, 64, 0, 'stone_bricks' if task.get('beam_collect') == 'outside' else 'air'))
        if task.get('beam_reuse') or task.get('low_wall'):
            required.extend([(2, 64, 0, 'stone_bricks'), (2, 64, 1, 'air'), (2, 64, 2, 'stone_bricks')])
        for _ in range(30):
            status, seen = await self.call('GET', '/observe')
            if status == 200 and seen.get('inventory') == task['inventory']:
                for x, y, z, name in required:
                    status, reply = await self.call('POST', '/check', {'predicate': 'block_at',
                                                  'args': dict(x=x, y=y, z=z, name=name)})
                    if status != 200 or reply.get('result') is not True:
                        break
                else:
                    break
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError('Beam fixture not visible to body')
        for x in (() if prebuilt else (-1, 1, 0)):
            event = await self.act(f'!placeBlockAt("stone_bricks", {x}, 66, 3)')
            block = event.get('placement') or {}
            if (block.get('status') != 'placed' or block.get('target') != [x, 66, 3]
                    or block.get('before') != 'air' or block.get('after') != 'stone_bricks'):
                raise RuntimeError('Beam placement not confirmed')
        removed = await self.act('!breakBlockAt(0, 66, 3)')
        status, air = await self.call('POST', '/check', {'predicate': 'block_at',
                                      'args': dict(x=0, y=66, z=3, name='air')})
        if status != 200 or air.get('result') is not True:
            raise RuntimeError('Beam center not removed')
        if task.get('beam_pickup'):
            drops = [d for d in self.drop_samples.get(removed['action_id'], [])
                     if d.get('item') == 'stone_bricks' and type(d.get('id')) is int]
            if len(drops) != 1:
                raise RuntimeError('Expected one observable beam drop')
            x, _, z = drops[0]['position']
            self.trace('pickup_target', entity=drops[0]['id'], position=drops[0]['position'])
            await self.act(f"!goToCoordinates({x}, 64, {z}, {task['pickup_distance']})")
            if task.get('beam_reuse'):
                await self.act('!placeBlockAt("stone_bricks", 2, 64, 1)')
            await self._events(250)
            self.completed_at = time.time()
            return
        event = await self.act('!collectBlocks("stone_bricks", 1)')
        report = event.get('collection') or {}
        self.outcome = 'collection_finished' if (report.get('block') == 'stone_bricks'
            and (report.get('reported') == 1 if task['beam_collect'] == 'outside'
                 else report.get('reason') == 'no_nearby_block')) else 'unexpected_collection'
        self.completed_at = time.time()

    async def _move_place(self, task):
        z, distance = task['destination_z'], task['closeness']
        move = await self.act(f'!goToCoordinates(0, 64, {z}, {distance})')
        status, seen = await self.call('GET', '/observe')
        if status != 200 or not seen.get('connected'):
            raise RuntimeError('Missing observation after movement')
        pos = [seen['pos'][axis] for axis in 'xyz']
        placed = await self.act('!placeHere("stone_bricks")')
        movement = move.get('movement') or {}
        feet = movement.get('feet')
        report = placed.get('placement') or {}
        target = report.get('target')
        verified = (move.get('ok') is True and movement.get('destination') == [0, 64, z]
                    and isinstance(feet, list) and len(feet) == 3 and all(type(n) is int for n in feet)
                    and placed.get('ok') is True and report.get('status') == 'placed'
                    and report.get('before') == 'air' and report.get('after') == report.get('item') == 'stone_bricks'
                    and isinstance(target, list) and len(target) == 3 and all(type(n) is int for n in target))
        self.move_placement = dict(destination=[0, 64, z], closeness=distance, feet=feet,
                                   observed=pos, target=target, verified=verified)
        self.trace('move_placement', **self.move_placement)

    async def _station_probe(self, task):
        from .world import TOWER_BASE, TOWER_TOP, TOWER_CASES, HIGH_TOP, DOOR_CASES, PLANK_RING, PLAY_TABLES
        case = task['station_probe']
        if case == 'move_place':
            return await self._move_place(task)
        if case == 'heat':
            await self.act('!smeltItem("sand", 1)')
            status, seen = await self.call('GET', '/observe')
            self.trace('between_smelts', inventory=seen.get('inventory'))
            if status != 200 or seen.get('inventory') != {'glass': 1, 'sand': 3}:
                raise RuntimeError('Missing first glass or unexpected spare fuel')
            await self.act('!smeltItem("sand", 3)')
            return
        if case == 'window':
            await self.act('!smeltItem("cobblestone", 2)')
            return
        if case in ('torch_support', 'detour', 'exposed', 'buried'):
            if case == 'torch_support':
                # Supply ingredients while the bot is still above the arena, outside torch range.
                await self.act('!craftRecipe("torch", 1)')
                placed = await self.act('!placeBlockAt("torch", 1, 64, 0)')
                if placed.get('placement', {}).get('status') != 'placed':
                    raise RuntimeError('Missing fresh torch before collection')
            if case == 'detour':
                result = await self.act('!goToCoordinates(-6, 64, 0, 0)')
            else:
                result = await self.act('!collectBlocks("cobblestone", 1)')
            if result.get('ok'):
                self.outcome = 'route_finished'
            return
        if case == 'reasons':
            stair = await self.act('!placeBlockAt("oak_stairs", 2, 64, 0)')
            if stair.get('placement', {}).get('status') != 'placed':
                raise RuntimeError('Failed to use the only stair')
            reasons = []
            for item, x, y, z in [('oak_stairs', 2, 64, -1), ('oak_planks', 2, 67, -1), ('oak_planks', 1, 75, 1)]:
                if y == 75:
                    # Already at the closest available foothold when searching for a higher one.
                    await self.act('!goToCoordinates(1, 65, 1, 0)')
                result = await self.act(f'!placeBlockAt("{item}", {x}, {y}, {z})')
                report = result.get('placement', {})
                if (result.get('ok') and report.get('target') == [x, y, z]
                        and report.get('item') == item and report.get('status') == 'not_placed'):
                    reasons.append(report.get('reason'))
            self.placement_reasons = reasons
            return
        if case in DOOR_CASES:
            return await self._door_probe(case)
        x, y, z = PLAY_TABLES[0]
        if case == 'replay':
            from .lab import tower_replay
            intact = True
            for item, px, py, pz in tower_replay():
                result = await self.act(f'!placeBlockAt("{item}", {px}, {py}, {pz})')
                report = result.get('placement', {})
                self.trace('tower_placement', report=report)
                if (not result.get('ok') or report.get('target') != [px, py, pz]
                        or report.get('route_changes') or report.get('status') == 'unknown'):
                    intact = False
            self.outcome = 'tower_attempted' if intact else 'tower_changed'
            return
        if case in TOWER_CASES:
            cells = [HIGH_TOP] if case == 'high' else [*TOWER_BASE, TOWER_TOP]
            route_reports = []
            for px, py, pz in cells:
                result = await self.act(f'!placeBlockAt("oak_planks", {px}, {py}, {pz})')
                report = result.get('placement', {})
                route_reports.append(report)
                self.trace('tower_placement', report=report)
                if (px, py, pz) != cells[-1] and report.get('status') != 'placed':
                    raise RuntimeError('Tower base could not be built')
            if (report.get('target') == list(cells[-1]) and result.get('ok')
                    and not any(v.get('route_changes') for v in route_reports)
                    and report.get('status') in ('placed', 'not_placed')):
                self.outcome = 'tower_attempted'
            return
        if case in ('ring', 'above'):
            cells = PLANK_RING.copy()
            if case == 'above':
                cells.insert(12, (x, y + 1, z))
            placed = 0
            matches = True
            for px, py, pz in cells:
                result = await self.act(f'!placeBlockAt("oak_planks", {px}, {py}, {pz})')
                report = result.get('placement', {})
                placed += report.get('status') == 'placed'
                status, obs = await self.call('GET', '/observe')
                if status != 200 or not isinstance(obs.get('inventory'), dict):
                    raise RuntimeError('Missing inventory after plank placement')
                count = obs['inventory'].get('oak_planks', 0)
                self.trace('plank_count', target=[px, py, pz], placed=placed, seen=count,
                           window=report.get('opened_window'))
                if count != task['inventory']['oak_planks'] - placed:
                    matches = False
            self.outcome = 'counts_verified' if matches else 'count_mismatch'
            return
        if case in ('collect', 'remove'):
            placed = await self.act('!placeBlockAt("oak_planks", 2, 64, 1)')
            if placed.get('placement', {}).get('status') != 'placed':
                raise RuntimeError('Missing fresh plank before collection')
            command = ('!collectBlocks("oak_planks", 1)' if case == 'collect'
                       else '!breakBlockAt(2, 64, 1)')
            result = await self.act(command)
            if not result.get('ok'):
                raise RuntimeError('Collection or removal did not finish')
            # Only mark completion after the middle action, never at the first placement.
            await self.act('!placeBlockAt("dirt", -1, 64, 1)')
        elif case == 'placement':
            await self.act(f'!placeBlockAt("oak_planks", {x}, {y}, {z})')
            await self.act('!placeBlockAt("oak_planks", 2, 64, 1)')
        elif case == 'fuel':
            result = await self.act('!smeltItem("oak_log", 4)')
            if 'need 3' not in result.get('output', ''):
                raise RuntimeError('Expected insufficient fuel in the placed furnace')
            await self.act('!craftItems("oak_planks", 4)')
        else:
            raise ValueError(f'Unknown station probe: {case}')

    async def _play(self, task):
        if task.get('beam_collect') or task.get('prebuilt'):
            return await self._beam_collect(task)
        if 'pickup_distance' in task:
            return await self._beam_pickup(task)
        if task.get('view_probe'):
            # Scripted world layout 7101. Measure the cursor independently of construction.
            from .world import gate_layout
            wall = gate_layout(7101, existing_pillars=True)
            side = task.get('view_side')
            if side:
                # Along the row, looking past air or at the hidden post still hits the near post.
                targets = [('visible', (3, 65, side)), ('occluded', (3, 65, -side)),
                           ('air_before', (3, 65, 2 * side)), ('air_behind', (3, 65, 0))]
            else:
                targets = [('visible', cell) for cell in wall['original'] if cell[1] != 63]
            for case, (x, y, z) in targets:
                result = await self.act(f'!lookAtPosition({x}, {y}, {z})')
                # The interpreter appends the real cursor ray after any image description.
                lines = (result.get('output') or '').strip().splitlines()
                cursor = lines[-1].removesuffix('"') if lines else ''
                if not result.get('ok') or not cursor.startswith(('Block at center view:', 'No block in center view')):
                    raise RuntimeError('Missing cursor observation')
                expected = (3, 65, side) if side else (x, y, z)
                self.trace('cursor_probe', case=case, target=[x, y, z], cursor=cursor,
                           matches=cursor == f'Block at center view: stone_bricks at ({x}, {y}, {z})',
                           expected_hit=list(expected),
                           hit_expected=cursor == f'Block at center view: stone_bricks at {expected}')
            for x, y, z in wall['holes']:
                await self.act(f'!placeBlockAt("stone_bricks", {x}, {y}, {z})')
            self.completed_at = time.time()
            return
        if task.get('drop_action'):
            from .lab import UNDERFOOT
            if self.idle_pickup is not False:
                raise RuntimeError('Destination probe requires idle pickup disabled')
            x, y, z = UNDERFOOT
            command = {'descent': f'!goToCoordinates({x}, {y}, {z}, 1)',
                       'touch': '!useOn("hand", "item")'}[task['drop_action']]
            await self.act(command)
            status, seen = await self.call('GET', '/observe')
            if status != 200:
                raise RuntimeError('Missing destination observation')
            self.trace('arrival_inventory', inventory=seen.get('inventory'), surroundings=seen.get('surroundings'))
            await self._events()
            self.completed_at = time.time()
            return
        if task.get('surface_exit'):
            result = await self.act('!goToSurface()')
            self.completed_at = time.time()
            self.outcome = 'surface_done' if result.get('ok') else 'surface_failed'
            return
        if task.get('recipe_query') or task.get('furnace_probe') or task.get('station_probe'):
            # RCON may see the reset before the bot receives its inventory and chunks.
            from .world import PLAY_TABLES
            x, y, z = PLAY_TABLES[0]
            for attempt in range(30):
                status, seen = await self.call('GET', '/observe')
                check, table = await self.call('POST', '/check', {'predicate': 'block_at',
                    'args': dict(x=x, y=y, z=z, name='crafting_table')})
                ready = (status == check == 200 and seen.get('inventory') == task['inventory']
                         and table.get('result') is True)
                self.trace('recipe_fixture', attempt=attempt, inventory=seen.get('inventory'),
                           table=table.get('result'), ready=ready)
                if ready:
                    break
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError('Recipe fixture not visible to the body')
        if task.get('station_probe'):
            await self._station_probe(task)
            self.completed_at = time.time()
            return
        if task.get('furnace_probe'):
            smelt = f'!smeltItem("raw_iron", {task["count"]})'
            if task['furnace_probe'] == 'short':
                first = await self.act(smelt)
                status, seen = await self.call('GET', '/observe')
                self.trace('fuel_shortage', inventory=seen.get('inventory'), drops=seen.get('surroundings'))
                if (status != 200 or seen.get('inventory', {}).get('raw_iron') != task['count']
                        or 'need 2' not in first.get('output', '')):
                    raise RuntimeError('Expected insufficient wood fuel before replenishment')
                await self.act('!craftRecipe("oak_planks", 1)')
            result = await self.act(smelt)
            self.trace('furnace_retry' if task['furnace_probe'] == 'short' else 'furnace_loaded',
                       output=result.get('output'))
            self.completed_at = time.time()
            return
        if task.get('search_range'):
            for radius in (256, 511):
                started = time.monotonic()
                event = await self.act(f'!searchForBlock("oak_log", {radius})')
                self.trace('block_search', radius=radius, seconds=round(time.monotonic() - started, 3))
                if not event.get('ok') or f'Could not find any oak_log in {radius} blocks.' not in event.get('output', ''):
                    raise RuntimeError(f'Expected an empty search area at radius {radius}')
        if task.get('recipe_query') == 'bricks':
            await self._brick_recipe_probe(task['inventory'])
            self.completed_at = time.time()
            return
        if task.get('recipe_query'):
            reply = await self.act('!getCraftingPlan("wooden_axe", 2)')
            output = reply.get('output', '')
            items = task.get('craft_items')
            method = 'craftItems' if items else 'craftRecipe'
            expected = [f'{method}("stick", {4 if items else 1})', 'birch_planks ×2', 'stick ×4',
                        f'{method}("wooden_axe", 2)', 'birch_planks ×6']
            if (not reply.get('query') or not all(s in output for s in expected)
                    or 'oak_log' in output or 'obtainItem' in output):
                raise RuntimeError(f'Unexpected recipe query: {reply}')
            status, seen = await self.call('GET', '/observe')
            if status != 200 or seen.get('inventory') != task['inventory']:
                raise RuntimeError('Inventory changed during the recipe query')
            for item, quantity, runs, delta in [
                ('stick', 3, 1, {'birch_planks': -2, 'stick': 4}),
                ('wooden_axe', 2, 2, {'birch_planks': -6, 'stick': -4, 'wooden_axe': 2}),
            ]:
                command = f'!{method}("{item}", {quantity if items else runs})'
                result = await self.act(command)
                craft = result.get('craft') or {}
                if items:
                    await self.check_reuse(command, result['action_id'], 'done')
                if (result.get('changed') != delta or craft.get('status') != 'complete'
                        or craft.get('reported') != runs or (items and craft.get('quantity') != quantity)):
                    raise RuntimeError(f'Unexpected result for {command}: {result}')
            self.completed_at = time.time()
            return
        if task.get('craft_results'):
            for item, requested, status, runs, delta in [
                ('wooden_axe', 1, 'blocked', 0, {}),
                ('oak_planks', 2, 'partial', 1, {'oak_log': -1, 'oak_planks': 4}),
                ('stick', 1, 'complete', 1, {'oak_planks': -2, 'stick': 4}),
            ]:
                event = await self.act(f'!craftRecipe("{item}", {requested})')
                report = event.get('craft') or {}
                expected = dict(item=item, requested=requested, status=status, reported=runs)
                if (not event.get('ok') or event.get('changed') != delta
                        or any(report.get(k) != v for k, v in expected.items())
                        or (runs < requested and report.get('reason') != 'missing_materials')):
                    raise RuntimeError(f'Unexpected craft evidence for {item}: {event}')
            self.completed_at = time.time()
            return
        if task.get('production_reuse'):
            craft = '!craftRecipe("furnace", 1)'
            smelt = '!smeltItem("raw_iron", 1)'
            first = await self.act(craft)
            await self.check_reuse(craft, first['action_id'], 'done')
            await self.act('!placeHere("furnace")')
            running = await self.act(smelt, wait=False)
            await self.check_reuse(smelt, running['action_id'], 'running')
            await self.wait_action(smelt, running['action_id'])
            fresh = await self.act(smelt)
            if fresh['action_id'] == running['action_id']:
                raise RuntimeError('Fresh smelt did not start independently')
            self.completed_at = time.time()
            return
        if task.get('collect_block') or task.get('break_probe'):
            if tool := task.get('equip_first'):
                await self.act(f'!equip("{tool}")')
                status, seen = await self.call('GET', '/observe')
                if status != 200 or seen.get('held') != tool:
                    raise RuntimeError(f'Pickup trial requires a held {tool}')
            if task.get('break_probe'):
                if task['break_probe'] == 'bedrock':
                    result = await self.act('!breakBlockAt(0, 60, 0)')
                    self.trace('bedrock_check', ok=result.get('ok'), reason=result.get('reason'))
                await self.act('!breakBlockAt(0, 62, 1)')
                start = time.monotonic()
                while True:
                    status, seen = await self.call('GET', '/observe')
                    if status != 200:
                        raise RuntimeError('Cannot observe direct break')
                    count = seen['inventory'].get('cobblestone', 0)
                    elapsed = time.monotonic() - start
                    self.trace('break_inventory', elapsed=elapsed, count=count,
                               surroundings=seen.get('surroundings'))
                    if count or elapsed >= 2:
                        break
                    await asyncio.sleep(0.1)
                self.completed_at = time.time()
                return
            await self.act(f'!collectBlocks("{task["collect_block"]}", {task["count"]})')
            await self.call('GET', '/observe')
            if task.get('return_craft'):
                await self.act('!craftRecipe("furnace", 1)')
            await self._events()
            self.completed_at = time.time()
            return
        if task.get('navigation'):
            nav = task['navigation']
            if nav['kind'] == 'come':
                await self.act(f'!goToPlayer("{self.owner}", 2)')
            elif nav['kind'] == 'follow':
                await self.act(f'!followPlayer("{self.owner}", 2)', wait=False)
                return
            else:
                status, seen = await self.call('GET', '/observe')
                args = task['body_call']['arguments']
                await self.act(f'!goToCoordinates({args["x"]}, {seen["pos"]["y"]}, {args["z"]}, 1)')
            self.completed_at = time.time()
            return
        item = task['item']
        total = task.get('inventory', {}).get(item, 0) + task['count']
        status, seen = await self.call('GET', '/observe')
        start = seen['pos']
        if task.get('stop_after_gain'):
            await self.act(f'!collectBlocks("{item}", {task["count"]})')
            return
        for _ in range(3):
            await self.act(f'!obtainItem("{item}", {total})')
            if await self.have(item, total):
                break
        if task.get('return_to_start'):
            import math
            await self.act(f'!goToCoordinates({math.floor(start["x"])}, {math.floor(start["y"])}, {math.floor(start["z"])}, 0)')
        if await self.have(item, total):
            self.completed_at = time.time()

    async def submit(self, task):
        self.task = asyncio.create_task(self._play(task))

    async def stop(self, task):
        request = uuid.uuid4().hex
        self.trace('game_call', id=request, name='minecraft_stop_moving', arguments={})
        status, r = await self.call('POST', '/stop')
        self.trace('game_result', id=request, name='minecraft_stop_moving', result=r)
        self.was_stopped = status == 200 and r.get('stopped')

    def events(self):
        if self.task and self.task.done() and not self.task.cancelled():
            self.task.result()
        return []

    def stopped(self):
        return self.was_stopped

    def failure_reason(self):
        return None

    def report_complete(self, after):
        return self.completed_at is not None and self.completed_at >= after - 5

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.token:
            await self.call('POST', '/stop')
            await self.call('POST', '/leave')


class LoopDriver:
    """The new judgement loop (agent/world_loop.py, redesign stage 2): one model, the world API as its tools.
    The task prompt and stop prompt are the owner's words, as in the conversation mode."""
    navigation_skill = 'command'

    def __init__(self, world_url, trace, exclude=(), diagnostics=None, drop_terrain=None, hide_drops=False,
                 craft_items=False, partial_edits=False, gate_view=None, show_neighbors=None, recall_note=None,
                 first_item=None, probe_column=False, support_select=None, existing_recall=False,
                 explicit_existing=False, **_):
        self.explicit_existing = explicit_existing
        self.gate_view = gate_view
        self.show_neighbors = show_neighbors
        self.probe_column = probe_column
        self.support_select = support_select
        self.recall_probe = None
        self.existing_recall = existing_recall
        from .play import ActionSummaries
        self.action_summaries = ActionSummaries()
        self.request_summaries = None
        self.recall_note = recall_note
        self.first_item = first_item
        self.partial_edits = partial_edits
        self.craft_items = craft_items
        self.drop_terrain = drop_terrain
        self.hide_drops = hide_drops
        self.diagnostics = diagnostics
        self.url, self.trace = world_url, trace
        self.exclude = list(exclude)
        self.loop = self.task = None
        self.pending = []
        self.turn_times = []
        self.last_skill = self.log_probe = None
        self.commands = {}
        self.stop_asked = None
        self.outcome = None

    def record(self, kind, **data):
        now = time.time()
        # _decide waits for the previous stream before making another request.
        if self.turn_times and kind in ('model_do', 'decision', 'model_response', 'say'):
            self.turn_times[-1][kind] = now
        if kind == 'model_request':
            self.turn_times.append({'model_request': now})
            self.request_summaries = self.action_summaries.visible(self.loop)
            # Pending agent events can be flushed after the decision. Bind evidence here instead.
            self.pending.append({'t': now, 'kind': 'model_request', **data})
        elif kind == 'decision':
            if self.request_summaries is not None:
                data['action_summaries'] = self.request_summaries
                self.request_summaries = None
            self.trace(kind, **data)
        elif kind == 'model_response':
            self.pending.append({'t': now, 'kind': 'model_response', **data})
        elif kind == 'say':
            self.pending.append({'t': now, 'kind': 'item', 'role': 'assistant', 'text': data['text']})
        elif kind in ('world_act', 'world_query', 'world_refused'):
            request = uuid.uuid4().hex
            name = {'world_act': 'minecraft_work_step', 'world_query': 'world_query'}.get(kind, 'minecraft_work_step')
            self.trace('game_call', id=request, name=name, arguments={'command': data['command']})
            if kind == 'world_refused':
                self.trace('game_result', id=request, name=name, result={'ok': False, 'status': 'refused', **(data.get('result') or {})})
            else:
                self.trace('game_result', id=request, name=name, result={'ok': True})
            if kind == 'world_act':
                self.commands[data['action_id']] = data['command']
        elif kind == 'skill':
            # Running a written skill is acting in the world (its own actions are not traced one by one).
            request = uuid.uuid4().hex
            self.trace('game_call', id=request, name='minecraft_work_step', arguments={'skill': data['name'], 'args': data.get('args')})
            self.trace('game_result', id=request, name='minecraft_work_step', result={'ok': True})
            self.trace(kind, **data)
        elif kind == 'world_stop':
            request = uuid.uuid4().hex
            self.trace('game_call', id=request, name='minecraft_stop_moving', arguments={})
            self.trace('game_result', id=request, name='minecraft_stop_moving', result=data.get('result'))
        elif kind == 'world_event':
            e = data['event']
            self.action_summaries.remember(e)
            if e.get('kind') == 'skill_done':
                self.last_skill = e
            if e.get('kind') == 'action_done':
                self.trace('game_task_result', id=f"world:{e['action_id']}", ok=bool(e.get('ok')), failed=not e.get('ok'),
                           reason=e.get('reason'), title=self.commands.get(e['action_id']))
            self.trace('world_event', event=e)
        else:
            self.trace(kind, **data)

    async def open(self):
        import world_loop
        from persona import load_persona
        import models
        if not models.is_local(world_loop.ROLE):
            raise RuntimeError('Loop benchmark requires the shared local model')
        persona = load_persona()
        instructions = '\n\n'.join([persona.instructions, persona.world_loop_instructions, persona.reply_frame])
        # The workspace placed for the trial (--workspace) is only read: stage 4 compares fixed copies.
        # Skills it writes during a trial stay in that trial's copy.
        from .lab import COMPACT_VIEWS, drop_trial_client, gate_trial_client, neighbor_trial_client
        client_type = drop_trial_client(world_loop.WorldClient, self.hide_drops) if self.drop_terrain else world_loop.WorldClient
        if self.recall_note:
            from .lab import recovery_trial_client
            client_type = recovery_trial_client(client_type, self.recall_note)
        if self.first_item:
            from .lab import inventory_order_client
            client_type = inventory_order_client(client_type, self.first_item, self.trace)
        if self.support_select is not None:
            from .support_recall import RecallProbe
            self.recall_probe = RecallProbe(world_loop.describe)
            client_type = neighbor_trial_client(client_type, True if self.existing_recall else 4,
                                                column=False if self.existing_recall else 'first',
                                                select=self.support_select, recall=self.recall_probe)
        elif self.show_neighbors is not None:
            client_type = neighbor_trial_client(client_type, self.show_neighbors, column=self.probe_column)
        if self.explicit_existing:
            from .lab import existing_count_client
            client_type = existing_count_client(client_type)
        if self.gate_view in ('hidden', *COMPACT_VIEWS):
            client_type = gate_trial_client(client_type, self.gate_view)
        client = client_type(self.url, diagnostics=self.diagnostics, craft_items=self.craft_items)
        # Break actions can have output but no summary. Match the same fact the loop sees.
        self.action_summaries.render = lambda event: world_loop.event_fact(event, self.loop.owner)
        self.loop = world_loop.WorldLoop(client, instructions, trace=self.record, learn=False,
                                         exclude=self.exclude, partial_edits=self.partial_edits)
        for _ in range(20):
            try:
                await self.loop.open()
                self.trace('available_actions', names=sorted(a['name'] for a in self.loop.actions))
                # Before the task clock, like the conversation mode's binding preparation.
                await self.loop.prepare()
                return
            except RuntimeError as exc:
                if str(exc) != 'world_busy':
                    raise
                await asyncio.sleep(0.5)
        raise RuntimeError('World API stayed busy')

    async def _run(self):
        while True:
            self.outcome = await self.loop.run()
            if self.outcome == 'step_budget':
                return
            # The benchmark owns subsequent input (the stop prompt). An end
            # decision does not end scoring, which waits for world evidence.
            await self.followup.wait()
            self.followup.clear()

    async def submit(self, task):
        if task.get('place_here'):
            self.task = asyncio.create_task(self._place_here())
            return
        if task.get('replay'):
            self.task = asyncio.create_task(self.loop._skill(task['replay'], task.get('replay_args', {'wood': 'oak'})))
            return
        self.followup = asyncio.Event()
        if 'gate_view' in task:
            self.task = asyncio.create_task(self._gate_trial(task))
        elif task.get('sample_skill'):
            self.task = asyncio.create_task(self._reread_trial(task))
        else:
            from .lab import WALL_TASKS, first_decision_client
            wall = task.get('id') in WALL_TASKS
            if wall or self.recall_probe is not None or (task.get('gate') and task.get('existing_pillars')):
                import models
                import world_loop
                client = models.client_for(world_loop.ROLE, models.create_client(world_loop.ROLE))
                self.loop.client = first_decision_client(client, self.trace, task['prompt'],
                                                         greedy=task.get('greedy_first', False), recall=self.recall_probe, wall=wall,
                                                         current_turn=lambda: self.turn_times[-1],
                                                         capture=self._capture_wall if self.log_probe else None)
            self.loop.hear(task['prompt'])
            self.task = asyncio.create_task(self._run())

    async def _place_here(self):
        # Exercise the same write/reload/run path as an autonomous decision without a model.
        name = 'place_at_feet'
        if self.loop.learn or self.loop.book.skills:
            raise ValueError('Placement check needs a fresh workspace')
        code = ("// when: 足元に置く\n// args: item\n"
                "async function main(args) { return (await act('placeHere', args.item)).placement; }")
        await self.loop._write_skill(dict(name=name, when='足元に置く', args=[], code=code))
        path = f'game/skills/{name}.js'
        version = self.loop.book.versions.get(path)
        await self.loop._load_workspace()
        book = self.loop.book
        if (not version or book.versions.get(path) != version or book.sources.get(path) != code + '\n'
                or not any(s.name == name and s.args == ['item'] for s in book.skills)):
            raise ValueError('Placement skill declaration lost on reload')
        self.last_skill = {}
        await self.loop._skill(name, {'item': 'stone_bricks'})
        event = self.last_skill
        trail = event.get('trail', [])
        step = trail[0] if len(trail) == 1 else {}
        p = step.get('placement') or {}
        verified = (event.get('ok') and event.get('version') == version and event.get('skill') == name
                    and event.get('acts') == 1 and step.get('action') == 'placeHere' and step.get('ok')
                    and step.get('args') == ['stone_bricks'] and step.get('changed') == {'stone_bricks': -1}
                    and p == event.get('result') and p.get('target') == [0, 64, 0]
                    and p.get('before') == 'air' and p.get('after') == p.get('item') == 'stone_bricks'
                    and p.get('status') == 'placed')
        self.trace('place_here_sample', version=version, reloaded=True, verified=bool(verified))
        self.outcome = 'placement_verified' if verified else 'placement_mismatch'

    async def _replay_gate(self, filename, revision, args):
        script = json.loads((Path(__file__).parent / filename).read_text(encoding='utf8'))
        name = script['name']
        await self.loop._write_skill(script)
        if self.loop.book.versions.get(f'game/skills/{name}.js') != revision:
            raise ValueError('Unexpected gate script version')
        self.loop.notes.clear()
        self.last_skill = {}
        await self.loop._skill(name, args)
        if not self.last_skill or not self.loop.skill_examples:
            raise ValueError('Missing gate execution')
        skill, version, sample = self.loop.skill_examples[-1]
        if (skill, version) != (name, revision):
            raise ValueError('Unexpected gate execution version')
        return script, sample

    async def _existing_gate(self, view):
        from .lab import EXISTING_NOTE, GATE_CALL
        revision = 'a7c71f9909724a98551e5723025fdcf772f2aa1a8a4b5d2deea3c5deb9efe47b'
        _, sample = await self._replay_gate('gate_p59.json', revision, GATE_CALL.copy())
        trail = self.last_skill.get('trail', [])
        step = trail[0] if len(trail) == 1 else {}
        p = step.get('placement', {})
        if (sample.get('acts') != 1 or sample.get('reported') != '柱の設置に失敗: (3, 64, 1)'
                or sample.get('before') != {'stone_bricks': 3} or sample.get('after') != sample['before']
                or not step.get('ok') or step.get('changed') != {}
                or p.get('target') != [3, 64, 1] or p.get('status') != 'already_present'
                or any(p.get(k) != 'stone_bricks' for k in ('item', 'before', 'after'))):
            raise ValueError('Unexpected existing pillar execution')
        if view == 'existing_note':
            self.loop.notes.append(EXISTING_NOTE)
        return revision

    async def _gate_trial(self, task):
        # Reproduce the initial build inside the task clock, with no model calls.
        from .lab import (ARG_VIEWS, COMPACT_VIEWS, EXISTING_VIEWS, GATE_CALL, MASKED_VIEWS,
                          PLACEMENT_FIELDS, gate_call_record, placement_alignment)
        if self.loop.learn or self.loop.book.skills:
            raise ValueError('Gate recovery needs a fresh workspace')
        view = task['gate_view']
        args = GATE_CALL.copy() if view in ARG_VIEWS else {}
        version = 'e0cb7066e4a69a62cedba973cdb3eff1ef672e5bd63ebc8373d1d2c81030dfd0'
        script, sample = await self._replay_gate('gate_p52.json', version, args)
        digest = self.last_skill.get('operation_digest') or ''
        placements = [step.get('placement', {}) for step in self.last_skill.get('trail', [])]
        alignment = placement_alignment(self.last_skill['trail']) if view == 'alignment' else ''
        if ([p.get('status') for p in placements] != ['placed'] * 4 + ['not_placed'] * 3
                or any(p.get('reason') != 'no_support' for p in placements[4:])
                or self.last_skill.get('placement_review', {}).get('missing') != 3
                or sample.get('reported') != '門の建設完了'
                or sample.get('acts') != 7
                or sample.get('before') != task['inventory'] or sample.get('after') != {'stone_bricks': 3}
                or bool(digest) != (view in COMPACT_VIEWS)
                or (view == 'alignment' and (not alignment or not digest.endswith(alignment)))
                or (view in MASKED_VIEWS and (digest.count('未設置') != 3
                    or any(str(tuple(p['target'])) in digest for p in placements[4:])
                    or any(str(tuple(p['target'])) not in digest for p in placements[:4])))
                or digest.endswith(PLACEMENT_FIELDS) != (view == 'status')
                or bool(sample.get('observation_note')) != (view != 'hidden')):
            raise ValueError('Unexpected gate execution')
        if view in ARG_VIEWS:
            if script['args'] or args != GATE_CALL:
                raise ValueError('Unexpected gate argument declaration or call')
            self.loop.notes.append(gate_call_record(args, script['args'], view == 'args_note'))
        if view in EXISTING_VIEWS:
            version = await self._existing_gate(view)
        self.trace('gate_sample', version=version, shown=bool(self.last_skill.get('observation_note')), view=view)
        self.loop.hear(task['prompt'])
        await self._run()

    async def _reread_trial(self, task):
        # Both arms start with the same no-op execution inside the task clock.
        name = task['sample_skill']
        version = task['sample_version']
        if self.loop.learn or self.loop.book.versions.get(f'game/skills/{name}.js') != version:
            raise ValueError('Expected the frozen skill and learning disabled')
        await self.loop._skill(name, {'count': 2})
        if not self.loop.skill_examples:
            raise ValueError('Missing observed skill execution')
        skill, revision, sample = self.loop.skill_examples[-1]
        if ((skill, revision) != (name, version) or sample.get('acts') != 0
                or sample.get('before') != task['inventory'] or sample.get('after') != task['inventory']):
            raise ValueError('Unexpected initial skill execution')
        await self.loop.reflect()  # learn=False clears immediate notes without asking the model.
        self.loop.skill_run = (None, 0)
        if not task['show_example']:
            self.loop.skill_examples.clear()
        self.trace('sample_ready', version=version, retained=task['show_example'])
        self.loop.hear(task['prompt'])
        await self._run()

    async def stop(self, task):
        self.stop_asked = time.time()
        self.trace('owner_say', text=task['stop_prompt'])
        self.loop.hear(task['stop_prompt'])
        self.followup.set()

    @property
    def goal_state(self):
        end = self.loop.last_end if self.loop else None
        return {'task': {'state': 'succeeded'}} if end and end[1] == 'done' else {}

    def events(self):
        if self.task and self.task.done() and not self.task.cancelled():
            self.task.result()
        events, self.pending = self.pending, []
        return events

    def stopped(self):
        s = self.loop.last_stop if self.loop else None
        return bool(s and s[1] and self.stop_asked and s[0] >= self.stop_asked)

    def failure_reason(self):
        return self.outcome if self.outcome in ('step_budget', 'placement_mismatch') else None

    def _capture_wall(self, client, kwargs):
        self.log_probe.capture(client, kwargs, self.last_skill, self.loop.schema)

    def record_cutoff(self):
        # Snapshot before cancellation. Do not flush events or change the grader's inputs.
        end = self.loop.last_end
        rest = self.loop._rest
        from copy import deepcopy
        self.trace('loop_cutoff', turns=deepcopy(self.turn_times),
                   pending=[dict(kind=e['kind'], at=e['t']) for e in self.pending],
                   rest_pending=None if rest is None else not rest.done(),
                   end_at=end[0] if end else None, outcome=end[1] if end else None)

    def report_complete(self, after):
        end = self.loop.last_end if self.loop else None
        return bool(end and end[1] == 'done' and end[0] >= after - 5)

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.loop:
            await self.loop.close()
