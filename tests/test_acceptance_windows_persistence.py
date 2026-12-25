"""Synthetic mixed-batch snapshots, no devices, process launches or real stores."""
import json
from pathlib import Path
import sys
import unittest
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import test_acceptance_mixed_backlog as synthetic
from scripts.stage1 import windows_persistence as evidence


class WindowsPersistence(unittest.TestCase):
    def prepare(self, case='MD-18', target='U-W', visible=100, hundredth=9996):
        f = self.f = synthetic.MixedBacklog()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.fixture(case, target)
        self.target = target
        self.launch, self.ready, self.inspect, self.probe = evidence.files(target)[-4:]
        plan = self.read('plan.json')
        plan['build'] = 'windows-live-v29'  # synthetic future build, never a deployment claim
        f.write('plan.json', plan)
        session, previous = uuid4().hex, uuid4().hex
        f.write(self.launch, dict(host_mono_ms=150000, previous_pid=11, previous_mono_session=previous))
        f.write(self.ready, dict(ok=True, device_key_id=f.keys[target], pid=12, surface='wpf_offscreen',
                                 local_n3=False, session_id=session, mono_session=session))
        f.write(self.probe, dict(host_send_ms=162500, host_receive_ms=162502,
                                 mono_session=session, device_ms=12500))
        events = self.read('events.json')
        new = [r for r in events[target] if r['text'] in plan['samples'] and r['type'] == 'receive']
        events[target] = self.read('pending-events.json')[target]
        rows = [dict(events[target][0], preexisting=True, ack_replicated=True, persistence=None)]
        del rows[0]['type']
        for i, event in enumerate(new):
            tick = 1000 + i if i < 99 else hundredth if i == 99 else 11000
            saved = dict(mono_session=session, stored_mono_ms=tick, ack_mono_ms=tick+4,
                         stored_ms=500000+tick, ack_ms=500004+tick)
            row = dict(event, preexisting=False, persistence=saved, ack_replicated=True)
            del row['type']
            rows.append(row)
            if i >= len(new)-visible:
                receipt = dict(event, **saved, session_id=session, surface='wpf_offscreen',
                               visible_ms=500020+tick, visible_mono_ms=tick+20)
                events[target].extend([dict(receipt, type='visible'), receipt])
        # No reliance on the order of list rendering, session ACKs or snapshot rows.
        rows.reverse()
        f.write('events.json', events)
        f.write(self.inspect, dict(ok=True, session_id=session, message_count=len(rows),
                                   preexisting_count=1, duplicate_envelopes=0, duplicate_logical_messages=0,
                                   messages=rows))

    def read(self, name):
        return json.loads((self.f.batch / name).read_bytes())

    def analyze(self):
        return evidence.analyze(self.f.batch, self.f.case, self.target,
                                expected_sha256=self.f.pins, device_keys=self.f.keys)

    def reject(self, name, mutate):
        f = self.f
        original = self.read(name)
        changed = self.read(name)
        mutate(changed)
        f.write(name, changed)  # Also reject bad data when a fresh digest is supplied.
        try:
            with self.assertRaisesRegex(ValueError, '^invalid Windows persistence evidence$'):
                self.analyze()
        finally:
            f.write(name, original)

    def test_both_roles_cases_partial_and_no_rendering(self):
        for case, count, incoming, mirrors in [('MD-15', 220, 110, 110), ('MD-18', 120, 100, 20)]:
            for target, visible in [('U-W', 100), ('V-W', 0)]:
                with self.subTest(case=case, target=target):
                    self.prepare(case, target, visible)
                    before = {p.name: p.read_bytes() for p in self.f.batch.iterdir()}
                    report = self.analyze()
                    self.assertEqual(before, {p.name: p.read_bytes() for p in self.f.batch.iterdir()})
                    self.assertEqual((report['stored'], report['confirmed']), (count, count))
                    self.assertEqual((report['incoming'], report['mirrors']), (incoming, mirrors))
                    self.assertEqual(report['target_visible_events'], visible)
                    self.assertEqual(report['target_missing_visible'], count-visible)
                    self.assertEqual(report['first_100_last_upper_ms'], 10000)
                    self.assertTrue(report['first_100_within_10s'])
                    self.assertEqual(report['upper_ms']['max_ms'], 11004)
                    self.assertFalse(report['formal_case_passed'])
                    self.assertFalse(report['deployment_verified'])
                    self.assertFalse(report['signatures_reverified'])
                    for private in [*self.f.keys.values(), 'LABMIX', self.read(self.ready)['session_id']]:
                        self.assertNotIn(private, json.dumps(report))

    def test_late_hundredth_and_receive_without_visible(self):
        self.prepare(visible=1, hundredth=9997)
        events = self.read('events.json')
        events[self.target].pop(-2)
        self.f.write('events.json', events)
        report = self.analyze()
        self.assertEqual(report['target_visible_events'], 0)
        self.assertFalse(report['first_100_within_10s'])
        self.assertEqual(report['first_100_last_upper_ms'], 10001)

    def test_incomplete_or_restarted_inspection(self):
        self.prepare()
        for key, value in [('ok', 1), ('message_count', 120), ('preexisting_count', True),
                           ('duplicate_envelopes', False), ('duplicate_logical_messages', 1),
                           ('session_id', uuid4().hex)]:
            self.reject(self.inspect, lambda d: d.update({key: value}))
        self.reject(self.inspect, lambda d: d['messages'].pop())
        self.reject(self.inspect, lambda d: d['messages'][0].pop('persistence'))
        self.reject(self.inspect, lambda d: d['messages'][0].update(d['messages'][1]))
        self.reject(self.inspect, lambda d: d['messages'][-1].update(persistence=d['messages'][0]['persistence']))
        for key, value in [('ack_replicated', 1), ('preexisting', True), ('persistence', None),
                           ('direction', 'outgoing'), ('logical_message_id', uuid4().hex),
                           ('envelope_id', str(uuid4())), ('text', 'LABOTHER-001-U-W')]:
            self.reject(self.inspect, lambda d: d['messages'][0].update({key: value}))

    def test_identity_session_and_clock(self):
        self.prepare(visible=0)
        for key, value in [('pid', 11), ('local_n3', True), ('device_key_id', self.f.keys['V-W']),
                           ('surface', 'unknown'), ('mono_session', uuid4().hex)]:
            self.reject(self.ready, lambda d: d.update({key: value}))
        self.reject(self.launch, lambda d: d.update(previous_mono_session=self.read(self.ready)['mono_session']))
        self.reject(self.launch, lambda d: d.update(host_mono_ms=151000))
        for key, value in [('mono_session', uuid4().hex), ('device_ms', 11000), ('device_ms', 73000),
                           ('host_receive_ms', 162499)]:
            self.reject(self.probe, lambda d: d.update({key: value}))
        for key, value in [('mono_session', uuid4().hex), ('ack_mono_ms', None), ('ack_mono_ms', 10999),
                           ('ack_ms', True), ('stored_mono_ms', False), ('stored_ms', None)]:
            self.reject(self.inspect, lambda d: d['messages'][0]['persistence'].update({key: value}))

    def test_historical_send_and_verified_delta_bound_to_snapshot(self):
        self.prepare()
        self.reject('pending-events.json', lambda d: next(r for r in d['V-W'] if r['type'] == 'send')
                    .update(envelope_ids={}))
        self.reject('events.json', lambda d: d['V-W'][0].update(extra=True))
        self.reject('after.json', lambda d: d.update(observed_deliveries_verified=False))
        self.reject('after.json', lambda d: d['replicas']['S1'].update(verified_delivered=0))
        self.reject('after.json', lambda d: d['replicas']['S2'].update(binding_set_sha256='f'*64))
        self.reject('after.json', lambda d: d.update(baseline_sha256='1'*64))
        eid = self.read(self.inspect)['messages'][0]['envelope_id']
        prior = self.read('pending.json')['replicas']['S1']['inventory'][eid]['sha256']
        self.reject('after.json', lambda d: [n['inventory'][eid].update(sha256=prior)
                                             for n in d['replicas'].values()])
        # Swapping two real IDs in the store cannot turn one delivery into another.
        self.reject(self.inspect, lambda d: d['messages'][0].update(envelope_id=d['messages'][1]['envelope_id']))

    def test_rendering_and_receipt_binding(self):
        self.prepare()
        for key, value in [('stored_mono_ms', 100), ('ack_mono_ms', 100), ('session_id', uuid4().hex),
                           ('visible_mono_ms', 12000), ('surface', 'other'), ('direction', 'outgoing')]:
            self.reject('events.json', lambda d: d[self.target][-1].update({key: value}))
        self.reject('events.json', lambda d: d[self.target].append(d[self.target][-1]))
        self.reject('events.json', lambda d: d[self.target][-1].update(type='send'))

    def test_pins_are_required_and_read_only(self):
        self.prepare()
        self.assertEqual(set(self.f.pins), set(evidence.files('U-W')))
        for name in evidence.files(self.target):
            digest = self.f.pins.pop(name)
            with self.assertRaises(ValueError):
                self.analyze()
            self.f.pins[name] = digest
        path = self.f.batch / self.inspect
        modified = path.read_bytes() + b' '
        path.write_bytes(modified)
        with self.assertRaises(ValueError):
            self.analyze()
        self.assertEqual(path.read_bytes(), modified)


if __name__ == '__main__':
    unittest.main()
