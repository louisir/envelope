import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_lab as lab


def stamp(hour, minute=0):
    return datetime(2026, 12, 19, hour, minute, tzinfo=lab.CHINA)


class LabNetwork(unittest.TestCase):
    def test_fixed_peers_match_instrumented_clients(self):
        import acceptance_live as live
        import re
        net = Path(__file__).resolve().parent / 'stage1_windows' / 'net01'
        android = (net / 'android/net01.dart').read_text(encoding='utf8')
        windows = (net / 'Program.cs').read_text(encoding='utf8')
        def addresses(source, start, end):
            check = source.split(start, 1)[1].split(end, 1)[0]
            return set(re.findall(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', check))
        self.assertEqual(addresses(android, 'static const allowed=', ';'),
                         {live.HOST, live.VM_HOST} | live.PHONE_IPS)
        self.assertEqual(addresses(windows, 'Check(host is ', '&& p is'),
                         {live.HOST, '127.0.0.1'} | live.PHONE_IPS)

    def test_wrong_phone_on_allowed_wifi_is_refused(self):
        import acceptance_live as live
        with patch.object(live, 'check_phone'), patch.object(live, 'guard_phone'), patch.object(live, 'adb') as adb:
            for device, addr in live.PHONE_ROUTES.items():
                adb.return_value = f'dev wlan0 src {addr} uid 2000'.encode()
                self.assertEqual(live.check_network({}, device, 30), addr)
                other, = set(live.PHONE_ROUTES) - {device}
                with self.assertRaises(live.lab.Blocked):
                    live.check_network({}, other, 30)


class OneEvening(unittest.TestCase):
    def test_only_cancelled_checkin_is_released(self):
        for hour in (18, 20):
            now = datetime(2026, 12, 20, hour, tzinfo=lab.CHINA)
            self.assertTrue(lab.allowed('U-A', now.astimezone(timezone.utc), 4160))
            self.assertFalse(lab.allowed('U-A', now.replace(day=19), 60))
            self.assertFalse(lab.allowed('U-A', now.replace(day=21), 60))
        self.assertFalse(lab.allowed('U-A', now.replace(hour=8), 60))
        self.assertFalse(lab.allowed('V-A', now.replace(hour=9), 60))

    def test_both_phones_must_finish_by_2200(self):
        for device in ('U-A', 'V-A'):
            now = datetime(2026, 12, 20, 21, 59, tzinfo=lab.CHINA)
            self.assertTrue(lab.allowed(device, now, 60))
            self.assertFalse(lab.allowed(device, now, 61))
            self.assertFalse(lab.allowed(device, now.replace(hour=22), 1))
            self.assertTrue(lab.allowed(device, now.replace(day=21, hour=22), 60))
        tomorrow = datetime(2026, 12, 21, 0, tzinfo=lab.CHINA)
        self.assertTrue(lab.allowed('U-A', tomorrow, 60))
        self.assertFalse(lab.allowed('V-A', tomorrow, 60))


class WorkdaySlots(unittest.TestCase):
    def test_beijing_workdays_holidays_and_makeup(self):
        for day, free in [('2026-12-25', False), ('2026-12-26', True), ('2026-12-27', True),
                          ('2026-12-28', False), ('2027-01-01', True), ('2027-01-31', False),
                          ('2027-02-08', True), ('2027-05-08', False)]:
            with self.subTest(day=day):
                now = datetime.fromisoformat(day).replace(hour=8, tzinfo=lab.CHINA)
                self.assertEqual(lab.allowed('U-A', now.astimezone(timezone.utc), 60), free)
                self.assertEqual(lab.allowed('U-A', now.replace(hour=17, minute=30), 1800), free)
                self.assertEqual(lab.allowed('V-A', now, 60), day > '2026-12-28')
                self.assertEqual(lab.allowed('V-A', now.replace(hour=23, minute=29), 61),
                                 day >= '2026-12-28')

    def test_weekend_ends_at_monday_checkin(self):
        start = datetime(2026, 12, 26, 7, 45, tzinfo=lab.CHINA)
        self.assertTrue(lab.allowed('U-A', start, 48 * 3600))
        self.assertFalse(lab.allowed('U-A', start, 48 * 3600 + 1))


class ProcessSnapshot(unittest.TestCase):
    """Synthetic process lists only. Never inspect other processes or run ADB."""
    class ProcessError(Exception):
        pass

    class Gone(ProcessError):
        pass

    class Denied(ProcessError):
        pass

    @staticmethod
    def worker(name='python.exe', args=('python', 'unrelated.py')):
        proc = Mock(info={'name': name})
        proc.name.return_value = name
        proc.cmdline.return_value = args
        return proc

    def setUp(self):
        self.table = Mock(Error=self.ProcessError, NoSuchProcess=self.Gone, AccessDenied=self.Denied)
        self.table.process_iter.return_value = [self.worker(args=[])]
        self.table.pids.return_value = [0, 4, 50]
        self.fresh = {0: self.worker('System Idle Process'), 4: self.worker('System'), 50: self.worker()}
        self.table.Process.side_effect = self.fresh.__getitem__
        for swap in (patch.dict(sys.modules, {'psutil': self.table}), patch.object(lab, 'execute'),
                     patch.object(lab, 'check_reservations'), patch.object(lab.time, 'sleep')):
            swap.start()
            self.addCleanup(swap.stop)

    def check(self, device='U-A'):
        lab.check_shared(device, 'USB001', {})

    def test_pinned_other_training_phone_never_masks_a_matching_or_unknown_job(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'gui_agent/scripts/ap_hym_local_full.py'
            path.parent.mkdir(parents=True)
            path.touch()
            profile = {'training':folder,'U-A':'USB001','V-A':'USB002'}
            args = ['python','-S','-B','-u',str(path.relative_to(root)),
                    '--serial','USB003','--execute','--expect-version','1.2']
            job = self.worker(args=args)
            job.cwd.return_value = folder
            def busy(*others):
                return lab._python_job_running('ap_hym', [job,*others], self.Gone, training_profile=profile)
            with patch.object(lab,'execute') as inventory:
                inventory.return_value = 'USB002 device model:XT2175_2\nUSB003 device model:SM_G998N'
                self.assertFalse(busy())
                self.assertTrue(busy(self.worker(args=['python','ap_hym'])))
                for value in ('USB002','USB001','127.0.0.1:3333','USB009'):
                    args[6] = value
                    self.assertTrue(busy())
                args[6] = 'USB003'
                inventory.return_value += '\nUSB003 offline'
                self.assertTrue(busy())
                inventory.side_effect = lab.Blocked('unavailable')
                self.assertTrue(busy())

    def test_empty_launch_requires_full_independent_scan_between_reservation_checks(self):
        order = []
        lab.check_reservations.side_effect = lambda *_: order.append('check')
        self.table.process_iter.side_effect = lambda *a, **kw: order.append('first') or [self.worker(args=[])]
        lab.time.sleep.side_effect = lambda _: order.append('pause')
        self.table.pids.side_effect = lambda: order.append('fresh') or list(self.fresh)
        self.check()
        self.assertEqual(order, ['check', 'first', 'check', 'pause', 'check', 'fresh', 'check'])
        self.assertEqual([c.args[0] for c in self.table.Process.call_args_list], [0, 4, 50])
        for proc in self.fresh.values():
            proc.name.assert_called_once()
        self.fresh[0].cmdline.assert_not_called()
        self.fresh[4].cmdline.assert_not_called()
        self.fresh[50].cmdline.assert_called_once()
        lab.execute.assert_not_called()

    def test_matching_process_always_wins_over_an_earlier_gap(self):
        for owner, job in (('U-A', 'checkin_evening.py'), ('V-A', 'night-training')):
            self.table.process_iter.return_value = [self.worker(args=[]), self.worker(args=['python', job])]
            with self.assertRaisesRegex(lab.Blocked, 'other_job_running'):
                self.check(owner)
        self.table.pids.assert_not_called()
        lab.time.sleep.assert_not_called()
        lab.execute.assert_not_called()

    def test_positive_or_incomplete_second_snapshot_blocks(self):
        for job, reason in ((['python', 'ap_hym'], 'other_job_running'), ([], 'empty_args'),
                            (None, 'unreadable_args')):
            self.fresh[50].cmdline.return_value = job
            with self.assertRaisesRegex(lab.Blocked, reason):
                self.check('V-A')
        self.table.pids.return_value = []
        with self.assertRaisesRegex(lab.Blocked, 'empty_snapshot'):
            self.check()
        self.assertEqual(lab.time.sleep.call_count, 4)
        lab.execute.assert_not_called()

    def test_permission_denied_and_masked_name_never_retry_or_expose_process_data(self):
        for exc in (self.Denied('private'), PermissionError('private'), OSError('private')):
            proc = self.worker()
            proc.cmdline.side_effect = exc
            self.table.process_iter.return_value = [proc]
            with self.assertRaisesRegex(lab.Blocked, '^unknown_process_state:') as failure:
                self.check()
            self.assertNotIn('private', str(failure.exception))
        self.table.process_iter.side_effect = lambda attrs, ad_value: [self.worker(ad_value)]
        with self.assertRaisesRegex(lab.Blocked, 'unreadable_name'):
            self.check()
        self.table.pids.assert_not_called()
        lab.time.sleep.assert_not_called()
        lab.execute.assert_not_called()

    def test_access_denied_during_retry_is_terminal(self):
        self.fresh[50].name.side_effect = self.Denied()
        with self.assertRaisesRegex(lab.Blocked, 'access_denied'):
            self.check()
        self.table.pids.assert_called_once()
        lab.time.sleep.assert_called_once()
        lab.execute.assert_not_called()

    def test_exit_of_one_process_is_distinct_from_truncated_enumeration(self):
        proc = self.worker()
        proc.cmdline.side_effect = self.Gone()
        self.table.process_iter.return_value = [self.worker('Idle'), proc, self.worker()]
        self.check()
        self.table.pids.assert_not_called()
        def interrupted():
            yield self.worker()
            raise self.Gone()
        self.table.process_iter.return_value = interrupted()
        self.check()
        self.table.pids.assert_called_once()
        lab.execute.assert_not_called()

    def test_partial_read_does_not_authorize_incomplete_or_unavailable_rescan(self):
        partial = OSError()
        partial.winerror = 299
        original = self.worker()
        original.cmdline.side_effect = partial
        self.table.process_iter.return_value = [original]
        self.fresh[50].cmdline.side_effect = partial
        with self.assertRaisesRegex(lab.Blocked, 'partial_copy'):
            self.check()
        self.table.pids.assert_called_once()
        lab.time.sleep.assert_called_once()
        lab.execute.assert_not_called()

    def test_name_prefetch_partial_copy_restarts_entire_scan_and_denies_busy_job(self):
        partial = OSError()
        partial.winerror = 299
        self.table.process_iter.side_effect = partial
        self.fresh[50].cmdline.return_value = ['python', 'checkin_morning.py']
        with self.assertRaisesRegex(lab.Blocked, 'other_job_running'):
            self.check()
        self.table.pids.assert_called_once()
        lab.time.sleep.assert_called_once()
        lab.execute.assert_not_called()

    def test_reservation_blocks_before_during_and_after_retry(self):
        for index in range(4):
            lab.check_reservations.side_effect = [None]*index + [lab.Blocked('motorola_reserved')]
            with self.assertRaisesRegex(lab.Blocked, 'motorola_reserved'):
                self.check('V-A')
        self.table.pids.assert_called_once()
        lab.execute.assert_not_called()

    def test_cim_path_requires_confirmed_idle_and_postcheck(self):
        with patch.dict(sys.modules, {'psutil': None}):
            lab.execute.side_effect = ['idle', 'unknown', 'busy']
            self.check()
            self.assertEqual(lab.check_reservations.call_count, 2)
            with self.assertRaisesRegex(lab.Blocked, 'cim_incomplete'):
                self.check()
            with self.assertRaisesRegex(lab.Blocked, 'other_job_running'):
                self.check()
        self.assertTrue(all(c.args[0][0] == 'pwsh' for c in lab.execute.call_args_list))
        lab.time.sleep.assert_not_called()


class Schedule(unittest.TestCase):
    def test_job_probe_checks_each_launch_without_logging_or_reusing_result(self):
        worker = Mock(info={'name': 'PythonW.EXE'})
        worker.cmdline.side_effect = [['pythonw', 'other.py'], ['pythonw', r'X:\jobs\CHECKIN_evening.py']]
        other = Mock(info={'name': 'unrelated.exe'})
        dead = Mock(info={'name': 'python.exe'})
        dead.cmdline.side_effect = ProcessLookupError()
        jobs = [other, dead, worker]
        pattern = r'checkin(?:_morning|_evening)?\.py\b'
        self.assertFalse(lab._python_job_running(pattern, jobs, ProcessLookupError))
        self.assertTrue(lab._python_job_running(pattern, jobs, ProcessLookupError))
        other.cmdline.assert_not_called()

    def test_unknown_process_state_does_not_allow_device_commands(self):
        for proc in (Mock(info={'name': None}), Mock(info={'name': 'python3.exe'})):
            proc.cmdline.return_value = []
            with self.assertRaisesRegex(lab.Blocked, 'unknown_process_state'):
                lab._python_job_running('night-training', [proc], ProcessLookupError)

    def test_historical_attendance_protects_the_whole_run_even_weekend_and_utc(self):
        for hour, minute in [(7, 45), (8, 53), (9, 14), (17, 45), (19, 47), (20, 14)]:
            self.assertFalse(lab.allowed('U-A', stamp(hour, minute).astimezone(timezone.utc), 60))
        self.assertTrue(lab.allowed('U-A', stamp(9, 15), 60))
        self.assertTrue(lab.allowed('U-A', stamp(17, 44), 60))
        self.assertFalse(lab.allowed('U-A', stamp(17, 44), 61))
        self.assertFalse(lab.allowed('U-A', stamp(23), 9*3600))

    def test_motorola_queue_allows_night_but_keeps_lg_calendar_and_live_locks(self):
        start = datetime(2026, 12, 28, 23, 0, tzinfo=lab.CHINA)
        for day, hour, minute in [(28,23,0), (28,23,59), (29,0,0), (29,8,0), (29,9,59)]:
            now = start.replace(day=day, hour=hour, minute=minute)
            self.assertTrue(lab.allowed('V-A', now.astimezone(timezone.utc), 3000))
        self.assertFalse(lab.allowed('U-A', start.replace(day=29, hour=7, minute=30), 3000))
        self.assertFalse(lab.allowed('U-A', start.replace(day=29, hour=17, minute=40), 3000))
        self.assertTrue(lab.allowed('U-A', start, 3000))
        with patch.object(lab, 'datetime') as clock, patch.object(lab, 'check_shared') as guard, \
                patch.object(lab, 'execute') as execute:
            clock.now.return_value = start
            guard.side_effect = lab.Blocked('motorola_reserved')
            report = lab.probe({'U-A':'testUSB00001','V-A':'testUSB00002'}, seconds=3000, labels=['V-A'])
            self.assertEqual('motorola_reserved', report['devices']['V-A']['reason'])
            execute.assert_not_called()

    def test_historical_night_crosses_midnight_and_includes_morning_job(self):
        for hour, minute in [(23, 30), (23, 59), (0, 0), (8, 45), (9, 15), (9, 59)]:
            self.assertFalse(lab.allowed('V-A', stamp(hour, minute), 1))
        self.assertTrue(lab.allowed('V-A', stamp(10), 60))
        self.assertTrue(lab.allowed('V-A', stamp(21, 45), 105*60))
        self.assertTrue(lab.allowed('V-A', stamp(23, 29), 60))
        self.assertFalse(lab.allowed('V-A', stamp(23, 29), 61))
        self.assertFalse(lab.allowed('V-A', stamp(23, 29).astimezone(timezone.utc), 61))
        self.assertFalse(lab.allowed('V-A', stamp(12), 72*3600))
        for duration in (0, -1, True):
            with self.assertRaises(ValueError):
                lab.allowed('U-A', stamp(15), duration)

    def test_no_adb_access_in_protected_window(self):
        with patch.object(lab, 'datetime') as clock, patch.object(lab, 'probe_phone') as adb:
            clock.now.return_value = stamp(8, 15)
            status = lab.probe({}, labels=['U-A', 'V-A'])
            adb.assert_not_called()
            self.assertFalse(status['all_reachable'])
            self.assertFalse(status['formal_case_passed'])

    def test_busy_lock_or_unknown_state_prevents_probe(self):
        with patch.object(lab, 'datetime') as clock, patch.object(lab, 'check_shared') as guard, \
                patch.object(lab, 'execute') as execute:
            clock.now.return_value = stamp(14)
            guard.side_effect = [lab.Blocked('busy'), OSError()]
            report = lab.probe({'U-A': '12345678', 'V-A': '999999999'}, labels=['U-A','V-A'])
            execute.assert_not_called()
            self.assertEqual(['blocked', 'blocked'], [d['status'] for d in report['devices'].values()])

    def test_usb_serial_is_required_and_redacted(self):
        profile = {'U-A':'testUSB00001', 'V-A':'testUSB00002'}
        with patch.object(lab, 'check_shared'), patch.object(lab, 'datetime') as clock, \
                patch.object(lab, 'execute') as execute:
            clock.now.return_value = stamp(13)
            execute.return_value = 'testUSB00001\nLGE\nmodel\n11\n30\narm64-v8a\n1'
            status = lab.probe(profile, labels=['U-A','V-A'])
            self.assertEqual(status['devices']['U-A']['status'], 'reachable')
            self.assertEqual(status['devices']['V-A']['status'], 'blocked')
            self.assertNotIn('testUSB', json.dumps(status))
            self.assertEqual(execute.call_args_list[0].args[0][:4], ['adb','-s','testUSB00001','shell'])
            self.assertFalse(status['all_reachable'])
            profile['U-A'] = profile['V-A']
            with self.assertRaises(lab.Blocked):
                lab.probe_phone('U-A', profile, 30)

    def test_ssh_pinned_identity_and_host(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(lab, 'execute') as execute:
            key = Path(temp) / 'test-key'
            key.touch()
            profile = {'U-W':'local', 'V-W':dict(target='lab@vm', machine='right', identity=str(key))}
            execute.return_value = '{"machine":"wrong","arch":"AMD64"}'
            with self.assertRaises(lab.Blocked):
                lab.probe_windows('V-W', profile)
            self.assertIn('StrictHostKeyChecking=yes', execute.call_args.args[0])
            self.assertIn('BatchMode=yes', execute.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
