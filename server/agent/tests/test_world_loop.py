import asyncio
import json
import sys
import unittest
from unittest.mock import AsyncMock, Mock
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import world_loop  # noqa: E402


class FakeWorld:
    def __init__(self):
        self.log = []
        self.seq = 0
        self.acts, self.checks, self.stops = [], [], 0
        self.new = asyncio.Event()
        self.next_id = 0
        self.inventory = {}

    def push(self, kind, **data):
        self.seq += 1
        self.log.append({'seq': self.seq, 'kind': kind, **data})
        self.new.set()

    async def join(self, exclude=()):
        self.excluded = list(exclude)
        return {'token': 't', 'owner': 'Hakase', 'world': 'w1'}

    async def docs(self):
        return '# docs'

    async def observe(self):
        return {'connected': True, 'pos': {'x': 0, 'y': 64, 'z': 0}, 'health': 20, 'food': 20, 'inventory': dict(self.inventory)}

    async def actions(self):
        return [{'name': n, 'query': n == 'inventory', 'params': []} for n in ('collectBlocks', 'followPlayer', 'inventory')]

    async def act(self, action, args):
        self.acts.append((action, args))
        if action == 'inventory':
            return 200, {'status': 'done', 'query': True, 'output': 'INVENTORY: none'}
        self.next_id += 1
        return 202, {'action_id': self.next_id, 'status': 'running'}

    async def stop(self):
        self.stops += 1
        return 200, {'stopped': True, 'blocked': False}

    async def check(self, predicate, args):
        self.checks.append((predicate, args))
        have = self.inventory.get(args.get('item'), 0)
        return 200, {'check_id': 'c1', 'predicate': predicate, 'result': have >= args.get('count', 1), 'observed': {'count': have}}

    async def events(self, after, wait_ms=0):
        found = [e for e in self.log if e['seq'] > after]
        if not found and wait_ms:
            self.new.clear()
            try:
                await asyncio.wait_for(self.new.wait(), wait_ms / 1000)
            except TimeoutError:
                pass
            found = [e for e in self.log if e['seq'] > after]
        return {'events': found, 'next': found[-1]['seq'] if found else after}

    async def leave(self):
        pass

    async def close(self):
        pass


class FakeModel:
    """Returns the scripted decisions in order, and records each request's last message."""

    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.seen = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.seen.append(kwargs['messages'][-1]['content'])
        value = self.decisions.pop(0)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if not kwargs.get('stream'):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], usage=None)
        return FakeStream([text[i:i + 7] for i in range(0, len(text), 7)])


class FakeStream:
    """Streamed pieces; `release` holds back everything after the decision's `do`."""

    def __init__(self, pieces):
        self.pieces = pieces
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for piece in self.pieces:
            await asyncio.sleep(0)
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=piece))], usage=None)

    async def close(self):
        self.closed = True


def act(action, *args, say=''):
    return {'do': {'kind': 'act', 'action': action, 'args': list(args)}, 'say': say}


def check(item, count):
    return {'do': {'kind': 'check', 'predicate': 'inventory_at_least', 'args': json.dumps({'item': item, 'count': count})}, 'say': ''}


def end(outcome, say=''):
    return {'do': {'kind': 'end', 'outcome': outcome}, 'say': say}


async def started(loop):
    await loop.open()
    return loop


