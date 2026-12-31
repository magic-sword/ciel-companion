import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from server.benchmark import lab, support_recall


class AutomaticSupportRecall(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.miss = dict(item='stone', status='not_placed', reason='no_support',
                         before='air', after='air', target=[-5, 90, 7])
        self.repair = dict(item='stairs', support='spruce_planks', lines=[1, 2, 4])
        self.column = dict(item='spruce_planks', lines=[8, 10, 11], repair=self.repair)
        self.recording = (([self.repair], [self.column]), dict(trace_sha256='sample'))
        self.check = AsyncMock(return_value=(200, dict(result=True)))

    def cells(self, gap):
        return [dict(target=[-5, 89-i, 7], name='air' if i < gap else 'stone') for i in range(4)]

    async def test_one_gap_uses_only_repair_and_deeper_gaps_need_both(self):
        for depth in (1, 2, 3):
            select, evidence = support_recall.lookup(self.recording, show=True)
            note = await select(self.miss, self.cells(depth), self.check)
            self.check.assert_awaited_with('inventory_at_least', dict(item='spruce_planks', count=depth))
            self.assertEqual('3段' in note, depth > 1)
            self.assertEqual('真下' in note, depth == 1)
            self.assertNotIn('-5', note)
            self.assertEqual(evidence['repair'], self.repair)
            self.assertEqual(evidence['column_lines'], self.column['lines'] if depth > 1 else [])

    async def test_unknown_geometry_unrelated_result_and_missing_history_do_not_query(self):
        for cells in (self.cells(0), self.cells(4), self.cells(2)[1:], self.cells(2)[::-1],
                      [dict(self.cells(1)[0], name='未確認'), *self.cells(1)[1:]]):
            select, evidence = support_recall.lookup(self.recording, show=True)
            self.assertIsNone(await select(self.miss, cells, self.check))
            self.assertEqual(evidence['reason'], 'no_observed_gap')
        for change in (dict(reason='missing_item'), dict(status='placed'), dict(after='stone')):
            self.assertIsNone(await select(dict(self.miss, **change), self.cells(1), self.check))
        for recording in (([self.repair], []), ([], [dict(self.column, repair=None)])):
            select, evidence = support_recall.lookup((recording, {}), show=True)
            self.assertIsNone(await select(self.miss, self.cells(2), self.check))
            self.assertEqual(evidence['reason'], 'no_matching_play')
        self.check.assert_not_awaited()

    async def test_stock_reserves_the_last_goal_block(self):
        self.check.return_value = 200, dict(result=False)
        select, evidence = support_recall.lookup(self.recording, show=True)
        self.assertIsNone(await select(dict(self.miss, item='spruce_planks'), self.cells(3), self.check))
        self.check.assert_awaited_once_with('inventory_at_least', dict(item='spruce_planks', count=4))
        self.assertEqual(evidence['reason'], 'insufficient_stock')

    async def test_view_fingerprints_isolate_held_and_keep_raw_observations_out(self):
        from server.agent.world_facts import describe
        trace = Mock()
        probe = support_recall.RecallProbe(describe)
        seen = dict(connected=True, pos=dict(x=1, y=64, z=0), inventory={'wood': 1, 'stone': 2},
                    surroundings='private scene', held='wood')

        class Client:
            async def observe(self):
                return seen

        client = lab.neighbor_trial_client(Client, 4, column='first', recall=probe)()
        for i, held in enumerate(('wood', 'stone')):
            seen['held'] = held
            if i:
                probe.bind(dict(action_id=2, summary='missing'), 'missing', None)
            self.assertIs(await client.observe(), seen)
            body = 'missing\nSYSTEM: ' + describe(seen)
            request = dict(messages=[dict(role='assistant', content='private reply'), dict(role='user', content=body)])
            probe.record_request(request, trace)
            self.assertEqual(seen['held'], held)
        views = [c.kwargs for c in trace.call_args_list if c.args[0] == 'support_view']
        self.assertEqual([(v['stage'], v['held_index']) for v in views], [('first', 0), ('recall', 1)])
        self.assertNotEqual(views[0]['rendered'], views[1]['rendered'])
        self.assertEqual([k for k, v in views[0]['without'].items() if v == views[1]['without'][k]], ['held'])
        self.assertNotIn('private', str(trace.call_args_list))

    async def test_request_comparison_removes_only_inserted_note_and_keeps_history(self):
        async def run(shown, history='private', tail='below', copies=1):
            probe = support_recall.RecallProbe()
            trace, backend = Mock(), Mock()
            backend.chat.completions.create = AsyncMock()
            create = lab.first_decision_client(backend, trace, 'task', recall=probe).chat.completions.create
            await create(messages=[dict(role='system', content='system')], response_format={})
            trace.reset_mock()
            summary = 'missing' + ('\nprivate' if shown else '') + '\n' + tail
            probe.bind(dict(action_id=3, summary=summary), 'missing', 'private\n' if shown else None)
            request = dict(messages=[dict(role='assistant', content=history),
                                     dict(role='user', content='view ' + summary * copies)], temperature=0.2)
            before = lab.fingerprint(request)
            await create(**request)
            self.assertEqual(lab.fingerprint(backend.chat.completions.create.await_args.kwargs), before)
            await create(**request)
            trace.assert_called_once()
            self.assertNotIn('private', str(trace.call_args))
            self.assertEqual(trace.call_args.kwargs['shown'], shown)
            return trace.call_args.kwargs['sha256']

        control, shown = await run(False), await run(True)
        self.assertEqual(control['request'], shown['without_recall'])
        self.assertNotEqual(control['request'], shown['request'])
        for change in (dict(history='other'), dict(tail='other')):
            self.assertNotEqual(control['request'], (await run(True, **change))['without_recall'])
        for copies in (0, 2):
            self.assertNotIn('without_recall', await run(True, copies=copies))

    async def test_first_direct_failure_uses_same_checks_with_or_without_display(self):
        results = []
        for show in (True, False):
            select, evidence = support_recall.lookup(self.recording, show=show)
            miss = dict(kind='action_done', action_id=3, placement=self.miss, summary='missing')
            class Client:
                async def events(self, *args):
                    return dict(events=[dict(miss, in_skill=1), dict(miss), dict(miss)])

            probe = support_recall.RecallProbe()
            client = lab.neighbor_trial_client(Client, 4, column='first', select=select, recall=probe)()
            client.check = AsyncMock(side_effect=[(200, dict(observed=c)) for c in self.cells(3)]
                                    + [(200, dict(result=True))])
            skill, first, again = (await client.events(0))['events']
            self.assertEqual(skill['summary'], again['summary'])
            self.assertEqual('## play' in first['summary'], show)
            self.assertEqual(first['displayed_y'], [89, 88, 87, 86])
            self.assertEqual(evidence['reason'], 'shown' if show else 'withheld')
            trace = Mock()
            probe.record_request(dict(messages=[dict(role='user', content=first['summary'])]), trace)
            normalized = trace.call_args.kwargs['sha256']['without_recall']
            results.append((client.check.await_args_list, evidence['candidate_sha256'], normalized))
        self.assertEqual(*results)

    async def test_existing_block_requires_verified_same_material_and_free_cell_above(self):
        from server.benchmark.play_review import existing_then_above, column_runs

        def step(action, y, existing):
            p = dict(item='oak_planks', target=[2, y, -3], before='oak_planks' if existing else 'air',
                     after='oak_planks', status='already_present' if existing else 'placed')
            return [dict(kind='world_act', action_id=action, command=f'placeBlockAt("oak_planks", 2, {y}, -3)'),
                    dict(kind='world_event', event=dict(kind='action_done', action_id=action, ok=True, placement=p))]

        first, second = step(1, 65, True), step(2, 66, False)
        examples = list(existing_then_above(first + second))
        self.assertEqual(examples, [dict(item='oak_planks', lines=[2, 4])])
        self.assertFalse(list(column_runs(first + second + step(3, 67, False))))
        for other in (step(3, 66, False), step(2, 67, False), [dict(kind='fixture')] + second):
            self.assertFalse(list(existing_then_above(first + other)))
        second[1]['event']['in_skill'] = 1
        self.assertFalse(list(existing_then_above(first + second)))
        hit = dict(item='stone_bricks', before='stone_bricks', after='stone_bricks',
                   status='already_present', target=[4, 90, 7])
        top = dict(target=[4, 91, 7], name='air')
        for show in (True, False):
            select, evidence = support_recall.existing_lookup((examples, {}), show=show)
            for invalid in (dict(top, name='stone'), dict(top, target=[4, 89, 7])):
                self.assertIsNone(await select(hit, [invalid], self.check))
            note = await select(hit, [top], self.check)
            self.check.assert_awaited_once_with('inventory_at_least', dict(item='stone_bricks', count=1))
            self.check.reset_mock()
            self.assertEqual(evidence['existing'], examples[0])
            self.assertEqual(bool(note), show)
            if show:
                self.assertIn('oak_planks', note)
                self.assertNotIn('stone_bricks', note)

    def test_reject_combining_with_preselected_notes(self):
        args = SimpleNamespace(support_recall='shown', mode='loop', workspace='example',
                               workspace_scope='game', save_workspace=None)
        lab.validate_lab(args, [dict(id='lab_any')])
        with self.assertRaises(ValueError):
            lab.validate_lab(args, [dict(id='lab_any', own_recall=False)])
