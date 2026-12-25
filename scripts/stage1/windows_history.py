"""Read-only four-role reconciliation after one or more Windows recoveries.

Pass independent file digests for the last full batch, its zero-send CHECK
and every Windows restart snapshot in chronological order. The latest batch
may itself be the last snapshot. No ID, time or event is reconstructed from
the later inspection. Only the original snapshot can cover its own recipient
in lieu of a missing Windows receive event. Missing renders remain missing.

This validates captured signature verdicts, not deployment or signatures.
It does not replace N1/N3, stop/hold evidence or physical display checks.
"""
from dataclasses import dataclass
from pathlib import Path
import re

from . import windows_persistence as persistence


backlog = persistence.backlog
archive, history, require = backlog.archive, backlog.history, backlog.require
LATEST_FILES = ('plan.json', 'before.json', 'after.json', 'events.json')
CHECK_FILES = ('plan.json', 'before.json', 'after.json', 'U-W-inspect.json', 'V-W-inspect.json')


@dataclass(frozen=True)
class Snapshot:
    batch: Path
    case: str
    target: str
    expected_sha256: dict


def _consistent_build(reference, plan, *, check=False):
    require(reference['build'] == plan['build'])
    require(archive.build_hashes(reference) == archive.build_hashes(plan))
    if not check or plan['apk_sha256'] is not None:
        require(reference['apk_sha256'] == archive.hash_value(plan['apk_sha256']))


def _audit_pair(data, pins, count):
    before, after = data['before.json'], data['after.json']
    prior = archive.audit_inventory(before)
    require(before['baseline_sha256'] is None and before['expected_count'] is None)
    require(before['added'] == sorted(prior) and not before['replicas']['S1']['unresolved'])
    require(before['observed_deliveries_verified'] is bool(prior))
    require(before['removed'] == before['changed'] == before['regressions'] == [])
    archive.hash_value(before['ready_sha256'])
    require(archive.build_hashes(data['plan.json'])['envelope_ffi.dll'] == before['native_sha256'])
    inventory = archive.delta(before, after, prior, pins['before.json'], count * 3)
    head, binding = backlog._audit_details(before, prior)
    next_head, next_binding = backlog._audit_details(after, inventory)
    require(len(after['added']) == count * 3 and after['observed_deliveries_verified'] is bool(count))
    require(not any(after[k] for k in ('removed', 'changed', 'regressions')))
    require(before['observed_at_ms'] <= after['observed_at_ms'])
    require((next_head > head and binding != next_binding) if count else binding == next_binding)
    return inventory


def _continues(previous, before):
    """Intervening sends may add IDs. They cannot mutate earlier receipts."""
    require(previous['ready_sha256'] == before['ready_sha256'])
    require(previous['observed_at_ms'] <= before['observed_at_ms'])
    old, new = (a['replicas']['S1'] for a in (previous, before))
    require(old['applied_index'] <= new['applied_index'])
    if len(old['inventory']) == len(new['inventory']):
        require(old['binding_set_sha256'] == new['binding_set_sha256'])
    require(all(archive.equal(v, new['inventory'][k]) for k, v in old['inventory'].items()))


def _snapshot(spec, tag, data, pins, keys, sessions):
    role = spec.target
    samples, sibling, native = backlog._plan(data['plan.json'], tag, spec.case, role)
    _, current, waiting = backlog._pending(data, pins, len(samples), native, role)
    pending, after = data['pending.json'], data['after.json']
    prefix, events = data['pending-events.json'], data['events.json']
    messages = backlog._events(prefix, samples, current, pending['added'], keys, sibling, spec.case, role)
    require({messages[m][2][role] for m in samples} == waiting)
    final = _audit_pair(data, pins, len(samples))
    head, binding = backlog._audit_details(after, final)
    require(head > pending['replicas']['S1']['applied_index'])
    require(binding == pending['replicas']['S1']['binding_set_sha256'])
    require(after['observed_at_ms'] >= pending['observed_at_ms'] and final.keys() == current.keys())
    for eid, old in current.items():
        if eid in waiting:
            require(old['sha256'] != final[eid]['sha256'])
            old = dict(old, state='delivered', verified_delivered=True, sha256=final[eid]['sha256'])
        require(archive.equal(old, final[eid]))
    require(set(events) == backlog.ROLES)
    for d, rows in events.items():
        n = len(prefix[d])
        require(isinstance(rows, list) and archive.equal(rows[:n], prefix[d]))
        require(all(r['type'] != 'send' for r in rows[n:]))
    launch, ready, inspect, probe = (data[n] for n in persistence.files(role)[-4:])
    session, start = persistence._session(launch, ready, inspect, probe, keys[role])
    require(session not in sessions and all(r.get('mono_session') != session
            for rows in prefix.values() for r in rows))
    sessions.update([session, launch['previous_mono_session']])
    commits, _ = persistence._inspect(inspect, messages, samples, role, session, probe, start)
    recovered = events[role][len(prefix[role]):]
    persistence._visibility(recovered, role, messages, commits, session)
    return messages, commits, recovered


