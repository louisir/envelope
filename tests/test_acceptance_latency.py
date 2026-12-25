"""Entirely synthetic four-device timelines. No device or network access."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_latency as latency


def synthetic_events(plan):
    offsets = {'U-A': -7500, 'U-W': 12345, 'V-A': 71_000, 'V-W': -808_000}
    events = []

    def add(kind, device, **fields):
        events.append(dict(run_id=plan['run_id'], type=kind, device=device, **fields))

    for index, batch in enumerate(plan['batches']):
        batch_id, source, offline = batch['batch_id'], batch['source'], batch['offline']
        epoch = (index + 1) * 2_000_000
        starts = {}
        for device in offsets:
            base = epoch + (1_800_000 if offline == device else 0)
            starts[device] = base + offsets[device]
            add('clock', device, clock_id=batch_id, host_send_ms=base - 2,
                device_ms=starts[device], host_receive_ms=base + 3)
        backlog = []
        for i, (sample, sha) in enumerate(batch['samples'].items()):
            metadata = dict(sample_id=sample, body_sha256=sha, foreground=True,
                            logical_message_id='id-' + sample, clock_id=batch_id, visible_count=1)
            elapsed = 1000 + 50 * i
            click = starts[source] + elapsed
            ids = {d: sample + '-' + d for d in batch['targets']}
            add('send', source, **metadata, click_ms=click, feedback_ms=click + 20,
                queued_ms=click + 100, envelope_ids=ids)
            for device, direction in batch['targets'].items():
                stored = starts[device] + elapsed + 180
                if device == offline:
                    backlog.append(ids[device])
                add('receive', device, **metadata, envelope_id=ids[device], direction=direction,
                    sync='auto', stored_ms=stored, ack_ms=stored + 20, visible_ms=stored + 60)
        if offline:
            add('reconnect', offline, batch_id=batch_id, offline_ms=epoch,
                online_ms=epoch + 1_800_000, pending_envelope_ids=backlog)
    return events


class LatencyTests(unittest.TestCase):
    def setUp(self):
        self.plan = latency.make_plan('TEST-01')
        self.events = synthetic_events(self.plan)
        self.sends = [e for e in self.events if e['type'] == 'send']
        self.receives = [e for e in self.events if e['type'] == 'receive']
        self.recoveries = [e for e in self.events if e['type'] == 'reconnect']

    def check_failure(self, reason):
        report = latency.evaluate(self.plan, self.events)
        self.assertFalse(report['latency_passed'])
        self.assertIn(reason, {x['reason'] for x in report['issues']})
        return report

    def test_full_matrix_handles_out_of_order_files_offsets_and_mirror(self):
        report = latency.evaluate(self.plan, reversed(self.events))
        self.assertTrue(report['latency_passed'], report['issues'][:3])
        self.assertFalse(report['formal_case_passed'])
        self.assertEqual(report['summary']['measured_sends'], 1200)
        self.assertEqual(report['summary']['measured_deliveries'], 3600)
        self.assertEqual(self.plan['batches'][0]['targets'],
                         {'U-W': 'outgoing', 'V-A': 'incoming', 'V-W': 'incoming'})
        first = report['batches'][0]
        self.assertEqual(first['slowest_visible_ms']['p95'], 247)
        self.assertEqual(first['targets']['U-W']['stored_ms']['p50'], 187)
        self.assertEqual(first['targets']['V-W']['ack_ms']['max'], 207)
        self.assertEqual(report['batches'][-1]['recovery_ms'], 6134)
        self.assertEqual({r['device'] for r in self.recoveries}, set(latency.DEVICES))

    def test_stage1_only_counts_n1_and_n3_and_still_checks_each_receipt(self):
        plan = latency.make_plan('PHASE1', stage1=True)
        self.assertEqual(plan['p95_ms'], {'N1': 1000})
        self.assertEqual(len(plan['batches']), 8)
        self.assertEqual({b['network'] for b in plan['batches']}, {'N1', 'N3'})
        events = synthetic_events(plan)
        report = latency.evaluate(plan, events, stage1=True)
        self.assertTrue(report['latency_passed'], report['issues'][:3])
        self.assertFalse(report['formal_case_passed'])
        self.assertEqual(report['deferred_networks'], ['N2'])
        self.assertEqual(report['summary']['planned_sends'], 800)
        self.assertEqual(report['summary']['measured_deliveries'], 2400)
        events.remove(next(e for e in events if e['type'] == 'receive'))
        self.assertFalse(latency.evaluate(plan, events, stage1=True)['latency_passed'])

    def test_stage1_and_full_plans_are_not_interchangeable(self):
        plan = latency.make_plan('PHASE1', stage1=True)
        with self.assertRaises(ValueError):
            latency.evaluate(plan, [])
        with self.assertRaises(ValueError):
            latency.evaluate(self.plan, self.events, stage1=True)
        plan['batches'].pop()
        with self.assertRaises(ValueError):
            latency.evaluate(plan, [], stage1=True)

    def test_stage1_cli_records_scope_in_the_report(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            root = Path(tmp)
            plan, events, report = root/'plan.json', root/'events.jsonl', root/'report.json'
            self.assertEqual(latency.main(['plan','--stage1','--run-id','P1','--out',str(plan)]),0)
            rows = synthetic_events(json.loads(plan.read_bytes()))
            events.write_text(''.join(json.dumps(e)+'\n' for e in rows), encoding='utf-8')
            self.assertEqual(latency.main(['evaluate','--stage1','--plan',str(plan),
                                           '--events',str(events),'--out',str(report)]),0)
            result = json.loads(report.read_bytes())
            self.assertEqual((result['stage'],result['deferred_networks']), (1,['N2']))
            self.assertEqual(result['summary']['planned_deliveries'],2400)

    def test_nearest_rank_slowest_recipient_per_message_not_average(self):
        for i in range(5):
            self.receives[3*i + i%3]['visible_ms'] += 754
        r = latency.evaluate(self.plan, self.events)
        self.assertTrue(r['latency_passed'])
        self.assertEqual(len(r['batches'][0]['outliers']), 5)
        self.receives[15]['visible_ms'] += 754
        first = self.check_failure('visible_p95_limit')['batches'][0]
        self.assertEqual(first['slowest_visible_ms']['p95'], 1001)
        self.assertTrue(all(t['visible_ms']['p95'] == 247 for t in first['targets'].values()))

    def test_n2_independent_gate_and_exact_inclusive_limits(self):
        for event in self.receives[1200:1500]:
            event['visible_ms'] += 2753
        first = self.sends[0]
        first['feedback_ms'] = first['click_ms'] + 100
        r = latency.evaluate(self.plan, self.events)
        self.assertTrue(r['latency_passed'])
        self.assertEqual(r['batches'][4]['slowest_visible_ms']['p95'], 3000)
        for e in self.receives[1200:1218]:
            e['visible_ms'] += 1
        self.check_failure('visible_p95_limit')
        first['feedback_ms'] += 1
        self.check_failure('local_feedback_limit')

    def test_timeout_and_failed_attempt_cannot_be_hidden_by_later_success(self):
        for e, kind in zip(self.receives[:2], ['timeout', 'failure']):
            self.events.append(dict(type=kind, run_id=e['run_id'], device=e['device'],
                                    sample_id=e['sample_id']))
        report = self.check_failure('timeout')
        self.assertEqual(report['summary']['failures'], 1)
        self.assertEqual(report['summary']['timeouts'], 1)
        self.assertEqual(report['summary']['measured_deliveries'], 3598)
        self.assertIsNone(report['batches'][0]['slowest_visible_ms']['max'])

    def test_ignored_tail_cannot_be_reported_as_fast(self):
        for event in self.receives[:18]:
            self.events.remove(event)
        first = self.check_failure('missing')['batches'][0]
        self.assertEqual(first['slowest_visible_ms']['failed'], 6)
        self.assertIsNone(first['slowest_visible_ms']['p95'])

    def test_duplicates_and_reused_ids_must_fail(self):
        self.events.append(self.receives[0])
        self.sends[2]['logical_message_id'] = self.sends[1]['logical_message_id']
        self.sends[3]['envelope_ids']['U-W'] = self.sends[4]['envelope_ids']['U-W']
        report = self.check_failure('duplicate_or_misrouted')
        self.assertEqual(sum(x['reason'] == 'reused_id' for x in report['issues']), 4)

    def test_manual_sync_background_bad_direction_body_count_and_binding(self):
        self.receives[0]['sync'] = 'manual'
        self.receives[1]['foreground'] = False
        self.receives[2]['direction'] = 'outgoing'
        self.receives[3]['body_sha256'] = '0' * 64
        self.receives[4]['visible_count'] = 2
        self.receives[5]['envelope_id'] = self.receives[4]['envelope_id']
        self.receives[6]['logical_message_id'] = 'wrong'
        issues = self.check_failure('forced_sync')['issues']
        self.assertEqual([x['reason'] for x in issues],
                         ['forced_sync', 'background', 'misrouted', 'body_or_count',
                          'body_or_count', 'misrouted', 'misrouted'])

    def test_bad_order_or_invalid_probes(self):
        self.sends[0]['queued_ms'] = self.sends[0]['click_ms'] - 1
        self.receives[3]['ack_ms'] = self.receives[3]['stored_ms'] - 1
        self.receives[4]['stored_ms'] -= 500
        self.receives[5]['clock_id'] = 'unknown'
        self.receives[6]['visible_ms'] += 61_000
        result = self.check_failure('send_order')
        self.assertTrue({'receive_order', 'unproven_order_or_clock_skew', 'missing_probe',
                         'stale_probe'} <= {x['reason'] for x in result['issues']})

    def test_suspicious_probe_offset_jump(self):
        self.events[0]['device_ms'] += 2000
        with self.assertRaisesRegex(ValueError, 'inconsistent'):
            latency.evaluate(self.plan, self.events)

    def test_backlog_must_be_complete_and_fully_stored_in_ten_seconds(self):
        event = next(e for e in self.receives[2400:] if e['device'] == 'V-W')
        for key in ('stored_ms', 'visible_ms', 'ack_ms'):
            event[key] += 9000
        self.check_failure('recovery_limit')
        self.recoveries[0]['pending_envelope_ids'].pop()
        self.check_failure('backlog_mismatch')
        self.recoveries[0]['offline_ms'] += 1
        self.check_failure('missing_or_short_outage')

    def test_missing_reconnect_or_receiving_before_restore(self):
        self.events.remove(self.recoveries[1])
        self.recoveries[0]['online_ms'] += 5000
        r = self.check_failure('missing_or_short_outage')
        self.assertIn('received_before_reconnect', {x['reason'] for x in r['issues']})

    def test_untrusted_input_rejected(self):
        for changes in (dict(foreground=1), dict(click_ms=True), dict(visible_count=1.0),
                        dict(unknown_key='unexpected'), dict(run_id='OTHER'),
                        dict(sample_id='unplanned'), dict(envelope_ids={})):
            with self.subTest(fields=changes), self.assertRaises(ValueError):
                latency.evaluate(self.plan, [dict(self.sends[0], **changes)])
        self.plan['batches'].pop()
        with self.assertRaises(ValueError):
            latency.evaluate(self.plan, [])
        self.plan = latency.make_plan('TEST-01')
        self.plan['p95_ms']['N1'] += 1
        with self.assertRaises(ValueError):
            latency.evaluate(self.plan, [])

    def test_cli_multiple_jsonl_inputs_exit_codes_content_hashes_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            root = Path(tmp)
            plan = root / 'plan.json'
            self.assertEqual(latency.main(['plan', '--run-id', 'TEST-01', '--out', str(plan)]), 0)
            args = ['evaluate', '--plan', str(plan)]
            for i in range(2):
                log = root / f'events-{i}.jsonl'
                log.write_text(''.join(json.dumps(e) + '\n' for e in self.events[i::2]),
                               encoding='utf-8-sig')
                args.extend(['--events', str(log)])
            report = root / 'pass.json'
            self.assertEqual(latency.main(args + ['--out', str(report)]), 0)
            self.assertEqual(latency.main(args + ['--out', str(report)]), 2)
            result = json.loads(report.read_bytes())
            self.assertEqual(result['event_files_sha256'][-1], latency.digest(log.read_bytes()))
            self.assertEqual(result['plan_sha256'], latency.digest(plan.read_bytes()))
            log.write_text('', encoding='utf-8')
            self.assertEqual(latency.main(args + ['--out', str(root/'fail.json')]), 1)
            log.write_text('{"device":"U-A","device":"V-A"}\n', encoding='utf-8')
            self.assertEqual(latency.main(args + ['--out', str(root/'invalid.json')]), 2)
            self.assertFalse((root/'invalid.json').exists())


if __name__ == '__main__':
    unittest.main()
