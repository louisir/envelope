"""Synthetic controller tests. Never contact a device or start a relay."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_read_ledger as ledger


class ReadLedgerTests(unittest.TestCase):
    def setUp(self):
        self.plan = {'LAB-1': 'U-A'}
        self.events = {role: [] for role in ledger.ROLES}
        self.controls = deepcopy(self.events)
        self.ids = [str(uuid.uuid4()) for _ in range(4)]
        self.events['U-A'].append(dict(type='send', text='LAB-1', logical_message_id='1'*32,
                                       envelope_ids=dict(zip('abc', self.ids))))
        control = dict(envelope_id=self.ids[-1], logical_message_id='2'*32, read_count=1,
                       read_set_sha256='a'*64)
        self.controls['V-A'].append(dict(type='read_sent', **control))
        self.controls['V-W'].append(dict(type='read_applied', **control))
        inventory = {eid: dict(sender='U-A' if i < 3 else 'V-A', recipient=dest,
                               state='delivered', verified_delivered=True)
                     for i, (eid, dest) in enumerate(zip(self.ids, ['U-W', 'V-A', 'V-W', 'V-W']))}

        def snapshot(rows):
            replicas = {node: dict(inventory=deepcopy(rows), binding_set_sha256='a'*64,
                                   unresolved=[], applied_index=len(rows)) for node in ('S1', 'S2')}
            return dict(aligned=True, replicas=replicas, added=list(rows), removed=[], changed=[],
                        regressions=[], observed_deliveries_verified=True, ready_sha256='b'*64,
                        native_sha256='c'*64)
        self.before, self.after = snapshot({}), snapshot(inventory)

    def check(self):
        return ledger.reconcile(self.plan, self.events, self.controls, self.before, self.after)

    def test_bound_files_and_denominator(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ledger.write_new(root/'before.json', self.before)
            self.after['baseline_sha256'] = ledger.sha(root/'before.json')
            ledger.write_new(root/'after.json', self.after)
            ledger.write_new(root/'plan.json', dict(samples=self.plan))
            ledger.write_new(root/'events.json', self.events)
            for role, entries in self.controls.items():
                (root/role).mkdir()
                (root/role/'read-sync.jsonl').write_text('\n'.join(map(json.dumps, entries)), encoding='utf8')
            report = ledger.audit(root)
            self.assertEqual([report[k] for k in ('business_messages', 'business_envelopes',
                             'read_envelopes', 'observed_envelopes')], [1, 3, 1, 4])
            self.assertFalse(report['formal_case_passed'])
            with (root/'before.json').open('a') as stream:
                stream.write(' ')
            with self.assertRaisesRegex(ValueError, 'unbound_baseline'):
                ledger.audit(root)

    def test_unmatched_control_and_duplicate(self):
        self.controls['V-W'] *= 2
        with self.assertRaisesRegex(ValueError, 'bad_read_recipient'):
            self.check()
        self.controls['V-W'].clear()
        with self.assertRaisesRegex(ValueError, 'mismatched_control'):
            self.check()

    def test_relabelled_business_and_divergent_hash(self):
        self.controls['V-A'][0]['read_set_sha256'] = 'd'*64
        with self.assertRaisesRegex(ValueError, 'mismatched_control'):
            self.check()
        self.controls['V-A'][0]['envelope_id'] = self.ids[0]
        with self.assertRaisesRegex(ValueError, 'reused_envelope'):
            self.check()

    def test_signed_but_unknown_never_ignored(self):
        extra = str(uuid.uuid4())
        for replica in self.after['replicas'].values():
            replica['inventory'][extra] = replica['inventory'][self.ids[-1]]
        self.after['added'].append(extra)
        with self.assertRaisesRegex(ValueError, 'unexplained_envelope'):
            self.check()

    def test_reject_foreign_device_and_invalid_signature(self):
        for replica in self.after['replicas'].values():
            replica['inventory'][self.ids[-1]]['recipient'] = 'U-W'
        with self.assertRaisesRegex(ValueError, 'foreign_read_target'):
            self.check()
        for replica in self.after['replicas'].values():
            replica['inventory'][self.ids[-1]]['verified_delivered'] = False
        with self.assertRaisesRegex(ValueError, 'unverified_delivery'):
            self.check()

    def test_divergent_replicas_and_dropped_delivery(self):
        self.after['replicas']['S1']['inventory'].pop(self.ids[0])
        with self.assertRaisesRegex(ValueError, 'replica_mismatch'):
            self.check()
        self.after['replicas']['S2']['inventory'].pop(self.ids[0])
        self.after['added'].remove(self.ids[0])
        with self.assertRaisesRegex(ValueError, 'bad_business_fanout'):
            self.check()
