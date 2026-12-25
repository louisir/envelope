"""Synthetic validated diagnostic summaries. CLI writes only to a temporary directory."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import acceptance_stage1 as stage1
from scripts.acceptance_stage1 import online, outage


DEVICES = ('U-A', 'U-W', 'V-A', 'V-W')
PHONES = ('U-A', 'V-A')


def dist(limit=500, n=100):
    return dict(n=n, missing=100-n, median_ms=limit//2,
                p95_ms=limit if n == 100 else None, max_ms=limit)


def lan():
    cold = {d: dict(pending=100, stored=100, verified=100, complete=True,
                    duplicate_stores=0, last_store_ms=10000, ack_events=100,
                    last_ack_ms=11000) for d in PHONES}
    audit = dict(formal_case_passed=False, aligned=True, requested=400, expected=1200,
                 new=1200, verified=1200, removed=0, regressions=0, issues={},
                 observed=dict(stored_ms=1200, visible_ms=1200, ack_ms=1200),
                 backlog=dict(automatic_only=True, devices=cold),
                 **{'phones-stopped': {d: True for d in PHONES}})
    for d in ('U-W', 'V-W'):
        audit[d] = dict(duplicate_envelopes=0, duplicate_logical_messages=0)
    sources = {d: dict(samples=100, ambiguous_order=0, feedback=dist(100),
                       lower=dist(970), upper=dist(1000), queue=dist(200)) for d in DEVICES}
    mono = dict(formal_case_passed=False, timing='monotonic_ms_offscreen',
                invalid_indices=[], by_source=sources)
    return audit, mono


def interrupted(device='U-A'):
    sender = {'U-A': 'V-W', 'V-W': 'U-A'}[device]
    targets = {d: dict(verified=100, duplicates=0, invalid_order=0,
                       stored_ms=dist(), ack_ms=dist(700), visible_ms=dist(600))
               for d in DEVICES if d != sender}
    targets[device].update(stored_ms=dist(9900), ack_ms=dist(12000), visible_ms=dist(11000))
    if device in PHONES:
        targets[device].update(visible_ms=dist(11000, 27),
            list_projection=dict(rendered=False, from_restore_ms=dist(11000),
                                 monotonic_upper_ms=dist(11050), from_store_mono_ms=dist(1100)))
    return dict(formal_case_passed=False, offline=device, source=sender, samples=100,
                verified=300, by_target=targets, feedback_ms=dist(100), queue_ms=dist(250),
                driver_failure=False, duration_sufficient=True, elapsed_ms=1800100,
                binding_digest_matched=True, pending=dict(pending=100, verified=200),
                relay=dict(rejections_verified=True, pending_digest_checked=True, rejected_after_cut=10,
                           missing=[], foreground_checks=61, post_restore_check_ms=32002),
                recovery=dict(within_10s=100, before_restore=0, last_store_ms=9900),
                monotonic=dict(probes=2, ambiguous_order=0, before_restore=0, lower=dist(9800),
                               upper=dist(10000), last_store_upper_ms=10000))


class StageOneTests(unittest.TestCase):
    def check(self, result, issues):
        self.assertIs(result['formal_case_passed'], False)
        self.assertIsInstance(result['issues'], list)
        self.assertEqual(bool(result['issues']), issues, result['issues'])

    def test_online_boundaries_are_inclusive_and_source_specific(self):
        self.check(online(*lan()), False)
        for d in DEVICES:
            for changes in (dict(samples=99), dict(upper=dist(1001)), dict(ambiguous_order=1)):
                with self.subTest(device=d, changes=changes):
                    audit, mono = lan()
                    mono['by_source'][d].update(changes)
                    self.check(online(audit, mono), True)
        audit, mono = lan()
        mono['by_source']['V-A']['feedback']['max_ms'] = 101
        self.check(online(audit, mono), True)

    def test_invalid_clock_or_missing_receipt(self):
        audit, mono = lan()
        mono['invalid_indices'] = [0]
        self.check(online(audit, mono), True)
        audit, mono = lan()
        audit['verified'] -= 1
        self.check(online(audit, mono), True)

    def test_single_slow_visible_delivery_is_retained_without_replacing_p95(self):
        audit, mono = lan()
        audit.update(issues={'visible_ms_range': 1}, diagnostic_flags=['observed_issues'])
        mono['by_source']['V-A']['upper']['max_ms'] = 1800
        result = online(audit, mono)
        self.check(result, False)
        self.assertEqual(result['original_issues'], {'visible_ms_range': 1})
        self.assertEqual(result['by_source']['V-A']['upper']['max_ms'], 1800)
        self.assertEqual(result['n2'], 'not_tested')
        self.assertEqual(result['deferred_networks'], ['N2'])

    def test_both_cold_starts_must_be_automatic_complete_unique_and_timely(self):
        for device in PHONES:
            for changes in (dict(stored=99, complete=False), dict(verified=99, complete=False),
                            dict(last_store_ms=10001), dict(duplicate_stores=1, complete=False)):
                with self.subTest(device=device, changes=changes):
                    audit, mono = lan()
                    audit['backlog']['devices'][device].update(changes)
                    self.check(online(audit, mono), True)
        audit, mono = lan()
        audit['backlog']['automatic_only'] = False
        self.check(online(audit, mono), True)

    def test_android_list_presence_is_distinct_from_partial_viewport_visibility(self):
        result = outage(interrupted())
        self.check(result, False)
        self.assertEqual(result['geometric_missing'], 73)
        self.assertFalse(result['by_target']['U-A']['list_projection']['rendered'])
        data = interrupted()
        del data['by_target']['U-A']['list_projection']
        self.check(outage(data), True)
        data = interrupted()
        projection = data['by_target']['U-A']['list_projection']
        for key in ('from_restore_ms', 'monotonic_upper_ms', 'from_store_mono_ms'):
            projection[key] = dist(9000, 78)
        self.check(outage(data), True)

    def test_windows_uses_visible_events_without_android_list(self):
        self.check(outage(interrupted('V-W')), False)
        data = interrupted('V-W')
        data['by_target']['V-W']['visible_ms'] = dist(11000, 99)
        self.check(outage(data), True)

    def test_recovery_deadline_uses_monotonic_upper_bound_and_rejects_early_stores(self):
        for changes in (dict(last_store_upper_ms=10001, upper=dist(10001)),
                        dict(before_restore=1)):
            with self.subTest(changes=changes):
                data = interrupted()
                data['monotonic'].update(changes)
                self.check(outage(data), True)

    def test_outage_feedback_maximum_and_each_signed_receipt_matter(self):
        data = interrupted()
        data['feedback_ms']['max_ms'] = 101
        self.check(outage(data), True)
        data = interrupted()
        data['by_target']['U-A']['ack_ms'] = dist(12000, 99)
        self.check(outage(data), True)
        data = interrupted()
        data['verified'] = 299
        data['by_target']['V-A']['verified'] = 99
        self.check(outage(data), True)

    def test_archived_cold_run_keeps_missing_monotonic_origin_and_checks_hashes(self):
        audit, mono = lan()
        audit.update(input_sha256={'events.json': 'a'*64}, android='c'*64, windows='windows-live-v24')
        mono.update(input_sha256={'events': 'a'*64})
        cold = dict(issues=['U-A/missing_host_mono_ms'], complete=False,
                    input_sha256={'events.json': 'a'*64, 'U-A-launch.json': 'd'*64})
        with TemporaryDirectory() as root, patch.object(stage1.archive, 'prepare', return_value={'audit': audit}), \
                patch.object(stage1.timeline, 'analyze', return_value=mono), \
                patch.object(stage1.cold_clock, 'analyze', return_value=cold):
            batch = Path(root)
            (batch/'pending-baseline.json').touch()
            result = stage1.analyze(batch)
            self.assertFalse(result['cold_monotonic']['complete'])
            self.assertIn('U-A/missing_host_mono_ms', result['issues'])
            self.assertEqual(result['input_sha256']['U-A-launch.json'], 'd'*64)
            cold['input_sha256']['events.json'] = 'f'*64
            with self.assertRaises(ValueError):
                stage1.analyze(batch)

    def test_cli_fresh_external_output_exit_codes_and_hash_alignment(self):
        audit, mono = lan()
        audit.update(input_sha256={'events.json': 'a'*64}, android='c'*64, windows='windows-live-v24')
        mono.update(input_sha256={'events': 'a'*64})
        with TemporaryDirectory() as root, patch.object(stage1.archive, 'prepare', return_value={'audit': audit}), \
                patch.object(stage1.timeline, 'analyze', return_value=mono):
            batch = Path(root)/'batch-LAN'
            batch.mkdir()
            first, second = Path(root)/'first.json', Path(root)/'second.json'
            args = ['--batch', str(batch), '--out']
            self.assertEqual(stage1.main(args+[str(first)]), 0)
            original = first.read_bytes()
            self.check(json.loads(original), False)
            audit['verified'] -= 1
            self.assertEqual(stage1.main(args+[str(first)]), 2)
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual(stage1.main(args+[str(second)]), 1)
            self.check(json.loads(second.read_bytes()), True)
            self.assertEqual(stage1.main(args+[str(batch/'nested.json')]), 2)
            self.assertFalse((batch/'nested.json').exists())
            mono['input_sha256']['events'] = 'b'*64
            self.assertEqual(stage1.main(args+[str(Path(root)/'mixed.json')]), 2)
            self.assertFalse((Path(root)/'mixed.json').exists())


if __name__ == '__main__':
    unittest.main()
