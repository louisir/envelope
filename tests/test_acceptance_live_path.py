import unittest

from scripts.acceptance_live_path import split, summarize


class LivePaths(unittest.TestCase):
    def setUp(self):
        self.row = dict(source='V-A', send_count=1, queue_ms=100, feedback_ms=30, deliveries=[
            dict(target='U-W', stored_ms=200, visible_ms=220, ack_ms=450),
            dict(target='V-W', stored_ms=800, visible_ms=1300, ack_ms=950),
            dict(target='U-A', stored_ms=900, visible_ms=910, ack_ms=1100)])

    def test_target_follows_visibility_and_ack_is_independent(self):
        row = split(self.row)
        self.assertEqual((row['queue_to_store'], row['render'], row['stored'], row['ack']), (700, 500, 900, 1100))
        self.assertEqual(row['last_target'], 'V-W')
        self.assertEqual(summarize([row])['longest_segment'], {'queue_to_store': 1})

    def test_tied_and_absent_target(self):
        self.row['deliveries'][0]['visible_ms'] = 1300
        tied = split(self.row)
        self.row['deliveries'].pop()
        data = summarize([tied, split(self.row)])
        self.assertEqual(data['last_target'], dict(tie=1, unknown=1))
        self.assertEqual(data['visible']['missing'], 1)
        self.assertEqual(data['queue_to_store']['missing'], 2)

    def test_incomplete_or_negative_interval_not_zero(self):
        self.row['deliveries'][1]['stored_ms'] = 50
        row = split(self.row)
        self.assertIsNone(row['queue_to_store'])
        data = summarize([row] * 20 + [split(dict(self.row, send_count=0))])
        self.assertEqual(data['samples'], 21)
        self.assertIsNone(data['visible']['p95_ms'])
