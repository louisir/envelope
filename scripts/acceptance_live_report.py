"""Join real lab sends, client observations and the two signed replica audits.

These probes use device wall clocks. They diagnose slow stages, and can
never substitute for the monotonic-clock gate in acceptance_latency.py.
"""
from collections import Counter
from pathlib import Path
from statistics import median
import re

if __package__:
    from .acceptance_evidence import read, sha, write_new
else:
    from acceptance_evidence import read, sha, write_new


def summarize(events, plan, audit, offsets):
    """Keep every planned sample, including absent, duplicated or partial ones."""
    nodes = [audit['replicas'][node]['inventory'] for node in ('S1', 'S2')]
    aligned = audit['aligned'] and nodes[0] == nodes[1]
    rows, problems, seen = [], [], set()
    for sample, source in plan.items():
        if not re.fullmatch(r'LAB[A-Za-z0-9_-]{1,96}', sample):
            raise ValueError('invalid lab marker')
        sent = [row for row in events[source] if row.get('text') == sample and row['type'] == 'send']
        one = dict(sample=sample, source=source, send_count=len(sent), deliveries=[])
        rows.append(one)
        if len(sent) != 1:
            problems.append([sample, source, 'send_count'])
            continue
        send = sent[0]
        click = send['click_ms']
        one['queue_ms'] = send['queued_ms'] - click
        one['feedback_ms'] = send['feedback_ms'] - click if send.get('feedback_ms') else None
        if one['feedback_ms'] is None or not 0 <= one['feedback_ms'] <= 100:
            problems.append([sample, source, 'feedback'])
        expected = {'U-W', 'V-W', 'U-A', 'V-A'} - {source}
        actual = set()
        for envelope in send['envelope_ids'].values():
            record = nodes[0].get(envelope, {})
            dest = record.get('recipient')
            if envelope in seen or dest in actual or dest not in expected or record.get('sender') != source:
                problems.append([sample, source, 'bad_binding'])
                continue
            seen.add(envelope)
            actual.add(dest)
            verified = bool(aligned and record.get('verified_delivered') and record['state'] == 'delivered')
            item = dict(target=dest, verified=verified, state=record['state'])
            one['deliveries'].append(item)
            if not verified:
                problems.append([sample, dest, 'unverified'])
            if dest not in events:
                item['unobserved'] = True
                continue
            matches = [e for e in events[dest] if e.get('envelope_id') == envelope or e.get('text') == sample]
            kinds = Counter(e['type'] for e in matches)
            direction = 'incoming' if dest[0] != source[0] else 'outgoing'
            if (not matches or max(kinds.values()) > 1 or any(
                    e.get('envelope_id') != envelope or e.get('text') != sample
                    or e.get('logical_message_id') != send['logical_message_id']
                    or e.get('direction') != direction for e in matches)):
                problems.append([sample, dest, 'absent_or_inconsistent_observation'])
                continue
            for field in ('stored_ms', 'visible_ms', 'ack_ms'):
                values = {e[field] for e in matches if e.get(field) is not None}
                if len(values) != 1:
                    problems.append([sample, dest, field])
                    continue
                elapsed = values.pop() - offsets[dest] - click + offsets[source]
                item[field] = elapsed
                if elapsed < 0 or (field == 'visible_ms' and elapsed > 1000):
                    problems.append([sample, dest, field + '_range'])
            if 'stored_ms' in item and 'visible_ms' in item:
                item['render_ms'] = item['visible_ms'] - item['stored_ms']
                if item['render_ms'] < 0:
                    problems.append([sample, dest, 'visible_before_store'])
        if actual != expected:
            problems.append([sample, source, 'wrong_target_set'])
    deliveries = [d for row in rows for d in row['deliveries']]
    return dict(formal_case_passed=False, timing='approximate_wall_clock_ms',
                offsets_ms=offsets, aligned=aligned, samples=len(rows), expected=len(rows)*3,
                verified=sum(int(d['verified']) for d in deliveries),
                observed={k: sum(k in d for d in deliveries) for k in ('stored_ms','visible_ms','ack_ms')},
                pending=sum(d['state'] == 'pending' for d in deliveries), issues=problems, rows=rows)


def save_report(raw, plan, audit, offsets, output):
    result = summarize(read(raw), plan, read(audit), offsets)
    result.update(events_sha256=sha(raw), replica_audit_sha256=sha(audit))
    write_new(output, result)
    return result


