"""Offline Android click-to-queue diagnostics for 100 planned sends.

Re-use the existing replica auditor's signature verdicts. Times are device
wall-clock estimates. A completed analysis never certifies acceptance.
"""
import argparse
from collections import Counter
import hashlib
from pathlib import Path
import re

if __package__:
    from . import acceptance_live_archive as archive, acceptance_live_offline as offline
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_outage import SENDER
    from .acceptance_live_report import distribution, summarize
    from .acceptance_live_stalls import local, require, source
else:
    import acceptance_live_archive as archive
    import acceptance_live_offline as offline
    from acceptance_evidence import loads, write_new
    from acceptance_live_outage import SENDER
    from acceptance_live_report import distribution, summarize
    from acceptance_live_stalls import local, require, source


PHASES = ('click', 'action', 'lookup', 'sealed', 'queued')
SEGMENTS = tuple(a+'_to_'+b+'_ms' for a, b in zip(PHASES, PHASES[1:]))
ERRORS = offline.ERRORS + (IndexError, OverflowError)


def _lan(read, hashes, plan, events, report, sent):
    """Bind the planned sends to the actual audited delta, including partial runs."""
    samples = plan['samples']
    clocks = archive.clock_data(read('clocks.json'), archive.ALL)
    before, after = read('before.json'), read('after.json')
    archive.hash_value(before['ready_sha256'])
    require(before['native_sha256'] == plan['hashes']['envelope_ffi.dll']
            and before['baseline_sha256'] is None and before['expected_count'] is None)
    prior = archive.audit_inventory(before)
    inventory = archive.delta(before, after, prior, hashes['before.json'], 3*len(samples))
    require(not after['removed'] and not after['regressions'])
    envelopes = []
    for marker, event in sent.items():
        ids = event['envelope_ids']
        require(isinstance(ids, dict) and len(ids) == 3)
        sender = samples[marker]
        require({inventory[eid]['sender'] for eid in ids.values()} == {sender})
        require({inventory[eid]['recipient'] for eid in ids.values()} == set(archive.ALL) - {sender})
        envelopes.extend(ids.values())
    require(Counter(envelopes) == Counter(after['added']))
    offsets = {d: clock['offset'] for d, clock in clocks.items()}
    expected = summarize(events, samples, after, offsets)
    expected.update(events_sha256=hashes['events.json'], replica_audit_sha256=hashes['after.json'])
    require(archive.equal(report, expected))


def _inputs(batch, device):
    require(device in archive.PHONES)
    hashes = {}

    def read(name):
        path = source(batch, name)
        require(path == batch/name)
        raw = path.read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
        return loads(raw)

    plan, events, report = read('plan.json'), read('events.json'), read('report.json')
    samples = plan['samples']
    require(batch.name.startswith('batch-'))
    tag = batch.name[6:]
    require(re.fullmatch('[A-Z0-9]{2,16}', tag))
    archive.build_hashes(plan)
    archive.hash_value(plan['apk_sha256'])
    interrupted = (batch/'outage.json').is_file()
    roles = (device,) if interrupted else archive.ALL
    expected = {f'LAB{tag}-{i:03d}-{d}': d for i in range(100) for d in roles}
    require(isinstance(samples, dict) and list(samples.items()) == list(expected.items()))
    require(set(events) == set(archive.ALL))
    sent, logical = {}, set()
    for d, records in events.items():
        for event in records:
            marker = event.get('text')
            if marker not in samples:
                continue
            if event['type'] != 'send':
                for key in offline.FIELDS:
                    require(event.get(key) is None or offline.mono.valid_time(event[key]))
                continue
            key = event['logical_message_id']
            require(isinstance(key, str) and key.strip() and key not in logical)
            require(d == samples[marker] and marker not in sent)
            require(all(offline.mono.valid_time(event[k]) for k in ('click_ms', 'queued_ms')))
            logical.add(key)
            sent[marker] = event

    excluded = None
    if interrupted:
        # Bind the role to the pending signed inventory, actual send interval
        # and all event IDs via the existing N3 verifier. Pin the bytes we
        # use below to that same verification, even if files changed mid-read.
        evidence = offline.analyze(batch)
        excluded = evidence['offline']
        require(evidence['source'] == SENDER[excluded] == device)
        require(all(evidence['input_sha256'][k] == v for k, v in hashes.items()))
        hashes = evidence['input_sha256']
    else:
        _lan(read, hashes, plan, events, report, sent)
    return plan, report, sent, hashes, excluded


