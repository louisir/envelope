"""Stage 1 speed diagnostics for one completed four-device lab batch.

Exit 0 means no diagnostic issues, 1 means findings were written, 2 means
invalid input or output. Never establishes real-screen or release acceptance.
"""
import argparse
from pathlib import Path

if __package__:
    from . import acceptance_live_archive as archive, acceptance_live_monotonic as timeline
    from . import acceptance_live_offline as offline, acceptance_live_cold_clock as cold_clock
    from .acceptance_evidence import write_new
    from .acceptance_live_stalls import local, require
else:
    import acceptance_live_archive as archive
    import acceptance_live_monotonic as timeline
    import acceptance_live_offline as offline
    import acceptance_live_cold_clock as cold_clock
    from acceptance_evidence import write_new
    from acceptance_live_stalls import local, require


ERRORS = offline.ERRORS + (IndexError, OverflowError, StopIteration)


def _report(network, issues, **fields):
    return dict(stage=1, scope='speed_diagnostics_only', network=network, n2='not_tested',
                deferred_networks=['N2'],
                physical_network_verified=False,
                formal_case_passed=False, real_screen_verified=False, issues=issues, **fields)


def _complete(dist):
    return dist['n'] == 100 and dist['missing'] == 0


def _feedback(dist):
    return _complete(dist) and timeline.valid_time(dist['max_ms']) and dist['max_ms'] <= 100


def online(audit, mono):
    """Use the worst of three targets per message, then P95 per sender."""
    require(mono['timing'] == 'monotonic_ms_offscreen' and set(mono['by_source']) == set(archive.ALL))
    issues = []
    if not (audit['aligned'] and audit['requested'] == 400 and
            audit['expected'] == audit['new'] == audit['verified'] == 1200 and
            not audit['removed'] and not audit['regressions']):
        issues.append('replica_reconciliation')
    for key in offline.FIELDS:
        if audit['observed'][key] != 1200:
            issues.append('incomplete_'+key)
    duplicates = {d: {key: audit[d][key] for key in ('duplicate_envelopes', 'duplicate_logical_messages')}
                  for d in archive.PC}
    issues.extend(d+'/duplicates' for d, counts in duplicates.items() if any(counts.values()))
    if not all(audit['phones-stopped'][d] for d in archive.PHONES):
        issues.append('phone_cleanup')
    flags = audit.get('diagnostic_flags', [])
    # The wall-clock report marks individual late deliveries. Keep these
    # counts even when the corresponding sender's monotonic P95 is in range.
    if any(key != 'visible_ms_range' for key in audit['issues']) or any(
            flag != 'observed_issues' for flag in flags):
        issues.append('archive_findings')
    if audit.get('all_visible', {}).get('missing'):
        issues.append('incomplete_all_visible')
    if mono['invalid_indices']:
        issues.append('invalid_monotonic_samples')
    for d, series in mono['by_source'].items():
        if series['samples'] != 100 or any(not _complete(series[k]) for k in ('lower', 'upper', 'queue')):
            issues.append(d+'/incomplete')
        if series['ambiguous_order']:
            issues.append(d+'/ambiguous_order')
        if not _feedback(series['feedback']):
            issues.append(d+'/feedback')
        p95 = series['upper']['p95_ms']
        if p95 is None or p95 > 1000:
            issues.append(d+'/visible_p95')
    cold = audit.get('backlog', {})
    if cold.get('automatic_only') is not True:
        issues.append('automatic_cold_start_unproven')
    for d in archive.PHONES:
        row = cold.get('devices', {}).get(d)
        if not (row and row['complete'] and not row['duplicate_stores'] and
                row['pending'] == row['stored'] == row['verified'] == row['ack_events'] == 100 and
                row['last_store_ms'] is not None and 0 <= row['last_store_ms'] <= 10000):
            issues.append(d+'/cold_start')
    return _report('N1', issues, timing=mono['timing'], by_source=mono['by_source'], cold=cold,
                   invalid_indices=mono['invalid_indices'], observed=audit['observed'],
                   verified=audit['verified'], expected=audit['expected'], original_issues=audit['issues'],
                   windows_duplicates=duplicates, wall_metrics=audit.get('metrics'),
                   diagnostic_flags=flags, wall_all_visible=audit.get('all_visible'),
                   wall_all_visible_in_1s=audit.get('all_visible_in_1s'))


