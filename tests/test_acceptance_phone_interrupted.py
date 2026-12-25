"""Invented snapshots and event logs only. No live controller calls."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from scripts.stage1 import phone_interrupted as probe
from test_acceptance_live_archive import digest, record, snapshot


class PhoneInterrupted(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.b, self.d, self.c = [self.root/('batch-'+tag) for tag in ('OFF30','DRAIN30','CHECK89')]
        for path in self.b, self.d, self.c:
            path.mkdir()
        self.dst = self.root/'result.json'
        self.args = ['--batch',str(self.b),'--recovery',str(self.d),'--check',str(self.c),
                     '--target','V-A','--out',str(self.dst)]
        self.events = {d: [] for d in probe.archive.ALL}
        self.started = deepcopy(self.events)
        self.pending = {}
        self.final = {}
        self.stores = {d: [] for d in probe.archive.PC}
        self.samples = {f'LABOFF30-{i:03d}-U-W': 'U-W' for i in range(100)}
        for i, text in enumerate(self.samples):
            common = dict(text=text, logical_message_id=uuid4().hex)
            ids = {d: str(uuid4()) for d in ('U-A','V-W','V-A')}
            self.events['U-W'].append(dict(common, type='send', envelope_ids=ids))
            for d, eid in ids.items():
                self.pending[eid] = record('U-W', d, d != 'V-A')
                self.final[eid] = record('U-W', d, True)
                if d == 'V-A':
                    self.pending[eid]['sha256'] = 'e'*64
                row = dict(common, envelope_id=eid, direction='outgoing' if d == 'U-A' else 'incoming')
                if d == 'V-W':
                    self.events[d].append(dict(row, type='receive'))
                    self.stores[d].append(dict(row, preexisting=True))
                    self.stores['U-W'].append(dict(row, direction='outgoing', preexisting=True))
                else:
                    stamp = dict(stored_ms=110+i, stored_mono_ms=10+i, mono_session='d'*32)
                    self.events[d].extend([dict(row, **stamp, type='stored'),
                                           dict(row, **stamp, type='ack', ack_ms=210+i, ack_mono_ms=110+i)])
        self.original = dict(self.events, **{'V-A': []})

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value), encoding='utf8')
        return path

    def audit(self, path, records, stamp, prior=None, count=None):
        data = snapshot(records, prior, count)
        totals = {d:dict(sent=0, incoming=0, mirrors=0, received=Counter(), verified_delivered=0)
                  for d in probe.archive.ALL}
        for item in records.values():
            source, dest = item['sender'], item['recipient']
            totals[source]['sent'] += 1
            totals[dest]['mirrors' if source[0] == dest[0] else 'incoming'] += 1
            totals[dest]['received'][item['state']] += 1
            totals[dest]['verified_delivered'] += int(item['verified_delivered'])
        for node in data['replicas'].values():
            node.update(devices=totals, snapshot_sha256='d'*64, binding_set_sha256='e'*64)
            for row in node['unresolved']:
                row.update(sender='U-W', recipient='V-A', state='pending', reason='missing_result_or_contact')
        data.update(schema_version=1, observed_at_ms=stamp)
        self.write(path, data)
        return data

    def files(self):
        b, d, c = self.b, self.d, self.c
        for path in b,d:
            self.write(path/'phones-stopped.json', dict.fromkeys(probe.archive.PHONES, True))
        self.write(b/'plan.json',dict(samples=self.samples, build='windows-live-v23',
                                       hashes=dict.fromkeys(probe.archive.BUILDS, 'b'*64)))
        self.write(b/'failure.json',dict(step='outage'))
        self.write(b/'events.json',self.original)
        self.audit(b/'before.json', {}, 10)
        self.audit(b/'after.json', self.pending, 20, b/'before.json', 300)
        self.write(d/'plan.json',dict(samples={},target='V-A',recovery_only=True,original_sha256=digest(b/'after.json')))
        start = self.audit(d/'before.json', self.pending, 30, b/'after.json', 0)
        end = self.audit(d/'after.json', self.final, 320, d/'before.json', 0)
        clocks = {'V-A':dict(offset=0)}
        self.write(d/'events.json', self.events)
        self.write(d/'V-A-launch.json',dict(host_ms=100))
        self.write(d/'recovery-clocks.json', clocks)
        report = probe.startup_backlog(start,end,self.events,{'V-A':100},clocks)
        self.write(d/'backlog.json',dict(report, original='OFF30', automatic_only=True, n3_qualified=False))
        self.write(c/'plan.json',dict(samples={}))
        self.audit(c/'before.json', self.final, 330)
        self.audit(c/'after.json', self.final, 340, c/'before.json', 0)
        for role, rows in self.stores.items():
            self.write(c/(role+'-inspect.json'),dict(messages=rows,ok=True,message_count=100,
                       preexisting_count=100,duplicate_logical_messages=0,duplicate_envelopes=0))

    def test_complete_never_passes_n3_and_wont_overwrite(self):
        self.files()
        self.assertEqual(probe.main(self.args),0)
        report = json.loads(self.dst.read_bytes())
        self.assertEqual(report['previously_verified'],200)
        self.assertEqual(report['newly_verified'],100)
        self.assertEqual(report['history']['verified'],300)
        self.assertEqual(report['missing_visible'],100)
        self.assertFalse(report['n3_qualified'] or report['formal_case_passed'] or report['timing_available'])
        self.assertEqual(probe.main(self.args),2)

    def test_not_a_new_send(self):
        self.files()
        self.events['U-W'].append(self.events['U-W'][0])
        self.write(self.d/'events.json',self.events)
        self.assertEqual(probe.main(self.args),2)

    def test_unrelated_receipt_cannot_change(self):
        eid = next(k for k,v in self.pending.items() if v['verified_delivered'])
        self.final[eid]['sha256'] = '9'*64
        with self.assertRaises(ValueError):
            probe.transition(self.pending,self.final,'V-A')

    def test_same_digest_after_delivery_rejected(self):
        eid = next(k for k,v in self.pending.items() if not v['verified_delivered'])
        self.final[eid]['sha256'] = self.pending[eid]['sha256']
        with self.assertRaises(ValueError):
            probe.transition(self.pending,self.final,'V-A')

    def test_event_mismatches_fail(self):
        expected = {r['text']:r['envelope_id'] for r in self.events['V-A']}
        for change in (dict(type='visible'), dict(ack_mono_ms=0), dict(envelope_id='wrong'),
                       dict(mono_session='3'*32), dict(stored_ms=9999),dict(type='send')):
            altered = deepcopy(self.events)
            altered['V-A'][-1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                probe.appended(self.original,altered,'V-A',expected)

    def test_divergent_replica(self):
        self.files()
        path = self.c/'after.json'
        data = json.loads(path.read_bytes())
        data['replicas']['S2']['binding_set_sha256'] = '4'*64
        self.write(path,data)
        self.assertEqual(probe.main(self.args),2)

    def test_restart_missing_message(self):
        self.files()
        path = self.c/'U-W-inspect.json'
        data = json.loads(path.read_bytes())
        data['messages'].pop()
        self.write(path,data)
        self.assertEqual(probe.main(self.args),2)

    def test_wrong_predecessor(self):
        self.files()
        path = self.d/'before.json'
        data = json.loads(path.read_bytes())
        data['baseline_sha256'] = '1'*64
        self.write(path,data)
        self.assertEqual(probe.main(self.args),2)

    def test_refuses_to_modify_input_directory(self):
        self.assertEqual(probe.main(self.args[:-1]+[str(self.c/'output.json')]),2)
        self.assertFalse((self.c/'output.json').exists())


if __name__ == '__main__':
    unittest.main()
