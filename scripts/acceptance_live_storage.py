"""Offline Windows save timings and overlap with the first second after click."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import median

if __package__:
    from .acceptance_evidence import read, sha, write_new
    from .acceptance_live import VAULT_STEPS
    from .acceptance_live_report import distribution
    from .acceptance_live_stalls import local, source, read_samples, require
else:
    from acceptance_evidence import read, sha, write_new
    from acceptance_live import VAULT_STEPS
    from acceptance_live_report import distribution
    from acceptance_live_stalls import local, source, read_samples, require


def summarize(rows, phases, samples, offset):
    """Drop timestamps, identifiers and contents. Missing writes stay explicit."""
    keys = (*VAULT_STEPS, 'total_us')
    fields = {'start_ms', 'at_ms', 'plaintext_bytes', 'ciphertext_bytes', 'file_bytes', *keys}
    require(isinstance(rows, list) and type(offset) is int)
    require(all(set(row) == fields and all(type(v) is int and v >= 0 for v in row.values())
                and row['at_ms'] >= row['start_ms'] for row in rows))
    starts = [e['at_ms'] for e in phases if e['stage'] == 'save_start']
    ends = [e['at_ms'] for e in phases if e['stage'] == 'save_done']
    require(all(type(t) is int and t >= 0 for t in starts + ends))
    complete = bool(rows) and len(rows) == len(starts) == len(ends) and all(
        start <= row['start_ms'] <= row['at_ms'] <= end for start, row, end in zip(starts, rows, ends))
    result = dict(observed=len(rows), expected=len(ends), starts=len(starts), complete=complete)
    if not complete:
        return result
    worst = max(rows, key=lambda x: x['total_us'])
    result.update(file_bytes_median=median(row['file_bytes'] for row in rows),
                  total_bytes=sum(row['file_bytes'] for row in rows),
                  measurements={k[:-3]+'_ms': distribution([row[k]/1000 for row in rows]) for k in keys},
                  slowest_stage={k[:-3]+'_ms': worst[k]/1000 for k in keys})
    # Long deliveries have more opportunity for incidental overlaps. Use
    # the same fixed window even when the visible timestamp comes earlier.
    slow = [(row['start_ms']-offset, row['at_ms']-offset) for row in rows if row['total_us'] >= 250_000]
    counts = {'over_1s': 0, 'within_1s': 0, 'incomplete': 0}
    for item in samples:
        click = item.get('click')
        if click is None or item['visible_ms'] is None:
            counts['incomplete'] += 1
        elif any(end > click and start < click + 1000 for start, end in slow):
            counts['over_1s' if item['visible_ms'] > 1000 else 'within_1s'] += 1
    result.update(saves_at_least_250ms=len(slow), overlapping_first_second=counts)
    return result


def before_upload(rows):
    """Bound the two serial durable saves on the same send clock, if present."""
    parts = [r for r in rows if r['stage'] in ('send_gate', 'save_start', 'save_done', 'http_store')]
    wanted = ['send_gate', 'save_start', 'save_done', 'save_start', 'save_done', 'http_store']
    if [r['stage'] for r in parts] != wanted:
        return None
    stamps = [r.get('elapsed_us') for r in parts]
    if any(type(t) is not int or t < 0 for t in stamps) or stamps != sorted(stamps):
        return None
    gate, first, committed, second, queued, upload = stamps
    saves = (committed - first) + (queued - second)
    return dict(gate_to_upload=(upload - gate)/1000, first_save=(committed - first)/1000,
                second_save=(queued - second)/1000, both_saves=saves/1000,
                outside_saves=(upload - gate - saves)/1000)


def send_saves(phases, expected):
    """Count saves while a send holds the engine gate. No cross-clock matching."""
    active, groups = None, []
    for row in phases:
        stage = row['stage']
        if stage == 'send_gate':
            require(active is None)
            active = []
        if active is not None:
            active.append(row)
        if stage == 'send_released':
            require(active is not None)
            groups.append(active)
            active = None
    complete = len(groups) == expected and active is None
    before, after, tails, duration = [], [], [], []
    waits, expired, initial = [], 0, []
    for rows in groups:
        starts = [i for i, row in enumerate(rows) if row['stage'] == 'http_store']
        ends = {row['request']: row['elapsed_us'] for row in rows if row['stage'] == 'http_end'}
        if (len(starts) != 3 or len({rows[i]['request'] for i in starts}) != 3
                or not all(rows[i]['request'] in ends for i in starts)
                or sum(r['stage'] == 'receipt_done' for r in rows) != 3
                or sum(r['stage'] == 'save_start' for r in rows) != sum(r['stage'] == 'save_done' for r in rows)):
            complete = False
            continue
        initial.append(before_upload(rows[:starts[0]+1]))
        finishes = [ends[rows[i]['request']] for i in starts]
        tails.append((max(finishes)-finishes[0])/1000)
        waiting = [r['elapsed_us'] for r in rows if r['stage'] == 'store_batch_wait']
        resumed = [r['elapsed_us'] for r in rows if r['stage'] == 'store_batch_resume']
        timed_out = sum(r['stage'] == 'store_batch_timeout' for r in rows)
        if (len(waiting) != len(resumed) or len(waiting) > 1 or timed_out > len(waiting)
                or (waiting and resumed[0] < waiting[0])):
            complete = False
            continue
        if waiting:
            waits.append((resumed[0]-waiting[0])/1000)
            expired += timed_out
        before.append(sum(r['stage'] == 'save_done' for r in rows[:starts[0]]))
        after.append(sum(r['stage'] == 'save_done' for r in rows[starts[0]:]))
        duration.append((rows[-1]['elapsed_us']-rows[0]['elapsed_us'])/1000)
    stats = dict(expected=expected, paired=len(groups), valid=len(before), complete=complete)
    if complete and before:
        names = ('gate_to_upload', 'first_save', 'second_save', 'both_saves', 'outside_saves')
        stats['before_upload_ms'] = {k: distribution([p[k] if p is not None else None for p in initial])
                                     for k in names}
        stats.update(extra_wait_ms=distribution(waits), budget_timeouts=expired,
                     before_store=dict(Counter(before)), after_store=dict(Counter(after)),
                     before_total=sum(before), after_total=sum(after),
                     last_minus_first_request_finish_ms=distribution(tails), gate_ms=distribution(duration))
    return stats


def analyze(batch):
    batch = local(batch)
    report = source(batch, 'report.json')
    offsets = read(report)['offsets_ms']
    samples = read_samples(batch)
    result = dict(formal_case_passed=False, report_sha256=sha(report), phases_ms={},
                  timing='approximate_wall_clock_ms', samples=len(samples))
    for device in ('U-W', 'V-W'):
        vault = source(batch, device+'-vault.json')
        phases = source(batch, device+'-phases.json')
        events = read(phases)
        stats = summarize(read(vault), events, samples, offsets[device])
        stats['sends'] = send_saves(events, sum(s['source'] == device for s in samples))
        result['phases_ms'][device] = dict(stats, sha256=sha(vault), phases_sha256=sha(phases))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    require(not local(args.out).is_relative_to(local(args.batch)))
    stats = analyze(args.batch)
    write_new(args.out, stats)
    if not all(item['complete'] and item['sends']['complete'] for item in stats['phases_ms'].values()):
        raise SystemExit('Incomplete or inconsistent save timings')
