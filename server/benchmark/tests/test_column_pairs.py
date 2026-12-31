import hashlib
import unittest

from server.benchmark.column_pairs import check_recall, outside_column


class ColumnRecallEvidence(unittest.TestCase):
    def setUp(self):
        self.match = dict(item='oak_planks', lines=[1, 2, 3], trace_sha256='trace',
                          repair=dict(item='oak_stairs', support='oak_planks', lines=[5, 7, 9]))
        self.note = ('## play\n- [fact] oak_planks を同じ列に下から順に3段積めた。\n'
                     '- [fact] oak_planks を支えに使うと oak_stairs を置けた。\n')
        shared = dict(recordings=[dict(trace_sha256='trace')],
                      checks=[dict(item='oak_planks', count=1, available=True)])
        self.hidden = dict(shared, withheld=self.match)
        self.shown = dict(shared, selected=self.match, included_repair_lines=[5, 7, 9],
                          shown_sha256=hashlib.sha256(self.note.encode()).hexdigest())

    def test_outside_requires_changed_column_before_goal(self):
        other = dict(kind='placement', line=4, target=[0, 64, 2], item='oak_planks',
                     status='placed', before='air', after='oak_planks')
        events = [dict(other, line=2, status='not_placed'), dict(other, line=3, target=[0, 64, 3]),
                  other, dict(other, line=8)]
        self.assertEqual(outside_column([dict(events=events)], [0, 67, 3], 7),
                         [dict(line=4, target=[0, 64, 2], item='oak_planks')])

    def test_normalize_only_the_selected_facts(self):
        hidden = check_recall(self.hidden, 'withheld', 'miss\ncolumn')
        shown = check_recall(self.shown, 'combined', 'miss\n' + self.note + 'column')
        self.assertEqual(hidden, shown)
        self.assertEqual(shown, (self.match, 'miss\ncolumn'))

    def test_reject_leak_and_incomplete_note(self):
        with self.assertRaises(ValueError):
            check_recall(self.hidden, 'withheld', self.note)
        with self.assertRaises(ValueError):
            check_recall(self.shown, 'combined', self.note.replace('3段', '4段'))
        with self.assertRaises(ValueError):
            check_recall(self.shown, 'combined', self.note * 2)

    def test_reject_wrong_trace_stock_and_repair_lines(self):
        for change in [dict(recordings=[dict(trace_sha256='other')]), dict(checks=[]),
                       dict(included_repair_lines=[6, 7, 9])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_recall(dict(self.shown, **change), 'combined', self.note)
