import json
from pathlib import Path
import tempfile
import unittest

from scripts.acceptance_live_upload_cost import analyze, paired_costs
from test_acceptance_live_write_overlap import fixture


class UploadCost(unittest.TestCase):
    def test_sum_components_per_send_and_exclude_receipt(self):
        phases, ledger = fixture('U-W', 0)
        result = paired_costs(ledger, phases, 1)
        initial = result['first_send']
        self.assertEqual(initial, result['all_sends'])
        self.assertEqual(initial['total_ms']['median_ms'], 230)
        self.assertEqual(initial['write_ms']['median_ms'], 170)
        self.assertEqual(initial['file_write_path_ms']['max_ms'], 188)
        self.assertEqual(initial['other_steps_ms']['max_ms'], 42)
        self.assertIsNone(initial['total_ms']['p95_ms'])
        self.assertEqual(initial['cumulative_file_bytes'], 500)
        with self.assertRaises(ValueError):
            paired_costs(ledger[1:], phases, 1)
        with self.assertRaises(ValueError):
            paired_costs(ledger, phases, 2)

    def test_slowest_tenth_uses_whole_pairs_before_percentiles(self):
        phases, ledger = [], []
        for i in range(20):
            marks, rows = fixture('U-W', 0)
            for mark in marks:
                mark['at_ms'] += 3000*i
                mark['elapsed_us'] += 3000000*i
            for row in rows:
                row['start_ms'] += 3000*i
                row['at_ms'] += 3000*i
            for slot in (0, 1):
                shorter = i*100 if slot == i%2 else 0
                rows[slot]['write_us'] -= shorter
                rows[slot]['total_us'] -= shorter
            phases.extend(marks)
            ledger.extend(rows)
        result = paired_costs(ledger, phases, 20)
        self.assertEqual(result['slowest_tenth']['samples'], 2)
        self.assertEqual(result['all_sends']['write_ms']['p95_ms'], 169.9)
        self.assertEqual(result['first_send']['write_ms']['max_ms'], 170)

    def test_evidence_is_redacted_and_binds_report_to_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            batch = Path(temp)
            phases, ledger = fixture('U-W', 0)
            report = dict(samples=1, rows=[dict(sample='private-marker', source='U-W', send_count=1)])
            for name, obj in [('plan', dict(samples={'private-marker': 'U-W'})), ('report', report),
                              ('U-W-phases', phases), ('U-W-vault', ledger)]:
                (batch/(name+'.json')).write_text(json.dumps(obj), encoding='utf8')
            out = analyze(batch)
            self.assertEqual(len(out['input_sha256']), 4)
            self.assertNotIn('private-marker', json.dumps(out))
            self.assertNotIn('session_id', json.dumps(out))
            report['rows'][0]['source'] = 'V-W'
            (batch/'report.json').write_text(json.dumps(report), encoding='utf8')
            with self.assertRaises(ValueError):
                analyze(batch)
