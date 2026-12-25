"""Parallel timing evidence for offscreen runs, kept separate from the formal plan."""
import argparse
from collections import Counter
from pathlib import Path
import re
import time

if __package__:
    from .acceptance_evidence import read, sha, write_new
    from .acceptance_latency import DEVICES, MAX_PROBE_AGE_MS, bounds, check_probes
    from .acceptance_live_report import distribution
    from .acceptance_live_stalls import local, source, require
else:
    from acceptance_evidence import read, sha, write_new
    from acceptance_latency import DEVICES, MAX_PROBE_AGE_MS, bounds, check_probes
    from acceptance_live_report import distribution
    from acceptance_live_stalls import local, source, require


def valid_time(value):
    return type(value) is int and value >= 0


def probe(request):
    start = time.monotonic_ns()
    reply = request()
    end = time.monotonic_ns()
    session, stamp = reply.get('mono_session'), reply.get('mono_ms')
    require(isinstance(session, str) and re.fullmatch('[0-9a-f]{32}', session))
    require(valid_time(stamp) and end >= start)
    return dict(mono_session=session, host_send_ms=start//1_000_000, device_ms=stamp,
                host_receive_ms=(end+999_999)//1_000_000)


def validate_group(group, prior):
    require(set(group) == set(DEVICES))
    for device, clock in group.items():
        require(set(clock) == {'mono_session', 'host_send_ms', 'host_receive_ms', 'device_ms'})
        require(isinstance(clock['mono_session'], str) and re.fullmatch('[0-9a-f]{32}', clock['mono_session']))
        require(all(valid_time(clock[k]) for k in ('host_send_ms', 'host_receive_ms', 'device_ms')))
        require(clock['host_receive_ms'] >= clock['host_send_ms'])
        if prior:
            earlier = prior[device]
            if (clock['mono_session'] != earlier['mono_session'] or
                    clock['device_ms'] < earlier['device_ms'] or
                    clock['host_send_ms'] < earlier['host_receive_ms']):
                raise ValueError('clock session changed')


def interval(clocks, session, stamp):
    if not valid_time(stamp) or session != clocks[0]['mono_session']:
        raise ValueError('missing or foreign monotonic timestamp')
    # Choose a single probe deterministically by uncertainty, without looking
    # at the latency or treating half the round trip as a one-way delay.
    candidates = [bounds(c, stamp) for c in clocks if abs(stamp-c['device_ms']) <= MAX_PROBE_AGE_MS]
    if not candidates:
        raise ValueError('stale monotonic timestamp')
    low, high = min(candidates, key=lambda pair: pair[1] - pair[0])
    return low-1, high+1  # allow for truncated device milliseconds


def destinations(sender, envelope_ids, inventory):
    # Device keys on the live wire are opaque. Resolve their envelope values
    # through the aligned, verified receipts, never by map iteration order.
    require(isinstance(envelope_ids, dict) and len(envelope_ids) == 3)
    result = {}
    for envelope in envelope_ids.values():
        entry = inventory[envelope]
        recipient = entry['recipient']
        require(entry['sender'] == sender and entry['verified_delivered'] is True
                and entry['state'] == 'delivered' and recipient not in result)
        result[recipient] = envelope
    require(set(result) == set(DEVICES)-{sender})
    return result


def split_sample(source_device, marker, events, probes, inventory):
    sends = [e for e in events[source_device] if e['type'] == 'send' and e.get('text') == marker]
    require(len(sends) == 1)
    sent = sends[0]
    click, feedback, queued = (sent.get(k+'_mono_ms') for k in ('click', 'feedback', 'queued'))
    require(all(valid_time(t) for t in (click, feedback, queued)) and min(feedback, queued) >= click)
    start = interval(probes[source_device], sent.get('mono_session'), click)
    queue = interval(probes[source_device], sent.get('mono_session'), queued)
    targets = destinations(source_device, sent['envelope_ids'], inventory)
    require(sent.get('logical_message_id'))
    max_upper, max_lower, uncertain = 0, 0, 0
    for device, envelope in targets.items():
        rows = [e for e in events[device] if e.get('text') == marker or e.get('envelope_id') == envelope]
        direction = 'outgoing' if device[0] == source_device[0] else 'incoming'
        session = probes[device][0]['mono_session']
        require(rows and max(Counter(e['type'] for e in rows).values()) == 1)
        require(all(e.get('envelope_id') == envelope and e.get('direction') == direction
                    and e.get('logical_message_id') == sent['logical_message_id']
                    and e.get('text') == marker and e.get('mono_session') == session for e in rows))
        stamps = []
        for key in ('stored_mono_ms', 'visible_mono_ms', 'ack_mono_ms'):
            values = {e[key] for e in rows if e.get(key) is not None}
            require(len(values) == 1 and valid_time(next(iter(values))))
            stamps.append(values.pop())
        stored, visible, ack = stamps
        require(stored <= min(visible, ack))
        written = interval(probes[device], session, stored)
        shown = interval(probes[device], session, visible)
        interval(probes[device], session, ack)
        require(written[1] >= queue[0] and shown[1] >= start[0])
        uncertain += int(written[0] < queue[1])
        max_upper = max(max_upper, shown[1]-start[0])
        max_lower = max(max_lower, shown[0]-start[1])
    return dict(feedback=feedback-click, queue=queued-click, lower=max_lower, upper=max_upper,
                ambiguous_order=uncertain)


def source_summary(rows, clocks):
    # The first attempt must stay first even when no usable timing survives.
    return dict(samples=len(rows),
                first=rows[0] if rows and rows[0] else None,
                over_1s_upper=sum(r.get('upper', 0) > 1000 for r in rows),
                over_1s_lower=sum(r.get('lower', 0) > 1000 for r in rows),
                probe_rtt=distribution([p['host_receive_ms']-p['host_send_ms'] for p in clocks]),
                ambiguous_order=sum(r.get('ambiguous_order', 0) for r in rows),
                **{k: distribution([r.get(k) for r in rows]) for k in ('feedback', 'queue', 'lower', 'upper')})


def analyze(batch):
    batch = local(batch)
    files = {}

    def load(name):
        path = source(batch, name + '.json')
        files[name] = sha(path)
        return read(path)

    probes = {d: [] for d in DEVICES}
    prior = None
    for i, path in enumerate(sorted(batch.glob('mono-probe-*.json'))):
        require(path.stem == f'mono-probe-{i:04}')
        group = load(path.stem)
        validate_group(group, prior)
        for d in DEVICES:
            probes[d].append(group[d])
        prior = group
    require(prior is not None)
    check_probes({(d, i): p for d in DEVICES for i, p in enumerate(probes[d])})
    plan, events, report = load('plan')['samples'], load('events'), load('report')
    after = load('after')
    inventory = after['replicas']['S1']['inventory']
    require(report['replica_audit_sha256'] == files['after'] and after['aligned'] is True
            and inventory == after['replicas']['S2']['inventory'])
    added = {eid: inventory[eid] for eid in after['added']}
    require(report['events_sha256'] == files['events'] and set(events) == set(DEVICES))
    require(plan and set(plan.values()) == set(DEVICES) and len(plan) == report['samples'])
    results = {d: [] for d in DEVICES}
    invalid = []
    for index, (marker, device) in enumerate(plan.items()):
        try:
            result = split_sample(device, marker, events, probes, added)
        except (KeyError, TypeError, ValueError):
            invalid.append(index)
            result = {}
        results[device].append(result)
    by_source = {}
    for device, rows in results.items():
        by_source[device] = source_summary(rows, probes[device])
    return dict(formal_case_passed=False, timing='monotonic_ms_offscreen', by_source=by_source,
                invalid_indices=invalid, input_sha256=files)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    require(not local(args.out).is_relative_to(local(args.batch)))
    output = analyze(args.batch)
    write_new(args.out, output)
    if output['invalid_indices'] or any(v['ambiguous_order'] for v in output['by_source'].values()):
        raise SystemExit('Incomplete or ambiguous monotonic evidence')
