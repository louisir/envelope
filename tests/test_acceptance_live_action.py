"""Synthetic wall clocks, events and signed-verdict fixtures only."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_live_action as action
from test_acceptance_live_archive import record, snapshot


class ActionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.batch = Path(tmp.name)/'batch-SYN'
        self.batch.mkdir()
        self.out = self.batch.parent/'stats.json'

    def write(self, name, data):
        (self.batch/(name+'.json')).write_text(json.dumps(data), encoding='utf8')

    def read(self, name):
        return json.loads((self.batch/(name+'.json')).read_bytes())

    def fixture(self, offline=None, omit_first=False):
        roles = action.archive.ALL
        senders = (action.SENDER[offline],) if offline else roles
        self.plan = {f'LABSYN-{i:03d}-{d}': d for i in range(100) for d in senders}
        self.write('plan', dict(samples=self.plan, build='windows-live-v22',
                   apk_sha256='a'*64, hashes={k: 'b'*64 for k in action.archive.BUILDS}))
        self.offsets = {'U-W': 0, 'V-W': 37, 'U-A': 85, 'V-A': -210}
        self.write('clocks', {d: dict(min_rtt=0, offset=t, probes=[[0, t]]*7)
                              for d, t in self.offsets.items()})
        start = 1_800_000_000_000
        restore = start + 1_800_000
        self.write('before', dict(snapshot({}), observed_at_ms=start-100))
        self.events = {d: [] for d in roles}
        self.sent, self.observed = {}, {}
        pending, final = {}, {}
        for n, (marker, src) in enumerate(self.plan.items()):
            i = n//len(senders)
            if omit_first and src == 'U-A' and not i:
                continue
            click = start + 2000*(n+1)
            wait = 500-i if i < 2 else i+1
            local = click + self.offsets[src]
            common = dict(text=marker, logical_message_id=f'private-{n}')
            ids = {d: str(UUID(int=4*n+j+1)) for j, d in enumerate(roles) if d != src}
            event = dict(common, type='send', envelope_ids=ids, click_ms=local, feedback_ms=local+7,
                         action_ms=local+wait, lookup_ms=local+wait+10,
                         sealed_ms=local+wait+30, queued_ms=local+wait+80)
            self.sent[src, i] = event
            self.events[src].append(event)
            for d, eid in ids.items():
                pending[eid] = record(src, d, d != offline)
                final[eid] = record(src, d, True)
                elapsed = {0: 1100, 1: 1050, 2: 1000}.get(i, wait+80+200-i)
                if d == offline:
                    pending[eid]['sha256'] = 'f'*64
                    elapsed = restore-click+500
                t = click+elapsed+self.offsets[d]
                item = dict(common, type='receive', envelope_id=eid, stored_ms=t-1,
                            direction='outgoing' if d[0] == src[0] else 'incoming',
                            visible_ms=t, ack_ms=t+12)
                self.events[d].append(item)
                self.observed[src, i, d] = item
        if offline:
            self.write('outage', dict(offline=offline, offline_ms=start, online_ms=restore,
                       offline_mono_ms=200, online_mono_ms=1800200, elapsed_ms=1800000,
                       pending_checked_ms=restore-10, denied=5))
            self.write('pending', dict(snapshot(pending, self.batch/'before.json', 300),
                                       observed_at_ms=restore-100))
        self.write('after', dict(snapshot(final, self.batch/'before.json', 3*len(self.plan)),
                                 observed_at_ms=restore+20000))
        self.report()

    def report(self):
        self.write('events', self.events)
        raw = self.batch/'events.json'
        after = self.batch/'after.json'
        result = action.summarize(self.events, self.plan, self.read('after'), self.offsets)
        self.write('report', dict(result, events_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                   replica_audit_sha256=hashlib.sha256(after.read_bytes()).hexdigest()))

    def test_v28_lan_requires_relay_hash(self):
        self.fixture()
        plan = dict(self.read('plan'), build='windows-live-v28')
        self.write('plan', plan)
        with self.assertRaises(ValueError):
            action.analyze(self.batch, 'V-A')
        plan['hashes']['Envelope.Windows.LabRelay.dll'] = 'e'*64
        self.write('plan', plan)
        self.assertEqual(action.analyze(self.batch, 'V-A')['verified'], 300)

    def test_lan_both_sources_groups_boundary_and_paired_subtraction(self):
        self.fixture()
        for device in action.archive.PHONES:
            result = action.analyze(self.batch, device)
            self.assertFalse(result['formal_case_passed'])
            self.assertEqual((result['samples'], result['missing_sends'], result['verified']), (100, 0, 300))
            self.assertEqual(result['offsets_ms'], self.offsets)
            self.assertEqual([(g['first_index'], g['last_index']) for g in result['groups']],
                             [(0, 24), (25, 49), (50, 74), (75, 99)])
            self.assertEqual(result['groups'][0]['click_to_action_ms']['p95_ms'], 499)
            self.assertEqual(result['groups'][1]['click_to_action_ms']['median_ms'], 38)
            overall = result['overall']
            self.assertEqual(overall['over_1s'], 2)
            self.assertEqual(overall['over_1s_action_ge_500ms'], 1)
            self.assertEqual(overall['click_to_action_ms'],
                             dict(n=100, missing=0, median_ms=52.5, p95_ms=97, max_ms=500))
            for key, expected in zip(action.SEGMENTS[1:], (10, 20, 50)):
                self.assertEqual(overall[key]['max_ms'], expected)
            self.assertEqual(overall['visible_ms']['median_ms'], 281)
            self.assertEqual(overall['visible_minus_queue_ms'],
                             dict(n=100, missing=0, median_ms=150.5, p95_ms=195, max_ms=917))
            self.assertEqual(set(overall['by_target']), set(action.archive.ALL) - {device})

    def test_offline_bound_to_actual_pending_role_never_a_latency_threshold(self):
        for offline in ('V-W', 'U-W'):
            device = action.SENDER[offline]
            self.fixture(offline)
            row = self.observed[device, 99, 'V-A' if device == 'U-A' else 'U-A']
            row['visible_ms'] += 2_000_000
            self.report()
            result = action.analyze(self.batch, device)
            self.assertEqual(result['offline'], offline)
            self.assertEqual(result['verified'], 300)
            self.assertIn('pending.json', result['input_sha256'])
            self.assertIn('outage.json', result['input_sha256'])
            self.assertEqual(set(result['online_targets']), set(action.archive.ALL) - {device, offline})
            self.assertNotIn(offline, result['overall']['by_target'])
            self.assertEqual(result['overall']['over_1s'], 3)
            self.assertEqual(result['overall']['visible_ms']['max_ms'], 2_000_281)
            outage = self.read('outage')
            outage['offline'] = 'U-W' if offline == 'V-W' else 'V-W'
            self.write('outage', outage)
            with self.assertRaises(ValueError):
                action.analyze(self.batch, device)

    def test_incomplete_and_reversed_times_are_visible_in_denominators(self):
        self.fixture(omit_first=True)
        self.sent['U-A', 1].pop('action_ms')
        self.sent['U-A', 2]['lookup_ms'] = self.sent['U-A', 2]['click_ms']
        for index in (1, 2):
            self.observed['U-A', index, 'V-W'].pop('visible_ms')
        self.report()
        result = action.analyze(self.batch, 'U-A')
        self.assertEqual((result['missing_sends'], result['verified']), (1, 297))
        overall = result['overall']
        self.assertEqual(overall['reversed_phase_order'], 1)
        self.assertEqual(overall['click_to_action_ms']['missing'], 3)
        self.assertEqual(overall['visible_minus_queue_ms']['missing'], 3)
        self.assertEqual(overall['by_target']['U-W']['visible_ms']['missing'], 1)
        self.assertEqual(overall['over_1s'], 1)
        self.assertEqual(overall['over_1s_unknown'], 2)
        self.assertEqual(overall['over_1s_action_missing'], 1)
        self.assertIsNone(overall['visible_ms']['p95_ms'])
        self.assertIsNone(overall['click_to_action_ms']['p95_ms'])

    def test_hash_clock_plan_replica_and_report_tampering(self):
        self.fixture()
        for name, mutate in (
                ('report', lambda v: v['rows'][2].update(queue_ms=0)),
                ('events', lambda v: v['U-A'][-1].update(private='changed')),
                ('after', lambda v: v.update(ignored='changed')),
                ('before', lambda v: v.update(ignored='changed')),
                ('clocks', lambda v: v['U-A'].update(offset=5, probes=[[0, 5]]*7)),
                ('plan', lambda v: v['samples'].pop('LABSYN-000-U-A')),
                ('plan', lambda v: v['hashes'].update({'envelope_ffi.dll': 'c'*64}))):
            with self.subTest(name=name):
                original = self.read(name)
                data = self.read(name)
                mutate(data)
                self.write(name, data)
                with self.assertRaises(ValueError):
                    action.analyze(self.batch, 'U-A')
                self.write(name, original)

    def test_wrong_role_duplicate_and_boolean_phase_rejected(self):
        self.fixture('U-W')
        with self.assertRaises(ValueError):
            action.analyze(self.batch, 'U-A')
        self.sent['V-A', 0]['action_ms'] = True
        self.report()
        with self.assertRaises(ValueError):
            action.analyze(self.batch, 'V-A')
        self.sent['V-A', 0].pop('action_ms')
        self.events['V-A'].append(self.sent['V-A', 0])
        self.report()
        with self.assertRaises(ValueError):
            action.analyze(self.batch, 'V-A')

    def test_cli_redacted_exclusive_and_outside_batch(self):
        self.fixture('V-W')
        args = ['--batch', str(self.batch), '--device', 'U-A', '--out', str(self.out)]
        self.assertEqual(0, action.main(args))
        output = self.out.read_bytes()
        for token in ('LABSYN', 'private', str(UUID(int=1)), '1800000000000', self.batch.name):
            self.assertNotIn(token.encode(), output)
        self.assertEqual(2, action.main(args))
        self.assertEqual(output, self.out.read_bytes())
        self.assertEqual(2, action.main([*args[:-1], str(self.batch/'nested.json')]))
        self.assertFalse((self.batch/'nested.json').exists())


if __name__ == '__main__':
    unittest.main()
