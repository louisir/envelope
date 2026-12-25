"""Synthetic files only. No client launch or SSH connection."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_win4_report as win
from acceptance_live_result_writes import _boundaries
from test_acceptance_live_archive import snapshot, record


class Win4Report(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.batch, self.check = self.root/'batch', self.root/'readback'
        self.batch.mkdir()
        self.check.mkdir()
        self.elapsed = 1_800_000
        self.base = 10_000
        self.resume = self.base + self.elapsed
        self.wall = 1_800_000_000_000
        self.session = {role: uuid4().hex for role in win.ALL}
        plan = dict(build='windows-live-v26', hashes={k: 'b'*64 for k in win.archive.BUILDS},
                    apk_sha256=None, samples={f'LABPRIVATE-{i:03}-V-A': 'V-A' for i in range(100)})
        self.write('plan', plan)
        self.write('plan', dict(plan, samples={}), restart=True)
        self.write('clocks', {d: dict(offset=0, min_rtt=0, probes=[[0, 0]]*7) for d in win.ALL})
        for i, point in enumerate([self.base-100, self.resume+32_500]):
            self.write(f'mono-probe-{i:04}', {d: dict(mono_session=self.session[d],
                       host_send_ms=point-2, host_receive_ms=point+2, device_ms=point) for d in win.ALL})
        self.write('outage', dict(offline='U-W', offline_ms=self.wall+self.base, online_ms=self.wall+self.resume,
                   offline_mono_ms=self.base, online_mono_ms=self.resume, elapsed_ms=self.elapsed,
                   pending_checked_ms=self.wall+self.resume-5, denied=1))
        for name, action, point, denied in [
                ('ready', 'ready', self.base-20, 0), ('cut-ack', 'cut', self.base, 0),
                ('rejects', 'reject', self.base+10, 1), ('resume-ack', 'resume', self.resume, 1)]:
            obj = dict(action=action, mono_ms=point, wall_ms=self.wall+point, aborted=0, session_id='c'*32,
                       rejected=denied, rejected_38443=denied, rejected_38444=0)
            if action == 'reject':
                (self.batch/'n3-rejects.jsonl').write_text(json.dumps(dict(obj, port=38443))+'\n', encoding='utf8')
            else:
                self.write('n3-'+name, obj)
        self.events = {d: [] for d in win.ALL}
        messages = {d: [] for d in win.ALL}
        signed, pending = {}, {}
        for index, marker in enumerate(plan['samples'], 1):
            targets = {d: str(uuid4()) for d in win.ALL if d != 'V-A'}
            common = dict(text=marker, logical_message_id=f'logical-private-{index}')
            click = self.base+100*index
            for role in win.ALL:
                envelope = targets.get(role, targets['V-W'])
                row = dict(common, envelope_id=envelope, direction='incoming' if role.startswith('U') else 'outgoing')
                messages[role].append(dict(row, preexisting=False, ack_replicated=role != 'V-A'))
                session = dict(session_id=self.session[role], mono_session=self.session[role], surface='wpf_offscreen')
                if role == 'V-A':
                    self.events[role].append(dict(session, **common, type='send', ok=True, envelope_ids=targets,
                        click_ms=self.wall+click, feedback_ms=self.wall+click+11, queued_ms=self.wall+click+31,
                        click_mono_ms=click, feedback_mono_ms=click+11, queued_mono_ms=click+31,
                        feedback_surface='wpf_offscreen_button'))
                    continue
                signed[envelope] = record('V-A', role, True)
                pending[envelope] = signed[envelope]
                if role == 'U-W':
                    pending[envelope] = dict(record('V-A', role, False), sha256='d'*64)
                stamp = self.resume+80*index if role == 'U-W' else click+125
                event = dict(row, **session, stored_ms=self.wall+stamp, visible_ms=self.wall+stamp+30,
                             stored_mono_ms=stamp, visible_mono_ms=stamp+30)
                self.events[role].append(dict(event, type='visible'))
                self.events[role].append(dict(event, type='receive', ack_ms=self.wall+stamp+55, ack_mono_ms=stamp+55))
        self.write('events', self.events)
        before = dict(snapshot({}), observed_at_ms=self.wall+self.base-50)
        self.write('before', before)
        for name, table in [('pending', pending), ('after', signed)]:
            snap = snapshot(table, self.batch/'before.json', 300)
            snap['observed_at_ms'] = self.wall+self.resume+(-10 if name == 'pending' else 50_000)
            for node in snap['replicas'].values():
                node['binding_set_sha256'] = 'f'*64
            self.write(name, snap)
            if name == 'pending':
                self.write('pending-verified', win.offline.verify_pending(before, snap, plan, 'U-W'))
        for name in ('before', 'after'):
            snap = snapshot(signed) if name == 'before' else snapshot(signed, self.check/'before.json', 0)
            for node in snap['replicas'].values():
                node['binding_set_sha256'] = 'f'*64
            snap['observed_at_ms'] = self.wall+self.resume+60_000
            self.write(name, snap, restart=True)
        for role, rows in messages.items():
            store = dict(ok=True, session_id=self.session[role], messages=rows, message_count=100,
                         preexisting_count=0, duplicate_logical_messages=0, duplicate_envelopes=0)
            self.write(role+'-inspect', store)
            self.write(role+'-inspect', dict(store, session_id=uuid4().hex, preexisting_count=100,
                       messages=[dict(r, preexisting=True) for r in rows]), restart=True)

    def write(self, name, value, restart=False):
        base = self.check if restart else self.batch
        (base/(name+'.json')).write_text(json.dumps(value), encoding='utf8')

    def calibrate(self):
        cores = {role: 'e'*64 for role in ('U-A', 'V-W')}
        clocks = win.loads((self.batch/'clocks.json').read_bytes())
        clocks['U-A'] = dict(offset=32_800, min_rtt=4, probes=[[4, 32_800]]*7)
        # Permit a real interval between the synthetic restart audits.
        final = win.loads((self.check/'after.json').read_bytes())
        final['observed_at_ms'] += 1_000
        self.write('after', final, restart=True)
        for restart, root in [(False, self.batch), (True, self.check)]:
            plan = win.loads((root/'plan.json').read_bytes())
            self.write('plan', dict(plan, passive_cores=cores, windows_only=True), restart)
            self.write('clocks', clocks, restart)
            anchors = {}
            for role, offset in [('U-A', 32_790), ('V-W', -60)]:
                epoch = self.wall - 500_000 + 10*int(restart)
                probes = [[100+i, epoch+i, epoch+offset] for i in (3, 2, 0, 1)]
                anchors[role] = dict(epoch_ms=epoch, rtt_ms=100, raw_offset_ms=offset, probes=probes)
            self.write('anchors', anchors, restart)
            checks = []
            for i in range(7 if restart else 100):
                point = self.wall + (self.resume+60_000 if restart else self.base) + 20*i
                # The VM wall can jump in either direction. No step changes
                # the original timeline or becomes a replacement latency.
                offset = {1: 200, 2: -1_000}.get(i, 0)
                checks.append(dict(start_ms=point, end_ms=point+6, elapsed_ms=6,
                                   stamp_ms=point+3+offset, wall_guard=offset == 0))
            self.write('vm-wall-checks', checks, restart)
        return cores

    def test_passive_cores_calibrated_wall_exclusions_keep_all_monotonic_measurements(self):
        plain = win.analyze(self.batch, self.check)
        cores = self.calibrate()
        result = win.analyze(self.batch, self.check)
        self.assertEqual(result['build_hashes'], plain['build_hashes'])
        self.assertEqual(result['diagnostic_flags'], ['wall_clock_disabled_U-A', 'wall_clock_disabled_V-W'])
        self.assertEqual(result['monotonic'], plain['monotonic'])
        self.assertEqual(result['by_target']['U-W'], plain['by_target']['U-W'])
        for role in cores:
            detail = result['by_target'][role]
            self.assertFalse(detail['wall_timing_enabled'])
            self.assertEqual(detail['monotonic'], plain['by_target'][role]['monotonic'])
            for stage in win.STAGES:
                self.assertEqual(detail[stage+'_ms']['missing'], 100)
        for report, count, base, prefix in [(result, 100, self.batch, ''),
                                            (result['restart'], 7, self.check, 'check/')]:
            self.assertEqual(report['passive_cores'], cores)
            self.assertEqual(set(report['wall_clock_exclusions']), set(cores))
            self.assertEqual(report['anchors']['V-W'], dict(samples=4, rtt_ms=100, raw_offset_ms=-60))
            self.assertEqual(report['anchors']['U-A']['raw_offset_ms'], 32_790)
            self.assertEqual(report['vm_wall_checks'], dict(samples=count, wall_guard_passed=count-2,
                             wall_guard_failed=2, lowest_offset_bound_ms=-1_003, highest_offset_bound_ms=203))
            for name in ('anchors.json', 'vm-wall-checks.json', 'clocks.json', 'plan.json'):
                expected = hashlib.sha256((base/name).read_bytes()).hexdigest()
                self.assertEqual(result['input_sha256'][prefix+name], expected)
        self.assertNotIn('epoch_ms', json.dumps(result))
        self.assertNotIn('stamp_ms', json.dumps(result))

    def test_calibration_does_not_allow_changed_or_removed_receiver_override(self):
        cores = self.calibrate()
        plan = win.loads((self.check/'plan.json').read_bytes())
        original = win.loads((self.batch/'plan.json').read_bytes())
        for invalid in (None, {}, cores | {'U-W': 'e'*64}, {'U-A': 'e'*64}, cores | {'V-W': 'bad'}):
            with self.subTest(cores=invalid), self.assertRaises(ValueError):
                self.write('plan', dict(original, passive_cores=invalid))
                win.analyze(self.batch)
        self.write('plan', original)
        self.write('plan', dict(plan, passive_cores=cores | {'V-W': 'a'*64}), restart=True)
        with self.assertRaises(ValueError):
            win.analyze(self.batch, self.check)
        del original['passive_cores']
        self.write('plan', original)
        with self.assertRaises(ValueError):
            win.analyze(self.batch)

    def test_calibrated_capture_binds_each_anchor_to_clock_sample(self):
        self.calibrate()
        for restart, base in [(False, self.batch), (True, self.check)]:
            anchors = win.loads((base/'anchors.json').read_bytes())
            for role, row in anchors.items():
                epoch, probes = row['epoch_ms'], row['probes']
                for change in (dict(raw_offset_ms=0), dict(epoch_ms=epoch+1), dict(rtt_ms=True),
                               dict(probes=probes[:3]), dict(probes=probes[:3]+[[101, epoch+130, epoch]]),
                               dict(probes=probes[:3]+[[False, epoch, epoch]])):
                    with self.subTest(restart=restart, role=role, change=change), self.assertRaises(ValueError):
                        self.write('anchors', anchors | {role: row | change}, restart)
                        win.analyze(self.batch, self.check)
            self.write('anchors', anchors, restart)
        (self.check/'anchors.json').unlink()
        with self.assertRaises(ValueError):
            win.analyze(self.batch, self.check)

    def test_calibrated_wall_guard_is_recomputed_for_both_runs(self):
        self.calibrate()
        for restart, base in [(False, self.batch), (True, self.check)]:
            checks = win.loads((base/'vm-wall-checks.json').read_bytes())
            for change in (dict(wall_guard=True), dict(wall_guard=0), dict(elapsed_ms=200),
                           dict(start_ms=0), dict(stamp_ms=checks[1]['start_ms'])):
                with self.subTest(restart=restart, change=change), self.assertRaises(ValueError):
                    self.write('vm-wall-checks', [checks[0], checks[1] | change, *checks[2:]], restart)
                    win.analyze(self.batch, self.check)
            self.write('vm-wall-checks', checks[:-1], restart)
            with self.assertRaises(ValueError):
                win.analyze(self.batch, self.check)
            self.write('vm-wall-checks', checks, restart)
        (self.batch/'vm-wall-checks.json').unlink()
        with self.assertRaises(ValueError):
            win.analyze(self.batch)

    def test_calibration_still_checks_clock_limits_for_all_roles(self):
        self.calibrate()
        clocks = win.loads((self.batch/'clocks.json').read_bytes())
        for role, offset in [('U-W', 1), ('V-A', 30_001), ('V-W', 60_001), ('U-A', -60_001)]:
            with self.subTest(role=role), self.assertRaises(ValueError):
                sample = dict(offset=offset, min_rtt=1, probes=[[1, offset]]*7)
                self.write('clocks', clocks | {role: sample})
                win.analyze(self.batch)

    def test_success_aggregate_restart_and_privacy(self):
        report = win.analyze(self.batch, self.check)
        self.assertFalse(report['formal_case_passed'])
        self.assertFalse(report['real_screen_verified'])
        self.assertEqual(report['verified'], 300)
        self.assertEqual(report['pending_after'], 0)
        self.assertEqual(report['pending']['pending'], 100)
        self.assertEqual(report['pending']['verified'], 200)
        self.assertEqual(report['diagnostic_flags'], [])
        self.assertEqual(report['feedback_ms']['max_ms'], 11)
        self.assertEqual(report['queue_ms']['median_ms'], 31)
        self.assertEqual(report['monotonic']['last_store_upper_ms'], 8006)
        self.assertEqual(report['monotonic']['deadlines']['within_10s'], 100)
        self.assertEqual(report['monotonic']['upper']['p95_ms'], 7606)
        self.assertEqual(report['by_target']['U-W']['visible_ms']['max_ms'], 8030)
        self.assertEqual(report['by_target']['U-W']['monotonic']['ack_ms']['upper']['max_ms'], 8061)
        self.assertEqual(report['by_target']['U-A']['stored_ms']['median_ms'], 125)
        self.assertEqual(report['restart']['stores']['U-W']['preexisting_count'], 100)
        self.assertEqual(report['stores']['U-W']['current_confirmed_receipts'], 100)
        for text in ['LABPRIVATE', 'logical-private', self.events['U-W'][0]['envelope_id'],
                     self.session['V-A'], self.root.name]:
            self.assertNotIn(text, json.dumps(report))
        out = self.root/'result.json'
        args = ['--batch',str(self.batch),'--check',str(self.check),'--out',str(out)]
        self.assertEqual(win.main(args), 0)
        previous = out.read_bytes()
        self.assertEqual(win.main(args), 2)
        self.assertEqual(previous, out.read_bytes())

    def test_missing_visible_and_ack_do_not_infer_ui_or_signature_time(self):
        self.events['U-W'].pop(0)
        self.events['U-W'][0].update(ack_ms=None, ack_mono_ms=None)
        self.write('events', self.events)
        report = win.analyze(self.batch)
        info = report['by_target']['U-W']
        self.assertEqual(info['visible_events'], 99)
        self.assertEqual(info['visible_ms']['missing'], 1)
        self.assertEqual(info['monotonic']['visible_ms']['upper']['missing'], 1)
        self.assertEqual(info['ack_ms']['missing'], 1)
        self.assertEqual(info['monotonic']['ack_ms']['upper']['missing'], 1)
        self.assertEqual(report['verified'], 300)
        self.assertEqual(report['monotonic']['deadlines']['within_10s'], 100)
        self.assertIsNone(report['restart'])

    def test_compatible_with_existing_windows_write_phase_boundaries(self):
        target = win.analyze(self.batch)['by_target']['U-W']
        plan = win.loads((self.batch/'plan.json').read_bytes())
        session, limits, skew = _boundaries(self.events['U-W'], plan['samples'], self.wall+self.resume, target)
        self.assertEqual(session, self.session['U-W'])
        self.assertEqual(limits, dict(stored=8_000, ack=8_055))
        self.assertEqual(skew, 0)

    def test_short_outage_and_missing_pending_proof_are_retained(self):
        outage = win.loads((self.batch/'outage.json').read_bytes())
        outage['elapsed_ms'] -= 1
        outage['offline_mono_ms'] += 1
        ack = win.loads((self.batch/'n3-cut-ack.json').read_bytes())
        ack['mono_ms'] += 1
        self.write('n3-cut-ack', ack)
        self.write('outage', outage)
        (self.batch/'pending-verified.json').unlink()
        report = win.analyze(self.batch)
        self.assertFalse(report['duration_sufficient'])
        self.assertIn('short_outage', report['diagnostic_flags'])
        self.assertIn('incomplete_relay_evidence', report['diagnostic_flags'])

    def test_remote_clock_drift_does_not_erase_local_recovery(self):
        probe = win.loads((self.batch/'mono-probe-0001.json').read_bytes())
        probe['V-W']['device_ms'] -= 1_000
        self.write('mono-probe-0001', probe)
        report = win.analyze(self.batch)
        self.assertIn('incomplete_clocks', report['diagnostic_flags'])
        self.assertEqual(report['monotonic']['deadlines']['within_10s'], 100)
        self.assertEqual(report['by_target']['V-W']['monotonic']['stored_ms']['deadlines']['missing'], 100)

    def test_passive_wall_clock_outlier_uses_only_independent_monotonic_measurements(self):
        clocks = win.loads((self.batch/'clocks.json').read_bytes())
        original = win.analyze(self.batch)
        probes = [[10+i, 32_800+i] for i in range(7)]
        clocks['U-A'] = dict(offset=32_800, min_rtt=10, probes=probes)
        self.write('clocks', clocks)
        for row in self.events['U-A']:
            for key in ('stored_ms', 'visible_ms', 'ack_ms'):
                if key in row:
                    row[key] += 32_800
        self.write('events', self.events)
        result = win.analyze(self.batch, self.check)
        # Original phone validation still rejects this clock.
        with self.assertRaises(ValueError):
            win.archive.clock_data(clocks, win.ALL)
        self.assertEqual(result['diagnostic_flags'], ['wall_clock_disabled_U-A'])
        self.assertEqual(result['wall_clock_exclusions']['U-A']['probes'], probes)
        self.assertEqual(result['wall_clock_exclusions']['U-A']['offset_ms'], 32_800)
        self.assertEqual(result['wall_clock_exclusions']['U-A']['limit_ms'], 30_000)
        self.assertEqual(result['monotonic'], original['monotonic'])
        for d in ('U-W', 'V-W'):
            self.assertEqual(result['by_target'][d], original['by_target'][d])
        info = result['by_target']['U-A']
        self.assertFalse(info['wall_timing_enabled'])
        self.assertEqual(info['monotonic'], original['by_target']['U-A']['monotonic'])
        self.assertEqual(info['verified'], 100)
        self.assertEqual(info['receive_events'], 100)
        for stage in ('stored_ms', 'visible_ms', 'ack_ms'):
            self.assertEqual(info[stage], dict(n=0, missing=100, median_ms=None, p95_ms=None, max_ms=None))

    def test_outlier_exclusion_never_applies_to_other_roles(self):
        clocks = win.loads((self.batch/'clocks.json').read_bytes())
        out_of_range = dict(offset=32_800, min_rtt=10, probes=[[10, 32_800]]*7)
        for role in ('U-W', 'V-W', 'V-A'):
            with self.subTest(role=role), self.assertRaises(ValueError):
                win._clock_offsets(clocks | {'U-A': out_of_range, role: out_of_range})
        at_limit = dict(offset=30_000, min_rtt=10, probes=[[10, 30_000]]*7)
        result, excluded = win._clock_offsets(clocks | {'U-A': at_limit})
        self.assertEqual(result['U-A'], 30_000)
        self.assertFalse(excluded)

    def test_excluded_clock_keeps_probe_count_types_rtt_and_sample_binding(self):
        clocks = win.loads((self.batch/'clocks.json').read_bytes())
        out_of_range = dict(offset=32_800, min_rtt=10, probes=[[10, 32_800]]*7)
        for bad in (dict(probes=[[10, 32_800]]*6), dict(probes=[[10, 32_800]]*6+[[True, 32_800]]),
                    dict(probes=[[10, 32_800]]*6+[[5, 32_800]]), dict(offset=32_801),
                    dict(min_rtt=501, probes=[[501, 32_800]]*7), dict(clock_timeouts=1)):
            with self.subTest(case=bad), self.assertRaises(ValueError):
                win._clock_offsets(clocks | {'U-A': out_of_range | bad})

    def test_signed_on_server_but_missing_from_reopened_store(self):
        data = win.loads((self.check/'U-W-inspect.json').read_bytes())
        data['messages'].pop()
        self.write('U-W-inspect', dict(data, message_count=99, preexisting_count=99), restart=True)
        result = win.analyze(self.batch, self.check)
        self.assertEqual(result['verified'], 300)
        self.assertEqual(result['restart']['stores']['U-W']['missing_current'], 1)
        self.assertIn('store_integrity', result['diagnostic_flags'])

    def test_slow_first_click_uses_process_time_and_keeps_missing_count(self):
        self.events['V-A'][0]['feedback_mono_ms'] = self.events['V-A'][0]['click_mono_ms'] + 101
        self.events['V-A'][1]['feedback_mono_ms'] = None
        self.write('events', self.events)
        report = win.analyze(self.batch)
        self.assertEqual(report['first_feedback_ms'], 101)
        self.assertEqual(report['feedback_over_100ms'], 1)
        self.assertEqual(report['feedback_ms']['missing'], 1)
        self.assertIn('send_feedback_or_queue', report['diagnostic_flags'])

    def test_duplicate_event_has_no_timing(self):
        self.events['U-W'].append(self.events['U-W'][1])
        self.write('events', self.events)
        report = win.analyze(self.batch)
        self.assertEqual(report['by_target']['U-W']['duplicates'], 1)
        self.assertEqual(report['monotonic']['upper']['missing'], 1)
        self.assertIsNone(report['monotonic']['last_store_upper_ms'])
        self.assertIsNone(report['monotonic']['upper']['p95_ms'])

    def test_estimated_wall_time_cannot_replace_expired_probes(self):
        (self.batch/'mono-probe-0001.json').unlink()
        report = win.analyze(self.batch)
        self.assertEqual(report['monotonic']['deadlines']['missing'], 100)
        self.assertEqual(report['recovery']['within_10s'], 100)
        self.assertIn('store_deadline_or_missing', report['diagnostic_flags'])

    def test_uncertain_and_late_not_counted_as_timely(self):
        for index, delay in enumerate((9_999, 11_000)):
            stamp = self.resume+delay
            for row in self.events['U-W'][index*2:index*2+2]:
                for k in ('stored','visible','ack'):
                    if k+'_ms' in row:
                        row[k+'_ms'], row[k+'_mono_ms'] = self.wall+stamp, stamp
        self.write('events', self.events)
        self.assertEqual(win.analyze(self.batch)['monotonic']['deadlines'],
                         dict(within_10s=98, beyond_10s=1, ambiguous_or_early=1, missing=0))

    def test_restart_cannot_reuse_session(self):
        readback = win.loads((self.check/'U-W-inspect.json').read_bytes())
        self.write('U-W-inspect', dict(readback, session_id=self.session['U-W']), restart=True)
        with self.assertRaisesRegex(ValueError, 'inconsistent four-Windows'):
            win.analyze(self.batch, self.check)

    def test_wrong_event_identity(self):
        self.events['U-W'][1]['envelope_id'] = self.events['V-W'][1]['envelope_id']
        self.write('events', self.events)
        with self.assertRaisesRegex(ValueError, 'inconsistent four-Windows'):
            win.analyze(self.batch)

    def test_changed_binding_and_stale_relay_counter(self):
        saved = win.loads((self.batch/'after.json').read_bytes())
        altered = win.loads((self.batch/'after.json').read_bytes())
        altered['replicas']['S1']['binding_set_sha256'] = 'a'*64
        self.write('after', altered)
        with self.assertRaises(ValueError):
            win.analyze(self.batch)
        self.write('after', saved)
        (self.batch/'n3-rejects.jsonl').write_text('', encoding='utf8')
        with self.assertRaises(ValueError):
            win.analyze(self.batch)


if __name__ == '__main__':
    unittest.main()
