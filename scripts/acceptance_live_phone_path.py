"""Offline N1 phone-to-phone timings with all three targets retained for the gate."""
import argparse
from collections import Counter
import hashlib
from pathlib import Path

if __package__:
    from . import acceptance_live_action as action, acceptance_live_monotonic as mono
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_report import distribution
    from .acceptance_live_stalls import local, require, source
else:
    import acceptance_live_action as action
    import acceptance_live_monotonic as mono
    from acceptance_evidence import loads, write_new
    from acceptance_live_report import distribution
    from acceptance_live_stalls import local, require, source


STAMPS = ('sync_begin', 'identity_ready', 'pull_begin', 'pull_ready', 'open_begin',
          'directory_ready', 'open_ready', 'sql_begin', 'stored')
PARTS = ('identity', 'before_pull', 'pull', 'before_open', 'directory', 'open', 'map', 'sql')


def _timing(event, row, target):
    """Keep absent or reversed intervals missing. A watch can predate this send."""
    deliveries = {v['target']: v for v in row['deliveries']}
    require(len(row['deliveries']) == 3 and set(deliveries) == set(mono.DEVICES)-{row['source']})
    require(all(v['verified'] is True and mono.valid_time(v['visible_ms']) for v in deliveries.values()))
    dest = deliveries[target]
    require(mono.valid_time(dest['stored_ms']) and mono.valid_time(row['queue_ms']))
    endpoints = [event.get(k+'_ms') for k in STAMPS]

    def span(a, b):
        return b-a if mono.valid_time(a) and mono.valid_time(b) and b >= a else None

    values = {name: span(a, b) for name, a, b in zip(PARTS, endpoints, endpoints[1:])}
    values['queue_to_store'] = span(row['queue_ms'], dest['stored_ms'])
    values['store_to_visible'] = span(dest['stored_ms'], dest['visible_ms'])
    values['queue_to_visible'] = span(row['queue_ms'], dest['visible_ms'])
    values['sync_to_store'] = span(endpoints[0], endpoints[-1])
    values['queue_to_sync'] = span(values['sync_to_store'], values['queue_to_store'])
    for k in ('pull_discovery_ms', 'pull_http_ms', 'identity_snapshot_us'):
        t = event.get(k)
        values[k[:-3]] = (t/1000 if k.endswith('_us') else t) if mono.valid_time(t) else None
    latest = max(t['visible_ms'] for t in deliveries.values())
    matches = [d for d, t in deliveries.items() if t['visible_ms'] == latest]
    return values, matches[0] if len(matches) == 1 else 'tie'


def _group(rows):
    require(len(rows) == 100)
    stats = {k: distribution([row['wall_ms'][k] for row in rows]) for k in rows[0]['wall_ms']}
    slow = [v for v in rows if v['all_upper_ms'] > 1000]
    return dict(samples=100, first=rows[0], upper_ms=distribution([v['all_upper_ms'] for v in rows]),
                wall_ms=stats, wall_last=Counter(v['wall_last'] for v in rows), over_1s_upper=slow)


def analyze(batch, sender):
    try:
        batch = local(Path(batch))
        require(sender in action.archive.PHONES)
        target, = set(action.archive.PHONES)-{sender}
        plan, report, sent, hashes, excluded = action._inputs(batch, sender)
        require(excluded is None and len(plan['samples']) == len(sent) == 400 and report['verified'] == 1200)
        clock = mono.analyze(batch)
        require(not clock['invalid_indices'])

        def read(name):
            raw = source(batch, name).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            require(hashes.setdefault(name, digest) == digest)
            return loads(raw)

        probes = {d: [] for d in mono.DEVICES}
        for k, v in clock['input_sha256'].items():
            require(hashes.setdefault(k+'.json', v) == v)
        for path in sorted(batch.glob('mono-probe-*.json')):
            require(path.stem in clock['input_sha256'])
            group = read(path.name)
            for d in probes:
                probes[d].append(group[d])
        require(probes[target])
        events, after = read('events.json'), read('after.json')
        inventory = {eid: after['replicas']['S1']['inventory'][eid] for eid in after['added']}
        observations = []
        for index, row in enumerate(report['rows']):
            if row['source'] != sender:
                continue
            marker = row['sample']
            timings = mono.split_sample(sender, marker, events, probes, inventory)
            stored, = [e for e in events[target] if e.get('text') == marker and e['type'] == 'stored']
            values, last = _timing(stored, row, target)
            observations.append(dict(index=index, all_upper_ms=timings['upper'], all_lower_ms=timings['lower'],
                                     wall_last=last, wall_ms=values))
        result = _group(observations)
        require(result['upper_ms'] == clock['by_source'][sender]['upper'])
        return dict(formal_case_passed=False, source=sender, target=target,
                    timing='all_targets_monotonic_bounds_and_wall_phase_estimates_ms',
                    input_sha256=hashes, **result)
    except action.ERRORS:
        raise ValueError('invalid phone path evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--source', choices=action.archive.PHONES, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch, args.source))
        return 0
    except action.ERRORS:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
