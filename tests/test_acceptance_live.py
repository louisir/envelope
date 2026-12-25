import unittest
from copy import deepcopy
from unittest.mock import Mock, patch
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from scripts import acceptance_live as live
from scripts.acceptance_live_report import distribution, latency_metrics, startup_backlog, summarize


class LiveWorkerTests(unittest.TestCase):
    def test_clock_check_cannot_send_or_consume_recovery(self):
        for args in (['--windows'], ['--four','--prepare'], ['--four','--recover-from','OLD'],
                     ['--four','--monotonic'], ['--four','--count','5']):
            with patch('sys.argv', ['live','live04','--probe-clocks','--tag','AA',*args]), patch('sys.stderr'):
                with self.assertRaises(SystemExit):
                    live.main()

    def test_clock_only_fast_path_never_reposts_on_slow_response(self):
        for fast in (True, False):
            calls = []
            def fake(profile, label, cmd, **kw):
                calls.append((cmd, kw.get('data')))
                if not fast and len(calls) == 1:
                    return b''
                return live.encode(dict(id=json.loads(calls[0][1])['id'], ok=True, active=True,
                                        transport_host=live.HOST, chat_open=True, tls='pinned', mono_ms=123))
            with patch.object(live, 'private', side_effect=fake), patch.object(live, 'check_phone'):
                self.assertEqual(live.worker({}, None, None, 'U-A', 'clock')['mono_ms'], 123)
            self.assertEqual(len(calls), 1 if fast else 2)
            self.assertEqual(sum('mv cmd.tmp' in cmd for cmd, _ in calls), 1)
            self.assertIn('while', calls[0][0])

    def test_pending_command_even_temporary_prevents_worker_start(self):
        import tempfile
        vm = Mock()
        vm.ps.return_value = 'idle\n'
        with tempfile.TemporaryDirectory() as tmp, patch('psutil.process_iter', return_value=[]):
            root = Path(tmp)
            live.require_idle_windows(root, vm)
            vm.ps.return_value = ''
            with self.assertRaisesRegex(RuntimeError, 'unconfirmed'):
                live.require_idle_windows(root, vm)
            (root/'state/in').mkdir(parents=True)
            (root/'state/in/pending.tmp').touch()
            with self.assertRaisesRegex(RuntimeError, 'unreconciled'):
                live.require_idle_windows(root, vm)

    def test_wrong_tls_peer_rejected_before_get(self):
        conn = Mock()
        conn.sock.getpeercert.return_value = b'other'
        with self.assertRaisesRegex(RuntimeError, 'wrong loopback certificate'):
            live.check_node(conn, 'lab-2', 'S1', 'a'*64)
        conn.request.assert_not_called()
        conn.close.assert_called_once()

    def test_ready_response_must_belong_to_current_replica(self):
        for node, applied, cluster in [('S1', 2, 'lab-1'), ('S1', 1, 'lab-2'), ('S2', 2, 'lab-2')]:
            conn = Mock()
            conn.sock.getpeercert.return_value = b'leaf'
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(dict(node_id=node, applied_index=applied,
                                                        commit_index=2, cluster_id=cluster))
            with self.assertRaisesRegex(RuntimeError, 'cluster not ready'):
                live.check_node(conn, 'lab-2', 'S1', live.hashlib.sha256(b'leaf').hexdigest())
            conn.close.assert_called_once()

    def test_android_clock_timeout_rechecks_before_retrying_only_read(self):
        timeout = live.subprocess.TimeoutExpired('date', 20)
        with patch.object(live, 'guard_phone') as verify, patch.object(live, 'adb') as probe, \
                patch.object(live.time, 'time_ns', return_value=100_000_000), patch('builtins.print'):
            probe.side_effect = [timeout] + [b'100']*7
            clock = live.measure({}, None, None, 'U-A')
            verify.assert_called_once_with({}, 'U-A', 180)
            self.assertEqual(1, clock['clock_timeouts'])
            self.assertEqual([[0, 0]]*7, clock['probes'])
            self.assertTrue(all(call.args[2:] == ('shell', 'date +%s%3N') for call in probe.call_args_list))
            probe.side_effect = [timeout, timeout]
            with self.assertRaises(live.subprocess.TimeoutExpired):
                live.measure({}, None, None, 'U-A')
            verify.side_effect = live.lab.Blocked('busy')
            probe.side_effect = [timeout]
            with self.assertRaises(live.lab.Blocked):
                live.measure({}, None, None, 'V-A')

    def test_vault_diagnostics_stay_numeric_and_inside_save_window(self):
        events = [dict(stage='save_start', at_ms=100), dict(stage='save_done', at_ms=120)]
        sample = dict(start_ms=101, at_ms=111, plaintext_bytes=88, ciphertext_bytes=88,
                      file_bytes=270, total_us=110, **dict.fromkeys(live.VAULT_STEPS, 10))
        def stream(*rows):
            return '\n'.join(map(json.dumps, rows)).encode()
        raw = stream(dict(sample, start_ms=80, at_ms=90), sample, dict(sample, at_ms=130))
        self.assertEqual(live.vault_for_session(raw, events), [sample])
        self.assertEqual(live.vault_for_session(raw, []), [])
        for changed in [dict(path='file'), dict(write_us=True), dict(flush_us=-1)]:
            with self.assertRaises(ValueError):
                live.vault_for_session(stream(dict(sample, **changed)), events)

    def test_cold_audits_wait_but_never_suppress_the_watchdog(self):
        guard = Mock()
        with patch.object(live.time, 'monotonic', side_effect=[0, 0, 9.9, 10]), \
                patch.object(live.time, 'sleep') as pause:
            live.wait_for_cold_observation(guard)
            self.assertEqual(3, guard.call_count)
            self.assertAlmostEqual(.1, pause.call_args.args[0])
        with patch.object(live.time, 'sleep') as pause:
            guard.side_effect = live.lab.Blocked('watchdog_expired')
            with self.assertRaises(live.lab.Blocked):
                live.wait_for_cold_observation(guard)
            pause.assert_not_called()

    def test_android_run_isolation_matches_the_cleanup_worker(self):
        with patch.object(live, 'read', return_value={}), patch.object(live, 'run', return_value=0), \
                patch.object(live, 'watchdog'), patch.object(live, 'APP'), patch.object(live, 'ACTIVITY'):
            for run, suffix in [('live09', '9'), ('live08', '8'), ('live07', '7'), ('live06', '6'), ('live05', '5'), ('live04', '4'),
                                ('live03', '3'), ('live02', '2'), ('live01', '')]:
                for mode in (['--four','--tag','AA'], ['--watchdog','a'*32,'--seconds','300']):
                    with patch('sys.argv', ['live', run, *mode]):
                        self.assertEqual(0, live.main())
                    self.assertEqual('com.iamlouis.envelope.lab'+suffix, live.APP)
                    self.assertEqual(live.APP+'/com.iamlouis.envelope.MainActivity', live.ACTIVITY)
            for run in ('live10', 'live009', 'LIVE09', 'live008', 'LIVE08', 'live007', 'LIVE07', 'live006', 'LIVE06'):
                for mode in (['--four','--tag','AA'], ['--watchdog','a'*32,'--seconds','300']):
                    with patch('sys.argv', ['live', run, *mode]), patch('sys.stderr'):
                        with self.assertRaises(SystemExit):
                            live.main()

    def test_lifetime_includes_the_early_stop_and_rejects_bad_deadlines(self):
        root = Path('live07')
        now_ms = 1800000000000
        with patch.object(live.time, 'time_ns', return_value=now_ms*1000000), patch.object(live, 'read') as read:
            boundary = now_ms + (4160+10)*1000
            for invalid in (str(boundary), str(boundary-1), str(now_ms-1), None, boundary+1, '99999999999999'):
                read.return_value = {'config': {'not_after': invalid}}
                with self.assertRaisesRegex(live.lab.Blocked, 'fixture_lifetime'):
                    live.require_fixture_lifetime(root, 4160)
            read.return_value = {'config': {'not_after': str(boundary+1)}}
            live.require_fixture_lifetime(root, 4160)

    def test_sixth_lab_rejects_stale_or_non_debuggable_package_before_install(self):
        with patch.object(live, 'APP', live.LAB_PACKAGES['live06']), patch.object(live, 'guard_phone'), \
                patch.dict(live.os.environ, {'LOCALAPPDATA': 'sandbox'}), \
                patch.object(live, 'call') as aapt, patch.object(live, 'adb') as adb:
            for suffix, debug in [('5', True), ('6', False), ('60', True), ('', True)]:
                aapt.return_value = (f"package: name='com.iamlouis.envelope.lab{suffix}'" +
                                     ('\napplication-debuggable' if debug else '')).encode()
                with self.assertRaisesRegex(RuntimeError, 'separate lab APK'):
                    live.android_install({}, 'U-A', Path('sample.apk'))
            adb.assert_not_called()

    def test_new_windows_lab_binds_exact_directory_and_never_falls_back(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            with patch.object(live, 'BASE', base), patch.object(live.lab, 'ROOT', base):
                self.assertEqual(live.local_state(base/'live04'), base/'live04/state')
                for run in ('live05', 'live06', 'live07', 'live08', 'live09'):
                    root = base/run
                    state = base/'.local-secrets'/('windows-' + run)
                    root.mkdir()
                    state.mkdir(parents=True)
                    with self.assertRaises(FileNotFoundError):
                        live.local_state(root)
                    for path in (state, root):
                        (path/'client.binding').write_bytes(b'b'*32)
                    self.assertEqual(live.local_state(root), state)
                    with self.assertRaisesRegex(RuntimeError, 'path'):
                        live.local_state(base/'elsewhere'/run)
                    (state/'client.binding').write_bytes(b'c'*32)
                    with self.assertRaisesRegex(RuntimeError, 'binding'):
                        live.local_state(root)
                    (root/'state').mkdir()
                    with self.assertRaisesRegex(RuntimeError, 'path'):
                        live.local_state(root)

    def test_split_db_rejects_prior_run_without_network_or_audit(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base/'live06'
            db = base/'target/private-acceptance-live06/ha-runtime-test/342'
            db.mkdir(parents=True)
            with patch.object(live, 'BASE', base), patch.object(live.lab, 'ROOT', base):
                live.check_split_database(root, {'db_root': str(db)})
                live.check_split_database(base/'live04', {})
                for other in (base/'target/private-acceptance-live05/ha-runtime-test/342',
                              db.parent/'not-numeric', db/'78'):
                    with patch.object(live, 'read', return_value={'db_root': str(other)}), \
                            patch.object(live.replica, 'audit') as audit, patch.object(live, 'check_node') as node:
                        with self.assertRaisesRegex(RuntimeError, 'split fixture'):
                            live.check_cluster(root)
                        with self.assertRaisesRegex(RuntimeError, 'split fixture'):
                            live.audit(root, root/'result')
                        node.assert_not_called()
                        audit.assert_not_called()

    def test_split_queue_never_uses_other_run(self):
        import tempfile
        vm = Mock()
        vm.ps.return_value = 'idle'
        with tempfile.TemporaryDirectory() as tmp, patch('psutil.process_iter', return_value=[]):
            base = Path(tmp).resolve()
            with patch.object(live, 'BASE', base), patch.object(live.lab, 'ROOT', base):
                for run, token in (('live05', b'a'), ('live06', b'b')):
                    paths = (base/run, base/'.local-secrets'/('windows-' + run))
                    for path in paths:
                        path.mkdir(parents=True)
                        (path/'client.binding').write_bytes(token*32)
                    (paths[1]/'in').mkdir()
                (live.local_state(base/'live06')/'in/partial.tmp').touch()
                live.require_idle_windows(base/'live05', vm)
                with self.assertRaisesRegex(RuntimeError, 'unreconciled'):
                    live.require_idle_windows(base/'live06', vm)
                (base/'live06/client.binding').write_bytes(b'a'*32)
                with self.assertRaisesRegex(RuntimeError, 'binding'):
                    live.local_state(base/'live06')

    def test_worker_timings_are_restricted_to_current_session_and_numeric_fields(self):
        row = dict(session_id='a'*32, at_ms=111, elapsed_us=123, stage='http_store', request=1, status=0)
        stream = (json.dumps(dict(row, session_id='b'*32))+'\n'+json.dumps(row)).encode()
        self.assertEqual(live.phases_for_session(stream, 'a'*32), [row])
        with self.assertRaisesRegex(ValueError, 'missing worker timing'):
            live.phases_for_session(stream, 'c'*32)
        for change in (dict(body='extra'), dict(status='none'), dict(stage='url/invalid')):
            with self.assertRaisesRegex(ValueError, 'unexpected phase record'):
                live.phases_for_session(json.dumps(dict(row, **change)).encode(), 'a'*32)

    def test_partial_recovery_allows_only_original_signed_progress(self):
        initial = dict(ready_sha256='r', aligned=True, replicas={node:dict(inventory={
            'id':dict(state='pending', sender='V-W', recipient='U-A', verified_delivered=False)})
            for node in ('S1','S2')})
        after = deepcopy(initial)
        for node in after['replicas'].values():
            node['inventory']['id'].update(state='delivered', verified_delivered=True)
        live.check_partial(after, initial)
        with self.assertRaises(ValueError):
            live.check_partial(initial, after)
        for node in after['replicas'].values():
            node['inventory']['id']['recipient'] = 'V-A'
        with self.assertRaises(ValueError):
            live.check_partial(after, initial)
        for node in after['replicas'].values():
            node['inventory'].clear()
        with self.assertRaises(ValueError):
            live.check_partial(after, initial)

    def test_maintenance_yields_before_adb_and_rechecks_jobs(self):
        profile = {'U-A': 'LG_LAB_1'}
        busy = live.lab.Blocked('device_busy_or_lock_unavailable')
        with patch.object(live.lab, 'allowed', return_value=True), \
                patch.object(live.lab, 'check_reservations', side_effect=busy), \
                patch.object(live.lab, 'check_shared') as verify, \
                patch.object(live.time, 'sleep'), patch.object(live, 'call') as call:
            verify.side_effect = [busy, None]
            live.adb(profile, 'U-A', 'shell', 'date')
            self.assertEqual(verify.call_count, 2)
            call.assert_called_once()
            call.reset_mock()
            verify.side_effect = live.lab.Blocked('other_job_running')
            with self.assertRaises(live.lab.Blocked):
                live.adb(profile, 'U-A', 'shell', 'date')
            call.assert_not_called()

    def test_training_contention_never_retries_or_calls_adb(self):
        with patch.object(live.lab,'allowed',return_value=True), \
                patch.object(live.lab,'check_reservations',side_effect=live.lab.Blocked('device_busy_or_lock_unavailable')), \
                patch.object(live.time,'sleep') as sleep, patch.object(live,'call') as call:
            with self.assertRaises(live.lab.Blocked):
                live.adb({'V-A':'MOTO_LAB_2'},'V-A','shell','date')
            call.assert_not_called()
            sleep.assert_not_called()

    def test_original_two_hundred_envelopes_required(self):
        items = {d+str(i):dict(state='pending', recipient=d) for i in range(100) for d in live.PHONES}
        original = dict(ready_sha256='same', aligned=True, replicas={
            node:dict(inventory=deepcopy(items)) for node in ('S1','S2')})
        self.assertEqual(set(live.require_backlog(deepcopy(original), original)), set(live.PHONES))
        changed = deepcopy(original)
        for node in changed['replicas'].values():
            node['inventory']['other'] = node['inventory'].pop('U-A0')
        with self.assertRaises(ValueError):
            live.require_backlog(changed, original)
        for node in original['replicas'].values():
            node['inventory'].pop('V-A1')
        with self.assertRaises(ValueError):
            live.require_backlog(original, original)

    def test_activity_launch_does_not_reconfigure_or_trigger_sync(self):
        with patch.object(live,'guard_phone'), patch.object(live,'adb',return_value=b''), \
                patch.object(live,'private',return_value=b'ready'), patch.object(live,'write_new') as save, \
                patch.object(live.time,'monotonic_ns',return_value=9055999999), \
                patch.object(live.time,'time_ns',return_value=20700000000), \
                patch.object(live,'worker') as worker:
            self.assertTrue(live.launch_phone({},'U-A',Path('.')))
            save.assert_called_once_with(Path('U-A-launch.json'), dict(host_ms=20700, host_mono_ms=9055))
            worker.assert_not_called()

    def test_transient_read_does_not_reissue_vm_send(self):
        vm = Mock()
        def reply(_):
            cmd = json.loads(vm.post.call_args.args[1])
            return json.dumps(dict(ok=True, id=cmd['id'])).encode()
        responses = [OSError('Failure'), FileNotFoundError()]
        def get(path):
            if responses:
                raise responses.pop()
            return reply(path)
        vm.get.side_effect = get
        with patch.object(live, 'read', return_value=dict(peer_contact=dict(key_id='peer'))):
            self.assertTrue(live.worker({}, Path('.'), vm, 'V-W', 'send', 'LABAA')['ok'])
        vm.post.assert_called_once()
        self.assertEqual(vm.get.call_count, 3)

    def test_transient_local_denial_reads_same_command(self):
        with patch.object(Path, 'write_bytes') as write, patch.object(Path, 'rename') as rename, \
                patch.object(live.uuid, 'uuid4', return_value=Mock(hex='test')), \
                patch.object(Path, 'read_bytes', side_effect=[PermissionError(13,'denied'), b'{"id":"ttest","ok":true}']):
            self.assertTrue(live.worker({}, Path('.'), None, 'U-W', 'ping')['ok'])
            rename.assert_called_once()
            write.assert_called_once()

    def test_block_before_device_or_vm_contact(self):
        with patch.object(live.lab, 'allowed', return_value=False), patch.object(live, 'call') as call, \
                patch.object(live, 'VM') as vm:
            args = Mock(four=True, tag='TEST', count=1, extra_vm=False, inspect=False)
            with self.assertRaises(live.lab.Blocked):
                live.run(args, {}, Path('.'), Path('.'))
            call.assert_not_called()
            vm.assert_not_called()


class LiveReportTests(unittest.TestCase):
    def setUp(self):
        self.plan = {'LABTEST': 'U-W'}
        self.offsets = {'U-W': 0, 'V-W': -70, 'U-A': 4000, 'V-A': 5000}
        self.events = {'U-W': [dict(type='send', text='LABTEST', click_ms=8000,
                                     feedback_ms=8050, queued_ms=8210,
                                     logical_message_id='m', envelope_ids={})]}
        inventory = {}
        for d in ('V-W','U-A','V-A'):
            eid = 'e'+d
            self.events['U-W'][0]['envelope_ids'][d] = eid
            t = 8520 + self.offsets[d]
            row = dict(type='receive', text='LABTEST', logical_message_id='m', envelope_id=eid,
                       direction='outgoing' if d=='U-A' else 'incoming',
                       stored_ms=t, visible_ms=t+100, ack_ms=t+200)
            self.events[d] = [row]
            inventory[eid] = dict(sender='U-W', recipient=d, verified_delivered=True, state='delivered')
        self.audit = dict(aligned=True, replicas={n:dict(inventory=deepcopy(inventory)) for n in ('S1','S2')})

    def report(self):
        return summarize(self.events, self.plan, self.audit, self.offsets)

    def test_stage_events_do_not_inflate_counts(self):
        row = self.events['V-A'][0]
        self.events['V-A'].extend([dict(row, type='stored', visible_ms=None, ack_ms=None),
                                   dict(row, type='visible', ack_ms=None), dict(row, type='ack')])
        r = self.report()
        self.assertFalse(r['formal_case_passed'])
        self.assertEqual([], r['issues'])
        self.assertEqual(r['verified'], 3)
        self.assertEqual(r['observed']['visible_ms'], 3)
        for d in r['rows'][0]['deliveries']:
            self.assertEqual((d['stored_ms'], d['visible_ms'], d['render_ms']), (520, 620, 100))

    def test_independent_signature_and_missing_visibility(self):
        del self.events['U-A'][0]['visible_ms']
        r = self.report()
        self.assertEqual(r['verified'], 3)
        self.assertEqual(r['observed']['visible_ms'], 2)
        self.assertIn(['LABTEST','U-A','visible_ms'], r['issues'])

    def test_duplicates_mirrors_and_mismatched_audit(self):
        self.events['U-A'][0]['direction'] = 'incoming'
        self.events['V-W'] *= 2
        self.audit['replicas']['S2']['inventory']['eV-W']['verified_delivered'] = False
        r = self.report()
        self.assertEqual(r['verified'], 0)
        self.assertEqual(r['observed']['stored_ms'], 1)
        self.assertFalse(r['aligned'])

    def test_no_send_and_timeouts_kept(self):
        self.events['U-W'].clear()
        r = self.report()
        self.assertEqual((r['expected'],r['verified']), (3,0))
        self.assertEqual(r['issues'], [['LABTEST','U-W','send_count']])

    def test_percentiles_do_not_hide_losses_or_tiny_baselines(self):
        self.assertEqual(distribution(range(1, 101))['p95_ms'], 95)
        self.assertIsNone(distribution([3])['p95_ms'])
        self.assertIsNone(distribution([3]*99+[None])['p95_ms'])
        self.events['U-A'][0]['visible_ms'] += 200
        self.assertEqual(latency_metrics(self.report())['U-W/all_visible_ms']['median_ms'],820)
        del self.events['V-W'][0]['visible_ms']
        metrics = latency_metrics(self.report())
        self.assertIsNone(metrics['U-W/all_visible_ms']['median_ms'])
        self.assertEqual(metrics['U-W->U-A/visible_ms']['median_ms'],820)

    def _compare_android(self, plan):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            old = root/'before'/'report.json'
            new = root/'after'/'report.json'
            out = root/'comparison.json'
            for path, metadata in [(old, dict(samples=self.plan, apk_sha256='b'*64)), (new, plan)]:
                path.parent.mkdir()
                if metadata is not None:
                    path.with_name('plan.json').write_text(json.dumps(metadata), encoding='utf8')
                events = deepcopy(self.events)
                if path == new:
                    events['U-A'][0]['visible_ms'] += 7
                body = summarize(events, self.plan, self.audit, self.offsets)
                path.write_text(json.dumps(body), encoding='utf8')
            live.compare_runs(old, new, out)
            return json.loads(out.read_bytes())

    def test_changed_or_unlinked_apks_keep_both_observations_without_visible_delta(self):
        for plan in (None, dict(samples=self.plan, apk_sha256='a'*64),
                     dict(samples=self.plan, apk_sha256='bad'),
                     dict(samples={'OTHER': 'U-W'}, apk_sha256='b'*64)):
            with self.subTest(plan=plan):
                result = self._compare_android(plan)
                self.assertFalse(result['visibility_scope']['android_visible_delta_enabled'])
                metrics = result['metrics']
                for key in ('U-W->U-A/visible_ms', 'U-W->V-A/visible_ms', 'U-W/all_visible_ms'):
                    self.assertIsNone(metrics[key]['median_change_ms'])
                    self.assertEqual(metrics[key]['after']['n'], 1)
                    self.assertEqual(metrics[key]['before']['n'], 1)
                for key in ('U-W->V-W/visible_ms', 'U-W->U-A/stored_ms', 'U-W->V-A/ack_ms',
                            'U-W/queue_ms', 'U-W/feedback_ms'):
                    self.assertEqual(metrics[key]['median_change_ms'], 0)

    def test_matched_android_build_allows_visible_delta(self):
        result = self._compare_android(dict(samples=self.plan, apk_sha256='B'*64))
        self.assertTrue(result['visibility_scope']['android_visible_delta_enabled'])
        for key in ('U-W->U-A/visible_ms', 'U-W/all_visible_ms'):
            self.assertEqual(result['metrics'][key]['median_change_ms'], 7)

    def test_unobserved_phones(self):
        del self.events['V-A']
        for replica in self.audit['replicas'].values():
            replica['inventory']['eV-A'].update(state='pending', verified_delivered=False)
        r = self.report()
        self.assertEqual((r['verified'],r['pending']), (2,1))
        self.assertTrue(r['issues'])

    def test_wrong_target_set(self):
        self.events['U-W'][0]['envelope_ids']['V-W'] = 'eU-A'
        self.assertIn(['LABTEST','U-W','wrong_target_set'], self.report()['issues'])

    def test_cold_start_uses_independent_pending_snapshot(self):
        before = deepcopy(self.audit)
        for replica in before['replicas'].values():
            replica['inventory']['eV-A'].update(verified_delivered=False, state='pending')
        self.events['V-A'][0]['type'] = 'stored'
        def check():
            return startup_backlog(before, self.audit, self.events, {'V-A': 6000},
                                   {'V-A': dict(offset=5000)})['devices']['V-A']
        self.assertEqual(check()['last_store_ms'], 2520)
        self.events['V-A'] *= 2
        self.assertIsNone(check()['last_store_ms'])
        self.assertEqual(check()['duplicate_stores'], 1)
        self.events['V-A'].clear()
        self.assertFalse(check()['complete'])
        self.audit['aligned'] = False
        with self.assertRaises(ValueError):
            check()
