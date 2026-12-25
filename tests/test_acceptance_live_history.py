"""Only synthetic JSON, including old marker formats and background delivery."""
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
import acceptance_live_history as history


class LiveHistory(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.batch, self.check = Path(root.name)/'one', Path(root.name)/'two'
        self.batch.mkdir()
        self.check.mkdir()
        self.out = Path(root.name)/'report.json'
        self.events = {d: [] for d in history.ALL}
        self.inspect = {d: [] for d in history.PC}
        self.inventory = {}
        for i, sender in enumerate(history.ALL):
            marker, logical = f'LAB-old.private-{i}', f'private-id-{i}'
            ids = {d: str(uuid4()) for d in history.ALL if d != sender}
            common = dict(text=marker, logical_message_id=logical)
            self.events[sender].append(dict(common, type='send', envelope_ids={
                f'opaque-{j}': eid for j, eid in enumerate(ids.values())}))
            for device in history.ALL:
                direction = 'outgoing' if device[0] == sender[0] else 'incoming'
                eid = ids.get(device, next(iter(ids.values())))
                row = dict(common, direction=direction, envelope_id=eid)
                if device in history.PC:
                    self.inspect[device].append(dict(row, preexisting=True))
                if device == sender:
                    continue
                self.inventory[eid] = dict(sender=sender, recipient=device, state='delivered',
                                           sha256='c'*64, verified_delivered=True)
                kinds = ['visible', 'receive']
                if device in history.PHONES:
                    kinds = ['stored', 'ack'] + (kinds if i else [])
                self.events[device].extend(dict(row, type=k) for k in kinds)
        replicas = {n: dict(node=n, applied_index=24, inventory=self.inventory, unresolved=[],
                            states=dict(delivered=12), envelopes=12, verified_delivered=12)
                    for n in ('S1', 'S2')}
        audit = dict(formal_case_passed=False, aligned=True, ready_sha256='a'*64, native_sha256='b'*64,
                     replicas=replicas, differences=dict(missing_on_s1=[], missing_on_s2=[], mismatch=[]))
        self.write(self.batch/'after.json', audit)
        self.write(self.batch/'events.json', self.events)
        self.write(self.check/'after.json', dict(audit, expected_count=0, observed_deliveries_verified=False,
                                                 added=[], changed=[], removed=[], regressions=[]))
        self.write(self.check/'plan.json', dict(samples={}))
        for d, rows in self.inspect.items():
            self.write(self.check/(d+'-inspect.json'), dict(ok=True, messages=rows, message_count=4,
                       preexisting_count=4, duplicate_envelopes=0, duplicate_logical_messages=0))

    def write(self, path, obj):
        path.write_text(json.dumps(obj), encoding='utf8')

    def cli(self, out=None):
        trace = io.StringIO()
        with redirect_stdout(trace), redirect_stderr(trace):
            code = history.main(['--batch', str(self.batch), '--check', str(self.check),
                                 '--out', str(out or self.out)])
        self.assertEqual('', trace.getvalue())
        return code

    def test_all_history_and_preexisting_without_invented_visible(self):
        self.assertEqual(0, self.cli())
        raw = self.out.read_bytes()
        result = json.loads(raw)
        self.assertIs(result['formal_case_passed'], False)
        self.assertEqual((4, 12), (result['samples'], result['verified']))
        for d in history.PHONES:
            phones = result['devices'][d]
            self.assertEqual((3, 3, 2, 1), tuple(phones[k] for k in ('stored', 'ack', 'visible', 'without_visible')))
        for d in history.PC:
            self.assertEqual(4, result['devices'][d]['preexisting'])
        self.assertEqual(6, len(result['input_sha256']))
        self.assertEqual(hashlib.sha256((self.batch/'events.json').read_bytes()).hexdigest(),
                         result['input_sha256']['batch/events.json'])
        for needle in ('private', 'LAB', 'opaque', *self.inventory):
            self.assertNotIn(needle.encode(), raw)
        self.assertEqual(2, self.cli())
        self.assertEqual(raw, self.out.read_bytes())
        self.assertEqual(2, self.cli(self.check/'new.json'))
        self.assertFalse((self.check/'new.json').exists())

    def reject(self, path, *changes):
        raw = path.read_bytes()
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                data = json.loads(raw)
                change(data)
                self.write(path, data)
                with self.assertRaisesRegex(ValueError, '^invalid history evidence$'):
                    history.analyze(self.batch, self.check)
        path.write_bytes(raw)

    def test_missing_duplicate_rebound_or_orphan_events(self):
        self.reject(self.batch/'events.json',
                    lambda e: e['U-W'].append(e['U-W'][0]),
                    lambda e: e['U-W'].pop(0),
                    lambda e: e['U-W'].pop(2),
                    lambda e: e['U-A'].pop(1),
                    lambda e: e['V-A'].append(e['V-A'][0]),
                    lambda e: e['U-A'][0].update(text='LABprivate-orphan'),
                    lambda e: e['U-A'][0].update(logical_message_id='private'),
                    lambda e: e['U-A'][0].update(direction='incoming'),
                    lambda e: e['U-A'][0].update(envelope_id=e['V-A'][0]['envelope_id']),
                    lambda e: e['U-W'][0]['envelope_ids'].pop('opaque-1'),
                    lambda e: e['U-W'][0]['envelope_ids'].update({'opaque-0': e['U-A'][0]['envelope_id']}),
                    lambda e: e['U-W'][0].update(logical_message_id='private-id-1'))

    def test_stale_unverified_or_modified_audits(self):
        self.reject(self.check/'plan.json', lambda p: p.update(samples={'LABprivate': 'U-W'}))
        self.reject(self.check/'after.json',
                    lambda a: a.update(changed=['private']),
                    lambda a: a.update(expected_count=False),
                    lambda a: a.update(ready_sha256='d'*64),
                    lambda a: a['replicas']['S2']['inventory'].popitem())
        self.reject(self.batch/'after.json',
                    lambda a: a.update(aligned=False),
                    lambda a: [next(iter(n['inventory'].values())).update(verified_delivered=1)
                               for n in a['replicas'].values()])

    def test_inspect_source_and_recipient_rows(self):
        self.reject(self.check/'U-W-inspect.json',
                    lambda a: a.update(preexisting_count=3),
                    lambda a: a.update(duplicate_envelopes=False),
                    lambda a: a['messages'][0].update(direction='incoming'),
                    lambda a: a['messages'][0].update(preexisting=False),
                    lambda a: a['messages'][0].update(envelope_id='private'),
                    lambda a: a['messages'][2].update(a['messages'][0]),
                    lambda a: a['messages'][1].update(envelope_id=self.events['U-A'][2]['envelope_id']))

    def test_duplicate_json_fields_do_not_leak(self):
        (self.batch/'events.json').write_bytes(b'{"private":0,"private":1}')
        self.assertEqual(2, self.cli())
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
