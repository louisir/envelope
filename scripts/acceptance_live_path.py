"""Offline four-end diagnostic. Keep incomplete, late and first sends in the population."""
import argparse
from collections import Counter
from pathlib import Path
import re

if __package__:
    from .acceptance_evidence import read, sha, write_new
    from .acceptance_live_report import distribution
    from .acceptance_live_stalls import DEVICES, local, source, require
else:
    from acceptance_evidence import read, sha, write_new
    from acceptance_live_report import distribution
    from acceptance_live_stalls import DEVICES, local, source, require


def timestamp(value):
    return value if type(value) is int and value >= 0 else None


def split(row):
    """Select the last visible target once. Never subtract independent percentiles."""
    require(row['source'] in DEVICES)
    data = {'source': row['source']}
    if row['send_count'] != 1:
        return data
    data.update(feedback=timestamp(row.get('feedback_ms')), queue=timestamp(row.get('queue_ms')))
    deliveries = row['deliveries']
    if len(deliveries) != 3 or {d.get('target') for d in deliveries} != DEVICES - {row['source']}:
        return data
    for field in ('stored_ms', 'visible_ms', 'ack_ms'):
        times = [timestamp(d.get(field)) for d in deliveries]
        if None not in times:
            data[field[:-3]] = max(times)
    if 'visible' not in data:
        return data
    last = [d for d in deliveries if d['visible_ms'] == data['visible']]
    if len(last) > 1:
        data['tie'] = True
        return data
    target = last[0]
    data['last_target'] = target['target']
    stored = timestamp(target.get('stored_ms'))
    if stored is not None:
        data['render'] = timestamp(data['visible'] - stored)
        if data['queue'] is not None:
            data['queue_to_store'] = timestamp(stored - data['queue'])
    return data


def summarize(rows):
    fields = ('feedback', 'queue', 'stored', 'visible', 'ack', 'queue_to_store', 'render')
    phases = ('queue', 'queue_to_store', 'render')
    longest = Counter()
    for row in rows:
        if any(row.get(k) is None for k in phases):
            longest['unknown'] += 1
            continue
        top = max(row[k] for k in phases)
        winners = [k for k in phases if row[k] == top]
        longest[winners[0] if len(winners) == 1 else 'tie'] += 1
    return dict(samples=len(rows), last_target=Counter(row.get('last_target', 'tie' if row.get('tie') else 'unknown')
                                                     for row in rows),
                longest_segment=longest, **{k: distribution([row.get(k) for row in rows]) for k in fields})


def analyze(root, tag):
    require(re.fullmatch('[A-Z0-9]{2,16}', tag))
    root = local(root)
    path = source(root, tag+'-observations.json')
    obs = read(path)
    audit = read(source(root, tag+'-audit.json'))
    require(audit['batch'] == tag and obs['samples'] == audit['requested'] == len(obs['rows']))
    require(obs['events_sha256'] == audit['input_sha256']['events.json']
            and obs['replica_audit_sha256'] == audit['audit_sha256'])
    rows = [split(row) for row in obs['rows']]
    overall = summarize(rows)
    require(overall['visible'] == audit['all_visible'])
    slow = [row for row in rows if row.get('visible', 0) > 1000]
    return dict(formal_case_passed=False, batch=tag, observations_sha256=sha(path),
                timing='approximate_wall_clock_ms', overall=overall, above_1s=summarize(slow),
                by_source={s: summarize([row for row in rows if row['source'] == s]) for s in sorted(DEVICES)})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dir', type=Path, required=True)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    write_new(local(args.out), analyze(args.dir, args.tag))
