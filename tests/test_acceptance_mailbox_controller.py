"""Temporary SQLite replicas and real native receipt signatures; no device I/O."""
from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import acceptance_evidence as ev
from stage1.mailbox_controller import MailboxController, LOGS, ROLES


class MailboxControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dll = Path(os.environ.get('ENVELOPE_HA_FFI_LIBRARY', ROOT/'target/release/envelope_ffi.dll'))
        cls.native = ev.NativeVerifier(cls.dll)
        lib = cls.native.lib

        def invoke(fn, *values):
            fn.argtypes = [ctypes.c_char_p] * len(values)
            fn.restype = ctypes.c_void_p
            ptr = fn(*values)
            try:
                return ev.loads(ctypes.string_at(ptr).decode())['value']
            finally:
                lib.envelope_ffi_free_string(ptr)

        cls.identities = {r: invoke(lib.envelope_ffi_recover_identity, r.encode(),
                          invoke(lib.envelope_ffi_generate_recovery_phrase).encode()) for r in ROLES}
        cls.keys = {r: i['key_id'] for r, i in cls.identities.items()}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.db = self.home/'ha-runtime-test'/'1'
        self.db.mkdir(parents=True)
        self.ready = self.home/'ready.json'
        nodes = [dict(node_id=n, node_incarnation=n + '-1') for n in ('S1', 'S2')]
        self.config = dict(cluster_id='lab-synthetic', control_generation='1', business_nodes=nodes)
        ev.write_new(self.ready, dict(config=self.config, cluster_id='lab-synthetic',
                                     db_root=str(self.db), admin_public='test-only'))
        # The synthetic cluster has no administrator. Stub just its config,
        # never receipt verification, role lookup, WAL capture or inventory.
        original = ev.NativeVerifier.call

        def verify(native, **kwargs):
            if kwargs['op'] == 'verify_config':
                self.assertEqual(kwargs['config'], self.config)
                self.assertEqual(kwargs['admin_public'], 'test-only')
                return {}
            return original(native, **kwargs)
        stub = patch.object(ev.NativeVerifier, 'call', verify)
        stub.start()
        self.addCleanup(stub.stop)
        for item in nodes:
            with closing(self.connect(item['node_id'])) as db, db:
                db.execute('CREATE TABLE ha_meta(singleton, schema_version, identity_json, applied_index)')
                db.execute('CREATE TABLE ha_objects(kind, object_key, version, terminal, value)')
                db.execute('INSERT INTO ha_meta VALUES(1,2,?,1)', (json.dumps(dict(self.config, **item)),))
                for role, identity in self.identities.items():
                    cert = dict(device_id=role, device_contact=ev.loads(identity['contact_json']))
                    member = dict(certificate=cert, owner_key_id=role[0], active=True)
                    db.execute("INSERT INTO ha_objects VALUES('device_member',?,1,0,?)",
                               (role, json.dumps(member)))
        self.ids = [str(uuid4()) for _ in range(4)]
        self.target = 'V-W'
        self.text = 'LAB-CONTROLLER-1'
        self.accessed = []
        self.logs = {(role, name): b'' for role in ROLES for name in LOGS}
        self.sample = {self.text: 'U-A'}
        self.links = [('U-A', 'V-A'), ('U-A', 'U-W'), ('U-A', self.target), ('V-A', self.target)]
        self.message = dict(text=self.text, logical_message_id=uuid4().hex)
        self.control = dict(logical_message_id=uuid4().hex, envelope_id=self.ids[-1],
                            read_set_sha256='b'*64, read_count=1)
        self.rows = {}
        self.guard_ok = True

    def connect(self, node):
        return sqlite3.connect(self.db/(node+'.sqlite3'))

    def guard(self):
        if not self.guard_ok:
            raise RuntimeError('lease ended')
        return True

    def controller(self, zero=False, offline=True, name='batch', previous=None):
        if not zero and previous is None:
            dry = self.controller(zero=True, name='preflight')
            dry.begin()
            previous = (dry.folder, dry.finish()[1]['after-report.json'])
        def fetch(role, name):
            self.accessed.append(role)
            return self.logs[role, name]
        return MailboxController(self.home/name, previous=previous, ready=self.ready, native=self.dll,
            candidate_sha256='c'*64, keys=self.keys, samples={} if zero else self.sample,
            guard=self.guard, read_log=fetch, offline=self.target if offline and not zero else None)

    def append(self, role, kind, **fields):
        self.logs[role, LOGS[int(kind.startswith('read_'))]] += (
            json.dumps(dict(type=kind, **fields)) + '\n').encode()

    def mail(self, i, pending=False, deadline='200', tamper=False):
        src, dst = self.links[i]
        eid = self.ids[i]
        fields = dict(envelope_id=eid, sender_key_id=self.keys[src],
                      recipient_key_id=self.keys[dst], envelope_sha256='A'*43)
        record = dict(expired=False, binding=dict(fields, operation_id='send-'+eid, not_after=deadline))
        if not pending:
            result = dict(fields, version=2, outcome='delivered', received_at='100', result_id=uuid4().hex,
                          reason_code='', signature='', result_sequence='1')
            record['result'] = self.native.call(op='sign_result',
                identity_json=self.identities[dst]['identity_json'], result=result)
            if tamper:
                record['result']['signature'] = 'A'*86
        for node in ('S1', 'S2'):
            with closing(self.connect(node)) as db, db:
                db.execute('DELETE FROM ha_objects WHERE object_key=?', (eid,))
                db.execute("INSERT INTO ha_objects VALUES('mailbox',?,1,?,?)",
                           (eid, int(not pending), json.dumps(record)))
                db.execute('UPDATE ha_meta SET applied_index=applied_index+1')

    def dispatch(self, swap=False):
        ids = self.ids[:3]
        if swap:
            ids[0], ids[1] = ids[1], ids[0]
        self.append('U-A', 'send', **self.message,
                    envelope_ids={self.keys[self.links[i][1]]: eid for i, eid in enumerate(ids)})
        self.append('V-A', 'read_sent', **self.control)
        for i, (_, dst) in enumerate(self.links):
            self.mail(i, pending=dst == self.target)
            if dst != self.target:
                self.append(dst, 'stored' if dst.endswith('A') else 'receive',
                            **self.message, stored_ms=100, envelope_id=self.ids[i],
                            direction='incoming' if dst.startswith('V') else 'outgoing')

    def recover(self, **kwargs):
        self.mail(2, **kwargs)
        self.mail(3)
        self.append(self.target, 'receive', **self.message, direction='incoming',
                    stored_ms=101, envelope_id=self.ids[2])
        self.append(self.target, 'read_applied', **self.control)

    def test_pending_then_original_recovery(self):
        run = self.controller()
        run.begin()
        self.dispatch()
        self.accessed.clear()
        interim, _ = run.checkpoint()
        self.assertNotIn(self.target, self.accessed)
        self.assertEqual((interim['pending_business'], interim['pending_read']), (1, 1))
        self.recover()
        final, pins = run.finish()
        self.assertEqual((final['business_envelopes'], final['read_envelopes']), (3, 1))
        self.assertFalse(final['formal_case_passed'])
        self.assertEqual(run.phase, 'closed')
        self.assertTrue(all(ev.sha(run.folder/k) == h for k, h in pins.items()))
        with self.assertRaises(ValueError):
            run.finish()

    def test_zero_send_does_not_issue_any_command(self):
        run = self.controller(zero=True)
        run.begin()
        self.assertEqual(run.finish()[0]['phase'], 'zero')
        with self.assertRaises(FileExistsError):
            self.controller(zero=True).begin()

    def test_steady_batch(self):
        run = self.controller(offline=False)
        run.begin()
        self.dispatch()
        self.recover()
        self.assertEqual(run.finish()[0]['observed_envelopes'], 4)

    def test_reject_rebound_deadline_even_with_signed_result(self):
        run = self.controller()
        run.begin()
        self.dispatch()
        run.checkpoint()
        self.recover(deadline='201')
        with self.assertRaisesRegex(ValueError, 'replaced_or_missing'):
            run.finish()

    def test_fail_on_invalid_signature(self):
        run = self.controller()
        run.begin()
        self.dispatch()
        run.checkpoint()
        self.recover(tamper=True)
        with self.assertRaises(ValueError):
            run.finish()
        self.assertFalse((run.folder/'after-report.json').exists())

    def test_target_key_swap_is_not_a_valid_fanout(self):
        run = self.controller()
        run.begin()
        self.dispatch(swap=True)
        with self.assertRaisesRegex(ValueError, 'wrong_device_binding'):
            run.checkpoint()

    def test_lost_execution_guard_stops_before_capture(self):
        run = self.controller(zero=True)
        run.begin()
        self.accessed.clear()
        self.guard_ok = False
        with self.assertRaises(RuntimeError):
            run.finish()
        self.assertFalse(self.accessed)

    def test_detect_changed_prefix_and_refuse_reentry(self):
        run = self.controller()
        run.begin()
        self.dispatch()
        run.checkpoint()
        self.recover()
        self.logs['U-A', LOGS[0]] = self.logs['U-A', LOGS[0]].replace(b'LAB-', b'BAD-')
        with self.assertRaisesRegex(ValueError, 'rewritten_log'):
            run.finish()
        with self.assertRaisesRegex(ValueError, 'bad_phase'):
            run.finish()

    def test_reject_partial_json_line(self):
        run = self.controller(zero=True)
        run.begin()
        self.logs['U-W', LOGS[1]] += b'{'
        with self.assertRaisesRegex(ValueError, 'partial_log'):
            run.finish()

    def test_reject_mutated_baseline(self):
        run = self.controller()
        run.begin()
        with (run.folder/'before.json').open('ab') as f:
            f.write(b' ')
        with self.assertRaisesRegex(ValueError, 'changed_capture'):
            run.checkpoint()

    def test_hundred_message_outage_with_batched_read(self):
        self.sample = {f'LAB-BULK-{i:03}': 'U-A' for i in range(100)}
        self.links = self.links[:3] * 100 + [self.links[-1]]
        self.ids = [str(uuid4()) for _ in self.links]
        messages = [dict(text=text, logical_message_id=uuid4().hex) for text in self.sample]
        self.control.update(envelope_id=self.ids[-1], read_count=100)
        run = self.controller()
        run.begin()
        for i, msg in enumerate(messages):
            targets = {}
            for j in range(i * 3, i * 3 + 3):
                dst = self.links[j][1]
                targets[self.keys[dst]] = self.ids[j]
                self.mail(j, pending=dst == self.target)
                if dst != self.target:
                    self.append(dst, 'stored' if dst == 'V-A' else 'receive', **msg,
                                stored_ms=100+i, envelope_id=self.ids[j],
                                direction='incoming' if dst == 'V-A' else 'outgoing')
            self.append('U-A', 'send', **msg, envelope_ids=targets)
        self.mail(-1, pending=True)
        self.append('V-A', 'read_sent', **self.control)
        interim, _ = run.checkpoint()
        self.assertEqual((interim['pending_business'], interim['pending_read']), (100, 1))
        for i in reversed(range(100)):
            self.mail(3*i + 2)
            self.append(self.target, 'receive', **messages[i], direction='incoming',
                        stored_ms=400-i, envelope_id=self.ids[3*i + 2])
        self.mail(-1)
        self.append(self.target, 'read_applied', **self.control)
        final, _ = run.finish()
        self.assertEqual((final['business_envelopes'], final['read_references'],
                          final['observed_envelopes'], final['pending_business'],
                          final['pending_read']), (300, 100, 301, 0, 0))

    def test_early_recipient_signature_is_not_offline(self):
        run = self.controller()
        run.begin()
        self.dispatch()
        self.mail(2)
        with self.assertRaisesRegex(ValueError, 'unexpected_early_delivery'):
            run.checkpoint()

    def test_forbid_exporting_unrecognized_payload(self):
        run = self.controller()
        run.begin()
        self.dispatch()
        self.append('V-A', 'stored', text='unexpected')
        with self.assertRaisesRegex(ValueError, 'unexpected_event'):
            run.checkpoint()
        self.assertFalse((run.folder/'pending-events.json').exists())
        self.assertTrue((run.folder/'pending-offsets.json').exists())

    def test_reject_changed_ready_before_second_load(self):
        run = self.controller(zero=True)
        run.begin()
        with self.ready.open('ab') as f:
            f.write(b' ')
        with self.assertRaisesRegex(ValueError, 'changed_lab_inputs'):
            run.finish()

    def test_omit_read_apply_even_after_real_signature(self):
        run = self.controller()
        run.begin()
        self.dispatch()
        run.checkpoint()
        original = self.logs[self.target, LOGS[1]]
        self.recover()
        self.logs[self.target, LOGS[1]] = original
        with self.assertRaisesRegex(ValueError, 'missing_or_mismatched_control'):
            run.finish()

    def test_reaudit_pinned_closed_history_then_detect_gap(self):
        run = self.controller(offline=False)
        run.begin()
        self.dispatch()
        self.recover()
        prior = (run.folder, run.finish()[1]['after-report.json'])
        clean = self.controller(zero=True, name='second', previous=prior)
        clean.begin()
        previous = (clean.folder, clean.finish()[1]['after-report.json'])
        self.append('V-A', 'read_sent', **self.control)
        with self.assertRaisesRegex(ValueError, 'unaccounted_gap'):
            self.controller(zero=True, name='third', previous=previous).begin()

    def test_refuse_unpinned_previous_audit(self):
        dry = self.controller(zero=True)
        dry.begin()
        dry.finish()
        with self.assertRaisesRegex(ValueError, 'changed_predecessor'):
            self.controller(name='second', previous=(dry.folder, '1'*64)).begin()

    def test_no_baseline_laundering(self):
        self.dispatch()
        self.recover()
        with self.assertRaisesRegex(ValueError, 'fresh_zero_required'):
            self.controller(zero=True).begin()

    def test_false_or_unknown_guard_is_a_hard_stop(self):
        for answer in (False, None, 1):
            run = self.controller(zero=True)
            run.guard = lambda: answer
            with self.assertRaisesRegex(ValueError, 'unsafe_session'):
                run.begin()
            self.assertFalse(run.folder.exists())
            self.assertFalse(self.accessed)
