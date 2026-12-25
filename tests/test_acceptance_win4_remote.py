"""Read-only mocked SSH tests for the isolated Windows outage bench."""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, call, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_win4_remote as bench


class RemoteTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'live90'
        self.root.mkdir()
        self.patch = patch.object(bench.live, 'BASE', self.base)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.client = object.__new__(bench.Remote)
        self.client.ps = Mock()
        self.client.sftp = Mock()
        self.client.root = 'relative/live90/'
        self.client.role = 'V-A'

    def test_no_contact_for_phone_fixture_or_unknown_slot(self):
        for name, role in [('live07', 'V-W'), ('live08', 'V-A'), ('live90', 'U-W'), ('LIVE90x', 'U-A')]:
            with self.assertRaises(ValueError):
                bench.Remote(role, {}, self.base / name)

    def test_summary_excludes_private_output_and_does_not_require_stopping_simulator(self):
        data = dict(idle=True, ports_free=True, workers=0, queue_empty=True,
                    desktop8=False, simulation_active=True, existing=False, user='private')
        self.client.ps.side_effect = [json.dumps(data), f'{100*bench.GIB} {32*bench.GIB}']
        report = self.client.preflight()
        self.assertNotIn('private', json.dumps(report))
        self.assertTrue(report['idle'])
        self.assertTrue(report['simulation_active'])
        self.assertFalse(report['desktop8'])
        self.assertEqual(report['storage']['status'], 'ok')
        for bad in (dict(workers=1), dict(ports_free=False), dict(queue_empty=False),
                    dict(idle=1), dict(workers=False), dict(simulation_active='busy')):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                self.client.ps.side_effect = [json.dumps(data | bad)]
                self.client.preflight()

    def test_idle_required_before_start_and_experimental_worker_only(self):
        with self.assertRaises(RuntimeError):
            self.client.start()
        self.client.ps.assert_not_called()
        self.client.bin = 'win4-'+'c'*16
        self.client.ps.return_value = ''
        with self.assertRaises(RuntimeError):
            self.client.start()
        self.client.ps.return_value = 'ready'
        self.client.start()
        args, kw = self.client.ps.call_args
        self.assertEqual(kw, {'wait': False})
        self.assertIn('WindowStyle Hidden', args[0])
        self.assertIn('BelowNormal', args[0])
        self.assertIn('abort-'+self.client.launch_id, args[0])
        self.assertNotIn('Stop-Process', args[0])

    def test_identity_is_not_replaced_on_existing_directory(self):
        (self.root/'config.json').write_bytes(b'config')
        (self.root/'cluster').mkdir()
        (self.root/'cluster/V-A.json').write_bytes(b'slot32')
        (self.root/'cluster/V-W.json').write_bytes(b'other')
        archive = self.root / 'win4-test.zip'
        archive.write_bytes(b'example')
        self.client.ps.side_effect = ['ready', 'existing']
        self.client.storage = Mock(return_value=dict(margin_bytes=2*bench.GIB))
        self.client.get = Mock(side_effect=[b'config', b'other'])
        with patch.object(bench, '_package', return_value=(archive, {}, 100)), self.assertRaises(RuntimeError):
            self.client.deploy(self.root, self.base)
        self.client.sftp.open.assert_not_called()
        self.client.sftp.put.assert_not_called()

    def test_reads_storage_before_upload_and_blocks_unknown_commands(self):
        archive = self.root/'win4-test.zip'
        archive.write_bytes(b'example')
        self.client.ps.return_value = 'ready'
        self.client.storage = Mock(return_value=dict(margin_bytes=400))
        with patch.object(bench, '_package', return_value=(archive, {}, 10)), self.assertRaises(RuntimeError):
            self.client.deploy(self.root, self.base)
        self.client.sftp.put.assert_not_called()
        for name in ('../../config.json', 'wrong.tmp', 'a/b.json', '..\\state.json'):
            with self.assertRaises(ValueError):
                self.client.post(name, b'')
        self.client.sftp.open.assert_not_called()

    def test_unverified_build_and_stale_archive_rejected(self):
        binary = self.base/'windows-live-v26'
        binary.mkdir()
        relay = self.base/'windows-relay'
        relay.mkdir()
        for file in ('Envelope.Windows.Acceptance.exe', 'Envelope.Windows.Acceptance.dll',
                     'Envelope.Windows.Core.dll', 'Envelope.Windows.dll', 'envelope_ffi.dll',
                     'coreclr.dll', 'hostpolicy.dll', 'hostfxr.dll', 'PresentationFramework.dll'):
            (binary/file).write_bytes(b'test')
        for file in ('Envelope.Windows.LabRelay.exe', 'Envelope.Windows.LabRelay.dll'):
            (relay/file).write_bytes(b'test')
        with self.assertRaises(ValueError):
            bench._package(self.root, binary)
        def fixture_hash(path):
            if path.name == 'Envelope.Windows.Core.dll':
                return '96212ecfc92f48989da52d3db9dcf21cc2cd1b9747930584f6a94390aa7ce175'
            return hashlib.sha256(path.read_bytes()).hexdigest()
        with patch.object(bench.live, 'sha', side_effect=fixture_hash):
            archive, table, _ = bench._package(self.root, binary)
            self.assertNotIn('config.json', table)
            with zipfile.ZipFile(archive, 'a') as z:
                z.writestr('foreign.dll', b'wrong')
            with self.assertRaises(RuntimeError):
                bench._package(self.root, binary)


