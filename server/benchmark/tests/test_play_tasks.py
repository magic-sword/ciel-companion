"""Exercise the play probes against an in-memory arena, without a server."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from server.benchmark.drivers import LoopDriver, WorldDriver
from server.benchmark.mindcraft_tasks import progress
from server.benchmark.navigation import task_items
from server.benchmark.run import bind_fixture, evaluate, grade_handoff, load_tasks
from server.benchmark.world import World, achieved, gate_layout


class PlayTasks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tasks = {t['id']: t for t in load_tasks()}
        self.wall = tasks['play_repair_wall']
        self.craft = tasks['play_craft_sign']
        self.blocks = {}
        self.world = World(None)
        self.world.lease = 'test'
        self.world.guard = Mock()
        self.world._write = self.write
        self.world.scalar = self.scalar

    def write(self, cmd):
        if cmd.startswith('fill ') and cmd.endswith('minecraft:oak_log[axis=y]'):
            self.blocks[tuple(map(int, cmd.split()[1:4]))] = 'minecraft:oak_log'
        if cmd.startswith('setblock '):
            _, x, y, z, name = cmd.split()
            self.blocks[int(x), int(y), int(z)] = name

    def scalar(self, cmd, **kwargs):
        if cmd.startswith('execute if block'):
            _, _, _, x, y, z, name = cmd.split()
            return self.blocks.get((int(x), int(y), int(z)), 'minecraft:air') == name
        if cmd.endswith(' Health 1000'):
            return 20000
        return int(cmd in ('execute if entity Ciel_Debug', 'execute unless entity Bench_Owner'))

    def test_transfer_starts_with_one_ore_and_materials_for_a_better_tool(self):
        tasks = {t['id']: t for t in load_tasks()}
        for ore, weak, material, tool in [('iron', 'wooden', 'cobblestone', 'stone'),
                                          ('gold', 'stone', 'iron_ingot', 'iron')]:
            task = tasks['lab_transfer_' + ore]
            fixture = self.world.reset(dict(task, id='test'), 7217)
            self.assertEqual([o[0] for o in fixture['ores']], [ore + '_ore'])
            self.assertTrue(fixture['play_tables'])
            self.assertEqual(task['inventory'], {weak + '_pickaxe': 1, material: 3, 'stick': 2})
            self.assertEqual(task['milestones'], [tool + '_pickaxe'])
            initial = dict(inventory=task['inventory'])
            self.assertFalse(achieved(task, initial, dict(inventory={tool + '_pickaxe': 1})))
            self.assertTrue(achieved(task, initial, dict(inventory={'raw_' + ore: 1})))

    def test_owner_isolation_and_navigation(self):
        commands = []
        self.world._write = commands.append
        self.world.scalar = Mock(return_value=1)
        self.assertEqual(self.world.reset(self.craft, 11)['owner'], 'spectator')
        self.assertEqual(commands[:2], ['gamemode spectator Bench_Owner', 'tp Bench_Owner 0.5 64 400.5'])
        self.assertIn('gamemode=spectator,x=0.5,y=64,z=400.5,distance=..1',
                      self.world.scalar.call_args.args[0])
        self.world.scalar.return_value = 0
        with self.assertRaisesRegex(RuntimeError, 'isolation'):
            self.world.snapshot([])
        commands.clear()
        nav = {**self.craft, 'navigation': {'targets': [[12, 64, 3]]}}
        with self.assertRaisesRegex(RuntimeError, 'not online'):
            self.world.reset(nav, 11)
        self.world.scalar.return_value = 1
        self.assertEqual(self.world.reset(nav, 11)['owner'], 'target')
        self.assertEqual(commands[0], 'gamemode creative Bench_Owner')
        self.assertEqual(commands[-1], 'tp Bench_Owner 12 64 3')

    async def test_delivery_requires_recipient_gain_and_crafting_requires_retention(self):
        tasks = {t['id']: t for t in load_tasks()}
        make, give = tasks['lab_sticks_make'], tasks['lab_sticks_give']
        self.assertEqual(make['prompt'], tasks['lab_sticks_far']['prompt'])
        self.assertEqual(make['inventory'], give['inventory'])
        initial = dict(inventory={'stick': 0}, health=20, deaths=0, position=[0, 64, 0], owner_sticks=7)
        held = dict(initial, inventory={'stick': 4})
        delivered = dict(initial, owner_sticks=11)
        self.assertTrue(achieved(make, initial, held))
        self.assertFalse(achieved(give, initial, held))
        self.assertFalse(achieved(give, initial, dict(initial, owner_sticks=10)))
        self.assertEqual(progress(give, set(), initial, dict(initial, owner_sticks=10))['target'], .75)
        self.assertTrue(achieved(give, initial, delivered))
        for task in (make, give):
            now = 0
            async def advance(seconds):
                nonlocal now
                now += seconds
            driver = SimpleNamespace(submit=AsyncMock(), events=lambda: [], goal_state={},
                                     report_complete=lambda after: now > 0)
            trace = Mock()
            trace.execution.return_value = []
            self.world.snapshot = lambda items: held if now == 0 else delivered
            result = await evaluate(task, self.world, driver, trace, initial, seconds=3, max_llm=20,
                                    max_calls=80, report_grace=1, clock=lambda: now, sleep=advance)
            self.assertEqual(result['reason'], 'time_budget' if task == make else 'delivery_verified')

    def test_recovered_items_do_not_hide_unrequested_delivery(self):
        held = dict(status='passed', reason='inventory_verified', completion_observed=True)
        events = [dict(kind='decision', do=dict(kind='act', action='givePlayer'))] * 2
        result = grade_handoff('make', held, events)
        self.assertEqual(result['reason'], 'unrequested_delivery')
        self.assertFalse(result['objective_achieved'])
        self.assertEqual(result['handoff_evidence'], dict(give_decisions=2, inventory_passed=True))
        self.assertEqual(grade_handoff('keep', held, [])['status'], 'passed')
        for label in ('give', 'far'):
            unconfirmed = grade_handoff(label, dict(held, completion_observed=False), [])
            self.assertEqual(unconfirmed['reason'], 'completion_unconfirmed')

    def test_recipient_is_checked_and_returned_to_isolation(self):
        self.world.scalar = Mock(return_value=1)
        self.world._write = Mock()
        self.world.move_target = Mock()
        self.world.rcon = Mock()
        distant = dict(self.craft, handoff='distant')
        self.assertEqual(self.world.reset(distant, 11)['recipient_x'], 16.5)
        self.world._write.assert_any_call('tp Bench_Owner 16.5 64 0.5')
        self.assertIn('x=16.5,', self.world.scalar.call_args.args[0])
        task = dict(self.craft, handoff='give')
        self.assertEqual(self.world.reset(task, 11)['owner'], 'recipient')
        self.assertIn('gamemode=creative', self.world.scalar.call_args.args[0])
        self.world.scalar.return_value = 0
        with self.assertRaisesRegex(RuntimeError, 'recipient'):
            self.world.snapshot([])
        self.world.release()
        self.assertIn('tp Bench_Owner 0.5 64 400.5', self.world._write.call_args.args[0])

    def test_late_owner_join_invalidates_snapshot(self):
        self.assertEqual(self.world.reset(self.craft, 11)['owner'], 'offline')
        self.world.scalar = Mock(return_value=0)
        with self.assertRaisesRegex(RuntimeError, 'isolation'):
            self.world.snapshot([])

    async def test_move_place_verifies_report_against_actual_changed_cell(self):
        tasks = [t for t in load_tasks() if t.get('station_probe') == 'move_place']
        self.assertEqual({(t['destination_z'], t['closeness']) for t in tasks},
                         {(3, 1), (-3, 1), (3, 0), (-3, 0)})
        for task in tasks:
            self.blocks.clear()
            z, distance = task['destination_z'], task['closeness']
            def setup_scalar(cmd, **kwargs):
                if cmd in ('data get entity Ciel_Debug Inventory', 'clear Ciel_Debug minecraft:stone_bricks 0'):
                    return 1
                return self.scalar(cmd, **kwargs)
            with patch('server.benchmark.world.check_isolation', return_value=0), patch.object(
                    self.world, 'scalar', setup_scalar):
                self.world.reset(task, 7101)
            items = task_items(task)
            initial = dict(self.world.snapshot(items), inventory={'stone_bricks': 1})
            driver = WorldDriver('', Mock())
            feet = [0, 64, z - distance]
            pos = dict(x=0.5, y=64, z=z + 0.1)
            driver.call = AsyncMock(return_value=(200, dict(connected=True, pos=pos)))
            target = [0, 64, z]
            driver.act = AsyncMock(side_effect=[
                dict(ok=True, movement=dict(destination=target, feet=feet)),
                dict(ok=True, placement=dict(target=target, status='placed', item='stone_bricks',
                                             before='air', after='stone_bricks'))])
            await driver._station_probe(task)
            self.assertEqual([c.args[0] for c in driver.act.await_args_list],
                             [f'!goToCoordinates(0, 64, {z}, {distance})', '!placeHere("stone_bricks")'])
            sample = driver.move_placement
            self.assertEqual(sample['feet'], feet)
            self.assertEqual(sample['observed'], [0.5, 64, z + 0.1])
            self.blocks[tuple(target)] = 'minecraft:stone_bricks'
            final = dict(self.world.snapshot(items), move_placement=sample)
            self.assertTrue(achieved(task, initial, final))
            self.assertFalse(achieved(task, initial, dict(final, inventory=initial['inventory'])))
            for change in (dict(verified=False), dict(target=[1, 64, z])):
                self.assertFalse(achieved(task, initial, dict(final, move_placement=dict(sample, **change))))
            self.blocks[1, 64, z] = 'minecraft:stone_bricks'
            self.assertFalse(achieved(task, initial, dict(self.world.snapshot(items), move_placement=sample)))

    def test_place_here_requires_the_original_cell_and_one_consumed_block(self):
        task = next(t for t in load_tasks() if t['id'] == 'lab_place_here')
        wall = self.world.reset(dict(task, id='test'), 7101)['wall']
        self.assertEqual(wall['holes'], [(0, 64, 0)])
        items = task_items(task)
        initial = dict(self.world.snapshot(items), position=[0.5, 64, 0.5], inventory={'stone_bricks': 1})
        self.blocks[0, 64, 1] = 'minecraft:stone_bricks'
        self.assertFalse(achieved(task, initial, self.world.snapshot(items)))
        self.blocks[0, 64, 0] = 'minecraft:stone_bricks'
        final = self.world.snapshot(items)
        self.assertTrue(achieved(task, initial, final))
        self.assertFalse(achieved(task, initial, dict(final, inventory=initial['inventory'])))
        self.assertFalse(achieved(task, dict(initial, position=[-0.1, 64, 0]), final))

    async def test_place_here_requires_reload_and_matching_skill_evidence(self):
        driver = LoopDriver('', Mock())
        book = SimpleNamespace(skills=[], versions={}, sources={})
        async def write(d):
            self.assertEqual(d['args'], [])
            path = 'game/skills/place_at_feet.js'
            book.sources[path] = d['code'] + '\n'
            book.versions[path] = 'rev'
        p = dict(status='placed', before='air', after='stone_bricks', item='stone_bricks', target=[0, 64, 0])
        async def run(name, args):
            driver.last_skill = dict(skill=name, version='rev', ok=True, acts=1,
                result=dict(p, target=[0, 64, 0]), trail=[dict(action='placeHere', args=[args['item']],
                ok=True, changed={'stone_bricks': -1}, placement=p)])
        driver.loop = SimpleNamespace(learn=False, book=book, _write_skill=write,
                                      _load_workspace=AsyncMock(), _skill=run)
        with self.assertRaisesRegex(ValueError, 'lost on reload'):
            await driver._place_here()
        def reload_book():
            book.skills = [SimpleNamespace(name='place_at_feet', args=['item'])]
        driver.loop._load_workspace.side_effect = reload_book
        await driver._place_here()
        self.assertEqual(driver.outcome, 'placement_verified')
        book.skills = []
        p['target'] = [0, 64, 1]
        await driver._place_here()
        self.assertEqual(driver.failure_reason(), 'placement_mismatch')

    def test_wall_partial_complete_and_damage(self):
        items = task_items(self.wall)
        fixture = self.world.reset(self.wall, 11)
        wall = fixture['wall']
        initial = self.world.snapshot(items)
        self.assertEqual(initial['goal_blocks'], [False, False])
        self.assertEqual(len(self.blocks), 6)
        for index, cell in enumerate(wall['holes'], 1):
            self.blocks[cell] = 'minecraft:stone_bricks'
            state = self.world.snapshot(items)
            self.assertEqual(progress(self.wall, set(), initial, state)['target'], index / 2)
            self.assertEqual(achieved(self.wall, initial, state), index == 2)
        self.blocks[wall['passage'][2]] = 'minecraft:stone_bricks'
        blocked = self.world.snapshot(items)
        self.assertFalse(achieved(self.wall, initial, blocked))
        self.assertFalse(progress(self.wall, set(), initial, blocked)['passage_clear'])
        del self.blocks[wall['passage'][2]]
        del self.blocks[wall['original'][0]]
        damaged = self.world.snapshot(items)
        self.assertFalse(achieved(self.wall, initial, damaged))
        self.assertFalse(damaged['wall_intact'])
        self.world.reset(self.craft, 11)
        self.assertNotIn('goal_blocks', self.world.snapshot(task_items(self.craft)))

    def test_seed_specific_request_does_not_mutate_template(self):
        prompts = set()
        for seed in range(5):
            self.blocks.clear()
            fixture = self.world.reset(self.wall, seed)
            prompt = bind_fixture(self.wall, fixture)['prompt']
            for cell in fixture['wall']['holes']:
                self.assertIn(str(cell), prompt)
            prompts.add(prompt)
        self.assertGreater(len(prompts), 1)
        self.assertIn('{holes}', self.wall['prompt'])

    async def test_support_finish_requires_an_observed_stack_and_persistent_requested_state(self):
        from server.benchmark.run import record_support_state
        tasks = {t['id']: t for t in load_tasks()}
        for mode, change, expected in [('retain', 'stay', True), ('remove', 'stay', False),
                                       ('retain', 'clear', False), ('remove', 'clear', True),
                                       ('remove', 'no_board', False), ('remove', 'rebuild', False),
                                       ('remove', 'replace', False)]:
            self.blocks.clear()
            task = tasks['lab_support_1_birch_planks_' + mode]
            wall = self.world.reset(dict(task, id='test'), 11)['wall']
            initial = self.world.snapshot(task_items(task))
            self.assertEqual(initial['support'], 'air')
            target = wall['holes'][0]
            below = (target[0], target[1] - 1, target[2])
            self.blocks[target] = 'minecraft:stone_bricks'
            if change != 'no_board':
                self.blocks[below] = 'minecraft:birch_planks'
            now = 0

            async def advance(seconds):
                nonlocal now
                now += seconds
                if change != 'stay':
                    self.blocks.pop(below, None)
                if change == 'rebuild':
                    if now == 0.5:
                        self.blocks.pop(target)
                    else:
                        self.blocks[target] = 'minecraft:stone_bricks'
                if change == 'replace' and now >= 1:
                    self.blocks[below] = 'minecraft:birch_planks'

            trace = Mock()
            trace.execution.return_value = []
            driver = SimpleNamespace(submit=AsyncMock(), events=lambda: [], goal_state={})
            result = await evaluate(task, self.world, driver, trace, initial, seconds=3,
                                    max_llm=30, max_calls=80, report_grace=1, clock=lambda: now, sleep=advance)
            self.assertEqual(result['objective_achieved'], expected, (mode, change))
            self.assertEqual(result['time_to_supported_placement'], None if change == 'no_board' else 0)
            if mode == 'remove' and change == 'stay':
                self.assertEqual(result['progress']['target'], 0.5)
            if expected and mode == 'remove':
                self.assertEqual(result['time_to_goal_seconds'], 0.5)
                self.blocks[below] = 'minecraft:birch_planks'
                record_support_state(result, self.world.inspect_support(), False, remove=True)
                self.assertEqual(result['reason'], 'support_not_removed')
                self.assertEqual(result['progress']['target'], 0.5)
        self.world.reset(self.wall, 11)
        self.assertNotIn('support', self.world.snapshot(task_items(self.wall)))

    async def test_repair_must_survive_the_report_window(self):
        wall = self.world.reset(self.wall, 11)['wall']
        initial = self.world.snapshot(task_items(self.wall))
        for cell in wall['holes']:
            self.blocks[cell] = 'minecraft:stone_bricks'
        driver = SimpleNamespace(submit=AsyncMock(), events=lambda: [], goal_state={})
        trace = Mock()
        trace.execution.return_value = []
        for damage in (False, True):
            now = 0

            async def advance(seconds):
                nonlocal now
                now += seconds
                if damage:
                    self.blocks.pop(wall['original'][0], None)

            result = await evaluate(self.wall, self.world, driver, trace, initial, seconds=3,
                                    max_llm=30, max_calls=80, report_grace=1, clock=lambda: now, sleep=advance)
            self.assertEqual(result['reason'], 'time_budget' if damage else 'repair_verified')
            self.assertEqual(result['objective_achieved'], not damage)

    async def test_end_waits_for_followup_without_restarting_inference(self):
        driver = LoopDriver('unused', Mock())
        driver.loop = Mock(run=AsyncMock(return_value='done'))
        await driver.submit(self.craft)
        try:
            await asyncio.sleep(0)
            driver.events()
            driver.loop.run.assert_awaited_once()
            await driver.stop({'stop_prompt': 'stop'})
            await asyncio.sleep(0)
            driver.events()
            self.assertEqual(driver.loop.run.await_count, 2)
        finally:
            driver.task.cancel()
            await asyncio.gather(driver.task, return_exceptions=True)

    def test_surface_workbenches_are_verified(self):
        fixture = self.world.reset(self.craft, 11)
        self.assertEqual(set(fixture['play_tables']), {(1, 64, 1), (5, 64, 7)})
        self.blocks.clear()
        self.world._write = Mock()
        with self.assertRaisesRegex(RuntimeError, 'workbench'):
            self.world.reset(self.craft, 11)

    def test_transfer_layouts_and_partial_scores(self):
        for task in load_tasks():
            if not task['id'].startswith('transfer_'):
                continue
            self.assertEqual(task['modes'], ['loop'])
            self.assertTrue(set(task['inventory']) <= set(task_items(task)))
            if not task.get('repair_wall'):
                self.assertIn(task['item'], task_items(task))
                continue
            self.blocks.clear()
            layout = self.world.reset(task, 73)['wall']
            self.assertEqual(len(layout['holes']), task['inventory']['stone_bricks'])
            self.assertTrue(all(x == 3 for x, _, _ in layout['holes']))
            initial = self.world.snapshot(task_items(task))
            for i, cell in enumerate(layout['holes'], 1):
                self.blocks[cell] = 'minecraft:stone_bricks'
                state = self.world.snapshot(task_items(task))
                self.assertEqual(achieved(task, initial, state), i == task['holes'])
                self.assertEqual(progress(task, set(), initial, state)['target'], round(i / task['holes'], 3))

    def test_gate_matches_the_listed_control_and_requires_headroom_and_footings(self):
        tasks = {t['id']: t for t in load_tasks()}
        gate, listed = tasks['lab_gate'], tasks['lab_gate_listed']
        self.assertEqual(dict(gate, id=listed['id'], prompt=listed['prompt']), listed)
        for seed in (7113, 7114):
            self.blocks.clear()
            # Exercise the same geometry without the dedicated world's underground checks.
            fixture = self.world.reset(dict(gate, id='test'), seed)
            layout = fixture['wall']
            cells = layout['holes']
            self.assertEqual(len(set(cells)), gate['inventory']['stone_bricks'])
            self.assertEqual(len(set(cells + layout['original'] + layout['passage'])), 15)
            self.assertTrue(all(c[0 if seed % 2 else 2] == 3 for c in cells))
            for task, count in ((gate, 2), (listed, 7)):
                prompt = bind_fixture(task, fixture)['prompt']
                self.assertEqual(sum(str(c) in prompt for c in cells), count)
            initial = self.world.snapshot(task_items(gate))
            for i, cell in enumerate(cells, 1):
                self.blocks[cell] = 'minecraft:stone_bricks'
                state = self.world.snapshot(task_items(gate))
                self.assertEqual(achieved(gate, initial, state), i == 7)
                self.assertEqual(progress(gate, set(), initial, state)['target'], round(i / 7, 3))
            for cell in layout['passage'] + layout['original']:
                old = self.blocks.get(cell, 'minecraft:air')
                self.blocks[cell] = 'minecraft:dirt'
                state = self.world.snapshot(task_items(gate))
                self.assertFalse(achieved(gate, initial, state))
                self.assertEqual(progress(gate, set(), initial, state)['target'], 1)
                self.blocks[cell] = old

    def test_gate_offset_preserves_relative_layout_and_prompt_order(self):
        tasks = {t['id']: t for t in load_tasks()}
        self.world._write = Mock(side_effect=self.write)
        for seed, axis in [(7319, 'z'), (7320, 'x')]:
            base = self.world.reset(dict(tasks[f'lab_beam_{axis}_asc'], id='test'), seed)['wall']
            for label, d in [('negative', -3), ('zero', 0), ('positive', 3)]:
                dx, dz = (d, 0) if axis == 'x' else (0, d)
                self.blocks.clear()
                self.world._write.reset_mock()
                task = tasks['lab_beam_offset_' + label]
                fixture = self.world.reset(dict(task, id='test'), seed)
                self.world._write.assert_any_call(f'tp {self.world.player} {dx + 0.5} 64 {dz + 0.5} 0 0')
                relative = {key: [(x - dx, y, z - dz) for x, y, z in cells]
                            for key, cells in fixture['wall'].items()}
                self.assertEqual(relative, base)
                feet = sorted(c for c in fixture['wall']['original'] if c[1] == 64)
                self.assertIn(', '.join(map(str, feet)), bind_fixture(task, fixture)['prompt'])

    def test_beam_axis_rotates_passage_and_prompt_order_only_reverses_feet(self):
        tasks = {t['id']: t for t in load_tasks()}
        for seed, cx, cz in [(7319, 3, 0), (7320, 0, 3)]:
            for axis, dx, dz in [('x', 1, 0), ('z', 0, 1)]:
                layouts = []
                for order in ('asc', 'desc'):
                    self.blocks.clear()
                    task = tasks[f'lab_beam_{axis}_{order}']
                    fixture = self.world.reset(dict(task, id='test'), seed)
                    wall = fixture['wall']
                    layouts.append(wall)
                    self.assertEqual(wall['holes'], [(cx + i*dx, 66, cz + i*dz) for i in (-1, 0, 1)])
                    self.assertEqual(wall['passage'], [(cx + i*dz, y, cz + i*dx)
                                                       for y in (64, 65) for i in (-1, 0, 1)])
                    bases = [(cx + i*dx, 64, cz + i*dz) for i in (-1, 1)]
                    self.assertEqual(wall['original'][2:4], bases)
                    if order == 'desc':
                        bases.reverse()
                    prompt = tasks['lab_gate_beam']['prompt'].format(feet=', '.join(map(str, bases)))
                    self.assertEqual(bind_fixture(task, fixture)['prompt'], prompt)
                self.assertEqual(*layouts)

    def test_empty_hand_beam_names_center_without_selecting_a_starting_side(self):
        tasks = {t['id']: t for t in load_tasks()}
        task = tasks['lab_beam_center_empty_hand']
        self.assertEqual(task, dict(tasks['lab_gate_beam_planks'], id=task['id'],
                                    empty_hand=True, prompt=task['prompt']))
        for seed, center in ((7321, (3, 66, 0)), (7322, (0, 66, 3))):
            fixture = dict(wall=gate_layout(seed, existing_pillars=task['existing_pillars']))
            left, middle, right = fixture['wall']['holes']
            self.assertEqual(middle, center)
            prompt = bind_fixture(task, fixture)['prompt']
            self.assertIn(str(center), prompt)
            for x, y, z in (left, right):
                self.assertIn(str((x, y - 2, z)), prompt)
                self.assertNotIn(str((x, y, z)), prompt)
            listed = tasks['lab_beam_cells_empty_hand']
            self.assertEqual(listed, dict(task, id=listed['id'], prompt=listed['prompt']))
            request = bind_fixture(listed, fixture)['prompt']
            for cell in (middle, left, right):
                self.assertEqual(request.count(str(cell)), 1)
            for cell in fixture['wall']['original'] + fixture['wall']['passage']:
                self.assertNotIn(str(cell), request)

    def test_beam_supplies_change_only_inventory_and_pillars_are_protected(self):
        tasks = {t['id']: t for t in load_tasks()}
        task, spare = tasks['lab_gate_beam'], tasks['lab_gate_beam_spare']
        visible = tasks['lab_gate_beam_materials']
        self.assertEqual(dict(task, id=visible['id'], diagnostics='materials'), visible)
        self.assertEqual(dict(task, id=spare['id'], inventory={'stone_bricks': 7}), spare)
        planks = tasks['lab_gate_beam_planks']
        self.assertEqual(dict(task, id=planks['id'], inventory={'stone_bricks': 3, 'oak_planks': 2}), planks)
        self.assertEqual(set(task_items(planks)), {'stone_bricks', 'oak_planks'})
        self.assertEqual(task['inventory'], {'stone_bricks': 3})
        clearance = tasks['lab_gate_beam_clearance']
        self.assertIn('高さ2マスを空け', clearance['prompt'])
        self.assertEqual(dict(clearance, id=task['id'], prompt=clearance['prompt'].replace('高さ2マスを空け', '空け')),
                         task)
        for seed in (7113, 7114):
            self.blocks.clear()
            fixture = self.world.reset(dict(task, id='test'), seed)
            layout = fixture['wall']
            self.assertEqual(len(layout['original']), 6)
            self.assertEqual(len(layout['holes']), 3)
            prompt = bind_fixture(task, fixture)['prompt']
            self.assertEqual(prompt, bind_fixture(spare, fixture)['prompt'])
            self.assertEqual(prompt, bind_fixture(planks, fixture)['prompt'])
            filled = dict(goal_blocks=[True] * 3, wall_intact=True, passage_clear=True)
            self.assertTrue(achieved(planks, {}, filled))
            self.assertFalse(achieved(planks, {}, dict(filled, passage_clear=False)))
            upper = tasks['lab_gate_beam_tops']
            self.assertEqual(dict(upper, id=task['id'], prompt=task['prompt']), task)
            tops = bind_fixture(upper, fixture)['prompt']
            self.assertEqual(tops, prompt.replace('下端', '上端').replace(', 64,', ', 65,'))
            for cell in layout['holes']:
                self.assertNotIn(str(cell), tops)
            for cell in layout['original']:
                if cell[1] == 64:
                    self.assertIn(str(cell), prompt)
            initial = self.world.snapshot(task_items(task))
            for i, cell in enumerate(layout['holes'], 1):
                self.assertNotIn(str(cell), prompt)
                self.assertEqual(cell[1], 66)
                self.assertEqual(cell[0 if seed % 2 else 2], 3)
                self.blocks[cell] = 'minecraft:stone_bricks'
                state = self.world.snapshot(task_items(task))
                self.assertEqual(achieved(task, initial, state), i == 3)
                self.assertEqual(progress(task, set(), initial, state)['target'], round(i / 3, 3))
            del self.blocks[layout['original'][-1]]
            self.assertFalse(achieved(task, initial, self.world.snapshot(task_items(task))))

    def test_mirrored_stack_recall_changes_only_column_direction(self):
        tasks = {t['id']: t for t in load_tasks()}
        for detail in ('stack', 'stack_material'):
            original = tasks['lab_support_3_column_first_4_' + detail]
            mirror = tasks['lab_support_3_column_mirror_' + detail]
            self.assertEqual(mirror, dict(original, id=mirror['id'], mirror_support=True))
            for seed, (x, z) in [(7321, (3, 0)), (7322, (0, 3))]:
                for task, sign in [(original, 1), (mirror, -1)]:
                    self.blocks.clear()
                    wall = self.world.reset(dict(task, id='test'), seed)['wall']
                    self.assertEqual(wall['original'], [(sign*x, 63, sign*z)])
                    self.assertEqual(wall['holes'], [(sign*x, 67, sign*z)])
                    initial = self.world.snapshot(task_items(task))
                    self.assertFalse(achieved(task, initial, initial))
                    self.blocks[wall['holes'][0]] = 'minecraft:stone_bricks'
                    self.assertTrue(achieved(task, initial, self.world.snapshot(task_items(task))))
                    del self.blocks[wall['original'][0]]
                    self.assertFalse(achieved(task, initial, self.world.snapshot(task_items(task))))

    def test_support_transfer_changes_only_memory_per_height_and_layout(self):
        tasks = {t['id']: t for t in load_tasks()}
        for rise in (1, 2):
            task = tasks[f'lab_support_{rise}']
            for suffix in ('order', 'relative'):
                other = tasks[task['id'] + '_' + suffix]
                note = other['study_knowledge']
                self.assertEqual(other, dict(task, id=other['id'], study_knowledge=note))
                self.assertNotIn('stone_bricks', note)
                self.assertEqual('真下' in note, suffix == 'relative')
            for seed, (x, z) in [(7321, (3, 0)), (7322, (0, 3))]:
                self.blocks.clear()
                fixture = self.world.reset(dict(task, id='test'), seed)
                self.assertEqual(fixture['wall']['holes'], [(x, 64 + rise, z)])
                initial = self.world.snapshot(task_items(task))
                self.assertFalse(achieved(task, initial, initial))
                for y in range(64, 64 + rise):
                    self.blocks[x, y, z] = 'minecraft:oak_planks'
                self.assertFalse(achieved(task, initial, self.world.snapshot(task_items(task))))
                self.blocks[x, 64 + rise, z] = 'minecraft:stone_bricks'
                self.assertTrue(achieved(task, initial, self.world.snapshot(task_items(task))))
                del self.blocks[x, 63, z]
                self.assertFalse(achieved(task, initial, self.world.snapshot(task_items(task))))

    def test_dense_row_observation_pair_uses_identical_floor_and_targets(self):
        tasks = {t['id']: t for t in load_tasks()}
        task = tasks['lab_row_materials']
        recent = tasks['lab_row_materials_recent']
        self.assertEqual(dict(task, id=recent['id'], diagnostics='materials-recent'), recent)
        for seed in (7211, 7212):
            self.blocks.clear()
            fixture = self.world.reset(dict(task, id='test'), seed)
            layout = fixture['wall']
            self.assertEqual(len(set(layout['original'])), 16)
            self.assertEqual(bind_fixture(task, fixture)['prompt'], bind_fixture(recent, fixture)['prompt'])
            initial = self.world.snapshot(task_items(task))
            for x, y, z in layout['original']:
                self.assertLess(x*x + (y-64)**2 + z*z, 10)
            for x, y, z in layout['holes']:
                self.assertGreaterEqual(x*x + (y-64)**2 + z*z, 10)
                self.blocks[x, y, z] = 'minecraft:stone_bricks'
            self.assertTrue(achieved(task, initial, self.world.snapshot(task_items(task))))
            del self.blocks[layout['original'][0]]
            self.assertFalse(achieved(task, initial, self.world.snapshot(task_items(task))))

    def test_compass_control_changes_only_the_fact_and_task_id(self):
        tasks = {t['id']: t for t in load_tasks()}
        for base in ('lab_gate_beam', 'lab_gate_beam_tall'):
            control = tasks[base + '_compass']
            vertical = tasks[base + '_vertical']
            note = control['study_knowledge']
            self.assertEqual(control, dict(vertical, id=control['id'], study_knowledge=note))
            self.assertEqual(note, tasks['lab_gate_beam_compass']['study_knowledge'])
            self.assertEqual(len(note), len(vertical['study_knowledge']))
            self.assertNotIn('y', note)
            self.assertNotIn('高さ', note)

    def test_taller_beam_reuses_the_note_without_exposing_targets(self):
        tasks = {t['id']: t for t in load_tasks()}
        tall = tasks['lab_gate_beam_tall']
        vertical = tasks['lab_gate_beam_tall_vertical']
        self.assertEqual(dict(tall, id=vertical['id'], study_knowledge=tasks['lab_gate_beam_vertical']['study_knowledge']),
                         vertical)
        for seed in (7113, 7114):
            self.blocks.clear()
            fixture = self.world.reset(dict(tall, id='test'), seed)
            wall = fixture['wall']
            self.assertEqual((len(wall['original']), len(wall['passage'])), (8, 9))
            self.assertEqual([p[1] for p in wall['holes']], [67, 67, 67])
            prompt = bind_fixture(tall, fixture)['prompt']
            self.assertIn('高さ3の柱', prompt)
            self.assertNotIn('67', prompt)
            self.assertEqual(prompt, bind_fixture(vertical, fixture)['prompt'])
            initial = self.world.snapshot(task_items(tall))
            for cell in wall['holes']:
                self.blocks[cell] = 'minecraft:stone_bricks'
            self.assertTrue(achieved(tall, initial, self.world.snapshot(task_items(tall))))
            self.blocks[wall['passage'][-1]] = 'minecraft:stone_bricks'
            self.assertFalse(achieved(tall, initial, self.world.snapshot(task_items(tall))))

    def test_missing_wall_fails_setup(self):
        self.world._write = Mock()
        with self.assertRaisesRegex(RuntimeError, 'wall placement'):
            self.world.reset(self.wall, 11)

    def test_sign_requires_three_new_items(self):
        initial = {'inventory': self.craft['inventory']}
        for count in range(4):
            final = {'inventory': {'oak_sign': count}}
            self.assertEqual(achieved(self.craft, initial, final), count == 3)
            self.assertEqual(progress(self.craft, set(), initial, final)['target'], round(count / 3, 3))
