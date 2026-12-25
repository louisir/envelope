"""Meaningful negative gates for the offline acceptance helpers; uses real Rust FFI."""
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import acceptance_evidence as ev
import acceptance_source as src


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = ev.read(ROOT/'tests/fixtures/ha-v2/vectors.json')
        cls.docs = {x['name']: x['document'] for x in cls.v['valid']}
        cls.native = ev.NativeVerifier(os.environ.get('ENVELOPE_HA_FFI_LIBRARY', ROOT/'target/release/envelope_ffi.dll'))

    def setUp(self):
        b = copy.deepcopy(self.v['binding'])
        self.expected = {'schema_version': 1, 'run_id': 'LOCAL', 'case_instance': 'MD-14-fixture',
            'cluster_id': self.docs['cluster_config']['cluster_id'], 'deliveries': [
                {'source_account_id': 'fixture-source-root', 'recipient_account_id': 'fixture-recipient-root',
                 'logical_message_id': 'logical-1', 'binding': b, 'required_outcome': 'delivered',
                 'required_storage': 'replicated'}]}
        self.record = {'binding': copy.deepcopy(b), 'logical_message_id': 'logical-1',
            'observed_state': 'delivered', 'result': copy.deepcopy(self.docs['recipient_delivered']),
            'contact': copy.deepcopy(self.v['recipient_contact']), 'receipt': copy.deepcopy(self.docs['commit_receipt'])}
        self.actual = {'schema_version': 1, 'run_id': 'LOCAL', 'case_instance': 'MD-14-fixture',
            'source_id': 'S1', 'scope': {'cluster_id': self.expected['cluster_id']}, 'records': [self.record]}
        self.trust = {'config': self.docs['cluster_config'], 'admin_public': self.v['administrator_public'],
                      'verification_time_ms': str(self.v['now_ms'])}

    def run_report(self, actuals=None):
        return ev.reconcile(self.expected, actuals or [self.actual], self.native, self.trust)

    def test_real_signatures_and_exact_device_binding_pass_but_never_formal_case(self):
        result = self.run_report()
        self.assertTrue(result['delivery_reconciliation_passed'])
        self.assertFalse(result['formal_case_passed'])

    def test_tampered_result_does_not_pass_even_with_good_storage_receipt(self):
        self.record['result']['signature'] = 'A'*86
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])

    def test_plain_delivered_label_is_not_a_proof(self):
        self.record['result'] = None
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])

    def test_exact_deadline_cannot_count_as_delivered(self):
        self.record['receipt'] = None
        self.expected['deliveries'][0]['required_storage'] = 'none'
        for binding in (self.record['binding'], self.expected['deliveries'][0]['binding']):
            binding['not_after'] = self.record['result']['received_at']
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])

    def test_empty_android_baseline_acquires_cluster_from_first_send(self):
        self.actual['source_kind'] = 'android_sqlite_snapshot'
        baseline = copy.deepcopy(self.actual)
        baseline['records'] = []
        baseline['scope']['cluster_id'] = None
        delta = ev.changes_since(self.actual, baseline)
        self.assertTrue(self.run_report([delta])['delivery_reconciliation_passed'])
        baseline['scope']['cluster_id'] = 'different'
        with self.assertRaises(ValueError): ev.changes_since(self.actual, baseline)

    def test_public_fields_reject_nested_values(self):
        with self.assertRaises(ValueError):
            ev.pick({'display_name': {'signing_secret': 'private'}}, ev.CONTACT)

    def test_mailbox_and_detached_results_obey_sequence_and_terminal_state(self):
        binding = self.record['binding']
        first = dict(self.record['result'], outcome='deferred', result_id='a', result_sequence='1')
        last = dict(self.record['result'], result_id='b', result_sequence='2')
        self.assertEqual(ev.merge_results(first, last, binding), last)
        self.assertEqual(ev.merge_results(last, first, binding), last)
        for conflict in [dict(first, result_id='b'), dict(first, result_sequence='2'),
                         dict(first, outcome='rejected'), dict(first, envelope_id='another')]:
            with self.assertRaises(ValueError):
                ev.merge_results(last, conflict, binding)
        with self.assertRaises(ValueError):
            ev.merge_results(None, dict(last, envelope_id='another'), binding)

    def test_replicas_must_agree_on_signed_result_history_even_for_equal_labels(self):
        # Derive the test identity from the same public BIP39 vector as the Rust tests.
        recover = self.native.lib.envelope_ffi_recover_identity
        recover.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        recover.restype = ctypes.c_void_p
        ptr = recover(b'Acceptance', b'abandon '*23 + b'art')
        self.assertTrue(ptr)
        try:
            identity = ev.loads(ctypes.string_at(ptr).decode())['value']
        finally:
            self.native.lib.envelope_ffi_free_string(ptr)
        wanted = self.expected['deliveries'][0]
        wanted['required_storage'] = 'none'
        wanted['binding']['recipient_key_id'] = identity['key_id']
        self.record.update(contact=ev.loads(identity['contact_json']), binding=wanted['binding'], receipt=None)
        def signed(sequence, identifier, outcome='delivered'):
            result = dict(self.record['result'], recipient_key_id=identity['key_id'], result_sequence=str(sequence),
                          result_id=identifier, outcome=outcome, reason_code='' if outcome == 'delivered' else 'BUSY')
            return self.native.call(op='sign_result', identity_json=identity['identity_json'], result=result)
        self.record['result'] = signed(2, 'final')
        other = copy.deepcopy(self.actual)
        other['source_id'] = 'S2'
        other['records'][0]['result'] = signed(1, 'prior', 'deferred')
        self.assertTrue(self.run_report([self.actual, other])['delivery_reconciliation_passed'])
        for conflict in (signed(1, 'prior'), signed(2, 'fork'), signed(3, 'late', 'deferred'),
                         signed(1, 'final', 'deferred')):
            other['records'][0]['result'] = conflict
            for order in ([self.actual, other], [other, self.actual]):
                report = self.run_report(order)
                self.assertFalse(report['delivery_reconciliation_passed'])
                self.assertIn('conflicting_signed_result_history', report['deliveries'][0]['missing'])

    def test_scope_and_required_sources_reject_malformed_labels(self):
        for sources in ('S1', ['S1', 'S1'], [False], ['  '], {}):
            self.expected['deliveries'][0]['required_sources'] = sources
            with self.assertRaises(ValueError):
                self.run_report()
        self.expected['deliveries'][0]['required_sources'] = ['S1']
        self.actual['schema_version'] = True
        with self.assertRaises(ValueError):
            self.run_report()

    def test_one_device_result_cannot_cover_other_device(self):
        other = copy.deepcopy(self.expected['deliveries'][0])
        other['binding']['recipient_key_id'] = 'another-device'
        self.expected['deliveries'].append(other)
        result = self.run_report()
        self.assertEqual(result['matched_count'], 1)
        self.assertFalse(result['delivery_reconciliation_passed'])

    def test_duplicate_in_one_source_fails_but_same_evidence_across_nodes_is_allowed(self):
        second = copy.deepcopy(self.actual); second['source_id'] = 'S2'
        self.assertTrue(self.run_report([self.actual, second])['delivery_reconciliation_passed'])
        self.actual['records'].append(copy.deepcopy(self.record))
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])

    def test_ciphertext_and_deadline_conflicts_fail(self):
        for field, value in [('envelope_sha256', ev.binding({**self.record['binding'], 'envelope_sha256': 'A'*43})['envelope_sha256']),
                             ('not_after', '1')]:
            with self.subTest(field=field):
                actual = copy.deepcopy(self.actual)
                actual['records'][0]['binding'][field] = value
                self.assertFalse(self.run_report([actual])['delivery_reconciliation_passed'])

    def test_empty_and_duplicate_expected_sets_rejected(self):
        self.expected['deliveries'].append(copy.deepcopy(self.expected['deliveries'][0]))
        with self.assertRaises(ValueError): self.run_report()
        self.expected['deliveries'] = []
        with self.assertRaises(ValueError): self.run_report()

    def test_cross_run_case_cluster_and_duplicate_sources_rejected(self):
        for field in ('run_id', 'case_instance'):
            other = copy.deepcopy(self.actual); other[field] = 'wrong'
            with self.assertRaises(ValueError): self.run_report([other])
        other = copy.deepcopy(self.actual); other['scope']['cluster_id'] = 'wrong'
        with self.assertRaises(ValueError): self.run_report([other])
        with self.assertRaises(ValueError): self.run_report([self.actual, self.actual])

    def test_wrong_pinned_administrator_rejected(self):
        self.trust['admin_public'] = self.v['recipient_contact']['signing_public']
        with self.assertRaises(ValueError): self.run_report()

    def test_local_database_state_cannot_manufacture_replication(self):
        self.record['receipt'] = None
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])

    def test_staged_expiry_proof_is_not_replicated_body(self):
        self.expected['deliveries'][0]['required_outcome'] = 'expired'
        self.record['result'] = None
        self.record['receipt'] = copy.deepcopy(self.docs['expired_staged_commit_receipt'])
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])
        self.expected['deliveries'][0]['required_storage'] = 'staged_single'
        self.assertTrue(self.run_report()['delivery_reconciliation_passed'])

    def test_late_upload_of_signed_pre_expiry_delivery_wins_over_expiry(self):
        self.record['receipt'] = copy.deepcopy(self.docs['expired_commit_receipt'])
        self.assertTrue(self.run_report()['delivery_reconciliation_passed'])
        other = copy.deepcopy(self.actual); other['source_id'] = 'S2'
        other['records'][0]['result'] = None
        self.assertTrue(self.run_report([self.actual, other])['delivery_reconciliation_passed'])
        self.expected['deliveries'][0]['required_outcome'] = 'expired'
        self.assertFalse(self.run_report([self.actual, other])['delivery_reconciliation_passed'])

    def test_required_observer_missing_and_unexpected_rows_fail(self):
        self.expected['deliveries'][0]['required_sources'] = ['S2']
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])
        del self.expected['deliveries'][0]['required_sources']
        other = copy.deepcopy(self.record); other['binding']['envelope_id'] = 'unexpected'
        self.actual['records'].append(other)
        self.assertFalse(self.run_report()['delivery_reconciliation_passed'])

    def test_duplicate_json_fields_rejected(self):
        with self.assertRaises(ValueError): ev.loads('{"run_id":"a","run_id":"b"}')

    def test_baseline_delta_preserves_unexpected_new_rows_and_reports_removal(self):
        baseline = copy.deepcopy(self.actual)
        self.actual['records'][0]['observed_state'] = 'new-observation'
        extra = copy.deepcopy(self.record); extra['binding']['envelope_id'] = 'unplanned-new'
        self.actual['records'].append(extra)
        delta = ev.changes_since(self.actual, baseline)
        self.assertEqual(len(delta['records']), 2)
        self.assertFalse(self.run_report([delta])['delivery_reconciliation_passed'])
        self.actual['records'] = []
        delta = ev.changes_since(self.actual, baseline)
        self.assertEqual(len(delta['removed_bindings']), 1)
        self.assertFalse(self.run_report([delta])['delivery_reconciliation_passed'])
        baseline['run_id'] = 'different'
        with self.assertRaises(ValueError): ev.changes_since(self.actual, baseline)

    def test_nested_secret_fields_cannot_be_exported_as_public_receipts(self):
        receipt = copy.deepcopy(self.record['receipt'])
        receipt['replica_evidence'][0]['signing_secret'] = 'do-not-export'
        with self.assertRaises(ValueError): ev.public_receipt(receipt)

    def test_server_collection_is_read_only_redacted_and_real_signature_verifiable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'test.sqlite3'
            db = sqlite3.connect(path)
            db.executescript('CREATE TABLE ha_meta(singleton,schema_version,identity_json,applied_index); CREATE TABLE ha_objects(object_key,kind,version,terminal,value); CREATE TABLE ha_payloads(secret);')
            identity = {'cluster_id': self.expected['cluster_id'], 'control_generation': 1, 'node_id': 'S1', 'node_incarnation': 'disk-1'}
            db.execute('INSERT INTO ha_meta VALUES(1,2,?,9)', (json.dumps(identity),))
            mail = {'binding': self.v['binding'], 'expired': True, 'result': self.record['result']}
            db.execute('INSERT INTO ha_objects VALUES(?,?,?,?,?)', ('mail/1', 'mailbox', 2, 1, json.dumps(mail)))
            member = {'active': False, 'certificate': {'device_contact': self.v['recipient_contact']}}
            db.execute('INSERT INTO ha_objects VALUES(?,?,?,?,?)', ('member/1', 'device_member', 1, 0, json.dumps(member)))
            db.execute('INSERT INTO ha_payloads VALUES(?)', ('DO_NOT_EXPORT_BODY_OR_SECRET',))
            db.commit(); db.close()
            before = ev.sha(path)
            data = ev.collect('server', path, 'S1', 'LOCAL', 'MD-14-fixture')
            self.assertEqual(before, ev.sha(path))
            self.assertNotIn('DO_NOT_EXPORT', json.dumps(data))
            self.assertEqual(data['scope']['applied_index'], '9')
            self.assertEqual(data['records'][0]['observed_state'], 'delivered')
            self.expected['deliveries'][0]['required_storage'] = 'none'
            self.assertTrue(self.run_report([data])['delivery_reconciliation_passed'])
            Path(str(path)+'-wal').write_bytes(b'live')
            with self.assertRaises(ValueError): ev.collect('server', path, 'S1', 'LOCAL', 'MD-14-fixture')

    def test_android_snapshot_adapter_redacts_ciphertext_and_preserves_proofs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'test.sqlite3'; db = sqlite3.connect(path)
            fields = list(ev.BINDING)+['logical_message_id','cluster_id','delivery_state','result_evidence_json','storage_evidence_json','envelope_b64']
            db.execute('CREATE TABLE relay_ha_outbox ('+','.join(fields)+')')
            db.execute('CREATE TABLE metadata(key,value)')
            row = {**self.v['binding'], 'logical_message_id': 'logical-1', 'cluster_id': self.expected['cluster_id'],
                   'delivery_state': 'delivered', 'result_evidence_json': json.dumps(self.record['result']),
                   'storage_evidence_json': json.dumps(self.record['receipt']), 'envelope_b64': 'DO_NOT_EXPORT'}
            db.execute('INSERT INTO relay_ha_outbox VALUES('+','.join('?' for _ in fields)+')', [row[f] for f in fields])
            db.execute('INSERT INTO metadata VALUES(?,?)', ('relay_ha_contact:'+self.v['binding']['recipient_key_id'],json.dumps(self.v['recipient_contact'])))
            db.commit(); db.close()
            data = ev.collect('android', path, 'UA', 'LOCAL', 'MD-14-fixture')
            self.assertNotIn('DO_NOT_EXPORT', json.dumps(data))
            self.assertFalse(data['scope']['sqlcipher_device_verified'])
            self.assertTrue(self.run_report([data])['delivery_reconciliation_passed'])

    def test_skeleton_has_40_unexecuted_parents_and_no_fabricated_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/'run'
            ev.init_run(ROOT/'docs/multi-device-acceptance-plan.md', out, 'LOCAL', 'SRC01')
            index = ev.read(out/'summary/cases.json')
            self.assertEqual(len(index['parents']), 40)
            self.assertFalse(index['coverage_ready'])
            self.assertTrue(all(x['status']=='not_executed' and x['instances']==0 for x in index['parents']))
            with self.assertRaises(ValueError): ev.init_run(ROOT/'docs/multi-device-acceptance-plan.md', out, 'LOCAL', 'SRC01')


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)/'repo'; self.root.mkdir()
        self.out = Path(self.tmp.name)/'snapshot'
        subprocess.run(['git','init','-q',str(self.root)],check=True)
        (self.root/'tracked.py').write_text('old\n')
        (self.root/'deleted.py').write_text('old\n')
        subprocess.run(['git','-C',str(self.root),'add','.'],check=True)
        subprocess.run(['git','-C',str(self.root),'-c','user.name=Acceptance Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture'],check=True)
        (self.root/'tracked.py').write_text('modified\n')
        (self.root/'deleted.py').unlink()
        (self.root/'new.py').write_text('new\n')

    def test_complete_worktree_archive_includes_modified_untracked_and_deletion(self):
        m = src.create(self.root,self.out,'SRC01')
        self.assertEqual(set(m['files']),{'tracked.py','new.py'})
        self.assertEqual(m['deleted_source_paths'],['deleted.py'])
        extract = Path(self.tmp.name)/'extracted'
        result = src.verify(self.out/'manifest.json',extract)
        self.assertTrue(result['verified'])
        self.assertEqual((extract/'tracked.py').read_text(),'modified\n')
        with self.assertRaises(ValueError): src.verify(self.out/'manifest.json',extract)

    def test_archive_tampering_is_rejected(self):
        src.create(self.root,self.out,'SRC01')
        with (self.out/'source.zip').open('ab') as f: f.write(b'tampered')
        with self.assertRaises(ValueError): src.verify(self.out/'manifest.json')

    def test_capture_rejects_changed_head_with_identical_files_and_status(self):
        identity = src.snapshot_identity(self.root)
        changed = ('a'*40, *identity[1:])
        with mock.patch.object(src, 'snapshot_identity', side_effect=[identity, changed]):
            with self.assertRaisesRegex(ValueError, 'worktree changed'):
                src.create(self.root, self.out, 'SRC01')
        self.assertFalse(self.out.exists())

    def test_deletions_and_secret_markers_are_checked_before_extraction(self):
        m = src.create(self.root, self.out, 'SRC01')
        manifest = self.out/'manifest.json'
        for deleted in (['TRACKED.py'], ['../outside'], ['p', 'p'], ['.env']):
            manifest.write_text(json.dumps(dict(m, deleted_source_paths=deleted)), encoding='utf-8')
            with self.assertRaises(ValueError):
                src.verify(manifest)
        with self.assertRaises(ValueError):
            src.check_content('file', b'  -----BEGIN DSA PRIVATE KEY-----\r\n')

    def test_secret_inputs_and_overwriting_are_rejected(self):
        (self.root/'key.properties').write_text('password=do-not-archive')
        with self.assertRaises(ValueError): src.create(self.root,self.out,'SRC01')
        (self.root/'key.properties').unlink()
        src.create(self.root,self.out,'SRC01')
        with self.assertRaises(ValueError): src.create(self.root,self.out,'SRC01')

    def test_unsafe_paths_are_rejected(self):
        for value in ['../escape','/absolute','C:/escape','x\\y','a/../b','a//b',
                      '.', 'a./b', 'NUL.txt', 'x/aux', 'x/COM1.py', 'name ']:
            self.assertFalse(src.safe_name(value),value)
        for values in [['x', 'X'], ['x', 'X/subfile']]:
            with self.assertRaises(ValueError): src.validate_names(values)

    def test_archive_file_mode_is_verified_before_extraction(self):
        m = src.create(self.root, self.out, 'SRC01')
        m['files']['tracked.py']['mode'] = '100755'
        manifest = self.out/'manifest.json'
        manifest.write_text(json.dumps(m), encoding='utf-8')
        destination = Path(self.tmp.name)/'extracted'
        with self.assertRaises(ValueError): src.verify(manifest, destination)
        self.assertFalse(destination.exists())


if __name__ == '__main__': unittest.main(verbosity=2)
