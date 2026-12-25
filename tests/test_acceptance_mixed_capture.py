"""Synthetic signed-audit-shaped data, test directories and a fake clock only."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_acceptance_mixed_backlog as fixture_module
import test_acceptance_mixed_plan as simulation
from stage1 import mixed_capture as capture


def history(fixture):
    """Add a completed send from each role to the existing synthetic fixture."""
    prefix = {d: [] for d in fixture.keys}
    records = []
    for sender, identity in fixture.keys.items():
        common = dict(logical_message_id=uuid4().hex, text='LABNORMAL-' + sender)
        ids = {}
        prefix[sender].append(dict(common, type='send', envelope_ids=ids))
        for d, key in fixture.keys.items():
            if d == sender:
                continue
            eid = ids[key] = str(uuid4())
            binding = dict(envelope_id=eid, recipient_key_id=key, sender_key_id=identity,
                           envelope_sha256='A' * 43, operation_id=eid, not_after='200')
            records.append(dict(old=True, binding=binding, contact=dict(key_id=key),
                                observed_state='delivered', terminal=True,
                                result=dict(outcome='delivered', received_at='100')))
            kinds = ('stored', 'ack') if d.endswith('-A') else ('receive',)
            direction = 'outgoing' if d[0] == sender[0] else 'incoming'
            prefix[d].extend(dict(common, type=k, direction=direction, envelope_id=eid) for k in kinds)
    audit, save = fixture.audit, fixture.write

    def write(name, obj):
        if name.endswith('events.json'):
            obj = {d: prefix[d] + rows for d, rows in obj.items()}
        save(name, obj)

    fixture.audit = lambda phase, rows: audit(phase, records + rows)
    fixture.write = write


class Rig(simulation.Sim):
    def __init__(self, fixture, batch):
        super().__init__(fixture, batch)
        self.identities = fixture.keys.copy()
        self.reads, self.audits = [], []
        self.problem = ''
        self.collector = capture.MixedCapture(
            batch, expected_sha256={n: fixture.pins[n] for n in ('plan.json', 'before.json')},
            device_keys=fixture.keys, identity=lambda: self.identities,
            audit=self.audit, events=self.events)
        self.claim, self.capture = self.collector.claim, self.collector.capture

    def reserve(self):
        return self.claim(self.batch, self.fixture.case, self.target)

    def audit(self, path, prior, expected):
        self.audits.append((path.name, prior, expected))
        self.copy_files([path.name])
        data = json.loads(path.read_bytes())
        if self.problem == 'substitution':
            data['native_sha256'] = '1' * 64
        if self.problem == 'identity':
            self.identities[self.target] = uuid4().hex
        if self.problem == 'unsigned':
            data['replicas']['S2']['verified_delivered'] -= 1
            path.write_text(json.dumps(data), encoding='utf-8')
        return data

    def events(self, roles):
        self.reads.append(set(roles))
        name = 'events.json' if len(self.audits) == 2 else 'pending-events.json'
        rows = json.loads((self.fixture.batch / name).read_bytes())
        if not self.audits:
            return {d: [r for r in rows[d] if not r['text'].startswith('LABMIX-')] for d in roles}
        if self.problem == 'target':
            return rows
        if self.problem == 'prefix':
            rows[roles[0]][0]['extra'] = True
        if self.problem == 'storage':
            observed = rows[roles[0]]
            observed.remove(next(r for r in observed if r['text'].startswith('LABMIX-')
                                 and r['type'] in ('stored', 'receive')))
        return {d: rows[d] for d in roles}


class TestCapture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {}
        for case, target, normal in [('MD-15', 'U-A', True), ('MD-18', 'V-W', True),
                                     ('MD-18', 'V-W', False)]:
            fixture = fixture_module.MixedBacklog()
            fixture.setUp()
            cls.addClassCleanup(fixture.doCleanups)
            if normal:
                history(fixture)
            fixture.fixture(case, target)
            cls.cases[case if normal else 'missing'] = fixture

    def rig(self, case='MD-18'):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        batch = Path(tmp.name) / 'live98' / 'batch-MIX'
        batch.mkdir(parents=True)
        return Rig(self.cases[case], batch)

    def test_full_run_and_digest_chain(self):
        for case, count in [('MD-18', 120), ('MD-15', 220)]:
            rig = self.rig(case)
            result = rig.run()
            self.assertFalse(result['formal_case_passed'] or result['signatures_reverified'])
            self.assertEqual(result['newly_verified'], count)
            roles = set(rig.identities)
            self.assertEqual(rig.reads, [roles, roles - {rig.target}, roles])
            self.assertEqual(rig.audits, [(n, rig.batch / 'before.json', 3 * count)
                                         for n in ('pending.json', 'after.json')])
            previous = {}
            for phase in ('claim', 'pending', 'after'):
                path = rig.collector.seal_dir / (phase + '.json')
                data = json.loads(path.read_bytes())
                self.assertEqual(data['previous_sha256'], previous)
                previous[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
                for name, digest in data['input_sha256'].items():
                    self.assertEqual(hashlib.sha256((rig.batch / name).read_bytes()).hexdigest(), digest)
                for key in rig.identities.values():
                    self.assertNotIn(key, path.read_text())
            self.assertEqual(set(data['input_sha256']), set(result['input_sha256']) | {capture.PRESTOP})
            self.assertRaises(ValueError, rig.capture, 'after')

    def test_missing_normal_history_or_wrong_contact(self):
        rig = self.rig('missing')
        self.assertRaisesRegex(ValueError, '^mixed capture claim failed$', rig.reserve)
        self.assertFalse(rig.audits)
        rig = self.rig()
        swapped = dict(rig.identities)
        swapped['U-A'], swapped['U-W'] = swapped['U-W'], swapped['U-A']
        events = rig.events(tuple(rig.identities))
        baseline = json.loads((rig.batch / 'before.json').read_bytes())
        self.assertRaises(ValueError, capture.verify_baseline, baseline, events, swapped)
        events['U-A'].pop()
        self.assertRaises(ValueError, capture.verify_baseline, baseline, events, rig.identities)

    def test_reject_changed_inputs_before_any_new_audit(self):
        for name in ('before.json', 'plan.json', capture.PRESTOP, 'claim.json'):
            rig = self.rig()
            rig.reserve()
            directory = rig.collector.seal_dir if name == 'claim.json' else rig.batch
            with (directory / name).open('ab') as stream:
                stream.write(b' ')
            self.assertRaisesRegex(ValueError, '^mixed capture failed$', rig.capture, 'pending')
            self.assertFalse(rig.audits)
            self.assertRaises(ValueError, rig.capture, 'pending')

    def test_reject_wrong_phase_identity_unverified_audit_and_changed_events(self):
        for problem in ('substitution', 'unsigned', 'identity', 'target', 'prefix', 'storage'):
            rig = self.rig()
            rig.reserve()
            rig.problem = problem
            self.assertRaisesRegex(ValueError, '^mixed capture failed$', rig.capture, 'pending')
            self.assertRaises(ValueError, rig.capture, 'after')
            self.assertEqual(len(rig.audits), 1)
        rig = self.rig()
        rig.reserve()
        self.assertRaises(ValueError, rig.capture, 'after')
        self.assertFalse(rig.audits)

    def test_never_overwrite_previous_claim_or_pending(self):
        rig = self.rig()
        rig.collector.seal_dir.mkdir()
        self.assertRaises(ValueError, rig.reserve)
        self.assertFalse(rig.reads)
        rig = self.rig()
        rig.reserve()
        (rig.batch / 'pending.json').write_bytes(b'prior')
        self.assertRaises(ValueError, rig.capture, 'pending')
        self.assertEqual((rig.batch / 'pending.json').read_bytes(), b'prior')
        self.assertFalse(rig.audits)

    def test_recheck_pending_before_after(self):
        rig = self.rig()
        rig.reserve()
        rig.capture('pending')
        (rig.batch / 'pending-events.json').write_bytes(b'{}')
        self.assertRaises(ValueError, rig.capture, 'after')
        self.assertEqual(len(rig.audits), 1)


if __name__ == '__main__':
    unittest.main()
