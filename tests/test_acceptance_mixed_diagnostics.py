"""Interrupted mixed-session diagnostics. Synthetic failures only."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import test_acceptance_mixed_plan as simulation
from scripts.stage1 import mixed_live, mixed_session


class FailureDiagnostics(unittest.TestCase):
    def setUp(self):
        fixture = simulation.fixtures.MixedBacklog()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.fixture('MD-15', 'V-A')
        folder = self.enterContext(tempfile.TemporaryDirectory())
        batch = Path(folder) / 'live98' / 'batch-MIX'
        batch.mkdir(parents=True)
        self.sim = simulation.Sim(fixture, batch)
        self.notes = {}

    def failure(self):
        sim = self.sim
        plan = simulation.plan
        pins = {k: sim.fixture.pins[k] for k in plan.backlog.PENDING_FILES[:2]}
        with self.assertRaisesRegex(ValueError, '^mixed batch halted at dispatch$') as caught:
            plan.run(sim.batch, 'MD-15', sim.target, hooks=sim, expected_sha256=pins,
                     device_keys=sim.fixture.keys, failure_notes=self.notes)
        owner = SimpleNamespace(reconcile=Mock(return_value=self.notes))
        record = mixed_session._failure_record(caught.exception, 'driver-failure', owner)
        owner.reconcile.assert_called_once_with()
        self.assertEqual((record['error'], record['phase']), ('ValueError', 'dispatch'))
        self.assertTrue(record['reconcile_before_retry'])
        self.assertFalse(record['formal_case_passed'])
        raw = json.dumps(record)
        for secret in ('PRIVATE', 'LABMIX', 'test_acceptance', str(sim.batch), *sim.fixture.keys.values()):
            self.assertNotIn(secret, raw)
        origin = record['observed']['plan_failure']
        self.assertTrue(origin['sites'])
        for site in origin['sites']:
            self.assertEqual(site['file'], 'mixed_plan.py')
            self.assertEqual(set(site), {'file', 'line'})
            self.assertGreater(site['line'], 0)
        return origin

    def test_observation_timeout_after_66_durable_confirmations(self):
        observe = self.sim.observe

        def timeout():
            if len(self.sim.sent) == 66:
                raise subprocess.TimeoutExpired(['PRIVATE', str(self.sim.batch)], 8, output=b'PRIVATE')
            return observe()

        self.sim.observe = timeout
        detail = self.failure()
        self.assertEqual((detail['error'], detail['step']), ('TimeoutExpired', 'checkpoint-observe'))
        self.assertEqual((detail['dispatch_index'], detail['online_confirmed']), (65, 66))
        journal = (self.sim.batch/simulation.plan.JOURNAL).read_bytes()
        rows = [json.loads(line) for line in journal.splitlines()]
        self.assertEqual((rows[-1]['action'], rows[-1]['index']), ('online-confirmed', 65))
        self.assertEqual(len(self.sim.sent), 66)
        self.assertEqual(self.sim.off, {'V-A'})

    def test_send_timeout_has_no_confirmation_or_retry(self):
        send = self.sim.send_and_confirm

        def uncertain(role, marker):
            send(role, marker)
            raise TimeoutError('PRIVATE')

        self.sim.send_and_confirm = uncertain
        detail = self.failure()
        self.assertEqual((detail['step'], detail['online_confirmed']), ('send-and-confirm', 0))
        self.assertEqual(len(self.sim.sent), 1)

    def test_failed_fsync_does_not_count_as_confirmed(self):
        with patch.object(simulation.plan.os, 'fsync', side_effect=[None, None, None, OSError('PRIVATE')]):
            detail = self.failure()
        self.assertEqual((detail['step'], detail['online_confirmed']), ('journal-confirmation', 0))
        self.assertEqual(len(self.sim.sent), 1)

    def test_guard_rejection_preserves_invariant(self):
        self.sim.guard = lambda phase, remaining: phase != 'dispatch'
        detail = self.failure()
        self.assertEqual((detail['step'], detail['online_confirmed']), ('checkpoint-guard', 1))
        self.assertEqual(len(self.sim.sent), 1)

    def test_clocks_do_not_retry_on_gap(self):
        send = self.sim.send_and_confirm

        def stall(role, marker):
            self.sim.ms += simulation.plan.MAX_GAP_MS
            return send(role, marker)

        self.sim.send_and_confirm = stall
        detail = self.failure()
        self.assertEqual((detail['step'], detail['online_confirmed']), ('checkpoint-entry-clock', 1))
        self.assertEqual(len(self.sim.sent), 1)

    def test_reject_unknown_error_name_and_foreign_frame(self):
        foreign = type('PRIVATE', (Exception,), {})
        try:
            raise foreign('PRIVATE')
        except Exception as error:
            result = mixed_session._failure_record(error, 'launch', None)
        self.assertEqual((result['error'], result['sites']), ('Exception', []))
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_both_probe_roles_and_pre_cleanup_report_survive_wrapper(self):
        driver = object.__new__(mixed_live.PhoneRun)
        driver.owner = SimpleNamespace(failure_notes=self.notes)
        driver.off = {'V-A'}
        driver._read_state = Mock(side_effect=TimeoutError('PRIVATE'))
        for role in ('U-A', 'V-A'):
            self.assertRaises(TimeoutError, driver._state, role)
            detail = self.notes['observation_' + role]
            self.assertEqual(detail['stopped'], role == 'V-A')
            self.assertEqual(detail['sites'][-1]['file'], 'mixed_live.py')
        driver.batch, driver.target = self.sim.batch, 'V-A'
        driver.pins, driver.keys, driver.command_log = {}, {}, {}
        driver.checks, driver.wall_checks = [], []

        def abort(*args, failure_notes, **kwargs):
            failure_notes['plan_failure'] = dict(phase='dispatch', step='checkpoint-observe')
            raise ValueError('mixed batch halted at dispatch')

        with patch.object(mixed_live.plan, 'run', side_effect=abort):
            self.assertRaises(ValueError, driver.run, 'MD-15')
        probes = json.loads((driver.batch/'mixed-probes.json').read_bytes())
        self.assertEqual(probes['plan_failure'], self.notes['plan_failure'])
        owner = SimpleNamespace(reconcile=Mock(return_value=self.notes))
        final = mixed_session._failure_record(OSError('PRIVATE'), 'driver-failure', owner)
        self.assertEqual((final['error'], final['phase']), ('OSError', 'dispatch'))
        self.assertNotIn('PRIVATE', json.dumps([probes, final]))


if __name__ == '__main__':
    unittest.main()
