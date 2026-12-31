import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from server.benchmark.play_pairs import compare


class WallMethod(unittest.TestCase):
    def test_pond_control_is_not_an_empty_baseline(self):
        from server.benchmark.play_pairs import arm
        root = Path("trial")
        with patch('server.benchmark.play_pairs.read', return_value=dict(manifest=dict(wall_control='pond'))):
            with self.assertRaisesRegex(ValueError, 'Incompatible'):
                arm([root], {}, 'empty')

    def test_wall_method_requires_coverage_and_skill_provenance(self):
        from server.benchmark.wall_memo import method
        wall = dict(holes=[[1, 2, 3], [4, 5, 6]])
        direct = dict(hole=0, method='direct')
        skill = dict(hole=1, method='skill', source='skill_written')
        self.assertEqual(method([direct, direct], wall), 'incomplete')
        self.assertEqual(method([direct, skill], wall), 'mixed')
        self.assertEqual(method([direct, dict(direct, hole=1)], wall), 'direct')
        self.assertEqual(method([skill, dict(skill, hole=0)], wall), 'new_skill')
        self.assertEqual(method([skill, dict(skill, hole=0, source=None)], wall), 'unverified')

    def test_links_observed_placements_and_separates_post_goal_decisions(self):
        from server.benchmark.play_pairs import wall_method
        wall = dict(holes=[[1, 64, 3], [2, 64, 3]])
        placed = dict(kind='placement', status='placed', item='stone_bricks', target=wall['holes'][1])
        rows = [dict(events=[
            dict(kind='decision', line=1), dict(placed, line=2),
            dict(kind='skill', run_id=7, line=5, version='d' * 64, source_event='skill_written', source_line=4),
            dict(placed, in_skill=7, line=6, target=wall['holes'][0]),
            dict(placed, in_skill=8, line=7, status='already_present'),
            dict(placed, in_skill=8, line=8, target=[9, 64, 3]),
            dict(placed, in_skill=8, line=9),
            dict(kind='goal_condition_verified', line=10), dict(kind='decision', line=11)])]
        result = wall_method(rows, wall)
        self.assertEqual(result['decisions_before_verification'], 1)
        self.assertEqual(result['placements'], [
            dict(line=2, method='direct', hole=1),
            dict(line=6, method='skill', hole=0, call_line=5, source='skill_written', source_line=4, version='d' * 64),
            dict(line=9, method='skill', hole=1)])
        self.assertIsNone(wall_method([], wall)['decisions_before_verification'])


