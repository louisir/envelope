"""Offline tests. No USB, ADB process, reservation or application access."""
import io
import json
import subprocess
import unittest
from unittest.mock import MagicMock, Mock, patch

from scripts import acceptance_live_clock_bridge as bridge


class PhoneClockBridge(unittest.TestCase):
    ident = 't' + 'a' * 32
    profile = {'U-A': 'USB001', 'V-A': 'USB002'}
    ready = f'READY-{ident}\n'.encode()
    trigger = f'GO-{ident}\n'.encode()

    def setUp(self):
        app = 'com.iamlouis.envelope.lab4'
        self.live = Mock(APP=app, LAB_PACKAGES={'live04': app}, HOST='test-host',
                         PHONES=('U-A', 'V-A'), FLAGS=subprocess.CREATE_NO_WINDOW
                         if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
        self.reply = dict(id=self.ident, ok=True, mono_session='b'*32, mono_ms=42,
                          active=True, chat_open=True, transport_host=self.live.HOST,
                          tls='pinned', now_ms=987654321)
        self.process = MagicMock()
        self.process.__enter__.return_value = self.process
        self.process.poll.return_value = 0
        self.process.wait.return_value = 0
        self.process.stdin = io.BytesIO()
        self.process.stdout = io.BytesIO(self.ready + self.response())
        patcher = patch.object(bridge.subprocess, 'Popen', return_value=self.process)
        self.launch = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(bridge.uuid, 'uuid4', return_value=Mock(hex=self.ident[1:]))
        patcher.start()
        self.addCleanup(patcher.stop)

    def response(self, **kwargs):
        return json.dumps({**self.reply, **kwargs}).encode() + b'\n'

    def probe(self, device='U-A'):
        return bridge.phone_probe(self.live, self.profile, device)

    def test_one_clock_command_after_ready_and_reservation_recheck(self):
        def time_ns():
            self.assertEqual(self.live.check_phone.call_count, 2)
            if not self.process.stdin.tell():
                self.assertEqual(self.process.stdout.tell(), len(self.ready))
                return 1_999_999
            self.assertEqual(self.process.stdin.getvalue(), self.trigger)
            self.assertEqual(self.process.stdout.tell(), len(self.ready + self.response()))
            return 4_000_001
        with patch.object(bridge.timeline.time, 'monotonic_ns', side_effect=time_ns):
            self.assertEqual(self.probe('V-A'), dict(mono_session='b'*32, host_send_ms=1,
                                                    host_receive_ms=5, device_ms=42))
        self.live.guard_phone.assert_called_once_with(self.profile, 'V-A', 150)
        self.launch.assert_called_once()
        command = self.launch.call_args.args[0]
        self.assertEqual(command[:-1], ['adb', '-s', 'USB002', 'shell', '-T'])
        self.assertEqual(self.launch.call_args.kwargs['creationflags'], self.live.FLAGS)
        script = command[-1]
        self.assertTrue(script.startswith("run-as com.iamlouis.envelope.lab4 sh -c '"))
        self.assertLess(script.index('echo READY'), script.index('read -r'))
        self.assertLess(script.index('read -r'), script.index('>cmd.tmp'))
        self.assertEqual(script.count('mv -n cmd.tmp cmd.json'), 1)
        self.assertIn('cmd.tmp cmd.json processing.json', script)
        self.assertIn('bootstrap.json', script)
        self.assertIn('clock', script)
        self.assertNotIn('send', script)
        self.assertNotIn('load', script)
        self.process.kill.assert_not_called()

    def test_windows_adb_crlf(self):
        self.process.stdout = io.BytesIO((self.ready + self.response()).replace(b'\n', b'\r\n'))
        self.assertEqual(self.probe()['device_ms'], 42)
        self.assertEqual(self.process.stdin.getvalue(), self.trigger)

    def test_refuse_unknown_device_or_package_before_launch(self):
        with self.assertRaises(ValueError):
            self.probe('U-W')
        with patch.dict(self.profile, {'U-A': 'not usb'}), self.assertRaises(ValueError):
            self.probe()
        for package in ('com.iamlouis.envelope', 'com.iamlouis.envelope.lab99', 'lab; echo'):
            self.live.APP = package
            with self.assertRaises(ValueError):
                self.probe()
        with self.assertRaises(ValueError):
            bridge._script('t;echo')
        self.launch.assert_not_called()

    def test_busy_before_or_after_ready_never_triggers(self):
        self.live.guard_phone.side_effect = RuntimeError('busy')
        with self.assertRaisesRegex(RuntimeError, 'busy'):
            self.probe()
        self.launch.assert_not_called()
        self.live.guard_phone.side_effect = None
        self.live.check_phone.side_effect = [None, RuntimeError('busy')]
        self.process.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, 'busy'):
            self.probe()
        self.assertFalse(self.process.stdin.getvalue())
        self.process.kill.assert_called_once()
        self.process.wait.assert_called_once_with(timeout=3)

    def test_stale_or_missing_handshake_never_triggers(self):
        for ready in (b'', b'READY-stale\n', self.ready.rstrip(), b'x'*4096+b'\n'):
            self.process.stdout = io.BytesIO(ready)
            with self.assertRaises(RuntimeError):
                self.probe()
            self.assertFalse(self.process.stdin.getvalue())

    def test_reply_must_be_unique_in_session_and_foreground(self):
        bad = [self.response(**change) for change in (
            dict(id='stale'), dict(ok=False), dict(active=False), dict(chat_open=False),
            dict(tls='connecting'), dict(transport_host='elsewhere'), dict(mono_ms=True),
            dict(mono_ms=-1), dict(mono_ms=None), dict(mono_session='invalid'))]
        for raw in [*bad, b'{"id":"x","id":"y"}\n', self.response()*2, b'']:
            self.process.stdout = io.BytesIO(self.ready + raw)
            self.process.stdin = io.BytesIO()
            with self.assertRaises((ValueError, RuntimeError)):
                self.probe()
            self.assertEqual(self.process.stdin.getvalue(), self.trigger)

    def test_clock_timeout_kills_and_waits_without_retry(self):
        for phase in ('ready', 'response', 'exit'):
            self.process.reset_mock()
            self.process.stdin = io.BytesIO()
            self.process.stdout = Mock()
            self.process.stdout.readline.side_effect = {
                'ready': [TimeoutError()], 'response': [self.ready, TimeoutError()],
                'exit': [self.ready, self.response()]
            }[phase]
            self.process.poll.return_value = None
            if phase == 'exit':
                self.process.wait.side_effect = [subprocess.TimeoutExpired('adb', 3), 0]
            with self.assertRaises((TimeoutError, subprocess.TimeoutExpired)):
                self.probe()
            self.assertEqual(self.process.stdin.getvalue(), b'' if phase == 'ready' else self.trigger)
            self.process.kill.assert_called_once()
            self.process.wait.assert_called_with(timeout=3)
        self.assertEqual(self.launch.call_count, 3)

    def test_valid_reply_does_not_override_unclean_exit(self):
        self.process.wait.return_value = 1
        with self.assertRaisesRegex(RuntimeError, 'unclean'):
            self.probe()
