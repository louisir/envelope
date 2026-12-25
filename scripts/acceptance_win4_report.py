"""Offline reconciliation for a four-Windows, local-recipient N3 experiment.

U-A and V-A are *fixture slots* assigned to Windows hosts in this experiment.
Every participant must have Windows events and an authenticated store readback.
The replica audits supply the native signature verdicts. This tool reads files
only, never signs, retries or sends, and never certifies the phone requirement.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
from pathlib import Path
import re

if __package__:
    from . import acceptance_live_archive as archive, acceptance_live_history as history
    from . import acceptance_live_offline as offline, acceptance_live_monotonic as mono
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_report import distribution
    from .acceptance_live_stalls import local, source, require
else:
    import acceptance_live_archive as archive
    import acceptance_live_history as history
    import acceptance_live_offline as offline
    import acceptance_live_monotonic as mono
    from acceptance_evidence import loads, write_new
    from acceptance_live_report import distribution
    from acceptance_live_stalls import local, source, require


ALL = archive.ALL
SOURCE, TARGET = 'V-A', 'U-W'
PASSIVE = ('U-A', 'V-W')
ERRORS = offline.ERRORS + (IndexError, OverflowError)
STAGES = ('stored', 'visible', 'ack')


def _reader(root, hashes, prefix=''):
    def read(name):
        path = source(root, name)
        require(path == root / name)
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        require(hashes.setdefault(prefix + name, digest) == digest)
        return raw if name == 'n3-rejects.jsonl' else loads(raw)
    return read


def _audit(read, hashes, samples, outage):
    before, pending, after = (read(k + '.json') for k in ('before', 'pending', 'after'))
    proof, ids, sender = offline._pending(before, pending, samples, TARGET)
    baseline = hashes['before.json']
    require(before['baseline_sha256'] is None and pending['baseline_sha256'] == baseline and sender == SOURCE)
    inventory = archive.delta(before, after, archive.audit_inventory(before), baseline, 300)
    require(after['observed_deliveries_verified'] is True and pending['added'] == after['added']
            and not after['removed'] and not after['changed'])
    require(after['replicas']['S1']['applied_index'] >= pending['replicas']['S1']['applied_index'])
    bindings = {archive.hash_value(n['binding_set_sha256']) for snapshot in (pending, after)
                for n in snapshot['replicas'].values()}
    require(len(bindings) == 1)
    added = {key: inventory[key] for key in pending['added']}
    for key, row in added.items():
        old = pending['replicas']['S1']['inventory'][key]
        if key in ids:
            require(row['sha256'] != old['sha256'] and
                    row == dict(old, state='delivered', verified_delivered=True, sha256=row['sha256']))
        else:
            require(row == old)
    require(all(mono.valid_time(snapshot['observed_at_ms']) for snapshot in (before, pending, after)))
    require(before['observed_at_ms'] <= outage['offline_ms'] <= pending['observed_at_ms'] <=
            outage['pending_checked_ms'] <= outage['online_ms'] <= after['observed_at_ms'])
    return after, inventory, added, proof, ids


def _inspect(read, messages, samples, restart=False):
    sessions, stores = {}, {}
    for role in ALL:
        data = read(role + '-inspect.json')
        session = data['session_id']
        require(re.fullmatch('[a-f0-9]{32}', session))
        sessions[role] = session
        rows = data['messages']
        require(data['ok'] is True and isinstance(rows, list))
        counts = dict(message_count=len(rows),
                      preexisting_count=sum(row['preexisting'] is True for row in rows),
                      duplicate_envelopes=len(rows) - len({row['envelope_id'] for row in rows}),
                      duplicate_logical_messages=len(rows) - len({row['logical_message_id'] for row in rows}))
        require(all(archive.equal(data[k], v) for k, v in counts.items()))
        seen, confirmed = set(), set()
        for row in rows:
            history._binding(messages, role, row, inspect=True)
            marker = row['text']
            require(row['preexisting'] is (restart or marker not in samples))
            require(type(row['ack_replicated']) is bool)
            seen.add(marker)
            if marker in samples and row['ack_replicated']:
                confirmed.add(marker)
        stores[role] = dict(**counts, missing=len(messages.keys() - seen),
                            missing_current=len(samples.keys() - seen),
                            current_confirmed_receipts=len(confirmed) if role != SOURCE else None)
    require(len(set(sessions.values())) == len(ALL))
    return sessions, stores


def _restart(path, hashes, plan, after, messages, sessions):
    read = _reader(path, hashes, 'check/')
    empty = read('plan.json')
    require(empty['samples'] == {} and empty.get('apk_sha256') is None)
    require(empty['build'] == plan['build'] and empty['hashes'] == plan['hashes'])
    cores = _passive_cores(path, empty)
    require(cores == plan.get('passive_cores', {}))
    before, final = read('before.json'), read('after.json')
    same = history._audit(after, final)
    require(archive.equal(archive.audit_inventory(before), same))
    require(all(before[k] == after[k] for k in ('ready_sha256', 'native_sha256')))
    require(final['baseline_sha256'] == hashes['check/before.json'])
    require(after['observed_at_ms'] <= before['observed_at_ms'] <= final['observed_at_ms'])
    require(len({archive.hash_value(v['binding_set_sha256']) for snap in (after, before, final)
                 for v in snap['replicas'].values()}) == 1)
    new, stores = _inspect(read, messages, plan['samples'], restart=True)
    require(set(new.values()).isdisjoint(sessions.values()))
    calibration = {}
    if cores:
        raw = read('clocks.json')
        _, excluded = _clock_offsets(raw, calibrated=True)
        calibration = _calibration(read, cores, raw, 7, before['observed_at_ms'], final['observed_at_ms'])
        calibration['wall_clock_exclusions'] = excluded
    return dict(stores=stores, unchanged=True, history=len(messages), verified=len(same),
                driver_failure=(path/'failure.json').exists(), **calibration)


def _probes(batch, read):
    groups = []
    for index, path in enumerate(sorted(batch.glob('mono-probe-*.json'))):
        require(path.name == f'mono-probe-{index:04}.json')
        group = read(path.name)
        mono.validate_group(group, groups[-1] if groups else None)
        groups.append(group)
    clocks = {}
    for role in ALL:
        # Clock drift on a remote host must not nullify independent local
        # restore evidence. Affected measurements remain explicitly missing.
        try:
            mono.check_probes({(role, i): g[role] for i, g in enumerate(groups)})
            clocks[role] = [g[role] for g in groups]
        except ValueError:
            clocks[role] = []
    return clocks


def _passive_cores(path, plan):
    if 'passive_cores' not in plan:
        # A plan stripped of its receiver overrides must not silently restore
        # wall metrics for a calibrated capture.
        require(not (path/'anchors.json').exists())
        return {}
    cores = plan['passive_cores']
    require(isinstance(cores, dict) and set(cores) == set(PASSIVE))
    return {role: archive.hash_value(cores[role]) for role in PASSIVE}


def _anchors(records):
    """Replay the four pinned-SSH timestamp samples per HA receiver.

    The network epoch calibrates signed status checks only. It must never be
    used to adjust, generate or fill in a process event timestamp.
    """
    require(isinstance(records, dict) and set(records) == set(PASSIVE))
    summary = {}
    for role, row in records.items():
        require(set(row) == {'epoch_ms', 'raw_offset_ms', 'rtt_ms', 'probes'})
        probes = row['probes']
        require(isinstance(probes, list) and len(probes) == 4)
        require(all(isinstance(p, list) and len(p) == 3 and all(map(mono.valid_time, p)) for p in probes))
        rtt, epoch, raw = min(probes)
        require(0 < rtt <= 900 and epoch > 0 and abs(raw-epoch) <= 59_000)
        require(all(span > 0 and 2*abs(est-epoch) <= span+rtt+20 for span, est, _ in probes))
        require(archive.equal(row, dict(epoch_ms=epoch, raw_offset_ms=raw-epoch, rtt_ms=rtt, probes=probes)))
        summary[role] = dict(samples=len(probes), rtt_ms=rtt, raw_offset_ms=raw-epoch)
    return summary


def _vm_wall_checks(rows, reference, count, begin, end):
    """Verify the diagnostic guard, keeping failed VM wall checks as data."""
    require(isinstance(rows, list) and len(rows) == count)
    times = ('start_ms', 'end_ms', 'elapsed_ms', 'stamp_ms')
    offset = reference['offset']
    margin = 101 + (reference['min_rtt'] + 1) // 2
    intervals = []
    passed = 0
    for row in rows:
        require(set(row) == {*times, 'wall_guard'} and all(mono.valid_time(row[t]) for t in times))
        start, stop, elapsed, vm = (row[t] for t in times)
        span = stop - start
        require(begin <= start <= end and begin <= stop <= end and abs(span-elapsed) <= 20)
        # Replay acceptance_live.check_vm_wall over the full request interval.
        # Unlike the controller's clock, the remote wall may move backwards.
        low, high = vm-stop, vm-start
        ok = (0 <= span <= 500 and low <= 500 and high >= -500 and
              low <= offset + margin and high >= offset - margin)
        require(row['wall_guard'] is ok)
        passed += int(ok)
        if span >= 0:
            intervals.append((low, high))
        begin = max(begin, stop)
    return dict(samples=count, wall_guard_passed=passed, wall_guard_failed=count-passed,
                lowest_offset_bound_ms=min((a for a, _ in intervals), default=None),
                highest_offset_bound_ms=max((b for _, b in intervals), default=None))


def _calibration(read, cores, raw, count, begin, end):
    return dict(passive_cores=cores, anchors=_anchors(read('anchors.json')),
                vm_wall_checks=_vm_wall_checks(read('vm-wall-checks.json'), raw['V-W'], count, begin, end))


def _clock_offsets(data, *, calibrated=False):
    """Raw walls on calibrated receivers are diagnostic, even near zero.

    Legacy captures only excluded an out-of-range U-A. Never substitute zero,
    a network calibration, or the VM wall for either active role's clock.
    """
    require(set(data) == set(ALL))
    require(type(data['U-A']['offset']) is int)
    skip = PASSIVE if calibrated else ()
    if not calibrated and abs(data['U-A']['offset']) > 30_000:
        skip = ('U-A',)
    others = {d: row for d, row in data.items() if d not in skip}
    checked = archive.clock_data(others, set(ALL) - set(skip))
    excluded = {}
    for d in skip:
        item = data[d]
        offset, rtt, probes = item['offset'], item['min_rtt'], item['probes']
        require(set(item) == {'offset', 'min_rtt', 'probes'})
        require(type(offset) is int and (not calibrated or abs(offset) <= 60_000))
        require(type(rtt) is int and 0 <= rtt <= 500 and isinstance(probes, list) and len(probes) == 7)
        require(all(isinstance(pair, list) and len(pair) == 2 and
                    all(type(v) is int for v in pair) and pair[0] >= 0 for pair in probes))
        require(min(probes) == [rtt, offset])
        reason = 'passive_network_calibration' if calibrated else 'wall_offset_out_of_range'
        excluded[d] = dict(reason=reason, wall_timing_enabled=False,
                           limit_ms=60_000 if calibrated else 30_000, offset_ms=offset, min_rtt_ms=rtt,
                           probe_fields=['rtt_ms', 'offset_ms'], probes=probes)
    return {d: c['offset'] for d, c in checked.items()}, excluded


def _interval(probes, session, stamp):
    if probes and stamp is not None:
        try:
            return mono.interval(probes, session, stamp)
        except ValueError:
            pass
    return None


def _range_stats(values):
    lows = [v[0] if v else None for v in values]
    highs = [v[1] if v else None for v in values]
    return dict(lower=distribution(lows), upper=distribution(highs),
                before_origin=sum(v is not None and v[1] < 0 for v in values),
                ambiguous_order=sum(v is not None and v[0] < 0 <= v[1] for v in values),
                deadlines=offline._deadlines(lows, highs),
                last_upper_ms=max(highs) if all(mono.valid_time(v) for v in highs) else None)


def _valid_event(row, session):
    require(row['surface'] == 'wpf_offscreen' and row['session_id'] == row['mono_session'] == session)


def _clicks(sent, clocks, session, outage):
    values = defaultdict(list)
    clicks = {}
    for marker, row in sent.items():
        _valid_event(row, session)
        require(row['ok'] is True and row['feedback_surface'] == 'wpf_offscreen_button')
        start = row['click_mono_ms']
        require(mono.valid_time(start))
        for field in ('feedback', 'queued'):
            stamp = row.get(field + '_mono_ms')
            require(stamp is None or (mono.valid_time(stamp) and stamp >= start))
            values[field].append(stamp - start if stamp is not None else None)
        clicks[marker] = _interval(clocks, session, start)
        if clicks[marker]:
            require(clicks[marker][1] >= outage['offline_mono_ms'])
        queued = _interval(clocks, session, row.get('queued_mono_ms'))
        if queued:
            require(queued[0] <= outage['online_mono_ms'])
    return clicks, dict(feedback_ms=distribution(values['feedback']), queue_ms=distribution(values['queued']),
                        feedback_over_100ms=sum(v is not None and v > 100 for v in values['feedback']),
                        first_feedback_ms=values['feedback'][0], first_queue_ms=values['queued'][0])


def _stamp(rows, stage, suffix):
    field = stage + suffix
    values = {row[field] for row in rows if row.get(field) is not None}
    require(len(values) <= 1 and all(map(mono.valid_time, values)))
    # A verified replica receipt is not a render. The WPF client emits its
    # own visible event and only later emits a receive event with ACK time.
    if stage == 'visible' and not any(row['type'] == 'visible' and row.get(field) is not None for row in rows):
        return None
    if stage == 'ack' and not any(row['type'] == 'receive' and row.get(field) is not None for row in rows):
        return None
    return next(iter(values), None)


def _target(device, sent, messages, observations, clocks, sessions, clicks, offsets, outage):
    wall, bounds = defaultdict(list), defaultdict(list)
    duplicates = invalid = 0
    seen = Counter()
    for marker, send in sent.items():
        rows = observations[messages[marker][2][device]]
        for row in rows:
            _valid_event(row, sessions[device])
            require(row['type'] in ('visible', 'receive'))
        kinds = Counter(row['type'] for row in rows)
        if any(n > 1 for n in kinds.values()):
            duplicates += 1
            rows = []
        else:
            seen.update(kinds)
        if device == TARGET:
            origin = (outage['online_mono_ms'],) * 2
            wall_start = outage['online_ms']
        else:
            origin = clicks[marker]
            wall_start = send['click_ms'] - offsets[SOURCE]
        stamps = {}
        for stage in STAGES:
            when = _stamp(rows, stage, '_ms')
            wall[stage].append(when - offsets[device] - wall_start
                               if when is not None and device in offsets else None)
            stamps[stage] = _stamp(rows, stage, '_mono_ms')
            hit = _interval(clocks[device], sessions[device], stamps[stage])
            elapsed = (hit[0]-origin[1], hit[1]-origin[0]) if hit and origin else None
            bounds[stage].append(elapsed)
        invalid += int(stamps['stored'] is not None and any(
            stamps[key] is not None and stamps[key] < stamps['stored'] for key in ('visible', 'ack')))
    info = dict(verified=len(sent), duplicates=duplicates, invalid_order=invalid,
                wall_timing_enabled=device in offsets,
                receive_events=seen['receive'], visible_events=seen['visible'],
                origin='local_relay_resume' if device == TARGET else 'sender_click',
                monotonic={k + '_ms': _range_stats(bounds[k]) for k in STAGES},
                **{k + '_ms': distribution(wall[k]) for k in STAGES})
    return info, wall['stored']


def _analyze(batch, check):
    hashes = {}
    read = _reader(batch, hashes)
    plan, outage = read('plan.json'), read('outage.json')
    require(plan.get('apk_sha256') is None and outage['offline'] == TARGET)
    require(re.fullmatch(r'windows-live-v[0-9]+', plan['build']) and set(plan['hashes']) == archive.BUILDS)
    builds = {k: archive.hash_value(v) for k, v in plan['hashes'].items()}
    require(all(mono.valid_time(outage[k]) for k in ('offline_ms', 'online_ms', 'offline_mono_ms',
                'online_mono_ms', 'pending_checked_ms', 'elapsed_ms', 'denied')))
    elapsed = outage['online_mono_ms'] - outage['offline_mono_ms']
    require(elapsed >= 0 and outage['elapsed_ms'] == elapsed)
    samples = plan['samples']
    require(isinstance(samples, dict) and all(re.fullmatch(r'LAB[A-Za-z0-9_-]{1,96}', k) for k in samples))
    after, inventory, added, pending, ids = _audit(read, hashes, samples, outage)
    require(builds['envelope_ffi.dll'] == after['native_sha256'])
    relay = offline._relay(batch, read, outage, pending)
    cores = _passive_cores(batch, plan)
    raw = read('clocks.json')
    offsets, excluded = _clock_offsets(raw, calibrated=bool(cores))
    calibration = {}
    if cores:
        calibration = _calibration(read, cores, raw, len(samples), outage['offline_ms'], outage['pending_checked_ms'])
    events = read('events.json')
    messages = history._messages(events, inventory)
    sent, observations = offline._events(events, samples, added, ids, SOURCE, TARGET, offsets, outage)
    sessions, stores = _inspect(read, messages, samples)
    restart = None
    if check is not None:
        require(batch != check)
        restart = _restart(check, hashes, plan, after, messages, sessions)
    clocks = _probes(batch, read)
    clicks, feedback = _clicks(sent, clocks[SOURCE], sessions[SOURCE], outage)
    by_target = {}
    for device in ALL:
        if device == SOURCE:
            continue
        info, times = _target(device, sent, messages, observations, clocks, sessions, clicks, offsets, outage)
        by_target[device] = info
        if device == TARGET:
            recovery = dict(within_10s=sum(v is not None and 0 <= v <= 10000 for v in times),
                            before_restore=sum(v is not None and v < 0 for v in times),
                            last_store_ms=max(times) if all(map(mono.valid_time, times)) else None)
    timing = by_target[TARGET]['monotonic']['stored_ms']
    monotonic = dict(probes=len(clocks[TARGET]), before_restore=timing['before_origin'],
                     last_store_upper_ms=timing['last_upper_ms'], **timing)
    flags = ['wall_clock_disabled_' + role for role in excluded]
    if (batch/'failure.json').exists() or (restart and restart['driver_failure']):
        flags.append('driver_failure')
    if elapsed < 1_800_000:
        flags.append('short_outage')
    if not relay['rejections_verified'] or not relay['pending_digest_checked']:
        flags.append('incomplete_relay_evidence')
    if any(not clocks[role] or clocks[role][0]['mono_session'] != sessions[role] for role in ALL):
        flags.append('incomplete_clocks')
    if timing['deadlines']['within_10s'] != 100:
        flags.append('store_deadline_or_missing')
    if feedback['feedback_over_100ms'] or feedback['feedback_ms']['missing'] or feedback['queue_ms']['missing']:
        flags.append('send_feedback_or_queue')
    for device, detail in by_target.items():
        if detail['duplicates'] or detail['invalid_order'] or detail['receive_events'] != 100 or any(
                item['upper']['missing'] for item in detail['monotonic'].values()):
            flags.append('incomplete_observations_' + device)
    for block in [stores] + ([restart['stores']] if restart else []):
        if any(d['missing'] or d['duplicate_envelopes'] or d['duplicate_logical_messages'] or
               d['current_confirmed_receipts'] not in (None, 100) for d in block.values()):
            flags.append('store_integrity')
            break
    return dict(formal_case_passed=False, real_screen_verified=False, topology='windows_four_offscreen',
                timing='approximate_wall_clock_ms', offline=TARGET, source=SOURCE, samples=len(samples),
                history_before=len(messages)-len(samples), history_after=len(messages),
                verified=len(added), pending_after=len(after['replicas']['S1']['unresolved']),
                windows=plan['build'], build_hashes=builds, elapsed_ms=elapsed, denied=outage['denied'],
                duration_sufficient=elapsed >= 1_800_000, pending=pending, relay=relay, recovery=recovery,
                monotonic=monotonic, by_target=by_target, binding_digest_matched=True, stores=stores,
                restart=restart, driver_failure='driver_failure' in flags, diagnostic_flags=flags,
                wall_clock_exclusions=excluded, feedback_timing='sender_process_monotonic_ms',
                input_sha256=hashes, **calibration, **feedback)


def analyze(batch, check=None):
    try:
        return _analyze(local(Path(batch)), local(Path(check)) if check is not None else None)
    except ERRORS:
        raise ValueError('inconsistent four-Windows outage evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--check', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(not any(local(args.out).is_relative_to(local(root))
                        for root in (args.batch, args.check) if root is not None))
        write_new(args.out, analyze(args.batch, args.check))
        return 0
    except ERRORS:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
