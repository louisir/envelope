"""Offline validation only. No SSH session, task, or PowerShell process is started."""
import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import acceptance_win4_remote as bench
import acceptance_win4_service as service


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.vm = object.__new__(bench.Remote)
        self.vm.role = "V-W"
        self.vm.run = "live90"
        self.vm.root = "AppData/Local/EnvelopeAcceptance/live90/"
        self.vm.bin = "win4-" + "d" * 16
        self.vm.launch_id = "a" * 32
        self.vm.epoch = 1789000000000
        self.vm.sftp = MagicMock()
        self.vm.ps = Mock(return_value="ready")
        self.write = self.vm.sftp.open.return_value.__enter__.return_value.write
        self.expanded = (service.launcher(bench._START)
                         .replace("BINNAME", self.vm.bin)
                         .replace("RUNID", self.vm.launch_id)
                         .replace("LABHOST", bench.live.HOST)
                         .replace("EPOCHVALUE", str(self.vm.epoch)))

    def test_relay_stays_outside_the_low_privilege_worker(self):
        script = self.expanded
        before, child = script.split("$job=@'\n")
        child, after = child.split("\n'@\n")
        self.assertIn("$proxy=Start-EnvelopeLabProcess 'Envelope.Windows.LabRelay.exe'", before)
        self.assertNotIn("LabRelay.exe", child)
        self.assertIn("if (!$proxy.HasExited)", after)
        self.assertEqual(script.count("Envelope.Windows.Acceptance.exe"), 1)
        self.assertIn(r"$bin\Envelope.Windows.Acceptance.exe", child)
        self.assertIn("-WindowStyle Hidden", child)
        self.assertIn("S-1-5-19", child)
        self.assertIn("-LogonType ServiceAccount -RunLevel Limited", after)
        self.assertIn("ENVELOPE_WIN4_MONO_EPOCH_MS='1789000000000'", child)
        self.assertNotIn("Stop-Process", script)
        self.assertNotIn("-Trigger", script)

    def test_only_own_grants_task_and_pid_are_managed(self):
        script = self.expanded
        self.assertIn("$task='EnvelopeAcceptance-live90-" + self.vm.launch_id + "'", script)
        self.assertIn("Unregister-ScheduledTask -TaskName $task -Confirm:$false", script)
        self.assertIn("Grant-EnvelopeFolder $bin 'ReadAndExecute'", script)
        self.assertIn("Grant-EnvelopeFolder $state 'Modify'", script)
        self.assertNotIn("Grant-EnvelopeFolder $root", script)
        self.assertIn("$acl.RemoveAccessRuleSpecific($granted[$folder])", script)
        self.assertIn('Test-Path -LiteralPath "$mark.stop"', script)
        self.assertIn('Test-Path -LiteralPath $abort', script)
        self.assertIn(r'"$relay\worker.pid"', script)
        self.assertIn("$proc.Kill()", script)
        self.assertNotIn("GetProcessById", script)

    def test_unrecognized_worker_or_relay_template_rejected(self):
        for template in ("", bench._START_SSH,
                         bench._START.replace("Envelope.Windows.Acceptance.exe", "Other.exe"),
                         bench._START.replace("$proxy=Start-", "$other=Start-"),
                         bench._START.replace("if (!$proxy.HasExited)", "if ($false)")):
            with self.subTest(prefix=template[:16]), self.assertRaises(ValueError):
                service.launcher(template)

    def test_upload_uses_exclusive_creation_and_checks_the_exact_bytes_before_parsing(self):
        loader = service.upload(self.vm, self.expanded)
        name = "launch-" + self.vm.launch_id + ".txt"
        self.vm.sftp.open.assert_called_once_with(self.vm.root + name, "wx")
        data = self.expanded.encode("utf-8")
        self.write.assert_called_once_with(data)
        self.assertIn('ReadAllBytes("$root\\' + name + '")', loader)
        self.assertIn("ComputeHash($bytes)", loader)
        check = "if ($hex -ne '" + hashlib.sha256(data).hexdigest() + "') {throw 'launcher'}"
        self.assertLess(loader.index(check), loader.index("[scriptblock]::Create("))
        self.assertIn("GetString($bytes)", loader)
        self.assertNotIn("Register-ScheduledTask", loader)

    def test_existing_launch_file_is_never_overwritten_or_started(self):
        self.vm.sftp.open.side_effect = FileExistsError()
        with self.assertRaises(FileExistsError):
            self.vm.start()
        self.write.assert_not_called()
        self.assertEqual(self.vm.ps.call_count, 1)
        self.assertNotIn("wait", self.vm.ps.call_args.kwargs)

    def test_remote_start_sends_only_verified_loader_to_ssh(self):
        self.vm.start()
        data = self.write.call_args.args[0]
        loader = self.vm.ps.call_args.args[0]
        self.assertEqual(self.vm.ps.call_args.kwargs, {"wait": False})
        self.assertIn(hashlib.sha256(data).hexdigest(), loader)
        self.assertIn(self.vm.launch_id.encode(), data)
        self.assertIn(self.vm.bin.encode(), data)
        self.assertIn(str(self.vm.epoch).encode(), data)
        self.assertNotIn("Start-Process", loader)

    def test_unresolved_placeholders_and_invalid_epochs_rejected_before_upload(self):
        for token in ("BINNAME", "LABHOST", "RUNID", "EPOCHVALUE"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                service.upload(self.vm, self.expanded + "\n" + token)
        for epoch in ("", "-1", "178900000000", "17890000000000", "17890000000x0"):
            with self.subTest(epoch=epoch), self.assertRaises(ValueError):
                service.upload(self.vm, self.expanded.replace(str(self.vm.epoch), epoch))
        self.vm.sftp.open.assert_not_called()

    def test_wrong_slot_run_names_and_stale_launch_id_rejected_before_upload(self):
        for field, value in (("role", "U-A"), ("role", "V-A"), ("role", "U-W"),
                             ("run", "live08"), ("root", self.vm.root + "../"),
                             ("bin", "win4-../other"), ("bin", "win4-" + "a" * 15),
                             ("launch_id", "b" * 32), ("launch_id", "a" * 31 + "/")):
            with self.subTest(field=field, value=value), patch.object(self.vm, field, value):
                with self.assertRaises(ValueError):
                    service.upload(self.vm, self.expanded)
        with self.assertRaises(ValueError):
            service.upload(self.vm, self.expanded.replace("EnvelopeAcceptance-live90-", "foreign-"))
        self.vm.sftp.open.assert_not_called()

    def test_wrong_machine_is_disconnected_before_any_file_is_written(self):
        ssh = MagicMock()
        profile = {"V-W": {"target": "test@" + bench.live.VM_HOST,
                            "machine": "expected", "identity": "unused"}}
        with patch.dict(sys.modules, {"paramiko": ssh}), \
                patch.object(bench.Remote, "ps", return_value="different"), \
                self.assertRaisesRegex(RuntimeError, "wrong VM"):
            bench.Remote("V-W", profile, bench.live.BASE / "live90")
        client = ssh.SSHClient.return_value
        client.open_sftp.return_value.open.assert_not_called()
        client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
