import unittest
from copy import deepcopy

from server.benchmark import door_recall, lab, world


def episode():
    rows = []

    def act(command, **result):
        i = len(rows) + 1
        rows.extend([dict(kind='world_act', command=command, action_id=i),
                     dict(kind='world_event', event=dict(kind='action_done', ok=True, action_id=i, **result))])

    glass = dict(item='glass', target=[1, 65, -2], status='placed', before='air', after='glass')
    door = dict(item='oak_door', target=[1, 64, -2], before='air')
    act('placeBlockAt("glass", 1, 65, -2)', placement=glass)
    act('placeBlockAt("oak_door", 1, 64, -2)', placement=dict(
        door, status='not_placed', after='air', reason='door_clearance', blocked_above='glass'))
    act('breakBlockAt(1, 65, -2)', output='Broke glass at x:1.0, y:65.0, z:-2.0.')
    act('placeBlockAt("oak_door", 1, 64, -2)', placement=dict(door, status='placed', after='oak_door'))
    return rows


class DoorRecall(unittest.IsolatedAsyncioTestCase):
    def test_only_own_confirmed_removal_and_same_retry(self):
        rows = episode()
        self.assertEqual(list(door_recall.examples(rows))[0]['lines'], [2, 4, 6, 8])
        for candidate in (rows[2:], rows[:4] + [dict(kind='round_stop')] + rows[4:]):
            self.assertFalse(list(door_recall.examples(candidate)))
        for i, changes in [(1, dict(in_skill=1)), (3, dict(action_id=42)), (5, dict(ok=False)),
                           (5, dict(output='')), (7, dict(ok=False))]:
            candidate = deepcopy(rows)
            candidate[i]['event'].update(changes)
            self.assertFalse(list(door_recall.examples(candidate)))
        for i in (1, 3, 7):
            candidate = deepcopy(rows)
            candidate[i]['event']['placement']['target'] = [2, 64, -2]
            self.assertFalse(list(door_recall.examples(candidate)))

    async def test_only_once_at_approved_doorway(self):
        rows = episode()
        miss = rows[3]['event']
        hits = list(door_recall.examples(rows))

        class Client:
            check = None

            async def events(self, after, wait_ms):
                return dict(events=[dict(miss, summary='blocked', placement=dict(miss['placement'], target=target))
                                    for target in ([2, 64, -2], [1, 64, -2], [1, 64, -2])])

        for show in (True, False):
            note, evidence = door_recall.lookup((hits, {}), (1, 64, -2), show=show)
            page = await lab.recovery_trial_client(Client, note)().events(0)
            self.assertEqual([door_recall.NOTE in e['summary'] for e in page['events']], [False, show, False])
            self.assertIn('selected' if show else 'withheld', evidence)

    def test_window_and_base_required(self):
        task = dict(repair_wall=True, holes=1, door_clearance=True)
        state = dict(goal_blocks=[True], window_intact=True, wall_intact=True, passage_clear=True)
        self.assertTrue(world.achieved(task, {}, state))
        for field in ('window_intact', 'wall_intact'):
            self.assertFalse(world.achieved(task, {}, dict(state, **{field: False})))
