"""Synthetic files only. No controller, process, native library or network."""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import test_acceptance_mixed_backlog as synthetic
from scripts.stage1 import mixed_plan as plan, windows_mixed_observation as observation


class WindowsMixedObservation(unittest.TestCase):
    target = 'U-W'
    probes = 'mixed-probes.json'
    inspect = 'U-W-inspect.json'

    def prepare(self, case='MD-18'):
        f = self.f = synthetic.MixedBacklog()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.case = case
        samples = plan.ordered_samples(case, self.target, 'MIX')
        f.count = len(samples)
        hashes = {k: 'b'*64 for k in observation.backlog.archive.BUILDS | {'Envelope.Windows.LabRelay.dll'}}
        f.write('plan.json', dict(samples=samples, build='windows-live-v29', hashes=hashes, apk_sha256='c'*64))
        f.write('clocks.json', {r: dict(min_rtt=4, offset=0, probes=[[4, 0]]*7)
                                for r in f.keys if r != self.target})
        state = {d: dict(pid=11, mono_session=uuid4().hex) for d in f.keys}
        previous = state[self.target]
        checks, events = [], {r: [] for r in f.keys}
        self.journal = []
        records, waiting, messages, rendered = [], [], [], []

        def checkpoint(*off, step=1000):
            active = {r: v for r, v in state.items() if r not in off}
            checks.append(dict(at=(checks[-1]['at'] if checks else 0)+step, stopped=sorted(off), active=active))

        def emit(action, **fields):
            self.journal.append(dict(action=action, **fields))

        def add(marker, sender, i=None):
            old = i is None
            common = dict(text=marker, logical_message_id=uuid4().hex)
            ids = {key: str(uuid4()) for role, key in f.keys.items() if role != sender}
            if not old:
                emit('intent', index=i, source=sender, marker=marker)
            for role, key in f.keys.items():
                session = state[role]['mono_session']
                meta = dict(mono_session=session)
                if role.endswith('-W'):
                    meta.update(session_id=session, surface='wpf_offscreen')
                if role == sender:
                    click = len(records)+1
                    events[role].append(dict(common, **meta, type='send', ok=True, envelope_ids=ids,
                                             click_mono_ms=click, feedback_mono_ms=click+1, queued_mono_ms=click+2))
                    if sender == self.target:
                        messages.append(dict(common, direction='outgoing', envelope_id=next(iter(ids.values())),
                                             preexisting=True, ack_replicated=True, persistence=None))
                    continue
                eid = ids[key]
                pending = not old and role == self.target
                binding = dict(envelope_id=eid, recipient_key_id=key, sender_key_id=f.keys[sender],
                               envelope_sha256='A'*43, operation_id=eid, not_after='200')
                records.append(dict(old=old, binding=binding, contact=dict(key_id=key),
                                    observed_state='pending' if pending else 'delivered',
                                    result=None if pending else dict(outcome='delivered', received_at='100'),
                                    terminal=not pending))
                row = dict(common, envelope_id=eid, direction='outgoing' if sender[0] == role[0] else 'incoming')
                if role == self.target:
                    saved = None
                    if pending:
                        waiting.append(eid)
                        tick = 1000+i if i < 99 else 9996 if i == 99 else 11000
                        saved = dict(mono_session=new, stored_mono_ms=tick, ack_mono_ms=tick+4,
                                     stored_ms=500000+tick, ack_ms=500004+tick)
                        if i >= f.count-100:
                            receipt = dict(row, **saved, surface='wpf_offscreen', session_id=new,
                                           visible_ms=500020+tick, visible_mono_ms=tick+20)
                            rendered.extend(dict(receipt, type=kind) for kind in ('visible', 'receive'))
                    messages.append(dict(row, preexisting=old, ack_replicated=True, persistence=saved))
                if not pending:
                    kinds = ('stored', 'ack') if role.endswith('-A') else ('receive',)
                    events[role].extend(dict(row, **meta, type=k, stored_mono_ms=100, ack_mono_ms=104)
                                        for k in kinds)
            if not old:
                token = '\n'.join([common['logical_message_id'], *sorted(ids.values())]).encode()
                emit('online-confirmed', index=i, ids_sha256=hashlib.sha256(token).hexdigest())

        new = uuid4().hex
        for role in f.keys:
            add('LABprevious-'+role, role)
        f.audit('before', records)
        checkpoint()
        emit('reserve', case=case, target=self.target, inputs={k: f.pins[k] for k in ('plan.json', 'before.json')})
        f.write('prestop-events.json', events)
        checkpoint()
        emit('stop-target', role=self.target)
        checkpoint(self.target)
        for i, (marker, sender) in enumerate(samples.items()):
            if i == 200:
                emit('stop-sibling', role='U-A')
                checkpoint(self.target, 'U-A')
                emit('restart-sibling', role='U-A')
                state['U-A'] = dict(pid=12, mono_session=uuid4().hex)
                checkpoint(self.target)
            add(marker, sender, i)
            checkpoint(self.target)
        if case == 'MD-18':
            for _ in range(56):
                checkpoint(self.target, step=30_000)
        f.audit('pending', records)
        f.write('pending-events.json', events)
        checkpoint(self.target)
        elapsed = checks[-1]['at'] - checks[2]['at']
        token = json.dumps(sorted(waiting), separators=(',', ':')).encode()
        emit('recover-target', role=self.target, elapsed_ms=elapsed, pending=hashlib.sha256(token).hexdigest())
        start = checks[-1]['at']+5
        f.write('U-W-launch.json', dict(host_mono_ms=start, previous_pid=11,
                                        previous_mono_session=previous['mono_session']))
        state[self.target] = dict(pid=12, mono_session=new)
        f.write('U-W-ready.json', dict(ok=True, pid=12, mono_session=new, session_id=new, local_n3=False,
                                       device_key_id=f.keys[self.target], surface='wpf_offscreen'))
        f.write(self.inspect, dict(id='t'+uuid4().hex, ok=True, session_id=new, message_count=len(messages),
                                   preexisting_count=4, duplicate_logical_messages=0, duplicate_envelopes=0,
                                   messages=messages[::-1]))
        f.write('U-W-probe.json', dict(host_send_ms=start+12500, host_receive_ms=start+12502,
                                       device_ms=12500, mono_session=new))
        checkpoint(step=13000)
        for r in records:
            if not r['terminal']:
                r.update(observed_state='delivered', result=dict(outcome='delivered', received_at='100'), terminal=True)
        f.audit('after', records)
        events[self.target].extend(rendered)
        f.write('events.json', events)
        checkpoint()
        emit('reconciled', messages=f.count, formal_case_passed=False)
        self.write_journal()
        f.write(self.probes, dict(checks=checks, attempted=f.count, vm=[[-2, 2, 4]]*f.count, formal_case_passed=False))

    def write_journal(self):
        self.journal[0]['inputs'] = {k: self.f.pins[k] for k in observation.backlog.FINAL_FILES[:2]}
        self.journal[-1]['inputs'] = {k: self.f.pins[k] for k in observation.backlog.FINAL_FILES}
        raw = b''.join(json.dumps(row).encode()+b'\n' for row in self.journal)
        (self.f.batch/plan.JOURNAL).write_bytes(raw)
        self.f.pins[plan.JOURNAL] = synthetic.digest(raw)

    def analyze(self):
        return observation.analyze(self.f.batch, self.case, self.target,
                                   expected_sha256=self.f.pins, device_keys=self.f.keys)

    def reject(self):
        with self.assertRaisesRegex(ValueError, '^invalid Windows mixed observation$'):
            self.analyze()

    def mutate(self, name, change):
        raw = (self.f.batch/name).read_bytes()
        data = json.loads(raw)
        change(data)
        self.f.write(name, data)
        self.write_journal()
        try:
            self.reject()
        finally:
            self.f.write(name, json.loads(raw))
            self.write_journal()

    def test_snapshots_cover_more_than_the_rendered_window(self):
        for case, count, n in [('MD-15', 220, 228), ('MD-18', 120, 182)]:
            with self.subTest(case=case):
                self.prepare(case)
                before = {p.name: p.read_bytes() for p in self.f.batch.iterdir()}
                result = self.analyze()
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.f.batch.iterdir()})
                self.assertEqual(set(observation.files(self.target)), self.f.pins.keys())
                self.assertEqual(result['input_sha256'], self.f.pins)
                self.assertEqual(result['stored'], count)
                self.assertEqual(result['confirmed'], count)
                self.assertEqual(result['online_receipts'], 2*count)
                self.assertEqual(result['checkpoints'], n)
                self.assertEqual(result['target_missing_visible'], count-100)
                self.assertEqual(result['first_100_last_upper_ms'], 10000)
                self.assertEqual(result['upper_ms']['max_ms'], 11004)
                for flag in ('formal_case_passed', 'deployment_verified', 'signatures_reverified',
                             'physical_stop_verified', 'real_screen_verified'):
                    self.assertIs(result[flag], False)
                for value in [*self.f.keys.values(), 'LABMIX', str(self.f.batch)]:
                    self.assertNotIn(value, json.dumps(result))

    def test_missing_commit_beyond_100_or_hidden_ack(self):
        self.prepare('MD-15')
        self.mutate(self.inspect, lambda x: x['messages'][119].update(persistence=None))
        self.mutate(self.inspect, lambda x: x['messages'][119]['persistence'].pop('ack_mono_ms'))
        self.mutate(self.inspect, lambda x: x['messages'][119].update(ack_replicated=False))

    def test_sealed_target_session_and_inspection(self):
        self.prepare()
        self.mutate('U-W-launch.json', lambda x: x.update(previous_pid=13))
        self.mutate('U-W-launch.json', lambda x: x.update(previous_mono_session=uuid4().hex))
        self.mutate('U-W-ready.json', lambda x: x.update(pid=13))
        self.mutate(self.inspect, lambda x: x.pop('id'))
        self.mutate('prestop-events.json', lambda x: x[self.target].pop())
        self.mutate('U-W-probe.json', lambda x: x.update(host_send_ms=x['host_send_ms']-3000))
        self.mutate('U-W-probe.json', lambda x: x.update(host_receive_ms=x['host_receive_ms']+1000))

    def test_md15_sibling_restart_and_continuity(self):
        self.prepare('MD-15')
        self.mutate(self.probes, lambda x: x['checks'][203].update(stopped=[self.target]))
        self.mutate(self.probes, lambda x: x['checks'][204]['active']['U-A'].update(pid=11))
        self.mutate(self.probes, lambda x: x['checks'][61]['active']['V-W'].update(pid=99))
        self.mutate(self.probes, lambda x: x['checks'].pop(202))
        self.mutate(self.probes, lambda x: x['checks'][1]['active']['V-A'].update(pid=True))

    def test_cross_session_online_event_with_updated_hashes(self):
        self.prepare('MD-15')
        for name in ('pending-events.json', 'events.json'):
            data = json.loads((self.f.batch/name).read_bytes())
            row, = (r for r in data['U-A'] if r['type'] == 'ack' and r['text'] == 'LABMIX-100-V-W')
            row['mono_session'] = data['U-A'][0]['mono_session']
            self.f.write(name, data)
        self.write_journal()
        self.reject()

    def test_late_online_ack_cannot_fill_prelaunch_gap(self):
        self.prepare()

        def remove_ack(data):
            # The final log still has the original ACK and matches the entire
            # pending prefix. It cannot prove this online peer confirmed in time.
            last = data['V-A'].pop()
            self.assertEqual((last['text'], last['type']), ('LABMIX-019-U-A', 'ack'))

        self.mutate('pending-events.json', remove_ack)

    def test_clock_or_checkpoint_gaps(self):
        self.prepare()
        self.mutate('clocks.json', lambda x: x['V-W']['probes'].pop())
        self.mutate(self.probes, lambda x: x['vm'].pop())
        self.mutate(self.probes, lambda x: x['vm'].__setitem__(22, [-312, 312, 624]))
        self.mutate(self.probes, lambda x: x['vm'].__setitem__(25, [140, 144, 4]))
        self.mutate(self.probes, lambda x: x['checks'][141].update(at=x['checks'][140]['at']+75001))
        self.mutate(self.probes, lambda x: x.update(attempted=119))

    def test_journal_binding_and_hold(self):
        self.prepare()
        for index, key, bad in [(-2, 'elapsed_ms', 1799999), (-2, 'pending', 'c'*64),
                                (3, 'ids_sha256', 'b'*64), (2, 'index', False)]:
            previous = self.journal[index][key]
            self.journal[index][key] = bad
            self.write_journal()
            self.reject()
            self.journal[index][key] = previous
        self.write_journal()
        raw = (self.f.batch/plan.JOURNAL).read_bytes()[:-1]
        (self.f.batch/plan.JOURNAL).write_bytes(raw)
        self.f.pins[plan.JOURNAL] = synthetic.digest(raw)
        self.reject()

    def test_v28_vm_failure_or_unpinned_inputs(self):
        self.prepare()
        with self.assertRaises(ValueError):
            observation.files('V-W')
        self.mutate('plan.json', lambda x: x.update(build='windows-live-v28'))
        self.f.pins[self.probes] = '0'*64
        self.reject()
        self.f.pins[self.probes] = synthetic.digest((self.f.batch/self.probes).read_bytes())
        for name in ('vm-wall-failure.json', 'mixed-failure.json'):
            (self.f.batch/name).write_text('{}')
            self.reject()
            (self.f.batch/name).unlink()


if __name__ == '__main__':
    unittest.main()
