"""Synthetic clock, callback and temporary audit files only."""
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_acceptance_mixed_backlog as fixtures
from stage1 import mixed_plan as plan


class Sim:
    def __init__(self, fixture, batch):
        self.fixture, self.batch = fixture, batch
        self.target, self.sibling = fixture.target, fixture.sibling
        self.copy_files(plan.backlog.PENDING_FILES[:2])
        events = json.loads((fixture.batch / 'pending-events.json').read_bytes())
        self.rows = {r['text']: r for rows in events.values() for r in rows
                     if r['type'] == 'send' and r['text'].startswith('LABMIX-')}
        self.active = {}
        for pid, (d, key) in enumerate(fixture.keys.items(), 10):
            row = self.rows.get(f'LABMIX-000-{d}')
            self.active[d] = plan.Running(pid, row['mono_session'] if row else uuid4().hex, key)
        self.off = set()
        self.actions, self.sent, self.waits = [], [], []
        self.ms = 0

    def copy_files(self, names):
        for name in names:
            (self.batch / name).write_bytes((self.fixture.batch / name).read_bytes())
        return {name: self.fixture.pins[name] for name in names}

    def run(self):
        return plan.run(self.batch, self.fixture.case, self.target, hooks=self,
                        device_keys=self.fixture.keys, expected_sha256={
                            name: self.fixture.pins[name] for name in plan.backlog.PENDING_FILES[:2]})

    def now_ms(self):
        return self.ms

    def wait_ms(self, delay):
        self.waits.append(delay)
        self.ms += delay

    def guard(self, phase, remaining):
        return True

    def claim(self, batch, case, target):
        self.actions.append(('claim', target, len(self.sent)))
        return batch == self.batch and case == self.fixture.case and target == self.target

    def observe(self):
        return {d: plan.Stopped(True, True) if d in self.off else state for d, state in self.active.items()}

    def stop(self, role):
        self.actions.append(('stop', role, len(self.sent)))
        self.ms += 19_000
        self.off.add(role)
        return True

    def start(self, role):
        self.actions.append(('start', role, len(self.sent)))
        self.off.remove(role)
        row = self.rows.get(f'LABMIX-100-{role}')
        self.active[role] = replace(self.active[role], pid=self.active[role].pid + 100,
                                    mono_session=row['mono_session'] if row else uuid4().hex)
        return True

    def send_and_confirm(self, role, marker):
        self.sent.append((marker, role))
        self.ms += 1
        return self.rows[marker], set(self.active) - {role} - self.off

    def capture(self, phase):
        self.actions.append(('capture', phase, len(self.sent)))
        self.ms += 32
        names = plan.backlog.FINAL_FILES
        return self.copy_files(names[2:4] if phase == 'pending' else names[4:])


class MixedPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = {}
        for case, target in [('MD-15', 'U-A'), ('MD-18', 'V-W')]:
            fixture = fixtures.MixedBacklog()
            fixture.setUp()
            cls.addClassCleanup(fixture.doCleanups)
            fixture.fixture(case, target)
            cls.fixtures[case] = fixture

    def sim(self, case='MD-18'):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        batch = Path(tmp.name) / 'live98' / 'batch-MIX'
        batch.mkdir(parents=True)
        return Sim(self.fixtures[case], batch)

    def test_full_rotation_and_order(self):
        for target, sibling, reply in [('U-A', 'U-W', 'V-A'), ('U-W', 'U-A', 'V-W'),
                                       ('V-A', 'V-W', 'U-A'), ('V-W', 'V-A', 'U-W')]:
            for case in ('MD-15', 'MD-18'):
                with self.subTest(case=case, target=target):
                    sources = plan.ordered_samples(case, target, 'MIX')
                    peers = sorted(plan.backlog.ROLES - {target, sibling})
                    expected = ([sibling, reply] * 110 if case == 'MD-15' else
                                [peers[0]] * 50 + [peers[1]] * 50 + [sibling] * 20)
                    self.assertEqual(list(sources.values()), expected)
                    seen = Counter()
                    for marker, d in sources.items():
                        self.assertEqual(marker, f'LABMIX-{seen[d]:03d}-{d}')
                        seen[d] += 1
        for args in [('MD-19', 'U-A', 'MIX'), ('MD-15', 'U-B', 'MIX'), ('MD-18', 'V-W', 'a/b')]:
            self.assertRaises(ValueError, plan.ordered_samples, *args)

    def test_sibling_restart_and_automatic_recovery(self):
        for case, n in [('MD-15', 220), ('MD-18', 120)]:
            sim = self.sim(case)
            result = sim.run()
            self.assertEqual(sim.sent, list(plan.ordered_samples(case, sim.target, 'MIX').items()))
            mid = [('stop', sim.sibling, 200), ('start', sim.sibling, 200)] if case == 'MD-15' else []
            self.assertEqual(sim.actions, [('claim', sim.target, 0), ('stop', sim.target, 0), *mid,
                                           ('capture', 'pending', n), ('start', sim.target, n),
                                           ('capture', 'after', n)])
            self.assertEqual(result['controller_hold_ms'], 19_252 if mid else 1_800_032)
            self.assertEqual(sum(sim.waits), 0 if mid else 1_799_880)
            self.assertEqual(result['newly_verified'], n)
            self.assertEqual(result['previously_verified'], n * 2)
            self.assertFalse(result['formal_case_passed'] or result['timing_available'])
            self.assertNotIn(str(sim.batch), json.dumps(result))
            self.assertRaisesRegex(ValueError, 'preflight', sim.run)
            self.assertEqual(len(sim.sent), n)

    def test_guard_claim_and_baseline_fail_before_stop(self):
        for field in ('guard', 'claim', 'before.json'):
            sim = self.sim()
            if field == 'before.json':
                (sim.batch / field).write_bytes(b'{}')
            else:
                setattr(sim, field, Mock(return_value=1))
            self.assertRaisesRegex(ValueError, 'preflight', sim.run)
            self.assertFalse(sim.actions or sim.sent)

    def test_confirm_stop_and_hold_continuously(self):
        for problem in ('process', 'network', 'rollback', 'gap', 'stall', 'reconnect', 'lease'):
            sim = self.sim()
            if problem in ('process', 'network'):
                original = sim.observe
                sim.observe = lambda: original() | ({sim.target: plan.Stopped(
                    problem != 'process', problem != 'network')} if sim.off else {})
                self.assertRaisesRegex(ValueError, 'stop-target', sim.run)
                self.assertFalse(sim.sent)
            else:
                if problem == 'reconnect':
                    advance = sim.wait_ms
                    def reconnect(delay):
                        advance(delay)
                        sim.off.clear()
                    sim.wait_ms = reconnect
                elif problem == 'lease':
                    sim.guard = lambda phase, remaining: phase != 'hold'
                else:
                    sim.wait_ms = lambda delay: setattr(sim, 'ms', sim.ms + {
                        'gap': 75_001, 'rollback': -1, 'stall': 0}[problem])
                self.assertRaisesRegex(ValueError, 'hold', sim.run)
            self.assertEqual(sim.actions[-1][0], 'stop')

    def test_restart_must_preserve_key_and_replace_process_and_session(self):
        for field in ('key_id', 'pid', 'mono_session'):
            sim = self.sim('MD-15')
            original = sim.start
            def restart(role):
                old = sim.active[role]
                original(role)
                value = uuid4().hex if field == 'key_id' else getattr(old, field)
                sim.active[role] = replace(sim.active[role], **{field: value})
                return True
            sim.start = restart
            self.assertRaisesRegex(ValueError, 'restart-sibling', sim.run)
            self.assertEqual(len(sim.sent), 200)
            self.assertIn(sim.target, sim.off)

    def test_never_retry_bad_confirmation_or_dispatch(self):
        for problem in ('missing', 'marker', 'session', 'direction', 'clock', 'duplicate', 'exception'):
            sim = self.sim()
            original = sim.send_and_confirm
            def send(role, marker):
                row, recipients = original(role, marker)
                if problem == 'exception':
                    raise RuntimeError(str(sim.batch))
                if problem == 'duplicate' and len(sim.sent) == 2:
                    row['logical_message_id'] = sim.rows[sim.sent[0][0]]['logical_message_id']
                if problem == 'missing':
                    recipients.pop()
                if problem == 'marker':
                    row['text'] += '-other'
                if problem == 'session':
                    row['mono_session'] = uuid4().hex
                if problem == 'direction':
                    row['direction'] = 'incoming'
                if problem == 'clock':
                    row['queued_mono_ms'] = -1
                return row, recipients
            sim.send_and_confirm = send
            self.assertRaisesRegex(ValueError, '^mixed batch halted at dispatch$', sim.run)
            self.assertEqual(len(sim.sent), 2 if problem == 'duplicate' else 1)
            self.assertIn(sim.target, sim.off)

    def test_crash_after_dispatch_cannot_replay_incomplete_batch(self):
        sim = self.sim()
        send = sim.send_and_confirm
        def interrupted(role, marker):
            send(role, marker)
            raise TimeoutError('unknown command state')
        sim.send_and_confirm = interrupted
        self.assertRaisesRegex(ValueError, 'dispatch', sim.run)
        journal = sim.batch / plan.JOURNAL
        before = journal.read_bytes()
        rows = [json.loads(line) for line in before.splitlines()]
        self.assertEqual([r['action'] for r in rows], ['reserve', 'stop-target', 'intent'])
        self.assertEqual(rows[-1]['marker'], sim.sent[0][0])
        # Even if the lease and process state later become available, the
        # original command must first be resolved, never dispatched again.
        sim.off.clear()
        sim.actions.clear()
        self.assertRaisesRegex(ValueError, 'preflight', sim.run)
        self.assertFalse(sim.actions)
        self.assertEqual(len(sim.sent), 1)
        self.assertEqual(journal.read_bytes(), before)

    def test_failed_durable_intent_stops_before_first_send(self):
        sim = self.sim()
        with patch.object(plan.os, 'fsync', side_effect=[None, None, OSError('full')]):
            self.assertRaisesRegex(ValueError, 'dispatch', sim.run)
        self.assertFalse(sim.sent)
        self.assertTrue((sim.batch / plan.JOURNAL).exists())

    def test_completed_journal_binds_every_send_without_sensitive_data(self):
        sim = self.sim()
        sim.run()
        raw = (sim.batch / plan.JOURNAL).read_text(encoding='ascii')
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(rows[-1]['action'], 'reconciled')
        self.assertFalse(rows[-1]['formal_case_passed'])
        self.assertEqual(len(rows[-1]['inputs']), 6)
        self.assertEqual([r['index'] for r in rows if r['action'] == 'online-confirmed'], list(range(120)))
        for key in sim.fixture.keys.values():
            self.assertNotIn(key, raw)
        self.assertNotIn(str(sim.batch), raw)

    def test_reconcile_before_start_and_preserve_pins(self):
        for problem in ('pin', 'baseline', 'dispatch', 'pending-replaced'):
            sim = self.sim()
            original = sim.capture
            if problem == 'dispatch':
                sim.rows['LABMIX-000-U-A']['logical_message_id'] = uuid4().hex
            def capture(phase):
                pins = original(phase)
                if problem == 'pin':
                    pins['pending.json'] = '0' * 64
                if problem == 'baseline':
                    pins['before.json'] = '0' * 64
                if problem == 'pending-replaced' and phase == 'after':
                    (sim.batch / 'pending.json').write_bytes(b'{}')
                return pins
            sim.capture = capture
            after = problem == 'pending-replaced'
            self.assertRaisesRegex(ValueError, 'after' if after else 'pending', sim.run)
            self.assertEqual(sim.target in sim.off, not after)


if __name__ == '__main__':
    unittest.main()
