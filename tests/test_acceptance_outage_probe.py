from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.stage1 import outage_probe as probe


class RehearsalTests(unittest.TestCase):
    def setUp(self):
        self.profile = {'U-A': 'private1', 'V-A': 'private2'}
        self.report = {'phones': {}}
        self.live = probe.live
        self.slot = self.enterContext(patch.object(self.live, 'assert_slot'))
        self.shared = self.enterContext(patch.object(self.live.lab, 'check_shared'))
        self.enterContext(patch.object(self.live, 'guard_phone'))
        self.route = self.enterContext(patch.object(self.live, 'check_network',
                                                    side_effect=['privateIP1', 'privateIP2']))
        self.free = self.enterContext(patch.object(probe.space, 'phone_reading',
                                                  return_value={'status': 'ok'}))
        self.adb = self.enterContext(patch.object(self.live, 'adb'))

    def test_inactive_probe_never_claims_real_foreground(self):
        self.adb.side_effect = [b'df', b'idle', b'background'] * 2
        probe.sample(self.profile, self.report)
        self.assertTrue(self.report['routes_distinct'])
        self.assertTrue(self.report['inactive_focus_observed'])
        self.assertNotIn('private', str(self.report))
        for call in self.adb.call_args_list:
            self.assertEqual(call.args[2], 'shell')
            self.assertTrue(call.args[3].startswith(('df ', 'p=$(ps ', 'focus=$(dumpsys ')))
        for row in self.report['phones'].values():
            self.assertEqual(row['inactive_focus'], 'background')
            self.assertEqual(row['step'], 'complete')

    def test_no_resumed_activity_is_unknown_and_not_a_pass(self):
        self.adb.side_effect = [b'df', b'idle', RuntimeError('adb exit 2: '),
                                b'df', b'idle', b'background']
        probe.sample(self.profile, self.report)
        self.assertFalse(self.report['inactive_focus_observed'])
        self.assertEqual(self.report['phones']['U-A']['inactive_focus'], 'unknown')
        self.assertEqual(self.route.call_count, 2)

    def test_conflict_blocks_both_phones(self):
        self.shared.side_effect = [None, self.live.lab.Blocked('reserved')]
        with self.assertRaises(self.live.lab.Blocked):
            probe.sample(self.profile, self.report)
        self.adb.assert_not_called()

    def test_protected_window_blocks_shared_inspection(self):
        self.slot.side_effect = self.live.lab.Blocked('protected_window')
        with self.assertRaises(self.live.lab.Blocked):
            probe.sample(self.profile, self.report)
        self.shared.assert_not_called()
        self.adb.assert_not_called()

    def test_busy_or_unverified_process_state_stops(self):
        for state in [b'busy', b'']:
            self.adb.side_effect = [b'df', state]
            with self.assertRaises(self.live.lab.Blocked):
                probe.sample(self.profile, self.report)
        self.route.assert_not_called()

    def test_low_capacity_stops_before_process_query(self):
        self.free.return_value = {'status': 'low'}
        with self.assertRaises(self.live.lab.Blocked):
            probe.sample(self.profile, self.report)
        self.assertEqual(self.adb.call_count, 1)

    def test_timeout_captures_only_role_and_step_no_retry(self):
        self.adb.side_effect = [b'df', b'idle', TimeoutExpired('private_serial', 8)]
        with self.assertRaises(TimeoutExpired):
            probe.sample(self.profile, self.report)
        self.assertEqual(self.adb.call_count, 3)
        self.assertEqual(self.report['phones']['U-A']['step'], 'foreground')
        self.assertNotIn('private', str(self.report))
        self.route.assert_not_called()

    def test_main_writes_sanitized_failure_and_refuses_overwrite(self):
        with TemporaryDirectory() as temp, patch.object(self.live, 'APP'), \
                patch.object(probe, 'execute', side_effect=TimeoutExpired('private', 8)) as execute, \
                patch.object(probe.space, 'local_reading', return_value={'status': 'ok'}):
            dest = Path(temp)/'result.json'
            args = ['live09', '--out', str(dest)]
            self.assertEqual(probe.main(args), 1)
            result = self.live.read(dest)
            self.assertFalse(result['formal_case_passed'])
            self.assertFalse(result['active_foreground_verified'])
            self.assertFalse(result['checks_completed'])
            self.assertEqual(result['failure'], 'timeout')
            self.assertNotIn('private', str(result))
            with self.assertRaises(SystemExit), patch('sys.stderr'):
                probe.main(args)
            execute.assert_called_once()
            self.assertEqual(result, self.live.read(dest))
