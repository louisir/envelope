"""Lifecycle tests using private temporary files and mocked worker interfaces."""
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.stage1 import mixed_session as session


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.folder/'live99'
        self.batch = self.root/'batch-MIX'
        self.batch.mkdir(parents=True)
        self.keys = {role: str(i)*32 for i, role in enumerate(session.live.LABELS)}
        self.enterContext(patch.object(session, 'fixture_keys', return_value=self.keys))
        self.owner = session.Session({}, self.root, {}, self.batch, 'U-A')
        self.live = self.enterContext(patch.object(session, 'live', spec=session.live))
        self.live.PHONES = ('U-A', 'V-A')
        self.live.LABELS = ('U-W', 'V-W', 'U-A', 'V-A')
        self.owner.marker = self.root/'watch-token'
        self.owner.watcher = Mock()
        self.owner.watcher.wait.return_value = 0
        self.owner.watcher.poll.return_value = 0
        self.owner.vm = Mock()
        self.owner.space = Mock(stopped=False)

    def test_protected_window_stops_before_lease_and_all_device_access(self):
        latest = self.folder/'artifacts/acceptance/final-CHECK01.json'
        latest.parent.mkdir(parents=True)
        latest.touch()
        self.live.assert_slot.side_effect = session.lab.Blocked('protected_window')
        with patch.object(session.lab, 'ROOT', self.folder), patch.object(session, 'exclusive') as lease:
            with self.assertRaises(session.lab.Blocked):
                session.run('MD-18', 'U-A', 'MDX01', latest, execute=True)
            lease.assert_not_called()
        self.live.VM.assert_not_called()
        self.live.adb.assert_not_called()

    def test_phone_window_does_not_extend_across_boundaries(self):
        for hour, minute, expected in [(17, 34, False), (18, 30, False), (20, 20, True),
                                       (22, 22, False), (23, 31, False)]:
            stamp = datetime(2026, 12, 22, hour, minute, tzinfo=session.lab.CHINA)
            self.assertEqual(all(session.lab.allowed(d, stamp, session.RESERVE)
                                 for d in self.live.PHONES), expected)

    def test_dead_vm_channel_does_not_prove_idle(self):
        self.owner.local = SimpleNamespace(poll=lambda: 0)
        self.owner.vm.launch_id = 'a'*32
        self.owner.vm.channel = [None, Mock()]
        self.owner.vm.channel[1].channel.exit_status_ready.return_value = True
        self.live.require_idle_windows.side_effect = RuntimeError('worker remains')
        with self.assertRaises(RuntimeError):
            self.owner._close_pc()
        self.live.require_idle_windows.assert_called_once_with(self.root, self.owner.vm)
        self.assertTrue(self.owner.failure_notes['windows_cleanup_unverified'])
        self.assertEqual(self.owner.failure_notes['vm_launch_id'], 'a'*32)
        self.live.worker.assert_not_called()

    def vm_launch(self):
        vm = self.owner.vm
        vm.launch_id = 'b'*32
        vm.channel = [None, Mock()]
        channel = vm.channel[1].channel
        channel.exit_status_ready.return_value = False
        channel.recv_exit_status.return_value = 0
        vm.ps.return_value = 'idle'
        pid = 'relay-'+vm.launch_id+'/worker.pid'
        ready = json.dumps(dict(ok=True, pid=88, session_id='c'*32, mono_session='c'*32,
                           device_key_id=self.keys['V-W'], surface='wpf_offscreen')).encode()
        vm.get.side_effect = {pid: b'88', 'state/out/ready.json': ready}.__getitem__
        return channel

    def test_local_startup_failure_waits_for_this_vm_launch(self):
        channel = self.vm_launch()
        self.owner.local = SimpleNamespace(poll=lambda: 1)
        vm = self.owner.vm
        get = vm.get.side_effect
        def late(path):
            if vm.get.call_count == 1:
                raise FileNotFoundError()
            return get(path)
        vm.get.side_effect = late
        def stop(*args):
            self.assertEqual(args[-2:], ('V-W', 'stop'))
            channel.exit_status_ready.return_value = True
        self.live.worker.side_effect = stop
        with patch.object(session.time, 'sleep') as sleep:
            self.owner._close_pc()
        sleep.assert_called_once_with(.3)
        self.live.worker.assert_called_once()
        self.live.require_idle_windows.assert_called_once()

    def test_unrelated_vm_pid_receives_no_command(self):
        self.vm_launch()
        self.owner.vm.get.side_effect = [b'77', b'{"pid":88}']
        with self.assertRaises(ValueError):
            self.owner._close_pc()
        self.live.worker.assert_not_called()
        self.live.require_idle_windows.assert_called_once()

    def test_unknown_stop_outcome_never_posts_another_stop(self):
        self.vm_launch()
        self.live.worker.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.owner.stop_windows('V-W')
        with self.assertRaises(ValueError):
            self.owner._close_pc()
        self.live.worker.assert_called_once()

    def test_failed_stop_cannot_leave_old_watchdog(self):
        self.owner.phones_started = True
        self.live.stop_phones.side_effect = RuntimeError('phone busy')
        with self.assertRaises(RuntimeError):
            self.owner._close_phones()
        self.assertTrue(self.owner.marker.with_suffix('.closed').exists())
        self.owner.watcher.wait.assert_called_once_with(timeout=25)
        self.assertFalse((self.batch/'phones-stopped.json').exists())

    def test_partial_stop_rechecks_roles_and_only_stops_verified_process(self):
        self.owner.phones_started = True
        self.live.APP = 'com.iamlouis.envelope.lab99'
        self.live.LAB_PACKAGES = {'live99': self.live.APP}
        self.owner.manifest['application_id'] = self.live.APP
        self.live.stop_phones.side_effect = TimeoutError()
        self.live.adb.side_effect = [b'', b'90', b'0', b'90', b'', b'']
        with self.assertRaises(TimeoutError):
            self.owner._close_phones()
        self.assertEqual(self.owner.failure_notes['phone_cleanup'],
                         {'U-A': 'stopped', 'V-A': 'stopped_late'})
        self.assertEqual([c.args[1] for c in self.live.adb.call_args_list
                          if 'force-stop' in c.args], ['V-A'])

    def test_failed_stop_does_not_touch_protected_or_replaced_phone_worker(self):
        self.owner.phones_started = True
        self.live.APP = 'com.iamlouis.envelope.lab99'
        self.live.LAB_PACKAGES = {'live99': self.live.APP}
        self.owner.manifest['application_id'] = self.live.APP
        self.live.guard_phone.side_effect = [session.lab.Blocked('protected_window'), None, None]
        self.live.adb.side_effect = [b'73', b'0', b'74']
        self.assertEqual(self.owner._check_failed_stop('U-A'), 'unverified')
        self.live.adb.assert_not_called()
        self.assertEqual(self.owner._check_failed_stop('V-A'), 'unverified')
        self.assertFalse(any('force-stop' in c.args for c in self.live.adb.call_args_list))

    def test_prelaunch_abort_does_not_stop_apps(self):
        self.owner._close_phones()
        self.live.stop_phones.assert_not_called()
        self.live.guard_phone.assert_not_called()
        self.owner.watcher.wait.assert_called_once()

    def test_expired_lease_must_not_send_or_repeat_cleanup(self):
        self.owner.phones_started = True
        self.owner.marker.with_suffix('.expired').touch()
        with self.assertRaises(ValueError):
            self.owner._close_phones()
        self.live.stop_phones.assert_not_called()
        self.live.worker.assert_not_called()

    def test_phone_queue_is_checked_after_stop(self):
        self.owner.phones_started = True
        self.live.stop_phones.return_value = {'U-A': True, 'V-A': True}
        self.live.guard_phone.return_value = None
        self.live.check_bootstrap.side_effect = RuntimeError('old operation')
        with self.assertRaises(RuntimeError):
            self.owner._close_phones()
        self.live.worker.assert_not_called()
        self.assertTrue(self.owner.marker.with_suffix('.closed').is_file())

    def test_interrupt_captures_available_events_and_late_delta_without_dispatch(self):
        (self.batch/'before.json').touch()
        self.live.events.side_effect = lambda *args: {args[-1][0]: []}
        self.live.guard_phone.side_effect = session.lab.Blocked('reservation')
        self.owner.interrupted()
        self.live.audit.return_value = dict(aligned=True, added=['id']*3,
            replicas={'S1': dict(unresolved=['u']), 'S2': dict(unresolved=['u'])})
        with patch.object(session, 'local_reading', return_value={'margin_bytes': 2**30}):
            result = self.owner.reconcile()
        self.assertEqual(result['added'], 3)
        self.assertEqual(result['unresolved'], {'S1': 1, 'S2': 1})
        self.assertEqual(result['U-A'], 'unavailable')
        self.assertTrue((self.batch/'V-W-interrupted.json').is_file())
        self.assertEqual(self.live.events.call_count, 2)
        self.live.worker.assert_not_called()

    def test_quiet_interval_leaves_phones_and_disks_idle(self):
        self.owner.bridge = Mock()
        self.owner.bridge.poll.return_value = self.owner.watcher.poll.return_value = None
        self.owner.end = session.time.monotonic()+1000
        self.live.assert_slot.return_value = self.live.require_fixture_lifetime.return_value = None
        self.owner.guard(0, quiet=True)
        self.live.assert_slot.assert_called_once_with(180)
        self.live.check_phone.assert_not_called()
        self.live.check_network.assert_not_called()
        self.owner.space.check.assert_not_called()
        with self.assertRaises(ValueError):
            self.owner.guard(1800000)

    def test_checksum_mismatch_does_not_accept_same_file_name(self):
        path = self.root/'post-CHECK80.json'
        path.write_bytes(b'{}')
        with self.assertRaises(ValueError):
            session.verified_inventory(self.root, path, {'sha256': 'a'*64})
