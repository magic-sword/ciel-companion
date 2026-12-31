import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from server.benchmark.support_pairs import compare


class SupportPairs(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = self.save('shown')
        self.b = self.save('withheld')

    def save(self, mode, *, seen=True, history='b', item='oak_planks', token='d', duplicate=False):
        shown = mode == 'shown'
        root = self.root / mode
        folder = root / 'lab_support_1-s7321-r0'
        folder.mkdir(parents=True, exist_ok=True)
        manifest = dict(git_commit='abc', git_dirty=False, source_sha256='src', suite_sha256='suite',
                        backend='local', model_id='model', inference_server={'mode': 'gpu'},
                        minecraft_version='v', actions={}, body_blocked_actions=[], mode='loop',
                        policy='practical-v1', planned_trials=1, completion='complete', support_recall=mode)
        trial = dict(task='lab_support_1', seed=7321, repeat=0, reason='no_progress', status='failed',
                     recovery_source=dict(reason=mode, candidate_sha256='a'*64), workspace={}, fixture_sha256='f',
                     fixture={}, initial={}, budget={})
        (root / 'report.json').write_text(json.dumps(dict(manifest=manifest, trials=[trial])), encoding='utf8')
        rows = [
            dict(kind='first_decision_input', sha256=dict(request='a'*64)),
            dict(kind='decision', do=dict(kind='act', action='placeBlockAt')),
            dict(kind='world_event', event=dict(kind='action_done', action_id=1, vertical_neighbors=[{}]*4, neighbors_shown=True,
                 placement=dict(reason='no_support'), play_recovery_shown=shown)),
            dict(kind='recall_input', shown=shown, matches=1, action_id=1,
                 sha256=dict(request=('c' if shown else token)*64, history=history*64,
                             without_recall=token*64, observation_without_recall='e'*64)),
            dict(kind='decision', action_summaries=[1] if seen else [], do=dict(kind='act', action='placeBlockAt')),
            dict(kind='world_event', event=dict(kind='action_done', placement=dict(item=item, status='placed')))]
        if duplicate:
            rows.append(rows[3])
        (folder / 'trace.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in rows), encoding='utf8')
        return root

    def test_observation_comparison_is_optional_and_separate_from_history(self):
        def views():
            return compare([self.a, self.b])[0]['observations']

        self.assertEqual(views(), dict(first=None, recall=None))
        for root, token in ((self.a, 'a'), (self.b, 'b')):
            path = next(root.glob('*/trace.jsonl'))
            with path.open('a', encoding='utf8') as stream:
                for stage in ('first', 'recall'):
                    view = dict(kind='support_view', stage=stage, rendered=(token if stage == 'first' else 'c')*64,
                                without=dict(held='d'*64, pos='', raw='e'*64),
                                reply=token*64 if stage == 'recall' else None)
                    print(json.dumps(view), file=stream)
        self.assertEqual(views()['first'], dict(same=False, omission_matches=['held'], reply_equal=None))
        self.assertEqual(views()['recall'], dict(same=True, omission_matches=None, reply_equal=False))
        with path.open('a', encoding='utf8') as stream:
            print(json.dumps(view), file=stream)
        self.assertIsNone(views()['recall'])

    def test_untriggered_lookup_keeps_first_input_but_is_not_a_recall_pair(self):
        for root, reason in ((self.a, 'not_triggered'), (self.b, 'insufficient_stock')):
            path = root / 'report.json'
            report = json.loads(path.read_text(encoding='utf8'))
            report['trials'][0]['recovery_source'] = dict(reason=reason)
            path.write_text(json.dumps(report), encoding='utf8')
            trace = next(root.glob('*/trace.jsonl'))
            first = trace.read_text(encoding='utf8').splitlines()[0] + '\n'
            trace.write_text(first, encoding='utf8')
        [pair] = compare([self.a, self.b])
        self.assertTrue(pair['first_request_equal'])
        self.assertEqual(pair['differences'], ['missing_evidence'])
        self.assertEqual(pair['shown']['lookup'], 'not_triggered')
        self.assertEqual(pair['withheld']['lookup'], 'insufficient_stock')
        trace.write_text(first * 2, encoding='utf8')
        self.assertIsNone(compare([self.a, self.b])[0]['first_request_equal'])

    def test_outcome_changes_are_not_input_differences(self):
        self.save('withheld', item='stone_bricks')
        [pair] = compare([self.a, self.b])
        self.assertEqual(pair['differences'], [])
        self.assertNotEqual(pair['shown']['next_item'], pair['withheld']['next_item'])

    def test_unmatched_history_and_missing_observations_are_retained(self):
        self.save('shown', history='f', token='f')
        self.assertEqual(compare([self.b, self.a])[0]['differences'], ['history', 'normalized'])
        for change in (dict(seen=False), dict(duplicate=True), dict(token='')):
            self.save('shown', **change)
            self.assertEqual(compare([self.a, self.b])[0]['differences'], ['missing_evidence'])
        self.assertEqual(compare([self.b])[0]['differences'], ['missing_evidence'])
        self.save('shown')
        path = self.b / 'report.json'
        report = json.loads(path.read_text(encoding='utf8'))
        report['trials'][0]['initial'] = {'position': [1, 64, 0]}
        path.write_text(json.dumps(report), encoding='utf8')
        self.assertEqual(compare([self.a, self.b])[0]['differences'], ['initial'])
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            compare([self.b, self.b])
