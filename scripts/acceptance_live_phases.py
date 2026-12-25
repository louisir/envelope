"""Summarize per-process lab timings. No device access or delivery claims."""
import argparse
from collections import Counter
import json
from pathlib import Path

if __package__:
    from .acceptance_evidence import read, sha, write_new
    from .acceptance_live_report import distribution
else:
    from acceptance_evidence import read, sha, write_new
    from acceptance_live_report import distribution


def windows_timings(rows):
    if not rows or len({row['session_id'] for row in rows}) != 1:
        raise ValueError('expected one nonempty Windows session')
    stages = {}
    # The lab serializes sends. A repeated start before the previous end
    # cannot be assigned safely by position. Do not shift subsequent pairs.
    for start, end in [('save_start', 'save_done'), ('send_wait', 'send_gate')]:
        pending = None
        values = []
        for row in rows:
            if row['stage'] == start:
                if pending is not None:
                    values.append(None)
                pending = row['elapsed_us']
            if row['stage'] == end:
                values.append(None if pending is None else (row['elapsed_us'] - pending) / 1000)
                pending = None
        if pending is not None:
            values.append(None)
        stages[start] = distribution(values)
    headers = {}
    for row in rows:
        if row['stage'] == 'http_headers':
            if row['request'] in headers:
                raise ValueError('ambiguous response')
            headers[row['request']] = row
    for stage in ('http_store', 'http_pull', 'http_roster', 'http_delivery', 'http_wait'):
        times = []
        for row in rows:
            if row['stage'] == stage:
                reply = headers.get(row['request'])
                times.append(None if not reply else (reply['elapsed_us'] - row['elapsed_us']) / 1000)
        stages[stage] = distribution(times)
    stages['response_status'] = Counter(row['status'] for row in headers.values())
    return stages


def cold_directory(rows):
    """Wall-clock phase attribution only, never a cache hit or authorization claim.

    The interval from the previous SQL start to this open approximates the
    overlap opportunity. It is not the Stopwatch age of the speculative read.
    Keep the first row, and never pair a gap across sessions or syncs.
    """
    groups = {key: [] for key in ('first', 'up_to_38', '39_to_41', 'from_42', 'unpaired')}
    observed = {key: [] for key in ('used', 'absent', 'discarded', 'expired', 'unknown')}
    waits = []
    previous = None
    for row in rows:
        start, end = row.get('open_begin_ms'), row.get('directory_ready_ms')
        delay = end-start if type(start) is int and type(end) is int and 0 <= start <= end else None
        key = 'first' if previous is None else 'unpaired'
        if previous is not None:
            sql, stored = previous.get('sql_begin_ms'), previous.get('stored_ms')
            sync, session = row.get('sync_begin_ms'), row.get('mono_session')
            if (type(sync) is int and type(previous.get('sync_begin_ms')) is int and
                    sync == previous['sync_begin_ms'] and isinstance(session, str) and session and
                    session == previous.get('mono_session') and type(sql) is int and
                    type(stored) is int and type(start) is int and 0 <= sync <= sql <= stored <= start):
                span = start-sql
                key = 'up_to_38' if span <= 38 else 'from_42' if span >= 42 else '39_to_41'
        waits.append(delay)
        groups[key].append(delay)
        age, used = row.get('directory_preload_age_us'), row.get('directory_preload_used')
        category = 'unknown'
        if type(used) is int and used in (0, 1):
            if type(age) is int and 0 <= age <= 40_000:
                category = 'used' if used else 'discarded'
            elif used == 0 and type(age) is int and age > 40_000:
                category = 'expired'
            elif used == 0 and 'directory_preload_age_us' not in row:
                category = 'absent'
        observed[category].append(delay)
        previous = row

    def stats(values):
        return dict(distribution(values), total_ms=sum(values) if values and None not in values else None)

    return dict(timing='wall_ms_by_previous_sql_to_open_interval', all_rows=stats(waits),
                groups={k: stats(v) for k, v in groups.items()},
                preload={k: stats(v) for k, v in observed.items()})


def android_timings(rows, launch, offset):
    if not rows:
        return None
    first = rows[0]
    fields = ('sync_begin_ms', 'identity_ready_ms', 'pull_begin_ms', 'pull_ready_ms',
              'open_begin_ms', 'directory_ready_ms', 'open_ready_ms', 'sql_begin_ms', 'stored_ms')
    result = dict(count=len(rows), first_offsets_ms={k: first[k] - launch - offset for k in fields if k in first},
                  pull_ms={k: first[k] for k in ('pull_request_ms','pull_verify_ms','pull_persist_ms') if k in first})
    for start, end, name in zip(fields[4:], fields[5:], ('directory', 'open', 'map_event', 'sql')):
        result[name] = distribution([row[end] - row[start] if start in row and end in row else None
                                     for row in rows])
    result['directory_wait'] = cold_directory(rows)
    result['trace_write'] = distribution([row['prior_stored_write_us'] / 1000
                                          if 'prior_stored_write_us' in row else None for row in rows[1:]])
    return result


def analyze(batch):
    sources = {}

    def load(name):
        path = batch / (name + '.json')
        sources[name] = sha(path)
        return read(path)

    result = dict(formal_case_passed=False, sources_sha256=sources, windows={}, android={})
    for device in ('U-W', 'V-W'):
        result['windows'][device] = windows_timings(load(device+'-phases'))
    if (batch/'pending-baseline.json').exists():
        backlog = load('backlog')
        if backlog.get('interrupted') or not backlog.get('automatic_only'):
            raise ValueError('not a continuous cold start')
        events, clocks, before = load('recovery-events'), load('recovery-clocks'), load('before')
        first, second = [before['replicas'][key]['inventory'] for key in ('S1','S2')]
        if not before['aligned'] or first != second:
            raise ValueError('inconsistent initial inventory')
        for device in ('U-A', 'V-A'):
            expected = {key for key, item in first.items()
                        if item['recipient'] == device and item['state'] == 'pending'}
            rows = [e for e in events[device] if e['type'] == 'stored' and e['envelope_id'] in expected]
            if len(rows) != 100 or {e['envelope_id'] for e in rows} != expected or len(expected) != 100:
                raise ValueError('incomplete or duplicate observations')
            result['android'][device] = android_timings(
                rows, load(device+'-launch')['host_ms'], clocks[device]['offset'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    report = analyze(args.batch)
    write_new(args.out, report)
    print(json.dumps({d: record['save_start'] for d, record in report['windows'].items()}))