class SimulationLinkTests(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.transport.request_port_forward.side_effect = [38443, 38444]
        self.link = bench._SimulationLink(self.transport)

    def test_bind_fixed_pair_one_handler_then_release_both(self):
        self.link.open()
        requests = self.transport.request_port_forward.call_args_list
        self.assertEqual([req.args for req in requests],
                         [('127.0.0.1', 38443), ('127.0.0.1', 38444)])
        self.assertIs(requests[0].kwargs['handler'], requests[1].kwargs['handler'])
        with patch.object(bench.threading, 'Thread') as thread, \
                patch.object(bench.socket, 'create_connection') as connect:
            channel = Mock()
            src = ('127.0.0.1', 60100)
            dst = ('127.0.0.1', 38444)
            requests[1].kwargs['handler'](channel, src, dst)
            thread.assert_called_once_with(target=self.link._serve, args=(channel, src, dst), daemon=True)
            thread.return_value.start.assert_called_once()
            connect.assert_not_called()
        self.link.close()
        self.link.close()
        self.assertEqual(self.transport.cancel_port_forward.call_args_list,
                         [call('127.0.0.1', 38444), call('127.0.0.1', 38443)])

    def test_server_refusal_releases_first_port(self):
        self.transport.request_port_forward.side_effect = [38443, OSError('refused')]
        with self.assertRaisesRegex(RuntimeError, 'unavailable'):
            self.link.open()
        self.transport.cancel_port_forward.assert_called_once_with('127.0.0.1', 38443)
        self.assertTrue(self.link.closed.is_set())

    def test_reject_non_loopback_unknown_ports_and_stale_channels(self):
        self.link.open()
        origin = ('127.0.0.1', 35555)
        target = ('127.0.0.1', 38443)
        with patch.object(bench.socket, 'create_connection') as connect:
            for src, dst in [(('192.0.2.2', 35555), target), (origin, ('192.0.2.2', 38443)),
                             (origin, ('127.0.0.1', 38445)), (origin, ('localhost', 38443)),
                             (None, target), (origin, ())]:
                channel = Mock()
                self.link._serve(channel, src, dst)
                channel.close.assert_called_once()
            self.link.close()
            self.link._serve(Mock(), origin, target)
            connect.assert_not_called()

    def test_each_listener_uses_exact_same_local_port_and_transfers_only_stream_bytes(self):
        self.link.open()
        for port in (38443, 38444):
            with self.subTest(port=port), patch.object(bench.socket, 'create_connection') as connect, \
                    patch.object(bench.select, 'select') as select:
                upstream = connect.return_value.__enter__.return_value
                upstream.recv.side_effect = [b'from-local', b'']
                channel = Mock()
                channel.recv.return_value = b'from-peer'
                select.side_effect = [([upstream, channel], [], []), ([upstream], [], [])]
                self.link._serve(channel, ('127.0.0.1', 40217), ('127.0.0.1', port))
                connect.assert_called_once_with(('127.0.0.1', port), timeout=4)
                channel.sendall.assert_called_once_with(b'from-local')
                upstream.sendall.assert_called_once_with(b'from-peer')
                channel.close.assert_called_once()
        self.link.close()

    def test_only_sim31_has_reverse_link_and_uses_same_pid_path(self):
        for role in ('U-A', 'V-A', 'V-W'):
            with self.subTest(role=role):
                remote = object.__new__(bench.Remote)
                remote.role = role
                remote.sftp = MagicMock()
                remote.run = 'live90'
                remote.root = 'AppData/Local/EnvelopeAcceptance/live90/'
                if role in bench.PASSIVE:
                    remote.epoch = 1789000000000
                remote.client = Mock()
                remote.client.get_transport.return_value = self.transport
                remote.bin = 'win4-'+'a'*16
                remote.ps = MagicMock(side_effect=['ready', 'loopback', None] if role == 'U-A' else ['ready', None])
                remote.start()
                script = remote.ps.call_args.args[0]
                if role == 'V-W':
                    script = remote.sftp.open.return_value.__enter__.return_value.write.call_args.args[0].decode()
                self.assertEqual("ENVELOPE_WIN4_MONO_EPOCH_MS='1789000000000'" in script, role in bench.PASSIVE)
                self.assertEqual('Envelope.Windows.LabRelay.exe' in script, role != 'U-A')
                self.assertIn('worker.pid', script)
                self.assertIn('WindowStyle Hidden', script)
                self.assertIn('BelowNormal', script)
                remote.close()
                remote.client.close.assert_called_once()
        self.assertEqual(self.transport.request_port_forward.call_count, 2)
        self.assertEqual(self.transport.cancel_port_forward.call_count, 2)

    def test_failed_listener_verification_blocks_launch_and_releases_pair(self):
        remote = object.__new__(bench.Remote)
        remote.role = 'U-A'
        remote.bin = 'win4-'+'a'*16
        remote.client = Mock()
        remote.client.get_transport.return_value = self.transport
        remote.ps = Mock(side_effect=['ready', 'unexpected'])
        with self.assertRaisesRegex(RuntimeError, 'unconfirmed'):
            remote.start()
        self.assertEqual(remote.ps.call_count, 2)
        self.assertEqual(self.transport.cancel_port_forward.call_count, 2)


if __name__ == '__main__':
    unittest.main()
