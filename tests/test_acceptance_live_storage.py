import unittest

from scripts.acceptance_live_storage import summarize, send_saves, before_upload, VAULT_STEPS


class SaveTimings(unittest.TestCase):
    def test_two_saves_before_upload_keep_missing_or_overlapping_phases_unmeasured(self):
        names = ('send_gate', 'save_start', 'save_done', 'save_start', 'save_done', 'http_store')
        rows = [dict(stage=k, elapsed_us=t) for k, t in zip(names, (100, 500, 2000, 2500, 4500, 5100))]
        self.assertEqual(before_upload(rows), dict(gate_to_upload=5, first_save=1.5, second_save=2,
                                                  both_saves=3.5, outside_saves=1.5))
        self.assertIsNone(before_upload(rows[0:3]+rows[-1:]))
        self.assertIsNone(before_upload(rows[:3]+rows[1:]))
        for bad in (1500, -1, None, True):
            rows[3]['elapsed_us'] = bad
            self.assertIsNone(before_upload(rows))

    def test_keep_durable_boundaries_separate_from_store_receipt_saves(self):
        phases = [dict(stage='send_gate', elapsed_us=50)]
        save = [dict(stage='save_start'), dict(stage='save_done')]
        phases.extend(save * 2)
        phases.extend(dict(stage='http_store', request=i) for i in (1,2,3))
        phases.extend(dict(stage='http_end', request=i, elapsed_us=1000*i) for i in (2,1,3))
        phases.extend(save)
        phases.extend([dict(stage='receipt_done')]*3)
        phases.append(dict(stage='send_released', elapsed_us=4050))
        stats = send_saves(phases, 1)
        self.assertEqual(stats['before_store'], {2: 1})
        self.assertEqual(stats['after_store'], {1: 1})
        self.assertEqual(stats['gate_ms']['median_ms'], 4)
        self.assertEqual(stats['before_upload_ms']['both_saves']['missing'], 1)
        self.assertEqual(stats['last_minus_first_request_finish_ms']['median_ms'], 2)
        wait = [dict(stage='store_batch_wait', elapsed_us=1100),
                dict(stage='store_batch_timeout', elapsed_us=1890),
                dict(stage='store_batch_resume', elapsed_us=1900)]
        with_wait = send_saves(phases[:8] + wait + phases[8:], 1)
        self.assertEqual(with_wait['extra_wait_ms']['median_ms'], .8)
        self.assertEqual(with_wait['budget_timeouts'], 1)
        self.assertFalse(send_saves(phases[:8]+wait[:-1]+phases[8:], 1)['complete'])
        self.assertFalse(send_saves(phases[:8]+wait+wait+phases[8:], 1)['complete'])
        for case in (phases[:-1], phases[:-2]+phases[-1:], phases+phases):
            self.assertFalse(send_saves(case, 1)['complete'])

    def setUp(self):
        self.row = dict.fromkeys(VAULT_STEPS, 0)
        self.row.update(start_ms=3010, at_ms=3260, total_us=250000, write_us=250000,
                        plaintext_bytes=1, ciphertext_bytes=1, file_bytes=30)
        self.phases = [dict(stage='save_start', at_ms=3010), dict(stage='save_done', at_ms=3260)]

    def test_fixed_window_with_remote_offset(self):
        # Remote clock is 10 ms ahead. Local write spans [3000, 3250).
        samples = [dict(click=t, visible_ms=ms) for t, ms in (
            (2000, 6000), (2001, 1000), (3000, 1001), (3250, 4000), (3080, None))]
        stats = summarize([self.row], self.phases, samples, 10)
        self.assertTrue(stats['complete'])
        self.assertEqual(stats['overlapping_first_second'], dict(over_1s=1, within_1s=1, incomplete=1))
        self.assertEqual(stats['slowest_stage']['write_ms'], 250)
        self.assertIsNone(stats['measurements']['total_ms']['p95_ms'])

    def test_missing_duplicate_or_wrong_session(self):
        for rows in ([], [self.row, self.row], [dict(self.row, start_ms=3009)]):
            result = summarize(rows, self.phases, [], 0)
            self.assertFalse(result['complete'])
            self.assertNotIn('measurements', result)

    def test_strict_numeric_schema(self):
        for irregular in (dict(extra=2), dict(start_ms=True), dict(total_us=-1), dict(at_ms=3009)):
            with self.assertRaises(ValueError):
                summarize([dict(self.row, **irregular)], self.phases, [], 0)
