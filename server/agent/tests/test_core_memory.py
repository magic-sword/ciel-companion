"""中核の記憶（テキスト）と、博士ひとりの帳簿"""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

import core_memory
from core_memory import OWNER_ID, Relationship, TextStore
from owner import OwnerBook


class TextStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = TextStore(Path(self.dir.name), owner_name='ハカセ')
        self.addAsyncCleanup(self.store.close)

    async def test_notes_round_trip_through_markdown(self):
        snap = await self.store.memory_snapshot(OWNER_ID)
        self.assertTrue(await self.store.apply_notes(OWNER_ID, snap, ['ミルクティーが好き', '金曜に発表'], {}, []))
        snap = await self.store.memory_snapshot(OWNER_ID)
        self.assertEqual(snap['notes'], [[1, 'ミルクティーが好き'], [2, '金曜に発表']])
        self.assertTrue(await self.store.apply_notes(OWNER_ID, snap, ['猫を飼っている'], {1: '紅茶が好き'}, [2]))
        self.assertEqual(await self.store.notes(OWNER_ID), [(1, '紅茶が好き'), (2, '猫を飼っている')])
        text = (Path(self.dir.name) / 'hakase.md').read_text(encoding='utf-8')
        self.assertIn('# ハカセ', text)
        self.assertIn('紅茶が好き', text)
        # 人が直したファイルもそのまま読む
        (Path(self.dir.name) / 'hakase.md').write_text(text.replace('紅茶', '緑茶'), encoding='utf-8')
        self.assertEqual((await self.store.notes(OWNER_ID))[0][1], '緑茶が好き')

    async def test_stale_snapshot_is_refused(self):
        snap = await self.store.memory_snapshot(OWNER_ID)
        self.assertTrue(await self.store.apply_notes(OWNER_ID, snap, ['a'], {}, []))
        self.assertFalse(await self.store.apply_notes(OWNER_ID, snap, ['b'], {}, []))
        self.assertFalse(await self.store.apply_relationship(OWNER_ID, snap, Relationship(stage=1)))

    async def test_notes_keep_the_newest(self):
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_notes(OWNER_ID, snap, [f'n{i}' for i in range(core_memory.MAX_NOTES + 3)], {}, [])
        notes = await self.store.notes(OWNER_ID)
        self.assertEqual(len(notes), core_memory.MAX_NOTES)
        self.assertEqual(notes[0][1], 'n3')

    async def test_relationship_and_forget(self):
        snap = await self.store.memory_snapshot(OWNER_ID)
        r = Relationship(stage=2, feeling='一緒に塔を建てて楽しかった', mood='少し拗ねている', sessions=9, stage_sessions=3)
        self.assertTrue(await self.store.apply_relationship(OWNER_ID, snap, r))
        self.assertEqual(await self.store.relationship(OWNER_ID), r)
        self.assertTrue(await self.store.request_forget(OWNER_ID, '旅行の話'))
        snap = await self.store.memory_snapshot(OWNER_ID)
        self.assertTrue(snap['blocked'])
        self.assertEqual(snap['relationship'].feeling, '')
        self.assertEqual(snap['relationship'].stage, 2)
        self.assertFalse(await self.store.apply_relationship(OWNER_ID, snap, r))
        self.assertTrue(await self.store.apply_notes(OWNER_ID, snap, [], {}, []))
        self.assertFalse((await self.store.memory_snapshot(OWNER_ID))['blocked'])

    async def test_touch_does_not_change_the_version(self):
        before = await self.store.versions()
        await self.store.touch(OWNER_ID)
        self.assertEqual(await self.store.versions(), before)
        self.assertIsNotNone((await self.store.load_all())[0][3])

    async def test_diary_events_and_invalidation(self):
        await self.store.add_ciel_event('touch', 'なでてもらった', 200)
        await self.store.add_ciel_event('minecraft', '拠点を作った', 200, memory_kind='game_place', world='w1', ref='p1')
        events = await self.store.ciel_events(5)
        self.assertEqual([e[3] for e in events], ['拠点を作った', 'なでてもらった'])
        self.assertEqual(events[0][2], 'minecraft')
        self.assertEqual(await self.store.invalidate_memories('p1'), 1)
        self.assertEqual(await self.store.invalidate_memories('p1'), 0)
        cands = await self.store.recall_candidates('m', 'w1', None)
        place = next(c for c in cands if c.ref == 'p1')
        self.assertIsNotNone(place.invalidated_at)
        self.assertEqual(len(await self.store.recall_candidates('m', 'other', None)), 1)

    async def test_likes_in_markdown_with_history(self):
        evidence = [{'id': 1, 'date': '2026-12-01', 'text': '歌を聴いた'}, {'id': 2, 'date': '2026-12-02', 'text': 'また聴いた'}]
        i = await self.store.change_ciel_like('add', None, 'like', '歌を聴くこと', '何度も聴かせてもらった', evidence)
        likes = await self.store.ciel_likes()
        self.assertEqual(likes, [(i, 'like', '歌を聴くこと', '何度も聴かせてもらった', evidence)])
        self.assertIsNotNone(await self.store.last_like_change())
        await self.store.change_ciel_like('remove', i, 'like', '歌を聴くこと', '', evidence)
        self.assertEqual(await self.store.ciel_likes(), [])
        j = await self.store.change_ciel_like('add', None, 'curious', '海', '', [])
        self.assertGreater(j, i)   # 外した番号を使い回さない
        self.assertIsNone(await self.store.change_ciel_like('update', 999, 'like', 'x', '', []))

    async def test_index_for_memories_and_notes(self):
        await self.store.add_ciel_event('song', '歌を聴いた', 200)
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_notes(OWNER_ID, snap, ['紅茶が好き'], {}, [])
        todo = await self.store.unindexed('m', True, 10)
        self.assertEqual({t['id'] for t in todo}, {'mem:1', 'note:1'})
        for t in todo:
            doc = core_memory.doc(t['text'], 'きっかけ')
            await self.store.set_index(t['id'], t['text'], 'きっかけ', np.ones(3, dtype=np.float32), 'm', doc)
        self.assertEqual(await self.store.unindexed('m', True, 10), [])
        self.assertEqual(len(await self.store.unindexed('other', True, 10)), 2)
        cands = await self.store.recall_candidates('m', None, OWNER_ID)
        self.assertEqual({c.id for c in cands}, {'mem:1', 'note:1'})
        self.assertTrue(all(c.embedding is not None and c.keys == 'きっかけ' for c in cands))
        self.assertEqual(len(await self.store.recall_candidates('m', None, None)), 1)
        await self.store.mark_recalled(['mem:1', 'note:1'])
        # 書き直したメモは、索引を作り直す
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_notes(OWNER_ID, snap, [], {1: '緑茶が好き'}, [])
        self.assertEqual([t['id'] for t in await self.store.unindexed('m', True, 10)], ['note:1'])


class OwnerBookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = TextStore(Path(self.dir.name), owner_name='ハカセ')
        self.addAsyncCleanup(self.store.close)
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_notes(OWNER_ID, snap, ['紅茶が好き'], {}, [])
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_relationship(OWNER_ID, snap, Relationship(stage=2, feeling='楽しい'))
        self.book = OwnerBook(self.store)
        await self.book.load()

    async def test_every_voice_is_the_owner_with_memory(self):
        j = self.book.judge(None, 1.0)
        self.assertEqual(self.book.label(j), 'ハカセ')
        tag, memory = await self.book.identify_parts(j, push_notes=True)
        self.assertEqual(tag, '[発言者：ハカセ]')
        self.assertIn('紅茶が好き', memory)
        self.assertIn('仲良し', memory)
        self.assertEqual(self.book.recall_person(), OWNER_ID)
        self.assertEqual(self.book.current_person().person_id, OWNER_ID)
        self.assertIn('紅茶が好き', await self.book.recall())

    async def test_public_place_gets_only_the_stage(self):
        tag, memory = await self.book.identify_parts(self.book.judge(None, 1.0), push_notes=False)
        self.assertNotIn('紅茶', memory)
        self.assertIn('親しさ', memory)

    async def test_last_seen_is_told_once(self):
        await self.store.touch(OWNER_ID)
        book = OwnerBook(self.store)
        await book.load()
        first, _ = await book.identify_parts(book.judge(None, 1.0), push_notes=True)
        second, _ = await book.identify_parts(book.judge(None, 1.0), push_notes=True)
        self.assertIn('前に話したのは', first)
        self.assertEqual(second, '[発言者：ハカセ]')

    async def test_changed_memory_is_pushed_again(self):
        _, first = await self.book.identify_parts(self.book.judge(None, 1.0), push_notes=True)
        snap = await self.store.memory_snapshot(OWNER_ID)
        await self.store.apply_notes(OWNER_ID, snap, ['犬も好き'], {}, [])
        _, again = await self.book.identify_parts(self.book.judge(None, 1.0), push_notes=True)
        self.assertIn('犬も好き', again)

    async def test_greeting_context(self):
        about = await self.book.greeting_context(True)
        self.assertIn('ハカセ', about)
        self.assertIn('紅茶が好き', about)


