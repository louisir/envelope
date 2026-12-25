import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import acceptance_live as live


class VmTimeChecks(unittest.TestCase):
    def setUp(self):
        self.reference = dict(offset=32, min_rtt=22)

    def test_uncertainty_interval_includes_network_and_reference(self):
        self.assertEqual([32, 60, 28], live.check_vm_wall(self.reference, 100, 128, 28, 160))
        self.assertEqual([-230, 170, 400], live.check_vm_wall(self.reference, 100, 500, 400, 270))

    def test_slew_in_either_direction_or_stale_clock(self):
        for stamp in (210, 482, 5610, None, False):
            with self.subTest(stamp=stamp), self.assertRaises(live.VmClockDrift):
                live.check_vm_wall(self.reference, 300, 328, 28, stamp)
        with self.assertRaises(live.VmClockDrift):
            live.check_vm_wall(dict(offset=2200, min_rtt=35), 100, 122, 22, 2310)

    def test_time_step_on_host_or_excessive_round_trip(self):
        for start, end, elapsed in [(100, 90, 20), (100, 300, 21), (100, 640, 540)]:
            with self.assertRaises(live.VmClockDrift):
                live.check_vm_wall(self.reference, start, end, elapsed, 150)

    def test_failed_read_only_probe_is_not_a_send_or_retry(self):
        with TemporaryDirectory() as directory, patch.object(live, 'worker', return_value={'now_ms': 1}) as worker:
            root = Path(directory)
            with self.assertRaises(live.VmClockDrift):
                live.guard_send_clock({}, root, None, self.reference, root, 13)
            worker.assert_called_once_with({}, root, None, 'V-W', 'ping')
            trace = live.read(root/'vm-wall-failure.json')
            self.assertFalse(trace['sent'])
            self.assertEqual(13, trace['index'])

    def test_only_confirmed_slow_ping_can_be_sampled_again(self):
        with TemporaryDirectory() as directory, \
                patch.object(live.time, 'time_ns', side_effect=[x*10**6 for x in (100, 1339, 1400, 1428)]), \
                patch.object(live.time, 'monotonic_ns', side_effect=[x*10**6 for x in (100, 1338, 1400, 1428)]), \
                patch.object(live, 'worker', side_effect=[{'now_ms': 547}, {'now_ms': 1440}]) as worker:
            root = Path(directory)
            def guard():
                self.assertEqual(worker.call_count, 1)
                self.assertFalse(live.read(root/'vm-slow-probe-0360.json')['sent'])
            result = live.guard_send_clock({}, root, None, dict(offset=112, min_rtt=30), root, 360,
                                           before_recheck=guard)
            self.assertEqual(result, [12, 40, 28])
            self.assertEqual([c.args[-1] for c in worker.call_args_list], ['ping', 'ping'])

    def test_clock_step_drift_missing_and_repeated_slow_probe_stop(self):
        for end, elapsed, stamp, calls in [(800, 600, 400, 1), (800, 700, 1700, 1),
                                           (800, 700, None, 1), (800, 700, 400, 2)]:
            with self.subTest(stamp=stamp, elapsed=elapsed), TemporaryDirectory() as directory, \
                    patch.object(live.time, 'time_ns', side_effect=[100*10**6, end*10**6]*2), \
                    patch.object(live.time, 'monotonic_ns', side_effect=[0, elapsed*10**6]*2), \
                    patch.object(live, 'worker', return_value={'now_ms': stamp}) as worker:
                root = Path(directory)
                with self.assertRaises(live.VmClockDrift):
                    live.guard_send_clock({}, root, None, self.reference, root, 9, before_recheck=lambda: None)
                self.assertEqual(worker.call_count, calls)
                self.assertFalse(live.read(root/'vm-wall-failure.json')['sent'])
                self.assertEqual((root/'vm-slow-probe-0009.json').exists(), calls == 2)

    def test_recheck_obeys_reservation_block_without_a_second_command(self):
        def blocked():
            raise live.lab.Blocked('reserved')
        with TemporaryDirectory() as directory, \
                patch.object(live.time, 'time_ns', side_effect=[100*10**6, 800*10**6]), \
                patch.object(live.time, 'monotonic_ns', side_effect=[0, 700*10**6]), \
                patch.object(live, 'worker', return_value={'now_ms': 400}) as worker:
            root = Path(directory)
            with self.assertRaisesRegex(live.lab.Blocked, 'reserved'):
                live.guard_send_clock({}, root, None, self.reference, root, 8, before_recheck=blocked)
            worker.assert_called_once_with({}, root, None, 'V-W', 'ping')
            self.assertFalse(live.read(root/'vm-slow-probe-0008.json')['sent'])

    def test_cpu_interval_is_host_only_and_does_not_bridge_missing_samples(self):
        snapshots = [
            dict(next_index=i, mono_ms=t, cpu_ms=counts)
            for i, t, counts in [(0, 0, [0, 0, 0]), (1, 20, [12, 8, 60]), (2, 30, None),
                                 (3, 60, [24, 10, 90]), (4, 70, [23, 11, 99]), (6, 80, [25, 12, 102]),
                                 (7, 80, [28, 18, 106]), (8, 90, [28, 18, 106])]]
        result = live.host_cpu_intervals(snapshots)
        self.assertFalse(result['formal_case_passed'])
        self.assertTrue(result['temporal_association_only'])
        self.assertEqual(result['intervals'][0], dict(index=0, interval_ms=20, cpu_percent=25.0))
        self.assertTrue(all(row['cpu_percent'] is None for row in result['intervals'][1:]))
