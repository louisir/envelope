"""Offline tests of catalog completeness, scope review and evidence binding."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_cases as cases


def sample_delivery(instance):
    _, direction, mode, route, *_ = instance.split('_')
    targets, rows = [], []
    roles = [('peer', direction[-1])]
    if mode == 'multi':
        roles += [('peer', 'W' if direction[-1] == 'A' else 'A'),
                  ('mirror', 'W' if direction[0] == 'A' else 'A')]
    for n, (role, platform) in enumerate(roles):
        device, envelope = f'device{n}', f'env{n}'
        targets.append(dict(device=device, envelope_id=envelope, role=role, platform=platform))
        paths = {'direct': ['direct'], 'route': ['direct', 'route'],
                 'mailbox': ['direct', 'route', 'mailbox'],
                 'recovery': ['direct', 'route', 'mailbox', 'direct'],
                 'ackloss': ['direct', 'direct']}[route if n == 0 else 'direct']
        steps = [dict(via=p, envelope_id=envelope, result='ack_lost' if route == 'ackloss'
                      else 'failed') for p in paths]
        steps[-1]['result'] = 'confirmed'
        rows.append(dict(logical_id='msg1', device=device, envelope_id=envelope, body_sha256='a'*64,
                         verified=True, reopened=True, ack_verified=True, false_success=False,
                         stored=1, displayed=1, pending_after_restart=route == 'recovery', attempts=steps))
    return dict(sent=[dict(logical_id='msg1', source='from', platform=direction[0],
                           body_sha256='a'*64, targets=targets)], received=rows)


class CatalogTests(unittest.TestCase):
    def test_sources_and_minimum_directions_are_not_aliases(self):
        plan = cases.make_plan()
        rows = {r['case_id']: r for r in plan['cases']}
        self.assertEqual(plan['counts'], {'product': 112, 'md': 40, 'ha': 24})
        self.assertEqual(set(plan['pending_review']), set(rows))
        self.assertEqual(len(rows), 176)
        self.assertEqual(rows['REL-08']['priority'], 'P2')
        self.assertEqual(rows['MD-36']['priority'], 'P1')
        self.assertIn('四发送源', rows['MD-14']['title'])
        self.assertIn('NET-12', rows['HA-02']['related'])
        self.assertIn('HA-02', rows['NET-12']['related'])
        self.assertEqual(rows['REC-06']['review_hint'], 'legacy_identity_rules')
        for key in ('MSG-03_W-A_N3', 'MSG-03_A-A_N2', 'MD-14_U-W_N1', 'MD-36_V-A_N2',
                    'MD-23_V-A', 'MD-24_U-W', 'GRP-01_owner-A_consensus', 'HA-02_base',
                    'GRP-09_owner-W_verified', 'MD-31_A_ordinary', 'MD-31_W_restore',
                    'NET-01_A-W_multi_ackloss', 'NET-01_W-W_single_route'):
            self.assertIn(key, plan['instances'])

    def test_cannot_use_generic_or_limits_only_matrix(self):
        for key, generic in [('NET-01', 'A-W'), ('GRP-01', 'owner-A'), ('MD-31', 'base')]:
            matrix = cases.make_plan()['matrix']
            matrix[key]['variants'][0] = generic
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'missing'):
                cases.make_plan(matrix=matrix)

    def test_delivery_trace_rejects_loss_duplicates_false_success_and_unproven_paths(self):
        for route, change in [
            ('direct', lambda d: d['received'].pop()),
            ('route', lambda d: d['received'].append(d['received'][0])),
            ('mailbox', lambda d: d['received'][0]['attempts'].pop(0)),
            ('recovery', lambda d: d['received'][0].update(pending_after_restart=False)),
            ('ackloss', lambda d: d['received'][0]['attempts'][0].update(result='failed')),
            ('ackloss', lambda d: d['received'][0]['attempts'][0].update(envelope_id='new')),
            ('direct', lambda d: d['received'][2].update(device='revoked')),
            ('direct', lambda d: d['received'][0].update(false_success=True)),
            ('direct', lambda d: d['received'][1].update(verified=False)),
            ('direct', lambda d: d['received'][1].update(stored=True)),
            ('direct', lambda d: d['received'][1].update(displayed=2)),
            ('direct', lambda d: d['received'][1].update(body_sha256='b'*64)),
        ]:
            key = 'NET-01_A-W_multi_' + route + '_extra'
            fixture = sample_delivery(key)
            cases.check_delivery(key, fixture)
            change(fixture)
            with self.subTest(route=route), self.assertRaises(ValueError):
                cases.check_delivery(key, fixture)

    def test_no_implicit_skips_and_no_duplicated_variants(self):
        for variants in (['A'], [], ['A', 'W', 'W'], ['A', '../W']):
            matrix = cases.make_plan()['matrix']
            matrix['REL-01']['variants'] = variants
            with self.subTest(variants=variants), self.assertRaises(ValueError):
                cases.make_plan(matrix=matrix)
        matrix.pop('HA-24')
        with self.assertRaises(ValueError):
            cases.make_plan(matrix=matrix)
        for sha in ('', '0' * 64, 'x' * 64, '1' * 63):
            with self.assertRaises(ValueError):
                cases.make_plan(sha)

    def test_missing_case_duplicated_case_or_bad_priority_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = Path(tmp)
            for name in [*cases.SOURCES.values(), 'acceptance-plan.md']:
                shutil.copyfile(cases.DOCS/name, docs/name)
            check = docs/'acceptance-checklist.md'
            baseline = check.read_text(encoding='utf8')
            for altered in ('| REL-02 | P0', '| REMOVED | P0', '| REL-01 | P8'):
                check.write_text(baseline.replace('| REL-01 | P0', altered), encoding='utf8')
                with self.assertRaises(ValueError):
                    cases.make_plan(docs=docs)


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan = self.root/'plan.json'
        self.results = self.root/'results.json'
        self.candidate = cases.digest(b'candidate')
        self.matrix = cases.make_plan()['matrix']
        for row in self.matrix.values():
            row.update(basis='synthetic fixture', reviewer='test')
        self.matrix['REL-01']['variants'] = ['A_LG', 'A_Moto', 'W']
        self.prepare()
        self.records = []

    def prepare(self):
        self.manifest = cases.make_plan(self.candidate, self.matrix)
        self.plan.write_text(json.dumps(self.manifest), encoding='utf8')
        self.context = dict(run_id='TEST', plan_sha256=cases.sha(self.plan),
                            candidate_sha256=self.candidate)

    def record(self, key='REL-01_A_LG', status='passed', n=1, **extra):
        record = dict(instance_id=key, attempt=n, status=status, **extra)
        if status in ('passed', 'failed'):
            trace = self.root/f'{key}-{n}.log'
            trace.write_text(f'synthetic {key} / {n}', encoding='utf8')
            proof = dict(**self.context, **record, expected='value', actual='observation',
                         executor='test', started_at=f'2026-11-01T00:00:0{n}Z',
                         finished_at=f'2026-11-01T00:00:0{n}Z',
                         files=[dict(path=trace.name, sha256=cases.sha(trace))])
            if key.startswith('NET-01_'):
                proof.update(sample_delivery(key))
            elif key.startswith(('GRP-', 'MD-31_')):
                proof.update(positive_observation='synthetic allow', negative_observation='synthetic deny',
                             feature_operational=True)
            path = trace.with_suffix('.json')
            cases.write_new(path, proof)
            record['evidence'] = dict(path=path.name, sha256=cases.sha(path))
        self.records.append(record)
        return record

    def report(self):
        self.results.write_text(json.dumps(dict(**self.context, attempts=self.records)), encoding='utf8')
        return cases.evaluate(self.plan, self.results)

    def test_fully_scoped_synthetic_matrix_only_closes_evidence_check(self):
        for key in self.manifest['instances']:
            self.record(key)
        report = self.report()
        self.assertTrue(report['cases_passed'])
        self.assertFalse(report['formal_case_passed'])
        self.assertEqual(report['parents']['REL-01'], {'passed': 3})
        self.records.pop()
        self.assertFalse(self.report()['cases_passed'])

    def test_limits_or_summary_alone_cannot_pass(self):
        for key in ('NET-01_A-W_multi_recovery', 'MD-31_A_read', 'GRP-02_owner-W_ordinary'):
            ref = self.record(key)['evidence']
            path = self.root / ref['path']
            proof = cases.read(path)
            proof.update(received=[], feature_operational=False)
            path.write_text(json.dumps(proof), encoding='utf8')
            ref['sha256'] = cases.sha(path)
        self.assertEqual(self.report()['summary']['invalid'], 3)

    def test_missing_blocked_failed_and_unreviewed(self):
        self.matrix['REL-01']['basis'] = ''
        self.prepare()
        self.record()
        self.record('REL-01_W', 'failed', issue_id='BUG1')
        self.record('MD-23_U-A', 'blocked', issue_id='LAB1')
        report = self.report()
        self.assertEqual(report['parents']['REL-01'], {'unreviewed': 1, 'not_run': 1, 'failed': 1})
        self.assertEqual(report['instances']['MD-23_U-A'], 'blocked')
        self.assertFalse(report['cases_passed'])

    def test_retest_requires_history_and_valid_evidence_for_both_attempts(self):
        self.record(status='failed', issue_id='BUG1')
        second = self.record(n=2, resolved_issue='BUG1', reason='fixture repaired', retest_of=1)
        self.assertEqual(self.report()['instances']['REL-01_A_LG'], 'passed')
        second['resolved_issue'] = 'OTHER'
        self.assertEqual(self.report()['errors'][0]['reason'], 'wrong_retest_issue')
        second['resolved_issue'] = 'BUG1'
        (self.root/'REL-01_A_LG-1.log').write_text('changed', encoding='utf8')
        self.assertEqual(self.report()['errors'][0]['reason'], 'artifact_hash_mismatch')
        self.records.pop(0)
        self.assertEqual(self.report()['errors'][0]['reason'], 'out_of_order_or_duplicate_attempt')

    def test_foreign_proofs_and_duplicate_attempt_rejected(self):
        record = self.record()
        self.records.append(dict(record, instance_id='REL-01_W'))
        self.records.append(record)
        report = self.report()
        self.assertEqual(report['summary']['invalid'], 2)
        self.assertEqual({x['reason'] for x in report['errors']},
                         {'foreign_evidence', 'out_of_order_or_duplicate_attempt'})

    def test_empty_or_unbound_evidence_not_accepted(self):
        ref = self.record()['evidence']
        path = self.root/ref['path']
        proof = cases.read(path)
        for change in (dict(actual=' '), dict(files=[]), dict(candidate_sha256='1' * 64),
                       dict(started_at='2026-11-01T02:20:14'), dict(run_id='other')):
            path.write_text(json.dumps({**proof, **change}), encoding='utf8')
            ref['sha256'] = cases.sha(path)
            self.assertEqual(self.report()['summary']['invalid'], 1)
        for foreign in ('../escape.json', 'C:/abs', '/abs', 'nested\\unsafe'):
            ref['path'] = foreign
            self.assertEqual(self.report()['errors'][0]['reason'], 'bad_evidence_path')

    def test_tampered_plan_foreign_candidate_and_unplanned_cases(self):
        self.context['candidate_sha256'] = 'a' * 64
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            self.report()
        self.prepare()
        self.records.append(dict(instance_id='HA-25_fake', status='passed', attempt=1))
        with self.assertRaisesRegex(ValueError, 'unknown instance'):
            self.report()
        self.manifest['instances'].popitem()
        self.plan.write_text(json.dumps(self.manifest), encoding='utf8')
        self.context['plan_sha256'] = cases.sha(self.plan)
        with self.assertRaisesRegex(ValueError, 'documentation'):
            self.report()

    def test_cli_default_catalog_cannot_pass_empty_run(self):
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            inventory = self.root/'catalog.json'
            self.assertEqual(cases.main(['plan', '--out', str(inventory)]), 0)
            cases.write_new(self.results, dict(run_id='TEST', candidate_sha256=None,
                                               plan_sha256=cases.sha(inventory), attempts=[]))
            out = self.root/'report.json'
            args = ['evaluate', '--results', str(self.results), '--plan', str(inventory), '--out', str(out)]
            self.assertEqual(cases.main(args), 1)
            self.assertFalse(cases.read(out)['cases_passed'])
            self.assertEqual(cases.main(args), 2)


if __name__ == '__main__':
    unittest.main()