if __name__ == '__main__':
    unittest.main()


class ExportTests(unittest.IsolatedAsyncioTestCase):
    async def test_postgres_rows_become_the_text_memory(self):
        import memory_export
        at = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)
        emb = '[1, 0, 0]'
        data = dict(person=7, name='ハカセ', last_seen=at,
                    notes=[(1, '紅茶が好き', at, '飲み物', '紅茶が好き', emb, 'm', '紅茶が好き\n飲み物')],
                    relationship=(2, '楽しい', '', 10, 3), forgets=[],
                    likes=[(4, 'like', '歌', 'よく聴く', [{'id': 9, 'date': '2026-11-01', 'text': '歌を聴いた'}])],
                    history=[(at, 'add', 4, 'like', '歌', 'よく聴く', [])],
                    memories=[(9, 'diary', 'song', '歌を聴いた', '音楽', 3, at, None, None, None, emb, 'm', '歌を聴いた\n音楽', None, 0),
                              (10, 'game_place', 'minecraft', '拠点', None, 4, at, 'w', 'p1', at, None, None, None, None, 0)])
        with tempfile.TemporaryDirectory() as d:
            result = memory_export.write(data, Path(d))
            self.assertEqual(result['notes'], 1)
            store = TextStore(Path(d))
            try:
                self.assertEqual(await store.notes(OWNER_ID), [(1, '紅茶が好き')])
                self.assertEqual((await store.relationship(OWNER_ID)).stage, 2)
                self.assertEqual((await store.ciel_likes())[0][2], '歌')
                self.assertEqual([e[0] for e in await store.ciel_events(5)], [10, 9])
                cands = {c.id: c for c in await store.recall_candidates('m', 'w', OWNER_ID)}
                self.assertIsNotNone(cands['mem:9'].embedding)
                self.assertIsNotNone(cands['note:1'].embedding)
                self.assertIsNotNone(cands['mem:10'].invalidated_at)
                self.assertEqual([t['id'] for t in await store.unindexed('m', True, 10)], ['mem:10'])
                await store.add_ciel_event('touch', 'なでてもらった', 200)
                self.assertEqual((await store.ciel_events(1))[0][0], 11)
            finally:
                await store.close()


class FixedMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_memory_goes_to_the_fixed_instructions_not_each_turn(self):
        with tempfile.TemporaryDirectory() as d:
            store = TextStore(Path(d), owner_name='ハカセ')
            try:
                snap = await store.memory_snapshot(OWNER_ID)
                await store.apply_notes(OWNER_ID, snap, ['紅茶が好き'], {}, [])
                snap = await store.memory_snapshot(OWNER_ID)
                await store.apply_relationship(OWNER_ID, snap, Relationship(stage=2, feeling='楽しい'))
                book = OwnerBook(store)
                await book.load()
                memory = await book.session_memory()
                self.assertIn('紅茶が好き', memory[True])
                self.assertIn('楽しい', memory[True])
                self.assertNotIn('紅茶', memory[False])
                self.assertIn('親しさ', memory[False])
                tag, per_turn = await book.identify_parts(book.judge(None, 1.0), push_notes=True)
                self.assertEqual(per_turn, '')
                self.assertTrue(tag.startswith('[発言者：ハカセ'))
            finally:
                await store.close()
