import json
from pathlib import Path
import tempfile
import unittest

from scripts.acceptance_live_write_overlap import VAULT_STEPS, analyze, classify, summarize


def fixture(device, offset):
    origin = 1_800_000_000_000 + offset
    session = ('a' if device == 'U-W' else 'b') * 32
    phases, vault = [], []

    def mark(at, stage, request=0):
        phases.append(dict(session_id=session, at_ms=origin+at, elapsed_us=at*1000,
                           stage=stage, request=request, status=0))

    def save(at, write):
        mark(at, 'save_start')
        row = dict.fromkeys(VAULT_STEPS, 0)
        row.update(start_ms=origin+at, at_ms=origin+at+write+30, total_us=(write+30)*1000,
                   prepare_us=3000, serialize_us=10000, encrypt_us=2000, encode_us=6000, open_us=4000,
                   write_us=write*1000, flush_us=5000, plaintext_bytes=100, ciphertext_bytes=100, file_bytes=250)
        vault.append(row)
        mark(at+write+30, 'save_done')

    first, second, last = (1000, 1180, 1420) if device == 'U-W' else (1030, 1270, 1780)
    mark(0, 'begin')
    mark(950, 'send_gate')
    save(first, 80)
    save(second, 90)
    for i in (1, 2, 3):
        mark(second+120+i, 'http_store', i)
    for i in (1, 2, 3):
        mark(second+125+i, 'http_end', i)
        mark(second+125+i, 'receipt_done')
    save(last, 110)
    mark(last+145, 'send_released')
    mark(2300, 'end')
    return phases, vault


class WriteOverlap(unittest.TestCase):
    def batch(self, offset=320):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name)
        offsets = {'U-W': 0, 'V-W': offset}
        report = dict(timing='approximate_wall_clock_ms', samples=2, offsets_ms=offsets,
                      rows=[dict(source=d, sample='private-marker-'+d, send_count=1) for d in offsets])
        files = {'report.json': report}
        for device, value in offsets.items():
            phases, vault = fixture(device, value)
            files[device+'-phases.json'] = phases
            files[device+'-vault.json'] = vault
        for name, obj in files.items():
            (path/name).write_text(json.dumps(obj), encoding='utf-8')
        return path, files

    def test_correct_clock_sign_and_only_output_statistics(self):
        for offset in (320, -800):
            path, _ = self.batch(offset)
            result = analyze(path)
            self.assertFalse(result['formal_case_passed'])
            self.assertTrue(result['complete'] and result['temporal_association_only'])
            self.assertEqual(result['min_gap_ms'], 50)
            for device in result['devices'].values():
                groups = device['groups']
                self.assertEqual((device['saves'], device['sends']), (3, 1))
                self.assertEqual(groups['before_store']['all']['n'], 2)
                self.assertEqual(groups['first_before_store']['long_overlap']['n'], 1)
                self.assertEqual(groups['second_before_store']['boundary']['n'], 1)
                self.assertEqual(groups['other']['apart']['n'], 1)
                self.assertEqual(groups['before_store']['all']['write_ms']['median_ms'], 85)
                self.assertEqual(groups['all']['all']['total_ms']['max_ms'], 140)
                self.assertIsNone(groups['all']['all']['total_ms']['p95_ms'])
                self.assertIsNone(groups['other']['boundary']['write_ms']['median_ms'])
            for value in ('private-marker', 'a'*32, 'b'*32, '1800000', 'session_id', 'offsets_ms', str(path)):
                self.assertNotIn(value, json.dumps(result))

    def test_write_intersection_not_total_save_and_nearest_rank(self):
        path, files = self.batch()
        # Delay V-W write by one microsecond without moving either endpoint
        # of the whole save. The 50 ms intersection drops below threshold.
        rows = files['V-W-vault.json']
        rows[0]['open_us'] += 1
        rows[0]['flush_us'] -= 1
        (path/'V-W-vault.json').write_text(json.dumps(rows), encoding='utf-8')
        for device in analyze(path)['devices'].values():
            group = device['groups']['all']
            self.assertEqual(group['boundary']['n'], 2)
            self.assertEqual(group['long_overlap']['n'], 0)
        summary = summarize([(None, 'apart', i, i+200) for i in range(1, 21)])
        self.assertEqual(summary['other']['apart']['write_ms']['p95_ms'], 19)
        self.assertEqual(summary['all']['all']['total_ms']['p95_ms'], 219)

    def test_gap_threshold_multiple_peers_and_unobserved_edges(self):
        def label(peer, coverage=(0, 500_000)):
            return list(classify([(100_000, 300_000, None, 240_000)], peer, coverage, 50_000))[0][1]

        self.assertEqual(label([(0, 50_000), (350_000, 390_000)]), 'apart')
        self.assertEqual(label([(0, 50_001)]), 'boundary')
        self.assertEqual(label([(349_999, 390_000)]), 'boundary')
        self.assertEqual(label([(110_000, 140_000), (180_000, 210_000)]), 'boundary')
        self.assertEqual(label([(110_000, 140_000), (180_000, 230_000)]), 'long_overlap')
        self.assertEqual(label([(0, 1)] , coverage=(0, 301_000)), 'boundary')

    def test_fail_closed_on_incomplete_or_inconsistent_sources(self):
        for name, change in (
            ('report', lambda r: r['offsets_ms'].update({'U-W': 1})),
            ('report', lambda r: r['offsets_ms'].update({'V-W': True})),
            ('report', lambda r: r['offsets_ms'].update({'V-W': -30001})),
            ('report', lambda r: r.update(samples=4)),
            ('report', lambda r: r['rows'][0].update(send_count=2)),
            ('U-W-vault', lambda r: r.pop()),
            ('U-W-vault', lambda r: r.reverse()),
            ('U-W-vault', lambda r: r[0].update(total_us=999)),
            ('U-W-vault', lambda r: r[0].update(prepare_us=True)),
            ('U-W-vault', lambda r: r[0].update(extra='private')),
            ('V-W-phases', lambda p: p.pop(3)),
            ('V-W-phases', lambda p: p.pop(-2)),
            ('V-W-phases', lambda p: p[1].update(session_id='c'*32)),
            ('V-W-phases', lambda p: p[2].update(elapsed_us=p[3]['elapsed_us'])),
            ('V-W-phases', lambda p: p[6].update(request=p[7]['request'])),
            ('V-W-phases', lambda p: p[6].update(stage='http_pull')),
            ('V-W-phases', lambda p: p[2].update(elapsed_us=p[2]['elapsed_us']-150_000)),
        ):
            with self.subTest(name=name, change=change):
                path, files = self.batch()
                obj = files[name+'.json']
                change(obj)
                (path/(name+'.json')).write_text(json.dumps(obj), encoding='utf-8')
                with self.assertRaises(ValueError):
                    analyze(path)