class WorldLoopTest(unittest.IsolatedAsyncioTestCase):
    def make(self, decisions):
        world, model = FakeWorld(), FakeModel(decisions)
        said = []
        loop = world_loop.WorldLoop(world, '指示\n{docs}', client=model, on_say=said.append)
        return world, model, loop, said

    async def test_craft_finished_while_deciding_consumes_original_event_once(self):
        world, _, loop, _ = self.make([])
        await loop.open()
        loop.playing = True
        loop.trace = Mock()
        loop.reusable_actions = ['craftRecipe']
        d = act('craftRecipe', 'diamond_pickaxe', 1)['do']
        loop.running = 7
        loop.commands[7] = world_loop.command_text(d)
        world.push('action_done', action_id=7, ok=True, output='crafted')
        world.act = AsyncMock(return_value=(202, dict(action_id=7, reused=True, status='done')))
        await asyncio.wait_for(loop._do(d), 1)
        world.act.assert_awaited_once_with('craftRecipe', d['args'], reuse_action_id=7)
        self.assertIsNone(loop.running)
        self.assertEqual(loop.cursor, 1)
        self.assertEqual(loop.trace.call_args_list[0].args[0], 'world_already_done')
        world.act.return_value = 202, dict(action_id=8)
        loop._watch = AsyncMock()
        await loop._do(d)
        world.act.assert_awaited_with('craftRecipe', d['args'])
        self.assertEqual(loop.running, 8)

    async def test_cancel_before_decision_closes_stream_without_waiting_for_answer(self):
        world, model, loop, _ = self.make([])
        await loop.open()
        reading = asyncio.Event()

        class SlowStream(FakeStream):
            async def _gen(self):
                reading.set()
                await asyncio.Event().wait()
                yield None

        stream = SlowStream([])
        model.chat.completions.create = AsyncMock(return_value=stream)
        task = asyncio.create_task(loop._decide('observation'))
        await asyncio.wait_for(reading.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)
        self.assertTrue(loop._rest.cancelled())
        self.assertEqual([entry['role'] for entry in loop.history], ['user'])
        self.assertFalse(world.acts)

    async def test_only_autonomous_repeats_offer_the_running_id(self):
        world, _, loop, _ = self.make([])
        await loop.open()
        loop._watch = AsyncMock()
        loop.trace = Mock()
        d = act('collectBlocks', 'oak_log', 8)['do']
        await loop._do(d)
        world.act = AsyncMock(return_value=(202, dict(action_id=1, reused=True)))
        loop.playing = True
        await loop._do(d)
        world.act.assert_awaited_with('collectBlocks', d['args'])
        loop.reusable_actions = ['collectBlocks']
        await loop._do(d)
        world.act.assert_awaited_with('collectBlocks', d['args'], reuse_action_id=1)
        self.assertEqual(loop.trace.call_args.args[0], 'world_continued')
        self.assertEqual(loop._watch.await_count, 3)
        world.act.return_value = 202, dict(action_id=2)
        await loop._do(d)
        self.assertEqual(loop.running, 2)
        self.assertEqual(loop.trace.call_args.args[0], 'world_act')
        loop.hear('もう一度')
        await loop._do(d)
        world.act.assert_awaited_with('collectBlocks', d['args'])
        loop.inbox.clear()
        loop.playing = False
        await loop._do(d)
        world.act.assert_awaited_with('collectBlocks', d['args'])

    async def test_a_moving_action_is_waited_on_without_asking_the_model(self):
        world, model, loop, said = self.make([act('collectBlocks', 'oak_log', 8, say='集めるのです'), check('oak_log', 8), end('done', '集めました')])
        await loop.open()
        self.assertEqual(loop.system, '指示\n# docs')
        loop.hear('原木を8個集めて')
        task = asyncio.create_task(loop.run())
        await asyncio.sleep(0.05)
        self.assertEqual(len(model.seen), 1)   # waiting on the action, not asking again
        world.inventory['oak_log'] = 8
        world.push('hurt', amount=1, health=19)
        await asyncio.sleep(0.05)
        self.assertEqual(len(model.seen), 1)   # an ordinary event does not wake the loop
        world.push('action_done', action_id=1, ok=True, output='Collected 8 oak_log.')
        self.assertEqual(await asyncio.wait_for(task, 2), 'done')
        self.assertEqual(len(model.seen), 3)
        self.assertIn('博士：原木を8個集めて', model.seen[0])
        self.assertIn('操作 #1 が終わった。結果：Collected 8 oak_log.', model.seen[1])
        self.assertIn('ダメージを受けた', model.seen[1])
        self.assertIn('確かめた（inventory_at_least、確かめの番号 c1）：正しい', model.seen[2])
        self.assertEqual(said, ['集めるのです', '集めました'])

    async def test_the_owner_interrupts_a_running_action(self):
        world, model, loop, _ = self.make([act('collectBlocks', 'oak_log', 64), {'do': {'kind': 'stop'}, 'say': '止まります'}, end('done')])
        await loop.open()
        loop.hear('原木を64個集めて')
        task = asyncio.create_task(loop.run())
        await asyncio.sleep(0.05)
        loop.hear('止めて')
        self.assertEqual(await asyncio.wait_for(task, 2), 'stopped')
        self.assertIn('操作 #1（collectBlocks("oak_log", 64)）はまだ動いている。止めるときは stop。', model.seen[1])
        self.assertIn('博士：止めて', model.seen[1])
        self.assertEqual(world.stops, 1)
        self.assertTrue(loop.last_stop[1])
        self.assertEqual(len(model.seen), 2)   # stopped: waits for the owner, does not decide again
        loop.hear('ありがとう')
        self.assertEqual(await asyncio.wait_for(loop.run(), 2), 'done')
        self.assertIn('体は止まった', model.seen[2])
        self.assertIn('博士：ありがとう', model.seen[2])

    async def test_queries_answer_at_once_and_bad_decisions_are_retried(self):
        world, model, loop, _ = self.make(['not json', act('inventory'), end('done')])
        await loop.open()
        loop.hear('持ち物は？')
        self.assertEqual(await asyncio.wait_for(loop.run(), 2), 'done')
        self.assertIn('決定の形が読めなかった', model.seen[1])
        self.assertIn('INVENTORY: none', model.seen[2])

    async def test_bad_check_arguments_get_format_feedback_before_retry(self):
        for bad in ('[1]', '{broken'):
            invalid = check('stone', 1)
            invalid['do']['args'] = bad
            world, model, loop, _ = self.make([invalid, check('stone', 1), end('done')])
            await loop.open()
            loop.hear('持ち物は？')
            self.assertEqual(await asyncio.wait_for(loop.run(), 2), 'done')
            self.assertIn('check の args', model.seen[1])
            self.assertIn(r'"args":"{\"key\":1}"', model.seen[1])
            self.assertEqual(world.checks, [('inventory_at_least', {'item': 'stone', 'count': 1})])

    def test_invalid_write_reports_the_kind_only_when_available(self):
        text = json.dumps({'do': {'kind': 'write_skill', 'code': 'private'}, 'say': ''})
        for coding in (True, False):
            schema = world_loop.make_schema([], coding=coding)
            with self.assertRaises(world_loop.jsonschema.ValidationError) as failure:
                world_loop.decode(text, schema)
            self.assertEqual(world_loop.invalid_decision(text, schema, failure.exception),
                             dict(operation='write_skill' if coding else None, reason='schema'))

    async def test_invalid_decisions_report_only_known_kinds_and_early_delivery(self):
        decisions = ['not json', {'do': {'kind': 'private'}, 'say': ''},
                     {'do': {'kind': 'wait', 'seconds': 61}, 'say': ''},
                     {'do': {'kind': 'act', 'action': 'inventory', 'args': []}, 'say': 42},
                     end('done')]
        world, _, loop, _ = self.make(decisions)
        await loop.open()
        loop.trace = Mock()
        loop.hear('持ち物は？')
        self.assertEqual(await asyncio.wait_for(loop.run(), 2), 'done')
        failures = [c.kwargs for c in loop.trace.call_args_list if c.args[0] == 'model_invalid']
        self.assertEqual(failures, [
            dict(reason='json', operation=None, early_do=False),
            dict(reason='schema', operation=None, early_do=False),
            dict(reason='arguments', operation='wait', early_do=False),
            dict(reason='schema', operation='act', early_do=True),
        ])
        self.assertEqual(world.acts, [('inventory', [])])

    async def test_owner_words_only_repeated_for_current_run_and_not_saved(self):
        _, model, loop, _ = self.make([act('inventory'), end('done'), act('inventory'), end('done')])
        await loop.open()
        for words in ('道具の確認', '材料の確認'):
            loop.hear(words)
            await loop.run()
            self.assertNotIn('再掲', model.seen[-2])
            self.assertTrue(model.seen[-1].endswith('博士の言葉（再掲）：' + words))
        self.assertNotIn('道具の確認', model.seen[-1])
        self.assertFalse(any('再掲' in m['content'] for m in loop.history))

    def test_decision_records_only_block_names_in_the_spatial_description(self):
        from world_facts import decision_evidence, describe
        seen = dict(connected=True, blocks={})
        self.assertEqual(decision_evidence(seen)['block_names_before'], [])
        seen['blocks'] = {f'block_{i}': i for i in range(21)}
        names = decision_evidence(seen)['block_names_before']
        self.assertEqual(names, list(seen['blocks'])[:20])
        self.assertIn('、'.join(names), describe(seen))
        self.assertNotIn('block_20', describe(seen))
        self.assertNotIn('block_names_before', decision_evidence(dict(seen, summary='other')))

    def test_owner_distance_is_only_recorded_when_shown(self):
        from world_facts import decision_evidence
        owner = dict(name='owner', distance=16, visible=True)
        seen = dict(connected=True, owner_seen=owner)
        self.assertEqual(decision_evidence(seen)['owner_distance_before'], 16)
        owner['visible'] = False
        self.assertNotIn('owner_distance_before', decision_evidence(seen))

    async def test_decision_inventory_matches_the_visible_observation(self):
        for summary in ('', 'game summary'):
            world, model, loop, _ = self.make([end('done')])
            seen = await world.observe()
            world.diagnostics = 'materials'
            seen.update(inventory={'oak_planks': 8}, pos=dict(x=0.5, y=64, z=-2.4), summary=summary, surroundings='visible wall',
                        owner_seen={'name': 'owner', 'visible': False})
            world.observe = AsyncMock(return_value=seen)
            await loop.open()
            loop.trace = Mock()
            loop.hear('確認')
            await loop.run()
            decision, = [c.kwargs for c in loop.trace.call_args_list if c.args[0] == 'decision']
            self.assertEqual('oak_planks 8' in model.seen[0], not summary)
            self.assertEqual(decision.get('inventory_before'), None if summary else {'oak_planks': 8})
            self.assertEqual('x=0.5 y=64 z=-2.4' in model.seen[0], not summary)
            self.assertEqual(decision.get('position_before'), None if summary else [0.5, 64, -2.4])
            self.assertEqual('visible wall' in model.seen[0], not summary)
            self.assertEqual(decision.get('surroundings_before'), None if summary else 'visible wall')
            self.assertIs(decision.get('owner_visible_before'), None if summary else False)

    async def test_a_refused_action_is_told_back(self):
        world, model, loop, _ = self.make(['{"do": {"kind": "act", "action": "newAction", "args": []}, "say": ""}',
                                           act('collectBlocks', 'oak_log', 1), end('cannot')])
        world.act = lambda action, args: asyncio.sleep(0, (400, {'error': 'bad_args', 'detail': 'Invalid block type'}))
        await loop.open()
        loop.hear('何かして')
        self.assertEqual(await asyncio.wait_for(loop.run(), 2), 'cannot')
        self.assertIn('決定の形が読めなかった', model.seen[1])   # not in the world's list of actions
        self.assertIn('操作 collectBlocks("oak_log", 1) は受け付けられなかった：bad_args Invalid block type', model.seen[2])

    async def test_following_continues_after_end_until_the_owner_speaks(self):
        world, model, loop, _ = self.make([act('followPlayer', 'Hakase', 2), end('done', 'ついて行きます'),
                                           {'do': {'kind': 'stop'}, 'say': ''}, end('waiting_owner')])
        await loop.open()
        loop.hear('ついてきて')
        task = asyncio.create_task(loop.run())
        await asyncio.sleep(0.1)
        self.assertEqual(len(model.seen), 1)
        world.push('action_done', action_id=1, ok=False, reason='replaced')
        await asyncio.sleep(0.1)
        # The action ended on its own: the loop looks again.
        self.assertEqual(len(model.seen), 2)
        task.cancel()

    async def test_the_body_moves_before_the_words_are_written(self):
        world, model, loop, said = self.make([])
        await loop.open()
        gate = asyncio.Event()
        text = json.dumps({'do': {'kind': 'stop'}, 'say': 'わかりました、止まります'}, ensure_ascii=False)
        at = text.index('"say"')

        class Slow(FakeStream):
            async def _gen(self):
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text[:at + 6]))], usage=None)
                await gate.wait()
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text[at + 6:]))], usage=None)

        async def create(**kwargs):
            return Slow([])
        model.chat.completions.create = create
        loop.hear('止めて')
        task = asyncio.create_task(loop.run())
        for _ in range(50):
            await asyncio.sleep(0.01)
            if world.stops:
                break
        self.assertEqual(world.stops, 1)
        self.assertEqual(said, [])
        gate.set()
        await asyncio.sleep(0.05)
        self.assertEqual(said, ['わかりました、止まります'])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def test_early_do_needs_a_whole_valid_do(self):
        schema = world_loop.make_schema([{'name': 'collectBlocks'}])
        self.assertIsNone(world_loop.early_do('{"do": {"kind": "stop"}', schema))
        self.assertEqual(world_loop.early_do('{"do": {"kind": "stop"}, "say": "わか', schema), {'kind': 'stop'})
        self.assertIsNone(world_loop.early_do('{"do": {"kind": "act", "action": "dig", "args": []}, "say": "', schema))

    def test_the_owner_position_is_described(self):
        seen = {'connected': True, 'pos': {'x': 0, 'y': 64, 'z': 0}, 'health': 20, 'food': 20, 'inventory': {},
                'owner_seen': {'name': 'Hakase', 'visible': True, 'pos': {'x': 20, 'y': 64, 'z': 0}, 'distance': 20}}
        self.assertIn('博士（Hakase）は x=20 y=64 z=0、ここから 20 ブロック。', world_loop.describe(seen))
        seen['owner_seen'] = {'name': 'Hakase', 'visible': False}
        self.assertIn('博士（Hakase）は見える所にいない。', world_loop.describe(seen))
        seen['surroundings'] = '落下物 ×2'
        self.assertIn('落下物 ×2', world_loop.describe(seen))
        self.assertNotIn('落下物', world_loop.describe(dict(seen, connected=False)))

    async def test_typed_check_is_sent_once_as_an_object(self):
        decision = check('glass', 4)
        decision['do']['args'] = {'item': 'glass', 'count': 4}
        world, model, loop, _ = self.make([decision, end('done')])
        world.predicates = ['inventory_at_least']
        world.check_args = {'inventory_at_least': [{'item': 'string', 'count': 'integer'}]}
        await loop.open()
        loop.hear('ガラスの数を確認して')
        self.assertEqual(await asyncio.wait_for(loop.run(), 2), 'done')
        self.assertEqual(world.checks, [('inventory_at_least', {'item': 'glass', 'count': 4})])
        self.assertEqual(len(model.seen), 2)

    async def test_check_forms_are_closed_and_reset_with_world_actions(self):
        client = world_loop.WorldClient('http://example.invalid')
        self.addAsyncCleanup(client.close)
        forms = {'near': [{'x': 'number'}, {'x': 'number', 'y': 'number'}]}
        client._call = AsyncMock(side_effect=[
            (200, dict(actions=[], checks=['near', 'old'], check_args=forms)),
            (200, dict(actions=[], checks=['near'])),
        ])
        await client.actions()
        schema = world_loop.make_schema([], predicates=client.predicates, check_args=client.check_args)
        def decode(name, args):
            return world_loop.decode_do(dict(kind='check', predicate=name, args=args), schema)
        self.assertEqual(decode('old', '{"x":1}')['args'], {'x': 1})
        for args in ({'x': 1.5}, {'x': 1, 'y': 2}):
            self.assertEqual(decode('near', args)['args'], args)
        for args in ({}, {'x': True}, {'x': 1, 'z': 2}, '{"x":1}'):
            with self.assertRaises(world_loop.jsonschema.ValidationError):
                decode('near', args)
        await client.actions()
        self.assertEqual(client.check_args, {})
        for bad in (None, {'extra': [{}]}, {'near': []}, {'near': [{'x': 'object'}]}):
            client._call = AsyncMock(return_value=(200, dict(actions=[], checks=['near'], check_args=bad)))
            with self.assertRaises(ValueError):
                await client.actions()

    def test_check_arg_names_are_not_schema_keywords(self):
        schema = world_loop.make_schema([], predicates=['compare'],
            check_args={'compare': [{'const': 'integer', 'enum': 'string'}]})
        strict = world_loop.response_format(schema)['json_schema']['schema']
        value = dict(do=dict(kind='check', predicate='compare', args={'const': 4, 'enum': 'item'}), say='')
        world_loop.jsonschema.validate(value, strict)

    async def test_checks_are_scoped_to_world_actions(self):
        client = world_loop.WorldClient('http://example.invalid')
        self.addAsyncCleanup(client.close)
        client._call = AsyncMock(side_effect=[
            (200, dict(actions=[], checks=['can_defeat', 'incoming_damage', 'can_defeat'])),
            (200, dict(actions=[], checks=[])),
            (200, dict(actions=[])),
            (200, dict(actions=[], checks='invalid')),
        ])

        async def allowed():
            actions = await client.actions()
            schema = world_loop.make_schema(actions, predicates=client.predicates)
            options = schema['properties']['do']['anyOf']
            return [o['properties']['predicate']['enum'] for o in options if 'predicate' in o['properties']]

        self.assertEqual(await allowed(), [['can_defeat', 'incoming_damage']])
        self.assertEqual(await allowed(), [])
        self.assertEqual(await allowed(), [world_loop.PREDICATES])
        with self.assertRaises(ValueError):
            await allowed()

    async def test_unconfirmed_stop_keeps_active_action(self):
        world = FakeWorld()
        world.stop = AsyncMock(return_value=(200, {'stopped': False}))
        loop = await started(world_loop.WorldLoop(world, 'test', client=FakeModel([])))
        loop.running = 3
        await loop._do({'kind': 'stop'})
        self.assertEqual(loop.running, 3)

    async def test_legacy_table_without_workspace_is_probed_once(self):
        from persona import load_persona
        persona = load_persona()
        for meta, expected in [({}, []), ({'checks': ['can_defeat']}, ['can_defeat'])]:
            client = world_loop.WorldClient('http://example.invalid')
            self.addAsyncCleanup(client.close)
            client._call = AsyncMock(side_effect=[
                (200, dict(token='seat')), (200, 'board rules'),
                (200, dict(actions=[dict(name='pass')], **meta)), (404, {}),
            ])
            loop = world_loop.WorldLoop(client, persona.world_loop_instructions, play_note=persona.world_play_note)
            await loop.open()
            await loop.reflect()
            self.assertEqual(client._call.await_count, 4)
            self.assertNotIn('write_skill', loop.system)
            self.assertNotIn('作業場', loop.play_note)
            self.assertEqual(client.predicates, expected)

    async def test_requested_diagnostics_must_be_acknowledged(self):
        client = world_loop.WorldClient('http://example.invalid', diagnostics='pickup')
        self.addAsyncCleanup(client.close)
        client._call = AsyncMock(side_effect=[(200, dict(token='seat')), (200, dict(ok=True))])
        with self.assertRaisesRegex(RuntimeError, 'diagnostics unavailable'):
            await client.join()
        self.assertIsNone(client.token)
        self.assertEqual(client._call.await_args_list[0].args[2], {'diagnostics': 'pickup'})

    async def test_item_quantities_require_explicit_support(self):
        client = world_loop.WorldClient('http://example.invalid', craft_items=True)
        self.addAsyncCleanup(client.close)
        client._call = AsyncMock(side_effect=[(200, dict(token='seat')), (200, dict(ok=True))])
        with self.assertRaisesRegex(RuntimeError, 'quantity mode unavailable'):
            await client.join()
        self.assertIsNone(client.token)
        self.assertEqual(client._call.await_args_list[0].args[2], {'craft_items': True})

    async def test_capabilities_are_scoped_and_validated(self):
        client = world_loop.WorldClient('http://example.invalid')
        self.addAsyncCleanup(client.close)
        client._call = AsyncMock(side_effect=[
            (200, dict(actions=[], capabilities=['workspace'])),
            (200, dict(actions=[])),
            (200, dict(actions=[], capabilities=['skills'])),
            (200, dict(actions=[], capabilities='invalid')),
            (200, dict(ok=False)),
            (409, {}),
        ])
        await client.actions()
        self.assertEqual(client.capabilities, {'workspace'})
        self.assertEqual(client.predicates, [])
        await client.actions()
        self.assertIsNone(client.capabilities)
        for _ in range(2):
            with self.assertRaises(ValueError):
                await client.actions()
        client.token = 'active'
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await client.leave()
            self.assertEqual(client.token, 'active')

    def test_world_summary_and_battle_events(self):
        self.assertEqual(world_loop.describe({'summary': '卓の様子'}), '卓の様子')
        self.assertEqual(world_loop.describe({'connected': False, 'summary': '古い卓'}),
                         world_loop.describe({'connected': False}))
        fact = world_loop.event_fact
        self.assertEqual(fact(dict(kind='log', lines=['a', 1, 'b']), None), 'a\nb')
        self.assertIn('3', fact(dict(kind='turn_started', turn=3), None))
        self.assertIn('リオ', fact(dict(kind='signal', name='リオ', target='敵', signal='攻撃'), None))
        self.assertIn('勝った', fact(dict(kind='battle_ended', outcome='Won'), None))
        self.assertIn('負けた', fact(dict(kind='battle_ended', outcome='Lost'), None))
        self.assertIsNone(fact(dict(kind='battle_ended', outcome='None'), None))

    def test_the_wire_schema_is_strict_and_decoding_validates(self):
        schema = world_loop.make_schema([{'name': 'collectBlocks'}])
        wire = world_loop.response_format(schema)['json_schema']['schema']
        self.assertEqual(wire['properties']['do']['anyOf'][0]['properties']['action']['enum'], ['collectBlocks'])
        for option in wire['properties']['do']['anyOf']:
            self.assertEqual(set(option['required']), set(option['properties']))
            self.assertFalse(option['additionalProperties'])
        with self.assertRaises(Exception):
            world_loop.decode(json.dumps({'do': {'kind': 'wait', 'seconds': 0}, 'say': ''}), schema)
        with self.assertRaises(Exception):
            world_loop.decode(json.dumps({'do': {'kind': 'check', 'predicate': 'inventory_at_least', 'args': '[1]'}, 'say': ''}), schema)
        d = world_loop.decode(json.dumps(check('oak_log', 3)), schema)
        self.assertEqual(world_loop.command_text({'action': 'collectBlocks', 'args': ['oak_log', 3]}), 'collectBlocks("oak_log", 3)')
        self.assertEqual(d['do']['args'], {'item': 'oak_log', 'count': 3})


if __name__ == '__main__':
    unittest.main()
