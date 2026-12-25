"""Plan and evaluate four-client latency runs from offline, redacted JSONL.

No device access. Performance evidence does not verify signatures or approve
the product. See docs/acceptance-latency.md for the collector contract.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys

if __package__:
    from .acceptance_evidence import loads, write_new
else:
    from acceptance_evidence import loads, write_new


DEVICES = ('U-A', 'U-W', 'V-A', 'V-W')
P95_MS = {'N1': 1000, 'N2': 3000}
LOCAL_MAX_MS = 100
BACKLOG_MAX_MS = 10_000
OFFLINE_MIN_MS = 30 * 60_000
SAMPLES = 100
MAX_PROBE_AGE_MS = 60_000
TOKEN = re.compile(r'[a-zA-Z0-9_.:-]{1,160}')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def make_plan(run_id, *, stage1=False):
    if not isinstance(run_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', run_id):
        raise ValueError('invalid run id')
    batches = []
    networks = ('N1', 'N3') if stage1 else ('N1', 'N2', 'N3')
    for network in networks:
        for source in DEVICES:
            key = f'{network}-{source}'
            targets = {d: 'outgoing' if d[0] == source[0] else 'incoming'
                       for d in DEVICES if d != source}
            offline = next(d for d in targets if d[0] != source[0] and d[-1] != source[-1])
            samples = {}
            for i in range(1, SAMPLES + 1):
                marker = f'{run_id}-{key}-{i:04d}'
                samples[marker] = digest(marker.encode('ascii'))
            batches.append(dict(batch_id=key, source=source, network=network, targets=targets,
                                offline=offline if network == 'N3' else None, samples=samples))
    plan = dict(schema_version=1, run_id=run_id, batches=batches,
                p95_ms={n: P95_MS[n] for n in networks if n in P95_MS},
                local_max_ms=LOCAL_MAX_MS, backlog_max_ms=BACKLOG_MAX_MS,
                offline_min_ms=OFFLINE_MIN_MS, max_probe_age_ms=MAX_PROBE_AGE_MS)
    if stage1:
        plan.update(stage=1, deferred_networks=['N2'])
    return plan


SHARED = 'sample_id clock_id logical_message_id body_sha256 visible_count foreground '
FIELDS = {
    'clock': 'clock_id host_send_ms device_ms host_receive_ms',
    'reconnect': 'batch_id offline_ms online_ms pending_envelope_ids',
    'send': SHARED + 'envelope_ids click_ms feedback_ms queued_ms',
    'receive': SHARED + 'envelope_id direction sync stored_ms visible_ms ack_ms',
    'failure': 'sample_id',
    'timeout': 'sample_id',
}


def token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value)


def validate(event, run_id):
    if not isinstance(event, dict) or event.get('run_id') != run_id or event.get('device') not in DEVICES:
        raise ValueError('missing or foreign run/device')
    kind = event.get('type')
    if not isinstance(kind, str) or kind not in FIELDS:
        raise ValueError('unknown event type')
    if set(event) != {'run_id', 'type', 'device', *FIELDS[kind].split()}:
        raise ValueError(f'incomplete or unexpected fields in {kind}')
    for name, value in event.items():
        if name.endswith('_ms') or name == 'visible_count':
            if type(value) is not int or not 0 <= value < 2**63:
                raise ValueError(f'invalid {name}')
        elif name == 'envelope_ids':
            if (not isinstance(value, dict) or set(value) != set(DEVICES) - {event['device']}
                    or not all(token(x) for x in value.values())):
                raise ValueError('invalid envelope map')
        elif name == 'pending_envelope_ids':
            if not isinstance(value, list) or not all(token(x) for x in value):
                raise ValueError('invalid backlog')
        elif name == 'foreground':
            if type(value) is not bool:
                raise ValueError('expected foreground boolean')
        elif not token(value):
            raise ValueError(f'invalid {name}')
    if kind == 'clock' and event['host_send_ms'] > event['host_receive_ms']:
        raise ValueError('reversed controller probe')


def bounds(clock, timestamp):
    """Conservative controller-time interval. Do not assume symmetric links."""
    delta = timestamp - clock['device_ms']
    if abs(delta) > MAX_PROBE_AGE_MS:
        raise ValueError('stale_probe')
    # Allow 100 ppm relative drift, rounded outwards to whole milliseconds.
    drift = (abs(delta) + 9999) // 10_000
    return clock['host_send_ms'] + delta - drift, clock['host_receive_ms'] + delta + drift


def check_probes(clocks):
    """Require a single plausible monotonic timeline per client across probes."""
    for device in DEVICES:
        low = high = previous = None
        for c in sorted((c for (d, _), c in clocks.items() if d == device),
                        key=lambda c: c['device_ms']):
            stamp = c['device_ms']
            left, right = c['host_send_ms'] - stamp, c['host_receive_ms'] - stamp
            if previous is not None:
                drift = (stamp - previous + 9999) // 10_000
                left, right = max(left, low - drift), min(right, high + drift)
                if left > right:
                    raise ValueError('inconsistent monotonic clock probes')
            previous, low, high = stamp, left, right


def stats(values):
    """Missing/failed observations occupy the slowest ranks, including max."""
    measured = sorted(x for x in values if x is not None)

    def percentile(p):
        rank = (len(values) * p + 99) // 100
        return measured[rank - 1] if 0 < rank <= len(measured) else None

    return dict(planned=len(values), measured=len(measured), failed=len(values) - len(measured),
                p50=percentile(50), p95=percentile(95), max=percentile(100))


def evaluate(plan, events, *, stage1=False):
    # The caller selects the scope independently of the plan under review.
    if not isinstance(plan, dict) or (
            json.dumps(make_plan(plan.get('run_id'), stage1=stage1), sort_keys=True) !=
            json.dumps(plan, sort_keys=True)):
        raise ValueError('plan differs from the required four-client manifest')
    samples = {s: b for b in plan['batches'] for s in b['samples']}
    offline = {b['batch_id']: b['offline'] for b in plan['batches'] if b['offline']}
    clocks, recoveries, observations = {}, {}, {}
    logical_ids, envelope_ids = Counter(), Counter()
    errors, counts = [], Counter()
    failed = set()

    for event in events:
        validate(event, plan['run_id'])
        device, kind = event['device'], event['type']
        counts[kind] += 1
        if kind == 'clock':
            key = (device, event['clock_id'])
            if key in clocks:
                raise ValueError('duplicate clock probe')
            clocks[key] = event
        elif kind == 'reconnect':
            key = event['batch_id']
            if offline.get(key) != device or key in recoveries:
                raise ValueError('unexpected or duplicate reconnection')
            recoveries[key] = event
        else:
            marker = event['sample_id']
            batch = samples.get(marker)
            if batch is None:
                raise ValueError('unexpected sample')
            key = (marker, device)
            expected = 'send' if batch['source'] == device else 'receive'
            if kind in ('timeout', 'failure') or kind != expected or key in observations:
                failed.add(key)
                reason = kind if kind in ('timeout', 'failure') else 'duplicate_or_misrouted'
                errors.append(dict(sample_id=marker, device=device, reason=reason))
            else:
                observations[key] = event
                if kind == 'send':
                    logical_ids[event['logical_message_id']] += 1
                    envelope_ids.update(event['envelope_ids'].values())

    check_probes(clocks)

    def fetch(marker, device, expected_hash):
        key = marker, device
        if key in failed:
            raise ValueError('invalid_observation')
        if key not in observations:
            raise ValueError('missing')
        event = observations[key]
        if event['body_sha256'] != expected_hash or event['visible_count'] != 1:
            raise ValueError('body_or_count')
        if not event['foreground']:
            raise ValueError('background')
        clock = clocks.get((device, event['clock_id']))
        if clock is None:
            raise ValueError('missing_probe')
        return event, clock

    reports = []
    for batch in plan['batches']:
        source, network, name = batch['source'], batch['network'], batch['batch_id']
        recovery = recoveries.get(name)
        if batch['offline'] and (not recovery or
                                 recovery['online_ms'] - recovery['offline_ms'] < OFFLINE_MIN_MS):
            errors.append(dict(batch_id=name, reason='missing_or_short_outage'))
            recovery = None
        if recovery:
            queued_ids = [observations[s, source]['envelope_ids'][batch['offline']]
                          for s in batch['samples'] if (s, source) in observations]
            if Counter(queued_ids) != Counter(recovery['pending_envelope_ids']):
                errors.append(dict(batch_id=name, reason='backlog_mismatch'))
                recovery = None
        feedback, slowest = [], []
        outliers = []
        timings = {d: defaultdict(list) for d in batch['targets']}
        for marker, sha in batch['samples'].items():
            try:
                sent, clock = fetch(marker, source, sha)
                click, queued = sent['click_ms'], sent['queued_ms']
                if click > min(queued, sent['feedback_ms']):
                    raise ValueError('send_order')
                if (logical_ids[sent['logical_message_id']] != 1 or
                        any(envelope_ids[x] != 1 for x in sent['envelope_ids'].values())):
                    raise ValueError('reused_id')
                start = bounds(clock, click)
                queue = bounds(clock, queued)
                if batch['offline'] and (not recovery or start[0] < recovery['offline_ms']
                                         or queue[1] >= recovery['online_ms']):
                    raise ValueError('not_queued_during_outage')
                feedback.append(sent['feedback_ms'] - click)
                if feedback[-1] > LOCAL_MAX_MS:
                    outliers.append(dict(sample_id=marker, device=source, feedback_ms=feedback[-1]))
            except ValueError as exc:
                errors.append(dict(sample_id=marker, device=source, reason=str(exc)))
                feedback.append(None)
                sent = None
            durations = []
            for device, direction in batch['targets'].items():
                metrics = timings[device]
                try:
                    received, clock = fetch(marker, device, sha)
                    if not sent:
                        raise ValueError('invalid_source')
                    if (received['logical_message_id'] != sent['logical_message_id']
                            or received['envelope_id'] != sent['envelope_ids'][device]
                            or received['direction'] != direction):
                        raise ValueError('misrouted')
                    if received['sync'] != 'auto':
                        raise ValueError('forced_sync')
                    stored = received['stored_ms']
                    if stored > min(received['visible_ms'], received['ack_ms']):
                        raise ValueError('receive_order')
                    base = start[0]
                    db = bounds(clock, stored)
                    if db[0] < queue[1]:
                        raise ValueError('unproven_order_or_clock_skew')
                    if device == batch['offline']:
                        base = recovery['online_ms']
                        if db[0] < base:
                            raise ValueError('received_before_reconnect')
                    view = bounds(clock, received['visible_ms'])
                    ack = bounds(clock, received['ack_ms'])
                    result = (db[1] - base, view[1] - base, ack[1] - base)
                    if ((network in P95_MS and result[1] > P95_MS[network])
                            or (device == batch['offline'] and result[0] > BACKLOG_MAX_MS)):
                        outliers.append(dict(sample_id=marker, device=device,
                                             stored_ms=result[0], visible_ms=result[1]))
                except ValueError as exc:
                    errors.append(dict(sample_id=marker, device=device, reason=str(exc)))
                    result = (None, None, None)
                for field, value in zip(('stored_ms', 'visible_ms', 'ack_ms'), result):
                    metrics[field].append(value)
                durations.append(result[1])
            slowest.append(max(durations) if None not in durations else None)

        targets = {d: {key: stats(v) for key, v in ms.items()} for d, ms in timings.items()}
        local = stats(feedback)
        if local['max'] is not None and local['max'] > LOCAL_MAX_MS:
            errors.append(dict(batch_id=name, reason='local_feedback_limit'))
        report = dict(batch_id=name, feedback_ms=local, targets=targets, outliers=outliers)
        if batch['offline']:
            # Each offline target has a single outage. All 100 must be stored.
            total = targets[batch['offline']]['stored_ms']['max']
            report.update(offline=batch['offline'], recovery_ms=total)
            if total is not None and total > BACKLOG_MAX_MS:
                errors.append(dict(batch_id=name, reason='recovery_limit'))
        else:
            report['slowest_visible_ms'] = all_visible = stats(slowest)
            if all_visible['p95'] is not None and all_visible['p95'] > P95_MS[network]:
                errors.append(dict(batch_id=name, reason='visible_p95_limit'))
        reports.append(report)
    valid = sum(r['feedback_ms']['measured'] for r in reports)
    deliveries = sum(t['visible_ms']['measured'] for r in reports for t in r['targets'].values())
    summary = dict(planned_sends=len(samples), measured_sends=valid,
                   planned_deliveries=len(samples) * 3, measured_deliveries=deliveries,
                   timeouts=counts['timeout'], failures=counts['failure'], issues=len(errors))
    result = dict(schema_version=1, run_id=plan['run_id'], latency_passed=not errors,
                  formal_case_passed=False, summary=summary, batches=reports, issues=errors)
    if stage1:
        result.update(stage=1, deferred_networks=plan['deferred_networks'])
    return result


def collect(paths, hashes):
    for path in paths:
        raw = path.read_bytes()
        hashes.append(digest(raw))
        for number, text in enumerate(raw.decode('utf-8-sig').splitlines(), 1):
            if text.strip():
                try:
                    yield loads(text)
                except ValueError:
                    raise ValueError(f'invalid JSONL in input {len(hashes)}, line {number}') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest='action', required=True)
    generate = cmds.add_parser('plan')
    generate.add_argument('--run-id', required=True)
    generate.add_argument('--out', type=Path, required=True)
    check = cmds.add_parser('evaluate')
    check.add_argument('--plan', type=Path, required=True)
    check.add_argument('--events', action='append', type=Path, required=True)
    check.add_argument('--out', type=Path, required=True)
    for command in (generate, check):
        command.add_argument('--stage1', action='store_true', help='use the current N1 and N3 scope only')
    args = parser.parse_args(argv)
    try:
        if args.action == 'plan':
            write_new(args.out, make_plan(args.run_id, stage1=args.stage1))
            return 0
        hashes = []
        raw_plan = args.plan.read_bytes()
        report = evaluate(loads(raw_plan.decode('utf-8-sig')), collect(args.events, hashes),
                          stage1=args.stage1)
        report.update(plan_sha256=digest(raw_plan), event_files_sha256=hashes)
        write_new(args.out, report)
        print(json.dumps(report['summary']))
        return 0 if report['latency_passed'] else 1
    except (OSError, ValueError) as exc:
        print(f'acceptance_latency: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
