"""Correlate local four-device LAN timings with etcd slow RPC intervals.

Read only report.json, events.json and etcd-{0,1,2}/stderr.log. Neither log
contents nor sample text, IDs or absolute times are included in the output.
The report uses wall-clock estimates. Coincidence does not prove causation.
"""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import statistics
import sys

if __package__:
    from .acceptance_evidence import loads, write_new
else:
    from acceptance_evidence import loads, write_new


DEVICES = {'U-A', 'U-W', 'V-A', 'V-W'}
LIMIT = 1000
FACTORS = {'ns': .000001, 'us': .001, 'µs': .001, 'μs': .001, 'ms': 1, 's': 1000,
           'm': 60_000, 'h': 3_600_000}
DURATION = re.compile(r'(\d+(?:\.\d+)?)(ns|us|µs|μs|ms|s|m|h)')


def require(value):
    if not value:
        raise ValueError('invalid diagnostic input')


def local(path):
    require(not str(path).startswith(('//', '\\\\')))
    resolved = path.resolve()
    require(not str(resolved).startswith(('//', '\\\\')))
    return resolved


def source(directory, name):
    path = local(directory / name)
    require(path.is_relative_to(directory) and path.is_file())
    return path


def duration_ms(text):
    """Go duration strings can contain multiple units, e.g. 1m2.01s."""
    require(isinstance(text, str) and text)
    pos, total = 0, 0
    while pos < len(text):
        piece = DURATION.match(text, pos)
        require(piece)
        total += float(piece[1]) * FACTORS[piece[2]]
        pos = piece.end()
    require(0 < total < float('inf'))
    return total


def read_samples(batch):
    report = loads(source(batch, 'report.json').read_bytes())
    raw = source(batch, 'events.json').read_bytes()
    require(hashlib.sha256(raw).hexdigest() == report['events_sha256'])
    events = loads(raw)
    require(report['timing'] == 'approximate_wall_clock_ms')
    require(report['rows'] and report['samples'] == len(report['rows']))
    offsets = report['offsets_ms']
    require(events and set(events) <= DEVICES and all(type(offsets[d]) is int for d in events))
    samples, clicks, seen = [], defaultdict(list), set()
    for device in events:
        for event in events[device]:
            if event.get('type') == 'send':
                clicks[device, event.get('text')].append(event.get('click_ms'))
    for index, row in enumerate(report['rows']):
        device, marker = row['source'], row['sample']
        require(device in DEVICES and isinstance(marker, str) and marker not in seen)
        seen.add(marker)
        # Only expose a numeric suffix and allowlisted role. Drop all run tags.
        suffix = re.search(r'-(\d{3,6})-' + re.escape(device) + r'$', marker, re.ASCII)
        item = dict(row_index=index, sequence=int(suffix[1]) if suffix else None, source=device,
                    visible_ms=None, targets_ms={})
        samples.append(item)
        timestamps = clicks[device, marker]
        if len(timestamps) != 1 or row.get('send_count') != 1 or type(timestamps[0]) is not int:
            continue
        item['click'] = timestamps[0] - offsets[device]
        for field in ('queue_ms', 'feedback_ms'):
            item[field] = row.get(field) if type(row.get(field)) is int else None
        targets = item['targets_ms']
        for d in row['deliveries']:
            target = d.get('target')
            require(target in DEVICES - {device} and target not in targets)
            value = d.get('visible_ms')
            targets[target] = value if type(value) is int and value >= 0 else None
        if len(targets) == 3 and None not in targets.values():
            item['slowest_target'] = max(targets, key=targets.get)
            item['visible_ms'] = max(targets.values())
    return samples


def read_rpc_logs(root, start, end):
    intervals, nodes = [], {}
    for n in range(3):
        name = f'etcd-{n}'
        stats = dict(slow_rpc_count=0, max_rpc_ms=None, heartbeat_warnings=0, invalid_lines=0)
        nodes[name] = stats
        with source(root, name + '/stderr.log').open('rb') as file:
            for line in file:
                try:
                    event = loads(line)
                    msg = event['msg']
                    if msg != 'request stats' and not msg.startswith('leader failed to send out heartbeat'):
                        # "apply request took too long" may refer to the same
                        # RPC. Never add those durations to the request stats.
                        continue
                    when = datetime.fromisoformat(event['ts'])
                    require(when.tzinfo)
                    t = when.timestamp() * 1000
                    if msg == 'request stats':
                        elapsed = duration_ms(event['time spent'])
                        if t > start and t - elapsed < end:
                            intervals.append((t - elapsed, t))
                            stats['slow_rpc_count'] += 1
                            stats['max_rpc_ms'] = max(stats['max_rpc_ms'] or 0, round(elapsed, 3))
                    elif start <= t < end:
                        stats['heartbeat_warnings'] += 1
                except (AttributeError, TypeError, ValueError, KeyError, OverflowError):
                    stats['invalid_lines'] += 1
    return sorted(intervals), nodes


