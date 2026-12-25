import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import acceptance_run as runner


class EngineeringCycle(unittest.TestCase):
    def test_limited_steps_do_not_launch_ui_or_touch_devices(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, 'is_file', return_value=True):
            steps = list(runner.commands(Path(folder), ['tools','windows','android','server']))
            commands = {name: args for name, args, *_ in steps}
            self.assertIn('--lib', commands['server-unit'])
            index = commands['server-unit'].index('--bin')
            self.assertEqual(commands['server-unit'][index + 1], 'envelope-server')
            self.assertEqual(commands['windows-tests'][0], 'dotnet')
            self.assertTrue(commands['windows-tests'][1].endswith('Envelope.Windows.Tests.dll'))
            self.assertIn(commands['windows-tests'][1], commands['read-interop'])
            self.assertLess(list(commands).index('windows-build'), list(commands).index('read-interop'))
            for group in ('android', 'windows'):
                self.assertNotIn('read-interop', {s[0] for s in runner.commands(Path(folder), [group])})
            for args in commands.values():
                self.assertNotIn(Path(args[0]).stem, ('adb','ssh','chrome','msedge','firefox'))
                self.assertNotIn('--verify-local-unlock', args)
                self.assertNotIn('UiTests', ' '.join(args))
                self.assertNotIn('build-windows-wpf', ' '.join(args))

    def test_both_hosts_use_same_source_matched_ffi_before_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp).resolve()
            dll = str(cache / 'cargo/release/envelope_ffi.dll')
            for groups in (['windows'], ['android'], ['tools', 'windows', 'android']):
                steps = list(runner.commands(cache, groups))
                self.assertEqual(steps[0][0], 'client-ffi')
                self.assertIn('--locked', steps[0][1])
                self.assertIn('--offline', steps[0][1])
                self.assertEqual(steps[0][3]['CARGO_TARGET_DIR'], str(cache / 'cargo'))
                for name, _, _, env, _ in steps[1:]:
                    self.assertEqual(env['ENVELOPE_FFI_PATH'], dll, name)
                    self.assertEqual(env['ENVELOPE_HA_FFI_LIBRARY'], dll, name)
            self.assertNotIn('client-ffi', {x[0] for x in runner.commands(cache, ['server'])})

    def test_build_keeps_free_space_for_each_write_location(self):
        gib = 1024**3
        for value in [runner.space.reading(500*gib, 24*gib),
                      runner.space.reading(120*gib, 9*gib), OSError('private host path')]:
            output = {}
            with patch.object(runner.space, 'local_reading', side_effect=[value] * 4):
                with self.assertRaisesRegex(ValueError, 'unknown space'):
                    runner.check_build_space(Path.cwd(), output, 'probe')
            self.assertNotIn('private host path', str(output))
            self.assertIn('workspace', output['space'][0]['volumes'])
        with patch.object(runner.space, 'local_reading', return_value=runner.space.reading(500*gib, 25*gib)):
            runner.check_build_space(Path.cwd(), {}, 'probe')

    def test_zero_test_exit_cannot_pass_the_latency_group(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            result = runner.run_step(output, 'ha-runtime', [sys.executable, '-c', 'print("0 tests")'],
                                     output, dict(os.environ, CARGO_TARGET_DIR=folder), 20)
            self.assertEqual(result['status'], 'blocked')
            self.assertFalse((output / 'wake-latency.json').exists())

    def test_failure_preserved_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            args = output, 'check', [sys.executable, '-c', 'raise SystemExit(6)'], output, os.environ.copy(), 20
            result = runner.run_step(*args)
            self.assertEqual(result['exit_code'], 6)
            self.assertEqual(result['status'], 'failed')
            self.assertEqual(result['sha256'], runner.sha(output / 'check.log'))
            with self.assertRaises(FileExistsError):
                runner.run_step(*args)


if __name__ == '__main__':
    unittest.main()


class RevocationEvidence(unittest.TestCase):
    def test_require_new_complete_record_under_isolated_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root/'1234'
            folder.mkdir()
            log = f'Multi-device runtime evidence: {folder}\n'
            proof = dict(both_applied_head=12, app_device_acceptance=False,
                         independent_device_mailboxes=True, mailbox_without_route=True,
                         android_ack_preserves_windows_delivery=True, self_mirror_logical_id=True,
                         windows_sends_with_only_own_key=True, revocation_denied=True, revocation_replicated=True,
                         unknown_sender_is_explicitly_rejected=True, queued_revoked_sender_and_recipient_forbidden=True,
                         queued_active_sibling_replicated=True, route_certificate_bound=True,
                         route_refresh_after_roster_change=True)
            runner.write_new(folder/'multi-device-verified.json', proof)
            self.assertEqual(runner.verified_revocation(log, root, set()), proof)
            for lines, guard, used in [('', root, set()), (log+log, root, set()),
                                       (log, root, {'1234'}), (log, root.parent, set())]:
                with self.assertRaises(ValueError):
                    runner.verified_revocation(lines, guard, used)
            for i, key in enumerate(('revocation_denied', 'queued_active_sibling_replicated',
                                     'queued_revoked_sender_and_recipient_forbidden',
                                     'route_certificate_bound', 'route_refresh_after_roster_change',
                                     'both_applied_head', 'app_device_acceptance')):
                bad = root/str(i)
                bad.mkdir()
                runner.write_new(bad/'multi-device-verified.json', dict(proof, **{key: 1.0}))
                with self.assertRaises(ValueError):
                    runner.verified_revocation(f'Multi-device runtime evidence: {bad}', root, set())

    def test_ha_loopback_has_no_proxy_or_external_etcd(self):
        with patch.dict(os.environ, HTTPS_PROXY='unused', ETCD_ENDPOINTS='unused'), \
                patch.object(Path, 'is_file', return_value=True):
            (_, _, _, env, _), = runner.commands(Path.cwd(), ['ha'])
            self.assertNotIn('HTTPS_PROXY', env)
            self.assertNotIn('ETCD_ENDPOINTS', env)
            self.assertEqual(env['NO_PROXY'], '*')
