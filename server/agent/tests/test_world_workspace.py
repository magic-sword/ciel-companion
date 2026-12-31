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

    async def run(self, skill, args):
        self.runs = getattr(self, 'runs', []) + [(skill, args)]
        if f'game/skills/{skill}.js' not in self.files:
            return 404, {'error': 'no_skill'}
        return 202, {'run_id': len(self.runs), 'status': 'running'}


def reflection(**kw):
    base = {'knowledge_add': [], 'knowledge_change': [], 'places': [], 'episode': '', 'memory': ''}
    base.update(kw)
    return base


class MergeTests(unittest.TestCase):
    def test_verified_needs_a_check_the_world_said_true(self):
        book = ws.Workbook(items=[ws.Item('木', '原木は斧で早く取れる', 'hypothesis')], available=True)
        r = reflection(knowledge_add=[{'topic': '道具', 'text': '石のつるはしは丸石3と棒2', 'tag': 'verified', 'check_id': 'c-ok'},
                                      {'topic': '道具', 'text': '作業台は板4', 'tag': 'verified', 'check_id': 'c-made-up'}],
                       knowledge_change=[{'id': 'K1', 'tag': 'refuted', 'check_id': ''}, {'id': 'K9', 'tag': 'fact', 'check_id': ''}])
        out = ws.merge(book, r, proven={'c-ok'}, today='2026-12-04')
        self.assertEqual((out.added, out.changed, out.downgraded), (2, 1, 1))
        self.assertEqual([(i.tag, i.check) for i in book.items],
                         [('refuted', ''), ('verified', 'c-ok'), ('hypothesis', '')])
        text = ws.render_knowledge(book.items)
        self.assertEqual([(i.topic, i.text, i.tag, i.check) for i in ws.parse_knowledge(text)],
                         [(i.topic, i.text, i.tag, i.check) for i in book.items])

    def test_edit_skill_uses_original_line_numbers_and_preserves_header(self):
        code = ws.skill_code('使う', ['n'], 'async function main(args) {\n  let n = 1;\n  n++;\n  return n;\n}')
        result = ws.edit_skill(code, [dict(start=6, end=6, code='  return n * 2;'),
                                     dict(start=4, end=5, code='  const n = args.n;')])
        self.assertEqual(result, ws.skill_code('使う', ['n'], 'async function main(args) {\n  const n = args.n;\n  return n * 2;\n}'))
        for edits in ([], [dict(start=1, end=1, code='')], [dict(start=3, end=9, code='')],
                      [dict(start=5, end=4, code='')], [dict(start=0, end=3, code='')],
                      [dict(start=4, end=5, code=''), dict(start=5, end=6, code='')]):
            with self.assertRaises(ValueError):
                ws.edit_skill(code, edits)

    def test_argument_counts_follow_the_source_version_not_cached_skill_list(self):
        path = ws.skill_path('make_it')
        book = ws.Workbook(versions={path: 'v2'}, sources={path: '// args: n, n, wood\n'})
        args = {'n': 2, 'extra': 3}
        self.assertEqual(ws.skill_argument_counts(book, 'make_it', 'v2', args),
                         dict(declared_args=2, undeclared_args=1))
        for version in ('v1', None):
            self.assertEqual(ws.skill_argument_counts(book, 'make_it', version, args), {})
        book.sources[path] = '// args:\n'
        self.assertEqual(ws.skill_argument_counts(book, 'make_it', 'v2', args),
                         dict(declared_args=0, undeclared_args=2))
        book.sources.clear()
        self.assertEqual(ws.skill_argument_counts(book, 'make_it', 'v2', args), {})

    def test_only_leading_argument_names_fill_an_empty_declaration(self):
        body = 'async function main(args) {\n// args: inside\n  return args.width;\n}'
        for header in ('// when: build\r\n// args: width, base_y\r\n', '// args: width, base_y\n'):
            source = ws.skill_code('build', [], header + body)
            self.assertEqual(ws.skill_info(source), ('build', ['width', 'base_y']))
            self.assertTrue(source.endswith(body + '\n'))
            self.assertEqual(ws.skill_info(ws.skill_code('build', ['height'], header + body))[1], ['height'])
        for header in ('', '// args: width, bad name\n', '// args: undefined,\n'):
            self.assertEqual(ws.skill_info(ws.skill_code('build', [], header + body))[1], [])

    def test_skill_files_carry_when_and_args_in_their_first_lines(self):
        code = ws.skill_code('木を集めるとき', ['count'], '// when: 古い\nasync function main(args) {\n  return 1;\n}')
        self.assertTrue(code.startswith('// when: 木を集めるとき\n// args: count\nasync function main'))
        self.assertEqual(ws.skill_info(code), ('木を集めるとき', ['count']))
        self.assertTrue(ws.skill_name_ok('get_logs', {'collectBlocks'}))
        self.assertFalse(ws.skill_name_ok('collectblocks', {'collectBlocks'}))
        self.assertFalse(ws.skill_name_ok('木を集める', set()))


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

    async def test_header_only_arguments_survive_write_and_reload(self):
        world, _, loop = self.make([])
        await loop.open()
        code = ('// when: build\n// args: left_base, right_base\n'
                'async function main(args) { return [args.left_base, args.right_base]; }')
        await loop._write_skill(dict(name='stone_gate', when='build', args=[], code=code))
        path = ws.skill_path('stone_gate')
        self.assertEqual(world.files[path], code + '\n')
        for book in (loop.book, await ws.load(world)):
            self.assertIn('stone_gate(left_base, right_base)', ws.render(book))
            self.assertEqual(ws.skill_argument_counts(book, 'stone_gate', book.versions[path],
                                                     dict(left_base={}, right_base={})),
                             dict(declared_args=2, undeclared_args=0))

    async def test_a_written_skill_can_be_run_at_once_and_reports_its_result(self):
        write = {'do': {'kind': 'write_skill', 'name': 'get_logs', 'when': '原木を集めるとき', 'args': ['count'],
                         'code': "async function main(args) {\n  return await act('collectBlocks', 'oak_log', args.count);\n}"}, 'say': ''}
        run = {'do': {'kind': 'skill', 'name': 'get_logs', 'args': '{"count": 4}'}, 'say': ''}
        world, model, loop = self.make([write, run, end('done')])
        await loop.open()
        self.assertNotIn('"skill"', json.dumps(loop.schema))
        loop.hear('原木を4つ集めて')
        task = asyncio.create_task(loop.run())
        while not getattr(world, 'runs', None):
            await asyncio.sleep(0.01)
        self.assertTrue(world.files['game/skills/get_logs.js'].startswith('// when: 原木を集めるとき\n// args: count\n'))
        self.assertIn('get_logs', json.dumps(loop.schema))
        self.assertEqual(world.runs, [('get_logs', {'count': 4})])
        world.push('action_done', action_id=1, ok=True, output='collected', in_skill=1)
        world.push('skill_done', run_id=1, skill='get_logs', ok=True, result={'ok': True}, acts=1, seconds=3.2, logs=['4つ'])
        self.assertEqual(await asyncio.wait_for(task, 5), 'done')
        self.assertIn('技「get_logs」を書いた。', model.seen[1])
        self.assertIn('技「get_logs」が終わった（操作1回、3.2秒）。戻り値：{"ok": true}', model.seen[2])
        self.assertIn('ログ：\n4つ', model.seen[2])
        self.assertNotIn('collected', model.seen[2])   # 技の中の操作は、技の終わりにまとめて知らせる

    async def test_observation_precedes_script_claim_and_survives_rereading_the_same_version(self):
        path = ws.skill_path('gate')
        world, _, loop = self.make([], files={path: 'original'})
        await loop.open()
        loop.running_skill = (1, 'gate')
        note = '技の中の設置記録：未設置3件。'
        world.push('skill_done', run_id=1, skill='gate', version=loop.book.versions[path],
                   inventory_before={'stone_bricks': 7}, inventory_after={'stone_bricks': 3},
                   observation_note=note, ok=True, result='建設完了', acts=7)
        await loop._drain()
        self.assertTrue(loop.notes[-1].startswith(note))
        self.assertIn('建設完了', loop.notes[-1])
        await loop._read_skill('gate')
        self.assertLess(loop.notes[-1].index(note), loop.notes[-1].index('建設完了'))
        world.files[path] = 'repaired'
        await loop._read_skill('gate')
        self.assertNotIn(note, loop.notes[-1])

    def test_game_log_view_keeps_original_logs_and_failure_details(self):
        from world_facts import skill_fact
        event = dict(ok=True, skill='build', logs=['wall: original'], log_view=['wall'])
        self.assertTrue(skill_fact(event).endswith('wall'))
        self.assertNotIn('original', skill_fact(event))
        self.assertEqual(event['logs'], ['wall: original'])
        self.assertNotIn('ログ', skill_fact(dict(event, log_view=[])))
        for change in (dict(ok=False), dict(log_view=[None]), dict(log_view=None)):
            self.assertIn('wall: original', skill_fact(dict(event, **change)))

    def test_digest_is_only_used_for_successful_skill_execution(self):
        from world_facts import skill_fact
        event = dict(ok=True, skill='gate', operation_digest='未設置', result='完了', logs=['詳細'])
        self.assertTrue(skill_fact(event).startswith('未設置'))
        self.assertIn('完了', skill_fact(event))
        self.assertNotIn('詳細', skill_fact(event))
        for change in (dict(ok=False), dict(operation_digest=' ')):
            self.assertIn('詳細', skill_fact(dict(event, **change)))

    async def test_reread_shows_only_matching_session_examples_even_after_history_clears(self):
        path = ws.skill_path('make_it')
        world, _, loop = self.make([], files={path: 'old'}, learn=False)
        await loop.open()
        version = loop.book.versions[path]
        for i in range(1, 7):
            loop.running_skill = (i, 'make_it')
            world.push('skill_done', run_id=i, skill='make_it', version=version, ok=True, acts=1,
                       inventory_before={'logs': i}, inventory_after={'logs': i - 1}, result=f'run{i}',
                       trail=[dict(action='build', args=['private'])], cancelled=i == 6)
            await loop._drain()
        await loop.reflect()
        self.assertFalse(loop.notes)
        await loop._read_skill('make_it')
        text = loop.notes[-1]
        self.assertIn('logs 5', text)
        self.assertIn('build', text)
        self.assertIn('run3', text)
        self.assertNotIn('run2', text)
        self.assertNotIn('run6', text)
        self.assertNotIn('private', text)
        world.files[path] = 'different'
        loop.notes.clear()
        await loop._read_skill('make_it')
        self.assertEqual(len(loop.notes), 1)
        world.files[path] = 'old'
        await loop.open()
        self.assertFalse(loop.skill_examples)

    async def changed_skill(self):
        path = ws.skill_path('try_it')
        events = []
        world, _, loop = self.make([], files={path: 'original'}, learn=False, partial_edits=True,
                                   trace=lambda k, **d: events.append((k, d)))
        await loop.open()
        await loop._write_skill(dict(name='try_it', code='bad()'))
        return world, loop, path, events

    def finished(self, loop, **outcome):
        loop.running_skill = (7, 'try_it')
        version = outcome.pop('version', loop.book.versions[ws.skill_path('try_it')])
        loop.world.push('skill_done', run_id=7, skill='try_it', version=version, **outcome)

    async def test_exception_allows_repair_then_restores_original_across_failed_rewrites(self):
        world, loop, path, events = await self.changed_skill()
        for i in range(2):
            self.finished(loop, ok=False, error_kind='exception', error='bad')
            await loop._drain()
            await loop._read_skill('try_it')
            self.assertIn('bad', world.files[path])
            if not i:
                await loop._do(dict(kind='edit_skill', name='try_it', edits=[dict(start=3, end=3, code='bad2()')]))
        await loop.reflect()
        self.assertEqual(world.files[path], 'original')
        self.assertEqual(loop.book.sources[path], 'original')
        await loop.close()
        self.assertEqual([v['ok'] for k, v in events if k == 'skill_restored'], [True])

    async def test_exit_drains_exception_and_respects_other_writers(self):
        for conflict in (True, False):
            world, loop, path, events = await self.changed_skill()
            self.finished(loop, ok=False, error_kind='exception')
            if conflict:
                world.files[path] = 'external'
            await loop.close()
            self.assertEqual(world.files[path], 'external' if conflict else 'original')
            self.assertEqual([v['ok'] for k, v in events if k == 'skill_restored'], [not conflict])

    async def test_only_a_matching_script_exception_triggers_restore(self):
        for event in (dict(ok=True, result='材料不足'), dict(ok=False, cancelled=True),
                      dict(ok=False, error='timeout'), dict(ok=False, error_kind='exception', version='old')):
            world, loop, path, events = await self.changed_skill()
            self.finished(loop, **event)
            await loop._drain()
            await loop.reflect()
            self.assertIn('bad()', world.files[path])
            self.assertFalse(any(k == 'skill_restored' for k, _ in events))

    async def test_repaired_skill_is_kept_and_becomes_the_next_fallback(self):
        world, loop, path, events = await self.changed_skill()
        self.finished(loop, ok=False, error_kind='exception')
        await loop._drain()
        await loop._write_skill(dict(name='try_it', code='fixed()'))
        self.finished(loop, ok=True)
        await loop._drain()
        await loop.reflect()
        self.assertIn('fixed()', world.files[path])
        await loop._write_skill(dict(name='try_it', code='broken()'))
        self.finished(loop, ok=False, error_kind='exception')
        await loop.close()
        self.assertIn('fixed()', world.files[path])

    async def test_partial_edit_only_after_read_and_only_on_the_read_version(self):
        path = ws.skill_path('try_it')
        original = ws.skill_code('用途', [], 'async function main() {\n  return 1;\n}')
        events = []
        world, _, loop = self.make([], files={path: original}, partial_edits=True,
                                   trace=lambda k, **d: events.append((k, d)))
        await loop.open()
        d = dict(kind='edit_skill', name='try_it', edits=[dict(start=4, end=4, code='  return 2;')])
        self.assertNotIn('edit_skill', json.dumps(loop.format))
        await loop._read_skill('try_it')
        world_loop.decode(json.dumps(dict(do=d, say='')), loop.schema)
        world.files[path] = original + '// changed\n'
        await loop._do(d)
        self.assertEqual(events[-1][1]['error'], 'conflict')
        self.assertNotIn('edit_skill', json.dumps(loop.format))
        self.assertIn('return 1;', world.files[path])
        await loop._read_skill('try_it')
        await loop._do(d)
        self.assertTrue(events[-1][1]['partial'])
        self.assertEqual(world.files[path], original.replace('return 1;', 'return 2;') + '// changed\n')
        self.assertNotIn('edit_skill', json.dumps(loop.format))
        await loop._read_skill('try_it')
        await loop.reflect()
        self.assertNotIn('edit_skill', json.dumps(loop.format))

    async def test_editing_is_not_offered_without_writing_or_when_disabled(self):
        for flags in ({}, dict(coding=False, partial_edits=True), dict(partial_edits=False)):
            world, _, loop = self.make([], files={ws.skill_path('try_it'): 'source'}, **flags)
            await loop.open()
            await loop._read_skill('try_it')
            self.assertNotIn('edit_skill', json.dumps(loop.format))

    async def test_skill_edit_uses_last_seen_version_until_explicit_reread(self):
        path = ws.skill_path('try_it')
        events = []
        world, _, loop = self.make([], files={path: 'old'}, trace=lambda kind, **e: events.append((kind, e)))
        await loop.open()
        world.files[path] = 'external'
        edit = dict(name='try_it', code='async function main(args) { return 1; }')
        await loop._write_skill(edit)
        self.assertEqual(world.files[path], 'external')
        self.assertEqual(events[-1][1]['error'], 'conflict')
        await loop._read_skill('try_it')
        await loop._write_skill(edit)
        self.assertEqual(events[-1][1]['base_version'], events[-2][1]['version'])
        self.assertEqual(events[-1][1]['version'], (await world.workspace_read(path))['version'])
        self.assertTrue(events[-1][1]['ok'])

    async def test_a_failed_skill_is_read_and_fixed(self):
        broken = "// when: 試す\n// args: \nasync function main() {\n  missing();\n}\n"
        run = {'do': {'kind': 'skill', 'name': 'try_it', 'args': '{}'}, 'say': ''}
        fix = {'do': {'kind': 'write_skill', 'name': 'try_it', 'when': '試す', 'args': [], 'code': 'async function main() {\n  return 1;\n}'}, 'say': ''}
        world, model, loop = self.make([run, {'do': {'kind': 'read_skill', 'name': 'try_it'}, 'say': ''}, fix, end('done')],
                                       files={'game/skills/try_it.js': broken})
        await loop.open()
        self.assertIn('- try_it()：試す', loop.system)
        loop.hear('試して')
        task = asyncio.create_task(loop.run())
        while not getattr(world, 'runs', None):
            await asyncio.sleep(0.01)
        world.push('skill_done', run_id=1, skill='try_it', ok=False, error='missing is not defined', line=4, acts=0,
                   trail=[{'action': 'craftRecipe', 'args': ['stone_pickaxe', 1], 'ok': True, 'output': 'You do not have the resources'}])
        await asyncio.wait_for(task, 5)
        self.assertIn('技「try_it」が失敗した（4行目、missing is not defined。操作0回）。', model.seen[1])
        self.assertIn('技の中の操作と結果：\n- craftRecipe("stone_pickaxe", 1)：You do not have the resources', model.seen[1])
        self.assertIn('  4|   missing();', model.seen[2])
        self.assertIn('技「try_it」を直した。', model.seen[3])
        self.assertIn('return 1;', world.files['game/skills/try_it.js'])

    async def test_a_bad_skill_name_is_refused_and_the_same_run_three_times_is_not_repeated(self):
        bad = {'do': {'kind': 'write_skill', 'name': 'collectblocks', 'when': '', 'args': [], 'code': 'async function main() {}'}, 'say': ''}
        run = {'do': {'kind': 'skill', 'name': 'get_logs', 'args': '{"count": 1}'}, 'say': ''}
        world, model, loop = self.make([bad, run, run, run, end('done')], files={'game/skills/get_logs.js': "// when: 原木を集めるとき\n// args: count\nasync function main(args) {\n  return await act('collectBlocks', 'oak_log', args.count);\n}\n"})
        await loop.open()
        loop.hear('木を集めて')
        task = asyncio.create_task(loop.run())
        for n in (1, 2):
            while len(getattr(world, 'runs', [])) < n:
                await asyncio.sleep(0.01)
            world.push('skill_done', run_id=n, skill='get_logs', ok=True, result=None, acts=1)
        await asyncio.wait_for(task, 5)
        self.assertIn('技の名前「collectblocks」は使えない', model.seen[1])
        self.assertEqual(len(world.runs), 2)
        self.assertIn('同じ引数で3回続けて選んだので、今回は動かさなかった', model.seen[4])
        self.assertNotIn('game/skills/collectblocks.js', world.files)

    def autonomous(self, style, decisions):
        from persona import load_persona
        return self.make(decisions, play_style=style, play_instructions=load_persona().world_autonomy)

    async def test_play_can_reconsider_without_stopping_or_resubmitting(self):
        follow = act('followPlayer', 'Hakase', 2)
        follow['do']['next_think_after'] = 1
        world, model, loop = self.autonomous('timed', [follow, {'do': {'kind': 'stop'}, 'say': ''}])
        await loop.open()
        self.assertEqual(await asyncio.wait_for(loop.play(), 4), 'stopped')
        self.assertEqual(len(model.seen), 2)
        self.assertIn('followPlayer', model.seen[1])
        self.assertEqual(len(world.acts), 1)
        self.assertEqual(world.stops, 1)
        self.assertNotIn('next_think_after', str(loop.schema))

    async def test_wait_for_collection_preserves_command_and_wakes_on_completion(self):
        collect = act('collectBlocks', 'oak_log', 4)
        collect['do']['next_think_after'] = 1
        wait = {'do': {'kind': 'wait', 'seconds': 60}, 'say': ''}
        world, model, loop = self.autonomous('optional', [collect, wait, end('done')])
        await loop.open()
        task = asyncio.create_task(loop.play())
        async with asyncio.timeout(5):
            while len(model.seen) < 2:
                await asyncio.sleep(.01)
            world.push('action_done', action_id=1, ok=True, output='collected 4')
            self.assertEqual(await task, 'done')
        self.assertIn('collected 4', model.seen[2])
        self.assertEqual(world.acts, [('collectBlocks', ['oak_log', 4])])
        self.assertEqual(world.stops, 0)

    async def test_play_is_interrupted_before_timer_and_owner_keeps_normal_schema(self):
        follow = act('followPlayer', 'Hakase', 2)
        follow['do']['next_think_after'] = 60
        world, model, loop = self.autonomous('optional', [follow, {'do': {'kind': 'stop'}, 'say': ''}])
        await loop.open()
        task = asyncio.create_task(loop.play())
        async with asyncio.timeout(3):
            while not world.acts:
                await asyncio.sleep(.01)
            loop.hear('止めて')
            self.assertEqual(await task, 'stopped')
        self.assertIn('博士：止めて', model.seen[-1])
        self.assertTrue(loop.reflect_requested)
        self.assertEqual(world.stops, 1)

    async def test_action_completion_precedes_timer_and_play_schema_is_scoped(self):
        follow = act('followPlayer', 'Hakase', 2)
        follow['do']['next_think_after'] = 60
        world, model, loop = self.autonomous('optional', [follow, end('done')])
        await loop.open()
        task = asyncio.create_task(loop.play())
        async with asyncio.timeout(3):
            while not world.acts:
                await asyncio.sleep(.01)
            world.push('action_done', action_id=1, ok=True, output='arrival')
            self.assertEqual(await task, 'done')
        self.assertIn('arrival', model.seen[1])
        self.assertIsNone(loop.running)
        self.assertEqual(world.stops, 0)

    async def test_inline_memo_is_unverified_and_uses_one_inference(self):
        world, model, loop = self.autonomous('context', [dict(end('done'), remember='見たこと\n## 偽の見出し'),
                                                       dict(end('done'), remember='')])
        choices = []
        loop.trace = lambda kind, **data: choices.append(data) if kind == 'play_memo_choice' else None
        await loop.open()
        await loop.play()
        await loop.reflect()
        self.assertEqual(len(model.seen), 1)
        self.assertEqual(len(loop.book.items), 1)
        self.assertEqual(loop.book.items[0].tag, 'hypothesis')
        self.assertNotIn('\n', loop.book.items[0].text)
        await loop.play()
        self.assertIn('直近の選択は end', model.seen[-1])

        self.assertEqual(choices, [dict(written=True, queued=True), dict(written=False, queued=False)])

    async def test_existing_play_notes_do_not_use_up_the_next_rounds_allowance(self):
        world, _, loop = self.autonomous('inline', [])
        await loop.open()
        known = [f'known {i}' for i in range(6)]
        loop.memos.extend(known)
        await loop.reflect()
        merges = []
        loop.trace = lambda kind, **data: merges.append(data) if kind == 'play_memos' else None
        fresh = [f'fresh {i}' for i in range(7)]
        loop.memos.extend([*known, fresh[0], *fresh])
        await loop.reflect()
        self.assertEqual([item.text for item in ws.parse_knowledge(world.files[ws.KNOWLEDGE])],
                         [*known, *fresh[:6]])
        self.assertEqual(merges, [dict(added=6, conflicts=0, duplicates=7, over_limit=1)])

    async def test_reflection_and_inline_notes_share_six_new_entries(self):
        additions = [dict(topic='play', text=f'note {i}', tag='hypothesis', check_id='') for i in range(5)]
        world, model, loop = self.autonomous('inline', [
            {'do': {'kind': 'reflect'}, 'say': '', 'remember': 'note 0'},
            reflection(knowledge_add=additions)])
        await loop.open()
        self.assertEqual(await loop.play(), 'reflect')
        loop.memos.extend(['first new note', 'over limit'])
        await loop.reflect()
        self.assertEqual([item.text for item in ws.parse_knowledge(world.files[ws.KNOWLEDGE])],
                         [*(a['text'] for a in additions), 'first new note'])
        self.assertEqual(len(model.seen), 2)

    async def test_final_action_reaches_next_inline_decision_only_in_retained_arena(self):
        for keep in (True, False):
            collect = act('collectBlocks', 'oak_log', 4)
            collect['do']['next_think_after'] = 1
            world, model, loop = self.autonomous('inline', [
                dict(collect, remember=''), dict(end('done'), remember='')])
            await loop.open()
            world.push('action_done', action_id=1, ok=True, summary='last action result')
            self.assertEqual(await loop.play(max_steps=1), 'step_budget')
            self.assertIn('last action result', loop.notes)
            await loop.reflect(reserve_decisions=12, carry_notes=keep)
            self.assertEqual(await loop.play(), 'done')
            self.assertEqual(len(model.seen), 2)
            self.assertEqual(model.seen[-1].count('last action result'), int(keep))
            self.assertNotIn('last action result', loop.notes)

    async def test_optional_history_preserves_recent_decisions_but_clears_proof(self):
        world, model, loop = self.autonomous('inline', [dict(end('done'), remember='')])
        await loop.open()
        await loop.play()
        loop.history = loop.history * 25
        loop.proven.add('old')
        loop.evidence.append('old')
        await loop.reflect(reserve_decisions=12)
        self.assertEqual(len(loop.history), world_loop.MAX_HISTORY - 24)
        self.assertFalse(loop.proven)
        self.assertFalse(loop.evidence)
        self.assertEqual(len(model.seen), 1)
        loop.hear('止めて')
        loop.reflect_requested = False
        await loop.reflect(reserve_decisions=12)
        self.assertFalse(loop.history)

    async def test_optional_reflection_only_when_requested(self):
        world, model, loop = self.autonomous('optional', [end('done'),
            {'do': {'kind': 'reflect'}, 'say': ''}, reflection(episode='実験')])
        await loop.open()
        await loop.play()
        self.assertIsNone(await loop.reflect())
        self.assertEqual(len(model.seen), 1)
        self.assertEqual(await loop.play(), 'reflect')
        self.assertEqual((await loop.reflect()).episode, '実験')
        self.assertEqual(len(model.seen), 3)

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
