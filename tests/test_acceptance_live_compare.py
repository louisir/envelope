"""Synthetic, offline comparison of previously archived metrics."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_live_compare as compare


def dist(n=20, ms=40):
    return dict(n=n, missing=0, median_ms=ms, p95_ms=ms*2, max_ms=ms*3)


class CompareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/'reports'/'result.md'
        self.archives = self.root/'archive'
        self.archives.mkdir()
        for i in (1, 2):
            self.fixture(f'TAG0{i}', i)

    def write(self, tag, kind, **data):
        path = self.archives/f'{tag}-{kind}.json'
        path.write_text(json.dumps(dict(formal_case_passed=False, secret='hidden-value', **data)), encoding='utf8')

    def fixture(self, tag, n):
        metrics = {f'{d}/{k}': dist(ms=ms) for d in compare.WINDOWS+compare.PHONES
                   for k, ms in [('feedback_ms', 8), ('queue_ms', 100), ('all_visible_ms', 400)]}
        devices = {d: dict(pending=100, stored=100, verified=100, ack_events=100, duplicate_stores=0,
                           complete=True, last_store_ms=12000, last_ack_ms=15900) for d in compare.PHONES}
        backlog = dict(devices=devices, automatic_only=True, formal_case_passed=False)
        base = dict(source='SEED1')
        self.write(tag, 'audit', batch=tag, windows=f'windows-live-v{n}', android='f'*64, requested=80,
                   expected=240, observed=dict(stored_ms=240, visible_ms=240, ack_ms=239), new=240,
                   removed=0, regressions=0, aligned=True, verified=240, metrics=metrics, backlog=backlog,
                   diagnostic_flags=['hidden-value'], all_visible=dist(80, 400), all_visible_in_1s=70,
                   input_sha256={'recovery-events.json': 'a'*64}, **{'pending-baseline': base},
                   **{d: dict(duplicate_envelopes=0, duplicate_logical_messages=1) for d in compare.WINDOWS})
        self.write(tag, 'cold', auto_recovery=backlog, baseline=base, source_sha256='a'*64,
                   stats={d: dict(count=100, within_10s=78, first_ms=2300, last_ms=12000) for d in devices})
        self.write(tag, 'phases', sources_sha256={'recovery-events': 'a'*64},
                   windows={d: dict(save_start=dist(325, 83.12345)) for d in compare.WINDOWS},
                   android={d: dict(count=100, first_offsets_ms=dict(sync_begin_ms=1200, stored_ms=2300),
                             pull_ms=dict(pull_request_ms=900, pull_verify_ms=10, pull_persist_ms=8),
                             directory=dist(100, 15), sql=dist(100, 7)) for d in compare.PHONES})
        self.write(tag, 'stalls', limit_ms=1000,
                   summary=dict(samples=80, incomplete=0, invalid_lines=0, median_ms=400, max_ms=1200,
                                slow_rpc_count=49, within_limit=dict(samples=70),
                                over_limit=dict(samples=10, with_rpc=9, with_first_second_rpc=5)))

    def edit(self, kind, fn):
        path = self.archives/f'TAG01-{kind}.json'
        obj = json.loads(path.read_bytes())
        fn(obj)
        path.write_text(json.dumps(obj), encoding='utf8')

    def run_cli(self, *tags):
        with redirect_stderr(io.StringIO()) as stderr:
            status = compare.main(['--dir', str(self.archives), '--tags', *(tags or ('TAG02', 'TAG01')),
                                   '--out', str(self.out)])
        self.assertNotIn('hidden-value', stderr.getvalue())
        return status

    def report(self):
        self.assertEqual(self.run_cli(), 0)
        return self.out.read_text(encoding='utf8')

    def test_all_sections_preserve_order_and_omit_raw_fields(self):
        original = {p: p.read_bytes() for p in self.archives.iterdir()}
        report = self.report()
        self.assertLess(report.index('TAG02'), report.index('TAG01'))
        self.assertEqual(original, {p: p.read_bytes() for p in self.archives.iterdir()})
        self.assertNotIn('hidden-value', report)
        for wanted in ('非正式验收', 'windows-live-v2', '70/80 | 400/800/1200', '240/240 | 0 | 0/0 | 0/0/1 | 0/1',
                       '78/100 | 2300 | 12000 | 15900', '20 | 8/16/24 | 100/200/300 | 400/800/1200',
                       '325 | 0 | 83.123/166.247/249.37', '900/10/8', '15/缺测/缺测/7', '49 | 10 | 9 | 5'):
            self.assertIn(wanted, report)

    def test_visibility_caution_for_changed_or_unknown_apk(self):
        warning = '先核对 Android 可见判据'
        path = self.archives/'TAG02-audit.json'
        data = json.loads(path.read_bytes())
        data['android'] = 'e' * 64
        path.write_text(json.dumps(data), encoding='utf8')
        def report(apk):
            self.edit('audit', lambda row: row.update(android=apk))
            return compare.render(self.archives, ['TAG01', 'TAG02'])
        self.assertIn(warning, report(None))
        self.assertIn(warning, report('b' * 64))
        self.assertNotIn(warning, report('E' * 64))

    def test_missing_optional_archive_and_incomplete_ack(self):
        for kind in ('phases', 'cold', 'stalls'):
            (self.archives/f'TAG01-{kind}.json').unlink()
        self.edit('audit', lambda a: a['backlog']['devices']['U-A'].update(ack_events=99))
        report = self.report()
        self.assertIn('| TAG01 | U-A | 100 | 100/100/99 | 0 | 缺测 | 缺测 | 12000 | 缺测 |', report)
        self.assertIn('| TAG01 | V-W | 缺测 | 缺测 | 缺测 |', report)
        self.assertIn('| TAG01 | 缺测 | 缺测 | 缺测 | 缺测 | 缺测 |', report)

    def test_incomplete_distribution_and_short_sample_have_no_p95(self):
        self.edit('audit', lambda a: a['metrics']['U-A/queue_ms'].update(n=19, missing=1))
        self.edit('phases', lambda a: a['windows']['V-W']['save_start'].update(n=4))
        report = self.report()
        self.assertIn('100/缺测/300 | 400/800/1200 | 0/1/0', report)
        self.assertIn('4 | 0 | 83.123/缺测/249.37', report)

    def test_no_overwrite(self):
        report = self.report()
        self.assertEqual(self.run_cli(), 2)
        self.assertEqual(self.out.read_text(encoding='utf8'), report)

    def test_conflicting_sources_invalid_measurements_and_tags_rejected(self):
        for kind, fn in [
            ('audit', lambda a: a.update(batch='WRONG')),
            ('audit', lambda a: a.update(windows='hidden-value')),
            ('audit', lambda a: a.update(formal_case_passed=True)),
            ('audit', lambda a: a['metrics']['U-W/queue_ms'].update(median_ms='hidden-value')),
            ('cold', lambda a: a.update(source_sha256='b'*64)),
            ('phases', lambda a: a['sources_sha256'].update({'recovery-events': 'b'*64})),
            ('stalls', lambda a: a['summary'].update(samples=90)),
        ]:
            with self.subTest(kind=kind):
                self.edit(kind, fn)
                self.assertEqual(self.run_cli(), 2)
                self.assertFalse(self.out.exists())
                self.fixture('TAG01', 1)
        for tags in (('TAG01', 'TAG01'), ('NOAUDIT',), ('../hidden-value',)):
            self.assertEqual(self.run_cli(*tags), 2)
            self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
