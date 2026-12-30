"""Supplement the original single-probe analysis. Never change its P95s."""
from pathlib import Path
import argparse
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'scripts'))
import acceptance_live_monotonic as mono
from acceptance_evidence import read, write_new, sha


def intersection(probes, session, stamp):
    if not mono.valid_time(stamp) or any(p['mono_session'] != session for p in probes):
        raise ValueError('invalid time or foreign session')
    # Every eligible probe must contain the same event, even if the link is
    # asymmetric. Keep the original drift and truncation allowances on each.
    ranges = [mono.bounds(p, stamp) for p in probes
              if abs(p['device_ms'] - stamp) <= mono.MAX_PROBE_AGE_MS]
    if not ranges:
        raise ValueError('no fresh probe')
    low, high = max(a for a, _ in ranges)-1, min(b for _, b in ranges)+1
    if low > high:
        raise ValueError('inconsistent probes')
    return [low, high, len(ranges)]


def check(batch, original):
    baseline = mono.analyze(batch)
    if baseline != read(original) or baseline['invalid_indices']:
        raise ValueError('missing or changed timing evidence')
    plan = read(batch/'plan.json')['samples']
    inventory = read(batch/'after.json')['replicas']['S1']['inventory']
    events = read(batch/'events.json')
    groups = [read(p) for p in sorted(batch.glob('mono-probe-*.json'))]
    probes = {d:[g[d] for g in groups] for d in events}
    details, gaps = [], []
    for marker, source in plan.items():
        sent, = [e for e in events[source] if e.get('text') == marker and e['type'] == 'send']
        def span(d, event, field):
            args = probes[d], event['mono_session'], event[field+'_mono_ms']
            return mono.interval(*args), intersection(*args)
        q, q_all = span(source, sent, 'queued')
        for d, eid in mono.destinations(source, sent['envelope_ids'], inventory).items():
            row, = [e for e in events[d] if e.get('envelope_id') == eid and e['type'] == 'visible']
            w, w_all = span(d, row, 'stored')
            gap = w_all[0]-q_all[1]
            gaps.append(gap)
            if w[0] < q[1]:
                details.append(dict(marker=marker, recipient=d, original_min_ms=w[0]-q[1],
                                    queued=q_all, stored=w_all, joint_min_ms=gap))
    if len(details) != sum(v['ambiguous_order'] for v in baseline['by_source'].values()):
        raise ValueError('different ambiguity count')
    return dict(original_sha256=sha(original), probe_groups=len(groups), deliveries=len(gaps),
                unresolved=sum(gap<0 for gap in gaps), minimum_ms=min(gaps), details=details)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('batch', type=Path)
    parser.add_argument('original', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    result = check(args.batch, args.original)
    write_new(args.out, result)
    if result['unresolved']:
        raise SystemExit('unresolved event order')

