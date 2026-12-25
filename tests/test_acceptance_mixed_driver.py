"""Isolated phone driver tests. No adb, SSH, live files, relay or desktop."""
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from scripts.stage1 import mixed_delivery as delivery, mixed_plan as plan
import test_acceptance_mixed_capture as synthetic

# Keep the synthetic process table private to this copy of the adapter.
spec = importlib.util.spec_from_file_location('scripts.stage1._isolated_driver',
                                            HERE.parent / 'scripts/stage1/mixed_live.py')
driver = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'psutil': SimpleNamespace()}):
    spec.loader.exec_module(driver)


ROLES = set(delivery.ROLES)
KEYS = {d: uuid4().hex for d in ROLES}
SESSIONS = {d: uuid4().hex for d in ROLES}


def command(marker, source):
    return dict(type='send', text=marker, logical_message_id=uuid4().hex,
                mono_session=SESSIONS[source], click_mono_ms=20, feedback_mono_ms=22,
                queued_mono_ms=21, envelope_ids={KEYS[d]: str(uuid4()) for d in ROLES - {source}})


def event(sent, role, source, tick, kind='stored'):
    row = dict(type=kind, text=sent['text'], logical_message_id=sent['logical_message_id'],
               envelope_id=sent['envelope_ids'][KEYS[role]], mono_session=SESSIONS[role],
               direction='outgoing' if role[0] == source[0] else 'incoming', stored_mono_ms=tick)
    if kind in ('ack', 'receive'):
        row['ack_mono_ms'] = tick + 1
    if kind in ('visible', 'receive'):
        row['visible_mono_ms'] = tick + 2
    return row


def exchange(source='U-W', target='U-A'):
    marker = 'LABMX-000-' + source
    sent = command(marker, source)
    tails = {source: [sent]}
    for role in ROLES - {source, target}:
        kinds = ('stored', 'ack') if role.endswith('-A') else ('receive',)
        tails[role] = [event(sent, role, source, 30, k) for k in kinds]
    return dict(source=source, target=target, marker=marker, command=deepcopy(dict(sent, ok=True)),
                tails=tails, keys=KEYS.copy(), sessions={d: SESSIONS[d] for d in tails})


def backlog(case='MD-18', target='U-A'):
    samples = plan.ordered_samples(case, target, 'MX')
    commands = {m: command(m, d) for m, d in samples.items()}
    rows = []
    for i, (marker, source) in enumerate(samples.items()):
        tick = 3000 + i if i < 99 else 9996 if i == 99 else 11000
        rows.append(event(commands[marker], target, source, tick))
    # Force ordering by storage time, never by iteration or log arrival.
    rows.reverse()
    launch = 150000
    probe = dict(host_send_ms=launch + 12500, host_receive_ms=launch + 12502,
                 mono_session=SESSIONS[target], device_ms=12500)
    return dict(target=target, samples=samples, commands=commands, rows=rows,
                keys=KEYS.copy(), launch=launch, probe=probe)


