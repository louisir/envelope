"""Archive a single offline liveNN/batch-TAG without copying sensitive logs.

Exit 0 means the archive was written, not that performance or acceptance
passed. The verifier checks previously captured audit evidence offline. It
does not access devices, raw databases, credentials, or a signing library.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
import uuid

if __package__:
    from . import acceptance_live_report as live
    from .acceptance_evidence import loads, write_new
else:
    import acceptance_live_report as live
    from acceptance_evidence import loads, write_new


PC = ('U-W', 'V-W')
PHONES = ('U-A', 'V-A')
ALL = PC + PHONES
BUILDS = {'Envelope.Windows.Acceptance.dll', 'Envelope.Windows.Core.dll',
          'Envelope.Windows.dll', 'envelope_ffi.dll'}


def check(condition):
    if not condition:
        raise ValueError('inconsistent batch evidence')


def equal(first, second):
    # Python considers False == 0. The archived wire types must match too.
    return json.dumps(first, sort_keys=True, allow_nan=False) == json.dumps(second, sort_keys=True, allow_nan=False)


def hash_value(value):
    check(isinstance(value, str) and re.fullmatch('[0-9a-fA-F]{64}', value))
    return value


def build_hashes(plan):
    """v28 bundles the VM relay in the Windows publish captured by the driver."""
    build, hashes = plan['build'], plan['hashes']
    check(isinstance(build, str) and re.fullmatch('windows-live-v[0-9]+', build))
    version = int(build.removeprefix('windows-live-v'))
    expected = BUILDS | {'Envelope.Windows.LabRelay.dll'} if version >= 28 else BUILDS
    check(isinstance(hashes, dict) and set(hashes) == expected)
    return {name: hash_value(value) for name, value in hashes.items()}


def pending_sets(inventory):
    pending = {}
    for device in PHONES:
        ids = sorted(k for k, v in inventory.items() if v['state'] == 'pending' and v['recipient'] == device)
        pending[device] = hashlib.sha256(json.dumps(ids, separators=(',', ':')).encode()).hexdigest()
    return pending


def clock_data(data, roles):
    check(set(data) == set(roles))
    output = {}
    for d, item in data.items():
        rtt, offset = item['min_rtt'], item['offset']
        check(type(rtt) is int and 0 <= rtt <= 500 and type(offset) is int and abs(offset) <= 30_000)
        output[d] = dict(offset=offset, min_rtt=rtt)
        if d == 'U-W':
            check(offset == rtt == 0)
        else:
            probes = item['probes']
            check(isinstance(probes, list) and len(probes) == 7 and all(
                isinstance(pair, list) and len(pair) == 2 and all(type(v) is int for v in pair)
                for pair in probes) and min(probes) == [rtt, offset])
            output[d]['probes'] = probes
            if 'clock_timeouts' in item:
                check(d in PHONES and type(item['clock_timeouts']) is int and item['clock_timeouts'] == 1)
                output[d]['clock_timeouts'] = 1
    return output


def audit_inventory(audit):
    check(audit['formal_case_passed'] is False and audit['aligned'] is True)
    check(set(audit['replicas']) == {'S1', 'S2'}
          and audit['differences'] == dict(missing_on_s1=[], missing_on_s2=[], mismatch=[]))
    first, second = [audit['replicas'][n] for n in ('S1', 'S2')]
    inventory = first['inventory']
    check(equal(inventory, second['inventory']) and first['applied_index'] == second['applied_index'])
    states, unresolved = Counter(), set()
    for eid, row in inventory.items():
        check(str(uuid.UUID(eid)) == eid and row['sender'] in ALL and row['recipient'] in ALL
              and row['sender'] != row['recipient'] and type(row['verified_delivered']) is bool)
        hash_value(row['sha256'])
        state = row['state']
        check(state in ('delivered', 'pending', 'deferred', 'rejected', 'expired'))
        states[state] += 1
        if row['verified_delivered']:
            check(state == 'delivered')
        else:
            unresolved.add(eid)
    for name, node in zip(('S1', 'S2'), (first, second)):
        check(node['node'] == name and type(node['applied_index']) is int and node['applied_index'] >= 0)
        check(equal(node['states'], states) and type(node['envelopes']) is int
              and node['envelopes'] == len(inventory) and type(node['verified_delivered']) is int
              and node['verified_delivered'] == len(inventory) - len(unresolved))
        check(sorted(v['envelope_id'] for v in node['unresolved']) == sorted(unresolved))
    return inventory


def delta(before, after, prior, before_sha, expected):
    check(before['ready_sha256'] == after['ready_sha256']
          and before['native_sha256'] == after['native_sha256']
          and after['baseline_sha256'] == before_sha and equal(after['expected_count'], expected)
          and after['replicas']['S1']['applied_index'] >= before['replicas']['S1']['applied_index'])
    current = audit_inventory(after)
    added = sorted(current.keys() - prior.keys())
    changed = sorted(k for k in current.keys() & prior.keys() if current[k] != prior[k])
    removed = sorted(prior.keys() - current.keys())
    regressions = [k for k in changed if prior[k]['verified_delivered']]
    verified = bool(added and not removed and not regressions and not after['replicas']['S1']['unresolved']
                    and (expected is None or len(added) == expected))
    check(after['added'] == added and after['changed'] == changed and after['removed'] == removed
          and after['regressions'] == regressions and after['observed_deliveries_verified'] is verified)
    return current


def cold_stats(values, rtt):
    times = sorted(values)
    gaps = [b-a for a, b in zip(times, times[1:])]
    dist = live.distribution
    return dict(count=len(times), within_10s=sum(0 <= t <= 10000 for t in times),
                first_ms=min(times, default=None), p50_ms=dist(times)['median_ms'],
                p95_ms=dist(times)['p95_ms'], last_ms=max(times, default=None), rtt_ms=rtt,
                every_ten_ms=times[9::10], gap_median_ms=dist(gaps)['median_ms'],
                gap_p95_ms=dist(gaps)['p95_ms'], gap_max_ms=max(gaps, default=None))


def cold_capture(batch, read, hashes, before, prior, current, audit, flags):
    stopped = read('phones-stopped.json')
    check(all(type(stopped[d]) is bool for d in PHONES))
    audit['phones-stopped'] = {d: stopped[d] for d in PHONES}
    if not all(audit['phones-stopped'].values()):
        flags.append('phone_cleanup_incomplete')
    backlog = read('backlog.json')
    if backlog.get('interrupted'):
        # Recovery spanning another batch cannot be recomputed within this directory.
        flags.append('interrupted_recovery')
        return None
    last = next(i for i in reversed(range(45)) if (batch/f'recovery-{i}.json').is_file())
    snapshot = read(f'recovery-{last}.json')
    recovered = delta(before, snapshot, prior, hashes['before.json'], None)
    check(recovered.keys() == prior.keys() and all(current.get(k) == v for k, v in recovered.items()))
    clocks = clock_data(read('recovery-clocks.json'), ALL)
    launches = {d: read(d+'-launch.json')['host_ms'] for d in PHONES}
    events = read('recovery-events.json')
    summary = live.startup_backlog(before, snapshot, events, launches, clocks)
    summary['automatic_only'] = (batch/'pending-baseline.json').is_file()
    check(equal(backlog, summary))
    audit['backlog'] = summary
    if not summary['automatic_only']:
        return None
    baseline = read('pending-baseline.json')
    check(re.fullmatch('[A-Z0-9]{2,16}', baseline['source']) and baseline['per_phone'] == 100)
    sets = pending_sets(prior)
    check(sets == baseline['envelope_set_sha256'])
    audit['pending-baseline'] = dict(source=baseline['source'], sha256=hash_value(baseline['sha256']),
                                     per_phone=100, envelope_set_sha256=sets)
    stats = {}
    for device in PHONES:
        observed = summary['devices'][device]
        check(observed['pending'] == 100)
        if not observed['complete'] or observed['last_store_ms'] > 10_000:
            flags.append('cold_recovery_' + device)
        clock = clocks[device]
        ids = {k for k, v in prior.items() if v['state'] == 'pending' and v['recipient'] == device}
        values = [e['stored_ms'] - clock['offset'] - launches[device] for e in events[device]
                  if e['type'] == 'stored' and e.get('envelope_id') in ids]
        stats[device] = cold_stats(values, clock['min_rtt'])
    return dict(formal_case_passed=False, auto_recovery=summary, stats=stats,
                baseline=audit['pending-baseline'], source_sha256=hashes['recovery-events.json'])


def prepare(batch):
    tag = batch.name.removeprefix('batch-')
    run = batch.parent.name
    check(batch.name == 'batch-'+tag and re.fullmatch(r'[A-Z0-9]{2,16}', tag)
          and re.fullmatch('live[0-9]+', run))
    hashes = {}

    def read(name):
        path = batch/name
        check(path.resolve(strict=True) == path and path.is_file())
        raw = path.read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
        return loads(raw)

    plan = read('plan.json')
    samples = plan['samples']
    builds = build_hashes(plan)
    roles = ALL if plan['apk_sha256'] is not None else PC
    if roles == ALL:
        hash_value(plan['apk_sha256'])
    count = sum(v == 'U-W' for v in samples.values())
    check(1 <= count <= 100)
    expected = {f'LAB{tag}-{i:03d}-{d}': d for i in range(count) for d in roles}
    if roles == PC and len(samples) == len(expected)+1:
        expected[f'LAB{tag}-{count:03d}-V-W'] = 'V-W'
    check(samples == expected)
    before, after = read('before.json'), read('after.json')
    hash_value(before['ready_sha256'])
    check(before['native_sha256'] == builds['envelope_ffi.dll'] and before['baseline_sha256'] is None)
    prior = audit_inventory(before)
    check(before['expected_count'] is None and before['added'] == sorted(prior)
          and before['removed'] == before['regressions'] == before['changed'] == []
          and before['observed_deliveries_verified'] is bool(prior and not before['replicas']['S1']['unresolved']))
    current = delta(before, after, prior, hashes['before.json'], 3*len(samples))
    events = read('events.json')
    clocks = clock_data(read('clocks.json'), roles)
    check(set(events) == set(roles))
    result = live.summarize(events, samples, after, {d: v['offset'] for d, v in clocks.items()})
    result.update(events_sha256=hashes['events.json'], replica_audit_sha256=hashes['after.json'])
    check(equal(result, read('report.json')))
    sent = [e for d in roles for e in events[d]
            if e['type'] == 'send' and samples.get(e.get('text')) == d]
    check(Counter(k for e in sent for k in e['envelope_ids'].values()) == Counter(after['added']))
    by_text = {e['text']: e for e in sent}
    flags = []
    if (batch/'failure.json').exists():
        flags.append('driver_failure')
    if after['removed'] or after['regressions'] or result['issues'] or not after['observed_deliveries_verified']:
        flags.append('observed_issues')
    replicas = {name: {k: after['replicas'][name][k] for k in
                        ('applied_index', 'states', 'envelopes', 'verified_delivered')} for name in ('S1', 'S2')}
    audit = dict(batch=tag, run=run, formal_case_passed=False, windows=plan['build'],
                 build_hashes=builds, android=plan['apk_sha256'], audit_sha256=hashes['after.json'],
                 aligned=True, requested=len(samples), expected=result['expected'], observed=result['observed'],
                 verified=result['verified'], new=len(after['added']), removed=len(after['removed']),
                 regressions=len(after['regressions']), issues=Counter(x[2] for x in result['issues']),
                 replicas=replicas, clocks=clocks)
    for d in PC:
        inspection = read(d+'-inspect.json')
        messages = inspection['messages']
        check(all(type(m['preexisting']) is bool for m in messages)
              and equal(inspection['preexisting_count'], sum(m['preexisting'] for m in messages)))
        counts = dict(message_count=len(messages),
                      duplicate_envelopes=len(messages)-len({m['envelope_id'] for m in messages}),
                      duplicate_logical_messages=len(messages)-len({m['logical_message_id'] for m in messages}))
        check(inspection['ok'] is True and all(equal(inspection[k], v) for k, v in counts.items()))
        if counts['duplicate_envelopes'] or counts['duplicate_logical_messages']:
            flags.append('duplicates_'+d)
        new = [m for m in messages if not m['preexisting']]
        if Counter(m['text'] for m in new) != Counter(samples.keys()):
            flags.append('incomplete_store_'+d)
        if any(m['text'] not in by_text
               or m['logical_message_id'] != by_text[m['text']]['logical_message_id']
               or m['envelope_id'] not in by_text[m['text']]['envelope_ids'].values()
               or (samples[m['text']] != d and current[m['envelope_id']]['recipient'] != d) for m in new):
            flags.append('store_binding_'+d)
        if roles == PC:
            opposite = next(other for other in PC if other != d)
            counts['opposite_pc_visible'] = live.distribution([
                next((t.get('visible_ms') for t in r['deliveries'] if t['target'] == opposite), None)
                for r in result['rows'] if r['source'] == d])
        audit[d] = counts
    files = {'observations': result}
    if roles == PC:
        audit['pending_sets'] = pending_sets(current)
    else:
        cold = cold_capture(batch, read, hashes, before, prior, current, audit, flags)
        if cold:
            files['cold'] = cold
        audit['metrics'] = live.latency_metrics(result)
        slowest = []
        for row in result['rows']:
            times = [v.get('visible_ms') for v in row['deliveries']]
            slowest.append(max(times) if len(times) == 3 and all(v is not None and v >= 0 for v in times)
                           else None)
        audit['all_visible'] = live.distribution(slowest)
        audit['all_visible_in_1s'] = sum(v is not None and v <= 1000 for v in slowest)
    audit.update(diagnostic_flags=flags, input_sha256=hashes)
    files['audit'] = audit
    return files


def archive(batch, out):
    check(not any(str(p).startswith(('//', '\\\\')) for p in (batch, out)))
    batch, out = batch.resolve(strict=True), out.resolve()
    check(not out.is_relative_to(batch))
    files = prepare(batch)
    tag = files['audit']['batch']
    paths = {k: out/f'{tag}-{k}.json' for k in ('observations', 'cold', 'audit')}
    check(not any(p.exists() or p.is_symlink() for p in paths.values()))
    # Publish the audit last. Each open is exclusive even if another process raced the preflight.
    for kind, value in files.items():
        write_new(paths[kind], value)
    return files['audit']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = archive(args.batch, args.out)
        print(json.dumps({k: result[k] for k in ('batch', 'requested', 'verified', 'expected',
                                                'diagnostic_flags', 'formal_case_passed')}))
        return 0
    except (ValueError, TypeError, OSError, KeyError, AttributeError, IndexError, StopIteration,
            OverflowError, RecursionError) as exc:
        print('Offline archive rejected: ' + type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
