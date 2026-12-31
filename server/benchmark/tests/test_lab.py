import unittest
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

from server.benchmark.drivers import LoopDriver, WorldDriver
from server.benchmark.lab import build_route, clear_loose_items, drop_trial_client, place_drop, check_isolation, build_workshop, workshop_state, GAPS, validate_lab
from server.benchmark.run import load_tasks
from server.benchmark.lab import build_mine, build_shaft, reset_depth
from server.benchmark.world import World


class Lab(unittest.IsolatedAsyncioTestCase):
    def test_empty_hand_keeps_supplies_out_of_every_hotbar_slot(self):
        tasks = {t['id']: t for t in load_tasks()}
        world = Mock(player='Ciel_Debug')
        for height in (1, 2, 3):
            base = tasks[f'lab_support_{height}']
            task = tasks[base['id'] + '_empty_hand']
            self.assertEqual(task, dict(base, id=task['id'], empty_hand=True))
            world.reset_mock()
            World._supply(world, task)
            self.assertEqual([call.args[0] for call in world._write.call_args_list], [
                'item replace entity Ciel_Debug inventory.0 with minecraft:stone_bricks 1',
                f'item replace entity Ciel_Debug inventory.1 with minecraft:oak_planks {height}'])
            World._supply(world, base)
            world._write.assert_called_with(f'give Ciel_Debug minecraft:oak_planks {height}')

    def test_direct_stacks_preserve_material_roles_without_coordinates_or_replacements(self):
        from server.benchmark.lab import stack_memory
        from server.benchmark.play_review import direct_stacks
        tasks = {t['id']: t for t in load_tasks()}
        for label, lower, upper in [('wood', 'oak_planks', 'oak_stairs'), ('glass', 'glass', 'oak_planks')]:
            rows = [dict(kind='placement', arena=1, line=i, status='placed', before='air',
                         after=item, item=item, target=[15, 64+i, -4]) for i, item in enumerate((lower, lower, upper))]
            [stack] = direct_stacks(rows)
            self.assertEqual(stack, dict(lines=[0, 1, 2], lower=lower, upper=upper))
            note = stack_memory(stack['lower'], stack['upper'])
            self.assertNotIn('15', note)
            for rise in (1, 2):
                task = tasks[f'lab_support_{rise}']
                name = task['id'] + '_' + label
                self.assertEqual(tasks[name], dict(task, id=name, study_knowledge=note))
            for change in [dict(arena=2), dict(in_skill=1), dict(before='stone'), dict(target=[16, 65, -4])]:
                self.assertFalse(list(direct_stacks([rows[0], dict(rows[1], **change), rows[2]])))

    def test_support_memory_is_relative_and_uses_only_verified_direct_retries(self):
        from server.benchmark.lab import extract_support_memory
        def step(line, y, item):
            return dict(kind='placement', arena=1, line=line, status='placed',
                        target=[-45, y, 96], item=item, after=item)
        events = [dict(step(1, 72, 'oak_stairs'), status='not_placed', reason='no_support', after='air'),
                  step(2, 71, 'oak_planks'), step(3, 72, 'oak_stairs')]
        note = extract_support_memory(events, mode='relative')
        self.assertEqual(note.replace('その真下に', 'その後に'), extract_support_memory(events, mode='order'))
        self.assertNotRegex(note, r'[0-9]')
        tasks = {t['id']: t for t in load_tasks()}
        for mode in ('miss', 'reason', 'retry', 'relative', 'success', 'order'):
            observed = extract_support_memory(events, mode=mode)
            for rise in (1, 2):
                base = tasks[f'lab_support_{rise}']
                name = base['id'] + '_' + mode
                self.assertEqual(tasks[name], dict(base, id=name, study_knowledge=observed))
            self.assertEqual('支え不足' in observed, mode in ('reason', 'relative', 'order'))
            self.assertEqual('oak_planks' in observed, mode not in ('reason', 'miss'))
            self.assertEqual('置けなかった' in observed, mode != 'success')
        for with_reason, without in [('reason', 'miss'), ('relative', 'retry')]:
            self.assertEqual(extract_support_memory(events, mode=with_reason).replace('支え不足で', ''),
                             extract_support_memory(events, mode=without))
        for change in [dict(in_skill=1), dict(after='air'), dict(arena=2)]:
            with self.assertRaises(ValueError):
                extract_support_memory(events[:2] + [dict(events[2], **change)], mode='relative')

    def test_explicit_lab_order_preserves_first_occurrence_and_standard_suite_order(self):
        from server.benchmark.run import select_tasks
        tasks = load_tasks()
        requested = ['lab_support_2_recall', 'lab_support_2_recovery', 'lab_support_2_saved']
        self.assertEqual([t['id'] for t in select_tasks(tasks, requested + requested[:1])], requested)
        standard = [dict(id='a'), dict(id='b')]
        self.assertEqual(select_tasks(standard, ['b', 'a', 'b']), standard)
        with self.assertRaisesRegex(ValueError, 'Unknown task id'):
            select_tasks(tasks, ['lab_unknown'])

    async def test_recovery_only_once_after_direct_support_failure(self):
        from server.benchmark.lab import recovery_trial_client
        note = '## play\n- [fact] previous\n'
        def report(reason='no_support', **fields):
            return dict(kind='action_done', summary='result',
                        placement=dict(status='not_placed', reason=reason), **fields)
        class Client:
            async def events(self, after, wait_ms):
                return dict(events=[report(in_skill=2), report('missing_item'), report(), report()], next=4)
        for _ in range(2):
            client = recovery_trial_client(Client, note)()
            first = await client.events(0)
            self.assertEqual(first['next'], 4)
            self.assertEqual([e['summary'] for e in first['events']],
                             ['result', 'result', 'result\n' + note.rstrip(), 'result'])
            self.assertTrue(first['events'][2]['play_recovery_shown'])
            self.assertFalse(any('play_recovery_shown' in e for e in (await client.events(4))['events']))

    async def test_search_verified_supports_and_check_current_stock(self):
        from server.benchmark.lab import match_support, support_examples

        def example(line, item, support):
            def event(offset, block, y):
                return dict(kind='placement', arena=1, line=line + offset, status='placed',
                            before='air', after=block, item=block, target=[1, y, 1])
            miss = dict(event(0, item, 3), status='not_placed', reason='no_support', after='air')
            return [miss, event(1, support, 2), event(2, item, 3)]

        events = example(1, 'glass', 'glass') + example(4, 'oak_stairs', 'oak_planks')
        examples = list(support_examples(events))
        self.assertEqual(len(examples), 2)
        for change in [dict(after='air'), dict(in_skill=1), dict(arena=2), dict(before='stone')]:
            bad = [events[0], dict(events[1], **change), events[2]]
            self.assertFalse(list(support_examples(bad)))
        calls = []
        stock = {'glass': 2, 'oak_planks': 1}

        async def check(predicate, args):
            self.assertEqual(predicate, 'inventory_at_least')
            calls.append(args)
            return 200, dict(result=stock.get(args['item'], 0) >= args['count'])

        for miss in [dict(events[0], reason='occupied_station'), dict(events[0], after='stone')]:
            self.assertIsNone(await match_support(examples, miss, check))
        self.assertIsNone(await match_support([], events[0], check))
        self.assertFalse(calls)
        self.assertEqual(await match_support(examples, events[0], check), examples[0])
        self.assertEqual(calls, [dict(item='glass', count=2)])
        stock['glass'] = 1
        self.assertEqual(await match_support(examples, events[0], check), examples[1])
        stock.clear()
        calls.clear()
        self.assertIsNone(await match_support(examples * 2, events[0], check))
        self.assertEqual(len(calls), 2)

    async def test_search_skips_unavailable_material_then_recalls_once(self):
        from unittest.mock import patch
        from server.benchmark import lab

        def placement(item, y, line):
            return dict(kind='placement', arena=1, line=line, status='placed',
                        before='air', after=item, item=item, target=[1, y, 1])

        failure = dict(placement('stairs', 2, 1), status='not_placed', reason='no_support', after='air')
        events = [failure, placement('planks', 1, 2), placement('stairs', 2, 3)]
        with patch.object(lab, '_workshop', return_value=(events, dict(trace_sha256='test'))):
            lookup, evidence = lab.load_support_search(None)
        self.assertNotIn('selected', evidence)

        class Client:
            checks = 0

            async def check(self, predicate, args):
                self.checks += 1
                return 200, dict(result=self.checks == 2)

            async def events(self, after, wait_ms):
                return dict(events=[dict(kind='action_done', placement=failure, summary='failed')])

        client = lab.recovery_trial_client(Client, lookup)()
        self.assertEqual((await client.events(0))['events'][0]['summary'], 'failed')
        self.assertNotIn('selected', evidence)
        recalled = (await client.events(1))['events'][0]
        self.assertTrue(recalled['play_recovery_shown'])
        self.assertIn(lab.support_memories('stairs', 'planks')['relative'].strip(), recalled['summary'])
        self.assertEqual(evidence['selected']['lines'], [1, 2, 3])
        self.assertEqual((await client.events(2))['events'][0]['summary'], 'failed')
        self.assertEqual(client.checks, 2)

    async def test_stock_order_changes_only_display_order_with_both_items(self):
        from server.benchmark.lab import inventory_order_client
        tasks = {t['id']: t for t in load_tasks()}
        seen = dict(connected=True, held='stone_bricks', inventory={'stone_bricks': 1, 'birch_planks': 1})

        class Client:
            async def observe(self):
                return seen

        for count in (1, 2):
            seen['inventory']['birch_planks'] = count
            base = tasks['lab_support_1_birch' + ('_spare' if count == 2 else '') + '_transfer']
            for first in ('stone_bricks', 'birch_planks'):
                name = f'lab_support_1_stock_{count}_{first}'
                self.assertEqual(tasks[name], dict(base, id=name, first_item=first))
                evidence = {}
                client = inventory_order_client(Client, first, lambda kind, **fields: evidence.update(fields))()
                result = await client.observe()
                self.assertEqual(result, seen)
                self.assertEqual(evidence, dict(original=list(seen['inventory']), displayed=list(result['inventory']),
                                                held='stone_bricks'))
                self.assertEqual(next(iter(result['inventory'])), first)
                self.assertEqual(next(iter(seen['inventory'])), 'stone_bricks')
        seen['summary'] = 'other observation'
        with self.assertRaises(RuntimeError):
            await client.observe()
        del seen['inventory']['birch_planks']
        self.assertIs(await client.observe(), seen)

    def test_beam_release_requires_all_cells_and_does_not_rescue_late_repairs(self):
        from server.benchmark.run import record_beam_state
        from server.benchmark.world import gate_layout
        tasks = {t['id']: t for t in load_tasks()}
        bare = tasks['lab_beam_retain_bare']
        pick = tasks['lab_beam_retain_pickaxe']
        self.assertEqual(bare, dict(tasks['lab_beam_cells_empty_hand'], id=bare['id'], verify_beam=True))
        self.assertEqual(pick, dict(bare, id=pick['id'], inventory=dict(bare['inventory'], wooden_pickaxe=1)))
        below = tasks['lab_beam_below_pickaxe']
        self.assertIn('梁の下の通路', below['prompt'])
        self.assertEqual(below, dict(pick, id=below['id'], prompt=pick['prompt'].replace('中央の通路', '梁の下の通路')))
        world = World.__new__(World)
        world.wall = gate_layout(7321, existing_pillars=True)
        filled = set(world.wall['holes'] + world.wall['original'])
        world._matches = lambda cell, name: name == ('stone_bricks' if cell in filled else 'air')
        intact = world.inspect_wall()
        late = dict(status='failed', reason='no_progress')
        record_beam_state(bare, late, intact)
        self.assertEqual(late['reason'], 'no_progress')
        for cell in [None, world.wall['holes'][1], world.wall['original'][0], world.wall['passage'][0]]:
            if cell:
                filled.symmetric_difference_update([cell])
            result = dict(status='passed', initial={}, final=intact, objective_achieved=True)
            record_beam_state(pick, result, world.inspect_wall())
            self.assertEqual(result['objective_achieved'], cell is None)
            self.assertTrue(all(result['final']['goal_blocks']))
            if cell:
                self.assertEqual(result['reason'], 'beam_changed')
                self.assertEqual(result['progress']['holes_filled'], sum(result['after_release']['goal_blocks']))
                filled.symmetric_difference_update([cell])

    def test_support_retention_is_checked_after_release_without_rescuing_a_timeout(self):
        from server.benchmark.run import record_support_state
        tasks = {t['id']: t for t in load_tasks()}
        for first in ('stone_bricks', 'birch_planks'):
            base = tasks[f'lab_support_1_stock_1_{first}_category']
            for suffix, keep in [('open', False), ('keep', True)]:
                name = f'lab_support_1_{first}_{suffix}'
                prompt = base['prompt'] + ('足場はそのまま残してください。' if keep else '')
                self.assertEqual(tasks[name], dict(base, id=name, prompt=prompt, keep_support=keep))
        world = World.__new__(World)
        world.wall = dict(holes=[(0, 65, 3)], original=[(0, 63, 3)])
        blocks = {63: 'stone_bricks', 64: 'birch_planks', 65: 'stone_bricks'}
        world._matches = lambda cell, item: cell[::2] == (0, 3) and blocks[cell[1]] == item
        result = dict(status='failed', reason='no_progress')
        record_support_state(result, world.inspect_support(), True)
        self.assertEqual(result['reason'], 'no_progress')
        for material, keep, expected in [('birch_planks', True, 'passed'), ('air', False, 'passed'),
                                         ('air', True, 'failed'), ('stone_bricks', True, 'failed')]:
            blocks[64] = material
            result = dict(status='passed', objective_achieved=True)
            record_support_state(result, world.inspect_support(), keep)
            self.assertEqual(result['after_release']['support'], material)
            self.assertEqual(result['status'], expected)
            self.assertEqual(result['objective_achieved'], expected == 'passed')
        blocks[65] = 'air'
        result = dict(status='passed')
        record_support_state(result, world.inspect_support(), False)
        self.assertEqual(result['reason'], 'column_changed')

    def test_spare_birch_isolates_stock_then_height(self):
        tasks = {t['id']: t for t in load_tasks()}
        low = tasks['lab_support_1_birch_transfer']
        spare = tasks['lab_support_1_birch_spare_transfer']
        high = tasks['lab_support_2_birch_transfer']
        self.assertEqual(low['inventory'], dict(stone_bricks=1, birch_planks=1))
        self.assertEqual(spare, dict(low, id=spare['id'], inventory=dict(stone_bricks=1, birch_planks=2)))
        self.assertEqual(high, dict(spare, id=high['id'], rise=2))
        self.assertEqual(spare['rise'], 1)

    async def test_wording_changes_only_the_support_in_the_shown_record(self):
        import hashlib
        from unittest.mock import patch
        from server.benchmark import lab
        tasks = {t['id']: t for t in load_tasks()}
        for first in ('stone_bricks', 'birch_planks'):
            base = tasks[f'lab_support_1_stock_1_{first}']
            for wording in ('category', 'japanese'):
                name = base['id'] + '_' + wording
                self.assertEqual(tasks[name], dict(base, id=name, support_wording=wording))

        async def check(predicate, args):
            self.assertEqual(args, dict(item='oak_planks', count=1))
            return 200, dict(result=False)

        example = dict(item='oak_stairs', support='oak_planks')
        miss = dict(item='stone_bricks', before='air', after='air', status='not_placed', reason='no_support')
        original = lab.support_memories('oak_stairs', 'oak_planks')['relative']
        for wording, label in [('id', 'oak_planks'), ('category', '板材'), ('japanese', 'オークの板材')]:
            with patch.object(lab, '_workshop', return_value=([], dict(trace_sha256='test'))), patch.object(
                    lab, 'support_examples', return_value=[example]):
                lookup, evidence = lab.load_support_search(None, mode='transfer', wording=wording)
            note = await lookup(miss, check)
            self.assertEqual(note, original.replace('oak_planks', label))
            self.assertEqual(evidence['shown_sha256'], hashlib.sha256(note.encode()).hexdigest())
            self.assertEqual(evidence['selected']['support'], 'oak_planks')
            self.assertIsNone(await lookup(miss, check))
        with self.assertRaises(ValueError):
            lab.support_memories('oak_stairs', 'glass', wording='category')
        with self.assertRaises(ValueError):
            lab.support_memories('oak_stairs', 'birch_planks', wording='japanese')

    async def test_birch_transfer_checks_once_in_both_arms_without_rewriting_memory(self):
        from unittest.mock import patch
        from server.benchmark import lab
        tasks = {t['id']: t for t in load_tasks()}
        for rise in (1, 2):
            base = tasks[f'lab_support_{rise}_birch']
            for mode in ('transfer', 'once'):
                name = base['id'] + '_' + mode
                self.assertEqual(tasks[name], dict(base, id=name, play_recovery=mode))

        async def unavailable(predicate, args):
            self.assertEqual((predicate, args), ('inventory_at_least', dict(item='oak_planks', count=1)))
            return 200, dict(result=False)

        miss = dict(item='stone_bricks', before='air', after='air', status='not_placed', reason='no_support')
        example = dict(item='oak_stairs', support='oak_planks')
        for mode in ('transfer', 'once'):
            with patch.object(lab, '_workshop', return_value=([], dict(trace_sha256='test'))), patch.object(
                    lab, 'support_examples', return_value=[example]):
                lookup, evidence = lab.load_support_search(None, mode=mode)
            self.assertIsNone(await lookup(dict(miss, reason='occupied_station'), unavailable))
            expected = lab.support_memories('oak_stairs', 'oak_planks')['relative'] if mode == 'transfer' else None
            self.assertEqual(await lookup(miss, unavailable), expected)
            self.assertIsNone(await lookup(miss, unavailable))
            self.assertEqual(evidence['checks'], [dict(item='oak_planks', count=1, available=False)])
            self.assertEqual('selected' in evidence, mode == 'transfer')
        self.assertIsNone(await lab.match_support([], miss, unavailable, fallback=True))

    async def test_workspace_recall_never_pools_equal_empty_snapshots(self):
        import hashlib
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from server.benchmark import lab
        from server.benchmark.play import digest

        tasks = {t['id']: t for t in load_tasks()}
        pair = [tasks['lab_support_1_' + suffix] for suffix in ('own', 'withheld')]
        self.assertEqual(pair[0], dict(pair[1], id=pair[0]['id'], own_recall=True))
        args = SimpleNamespace(mode='loop', workspace='mine', workspace_scope='game', save_workspace=None)
        validate_lab(args, pair)
        with self.assertRaises(ValueError):
            validate_lab(args, pair + [tasks['lab_support_1']])
        with self.assertRaises(ValueError):
            validate_lab(SimpleNamespace(**{**vars(args), 'workspace': 'empty'}), pair)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            live = root / 'live'
            live.mkdir()

            def archive(run, name, repair):
                folder = root / run
                folder.mkdir()
                rows = [dict(t=0, kind='fixture')]
                if repair:
                    for i, (item, y) in enumerate([('oak_stairs', 91), ('oak_planks', 90), ('oak_stairs', 91)], 1):
                        place = dict(item=item, target=[17, y, 42], before='air', after=item, status='placed')
                        if i == 1:
                            place.update(after='air', status='not_placed', reason='no_support')
                        rows.append(dict(t=i, kind='world_event',
                                         event=dict(kind='action_done', action_id=i, placement=place)))
                trace = folder / 'trace.jsonl'
                trace.write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')
                saved = dict(name=name, game_sha256=digest(live),
                             trace_sha256=hashlib.sha256(trace.read_bytes()).hexdigest())
                manifest = dict(mode='play', completion='complete', workspace=dict(saved=saved))
                (folder / 'report.json').write_text(json.dumps(dict(manifest=manifest)), encoding='utf8')
                return trace

            trace = archive('a', 'mine', True)
            archive('b', 'other', False)
            miss = dict(item='stone_bricks', before='air', after='air', status='not_placed', reason='no_support')
            for name, show in [('other', True), ('mine', False), ('mine', True)]:
                recording = lab.workspace_recording(live, name, results=root)
                lookup, evidence = lab.support_lookup([recording], mode='once', show=show)
                check = AsyncMock(return_value=(200, dict(result=True)))
                note = await lookup(miss, check)
                self.assertEqual(len(evidence['examples']), int(name == 'mine'))
                self.assertEqual(check.await_count, int(name == 'mine'))
                self.assertEqual('withheld' in evidence, not show)
                self.assertEqual(note, tasks['lab_support_1_relative']['study_knowledge']
                                 if show and name == 'mine' else None)
                self.assertIsNone(await lookup(miss, check))
            for detail in ('order', 'material'):
                task = tasks['lab_support_3_column_first_4_' + detail]
                self.assertEqual(task, dict(tasks['lab_support_3_column_first_4'], id=task['id'], recall_detail=detail))
                lookup, evidence = lab.support_lookup([recording], mode='once', detail=detail)
                check = AsyncMock(return_value=(200, dict(result=True)))
                note = await lookup(miss, check)
                self.assertEqual(note, tasks['lab_support_1_' + detail]['study_knowledge'])
                self.assertNotIn('真下', note)
                self.assertEqual('元の位置' in note, detail == 'order')
                self.assertIn('oak_planks', note)
                self.assertIn('oak_stairs', note)
                self.assertEqual(evidence['shown_sha256'], hashlib.sha256(note.encode()).hexdigest())
                self.assertNotEqual(evidence['shown_sha256'], evidence['selected']['note_sha256'])
                self.assertIsNone(await lookup(miss, check))
                self.assertEqual(check.await_count, 1)
            trace.write_bytes(b'')
            with self.assertRaisesRegex(ValueError, 'trace'):
                lab.workspace_recording(live, 'mine', results=root)
            archive('duplicate', 'mine', False)
            with self.assertRaisesRegex(ValueError, 'exactly one'):
                lab.workspace_recording(live, 'mine', results=root)
            (live / 'changed').write_bytes(b'x')
            with self.assertRaisesRegex(ValueError, 'differ'):
                lab.workspace_recording(live, 'other', results=root)

    def test_play_recovery_preserves_original_and_rejects_mismatched_sources(self):
        import hashlib
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from server.benchmark import lab
        from server.benchmark.play import digest, place_workspace
        tasks = {t['id']: t for t in load_tasks()}
        args = SimpleNamespace(mode='loop', workspace=lab.SUPPORT_SNAPSHOT, workspace_scope='game', save_workspace=None)
        for name, enabled in [('saved', 'off'), ('recovery', 'initial'), ('recall', 'trigger'), ('search', 'search')]:
            task = tasks['lab_support_1_' + name]
            self.assertEqual(task, dict(tasks['lab_support_1'], id=task['id'], play_recovery=enabled))
            validate_lab(args, [task])
            with self.assertRaises(ValueError):
                validate_lab(SimpleNamespace(**{**vars(args), 'save_workspace': 'another'}), [task])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            relative = Path('minecraft/KNOWLEDGE.md')
            saved = root / lab.SUPPORT_SNAPSHOT
            (saved / relative).parent.mkdir(parents=True)
            original = b'## play\n- [hypothesis] old\n'
            (saved / relative).write_bytes(original)
            info = dict(name=saved.name, game_sha256=digest(saved))
            manifest = dict(mode='play', completion='complete', workspace=dict(saved=info))
            (root / 'report.json').write_text(json.dumps(dict(manifest=manifest)), encoding='utf8')
            events = [dict(t=0, kind='fixture')]
            for i, (item, y) in enumerate([('oak_stairs', 68), ('oak_planks', 67), ('oak_stairs', 68)], 1):
                p = dict(item=item, target=[3, y, 5], after=item, status='placed')
                if i == 1:
                    p.update(after='air', status='not_placed', reason='no_support')
                events.append(dict(t=i, kind='world_event', event=dict(kind='action_done', action_id=i, placement=p)))
            trace = root / 'trace.jsonl'
            trace.write_text('\n'.join(map(json.dumps, events)), encoding='utf8')
            live = root / 'live'
            with patch.object(lab, 'SUPPORT_PLAY', root), patch.object(
                    lab, 'SUPPORT_TRACE_SHA', hashlib.sha256(trace.read_bytes()).hexdigest()):
                result = place_workspace(saved.name, 'game', live=live, snapshots=root, study_edit=lab.add_play_recovery)
                self.assertEqual(result['study_edit']['lines'], [2, 3, 4])
                self.assertEqual((saved / relative).read_bytes(), original)
                note = tasks['lab_support_1_relative']['study_knowledge'].encode()
                self.assertEqual((live / relative).read_bytes(), original + b'\n' + note)
                with self.assertRaisesRegex(ValueError, 'differ'):
                    lab.add_play_recovery(live)
                trace.write_bytes(b'')
                with self.assertRaisesRegex(ValueError, 'trace'):
                    place_workspace(saved.name, 'game', live=live, snapshots=root, study_edit=lab.add_play_recovery)

    def test_placement_history_is_bound_to_one_complete_run(self):
        from server.benchmark.lab import last_placements
        start = dict(kind='skill', name='gate', version='a', run_id=1)
        steps = [dict(action='placeBlockAt', placement=dict(item='stone', after=after,
                      target=[i, 66, 1], status=status)) for i, (status, after) in enumerate([
                          ('placed', 'stone'), ('already_present', 'stone'), ('not_placed', 'air'),
                          ('placed', 'air'), ('unknown', None)])]
        end = dict(kind='skill_done', skill='gate', version='a', run_id=1, trail=steps,
                   placement_review=dict(attempts=len(steps)))
        def done(**changes):
            return dict(kind='world_event', event={**end, **changes})
        rows = [start, done()]
        result = last_placements(rows, 'gate', 'a')
        self.assertEqual([r['status'] for r in result['records']],
                         ['placed', 'already_present', 'not_placed', 'unknown', 'unknown'])
        for name, version in [('gate', 'b'), ('other', 'a'), ('gate', None)]:
            self.assertIsNone(last_placements(rows, name, version))
        for tail in [[], [done(run_id=2)], [done(version='b')], [done(skill='other')],
                     [dict(kind='world_joined'), done()], [done(trail=steps[1:])]]:
            self.assertIsNone(last_placements(rows + [start] + tail, 'gate', 'a'))
        self.assertEqual(last_placements(rows + [dict(start, version='b'), done(version='b')], 'gate', 'a'), result)

    def test_gate_description_changes_only_the_copy_header(self):
        from hashlib import sha256
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from server.benchmark import lab
        from server.benchmark.play import place_workspace

        tasks = {t['id']: t for t in load_tasks()}
        args = SimpleNamespace(mode='loop', workspace=lab.GATE_SNAPSHOT, workspace_scope='game', save_workspace=None)
        for name in ('lab_gate', 'lab_gate_beam'):
            task = tasks[name + '_described']
            self.assertEqual(task, dict(tasks[name], id=name + '_described', describe_beam='scope'))
            validate_lab(args, [task])
            recorded = tasks[name + '_recorded']
            self.assertEqual(recorded, dict(tasks[name], id=name + '_recorded', describe_beam='recorded'))
            validate_lab(args, [recorded])
            previous = tasks[name + '_previous']
            self.assertEqual(previous, dict(tasks[name], id=name + '_previous', describe_beam='previous'))
            validate_lab(SimpleNamespace(**vars(args), seed=[7320]), [previous])
            with self.assertRaisesRegex(ValueError, 'rotated'):
                validate_lab(SimpleNamespace(**vars(args), seed=[7319]), [previous])
        for key, value in [('workspace', 'empty'), ('workspace_scope', 'all'), ('save_workspace', 'another')]:
            with self.assertRaises(ValueError):
                validate_lab(SimpleNamespace(**{**vars(args), key: value}), [task])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            relative = Path('minecraft/skills/stone_brick_gate.js')
            source = root / lab.GATE_SNAPSHOT / relative
            source.parent.mkdir(parents=True)
            original = b'// when: old\n// args: \nasync function main() {}\n'
            source.write_bytes(original)
            live = root / 'live'
            def prepare():
                return place_workspace(args.workspace, 'game', live=live, snapshots=root,
                                       study_edit=lab.describe_beam_copy)
            with self.assertRaisesRegex(ValueError, 'revision'):
                prepare()
            with patch.object(lab, 'GATE_VERSION', sha256(original).hexdigest()):
                info = prepare()['study_edit']
            updated = (live / relative).read_bytes()
            self.assertEqual(source.read_bytes(), original)
            self.assertNotEqual(original, updated)
            self.assertEqual(original.split(b'\n', 1)[1], updated.split(b'\n', 1)[1])
            self.assertEqual(info['version'], sha256(updated).hexdigest())
            (live / relative).write_bytes(original)
            with patch.object(lab, 'GATE_VERSION', sha256(original).hexdigest()):
                previous = lab.describe_beam_copy(live, mode='previous')
            self.assertEqual(previous['body'], info['body'])
            self.assertIn(b'(3,66,1) (3,66,-1) (3,66,0)', (live / relative).read_bytes())
            (live / relative).write_bytes(original)
            trace = root / 'trace.jsonl'
            trace.write_bytes(b'{}')
            history = dict(records=[dict(status=status, target=[x, 66, 0])
                                    for x, status in enumerate(('placed', 'not_placed', 'already_present'))])
            with patch.object(lab, 'GATE_VERSION', sha256(original).hexdigest()), patch.object(lab, 'GATE_TRACE', trace):
                with self.assertRaisesRegex(ValueError, 'source'):
                    lab.describe_beam_copy(live, mode='recorded')
                with patch.object(lab, 'GATE_TRACE_SHA', sha256(b'{}').hexdigest()), \
                     patch.object(lab, 'last_placements', return_value=history):
                    info = lab.describe_beam_copy(live, mode='recorded')
            self.assertEqual(info['history'], history)
            self.assertEqual((live / relative).read_text(encoding='utf8').splitlines()[0],
                             '// when: old。前回の設置先 (0,66,0)')

    def test_stocked_workshop_changes_only_the_supplies(self):
        tasks = {t['id']: t for t in load_tasks()}
        base, stocked = tasks['lab_workshop'], tasks['lab_workshop_stocked']
        self.assertEqual(stocked, dict(base, id=stocked['id'], inventory=stocked['inventory']))
        self.assertEqual(stocked['inventory']['wooden_pickaxe'], base['inventory']['wooden_pickaxe'])
        self.assertLessEqual(set(stocked['inventory']), set(base['milestones']))
        few = tasks['lab_workshop_few_planks']
        self.assertEqual(few, dict(stocked, id=few['id'], inventory=dict(stocked['inventory'], oak_planks=6)))
        self.assertEqual(stocked['inventory']['oak_planks'], 32)

    def test_workshop_rechecks_only_last_placed_material_in_current_arena(self):
        world = World(Mock())
        world._matches = Mock(side_effect=[True, False])
        def place(x, item, status='placed'):
            report = dict(target=[x, 64, 0], item=item, status=status)
            return dict(kind='world_event', event=dict(kind='action_done', placement=report))
        checks = world.check_placements([place(0, 'glass'), dict(kind='fixture'),
                                         place(1, 'glass'), place(1, 'oak_planks'),
                                         place(1, 'glass', 'not_placed'), place(2, 'stone_bricks'),
                                         place(True, 'glass'), place(3, 'invalid id')])
        self.assertEqual(checks, [dict(target=[1, 64, 0], item='oak_planks', matches=True),
                                  dict(target=[2, 64, 0], item='stone_bricks', matches=False)])

    def test_brick_memory_conditions_reproduce_saved_game_workspace(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from server.benchmark.play import place_workspace
        prefix = 'lab_transfer_bricks'
        tasks = {t['id']: t for t in load_tasks()}
        base = tasks[prefix]
        for suffix in ('', '_fixed'):
            key = prefix + suffix
            layout = dict(base, id=key, **({'fixed_furnace': True} if suffix else {}))
            self.assertEqual(tasks[key], layout)
            notes = {}
            for label in ('context', 'furnace', 'all'):
                name = key + '_' + label
                notes[label] = tasks[name]['study_knowledge']
                self.assertEqual(tasks[name], dict(layout, id=name, study_knowledge=notes[label]))
            self.assertEqual(notes['context'].count('[hypothesis]'), 2)
            self.assertNotIn('furnace', notes['context'])
            self.assertEqual(notes['all'], notes['context'] + notes['furnace'].splitlines(keepends=True)[-1])
            self.assertEqual(notes['furnace'].count('[hypothesis]'), 1)
            with TemporaryDirectory() as tmp:
                ws = place_workspace('empty', 'game', live=Path(tmp) / 'live', study_knowledge=notes['all'])
                self.assertEqual(ws['sha256'], '8f9fbd23fc7f2b0f53b8b53659b95b21bf6572e86e1a095ea80d95cef1785c0a')

    def test_brick_transfer_covers_every_subset_in_original_order(self):
        prefix = 'lab_transfer_bricks'
        tasks = {t['id']: t for t in load_tasks()}
        full = tasks[prefix + '_all']['study_knowledge'].splitlines(keepends=True)
        header = ''.join(full[:-3])
        for mask, suffix in enumerate(('', '_house', '_stone', '_context', '_furnace',
                                       '_house_furnace', '_stone_furnace', '_all')):
            name = prefix + suffix
            expected = dict(tasks[prefix], id=name)
            if mask:
                notes = ''.join(line for i, line in enumerate(full[-3:]) if mask & (1 << i))
                expected['study_knowledge'] = header + notes
            self.assertEqual(tasks[name], expected)

    def test_bricks_transfer_requires_the_finished_product_without_recipe_hints(self):
        from server.benchmark.world import achieved
        task = next(t for t in load_tasks() if t['id'] == 'lab_transfer_bricks')
        self.assertNotIn('study_knowledge', task)
        self.assertEqual(task['prompt'], '石レンガを4個作ってください。')
        self.assertTrue(task['play_tables'])
        self.assertEqual(task['inventory'], dict(cobblestone=12, coal=1, wooden_pickaxe=1))
        initial = dict(inventory=task['inventory'])
        for n in (0, 3, 4):
            current = dict(inventory=dict(stone=4, furnace=1, stone_bricks=n))
            self.assertEqual(achieved(task, initial, current), n == 4)

    def test_glass_transfer_keeps_both_inputs_and_reuses_original_notes(self):
        from server.benchmark.world import achieved
        tasks = {t['id']: t for t in load_tasks()}
        for suffix in ('', '_stone', '_furnace', '_stone_furnace'):
            bricks = tasks['lab_transfer_bricks' + suffix]
            task = tasks['lab_transfer_glass' + suffix]
            self.assertEqual(task, dict(bricks, id=task['id'], item='glass', prompt='ガラスを4個作ってください。',
                                        inventory=dict(bricks['inventory'], sand=4)))
            for n in (0, 3, 4):
                current = dict(inventory=dict(stone=4, furnace=1, glass=n))
                self.assertEqual(achieved(task, dict(inventory=task['inventory']), current), n == 4)

    def test_cobblestone_probe_leaves_knowledge_to_the_selected_workspace(self):
        task = next(t for t in load_tasks() if t['id'] == 'lab_cobblestone')
        self.assertNotIn('study_knowledge', task)
        self.assertEqual(task['inventory'], {'stone_pickaxe': 1})
        self.assertEqual(task['ores'], {'coal_ore': 1, 'iron_ore': 1})
        self.assertEqual(task['milestones'], ['coal', 'raw_iron'])
        self.assertEqual((task['item'], task['count']), ('cobblestone', 3))

    def test_mining_study_preserves_the_original_notes_and_fixture(self):
        import hashlib
        tasks = {t['id']: t for t in load_tasks()}
        for ore in ('iron', 'gold'):
            base = tasks['lab_transfer_' + ore]
            notes = []
            for label in ('surface', 'tools'):
                variant = tasks[base['id'] + '_' + label]
                notes.append(variant['study_knowledge'])
                self.assertEqual(variant, dict(base, id=variant['id'], study_knowledge=notes[-1]))
            self.assertEqual([n.count('[hypothesis]') for n in notes], [1, 2])
            original = notes[0] + notes[1].split('## play\n')[1]
            digest = hashlib.sha256(b'minecraft/KNOWLEDGE.md' + original.encode()).hexdigest()
            self.assertEqual(digest, 'a36bb4fa51a16c9436611b9148143cefbad29a9ff83c0081d03b890f0b68db42')

    def test_gold_variants_only_remove_the_smelting_sentence(self):
        tasks = {t['id']: t for t in load_tasks()}
        base = tasks['lab_transfer_gold']
        original = tasks['lab_transfer_gold_original']
        short = tasks['lab_transfer_gold_requirement']
        notes = tasks['lab_transfer_gold_surface']['study_knowledge']
        notes += tasks['lab_transfer_gold_tools']['study_knowledge'].split('## play\n')[1]
        self.assertEqual(original, dict(base, id=original['id'], study_knowledge=notes))
        self.assertIn('gold_oreにはiron_pickaxe以上が必要。', short['study_knowledge'])
        self.assertNotIn('精錬', short['study_knowledge'])
        self.assertEqual(short, dict(base, id=short['id'], study_knowledge=notes.replace(
            'raw_ironを精錬してiron_pickaxeを作る必要あり。', '')))

    def test_gold_ablation_only_removes_the_gold_tool_hypothesis(self):
        tasks = {t['id']: t for t in load_tasks()}
        base = tasks['lab_transfer_gold']
        original = tasks['lab_transfer_gold_original']['study_knowledge']
        ablated = tasks['lab_transfer_gold_ablated']
        kept, removed = original.rsplit('- [hypothesis] ', 1)
        self.assertTrue(removed.startswith('gold_oreにはiron_pickaxe'))
        self.assertEqual(kept.count('[hypothesis]'), 2)
        self.assertIn('gold_oreとiron_ore', kept)
        self.assertIn('stone_pickaxe', kept)
        self.assertEqual(ablated, dict(base, id=ablated['id'], study_knowledge=kept))

    def test_gate_argument_conditions_differ_only_in_declaration_feedback(self):
        from server.benchmark.lab import GATE_CALL, gate_call_record
        control = gate_call_record(GATE_CALL, [], False)
        self.assertIn('pillar_x=3', control)
        self.assertEqual(control, gate_call_record(GATE_CALL, list(GATE_CALL), True))
        note = gate_call_record(GATE_CALL, ['pillar_x'], True)
        self.assertTrue(note.startswith(control))
        self.assertNotIn('pillar_x', note[len(control):])
        self.assertIn('beam_width', note[len(control):])

    def test_alignment_uses_only_observed_lines_at_the_same_height(self):
        from server.benchmark.lab import placement_alignment
        def cell(x, y, z, status="placed"):
            return dict(placement=dict(status=status, target=[x, y, z]))
        steps = [cell(3, 64, 1), cell(3, 64, -1), cell(2, 65, 4),
                 cell(4, 65, 4, "already_present"), cell(5, 65, 1, "not_placed")]
        self.assertEqual(placement_alignment(steps),
                         "設置を確認した位置の並び：y=64 は x=3 で共通、z=-1, 1。y=65 は z=4 で共通、x=2, 4。")
        self.assertEqual(placement_alignment([cell(3, 64, 1)] * 2), "")
        self.assertEqual(placement_alignment([cell(3, 64, 1), cell(1, 64, 3)]), "")

    def test_vertical_boundaries_only_describe_observed_adjacent_cells(self):
        from server.benchmark.lab import vertical_boundaries
        cells = [dict(target=[1, 70-i, 2], name=name)
                 for i, name in enumerate(('air', 'dirt', 'air', 'stone'))]
        self.assertEqual(vertical_boundaries(cells),
                         '(1, 69, 2) の dirt のすぐ上は (1, 70, 2) の空気。'
                         '(1, 67, 2) の stone のすぐ上は (1, 68, 2) の空気。')
        self.assertEqual(vertical_boundaries([cells[0], cells[3]]), '')
        self.assertEqual(vertical_boundaries([cells[0], dict(cells[1], name='未確認')]), '')
        self.assertEqual(vertical_boundaries([cells[0], dict(cells[1], target=[2, 69, 2])]), '')

    async def test_withheld_stack_material_keeps_identical_lookup_on_both_axes(self):
        from server.benchmark import lab
        tasks = {t['id']: t for t in load_tasks()}
        run = dict(item='oak_planks', lines=[11, 13, 15])
        repair = dict(item='oak_stairs', support='oak_planks', lines=[2, 4, 6])
        recordings = [(lab.pair_columns([run], [repair]), dict(trace_sha256='test'))]
        miss = dict(item='stone_bricks', status='not_placed', reason='no_support', before='air', after='air')
        for layout in ('first_4', 'mirror'):
            shown = tasks[f'lab_support_3_column_{layout}_stack_material']
            hidden = tasks[shown['id'] + '_withheld']
            self.assertEqual(hidden, dict(shown, id=hidden['id'], own_recall=False))
            results = []
            for task in (shown, hidden):
                lookup, evidence = lab.support_lookup(recordings, mode='once', show=task['own_recall'],
                                                       detail=task['recall_detail'])
                check = AsyncMock(return_value=(200, dict(result=True)))
                note = await lookup(miss, check)
                self.assertIsNone(await lookup(miss, check))
                check.assert_awaited_once_with('inventory_at_least', dict(item='oak_planks', count=1))
                results.append(evidence)
                if task['own_recall']:
                    self.assertIn('oak_stairs', note)
                else:
                    self.assertIsNone(note)
                    self.assertTrue({'selected', 'shown_sha256', 'included_repair_lines'}.isdisjoint(evidence))
            self.assertEqual(results[0]['selected'], results[1]['withheld'])
            self.assertEqual(results[0]['checks'], results[1]['checks'])

    async def test_stack_material_uses_only_same_recording_and_item(self):
        from server.benchmark import lab
        tasks = {t['id']: t for t in load_tasks()}
        stack = tasks['lab_support_3_column_first_4_stack']
        pair = tasks[stack['id'] + '_material']
        self.assertEqual(pair, dict(stack, id=pair['id'], recall_detail='stack_material'))
        run = dict(item='oak_planks', lines=[11, 13, 15])
        repair = dict(item='oak_stairs', support='oak_planks', lines=[2, 4, 6])
        miss = dict(item='stone_bricks', status='not_placed', reason='no_support', before='air', after='air')
        for candidate in (repair, None, dict(repair, support='birch_planks')):
            runs = lab.pair_columns([run], [candidate] if candidate else [])
            for detail in ('stack', 'stack_material'):
                lookup, evidence = lab.support_lookup([(runs, dict(trace_sha256='test'))], mode='once', detail=detail)
                check = AsyncMock(return_value=(200, dict(result=True)))
                note = await lookup(miss, check)
                included = candidate == repair and detail == 'stack_material'
                self.assertEqual(note.count('## play'), 1)
                self.assertTrue(note.startswith(lab.column_note(run)))
                self.assertEqual('oak_planks を支えに使うと oak_stairs を置けた。' in note, included)
                self.assertEqual(evidence.get('included_repair_lines'), repair['lines'] if included else None)
                self.assertIsNone(await lookup(miss, check))
                self.assertEqual(check.await_count, 1)

    async def test_column_recall_preserves_one_continuous_run_only_in_retained_arena(self):
        from server.benchmark import lab
        from server.benchmark.play_review import column_runs

        def steps(start, end):
            rows = []
            for i in range(start, end):
                y = 64 + i
                placement = dict(item='oak_planks', target=[-3, y, 7], before='air', after='oak_planks',
                                 status='placed')
                rows.extend([dict(kind='world_act', command=f'placeBlockAt("oak_planks", -3, {y}, 7)', action_id=i),
                             dict(kind='world_event', event=dict(kind='action_done', action_id=i, ok=True,
                                                                placement=placement))])
            return rows

        boundary = [dict(kind='round_stop'), dict(kind='arena_retained'), dict(kind='play')]
        runs = list(column_runs(steps(1, 5) + boundary + steps(5, 8)))
        self.assertEqual(runs, [dict(item='oak_planks', lines=[2, 4, 6, 8, 13, 15, 17])])
        for gap in ([dict(kind='fixture')], [boundary[0], boundary[2]], [dict(kind='skill')]):
            split = list(column_runs(steps(1, 5) + gap + steps(5, 8)))
            self.assertEqual([len(r['lines']) for r in split], [4, 3])
        self.assertFalse(list(column_runs(steps(1, 3) + steps(4, 6))))
        for changes in (dict(in_skill=1), dict(ok=False), dict(action_id=42)):
            rows = steps(1, 4)
            rows[3]['event'].update(changes)
            self.assertFalse(list(column_runs(rows)))
        rows = steps(1, 4)
        rows[3]['event']['placement']['before'] = 'stone'
        self.assertFalse(list(column_runs(rows)))
        tasks = {t['id']: t for t in load_tasks()}
        task = tasks['lab_support_3_column_first_4_stack']
        self.assertEqual(task, dict(tasks['lab_support_3_column_first_4'], id=task['id'], recall_detail='stack'))
        lookup, evidence = lab.support_lookup([(runs, dict(trace_sha256='test'))], mode='once', detail='stack')
        check = AsyncMock(return_value=(200, dict(result=True)))
        miss = dict(item='stone_bricks', before='air', after='air', status='not_placed', reason='no_support')
        note = await lookup(miss, check)
        self.assertEqual(note, '## play\n- [fact] oak_planks を同じ列に下から順に7段積めた。\n')
        self.assertEqual(evidence['selected']['lines'], runs[0]['lines'])
        self.assertIsNone(await lookup(miss, check))
        self.assertEqual(check.await_count, 1)

    async def test_first_miss_probes_same_four_cells_and_only_displays_selected_depth(self):
        from server.benchmark.lab import neighbor_trial_client, recovery_trial_client
        tasks = {t['id']: t for t in load_tasks()}

        class Client:
            async def events(self, after, wait_ms):
                return dict(events=[dict(kind='action_done', summary='未設置。', placement=dict(
                    status='not_placed', reason='no_support', target=[-2, y, 4],
                    before='air', after='air')) for y in (79, 78)])

        control = tasks['lab_support_3_column_first_4_withheld']
        self.assertEqual(control, dict(tasks['lab_support_3_column_first_4'], id=control['id'], own_recall=False))
        for depth, suffix in [(2, ''), (4, ''), (4, '_bottom'), (4, '_boundary')]:
            task = tasks[f'lab_support_3_column_first_{depth}{suffix}']
            self.assertEqual(task, dict(tasks['lab_support_3_column_once'], id=task['id'],
                                        show_neighbors=depth, probe_column='first' + suffix))
            client = neighbor_trial_client(recovery_trial_client(Client, '経験'), task['show_neighbors'],
                                           column=task['probe_column'])()
            client.check = AsyncMock(side_effect=[(200, dict(observed=dict(name=name)))
                                                  for name in ('air', 'air', 'air', 'dirt')])
            first, second = (await client.events(0))['events']
            self.assertEqual([c.args[1]['y'] for c in client.check.await_args_list], [78, 77, 76, 75])
            self.assertEqual(len(first['vertical_neighbors']), 4)
            self.assertEqual(first['visible_depth'], depth)
            self.assertEqual([c['target'][1] for c in first['vertical_neighbors']], [78, 77, 76, 75])
            displayed = [75, 76, 77, 78] if suffix == '_bottom' else [78, 77, 76, 75][:depth]
            self.assertEqual(first['displayed_y'], displayed)
            offsets = [first['summary'].index(f'(-2, {y}, 4)') for y in displayed]
            self.assertEqual(offsets, sorted(offsets))
            self.assertIn('経験', first['summary'])
            self.assertEqual('dirt' in first['summary'], depth == 4)
            listing = next(line for line in first['summary'].splitlines() if '下方の観測' in line)
            self.assertEqual(listing.count('(-2,'), depth)
            self.assertEqual('dirt のすぐ上は (-2, 76, 4) の空気。' in first['summary'], suffix == '_boundary')
            self.assertNotIn('vertical_neighbors', second)

    async def test_column_refresh_only_at_new_lower_miss_in_original_column(self):
        from server.benchmark.lab import neighbor_trial_client, recovery_trial_client
        tasks = {t['id']: t for t in load_tasks()}

        class Client:
            async def events(self, after, wait_ms):
                return dict(events=[dict(kind='action_done', summary='未設置。', placement=dict(
                    status='not_placed', reason='no_support', target=[x, y, -2], before='air', after='air'))
                    for x, y in [(3, 67), (3, 66), (4, 66), (4, 65), (3, 67), (3, 66), (3, 65), (3, 64)]])

        for refresh, suffix in [(False, 'once'), (True, 'refresh')]:
            task = tasks['lab_support_3_column_' + suffix]
            self.assertEqual(task, dict(tasks['lab_support_2_column_shown'], id=task['id'], rise=3,
                                        inventory={'stone_bricks': 1, 'oak_planks': 3},
                                        show_neighbors=[True, refresh]))
            client = neighbor_trial_client(recovery_trial_client(Client, '記録'), task['show_neighbors'],
                                           column=task['probe_column'])()
            client.check = AsyncMock(side_effect=[(200, dict(observed=dict(name=name)))
                                                  for name in ('air', 'air', 'air', 'stone_bricks')])
            events = (await client.events(0))['events']
            self.assertEqual([i for i, e in enumerate(events) if 'neighbors_shown' in e], [1, 6])
            self.assertTrue(events[1]['neighbors_shown'])
            self.assertEqual(events[6]['neighbors_shown'], refresh)
            self.assertEqual('stone_bricks' in events[6]['summary'], refresh)
            self.assertEqual([call.args[1]['y'] for call in client.check.await_args_list], [65, 64, 64, 63])

    async def test_recall_and_column_fire_independently_across_pages(self):
        from server.benchmark.lab import neighbor_trial_client, recovery_trial_client

        class Client:
            async def events(self, after, wait_ms):
                return dict(events=[dict(kind='action_done', summary='未設置。', placement=dict(
                    status='not_placed', reason='no_support', target=[3, 66-after, 0],
                    before='air', after='air'))])

        for show in (True, False):
            client = neighbor_trial_client(recovery_trial_client(Client, '遊びの記録'), show, column=True)()
            client.check = AsyncMock(side_effect=[(200, dict(observed=dict(name=name)))
                                                  for name in ('air', 'stone_bricks')])
            first, second, third = [(await client.events(i))['events'][0] for i in range(3)]
            self.assertTrue(first['play_recovery_shown'])
            self.assertNotIn('vertical_neighbors', first)
            self.assertNotIn('play_recovery_shown', second)
            self.assertEqual(second['neighbors_shown'], show)
            self.assertEqual('下方の観測' in second['summary'], show)
            self.assertNotIn('vertical_neighbors', third)
            self.assertEqual(client.check.await_count, 2)

    async def test_descending_support_pair_observes_two_cells_once_without_task_coordinates(self):
        from server.benchmark.lab import neighbor_trial_client
        tasks = {t['id']: t for t in load_tasks()}

        def miss(x, y, **kw):
            return dict(kind='action_done', summary='未設置。', placement=dict(
                status='not_placed', reason='no_support', target=[x, y, -2], before='air', after='air'), **kw)

        for show, label in [(True, 'shown'), (False, 'hidden')]:
            task = tasks['lab_support_2_column_' + label]
            self.assertEqual(task, dict(tasks['lab_support_2_own'], id=task['id'],
                                        show_neighbors=show, probe_column=True))
            class Client:
                async def events(self, after, wait_ms):
                    return dict(events=[
                        [miss(1, 80), miss(2, 79), miss(2, 78, in_skill=1), miss(2, 77)],
                        [miss(2, 76), miss(2, 75)],
                    ][after])

            client = neighbor_trial_client(Client, show, column=True)()
            client.check = AsyncMock(side_effect=[(200, dict(observed=dict(name=name)))
                                                  for name in ('air', 'dirt')])
            await client.events(0)
            client.check.assert_not_awaited()
            pair, later = (await client.events(1))['events']
            self.assertEqual(pair['vertical_neighbors'], [dict(target=[2, 75, -2], name='air'),
                                                         dict(target=[2, 74, -2], name='dirt')])
            self.assertEqual(pair['neighbors_shown'], show)
            self.assertEqual(pair['summary'], '未設置。' + (
                '下方の観測：(2, 75, -2) は air、(2, 74, -2) は dirt。' if show else ''))
            self.assertNotIn('vertical_neighbors', later)
            self.assertEqual(client.check.await_count, 2)

    async def test_existing_count_only_relabels_first_verified_unchanged_direct_result(self):
        from server.benchmark.lab import existing_count_client
        tasks = {t['id']: t for t in load_tasks()}
        base = tasks['lab_beam_offset_positive_greedy']
        self.assertEqual(tasks[base['id'] + '_count'], dict(base, id=base['id'] + '_count', explicit_existing=True))
        placement = dict(status='already_present', before='oak_planks', after='oak_planks', item='oak_planks')
        event = dict(kind='action_done', placement=placement, summary='操作 #3：oak_planks (1, 2, 3) 設置済み。')

        class Client:
            async def events(self, after, wait_ms):
                return dict(events=[dict(event, in_skill=0), dict(event, placement=dict(placement, status='placed')),
                                    event.copy(), event.copy()])

        client = existing_count_client(Client)()
        results = (await client.events(0))['events']
        self.assertEqual([i for i, e in enumerate(results) if e.get('explicit_existing')], [2])
        self.assertIn('今回の新規設置は0個', results[2]['summary'])
        self.assertEqual(results[2]['placement'], placement)
        self.assertEqual((await client.events(4))['events'][2], event)
        placement['before'] = 'air'
        with self.assertRaisesRegex(RuntimeError, 'Unverified'):
            await existing_count_client(Client)().events(0)

    def test_wall_control_is_only_available_for_isolated_transfer_trials(self):
        from server.benchmark.lab import WALL_CONTROL, WALL_TASKS
        import world_workspace as ws
        memo, = ws.parse_knowledge(WALL_CONTROL)
        self.assertEqual((memo.topic, memo.tag, len(memo.text)), ('play', 'hypothesis', 37))
        tasks = [t for t in load_tasks() if t['id'] in WALL_TASKS]
        self.assertEqual(len(tasks), 2)
        args = dict(mode='loop', workspace='empty', workspace_scope='game', save_workspace=None, wall_control=True)
        validate_lab(SimpleNamespace(**args), tasks)
        for change in (dict(workspace='saved'), dict(mode='play'), dict(workspace_scope='all'), dict(save_workspace='x')):
            with self.assertRaisesRegex(ValueError, 'Wall control'):
                validate_lab(SimpleNamespace(**{**args, **change}), tasks)
        with self.assertRaisesRegex(ValueError, 'Wall control'):
            validate_lab(SimpleNamespace(**args), tasks + [dict(id='lab_gate')])

    async def test_wall_log_probe_pairs_without_replaying_actions_or_recording_text(self):
        from server.benchmark.wall_log_probe import WallLogProbe
        from server.benchmark.lab import fingerprint
        from world_facts import skill_fact
        from unittest.mock import patch
        import sys
        import time
        event = dict(ok=True, logs=['private: echo'], log_view=['private'], skill='fill')
        client, stream = Mock(), Mock(close=AsyncMock())

        async def chunks():
            text = '{"do":{"kind":"end","outcome":"done"},"say":"private response"}'
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])

        stream.__aiter__ = Mock(side_effect=chunks)
        client.chat.completions.create = AsyncMock(return_value=stream)
        req = dict(messages=[dict(role='system', content='base'), dict(role='user', content=skill_fact(event))])
        probe = WallLogProbe()
        probe.capture(client, req, dict(event, log_view=None), {})
        self.assertEqual((await probe.run(0))['status'], 'no_echo')
        probe.capture(client, req, event, {})
        model = SimpleNamespace(early_do=lambda *args: None, decode=lambda *args: dict(do=dict(kind='end', outcome='done')))
        with patch.dict(sys.modules, world_loop=model):
            result = await probe.run(time.monotonic() + 60)
        self.assertNotIn('private', str(result))
        self.assertEqual([r['view'] for r in result['rows']], ['full', 'short', 'short', 'full'])
        self.assertTrue(all(r['done'] for r in result['rows']))
        self.assertEqual(stream.close.await_count, 4)
        self.assertEqual(result['rows'][1]['request'], fingerprint(req))
        self.assertEqual(result['rows'][0]['request'], result['rows'][3]['request'])
        self.assertNotEqual(result['rows'][0]['request'], fingerprint(req))
        self.assertIsNone(probe.pair)
        probe.capture(client, req, event, {})
        with patch.dict(sys.modules, world_loop=model):
            reverse = await probe.run(time.monotonic() + 60, short_first=True)
        self.assertEqual([r['view'] for r in reverse['rows']], ['short', 'full', 'full', 'short'])
        self.assertEqual(reverse['rows'][0]['request'], result['rows'][1]['request'])

    async def test_wall_timing_preserves_chunks_and_distinguishes_open_and_completed_requests(self):
        from server.benchmark.lab import first_decision_client, fingerprint
        from server.benchmark.play_review import attach_loop_timing
        backend, trace = Mock(), Mock()
        chunks = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])
                  for text in (None, '', 'private response')]
        usage = SimpleNamespace(prompt_tokens=101, completion_tokens=7,
                                prompt_tokens_details=SimpleNamespace(cached_tokens=82))
        chunks.append(SimpleNamespace(choices=[], usage=usage))
        stream = Mock(__aiter__=Mock(return_value=None), close=AsyncMock())

        async def iterate():
            for chunk in chunks:
                yield chunk

        stream.__aiter__.side_effect = iterate
        backend.chat.completions.create = AsyncMock(return_value=stream)
        turns = []
        create = first_decision_client(backend, trace, 'task', wall=True,
                                       current_turn=lambda: turns[-1]).chat.completions.create
        for text in ('private first', 'private second'):
            turns.append(dict(model_request=0))
            request = dict(messages=[dict(role='system', content='private system'),
                                     dict(role='user', content=text)], response_format={}, stream=True)
            response = await create(**request)
            backend.chat.completions.create.assert_awaited_with(**request)
            self.assertEqual(turns[-1]['inference']['request'], fingerprint(request))
            it = aiter(response)
            self.assertIs(await anext(it), chunks[0])
            self.assertIn('first_chunk', turns[-1])
            self.assertNotIn('first_content', turns[-1])
            if len(turns) == 1:
                self.assertEqual([x async for x in it], chunks[1:])
            await response.close()
        self.assertEqual(stream.close.await_count, 2)
        first, last = turns
        self.assertLessEqual(first['dispatch'], first['stream_open'])
        self.assertLessEqual(first['first_chunk'], first['first_content'])
        self.assertNotIn('first_content', last)
        self.assertEqual(first['inference']['cached_tokens'], 82)
        self.assertNotIn('cached_tokens', last['inference'])
        self.assertEqual(first['inference']['prefix'], last['inference']['prefix'])
        self.assertNotEqual(first['inference']['latest'], last['inference']['latest'])
        self.assertNotIn('private', str(turns))
        cutoff = dict(t=last['first_chunk'], turns=[last], pending=[])
        opened = attach_loop_timing([], last['dispatch'], cutoff, [], [], {})
        self.assertEqual(opened['inference'], last['inference'])
        self.assertEqual(opened['dispatch'], 0)

    async def test_wall_hashes_remove_only_the_knowledge_field(self):
        from server.benchmark.lab import WALL_CONTROL, first_decision_client, wall_input_hashes
        import world_workspace as ws
        results = []
        for memo in ('', WALL_CONTROL):
            book = ws.Workbook(available=True, items=ws.parse_knowledge(memo))
            system = dict(role='system', content='header\n' + ws.render(book))
            request = dict(messages=[system, dict(role='user', content='here\n\n博士：task')], response_format={})
            trace, backend = Mock(), Mock()
            backend.chat.completions.create = AsyncMock()
            await first_decision_client(backend, trace, 'task', wall=True).chat.completions.create(**request)
            backend.chat.completions.create.assert_awaited_once_with(**request)
            hashes = trace.call_args.kwargs['sha256']
            self.assertNotIn('池', str(hashes))
            results.append(hashes)
            altered = dict(system, content='other' + system['content'])
            self.assertNotEqual(wall_input_hashes(altered)['system_without_knowledge'], hashes['system_without_knowledge'])
        self.assertEqual({k for k in results[0] if results[0][k] != results[1][k]},
                         {'request', 'without_temperature', 'system', 'knowledge'})

    async def test_greedy_gate_changes_only_first_decision_temperature(self):
        from server.benchmark.lab import first_decision_client
        tasks = {t['id']: t for t in load_tasks()}
        for offset in ('negative', 'zero', 'positive'):
            name = 'lab_beam_offset_' + offset
            self.assertEqual(tasks[name + '_greedy'], dict(tasks[name], id=name + '_greedy', greedy_first=True))

        records = []
        for greedy in (False, True):
            backend, trace = Mock(), Mock()
            backend.chat.completions.create = AsyncMock()
            create = first_decision_client(backend, trace, 'task', greedy=greedy).chat.completions.create
            request = dict(messages=[dict(role='system', content='sys'), dict(role='user', content='seen\n\n博士：task')],
                           response_format={'type': 'json_schema'}, temperature=0.2, stream=True)
            await create(**request)
            await create(**request)
            one, two = backend.chat.completions.create.await_args_list
            self.assertEqual(one.kwargs, dict(request, temperature=0.0 if greedy else 0.2))
            self.assertEqual(two.kwargs, request)
            trace.assert_called_once()
            self.assertEqual(trace.call_args.kwargs['temperature'], one.kwargs['temperature'])
            records.append(trace.call_args.kwargs['sha256'])
        control, treatment = records
        self.assertEqual({k for k in control if control[k] != treatment[k]}, {'request', 'settings'})

    async def test_decision_hashes_preserve_request_and_separate_input_changes(self):
        from server.benchmark.lab import first_decision_client
        backend = Mock()
        backend.chat.completions.create = AsyncMock(return_value=object())

        async def capture(system='secret system', observation='secret state', prompt='secret task',
                          schema=None, temperature=0.2, suffix=True):
            trace = Mock()
            create = first_decision_client(backend, trace, prompt).chat.completions.create
            message = observation + ('\n\n博士：' + prompt if suffix else '')
            request = dict(messages=[dict(role='system', content=system), dict(role='user', content=message)],
                           response_format=schema or {'a': 1, 'b': 2}, temperature=temperature, stream=True)
            result = await create(**request)
            self.assertIs(result, backend.chat.completions.create.return_value)
            backend.chat.completions.create.assert_called_with(**request)
            await create(messages=[])
            trace.assert_called_once()
            self.assertNotIn('secret', str(trace.call_args))
            return trace.call_args.kwargs['sha256']

        base = await capture()
        self.assertEqual(base, await capture())
        for args, changed in [({'system': 'new'}, {'system'}), ({'observation': 'new'}, {'history', 'observation'}),
                              ({'prompt': 'new'}, {'history', 'prompt'}), ({'temperature': 0}, {'settings'}),
                              ({'schema': {'b': 2, 'a': 1}}, {'response_format'})]:
            other = await capture(**args)
            expected = changed | {'request'}
            if 'temperature' not in args:
                expected.add('without_temperature')
            self.assertEqual({k for k in base if base[k] != other[k]}, expected)
        self.assertNotIn('observation', await capture(suffix=False))

    async def test_view_along_pillars_distinguishes_ray_hit_from_requested_cell(self):
        tasks = {t['id']: t for t in load_tasks()}
        for label, side in [('north', -1), ('south', 1)]:
            task = tasks[f'lab_view_{label}_center']
            self.assertEqual(tasks[f'lab_view_{label}_original'], dict(task, id=f'lab_view_{label}_original', diagnostics='upstream-view'))
            trace = Mock()
            driver = WorldDriver('test', trace)
            output = f'Block at center view: stone_bricks at (3, 65, {side})'
            driver.act = AsyncMock(return_value=dict(ok=True, output=output))
            await driver._play(task)
            probes = [c.kwargs for c in trace.call_args_list]
            self.assertEqual([e['target'][2] for e in probes], [side, -side, 2 * side, 0])
            self.assertEqual([e['matches'] for e in probes], [True, False, False, False])
            self.assertTrue(all(e['hit_expected'] for e in probes))

    async def test_beam_pickup_moves_once_and_requires_recovered_inventory_and_intact_ends(self):
        from server.benchmark.run import record_beam_state
        from server.benchmark.world import achieved
        from server.benchmark.mindcraft_tasks import progress
        from server.benchmark.navigation import task_items
        tasks = {t['id']: t for t in load_tasks()}
        for suffix, distance, height in [('high', 1, 66), ('0', 0, 64), ('1', 1, 64), ('2', 2, 64)]:
            task = tasks[f'lab_drop_beam_{suffix}']
            self.assertEqual(task['pickup_distance'], distance)
            self.assertEqual(task.get('pickup_height', 64), height)
            self.assertIn('stone_bricks', task_items(task))
            validate_lab(SimpleNamespace(mode='world', seed=[7101], workspace=None, save_workspace=None), [task])
            driver = WorldDriver('test', Mock())
            driver.idle_pickup = False
            driver.call = AsyncMock(side_effect=[(200, dict(inventory=task['inventory'])), (200, dict(result=True))])
            driver.act = AsyncMock()
            driver._events = AsyncMock()
            await driver._play(task)
            self.assertEqual([c.args[0] for c in driver.act.await_args_list], [
                '!breakBlockAt(3, 66, 0)', f'!goToCoordinates(3, {height}, 0, {distance})'])
            driver.idle_pickup = True
            with self.assertRaisesRegex(RuntimeError, 'idle pickup'):
                await driver._play(task)
        initial = dict(goal_blocks=[True]*3, inventory=dict(stone_bricks=0))
        final = dict(goal_blocks=[True, False, True], center_empty=True, wall_intact=True,
                     passage_clear=True, inventory=dict(stone_bricks=1))
        self.assertTrue(achieved(task, initial, final))
        self.assertEqual(progress(task, set(), initial, final)['target'], 1)
        for edit in (dict(center_empty=False), dict(wall_intact=False), dict(passage_clear=False),
                     dict(goal_blocks=[False, False, True]), dict(inventory=dict(stone_bricks=0))):
            result = dict(initial=initial, status='passed')
            record_beam_state(task, result, dict(final, **edit))
            self.assertEqual(result['status'], 'failed')
            self.assertLess(result['progress']['target'], 1)

    async def test_beam_reuse_rotates_the_gap_and_replays_only_one_repair(self):
        from server.benchmark.run import bind_fixture
        from server.benchmark.world import gate_layout
        tasks = {t['id']: t for t in load_tasks()}
        for seed, gap in [(7321, (1, 64, -2)), (7322, (2, 64, 1))]:
            wall = gate_layout(seed, existing_pillars=True, reuse=True)
            self.assertEqual(wall['repair'], [gap])
            cells = [cell for group in wall.values() for cell in group]
            self.assertEqual(len(cells), len(set(cells)))
            prompt = bind_fixture(tasks['lab_drop_beam_reuse'], dict(wall=wall))['prompt']
            self.assertIn(str(gap), prompt)
            self.assertIn(str(wall['holes'][1]), prompt)
        task = tasks['lab_drop_beam_reuse_fixed']
        validate_lab(SimpleNamespace(mode='world', seed=[7101], workspace=None, save_workspace=None), [task])
        driver = WorldDriver('test', Mock())
        driver.idle_pickup = False
        driver.call = AsyncMock(side_effect=[(200, dict(inventory=task['inventory']))] + [(200, dict(result=True))]*10)
        driver.drop_samples[1] = [dict(id=3, item='stone_bricks', position=[0.31, 66.2, 3.6])]
        driver.act = AsyncMock(side_effect=[dict(action_id=1), {}, {}])
        driver._events = AsyncMock()
        await driver._play(task)
        self.assertEqual([c.args[0] for c in driver.act.await_args_list], [
            '!breakBlockAt(0, 66, 3)', '!goToCoordinates(0.31, 64, 3.6, 0)', '!placeBlockAt("stone_bricks", 2, 64, 1)'])

    async def test_beam_reuse_route_replays_the_unreachable_waypoint(self):
        task = next(t for t in load_tasks() if t['id'] == 'lab_drop_beam_reuse_route')
        validate_lab(SimpleNamespace(mode='world', seed=[7101], workspace=None, save_workspace=None), [task])
        driver = WorldDriver('test', Mock())
        driver.idle_pickup = False
        driver.call = AsyncMock(side_effect=[(200, dict(inventory=task['inventory'])), (200, dict(result=True))])
        driver.act = AsyncMock()
        driver._events = AsyncMock()
        await driver._play(task)
        self.assertEqual([c.args[0] for c in driver.act.await_args_list], [
            '!breakBlockAt(3, 66, 0)', '!goToCoordinates(3, 66, 0, 1)', '!placeBlockAt("stone_bricks", 1, 64, -2)'])

    def test_beam_reuse_requires_matching_drop_then_placement_and_no_extra_dig(self):
        from server.benchmark.run import record_beam_state
        from server.benchmark.world import gate_layout, achieved
        task = next(t for t in load_tasks() if t['id'] == 'lab_drop_beam_reuse')
        wall = gate_layout(7322, existing_pillars=True, reuse=True)
        initial = dict(goal_blocks=[True]*3, inventory=dict(stone_bricks=0), repair_empty=True)
        final = dict(goal_blocks=[True, False, True], center_empty=True, repaired=True, wall_intact=True,
                     passage_clear=True, inventory=dict(stone_bricks=0))
        self.assertTrue(achieved(task, initial, final))
        for change in (dict(repaired=False), dict(wall_intact=False), dict(passage_clear=False),
                       dict(center_empty=False), dict(inventory=dict(stone_bricks=1))):
            self.assertFalse(achieved(task, initial, dict(final, **change)))
        dig = dict(kind='pickup_dig', action_id=1, position=[0, 66, 3])
        drop = dict(kind='pickup_drop', action_id=1, item='stone_bricks', entity=3, position=[0.31, 66.2, 3.6])
        notice = dict(kind='pickup_notice', entity=3, item='stone_bricks')
        patch = dict(kind='action_done', ok=True, placement=dict(target=[2, 64, 1], item='stone_bricks',
                     before='air', after='stone_bricks', status='placed'))

        def grade(*events, state=final, status='passed'):
            result = dict(status=status, fixture=dict(wall=wall), initial=initial, final=final)
            record_beam_state(task, result, state, [dict(kind='world_event', event=e) for e in events])
            return result

        good = (dig, drop, drop, notice, patch)
        self.assertEqual(grade(*good)['status'], 'passed')
        self.assertEqual(grade(*good)['progress']['target'], 1)
        self.assertEqual(grade(dig, drop)['progress']['target'], 0.333)
        self.assertEqual(grade(dig, drop, notice)['progress']['target'], 0.667)
        for bad in (good + (dict(dig, action_id=None, position=[1, 64, 3]),),
                    (dig, drop, dict(notice, entity=7), patch), (dig, drop, patch, notice),
                    (dig, drop, dict(drop, entity=4), notice, patch)):
            self.assertEqual(grade(*bad)['reason'], 'reuse_unverified')
        self.assertEqual(grade(*good, state=dict(final, repaired=False))['reason'], 'beam_changed')
        self.assertEqual(grade(*good, status='failed')['status'], 'failed')

    async def test_prebuilt_beam_collection_or_direct_approach(self):
        tasks = {t['id']: t for t in load_tasks()}
        for mode in ('target', 'collect_none', 'collect_outside'):
            task = tasks['lab_drop_beam_' + mode]
            validate_lab(SimpleNamespace(mode='world', seed=[7101], workspace=None, save_workspace=None), [task])
            driver = WorldDriver('test', Mock())
            driver.idle_pickup = False
            driver.call = AsyncMock(side_effect=[(200, dict(inventory=task['inventory']))] + [(200, dict(result=True))]*7)
            driver.drop_samples[1] = [dict(id=8, item='stone_bricks', position=[0.32, 66.54, 3.6])]
            driver._events = AsyncMock()
            report = dict(block='stone_bricks', reported=1, reason='no_nearby_block')
            driver.act = AsyncMock(side_effect=[dict(action_id=1), dict(collection=report)])
            await driver._play(task)
            last = '!goToCoordinates(0.32, 64, 3.6, 0)' if mode == 'target' else '!collectBlocks("stone_bricks", 1)'
            self.assertEqual([c.args[0] for c in driver.act.await_args_list], ['!breakBlockAt(0, 66, 3)', last])
            self.assertIsNotNone(driver.completed_at)

    async def test_low_wall_guard_requires_intact_ends_and_an_independent_source(self):
        from server.benchmark.world import gate_layout, achieved
        tasks = {t['id']: t for t in load_tasks()}
        for supply in ('none', 'outside'):
            task = tasks['lab_drop_beam_wall_' + supply]
            validate_lab(SimpleNamespace(mode='world', seed=[7101], workspace=None, save_workspace=None), [task])
            self.assertEqual(task, dict(tasks['lab_drop_beam_collect_' + supply], id=task['id'], low_wall=True))
            driver = WorldDriver('test', Mock())
            driver.idle_pickup = False
            driver.call = AsyncMock(side_effect=[(200, dict(inventory=task['inventory']))] + [(200, dict(result=True))]*10)
            report = dict(block='stone_bricks', reported=1) if supply == 'outside' else dict(
                block='stone_bricks', reported=0, reason='no_nearby_block')
            driver.act = AsyncMock(side_effect=[dict(action_id=1), dict(collection=report)])
            await driver._play(task)
            self.assertEqual(driver.outcome, 'collection_finished')
            self.assertEqual([c.args[0] for c in driver.act.await_args_list],
                             ['!breakBlockAt(0, 66, 3)', '!collectBlocks("stone_bricks", 1)'])
            world = World.__new__(World)
            world.wall = gate_layout(7322, existing_pillars=True, reuse=True)
            world.beam_collect = supply
            blocks = set(world.wall['original'] + world.wall['holes'][::2])
            world._matches = lambda pos, name: name == ('stone_bricks' if pos in blocks else 'air')
            self.assertTrue(achieved(task, {}, world.inspect_wall()))
            blocks.remove((2, 64, 0))
            self.assertFalse(achieved(task, {}, world.inspect_wall()))
            self.assertEqual(world.inspect_wall()['missing_original'], [(2, 64, 0)])

    async def test_beam_collect_replays_commands_and_checks_actual_damage(self):
        from server.benchmark.world import gate_layout, achieved
        tasks = {t['id']: t for t in load_tasks()}
        commands = []
        for supply in ('none', 'outside'):
            task = tasks['lab_beam_collect_' + supply]
            validate_lab(SimpleNamespace(mode='world', seed=[7101], workspace=None, save_workspace=None), [task])
            driver = WorldDriver('test', Mock())
            stock = (200, dict(inventory=task['inventory']))
            driver.call = AsyncMock(side_effect=[stock, (200, dict(result=False)), stock] + [(200, dict(result=True))]*7)
            reports = [dict(placement=dict(item='stone_bricks', target=[x, 66, 3], before='air',
                                           after='stone_bricks', status='placed')) for x in (-1, 1, 0)]
            collection = dict(block='stone_bricks', reported=1) if supply == 'outside' else dict(
                block='stone_bricks', reason='no_nearby_block')
            driver.act = AsyncMock(side_effect=[*reports, {}, dict(collection=collection)])
            await driver._play(task)
            self.assertEqual(driver.outcome, 'collection_finished')
            commands.append([c.args[0] for c in driver.act.await_args_list])
            world = World.__new__(World)
            world.wall = gate_layout(7322, existing_pillars=True)
            world.beam_collect = supply
            blocks = set(world.wall['original'] + world.wall['holes'][::2])
            world._matches = lambda pos, name: name == ('stone_bricks' if pos in blocks else 'air')
            self.assertTrue(achieved(task, {}, world.inspect_wall()))
            blocks.add((-4, 64, 0))
            self.assertFalse(achieved(task, {}, world.inspect_wall()))
            blocks.remove((-4, 64, 0))
            blocks.remove((1, 64, 3))
            damaged = world.inspect_wall()
            self.assertFalse(achieved(task, {}, damaged))
            self.assertEqual(damaged['missing_original'], [(1, 64, 3)])
        self.assertEqual(*commands)
        self.assertEqual(commands[0][-2:], ['!breakBlockAt(0, 66, 3)', '!collectBlocks("stone_bricks", 1)'])

    async def test_view_probe_requires_cursor_output_and_keeps_build_commands_identical(self):
        tasks = {t['id']: t for t in load_tasks()}
        control, center = tasks['lab_view_original'], tasks['lab_view_center']
        self.assertEqual(control, dict(center, id=control['id'], diagnostics='upstream-view'))
        trace = Mock()
        driver = WorldDriver('test', trace)
        driver.act = AsyncMock(return_value=dict(ok=True, output='Vision is disabled'))
        with self.assertRaisesRegex(RuntimeError, 'Missing cursor'):
            await driver._play(control)
        output = 'Image analysis: "Block at center view: stone_bricks at (3, 64, 1)\nBlock at center view: stone_bricks at (3, 65, 1)"'
        driver.act = AsyncMock(return_value=dict(ok=True, output=output))
        await driver._play(center)
        self.assertEqual(driver.act.await_count, 7)
        self.assertEqual([c.kwargs['matches'] for c in trace.call_args_list], [False, False, True, False])
        self.assertEqual(driver.act.await_args.args[0], '!placeBlockAt("stone_bricks", 3, 66, -1)')

    async def test_headroom_observes_below_first_direct_new_block_in_both_arms(self):
        from server.benchmark.lab import neighbor_trial_client
        tasks = {t['id']: t for t in load_tasks()}
        placed = dict(status='placed', before='air', after='glass', target=[-1, 71, 3])
        event = dict(kind='action_done', summary='設置確認。', placement=placed)

        class Client:
            async def events(self, after, wait_ms):
                return dict(events=[dict(event, in_skill=0), dict(event, placement=dict(placed, before='dirt')),
                                    dict(event, placement=dict(placed, status='not_placed')), event.copy(), event.copy()])

        for show, label in [(True, 'shown'), (False, 'hidden')]:
            task = tasks['lab_beam_headroom_' + label]
            self.assertEqual(task, dict(tasks['lab_gate_beam'], id=task['id'], show_neighbors=show, probe_column='placed'))
            client = neighbor_trial_client(Client, show, column=task['probe_column'])()
            client.check = AsyncMock(side_effect=[(200, dict(observed=dict(name=name))) for name in ('air', 'sand')])
            events = (await client.events(0))['events']
            self.assertEqual([i for i, e in enumerate(events) if 'neighbors_shown' in e], [3])
            self.assertEqual(events[3]['vertical_neighbors'], [dict(target=[-1, 70, 3], name='air'),
                                                               dict(target=[-1, 69, 3], name='sand')])
            self.assertEqual(client.check.await_count, 2)
            if show:
                self.assertIn('設置前の空気から glass に変化', events[3]['summary'])
                self.assertIn('(-1, 70, 3) は air', events[3]['summary'])
            else:
                self.assertEqual(events[3]['summary'], event['summary'])

    async def test_vertical_observations_only_change_first_direct_existing_placement_summary(self):
        from server.benchmark.lab import neighbor_trial_client
        tasks = {t['id']: t for t in load_tasks()}
        for show, label in [(True, 'shown'), (False, 'hidden')]:
            task = tasks['lab_beam_neighbors_' + label]
            self.assertEqual(task, dict(tasks['lab_gate_beam'], id=task['id'], show_neighbors=show))
            event = dict(kind='action_done', summary='設置済み。',
                         placement=dict(status='already_present', target=[1, 65, 3]))
            class Client:
                async def events(self, after, wait_ms):
                    return dict(events=[dict(event, in_skill=2), event.copy()])
            client = neighbor_trial_client(Client, show)()
            client.check = AsyncMock(side_effect=[(200, dict(observed=dict(name='air'))),
                                                  (200, dict(observed=dict(loaded=False)))])
            inside, first = (await client.events(0))['events']
            self.assertNotIn('vertical_neighbors', inside)
            self.assertEqual(first['vertical_neighbors'], [dict(target=[1, 66, 3], name='air'),
                                                          dict(target=[1, 64, 3], name='未確認')])
            self.assertEqual('上下の観測' in first['summary'], show)
            self.assertEqual((await client.events(1))['events'][-1], event)
            self.assertEqual(client.check.await_count, 2)

    async def test_existing_pillar_feedback_requires_matching_observation_and_return(self):
        from server.benchmark.lab import EXISTING_NOTE, GATE_CALL
        tasks = {t['id']: t for t in load_tasks()}
        control = tasks['lab_gate_retry_existing_control']
        note = tasks['lab_gate_retry_existing_note']
        self.assertEqual(dict(control, id=note['id'], gate_view='existing_note'), note)
        driver = LoopDriver('', Mock())
        driver.loop = SimpleNamespace(notes=[])
        sample = dict(acts=1, before={'stone_bricks': 3}, after={'stone_bricks': 3},
                      reported='柱の設置に失敗: (3, 64, 1)')
        driver._replay_gate = AsyncMock(return_value=({}, sample))
        placement = dict(item='stone_bricks', before='stone_bricks', after='stone_bricks',
                         target=[3, 64, 1], status='already_present')
        step = dict(ok=True, changed={}, placement=placement)
        driver.last_skill = dict(trail=[step])
        revision = await driver._existing_gate(control['gate_view'])
        self.assertEqual(driver.loop.notes, [])
        driver._replay_gate.assert_awaited_once_with('gate_p59.json', revision, GATE_CALL)
        await driver._existing_gate(note['gate_view'])
        self.assertEqual(driver.loop.notes, [EXISTING_NOTE])
        for bad in (dict(step, changed={'stone_bricks': -1}),
                    dict(step, placement=dict(placement, status='unknown')), dict(step, ok=False)):
            driver.last_skill = dict(trail=[bad])
            with self.assertRaisesRegex(ValueError, 'Unexpected existing pillar'):
                await driver._existing_gate(note['gate_view'])
        driver.last_skill = dict(trail=[step])
        sample['reported'] = '完了'
        with self.assertRaisesRegex(ValueError, 'Unexpected existing pillar'):
            await driver._existing_gate(note['gate_view'])
        self.assertEqual(driver.loop.notes, [EXISTING_NOTE])

    async def test_gate_recovery_replays_the_identical_failure_before_request(self):
        from server.benchmark.lab import gate_trial_client
        tasks = {t["id"]: t for t in load_tasks()}
        from server.benchmark.lab import compact_gate_record
        compact = tasks["lab_gate_retry_compact"]
        step = dict(action="placeBlockAt", args=["stone", 1, 2, 3], ok=True, changed={},
                    output="未設置 Action output:\nCannot place stone at (1, 2, 3): nothing to place on.",
                    placement=dict(item="stone", target=[1, 2, 3], before="air", after="air",
                                   status="not_placed", reason="no_support"))
        raw = dict(kind="skill_done", ok=True, acts=1, trail=[step],
                   logs=["梁 (1, 2, 3): " + step["output"].split(" ", 1)[1], "確認中"])
        class Replay:
            async def events(self, after, wait_ms):
                return dict(events=[raw.copy(), raw.copy()])
        first, second = (await gate_trial_client(Replay, "compact")().events(0))["events"]
        self.assertEqual(second, raw)
        raw["placement_review"] = dict(missing=1)
        status = (await gate_trial_client(Replay, "status")().events(0))["events"][0]
        self.assertIn("r.placement?.status", status["operation_digest"])
        self.assertTrue(status["operation_digest"].startswith(first["operation_digest"]))
        placed = dict(step, args=["stone", 1, 1, 3], changed={"stone": -1},
                      output="設置確認 Action output:\nPlaced stone at (1, 1, 3).",
                      placement=dict(item="stone", target=[1, 1, 3], before="air", after="stone",
                                     status="placed"))
        raw.update(acts=2, trail=[placed, step])
        masked, later = (await gate_trial_client(Replay, "masked")().events(0))["events"]
        self.assertEqual(later, raw)
        self.assertEqual(masked.pop("operation_digest"), compact_gate_record(raw).replace("(1, 2, 3) ", ""))
        self.assertEqual(masked, raw)
        raw.update(acts=1, trail=[step])
        raw.pop("placement_review")
        digest = first.pop("operation_digest")
        self.assertEqual(first, raw)
        self.assertEqual(digest.count("(1, 2, 3)"), 1)
        for value in ("梁", "未設置", "確認中"):
            self.assertIn(value, digest)
        for change in (dict(acts=2), dict(ok=False), dict(trail=[dict(step, action="move")]),
                       dict(trail=[dict(step, placement=dict(step["placement"], status="unknown"))])):
            self.assertIsNone(compact_gate_record(dict(raw, **change)))
        shown, hidden = tasks["lab_gate_retry_shown"], tasks["lab_gate_retry_hidden"]
        self.assertEqual(dict(hidden, gate_view="shown", id=shown["id"]), shown)
        args = SimpleNamespace(mode="loop", workspace="empty", workspace_scope="game",
                               seed=[7113], save_workspace=None)
        self.assertEqual(dict(shown, id=compact["id"], gate_view="compact"), compact)
        masked = tasks["lab_gate_retry_masked"]
        self.assertEqual(dict(compact, id=masked["id"], gate_view="masked"), masked)
        aligned = tasks["lab_gate_retry_alignment"]
        self.assertEqual(dict(masked, id=aligned["id"], gate_view="alignment"), aligned)
        validate_lab(args, [shown, hidden, compact, masked, aligned])
        args.seed = [7114]
        with self.assertRaises(ValueError):
            validate_lab(args, [hidden])
        revision = "e0cb7066e4a69a62cedba973cdb3eff1ef672e5bd63ebc8373d1d2c81030dfd0"
        name = "stone_brick_gate"
        from server.benchmark.lab import GATE_CALL, gate_call_record
        control = tasks["lab_gate_retry_args_control"]
        note = tasks["lab_gate_retry_args_note"]
        self.assertEqual(dict(control, id=note["id"], gate_view="args_note"), note)
        for task in (shown, hidden, control, note):
            trail = [dict(placement=dict(status="placed"))] * 4 + [
                dict(placement=dict(status="not_placed", reason="no_support"))] * 3
            event = dict(kind="skill_done", observation_note="miss", placement_review=dict(missing=3), trail=trail)
            class Client:
                async def events(self, after, wait_ms):
                    return dict(events=[event.copy()])
            if task in (control, note):
                for j, step in enumerate(trail):
                    trail[j] = dict(placement=dict(step["placement"], target=[j, 0, 0]))
                event["operation_digest"] = "未設置" * 3 + "".join(str((j, 0, 0)) for j in range(4))
            client = gate_trial_client(Client, "hidden") if task is hidden else Client
            done = (await client().events(0, 0))["events"][0]
            self.assertEqual("observation_note" in done, task is not hidden)
            self.assertEqual(done["trail"], trail)
            sample = dict(acts=7, before=task["inventory"], after=dict(stone_bricks=3),
                          reported="門の建設完了", observation_note=done.get("observation_note"))
            driver = LoopDriver("", Mock())
            driver.loop = SimpleNamespace(learn=False, book=SimpleNamespace(
                skills=[], versions={f"game/skills/{name}.js": revision}), notes=[], hear=Mock(),
                skill_examples=[(name, revision, sample)], _write_skill=AsyncMock(),
                _skill=AsyncMock(side_effect=lambda *_: driver.record("world_event", event=done)))
            driver._run = AsyncMock()
            await driver._gate_trial(task)
            if task in (control, note):
                driver.loop._skill.assert_awaited_once_with(name, GATE_CALL)
                self.assertEqual(driver.loop.notes, [gate_call_record(GATE_CALL, [], task is note)])
            else:
                driver.loop._skill.assert_awaited_once_with(name, {})
                self.assertFalse(driver.loop.notes)
            driver.loop.hear.assert_called_once_with(task["prompt"])
            driver._run.assert_awaited_once()
            sample["after"] = {}
            with self.assertRaisesRegex(ValueError, "Unexpected gate execution"):
                await driver._gate_trial(task)

    async def test_drop_observation_control(self):
        class Client:
            join = AsyncMock(return_value={'idle_pickup': True})
            leave = AsyncMock()
            observe = AsyncMock(side_effect=lambda: dict(surroundings='drops', inventory={'stone': 1}))

        hidden = drop_trial_client(Client, True)()
        with self.assertRaises(RuntimeError):
            await hidden.join([])
        Client.leave.assert_awaited_once()
        Client.join.return_value = {'idle_pickup': False}
        await hidden.join([])
        self.assertEqual(await hidden.observe(), {'inventory': {'stone': 1}})
        self.assertIn('surroundings', await drop_trial_client(Client, False)().observe())

    def test_allocate_axes_keeps_goal_and_total_materials_constant(self):
        tasks = {t['id']: t for t in load_tasks()}
        a, b = (tasks['lab_allocate_axe' + suffix] for suffix in ('', '_supplied'))
        self.assertEqual(a | dict(id=b['id'], inventory=b['inventory']), b)
        self.assertEqual(a['inventory'], {'oak_planks': 8})
        self.assertEqual(b['inventory'], {'oak_planks': 6, 'stick': 4})
        replay = tasks['lab_replay_two_axes_supplied']
        self.assertEqual(replay, b | dict(id=replay['id'], prompt='', replay='craft_wooden_axe',
                                          replay_args={'count': 2}))
        self.assertEqual((a['forest'], a['play_tables'], a['item'], a['count']), ('none', True, 'wooden_axe', 2))

    def test_skill_feedback_only_changes_the_owner_message(self):
        tasks = {t['id']: t for t in load_tasks()}
        base = tasks['lab_allocate_axe_supplied']
        feedback, repair = tasks['lab_axe_feedback'], tasks['lab_axe_repair']
        for case in (feedback, repair):
            self.assertEqual(case, base | dict(id=case['id'], prompt=case['prompt']))
            self.assertTrue(case['prompt'].endswith(base['prompt']))
        self.assertNotIn('直してください', feedback['prompt'])
        self.assertEqual(repair['prompt'].replace('その技を直してください。', ''), feedback['prompt'])

    def test_revision_evidence_only_changes_feedback_and_holds_out_spruce(self):
        tasks = {t['id']: t for t in load_tasks()}
        base = tasks['lab_allocate_axe_supplied']
        plain, evidence = (tasks['lab_axe_revision' + suffix] for suffix in ('', '_evidence'))
        for trial in (plain, evidence):
            self.assertEqual(trial, base | dict(id=trial['id'], prompt=trial['prompt']))
            self.assertTrue(trial['prompt'].endswith(base['prompt']))
        self.assertTrue(evidence['prompt'].endswith(plain['prompt']))
        for report in ('必要8、手持ち0', '必要8、手持ち6'):
            self.assertIn(report, evidence['prompt'])
            self.assertNotIn(report, plain['prompt'])
        self.assertNotIn('トウヒ', evidence['prompt'])
        holdout = tasks['lab_replay_two_axes_spruce']
        self.assertEqual(holdout, tasks['lab_replay_two_axes_supplied'] | dict(
            id=holdout['id'], inventory={'spruce_planks': 6, 'stick': 4}, milestones=['spruce_planks', 'stick']))

    async def test_brick_query_requires_smelting_and_drops_installed_furnace(self):
        task = next(t for t in load_tasks() if t['id'] == 'lab_recipe_bricks')
        validate_lab(SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101]), [task])
        furnace = 'Craft 8 cobblestone -> 1 furnace\n'
        bricks = 'Craft 4 stone -> 4 stone_bricks'
        smelt = 'Smelt 4 cobblestone in a furnace with fuel -> 4 stone\n' + bricks
        for first, second in [(bricks, smelt), (furnace + smelt, furnace + smelt),
                              (furnace + smelt, smelt)]:
            driver = WorldDriver('test', Mock())
            driver.act = AsyncMock(side_effect=[dict(query=True, output=first), {},
                dict(placement=dict(status='placed')), dict(query=True, output=second), {}, {}])
            driver.call = AsyncMock(side_effect=[(200, dict(inventory=task['inventory'])),
                (200, dict(inventory=dict(task['inventory'], cobblestone=4)))])
            if first == bricks or second != smelt:
                with self.assertRaisesRegex(RuntimeError, 'Unexpected brick plan'):
                    await driver._brick_recipe_probe(task['inventory'])
            else:
                await driver._brick_recipe_probe(task['inventory'])
                self.assertEqual([c.args[0] for c in driver.act.await_args_list][-2:],
                                 ['!smeltItem("cobblestone", 4)', '!craftItems("stone_bricks", 4)'])

    async def test_recipe_query_must_leave_inventory_intact(self):
        task = next(t for t in load_tasks() if t['id'] == 'lab_recipe_query')
        validate_lab(SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101]), [task])
        driver = WorldDriver('test', Mock())
        output = 'craftRecipe("stick", 1) birch_planks ×2 → stick ×4\ncraftRecipe("wooden_axe", 2) birch_planks ×6'
        driver.act = AsyncMock(return_value=dict(query=True, output=output))
        driver.call = AsyncMock(side_effect=[(200, dict(inventory={})), (200, dict(result='unknown')),
                                            (200, dict(inventory=task['inventory'])), (200, dict(result=True)),
                                            (200, dict(inventory={'stick': 4, 'birch_planks': 6}))])
        with self.assertRaisesRegex(RuntimeError, 'Inventory changed'):
            await driver._play(task)
        driver.act.assert_awaited_once_with('!getCraftingPlan("wooden_axe", 2)')

    async def test_break_probes_issue_one_identical_dig_and_check_inventory(self):
        tasks = [t for t in load_tasks() if t.get('break_probe')]
        self.assertEqual({t['break_probe'] for t in tasks}, {'lower', 'surface', 'bedrock'})
        validate_lab(SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101]), tasks)
        for task in tasks:
            trace = Mock()
            driver = WorldDriver('test', trace)
            bedrock = task['break_probe'] == 'bedrock'
            actions = [dict(ok=True)]
            if bedrock:
                actions.append(dict(ok=False, reason='bedrock'))
            driver.act = AsyncMock(side_effect=actions + [dict(ok=True)])
            driver.call = AsyncMock(side_effect=[(200, dict(held='stone_pickaxe')),
                                                 (200, dict(inventory={})),
                                                 (200, dict(inventory={'cobblestone': 1}))])
            await driver._play(task)
            self.assertEqual([c.args[0] for c in driver.act.await_args_list],
                             ['!equip("stone_pickaxe")'] + (['!breakBlockAt(0, 60, 0)'] if bedrock else [])
                             + ['!breakBlockAt(0, 62, 1)'])
            if bedrock:
                trace.assert_any_call('bedrock_check', ok=False, reason='bedrock')
            self.assertEqual([c.kwargs['count'] for c in trace.call_args_list
                              if c.args[0] == 'break_inventory'], [0, 1])

    async def test_surface_exit_requires_landing_outside_the_shaft(self):
        from server.benchmark.world import achieved
        from server.benchmark.mindcraft_tasks import progress
        task = next(t for t in load_tasks() if t['id'] == 'lab_surface_exit')
        validate_lab(SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101]), [task])
        driver = WorldDriver('test', Mock())
        driver.act = AsyncMock(return_value=dict(ok=True))
        self.assertIsNone(driver.outcome)
        await driver._play(task)
        driver.act.assert_awaited_once_with('!goToSurface()')
        self.assertEqual(driver.outcome, 'surface_done')
        start = dict(position=[1.5, 61, -2.5], grounded=True, deaths=0)
        rim = dict(start, position=[2.5, 64, -2.5])
        for state in (start, dict(rim, grounded=False), dict(rim, deaths=1),
                      dict(rim, position=[1.5, 64, -2.5])):
            self.assertFalse(achieved(task, start, state))
            self.assertEqual(progress(task, [], start, state)['target'], 0)
        self.assertTrue(achieved(task, start, rim))
        self.assertEqual(progress(task, [], start, rim)['target'], 1)

    async def test_craft_results_require_recipe_counts_and_inventory(self):
        task = next(t for t in load_tasks() if t['id'] == 'lab_craft_results')
        validate_lab(SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101]), [task])
        driver = WorldDriver('test', Mock())
        replies = [dict(ok=True, changed=delta, craft=dict(item=item, requested=n, status=status,
                        reported=runs, reason='missing_materials' if runs < n else None))
                   for item, n, status, runs, delta in [
                       ('wooden_axe', 1, 'blocked', 0, {}),
                       ('oak_planks', 2, 'partial', 1, {'oak_log': -1, 'oak_planks': 4}),
                       ('stick', 1, 'complete', 1, {'oak_planks': -2, 'stick': 4})]]
        driver.act = AsyncMock(side_effect=replies)
        await driver._play(task)
        for bad in [dict(changed={}), dict(craft={}), dict(ok=False)]:
            driver.act = AsyncMock(side_effect=[replies[0], replies[1] | bad])
            with self.assertRaisesRegex(RuntimeError, 'oak_planks'):
                await driver._play(task)

    async def test_alternate_stone_needs_pickup_and_preserved_floor_when_available(self):
        from server.benchmark.world import achieved
        tasks = {t['station_probe']: t for t in load_tasks() if t.get('station_probe')}
        for case in ('exposed', 'buried'):
            task = tasks[case]
            initial = dict(inventory=task['inventory'])
            driver = WorldDriver('test', Mock())
            driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True))])
            driver.act = AsyncMock(return_value=dict(ok=True))
            await driver._play(task)
            driver.act.assert_awaited_once_with('!collectBlocks("cobblestone", 1)')
            self.assertEqual(driver.outcome, 'route_finished')
            final = dict(inventory={'cobblestone': 1}, start_intact=True, alternate_mined=True)
            self.assertTrue(achieved(task, initial, final))
            self.assertFalse(achieved(task, initial, dict(final, inventory={'cobblestone': 0})))
            for key in ('start_intact', 'alternate_mined'):
                self.assertEqual(achieved(task, initial, dict(final, **{key: False})), case == 'buried')

    async def test_collection_and_detour_require_both_goal_and_preservation(self):
        from server.benchmark.world import achieved
        tasks = {t['station_probe']: t for t in load_tasks() if t.get('station_probe')}
        for case in ('torch_support', 'detour'):
            task = tasks[case]
            initial = dict(inventory=task['inventory'])
            driver = WorldDriver('test', Mock())
            driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True))])
            driver.act = AsyncMock(return_value=dict(ok=True, placement=dict(status='placed')))
            await driver._play(task)
            self.assertEqual(driver.outcome, 'route_finished')
            if case == 'torch_support':
                self.assertEqual([call.args[0] for call in driver.act.await_args_list],
                                 ['!craftRecipe("torch", 1)', '!placeBlockAt("torch", 1, 64, 0)',
                                  '!collectBlocks("cobblestone", 1)'])
            final = dict(position=[-5.5, 64, 0.5], inventory={'cobblestone': 8},
                         scaffold_at_wall=False, torch_intact=True, support_intact=True)
            self.assertTrue(achieved(task, initial, final))
            for key in (['torch_intact', 'support_intact'] if case == 'torch_support' else ['scaffold_at_wall']):
                self.assertFalse(achieved(task, initial, dict(final, **{key: not final[key]})))
            self.assertFalse(achieved(task, initial, dict(final, inventory={'cobblestone': 0})))
            if case == 'detour':
                self.assertFalse(achieved(task, initial, dict(final, position=[0, 64, 0])))

    async def test_placement_reasons_require_distinct_reports_and_server_state(self):
        from server.benchmark.world import achieved
        task = next(t for t in load_tasks() if t['id'] == 'lab_station_reasons')
        initial = dict(inventory=task['inventory'])
        driver = WorldDriver('test', Mock())
        driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True))])
        def miss(item, target, reason):
            return dict(ok=True, placement=dict(status='not_placed', item=item, target=target, reason=reason))
        driver.act = AsyncMock(side_effect=[
            dict(placement=dict(status='placed')), miss('oak_stairs', [2, 64, -1], 'missing_item'),
            miss('oak_planks', [2, 67, -1], 'no_support'), dict(ok=True),
            miss('oak_planks', [1, 75, 1], 'no_build_route')])
        await driver._play(task)
        final = dict(placement_reasons=driver.placement_reasons, stair_placed=True, supports_intact=True,
                     targets_clear=True, inventory=dict(oak_stairs=0, oak_planks=1))
        self.assertTrue(achieved(task, initial, final))
        self.assertFalse(achieved(task, initial, dict(final, targets_clear=False)))
        self.assertFalse(achieved(task, initial, dict(final, placement_reasons=[None, 'no_support', None])))

    async def test_room_requires_verified_entry_or_explicit_preservation(self):
        from server.benchmark.world import DOOR_CASES, achieved
        tasks = {t['id']: t for t in load_tasks()}
        for case in DOOR_CASES:
            task = tasks['lab_station_' + case]
            initial = dict(inventory=task['inventory'])
            driver = WorldDriver('test', Mock())
            driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True))])
            driver.act = AsyncMock(return_value=dict(placement=dict(
                status='placed', before='oak_planks' if case == 'door_blocked' else 'oak_door')))
            await driver._play(task)
            final = dict(initial, room_clear=True, door_attempted=driver.outcome == 'door_attempted')
            if case in ('door_remove', 'door_pickup'):
                final.update(door_clear=True)
                self.assertEqual(driver.act.await_args_list[1].args[0], '!breakBlockAt(-2, 64, 0)')
                self.assertEqual(driver.act.await_count, 2 if case == 'door_remove' else 3)
                self.assertFalse(achieved(task, initial, dict(final, inventory=dict(oak_door=0, oak_stairs=1))))
            elif case == 'door_blocked':
                final.update(planks_intact=True, inventory=dict(task['inventory'], oak_planks=0))
                self.assertFalse(achieved(task, initial, dict(final, planks_intact=False)))
            else:
                final.update(position=[-3.5, 64, 0.5], open_door=True, inventory=dict(oak_door=0, oak_stairs=1))
                self.assertFalse(achieved(task, initial, dict(final, position=[-1.5, 64, 0.5])))
                self.assertFalse(achieved(task, initial, dict(final, open_door=False)))
                self.assertEqual(driver.act.await_count, 4 if case == 'door_upper' else 3)
            self.assertTrue(achieved(task, initial, final))
            self.assertFalse(achieved(task, initial, dict(final, room_clear=False)))
            self.assertFalse(achieved(task, initial, dict(final, door_attempted=False)))

    async def test_tower_replay_checks_all_reported_cells_and_forbids_route_edits(self):
        from server.benchmark.lab import tower_replay
        from server.benchmark.world import achieved
        task = next(t for t in load_tasks() if t['id'] == 'lab_station_replay')
        initial = dict(inventory=task['inventory'])
        self.assertEqual(len(tower_replay()), 44)
        driver = WorldDriver('test', Mock())
        driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True))])
        driver.act = AsyncMock(side_effect=[
            dict(ok=True, placement=dict(target=list(cell), status='placed', route_changes=[{}] if i == 0 else []))
            for i, (_, *cell) in enumerate(tower_replay())])
        await driver._play(task)
        self.assertEqual(driver.outcome, 'tower_changed')
        self.assertEqual(driver.act.await_count, 44)
        final = dict(initial, table_intact=True, route_verified=True, placement_checks=[dict(matches=True)] * 17)
        self.assertTrue(achieved(task, initial, final))
        self.assertFalse(achieved(task, initial, dict(final, placement_checks=[])))
        final['placement_checks'].append(dict(matches=False))
        self.assertFalse(achieved(task, initial, final))

    async def test_tower_requires_last_attempt_and_intact_route(self):
        from server.benchmark.world import achieved, TOWER_BASE, TOWER_TOP, HIGH_TOP, TOWER_CASES
        tasks = {t['id']: t for t in load_tasks()}
        for case in TOWER_CASES:
            task = tasks['lab_station_' + case]
            driver = WorldDriver('test', Mock())
            driver.call = AsyncMock(side_effect=[(200, dict(inventory=task['inventory'])), (200, dict(result=True))])
            reachable = case != 'high'
            cells = [*TOWER_BASE, TOWER_TOP] if reachable else [HIGH_TOP]
            driver.act = AsyncMock(side_effect=[
                dict(ok=True, placement=dict(target=list(cell), status=(
                    'placed' if reachable else 'not_placed')))
                for cell in cells])
            await driver._play(task)
            self.assertEqual(driver.outcome, 'tower_attempted')
            self.assertEqual(driver.act.await_count, len(cells))
            self.assertEqual(driver.act.await_args.args[0], f'!placeBlockAt("oak_planks", 2, {cells[-1][1]}, 0)')
            final = dict(route_verified=True, base_intact=True, top_placed=reachable, top_clear=not reachable, table_intact=True,
                         steps_intact=True, inventory=dict(task['inventory'], oak_planks=int(not reachable)))
            self.assertTrue(achieved(task, {}, final))
            self.assertFalse(achieved(task, {}, dict(final, route_verified=False)))
            self.assertFalse(achieved(task, {}, dict(final, base_intact=False)))
            self.assertFalse(achieved(task, {}, dict(final, table_intact=False)))
            self.assertFalse(achieved(task, {}, dict(final, top_placed=False, top_clear=False)))
            if case == 'scaffold':
                self.assertFalse(achieved(task, {}, dict(final, inventory=dict(oak_planks=0, dirt=3))))

    async def test_plank_ring_checks_counts_even_when_final_inventory_matches(self):
        from server.benchmark.world import PLANK_RING, achieved
        self.assertEqual(len(set(PLANK_RING)), 32)
        tasks = {t['id']: t for t in load_tasks()}
        for case in ('ring', 'above'):
            task = tasks['lab_station_' + case]
            for stale in (False, True):
                driver = WorldDriver('test', Mock())
                responses = [(200, dict(inventory=task['inventory'])), (200, dict(result=True))]
                counts = list(range(31, -1, -1))
                results = [dict(placement=dict(status='placed'))] * 32
                if case == 'above':
                    counts.insert(12, 20)
                    results.insert(12, dict(placement=dict(status='not_placed')))
                if stale:
                    counts[17] = 20
                driver.call = AsyncMock(side_effect=responses + [
                    (200, dict(inventory=dict(oak_planks=n) if n else {})) for n in counts])
                driver.act = AsyncMock(side_effect=results)
                await driver._play(task)
                self.assertEqual(driver.outcome, 'count_mismatch' if stale else 'counts_verified')
                self.assertEqual(driver.act.await_count, len(counts))
                if case == 'above':
                    self.assertEqual(driver.act.await_args_list[12].args[0], '!placeBlockAt("oak_planks", 1, 65, 1)')
            final = dict(inventory=dict(oak_planks=0), table_intact=True, ring_complete=True)
            self.assertTrue(achieved(task, {}, final))
            self.assertFalse(achieved(task, {}, dict(final, ring_complete=False)))
            self.assertFalse(achieved(task, {}, dict(final, table_intact=False)))

    async def test_station_probes_require_preservation_and_next_action(self):
        from server.benchmark.world import achieved
        from server.benchmark.mindcraft_tasks import progress
        tasks = [t for t in load_tasks() if t.get('station_probe') in ('collect', 'remove', 'placement', 'fuel')]
        self.assertEqual(len(tasks), 4)
        validate_lab(SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101]), tasks)
        for task in tasks:
            driver = WorldDriver('test', Mock())
            initial = dict(inventory=task['inventory'])
            driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True))])
            driver.act = AsyncMock(return_value=dict(ok=True, placement=dict(status='placed'), output='need 3'))
            await driver._play(task)
            if task['station_probe'] in ('collect', 'remove'):
                remove = task['station_probe'] == 'remove'
                expected = ['!placeBlockAt("oak_planks", 2, 64, 1)',
                            '!breakBlockAt(2, 64, 1)' if remove else '!collectBlocks("oak_planks", 1)',
                            '!placeBlockAt("dirt", -1, 64, 1)']
                final = dict(plank_intact=not remove, plank_removed=remove, marker=True,
                             inventory=dict(oak_planks=int(remove)))
                self.assertFalse(achieved(task, initial, dict(final, marker=False)))
                self.assertFalse(achieved(task, initial, dict(final, inventory=dict(oak_planks=int(not remove)))))
                failed = dict(final, plank_intact=remove, plank_removed=not remove)
            elif task['station_probe'] == 'placement':
                expected = ['!placeBlockAt("oak_planks", 1, 64, 1)', '!placeBlockAt("oak_planks", 2, 64, 1)']
                final = dict(table_intact=True, beside_table=True, inventory=dict(oak_planks=1))
                failed = dict(final, table_intact=False)
            else:
                expected = ['!smeltItem("oak_log", 4)', '!craftItems("oak_planks", 4)']
                final = dict(fixed_furnace=True, inventory=dict(oak_planks=5, oak_log=7))
                failed = dict(final, inventory=initial['inventory'])
            self.assertEqual([c.args[0] for c in driver.act.await_args_list], expected)
            self.assertTrue(achieved(task, initial, final))
            self.assertFalse(achieved(task, initial, failed))
            self.assertEqual(progress(task, [], initial, failed)['target'], 0)

    def test_remaining_glass_requires_three_more_for_either_furnace_view(self):
        from server.benchmark.world import achieved
        tasks = {t['id']: t for t in load_tasks()}
        base = tasks['lab_heat_hot']
        self.assertEqual(base['inventory'], dict(glass=1, sand=3))
        for heat in ('hot', 'cold'):
            for suffix in ('', '_view'):
                name = 'lab_heat_' + heat + suffix
                task = tasks[name]
                self.assertEqual(task, dict(base, id=name, furnace_heat=heat,
                    diagnostics='furnace-light' if suffix else 'furnace-position'))
                for n in (1, 3, 4):
                    self.assertEqual(achieved(task, base, dict(inventory=dict(glass=n))), n == 4)

    def test_hot_materials_compare_each_view_at_both_distances(self):
        from server.benchmark.world import achieved
        tasks = {t['id']: t for t in load_tasks()}
        for label, item, source in [('hot', 'glass', 'sand'), ('iron', 'iron_ingot', 'raw_iron')]:
            base = tasks['lab_heat_' + label]
            self.assertEqual(base['inventory'], {item: 1, source: 3})
            for far in (False, True):
                layout = ('glass_far' if label == 'hot' else 'iron_far') if far else label
                for suffix, mode in [('_plain', None), ('', 'furnace-position'), ('_view', 'furnace-light')]:
                    name = 'lab_heat_' + layout + suffix
                    expected = dict(base, id=name, diagnostics=mode)
                    if far:
                        expected['offset_furnace'] = True
                    self.assertEqual(tasks[name], expected)
                    for count in (3, 4):
                        self.assertEqual(achieved(tasks[name], base, dict(inventory={item: count})), count == 4)

    def test_fuel_recovery_adds_only_nearby_trees_to_cold_layout(self):
        tasks = {t['id']: t for t in load_tasks()}
        for suffix in ('', '_view'):
            name = 'lab_heat_wood' + suffix
            self.assertEqual(tasks[name], dict(tasks['lab_heat_cold' + suffix], id=name, forest='near'))

    async def test_hot_furnace_requires_a_second_batch_without_spare_coal(self):
        from server.benchmark.world import achieved
        task = next(t for t in load_tasks() if t['id'] == 'lab_station_heat')
        initial = dict(inventory=task['inventory'])
        driver = WorldDriver('test', Mock())
        driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True)),
                                             (200, dict(inventory=dict(glass=1, sand=3)))])
        driver.act = AsyncMock(return_value=dict(ok=True))
        await driver._play(task)
        self.assertEqual([c.args[0] for c in driver.act.await_args_list],
                         ['!smeltItem("sand", 1)', '!smeltItem("sand", 3)'])
        final = dict(inventory=dict(glass=4, sand=0, coal=0), fixed_furnace=True)
        self.assertTrue(achieved(task, initial, final))
        self.assertFalse(achieved(task, initial, dict(final, fixed_furnace=False)))
        self.assertFalse(achieved(task, initial, dict(final, inventory=dict(glass=1, sand=3, coal=0))))

    async def test_smelting_requires_observations_while_items_are_in_the_furnace(self):
        from server.benchmark.world import achieved
        task = next(t for t in load_tasks() if t['id'] == 'lab_station_window')
        initial = dict(inventory=task['inventory'])
        driver = WorldDriver('test', Mock())
        driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True))])
        driver.act = AsyncMock(return_value=dict(ok=True))
        await driver._play(task)
        driver.act.assert_awaited_once_with('!smeltItem("cobblestone", 2)')
        final = dict(inventory=dict(cobblestone=0, coal=0, glass=3, stone=2), fixed_furnace=True,
                     window_matches=2, window_mismatches=0, check_matches=2, check_mismatches=0)
        self.assertTrue(achieved(task, initial, final))
        for changed in [dict(window_matches=0), dict(window_mismatches=1), dict(check_matches=1),
                        dict(check_mismatches=1), dict(fixed_furnace=False),
                        dict(inventory=dict(glass=3, stone=1))]:
            self.assertFalse(achieved(task, initial, dict(final, **changed)))

    async def test_furnace_shortage_and_preloaded_station(self):
        from server.benchmark.world import achieved
        tasks = {t['id']: t for t in load_tasks()}
        args = SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101])
        for case in ('short', 'loaded'):
            task = tasks['lab_furnace_' + case]
            self.assertEqual(task['modes'], ['world', 'loop'])
            self.assertIn(f"鉄インゴットを{task['count']}個", task['prompt'])
            self.assertNotIn('燃料', task['prompt'])
            self.assertNotIn('板材', task['prompt'])
            validate_lab(args, [task])
            driver = WorldDriver('test', Mock())
            initial = dict(inventory=task['inventory'])
            driver.call = AsyncMock(side_effect=[(200, initial), (200, dict(result=True)), (200, initial)])
            driver.act = AsyncMock(return_value=dict(output='you need 2.'))
            await driver._play(task)
            smelt = f'!smeltItem("raw_iron", {task["count"]})'
            expected = [smelt, '!craftRecipe("oak_planks", 1)', smelt] if case == 'short' else [smelt]
            self.assertEqual([c.args[0] for c in driver.act.await_args_list], expected)
            final = dict(inventory=dict(iron_ingot=task['count'], furnace=int(case == 'short')),
                         fixed_furnace=case == 'loaded', furnace_drops=0)
            self.assertTrue(achieved(task, initial, final))
            self.assertFalse(achieved(task, initial, dict(final, furnace_drops=1)))
            final['fixed_furnace'] = False
            final['inventory']['furnace'] = 0
            self.assertFalse(achieved(task, initial, final))

    async def test_production_reuse_checks_identity_and_fresh_smelt(self):
        task = next(t for t in load_tasks() if t['id'] == 'lab_production_reuse')
        args = SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101])
        validate_lab(args, [task])
        driver = WorldDriver('test', Mock())
        replies = [dict(action_id=1), dict(action_id=1, reused=True, status='done'),
                   dict(action_id=2), dict(action_id=3), dict(action_id=3, reused=True, status='running'),
                   dict(action_id=4)]
        driver.wait_action = AsyncMock()
        driver.act = AsyncMock(side_effect=replies)
        await driver._play(task)
        self.assertEqual([c.kwargs.get('reuse') for c in driver.act.await_args_list], [None, 1, None, None, 3, None])
        driver.wait_action.assert_awaited_once_with('!smeltItem("raw_iron", 1)', 3)
        for bad in [dict(action_id=9), dict(status='done'), dict(reused=False)]:
            driver.act = AsyncMock(return_value=replies[4] | bad)
            with self.assertRaisesRegex(RuntimeError, 'reused'):
                await driver.check_reuse('test', 3, 'running')

    async def test_single_scripted_collection(self):
        tasks = [t for t in load_tasks() if t.get('collect_block')]
        self.assertEqual([t['count'] for t in tasks if t['collect_block'] == 'iron_ore'], [1, 1, 3, 3])
        args = SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101])
        validate_lab(args, tasks)
        args.seed = [11]
        with self.assertRaises(ValueError):
            validate_lab(args, tasks)
        for task in tasks:
            driver = WorldDriver('test', Mock(), diagnostics=task['diagnostics'])
            driver.act, driver.call, driver._events = AsyncMock(), AsyncMock(), AsyncMock()
            tool = task.get('equip_first')
            driver.call.return_value = 200, {'held': tool}
            await driver._play(task)
            expected = [f'!equip("{tool}")'] if tool else []
            expected.append(f'!collectBlocks("{task["collect_block"]}", {task["count"]})')
            if task.get('return_craft'):
                expected.append('!craftRecipe("furnace", 1)')
            self.assertEqual([c.args[0] for c in driver.act.await_args_list], expected)
            driver.call.assert_awaited_with('GET', '/observe')
            driver._events.assert_awaited_once()

    def test_routes_have_one_near_or_distant_start_and_two_distant_targets(self):
        routes = [t for t in load_tasks() if t.get('first_target')]
        self.assertEqual(len(routes), 6)
        for task in routes:
            world = Mock()
            start = 8 if task['id'].endswith('far') else 3
            step = -8 if task['id'].endswith('turn') else 8
            block = 'stone' if task['item'] == 'cobblestone' else 'oak_log'
            cells = build_route(world, task)
            self.assertEqual(cells, [(start + step * i, 74, 0) for i in range(3)])
            for cell in cells:
                world._matches.assert_any_call(cell, block)
            world._matches.return_value = False
            with self.assertRaises(RuntimeError):
                build_route(world, task)

    def test_covered_drop_is_one_item_and_hidden_trial_changes_only_observation(self):
        tasks = {t['id']: t for t in load_tasks()}
        task = tasks['lab_drop_buried']
        mined = tasks['lab_drop_mined']
        self.assertEqual(mined, dict(task, id='lab_drop_mined', drop_terrain='mined'))
        self.assertEqual(tasks['lab_drop_mined_hidden'], dict(mined, id='lab_drop_mined_hidden', hide_drops=True))
        self.assertEqual(tasks['lab_drop_buried_hidden'], dict(task, id='lab_drop_buried_hidden', hide_drops=True))
        world = Mock()
        world.scalar.return_value = 1
        place_drop(world, task['drop_terrain'])
        self.assertIn('0.5 62 1.5', world._write.call_args.args[0])
        self.assertIn('count:1', world._write.call_args.args[0])
        world._matches.return_value = False
        with self.assertRaises(RuntimeError):
            place_drop(world, task['drop_terrain'])

    async def test_destination_probes_use_one_action_and_no_idle_pickup(self):
        tasks = [t for t in load_tasks() if t.get('drop_action')]
        validate_lab(SimpleNamespace(mode='world', workspace=None, save_workspace=None, seed=[7101]), tasks)
        self.assertEqual(len(tasks), 2)
        for task in tasks:
            world = Mock()
            world.scalar.return_value = 1
            from unittest.mock import patch
            from server.benchmark.world import achieved
            from server.benchmark.mindcraft_tasks import progress
            with patch('server.benchmark.lab.time.sleep'):
                place_drop(world, task['drop_terrain'])
            start = dict(drop_present=True, inventory={})
            end = dict(drop_present=False, inventory={'cobblestone': 1}, position=[0.5, 62, 0.5])
            self.assertTrue(achieved(task, start, end))
            for bad in (dict(end, position=[0.5, 64, 0.5]), dict(end, inventory={}), dict(end, drop_present=True)):
                self.assertFalse(achieved(task, start, bad))
                self.assertEqual(progress(task, [], start, bad)['target'], 0)
            self.assertIn('0.2 62 0.8', world._write.call_args.args[0])
            driver = WorldDriver('test', Mock())
            driver.act = AsyncMock()
            driver.call = AsyncMock(return_value=(200, dict(inventory={})))
            driver._events = AsyncMock()
            driver.idle_pickup = True
            with self.assertRaises(RuntimeError):
                await driver._play(task)
            driver.idle_pickup = False
            await driver._play(task)
            expected = '!goToCoordinates(0.2, 62, 0.8, 1)' if task['drop_action'] == 'descent' else '!useOn("hand", "item")'
            driver.act.assert_awaited_once_with(expected)

    def test_drop_fixture(self):
        for terrain, height in [('flat', 64), ('steps', 62)]:
            world = Mock()
            world.scalar.return_value = 2
            place_drop(world, terrain)
            self.assertIn(f'4.5 {height} 0.5', world._write.call_args.args[0])
            self.assertIn(f'y={height},', world.scalar.call_args.args[0])
            world.scalar.return_value = 0
            with self.assertRaises(RuntimeError):
                place_drop(world, terrain)

    def test_cleanup_counts_only_items_and_rechecks_the_arena(self):
        world = Mock()
        world.scalar.side_effect = [4, 0, 0, 1]
        self.assertEqual(clear_loose_items(world), 4)
        target = '@e[type=minecraft:item,x=-48,y=59,z=-48,dx=96,dy=40,dz=96]'
        self.assertEqual([c.args[0] for c in world.scalar.call_args_list],
                         ['kill ' + target, 'execute if entity ' + target])
        with self.assertRaises(RuntimeError):
            clear_loose_items(world)

    def test_deep_reset_requires_separate_level_before_writes(self):
        tasks = {t['id']: t for t in load_tasks()}
        deep, shallow = tasks['lab_deep_valley'], tasks['lab_valley']
        self.assertEqual(deep['modes'], ['play'])
        self.assertEqual(deep['prompt'], shallow['prompt'])
        self.assertIn('diamond', deep['milestones'])
        self.assertNotIn('diamond', shallow['milestones'])
        for level in ('ciel-benchmark', 'ciel-research-v1', ''):
            rcon = Mock()
            rcon.command.side_effect = ['"ciel-benchmark-v1"', f'"{level}"']
            world = World(rcon)
            world.lease = 'test'
            with self.assertRaisesRegex(RuntimeError, 'isolated deep level'):
                world.reset(deep, 7101)
            self.assertEqual(rcon.command.call_count, 2)

    def test_deep_reset_volume_and_leftover_items(self):
        world = Mock()
        world.scalar.return_value = 0
        reset_depth(world)
        fills = [c.args[0] for c in world._write.call_args_list if c.args[0].startswith('fill ')]
        self.assertEqual(fills, [f'fill -48 {y} -48 48 {y+2} 48 minecraft:stone' for y in range(24, 60, 3)])
        world.scalar.return_value = 1
        with self.assertRaisesRegex(RuntimeError, 'Items'):
            reset_depth(world)

    def test_shaft_verifies_previous_scaffolding_before_opening(self):
        world = Mock()
        world._matches.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'scaffolding'):
            build_shaft(world)
        world._write.assert_not_called()
        world._matches.return_value = True
        self.assertEqual(build_shaft(world), (1.5, 57, -2.5))
        world._write.assert_called_once_with('fill 1 57 -3 1 63 -3 minecraft:air')

    def test_mine_staircase_and_resources(self):
        world = Mock()
        world._matches.return_value = True
        cells = {}
        for (x, y, z), (a, b, c), name in build_mine(world):
            for i in range(x, a+1):
                for j in range(y, b+1):
                    for k in range(z, c+1):
                        cells[i, j, k] = name
        for x in range(5, 36):
            feet = max(34, 68-x)
            self.assertNotIn((x, feet-1, -30), cells)
            for y in range(feet, feet+3):
                self.assertEqual(cells[x, y, -30], 'cave_air')
        self.assertEqual(list(cells.values()).count('diamond_ore'), 4)
        world._matches.side_effect = lambda cell, name: name != 'diamond_ore'
        with self.assertRaisesRegex(RuntimeError, 'landmark'):
            build_mine(world)

    def test_every_layer_checked(self):
        world = Mock()
        validated = {61, 62}

        def compare(command, success):
            parts = command.split()
            lo, hi, y = (int(parts[i]) for i in (4, 7, 10))
            self.assertTrue(success)
            self.assertTrue(set(range(lo, hi + 1)) <= validated)
            validated.update(range(y, y + hi - lo + 1))
            return True

        world.scalar.side_effect = compare
        check_isolation(world)
        self.assertEqual(validated, set(range(-63, 60)) | {61, 62})
        world.scalar.side_effect = [True, False]
        with self.assertRaises(RuntimeError):
            check_isolation(world)
        world.scalar.side_effect = [True]
        world._matches.return_value = False
        with self.assertRaises(RuntimeError):
            check_isolation(world)

    def test_restore_air_then_verify_again(self):
        world = Mock()
        world.scalar.side_effect = [False, 1] + [True] * 42
        self.assertEqual(check_isolation(world), 1)
        self.assertEqual(world.scalar.call_args_list[1].args,
                         ('fill -48 59 -48 48 59 48 minecraft:stone replace minecraft:air',))
        world.scalar.side_effect = [False, 0, False]
        with self.assertRaises(RuntimeError):
            check_isolation(world)

    def test_workshop(self):
        cells = {}
        world = Mock()
        def put(command):
            _, x, y, z, name = command.split()
            cells[int(x), int(y), int(z)] = name.split(":")[1]
        world._write.side_effect = put
        world._matches.side_effect = lambda cell, name: cells.get(cell, "air") == name
        build_workshop(world)
        self.assertEqual(workshop_state(world), dict(filled=0, floor_extended=0,
                         wall_intact=True, passage_clear=True, floor_intact=True))
        cells[GAPS[0]] = cells[0, 64, 3] = "stone_bricks"
        self.assertEqual(workshop_state(world)["filled"], 1)
        self.assertFalse(workshop_state(world)["passage_clear"])

    def test_workspace_scope(self):
        args = SimpleNamespace(workspace="empty", workspace_scope="game", mode="loop",
                               seed=[11], repeats=1, save_workspace=None)
        tasks = {t["id"]: t for t in load_tasks()}
        with self.assertRaises(ValueError):
            validate_lab(args, [tasks["lab_replay_01"]])
        with self.assertRaises(ValueError):
            validate_lab(args, [tasks["lab_adapt_axe"], tasks["transfer_axe"]])
        args.workspace, args.workspace_scope = "played", "game-no-skills"
        validate_lab(args, [tasks["lab_gate"]])
        with self.assertRaises(ValueError):
            validate_lab(args, [tasks["lab_replay_01"]])
        args.workspace, args.workspace_scope = "empty", "game"
        args.save_workspace = "../old"
        with self.assertRaises(ValueError):
            validate_lab(args, [tasks["lab_adapt_axe"]])
        args.save_workspace = "fresh"
        validate_lab(args, [tasks["lab_adapt_axe"]])
        args.seed.append(12)
        with self.assertRaises(ValueError):
            validate_lab(args, [tasks["lab_adapt_axe"]])

    async def test_reread_changes_only_retention_after_the_same_execution(self):
        tasks = {t['id']: t for t in load_tasks()}
        for material in ('birch', 'supplied'):
            hidden, shown = (tasks[f'lab_reread_{material}_{s}'] for s in ('hidden', 'shown'))
            self.assertEqual(hidden | dict(id=shown['id'], show_example=True), shown)
            full = tasks[f'lab_reread_{material}_full']
            self.assertTrue(shown['partial_edits'])
            self.assertEqual(shown | dict(id=full['id'], partial_edits=False), full)
            for case in (hidden, shown):
                name, version = case['sample_skill'], case['sample_version']
                loop = SimpleNamespace(learn=False, book=SimpleNamespace(versions={f'game/skills/{name}.js': version}),
                                       _skill=AsyncMock(), reflect=AsyncMock(), hear=Mock(),
                                       skill_examples=[(name, version, dict(acts=0, before=case['inventory'],
                                                                               after=case['inventory']))])
                driver = SimpleNamespace(loop=loop, trace=Mock(), _run=AsyncMock())
                await LoopDriver._reread_trial(driver, case)
                loop.reflect.assert_awaited_once()
                loop.hear.assert_called_once_with(case['prompt'])
                self.assertEqual(bool(loop.skill_examples), case['show_example'])
                loop.book.versions.clear()
                with self.assertRaises(ValueError):
                    await LoopDriver._reread_trial(driver, case)
                loop._skill.assert_awaited_once_with(name, {'count': 2})
        spruce = tasks['lab_replay_two_axes_spruce_only']
        self.assertEqual(spruce['inventory'], {'spruce_planks': 8})

    async def test_replay_bypasses_decisions(self):
        driver = SimpleNamespace(loop=SimpleNamespace(_skill=AsyncMock()))
        await LoopDriver.submit(driver, {"replay": "craft_wooden_pickaxe"})
        await driver.task
        driver.loop._skill.assert_awaited_once_with("craft_wooden_pickaxe", {"wood": "oak"})
        for task in (t for t in load_tasks() if t['id'].startswith('lab_replay_two_axes_')):
            driver.loop._skill.reset_mock()
            await LoopDriver.submit(driver, task)
            await driver.task
            driver.loop._skill.assert_awaited_once_with("craft_wooden_axe", {"count": 2})
