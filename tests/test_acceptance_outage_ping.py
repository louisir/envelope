import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import acceptance_live as live


class OutagePingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.vm = Mock()
        self.probe = live._OutagePing(self.vm)
        self.reference = dict(offset=-50, min_rtt=20)

    def ping(self, *, recheck=None):
        return live.guard_send_clock({}, self.root, self.probe, self.reference,
                                     self.root, 35, before_recheck=recheck)

    def reply(self, path):
        name, data = self.vm.post.call_args.args
        command = json.loads(data)
        self.assertEqual(command['op'], 'ping')
        self.assertEqual(path, 'state/out/'+name)
        return json.dumps(dict(id=command['id'], ok=True, now_ms=2052)).encode()

    def test_off43_still_stops_before_dispatch_and_preserves_slow_interval(self):
        # Real OFF43 outer interval. Inner durations are synthetic.
        def read(path):
            if self.vm.get.call_count == 1:
                raise FileNotFoundError()
            return self.reply(path)
        self.vm.get.side_effect = read
        moments = [0, 1, 31, 32, 42, 60, 1150, 1153]
        with patch.object(live.time, 'time_ns', side_effect=[1000*10**6, 2154*10**6]), \
                patch.object(live.time, 'monotonic_ns', side_effect=[m*10**6 for m in moments]), \
                patch.object(live.time, 'sleep'), self.assertRaises(live.VmClockDrift):
            self.ping()
        self.vm.post.assert_called_once()
        self.assertEqual(self.vm.get.call_count, 2)
        self.assertEqual(self.vm.get.call_args_list[0], self.vm.get.call_args_list[1])
        trace = live.read(self.root/'vm-wall-failure.json')
        self.assertEqual(trace.pop('ping'), dict(post_us=30000, reads=2, earlier_reads_us=10000,
                                                 final_read_us=1090000, other_us=23000))
        self.assertEqual(trace, dict(index=35, sent=False, elapsed_ms=1153, host_delta_ms=1154,
                                     reference_offset=-50, vm_delta_ms=1052))
        self.assertFalse(list(self.root.glob('vm-slow-probe-*')))

    def test_fast_ping_has_original_bounds_and_no_new_files(self):
        self.vm.get.side_effect = self.reply
        with patch.object(live.time, 'time_ns', side_effect=[2090*10**6, 2110*10**6]), \
                patch.object(live.time, 'monotonic_ns', side_effect=[m*10**6 for m in (0,1,6,7,19,20)]):
            self.assertEqual(self.ping(), [-58, -38, 20])
        self.vm.post.assert_called_once()
        self.assertFalse(list(self.root.iterdir()))

    def test_outage_cannot_request_a_second_probe(self):
        with self.assertRaises(ValueError):
            self.ping(recheck=Mock())
        self.vm.post.assert_not_called()

    def test_missing_or_mismatched_reply_never_reposts(self):
        self.vm.get.return_value = b'{"id":"other","ok":true,"now_ms":1}'
        with self.assertRaises(RuntimeError):
            self.ping()
        with self.assertRaises(RuntimeError):
            self.ping()
        self.vm.post.assert_called_once()

    def test_channel_failure_is_not_a_clock_sample(self):
        self.vm.get.side_effect = ConnectionError()
        with self.assertRaises(ConnectionError):
            self.ping()
        self.vm.post.assert_called_once()
        self.assertFalse(list(self.root.iterdir()))
