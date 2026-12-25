"""Offline reconciliation of a stopped MD-15/18 phone dispatch, drain and restart.

Only a fully confirmed prefix is supported. An unconfirmed intent, an
incomplete journal, or extra traffic requires separate investigation. The
captured replica audits are trusted inputs. This cannot establish timings,
new signature checks, continuous isolation, or a completed acceptance case.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from .. import acceptance_live_archive as archive, acceptance_live_history as history
from ..acceptance_evidence import loads, write_new
from ..acceptance_live_report import startup_backlog
from ..acceptance_live_stalls import local, source, require
from . import mixed_backlog as backlog, mixed_capture as capture, mixed_plan as plan
from .mixed_delivery import receipt

ERRORS = (AttributeError, IndexError, KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError)


def _identity(baseline, events, claim):
    """Reconstruct Contact.key_id from historical send maps and audited recipients."""
    inventory = archive.audit_inventory(baseline)
    keys = {}
    for rows in events.values():
        for row in rows:
            if row['type'] == 'send':
                for key, eid in row['envelope_ids'].items():
                    require(keys.setdefault(inventory[eid]['recipient'], key) == key)
    require(hashlib.sha256(capture._encode(keys)).hexdigest() == claim['identity_sha256'])
    capture.verify_baseline(baseline, events, keys)
    return keys


def _journal(raw, case, target, pins, planned, messages, attempted):
    require(raw.endswith(b'\n') and type(attempted) is int and 0 < attempted <= len(planned))
    rows = [loads(line) for line in raw.splitlines()]
    expected = [dict(action='reserve', case=case, target=target, inputs=pins),
                dict(action='stop-target', role=target)]
    sent = dict(list(planned.items())[:attempted])
    for index, (marker, sender) in enumerate(sent.items()):
        if case == 'MD-15' and index == 200:
            expected.extend(dict(action=action, role=target[0]+'-W')
                            for action in ('stop-sibling','restart-sibling'))
        role, logical, ids = messages[marker]
        require(role == sender and re.fullmatch('[0-9a-f]{32}', logical))
        payload = '\n'.join([logical, *sorted(ids.values())]).encode('ascii')
        expected.append(dict(action='intent', index=index, source=sender, marker=marker))
        expected.append(dict(action='online-confirmed', index=index, ids_sha256=hashlib.sha256(payload).hexdigest()))
    require(archive.equal(rows, expected))
    return sent


def _sessions(probes, case, target, count):
    """A failing last checkpoint may have stopped before publishing its observation."""
    checks = probes['checks']
    restart = case == 'MD-15' and count > 200
    sibling = target[0]+'-W'
    minimum = count + 2 + (2 if restart else 0)
    require(probes['formal_case_passed'] is False and len(probes['vm']) == count)
    require(len(checks) in (minimum, minimum+1))
    first = checks[0]['active']
    current = dict(first)
    previous = 0
    for i, check in enumerate(checks):
        stopped = set() if i < 2 else {target}
        if restart and i == 203:
            stopped.add(sibling)
        if restart and i == 204:
            new = check['active'][sibling]
            require(all(new[k] != current[sibling][k] for k in ('mono_session', 'pid')))
            current[sibling] = new
        require(type(check['at']) is int and check['at'] >= previous)
        previous = check['at']
        require(check['stopped'] == sorted(stopped) and set(check['active']) == backlog.ROLES - stopped)
        for role, state in check['active'].items():
            require(type(state['pid']) is int and state['pid'] > 0 and state == current[role])
            require(re.fullmatch('[0-9a-f]{32}', state['mono_session']))
        require(len({s['mono_session'] for s in current.values()}) == 4)
    return first, current


def _check_clocks(rows, count):
    require(isinstance(rows, list) and len(rows) == count)
    for low, high, elapsed in rows:
        require(all(type(value) is int for value in (low, high, elapsed)))
        require(0 <= high-low <= 500 and elapsed >= 0 and abs(high-low-elapsed) <= 20)
        require(low <= 500 and high >= -500)


def _receipts(audits, hashes, target, count):
    before, cut, start, drained, restart, last = audits
    views = [archive.audit_inventory(a) for a in audits]
    meta = [backlog._audit_details(a, v) for a, v in zip(audits, views)]
    require(meta[0][1] != meta[1][1] and len({binding for _, binding in meta[1:]}) == 1)
    require(all(a[0] <= b[0] for a, b in zip(meta, meta[1:])))
    require(meta[0][0] < meta[1][0] and meta[2][0] < meta[3][0])
    require(all(a['observed_at_ms'] <= b['observed_at_ms'] for a, b in zip(audits, audits[1:])))
    require(all(a['ready_sha256'] == before['ready_sha256'] and a['native_sha256'] == before['native_sha256']
                for a in audits))
    pending = archive.delta(before, cut, views[0], hashes['original/before.json'], None)
    require(not cut['changed'] and not cut['removed'] and len(cut['added']) == 3*count)
    require(archive.equal(pending, archive.delta(cut, start, pending, hashes['original/interrupted-inventory.json'], 0)))
    final = archive.delta(start, drained, pending, hashes['recovery/before.json'], 0)
    require(final.keys() == pending.keys())
    waiting = {eid for eid in cut['added'] if pending[eid]['recipient'] == target}
    require(len(waiting) == count and set(drained['changed']) == waiting)
    for eid, old in pending.items():
        new = final[eid]
        if eid in waiting:
            require(old['state'] == 'pending' and not old['verified_delivered'])
            require(new['sha256'] != old['sha256'] and archive.equal(
                new, dict(old, state='delivered', verified_delivered=True, sha256=new['sha256'])))
        else:
            require(old['verified_delivered'] and archive.equal(new, old))
    require(restart['baseline_sha256'] is None and restart['expected_count'] is None)
    require(restart['added'] == sorted(final) and restart['observed_deliveries_verified'] is True)
    require(not any(restart[key] for key in ('changed','removed','regressions')))
    require(archive.equal(final, views[4]))
    require(archive.equal(final, archive.delta(restart, last, views[4], hashes['check/before.json'], 0)))
    return final, waiting


def _events(prestop, interrupted, drained, target, sent, messages, keys, sessions, waiting):
    first, latest = sessions
    positions = {marker: i for i, marker in enumerate(sent)}
    for role, old in prestop.items():
        current = interrupted[role]
        require(archive.equal(current[:len(old)], old))
        require(archive.equal(drained[role][:len(current)], current))
        if role == target:
            require(archive.equal(current, old))
            continue
        require(len(drained[role]) == len(current))
        rows = current[len(old):]
        require([r['text'] for r in rows if r['type'] == 'send'] == [m for m,d in sent.items() if d == role])
        for row in rows:
            marker = row['text']
            phase = first if positions[marker] < 200 else latest
            require(row['mono_session'] == phase[role]['mono_session'])
            if row['type'] == 'send':
                ids = messages[marker][2]
                require(row['envelope_ids'] == {keys[d]: eid for d, eid in ids.items()})
                require(row.get('ok', True) is True and row.get('direction', 'outgoing') == 'outgoing')
                require(type(row['click_mono_ms']) is int and type(row['queued_mono_ms']) is int
                        and 0 <= row['click_mono_ms'] <= row['queued_mono_ms'])
            else:
                sender, lid, ids = messages[marker]
                command = dict(logical_message_id=lid, envelope_ids={keys[role]: ids[role]})
                receipt(role, sender, row, command, keys, phase[role]['mono_session'])
        history._observations(role, current, messages)
    target_rows = drained[target][len(interrupted[target]):]
    session, = {r['mono_session'] for r in target_rows}
    require(re.fullmatch('[0-9a-f]{32}', session))
    require(all(session != probe['mono_session'] for phase in sessions for probe in phase.values()))
    require(all(r.get('mono_session') != session for r in prestop[target]))
    stamps, seen = {}, Counter()
    for row in target_rows:
        marker, kind = row['text'], row['type']
        require(kind in ('stored','ack','visible','receive') and marker in sent and row['envelope_id'] in waiting)
        sender, lid, ids = messages[marker]
        command = dict(logical_message_id=lid, envelope_ids={keys[target]: ids[target]})
        receipt(target, sender, row, command, keys, session)
        stamp = row['stored_ms'], row['stored_mono_ms']
        require(stamps.setdefault(marker, stamp) == stamp)
        seen[marker, kind] += 1
        require(seen[marker, kind] == 1)
        if kind == 'ack':
            require(seen[marker,'stored'] == 1 and type(row['ack_ms']) is int)
    require(all(seen[m, k] == 1 for m in sent for k in ('stored','ack')))
    return sum(seen[m,'visible'] for m in sent)


def analyze(batch, recovery, check, *, case=None, target=None, journal_sha256=None):
    hashes = {}

    def read(folder, name):
        path = source(folder, name)
        require(path == folder/name)
        raw = path.read_bytes()
        hashes[labels[folder]+'/'+name] = hashlib.sha256(raw).hexdigest()
        return raw if name == plan.JOURNAL else loads(raw)

    try:
        batch, recovery, check = (local(Path(p)) for p in (batch, recovery, check))
        seal = batch.with_name('sealed-'+batch.name)
        labels = {batch:'original', recovery:'recovery', check:'check', seal:'claim'}
        require(len(labels) == 4 and batch.parent == recovery.parent == check.parent and local(seal) == seal)
        require(re.fullmatch('batch-[A-Z0-9]{2,16}', batch.name))
        tag = batch.name[6:]
        claim = read(seal,'claim.json')
        require(case is None or case == claim['case'])
        require(target is None or target == claim['target'])
        case, target = claim['case'], claim['target']
        require(target in archive.PHONES and claim['phase'] == 'claim' and claim['batch'] == batch.name)
        require(claim['run'] == batch.parent.name and claim['previous_sha256'] == {} and claim['formal_case_passed'] is False)
        require(archive.equal(claim['schema_version'], 1))
        require(not any((batch/n).exists() for n in (*backlog.FINAL_FILES[2:], 'mixed-summary.json')))
        failure = read(batch,'mixed-failure.json')
        require(failure['phase'] == 'dispatch' and failure['reconcile_before_retry'] is True
                and failure['formal_case_passed'] is False)
        probes = read(batch,'mixed-probes.json')
        count = probes['attempted']
        require(type(count) is int and count > 0)
        observed = failure['observed']
        require(all(observed[d] == 'captured' for d in backlog.ROLES))
        require(observed['aligned'] is True and observed['added'] == 3*count
                and observed['unresolved'] == dict(S1=count, S2=count))
        for folder in batch, recovery:
            require(archive.equal(read(folder,'phones-stopped.json'), dict.fromkeys(archive.PHONES, True)))
        before, original = read(batch,'before.json'), read(batch,'plan.json')
        prestop = read(batch,capture.PRESTOP)
        pins = {n: hashes['original/'+n] for n in ('plan.json','before.json')}
        require(claim['input_sha256'] == {**pins, capture.PRESTOP: hashes['original/'+capture.PRESTOP]})
        keys = _identity(before, prestop, claim)
        planned = plan.ordered_samples(case, target, tag)
        actual, sibling, native = backlog._plan(original, tag, case, target)
        require(actual == planned and before['native_sha256'] == native)
        require(not any(r['text'] in planned for rows in prestop.values() for r in rows))
        cut = read(batch,'interrupted-inventory.json')
        require(archive.equal(read(recovery,'plan.json'), dict(samples={}, target=target, recovery_only=True,
                              original_sha256=hashes['original/interrupted-inventory.json'])))
        start, drained = read(recovery,'before.json'), read(recovery,'after.json')
        restart, last = read(check,'before.json'), read(check,'after.json')
        final, waiting = _receipts((before, cut, start, drained, restart, last), hashes, target, count)
        _check_clocks(read(check,'vm-wall-checks.json'), 7)
        _check_clocks(probes['vm'], count)
        plan_check = read(check,'plan.json')
        require(plan_check['samples'] == {} and plan_check['build'] == original['build']
                and plan_check['hashes'] == original['hashes'])
        original_rows = {d:read(batch,d+'-interrupted.json') for d in backlog.ROLES}
        events = read(recovery,'events.json')
        messages = history._messages(events, final)
        sent = _journal(read(batch,plan.JOURNAL), case, target, pins, planned, messages, count)
        if journal_sha256 is not None:
            require(hashes['original/'+plan.JOURNAL] == journal_sha256)
        require({eid for m in sent for eid in messages[m][2].values()} == set(cut['added']))
        require({messages[m][2][target] for m in sent} == waiting)
        sessions = _sessions(probes, case, target, count)
        visible = _events(prestop, original_rows, events, target, sent, messages, keys, sessions, waiting)
        launch = read(recovery,target+'-launch.json')['host_ms']
        require(start['observed_at_ms'] <= launch <= drained['observed_at_ms'])
        stats = startup_backlog(start, drained, events, {target: launch}, read(recovery,'recovery-clocks.json'))
        stats.update(automatic_only=True, original=tag, n3_qualified=False)
        require(stats['devices'][target]['complete'] and archive.equal(stats, read(recovery,'backlog.json')))
        result = history.analyze(recovery, check)
        for name in ('events.json','after.json'):
            require(result['input_sha256']['batch/'+name] == hashes['recovery/'+name])
        for name in ('plan.json','after.json'):
            require(result['input_sha256']['check/'+name] == hashes['check/'+name])
        mirrors = sum(role == sibling for role in sent.values())
        return dict(formal_case_passed=False, timing_available=False, n3_qualified=False,
                    signatures_reverified=False, case=case, target=target, planned=len(planned),
                    confirmed=count, unissued=len(planned)-count, sources=dict(Counter(sent.values())),
                    new_sends=0, pending_before=count, previously_verified=2*count, newly_verified=count,
                    verified_batch_deliveries=3*count, prior_deliveries_unchanged=len(final)-3*count,
                    pending_after=0, incoming=count-mirrors, mirrors=mirrors, visible_events=visible,
                    missing_visible=count-visible, history=result, input_sha256=hashes,
                    pending_ids_sha256=hashlib.sha256(json.dumps(sorted(waiting), separators=(',',':')).encode()).hexdigest())
    except ERRORS:
        raise ValueError('inconsistent dispatch interruption evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('batch','recovery','check','out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--target', choices=archive.PHONES)
    parser.add_argument('--case', choices=('MD-15','MD-18'))
    parser.add_argument('--journal-sha256')
    args = parser.parse_args(argv)
    try:
        dest = local(args.out)
        batch = local(args.batch)
        roots = (batch, args.recovery, args.check, batch.with_name('sealed-'+batch.name))
        require(not any(dest.is_relative_to(local(p)) for p in roots))
        write_new(dest, analyze(batch, args.recovery, args.check, case=args.case,
                                target=args.target, journal_sha256=args.journal_sha256))
    except ERRORS:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
