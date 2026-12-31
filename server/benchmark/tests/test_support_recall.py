import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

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

    async def test_first_direct_failure_uses_same_checks_with_or_without_display(self):
        results = []
        for show in (True, False):
            select, evidence = support_recall.lookup(self.recording, show=show)
            miss = dict(kind='action_done', placement=self.miss, summary='missing')
            class Client:
                async def events(self, *args):
                    return dict(events=[dict(miss, in_skill=1), dict(miss), dict(miss)])

            client = lab.neighbor_trial_client(Client, 4, column='first', select=select)()
            client.check = AsyncMock(side_effect=[(200, dict(observed=c)) for c in self.cells(3)]
                                    + [(200, dict(result=True))])
            skill, first, again = (await client.events(0))['events']
            self.assertEqual(skill['summary'], again['summary'])
            self.assertEqual('## play' in first['summary'], show)
            self.assertEqual(first['displayed_y'], [89, 88, 87, 86])
            self.assertEqual(evidence['reason'], 'shown' if show else 'withheld')
            results.append((client.check.await_args_list, evidence['candidate_sha256']))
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
