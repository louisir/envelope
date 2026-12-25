"""Synthetic four-device audits only. No hardware, native library or network."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_live_offline as offline
from test_acceptance_live_archive import record, snapshot


class RecoveryPhases(unittest.TestCase):
    def test_real_store_order_separate_from_click_order_and_retries(self):
        rows = [[dict(type='stored', mono_session='a'*32, sync_begin_ms=2020,
                      stored_mono_ms=500+i, stored_ms=2040+i)] for i in reversed(range(100))]
        result = offline.phone_recovery_phases(rows, 1000, 20)
        self.assertEqual(result['restore_to_first_storing_sync_ms'], 1000)
        self.assertEqual(result['sync_to_last_store_ms'], 119)
        self.assertEqual(result['sync_to_first_store_ms'], 20)
        self.assertEqual(result['first_to_last_store_mono_ms'], 99)
        self.assertEqual(result['store_bearing_syncs'], 1)
        self.assertFalse(offline.phone_recovery_phases(rows[:-1], 1000, 20)['complete'])
        rows[-1][0]['sync_begin_ms'] = 1019
        other = offline.phone_recovery_phases(rows, 1000, 20)
        self.assertTrue(other['in_flight_at_restore'])
        self.assertEqual(other['restore_to_first_storing_sync_ms'], -1)
        self.assertEqual(other['store_bearing_syncs'], 2)
        for change in (dict(sync_begin_ms=3000), dict(mono_session='b'*32), dict(stored_ms=None),
                       dict(stored_mono_ms=500)):
            altered = copy.deepcopy(rows)
            altered[0][0].update(change)
            self.assertFalse(offline.phone_recovery_phases(altered, 1000, 20)['complete'])
        rows[0].append(rows[0][0])
        self.assertFalse(offline.phone_recovery_phases(rows, 1000, 20)['complete'])


class OfflinePath(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.batch = Path(tmp.name)/'batch-SYN'
        self.batch.mkdir()
        self.out = self.batch.parent/'stats.json'

    def write(self, name, data):
        (self.batch/(name+'.json')).write_text(json.dumps(data), encoding='utf8')

    def fixture(self, target='U-A'):
        self.target = target
        self.plan = {f'LABSYN-{i:03d}-U-W': 'U-W' for i in range(100)}
        self.write('plan', dict(samples=self.plan, build='windows-live-v22',
                                apk_sha256='a'*64, hashes={k: 'b'*64 for k in offline.archive.BUILDS}))
        self.start = 1_800_000_000_000
        self.restore = self.start + 1_800_000
        self.outage = dict(offline=target, offline_ms=self.start, online_ms=self.restore,
                           offline_mono_ms=20_000, online_mono_ms=1_820_000, elapsed_ms=1_800_000,
                           pending_checked_ms=self.restore-4, denied=25, ignored='private')
        self.write('outage', self.outage)
        self.offsets = {'U-W': 0, 'U-A': 40, 'V-W': 7, 'V-A': -7}
        self.write('clocks', {d: dict(offset=o, min_rtt=0, probes=[[0, o]]*7)
                              for d, o in self.offsets.items()})
        self.probe = {d: dict(mono_session='e'*32, host_send_ms=1_819_996,
                             host_receive_ms=1_820_006, device_ms=600_000) for d in offline.ALL}
        self.write('mono-probe-0000', self.probe)
        base = {str(uuid4()): record('V-W', 'U-W', True)}
        self.before = dict(snapshot(base), observed_at_ms=self.start-5)
        self.write('before', self.before)
        initial, final = dict(base), dict(base)
        self.events = {d: [] for d in offline.ALL}
        self.pending = []
        for i, marker in enumerate(self.plan, 1):
            click = self.start + i*2000
            common = dict(text=marker, logical_message_id=f'private-{i}')
            ids = {d: str(uuid4()) for d in offline.ALL if d != 'U-W'}
            self.events['U-W'].append(dict(common, type='send', click_ms=click, feedback_ms=click+5,
                                           queued_ms=click+25, envelope_ids=ids))
            for d, eid in ids.items():
                initial[eid] = record('U-W', d, d != target)
                final[eid] = record('U-W', d, True)
                t = self.offsets[d] + (self.restore+i*90 if d == target else click+200)
                event = dict(common, envelope_id=eid, direction='outgoing' if d[0] == 'U' else 'incoming',
                             stored_ms=t, mono_session='e'*32, stored_mono_ms=600_000+i*90)
                if d == target:
                    initial[eid]['sha256'] = 'f'*64
                    self.pending.append(eid)
                if d in offline.archive.PHONES:
                    self.events[d].append(dict(event, type='stored'))
                    self.events[d].append(dict(event, type='ack', ack_ms=t+31))
                    if d == target and i <= 30:
                        continue
                self.events[d].append(dict(event, type='visible', visible_ms=t+21))
                self.events[d].append(dict(event, type='receive', visible_ms=t+21, ack_ms=t+31))
        self.snapshot = dict(snapshot(initial, self.batch/'before.json', 300), observed_at_ms=self.restore-10)
        self.after = dict(snapshot(final, self.batch/'before.json', 300), observed_at_ms=self.restore+12_000)
        for snap in (self.snapshot, self.after):
            for node in snap['replicas'].values():
                node['binding_set_sha256'] = 'a'*64
        self.write('pending', self.snapshot)
        self.report()

    def report(self):
        self.write('after', self.after)
        self.write('events', self.events)
        data = offline.summarize(self.events, self.plan, self.after, self.offsets)
        self.write('report', dict(data,
                   events_sha256=hashlib.sha256((self.batch/'events.json').read_bytes()).hexdigest(),
                   replica_audit_sha256=hashlib.sha256((self.batch/'after.json').read_bytes()).hexdigest()))

    def test_outage_v28_requires_relay_and_matching_native_library(self):
        self.fixture()
        plan = json.loads((self.batch/'plan.json').read_bytes())
        plan['build'] = 'windows-live-v28'
        self.write('plan', plan)
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)
        plan['hashes']['Envelope.Windows.LabRelay.dll'] = 'e'*64
        self.write('plan', plan)
        self.assertEqual(offline.analyze(self.batch)['build_hashes'], plan['hashes'])
        plan['hashes']['envelope_ffi.dll'] = 'd'*64
        self.write('plan', plan)
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)

    def test_single_target_recovery_and_missing_tiles(self):
        self.fixture()
        result = offline.analyze(self.batch)
        self.assertFalse(result['formal_case_passed'])
        self.assertFalse(result['relay']['rejections_verified'])
        self.assertIn('n3-rejects.jsonl', result['relay']['missing'])
        self.assertEqual(result['pending'], dict(pending=100, verified=200, digest=hashlib.sha256(
            json.dumps(sorted(self.pending), separators=(',', ':')).encode()).hexdigest()))
        self.assertEqual(300, result['verified'])
        self.assertEqual(9000, result['recovery']['last_store_ms'])
        self.assertEqual(100, result['recovery']['within_10s'])
        self.assertTrue(result['duration_sufficient'])
        self.assertEqual(9008, result['monotonic']['last_store_upper_ms'])
        self.assertEqual(100, result['monotonic']['deadlines']['within_10s'])
        self.assertEqual(8558, result['monotonic']['upper']['p95_ms'])
        self.assertEqual(8994, result['monotonic']['lower']['max_ms'])
        target = result['by_target']['U-A']
        self.assertEqual(30, target['visible_ms']['missing'])
        self.assertIsNone(target['visible_ms']['p95_ms'])
        self.assertEqual(9031, target['ack_ms']['max_ms'])
        self.assertEqual(221, result['by_target']['V-A']['visible_ms']['median_ms'])
        self.assertEqual(231, result['by_target']['V-W']['ack_ms']['max_ms'])
        args = ['--batch', str(self.batch), '--out', str(self.out)]
        self.assertEqual(0, offline.main(args))
        data = self.out.read_text(encoding='utf8')
        for token in ('LABSYN', 'private', self.pending[0], 'e'*32):
            self.assertNotIn(token, data)
        self.assertEqual(2, offline.main(args))
        self.assertEqual(data, self.out.read_text(encoding='utf8'))
        self.assertEqual(2, offline.main([*args[:-1], str(self.batch/'nested.json')]))

    def test_foreground_samples_include_read_after_quiet_interval(self):
        self.fixture()
        self.write('outage', dict(self.outage, foreground_checks=61, max_check_gap_ms=30000))
        stamps = list(range(19000, 1820000, 30000)) + [1852001]
        view = dict(offline=self.target, checks_mono_ms=stamps)
        self.write('foreground', view)
        report = offline.analyze(self.batch)
        self.assertEqual(32001, report['relay']['post_restore_check_ms'])
        self.assertEqual(33001, report['relay']['max_sample_gap_ms'])
        self.assertIn('foreground.json', report['input_sha256'])
        for change in (dict(offline='V-A'), dict(checks_mono_ms=stamps[1:]),
                       dict(checks_mono_ms=stamps[:-1]+[1851999]),
                       dict(checks_mono_ms=stamps[:1]+stamps)):
            self.write('foreground', view | change)
            with self.assertRaises(ValueError):
                offline.analyze(self.batch)

    def test_deadlines_keep_intervals_crossing_restore_or_deadline_uncertain(self):
        got = offline._deadlines([0, 9999, 10000, 10001, -1, -3, None],
                                 [0, 10000, 10001, 10002, 0, -2, None])
        self.assertEqual(got, dict(within_10s=2, beyond_10s=1, ambiguous_or_early=3, missing=1))

    def test_windows_and_stale_monotonic_probe(self):
        self.fixture('V-W')
        result = offline.analyze(self.batch)
        self.assertEqual(0, result['by_target']['V-W']['visible_ms']['missing'])
        self.assertEqual(9000, result['recovery']['last_store_ms'])
        self.probe['V-W']['device_ms'] += 120_000
        self.write('mono-probe-0000', self.probe)
        result = offline.analyze(self.batch)
        self.assertEqual(100, result['monotonic']['upper']['missing'])
        self.assertIsNone(result['monotonic']['last_store_upper_ms'])
        self.assertEqual(9000, result['recovery']['last_store_ms'])

    def test_pending_is_exact_replica_set(self):
        self.fixture()
        verify = offline.verify_pending
        self.assertEqual(100, verify(self.before, self.snapshot, {'samples': self.plan}, 'U-A')['pending'])
        for target in ('U-W', 'V-W', 'V-A'):
            with self.assertRaises(ValueError):
                verify(self.before, self.snapshot, self.plan, target)
        for change in (lambda s: s['replicas']['S2']['inventory'].pop(self.pending[0]),
                       lambda s: s.update(native_sha256='a'*64),
                       lambda s: s.update(aligned=False),
                       lambda s: s.update(added=s['added'][:-1])):
            data = json.loads(json.dumps(self.snapshot))
            change(data)
            with self.assertRaises(ValueError):
                verify(self.before, data, self.plan, 'U-A')
        for field, value in (('sender', 'V-W'), ('recipient', 'V-W'), ('state', 'deferred')):
            rows = copy.deepcopy(self.snapshot['replicas']['S1']['inventory'])
            rows[self.pending[0]][field] = value
            with self.assertRaises(ValueError):
                verify(self.before, snapshot(rows, self.batch/'before.json', 300), self.plan, 'U-A')

    def test_binding_digest_is_all_or_none_in_legacy_evidence(self):
        self.fixture()
        self.assertIs(offline.analyze(self.batch)['binding_digest_matched'], True)
        del self.snapshot['replicas']['S2']['binding_set_sha256']
        self.write('pending', self.snapshot)
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)
        for audit in (self.snapshot, self.after):
            for node in audit['replicas'].values():
                node.pop('binding_set_sha256', None)
        self.write('pending', self.snapshot)
        self.report()
        legacy = offline.analyze(self.batch)
        self.assertIsNone(legacy['binding_digest_matched'])
        self.assertEqual(300, legacy['verified'])
        self.assertFalse(legacy['formal_case_passed'])

    def test_rebinding_and_wrong_direction_rejected(self):
        self.fixture()
        self.after['replicas']['S1']['binding_set_sha256'] = 'd'*64
        self.report()
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)
        self.fixture()
        for node in self.after['replicas'].values():
            node['binding_set_sha256'] = 'd'*64
        self.report()
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)
        self.fixture()
        self.after['replicas']['S1']['inventory'][self.pending[1]]['sha256'] = 'f'*64
        self.report()
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)
        self.fixture()
        self.events['U-A'][0]['direction'] = 'incoming'
        self.report()
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)

    def test_duplicate_and_missing_observations_never_filled(self):
        self.fixture()
        self.events['U-A'].append(self.events['U-A'][0])
        self.events['U-A'].pop(3)
        self.report()
        result = offline.analyze(self.batch)
        self.assertEqual(1, result['by_target']['U-A']['duplicates'])
        self.assertEqual(2, result['by_target']['U-A']['ack_ms']['missing'])
        self.assertIsNone(result['recovery']['last_store_ms'])
        self.assertIsNone(result['monotonic']['last_store_upper_ms'])

    def test_projection_is_independent_of_render_and_requires_same_session(self):
        self.fixture()
        lid = 'd'*32
        for events in self.events.values():
            for event in events:
                if event['logical_message_id'] == 'private-1':
                    event['logical_message_id'] = lid
        self.report()
        row = dict(type='ui_source', direction='outgoing', logical_message_id=lid,
                   mono_session='e'*32, envelope_id=self.pending[0],
                   ui_source_ms=self.restore+95+self.offsets['U-A'], ui_source_mono_ms=600095)
        raw = json.dumps(row).encode() + b'\n'
        self.write('ui-source', offline.collect_projection(raw, 'U-A'))
        report = offline.analyze(self.batch)
        result = report['by_target']['U-A']
        self.assertEqual(30, result['visible_ms']['missing'])
        source = result['list_projection']
        self.assertEqual(99, source['from_restore_ms']['missing'])
        self.assertEqual(95, source['from_restore_ms']['median_ms'])
        self.assertEqual(5, source['from_store_mono_ms']['median_ms'])
        self.assertIsNone(source['from_restore_ms']['p95_ms'])
        self.assertEqual(103, source['monotonic_upper_ms']['max_ms'])
        for bad in (raw*2, raw[:-1], json.dumps(row | dict(text='private')).encode()+b'\n'):
            with self.assertRaises(ValueError):
                offline.collect_projection(bad, 'U-A')
        for change in (dict(mono_session='0'*32), dict(ui_source_mono_ms=600089),
                       dict(direction='incoming'), dict(logical_message_id='1'*32)):
            self.write('ui-source', dict(offline='U-A', rows=[row | change]))
            with self.assertRaises(ValueError):
                offline.analyze(self.batch)

    def test_late_arrivals_can_fall_outside_the_initial_page(self):
        sent = {i: 100+i for i in range(100)}
        stored = {i: 1000-i for i in sent}
        observed = set(range(50, 100))
        report = offline.projection_order(sent, sent, stored, observed, {70, 80, 90}, 50)
        self.assertEqual(50, report['missing_with_at_least_one_newer_page'])
        self.assertEqual(50, report['minimum_newer_already_stored'])
        self.assertEqual(50, report['latest_projected'])
        self.assertEqual(3, report['rendered'])
        stored[49] = stored[50]  # a tie does not prove 50 strictly newer commits
        tied = offline.projection_order(sent, sent, stored, observed, {49}, 50)
        self.assertEqual(49, tied['missing_with_at_least_one_newer_page'])
        self.assertEqual(1, tied['rendered_without_projection'])
        complete = offline.projection_order(sent, sent, stored, set(sent), set(), 50)
        self.assertEqual(0, complete['missing'])
        self.assertIsNone(complete['minimum_newer_already_stored'])
        with self.assertRaises(ValueError):
            offline.projection_order(sent, sent | {0: sent[1]}, stored, observed, set(), 50)
        with self.assertRaises(ValueError):
            offline.projection_order(sent, sent, stored, observed | {101}, set(), 50)

    def test_short_outage_and_tampered_report(self):
        self.fixture()
        self.outage.update(elapsed_ms=1_799_999, offline_mono_ms=20_001)
        self.write('outage', self.outage)
        self.assertFalse(offline.analyze(self.batch)['duration_sufficient'])
        self.write('report', {'fake': True})
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)

    def test_relay_ack_reject_counters_session_and_pending_proof(self):
        self.fixture()
        proof = offline.verify_pending(self.before, self.snapshot, self.plan, self.target)
        self.write('pending-verified', proof)
        self.write('outage', dict(self.outage, denied=3, foreground_checks=62, max_check_gap_ms=32_000))

        def event(action, stamp, a, b):
            return dict(session_id='c'*32, action=action, mono_ms=stamp, wall_ms=self.start+stamp-20_000,
                        aborted=int(action != 'ready'), rejected=a+b, rejected_38443=a, rejected_38444=b)

        self.write('n3-ready', event('ready', 0, 0, 0))
        self.write('n3-cut-ack', event('cut', 20_000, 1, 0))
        self.write('n3-resume-ack', event('resume', 1_820_000, 2, 1))
        rows = [dict(event('reject', stamp, a, b), port=port) for stamp, a, b, port in
                [(19_999, 1, 0, 38443), (20_500, 1, 1, 38444), (1_819_999, 2, 1, 38443)]]
        log = self.batch/'n3-rejects.jsonl'

        def write_log(records):
            log.write_bytes(b''.join(json.dumps(row).encode()+b'\n' for row in records))

        for change in (dict(session_id='a'*32), dict(port=38443), dict(rejected=5),
                       dict(mono_ms=0), dict(mono_ms=1_820_001), dict(aborted=2)):
            write_log([rows[0], rows[1] | change, rows[2]])
            with self.assertRaises(ValueError):
                offline.analyze(self.batch)
        write_log(rows[:-1])
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)
        write_log(rows)
        result = offline.analyze(self.batch)
        self.assertTrue(result['relay']['rejections_verified'])
        self.assertEqual(2, result['relay']['rejected_after_cut'])
        self.assertEqual(2, result['relay']['rejected_38443'])
        self.assertEqual(1, result['relay']['rejected_38444'])
        self.assertEqual(62, result['relay']['foreground_checks'])
        self.assertIn('n3-rejects.jsonl', result['input_sha256'])
        self.write('pending-verified', dict(proof, digest='e'*64))
        with self.assertRaises(ValueError):
            offline.analyze(self.batch)