class PairedStudy(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.play, self.b, self.c = (root / n for n in ('play', 'B', 'C'))
        base = dict(git_commit='abc', git_dirty=False, source_sha256='src', suite_sha256='suite',
                    backend='local', model_id='model', inference_server={'mode': 'gpu'},
                    minecraft_version='v', actions={'set': 'assisted'}, body_blocked_actions=['!obtainItem'],
                    completion='complete')
        self.play.mkdir()
        (self.play / 'trace.jsonl').write_text(json.dumps({'phase': 'execution', 'kind': 'world_event',
            'event': {'kind': 'action_done', 'output': 'Found crafting_table at (5, 59, 7).'}}), encoding='utf8')
        self.save(self.play, {'manifest': dict(base, mode='play', workspace={
            'name': 'empty', 'saved': {'name': 'played', 'sha256': 'full'}})})
        for root, name, elapsed in [(self.b, 'empty', 10), (self.c, 'played', 9)]:
            folder = root / 'task-s1-r0'
            folder.mkdir(parents=True)
            events = [{'phase': 'execution', 'kind': 'world_event', 'event': {'kind': 'action_done'}}]
            if root == self.c:
                events *= 2
            (folder / 'trace.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf8')
            manifest = dict(base, mode='loop', policy='practical-v1', planned_trials=1,
                            workspace={'name': name, 'scope': 'game', 'learn': False})
            trial = dict(task='task', seed=1, repeat=0, status='passed', reason='verified',
                         time_to_goal_seconds=elapsed, progress={'target': 1}, fixture_sha256='task',
                         fixture={'trees': []}, initial={'inventory': {}}, budget={'seconds': 90},
                         workspace={'name': name, 'scope': 'game',
                                    'sha256': hashlib.sha256(b'').hexdigest() if name == 'empty' else name})
            self.right = {'manifest': manifest, 'trials': [trial]}
            self.save(root, self.right)

    def save(self, root, value):
        (root / 'report.json').write_text(json.dumps(value), encoding='utf8')

    def wall_reports(self):
        from server.benchmark.wall_memo import COMMON, KNOWLEDGE, SNAPSHOT, WORKSPACES
        task = 'lab_transfer_wall_six'
        roots = []
        for label in ('empty', 'play', 'pond'):
            root = self.b.parent / label.upper()
            roots.append([root])
            name = SNAPSHOT if label == 'play' else 'empty'
            manifest = dict(self.right['manifest'], workspace=dict(name=name, scope='game', learn=False))
            if label == 'pond':
                manifest['wall_control'] = 'pond'
            trial = dict(self.right['trials'][0], task=task, fixture=dict(wall=dict(holes=[])),
                         workspace=dict(name=name, scope='game', sha256=WORKSPACES[label]),
                         status='failed', time_to_goal_seconds=None)
            trace = root / f'{task}-s1-r0' / 'trace.jsonl'
            trace.parent.mkdir(parents=True)
            self.save(root, dict(manifest=manifest, trials=[trial]))
            hashes = dict(dict.fromkeys(COMMON, 'a' * 64), knowledge=KNOWLEDGE[label], request=KNOWLEDGE[label])
            joined = dict(t=0, kind='world_joined', skills=0, knowledge=int(label != 'empty'))
            first = dict(t=1, kind='first_decision_input', temperature=0.2, sha256=hashes)
            trace.write_text('\n'.join(map(json.dumps, (joined, first))), encoding='utf8')
        return roots, trace, joined, first

    def test_wall_memo_repeats_require_new_trials_with_identical_requests(self):
        from server.benchmark.wall_memo import audit
        roots, trace, joined, first = self.wall_reports()
        from shutil import copytree
        again = [copytree(root, root.with_name(root.name + '_2')) for root, in roots]
        rows = audit(*roots, repeats=[again], seeds=[1])
        self.assertEqual([r['batch'] for r in rows], [1] * 3 + [2] * 3)
        with self.assertRaisesRegex(ValueError, 'Missing requested seed'):
            audit(*roots, repeats=[again], seeds=[1, 2])
        with self.assertRaisesRegex(ValueError, 'Reused trial'):
            audit(*roots, repeats=[[root for root, in roots]])
        changed = dict(first, sha256=dict(first['sha256'], request='c' * 64))
        copy = again[-1] / trace.parent.name / trace.name
        copy.write_text('\n'.join(map(json.dumps, (joined, changed))), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'Mismatched request'):
            audit(*roots, repeats=[again])
        report = json.loads((again[0] / 'report.json').read_text())
        report['manifest']['limits'] = dict(report_grace=10)
        self.save(again[0], report)
        with self.assertRaisesRegex(ValueError, 'Mismatched limits'):
            audit(*roots, repeats=[again])

    def test_wall_log_comparisons_are_distinct_from_ordinary_runs(self):
        from server.benchmark.wall_memo import audit
        roots, _, _, _ = self.wall_reports()
        root = roots[-1][0]
        report = json.loads((root / 'report.json').read_text())
        report['manifest']['wall_log_probe'] = True
        self.save(root, report)
        with self.assertRaisesRegex(ValueError, 'Incompatible'):
            audit(*roots)

    def test_wall_inference_columns_do_not_count_next_request_or_blend_incomplete_waits(self):
        from server.benchmark.wall_memo import inference_columns
        timing = dict(dispatch=-0.2, first_content=2.2, decision=3.1, cutoff=5.1,
                      inference=dict(request='request', prompt_tokens=300, cached_tokens=0))
        pending = dict(dispatch=4, cutoff=5.1, inference=dict(request='next'))
        result = inference_columns(dict(decisions=[dict(timing=timing)], open_request=pending))
        self.assertEqual(result['post_request'], 'request')
        self.assertEqual(result['cached_tokens'], 0)
        self.assertEqual(result['first_content_seconds'], 2.4)
        self.assertEqual(result['content_to_decision_seconds'], 0.9)
        self.assertEqual(result['dispatch_to_decision_seconds'], 3.3)
        self.assertIsNone(result['unfinished_seconds'])
        result = inference_columns(dict(decisions=[], open_request=pending))
        self.assertEqual(result['unfinished_seconds'], 1.1)
        self.assertIsNone(result['first_content_seconds'])
        self.assertIsNone(result['cached_tokens'])
        self.assertIsNone(result['dispatch_to_decision_seconds'])
        self.assertTrue(all(v is None for v in inference_columns(None).values()))

    def test_end_decision_does_not_imply_completion_observed(self):
        from server.benchmark.wall_memo import audit
        roots, trace, joined, first = self.wall_reports()
        root = roots[-1][0]
        report = json.loads((root / 'report.json').read_text())
        report['trials'][0].update(time_to_goal_seconds=3, completion_observed=False, status='passed')
        self.save(root, report)
        with self.assertRaisesRegex(ValueError, 'ambiguous verification'):
            audit(*roots)
        goal = dict(t=4, elapsed=3, phase='execution', kind='goal_condition_verified')
        decision = dict(t=8, phase='execution', kind='decision', do=dict(kind='end', outcome='done'))
        trace.write_text('\n'.join(map(json.dumps, (joined, first, goal, decision))), encoding='utf8')
        row = audit(*roots)[-1]
        self.assertIs(row['completion_observed'], False)
        self.assertEqual(json.loads(row['after_goal_decisions'])[0]['outcome'], 'done')

    def test_wall_memo_audit_checks_actual_input_and_keeps_failures(self):
        from server.benchmark.wall_memo import audit, KNOWLEDGE
        roots, trace, joined, first = self.wall_reports()
        hashes = first['sha256']
        self.assertEqual([row['status'] for row in audit(*roots)], ['failed'] * 3)
        for change, error in [({'prompt': 'b' * 64}, 'Mismatched prompt'),
                              ({'knowledge': KNOWLEDGE['play']}, 'Unexpected workspace'),
                              ({'system_without_knowledge': ''}, 'Unexpected workspace')]:
            modified = dict(first, sha256=dict(hashes, **change))
            trace.write_text('\n'.join(map(json.dumps, (joined, modified))), encoding='utf8')
            with self.assertRaisesRegex(ValueError, error):
                audit(*roots)
        trace.write_text('\n'.join(map(json.dumps, (joined, first, first))), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            audit(*roots)

    def test_fixed_replays_match_versions_and_fail_closed_on_inconsistent_evidence(self):
        from server.benchmark.skill_replay import compare_replays
        for root, version in [(self.b, 'a'*64), (self.c, 'b'*64)]:
            rows = [dict(kind='skill', name='make', args={'count': 2}, run_id=1, version=version)]
            for kind in ('skill_started', 'skill_done'):
                rows.append(dict(kind='world_event', event=dict(kind=kind, skill='make', run_id=1,
                                                                version=version, ok=True, result='private' * 50, logs=['unrelated'])))
            path = root / 'task-s1-r0/trace.jsonl'
            path.write_text('\n'.join(json.dumps(dict(r, phase='execution')) for r in rows))
        self.right['trials'][0].update(status='failed', reason='no_progress')
        self.save(self.c, self.right)
        result = compare_replays(self.b, self.c)
        self.assertEqual(result['regressions'], 1)
        self.assertNotIn('private', json.dumps(result))
        for root, count in [(self.b, 2), (self.c, 0)]:
            report = json.loads((root / 'report.json').read_text())
            report['trials'][0]['final'] = {'inventory': {'axe': count}}
            self.save(root, report)
        row = compare_replays(self.b, self.c, include_observations=True)['pairs'][0]
        self.assertEqual(row['initial_inventory'], {})
        self.assertEqual(row['before']['final_inventory'], {'axe': 2})
        self.assertEqual(row['after']['final_inventory'], {'axe': 0})
        self.assertTrue(row['after']['script_ok'])
        self.assertEqual(row['after']['status'], 'failed')
        self.assertTrue(row['after']['truncated'])
        self.assertEqual(len(row['after']['reported']), 240)
        self.assertNotIn('unrelated', json.dumps(row))
        original = path.read_text()
        for changed in (original.replace('b'*64, 'a'*64, 1), original.replace('"run_id": 1', '"run_id": 2', 1),
                        original + '\n' + json.dumps(dict(kind='decision', phase='execution', do={'kind': 'end'})),
                        original.replace('"count": 2', '"count": 1'),
                        original.replace('skill_done', 'other')):
            path.write_text(changed)
            with self.assertRaises(ValueError):
                compare_replays(self.b, self.c)

    def test_time_and_action_count_can_move_in_opposite_directions(self):
        report = compare([self.b], [self.c], self.play)
        self.assertEqual(report['warnings'], ['underground', 'unverified_game_hash'])
        stats = report['summary']
        self.assertEqual(stats['median_seconds_change'], -1)
        self.assertEqual(stats['median_actions_change'], 1)

    def test_saved_game_hash_and_empty_baseline_are_checked_even_on_same_version(self):
        from server.benchmark.play_pairs import read
        play = read(self.play / 'report.json')
        play['manifest']['workspace']['saved']['game_sha256'] = 'played'
        self.save(self.play, play)
        self.assertEqual(compare([self.b], [self.c], self.play)['warnings'], ['underground'])
        for root in (self.b, self.c):
            original = read(root / 'report.json')
            changed = read(root / 'report.json')
            changed['trials'][0]['workspace']['sha256'] = 'unexpected'
            self.save(root, changed)
            with self.assertRaisesRegex(ValueError, 'workspaces'):
                compare([self.b], [self.c], self.play)
            self.save(root, original)

    def test_empty_saved_game_is_a_repeat_control(self):
        from server.benchmark.play_pairs import read
        play = read(self.play / 'report.json')
        empty_hash = hashlib.sha256(b'').hexdigest()
        play['manifest']['workspace']['saved']['game_sha256'] = empty_hash
        self.save(self.play, play)
        self.right['trials'][0]['workspace']['sha256'] = empty_hash
        self.save(self.c, self.right)
        result = compare([self.b], [self.c], self.play)
        self.assertEqual(result['warnings'], ['underground', 'identical_game_workspaces'])
        self.assertEqual(result['summary']['outcomes'], {'BC': 1})

    def test_paired_mining_reports_inventory_at_first_attempt_even_if_both_succeed(self):
        from server.benchmark.play_pairs import read
        for root, prepared in ((self.b, False), (self.c, True)):
            report = read(root / 'report.json')
            report['trials'][0].update(task='lab_transfer_gold', completion_observed=False,
                                       fixture={'ores': [['gold_ore', 1, 63, 2]], 'removed_items': int(prepared)})
            self.save(root, report)
            folder = root / 'lab_transfer_gold-s1-r0'
            folder.mkdir()
            decision = dict(phase='execution', t=1, kind='decision',
                            do=dict(kind='act', action='collectBlocks', args=['gold_ore', 1]),
                            inventory_before={'iron_pickaxe': int(prepared)})
            (folder / 'trace.jsonl').write_text(json.dumps(decision), encoding='utf8')
        pair, = compare([self.b], [self.c], self.play)['pairs']
        self.assertEqual(pair['outcome'], 'BC')
        self.assertFalse(pair['B']['first_ore_attempt']['prepared'])
        self.assertTrue(pair['C']['first_ore_attempt']['prepared'])
        self.assertFalse(pair['C']['completion_observed'])
        (folder / 'trace.jsonl').write_text('{"kind":"other","t":1}', encoding='utf8')
        pair, = compare([self.b], [self.c], self.play)['pairs']
        self.assertEqual((pair['B']['removed_items'], pair['C']['removed_items']), (0, 1))
        report['trials'][0]['fixture']['ores'][0][1] = 2
        self.save(self.c, report)
        with self.assertRaisesRegex(ValueError, 'Mismatched fixture'):
            compare([self.b], [self.c], self.play)
        self.assertNotIn('first_ore_attempt', pair['C'])
        self.assertFalse(pair['C']['completion_observed'])

    def test_failure_is_paired_but_not_timed(self):
        self.right['trials'][0].update(status='failed', time_to_goal_seconds=None)
        self.save(self.c, self.right)
        stats = compare([self.b], [self.c], self.play)['summary']
        self.assertEqual(stats['outcomes'], {'B': 1})
        self.assertIsNone(stats['median_seconds_change'])

    def test_frozen_play_allows_only_producer_source_to_differ(self):
        from server.benchmark.play import digest
        from server.benchmark.play_pairs import read

        snapshot = self.play / 'saved'
        snapshot.mkdir()
        empty_hash = digest(snapshot)
        (snapshot / 'knowledge').write_text('game')
        game_hash = digest(snapshot)
        (snapshot / 'worlds').mkdir()
        (snapshot / 'worlds' / 'place').write_text('local')
        play = read(self.play / 'report.json')
        play['manifest']['workspace']['saved']['sha256'] = digest(snapshot)
        self.save(self.play, play)
        for folder, value in [(self.b, empty_hash), (self.c, game_hash)]:
            report = read(folder / 'report.json')
            report['manifest'].update(git_commit='next', source_sha256='new')
            report['trials'][0]['workspace']['sha256'] = value
            self.save(folder, report)
        with self.assertRaises(ValueError):
            compare([self.b], [self.c], self.play)
        def frozen():
            return compare([self.b], [self.c], self.play, frozen_snapshot=snapshot)
        self.assertEqual(frozen()['play_condition']['source_sha256'], 'src')
        for key, value in [('model_id', 'other'), ('source_sha256', 'other')]:
            report = read(self.c / 'report.json')
            self.save(self.c, dict(report, manifest=dict(report['manifest'], **{key: value})))
            with self.assertRaises(ValueError):
                frozen()
            self.save(self.c, report)
        report['trials'][0]['workspace']['sha256'] = empty_hash
        self.save(self.c, report)
        with self.assertRaisesRegex(ValueError, 'workspaces'):
            frozen()
        (snapshot / 'knowledge').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'Frozen snapshot'):
            frozen()

    def test_rejects_bad_pairs(self):
        trial = self.right['trials'][0]
        for field, value in [('fixture', {'trees': [1]}), ('initial', {}), ('status', 'skipped'),
                             ('seed', 2), ('budget', {'seconds': 120})]:
            with self.subTest(field=field):
                self.save(self.c, dict(self.right, trials=[dict(trial, **{field: value})]))
                with self.assertRaises(ValueError):
                    compare([self.b], [self.c], self.play)
