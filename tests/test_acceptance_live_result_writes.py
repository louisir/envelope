"""Synthetic batches only, no Windows processes, device or vault access."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_live_result_writes as writes
import test_acceptance_live_action as fixtures
from test_acceptance_live_sizes import sizes


class ResultWritesTests(unittest.TestCase):
    setUp = fixtures.ActionTests.setUp
    write = fixtures.ActionTests.write
    read = fixtures.ActionTests.read
    report = fixtures.ActionTests.report

    def fixture(self, device='V-W', capture=True):
        fixtures.ActionTests.fixture(self, device)
        self.device = device
        self.session = 'e'*32
        self.origin = self.read('outage')['online_ms'] + self.offsets[device]
        for i, event in enumerate(self.events[device]):
            store = 100 if i < 50 else 300
            ack = 410 if i < 50 else 600
            event.update(session_id=self.session, mono_session=self.session,
                         stored_ms=self.origin+store, stored_mono_ms=5000+store,
                         visible_ms=self.origin+store+5, visible_mono_ms=5005+store,
                         ack_ms=self.origin+ack, ack_mono_ms=5000+ack)
        self.report()
        self.write('mono-probe-0000', {d: dict(mono_session=self.session, host_send_ms=1805199,
                   host_receive_ms=1805201, device_ms=10000) for d in self.events})
        self.write(device+'-inspect', dict(session_id=self.session, ok=True, size_profile=sizes(),
                   duplicate_envelopes=0, duplicate_logical_messages=0, message_count=0, messages=[]))
        if not capture:
            return
        self.vault, self.phases = [], []

        def phase(name, dt, request=0):
            self.phases.append(dict(stage=name, session_id=self.session, at_ms=self.origin+dt,
                               elapsed_us=1000000+dt*1000, request=request, status=0))

        def save(a, b, size, lag=0):
            phase('save_start', a)
            phase('save_done', b+lag)
            row = dict.fromkeys(writes.storage.VAULT_STEPS, 0)
            row.update(start_ms=self.origin+a, at_ms=self.origin+b, total_us=(b-a)*1000,
                       write_us=400, flush_us=(b-a)*1000-400, plaintext_bytes=800,
                       ciphertext_bytes=800, file_bytes=size)
            self.vault.append(row)

        phase('sync_gate', -20)
        save(-8, 1, 900)
        phase('http_pull', 4, 1)
        phase('http_roster', 6, 2)
        save(80, 100, 1000)
        phase('pull_batch_committed', 101)
        save(270, 300, 1100, lag=1)
        phase('result_signatures_saved', 310)
        phase('http_results', 320, 3)
        phase('http_end', 375, 3)
        save(380, 410, 1200)
        phase('sync_released', 440)
        phase('sync_gate', 470)
        phase('http_results', 500, 4)
        phase('http_end', 540, 4)
        save(580, 600, 1300)
        phase('sync_released', 605)
        self.write(device+'-phases', self.phases)
        self.write(device+'-vault', self.vault)

    def test_both_windows_offsets_local_durations_bytes_and_sync_gates(self):
        for device in writes.WINDOWS:
            self.fixture(device)
            result = writes.analyze(self.batch)
            self.assertFalse(result['formal_case_passed'])
            self.assertEqual(result['clock_offset_ms'], self.offsets[device])
            self.assertEqual(result['event_wall_mono_spread_ms'], 0)
            self.assertEqual(result['verified'], 100)
            self.assertTrue(result['profile']['complete'])
            windows = result['windows']
            store, ack, tail = [windows[k] for k in ('to_last_store', 'to_last_ack', 'store_to_ack')]
            self.assertEqual((store['elapsed_ms'], ack['elapsed_ms'], tail['elapsed_ms']), (300, 600, 300))
            self.assertEqual([w['saves']['complete'] for w in (store, ack, tail)], [1, 4, 2])
            self.assertEqual([w['saves']['open'] for w in (store, ack, tail)], [2, 1, 1])
            self.assertEqual(ack['saves']['total_ms'], 100)
            self.assertEqual(ack['saves']['write_ms'], 1.6)
            self.assertEqual(ack['saves']['flush_ms'], 98.4)
            self.assertEqual(ack['saves']['file_bytes'], 4600)
            self.assertEqual(ack['saves']['file_bytes_before_last'], 3300)
            self.assertEqual(ack['stages']['http_pull'], 1)
            self.assertEqual(ack['stages']['http_roster'], 1)
            self.assertEqual(ack['stages']['pull_batch_committed'], 1)
            self.assertEqual(ack['stages']['http_results'], 2)
            self.assertEqual(ack['http_results']['total_ms'], 95)
            self.assertEqual(tail['stages']['result_signatures_saved'], 1)
            self.assertEqual([s['stages']['http_results'] for s in result['syncs']], [1, 1])
            self.assertEqual([s['open'] for s in result['syncs']], [False, True])
            self.assertEqual(result['ungrouped_http_results'], 0)
            self.assertEqual(result['final_snapshot']['pending_repeated_contact_bytes'], 52)
            for name in ('phases', 'vault', 'inspect'):
                self.assertIn(device+'-'+name+'.json', result['input_sha256'])

    def test_recovery_reads_are_paired_by_kind_and_id_not_nearest_end(self):
        def row(stage, request, stamp):
            return dict(stage=stage, request=request, elapsed_us=stamp, at_ms=stamp//1000)

        data = [row('http_roster', 1, 500), row('http_pull', 2, 1000),
                row('http_roster', 3, 2050), row('http_end', 1, 2500),
                row('http_end', 2, 3500), row('http_end', 3, 4150),
                row('http_roster', 4, 5000), row('http_end', 4, 7000)]
        window = writes._window(data, [], 0, 6)
        self.assertEqual(window['http_pull']['total_ms'], 2.5)
        self.assertEqual(window['http_results']['complete'], 0)
        self.assertEqual(window['http_roster']['total_ms'], 2.1)
        self.assertEqual(window['http_roster']['complete'], 1)
        self.assertEqual(window['http_roster']['open'], 1)
        self.assertEqual(window['http_roster']['duration_ms']['missing'], 1)

    def test_parallel_rosters_count_only_complete_intervals_in_union(self):
        phases = [dict(stage='http_'+kind, request=rid, elapsed_us=t*1000) for kind, rid, t in [
            ('roster', 1, 1), ('roster', 2, 4), ('end', 2, 7), ('end', 1, 9),
            ('roster', 3, 11), ('roster', 4, 12), ('end', 3, 13), ('end', 4, 14),
            ('roster', 5, 14)]]
        stats = writes._requests(phases, 'http_roster')
        self.assertEqual(stats['total_ms'], 15)
        self.assertEqual(stats['complete_union_ms'], 11)
        self.assertEqual(stats['complete_overlap_ms'], 4)
        self.assertEqual(stats['duration_ms']['missing'], 1)
        self.assertEqual(stats['open'], 1)

    def test_repeated_request_id_and_backwards_clock_fail(self):
        start = dict(stage='http_roster', request=1, elapsed_us=2000)
        end = dict(stage='http_end', request=1, elapsed_us=3000)
        for phases in ([start, end, start], [start, dict(end, elapsed_us=1500)]):
            with self.assertRaises(ValueError):
                writes._requests(phases, 'http_roster')

    def test_reconnect_interval_requires_one_complete_cycle_transition(self):
        def row(stage, wall, elapsed):
            return dict(stage=stage, at_ms=wall, elapsed_us=elapsed)

        phases = [row('sync_gate', 100, 100000),
                  row('discover_config_failed', 110, 110000),
                  row('discover_status_failed', 119, 119000),
                  row('sync_released', 120, 120000),
                  row('retry_wait', 5121, 5120300),
                  row('sync_gate', 5121, 5120700),
                  row('http_pull', 5134, 5133700)]
        got = writes._reconnect_interval(phases, 1000, 6000)
        self.assertEqual(got, dict(previous_config_failures=1, previous_status_failures=1,
                                  release_before_reconnect_ms=880, release_to_retry_ms=5000.3,
                                  retry_to_sync_ms=0.4, reconnect_to_sync_ms=4121,
                                  sync_to_pull_ms=13.0, reconnect_to_pull_ms=4134,
                                  sync_to_last_store_ms=879))
        for index in (0, 3, 4, 5, 6):
            self.assertIsNone(writes._reconnect_interval(phases[:index]+phases[index+1:], 1000, 6000))
        self.assertIsNone(writes._reconnect_interval(phases, 110, 6000))
        self.assertIsNone(writes._reconnect_interval(phases, 1000, 5133))
        self.assertIsNone(writes._reconnect_interval(phases, 1000, None))
        phases[5]['elapsed_us'] = 5120299
        self.assertIsNone(writes._reconnect_interval(phases, 1000, 6000))

    @staticmethod
    def offline_cycles():
        phases = []

        def emit(at, names):
            for dt, stage in enumerate(names.split()):
                phases.append(dict(stage=stage, at_ms=at+dt, elapsed_us=(at+dt)*1000))

        for i, start in enumerate([100, 1950, 3800, 5650]):
            if i in (0, 3):
                emit(start-4, 'retry_wait retry_gate retry_released')
            emit(start-1, 'sync_wait sync_gate discover_initial')
            emit(start+2, 'http_config http_end discover_config_failed '*2)
            emit(start+8, 'http_leader http_end discover_status_failed '*2)
            emit(start+14, 'sync_released')
        emit(7499, 'sync_wait sync_gate discover_initial discover_ready http_pull sync_released')
        return phases

    def test_reconnect_without_pending_retry_measures_separate_intervals(self):
        phases = self.offline_cycles()
        result = writes._sync_cadence(phases, 50, 6000, 8000)
        self.assertEqual(result['failed_release_to_next_sync_ms']['n'], 3)
        self.assertEqual(result['without_retry_wait_ms']['n'], 2)
        self.assertEqual(result['with_retry_wait_ms']['n'], 1)
        self.assertEqual(result['retry_wait_spacing_ms']['median_ms'], 5550)
        self.assertIsNone(result['retry_wait_spacing_ms']['p95_ms'])
        self.assertEqual(result['across_restore'], dict(retry_wait_seen=False,
            release_to_sync_ms=1836, release_before_restore_ms=336, restore_to_sync_ms=1500,
            sync_to_pull_ms=3, restore_to_pull_ms=1503, sync_to_last_store_ms=500))
        self.assertIsNone(writes._reconnect_interval(phases, 6000, 8000))

    def test_cadence_does_not_infer_missing_or_ambiguous_restore(self):
        phases = self.offline_cycles()
        for stage in ('sync_gate', 'sync_released', 'sync_wait', 'discover_config_failed', 'http_pull'):
            i = max(i for i, r in enumerate(phases)
                    if r['stage'] == stage and (r['at_ms'] < 6000 or stage in ('http_pull', 'sync_wait')))
            without = phases[:i]+phases[i+1:]
            self.assertIsNone(writes._sync_cadence(without, 50, 6000, 8000)['across_restore'])
        for stored in (None, 7499, 7502):
            self.assertIsNone(writes._sync_cadence(phases, 50, 6000, stored)['across_restore'])
        phases[-1]['elapsed_us'] = 0
        self.assertIsNone(writes._sync_cadence(phases, 50, 6000, 8000))

    def test_cadence_excludes_mixed_failures_and_missing_retry_boundaries(self):
        phases = self.offline_cycles()
        next(r for r in phases if r['stage'] == 'http_end')['stage'] = 'http_headers'
        broken = [r for r in phases if r['stage'] != 'retry_gate']
        result = writes._sync_cadence(broken, 50, 6000, 8000)
        self.assertEqual((result['other_cycles'], result['incomplete_cycles']), (1, 1))
        self.assertEqual(result['failed_release_to_next_sync_ms']['n'], 1)

    def test_missing_profile_is_not_zero_writes(self):
        self.fixture(capture=False)
        result = writes.analyze(self.batch)
        self.assertFalse(result['profile']['complete'])
        self.assertFalse(result['profile']['phases_captured'])
        self.assertIsNone(result['syncs'])
        self.assertIsNone(result['windows']['to_last_ack']['saves'])
        self.assertIsNone(result['windows']['to_last_store']['stages'])
        self.write('V-W-inspect', dict(ok=True, session_id=self.session))
        self.assertIsNone(writes.analyze(self.batch)['final_snapshot'])

    def test_partial_vault_and_open_request_are_explicit(self):
        self.fixture()
        self.write('V-W-vault', self.vault[:-1])
        self.write('V-W-phases', [p for p in self.phases if p['stage'] != 'result_signatures_saved'
                   and not (p['stage'] == 'http_end' and p['request'] == 4)])
        result = writes.analyze(self.batch)
        self.assertFalse(result['profile']['complete'])
        self.assertFalse(result['profile']['markers_seen']['result_signatures_saved'])
        end = result['windows']['to_last_ack']
        self.assertIsNone(end['saves'])
        self.assertEqual(end['stages']['http_results'], 2)
        self.assertEqual(end['http_results']['open'], 1)
        self.assertEqual(end['http_results']['complete'], 1)

    def test_paired_but_truncated_profiles_do_not_imply_fewer_writes(self):
        self.fixture()
        self.write('V-W-vault', self.vault[:-1])
        self.write('V-W-phases', self.phases[:-3])
        result = writes.analyze(self.batch)
        self.assertEqual(result['profile']['observed'], result['profile']['expected'])
        self.assertFalse(result['profile']['complete'])
        self.assertIsNone(result['windows']['to_last_ack']['saves'])

    def test_missing_ack_does_not_shorten_window(self):
        self.fixture()
        self.events['V-W'][-1].update(ack_ms=None, ack_mono_ms=None)
        self.report()
        result = writes.analyze(self.batch)
        self.assertEqual(result['ack_ms']['missing'], 1)
        self.assertIsNone(result['windows']['to_last_ack'])
        self.assertIsNone(result['windows']['store_to_ack'])
        self.assertIsNone(result['syncs'])
        self.assertIsNotNone(result['windows']['to_last_store'])

    def test_foreign_session_bad_hash_or_invalid_accounting_rejected(self):
        self.fixture()
        for name, mutate in (
                ('events', lambda x: x['V-W'][0].update(private='invalid')),
                ('after', lambda x: x.update(aligned=False)),
                ('clocks', lambda x: x['V-W'].update(offset=0)),
                ('mono-probe-0000', lambda x: x['V-W'].update(mono_session='a'*32)),
                ('V-W-inspect', lambda x: x.update(session_id='a'*32)),
                ('V-W-phases', lambda x: x[2].update(session_id='a'*32)),
                ('V-W-vault', lambda x: x[1].update(total_us=99)),
                ('V-W-vault', lambda x: x[1].update(extra='secret'))):
            with self.subTest(name=name):
                original, data = self.read(name), self.read(name)
                mutate(data)
                self.write(name, data)
                with self.assertRaisesRegex(ValueError, '^inconsistent result write evidence$'):
                    writes.analyze(self.batch)
                self.write(name, original)
        self.events['V-W'][0].update(session_id='f'*32, mono_session='f'*32)
        self.report()
        with self.assertRaises(ValueError):
            writes.analyze(self.batch)

    def test_cli_redacts_and_never_overwrites(self):
        self.fixture()
        args = ['--batch', str(self.batch), '--out', str(self.out)]
        self.assertEqual(writes.main(args), 0)
        output = self.out.read_text(encoding='utf8')
        for key in ('LABSYN', 'private', self.session, str(self.origin),
                    self.events['V-W'][0]['envelope_id']):
            self.assertNotIn(key, output)
        self.assertEqual(writes.main(args), 2)
        self.assertEqual(writes.main([*args[:-1], str(self.batch/'nested.json')]), 2)
        self.assertEqual(json.loads(output), json.loads(self.out.read_bytes()))


if __name__ == '__main__':
    unittest.main()
