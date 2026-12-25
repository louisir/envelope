"""Synthetic Win4 capture, observer UTC and remote cleanup safety checks."""
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1]/'scripts')]
import acceptance_win4_remote as remote
import acceptance_win4_retire as retire
import acceptance_live_result_writes as writes
import test_acceptance_win4_report as fixture


class ProfileTests(unittest.TestCase):
    def setUp(self):
        case = fixture.Win4Report()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.batch = case.batch

    def test_independent_audit_does_not_infer_saves(self):
        report = writes.analyze(self.batch,windows_only=True)
        self.assertEqual(report['topology'],'windows_four_offscreen')
        self.assertEqual(report['stored_ms']['n'],100)
        self.assertFalse(report['profile']['phases_captured'])
        self.assertFalse(report['formal_case_passed'])

    def test_unverified_cut_refused(self):
        (self.batch/'n3-rejects.jsonl').unlink()
        with self.assertRaises(ValueError):
            writes.analyze(self.batch,windows_only=True)


class ObserverTests(unittest.TestCase):
    def test_anchor_requires_authenticated_recipient_role_and_core(self):
        vm = object.__new__(remote.Remote)
        vm.core, vm.role = remote.MIRROR_HASH, 'V-A'
        vm.ps = MagicMock()
        with self.assertRaises(ValueError):
            vm.anchor()
        vm.role,vm.core='U-A','other'
        with self.assertRaises(ValueError):
            vm.anchor()
        vm.ps.assert_not_called()

    def test_bounded_anchor_rejects_disagreement_and_bad_wall(self):
        vm=object.__new__(remote.Remote)
        vm.role,vm.core='U-A',remote.MIRROR_HASH
        for jump,shift in [(0,32000),(600,32000),(0,62000)]:
            with self.subTest(jump=jump,shift=shift):
                epoch = 1790000000000
                vm.ps=MagicMock(side_effect=[f'{epoch+i+shift}\n{i+(jump if i==400 else 0)}'
                                            for i in (100,200,300,400)])
                with patch.object(remote.time,'time_ns',side_effect=[
                        (epoch+i)*1_000_000 for i in (98,102,197,203,296,304,395,405)]):
                    if jump or shift>60000:
                        with self.assertRaises(RuntimeError):
                            vm.anchor()
                    else:
                        self.assertEqual(vm.anchor()['epoch_ms'],epoch)


class RetireTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(package=next(iter(retire.PACKAGES)), manifest='f'*64,
                        sha256=next(iter(retire.PACKAGES.values())),total_bytes=3200)
        self.vm = MagicMock(role='V-A',run='live90')
        self.vm.storage.return_value = dict(status='ok')

    def test_wrong_host_or_run_never_touched(self):
        for role in ('U-W','U-A','V-W','extra'):
            with self.assertRaises(ValueError):
                retire.retire(self.vm,role,[self.row],True)
        self.vm.run='live07'
        with self.assertRaises(ValueError):
            retire.retire(self.vm,'V-A',[self.row],True)
        self.vm.ps.assert_not_called()

    def test_package_names_and_hashes_pinned(self):
        for key in ('sha256','manifest','package'):
            row = dict(self.row)
            row[key] = '../foreign'
            with self.assertRaises(ValueError):
                retire.command(row,True)
        with self.assertRaises(ValueError):
            retire.source(Path('unknown.zip'))

    def test_low_disk_or_unknown_acl_stops_before_package_command(self):
        self.vm.ps.return_value = 'unknown'
        with self.assertRaises(ValueError):
            retire.retire(self.vm,'V-A',[self.row],True)
        self.vm.ps.return_value = 'existing'
        self.vm.storage.return_value = dict(status='unknown')
        with self.assertRaises(ValueError):
            retire.retire(self.vm,'V-A',[self.row],True)
        self.assertEqual(self.vm.ps.call_count,2)

    def test_guarded_dry_run_and_file_scoping(self):
        self.vm.ps.side_effect=['existing','confirmed']
        result=retire.retire(self.vm,'V-A',[self.row],False)
        self.assertEqual(result['reclaimed_file_bytes'],0)
        script=self.vm.ps.call_args.args[0]
        self.assertIn("'verify' -eq 'retire'",script)
        self.assertNotIn('-Recurse',script)
        self.assertIn('ReparsePoint',script)
        self.assertLess(script.index(self.row['manifest']),script.index('Remove-Item'))
        self.assertIn('[IO.Directory]::Delete($p,$false)',script)
        self.assertNotIn('state',script)
