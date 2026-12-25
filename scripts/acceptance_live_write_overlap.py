"""Compare recorded Windows write intervals offline. Temporal association only.

Read report.json and the two pairs of *-vault.json / *-phases.json. Report
offsets are midpoint estimates, not synchronized monotonic clocks. Longer
writes also have more opportunity to overlap. No delivery gate is evaluated.
"""
import argparse
from pathlib import Path
import re

if __package__:
    from .acceptance_evidence import read, write_new
    from .acceptance_live_storage import VAULT_STEPS, distribution, send_saves
    from .acceptance_live_stalls import DEVICES, local, require, source
else:
    from acceptance_evidence import read, write_new
    from acceptance_live_storage import VAULT_STEPS, distribution, send_saves
    from acceptance_live_stalls import DEVICES, local, require, source


WINDOWS = ('U-W', 'V-W')
BEFORE_WRITE = VAULT_STEPS[:VAULT_STEPS.index('write_us')]
FIELDS = {'start_ms', 'at_ms', 'plaintext_bytes', 'ciphertext_bytes', 'file_bytes',
          'total_us', *VAULT_STEPS}
CATEGORIES = ('long_overlap', 'boundary', 'apart')


def timeline(rows, phases, offset, expected):
    """Pair by local save order, never by nearest timestamp or across processes."""
    require(isinstance(rows, list) and rows and isinstance(phases, list) and phases)
    require(all(isinstance(p, dict) and set(p) == {
        'session_id', 'at_ms', 'elapsed_us', 'stage', 'request', 'status'}
        and isinstance(p['stage'], str) and re.fullmatch('[a-z0-9_]{1,64}', p['stage'])
        and isinstance(p['session_id'], str) and re.fullmatch('[a-f0-9]{32}', p['session_id'])
        and p['session_id'] == phases[0]['session_id']
        and all(type(p[k]) is int for k in ('at_ms', 'elapsed_us', 'request', 'status'))
        and min(p['elapsed_us'], p['at_ms']) >= 0 for p in phases))
    sends = send_saves(phases, expected)
    require(sends['complete'] and (not expected or sends['before_store'] == {2: expected}))
    require(all(isinstance(r, dict) and set(r) == FIELDS
                and all(type(v) is int and v >= 0 for v in r.values())
                and r['total_us'] == sum(r[k] for k in VAULT_STEPS)
                and 0 < r['plaintext_bytes'] == r['ciphertext_bytes'] < r['file_bytes']
                and abs((r['at_ms'] - r['start_ms'])*1000 - r['total_us']) <= 20_000
                for r in rows))
    pending, before, writes, anchors = None, None, [], []
    previous_end = 0
    for p in phases:
        stage = p['stage']
        if stage == 'send_gate':
            require(pending is None)
            before = 0
        elif stage == 'http_store' and before is not None:
            require(pending is None and before == 2)
            before = None
        elif stage == 'save_start':
            require(pending is None and previous_end <= p['elapsed_us'])
            pending = p
        elif stage == 'save_done':
            require(pending is not None and len(writes) < len(rows))
            row = rows[len(writes)]
            require(pending['at_ms'] <= row['start_ms'] <= row['at_ms'] <= p['at_ms'])
            require(p['elapsed_us'] - pending['elapsed_us'] + 1 >= row['total_us'])
            anchors.extend(e['at_ms']*1000 - e['elapsed_us'] for e in (pending, p))
            previous_end, pending = p['elapsed_us'], None
            if before is not None:
                before += 1
            start = (row['start_ms'] - offset)*1000 + sum(row[k] for k in BEFORE_WRITE)
            require(not writes or writes[-1][1] <= start)
            writes.append((start, start + row['write_us'], before, row['total_us']))
    require(pending is None and len(writes) == len(rows) and before is None)
    # Check the wall clock against the log's process-wide elapsed clock.
    # Reject a large jump even when it happened between two short saves.
    spread = max(anchors) - min(anchors)
    require(spread <= 100_000)
    coverage = tuple((fn(p['at_ms'] for p in phases) - offset)*1000 for fn in (min, max))
    return writes, coverage, spread


def classify(writes, peer, coverage, margin):
    """One classification per local write. Only a single long intersection counts."""
    first = 0
    for start, end, position, total in writes:
        while first < len(peer) and peer[first][1] <= start - margin:
            first += 1
        # A write outside the peer's logged window cannot establish absence.
        category = 'apart' if coverage[0] <= start - margin and end + margin <= coverage[1] else 'boundary'
        for i in range(first, len(peer)):
            left, right = peer[i][:2]
            if left >= end + margin:
                break
            if min(end, right) - max(start, left) >= margin:
                category = 'long_overlap'
                break
            category = 'boundary'
        yield position, category, (end - start)/1000, total/1000


def summarize(items):
    def stats(rows):
        return dict(n=len(rows), write_ms=distribution([x[2] for x in rows]),
                    total_ms=distribution([x[3] for x in rows]))

    def split(rows):
        return dict(all=stats(rows), **{k: stats([x for x in rows if x[1] == k]) for k in CATEGORIES})

    items = list(items)
    return dict(all=split(items), before_store=split([x for x in items if x[0] is not None]),
                first_before_store=split([x for x in items if x[0] == 1]),
                second_before_store=split([x for x in items if x[0] == 2]),
                other=split([x for x in items if x[0] is None]))


def analyze(batch):
    batch = local(Path(batch))
    report = read(source(batch, 'report.json'))
    require(report.get('timing') == 'approximate_wall_clock_ms')
    offsets, rows = report.get('offsets_ms'), report.get('rows')
    require(isinstance(offsets, dict) and all(type(offsets.get(d)) is int and abs(offsets[d]) <= 30_000
                                              for d in WINDOWS) and offsets['U-W'] == 0)
    require(isinstance(rows, list) and rows and type(report.get('samples')) is int
            and report['samples'] == len(rows) and all(isinstance(r, dict) and r.get('source') in DEVICES
            and type(r.get('send_count')) is int and r['send_count'] == 1 for r in rows))
    timelines, devices = {}, {}
    for device in WINDOWS:
        sends = sum(r['source'] == device for r in rows)
        timelines[device] = timeline(read(source(batch, device+'-vault.json')),
                                     read(source(batch, device+'-phases.json')), offsets[device], sends)
        writes, _, spread = timelines[device]
        devices[device] = dict(saves=len(writes), sends=sends, wall_spread_ms=spread/1000)
    # A descriptive buffer, not a bound on unknown clock-probe latency.
    margin = max(50_000, 2000 + sum(t[2] for t in timelines.values()))
    for device, other in zip(WINDOWS, reversed(WINDOWS)):
        peer, coverage, _ = timelines[other]
        devices[device]['groups'] = summarize(classify(timelines[device][0], peer, coverage, margin))
    return dict(formal_case_passed=False, timing='approximate_wall_clock_ms', complete=True,
                temporal_association_only=True, min_overlap_ms=margin/1000, min_gap_ms=margin/1000,
                devices=devices)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch))
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        raise SystemExit('Invalid timing evidence or output path') from None
