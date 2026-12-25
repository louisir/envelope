import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.acceptance_live_sizes import analyze, profile


def sizes():
    pairs = dict(messages=(3, 340), pending_envelopes=(3, 376), recipient_result_outbox=(2, 96),
                 applied_events=(3, 78), message_ciphertext=(2, 120), message_verified_results=(1, 76),
                 pending_ciphertext=(1, 60), pending_contact=(3, 80), pending_commit_receipt=(3, 72),
                 pending_recipient_result=(2, 62), pending_expiry_receipt=(0, 0), outbox_signed_result=(1, 46),
                 pending_ciphertext_in_messages=(1, 60), pending_repeated_contact=(2, 52))
    data = dict(profile_version=1, nested_in_parent=1, plaintext_bytes=1300, profiled_bytes=890)
    for name, (count, length) in pairs.items():
        data[name+'_count'] = count
        data[name+'_bytes'] = length
    return data


class InspectSizes(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.plan = dict(build='windows-live-v20', samples={'private-marker': 'U-W'},
                         hashes={'Envelope.Windows.Acceptance.dll': 'AB'*32, 'private-key': 'private-value'})
        self.write('plan.json', self.plan)
        self.row = dict(ok=True, message_count=2, duplicate_envelopes=0, duplicate_logical_messages=0,
                        session_id='private-session', size_profile=sizes(),
                        messages=[dict(text='private-marker', envelope_id='private-opaque-'+i,
                                       logical_message_id='private-logical-'+i) for i in ('1', '2')])
        self.write('U-W-inspect.json', self.row)
        self.write('V-W-inspect.json', self.row)

    def write(self, name, data):
        (self.path/name).write_text(json.dumps(data), encoding='utf-8')

    def test_allowlisted_statistics_and_digests_of_unmodified_inputs(self):
        # Hidden synchronization records need not match across clients.
        self.row['size_profile']['messages_count'] += 1
        self.write('V-W-inspect.json', self.row)
        before = {p.name: p.read_bytes() for p in self.path.iterdir()}
        report = analyze(self.path)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.path.iterdir()})
        self.assertEqual(set(report), {'formal_case_passed', 'build', 'acceptance_sha256', 'input_sha256', 'devices'})
        self.assertFalse(report['formal_case_passed'])
        self.assertEqual(report['build'], 'windows-live-v20')
        self.assertEqual(report['acceptance_sha256'], 'ab'*32)
        self.assertEqual(report['input_sha256'], {k: hashlib.sha256(v).hexdigest() for k, v in before.items()})
        self.assertNotIn('private-', json.dumps(report))
        self.assertEqual(set(report['devices']), {'U-W', 'V-W'})
        for name, stats in report['devices'].items():
            self.assertEqual(set(stats), {'message_count', 'duplicate_envelopes', 'duplicate_logical_messages',
                                          'size_profile'})
            self.assertEqual(stats['message_count'], 2)
            self.assertEqual(stats['size_profile'], sizes() if name == 'U-W' else self.row['size_profile'])
            self.assertEqual(len(stats['size_profile']), 32)
            self.assertTrue(all(type(v) is int for v in stats['size_profile'].values()))

    def test_reject_invalid_build_or_digest(self):
        for build in (None, True, 'windows-live-v20-private', 'windows-live-v20\n', 'windows-live-v'):
            with self.subTest(build=build), self.assertRaises(ValueError):
                self.write('plan.json', dict(self.plan, build=build))
                analyze(self.path)
        for value in (None, 42, 'g'*64, 'a'*63, 'A'*65):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.write('plan.json', dict(self.plan, hashes={'Envelope.Windows.Acceptance.dll': value}))
                analyze(self.path)
        (self.path/'plan.json').write_bytes(b'{"private-key":0,"private-key":1}')
        with self.assertRaises(ValueError) as error:
            analyze(self.path)
        self.assertNotIn('private-key', str(error.exception))

    def test_reject_duplicate_forged_missing_or_unaligned_inspection(self):
        first, second = self.row['messages']
        for item in (dict(ok=1), dict(ok=False), dict(message_count=True), dict(message_count=3),
                     dict(duplicate_envelopes=False), dict(duplicate_logical_messages=1), dict(size_profile=None),
                     dict(messages=[first, dict(second, envelope_id=first['envelope_id'])]),
                     dict(messages=[first, dict(second, logical_message_id=first['logical_message_id'])]),
                     dict(messages=[first], message_count=1),
                     dict(size_profile=dict(sizes(), messages_count=1, message_ciphertext_count=1))):
            with self.subTest(case=list(item)), self.assertRaises(ValueError):
                self.write('U-W-inspect.json', dict(self.row, **item))
                analyze(self.path)

    def test_reject_inconsistent_nested_values_and_overlaps(self):
        for item in (dict(profile_version=2), dict(nested_in_parent=True), dict(nested_in_parent=0),
                     dict(extra=1), dict(applied_events_count=-1), dict(plaintext_bytes=900.0),
                     dict(profiled_bytes=891), dict(plaintext_bytes=890), dict(pending_contact_count=4),
                     dict(pending_recipient_result_bytes=260), dict(outbox_signed_result_count=3),
                     dict(message_verified_results_bytes=0), dict(pending_expiry_receipt_bytes=1),
                     dict(pending_commit_receipt_bytes=8), dict(pending_repeated_contact_count=3),
                     dict(pending_repeated_contact_bytes=79), dict(pending_ciphertext_in_messages_count=2),
                     dict(pending_ciphertext_in_messages_bytes=59), dict(message_ciphertext_bytes=59),
                     dict(message_ciphertext_count=0, message_ciphertext_bytes=0)):
            with self.subTest(case=item), self.assertRaises(ValueError):
                profile(dict(sizes(), **item))
        missing = sizes()
        del missing['pending_expiry_receipt_count']
        with self.assertRaises(ValueError):
            profile(missing)

    def test_empty_collections_have_brackets_and_absent_account_has_no_map(self):
        empty = dict.fromkeys(sizes(), 0)
        empty.update(profile_version=1, nested_in_parent=1, messages_bytes=2, pending_envelopes_bytes=2,
                     recipient_result_outbox_bytes=2, profiled_bytes=6, plaintext_bytes=1024)
        self.assertEqual(profile(empty), empty)
        present = dict(empty, applied_events_bytes=2, profiled_bytes=8)
        self.assertEqual(profile(present), present)
        with self.assertRaises(ValueError):
            profile(dict(empty, pending_envelopes_bytes=0, profiled_bytes=4))
