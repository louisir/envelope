import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts import acceptance_live as live


class WindowsDeployTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name).resolve()
        self.run = self.base / 'live08'
        self.binary = self.base / 'windows-live-v28'
        self.relay = self.base / 'windows-relay'
        for folder in (self.run, self.binary, self.relay):
            folder.mkdir()
        for name in (live.EXE, 'Envelope.Windows.Acceptance.dll', 'Envelope.Windows.Core.dll',
                     'Envelope.Windows.dll', 'envelope_ffi.dll'):
            (self.binary / name).write_bytes(b'client')
        for name in ('Envelope.Windows.LabRelay.exe', 'Envelope.Windows.LabRelay.dll'):
            (self.relay / name).write_bytes(b'legacy')
        ctx = patch.object(live, 'BASE', self.base)
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_legacy_and_bundled_relays_never_mix(self):
        old, _ = live.vm_package(self.run, self.binary)
        for file in self.relay.iterdir():
            (self.binary / file.name).write_bytes(b'new')
        new, _ = live.vm_package(self.run, self.binary)
        self.assertNotEqual(old, new)
        for archive, expected in [(old, b'legacy'), (new, b'new')]:
            with zipfile.ZipFile(archive) as package:
                for file in self.relay.iterdir():
                    self.assertEqual(expected, package.read(file.name))
        (self.binary / 'Envelope.Windows.LabRelay.dll').unlink()
        with self.assertRaises(ValueError):
            live.vm_package(self.run, self.binary)

    def test_identity_and_public_entry_are_excluded_and_archive_rechecked(self):
        for name in ('fixture.json', 'config.json', 'envelope-ha.json', 'Envelope.Windows.exe', 'test.key'):
            path = self.binary / name
            path.write_bytes(b'not part of the program')
            with self.assertRaises(ValueError):
                live.vm_package(self.run, self.binary)
            path.unlink()
        archive, _ = live.vm_package(self.run, self.binary)
        with zipfile.ZipFile(archive, 'a') as package:
            package.writestr('extra.txt', b'unexpected')
        with self.assertRaises(RuntimeError):
            live.vm_package(self.run, self.binary)

    def test_preinstalled_cache_and_sftp_fallback_both_verify(self):
        (self.run / 'cluster').mkdir()
        (self.run / 'config.json').write_bytes(b'config')
        (self.run / 'cluster' / 'V-W.json').write_bytes(b'fixture')
        archive, _ = live.vm_package(self.run, self.binary)
        for available in (True, False):
            vm = Mock()
            vm.root = 'live08/'
            vm.ps.side_effect = ['existing', 'copied\n' if available else '', '']
            vm.get.side_effect = [b'config', b'fixture']
            vm.sftp.stat.side_effect = FileNotFoundError()
            live.VM.deploy(vm, self.run, self.binary)
            self.assertEqual(vm.sftp.put.call_count, 0 if available else 1)
            for call in vm.ps.call_args_list[1:]:
                self.assertIn(live.sha(archive), call.args[0])
            self.assertIn(live.sha(self.binary / 'envelope_ffi.dll'), vm.ps.call_args.args[0])
