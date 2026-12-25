"""Local synthetic records and a fake clock only. No transport or worker."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import test_acceptance_windows_persistence as synthetic
from scripts.stage1 import windows_restart as restart


class Fake:
    def __init__(self, fixture):
        self.ns = 150_000_000_000
        self.ready_after_ms = 12500
        self.ready_data = fixture.read(fixture.ready)
        self.snapshot = dict(fixture.read(fixture.inspect), id='t' + '1'*32)
        session = self.ready_data['mono_session']
        self.reply = dict(ok=True, id='t' + '2'*32, surface='wpf_offscreen', pid=12,
                          mono_session=session, session_id=session, mono_ms=12500)
        self.actions = []
        self.guards = []
        self.started = None
        self.deployed = True
        self.off = restart.plan.Stopped(True, True)

    def observer_verified(self, build, hashes):
        return self.deployed and build == 'windows-live-v29' and 'Envelope.Windows.Acceptance.dll' in hashes

    def monotonic_ns(self):
        return self.ns

    def guard(self, remaining_ms, *, quiet):
        self.guards.append((self.ns, remaining_ms, quiet))
        return True

    def sleep(self, seconds):
        self.ns += round(seconds * restart.NS_PER_MS * 1000)

    def stopped(self):
        return self.off

    def launch(self):
        self.actions.append(('launch', self.ns))
        self.started = self.ns
        return 12

    def alive(self, pid):
        return pid == 12

    def ready(self):
        self.actions.append(('ready', self.ns))
        if self.ns - self.started >= self.ready_after_ms * restart.NS_PER_MS:
            return self.ready_data

    def inspect(self):
        self.actions.append(('inspect', self.ns))
        return self.snapshot

    def clock(self):
        self.actions.append(('clock', self.ns))
        self.ns += 1_200_000  # The recorded upper endpoint must round up.
        return self.reply


class WindowsRestart(unittest.TestCase):
    def prepare(self, case='MD-18'):
        fixture = synthetic.WindowsPersistence()
        self.addCleanup(fixture.doCleanups)
        fixture.prepare(case=case)
        self.f = fixture
        self.keys = fixture.f.keys
        self.launch, self.ready, self.inspect, self.probe = restart.persistence.files('U-W')[-4:]
        launch = fixture.read(self.launch)
        self.previous = restart.plan.Running(launch['previous_pid'], launch['previous_mono_session'],
                                             self.keys['U-W'])
        self.case = case
        self.fresh()

    def fresh(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.batch = folder/'live99'/'batch-MIX'
        self.batch.mkdir(parents=True)
        self.pins = {}
        for name in restart.backlog.PENDING_FILES:
            self.copy(name)
        self.hooks = Fake(self.f)

    def copy(self, name):
        (self.batch/name).write_bytes((self.f.f.batch/name).read_bytes())
        self.pins[name] = self.f.f.pins[name]

    def run_capture(self, target='U-W'):
        return restart.capture(self.batch, self.case, target, previous=self.previous,
                               expected_sha256=self.pins, device_keys=self.keys, hooks=self.hooks)

    def test_both_sizes_bind_the_actual_launch_and_all_ten_artifacts(self):
        for case, count in [('MD-15', 220), ('MD-18', 120)]:
            with self.subTest(case=case):
                self.prepare(case)
                pins = self.run_capture()
                self.assertEqual(set(pins), {self.launch, self.ready, self.inspect, self.probe})
                self.assertEqual(json.loads((self.batch/self.launch).read_bytes()), self.f.read(self.launch))
                self.assertEqual(json.loads((self.batch/self.probe).read_bytes()), self.f.read(self.probe))
                self.assertEqual(json.loads((self.batch/self.ready).read_bytes()), self.hooks.ready_data)
                self.assertEqual(json.loads((self.batch/self.inspect).read_bytes()), self.hooks.snapshot)
                for name in ('after.json', 'events.json'):
                    self.copy(name)
                report = restart.persistence.analyze(self.batch, case, 'U-W', expected_sha256=self.pins | pins,
                                                     device_keys=self.keys)
                self.assertEqual(report['stored'], count)
                self.assertEqual(report['target_missing_visible'], count-100)
                self.assertEqual(report['first_100_last_upper_ms'], 10000)
                self.assertFalse(report['formal_case_passed'])
                calls = [x for x, _ in self.hooks.actions if x != 'ready']
                self.assertEqual(calls, ['launch', 'inspect', 'clock'])
                start = self.hooks.started
                self.assertTrue(all(t - start >= 10_000_000_000 for _, t in self.hooks.actions[1:]))
                quiet = [t for t, _, q in self.hooks.guards if q]
                self.assertGreaterEqual(len(quiet), 20)
                self.assertLessEqual(max(y-x for x, y in zip(quiet, quiet[1:])), 500_000_000)

    def test_gate_rejects_unavailable_role_observer_and_unverified_stop(self):
        self.prepare()
        unusable = Mock()
        self.hooks = unusable
        for target in ('V-W', 'U-A', 'V-A', 'x'):
            self.assertRaises(ValueError, self.run_capture, target)
        self.assertFalse(unusable.mock_calls)
        for off in (None, restart.plan.Stopped(False, True), restart.plan.Stopped(True, False)):
            self.fresh()
            self.hooks.off = off
            self.assertRaises(ValueError, self.run_capture)
            self.assertFalse(self.hooks.actions)
        self.fresh()
        self.hooks.deployed = False
        self.assertRaises(ValueError, self.run_capture)
        self.assertFalse(self.hooks.actions)
        self.fresh()
        plan = self.f.read('plan.json')
        plan['build'] = 'windows-live-v28'
        file = self.batch/'plan.json'
        file.write_text(json.dumps(plan), encoding='utf8')
        self.pins[file.name] = restart.seal.sha(file)
        self.hooks.observer_verified = Mock(return_value=True)
        self.assertRaises(ValueError, self.run_capture)
        self.assertFalse(self.hooks.actions)

    def test_existing_artifacts_and_tampered_pending_prevent_any_launch(self):
        self.prepare()
        for name in (self.launch, self.ready, self.inspect, self.probe, 'after.json', 'events.json'):
            self.fresh()
            dest = self.batch/name
            dest.write_bytes(b'keep')
            self.assertRaises(ValueError, self.run_capture)
            self.assertEqual(dest.read_bytes(), b'keep')
            self.assertFalse(self.hooks.actions)
        self.fresh()
        self.pins['pending.json'] = '0'*64
        self.assertRaises(ValueError, self.run_capture)
        self.assertFalse(self.hooks.actions)

    def test_pending_mutated_during_stop_check_blocks_launch(self):
        self.prepare()
        def stopped():
            path = self.batch/'pending-events.json'
            path.write_bytes(path.read_bytes() + b' ')
            return self.hooks.off
        self.hooks.stopped = stopped
        self.assertRaises(ValueError, self.run_capture)
        self.assertFalse(self.hooks.actions)
        self.assertFalse((self.batch/self.launch).exists())

    def test_uncertain_launch_is_reserved_and_never_dispatched_twice(self):
        self.prepare()
        def fail():
            self.assertTrue((self.batch/self.launch).is_file())
            raise TimeoutError()
        self.hooks.launch = Mock(side_effect=fail)
        self.assertRaises(TimeoutError, self.run_capture)
        self.assertRaises(ValueError, self.run_capture)
        self.hooks.launch.assert_called_once()
        self.assertFalse((self.batch/self.ready).exists())

    def test_guard_and_handle_checked_even_during_quiet_period(self):
        self.prepare()
        for path in ('guard', 'alive'):
            self.fresh()
            original = getattr(self.hooks, path)
            def interrupt(*args, **kwargs):
                if self.hooks.ns >= 154_000_000_000:
                    return False
                return original(*args, **kwargs)
            setattr(self.hooks, path, interrupt)
            self.assertRaises(ValueError, self.run_capture)
            self.assertEqual(self.hooks.actions, [('launch', 150_000_000_000)])

    def test_invalid_clock_or_timeout_does_not_post_commands(self):
        self.prepare()
        for behavior in ('frozen', 'backwards', 'unready'):
            self.fresh()
            if behavior == 'unready':
                self.hooks.ready_after_ms = 61000
            else:
                self.hooks.sleep = lambda _: setattr(self.hooks, 'ns', self.hooks.ns - int(behavior == 'backwards'))
            self.assertRaises(ValueError, self.run_capture)
            self.assertFalse(any(a in ('inspect', 'clock') for a, _ in self.hooks.actions))
        self.fresh()
        self.hooks.ready_after_ms = 60000
        self.assertRaises(ValueError, self.run_capture)
        self.assertFalse(any(a in ('inspect', 'clock') for a, _ in self.hooks.actions))
        self.assertFalse((self.batch/self.probe).exists())

    def test_probe_that_returns_after_deadline_is_rejected(self):
        self.prepare()
        self.hooks.ready_after_ms = 59750
        original = self.hooks.clock
        def late():
            self.hooks.sleep(.250)
            return original()
        self.hooks.clock = late
        self.assertRaises(ValueError, self.run_capture)
        self.assertEqual(sum(a == 'clock' for a, _ in self.hooks.actions), 1)
        self.assertFalse((self.batch/self.probe).exists())

    def test_rejects_process_or_identity_changes_and_bad_receipts(self):
        self.prepare()
        for source, field, value in [('ready_data', 'pid', 11), ('ready_data', 'local_n3', True),
                                     ('ready_data', 'device_key_id', self.keys['V-W']),
                                     ('ready_data', 'session_id', self.previous.mono_session),
                                     ('snapshot', 'session_id', self.previous.mono_session),
                                     ('reply', 'id', self.hooks.snapshot['id']), ('reply', 'pid', 13),
                                     ('reply', 'mono_session', self.previous.mono_session)]:
            with self.subTest(source=source, field=field):
                self.fresh()
                getattr(self.hooks, source)[field] = value
                self.assertRaises(ValueError, self.run_capture)
        self.fresh()
        self.hooks.snapshot['messages'][0]['ack_replicated'] = False
        self.assertRaises(ValueError, self.run_capture)
        self.fresh()
        self.hooks.snapshot['messages'][0]['logical_message_id'] = 'a'*32
        self.assertRaises(ValueError, self.run_capture)

    def test_rejects_replaced_files_or_process_before_sealing(self):
        self.prepare()
        for change in ('pending', 'inspect', 'ready'):
            self.fresh()
            clock = self.hooks.clock
            def swap():
                if change == 'ready':
                    self.hooks.ready_data['pid'] = 14
                else:
                    path = self.batch/('pending.json' if change == 'pending' else self.inspect)
                    path.write_bytes(path.read_bytes() + b' ')
                return clock()
            self.hooks.clock = swap
            self.assertRaises(ValueError, self.run_capture)

    def test_unknown_inspection_reply_does_not_relaunch_or_repost(self):
        self.prepare()
        self.hooks.inspect = Mock(side_effect=TimeoutError())
        self.assertRaises(TimeoutError, self.run_capture)
        self.assertRaises(ValueError, self.run_capture)
        self.assertTrue((self.batch/self.ready).exists())
        self.hooks.inspect.assert_called_once()
        self.assertEqual(sum(a == 'launch' for a, _ in self.hooks.actions), 1)


if __name__ == '__main__':
    unittest.main()