def coverage(intervals, start, end):
    """Count overlapping RPCs and take the union of their clipped intervals."""
    count, total, previous = 0, 0, start
    for left, right in intervals:
        if left >= end:
            break
        if right <= start or end <= start:
            continue
        count += 1
        total += max(0, min(right, end) - max(previous, left))
        previous = max(previous, right)
    return count, round(total, 3)


def summarize(samples):
    complete = [s for s in samples if s['visible_ms'] is not None]
    slow = [s for s in complete if s['visible_ms'] > LIMIT]
    normal = [s for s in complete if s['visible_ms'] <= LIMIT]
    values = sorted(s['visible_ms'] for s in complete)
    targets = [v for s in samples for v in s['targets_ms'].values() if v is not None]

    def counts(items):
        return dict(samples=len(items),
                    with_rpc=sum(s['slow_rpc_count'] > 0 for s in items),
                    with_first_second_rpc=sum(s['first_second_rpc_count'] > 0 for s in items))

    return dict(samples=len(samples), incomplete=len(samples) - len(complete),
                targets_observed=len(targets), targets_over_limit=sum(t > LIMIT for t in targets),
                median_ms=statistics.median(values) if values else None,
                p95_ms=values[(95 * len(values) - 1) // 100] if values and len(values) == len(samples) else None,
                max_ms=max(values, default=None), over_limit=counts(slow), within_limit=counts(normal))


def analyze(batch, root):
    samples = read_samples(local(batch))
    timed = [item for item in samples if 'click' in item]
    require(timed)
    start = min(s['click'] for s in timed)
    end = max(s['click'] + max(LIMIT, s['visible_ms'] or 0) for s in timed)
    intervals, nodes = read_rpc_logs(local(root), start, end)
    for item in samples:
        item.update(click_offset_ms=None, slow_rpc_count=None, slow_rpc_covered_ms=None,
                    first_second_rpc_count=None, first_second_rpc_covered_ms=None)
        click = item.pop('click', None)
        if click is None:
            continue
        item['click_offset_ms'] = click - start
        # A fixed window controls for slower samples naturally having a
        # longer observation period in which to intersect an unrelated RPC.
        item['first_second_rpc_count'], item['first_second_rpc_covered_ms'] = coverage(
            intervals, click, click + LIMIT)
        if item['visible_ms'] is not None:
            item['slow_rpc_count'], item['slow_rpc_covered_ms'] = coverage(
                intervals, click, click + item['visible_ms'])
    summary = summarize(samples)
    summary.update(slow_rpc_count=len(intervals), invalid_lines=sum(n['invalid_lines'] for n in nodes.values()))
    return dict(schema_version=1, formal_case_passed=False, timing='approximate_wall_clock_ms',
                limit_ms=LIMIT, summary=summary, nodes=nodes, samples=samples,
                by_source={d: summarize([s for s in samples if s['source'] == d]) for d in sorted(DEVICES)},
                limitations=['Time overlap only. No request-to-message tracing or causal attribution.',
                             'A missing warning does not prove zero storage or network latency.'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--etcd-root', type=Path, required=True)
    parser.add_argument('--out', type=Path, help='New JSON file outside both input directories')
    args = parser.parse_args(argv)
    try:
        batch, root = local(args.batch), local(args.etcd_root)
        result = analyze(batch, root)
        if args.out:
            output = local(args.out)
            require(not output.is_relative_to(batch) and not output.is_relative_to(root))
            write_new(output, result)
        print(json.dumps(result['summary'] if args.out else result))
        return 1 if result['summary']['incomplete'] or result['summary']['invalid_lines'] else 0
    except (AttributeError, TypeError, ValueError, OSError, KeyError, OverflowError) as exc:
        # Raw parse failures can contain request data. Print no values or paths.
        print('Offline diagnostic failed: ' + type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