def outage(result):
    """N3 measures storage after resume. Preserve list, tile and ACK times separately."""
    target, sender = result['offline'], result['source']
    require(sender in archive.ALL and target in result['by_target']
            and set(result['by_target']) == set(archive.ALL)-{sender})
    issues = []
    pending, relay = result['pending'], result['relay']
    if (result['driver_failure'] or result['samples'] != 100 or result['verified'] != 300 or
            pending['pending'] != 100 or pending['verified'] != 200 or not result['binding_digest_matched']):
        issues.append('replica_or_driver')
    if not (result['duration_sufficient'] and result['elapsed_ms'] >= 1800000 and
            relay['pending_digest_checked'] and relay['rejections_verified'] and
            relay.get('post_restore_check_ms', 0) >= 32000):
        issues.append('outage_evidence')
    if not _feedback(result['feedback_ms']):
        issues.append(sender+'/feedback')
    if not _complete(result['queue_ms']):
        issues.append(sender+'/queue')
    clock, recovery = result['monotonic'], result['recovery']
    if (not clock['probes'] or clock['ambiguous_order'] or clock['before_restore'] or
            recovery['before_restore'] or not _complete(clock['upper']) or not _complete(clock['lower'])):
        issues.append(target+'/recovery_clock')
    last = clock['last_store_upper_ms']
    if not timeline.valid_time(last) or last > 10000:
        issues.append(target+'/last_store_upper')
    for d, row in result['by_target'].items():
        if row['verified'] != 100 or row['duplicates'] or row['invalid_order']:
            issues.append(d+'/delivery')
        for key in ('stored_ms', 'ack_ms'):
            if not _complete(row[key]):
                issues.append(d+'/incomplete_'+key)
        if d == target and d in archive.PHONES:
            # The active list can contain all 100 messages without painting
            # all rows in a finite viewport. Do not synthesize visible events.
            projection = row.get('list_projection')
            if not projection or not all(_complete(projection[k]) for k in
                    ('from_restore_ms', 'from_store_mono_ms', 'monotonic_upper_ms')):
                issues.append(d+'/list_projection')
        elif not _complete(row['visible_ms']):
            issues.append(d+'/incomplete_visible_ms')
    return _report('N3', issues, source=sender, offline=target, samples=result['samples'],
                   timing='monotonic_store_upper_and_wall_diagnostics', verified=result['verified'],
                   driver_failure=result['driver_failure'], duration_sufficient=result['duration_sufficient'],
                   binding_digest_matched=result['binding_digest_matched'],
                   pending={k: pending[k] for k in ('pending', 'verified')},
                   elapsed_ms=result['elapsed_ms'], relay=relay, monotonic=clock, recovery=recovery,
                   by_target=result['by_target'], feedback_ms=result['feedback_ms'], queue_ms=result['queue_ms'],
                   geometric_missing=result['by_target'][target]['visible_ms']['missing'],
                   original_issues=result.get('original_click_issues', {}))


def analyze(batch):
    try:
        batch = local(Path(batch))
        if (batch/'outage.json').is_file():
            evidence = offline.analyze(batch)
            report = outage(evidence)
            hashes = evidence['input_sha256']
        else:
            evidence = archive.prepare(batch)['audit']
            timing = timeline.analyze(batch)
            hashes = dict(evidence['input_sha256'])
            for name, digest in timing['input_sha256'].items():
                require(hashes.setdefault(name+'.json', digest) == digest)
            report = online(evidence, timing)
            if (batch/'pending-baseline.json').is_file() and not evidence.get('backlog', {}).get('interrupted'):
                cold = cold_clock.analyze(batch)
                for name, digest in cold['input_sha256'].items():
                    require(hashes.setdefault(name, digest) == digest)
                report['cold_monotonic'] = cold
                report['issues'].extend(cold['issues'])
        report.update(input_sha256=hashes, windows=evidence['windows'], android=evidence['android'])
        return report
    except ERRORS:
        raise ValueError('invalid stage 1 diagnostic input') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = local(args.out)
        require(not output.is_relative_to(local(args.batch)))
        report = analyze(args.batch)
        write_new(output, report)
        return int(bool(report['issues']))
    except ERRORS:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