class Delivery(unittest.TestCase):
    def test_only_complete_utf8_json_lines(self):
        raw = b'\x81"}\n{"text":"LABMX"}\r\n\n{"text":"LABpending"'
        self.assertEqual(delivery.read_tail(raw, truncated=True), [{'text': 'LABMX'}])
        self.assertEqual(delivery.read_tail(b'{"text":"LABMX"}'), [])
        for invalid in (b'{"text":"other"}\n', b'{"text":"LAB1","text":"LAB2"}\n', b'no\n'):
            self.assertRaises(ValueError, delivery.read_tail, invalid)

    def test_each_source_and_target_requires_two_online_peers(self):
        for target in ('U-A', 'V-A'):
            for source in ROLES - {target}:
                args = exchange(source, target)
                tails = args['tails']
                args['command']['transport_host'] = 'synthetic'
                send, confirmed = delivery.confirm(**args)
                self.assertEqual(send, tails[source][0])
                self.assertNotIn('transport_host', send)
                self.assertEqual(confirmed, ROLES - {source, target})
                for role in tails:
                    last = tails[role].pop()
                    self.assertIsNone(delivery.confirm(**args))
                    tails[role].append(last)

    def test_roles_sessions_directions_and_duplicates(self):
        for issue in ('sender-session', 'peer-session', 'wrong-logical', 'wrong-envelope', 'mirror',
                      'ack-before-store', 'duplicate-ack', 'duplicate-send', 'foreign-role',
                      'unknown-source', 'target-reading', 'sender-event', 'missing-key', 'text'):
            with self.subTest(issue=issue):
                args = exchange()
                tails = args['tails']
                phone, pc = tails['V-A'], tails['V-W']
                if issue == 'sender-session':
                    args['sessions']['U-W'] = uuid4().hex
                elif issue == 'peer-session':
                    phone[0]['mono_session'] = SESSIONS['V-W']
                elif issue == 'wrong-logical':
                    phone[0]['logical_message_id'] = uuid4().hex
                elif issue == 'wrong-envelope':
                    phone[0]['envelope_id'] = pc[0]['envelope_id']
                elif issue == 'mirror':
                    pc[0]['direction'] = 'outgoing'
                elif issue == 'ack-before-store':
                    phone[1]['ack_mono_ms'] = 29
                elif issue == 'duplicate-ack':
                    phone.append(phone[1].copy())
                elif issue == 'duplicate-send':
                    tails['U-W'] *= 2
                elif issue == 'foreign-role':
                    tails['X-A'] = tails.pop('V-A')
                elif issue == 'unknown-source':
                    args['source'] = 'U-X'
                elif issue == 'target-reading':
                    tails['U-A'] = []
                elif issue == 'sender-event':
                    tails['U-W'][0]['queued_mono_ms'] += 1
                elif issue == 'missing-key':
                    args['keys'].pop('V-W')
                else:
                    args['command']['text'] = 'LABMX-001-U-W'
                self.assertRaises(ValueError, delivery.confirm, **args)

    def test_foreign_marker_cannot_reuse_logical_or_envelope_id(self):
        for kind in ('logical_message_id', 'envelope_id', 'envelope_ids'):
            args = exchange()
            alias = dict(text='LABOTHER', type='stored')
            row = args['tails']['V-A'][0]
            alias[kind] = args['command'][kind] if kind == 'envelope_ids' else row[kind]
            args['tails']['V-A'].append(alias)
            self.assertRaises(ValueError, delivery.confirm, **args)

    def test_first_hundred_includes_clock_uncertainty(self):
        for case, target, count in [('MD-18', 'U-A', 120), ('MD-15', 'V-A', 220)]:
            args = backlog(case, target)
            result = delivery.recovery(**args)
            self.assertFalse(result['formal_case_passed'])
            self.assertEqual(result['stored'], count)
            self.assertEqual(result['first_100_last_upper_ms'], 10000)
            self.assertTrue(result['first_100_within_10s'])
            self.assertEqual(result['upper_ms']['max_ms'], 11004)
            self.assertEqual(result['mirrors_upper_ms']['n'], 20 if count == 120 else 110)
            args['rows'][-100]['stored_mono_ms'] += 1
            late = delivery.recovery(**args)
            self.assertEqual(late['first_100_last_upper_ms'], 10001)
            self.assertFalse(late['first_100_within_10s'])

    def test_recovery_rejects_inconsistent_ids_events_and_probe(self):
        original = backlog()
        for issue in ('missing', 'repeated', 'alias', 'duplicate-ack', 'unknown-kind', 'source', 'role',
                      'command-text', 'wrong-key', 'session', 'before-launch', 'future', 'stale'):
            with self.subTest(issue=issue):
                args = deepcopy(original)
                rows = args['rows']
                row = rows[-1]
                marker = row['text']
                if issue == 'missing':
                    rows.pop()
                elif issue == 'repeated':
                    rows.append(row.copy())
                elif issue == 'alias':
                    rows.append(dict(row, text='LABOTHER'))
                elif issue == 'duplicate-ack':
                    rows.extend([dict(row, type='ack', ack_mono_ms=4000)] * 2)
                elif issue == 'unknown-kind':
                    rows.append(dict(row, type='unexpected'))
                elif issue == 'source':
                    args['samples'][marker] = 'V-W'
                elif issue == 'role':
                    args['samples'][marker] = 'X-A'
                elif issue == 'command-text':
                    args['commands'][marker]['text'] = 'LABMX-001-V-A'
                elif issue == 'wrong-key':
                    args['keys']['V-W'] = KEYS['U-W']
                elif issue == 'session':
                    row['mono_session'] = uuid4().hex
                elif issue == 'before-launch':
                    row['stored_mono_ms'] = 1
                elif issue == 'future':
                    row['stored_mono_ms'] = 12501
                else:
                    args['probe']['device_ms'] += 70000
                self.assertRaises(ValueError, delivery.recovery, **args)


