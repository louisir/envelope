import unittest
from scripts.acceptance_live_polls import summarize_polls
from scripts.acceptance_live_storage import VAULT_STEPS


def sample(steps):
    phases, saves = [], []
    for index, label in enumerate(steps):
        time = 1000 + index * 40
        if label == 'save_start':
            row = dict.fromkeys(VAULT_STEPS, 0)
            row.update(start_ms=time, at_ms=time+30, plaintext_bytes=123,
                       ciphertext_bytes=123, file_bytes=240, write_us=30000, total_us=30000)
            saves.append(row)
        phases.append(dict(session_id='a'*32, at_ms=time, stage=label, request=3, status=200))
    return phases, saves


class PollTests(unittest.TestCase):
    def test_single_page_no_writes_and_partial_store(self):
        phases, saves = sample(['save_start','save_done','http_store','sync_gate','poll_single_page',
                                'http_delivery','poll_single_unchanged','sync_released'])
        result = summarize_polls(phases, saves)
        self.assertEqual(result['single_unchanged'], 1)
        self.assertEqual(result['store_missing'], 1)
        self.assertEqual(result['first_three_store_http'], [None])
        self.assertEqual(result['file_bytes_after_request'], 0)

    def test_old_no_markers_and_new_paged(self):
        for new in (True, False):
            labels = ['save_start', 'save_done', 'http_store', 'http_headers', 'sync_gate']
            if new:
                labels += ['poll_multi_page']
            labels += ['http_delivery','save_start','save_done']
            if new:
                labels += ['poll_cursor_saved']
            result = summarize_polls(*sample(labels + ['sync_released']))
            self.assertEqual(result['cursor_commits'], int(new))
            self.assertEqual(result['single_save_same_length'], 1)
            self.assertEqual(result['first_three_store_http'], [200])
            self.assertEqual(result['file_bytes_after_request'], 240)
            self.assertEqual(result['page_markers_present'], new)

    def test_reject_inconsistent_or_incomplete(self):
        for invalid in (['poll_single_page','http_delivery','save_start','save_done','poll_single_unchanged'],
                        ['poll_multi_page','http_delivery','poll_cursor_saved'], ['poll_single_page','poll_multi_page']):
            with self.assertRaises(ValueError):
                summarize_polls(*sample(['save_start','save_done','sync_gate',*invalid,'sync_released']))
        with self.assertRaises(ValueError):
            summarize_polls(*sample(['save_start','save_done','sync_gate','http_delivery']))

