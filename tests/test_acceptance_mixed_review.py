"""The late controller update may only change the reviewed mixed-session code."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from scripts.stage1 import mixed_session as session


class DispatchReview(unittest.TestCase):
    def setUp(self):
        self.old = dict(tools={'gateway.py':'1'}, shell='2', manifest='3',
                        extra_tools={'scripts/stage1/mixed_'+n+'.py':n
                                     for n in ('plan','session','live','delivery','backlog','capture')})
        self.new = deepcopy(self.old)
        self.new.update(passed=True, prior='baseline', formal_case_passed=False)
        for name in ('live', 'plan', 'session'):
            self.new['extra_tools']['scripts/stage1/mixed_'+name+'.py'] = 'new-'+name
        self.hashes = dict(self.new['extra_tools'])
        self.enterContext(patch.object(session, 'sha', side_effect=lambda p:
                          self.hashes[p.relative_to(session.lab.ROOT).as_posix()]))

    def test_controller_only(self):
        self.assertEqual(session._dispatch_review(self.old, 'baseline', self.new), self.new)

    def test_changed_baseline_rejected(self):
        for field in ('tools', 'manifest', 'shell', 'prior', 'passed', 'formal_case_passed'):
            broken = dict(self.new, **{field:'wrong'})
            with self.subTest(field=field), self.assertRaises(ValueError):
                session._dispatch_review(self.old, 'baseline', broken)

    def test_disallowed_file_change_rejected(self):
        key = 'scripts/stage1/mixed_delivery.py'
        self.new['extra_tools'][key] = self.hashes[key] = 'unreviewed'
        self.assertRaises(ValueError, session._dispatch_review, self.old, 'baseline', self.new)

    def test_runtime_code_drift_rejected(self):
        self.hashes['scripts/stage1/mixed_plan.py'] = 'other'
        self.assertRaises(ValueError, session._dispatch_review, self.old, 'baseline', self.new)

    def test_missing_revised_file_rejected(self):
        del self.new['extra_tools']['scripts/stage1/mixed_plan.py']
        self.assertRaises(ValueError, session._dispatch_review, self.old, 'baseline', self.new)
