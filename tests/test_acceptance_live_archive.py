"""Synthetic archives only. No devices, network, lab filesystem or native DLL."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_live_archive as arc


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(inventory, baseline=None, expected=None):
    old = {} if baseline is None else json.loads(baseline.read_bytes())['replicas']['S1']['inventory']
    added = sorted(inventory.keys() - old.keys())
    changed = sorted(k for k in old if inventory[k] != old[k])
    unresolved = [dict(envelope_id=k) for k, v in inventory.items() if not v['verified_delivered']]
    counts = Counter(v['state'] for v in inventory.values())
    replicas = {n: dict(node=n, inventory=inventory, envelopes=len(inventory), states=counts,
                        applied_index=2*len(inventory)-len(unresolved), unresolved=unresolved,
                        verified_delivered=len(inventory)-len(unresolved)) for n in ('S1', 'S2')}
    verified = bool(added and not unresolved and (expected is None or expected == len(added)))
    return dict(replicas=replicas, aligned=True, added=added, changed=changed, removed=[], regressions=[],
                differences=dict(missing_on_s1=[], missing_on_s2=[], mismatch=[]), expected_count=expected,
                formal_case_passed=False, ready_sha256='a'*64, native_sha256='b'*64,
                baseline_sha256=digest(baseline) if baseline else None, observed_deliveries_verified=verified)


def record(sender, recipient, delivered):
    return dict(sender=sender, recipient=recipient, state='delivered' if delivered else 'pending',
                verified_delivered=delivered, sha256='c'*64)


class LiveArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.batch = self.root/'live04'/'batch-SYNTH'
        self.batch.mkdir(parents=True)
        self.out = self.root/'archive'

    def write(self, name, data):
        (self.batch/name).write_text(json.dumps(data), encoding='utf8')

    def read(self, name):
        return json.loads((self.batch/name).read_bytes())

    def archived(self, kind):
        return json.loads((self.out/f'SYNTH-{kind}.json').read_bytes())

    def fixture(self, four=False):
        roles = arc.ALL if four else arc.PC
        samples = {f'LABSYNTH-000-{d}': d for d in roles}
        self.write('plan.json', dict(samples=samples, build='windows-live-v9', extra='secret',
                   hashes={k: 'b'*64 for k in arc.BUILDS}, apk_sha256='D'*64 if four else None))
        clocks = {d: dict(min_rtt=5, offset=0, probes=[[5, 0]]*7) for d in roles}
        clocks['U-W'] = dict(min_rtt=0, offset=0)
        self.write('clocks.json', clocks)
        self.before(four, clocks)
        events = {d: [] for d in roles}
        messages = {d: [] for d in arc.PC}
        for i, (text, sender) in enumerate(samples.items()):
            ids = {d: str(uuid4()) for d in arc.ALL if d != sender}
            logical = str(uuid4())
            click = 100000 + i*2000
            events[sender].append(dict(type='send', text=text, logical_message_id=logical, envelope_ids=ids,
                                       click_ms=click, queued_ms=click+4, feedback_ms=click+8, token='secret'))
            for target, eid in ids.items():
                self.inventory[eid] = record(sender, target, target in roles)
                if target in roles:
                    events[target].append(dict(type='receive', envelope_id=eid, text=text,
                                          direction='incoming' if target[0] != sender[0] else 'outgoing',
                                          logical_message_id=logical, stored_ms=click+200,
                                          visible_ms=click+210, ack_ms=click+300))
            for d in arc.PC:
                messages[d].append(dict(text=text, preexisting=False, logical_message_id=logical,
                                        envelope_id=ids.get(d, next(iter(ids.values())))))
        self.write('events.json', events)
        self.write('after.json', snapshot(self.inventory, self.batch/'before.json', 3*len(samples)))
        for d in arc.PC:
            self.write(d+'-inspect.json', dict(ok=True, preexisting_count=0, duplicate_envelopes=0,
                       duplicate_logical_messages=0, message_count=len(messages[d]),
                       messages=messages[d], session_id='secret'))
        arc.live.save_report(self.batch/'events.json', samples, self.batch/'after.json',
                             {d: 0 for d in roles}, self.batch/'report.json')

    def before(self, four, clocks):
        self.inventory = {}
        if not four:
            self.write('before.json', snapshot({}))
            return
        launches = {d: 1000 for d in arc.PHONES}
        recovered = {d: [] for d in arc.PHONES}
        for d in arc.PHONES:
            self.write(d+'-launch.json', dict(host_ms=1000))
            for i in range(100):
                eid = str(uuid4())
                self.inventory[eid] = record('U-W', d, False)
                delay = (120 if d == 'U-A' else 80)*(i+1)
                recovered[d].append(dict(type='stored', envelope_id=eid, stored_ms=1000+delay, raw='secret'))
        before = snapshot(self.inventory)
        self.write('before.json', before)
        self.write('pending-baseline.json', dict(source='SEED2', sha256='a'*64, per_phone=100,
                   envelope_set_sha256=arc.pending_sets(self.inventory)))
        self.write('recovery-events.json', recovered)
        self.write('recovery-clocks.json', clocks)
        self.write('phones-stopped.json', {d: True for d in arc.PHONES})
        self.inventory = {k: record(v['sender'], v['recipient'], True) for k, v in self.inventory.items()}
        recovery = snapshot(self.inventory, self.batch/'before.json')
        self.write('recovery-0.json', recovery)
        backlog = arc.live.startup_backlog(before, recovery, recovered, launches, clocks)
        self.write('backlog.json', dict(backlog, automatic_only=True))

    def cli(self, out=None):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            status = arc.main(['--batch', str(self.batch), '--out', str(out or self.out)])
        self.assertNotIn('secret', stdout.getvalue()+stderr.getvalue())
        return status

    def test_bundled_relay_is_required_for_v28_only_and_preserved(self):
        self.fixture(four=True)
        plan = self.read('plan.json')
        relay = 'Envelope.Windows.LabRelay.dll'
        plan['hashes'][relay] = 'e'*64
        for version in ('windows-live-v26', 'windows-live-v27'):
            with self.subTest(version=version), self.assertRaises(ValueError):
                arc.build_hashes(dict(plan, build=version))
        plan['build'] = 'windows-live-v28'
        self.write('plan.json', plan)
        self.assertEqual(arc.prepare(self.batch)['audit']['build_hashes'], plan['hashes'])
        for broken in ({**plan['hashes'], relay: 'invalid'},
                       {**plan['hashes'], 'foreign.dll': 'f'*64},
                       {k:v for k,v in plan['hashes'].items() if k != relay}):
            self.write('plan.json', dict(plan, hashes=broken))
            with self.assertRaises(ValueError):
                arc.prepare(self.batch)

    def test_seed_recomputes_and_redacts(self):
        self.fixture()
        raw = {p: digest(p) for p in self.batch.iterdir()}
        self.assertEqual(self.cli(), 0)
        self.assertEqual(raw, {p: digest(p) for p in self.batch.iterdir()})
        self.assertEqual(len(list(self.out.iterdir())), 2)
        for p in self.out.iterdir():
            data = p.read_text(encoding='utf8')
            self.assertNotIn('secret', data)
            self.assertNotIn(next(iter(self.inventory)), data)
            self.assertIs(json.loads(data)['formal_case_passed'], False)
        self.assertEqual(self.archived('observations'), self.read('report.json'))
        audit = self.archived('audit')
        self.assertEqual((audit['verified'], audit['expected']), (2, 6))
        self.assertEqual(audit['issues'], dict(unverified=4))
        self.assertEqual(audit['U-W']['opposite_pc_visible']['median_ms'], 210)
        self.assertEqual(audit['input_sha256']['plan.json'], raw[self.batch/'plan.json'])
        self.assertIn('observed_issues', audit['diagnostic_flags'])

    def test_cold_recovery_slow_not_formal(self):
        self.fixture(four=True)
        self.assertEqual(self.cli(), 0)
        cold, audit = self.archived('cold'), self.archived('audit')
        self.assertEqual(cold['stats']['U-A']['within_10s'], 83)
        self.assertEqual(cold['stats']['V-A']['last_ms'], 8000)
        self.assertIs(cold['formal_case_passed'], False)
        self.assertIs(audit['formal_case_passed'], False)
        self.assertNotIn('secret', json.dumps(cold))
        self.assertEqual(audit['all_visible_in_1s'], 4)
        self.assertEqual(audit['diagnostic_flags'], ['cold_recovery_U-A'])

    def test_no_overwrite_or_output_in_batch(self):
        self.fixture()
        self.assertEqual(self.cli(self.batch/'report'), 2)
        self.out.mkdir()
        old = self.out/'SYNTH-cold.json'
        old.write_bytes(b'keep')
        self.assertEqual(self.cli(), 2)
        self.assertEqual(old.read_bytes(), b'keep')
        self.assertEqual(list(self.out.iterdir()), [old])

    def test_bad_evidence_fails_before_any_write(self):
        self.fixture()
        for name, edit in [
            ('report.json', lambda x: x.update(verified=6)),
            ('report.json', lambda x: x.update(formal_case_passed=0)),
            ('events.json', lambda x: x['U-W'][0].update(token='changed')),
            ('before.json', lambda x: x.update(ready_sha256='0'*64)),
            ('clocks.json', lambda x: x['V-W'].update(offset=2)),
            ('after.json', lambda x: x['replicas']['S2'].update(applied_index=55)),
            ('after.json', lambda x: x.update(added=[])),
            ('plan.json', lambda x: x['hashes'].update({'envelope_ffi.dll': 'd'*64})),
            ('plan.json', lambda x: x['samples'].update({'LABsecret': 'V-W'})),
            ('plan.json', lambda x: x.update(build='secret')),
            ('V-W-inspect.json', lambda x: x.update(message_count=7)),
        ]:
            with self.subTest(name=name):
                raw = (self.batch/name).read_bytes()
                obj = self.read(name)
                edit(obj)
                self.write(name, obj)
                self.assertEqual(self.cli(), 2)
                self.assertFalse(self.out.exists())
                (self.batch/name).write_bytes(raw)
        (self.batch/'plan.json').write_bytes(b'{"secret":1,"secret":2}')
        self.assertEqual(self.cli(), 2)

    def test_tampered_recovery_set(self):
        self.fixture(four=True)
        src = self.read('pending-baseline.json')
        src['envelope_set_sha256']['V-A'] = 'd'*64
        self.write('pending-baseline.json', src)
        self.assertEqual(self.cli(), 2)
        self.assertFalse(self.out.exists())

    def test_inspection_wrong_logical_binding_flagged(self):
        self.fixture()
        data = self.read('V-W-inspect.json')
        data['messages'][0]['logical_message_id'] = 'secret'
        self.write('V-W-inspect.json', data)
        self.assertEqual(self.cli(), 0)
        self.assertIn('store_binding_V-W', self.archived('audit')['diagnostic_flags'])


if __name__ == '__main__':
    unittest.main()
