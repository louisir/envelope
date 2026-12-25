"""Synthetic phase/event sequences only. No real files, processes or network."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.stage1 import windows_save_phases as audit


class SavePhases(unittest.TestCase):
    def setUp(self):
        self.phases, self.pairs = [], []
        self.events = [dict(envelope_id=i, text=f'test{i}') for i in range(100)]

        def point(stage, request=0, status=0):
            p = dict(stage=stage, request=request, status=status,
                     elapsed_us=len(self.phases)*1000, at_ms=10000+len(self.phases))
            self.phases.append(p)
            return p

        def save():
            row = dict.fromkeys(audit.writes.storage.VAULT_STEPS, 0)
            row.update(total_us=400, write_us=400, file_bytes=10000)
            pair = point('save_start'), point('save_done'), row
            self.pairs.append(pair)
            return pair[1]['at_ms']

        for cycle in range(5):
            point('sync_gate')
            point('http_pull')
            if cycle == 0:
                for group in range(20):
                    if group == 10:
                        save()
                        point('http_pull')
                    stamp = save()
                    point('pull_batch_committed')
                    for i in range(group*5, group*5+5):
                        self.events[i]['stored_ms'] = stamp
                        point('pull_imported')
                save()
            if cycle in (1, 2):
                save()
                point('http_pull')
                save()
            save()
            point('result_signatures_saved')
            for i in range(cycle*20, cycle*20+20):
                point('http_results', i+1)
                point('http_headers', i+1, 200)
                point('http_body', i+1)
                point('http_end', i+1)
                self.events[i]['ack_ms'] = save()
            point('sync_released')
        point('sync_gate')
        point('http_pull')
        point('sync_released')

    def trace(self):
        return audit.trace(self.phases, self.pairs, self.events)

    def points(self, stage):
        return [p for p in self.phases if p['stage'] == stage]

    def test_separates_same_size_writes_and_exact_endpoints(self):
        result = self.trace()
        self.assertEqual([11, 22, 44, 45, 67, 68], result['unmarked_ordinals'])
        self.assertEqual((0, 21), (result['before_first_text'], result['through_last_text']))
        self.assertEqual(131, result['total']['count'])
        self.assertEqual(110*400, result['after_last_text_cost']['total_us'])
        self.assertEqual(dict(text=20, signatures=5, receipt=100, unmarked=6),
                         {k: v['count'] for k, v in result['by_marker'].items()})
        for cycle in result['cycles']:
            self.assertEqual(60000, cycle['result_http_us'])
            self.assertEqual(8000, cycle['receipt_save_us'])
            self.assertEqual(120000, cycle['first_post_to_release_us'])
            self.assertEqual(122000, cycle['first_post_to_next_pull_us'])

    def test_unobserved_next_pull_is_unknown(self):
        del self.phases[-3:]
        self.assertIsNone(self.trace()['cycles'][-1]['first_post_to_next_pull_us'])

    def test_open_gate_cannot_supply_following_pull(self):
        self.phases.pop()
        self.assertIsNone(self.trace()['cycles'][-1]['first_post_to_next_pull_us'])

    def test_orphan_pull(self):
        del self.phases[-3]
        with self.assertRaises(ValueError):
            self.trace()

    def test_no_substitution_from_later_cycle(self):
        self.points('http_pull')[-2]['stage'] = 'unknown'
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_endpoint_gap(self):
        self.events[-1]['stored_ms'] -= 1
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_missing_receipt(self):
        self.events[-1]['ack_ms'] = None
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_wrong_envelope_count(self):
        self.events[1]['envelope_id'] = 0
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_unpaired_post(self):
        self.points('http_body')[0]['request'] += 1
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_failed_http(self):
        self.points('http_headers')[0]['status'] = 503
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_duplicate_post_id(self):
        for stage in ('http_results', 'http_headers', 'http_body', 'http_end'):
            self.points(stage)[1]['request'] = 1
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_nonserial_posts(self):
        self.points('http_results')[1]['elapsed_us'] = self.points('http_end')[0]['elapsed_us']
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_broken_gate(self):
        self.points('sync_released')[1]['stage'] = 'other'
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_wrong_group(self):
        self.points('pull_imported')[4]['stage'] = 'pull_duplicate'
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_missing_signature(self):
        self.points('result_signatures_saved')[1]['stage'] = 'other'
        with self.assertRaises(ValueError):
            self.trace()

    def test_rejects_incomplete_ledger(self):
        self.pairs.pop()
        with self.assertRaises(ValueError):
            self.trace()

    def snapshot(self):
        for i, e in enumerate(self.events):
            e.update(session_id='one', mono_session='one', direction='incoming', logical_message_id=i)
        rows = [dict(preexisting=True)] + [dict(e, preexisting=False, ack_replicated=True) for e in self.events]
        return (dict(messages=rows, ok=True, message_count=101, preexisting_count=1, duplicate_logical_messages=0,
                     duplicate_envelopes=0, session_id='one'), [e['text'] for e in self.events], self.events)

    def test_matches_added_messages_only(self):
        args = self.snapshot()
        audit._match_snapshot(*args, 10000)
        args[0]['messages'][-1]['ack_replicated'] = False
        with self.assertRaises(ValueError):
            audit._match_snapshot(*args, 10000)

    def test_snapshot_must_match_individual_ids(self):
        args = self.snapshot()
        rows = args[0]['messages']
        rows[-1]['logical_message_id'], rows[-2]['logical_message_id'] = 98, 99
        with self.assertRaises(ValueError):
            audit._match_snapshot(*args, 10000)

    def test_receipt_before_restore(self):
        with self.assertRaises(ValueError):
            audit._match_snapshot(*self.snapshot(), 10100)

    def test_no_output_inside_batch(self):
        with patch.object(audit, 'analyze') as analyze:
            self.assertEqual(2, audit.main(['--batch', '.', '--out', 'nested/save.json']))
            analyze.assert_not_called()


if __name__ == '__main__':
    unittest.main()
