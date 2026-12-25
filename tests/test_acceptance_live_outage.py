from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import acceptance_live_outage as link


class LinkControlTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.bridge = Mock()
        self.bridge.poll.return_value = None
        self.session = 'f'*32
        self.guard = Mock()

    def reply(self, action, session=None, delta=0):
        import time
        return dict(action=action, wall_ms=time.time_ns()//1000000-delta,
                    mono_ms=link.mono()-delta, aborted=0, rejected=3,
                    rejected_38443=1, rejected_38444=2, session_id=session or self.session)

    def test_readiness_precedes_application_start_but_stale_ack_fails(self):
        link.write_new(self.path/'n3-ready.json', self.reply('ready', delta=60000))
        link.response(self.path, 'ready', self.bridge, self.guard)
        link.write_new(self.path/'n3-cut-ack.json', self.reply('cut', delta=16000))
        with self.assertRaises(ValueError):
            link.response(self.path, 'cut', self.bridge, self.guard, self.session)

    def test_wrong_session_and_dead_process(self):
        link.write_new(self.path/'n3-cut-ack.json', self.reply('cut'))
        with self.assertRaises(ValueError):
            link.response(self.path, 'cut', self.bridge, self.guard, 'b'*32)
        self.bridge.poll.return_value = 1
        with self.assertRaises(ValueError):
            link.response(self.path, 'cut', self.bridge, self.guard, self.session)

    def test_no_duplicate_command(self):
        target = self.path/'n3-cut.json'
        link.write_new(target, dict(prior=True))
        with self.assertRaises(ValueError):
            link.command(self.path, self.session, 'cut', self.bridge, self.guard)
        self.assertEqual(link.read(target), dict(prior=True))

    def test_must_verify_before_any_resume(self):
        live = Mock()
        outage = link.Outage(live, {}, self.path, self.path, self.bridge, 'U-A', self.guard, {})
        outage.check_peer = Mock()
        outage.cut = self.reply('cut', delta=link.MIN_OFFLINE+10)
        with patch.object(link,'command') as issue, patch(
                'scripts.acceptance_live_offline.verify_pending', side_effect=ValueError):
            with self.assertRaises(ValueError):
                outage.recover({}, {})
            issue.assert_not_called()

    def recover_with_simulated_clock(self, final_status=b'resumed'):
        live = Mock(APP='com.iamlouis.envelope.lab6', PHONES=('U-A', 'V-A'))
        live.adb.side_effect = [b'resumed']*5 + [final_status]
        routes = {'U-A': 'one', 'V-A': 'two'}
        live.check_network.side_effect = lambda profile, phone, timeout: routes[phone]
        outage = link.Outage(live, {}, self.path, self.path, self.bridge, 'U-W', self.guard, routes)
        outage.session = self.session
        outage.cut = dict(mono_ms=1000, wall_ms=1000, rejected=0)
        outage.observations = [900, 1100]
        now = 2_000_000

        def sleep(seconds):
            nonlocal now
            self.assertEqual(seconds, .5)
            self.assertEqual(live.adb.call_count, 4)
            self.assertEqual(live.check_network.call_count, 4)
            self.assertEqual(live.audit.call_count, 1)
            now += 500

        with patch.object(link, 'mono', side_effect=lambda: now), patch.object(link, 'time') as clock, \
                patch.object(link, 'command', return_value=dict(mono_ms=now, wall_ms=now, rejected=3)), \
                patch('scripts.acceptance_live_offline.verify_pending', return_value=dict(pending=100, verified=200)):
            clock.time_ns.return_value = now * 1_000_000
            clock.sleep.side_effect = sleep
            outage.recover({}, {})
            self.assertEqual(clock.sleep.call_count, 64)

    def test_foreground_record_includes_post_restore_check_only_after_quiet_window(self):
        self.recover_with_simulated_clock()
        self.assertEqual(link.read(self.path/'foreground.json'),
                         dict(offline='U-W', checks_mono_ms=[900, 1100, 2000000, 2000000, 2032000]))
        original = link.read(self.path/'outage.json')
        self.assertEqual(original['foreground_checks'], 4)
        self.assertNotIn('checks_mono_ms', original)

    def test_failed_post_restore_check_does_not_claim_foreground(self):
        with self.assertRaisesRegex(RuntimeError, 'no longer in foreground'):
            self.recover_with_simulated_clock(final_status=b'')
        self.assertFalse((self.path/'foreground.json').exists())
        self.assertTrue((self.path/'outage.json').is_file())

    def test_foreground_record_never_overwrites_evidence(self):
        prior = self.path/'foreground.json'
        link.write_new(prior, dict(prior=True))
        with self.assertRaises(FileExistsError):
            self.recover_with_simulated_clock()
        self.assertEqual(link.read(prior), dict(prior=True))

    def test_only_expected_app_in_foreground(self):
        live = Mock(APP='com.iamlouis.envelope.lab6')
        live.adb.return_value = b'resumed\n'
        link.foreground(live, {}, ['U-A'])
        live.adb.return_value = b''
        with self.assertRaises(RuntimeError):
            link.foreground(live, {}, ['V-A'])


    def test_local_env_is_opt_in_even_with_inherited_flags(self):
        import os
        from scripts.acceptance_live import worker_env
        with patch.dict(os.environ, {'ENVELOPE_LAB_LOCAL_N3':'invalid'}):
            self.assertNotIn('ENVELOPE_LAB_LOCAL_N3',worker_env(False))
            self.assertEqual(worker_env(True)['ENVELOPE_LAB_LOCAL_N3'],'1')
            self.assertEqual(os.environ['ENVELOPE_LAB_LOCAL_N3'],'invalid')

    def test_isolation_crosses_account_and_platform(self):
        self.assertEqual(set(link.SENDER),{'U-W','V-W','U-A','V-A'})
        for endpoint, source in link.SENDER.items():
            self.assertNotEqual(endpoint[0], source[0])
            self.assertNotEqual(endpoint[-1], source[-1])
