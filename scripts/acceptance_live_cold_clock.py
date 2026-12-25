"""Bound automatic Android cold-start stores using the first online clock group.

Read-only diagnostic. The controller launches both apps, observes automatic
recovery, then opens the chats and probes before the first new message.
Never substitute wall clocks, ACKs or later probes for missing timestamps.
"""
import argparse
from collections import defaultdict
import hashlib
from pathlib import Path

if __package__:
    from . import acceptance_live_archive as archive, acceptance_live_monotonic as timeline
    from .acceptance_evidence import loads, write_new
    from .acceptance_latency import BACKLOG_MAX_MS, SAMPLES
    from .acceptance_live_report import distribution
    from .acceptance_live_stalls import local, require, source
else:
    import acceptance_live_archive as archive
    import acceptance_live_monotonic as timeline
    from acceptance_evidence import loads, write_new
    from acceptance_latency import BACKLOG_MAX_MS, SAMPLES
    from acceptance_live_report import distribution
    from acceptance_live_stalls import local, require, source


ERRORS = (AttributeError, IndexError, KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError)


def _device(expected, rows, start, probe, wrong_device):
    """One committed event per expected envelope. Other event types may
    corroborate the stamp, but cannot fill in a missing store observation."""
    stored, matching = defaultdict(list), defaultdict(list)
    for row in rows:
        eid = row.get('envelope_id')
        if eid in expected:
            matching[eid].append(row)
            if row['type'] == 'stored':
                stored[eid].append(row)
    duplicates = sum(len(group)-1 for group in stored.values())
    issues = set()
    if len(expected) != SAMPLES:
        issues.add('pending_count')
    if wrong_device:
        issues.add('foreign_delivery')
    if len(stored) != len(expected):
        issues.add('missing_store')
    if duplicates:
        issues.add('duplicate_store')
    if start is None:
        issues.add('missing_host_mono_ms')
    if probe is None:
        issues.add('missing_probe')
    lows, highs = [], []
    if probe and start is not None:
        for eid, group in stored.items():
            if len(group) != 1:
                continue
            records = matching[eid]
            if any(r.get('mono_session') != probe['mono_session'] for r in records):
                issues.add('wrong_session')
                continue
            stamp = group[0].get('stored_mono_ms')
            if not timeline.valid_time(stamp) or any(
                    not timeline.valid_time(r.get('stored_mono_ms')) or r['stored_mono_ms'] != stamp
                    for r in records):
                issues.add('invalid_store_timestamp')
                continue
            if stamp > probe['device_ms'] or any(
                    not timeline.valid_time(t) or not stamp <= t <= probe['device_ms']
                    for r in records for t in (r.get('ack_mono_ms'), r.get('visible_mono_ms')) if t is not None):
                issues.add('event_order')
                continue
            try:
                low, high = timeline.interval([probe], group[0]['mono_session'], stamp)
            except ValueError:
                issues.add('stale_probe')
                continue
            # The launch instant was rounded down. The real launch could
            # be up to one millisecond later, which only lowers the minimum.
            low, high = low-start-1, high-start
            if low < 0:
                issues.add('launch_order')
                continue
            lows.append(low)
            highs.append(high)
    complete = not issues and len(highs) == SAMPLES
    last = max(highs) if complete else None
    if last is not None and last > BACKLOG_MAX_MS:
        issues.add('last_store_upper')
    missing = [None] * (max(SAMPLES, len(expected))-len(highs))
    return dict(complete=complete, issues=sorted(issues), pending=len(expected), stored=len(stored),
                missing_stores=len(expected)-len(stored), duplicate_stores=duplicates,
                probe_rtt_ms=probe['host_receive_ms']-probe['host_send_ms'] if probe else None,
                lower=distribution(lows+missing), upper=distribution(highs+missing),
                within_10s=sum(v <= BACKLOG_MAX_MS for v in highs), last_store_upper_ms=last)


def summarize(before, events, launches, probes):
    """Analyze an already checked pre-launch audit and the two phones' events.

    launches maps phone roles to launch records. probes is the entire four-
    device mono-probe-0000 group, or None for a missing group. complete means
    evidence coverage, not speed: a measured late store still has a bound.
    """
    phones = archive.PHONES
    require(set(events) == set(phones) and set(launches) == set(phones))
    require(before['aligned'] is True)
    inventory = before['replicas']['S1']['inventory']
    require(inventory == before['replicas']['S2']['inventory'])
    ids = {d: set() for d in phones}
    for eid, row in inventory.items():
        if row['state'] == 'pending':
            require(row['recipient'] in phones and row['verified_delivered'] is False)
            ids[row['recipient']].add(eid)
        else:
            require(row['state'] == 'delivered' and row['verified_delivered'] is True)
    starts = {d: launches[d].get('host_mono_ms') for d in phones}
    for d, value in starts.items():
        require(isinstance(events[d], list) and (value is None or timeline.valid_time(value)))
    if probes is not None:
        timeline.validate_group(probes, None)
        latest = max((v for v in starts.values() if v is not None), default=None)
        require(latest is None or all(p['host_send_ms'] >= latest for p in probes.values()))
    devices = {}
    for d in phones:
        wrong = any(e.get('envelope_id') in ids[d] for other in phones if d != other for e in events[other])
        devices[d] = _device(ids[d], events[d], starts[d], probes[d] if probes else None, wrong)
    return dict(formal_case_passed=False, timing='cold_start_monotonic_ms', devices=devices,
                complete=all(v['complete'] for v in devices.values()),
                issues=[d+'/'+issue for d in phones for issue in devices[d]['issues']])


def analyze(batch):
    """Hash exactly the bytes analyzed. Keep historic missing clocks explicit."""
    hashes = {}
    try:
        batch = local(Path(batch))

        def read(name):
            path = source(batch, name)
            require(path == batch/name)
            raw = path.read_bytes()
            hashes[name] = hashlib.sha256(raw).hexdigest()
            return loads(raw)

        before = read('before.json')
        inventory = archive.audit_inventory(before)
        baseline = read('pending-baseline.json')
        require(baseline['per_phone'] == SAMPLES and
                baseline['envelope_set_sha256'] == archive.pending_sets(inventory))
        launches = {d: read(d+'-launch.json') if (batch/(d+'-launch.json')).is_file() else {}
                    for d in archive.PHONES}
        first = 'mono-probe-0000.json'
        probes = read(first) if (batch/first).is_file() else None
        result = summarize(before, read('recovery-events.json'), launches, probes)
        if probes is not None and (batch/'events.json').is_file():
            # The first online probe must precede this batch's sends. Ignore
            # historical events retained across earlier process launches.
            samples = read('plan.json')['samples']
            events = read('events.json')
            for d, clock in probes.items():
                for row in events[d]:
                    if row['type'] == 'send' and row.get('text') in samples:
                        require(samples[row['text']] == d and row['mono_session'] == clock['mono_session']
                                and timeline.valid_time(row['click_mono_ms'])
                                and row['click_mono_ms'] >= clock['device_ms'])
        result['input_sha256'] = hashes
        return result
    except ERRORS:
        raise ValueError('inconsistent cold clock evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        out = local(args.out)
        require(not out.is_relative_to(local(args.batch)))
        result = analyze(args.batch)
        write_new(out, result)
        return int(bool(result['issues']))
    except ERRORS:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
