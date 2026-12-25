"""Offline phone path diagnostics must preserve missing samples and slow PCs."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_live_phone_path as path


class PhonePathTests(unittest.TestCase):
    def setUp(self):
        self.event = {key+'_ms': 111+5*i for i, key in enumerate(path.STAMPS)}
        self.event.update(identity_snapshot_us=4250, pull_discovery_ms=0, pull_http_ms=3)
        self.row = dict(source='V-A', queue_ms=100, deliveries=[
            dict(verified=True, target=d, stored_ms=143, visible_ms=t)
            for d, t in zip(('U-A', 'U-W', 'V-W'), (157, 150, 190))])

    def timing(self):
        return path._timing(self.event, self.row, 'U-A')

    def test_cross_device_wall_offset_and_latest_pc(self):
        values, last = self.timing()
        self.assertEqual(last, 'V-W')
        self.assertEqual(values['sync_to_store'], 40)
        self.assertEqual(values['queue_to_sync'], 3)
        self.assertEqual(values['store_to_visible'], 14)
        self.assertEqual(values['queue_to_visible'], 57)
        self.assertEqual(values['identity_snapshot'], 4.25)
        self.assertEqual(values['pull_discovery'], 0)
        for key in path.PARTS:
            self.assertEqual(5, values[key])

    def test_no_clamping_or_inventing_missing_parts(self):
        self.event.pop('directory_ready_ms')
        self.event.update(identity_snapshot_us=True, pull_http_ms=-1, pull_ready_ms=120)
        self.row['queue_ms'] = 104
        self.row['deliveries'][0]['visible_ms'] = 190
        values, last = self.timing()
        self.assertEqual(last, 'tie')
        for key in ('directory', 'open', 'identity_snapshot', 'pull_http', 'queue_to_sync', 'pull'):
            self.assertIsNone(values[key])
        self.assertEqual(values['queue_to_store'], 39)

    def test_every_target_must_be_verified_and_distinct(self):
        for patch in (dict(verified=1), dict(target='U-A'), dict(visible_ms=None)):
            with self.subTest(patch=patch):
                old = self.row['deliveries'][-1]
                self.row['deliveries'][-1] = dict(old, **patch)
                with self.assertRaises(ValueError):
                    self.timing()
                self.row['deliveries'][-1] = old
        self.row['deliveries'].pop()
        with self.assertRaises(ValueError):
            self.timing()

    def test_full_denominator_first_and_strict_boundary(self):
        rows = [dict(index=i, wall_last='U-W', all_upper_ms=1001 if not i else 1000,
                     wall_ms={'sync': 90 if i else None}) for i in range(100)]
        result = path._group(rows)
        self.assertEqual(result['first'], rows[0])
        self.assertEqual(result['over_1s_upper'], [rows[0]])
        self.assertEqual(result['upper_ms']['p95_ms'], 1000)
        self.assertEqual(result['wall_ms']['sync']['missing'], 1)
        self.assertIsNone(result['wall_ms']['sync']['p95_ms'])
        with self.assertRaises(ValueError):
            path._group(rows[1:])

    def test_bad_source_and_incomplete_input_cannot_create_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            batch, out = Path(tmp)/'batch-SYN', Path(tmp)/'stats.json'
            batch.mkdir()
            with self.assertRaises(ValueError):
                path.analyze(batch, 'V-W')
            self.assertEqual(2, path.main(['--batch', str(batch), '--source', 'V-A', '--out', str(out)]))
            self.assertFalse(out.exists())


if __name__ == '__main__':
    unittest.main()