def startup_backlog(before, after, events, launches, clocks):
    """Use actual pending recipients. A cold start is a different experiment from N3."""
    results = {}
    for snapshot in (before, after):
        if (not snapshot['aligned'] or snapshot['replicas']['S1']['inventory'] !=
                snapshot['replicas']['S2']['inventory']):
            raise ValueError('divergent replicas')
    initial = before['replicas']['S1']['inventory']
    current = after['replicas']['S1']['inventory']
    for device, launch in launches.items():
        expected = {key for key, item in initial.items()
                    if item['recipient'] == device and item['state'] == 'pending'}
        seen = Counter()
        elapsed = []
        acks = {}
        for row in events[device]:
            if row.get('type') == 'ack' and row.get('envelope_id') in expected and row.get('ack_ms') is not None:
                acks[row['envelope_id']] = row['ack_ms'] - clocks[device]['offset'] - launch
            if row.get('type') != 'stored' or row.get('envelope_id') not in expected:
                continue
            seen[row['envelope_id']] += 1
            elapsed.append(row['stored_ms'] - clocks[device]['offset'] - launch)
        verified = sum(1 for key in expected if current.get(key, {}).get('verified_delivered')
                       and current[key]['recipient'] == device and current[key]['sender'] == initial[key]['sender'])
        complete = (bool(expected) and len(expected) == len(seen) == len(elapsed) == verified
                    and min(elapsed) >= 0)
        results[device] = dict(pending=len(expected), stored=len(seen), verified=verified,
                               duplicate_stores=len(elapsed)-len(seen), complete=complete,
                               last_store_ms=max(elapsed) if complete else None,
                               ack_events=len(acks),
                               last_ack_ms=max(acks.values()) if complete and len(acks)==len(expected) else None,
                               observed_last_store_ms=max(elapsed, default=None))
    return dict(formal_case_passed=False, timing='cold_start_wall_clock_ms', devices=results)


def distribution(values):
    """Do not present small or incomplete samples as a tail percentile."""
    present = sorted(v for v in values if v is not None and v >= 0)
    total = len(values)
    return dict(n=len(present), missing=total-len(present),
                median_ms=median(present) if present else None,
                p95_ms=present[(95*total-1)//100] if total >= 20 and total == len(present) else None,
                max_ms=max(present, default=None))


def latency_metrics(report):
    devices = ('U-A','U-W','V-A','V-W')
    metrics = {}
    for source in devices:
        rows = [r for r in report['rows'] if r['source'] == source]
        for field in ('feedback_ms', 'queue_ms'):
            metrics[source+'/'+field] = distribution([r.get(field) for r in rows])
        targets = [d for d in devices if d != source]
        mapped = [{e['target']: e for e in row['deliveries']} for row in rows]
        for target in targets:
            for field in ('stored_ms','visible_ms','ack_ms'):
                metrics[source+'->'+target+'/'+field] = distribution(
                    [by_device.get(target, {}).get(field) for by_device in mapped])
        slowest = []
        for by_device in mapped:
            times = [by_device.get(t, {}).get('visible_ms') for t in targets]
            slowest.append(max(times) if all(t is not None and t >= 0 for t in times) else None)
        metrics[source+'/all_visible_ms'] = distribution(slowest)
    return metrics


def _android_build(path, report):
    """Only link an APK to the standard batch report with matching samples."""
    path = Path(path)
    if path.name != 'report.json' or path.is_symlink():
        return None
    plan_path = path.with_name('plan.json')
    try:
        if plan_path.is_symlink() or not plan_path.is_file():
            return None
        plan = read(plan_path)
        apk = plan['apk_sha256']
        if not isinstance(apk, str) or not re.fullmatch('[0-9A-Fa-f]{64}', apk):
            return None
        rows = report['rows']
        samples = {row['sample']: row['source'] for row in rows}
        if samples and len(samples) == len(rows) and plan['samples'] == samples:
            return apk.lower()
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        # Missing metadata must not discard the measurements of a finished run.
        pass
    return None


def compare_runs(baseline, report, output):
    old, new = read(baseline), read(report)
    if old['timing'] != new['timing']:
        raise ValueError('clock methods differ')
    first, last = latency_metrics(old), latency_metrics(new)
    before_apk, after_apk = _android_build(baseline, old), _android_build(report, new)
    same_apk = before_apk is not None and before_apk == after_apk
    # Every four-device fan-out includes at least one phone. A changed APK
    # may use a different viewport test, even with identical clock settings.
    scope = dict(before_apk_sha256=before_apk, after_apk_sha256=after_apk,
                 android_visible_delta_enabled=same_apk)
    metrics = {}
    for key, a in first.items():
        b = last[key]
        delta = None
        phone_visibility = key.endswith(('/all_visible_ms', '->U-A/visible_ms', '->V-A/visible_ms'))
        if ((same_apk or not phone_visibility) and a['n'] and b['n']
                and not a['missing'] and not b['missing']):
            delta = b['median_ms'] - a['median_ms']
        metrics[key] = dict(before=a, after=b, median_change_ms=delta)
    write_new(output, dict(formal_case_passed=False, timing=old['timing'], baseline_sha256=sha(baseline),
                          report_sha256=sha(report), visibility_scope=scope, metrics=metrics))
