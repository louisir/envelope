"""Synthetic owner only. No launch, network, or discovery of real processes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.acceptance_evidence import write_new
from scripts.stage1 import windows_local_restart as transport


class LocalRestartTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(transport.live, 'BASE', base))
        self.enterContext(patch.object(transport.live, 'LAB_PACKAGES', {'live99': 'synthetic'}))
        self.worker = self.enterContext(patch.object(transport.live, 'worker'))
        self.net = self.enterContext(patch.object(transport.psutil, 'net_connections', return_value=[]))
        process = self.enterContext(patch.object(transport.psutil, 'Process'))
        self.old = transport.plan.Running(100, 'a'*32, 'b'*32)
        root = base/'live99'
        state = root/'state'
        self.enterContext(patch.object(transport.live, 'local_state', return_value=state))
        self.build = 'windows-live-v29'
        directory = base/self.build
        directory.mkdir()
        self.ready = state/'out/ready.json'
        self.input = state/'in'
        self.input.mkdir(parents=True)
        self.ready.parent.mkdir()
        self.batch = root/'batch-DRY01'
        self.batch.mkdir()
        write_new(self.ready, dict(pid=100, ok=True, device_key_id=self.old.key_id, surface='wpf_offscreen',
                                   local_n3=False, session_id=self.old.mono_session, mono_session=self.old.mono_session))
        self.hashes = {}
        for name in transport.archive.BUILDS | {'Envelope.Windows.LabRelay.dll', transport.live.EXE}:
            (directory/name).write_text(name)
            self.hashes[name] = transport.sha(directory/name)
        all_files = dict(self.hashes)
        self.hashes.pop(transport.live.EXE)
        process.return_value.exe.return_value = str(directory/transport.live.EXE)
        self.owner = SimpleNamespace(
            binary=directory, batch=self.batch, root=root, keys={'U-W': self.old.key_id}, target='U-W',
            manifest=dict(run='live99', windows=self.build, windows_sha256=all_files),
            stop_intents={('U-W',100)}, vm=None, profile={}, guard=Mock(return_value=True),
            windows_state=Mock(return_value=transport.plan.Stopped(True,True)),
            local=Mock(pid=100), _launch_local=Mock(side_effect=self.fake_start))
        self.owner.local.poll.return_value = 0
        self.hooks = self.harness()

    def harness(self):
        return transport.LocalRestart(self.owner, self.old, observer_sha256=self.hashes[transport._DLL])

    def fake_start(self):
        self.ready.rename(self.ready.with_name('retired.json'))
        self.owner.local = Mock(pid=101)
        self.owner.local.poll.return_value = None

    def reserve(self):
        self.assertTrue(self.hooks.observer_verified(self.build, self.hashes))
        self.hooks.stopped()
        write_new(self.batch/'U-W-launch.json', dict(host_mono_ms=51, previous_pid=100,
                                                   previous_mono_session=self.old.mono_session))

    def test_only_inspect_then_clock(self):
        self.reserve()
        self.assertEqual(self.hooks.launch(), 101)
        self.assertIsNone(self.hooks.ready())
        write_new(self.ready, dict(pid=101))
        self.assertEqual(self.hooks.ready(), {'pid':101})
        self.assertRaises(ValueError, self.hooks.clock)
        self.hooks.inspect()
        self.hooks.clock()
        self.assertRaises(ValueError, self.hooks.clock)
        self.assertRaises(ValueError, self.hooks.inspect)
        self.assertRaises(ValueError, self.hooks.launch)
        self.assertEqual([c.args[-2:] for c in self.worker.call_args_list], [('U-W','inspect'),('U-W','clock')])
        self.owner._launch_local.assert_called_once_with()

    def test_observer_cannot_be_relabelled_v28(self):
        self.hashes[transport._DLL] = transport._OLD_V28
        self.assertRaises(ValueError, self.harness)
        self.assertRaises(ValueError, self.hooks.observer_verified, self.build, self.hashes)
        self.assertRaises(ValueError, self.hooks.launch)

    def test_external_pin_required_and_target_scoped(self):
        self.assertRaises(ValueError, self.hooks.observer_verified, 'windows-live-v28', self.hashes)
        self.owner.target = 'V-W'
        self.assertRaises(ValueError, self.harness)
        self.owner.target = 'U-W'
        self.owner.stop_intents.clear()
        self.assertRaises(ValueError, self.harness)

    def test_stopped_requires_exit_transport_and_empty_queue(self):
        self.hooks.observer_verified(self.build, self.hashes)
        self.owner.local.poll.return_value = None
        self.assertRaises(ValueError, self.hooks.stopped)
        self.owner.local.poll.return_value = 0
        self.net.return_value = [SimpleNamespace(pid=100)]
        self.assertRaises(ValueError, self.hooks.stopped)
        self.net.return_value = []
        (self.input/'unknown.tmp').touch()
        self.assertRaises(ValueError, self.hooks.stopped)
        self.owner._launch_local.assert_not_called()

    def test_new_queue_item_stops_before_launch(self):
        self.reserve()
        (self.input/'unexpected.json').touch()
        self.assertRaises(ValueError, self.hooks.launch)
        self.owner._launch_local.assert_not_called()

    def test_binary_drift_stops_before_launch(self):
        self.reserve()
        (self.owner.binary/transport.live.EXE).write_bytes(b'changed')
        self.assertRaises(ValueError, self.hooks.launch)
        self.owner._launch_local.assert_not_called()

    def test_missing_durable_reservation_blocks_launch(self):
        self.hooks.observer_verified(self.build, self.hashes)
        self.hooks.stopped()
        self.assertRaises(FileNotFoundError, self.hooks.launch)
        self.owner._launch_local.assert_not_called()

    def test_uncertain_launch_is_never_repeated(self):
        self.reserve()
        self.owner._launch_local.side_effect = TimeoutError()
        self.assertRaises(TimeoutError, self.hooks.launch)
        self.assertRaises(ValueError, self.hooks.launch)
        self.owner._launch_local.assert_called_once_with()

    def test_uncertain_command_is_never_reissued(self):
        self.reserve()
        self.hooks.launch()
        self.worker.side_effect = TimeoutError()
        self.assertRaises(TimeoutError, self.hooks.inspect)
        self.assertRaises(ValueError, self.hooks.inspect)
        self.assertRaises(ValueError, self.hooks.clock)
        self.worker.assert_called_once()

    def test_handle_replacement_invalidates_capture_even_with_same_pid(self):
        self.reserve()
        self.hooks.launch()
        self.owner.local = Mock(pid=101)
        self.owner.local.poll.return_value = None
        self.assertFalse(self.hooks.alive(101))
        self.assertRaises(ValueError, self.hooks.inspect)
        self.worker.assert_not_called()

    def test_guard_veto_is_observable(self):
        self.owner.guard.return_value = False
        self.assertIs(self.hooks.guard(10000, quiet=True), False)
        self.owner.guard.assert_called_once_with(10000, quiet=True)
