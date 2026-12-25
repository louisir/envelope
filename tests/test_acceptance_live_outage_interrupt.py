from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import acceptance_live_outage as link


class ForegroundFailureTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.failure = self.path/'foreground-failure.json'
        self.live = Mock(APP='lab.example', PHONES=('U-A', 'V-A'))
        self.control = link.Outage(self.live, {'V-A': 'private-serial'}, self.path, self.path,
                                   Mock(poll=lambda: None), 'U-W', Mock(), {})

    def test_watch_stops_and_only_records_roles_elapsed_and_completed_checks(self):
        self.control.cut = dict(mono_ms=1000)
        self.control.observations = [900, 30000]
        self.live.adb.side_effect = [b'resumed', b'background']
        with patch.object(link, 'mono', return_value=61000), self.assertRaisesRegex(
                RuntimeError, 'lab activity no longer in foreground'):
            self.control.watch()
        self.assertEqual(link.read(self.failure), dict(
            offline='U-W', phone='V-A', since_cut_ms=60000, foreground_checks=2,
            formal_case_passed=False))
        self.assertEqual(self.control.observations, [900, 30000])
        self.assertEqual(self.live.adb.call_count, 2)
        self.live.check_network.assert_not_called()
        self.assertEqual(list(self.path.iterdir()), [self.failure])

    def test_before_cut_no_elapsed_or_resume_and_first_failure_is_preserved(self):
        self.live.adb.return_value = b'background'
        with self.assertRaisesRegex(RuntimeError, 'no longer in foreground'):
            self.control.start()
        first = link.read(self.failure)
        self.assertIsNone(first['since_cut_ms'])
        self.assertEqual(first['phone'], 'U-A')
        self.assertEqual(first['foreground_checks'], 0)
        self.control.cut = dict(mono_ms=1000)
        with self.assertRaisesRegex(RuntimeError, 'no longer in foreground'):
            self.control.check_peer()
        self.assertEqual(link.read(self.failure), first)
        self.assertEqual(list(self.path.iterdir()), [self.failure])

    def test_unavailable_probe_still_aborts_without_claiming_known_background(self):
        for unexpected in (b'', b'not-a-status'):
            self.live.adb.return_value = unexpected
            with self.assertRaises(RuntimeError):
                self.control.start()
            self.assertFalse(self.failure.exists())

    def test_guard_failure_does_not_claim_foreground_loss(self):
        self.live.guard_phone.side_effect = RuntimeError('reserved')
        with self.assertRaisesRegex(RuntimeError, 'reserved'):
            self.control.check_peer()
        self.live.adb.assert_not_called()
        self.assertFalse(self.failure.exists())

    def test_failed_adb_reports_role_without_private_output_and_no_retry(self):
        exc = RuntimeError('adb exit 1: private-serial private-output')
        self.live.adb.side_effect = [b'resumed', exc]
        with self.assertRaises(RuntimeError) as caught:
            self.control.check_peer()
        self.assertIs(caught.exception, exc)
        self.assertEqual(self.live.adb.call_count, 2)
        self.live.check_network.assert_not_called()
        path = self.path/'probe-error.json'
        self.assertNotIn('private', path.read_text())
        data = link.read(path)
        self.assertEqual((data['phone'], data['probe'], data['reason'], data['adb_exit']),
                         ('V-A', 'foreground', 'adb_exit', 1))
        self.assertFalse(self.control.observations)

    def test_missing_resumed_is_unknown_and_first_failure_survives(self):
        path = self.path/'probe-error.json'
        self.live.adb.side_effect = RuntimeError('adb exit 2: ')
        with self.assertRaises(RuntimeError):
            self.control.check_peer()
        data = link.read(path)
        self.assertEqual(data['reason'], 'resumed_record_unavailable')
        self.assertFalse(self.failure.exists())
        self.live.adb.side_effect = RuntimeError('adb exit 1: private')
        with self.assertRaises(RuntimeError):
            self.control.check_peer()
        self.assertEqual(data, link.read(path))
        self.assertFalse(self.control.observations)

    def test_route_error_does_not_publish_foreground_sample(self):
        self.live.adb.return_value = b'resumed'
        self.live.check_network.side_effect = RuntimeError('adb exit 2: ')
        with self.assertRaises(RuntimeError):
            self.control.check_peer()
        data = link.read(self.path/'probe-error.json')
        self.assertEqual((data['phone'], data['probe'], data['reason']), ('U-A', 'route_check', 'adb_exit'))
        self.assertFalse(self.control.observations)
        self.assertFalse(self.failure.exists())

    def test_odd_status_and_guard_are_not_misreported_as_background(self):
        self.live.adb.return_value = b'private data'
        with self.assertRaises(RuntimeError):
            self.control.check_peer()
        path = self.path/'probe-error.json'
        self.assertNotIn('private', path.read_text())
        self.assertEqual(link.read(path)['reason'], 'unexpected_status')
        self.assertFalse(self.failure.exists())
        self.assertFalse(self.control.observations)

    def test_timeout_only_records_role_probe_and_elapsed_and_stops_watch(self):
        self.control.cut = dict(mono_ms=1000)
        self.control.observations = [900, 30000]
        timeout = TimeoutExpired(['adb', 'private-serial'], 8, output=b'private-output')
        self.live.adb.side_effect = [b'resumed', timeout]
        with patch.object(link, 'mono', side_effect=[61000]*5 + [69001]*2), \
                self.assertRaises(TimeoutExpired) as caught:
            self.control.watch()
        self.assertIs(caught.exception, timeout)
        self.assertEqual(link.read(self.path/'probe-timeout.json'), dict(
            offline='U-W', phone='V-A', probe='foreground', elapsed_ms=8001,
            since_cut_ms=68001, foreground_checks=2, formal_case_passed=False))
        self.live.check_network.assert_not_called()
        self.assertEqual(self.control.observations, [900, 30000])
        self.assertFalse(self.failure.exists())

    def test_guard_timeout_before_cut_is_distinct_and_first_record_survives(self):
        timeout = TimeoutExpired('guard', 1)
        self.live.guard_phone.side_effect = timeout
        with self.assertRaises(TimeoutExpired):
            self.control.start()
        first = link.read(self.path/'probe-timeout.json')
        self.assertEqual(first['probe'], 'foreground_guard')
        self.assertIsNone(first['since_cut_ms'])
        self.live.adb.assert_not_called()
        self.live.guard_phone.side_effect = None
        self.live.adb.side_effect = timeout
        with self.assertRaises(TimeoutExpired):
            self.control.check_peer()
        self.assertEqual(link.read(self.path/'probe-timeout.json'), first)
        self.assertFalse(self.control.observations)

    def test_route_timeout_does_not_count_as_completed_foreground_observation(self):
        self.live.adb.return_value = b'resumed'
        self.control.routes = {'U-A': 'one', 'V-A': 'two'}
        self.live.check_network.side_effect = ['one', TimeoutExpired('private', 20)]
        with self.assertRaises(TimeoutExpired):
            self.control.check_peer()
        record = link.read(self.path/'probe-timeout.json')
        self.assertEqual((record['phone'], record['probe']), ('V-A', 'route_check'))
        self.assertEqual(self.live.check_network.call_count, 2)
        self.assertFalse(self.control.observations)
        self.assertFalse(self.failure.exists())
