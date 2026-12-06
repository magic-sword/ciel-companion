"""Recovery from a wrong 'unknown person' (speakers.py)."""
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
import unittest

import numpy as np
from speakers import SpeakerBook, Known, SessionSpeaker


def axis(i: int) -> np.ndarray:
    e = np.zeros(192, np.float32)
    e[i] = 1.0
    return e


def near(i: int, cos: float, j: int) -> np.ndarray:
    """A voice whose cosine with axis(i) is cos (the rest points along axis(j))"""
    return (cos * axis(i) + np.sqrt(1 - cos * cos) * axis(j)).astype(np.float32)


def drifted(i: int, cos: float, k: int) -> np.ndarray:
    """A voice heard through another microphone: cos with axis(i), and much closer to the other drifted voices"""
    v = cos * axis(i) + np.sqrt(1 - cos * cos - 0.04) * axis(40) + 0.2 * axis(41 + k)
    return (v / np.linalg.norm(v)).astype(np.float32)


DEVICE = {'device_id': 'device-0123456789', 'secret': 's' * 32}



class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.book = SpeakerBook(None)
        self.book.known = [Known(1, 'ハカセ', [axis(0)] * 3), Known(2, 'ミナ', [axis(1)] * 3)]
        self.merged = []
        self.book.on_merge = lambda src, dst: self.merged.append((src, dst))

    def unknown_from(self, voices):
        sp = SessionSpeaker(label='知らない人A')
        for v in voices:
            sp.add(v)
        self.book.speakers.append(sp)
        return sp

    async def test_an_unknown_person_whose_voice_keeps_matching_someone_remembered_is_merged_back(self):
        a = self.unknown_from([drifted(0, 0.55, i) for i in range(2)])
        # A's own voice beats the remembered prints, so without recovery it would stay unknown forever
        j = self.book.judge(drifted(0, 0.55, 2), 2.0)
        self.assertEqual(j.sp.person_id, 1)
        self.assertTrue(j.sure)
        self.assertNotIn(a, self.book.speakers)
        self.assertEqual(self.merged[0][0], a)

    async def test_too_few_or_too_far_voices_are_not_merged(self):
        a = self.unknown_from([drifted(0, 0.40, 0)])
        j = self.book.judge(drifted(0, 0.40, 1), 2.0)
        self.assertIs(j.sp, a)   # only two voices so far
        j = self.book.judge(drifted(0, 0.40, 2), 2.0)
        self.assertIs(j.sp, a)   # three, but 0.40 < RECOVER
        self.assertEqual(self.merged, [])

    async def test_named_or_split_people_are_not_merged(self):
        a = self.unknown_from([drifted(0, 0.6, i) for i in range(3)])
        a.name = 'タロウ'
        j = self.book.judge(drifted(0, 0.6, 5), 2.0)
        self.assertIs(j.sp, a)

    async def test_in_a_meeting_someone_already_heard_is_not_merged_into(self):
        self.book.private = lambda: False
        here = self.book._session_for(self.book.known[0])
        here.add(axis(0))
        a = self.unknown_from([drifted(0, 0.6, i) for i in range(3)])
        j = self.book.judge(drifted(0, 0.6, 5), 2.0)
        self.assertIs(j.sp, a)
        self.book.private = lambda: True
        j = self.book.judge(drifted(0, 0.6, 6), 2.0)
        self.assertIs(j.sp, here)

    async def test_owner_recovers_at_a_lower_score_when_private(self):
        self.book.private = lambda: True
        self.book.owner_id = 2
        # the owner prior would catch a new voice; build an unknown that formed before the device said hello
        a = self.unknown_from([drifted(1, 0.45, i) for i in range(2)])
        self.book.owner_id = None
        j = self.book.judge(drifted(1, 0.45, 2), 2.0)
        self.assertIs(j.sp, a)   # 0.45 < RECOVER
        self.book.owner_id = 2
        a.add(drifted(1, 0.45, 3))
        recovered = self.book._recover(a)
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered[0].person_id, 2)



class GreetingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from speaker_store import Relationship
        self.snapshot = {'blocked': False, 'consent': True, 'notes': [(i, f'note{i}') for i in range(8)],
                         'relationship': Relationship(2, 'feeling', 'mood', 3, 1)}
        self.store = SimpleNamespace(memory_snapshot=AsyncMock(side_effect=lambda pid: self.snapshot))
        self.book = SpeakerBook(self.store)
        self.book.known = [Known(1, 'ハカセ', [axis(0)], notes_ok=True, note_count=8)]
        self.book.owner_id = 1

    async def test_owner_name_recent_notes_and_relationship_when_private(self):
        about = await self.book.greeting_context(True)
        self.assertIn('たぶんハカセさん', about)
        self.assertIn('note7', about)
        self.assertNotIn('note2', about)   # only the recent ones
        self.assertIn('関係', about)

    async def test_nothing_in_public_or_without_owner(self):
        self.assertEqual(await self.book.greeting_context(False), '')
        self.book.owner_id = None
        self.assertEqual(await self.book.greeting_context(True), '')

    async def test_no_notes_without_consent_or_while_forgetting(self):
        self.snapshot['blocked'] = True
        about = await self.book.greeting_context(True)
        self.assertIn('ハカセ', about)
        self.assertNotIn('note', about)
        self.book.known[0].notes_ok = False
        self.snapshot['blocked'] = False
        self.assertNotIn('note', await self.book.greeting_context(True))


if __name__ == '__main__':
    unittest.main()
