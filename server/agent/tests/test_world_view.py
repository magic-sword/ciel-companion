"""判断ループの今の様子をアプリへ送る（world_view.py）"""
import asyncio
import unittest
from unittest.mock import patch

import world_view
import world_voice
from tests.test_world_loop import FakeModel, FakeWorld, act, end
from tests.test_world_voice import FakeMouth, item


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class WorldViewTests(unittest.TestCase):
    def test_new_world_resets_previous_activity(self):
        self.view.on_trace('world_joined', {'world': 'first'})
        self.view.heard()
        self.view.on_trace('decision', {'do': {'kind': 'act', 'action': 'collectBlocks'}})
        self.view.left()
        self.view.on_trace('world_joined', {'world': 'next'})
        self.assertEqual((self.view.world, self.view.action, self.view.purpose, self.view.step), ('next', '', '', 0))

    def setUp(self):
        self.sent, self.clock = [], Clock()
        self.view = world_view.WorldView(self.sent.append, clock=self.clock)

    def test_trace_becomes_a_phase_without_arguments_or_words(self):
        v = self.view
        v.on_trace('world_joined', {'world': 'hakase-world'})
        v.heard()
        v.on_trace('model_request', {'role': 'mind'})
        self.clock.now += 1.5
        v.on_trace('decision', {'do': {'kind': 'act', 'action': 'collectBlocks', 'args': ['oak_log', 4]}})
        s = self.sent[-1]
        self.assertEqual((s['phase'], s['kind'], s['action'], s['purpose'], s['step']),
                         ('acting', 'act', 'collectBlocks', 'owner', 1))
        self.assertEqual((s['v'], s['type'], s['valid_for_s'], s['world']), (1, 'world.state', 6, 'hakase-world'))
        self.assertNotIn('oak_log', str(s))   # 操作の引数は送らない
        self.assertEqual(s['phase_ms'], 0)
        self.clock.now += 2
        self.assertEqual(v.state()['phase_ms'], 2000)

    def test_revisions_grow_and_unchanged_traces_send_nothing(self):
        v = self.view
        v.on_trace('model_request', {})
        n = len(self.sent)
        v.on_trace('model_request', {})
        self.assertEqual(len(self.sent), n)
        v.on_trace('decision', {'do': {'kind': 'skill', 'name': 'gather_wood'}})
        self.assertEqual([s['revision'] for s in self.sent], sorted({s['revision'] for s in self.sent}))
        self.assertEqual(self.sent[-1]['action'], 'gather_wood')

    def test_each_kind_of_decision(self):
        cases = [({'kind': 'check', 'predicate': 'has_item'}, 'checking'), ({'kind': 'wait', 'seconds': 5}, 'waiting'),
                 ({'kind': 'edit_skill', 'name': 'x'}, 'writing'),
                 ({'kind': 'write_skill', 'name': 'x'}, 'writing'), ({'kind': 'stop'}, 'stopped'),
                 ({'kind': 'end', 'outcome': 'done'}, 'idle')]
        for do, phase in cases:
            self.view.on_trace('decision', {'do': do})
            self.assertEqual(self.sent[-1]['phase'], phase, do)
        self.view.on_trace('model_request', {'purpose': 'reflect'})
        self.assertEqual(self.sent[-1]['phase'], 'reflecting')

    def test_play_rest_failure_and_leaving(self):
        v = self.view
        v.on_trace('play', {})
        self.assertEqual(self.sent[-1]['purpose'], 'play')
        v.rest()
        self.assertEqual((self.sent[-1]['phase'], self.sent[-1]['purpose']), ('idle', ''))
        v.failed()
        self.assertEqual(self.sent[-1]['phase'], 'error')
        v.left()
        self.assertEqual(self.sent[-1]['phase'], 'left')

    def test_a_broken_notify_does_not_break_the_loop(self):
        def broken(_):
            raise RuntimeError('room closed')
        world_view.WorldView(broken).on_trace('model_request', {})


class HeartbeatTests(unittest.IsolatedAsyncioTestCase):
    async def test_heartbeat_resends_until_stopped(self):
        sent = []
        repeated = asyncio.Event()

        def record(message):
            sent.append(message)
            if len(sent) >= 2:
                repeated.set()

        view = world_view.WorldView(record)
        with patch.object(world_view, 'HEARTBEAT', 0.01):
            view.start()
            try:
                await asyncio.wait_for(repeated.wait(), timeout=2)
            finally:
                view.stop()
            n = len(sent)
            self.assertGreaterEqual(n, 2)
            await asyncio.sleep(0.03)
            self.assertEqual(len(sent), n)


class WorldVoiceViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_loop_reports_what_it_is_doing(self):
        sent = []
        world, model = FakeWorld(), FakeModel([act('collectBlocks', 'oak_log', 4, say='集めるね'), end('done')])
        with patch.object(world_voice.models, 'is_local', return_value=False):
            voice = world_voice.WorldVoice('http://x', 'system {docs}', FakeMouth(), world=world, client=model,
                                           view=world_view.WorldView(sent.append))
            self.assertTrue(await voice.start())
        self.addAsyncCleanup(voice.close)
        self.assertEqual(sent[-1]['phase'], 'idle')
        await voice.handle(item('木を4つ集めて'))
        self.assertIn(('acting', 'collectBlocks', 'owner'), [(s['phase'], s['action'], s['purpose']) for s in sent])
        world.push('action_done', action_id=1, ok=True, output='collected 4')
        await asyncio.wait_for(voice._runner, 5)
        self.assertEqual((sent[-1]['phase'], sent[-1]['purpose']), ('idle', ''))
        await voice.close()
        self.assertEqual(sent[-1]['phase'], 'left')


if __name__ == '__main__':
    unittest.main()
