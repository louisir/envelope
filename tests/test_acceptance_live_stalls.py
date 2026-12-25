"""Synthetic local data. Do not depend on access to any real lab."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_live_stalls as stalls


class StallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.batch, self.logs = self.root/'batch', self.root/'db'
        self.batch.mkdir()
        self.start = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=8)))
        self.events = {d: [] for d in stalls.DEVICES}
        self.rows = []
        for i, duration in enumerate((1100, 1000)):
            marker = f'LABPrivateName-{i:03d}-U-A'
            click = round(self.start.timestamp() * 1000) + i*2000
            self.events['U-A'].append(dict(type='send', text=marker, click_ms=click+4000,
                                           session_id='secret-session'))
            self.rows.append(dict(sample=marker, source='U-A', send_count=1, queue_ms=30, feedback_ms=15,
                                  deliveries=[dict(target='V-W', visible_ms=duration),
                                              dict(target='V-A', visible_ms=70),
                                              dict(target='U-W', visible_ms=80)]))
        for i in range(3):
            (self.logs/f'etcd-{i}').mkdir(parents=True)
            (self.logs/f'etcd-{i}'/'stderr.log').touch()
        self.inputs()

    def inputs(self):
        data = json.dumps(self.events).encode()
        (self.batch/'events.json').write_bytes(data)
        offsets = {'U-A': 4000, 'U-W': 0, 'V-A': 1200, 'V-W': 2}
        report = dict(timing='approximate_wall_clock_ms', offsets_ms=offsets, samples=len(self.rows),
                      events_sha256=hashlib.sha256(data).hexdigest(), rows=self.rows)
        (self.batch/'report.json').write_text(json.dumps(report), encoding='utf8')

    def rpc(self, end, duration, node=0, kind='request stats'):
        event = {'ts': (self.start + timedelta(milliseconds=end)).isoformat(),
                 'msg': kind, 'time spent': duration, 'request content': 'private-content'}
        with (self.logs/f'etcd-{node}'/'stderr.log').open('a', encoding='utf8') as out:
            out.write(json.dumps(event) + '\n')

    def run_cli(self, *extra):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            status = stalls.main(['--batch', str(self.batch), '--etcd-root', str(self.logs), *extra])
            return status, out.getvalue(), err.getvalue()

    def test_compound_durations_and_invalid_input(self):
        self.assertAlmostEqual(stalls.duration_ms('1m2s3ms400µs50ns'), 62003.40005)
        for invalid in ['123', '', 'junk123ms', '1msjunk', '0s', '-5ms']:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                stalls.duration_ms(invalid)

    def test_offset_clipping_overlapping_intervals_and_redaction(self):
        self.rpc(100, '200ms')                    # intersects [0,100)
        self.rpc(300, '250ms', node=1)            # [50,300)
        self.rpc(300, '250ms', node=2)            # duplicate extent
        self.rpc(1200, '150ms')                   # [1050,1100) after the first second
        self.rpc(1500, '400ms')                   # touches, no overlap
        self.rpc(250, '300ms', kind='apply request took too long')
        self.rpc(260, '1ms', kind='leader failed to send out heartbeat on time')
        self.rpc(0, '1s')                         # ends exactly at first click
        self.rpc(3200, '200ms')                   # starts exactly at final end
        status, out, err = self.run_cli()
        self.assertEqual((status, err), (0, ''))
        report = json.loads(out)
        self.assertFalse(report['formal_case_passed'])
        self.assertNotIn('private', out.lower())
        self.assertNotIn('secret', out)
        self.assertNotIn(str(int(self.start.timestamp())), out)
        first, last = report['samples']
        self.assertEqual((first['sequence'], first['click_offset_ms'], first['slowest_target']), (0, 0, 'V-W'))
        self.assertEqual((first['slow_rpc_count'], first['slow_rpc_covered_ms']), (4, 350))
        self.assertEqual((first['first_second_rpc_count'], first['first_second_rpc_covered_ms']), (3, 300))
        self.assertEqual((last['click_offset_ms'], last['slow_rpc_count']), (2000, 0))
        self.assertEqual(report['nodes']['etcd-0']['heartbeat_warnings'], 1)
        self.assertEqual(report['summary']['slow_rpc_count'], 5)
        self.assertEqual(report['summary']['p95_ms'], 1100)
        self.assertEqual(report['summary']['over_limit']['with_rpc'], 1)
        self.assertEqual(report['summary']['within_limit']['samples'], 1)
        self.assertEqual(report['summary']['targets_over_limit'], 1)

    def test_fixed_window_counts_slow_rpc_after_normal_message(self):
        self.rows[1]['deliveries'][0]['visible_ms'] = 200
        self.inputs()
        self.rpc(2900, '400ms')
        result = stalls.analyze(self.batch, self.logs)
        self.assertEqual(result['summary']['within_limit']['with_rpc'], 0)
        self.assertEqual(result['summary']['within_limit']['with_first_second_rpc'], 1)

    def test_missing_observations_and_bad_rpc_do_not_silently_pass(self):
        del self.rows[0]['deliveries'][1]['visible_ms']
        self.inputs()
        self.rpc(1200, 'private-content')
        status, out, _ = self.run_cli()
        self.assertEqual(status, 1)
        summary = json.loads(out)['summary']
        self.assertEqual((summary['invalid_lines'], summary['incomplete']), (1, 1))
        self.assertIsNone(summary['p95_ms'])
        self.assertNotIn('private-content', out)

    def test_duplicate_send_not_counted_as_complete(self):
        self.events['U-A'].append(self.events['U-A'][0])
        self.inputs()
        result = stalls.analyze(self.batch, self.logs)
        self.assertEqual(result['summary']['incomplete'], 1)
        self.assertIsNone(result['samples'][0]['slow_rpc_covered_ms'])

    def test_wrong_inputs_do_not_leak_log_or_event_contents(self):
        (self.batch/'events.json').write_text('private changed log', encoding='utf8')
        status, out, err = self.run_cli()
        self.assertEqual((status, out), (2, ''))
        self.assertNotIn('private', err)
        self.inputs()
        (self.logs/'etcd-2'/'stderr.log').unlink()
        self.assertEqual(self.run_cli()[0], 2)

    def test_no_changes_to_input_directories_or_previous_reports(self):
        for folder in [self.batch, self.logs]:
            self.assertEqual(self.run_cli('--out', str(folder/'extra.json'))[0], 2)
            self.assertFalse((folder/'extra.json').exists())
        outside = self.root/'summary'/'new.json'
        status, message, _ = self.run_cli('--out', str(outside))
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(message), json.loads(outside.read_bytes())['summary'])
        self.assertEqual(self.run_cli('--out', str(outside))[0], 2)


if __name__ == '__main__':
    unittest.main()
