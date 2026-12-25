import unittest
from scripts.acceptance_live_phases import android_timings, cold_directory, windows_timings


class PhaseEvidenceTests(unittest.TestCase):
    @staticmethod
    def phase(at, stage, request=0, session='one'):
        return dict(elapsed_us=at, stage=stage, request=request, session_id=session, status=200)

    def test_http_requests_finish_out_of_order(self):
        phases = [self.phase(100, 'http_store', 1), self.phase(200, 'http_pull', 2),
                  self.phase(400, 'http_headers', 2), self.phase(1100, 'http_headers', 1),
                  self.phase(1120, 'http_pull', 3)]
        report = windows_timings(phases)
        self.assertEqual(1, report['http_store']['median_ms'])
        self.assertEqual(.2, report['http_pull']['median_ms'])
        self.assertEqual(1, report['http_pull']['missing'])
        with self.assertRaises(ValueError):
            windows_timings(phases + [phases[2]])

    def test_directory_wait_at_boundaries_keeps_first_and_missing(self):
        rows = [dict(mono_session='a', sync_begin_ms=1, open_begin_ms=t, directory_ready_ms=t+3,
                     sql_begin_ms=t+10, stored_ms=t+21) for t in (10, 58, 107, 158, 210)]
        result = cold_directory(rows)
        self.assertEqual(15, result['all_rows']['total_ms'])
        self.assertEqual([1, 1, 2, 1, 0], [g['n'] for g in result['groups'].values()])
        self.assertIsNone(result['groups']['39_to_41']['p95_ms'])
        rows[1].pop('directory_ready_ms')
        rows[2]['directory_ready_ms'] = 0
        result = cold_directory(rows)
        self.assertEqual(2, result['all_rows']['missing'])
        self.assertIsNone(result['all_rows']['total_ms'])
        self.assertIsNone(result['groups']['39_to_41']['total_ms'])

    def test_overlap_measurement_never_inferred_from_wall_or_bad_inputs(self):
        rows = [dict(open_begin_ms=10, directory_ready_ms=13,
                     **({} if used is None else {'directory_preload_used': used}),
                     **({} if age is None else {'directory_preload_age_us': age}))
                for used, age in [(1, 40000), (0, None), (0, 100), (0, 40001), (None, None),
                                  (1, None), (1, 40001), (True, 1), (0, -1)]]
        result = cold_directory(rows)['preload']
        self.assertEqual({k: v['n'] for k, v in result.items()},
                         dict(used=1, absent=1, discarded=1, expired=1, unknown=5))

    def test_directory_wait_refuses_cross_session_or_reversed_pair(self):
        rows = [dict(mono_session=s, sync_begin_ms=b, open_begin_ms=t, directory_ready_ms=t+3,
                     sql_begin_ms=t+4, stored_ms=t+9)
                for s, b, t in [('a', 0, 10), ('b', 0, 35), ('b', 40, 60), ('b', 40, 54)]]
        result = cold_directory(rows)
        self.assertEqual(3, result['groups']['unpaired']['n'])
        self.assertEqual(0, result['groups']['up_to_38']['n'])

    def test_gaps_are_not_paired_to_the_next_commit(self):
        report = windows_timings([self.phase(0, 'save_start'), self.phase(12000, 'save_start'),
                                  self.phase(13000, 'save_done'), self.phase(14000, 'save_start')])
        self.assertEqual(1, report['save_start']['median_ms'])
        self.assertEqual(2, report['save_start']['missing'])
        with self.assertRaises(ValueError):
            windows_timings([self.phase(1, 'send_wait'), self.phase(2, 'send_gate', session='two')])

    def test_android_time_units_and_absent_events(self):
        report = android_timings([dict(sql_begin_ms=115, stored_ms=120),
                                  dict(stored_ms=150, prior_stored_write_us=421)], 100, 7)
        self.assertEqual(13, report['first_offsets_ms']['stored_ms'])
        self.assertEqual(5, report['sql']['median_ms'])
        self.assertEqual(1, report['sql']['missing'])
        self.assertEqual(.421, report['trace_write']['median_ms'])
        self.assertEqual(2, report['open']['missing'])