class PhoneDriver(unittest.TestCase):
    def setUp(self):
        # Replace whole dependency modules, including package, process and
        # transport lookups. No real controller is constructed.
        for name in ('live', 'outage', 'psutil', 'phone_probe', 'time'):
            replacement = patch.object(driver, name)
            setattr(self, name, replacement.start())
            self.addCleanup(replacement.stop)
        self.live.LABELS = tuple(sorted(ROLES))
        self.live.PHONES = ('U-A', 'V-A')
        self.live.APP = 'com.iamlouis.envelope.lab99'
        self.live.LAB_PACKAGES = {'live99': self.live.APP}
        self.live.HOST = '192.0.2.1'
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'live99'
        self.batch = self.root / 'batch-MIX'
        self.batch.mkdir(parents=True)
        self.owner = SimpleNamespace(root=self.root, profile={}, vm=Mock(), guard=Mock(),
                                     clocks={d: {'offset': 0} for d in ROLES},
                                     space=SimpleNamespace(stopped=False), routes={'U-A': '192.0.2.2'},
                                     start_windows=Mock(), stop_windows=Mock(), require_idle_phone=Mock())
        (self.root / 'cluster').mkdir()

    def phone(self, keys=KEYS, pins=None):
        for d, key in keys.items():
            (self.root / 'cluster' / (d + '.json')).write_text(json.dumps(
                dict(certificate=dict(device_contact=dict(key_id=key)))), encoding='utf-8')
        run = driver.PhoneRun(self.owner, self.batch, 'U-A', pins or {})
        run.states = {d: plan.Running(i, SESSIONS[d], keys[d]) for i, d in enumerate(ROLES, 1)}
        return run

    def test_tail_reads_phone_local_and_remote_files(self):
        line = b'{"text":"LABMX-000-U-W"}\n'
        expected = [{'text': 'LABMX-000-U-W'}]
        self.live.private.return_value = line + b'{"text":"LAB'
        remote = self.owner.vm
        remote.root = 'synthetic/'
        remote.sftp.open.return_value = io.BytesIO(b'x' * 70000 + b'\n' + line)
        (self.root / 'events.jsonl').write_bytes(line)
        self.live.local_state.return_value = self.root
        for role in ('U-A', 'U-W', 'V-W'):
            self.assertEqual(driver._tail({}, self.root, remote, role), expected)
        self.assertRaises(ValueError, driver._tail, {}, self.root, remote, 'X-A')
        self.live.private.assert_called_once()
        remote.sftp.open.assert_called_once()

    def test_stop_requires_primary_profile_and_no_established_relay(self):
        run = self.phone()
        self.live.adb.return_value = b'10'
        self.assertRaises(ValueError, run.stop, 'U-A')
        self.live.adb.assert_called_once()
        self.assertFalse(run.off)
        self.live.adb.side_effect = [b'0', b'', b'0', b'running', b'0', b'stopped', b'0', b'stopped']
        self.assertTrue(run.stop('U-A'))
        self.assertIn('force-stop', self.live.adb.call_args.args)
        self.assertRaises(ValueError, run._state, 'U-A')
        connection = SimpleNamespace(status='ESTABLISHED', raddr=SimpleNamespace(ip='192.0.2.2'),
                                     laddr=SimpleNamespace(ip=self.live.HOST, port=38444))
        self.psutil.net_connections.side_effect = [[connection], []]
        self.assertRaises(ValueError, run._state, 'U-A')
        self.assertEqual(run._state('U-A'), plan.Stopped(True, True))
        self.live.worker.assert_not_called()
        self.assertRaises(ValueError, run.stop, 'V-W')
        self.assertTrue(run.stop('U-W'))
        self.assertRaises(ValueError, run.start, 'U-A')
        self.assertTrue(run.start('U-W'))
        self.assertEqual(run.off, {'U-A'})
        self.live.APP = 'not.a.lab'
        self.assertRaises(ValueError, driver.phone_stopped, {}, 'U-A', '192.0.2.2')

    def test_identity_drift_and_wrong_device_reply(self):
        run = self.phone()
        self.assertEqual(run.identity(), KEYS)
        self.live.adb.return_value = b'122'
        self.live.worker.return_value = dict(device_key_id=KEYS['V-A'], mono_session=SESSIONS['U-A'])
        self.assertRaises(ValueError, run._state, 'U-A')
        with (self.root / 'cluster' / 'U-A.json').open('ab') as f:
            f.write(b' ')
        self.assertRaises(ValueError, run.identity)

    def test_only_one_send_for_success_timeout_or_unknown_result(self):
        for problem in ('success', 'timeout', 'unknown', 'wrong-session', 'space'):
            with self.subTest(problem=problem), patch.object(driver, '_tail') as tail:
                args = exchange('V-A')
                marker = args['marker']
                run = self.phone()
                run.off = {run.target}
                run.samples = {marker: 'V-A'}
                run.now_ms = Mock(side_effect=[0, 1, 2, 20001])
                self.owner.space.stopped = problem == 'space'
                self.live.worker = Mock(return_value=args['command'])
                if problem == 'unknown':
                    self.live.worker.side_effect = TimeoutError('uncertain')
                if problem == 'wrong-session':
                    args['tails']['U-W'][0]['mono_session'] = uuid4().hex
                observed = []

                def poll(profile, root, vm, role):
                    self.assertNotEqual(role, run.target)
                    observed.append(role)
                    if problem == 'timeout' or len(observed) <= 3:
                        return []
                    return args['tails'][role]

                tail.side_effect = poll
                if problem == 'success':
                    send, confirmed = run.send_and_confirm('V-A', marker)
                    self.assertEqual(confirmed, {'U-W', 'V-W'})
                    self.assertEqual(send, run.command_log[marker])
                    self.assertEqual(len(observed), 6)
                else:
                    error = TimeoutError if problem in ('timeout', 'unknown') else ValueError
                    self.assertRaises(error, run.send_and_confirm, 'V-A', marker)
                self.assertRaises(ValueError, run.send_and_confirm, 'V-A', marker)
                if problem == 'space':
                    self.live.worker.assert_not_called()
                else:
                    self.live.worker.assert_called_once_with(
                        self.owner.profile, self.root, self.owner.vm, 'V-A', 'send', text=marker)

    def test_offline_target_uses_pre_stop_log_only(self):
        fixture = synthetic.fixture_module.MixedBacklog()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        synthetic.history(fixture)
        fixture.fixture('MD-15', 'U-A')
        rig = synthetic.Rig(fixture, self.batch)
        pins = {n: fixture.pins[n] for n in ('plan.json', 'before.json')}
        run = self.phone(fixture.keys, pins)
        self.live.events.side_effect = lambda profile, root, vm, roles: rig.events(roles)
        self.live.audit.side_effect = lambda root, path, prior, count: rig.audit(path, prior, count)
        self.assertTrue(run.claim(self.batch, 'MD-15', run.target))
        run.off = {run.target}
        self.assertRaises(ValueError, run.events, [run.target])
        run.capture('pending')
        self.assertEqual(rig.reads, [ROLES, ROLES - {run.target}])
        sealed = json.loads((self.batch / 'prestop-events.json').read_bytes())[run.target]
        pending = json.loads((self.batch / 'pending-events.json').read_bytes())[run.target]
        self.assertEqual(sealed, pending)
        self.live.worker.assert_not_called()

    def test_complete_phone_batch_through_real_driver_and_seals(self):
        self.complete_batch('MD-15', 220)

    def test_mixed_backlog_uses_simulated_30_minute_hold(self):
        self.complete_batch('MD-18', 120)

    def complete_batch(self, case, count):
        fixture = synthetic.fixture_module.MixedBacklog()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        synthetic.history(fixture)
        fixture.fixture(case, 'U-A')
        rig = synthetic.Rig(fixture, self.batch)
        pins = {n: fixture.pins[n] for n in ('plan.json', 'before.json')}
        run = self.phone(fixture.keys, pins)
        states = {d: plan.Running(s.pid, s.mono_session, s.key_id) for d, s in rig.active.items()}
        resumed = uuid4().hex
        commands = []
        tails = {}
        for name in ('pending-events.json', 'events.json'):
            path = fixture.batch / name
            data = json.loads(path.read_bytes())
            for role, items in data.items():
                for row in items:
                    marker = row['text']
                    if marker not in rig.rows:
                        continue
                    seq = int(marker.split('-')[1])
                    if row['type'] == 'send':
                        row['feedback_mono_ms'] = row['click_mono_ms'] + 1
                    else:
                        session = states[role].mono_session
                        if role == rig.sibling and seq >= 100:
                            session = rig.rows['LABMIX-100-' + role]['mono_session']
                        tick = 3000 + seq
                        row.update(mono_session=resumed if role == rig.target else session, stored_mono_ms=tick)
                        if row['type'] in ('ack', 'receive'):
                            row['ack_mono_ms'] = tick + 1
                    if name == 'pending-events.json':
                        tails.setdefault((marker, role), []).append(row)
            path.write_text(json.dumps(data), encoding='utf-8')

        def reboot(role):
            session = resumed if role == run.target else rig.rows['LABMIX-100-' + role]['mono_session']
            states[role] = plan.Running(states[role].pid + 100, session, fixture.keys[role])

        def adb(profile, role, shell, cmd, *args, **kwargs):
            if cmd == 'am get-current-user':
                return b'0'
            if cmd.startswith('pidof '):
                return str(states[role].pid).encode()
            if cmd.startswith('pkg='):
                return b'stopped'
            self.assertEqual((cmd, args), ('am', ('force-stop', '--user', '0', self.live.APP)))
            return b''

        def worker(profile, root, vm, role, operation, text=None):
            if operation == 'clock':
                return dict(mono_session=states[role].mono_session, device_key_id=fixture.keys[role])
            self.assertEqual(operation, 'send')
            self.assertNotIn(text, commands)
            commands.append(text)
            return dict(tails[text, role][0], ok=True)

        def launch(profile, target, path):
            reboot(target)
            origin = run.now_ms()
            (path / (target + '-launch.json')).write_text(json.dumps(
                {'host_mono_ms': origin}), encoding='utf-8')
            self.phone_probe.return_value = dict(host_send_ms=origin+12500, host_receive_ms=origin+12502,
                                                 device_ms=12500, mono_session=resumed)

        def events(profile, root, vm, roles):
            if list(roles) == [run.target]:
                return {run.target: data[run.target]}
            return rig.events(roles)

        def audit(root, path, prior, count, interim=False):
            if interim:
                return dict(added=[], removed=[], regressions=[], aligned=True,
                            replicas={n: dict(unresolved=[]) for n in ('S1', 'S2')})
            return rig.audit(path, prior, count)

        self.live.adb.side_effect = adb
        self.psutil.net_connections.return_value = []
        self.live.worker.side_effect = worker
        self.live.parallel.side_effect = lambda fn, roles: {d: fn(d) for d in roles}
        self.live.guard_send_clock.return_value = [-2, 3, 5]
        self.live.events.side_effect = events
        self.live.audit.side_effect = audit
        self.live.launch_phone.side_effect = launch
        self.owner.windows_state = lambda role, off: plan.Stopped(True, True) if off else states[role]
        self.owner.start_windows.side_effect = reboot
        self.time.monotonic_ns.return_value = 165000000000
        def advance(seconds):
            self.time.monotonic_ns.return_value += int(seconds*1000000000)
        self.time.sleep.side_effect = advance
        self.live.wait_for_cold_observation.side_effect = lambda guard: advance(12.502)
        with patch.object(driver, '_tail', side_effect=lambda p, r, v, role: tails[commands[-1], role]):
            result = run.run(case)
        self.assertEqual(commands, list(plan.ordered_samples(case, run.target, 'MIX')))
        self.assertEqual(result['newly_verified'], count)
        self.assertEqual(result['pending_after'], 0)
        self.assertFalse(result['formal_case_passed'])
        if case == 'MD-15':
            self.owner.start_windows.assert_called_once_with('U-W')
        else:
            self.owner.start_windows.assert_not_called()
            self.assertEqual(result['controller_hold_ms'], 1800000)
        self.live.open_chat.assert_called_once()
        seal = json.loads((run.collector.seal_dir / 'recovery.json').read_bytes())
        self.assertEqual(seal['inputs']['timing.json'], driver.sha(self.batch / 'automatic/timing.json'))

    def prepare_recovery(self):
        args = backlog()
        run = self.phone()
        run.samples, run.command_log = args['samples'], args['commands']
        run.off = {run.target}
        run.collector.seal_dir.mkdir()
        (self.batch / 'pending-events.json').write_text(json.dumps({run.target: []}), encoding='utf-8')
        args['rows'] += [dict(row, type='ack', ack_mono_ms=row['stored_mono_ms']+1)
                         for row in args['rows']]
        self.live.adb.side_effect = [b'0', b'stopped']
        self.psutil.net_connections.return_value = []
        self.live.audit.return_value = dict(added=[], removed=[], regressions=[], aligned=True,
                                           replicas={n: dict(unresolved=[]) for n in ('S1', 'S2')})
        self.live.events.return_value = {run.target: args['rows']}
        self.phone_probe.return_value = args['probe']

        def launch(profile, target, path):
            (path / (target + '-launch.json')).write_text(json.dumps(
                {'host_mono_ms': args['launch']}), encoding='utf-8')

        self.live.launch_phone.side_effect = launch
        self.live.wait_for_cold_observation.side_effect = lambda guard: guard()
        return run, args

    def test_automatic_observation_precedes_any_chat_action(self):
        run, args = self.prepare_recovery()
        path = self.batch / 'automatic'
        def on_chat(*unused):
            self.assertEqual(json.loads((path / 'before-chat.json').read_bytes()), args['rows'])
            self.assertTrue((run.collector.seal_dir / 'automatic-start.json').is_file())
            self.phone_probe.assert_not_called()
        self.live.open_chat.side_effect = on_chat
        self.assertTrue(run.start(run.target))
        order = [call[0] for call in self.live.mock_calls]
        phases = ['launch_phone', 'wait_for_cold_observation', 'audit', 'events', 'open_chat']
        self.assertEqual([name for name in order if name in phases], phases)
        self.live.worker.assert_not_called()
        self.assertEqual(json.loads((path / 'timing.json').read_bytes())['stored'], 120)

    def test_late_ack_only_polls_log(self):
        run, args = self.prepare_recovery()
        self.live.events.side_effect = [{run.target: args['rows'][:-1]}, {run.target: args['rows']}]
        self.assertTrue(run.start(run.target))
        self.assertEqual(self.live.events.call_count, 2)
        self.live.open_chat.assert_called_once()
        self.live.worker.assert_not_called()

    def test_timing_cannot_use_mutated_snapshot_or_newer_session(self):
        run, args = self.prepare_recovery()
        self.assertTrue(run.start(run.target))
        run._check_recovery()
        original = run.states[run.target]
        run.states[run.target] = plan.Running(22, uuid4().hex, KEYS[run.target])
        self.assertRaises(ValueError, run._check_recovery)
        run.states[run.target] = original
        (self.batch / 'automatic/before-chat.json').write_bytes(b'[]')
        self.assertRaises(ValueError, run._check_recovery)

    def test_missing_ack_never_opens_chat(self):
        run, args = self.prepare_recovery()
        args['rows'].pop()
        self.assertRaises(ValueError, run.start, run.target)
        self.assertEqual(self.live.events.call_count, 4)
        self.live.open_chat.assert_not_called()
        self.phone_probe.assert_not_called()
        self.assertTrue((self.batch / 'automatic/before-chat.json').exists())

    def test_missing_store_never_opens_chat(self):
        run, args = self.prepare_recovery()
        args['rows'].pop(0)
        self.assertRaises(ValueError, run.start, run.target)
        self.live.open_chat.assert_not_called()
        self.phone_probe.assert_not_called()

    def test_wrong_ack_identity_never_opens_chat(self):
        run, args = self.prepare_recovery()
        args['rows'][-1]['envelope_id'] = str(uuid4())
        self.assertRaises(ValueError, run.start, run.target)
        self.live.open_chat.assert_not_called()
        self.phone_probe.assert_not_called()

    def test_changed_prefix_never_opens_chat(self):
        run, args = self.prepare_recovery()
        (self.batch / 'pending-events.json').write_text(json.dumps(
            {run.target: [dict(text='LABOLD')]}), encoding='utf-8')
        self.assertRaises(ValueError, run.start, run.target)
        self.live.open_chat.assert_not_called()
        self.phone_probe.assert_not_called()


if __name__ == '__main__':
    unittest.main()
