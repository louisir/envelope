"""Small synthetic files and offline reconciliation only."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from scripts.stage1 import interrupted_dispatch as audit
from test_acceptance_live_archive import digest, record, snapshot


def save(path, data):
    path.write_text(json.dumps(data), encoding='utf8')


def snapshot_file(path, records, at, baseline=None, expected=None):
    data = snapshot(records, baseline, expected)
    roles = {d: dict(sent=0, mirrors=0, incoming=0, received=Counter(), verified_delivered=0)
             for d in audit.archive.ALL}
    for row in records.values():
        sender, dest = row['sender'], row['recipient']
        roles[sender]['sent'] += 1
        roles[dest]['mirrors' if sender[0] == dest[0] else 'incoming'] += 1
        roles[dest]['received'][row['state']] += 1
        roles[dest]['verified_delivered'] += int(row['verified_delivered'])
    for node in data['replicas'].values():
        node.update(devices=roles, snapshot_sha256='a'*64, binding_set_sha256=('d' if at == 10 else 'e')*64)
        for missing in node['unresolved']:
            entry = records[missing['envelope_id']]
            missing.update(sender=entry['sender'], recipient=entry['recipient'], state='pending',
                           reason='missing_result_or_contact')
    data.update(observed_at_ms=at, schema_version=1)
    save(path, data)
    return data


def journal_bytes(rows):
    return b''.join(json.dumps(row, separators=(',', ':')).encode('ascii') + b'\n' for row in rows)


class Dispatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'live12'
        self.orig, self.drain, self.check, self.seal = [
            self.root/n for n in ('batch-MIX', 'batch-DRM', 'batch-CHECK', 'sealed-batch-MIX')]
        for d in (self.orig, self.drain, self.check, self.seal):
            d.mkdir(parents=True)
        self.journal = self.orig/audit.plan.JOURNAL
        self.keys = {d: uuid4().hex for d in audit.archive.ALL}
        self.online = {d: dict(pid=i+1, mono_session=uuid4().hex) for i, d in enumerate(self.keys)}
        self.reopened = uuid4().hex
        self.events = {d: [] for d in self.keys}
        self.history = {d: [] for d in audit.archive.PC}
        self.deferred = []
        self.records = {}
        self.inputs = (self.orig, self.drain, self.check)

    def send(self, marker, sender, stopped=None):
        common = dict(logical_message_id=uuid4().hex, text=marker)
        ids = {self.keys[d]: str(uuid4()) for d in self.keys if d != sender}
        item = dict(common, type='send', envelope_ids=ids, mono_session=self.online[sender]['mono_session'],
                    click_mono_ms=10, queued_mono_ms=11)
        self.events[sender].append(item)
        for d in audit.archive.PC:
            eid = ids[self.keys[d]] if d != sender else next(iter(ids.values()))
            self.history[d].append(dict(common, envelope_id=eid, preexisting=True,
                                        direction='outgoing' if d[0] == sender[0] else 'incoming'))
        for d, key in self.keys.items():
            if d == sender:
                continue
            eid = ids[key]
            self.records[eid] = record(sender, d, d != stopped)
            rows = self.deferred if d == stopped else self.events[d]
            for kind in (('stored','ack') if d in audit.archive.PHONES else ('receive',)):
                rows.append(dict(common, type=kind, envelope_id=eid, stored_ms=123, stored_mono_ms=20,
                                 ack_ms=140, ack_mono_ms=37, direction='outgoing' if d[0]==sender[0] else 'incoming',
                                 mono_session=self.reopened if d == stopped else self.online[d]['mono_session']))
        payload = '\n'.join([common['logical_message_id'], *sorted(ids.values())]).encode('ascii')
        return hashlib.sha256(payload).hexdigest()

    def fixture(self, case='MD-15', target='V-A', n=5):
        b, d, c = self.inputs
        for role in self.keys:
            self.send('LABprior-'+role, role)
        for folder in (b, d):
            save(folder/'phones-stopped.json', dict.fromkeys(audit.archive.PHONES, True))
        save(b/'prestop-events.json', self.events)
        snapshot_file(b/'before.json', self.records, 10)
        samples = audit.plan.ordered_samples(case, target, 'MIX')
        plan = dict(samples=samples, hashes=dict.fromkeys(audit.archive.BUILDS,'b'*64),
                    build='windows-live-v23', apk_sha256='3'*64)
        save(b/'plan.json', plan)
        pins = {k: digest(b/k) for k in ('before.json','plan.json')}
        save(self.seal/'claim.json', dict(schema_version=1, batch=b.name, run=self.root.name, case=case,
             target=target, phase='claim', formal_case_passed=False, previous_sha256={},
             identity_sha256=hashlib.sha256(audit.capture._encode(self.keys)).hexdigest(),
             input_sha256={**pins,'prestop-events.json': digest(b/'prestop-events.json')}))
        self.actions = [dict(action='reserve', case=case, target=target, inputs=pins),
                        dict(action='stop-target',role=target)]
        for index, (marker, role) in enumerate(list(samples.items())[:n]):
            fingerprint = self.send(marker,role,target)
            self.actions.extend([dict(action='intent', index=index, marker=marker, source=role),
                                 dict(action='online-confirmed', index=index, ids_sha256=fingerprint)])
        self.journal.write_bytes(journal_bytes(self.actions))
        for role, rows in self.events.items():
            save(b/(role+'-interrupted.json'), rows)
        checks = [dict(at=i, stopped=[] if i<2 else [target],
                       active={d:s for d,s in self.online.items() if i<2 or d!=target}) for i in range(n+2)]
        save(b/'mixed-probes.json', dict(checks=checks, attempted=n, vm=[[0,2,2]]*n, formal_case_passed=False))
        save(b/'mixed-failure.json', dict(phase='dispatch',reconcile_before_retry=True, formal_case_passed=False,
             observed=dict(dict.fromkeys(self.keys,'captured'), aligned=True, added=n*3,unresolved=dict(S1=n,S2=n))))
        cut = b/'interrupted-inventory.json'
        snapshot_file(cut,self.records,20,b/'before.json')
        start = snapshot_file(d/'before.json',deepcopy(self.records),30,cut,0)
        save(d/'plan.json',dict(samples={},target=target,recovery_only=True,original_sha256=digest(cut)))
        self.events[target].extend(self.deferred)
        for row in self.deferred:
            self.records[row['envelope_id']].update(verified_delivered=True,state='delivered',sha256='f'*64)
        final = snapshot_file(d/'after.json',self.records,200,d/'before.json',0)
        save(d/'events.json',self.events)
        clocks = {target:dict(offset=0)}
        save(d/(target+'-launch.json'),dict(host_ms=100))
        save(d/'recovery-clocks.json',clocks)
        stats = audit.startup_backlog(start,final,self.events,{target:100},clocks)
        save(d/'backlog.json',dict(stats,original='MIX',automatic_only=True,n3_qualified=False))
        save(c/'plan.json',dict(plan,samples={}))
        save(c/'vm-wall-checks.json',[[0,2,2]]*7)
        snapshot_file(c/'before.json',self.records,210)
        snapshot_file(c/'after.json',self.records,220,c/'before.json',0)
        for role, rows in self.history.items():
            save(c/(role+'-inspect.json'),dict(ok=True,messages=rows,message_count=len(rows),
                 preexisting_count=len(rows),duplicate_logical_messages=0,duplicate_envelopes=0))

    def reject(self):
        with self.assertRaisesRegex(ValueError, '^inconsistent dispatch interruption evidence$'):
            audit.analyze(*self.inputs)

    def test_dispatch_partial_odd_prefix(self):
        self.fixture()
        report = audit.analyze(*self.inputs, case='MD-15', target='V-A', journal_sha256=digest(self.journal))
        self.assertEqual((report['confirmed'],report['unissued'],report['newly_verified']), (5,215,5))
        self.assertEqual(report['sources'],{'V-W':3,'U-A':2})
        self.assertEqual(report['prior_deliveries_unchanged'],12)
        self.assertEqual(report['history']['verified'],27)
        self.assertFalse(report['n3_qualified'] or report['formal_case_passed'] or report['timing_available'])

    def test_md18_second_sender(self):
        self.fixture('MD-18','U-A',51)
        result = audit.analyze(*self.inputs)
        self.assertEqual((result['unissued'],result['mirrors'],result['previously_verified']), (69,0,102))
        self.assertEqual(sorted(result['sources'].values()), [1,50])

    def test_journal_order_digest_and_unconfirmed_intent(self):
        self.fixture()
        raw = journal_bytes(self.actions)
        for damage in (raw[:-1], journal_bytes(self.actions[:-1]), journal_bytes(self.actions[:-2]),
                       journal_bytes(self.actions+[self.actions[-1]])):
            self.journal.write_bytes(damage)
            self.reject()
        for idx, change in ((-1,dict(ids_sha256='0'*64)), (-2,dict(index=2)), (0,dict(inputs={})),
                            (1,dict(role='U-A')), (2,dict(marker=self.actions[4]['marker']))):
            rows = deepcopy(self.actions)
            rows[idx].update(change)
            self.journal.write_bytes(journal_bytes(rows))
            self.reject()

    def test_reject_missing_probes_and_forged_contact(self):
        self.fixture()
        for file, field, value in ((self.orig/'mixed-probes.json','attempted',6),
                                   (self.seal/'claim.json','identity_sha256','a'*64),
                                   (self.check/'plan.json','samples',{'x':'U-A'}),
                                   (self.drain/'plan.json','original_sha256','f'*64)):
            raw = file.read_bytes()
            save(file,dict(json.loads(raw),**{field:value}))
            self.reject()
            file.write_bytes(raw)

    def test_unchanged_ledger_and_no_replay(self):
        self.fixture()
        for role in self.keys:
            altered = deepcopy(self.events)
            altered[role].append(altered[role][-1])
            save(self.drain/'events.json',altered)
            self.reject()

    def test_restart_must_read_all_messages(self):
        self.fixture()
        path = self.check/'U-W-inspect.json'
        data = json.loads(path.read_bytes())
        data['messages'].pop()
        save(path,data)
        self.reject()

    def test_replica_divergence(self):
        self.fixture()
        path = self.drain/'after.json'
        data = json.loads(path.read_bytes())
        data['replicas']['S2']['binding_set_sha256'] = '0'*64
        save(path,data)
        self.reject()

    def test_identity_preserving_receipt_substitution(self):
        self.fixture()
        path = self.drain/'after.json'
        data = json.loads(path.read_bytes())
        for node in data['replicas'].values():
            next(iter(node['inventory'].values()))['sha256'] = '6'*64
        save(path,data)
        self.reject()

    def test_automatic_receipt_mismatch(self):
        self.fixture()
        for change in (dict(ack_mono_ms=1),dict(mono_session='0'*32),dict(envelope_id=str(uuid4()))):
            altered = deepcopy(self.events)
            altered['V-A'][-1].update(change)
            save(self.drain/'events.json',altered)
            self.reject()

    def test_restart_after_hundred_pairs_requires_process_change(self):
        after = deepcopy(self.online)
        after['U-W'] = dict(pid=84,mono_session=uuid4().hex)
        checks = []
        for i in range(205):
            off = [] if i<2 else ['U-A','U-W'] if i==203 else ['U-A']
            active = self.online if i<204 else after
            checks.append(dict(at=i,stopped=off,active={k:v for k,v in active.items() if k not in off}))
        probes = dict(checks=checks, vm=[[0,0,0]]*201, formal_case_passed=False)
        self.assertEqual(audit._sessions(probes,'MD-15','U-A',201), (self.online,after))
        after['U-W']['pid'] = self.online['U-W']['pid']
        with self.assertRaises(ValueError):
            audit._sessions(probes,'MD-15','U-A',201)

    def test_cli_external_journal_digest_and_no_overwrite(self):
        self.fixture()
        args = ['--batch',str(self.orig),'--recovery',str(self.drain),'--check',str(self.check)]
        out = self.root/'report.json'
        self.assertEqual(audit.main(args+['--out',str(self.seal/'out.json')]),2)
        self.assertEqual(audit.main(args+['--out',str(out),'--journal-sha256','0'*64]),2)
        self.assertFalse(out.exists())
        self.assertEqual(audit.main(args+['--out',str(out)]),0)
        self.assertEqual(audit.main(args+['--out',str(out)]),2)


if __name__ == '__main__':
    unittest.main()