def _sample(row, event, targets):
    times = [event.get(p+'_ms') for p in PHASES]
    present = [v for v in times if v is not None]
    require(all(offline.mono.valid_time(v) for v in present))
    reversed_order = present != sorted(present)
    item = dict(queue_ms=row.get('queue_ms'), feedback_ms=row.get('feedback_ms'),
                reversed_order=reversed_order, targets={d: None for d in targets})
    for name, a, b in zip(SEGMENTS, times, times[1:]):
        item[name] = b-a if not reversed_order and a is not None and b is not None else None
    for delivery in row['deliveries']:
        target = delivery['target']
        if target in targets:
            v = delivery.get('visible_ms')
            item['targets'][target] = v if offline.mono.valid_time(v) else None
    return item


def _visibility(rows, targets):
    # The last online target is measured per message. If an observation is
    # missing we can still prove a breach from another observed slow target.
    visible, residual, slow = [], [], []
    unknown = 0
    for row in rows:
        values = [row['targets'][t] for t in targets]
        latest = max(values) if None not in values else None
        queue = row['queue_ms']
        visible.append(latest)
        residual.append(latest-queue if latest is not None and offline.mono.valid_time(queue) else None)
        if any(t is not None and t > 1000 for t in values):
            slow.append(row['click_to_action_ms'])
        elif latest is None:
            unknown += 1
    return dict(visible_ms=distribution(visible), visible_minus_queue_ms=distribution(residual),
                visible_before_queue=sum(t is not None and t < 0 for t in residual),
                over_1s=len(slow), over_1s_unknown=unknown,
                over_1s_action_ge_500ms=sum(t is not None and t >= 500 for t in slow),
                over_1s_action_missing=slow.count(None))


def _group(rows, targets):
    stages = {k: distribution([r[k] for r in rows]) for k in (*SEGMENTS, 'feedback_ms', 'queue_ms')}
    return dict(samples=len(rows), reversed_phase_order=sum(r['reversed_order'] for r in rows),
                **stages, **_visibility(rows, targets),
                by_target={d: _visibility(rows, [d]) for d in targets})


def analyze(batch, device):
    try:
        plan, report, sent, hashes, excluded = _inputs(local(Path(batch)), device)
        targets = [d for d in archive.ALL if d not in (excluded, device)]
        selected = [r for r in report['rows'] if r['source'] == device]
        require(len(selected) == 100)
        rows = [_sample(r, sent.get(r['sample'], {}), targets) for r in selected]
        groups = [dict(first_index=i, last_index=i+24, **_group(rows[i:i+25], targets))
                  for i in range(0, 100, 25)]
        return dict(formal_case_passed=False, timing=report['timing'], source=device, offline=excluded,
                    online_targets=targets, windows=plan['build'], android=plan['apk_sha256'],
                    offsets_ms=report['offsets_ms'], input_sha256=hashes, samples=len(rows),
                    missing_sends=sum(r['send_count'] == 0 for r in selected),
                    verified=sum(d['verified'] for r in selected for d in r['deliveries']),
                    overall=_group(rows, targets), groups=groups)
    except ERRORS:
        raise ValueError('inconsistent Android action evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--device', choices=archive.PHONES, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(not local(args.out).is_relative_to(local(args.batch)))
        write_new(args.out, analyze(args.batch, args.device))
    except ERRORS:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
