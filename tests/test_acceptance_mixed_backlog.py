"""Synthetic files only. No native library, device, web, or running fixture."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_replica_audit as replica
from stage1 import mixed_backlog as mixed


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class SyntheticReceiver:
    """Supply a canned verdict solely to exercise the audit JSON schema."""
    @staticmethod
    def call(*, op, result, contact, binding):
        if op != 'verify_result' or contact['key_id'] != binding['recipient_key_id']:
            raise ValueError()
        return result


class MixedBacklog(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.batch = Path(directory.name) / 'live99' / 'batch-MIX'
        self.batch.mkdir(parents=True)
        self.keys = {r: uuid4().hex for r in mixed.ROLES}
        self.pins = {}

    def write(self, name, obj):
        raw = json.dumps(obj, separators=(',', ':')).encode()
        (self.batch / name).write_bytes(raw)
        self.pins[name] = digest(raw)

    def audit(self, phase, rows):
        index = len(rows) + sum(r['terminal'] for r in rows)
        roles = {v: k for k, v in self.keys.items()}
        data = dict(scope=dict(applied_index=str(index)), records=rows, source_sha256='e' * 64)
        nodes = {n: replica.verify(n, data, roles, SyntheticReceiver()) for n in ('S1', 'S2')}
        added = sorted(r['binding']['envelope_id'] for r in rows if (phase == 'before') == r['old'])
        self.write(phase + '.json', dict(
            schema_version=1, replicas=nodes, aligned=True, formal_case_passed=False,
            ready_sha256='a' * 64, native_sha256='b' * 64, baseline_sha256=self.pins.get('before.json'),
            observed_at_ms=10 + index, added=added, removed=[], changed=[], regressions=[],
            expected_count=None if phase == 'before' else 3 * self.count,
            observed_deliveries_verified=phase != 'pending',
            differences=dict(missing_on_s1=[], missing_on_s2=[], mismatch=[])))

    def fixture(self, case='MD-18', target='U-A'):
        self.case, self.target = case, target
        self.pins = {}
        sibling, = (d for d in mixed.ROLES if d != target and d[0] == target[0])
        self.sibling = sibling
        x, y = sorted(d for d in mixed.ROLES if d[0] != target[0])
        quota = {sibling: 110, x: 110} if case == 'MD-15' else {x: 50, y: 50, sibling: 20}
        samples = {f'LABMIX-{i:03d}-{d}': d for i in range(max(quota.values()))
                   for d in quota if i < quota[d]}
        self.count = len(samples)
        hashes = {k: 'b' * 64 for k in mixed.archive.BUILDS | {'Envelope.Windows.LabRelay.dll'}}
        self.write('plan.json', dict(samples=samples, build='windows-live-v28',
                                     apk_sha256='c' * 64, hashes=hashes))
        events, records, late = {d: [] for d in self.keys}, [], []
        sessions = {d: uuid4().hex for d in mixed.ROLES}
        for text, sender in ({'LABprevious': x} | samples).items():
            old = text == 'LABprevious'
            if sender == sibling and text.startswith('LABMIX-100-'):
                sessions[sender] = uuid4().hex
            common = dict(text=text, logical_message_id=uuid4().hex)
            ids = {key: str(uuid4()) for d, key in self.keys.items() if sender != d}
            events[sender].append(dict(common, type='send', envelope_ids=ids, mono_session=sessions[sender],
                                       click_mono_ms=len(records), queued_mono_ms=len(records) + 1))
            for device, key in self.keys.items():
                if device == sender:
                    continue
                eid = ids[key]
                waiting = not old and device == target
                binding = dict(envelope_id=eid, recipient_key_id=key, sender_key_id=self.keys[sender],
                               envelope_sha256='A' * 43, operation_id=eid, not_after='200')
                records.append(dict(old=old, binding=binding, contact=dict(key_id=key),
                                    observed_state='pending' if waiting else 'delivered',
                                    result=None if waiting else dict(outcome='delivered', received_at='100'),
                                    terminal=not waiting))
                direction = 'outgoing' if device[0] == sender[0] else 'incoming'
                kinds = ('stored', 'ack') if device in mixed.archive.PHONES else ('receive',)
                (late if waiting else events[device]).extend(
                    dict(common, type=k, direction=direction, envelope_id=eid) for k in kinds)
        self.audit('before', [r for r in records if r['old']])
        self.audit('pending', records)
        self.write('pending-events.json', events)
        for r in records:
            if not r['terminal']:
                r.update(observed_state='delivered', result=dict(outcome='delivered', received_at='100'),
                         terminal=True)
        events[target].append(dict(late[0], type='visible'))
        events[target].extend(late)
        self.audit('after', records)
        self.write('events.json', events)

    def check(self, pending=False):
        fn = mixed.verify_pending if pending else mixed.analyze
        names = mixed.PENDING_FILES if pending else mixed.FINAL_FILES
        return fn(self.batch, self.case, self.target, device_keys=self.keys,
                  expected_sha256={k: v for k, v in self.pins.items() if k in names})

    def reject(self, name, change, pending=False):
        path = self.batch / name
        original = path.read_bytes()
        data = json.loads(original)
        change(data)
        self.write(name, data)  # Also reject inconsistent evidence with fresh hashes.
        try:
            with self.assertRaisesRegex(ValueError, '^invalid mixed backlog evidence$'):
                self.check(pending)
        finally:
            path.write_bytes(original)
            self.pins[name] = digest(original)

    def test_roles_quotas_recovery_and_redaction(self):
        for target in sorted(mixed.ROLES):
            for case, n in [('MD-15', 220), ('MD-18', 120)]:
                with self.subTest(target=target, case=case):
                    self.fixture(case, target)
                    first = self.check(True)
                    result = self.check()
                    self.assertEqual(first['pending_before'], n)
                    self.assertEqual(first['previously_verified'], 2 * n)
                    self.assertEqual(first['pending_ids_sha256'], result['pending_ids_sha256'])
                    self.assertEqual(result['newly_verified'], n)
                    self.assertEqual(result['incoming'], 110 if case == 'MD-15' else 100)
                    self.assertEqual(result['mirrors'], 110 if case == 'MD-15' else 20)
                    self.assertEqual(result['pending_after'], 0)
                    self.assertEqual(result['target_visible_events'], 1)
                    self.assertEqual(result['target_missing_visible'], n - 1)
                    self.assertFalse(result['formal_case_passed'] or result['signatures_reverified']
                                     or result['timing_available'])
                    self.assertEqual(result['input_sha256'], self.pins)
                    for value in [*self.keys.values(), 'LABMIX', str(self.batch)]:
                        self.assertNotIn(value, json.dumps(result))

    def test_receipt_digest_and_generation_evidence(self):
        self.fixture()
        self.reject('pending.json', lambda x: x.update(baseline_sha256='e' * 64), True)
        self.reject('pending.json', lambda x: x['replicas']['S2'].update(applied_index=1), True)
        self.reject('pending.json', lambda x: x['replicas']['S1']['unresolved'].pop(), True)
        self.reject('pending.json', lambda x: x['replicas']['S1']['devices'][self.target].update(
            mirrors=0), True)
        self.reject('pending.json', lambda x: x['replicas']['S1'].update(binding_set_sha256='f' * 64), True)
        self.reject('after.json', lambda x: x.update(native_sha256='d' * 64))
        self.reject('after.json', lambda x: x.update(ready_sha256='d' * 64))
        self.reject('after.json', lambda x: x.update(observed_deliveries_verified=False))
        self.reject('after.json', lambda x: x.update(observed_at_ms=0))
        self.reject('after.json', lambda x: [n.update(binding_set_sha256='9' * 64)
                                            for n in x['replicas'].values()])
        pending = json.loads((self.batch / 'pending.json').read_bytes())
        old, online, waiting = [next(eid for eid, row in pending['replicas']['S1']['inventory'].items()
                                   if (eid in pending['added'], row['verified_delivered']) == pair)
                                for pair in [(False, True), (True, True), (True, False)]]
        for eid, changes in [(old, {'sha256': '1' * 64}), (online, {'sha256': '1' * 64}),
                             (waiting, {'verified_delivered': 1}), (waiting, {'state': 'pending'}),
                             (waiting, {'sha256': pending['replicas']['S1']['inventory'][waiting]['sha256']})]:
            self.reject('after.json', lambda x: [n['inventory'][eid].update(changes)
                                                for n in x['replicas'].values()])

    def test_missing_unpinned_and_modified_inputs(self):
        self.fixture()
        name = 'events.json'
        path = self.batch / name
        original = path.read_bytes()
        path.write_bytes(original + b' ')
        with self.assertRaises(ValueError):
            self.check()
        self.assertEqual(path.read_bytes(), original + b' ')
        path.write_bytes(original)
        del self.pins[name]
        with self.assertRaises(ValueError):
            self.check()
        self.pins[name] = digest(original)
        path.unlink()
        with self.assertRaises(ValueError):
            self.check()

    def test_source_replay_coverage_and_direction(self):
        self.fixture()
        self.reject('plan.json', lambda p: p['samples'].popitem(), True)
        self.reject('plan.json', lambda p: p['samples'].update({'LABMIX-001-V-W': 'U-W'}), True)
        self.reject('events.json', lambda x: x[self.target].pop())
        self.reject('events.json', lambda x: x[self.target].append(x[self.target][-1]))
        self.reject('events.json', lambda x: x[self.target][-1].update(logical_message_id=uuid4().hex))
        self.reject('events.json', lambda x: x[self.target][-1].update(direction='outgoing'))
        self.reject('events.json', lambda x: x[self.sibling][0].update(extra='rewritten'))
        self.reject('pending-events.json', lambda x: x[self.target][0].update(type='fake'), True)
        self.reject('pending-events.json', lambda x: x[self.target].append(x[self.target][0]), True)
        self.reject('pending-events.json', lambda x: x[self.target].append(
            json.loads((self.batch / 'events.json').read_bytes())[self.target][-1]), True)

    def test_unique_sends_logical_ids_keys_and_sessions(self):
        self.fixture('MD-15')
        def modify(action):
            def change(data):
                sends = [r for r in data[self.sibling] if r['type'] == 'send']
                action(sends)
            self.reject('pending-events.json', change, True)

        modify(lambda rows: rows[-1].update(logical_message_id=rows[1]['logical_message_id']))
        modify(lambda rows: rows[-1].update(mono_session=rows[1]['mono_session']))
        modify(lambda rows: rows[-1].update(queued_mono_ms=-2))
        modify(lambda rows: rows[-1].update(direction='incoming'))
        modify(lambda rows: rows[-1].update(envelope_ids=deepcopy(rows[0]['envelope_ids'])))
        modify(lambda rows: rows[0]['envelope_ids'].popitem())
        modify(lambda rows: rows[0].update(envelope_ids=dict(zip(
            rows[0]['envelope_ids'], reversed(list(rows[0]['envelope_ids'].values()))))))
        self.reject('pending-events.json', lambda x: x[self.sibling].append(
            next(r for r in x[self.sibling] if r['type'] == 'send')), True)
        self.keys[self.target] = self.keys[self.sibling]
        with self.assertRaises(ValueError):
            self.check(True)


if __name__ == '__main__':
    unittest.main()
