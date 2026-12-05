"""会話の終わりの振り返り：メモ・関係・好みを1回の推論で書く（core_reflect.py、段4）"""
import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import core_reflect
from core_memory import OWNER_ID, Relationship, TextStore
from owner import OwnerBook

OWNER = SimpleNamespace(person_id=OWNER_ID)


class FakeHistory:
    def __init__(self, lines):
        self.lines = lines

    def personal_lines(self):
        return self.lines


class FakeClient:
    def __init__(self, *results):
        self.results = list(results)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.requests.append(json.loads(kwargs['messages'][-1]['content']))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(self.results.pop(0), ensure_ascii=False)))],
                               usage=None)


class FakeDiary:
    def __init__(self, added=0):
        self.added = added

    async def drain(self):
        pass


def turn(text):
    return SimpleNamespace(role='user', text=text, owner=OWNER)


async def no_service(operation, handler):
    return await handler()


class CoreReflectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = TextStore(Path(self.dir.name), owner_name='ハカセ')
        self.addAsyncCleanup(self.store.close)
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_notes(OWNER_ID, snap, ['紅茶が好き', '旅行の予定がある'], {}, [])
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_relationship(OWNER_ID, snap, Relationship(stage=1, feeling='話すと楽しい', sessions=5, stage_sessions=3))
        self.book = OwnerBook(self.store)
        await self.book.load()
        patcher = patch.object(core_reflect, 'run_memory_job', no_service)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, client, lines, diary=None):
        r = core_reflect.CoreReflector(self.book, self.store, diary or FakeDiary(), FakeHistory(lines), '指示', '芯', client=client)
        for _, _, text in lines:
            r.on_turn(turn(text))
        return r

    async def test_one_call_at_the_end_writes_notes_and_the_relationship(self):
        lines = [(OWNER, 'ハカセ', f'話{i}') for i in range(5)]
        client = FakeClient({'notes': {'add': ['猫を飼っている'], 'update': [{'id': 1, 'text': '緑茶が好き'}], 'delete': []},
                             'relationship': {'stage_up': True, 'feeling': '猫の話がうれしかった', 'mood': ''},
                             'like_change': {'action': 'none'}})
        r = self.make(client, lines)
        r.request(OWNER_ID, '来週テスト')
        self.assertEqual(await r.flush(), 'done')
        self.assertEqual(len(client.requests), 1)
        sent = client.requests[0]
        self.assertTrue(sent['end'])
        self.assertTrue(sent['relationship']['can_stage_up'])   # 3+この会話 >= 顔なじみから上がる 4
        self.assertEqual(sent['requested_notes'], ['来週テスト'])
        self.assertFalse(sent['growth']['may_change'])          # 新しい出来事が無い
        self.assertEqual(sorted(t for _, t in await self.store.notes(OWNER_ID)), sorted(['緑茶が好き', '旅行の予定がある', '猫を飼っている']))
        rel = await self.store.relationship(OWNER_ID)
        self.assertEqual((rel.stage, rel.stage_sessions, rel.sessions, rel.feeling), (2, 0, 6, '猫の話がうれしかった'))

    async def test_a_forget_request_removes_the_note_at_once_and_leaves_the_rest_for_the_end(self):
        client = FakeClient({'notes': {'add': [], 'update': [], 'delete': [2]},
                             'relationship': {'stage_up': True, 'feeling': 'x', 'mood': ''}, 'like_change': {'action': 'none'}})
        r = self.make(client, [(OWNER, 'ハカセ', '旅行の話は忘れて')])
        r.forget(OWNER_ID, '旅行の話')
        await asyncio.gather(*r._tasks)
        self.assertEqual([t for _, t in await self.store.notes(OWNER_ID)], ['紅茶が好き'])
        self.assertFalse(client.requests[0]['end'])
        self.assertEqual(client.requests[0]['forget_requests'], ['旅行の話'])
        self.assertEqual((await self.store.relationship(OWNER_ID)).feeling, '話すと楽しい')

    async def test_nothing_said_means_no_call(self):
        client = FakeClient()
        self.assertEqual(await self.make(client, []).flush(), 'skip')
        self.assertEqual(client.requests, [])

    async def test_a_like_grows_only_with_evidence_from_two_days(self):
        now = datetime.now(timezone.utc)
        await self.store.add_ciel_event('歌', '歌を聴かせてもらった', 100)
        await self.store.add_ciel_event('歌', 'また歌を聴かせてもらった', 100)
        rows = await self.store.ciel_events(10)
        lines = [(OWNER, 'ハカセ', f'話{i}') for i in range(3)]
        grow = {'action': 'add', 'id': None, 'kind': 'like', 'text': 'ゆっくりした歌', 'why': '何度も聴いて', 'evidence': [r[0] for r in rows]}
        client = FakeClient({'notes': {}, 'relationship': {}, 'like_change': grow})
        self.assertEqual(await self.make(client, lines, FakeDiary(added=2)).flush(), 'done')
        self.assertTrue(client.requests[0]['growth']['may_change'])
        self.assertEqual(await self.store.ciel_likes(), [])     # 同じ日の出来事だけなので見送る


if __name__ == '__main__':
    unittest.main()
