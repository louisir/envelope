"""Reconcile one interrupted network path in a four-device lab batch.

The recovery set comes from a pair of pre-reconnection replica inventories.
Re-use the replica auditor's signature verdicts. Never infer a visible event
from a stored message or a completed ACK. This is an offscreen diagnostic.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re

if __package__:
    from . import acceptance_live_archive as archive, acceptance_live_monotonic as mono
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_outage import evidence_ports
    from .acceptance_live_report import distribution, summarize
    from .acceptance_live_stalls import local, require, source
else:
    import acceptance_live_archive as archive
    import acceptance_live_monotonic as mono
    from acceptance_evidence import loads, write_new
    from acceptance_live_outage import evidence_ports
    from acceptance_live_report import distribution, summarize
    from acceptance_live_stalls import local, require, source


ALL = archive.ALL
FIELDS = ('stored_ms', 'visible_ms', 'ack_ms')
ERRORS = (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError)


def _pending(before, snapshot, samples, offline):
    require(offline in ALL and isinstance(samples, dict) and len(samples) == 100)
    senders = set(samples.values())
    require(len(senders) == 1 and senders <= set(ALL) - {offline})
    sender, = senders
    prior = archive.audit_inventory(before)
    require(not before['replicas']['S1']['unresolved'])
    # During collection the caller holds the two parsed audits. The offline
    # verifier also binds baseline_sha256 to the exact bytes of before.json.
    inventory = archive.delta(before, snapshot, prior, archive.hash_value(snapshot['baseline_sha256']), 300)
    require(not snapshot['removed'] and not snapshot['changed'] and len(snapshot['added']) == 300)
    counts = Counter()
    ids = set()
    for eid in snapshot['added']:
        entry = inventory[eid]
        recipient = entry['recipient']
        require(entry['sender'] == sender)
        counts[recipient] += 1
        if recipient == offline:
            require(entry['state'] == 'pending' and not entry['verified_delivered'])
            ids.add(eid)
        else:
            require(entry['verified_delivered'] and entry['state'] == 'delivered')
    require(counts == {role: 100 for role in ALL if role != sender})
    digest = hashlib.sha256(json.dumps(sorted(ids), separators=(',', ':')).encode()).hexdigest()
    return dict(pending=len(ids), verified=300-len(ids), digest=digest), ids, sender


def verify_pending(before, snapshot, plan, offline):
    """Check the actual offline inventory before restoring the isolated path."""
    try:
        return _pending(before, snapshot, plan.get('samples', plan), offline)[0]
    except ERRORS:
        raise ValueError('inconsistent pending inventory') from None


def _relay(batch, read, outage, pending):
    """Verify all counters, including rejects while open streams were closing."""
    names = ('n3-ready.json', 'n3-cut-ack.json', 'n3-resume-ack.json', 'n3-rejects.jsonl')
    missing = [name for name in names if not (batch/name).is_file()]
    checked = (batch/'pending-verified.json').is_file()
    if checked:
        require(archive.equal(read('pending-verified.json'), pending))
    result = dict(rejections_verified=False, pending_digest_checked=checked, missing=missing,
                  foreground_checks=outage.get('foreground_checks'), max_check_gap_ms=outage.get('max_check_gap_ms'))
    require(all(v is None or mono.valid_time(v) for v in (result['foreground_checks'], result['max_check_gap_ms'])))
    if (batch/'foreground.json').is_file():
        view = read('foreground.json')
        require(set(view) == {'offline', 'checks_mono_ms'} and view['offline'] == outage['offline'])
        stamps = view['checks_mono_ms']
        require(isinstance(stamps, list) and len(stamps) >= 4 and all(map(mono.valid_time, stamps)))
        gaps = [b-a for a, b in zip(stamps, stamps[1:])]
        require(min(gaps) > 0 and len(stamps)-1 == result['foreground_checks']
                and max(gaps[:-1]) == result['max_check_gap_ms'])
        require(stamps[0] <= outage['offline_mono_ms'] <= stamps[1]
                and stamps[-2] <= outage['online_mono_ms'] <= stamps[-1]-32000)
        # Only sampled foreground evidence. The initial recovery interval is
        # intentionally free of ADB and clock probes.
        result.update(post_restore_check_ms=stamps[-1]-outage['online_mono_ms'],
                      max_sample_gap_ms=max(gaps))
    if missing:
        return result
    ready, cut, resume, log = map(read, names)
    session = ready['session_id']
    require(re.fullmatch('[a-f0-9]{32}', session))
    ports = evidence_ports(ready)

    def check(row, action):
        require(row['action'] == action and row['session_id'] == session)
        require(all(mono.valid_time(row[k]) for k in ('mono_ms', 'wall_ms', 'aborted')))
        require(evidence_ports(row) == ports)

    check(ready, 'ready')
    require(ready['aborted'] == ready['rejected'] == 0 and ready['mono_ms'] <= cut['mono_ms'])
    for action, row, phase in (('cut', cut, 'offline'), ('resume', resume, 'online')):
        check(row, action)
        require(row['wall_ms'] == outage[phase+'_ms'] and row['mono_ms'] == outage[phase+'_mono_ms'])
        name = 'n3-'+action+'.json'
        if (batch/name).is_file():
            require(read(name) == dict(action=action, session_id=session))
    require(cut['aborted'] == resume['aborted'] and cut['rejected'] <= resume['rejected'] == outage['denied'])
    require(not log or log.endswith(b'\n'))
    counts, previous = Counter(), ready['mono_ms']
    for i, line in enumerate(log.splitlines(), 1):
        row = loads(line)
        check(row, 'reject')
        require(row['port'] in ports and type(row['port']) is int)
        require(row['aborted'] == cut['aborted'] and row['rejected'] == i)
        require(previous <= row['mono_ms'] <= resume['mono_ms'])
        previous = row['mono_ms']
        # block() rejects connections immediately, then awaits the shutdown
        # of pre-existing streams before acknowledging the cut.
        if i <= cut['rejected']:
            require(previous <= cut['mono_ms'])
        else:
            require(previous >= cut['mono_ms'])
        counts[row['port']] += 1
        require(all(row[f'rejected_{p}'] == counts[p] for p in ports))
        if i == cut['rejected']:
            require(all(cut[f'rejected_{p}'] == counts[p] for p in ports))
    require(all(resume[f'rejected_{p}'] == counts[p] for p in ports))
    after_cut = resume['rejected'] - cut['rejected']
    result.update(rejections_verified=after_cut > 0, rejected_after_cut=after_cut, aborted=cut['aborted'],
                  **{f'rejected_{p}': counts[p] for p in ports})
    return result


def _probes(batch, read, offline):
    prior, clocks = None, []
    for i, file in enumerate(sorted(batch.glob('mono-probe-*.json'))):
        require(file.name == f'mono-probe-{i:04}.json')
        group = read(file.name)
        mono.validate_group(group, prior)
        clocks.append(group[offline])
        prior = group
    mono.check_probes({(offline, i): clock for i, clock in enumerate(clocks)})
    return clocks


def phone_recovery_phases(rows, restored_ms, offset):
    """Approximate split for the sync producing a store, never an inferred retry."""
    missing = dict(complete=False, timing='approximate_wall_clock_ms')
    if len(rows) != 100:
        return missing
    stores = []
    for group in rows:
        records = [e for e in group if e.get('type') == 'stored']
        if len(records) != 1:
            return missing
        event, = records
        keys = ('sync_begin_ms', 'stored_ms', 'stored_mono_ms')
        if any(not mono.valid_time(event.get(k)) for k in keys) or not event.get('mono_session'):
            return missing
        if event['stored_ms'] < event['sync_begin_ms']:
            return missing
        stores.append(event)
    if len({e['mono_session'] for e in stores}) != 1:
        return missing
    stores.sort(key=lambda e: e['stored_mono_ms'])
    first, last = stores[0], stores[-1]
    start = first['sync_begin_ms']
    if (any(e['sync_begin_ms'] < start for e in stores)
            or any(e['stored_ms'] < first['stored_ms'] or e['stored_ms'] > last['stored_ms'] for e in stores)
            or any(e['sync_begin_ms'] != start for e in stores if e['stored_mono_ms'] == first['stored_mono_ms'])):
        return missing
    delay = start - offset - restored_ms
    # A pull already in flight at restore is not a zero-second retry.
    return dict(complete=True, timing='approximate_wall_clock_ms', stores=len(stores),
                store_bearing_syncs=len({e['sync_begin_ms'] for e in stores}),
                in_flight_at_restore=delay < 0, restore_to_first_storing_sync_ms=delay,
                sync_to_first_store_ms=first['stored_ms']-start,
                sync_to_last_store_ms=last['stored_ms']-start,
                first_to_last_store_mono_ms=last['stored_mono_ms']-first['stored_mono_ms'])


def _deadlines(lows, highs):
    """Preserve uncertain or missing intervals rather than counting them as a hit."""
    on_time = late = uncertain = missing = 0
    for low, high in zip(lows, highs, strict=True):
        if low is None or high is None:
            missing += 1
        elif 0 <= low <= high <= 10000:
            on_time += 1
        elif 10000 < low <= high:
            late += 1
        else:
            uncertain += 1
    return dict(within_10s=on_time, beyond_10s=late, ambiguous_or_early=uncertain, missing=missing)


def _monotonic(batch, read, outage, rows):
    try:
        clocks = _probes(batch, read, outage['offline'])
    except ERRORS:
        clocks = []
    lows, highs = [], []
    ambiguous = early = 0
    for records in rows:
        low = high = None
        if clocks:
            try:
                observed = [e for e in records if e.get('stored_mono_ms') is not None]
                require(observed and all(mono.valid_time(e['stored_mono_ms']) for e in observed))
                (session, stamp), = {(e.get('mono_session'), e['stored_mono_ms']) for e in observed}
                start, end = mono.interval(clocks, session, stamp)
                low = start - outage['online_mono_ms']
                high = end - outage['online_mono_ms']
                ambiguous += int(low < 0 <= high)
                early += int(high < 0)
            except ERRORS:
                pass
        lows.append(low)
        highs.append(high)
    return dict(probes=len(clocks), ambiguous_order=ambiguous, before_restore=early,
                lower=distribution(lows), upper=distribution(highs),
                deadlines=_deadlines(lows, highs),
                last_store_upper_ms=max(highs) if all(mono.valid_time(v) for v in highs) else None)


def _events(events, samples, inventory, ids, sender, offline, offsets, outage):
    require(set(events) == set(ALL))
    sent, logical, deliveries = {}, set(), {}
    for device, rows in events.items():
        for e in rows:
            marker = e.get('text')
            if marker not in samples or e['type'] != 'send':
                continue
            require(device == sender and marker not in sent)
            key = e['logical_message_id']
            require(isinstance(key, str) and key.strip() and key not in logical)
            logical.add(key)
            require(mono.valid_time(e['click_ms']) and mono.valid_time(e['queued_ms']))
            require(e.get('feedback_ms') is None or mono.valid_time(e['feedback_ms']))
            require(outage['offline_ms'] <= e['click_ms'] - offsets[sender] <=
                    e['queued_ms'] - offsets[sender] <= outage['pending_checked_ms'])
            sent[marker] = e
            require(isinstance(e['envelope_ids'], dict) and len(e['envelope_ids']) == 3)
            dests = set()
            for eid in e['envelope_ids'].values():
                recipient = inventory[eid]['recipient']
                require(eid not in deliveries and recipient not in dests)
                deliveries[eid] = (marker, key, recipient)
                dests.add(recipient)
            require(dests == set(ALL) - {sender})
    require(sent.keys() == samples.keys() and deliveries.keys() == inventory.keys())
    require(ids == {eid for eid, (_, _, d) in deliveries.items() if d == offline})
    observations = defaultdict(list)
    for device, rows in events.items():
        for e in rows:
            marker, key, eid = e.get('text'), e.get('logical_message_id'), e.get('envelope_id')
            if marker not in samples and eid not in deliveries and key not in logical:
                continue
            if e['type'] == 'send':
                require(marker in sent)
                continue
            require(deliveries[eid] == (marker, key, device))
            require(e['direction'] == ('outgoing' if device[0] == sender[0] else 'incoming'))
            require(e['type'] in (('stored', 'visible', 'ack', 'receive') if device in archive.PHONES
                                  else ('visible', 'receive')))
            require(all(e.get(k) is None or mono.valid_time(e[k]) for k in FIELDS))
            observations[eid].append(e)
    return sent, observations


def _validate_projection(rows, target):
    require(target in archive.PHONES and isinstance(rows, list))
    seen = set()
    for row in rows:
        require(set(row) == {'type', 'envelope_id', 'logical_message_id', 'direction',
                             'ui_source_ms', 'ui_source_mono_ms', 'mono_session'})
        require(row['type'] == 'ui_source' and row['direction'] in ('incoming', 'outgoing'))
        eid = row['envelope_id']
        require(re.fullmatch('[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', eid) and eid not in seen)
        seen.add(eid)
        require(all(re.fullmatch('[0-9a-f]{32}', row[k]) for k in ('logical_message_id', 'mono_session')))
        require(all(mono.valid_time(row[k]) for k in ('ui_source_ms', 'ui_source_mono_ms')))
    return {row['envelope_id']: row for row in rows}


def collect_projection(raw, target):
    # Only the explicit test package's sidecar. Do not put data-source events
    # into the UI rendering stream or treat them as visible pixels.
    require(not raw or raw.endswith(b'\n'))
    rows = [loads(line) for line in raw.splitlines()]
    _validate_projection(rows, target)
    return dict(offline=target, rows=rows)


def _projection(view, outage, ids, observations, offsets, clocks):
    target = outage['offline']
    require(set(view) == {'offline', 'rows'} and view['offline'] == target)
    rows = _validate_projection(view['rows'], target)
    elapsed, upper, lag = [], [], []
    for eid in sorted(ids):
        stamp = bound = delta = None
        if eid in rows:
            row = rows[eid]
            stored, = [e for e in observations[eid] if e['type'] == 'stored']
            require(all(row[k] == stored[k] for k in ('mono_session', 'logical_message_id', 'direction')))
            delta = row['ui_source_mono_ms'] - stored['stored_mono_ms']
            require(delta >= 0 and mono.valid_time(stored['stored_mono_ms']))
            stamp = row['ui_source_ms'] - offsets[target] - outage['online_ms']
            if clocks:
                try:
                    _, end = mono.interval(clocks, row['mono_session'], row['ui_source_mono_ms'])
                    bound = end - outage['online_mono_ms']
                except ValueError:
                    pass
        elapsed.append(stamp)
        upper.append(bound)
        lag.append(delta)
    return dict(rendered=False, from_restore_ms=distribution(elapsed),
                monotonic_upper_ms=distribution(upper), from_store_mono_ms=distribution(lag))


def projection_order(samples, sent, stored, projected, rendered, page_size):
    """Correlate a missing list observation with out-of-order arrival.

    Use only strict comparisons within a single sender / receiver clock.
    Send order is a proxy for creation order, never proof of a UI event.
    Older history and the moment the UI reads a page are not estimated.
    """
    require(type(page_size) is int and page_size > 0 and len(samples) == 100)
    keys = set(samples)
    require(set(sent) == set(stored) == keys and projected <= keys and rendered <= keys)
    require(all(mono.valid_time(stamp) for stamp in (*sent.values(), *stored.values())))
    require(len(set(sent.values())) == len(sent))
    newest = set(sorted(keys, key=sent.get, reverse=True)[:page_size])
    counts = [sum(sent[other] > sent[key] and stored[other] < stored[key] for other in keys)
              for key in keys - projected]
    return dict(page_size=page_size, basis='sender_click_and_receiver_store_monotonic',
                projected=len(projected), rendered=len(rendered), rendered_without_projection=len(rendered-projected),
                latest_projected=len(newest & projected), latest_count=len(newest),
                missing=len(counts), missing_with_at_least_one_newer_page=sum(v >= page_size for v in counts),
                minimum_newer_already_stored=min(counts, default=None),
                maximum_newer_already_stored=max(counts, default=None))


def _page_observations(events, sent, target, view, samples):
    def collect():
        sender = {k: v['click_mono_ms'] for k, v in sent.items()}
        arrivals = [row for row in events[target] if row['type'] == 'stored' and row.get('text') in samples]
        require(len(arrivals) == len(sender) == 100)
        for group in (sent.values(), arrivals):
            session, = {e['mono_session'] for e in group}
            require(re.fullmatch('[0-9a-f]{32}', session))
        by_id = {e['envelope_id']: e['text'] for e in arrivals}
        stored = {e['text']: e['stored_mono_ms'] for e in arrivals}
        projected = {by_id[e['envelope_id']] for e in view['rows'] if e['envelope_id'] in by_id}
        rendered = {e['text'] for e in events[target] if e['type'] == 'visible' and e.get('text') in samples}
        # Android's ordinary initial single-chat page. This does not claim
        # that a burst did or did not expand the active list beyond this.
        return projection_order(samples, sender, stored, projected, rendered, 50)
    try:
        return collect()
    except ERRORS:
        # An older build may omit click_mono_ms. Keep the valid projection
        # evidence but do not infer ordering from the controller file order.
        return None


def _analyze(batch):
    hashes = {}

    def read(name):
        path = source(batch, name)
        require(path == batch/name)
        raw = path.read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
        return raw if name == 'n3-rejects.jsonl' else loads(raw)

    plan, outage = read('plan.json'), read('outage.json')
    samples, offline = plan['samples'], outage['offline']
    before, snapshot, after = (read(name+'.json') for name in ('before', 'pending', 'after'))
    pending, ids, sender = _pending(before, snapshot, samples, offline)
    require(before['baseline_sha256'] is None and snapshot['baseline_sha256'] == hashes['before.json'])
    builds = archive.build_hashes(plan)
    require(builds['envelope_ffi.dll'] == before['native_sha256'])
    apk = archive.hash_value(plan['apk_sha256'])
    current = archive.delta(before, after, before['replicas']['S1']['inventory'], hashes['before.json'], 300)
    require(after['added'] == snapshot['added'] and not after['removed'] and not after['changed'])
    require(after['replicas']['S1']['applied_index'] >= snapshot['replicas']['S1']['applied_index'])
    added = {eid: current[eid] for eid in after['added']}
    # The row fingerprint includes the outcome, signatures and version.
    # A pending -> delivered transition must change it. The stable binding
    # itself is checked separately on both replicas before and after resume.
    # Historical batches without this additional digest remain identifiable.
    digests = [node.get('binding_set_sha256') for audit in (snapshot, after)
               for node in audit['replicas'].values()]
    have_bindings = any(digest is not None for digest in digests)
    if have_bindings:
        require(len({archive.hash_value(digest) for digest in digests}) == 1)
    for eid, item in added.items():
        old = snapshot['replicas']['S1']['inventory'][eid]
        require(all(item[k] == old[k] for k in ('sender', 'recipient')))
        if eid in ids:
            require(item['state'] == 'delivered' and item['verified_delivered']
                    and item['sha256'] != old['sha256'])
        else:
            require(item == old)

    require(all(mono.valid_time(outage[k]) for k in ('offline_ms', 'online_ms', 'offline_mono_ms',
                'online_mono_ms', 'pending_checked_ms', 'elapsed_ms', 'denied')))
    require(all(mono.valid_time(x['observed_at_ms']) for x in (before, snapshot, after)))
    require(before['observed_at_ms'] <= outage['offline_ms'] <= snapshot['observed_at_ms'] <=
            outage['pending_checked_ms'] <= outage['online_ms'] <= after['observed_at_ms'])
    elapsed = outage['online_mono_ms'] - outage['offline_mono_ms']
    require(elapsed >= 0 and abs(outage['elapsed_ms'] - elapsed) <= 1)
    relay = _relay(batch, read, outage, pending)
    offsets = {d: clock['offset'] for d, clock in archive.clock_data(read('clocks.json'), ALL).items()}
    events = read('events.json')
    sent, observations = _events(events, samples, added, ids, sender, offline, offsets, outage)
    report = summarize(events, samples, after, offsets)
    report.update(events_sha256=hashes['events.json'], replica_audit_sha256=hashes['after.json'])
    require(archive.equal(report, read('report.json')))
    by_target = {}
    for device in ALL:
        if device == sender:
            continue
        values = defaultdict(list)
        duplicated = unverified = invalid_order = 0
        rows = []
        for row in report['rows']:
            e = sent[row['sample']]
            item, = [d for d in row['deliveries'] if d['target'] == device]
            eid, = [k for k in e['envelope_ids'].values() if added[k]['recipient'] == device]
            records = observations[eid]
            duplicate = len({r['type'] for r in records}) != len(records)
            duplicated += int(duplicate)
            unverified += int(not item['verified'])
            rows.append([] if duplicate else records)
            # Reverse only the click baseline. Use the same original clock
            # offsets and event stamps as the wall-clock report.
            shift = e['click_ms'] - offsets[sender] - outage['online_ms'] if device == offline else 0
            for field in FIELDS:
                values[field].append(item[field] + shift if field in item else None)
            if 'stored_ms' in item:
                invalid_order += int(any(item[k] < item['stored_ms'] for k in FIELDS[1:] if k in item))
        by_target[device] = dict(verified=100-unverified, duplicates=duplicated, invalid_order=invalid_order,
                                 **{k: distribution(values[k]) for k in FIELDS})
        if device == offline:
            stores = values['stored_ms']
            recovery = dict(within_10s=sum(v is not None and 0 <= v <= 10000 for v in stores),
                            before_restore=sum(v is not None and v < 0 for v in stores),
                            last_store_ms=max(stores) if all(mono.valid_time(v) for v in stores) else None)
            monotonic = _monotonic(batch, read, outage, rows)
            if device in archive.PHONES:
                by_target[device]['sync_phases'] = phone_recovery_phases(rows, outage['online_ms'], offsets[device])
            if (batch/'ui-source.json').is_file():
                probe_set = _probes(batch, read, offline) if monotonic['probes'] else []
                view = read('ui-source.json')
                by_target[device]['list_projection'] = _projection(
                    view, outage, ids, observations, offsets, probe_set)
                by_target[device]['page_observations'] = _page_observations(
                    events, sent, device, view, samples)
    return dict(formal_case_passed=False, timing='approximate_wall_clock_ms', offline=offline,
                source=sender, samples=len(samples), verified=report['verified'], windows=plan['build'],
                build_hashes=builds, android=apk, elapsed_ms=elapsed, denied=outage['denied'],
                duration_sufficient=min(elapsed, outage['elapsed_ms']) >= 1_800_000,
                pending=pending, relay=relay, recovery=recovery, monotonic=monotonic, by_target=by_target,
                binding_digest_matched=True if have_bindings else None,
                feedback_ms=distribution([r['feedback_ms'] for r in report['rows']]),
                queue_ms=distribution([r['queue_ms'] for r in report['rows']]),
                original_click_issues=Counter(i[2] for i in report['issues']),
                driver_failure=(batch/'failure.json').exists(), input_sha256=hashes)


def analyze(batch):
    try:
        return _analyze(local(Path(batch)))
    except ERRORS:
        raise ValueError('inconsistent offline evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch))
    except ERRORS:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