def _observations(events, messages, covered, frozen):
    result = {}
    for d, rows in events.items():
        if d not in archive.PC or not covered[d]:
            result[d] = history._observations(d, rows, messages)
            continue
        # Partition by exact recipient and marker. Apply the original strict
        # checker unchanged to everything outside that recipient's snapshots.
        markers = covered[d]
        require(archive.equal([r for r in rows if r['text'] in markers], frozen[d]))
        stats = history._observations(d, [r for r in rows if r['text'] not in markers],
                                      {m: v for m, v in messages.items() if m not in markers})
        for m in markers:
            source = messages[m][0]
            require(source != d)
            stats['mirrors' if source[0] == d[0] else 'incoming'] += 1
        for r in frozen[d]:
            stats[r['type']] += 1
        stats['without_visible'] = len(messages) - stats['sent'] - stats['visible']
        result[d] = stats
    for d in archive.PC:
        result[d]['snapshot_commits'] = len(covered[d])
        result[d]['snapshot_only_commits'] = len(covered[d]) - sum(r['type'] == 'receive' for r in frozen[d])
        result[d]['snapshot_missing_visible'] = len(covered[d]) - sum(r['type'] == 'visible' for r in frozen[d])
    return result


def _original_envelopes(rows, known, *, reread=False):
    # The sender can persist any one of its three outbound envelopes. Once an
    # inspect captured that choice, subsequent reads must show the same ID.
    for row in rows:
        marker, eid = row['text'], row['envelope_id']
        if not reread:
            known.setdefault(marker, eid)
        if marker in known:
            require(known[marker] == eid)


def _reread(data, messages, devices, sessions, covered, original_ids):
    for d in archive.PC:
        inspect = data[d+'-inspect.json']
        session = inspect['session_id']
        require(re.fullmatch('[0-9a-f]{32}', session) and session not in sessions)
        sessions.add(session)
        devices[d]['preexisting'] = history._persisted(d, inspect, messages)
        _original_envelopes(inspect['messages'], original_ids[d], reread=True)
        for row in inspect['messages']:
            require(row['persistence'] is None and type(row['ack_replicated']) is bool)
            if row['text'] in covered[d]:
                require(row['ack_replicated'] is True)


def analyze(batch, check, *, expected_sha256, check_sha256, device_keys, snapshots):
    """Check one or more Snapshot objects and a later two-Windows restart."""
    try:
        batch, check = Path(batch).absolute(), Path(check).absolute()
        require(batch != check and batch.parent == check.parent)
        tag, last, pins = backlog._capture(batch, expected_sha256, LATEST_FILES)
        check_tag, restart, check_pins = backlog._capture(check, check_sha256, CHECK_FILES)
        require(re.fullmatch('CHECK[0-9]+', check_tag) and restart['plan.json']['samples'] == {})
        plan, events = last['plan.json'], last['events.json']
        _consistent_build(plan, restart['plan.json'], check=True)
        require(isinstance(plan['samples'], dict) and plan['samples'])
        inventory = _audit_pair(last, pins, len(plan['samples']))
        _audit_pair(restart, check_pins, 0)
        _continues(last['after.json'], restart['before.json'])
        history._audit(last['after.json'], restart['after.json'])
        messages = history._messages(events, inventory)
        added = set()
        for m, sender in plan['samples'].items():
            require(messages[m][0] == sender and re.fullmatch(f'LAB{tag}-[0-9]{{3}}-{sender}', m))
            added.update(messages[m][2].values())
        require(added == set(last['after.json']['added']))
        for d, rows in events.items():
            for row in rows:
                if row['type'] != 'send':
                    continue
                _, logical, targets = messages[row['text']]
                require(re.fullmatch('[0-9a-f]{32}', logical) and row.get('ok', True) is True)
                require(row.get('direction', 'outgoing') == 'outgoing')
                require(row['envelope_ids'] == {device_keys[r]: eid for r, eid in targets.items()})

        covered = {d: set() for d in archive.PC}
        frozen = {d: [] for d in archive.PC}
        original_ids = {d: {} for d in archive.PC}
        snapshots = tuple(snapshots)
        require(snapshots)
        sessions, seen, records = set(), set(), []
        previous = None
        for spec in snapshots:
            path = Path(spec.batch).absolute()
            require(path.parent == batch.parent and path != check and path not in seen)
            seen.add(path)
            name, data, hashes = backlog._capture(path, spec.expected_sha256, persistence.files(spec.target))
            _consistent_build(plan, data['plan.json'])
            if previous is not None:
                _continues(previous, data['before.json'])
            if path == batch:
                require(spec is snapshots[-1] and all(hashes[k] == v for k, v in pins.items()))
            for d, rows in data['events.json'].items():
                require(archive.equal(rows, events[d][:len(rows)]))
            original, commits, rendered = _snapshot(spec, name, data, hashes, device_keys, sessions)
            _original_envelopes(data[spec.target+'-inspect.json']['messages'], original_ids[spec.target])
            require(covered[spec.target].isdisjoint(commits))
            covered[spec.target].update(commits)
            frozen[spec.target].extend(rendered)
            _observations(data['events.json'], original, covered, frozen)
            previous = data['after.json']
            records.append(dict(case=spec.case, target=spec.target, samples=len(commits), input_sha256=hashes))
        if batch not in seen:
            _continues(previous, last['before.json'])
        devices = _observations(events, messages, covered, frozen)
        sessions.update(r.get('mono_session') for rows in events.values() for r in rows)
        _reread(restart, messages, devices, sessions, covered, original_ids)
        return dict(scope='windows_history_snapshot_reconciliation_only', samples=len(messages),
                    verified=len(inventory), devices=devices, snapshots=records,
                    input_sha256=dict(batch=pins, check=check_pins), signature_source='pinned_replica_audits',
                    signatures_reverified=False, formal_case_passed=False, deployment_verified=False)
    except (AttributeError, IndexError, KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
        raise ValueError('invalid Windows history evidence') from None
