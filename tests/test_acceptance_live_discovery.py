import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.acceptance_evidence import sha, write_new
from scripts.acceptance_live_discovery import analyze, config_pairs


class DiscoveryEvidenceTests(unittest.TestCase):
    def test_config_pairs_must_share_sync_and_precede_pull(self):
        def match(middle):
            stages = ['sync_gate', 'http_config', 'http_leader', 'http_leader',
                      *middle, 'http_config', 'sync_released']
            return config_pairs([dict(stage=s, elapsed_us=1000 if i < 4 else 512000)
                                 for i, s in enumerate(stages)])
        self.assertEqual(1, match([])['between_475_and_650_ms'])
        for extra in (['http_pull'], ['sync_released', 'sync_gate'], ['http_leader']):
            self.assertEqual(0, match(extra)['interval']['n'])

    def make_batch(self, duplicate=False, partial=False):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        marker = 'private-101-U-W'
        event = dict(type='stored', text=marker, pull_request_ms=772, stored_ms=1524,
                     sync_begin_ms=401, pull_lag_probes=1, pull_discovery_ms=678,
                     pull_lag_timeout=1, pull_lag_get_ms=60, pull_unrelated='private')
        events = {'U-W': [dict(type='send', text=marker, click_ms=150)],
                  'U-A': [event] * (2 if duplicate else 1),
                  'V-A': [dict(type='stored', text=marker)], 'V-W': []}
        write_new(path/'events.json', events)
        for device in ('U-W', 'V-W'):
            write_new(path/(device+'-phases.json'), [
                dict(session_id='private', at_ms=169, stage='discover_private'),
                dict(session_id='private', at_ms=170, stage='discover_early'),
                dict(session_id='private', at_ms=1550, stage='discover_ready')])
        row = dict(source='U-W', sample=marker, queue_ms=108, send_count=1,
                   deliveries=[dict(target=d, visible_ms=ms, stored_ms=ms-5, render_ms=5,
                                    verified=True) for d, ms in
                               [('U-A', 1100), ('V-W', 1200), ('V-A', 1000)]])
        if partial:
            row['deliveries'].pop()
        write_new(path/'report.json', dict(samples=1, rows=[row], timing='approximate_wall_clock_ms',
                  offsets_ms={d: 5 if d == 'V-W' else 0 for d in events},
                  events_sha256=sha(path/'events.json')))
        return path

    def test_adjacent_threshold_session_scope_and_missing_telemetry(self):
        output = analyze(self.make_batch())
        self.assertNotIn('private', json.dumps(output))
        stats = output['by_target']
        self.assertEqual(0, stats['V-A']['over_limit'])
        self.assertEqual(1, stats['V-A']['pull_discovery_ms']['missing'])
        self.assertNotIn('deliveries_with', stats['V-A'])
        self.assertEqual(1, stats['U-A']['deliveries_with']['pull_lag_probes'])
        self.assertEqual(1, stats['V-W']['session_discovery']['discover_ready'])
        self.assertEqual(1, stats['U-A']['deliveries_with']['pull_lag_timeout'])
        self.assertEqual(60, output['slow_targets'][0]['pull_lag_get_ms'])
        self.assertNotIn('pull_lag_save_failed', stats['U-A']['deliveries_with'])
        self.assertEqual(2, len(output['slow_targets']))
        self.assertEqual([[15, 'discover_early']], output['slow_targets'][1]['phase_offsets'])

    def test_refuses_ambiguous_or_unbound_input(self):
        for batch in (self.make_batch(duplicate=True), self.make_batch(partial=True)):
            with self.assertRaises(ValueError):
                analyze(batch)
        batch = self.make_batch()
        (batch/'events.json').write_text('{}')
        with self.assertRaises(ValueError):
            analyze(batch)
