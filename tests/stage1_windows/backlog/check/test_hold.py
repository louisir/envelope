"""Offline checks for D4 idle CPU contention. No client or relay required."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backlog as b


class IdleGuardTest(unittest.TestCase):
    def setUp(self):
        self.batch = Mock(phones=['U-A', 'V-A'], profile={'U-A': 'one', 'V-A': 'two'})
        self.batch.guard.side_effect = [b.run.CpuLoad(), True]
        self.seconds = 0
        self.start = 0
        self.load = 85
        self.enterContext(patch.object(b.time, 'monotonic', lambda: self.seconds))
        self.enterContext(patch.object(b.psutil, 'cpu_percent', self.sample))
        self.enterContext(patch.object(b.live, 'assert_slot'))
        self.enterContext(patch.object(b.live, 'check_phone'))
        self.shared = self.enterContext(patch.object(b.lab, 'check_shared'))

    def sample(self, seconds):
        self.seconds += seconds
        return self.load

    def hold(self):
        return b.BacklogBatch.guard_hold(self.batch, self.start)

    def test_recheck_after_cooldown(self):
        self.load = 67
        self.assertTrue(self.hold())
        self.assertEqual(self.batch.guard.call_count, 2)
        self.assertEqual(self.shared.call_count, 2)
        self.assertEqual(self.seconds, 5)

    def test_continued_load_is_bounded(self):
        self.assertRaises(b.run.CpuLoad, self.hold)
        self.assertEqual(self.seconds, 180)
        self.batch.guard.assert_called_once_with('hold')

    def test_end_of_hold_does_not_extend_limit(self):
        self.start = -1975
        self.assertRaises(b.run.CpuLoad, self.hold)
        self.assertEqual(self.seconds, 5)

    def test_conflict_during_yield(self):
        self.shared.side_effect = b.lab.Blocked('busy')
        self.assertRaises(b.lab.Blocked, self.hold)
        self.assertEqual(self.seconds, 0)

    def test_no_retry_on_space_or_device_error(self):
        for error in (RuntimeError('space'), b.lab.Blocked('busy')):
            with self.subTest(error=error):
                self.batch.guard.side_effect = error
                self.assertRaises(type(error), self.hold)
                self.assertEqual(self.seconds, 0)
                self.shared.assert_not_called()

    def test_recovery_needs_consecutive_samples(self):
        with patch.object(b.psutil, 'cpu_percent', side_effect=[20, 35, 55, 42, 40, 30]):
            b.BacklogBatch.wait_recovery_capacity(self.batch)
        self.assertEqual(self.shared.call_count, 12)
        self.assertEqual(self.batch.log.call_count, 6)

    def test_recovery_timeout(self):
        self.assertRaises(b.run.CpuLoad, b.BacklogBatch.wait_recovery_capacity, self.batch)
        self.assertEqual(self.seconds, 120)

    def test_busy_phone_prevents_recovery(self):
        self.shared.side_effect = b.lab.Blocked('busy')
        self.assertRaises(b.lab.Blocked, b.BacklogBatch.wait_recovery_capacity, self.batch)
        self.assertEqual(self.seconds, 0)


if __name__ == '__main__':
    unittest.main()
