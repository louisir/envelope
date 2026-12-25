"""Offline discovery and pull traces for completed four-device batches."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

if __package__:
    from .acceptance_evidence import read, sha, write_new
    from .acceptance_live_report import distribution
    from .acceptance_live_stalls import DEVICES, local, read_samples, require, source
else:
    from acceptance_evidence import read, sha, write_new
    from acceptance_live_report import distribution
    from acceptance_live_stalls import DEVICES, local, read_samples, require, source


# Never serialize unrestricted fields from event or phase logs.
PULL = ('pull_request_ms', 'pull_verify_ms', 'pull_persist_ms', 'pull_discovery_ms',
        'pull_http_ms', 'pull_backoff_ms', 'pull_discovery_runs', 'pull_lag_probes',
        'pull_lag_ready', 'pull_lag_failed', 'pull_lag_probe_ms',
        'pull_lag_get_ms', 'pull_lag_timeout', 'pull_lag_get_failed', 'pull_lag_verify_failed',
        'pull_lag_save_failed', 'pull_lag_not_ready', 'pull_lag_rejected')
DISCOVERY = set(('discover_' + name) for name in (
    'initial', 'retry', 'early', 'early_ready', 'early_timeout', 'early_busy',
    'early_transport', 'early_failed', 'early_not_ready', 'status_failed', 'config_failed',
    'busy', 'no_leader', 'no_quorum', 'early_skipped', 'not_ready', 'leader_gap_one', 'leader_unavailable',
    'recovering', 'follower', 'ready', 'degraded'))
TRACE = DISCOVERY | {'sync_gate', 'sync_released', 'http_leader', 'http_config',
                     'http_pull', 'watch_changed', 'send_gate', 'send_released',
                     'pull_imported', 'pull_batch_committed', 'save_start', 'save_done', 'busy_wait', 'rediscover'}


def number(value):
    require(type(value) is int)
    return value


def config_pairs(trace):
    """Two status reads before another config read within a single sync.

    Use only local process time. The shape is measurable on older builds too.
    It does not tell us whether the leader, quorum or something else changed.
    """
    gate = False
    start = None
    statuses = 0
    intervals = []
    for event in trace:
        stage = event['stage']
        if stage in ('sync_gate', 'sync_released'):
            gate = stage == 'sync_gate'
            start = None
        elif gate and stage == 'http_config':
            now = number(event['elapsed_us'])
            if start is not None and statuses == 2:
                intervals.append((now - start) / 1000)
            start, statuses = now, 0
        elif stage == 'http_leader':
            statuses += 1
        elif stage == 'http_pull':
            start = None
    return dict(interval=distribution(intervals),
                between_475_and_650_ms=sum(475 <= ms <= 650 for ms in intervals))


def analyze(batch):
    batch = local(batch)
    obs = source(batch, 'report.json')
    raw = source(batch, 'events.json')
    report_hash, event_hash = sha(obs), sha(raw)
    samples = read_samples(batch)
    report, events = read(obs), read(raw)
    require(set(events) == DEVICES and sha(obs) == report_hash and sha(raw) == event_hash)
    result = dict(report_sha256=report_hash, events_sha256=event_hash,
                  formal_case_passed=False, timing=report['timing'],
                  by_target={}, slow_targets=[])
    for target in sorted(DEVICES):
        visible, pulls = [], []
        details = {}
        windows = target.endswith('-W')
        if windows:
            phases = source(batch, target+'-phases.json')
            details['phases_sha256'] = sha(phases)
            trace = read(phases)
            require(sha(phases) == details['phases_sha256'] and trace and
                    len({e['session_id'] for e in trace}) == 1)
            # Session counts include discovery for other work and cold start.
            stages = Counter(e['stage'] for e in trace if e['stage'] in DISCOVERY)
            details['session_discovery'] = dict(stages) if stages else None
            details['session_config_pairs'] = config_pairs(trace)
        else:
            stored = defaultdict(list)
            for event in events[target]:
                if event['type'] == 'stored':
                    stored[event['text']].append(event)
        for sample, row in zip(samples, report['rows'], strict=True):
            require(sample['visible_ms'] is not None)
            if sample['source'] == target:
                continue
            delivery, = [v for v in row['deliveries'] if v['target'] == target]
            require(delivery['verified'] is True)
            ms = sample['targets_ms'][target]
            visible.append(ms)
            if not windows:
                event, = stored[row['sample']]
                pulls.append({k: number(event[k]) for k in PULL if k in event})
            if ms <= 1000:
                continue
            entry = dict(index=sample['row_index'], source=sample['source'], target=target,
                         queue=sample['queue_ms'], stored=number(delivery['stored_ms']),
                         visible=ms, render=number(delivery['render_ms']))
            if windows:
                t0 = sample['click'] + report['offsets_ms'][target]
                entry['phase_offsets'] = [[e['at_ms']-t0, e['stage']] for e in trace
                                          if e['stage'] in TRACE and t0 <= e['at_ms'] <= t0+ms]
            else:
                entry.update(pulls[-1])
                if 'sync_begin_ms' in event:
                    entry['sync_to_store_ms'] = number(event['stored_ms']) - number(event['sync_begin_ms'])
            result['slow_targets'].append(entry)
        details.update(visible_ms=distribution(visible), over_limit=sum(ms > 1000 for ms in visible))
        if pulls:
            # One pull can store multiple envelopes. Count affected deliveries,
            # not distinct network attempts. Absent instrumentation stays absent.
            details['pull_ms'] = distribution([p.get('pull_request_ms') for p in pulls])
            details['pull_over_500'] = sum(p.get('pull_request_ms', 0) > 500 for p in pulls)
            for key in ('pull_http_ms', 'pull_discovery_ms'):
                details[key] = distribution([p.get(key) for p in pulls])
            if any('pull_discovery_ms' in p for p in pulls):
                details['deliveries_with'] = {key: sum(p.get(key, 0) > 0 for p in pulls)
                                              for key in PULL[5:] if key in PULL[5:11] or any(key in p for p in pulls)}
        result['by_target'][target] = details
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    require(not local(args.out).is_relative_to(local(args.batch)))
    write_new(args.out, analyze(args.batch))
