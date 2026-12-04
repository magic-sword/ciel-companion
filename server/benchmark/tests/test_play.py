"""Fixed workspace copies and the play summary (benchmark/play.py, redesign stage 4)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'agent'))
from benchmark import play  # noqa: E402


class WorkspaceCopies(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.live, self.snaps = self.tmp / 'live', self.tmp / 'snaps'
        game = self.snaps / 'played' / 'minecraft'
        (game / 'skills').mkdir(parents=True)
        (game / 'worlds' / 'w1').mkdir(parents=True)
        (game / 'KNOWLEDGE.md').write_text('## 木\n- [verified c1] 原木は森に\n- [hypothesis] 鉄は洞窟に\n', encoding='utf-8')
        (game / 'skills' / 's-1.json').write_text(json.dumps({'name': 'a', 'when': '', 'steps': []}), encoding='utf-8')
        (game / 'worlds' / 'w1' / 'places.json').write_text(json.dumps({'拠点': {'x': 1, 'y': 2, 'z': 3}}), encoding='utf-8')

    def test_each_trial_starts_from_the_same_copy(self):
        first = play.place_workspace('played', live=self.live, snapshots=self.snaps)
        (self.live / 'minecraft' / 'KNOWLEDGE.md').write_text('changed', encoding='utf-8')
        second = play.place_workspace('played', live=self.live, snapshots=self.snaps)
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(play.summary(self.live), {'knowledge': 2, 'tags': {'verified': 1, 'hypothesis': 1}, 'skills': 1, 'places': 1})

    def test_game_scope_leaves_the_world_behind_and_empty_is_empty(self):
        play.place_workspace('played', 'game', live=self.live, snapshots=self.snaps)
        self.assertFalse((self.live / 'minecraft' / 'worlds').exists())
        self.assertTrue((self.live / 'minecraft' / 'skills' / 's-1.json').exists())
        play.place_workspace('empty', live=self.live, snapshots=self.snaps)
        self.assertEqual(list(self.live.iterdir()), [])
        with self.assertRaises(ValueError):
            play.place_workspace('missing', live=self.live, snapshots=self.snaps)

    def test_a_saved_workspace_is_never_overwritten(self):
        play.place_workspace('played', live=self.live, snapshots=self.snaps)
        play.save_workspace('again', live=self.live, snapshots=self.snaps)
        with self.assertRaises(ValueError):
            play.save_workspace('again', live=self.live, snapshots=self.snaps)


if __name__ == '__main__':
    unittest.main()
