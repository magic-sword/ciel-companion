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


class ActionSets(unittest.TestCase):
    def test_assisted_only_restores_recipe_query(self):
        excluded = set(play.ACTION_SETS['assisted'])
        self.assertNotIn('getCraftingPlan', excluded)
        self.assertEqual(excluded | {'getCraftingPlan'}, set(play.ACTION_SETS['basic']))
        self.assertTrue({'obtainItem', 'buildHouse', 'buildStructure', 'buildFarm'} <= excluded)
        self.assertEqual(play.ACTION_SETS['all'], [])

    def test_item_sets_change_only_the_craft_quantity_unit(self):
        self.assertEqual(set(play.ITEM_ACTION_SETS), {'basic-items', 'assisted-items'})
        for base in ('basic', 'assisted'):
            self.assertEqual(play.ACTION_SETS[base + '-items'], play.ACTION_SETS[base])


class WorkspaceCopies(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.live, self.snaps = self.tmp / 'live', self.tmp / 'snaps'
        game = self.snaps / 'played' / 'minecraft'
        (game / 'skills').mkdir(parents=True)
        (game / 'worlds' / 'w1').mkdir(parents=True)
        (game / 'KNOWLEDGE.md').write_text('## 木\n- [verified c1] 原木は森に\n- [hypothesis] 鉄は洞窟に\n', encoding='utf-8')
        (game / 'skills' / 'get_logs.js').write_text('// when: x\n// args: \nasync function main() {}\n', encoding='utf-8')
        (game / 'worlds' / 'w1' / 'places.json').write_text(json.dumps({'拠点': {'x': 1, 'y': 2, 'z': 3}}), encoding='utf-8')

    def test_study_note_is_isolated_and_included_in_workspace_digest(self):
        kw = dict(live=self.live, snapshots=self.snaps)
        baseline = play.place_workspace('empty', 'game', **kw)
        note = '## 高さ\n- [fact] test\n'
        record = play.place_workspace('empty', 'game', study_knowledge=note, **kw)
        self.assertTrue(record['study_knowledge'])
        self.assertNotEqual(record['sha256'], baseline['sha256'])
        self.assertEqual((self.live / 'minecraft/KNOWLEDGE.md').read_bytes(), note.encode())
        with self.assertRaises(ValueError):
            play.place_workspace('played', 'game', study_knowledge=note, **kw)
        self.assertEqual(play.digest(self.live), record['sha256'])
        self.assertEqual(play.place_workspace('empty', 'game', **kw), baseline)

    def test_without_skills_is_a_fresh_copy_and_preserves_the_snapshot(self):
        source = self.snaps / 'played'
        archive = source / 'minecraft' / '.skill-history'
        archive.mkdir()
        (archive / 'revision').write_text('private')
        before = play.digest(source)
        play.place_workspace('played', 'game', live=self.live, snapshots=self.snaps)
        record = play.place_workspace('played', 'game-no-skills', live=self.live, snapshots=self.snaps)
        self.assertEqual(record['scope'], 'game-no-skills')
        self.assertEqual(record['sha256'], play.digest(self.live))
        self.assertEqual(before, play.digest(source))
        self.assertEqual(list((self.live / 'minecraft').iterdir()), [self.live / 'minecraft' / 'KNOWLEDGE.md'])
        self.assertEqual(play.summary(self.live)['knowledge'], 2)

    def test_each_trial_starts_from_the_same_copy(self):
        first = play.place_workspace('played', live=self.live, snapshots=self.snaps)
        (self.live / 'minecraft' / 'KNOWLEDGE.md').write_text('changed', encoding='utf-8')
        second = play.place_workspace('played', live=self.live, snapshots=self.snaps)
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(play.summary(self.live), {'knowledge': 2, 'tags': {'verified': 1, 'hypothesis': 1}, 'skills': 1, 'places': 1})

    def test_game_scope_leaves_the_world_behind_and_empty_is_empty(self):
        play.place_workspace('played', 'game', live=self.live, snapshots=self.snaps)
        self.assertFalse((self.live / 'minecraft' / 'worlds').exists())
        self.assertTrue((self.live / 'minecraft' / 'skills' / 'get_logs.js').exists())
        play.place_workspace('empty', live=self.live, snapshots=self.snaps)
        self.assertEqual(list(self.live.iterdir()), [])
        with self.assertRaises(ValueError):
            play.place_workspace('missing', live=self.live, snapshots=self.snaps)

    def test_a_saved_workspace_is_never_overwritten(self):
        play.place_workspace('played', live=self.live, snapshots=self.snaps)
        saved = play.save_workspace('again', live=self.live, snapshots=self.snaps)
        restored = play.place_workspace('again', 'game', live=self.live, snapshots=self.snaps)
        self.assertNotEqual(saved['sha256'], saved['game_sha256'])
        self.assertEqual(saved['game_sha256'], restored['sha256'])
        with self.assertRaises(ValueError):
            play.save_workspace('again', live=self.live, snapshots=self.snaps)


class SkillStats(unittest.TestCase):
    def test_item_changes_are_independent_of_script_exit_and_reset_at_rounds(self):
        from benchmark.skill_stats import trace_stats
        def run(change, acts=1):
            return {'kind': 'world_event', 'event': {'kind': 'skill_done', 'skill': 'make', 'ok': True,
                    'acts': acts, 'trail': [{'changed': change}]}}
        rewrite = {'kind': 'skill_written', 'name': 'make', 'rewrite': True, 'ok': True}
        stats = trace_stats([run({}), rewrite, run({'tool': 1}), run({}), {'kind': 'play'}, rewrite,
                             run({'tool': 1}), run({'tool': 1}, 13)], skill='make', item='tool')
        self.assertEqual(stats['ok'], 5)
        self.assertEqual(stats['item_gain'], 2)
        self.assertEqual(stats['no_item_gain'], 2)
        self.assertEqual(stats['unknown_delta'], 1)
        self.assertEqual(stats['gain_after_rewrite'], 1)

    def test_a_failed_skill_rewritten_and_run_ok_counts_as_fixed(self):
        from benchmark.skill_stats import trace_stats
        done = lambda ok, **kw: {'kind': 'world_event', 'event': {'kind': 'skill_done', 'skill': 'get_logs', 'ok': ok, **kw}}
        s = trace_stats([{'kind': 'skill_written', 'name': 'get_logs', 'ok': True, 'rewrite': False},
                         done(False), {'kind': 'skill_read', 'name': 'get_logs'},
                         {'kind': 'skill_written', 'name': 'bad', 'ok': False},
                         {'kind': 'skill_written', 'name': 'get_logs', 'ok': True, 'rewrite': True},
                         done(True), done(False, cancelled=True)])
        self.assertEqual({k: s[k] for k in ('written', 'rewritten', 'refused', 'read', 'runs', 'ok', 'failed', 'cancelled',
                                            'fix_attempts', 'fixed')},
                         {'written': 1, 'rewritten': 1, 'refused': 1, 'read': 1, 'runs': 3, 'ok': 1, 'failed': 1,
                          'cancelled': 1, 'fix_attempts': 1, 'fixed': 1})


if __name__ == '__main__':
    unittest.main()
