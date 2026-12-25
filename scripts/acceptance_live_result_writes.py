"""Offline Windows saves while recovering 100 N3 messages, through the last ACK.

Use existing audit verdicts. Save time is measured on the receiver's own
stopwatch. Attribution to a recovery window uses approximate wall clocks.
Whole-state file bytes do not measure physical disk traffic or dispensable
writes. Never extrapolate an inspection snapshot to earlier saves.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
from pathlib import Path
import re

if __package__:
    from . import acceptance_live_offline as offline, acceptance_live_storage as storage
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_monotonic import valid_time
    from .acceptance_live_report import distribution
    from .acceptance_live_sizes import inspection, WINDOWS
    from .acceptance_live_stalls import local, source, require
else:
    import acceptance_live_offline as offline
    import acceptance_live_storage as storage
    from acceptance_evidence import loads, write_new
    from acceptance_live_monotonic import valid_time
    from acceptance_live_report import distribution
    from acceptance_live_sizes import inspection, WINDOWS
    from acceptance_live_stalls import local, source, require


STAGES = ('http_pull', 'http_roster', 'http_results', 'pull_batch_committed',
          'result_signatures_saved', 'pull_imported', 'pull_duplicate', 'save_start', 'save_done')
ERRORS = offline.ERRORS + (IndexError, OverflowError)


def _boundaries(events, samples, origin, target):
    """Pair receive and visible events by envelope, never by time proximity."""
    records, sessions = defaultdict(list), set()
    for event in events:
        if event.get('text') not in samples:
            continue
        session = event['session_id']
        require(re.fullmatch('[0-9a-f]{32}', session) and event['mono_session'] == session)
        sessions.add(session)
        records[event['envelope_id']].append(event)
    require(len(sessions) == 1 and len(records) <= 100 and not target['duplicates'])
    times = {'stored': [], 'ack': []}
    anchors = []
    for rows in records.values():
        stamps = {}
        for key in times:
            pairs = {(r.get(key+'_ms'), r.get(key+'_mono_ms')) for r in rows}
            pairs.discard((None, None))
            if not pairs:
                continue
            (wall, mono), = pairs
            require(valid_time(wall) and valid_time(mono))
            times[key].append(wall-origin)
            stamps[key] = mono
            anchors.append(wall-mono)
        if 'ack' in stamps:
            require('stored' in stamps and stamps['stored'] <= stamps['ack'])
    for key, series in times.items():
        dist = distribution(series + [None]*(100-len(series)))
        require(dist == target[key+'_ms'])
    limits = {k: max(v) if len(v) == 100 and min(v) >= 0 else None for k, v in times.items()}
    if None not in limits.values():
        require(limits['stored'] <= limits['ack'])
    return sessions.pop(), limits, max(anchors)-min(anchors) if anchors else None


def _ledger(phases, vault, session, offset):
    for p in phases:
        require(set(p) == {'session_id', 'at_ms', 'elapsed_us', 'stage', 'request', 'status'}
                and p['session_id'] == session and re.fullmatch('[a-z0-9_]{1,64}', p['stage'])
                and all(valid_time(p[k]) for k in ('at_ms', 'elapsed_us', 'status', 'request')))
    summary = storage.summarize(vault, phases, [], offset)
    profile = {k: summary[k] for k in ('complete', 'observed', 'starts', 'expected')}
    if not profile['complete']:
        return profile, None
    pairs = []
    pending = None
    for p in phases:
        if p['stage'] == 'save_start':
            require(pending is None and (not pairs or pairs[-1][1]['elapsed_us'] <= p['elapsed_us']))
            pending = p
        elif p['stage'] == 'save_done':
            require(pending is not None)
            row = vault[len(pairs)]
            require(sum(row[k] for k in storage.VAULT_STEPS) == row['total_us']
                    and 0 < row['plaintext_bytes'] == row['ciphertext_bytes'] < row['file_bytes']
                    and row['total_us'] <= p['elapsed_us']-pending['elapsed_us']+1)
            pairs.append((pending, p, row))
            pending = None
    require(pending is None and len(pairs) == len(vault))
    return profile, pairs


def _saves(pairs, left, right):
    # A receipt/store stamp is sampled just before save_done. If the phase
    # crosses the cutoff, keep the open interval separate, even by 1 ms.
    if pairs is None:
        return None
    complete, opened = [], 0
    for start, end, row in pairs:
        a, b = start['at_ms'], end['at_ms']
        if b <= left or a > right:
            continue
        if a <= left or b > right:
            opened += 1
            continue
        complete.append(row)
    # This amount is a sum over measured whole-file writes before the
    # final complete one. No equality of contents or avoidability is inferred.
    result = dict(complete=len(complete), open=opened,
                  file_bytes=sum(r['file_bytes'] for r in complete),
                  file_bytes_before_last=sum(r['file_bytes'] for r in complete[:-1]))
    for key in (*storage.VAULT_STEPS, 'total_us'):
        result[key[:-3]+'_ms'] = sum(r[key] for r in complete)/1000
    return result


def _stages(phases):
    counts = Counter(r['stage'] for r in phases)
    return {key: counts[key] for key in STAGES}


def _requests(phases, start_stage='http_results'):
    """Only time fully paired requests. A retry is another request start."""
    pending, elapsed, seen, intervals = {}, [], set(), []
    for p in phases:
        request, stage = p['request'], p['stage']
        if stage == start_stage:
            require(request not in seen)
            seen.add(request)
            pending[request] = p['elapsed_us']
        elif stage == 'http_end' and request in pending:
            start = pending.pop(request)
            duration = p['elapsed_us'] - start
            require(duration >= 0)
            elapsed.append(duration)
            intervals.append((start, p['elapsed_us']))
    # Overlapping independent reads have additive transport cost, but their
    # shared interval counts only once on the receiver's stopwatch. Full pairs
    # only. Never fill a request ending outside the observation window.
    covered, right = 0, 0
    for start, end in sorted(intervals):
        covered += max(0, end - max(start, right))
        right = max(right, end)
    return dict(complete=len(elapsed), open=len(pending), total_ms=sum(elapsed)/1000,
                complete_union_ms=covered/1000, complete_overlap_ms=(sum(elapsed)-covered)/1000,
                duration_ms=distribution([n/1000 for n in elapsed]+[None]*len(pending)))


def _window(phases, pairs, left, right):
    if left is None or right is None:
        return None
    selected = [p for p in phases if left < p['at_ms'] <= right]
    return dict(elapsed_ms=right-left, stages=_stages(selected) if selected else None,
                saves=_saves(pairs, left, right),
                http_results=_requests(selected) if selected else None,
                http_pull=_requests(selected, 'http_pull') if selected else None,
                http_roster=_requests(selected, 'http_roster') if selected else None)


def _syncs(phases, left, right):
    """Clip each engine-gate interval to the same observation window."""
    if right is None or not phases:
        return None
    active, groups = None, []
    for row in phases:
        if row['stage'] == 'sync_gate':
            if active is not None:
                return None
            active = []
        if active is not None:
            active.append(row)
        if row['stage'] == 'sync_released':
            if active is None:
                return None
            groups.append(active)
            active = None
    if active:
        groups.append(active)
    output = []
    for group in groups:
        start, end = group[0], group[-1]
        released = end['stage'] == 'sync_released'
        if start['at_ms'] > right or (released and end['at_ms'] <= left):
            continue
        rows = [p for p in group if left < p['at_ms'] <= right]
        output.append(dict(started_before=start['at_ms'] <= left,
                           open=not released or end['at_ms'] > right,
                           stages=_stages(rows), http_results=_requests(rows)))
    return output


def _reconnect_interval(phases, origin, stored):
    """Attribute the first pull only if the same full retry gap spans reconnect.

    Origin uses corrected wall time. The inter-cycle gap and on-client work
    use the local stopwatch. Do not infer a delay from unmatched endpoints.
    """
    if stored is None:
        return None
    markers = {'sync_gate', 'sync_released', 'retry_wait', 'http_pull'}
    rows = [p for p in phases if p['stage'] in markers]
    if any(p['at_ms'] > q['at_ms'] or p['elapsed_us'] > q['elapsed_us']
           for p, q in zip(rows, rows[1:])):
        return None
    i = next((n for n, p in enumerate(rows) if p['at_ms'] >= origin), len(rows))
    if i < 2 or len(rows) < i+3:
        return None
    prior, release, retry, gate, pull = rows[i-2:i+3]
    if ([p['stage'] for p in rows[i-2:i+3]] !=
            ['sync_gate', 'sync_released', 'retry_wait', 'sync_gate', 'http_pull']
            or pull['at_ms'] > stored):
        return None
    failed = Counter(p['stage'] for p in phases
                     if prior['elapsed_us'] <= p['elapsed_us'] <= release['elapsed_us'])
    return dict(previous_config_failures=failed['discover_config_failed'],
                previous_status_failures=failed['discover_status_failed'],
                release_before_reconnect_ms=origin-release['at_ms'],
                release_to_retry_ms=(retry['elapsed_us']-release['elapsed_us'])/1000,
                retry_to_sync_ms=(gate['elapsed_us']-retry['elapsed_us'])/1000,
                reconnect_to_sync_ms=gate['at_ms']-origin,
                sync_to_pull_ms=(pull['elapsed_us']-gate['elapsed_us'])/1000,
                reconnect_to_pull_ms=pull['at_ms']-origin,
                sync_to_last_store_ms=stored-gate['at_ms'])


def _sync_cadence(phases, cut, origin, stored):
    """Compare failed sync intervals with pending retry checks independently.

    A read-only recovery cycle need not have a retry_wait marker. Measure the
    next sync_gate on the same process clock, never estimate a missing event.
    The response fingerprint describes the trace, not the exception class.
    """
    if not phases or cut >= origin:
        return None
    relevant = {'sync_gate', 'sync_released', 'retry_wait', 'http_pull'}
    markers = [(i, row) for i, row in enumerate(phases) if row['stage'] in relevant]
    if not markers or any(x['elapsed_us'] > y['elapsed_us'] or x['at_ms'] > y['at_ms']
                          for (_, x), (_, y) in zip(markers, markers[1:])):
        return None
    indices = [i for i, row in markers if row['stage'] == 'sync_gate']
    if not indices:
        return None
    retries = [r['elapsed_us'] for _, r in markers if r['stage'] == 'retry_wait'
               and cut < r['at_ms'] < origin]
    waits, with_retry, without_retry = [], [], []
    invalid = other = 0
    crossing = None
    for i, j in zip(indices, indices[1:]):
        gate, following = phases[i], phases[j]
        if gate['at_ms'] <= cut or gate['at_ms'] >= origin:
            continue
        releases = [k for k in range(i+1, j) if phases[k]['stage'] == 'sync_released']
        if len(releases) != 1:
            invalid += 1
            continue
        k, = releases
        released = phases[k]
        if released['at_ms'] >= origin:
            continue
        trace = [x['stage'] for x in phases[i+1:k]]
        expected = ['discover_initial'] + ['http_config', 'http_end', 'discover_config_failed']*2 + [
            'http_leader', 'http_end', 'discover_status_failed']*2
        if trace != expected:
            other += 1
            continue
        between = [x['stage'] for x in phases[k+1:j]]
        has_retry = between == ['retry_wait', 'retry_gate', 'retry_released', 'sync_wait']
        if not has_retry and between != ['sync_wait']:
            invalid += 1
            continue
        gap = (following['elapsed_us']-released['elapsed_us'])/1000
        if following['at_ms'] < origin:
            waits.append(gap)
            (with_retry if has_retry else without_retry).append(gap)
            continue
        # Do not bridge a failed first post-restore sync or take a later pull.
        next_marker = next((r for n, r in markers if n > j), None)
        if (stored is None or next_marker is None or next_marker['stage'] != 'http_pull'
                or not origin < following['at_ms'] <= next_marker['at_ms'] <= stored):
            continue
        crossing = dict(retry_wait_seen=has_retry, release_to_sync_ms=gap,
                        release_before_restore_ms=origin-released['at_ms'],
                        restore_to_sync_ms=following['at_ms']-origin,
                        sync_to_pull_ms=(next_marker['elapsed_us']-following['elapsed_us'])/1000,
                        restore_to_pull_ms=next_marker['at_ms']-origin,
                        sync_to_last_store_ms=stored-following['at_ms'])
    return dict(temporal_association_only=True, other_cycles=other, incomplete_cycles=invalid,
                failed_release_to_next_sync_ms=distribution(waits),
                with_retry_wait_ms=distribution(with_retry),
                without_retry_wait_ms=distribution(without_retry),
                retry_wait_spacing_ms=distribution([(b-a)/1000 for a,b in zip(retries, retries[1:])]),
                across_restore=crossing)


def _analyze(batch, *, windows_only=False):
    if windows_only:
        if __package__:
            from . import acceptance_win4_report as win4
        else:
            import acceptance_win4_report as win4
        evidence = win4.analyze(batch)
        require(evidence['topology']=='windows_four_offscreen' and evidence['offline']=='U-W'
                and evidence['relay']['rejections_verified'] and evidence['relay']['pending_digest_checked'])
    else:
        evidence = offline.analyze(batch)
    device = evidence['offline']
    require(device in WINDOWS and evidence['samples'] == evidence['pending']['pending'] == 100
            and evidence['verified'] == 300 and evidence['duration_sufficient'])
    target = evidence['by_target'][device]
    require(target['verified'] == 100)
    hashes = dict(evidence['input_sha256'])

    def read(name):
        path = source(batch, name)
        require(path == batch/name)
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        require(hashes.setdefault(name, digest) == digest)
        return loads(raw)

    clock = read('clocks.json')[device]
    offset = clock['offset']
    outage = read('outage.json')
    origin = outage['online_ms'] + offset
    session, limits, skew = _boundaries(read('events.json')[device], read('plan.json')['samples'],
                                        origin, target)
    for name in list(hashes):
        if re.fullmatch('mono-probe-[0-9]{4}\\.json', name):
            require(read(name)[device]['mono_session'] == session)
    size = None
    inspect = device+'-inspect.json'
    if (batch/inspect).is_file():
        data = read(inspect)
        require(data['ok'] is True and data['session_id'] == session)
        if data.get('size_profile') is not None:
            profile = inspection(data)['size_profile']
            size = {k: profile[k] for k in ('plaintext_bytes', 'pending_ciphertext_in_messages_bytes',
                                             'pending_repeated_contact_bytes')}
    phase_name, vault_name = device+'-phases.json', device+'-vault.json'
    phases = read(phase_name) if (batch/phase_name).is_file() else []
    vault = read(vault_name) if (batch/vault_name).is_file() else []
    require(isinstance(phases, list))
    profile, pairs = _ledger(phases, vault, session, offset)
    stored, ack = (origin+limits[k] if limits[k] is not None else None for k in ('stored', 'ack'))
    # Two equally truncated log files can still balance. In Observation.SaveAsync
    # both event stamps come from the interval between save_start and save_done.
    # Do not count zero writes when the files stopped before either endpoint.
    endpoints = [v for v in (stored, ack) if v is not None]
    if pairs is not None and not all(any(a['at_ms'] <= t <= b['at_ms'] for a,b,_ in pairs)
                                     for t in endpoints):
        profile['complete'] = False
        pairs = None
    profile.update(phases_captured=bool(phases), vault_captured=bool(vault),
                   markers_seen={k: bool(n) for k, n in _stages(phases).items()} if phases else None)
    windows = dict(to_last_store=_window(phases, pairs, origin, stored),
                   to_last_ack=_window(phases, pairs, origin, ack),
                   store_to_ack=_window(phases, pairs, stored, ack))
    syncs = _syncs(phases, origin, ack)
    ungrouped = None
    if syncs is not None and windows['to_last_ack']['stages'] is not None:
        ungrouped = windows['to_last_ack']['stages']['http_results'] - sum(
            row['stages']['http_results'] for row in syncs)
    return dict(formal_case_passed=False, timing=evidence['timing'], temporal_association_only=True,
                **({'topology':evidence['topology']} if windows_only else {}),
                windows_build=evidence['windows'], device=device, samples=100, verified=target['verified'],
                stored_ms=target['stored_ms'], ack_ms=target['ack_ms'], clock_offset_ms=offset,
                min_rtt_ms=clock['min_rtt'], event_wall_mono_spread_ms=skew,
                profile=profile, final_snapshot=size, windows=windows, syncs=syncs,
                reconnect_interval=_reconnect_interval(phases, origin, stored),
                sync_cadence=_sync_cadence(phases, outage['offline_ms']+offset, origin, stored),
                ungrouped_http_results=ungrouped, input_sha256=hashes)


def analyze(batch, *, windows_only=False):
    try:
        return _analyze(local(Path(batch)), windows_only=windows_only)
    except ERRORS:
        raise ValueError('inconsistent result write evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--windows-only', action='store_true',
                        help='use the four-Windows audit for a local N3 batch')
    args = parser.parse_args(argv)
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch, windows_only=args.windows_only))
    except ERRORS:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
