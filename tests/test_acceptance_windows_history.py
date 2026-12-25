"""Read-only Windows recovery history checks using synthetic captures."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import test_acceptance_mixed_backlog as synthetic
from scripts.stage1 import windows_history as history


def read(folder, name):
    return json.loads((folder/name).read_bytes())


def write(folder, name, data):
    raw = json.dumps(data, separators=(',', ':')).encode()
    (folder/name).write_bytes(raw)
    return synthetic.digest(raw)


def pins(folder, names):
    return {n: synthetic.digest((folder/n).read_bytes()) for n in names}


class WindowsHistory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/'live99'
        self.root.mkdir()
        self.keys = {d: uuid4().hex for d in history.backlog.ROLES}
        self.records, self.snapshots, self.events = [], [], {}

    def append(self, tag='WA', role='U-W', case='MD-18', visible=2):
        f = synthetic.MixedBacklog()
        self.latest = f.batch = self.root/('batch-'+tag)
        f.batch.mkdir()
        f.keys = self.keys
        previous = self.records
        old_ids = {r['binding']['envelope_id'] for r in previous}
        audit, save = f.audit, f.write

        def combined(phase, rows):
            if previous:
                rows = previous + [r for r in rows if not r['old']]
            audit(phase, rows)
            if phase == 'after':
                self.records = deepcopy(rows)

        def capture(name, obj):
            if old_ids and name in ('before.json', 'pending.json', 'after.json'):
                # The fixture's "old" flag is part of its row fingerprint.
                # Compute later deltas without rewriting immutable old rows.
                ids = obj['replicas']['S1']['inventory'].keys()
                obj['added'] = sorted(ids if name == 'before.json' else ids-old_ids)
            if name.endswith('events.json'):
                obj = {d: self.events.get(d, []) + [
                    dict(r, text=r['text'].replace('LABMIX-', 'LAB'+tag+'-')) for r in rows
                    if not previous or r['text'] != 'LABprevious'] for d, rows in obj.items()}
            if name == 'plan.json':
                obj = dict(obj, build='windows-live-v29', samples={
                    m.replace('LABMIX-', 'LAB'+tag+'-'): s for m, s in obj['samples'].items()})
            save(name, obj)

        f.write, f.audit = capture, combined
        f.fixture(case, role)
        self.plan = read(f.batch, 'plan.json')
        self.events = read(f.batch, 'events.json')
        inventory = read(f.batch, 'after.json')['replicas']['S1']['inventory']
        self.messages = history.history._messages(self.events, inventory)
        if role in history.archive.PC:
            session = uuid4().hex
            save(role+'-launch.json', dict(host_mono_ms=150000, previous_pid=12,
                                            previous_mono_session=uuid4().hex))
            save(role+'-ready.json', dict(ok=True, pid=13, device_key_id=self.keys[role], local_n3=False,
                                           mono_session=session, session_id=session, surface='wpf_offscreen'))
            save(role+'-probe.json', dict(host_send_ms=161000, host_receive_ms=161004, device_ms=11000,
                                           mono_session=session))
            snapshot = self.inspect(role, session, restarting=True)
            save(role+'-inspect.json', snapshot)
            self.events[role] = read(f.batch, 'pending-events.json')[role]
            for row in [r for r in snapshot['messages'] if not r['preexisting']][:visible+1]:
                obs = {k: row[k] for k in ('text', 'envelope_id', 'logical_message_id', 'direction')}
                obs.update(row['persistence'], session_id=session, surface='wpf_offscreen',
                           visible_ms=500250, visible_mono_ms=3000)
                # One receipt has a UI stamp but no independently logged visible event.
                if visible:
                    self.events[role].append(dict(obs, type='visible'))
                    visible -= 1
                self.events[role].append(dict(obs, type='receive'))
            save('events.json', self.events)
            self.snapshots.append(history.Snapshot(f.batch, case, role, f.pins))
        self.latest_pins = pins(self.latest, history.LATEST_FILES)

    def inspect(self, role, session, *, restarting=False):
        messages = []
        for m, (sender, logical, targets) in self.messages.items():
            eid = targets[role] if sender != role else next(iter(targets.values()))
            new = restarting and m in self.plan['samples']
            saved = None
            if new:
                saved = dict(mono_session=session, stored_mono_ms=1000, ack_mono_ms=1004,
                             stored_ms=500000, ack_ms=500004)
            messages.append(dict(text=m, logical_message_id=logical, envelope_id=eid,
                                 direction='outgoing' if sender[0] == role[0] else 'incoming',
                                 preexisting=not new, ack_replicated=sender != role, persistence=saved))
        return dict(ok=True, session_id=session, message_count=len(messages),
                    preexisting_count=sum(r['preexisting'] for r in messages),
                    duplicate_envelopes=0, duplicate_logical_messages=0, messages=messages[::-1])

    def restart(self):
        self.check = self.root/'batch-CHECK91'
        self.check.mkdir()
        write(self.check, 'plan.json', dict(self.plan, samples={}, apk_sha256=None))
        final = read(self.latest, 'after.json')
        before = dict(final, expected_count=None, baseline_sha256=None,
                      added=sorted(final['replicas']['S1']['inventory']))
        digest = write(self.check, 'before.json', before)
        write(self.check, 'after.json', dict(before, baseline_sha256=digest, expected_count=0,
                                            observed_deliveries_verified=False, added=[]))
        for d in history.archive.PC:
            write(self.check, d+'-inspect.json', self.inspect(d, uuid4().hex))
        self.check_pins = pins(self.check, history.CHECK_FILES)

    def analyze(self, snapshots=None):
        return history.analyze(self.latest, self.check, expected_sha256=self.latest_pins,
                               check_sha256=self.check_pins, device_keys=self.keys,
                               snapshots=self.snapshots if snapshots is None else snapshots)

    def reject(self, folder, name, change):
        path = folder/name
        original = path.read_bytes()
        data = json.loads(original)
        change(data)
        digest = write(folder, name, data)
        affected = [s.expected_sha256 for s in self.snapshots if s.batch == folder]
        if folder == self.latest:
            affected.append(self.latest_pins)
        if folder == self.check:
            affected.append(self.check_pins)
        affected = [p for p in affected if name in p]
        self.assertTrue(affected)
        for p in affected:
            p[name] = digest
        try:
            with self.assertRaisesRegex(ValueError, '^invalid Windows history evidence$'):
                self.analyze()
        finally:
            path.write_bytes(original)
            for p in affected:
                p[name] = synthetic.digest(original)

    def test_single_snapshot_and_new_inspection(self):
        self.append()
        self.restart()
        before = {f: f.read_bytes() for f in self.root.rglob('*.json')}
        result = self.analyze()
        self.assertEqual(before, {f: f.read_bytes() for f in self.root.rglob('*.json')})
        self.assertEqual((result['samples'], result['verified']), (121, 363))
        target = result['devices']['U-W']
        self.assertEqual((target['preexisting'], target['snapshot_commits']), (121, 120))
        self.assertEqual((target['snapshot_only_commits'], target['snapshot_missing_visible']), (117, 118))
        self.assertEqual((target['receive'], target['visible'], target['without_visible']), (4, 2, 119))
        self.assertEqual(result['devices']['V-W']['snapshot_only_commits'], 0)
        self.assertFalse(result['formal_case_passed'] or result['deployment_verified']
                         or result['signatures_reverified'])
        for secret in [*self.keys.values(), 'LABWA-', str(self.root), 'stored_ms', 'stored_mono_ms',
                       read(self.latest, 'U-W-ready.json')['session_id']]:
            self.assertNotIn(secret, json.dumps(result))

    def test_alternating_targets_then_ordinary_batch(self):
        self.append()
        self.append('WB', 'V-W', 'MD-15', 0)
        self.append('PH', 'V-A')
        self.restart()
        result = self.analyze()
        self.assertEqual((result['samples'], result['verified']), (461, 1383))
        self.assertEqual(result['devices']['V-W']['snapshot_missing_visible'], 220)
        self.assertEqual(result['devices']['U-W']['snapshot_missing_visible'], 118)
        for d in history.archive.PC:
            self.assertEqual(result['devices'][d]['preexisting'], 461)
        for chain in ([], self.snapshots[:1], self.snapshots[1:], self.snapshots[::-1],
                      self.snapshots + self.snapshots[:1]):
            with self.assertRaises(ValueError):
                self.analyze(chain)

    def test_repeated_target_requires_each_distinct_snapshot(self):
        self.append()
        self.append('WB', 'U-W', 'MD-15', 0)
        self.restart()
        result = self.analyze()['devices']['U-W']
        self.assertEqual(result['snapshot_commits'], 340)
        self.assertEqual(result['snapshot_missing_visible'], 338)
        with self.assertRaises(ValueError):
            self.analyze(self.snapshots[1:])

    def test_new_check_cannot_supply_or_overwrite_persistence_evidence(self):
        self.append()
        self.restart()
        original = read(self.latest, 'U-W-inspect.json')
        self.reject(self.check, 'U-W-inspect.json', lambda d: d.update(session_id=original['session_id']))
        old = read(self.latest, 'U-W-launch.json')['previous_mono_session']
        self.reject(self.check, 'U-W-inspect.json', lambda d: d.update(session_id=old))
        for name, value in [('ack_replicated', False), ('logical_message_id', uuid4().hex),
                            ('preexisting', False), ('envelope_id', str(uuid4())),
                            ('persistence', original['messages'][0]['persistence'])]:
            self.reject(self.check, 'U-W-inspect.json', lambda d: d['messages'][0].update({name: value}))
        self.reject(self.check, 'V-W-inspect.json', lambda d: d['messages'].pop())
        self.reject(self.latest, 'U-W-inspect.json', lambda d: d['messages'][0].update(persistence=None))
        self.reject(self.latest, 'U-W-probe.json', lambda d: d.update(device_ms=95000))

    def test_sender_cannot_switch_which_envelope_was_persisted(self):
        self.append()
        self.append('WB', 'V-W')
        self.restart()
        original = read(self.latest, 'V-W-inspect.json')
        row = next(r for r in original['messages'] if self.messages[r['text']][0] == 'V-W')
        substitute = next(i for i in self.messages[row['text']][2].values() if i != row['envelope_id'])
        def swap(inspect):
            found = next(r for r in inspect['messages'] if r['text'] == row['text'])
            found['envelope_id'] = substitute
        self.reject(self.check, 'V-W-inspect.json', swap)

    def test_reject_wrong_context_or_unverified_delta(self):
        self.append()
        self.restart()
        self.reject(self.check, 'plan.json', lambda d: d.update(samples={'LABnew': 'U-W'}))
        self.reject(self.check, 'plan.json', lambda d: d.update(build='windows-live-v31'))
        self.reject(self.check, 'plan.json', lambda d: d['hashes'].update({'Envelope.Windows.dll': 'a'*64}))
        self.reject(self.check, 'after.json', lambda d: d.update(expected_count=False))
        self.reject(self.check, 'after.json', lambda d: d['replicas']['S1'].update(verified_delivered=0))
        self.reject(self.latest, 'pending.json', lambda d: d.update(baseline_sha256='a'*64))
        self.reject(self.latest, 'after.json', lambda d: d.update(observed_deliveries_verified=False))
        self.reject(self.latest, 'events.json', lambda d: d['V-W'].pop())
        self.snapshots[0].expected_sha256.pop('U-W-probe.json')
        with self.assertRaises(ValueError):
            self.analyze()

    def test_other_markers_and_late_events_never_gain_credit(self):
        self.append()
        original = self.latest
        self.append('PC', 'U-A')
        self.restart()
        def remove(rows, role, kind):
            rows[role].remove(next(r for r in rows[role] if r['type'] == kind and r['text'].startswith('LABPC-')))
        self.reject(self.latest, 'events.json', lambda d: remove(d, 'U-W', 'receive'))
        self.reject(self.latest, 'events.json', lambda d: remove(d, 'V-A', 'ack'))
        self.reject(self.latest, 'events.json', lambda d: d['U-W'][0].update(extra='not-original'))
        receipt = read(original, 'events.json')['U-W'][-1]
        self.reject(self.latest, 'events.json', lambda d: d['U-W'].append(dict(receipt, type='visible')))
        self.reject(original, 'plan.json', lambda d: d.update(apk_sha256='e'*64))
        path = original/'U-W-inspect.json'
        path.write_bytes(path.read_bytes()+b' ')
        with self.assertRaises(ValueError):
            self.analyze()


if __name__ == '__main__':
    unittest.main()
