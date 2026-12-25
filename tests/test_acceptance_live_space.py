"""Only mocked capacities, controllers and devices, no process or network calls."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import acceptance_live as live, acceptance_live_outage as outage, acceptance_live_space as space


G = space.GIB
HEADER = b'Filesystem     1K-blocks    Used Available Use% Mounted on\r\n'
LG = HEADER + b'/dev/example 100472248 26465828 73875348 27% /data/user/0\r\n'
MOTO = HEADER + b'/dev/example 238899052 18330444 220437536 8% /storage/emulated/0/Android/obb\n'
VM = '127636860928 12786008064\r\n'
LOW = '127636860928 10737418239\r\n'


class CapacityTests(unittest.TestCase):
    def test_inclusive_minimum_and_ceiling_five_percent(self):
        for mobile, limit in ((False, 10*G), (True, 3*G)):
            for total, minimum in ((40*G, limit), (20*limit+1, limit+1), (1000*G, 50*G)):
                row = space.reading(total, minimum, mobile=mobile)
                self.assertEqual((row['status'], row['required_bytes'], row['margin_bytes']),
                                 ('ok', minimum, 0))
                low = space.reading(total, minimum-1, mobile=mobile)
                self.assertEqual((low['status'], low['margin_bytes']), ('low', -1))
        for total, available in ((10, True), (0, 0), (3, 4), (3, -1), (1.5, 1), (2**63, 0)):
            with self.assertRaises(ValueError):
                space.reading(total, available)

    def test_android_reserved_blocks_available_column_and_bind_mounts(self):
        for raw, label, expected in ((LG, 'U-A', 73875348), (MOTO, 'V-A', 220437536)):
            self.assertEqual(space.phone_reading(raw, label), space.phone_reading(raw))
            self.assertEqual(space.phone_reading(raw)['free_bytes'], expected*1024)
        self.assertEqual(space.phone_reading(LG.replace(b'/data/user/0', b'/data'))['status'], 'ok')
        with self.assertRaises(ValueError):
            space.phone_reading(MOTO, 'U-A')
        for raw in (b'', LG.replace(b'1K-blocks', b'Size'), LG.replace(b'/data/user/0', b'/cache'),
                    LG.replace(b'73875348', b'98555111'), LG+MOTO, LG.replace(b'27%', b'101%')):
            with self.assertRaises(ValueError):
                space.phone_reading(raw)

    def test_vm_uses_available_to_caller_on_run_volume(self):
        vm = Mock()
        vm.ps.return_value = VM
        counts = space.vm_reading(vm)
        self.assertEqual(counts['free_bytes'], 12786008064)
        self.assertEqual(counts['margin_bytes'], 12786008064 - 10*G)
        vm.ps.assert_called_once_with(space.VM_QUERY, timeout=12)
        self.assertIn('[IO.Path]::GetPathRoot($root)', space.VM_QUERY)
        self.assertIn('.AvailableFreeSpace', space.VM_QUERY)
        for bad in ('0 1', '10 11', '11', '10 NaN', VM+VM, VM+'untrusted'):
            vm.ps.return_value = bad
            with self.assertRaises(ValueError):
                space.vm_reading(vm)


class SpaceGuardTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        base = Path(self.stack.enter_context(TemporaryDirectory())).resolve()
        self.root, self.batch = base/'run', base/'batch'
        self.root.mkdir()
        self.batch.mkdir()
        self.vm = Mock()
        self.vm.ps.return_value = VM
        self.stack.enter_context(patch.dict(space.os.environ, {'SystemRoot': str(base/'system')}))
        self.disk = self.stack.enter_context(patch.object(space.shutil, 'disk_usage',
                                                return_value=SimpleNamespace(total=200*G, free=40*G)))
        self.clock = self.stack.enter_context(patch.object(space, 'time'))
        self.clock.monotonic_ns.return_value = 1_000_000_000
        self.mock = Mock(PHONES=('U-A', 'V-A'), lab=live.lab, assert_slot=Mock(), write_new=live.write_new)
        self.mock.read.return_value = dict(db_root=str(base/'db'))
        self.mock.local_state.return_value = base/'client'
        self.mock.adb.side_effect = lambda _, device, *args, **kwargs: LG if device == 'U-A' else MOTO
        self.profile = {'unused': 'private-value'}

    def guard(self, four=True):
        return space.SpaceGuard(self.mock, self.profile, self.root, self.batch, self.vm, four)

    def test_each_location_and_only_numeric_capacity_evidence(self):
        guard = self.guard()
        self.clock.monotonic_ns.side_effect = [1_000_000_000, 1_350_000_001]
        result = guard.check('preflight', seconds=4160)
        self.assertEqual(result['elapsed_ms'], 351)
        self.assertTrue(result['ok'])
        self.assertEqual(set(result['readings']), {'U-W.system', 'U-W.batch', 'U-W.client',
                                                   'U-W.replica', 'V-W', 'U-A', 'V-A'})
        self.assertEqual(self.disk.call_count, 4)
        for d in self.mock.PHONES:
            self.mock.guard_phone.assert_any_call(self.profile, d, 4160)
            self.mock.adb.assert_any_call(self.profile, d, 'shell', 'df -k /data', timeout=8)
        self.assertEqual(self.mock.adb.call_count, 2)
        content = (self.batch/'space-0000.json').read_text()
        for secret in ('/dev/example', 'storage/emulated', 'private-value', self.root.parent.name):
            self.assertNotIn(secret, content)

    def test_pc_only_never_guards_or_reads_phones_and_throttles(self):
        guard = self.guard(False)
        guard.check('preflight')
        self.clock.monotonic_ns.return_value += 74_999_999_999
        self.assertIsNone(guard.check('send'))
        self.clock.monotonic_ns.return_value += 1
        guard.check('send')
        guard.check('finish', force=True)
        self.assertEqual(self.vm.ps.call_count, 3)
        self.mock.assert_slot.assert_not_called()
        self.mock.guard_phone.assert_not_called()
        self.mock.adb.assert_not_called()
        self.assertEqual([live.read(file)['phase'] for file in sorted(self.batch.iterdir())],
                         ['preflight', 'send', 'finish'])

    def test_unknown_or_busy_device_is_not_queried_and_details_are_not_exported(self):
        self.mock.guard_phone.side_effect = live.lab.Blocked('private-value')
        self.vm.ps.side_effect = TimeoutError('private-value')
        with self.assertRaisesRegex(live.lab.Blocked, 'storage_low_or_unknown'):
            self.guard().check('preflight')
        self.mock.adb.assert_not_called()
        file = self.batch/'space-0000.json'
        self.assertNotIn('private-value', file.read_text())
        self.assertEqual(live.read(file)['readings']['U-A'], {'status': 'unknown'})
        self.assertEqual(live.read(file)['readings']['V-W'], {'status': 'unknown'})

    def test_protected_window_blocks_before_any_phone_call(self):
        self.mock.assert_slot.side_effect = live.lab.Blocked('protected_window')
        with self.assertRaisesRegex(live.lab.Blocked, 'storage_low_or_unknown'):
            self.guard().check('preflight')
        self.mock.guard_phone.assert_not_called()
        self.mock.adb.assert_not_called()

    def test_client_disk_and_phone_low_stop_once_without_retry(self):
        guard = self.guard()
        self.disk.side_effect = lambda path: SimpleNamespace(total=200*G, free=9*G if path.name=='client' else 40*G)
        self.mock.adb.side_effect = None
        self.mock.adb.return_value = HEADER + b'/dev/fake 10000000 9000000 1000000 90% /data'
        with self.assertRaisesRegex(live.lab.Blocked, 'storage_low_or_unknown'):
            guard.check('preflight')
        records = live.read(self.batch/'space-0000.json')['readings']
        self.assertEqual(records['U-W.client']['status'], 'low')
        self.assertEqual(records['U-W.system']['status'], 'ok')
        self.assertEqual(records['U-A']['status'], 'low')
        with self.assertRaisesRegex(live.lab.Blocked, 'stopped'):
            guard.check('send', force=True)
        self.vm.ps.assert_called_once()

    def test_unwritable_evidence_fails_closed(self):
        file = self.batch/'space-0000.json'
        file.write_text('existing')
        with self.assertRaisesRegex(live.lab.Blocked, 'storage_evidence_unavailable'):
            self.guard().check('preflight')
        self.assertEqual(file.read_text(), 'existing')

    def test_outage_watch_and_pre_resume_barrier(self):
        guard = self.guard()
        guard.check('preflight')
        control = outage.Outage(self.mock, self.profile, self.root, self.batch, Mock(poll=lambda: None),
                                 'U-A', Mock(), {}, space=guard)
        control.check_peer = Mock()
        control.observations = [0]
        control.cut = dict(mono_ms=0)
        self.clock.monotonic_ns.return_value += 75_000_000_000
        control.watch()
        self.assertEqual(live.read(self.batch/'space-0001.json')['phase'], 'outage')
        self.vm.ps.return_value = LOW
        with patch.object(outage, 'mono', return_value=outage.MIN_OFFLINE), patch.object(outage, 'command') as cmd:
            with self.assertRaisesRegex(live.lab.Blocked, 'storage_low_or_unknown'):
                control.recover({}, {})
            cmd.assert_not_called()
        self.assertEqual(live.read(self.batch/'space-0002.json')['phase'], 'resume')

    def test_no_capacity_query_during_first_32_seconds_after_resume(self):
        monitor = Mock()
        control = outage.Outage(self.mock, self.profile, self.root, self.batch, Mock(poll=lambda: None),
                                 'U-W', Mock(), {}, space=monitor)
        control.session = 'f'*32
        control.cut = dict(mono_ms=0, wall_ms=0, rejected=0)
        now = 2_000_000
        control.check_peer = lambda: control.observations.append(now)

        def sleep(seconds):
            nonlocal now
            self.assertEqual(seconds, .5)
            now += 500

        with patch.object(outage, 'mono', side_effect=lambda: now), patch.object(outage, 'time') as clock, \
                patch.object(outage, 'command', return_value=dict(mono_ms=now, wall_ms=now, rejected=1)), \
                patch('scripts.acceptance_live_offline.verify_pending', return_value=dict(pending=100, verified=200)):
            clock.time_ns.return_value = now*1_000_000
            clock.sleep.side_effect = sleep
            control.recover({}, {})
        monitor.check.assert_called_once_with('resume', force=True)
        self.assertEqual(now, 2_032_000)

    def simulate_windows(self):
        # Enter the real controller with all device operations replaced.
        args = SimpleNamespace(four=False, windows=True, tag='LAB', count=2, extra_vm=False, inspect=False,
                               prepare=False, probe_clocks=False, sha256=None, phases=False,
                               recover_from=None, compare_to=None)
        self.stack.enter_context(patch.dict('sys.modules', {'msvcrt': Mock()}))
        self.stack.enter_context(patch('builtins.print'))
        self.stack.enter_context(patch.object(live, 'BASE', self.root))
        self.stack.enter_context(patch.object(live, 'VM', return_value=self.vm))
        self.stack.enter_context(patch.object(live.lab, 'probe_windows'))
        self.stack.enter_context(patch.object(live.time, 'sleep'))
        self.stack.enter_context(patch.object(live.subprocess, 'Popen', side_effect=AssertionError('no processes')))
        self.stack.enter_context(patch.object(Path, 'is_file', return_value=True))
        self.stack.enter_context(patch.object(live, 'sha', return_value='synthetic'))
        self.profile.update({'U-A': 'label1', 'V-A': 'label2'})
        self.stack.enter_context(patch.object(live.lab, 'check_shared'))
        functions = ('assert_slot', 'check_phone', 'require_fixture_lifetime', 'check_cluster', 'require_idle_windows', 'check_split_database',
                     'start_link', 'stop_link', 'worker', 'windows_local', 'wait_for_windows',
                     'measure', 'guard_send_clock', 'audit', 'events', 'guard_phone', 'adb')
        self.stack.enter_context(patch.multiple(live, **{k: getattr(self.mock,k) for k in functions}))
        for key in ('local_state', 'read'):
            self.stack.enter_context(patch.object(live, key, getattr(self.mock,key)))
        self.mock.windows_local.return_value.poll.return_value = None
        self.mock.measure.return_value = {'offset': 0}
        self.mock.guard_send_clock.return_value = {'offset': 0}
        self.mock.worker.return_value = {}
        self.mock.audit.return_value = {'replicas': {'S1': {'verified_delivered': 0}}}
        self.mock.events.return_value = {}
        self.vm.channel = (None, Mock(), None)
        self.vm.channel[1].channel.exit_status_ready.side_effect = [False, True, True]
        live.run(args, self.profile, self.root, self.batch)

    def test_vm_low_prevents_deployment(self):
        self.vm.ps.return_value = LOW
        with self.assertRaisesRegex(live.lab.Blocked, 'storage_low_or_unknown'):
            self.simulate_windows()
        self.mock.require_fixture_lifetime.assert_called_once_with(self.root, 4890)
        self.mock.assert_slot.assert_called_once_with(4890)
        self.vm.deploy.assert_not_called()
        self.vm.close.assert_called_once()
        self.mock.start_link.assert_not_called()
        self.mock.windows_local.assert_not_called()
        self.mock.worker.assert_not_called()
        self.mock.adb.assert_not_called()

    def test_low_between_sends_no_repeat_and_both_workers_stopped(self):
        self.vm.ps.side_effect = [VM, LOW]
        self.clock.monotonic_ns.side_effect = [0, 1, 10_000_000_000, 76_000_000_000, 76_000_000_001]
        with self.assertRaisesRegex(live.lab.Blocked, 'storage_low_or_unknown'):
            self.simulate_windows()
        self.assertEqual([(c.args[3], c.args[4]) for c in self.mock.worker.call_args_list],
                         [('U-W', 'send'), ('U-W', 'stop'), ('V-W', 'stop')])
        self.mock.stop_link.assert_called_once()
        self.vm.close.assert_called_once()
        self.mock.adb.assert_not_called()


if __name__ == '__main__':
    unittest.main()
