"""ゲーム中の博士の声を判断ループへ渡す（world_voice.py）"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import world_voice
from tests.test_world_loop import FakeModel, FakeWorld, act, end


class FakeMouth:
    def __init__(self):
        self.said = []

    def say(self, why, **kwargs):
        self.said.append((why, kwargs.get('text')))


def item(text, id='i1'):
    return SimpleNamespace(id=id, text_content=text)


class WorldVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def make(self, decisions):
        self.world, self.model, self.mouth = FakeWorld(), FakeModel(decisions), FakeMouth()
        with patch.object(world_voice.models, 'is_local', return_value=False):
            voice = world_voice.WorldVoice('http://x', 'system {docs}', self.mouth, world=self.world, client=self.model)
            self.assertTrue(await voice.start())
        self.addAsyncCleanup(voice.close)
        return voice

    async def test_first_say_is_the_reply_and_later_says_go_through_the_mouth(self):
        voice = await self.make([act('collectBlocks', 'oak_log', 4, say='[happy]集めてくるね！'),
                                 end('done', say='集め終わったよ')])
        reply = await voice.handle(item('木を4つ集めて'))
        self.assertEqual(reply, '[happy]集めてくるね！')
        self.assertEqual(self.world.acts, [('collectBlocks', ['oak_log', 4])])
        self.assertIn('博士：木を4つ集めて', self.model.seen[0])
        self.world.push('action_done', action_id=1, ok=True, output='collected 4')
        await asyncio.wait_for(voice._runner, 5)
        self.assertEqual(self.mouth.said, [('game', '集め終わったよ')])
        # 同じ発言にもう一度呼ばれても、決め直さない
        self.assertEqual(await voice.handle(item('木を4つ集めて')), '[happy]集めてくるね！')
        self.assertEqual(len(self.model.seen), 2)

    async def test_words_while_an_action_runs_reach_the_same_loop(self):
        voice = await self.make([act('followPlayer', 'Hakase', 3, say='ついていくね'),
                                 {'do': {'kind': 'stop'}, 'say': '止まったよ'}])
        self.assertEqual(await voice.handle(item('ついてきて', 'a')), 'ついていくね')
        reply = await voice.handle(item('止まって', 'b'))
        self.assertEqual(reply, '止まったよ')
        self.assertEqual(self.world.stops, 1)
        self.assertIn('博士：止まって', self.model.seen[1])
        self.assertIn('まだ動いている', self.model.seen[1])

    async def test_plain_stop_word_stops_before_the_model(self):
        voice = await self.make([])
        voice.on_transcribed(SimpleNamespace(is_final=True, transcript='止まって'))
        await asyncio.sleep(0.05)
        self.assertEqual(self.world.stops, 1)
        voice.on_transcribed(SimpleNamespace(is_final=True, transcript='止まってから木を集めて'))
        await asyncio.sleep(0.05)
        self.assertEqual(self.world.stops, 1)

    async def test_quiet_time_starts_play_up_to_the_daily_limit(self):
        self.world, self.model, self.mouth = FakeWorld(), FakeModel([end('done', say='花を見つけた'), end('done')]), FakeMouth()
        with patch.object(world_voice.models, 'is_local', return_value=False):
            voice = world_voice.WorldVoice('http://x', 'system {docs}', self.mouth, world=self.world, client=self.model,
                                           play_note='好きに遊ぶ。', play=(True, 0.01, 1))
            self.assertTrue(await voice.start())
        self.addAsyncCleanup(voice.close)
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.model.seen), 1)          # 1日の上限1回で止まる
        self.assertIn('好きに遊ぶ。', self.model.seen[0])
        self.assertEqual(self.mouth.said, [('game', '花を見つけた')])
        self.assertEqual(await voice.handle(item('来て')), '')
        self.assertIn('博士：来て', self.model.seen[1])

    async def test_play_needs_a_limit_unless_the_model_is_local(self):
        with patch.object(world_voice.models, 'is_local', return_value=False):
            voice = world_voice.WorldVoice('http://x', 's {docs}', FakeMouth(), world=FakeWorld(), client=FakeModel([]),
                                           play=(True, 0.01, 0))
            self.assertFalse(voice._may_play())
        with patch.object(world_voice.models, 'is_local', return_value=True):
            self.assertTrue(voice._may_play())
        await voice.world.close()

    async def test_busy_world_leaves_the_game_out(self):
        world = FakeWorld()

        async def busy(exclude=()):
            return None
        world.join = busy
        voice = world_voice.WorldVoice('http://x', 'system {docs}', FakeMouth(), world=world, client=FakeModel([]))
        self.assertFalse(await voice.start())
        self.assertFalse(voice.supported())


if __name__ == '__main__':
    unittest.main()
