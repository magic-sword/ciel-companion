import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'agent'))
from benchmark import play, play_variants  # noqa: E402


class Variants(unittest.IsolatedAsyncioTestCase):
    def test_record_only_present_direct_result_ids_without_messages(self):
        trace = Mock()
        driver = play.PlayDriver('test', trace)
        driver.loop = SimpleNamespace(history=[dict(role='user', content='SYSTEM: private #1'),
                                               dict(role='assistant', content='private #2')])
        for i in (1, 2, 3):
            driver.record('world_event', event=dict(kind='action_done', action_id=i, summary=f'private #{i}'))
        driver.record('world_event', event=dict(kind='action_done', action_id=4, in_skill=7, summary='private #1'))
        driver.record('model_request')
        trace.assert_called_with('model_request', history_messages=2, action_summaries=[1])

    def test_record_available_skill_choices_without_contents(self):
        def option(name):
            return {'properties': {'kind': {'enum': [name]}}}

        trace = Mock()
        driver = play.PlayDriver('test', trace)
        options = [option('act'), option('write_skill')]
        schema = {'properties': {'do': {'anyOf': options}}}
        driver.loop = SimpleNamespace(format={'json_schema': {'schema': schema}})
        driver.record('model_request')
        trace.assert_called_with('model_request', can_write_skill=True, can_run_skill=False)
        options[:] = [option('act'), option('skill')]
        driver.record('model_request')
        trace.assert_called_with('model_request', can_write_skill=False, can_run_skill=True)
        driver.record('model_request', purpose='reflect')
        trace.assert_called_with('model_request', purpose='reflect')

    def test_cue(self):
        note = (ROOT / 'agent/config/prompts/world_play.md').read_text(encoding='utf-8')
        self.assertEqual(play.play_cue(note, False), note)
        short = play.play_cue(note, True)
        self.assertEqual(short, note[:note.index('たとえば、')] + note[note.index('やり終えたら'):])
        with self.assertRaises(ValueError):
            play.play_cue(short, True)

    def test_material_view_uses_one_diagnostic_and_is_play_only(self):
        args = SimpleNamespace(recent_materials=True)
        parser = Mock()
        self.assertEqual(play_variants.selected(args, 'play', parser), ['--recent-materials'])
        parser.error.assert_not_called()
        args.show_materials = True
        play_variants.selected(args, 'play', parser)
        parser.error.assert_called_once()
        args = SimpleNamespace(show_materials=True)
        parser = Mock()
        self.assertEqual(play_variants.selected(args, 'play', parser), ['--show-materials'])
        parser.error.assert_not_called()
        play_variants.selected(args, 'loop', parser)
        parser.error.assert_called_once()
        parser.error.reset_mock()
        args.trace_pickups = True
        play_variants.selected(args, 'play', parser)
        parser.error.assert_called_once()

    def test_flags_and_landmarks(self):
        parser = Mock()
        args = SimpleNamespace(keep_arena=True, no_play_examples=True)
        self.assertEqual(play_variants.selected(args, 'play', parser), ['--keep-arena', '--no-play-examples'])
        play_variants.selected(args, 'loop', parser)
        parser.error.assert_called_once()
        args.repeat_layout = True
        parser.error.reset_mock()
        play_variants.selected(args, 'play', parser)
        parser.error.assert_called_once()
        args.repeat_layout = False
        args.single_wait = True
        self.assertIn('--single-wait', play_variants.selected(args, 'play', parser))
        args.single_wait = False
        args.trace_pickups = True
        self.assertIn('--trace-pickups', play_variants.selected(args, 'play', parser))
        args.play_style = 'inline'
        self.assertEqual(play_variants.selected(args, 'play', parser)[-2:], ['--play-style', 'inline'])
        arena = Mock()
        arena._matches.return_value = False
        with self.assertRaises(RuntimeError):
            play_variants.build_grove(arena, [(5, 5)])
        self.assertIn('replace minecraft:air', arena._write.call_args_list[0].args[0])

    def test_grove(self):
        tasks = {t['id']: t for t in json.loads((ROOT / 'benchmark/tasks.json').read_text(encoding='utf-8'))['tasks']}
        self.assertEqual(tasks['play_grove'], dict(tasks['play_meadow'], id='play_grove', grove=True))
        features = list(play_variants.grove_features([(5, 5)]))
        self.assertEqual(len(features), 9)
        for (x, y, z), (u, v, w), block in features:
            self.assertTrue(-48 <= x <= u <= 48 and -48 <= z <= w <= 48 and 60 <= y <= v <= 81)
            self.assertTrue(y >= 66 or w < -16 or z > 16)

    def test_long_observation_only_for_unrecorded_retained_valley(self):
        args = dict(keep_arena=True, record_view=False, task=['lab_valley'])
        limit = play_variants.run_limit
        self.assertEqual(limit(SimpleNamespace(**args), 'play'), 11100)
        self.assertEqual(limit(SimpleNamespace(**args), 'loop'), 3600)
        for invalid in [dict(keep_arena=False), dict(record_view=True), dict(task=['lab_meadow']), dict(all=True)]:
            self.assertEqual(limit(SimpleNamespace(**(args | invalid)), 'play'), 3600)

    def test_valley_layout(self):
        blocks = {}
        def fill(cmd):
            _, x, y, z, a, b, c, name, *mode = cmd.split()
            for i in range(int(x), int(a)+1):
                for j in range(int(y), int(b)+1):
                    for k in range(int(z), int(c)+1):
                        if not mode or (i,j,k) not in blocks:
                            blocks[i,j,k] = name.split(':')[1].split('[')[0]
        arena = SimpleNamespace(_write=fill, _matches=lambda cell, name: blocks.get(cell) == name)
        features = play_variants.build_valley(arena, [(6, 0)])
        for (x, y, z), (a, b, c), _ in features:
            self.assertTrue(-48 < x <= a < 48 and 61 <= y <= b <= 81 and -48 < z <= c < 48)
        self.assertFalse(any(abs(x) <= 14 and 10 <= abs(z) <= 16 and y == 63 for x,y,z in blocks))
        self.assertEqual(blocks[0, 64, -19], 'air')
        self.assertEqual(blocks[0, 62, 24], 'sandstone')

    async def test_unconfirmed_stop_never_resets_the_occupied_arena(self):
        args = SimpleNamespace(seed=[11], world_url='', play_seconds=60, repeat_layout=True)
        arena = Mock()
        loop = SimpleNamespace(world=SimpleNamespace(stop=AsyncMock(return_value=(200, {'stopped': False}))),
                               play=AsyncMock(return_value='end'), running=17, running_skill=None,
                               play_note='test', reflect=AsyncMock(return_value=None))
        with tempfile.TemporaryDirectory() as tmp, patch.object(play, 'PlayDriver') as factory:
            driver = factory.return_value = SimpleNamespace(open=AsyncMock(), close=AsyncMock(),
                                                           loop=loop, decisions=0)
            with self.assertRaisesRegex(RuntimeError, 'confirm stop'):
                await play.run_play(args, {'id': 'lab_deep_valley'}, arena, Mock(), Path(tmp), {})
            driver.close.assert_awaited_once()
        arena.reset.assert_called_once()

    async def test_only_continuous_timed_play_carries_at_the_step_limit(self):
        import httpx
        from openai import APITimeoutError
        cases = [
            (True, 'inline', 'timeout', 46, None, False),
            (False, 'baseline', 'end', None, None, False),
            (True, 'inline', 'step_budget', 46, None, True),
            (True, 'timed', 'step_budget', None, (7, 'cook'), True),
            (True, 'inline', 'stopped', 46, None, False),
            (True, 'inline', 'step_budget', None, None, False),
            (True, 'baseline', 'step_budget', 46, None, False),
            (False, 'inline', 'step_budget', 46, None, False),
        ]
        for keep, style, outcome, action_id, skill, carry in cases:
            args = SimpleNamespace(seed=[11], world_url='', play_seconds=60, keep_arena=keep, play_style=style,
                                   trace_pickups=keep, show_materials=not keep and style == 'inline',
                                   recent_materials=not keep and style == 'baseline',
                                   repeat_layout=not keep and style == 'inline',
                                   carry_history=style == 'inline')
            arena, trace, manifest = Mock(), Mock(), {}
            arena.snapshot.return_value = {'inventory': {}}
            now = 0

            async def action(max_steps):
                nonlocal now
                now += 30
                if outcome == 'timeout' and now == 30:
                    raise APITimeoutError(request=httpx.Request('POST', 'http://example.invalid'))
                return outcome if now == 30 else 'end'

            with tempfile.TemporaryDirectory() as tmp, patch.object(play, 'PlayDriver') as factory, \
                    patch.object(play, 'summary', return_value={}):
                loop = SimpleNamespace(world=SimpleNamespace(stop=AsyncMock(return_value=(200, {'stopped': True}))), play=action, running=action_id,
                                       running_skill=skill, play_note='test', policy=SimpleNamespace(note=''),
                                       reflect=AsyncMock(return_value=None))
                driver = factory.return_value = SimpleNamespace(open=AsyncMock(), close=AsyncMock(), loop=loop,
                                                              decisions=0, reflections=0, memories=[])
                await play.run_play(args, {'id': 'lab_valley'}, arena, trace, Path(tmp), manifest, clock=lambda: now)
            driver.close.assert_awaited_once()
            self.assertEqual(loop.world.stop.await_count, int(not carry))
            carried = [c.kwargs for c in trace.call_args_list if c.args[0] == 'round_carry']
            self.assertEqual(carried, [dict(action_id=action_id, run_id=skill[0] if skill else None)] if carry else [])

            seeds = [11] if keep else [11, 11 if args.repeat_layout else 12]
            self.assertEqual([call.args[1] for call in arena.reset.call_args_list], seeds)
            self.assertEqual(manifest['play_conditions']['repeat_layout'], args.repeat_layout)
            self.assertEqual(sum(c.args[0] == 'round_stop' for c in trace.call_args_list), int(not carry))
            self.assertEqual(arena.snapshot.call_count, 3)
            self.assertEqual(manifest['play']['rounds_detail'][0]['model_timeouts'], ['play'] if outcome == 'timeout' else [])
            self.assertEqual(loop.reflect.await_count, 2)
            self.assertEqual([c.kwargs['reserve_decisions'] for c in loop.reflect.await_args_list],
                             [play.PLAY_STEPS if args.carry_history and outcome == 'step_budget' else 0, 0])
            self.assertEqual([c.kwargs['carry_notes'] for c in loop.reflect.await_args_list],
                             [keep and args.carry_history and outcome == 'step_budget', False])
            self.assertEqual(manifest['play_conditions']['seconds'], args.play_seconds)
            self.assertEqual(manifest['play_conditions']['keep_arena'], keep)
            self.assertEqual(manifest['play_conditions']['carry_actions'], keep and style != 'baseline')
            self.assertEqual(manifest['play_conditions']['trace_pickups'], keep)
            expected = 'pickup' if keep else 'materials' if args.show_materials else 'materials-recent'
            self.assertEqual(factory.call_args.kwargs['diagnostics'], expected)
            self.assertEqual(manifest['play_conditions'].get('show_materials', False), not keep)
            self.assertEqual(manifest['play_conditions'].get('recent_materials', False), args.recent_materials)
            self.assertEqual(len(manifest['play']['round_inventories']), 2)
            self.assertEqual(sum(c.args[0] == 'arena_retained' for c in trace.call_args_list), int(keep))
