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
    def test_cue(self):
        note = (ROOT / 'agent/config/prompts/world_play.md').read_text(encoding='utf-8')
        self.assertEqual(play.play_cue(note, False), note)
        short = play.play_cue(note, True)
        self.assertEqual(short, note[:note.index('たとえば、')] + note[note.index('やり終えたら'):])
        with self.assertRaises(ValueError):
            play.play_cue(short, True)

    def test_flags_and_landmarks(self):
        parser = Mock()
        args = SimpleNamespace(keep_arena=True, no_play_examples=True)
        self.assertEqual(play_variants.selected(args, 'play', parser), ['--keep-arena', '--no-play-examples'])
        play_variants.selected(args, 'loop', parser)
        parser.error.assert_called_once()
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

    async def test_rounds(self):
        for keep in (True, False):
            args = SimpleNamespace(seed=[11], world_url='', play_seconds=60, keep_arena=keep)
            arena, trace, manifest = Mock(), Mock(), {}
            arena.snapshot.return_value = {'inventory': {}}
            now = 0

            async def action(max_steps):
                nonlocal now
                now += 30
                return 'end'

            with tempfile.TemporaryDirectory() as tmp, patch.object(play, 'PlayDriver') as factory, \
                    patch.object(play, 'summary', return_value={}):
                loop = SimpleNamespace(world=SimpleNamespace(stop=AsyncMock()), play=action,
                                       play_note='test', reflect=AsyncMock(return_value=None))
                factory.return_value = SimpleNamespace(open=AsyncMock(), close=AsyncMock(), loop=loop,
                                                       decisions=0, reflections=0, memories=[])
                await play.run_play(args, {}, arena, trace, Path(tmp), manifest, clock=lambda: now)
            self.assertEqual([call.args[1] for call in arena.reset.call_args_list], [11] if keep else [11, 12])
            self.assertEqual(arena.snapshot.call_count, 3)
            self.assertEqual(loop.reflect.await_count, 2)
            self.assertEqual(manifest['play_conditions']['keep_arena'], keep)
            self.assertEqual(len(manifest['play']['round_inventories']), 2)
            self.assertEqual(sum(c.args[0] == 'arena_retained' for c in trace.call_args_list), int(keep))
