"""Synthetic checks for a stopped, fully submitted Windows outage."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_live_interrupted as interrupted
from test_acceptance_live_archive import digest, record, snapshot


class Interrupted(unittest.TestCase):
    def setUp(self):
        self.ids = {str(i) for i in range(100)}
        self.pending = {key: dict(recipient='U-W', state='pending', sha256='a'*64,
                                  verified_delivered=False, sender='V-A') for key in self.ids}
        self.pending['old'] = dict(recipient='U-A', state='delivered', verified_delivered=True,
                                   sha256='b'*64, sender='V-A')
        self.final = {key: dict(v, state='delivered', verified_delivered=True, sha256='b'*64)
                      for key, v in self.pending.items()}
        self.original = {key: [dict(type='receive', text='old')] for key in interrupted.archive.ALL}
        self.resumed = deepcopy(self.original)
        self.resumed['U-W'].extend(dict(type='receive', text=key, envelope_id=key)
                                   for key in sorted(self.ids))

    def test_only_pending_rows_change(self):
        self.assertEqual(interrupted.transition(self.pending, self.final, 'U-W'), self.ids)
        for bad in (dict(state='expired'), dict(verified_delivered=False), dict(recipient='V-W'),
                    dict(sha256='a'*64), dict(sender='U-A')):
            changed = self.final | {'1': self.final['1'] | bad}
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                interrupted.transition(self.pending, changed, 'U-W')

    def test_no_extra_new_or_replaced_previously_verified_rows(self):
        for bad in (self.final | {'old': self.final['old'] | dict(sha256='c'*64)},
                    self.final | {'extra': self.final['old']},
                    {k: v for k, v in self.final.items() if k != '1'}):
            with self.assertRaises(ValueError):
                interrupted.transition(self.pending, bad, 'U-W')

    def check_append(self, recovered):
        interrupted.appended_events(self.original, recovered, 'U-W', self.ids, self.ids)

    def test_visible_is_optional_and_cannot_replace_a_receipt(self):
        self.check_append(self.resumed)
        self.resumed['U-W'][-1]['type'] = 'visible'
        with self.assertRaises(ValueError):
            self.check_append(self.resumed)

    def test_no_rewrite_extra_sends_duplicate_or_replaced_event(self):
        for role, edit in [('V-A', lambda rows: rows.clear()),
                           ('V-A', lambda rows: rows.append(dict(type='send'))),
                           ('U-W', lambda rows: rows.append(rows[-1])),
                           ('U-W', lambda rows: rows[-1].update(envelope_id='0')),
                           ('U-W', lambda rows: rows[-1].update(text='unexpected'))]:
            recovered = deepcopy(self.resumed)
            edit(recovered[role])
            with self.assertRaises(ValueError):
                self.check_append(recovered)


class WatchdogCapture(unittest.TestCase):
    def write(self, path, data):
        path.write_text(json.dumps(data), encoding='utf-8')

    def bind(self):
        self.binding = dict(batch='OFF19', plan_sha256=digest(self.batch/'plan.json'),
                            before_sha256=digest(self.batch/'before.json'),
                            cut_sha256=digest(self.batch/'n3-cut-ack.json'),
                            reason_sha256=digest(self.capture/'reason.json'),
                            after_sha256=digest(self.capture/'after.json'),
                            events_sha256=digest(self.capture/'events.json'))
        self.write(self.capture/'binding.json', self.binding)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.batch, self.capture, self.recovery, self.check = (
            self.root/name for name in ('batch-OFF19', 'capture-OFF19', 'drain', 'inspect'))
        for folder in (self.batch, self.capture, self.recovery, self.check):
            folder.mkdir()
        self.out = self.root/'report.json'
        self.args = ['--batch',str(self.batch),'--recovery',str(self.recovery),'--check',str(self.check),
                     '--out',str(self.out),'--target','U-W']
        self.flag = ['--watchdog-capture',str(self.capture)]
        self.cut = dict(session_id='f'*32, action='cut', wall_ms=1000, mono_ms=500,
                        aborted=1, rejected=0, rejected_38443=0, rejected_38444=0)
        self.write(self.batch/'n3-cut-ack.json', self.cut)
        self.write(self.capture/'reason.json', dict(device='U-A', error='device_busy_or_lock_unavailable'))
        samples = {f'LABOFF19-{i:03d}-V-A':'V-A' for i in range(100)}
        hashes = {k:'b'*64 for k in interrupted.archive.BUILDS | {'Envelope.Windows.LabRelay.dll'}}
        self.write(self.batch/'plan.json', dict(build='windows-live-v28', hashes=hashes,
                                               apk_sha256='c'*64, samples=samples))
        self.events = {d:[] for d in interrupted.archive.ALL}
        stored = {d:[] for d in interrupted.archive.PC}
        self.pending, self.final = {}, {}
        received = []
        for marker in ['LABprior', *samples]:
            old = marker == 'LABprior'
            common = dict(text=marker, logical_message_id=uuid4().hex)
            ids = {d:str(uuid4()) for d in self.events if d != 'V-A'}
            self.events['V-A'].append(dict(common, type='send', envelope_ids=ids))
            for role,eid in ids.items():
                delayed = not old and role == 'U-W'
                self.pending[eid] = record('V-A', role, not delayed)
                self.final[eid] = record('V-A', role, True)
                if delayed:
                    self.pending[eid]['sha256'] = 'f'*64
                row = dict(common, envelope_id=eid, direction='outgoing' if role[0]=='V' else 'incoming')
                if role in stored:
                    stored[role].append(dict(row, preexisting=True))
                    (received if delayed else self.events[role]).append(dict(row, type='receive'))
                else:
                    self.events[role].extend(dict(row, type=kind) for kind in ('stored', 'ack'))
            if old:
                self.start = deepcopy(self.events)
                self.write(self.batch/'start-events.json', self.start)
                self.write(self.batch/'before.json', snapshot(self.final))
        baseline = self.batch/'before.json'
        self.write(self.capture/'after.json', snapshot(self.pending, baseline, 300))
        self.write(self.capture/'events.json', self.events)
        self.recovered = deepcopy(self.events)
        self.recovered['U-W'].extend(received)
        self.write(self.recovery/'events.json', self.recovered)
        self.write(self.recovery/'after.json', snapshot(self.final, baseline, 300))
        self.write(self.check/'plan.json', dict(samples={}))
        self.write(self.check/'after.json', snapshot(self.final, self.recovery/'after.json', 0))
        for d,rows in stored.items():
            self.write(self.check/(d+'-inspect.json'), dict(ok=True, messages=rows, message_count=101,
                       preexisting_count=101, duplicate_envelopes=0, duplicate_logical_messages=0))
        self.bind()

    def test_explicit_capture_only_hashes_separate_no_timing_or_rewrite(self):
        self.assertEqual(interrupted.main(self.args), 2)
        raw = {p:digest(p) for p in self.batch.iterdir()}
        self.assertEqual(interrupted.main(self.args+self.flag), 0)
        data = json.loads(self.out.read_bytes())
        self.assertTrue(data['watchdog_capture'])
        self.assertFalse(data['formal_case_passed'] or data['timing_available'])
        self.assertEqual(data['newly_verified'], 100)
        self.assertEqual(data['history']['verified'], 303)
        for folder,scope in [(self.batch,'original'),(self.capture,'capture'),(self.recovery,'recovery')]:
            for f in folder.iterdir():
                self.assertEqual(data['input_sha256'][scope+'/'+f.name], digest(f))
        self.assertEqual(raw, {p:digest(p) for p in self.batch.iterdir()})
        self.assertEqual(interrupted.main(self.args+self.flag), 2)

    def test_legacy_outage_reconciliation_remains_available(self):
        self.write(self.batch/'failure.json',dict(step='outage'))
        self.write(self.batch/'events.json', self.events)
        self.write(self.batch/'after.json', snapshot(self.pending,self.batch/'before.json',300))
        self.assertEqual(interrupted.main(self.args+self.flag), 2)
        self.assertEqual(interrupted.main(self.args), 0)
        self.assertNotIn('watchdog_capture', json.loads(self.out.read_bytes()))

    def test_no_replacement_resume_or_alternate_reason(self):
        for name in ('failure.json','events.json','after.json','outage.json','outage-resume.tmp',
                     'n3-resume.json','n3-resume-ack.json'):
            with self.subTest(name=name):
                path = self.batch/name
                self.write(path,{})
                self.assertEqual(interrupted.main(self.args+self.flag),2)
                path.unlink()
        self.write(self.capture/'reason.json', dict(device='V-A',error='device_busy_or_lock_unavailable'))
        self.bind()
        self.assertEqual(interrupted.main(self.args+self.flag),2)

    def test_all_binding_fields_exact_and_capture_read_only(self):
        for key in (*self.binding,'unknown'):
            with self.subTest(key=key):
                self.write(self.capture/'binding.json',dict(self.binding,**{key:'bad'}))
                self.assertEqual(interrupted.main(self.args+self.flag),2)
        self.bind()
        self.assertEqual(interrupted.main(self.args+self.flag+['--out',str(self.capture/'new.json')]),2)
        self.assertFalse((self.capture/'new.json').exists())
        other = self.root/'capture-OFF20'
        self.capture.rename(other)
        self.assertEqual(interrupted.main(self.args+['--watchdog-capture',str(other)]),2)

    def test_verify_prior_prefix_for_every_device_and_real_cut(self):
        for role in self.start:
            changed = deepcopy(self.start)
            changed[role][0]['unexpected'] = True
            self.write(self.batch/'start-events.json',changed)
            self.assertEqual(interrupted.main(self.args+self.flag),2)
        self.write(self.batch/'start-events.json', self.start)
        self.write(self.batch/'n3-cut-ack.json',dict(self.cut,action='resume'))
        self.bind()
        self.assertEqual(interrupted.main(self.args+self.flag),2)

    def test_reject_invalid_inventory_even_when_rebound(self):
        wrong = deepcopy(self.pending)
        next(row for row in wrong.values() if not row['verified_delivered'])['recipient']='V-W'
        self.write(self.capture/'after.json', snapshot(wrong,self.batch/'before.json',300))
        self.bind()
        self.assertEqual(interrupted.main(self.args+self.flag),2)

    def test_unchanged_recovery_history_checks(self):
        self.write(self.check/'plan.json',dict(samples={'attempt':'V-A'}))
        self.assertEqual(interrupted.main(self.args+self.flag),2)
        self.write(self.check/'plan.json',dict(samples={}))
        self.recovered['U-W'].pop()
        self.write(self.recovery/'events.json',self.recovered)
        self.assertEqual(interrupted.main(self.args+self.flag),2)


if __name__ == '__main__':
    unittest.main()
