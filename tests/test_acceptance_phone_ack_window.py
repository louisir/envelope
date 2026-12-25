"""Synthetic monotonic events, including interleaved and unobserved signatures."""
import unittest

from scripts.stage1 import phone_ack_window as observation


class AckIntervals(unittest.TestCase):
    def setUp(self):
        self.samples = {str(i) for i in range(120)}
        self.stores = [dict(text=str(i), type='stored', mono_session='session', stored_mono_ms=i*5,
                            envelope_id='e'+str(i)) for i in range(120)]
        self.acks = [dict(s, type='ack', ack_mono_ms=600+i) for i,s in enumerate(self.stores)]

    def analyze(self):
        return observation.analyze(self.stores + self.acks, self.samples)

    def measured(self, index):
        self.acks[index].update(ack_batch_seq=1, ack_batch_size=50, ack_batch_index=index+1,
                                ack_prepare_us=9, ack_mark_us=12, ack_request_us=15, ack_total_us=36,
                                ack_signature_reused=index==1)

    def test_legacy_has_no_per_request_times(self):
        r = self.analyze()
        self.assertEqual(r['gap_ms'], 5)
        self.assertIsNone(r['all_observed']['observed_parts_us'])
        self.assertEqual(r['first_100_observed']['missing'], 100)
        self.assertEqual(r['first_100_acks_strictly_before_store_101'], 0)
        self.assertFalse(r['formal_case_passed'])

    def test_interleaved_acks_grouped_by_original_envelope(self):
        for i in range(100,120):
            self.stores[i]['stored_mono_ms'] = self.acks[i]['stored_mono_ms'] = 650
        rows = self.stores[:100]+self.acks[:50]+self.stores[100:]+self.acks[100:]+self.acks[50:100]
        for i,r in enumerate(row for row in rows if row['type']=='ack'):
            r['ack_mono_ms'] = 600+i
        r = observation.analyze(rows,self.samples)
        self.assertEqual(r['first_100_acks_strictly_before_store_101'], 50)
        self.assertEqual(r['relative_to_store_100_ms'], {'1':105,'50':154,'100':224})

    def test_only_measured_are_counted(self):
        self.measured(0)
        self.measured(1)
        stats = self.analyze()['first_100_observed']
        self.assertEqual(stats['observed_parts_us']['ack_mark_us'], 24)
        self.assertEqual((stats['reused_signatures'], stats['missing']), (1,98))
        self.assertEqual(stats['observed_batches'][0]['missing_positions'], list(range(3,51)))

    def test_inconsistent_measurement_is_rejected(self):
        self.measured(0)
        self.measured(1)
        for key, value in (('ack_request_us',0), ('ack_batch_index',1), ('ack_batch_size',10),
                           ('ack_total_us',False), ('ack_mark_us',-1), ('ack_signature_reused',1)):
            self.measured(1)
            self.acks[1][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.analyze()
        self.measured(1)
        del self.acks[1]['ack_request_us']
        self.assertRaises(ValueError, self.analyze)

    def test_session_or_event_mismatch_is_rejected(self):
        old = dict(self.acks[-1])
        for key, value in (('mono_session','other'), ('ack_mono_ms',1), ('text','1'),
                           ('envelope_id','e1'), ('stored_mono_ms',3)):
            self.acks[-1] = {**old,key:value}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.analyze()
        self.acks.pop()
        self.assertRaises(ValueError, self.analyze)
