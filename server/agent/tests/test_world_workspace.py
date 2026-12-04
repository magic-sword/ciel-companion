"""作業場の読み書き・振り返り・技・自分から遊ぶ（world_workspace.py、world_loop.py の段4）"""
import asyncio
import hashlib
import json
import unittest

import world_loop
import world_workspace as ws
from tests.test_world_loop import FakeModel, FakeWorld, act, check, end


class WorkspaceWorld(FakeWorld):
    def __init__(self, files=None):
        super().__init__()
        self.files = dict(files or {})

    async def workspace_list(self):
        return 200, {'files': [{'path': p, 'bytes': len(c)} for p, c in self.files.items()]}

    async def workspace_read(self, path):
        c = self.files.get(path)
        return {'path': path, 'content': c, 'version': hashlib.sha256(c.encode()).hexdigest() if c is not None else None}

    async def workspace_write(self, path, content, base):
        current = (await self.workspace_read(path))['version']
        if current != base:
            return 409, {'error': 'conflict'}
        self.files[path] = content
        return 200, {'version': hashlib.sha256(content.encode()).hexdigest()}

    async def workspace_append(self, path, records):
        self.files[path] = self.files.get(path, '') + ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in records)
        return 200, {'appended': len(records)}


def reflection(**kw):
    base = {'knowledge_add': [], 'knowledge_change': [], 'places': [], 'skills': [], 'episode': '', 'memory': ''}
    base.update(kw)
    return base


class MergeTests(unittest.TestCase):
    def test_verified_needs_a_check_the_world_said_true(self):
        book = ws.Workbook(items=[ws.Item('木', '原木は斧で早く取れる', 'hypothesis')], available=True)
        r = reflection(knowledge_add=[{'topic': '道具', 'text': '石のつるはしは丸石3と棒2', 'tag': 'verified', 'check_id': 'c-ok'},
                                      {'topic': '道具', 'text': '作業台は板4', 'tag': 'verified', 'check_id': 'c-made-up'}],
                       knowledge_change=[{'id': 'K1', 'tag': 'refuted', 'check_id': ''}, {'id': 'K9', 'tag': 'fact', 'check_id': ''}])
        out = ws.merge(book, r, proven={'c-ok'}, actions={'collectBlocks'}, today='2026-12-04')
        self.assertEqual((out.added, out.changed, out.downgraded), (2, 1, 1))
        self.assertEqual([(i.tag, i.check) for i in book.items],
                         [('refuted', ''), ('verified', 'c-ok'), ('hypothesis', '')])
        text = ws.render_knowledge(book.items)
        self.assertEqual([(i.topic, i.text, i.tag, i.check) for i in ws.parse_knowledge(text)],
                         [(i.topic, i.text, i.tag, i.check) for i in book.items])

    def test_skills_use_known_actions_and_places_by_role(self):
        book = ws.Workbook(available=True)
        home = [{'action': 'goToCoordinates', 'args': ['@拠点', 1]}, {'action': 'inventory', 'args': []}]
        r = reflection(skills=[{'name': '拠点へ帰る', 'when': '遠くへ来たとき', 'steps': home},
                               {'name': '空を飛ぶ', 'when': '', 'steps': [{'action': 'fly', 'args': []}, {'action': 'fly', 'args': []}]},
                               {'name': '一手', 'when': '', 'steps': home[:1]},
                               {'name': 'inventory', 'when': '', 'steps': home}],
                       places=[{'name': '拠点', 'x': 10.4, 'y': 64, 'z': -3.6, 'note': '作業台'}])
        out = ws.merge(book, r, proven=set(), actions={'goToCoordinates', 'inventory'})
        self.assertEqual((out.skills, out.rejected_skills, out.places), (1, 3, 1))
        self.assertEqual(ws.resolve(book.skills[0].steps[0], book.places), ([10, 64, -4, 1], ''))
        self.assertEqual(ws.resolve(book.skills[0].steps[0], {}), (None, '拠点'))


class LoopWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def make(self, decisions, files=None, **kw):
        world, model = WorkspaceWorld(files), FakeModel(decisions)
        loop = world_loop.WorldLoop(world, '指示\n{docs}\n作業場：\n{workspace}', client=model,
                                    reflect_note='振り返る。', play_note='好きに遊ぶ。', **kw)
        return world, model, loop

    async def test_reflection_writes_the_workspace_and_starts_again_from_it(self):
        memories = []
        world, model, loop = self.make([act('collectBlocks', 'oak_log', 4), check('oak_log', 4), end('done', '集めた'),
                                        reflection(knowledge_add=[{'topic': '木', 'text': '原木は森で集まる', 'tag': 'verified', 'check_id': 'c1'}],
                                                   places=[{'name': '森', 'x': 5, 'y': 64, 'z': 5, 'note': ''}],
                                                   episode='原木を4つ集めた', memory='マイクラで初めて原木を集めた')],
                                       on_memory=memories.append)
        await loop.open()
        self.assertIn('知っていること：まだ無い。', loop.system)
        loop.hear('原木を4つ集めて')
        task = asyncio.create_task(loop.run())
        await asyncio.sleep(0.05)
        world.inventory['oak_log'] = 4
        world.push('action_done', action_id=1, ok=True, output='collected')
        self.assertEqual(await asyncio.wait_for(task, 5), 'done')
        applied = await loop.reflect()
        self.assertEqual((applied.added, applied.downgraded, applied.places), (1, 0, 1))
        self.assertIn('[verified c1] 原木は森で集まる', world.files['game/KNOWLEDGE.md'])
        self.assertEqual(json.loads(world.files['world/places.json'])['森']['x'], 5)
        self.assertIn('原木を4つ集めた', world.files['world/EPISODES.jsonl'])
        self.assertEqual(memories, ['マイクラで初めて原木を集めた'])
        self.assertIn('振り返る。', model.seen[-1])
        self.assertEqual(loop.history, [])
        self.assertIn('K1 [verified] 木：原木は森で集まる', loop.system)
        self.assertIn('- 森：x=5', loop.system)

    async def test_without_learning_the_workspace_is_only_read(self):
        world, model, loop = self.make([end('done')], learn=False,
                                       files={'game/KNOWLEDGE.md': '## 木\n- [fact] 原木は木から取れる\n'})
        await loop.open()
        self.assertIn('K1 [fact] 木：原木は木から取れる', loop.system)
        loop.hear('何か')
        await loop.run()
        self.assertIsNone(await loop.reflect())
        self.assertEqual(len(model.seen), 1)
        self.assertEqual(set(world.files), {'game/KNOWLEDGE.md'})

    async def test_a_skill_runs_its_steps_with_this_worlds_places(self):
        skill = {'name': '拠点へ帰る', 'when': '遠くへ来たとき', 'steps': [{'action': 'collectBlocks', 'args': ['@拠点']},
                                                                     {'action': 'inventory', 'args': []}]}
        world, model, loop = self.make([{'do': {'kind': 'skill', 'name': '拠点へ帰る'}, 'say': ''}, end('done')],
                                       files={'game/skills/s-1.json': json.dumps(skill, ensure_ascii=False),
                                              'world/places.json': json.dumps({'拠点': {'x': 1, 'y': 2, 'z': 3}})})
        await loop.open()
        self.assertIn('拠点へ帰る', json.dumps(loop.schema, ensure_ascii=False))
        loop.hear('帰って')
        task = asyncio.create_task(loop.run())
        await asyncio.sleep(0.05)
        self.assertEqual(world.acts, [('collectBlocks', [1, 2, 3])])
        world.push('action_done', action_id=1, ok=True, output='')
        await asyncio.wait_for(task, 5)
        self.assertEqual(world.acts[-1], ('inventory', []))
        self.assertIn('技「拠点へ帰る」の手順をすべて終えた。', model.seen[1])

    async def test_a_skill_in_another_world_says_the_place_is_missing(self):
        skill = {'name': '拠点へ帰る', 'when': '', 'steps': [{'action': 'collectBlocks', 'args': ['@拠点']},
                                                            {'action': 'inventory', 'args': []}]}
        world, model, loop = self.make([{'do': {'kind': 'skill', 'name': '拠点へ帰る'}, 'say': ''}, end('cannot')],
                                       files={'game/skills/s-1.json': json.dumps(skill, ensure_ascii=False)})
        await loop.open()
        loop.hear('帰って')
        await asyncio.wait_for(loop.run(), 5)
        self.assertEqual(world.acts, [])
        self.assertIn('このワールドに無い場所「拠点」', model.seen[1])

    async def test_the_same_skill_three_times_in_a_row_is_not_run(self):
        skill = {'name': '木を2回', 'when': '', 'steps': [{'action': 'inventory', 'args': []}, {'action': 'inventory', 'args': []}]}
        pick = {'do': {'kind': 'skill', 'name': '木を2回'}, 'say': ''}
        world, model, loop = self.make([pick, pick, pick, end('done')],
                                       files={'game/skills/s-1.json': json.dumps(skill, ensure_ascii=False),
                                              'game/skills/s-2.json': json.dumps({'name': 'inventory', 'when': '', 'steps': skill['steps']})})
        await loop.open()
        self.assertEqual([s.name for s in loop.book.skills], ['木を2回'])   # 操作と同じ名前の技は読まない
        loop.hear('木を集めて')
        await asyncio.wait_for(loop.run(), 5)
        self.assertEqual(len(world.acts), 4)
        self.assertIn('3回続けて選んだので、今回は実行しなかった', model.seen[3])

    async def test_play_starts_with_the_play_note_and_the_owner_comes_first(self):
        world, model, loop = self.make([act('collectBlocks', 'oak_log', 1), end('done'), end('done')])
        await loop.open()
        task = asyncio.create_task(loop.play())
        await asyncio.sleep(0.05)
        self.assertIn('好きに遊ぶ。', model.seen[0])
        loop.hear('ちょっと来て')
        await asyncio.sleep(0.05)
        world.push('action_done', action_id=1, ok=True, output='')
        self.assertEqual(await asyncio.wait_for(task, 5), 'done')
        self.assertIn('博士：ちょっと来て', model.seen[1])


if __name__ == '__main__':
    unittest.main()
