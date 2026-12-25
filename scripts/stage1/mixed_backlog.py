"""Read-only MD-15/MD-18 inventory and event checks, independent of N1/N3.

Capture plan.json, before.json, pending.json and pending-events.json before
resuming the target. Then capture after.json and events.json. Both later
replica audits use before.json as their baseline and expect three envelopes
per send. The event files are full four-device captures, including history.
For pending-events.json combine the target's sealed pre-stop events with
the three active clients' captures. Never wake the target to read its log.
Use a new liveNN/batch-TAG directory, with LAB{TAG}-{i:03d}-{role} labels
indexed from zero separately per source (continue through 109 in MD-15).

Supply *independently retained* SHA-256 values for those files and the four
device contact key IDs from the verified fixture. Never take either from an
untrusted batch. The replica auditor already verified the signatures against
bindings via the native library. Its inventories contain no raw signatures,
so this join cannot re-verify them or authenticate self-reported hashes.
The result cannot stand in for verified stop/restart, unlock, manual sync,
physical screen, duration, recovery timing or independent signature evidence.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

if __package__ == 'scripts.stage1':
    from .. import acceptance_live_archive as archive, acceptance_live_history as history
    from ..acceptance_evidence import loads
    from ..acceptance_live_stalls import local, require, source
else:
    import acceptance_live_archive as archive
    import acceptance_live_history as history
    from acceptance_evidence import loads
    from acceptance_live_stalls import local, require, source


PENDING_FILES = ('plan.json', 'before.json', 'pending.json', 'pending-events.json')
FINAL_FILES = PENDING_FILES + ('after.json', 'events.json')
ROLES = frozenset(archive.ALL)


def _capture(batch, pins, names):
    root = local(Path(batch))
    require(root == Path(batch).absolute() and re.fullmatch(r'live[0-9]+', root.parent.name))
    tag = re.fullmatch(r'batch-([A-Z0-9]{2,16})', root.name)
    require(tag and isinstance(pins, dict) and set(pins) == set(names))
    records, hashes = {}, {}
    for name in names:
        path = source(root, name)
        require(path == root / name)
        raw = path.read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
        require(hashes[name] == pins[name])
        records[name] = loads(raw)
    return tag[1], records, hashes


def _plan(plan, tag, case, target):
    require(case in ('MD-15', 'MD-18') and target in ROLES)
    archive.hash_value(plan['apk_sha256'])
    hashes = archive.build_hashes(plan)
    samples = plan['samples']
    require(isinstance(samples, dict))
    sibling, = [d for d in ROLES if d != target and d[0] == target[0]]
    peers = ROLES - {target, sibling}
    if case == 'MD-15':
        peer, = peers.intersection(samples.values())
        quota = {sibling: 110, peer: 110}
    else:
        quota = {sibling: 20, **{d: 50 for d in peers}}
    expected = {f'LAB{tag}-{i:03d}-{d}': d for d, n in quota.items() for i in range(n)}
    require(samples == expected)
    return expected, sibling, hashes['envelope_ffi.dll']


def _audit_details(audit, inventory):
    """Also bind the native verifier output, per-role totals and unresolved rows."""
    require(archive.equal(audit['schema_version'], 1))
    require(type(audit['observed_at_ms']) is int and audit['observed_at_ms'] > 0)
    totals = {d: dict(sent=0, incoming=0, mirrors=0, received=Counter(),
                      verified_delivered=0) for d in ROLES}
    unresolved = {}
    for eid, row in inventory.items():
        sender, recipient, state = row['sender'], row['recipient'], row['state']
        totals[sender]['sent'] += 1
        dest = totals[recipient]
        dest['mirrors' if sender[0] == recipient[0] else 'incoming'] += 1
        dest['received'][state] += 1
        if row['verified_delivered']:
            dest['verified_delivered'] += 1
        else:
            require(state == 'pending')
            unresolved[eid] = dict(sender=sender, recipient=recipient, envelope_id=eid,
                                   state=state, reason='missing_result_or_contact')
    first = audit['replicas']['S1']
    for node in audit['replicas'].values():
        archive.hash_value(node['snapshot_sha256'])
        require(archive.hash_value(node['binding_set_sha256']) == first['binding_set_sha256'])
        require(archive.equal(node['devices'], totals))
        require(archive.equal({r['envelope_id']: r for r in node['unresolved']}, unresolved))
    return first['applied_index'], first['binding_set_sha256']


def _pending(data, hashes, count, native, target):
    before, pending = data['before.json'], data['pending.json']
    previous = archive.audit_inventory(before)
    archive.hash_value(before['ready_sha256'])
    require(before['native_sha256'] == native and before['baseline_sha256'] is None)
    require(before['expected_count'] is None and before['added'] == sorted(previous))
    require(before['changed'] == before['removed'] == before['regressions'] == [])
    require(before['observed_deliveries_verified'] is bool(previous))
    require(not before['replicas']['S1']['unresolved'])
    head, previous_binding = _audit_details(before, previous)
    current = archive.delta(before, pending, previous, hashes['before.json'], 3 * count)
    next_head, pending_binding = _audit_details(pending, current)
    require(previous_binding != pending_binding)
    require(head < next_head and before['observed_at_ms'] <= pending['observed_at_ms'])
    require(not pending['changed'] and not pending['removed'] and len(pending['added']) == 3 * count)
    waiting = set()
    for eid in pending['added']:
        row = current[eid]
        if row['recipient'] == target:
            require(row['state'] == 'pending' and not row['verified_delivered'])
            waiting.add(eid)
        else:
            require(row['verified_delivered'])
    require(len(waiting) == count)
    return previous, current, waiting


def _events(events, samples, inventory, added, keys, sibling, case, target):
    """Bind raw device-key maps, even while one recipient lacks a receipt."""
    require(isinstance(keys, dict) and set(keys) == ROLES and len(set(keys.values())) == 4)
    require(all(re.fullmatch('[0-9a-f]{32}', key) for key in keys.values()))
    require(isinstance(events, dict) and set(events) == ROLES)
    messages, logical, seen, new = {}, set(), set(), set()
    for sender, rows in events.items():
        require(isinstance(rows, list))
        sent, sessions = [], []
        for row in rows:
            if row['type'] != 'send':
                continue
            text, lid = row['text'], row['logical_message_id']
            require(text.startswith('LAB') and text not in messages)
            require(re.fullmatch('[0-9a-f]{32}', lid) and lid not in logical)
            logical.add(lid)
            ids = row['envelope_ids']
            require(isinstance(ids, dict) and len(ids) == 3)
            targets = {d: ids[keys[d]] for d in ROLES - {sender}}
            for device, eid in targets.items():
                record = inventory[eid]
                require(record['sender'] == sender and record['recipient'] == device and eid not in seen)
                seen.add(eid)
            messages[text] = (sender, lid, targets)
            if text in samples:
                require(samples[text] == sender and row.get('ok', True) is True)
                require(row.get('direction', 'outgoing') == 'outgoing')
                click, queued = row['click_mono_ms'], row['queued_mono_ms']
                require(type(click) is int and type(queued) is int and 0 <= click <= queued)
                require(re.fullmatch('[0-9a-f]{32}', row['mono_session']))
                sent.append(text)
                sessions.append(row['mono_session'])
                new.update(targets.values())
        require(sent == [text for text, d in samples.items() if d == sender])
        if case == 'MD-15' and sender == sibling:
            # A new sender process is necessary but cannot prove actual exit.
            require(sessions[0] != sessions[100])
            require(sessions == [sessions[0]] * 100 + [sessions[100]] * 10)
    require(seen == inventory.keys() and new == set(added))
    for device, rows in events.items():
        kinds = ('stored', 'ack', 'visible', 'receive') if device in archive.PHONES else ('visible', 'receive')
        observed = set()
        for row in rows:
            if row['type'] != 'send':
                event = (row['type'], row['text'])
                require(row['type'] in kinds and event not in observed)
                observed.add(event)
                history._binding(messages, device, row)
                require(device != target or row['text'] not in samples)
    return messages


def _recovered(data, hashes, previous, current, waiting, messages):
    before, pending, after = (data[f'{name}.json'] for name in ('before', 'pending', 'after'))
    final = archive.delta(before, after, previous, hashes['before.json'], len(waiting) * 3)
    head, binding = _audit_details(after, final)
    require(head > pending['replicas']['S1']['applied_index'])
    require(pending['observed_at_ms'] <= after['observed_at_ms'])
    require(binding == pending['replicas']['S1']['binding_set_sha256'])
    require(after['observed_deliveries_verified'] is True and current.keys() == final.keys())
    for eid, old in current.items():
        if eid in waiting:
            require(old['sha256'] != final[eid]['sha256'])
            old = dict(old, state='delivered', verified_delivered=True, sha256=final[eid]['sha256'])
        require(archive.equal(old, final[eid]))
    events = data['events.json']
    require(set(events) == ROLES)
    for device, rows in events.items():
        prefix = data['pending-events.json'][device]
        require(isinstance(rows, list) and archive.equal(prefix, rows[:len(prefix)]))
        require(all(row['type'] != 'send' for row in rows[len(prefix):]))
        history._observations(device, rows, messages)


def _check(batch, case, target, expected_sha256, device_keys, final):
    try:
        names = FINAL_FILES if final else PENDING_FILES
        tag, data, hashes = _capture(batch, expected_sha256, names)
        samples, sibling, native = _plan(data['plan.json'], tag, case, target)
        prior, current, waiting = _pending(data, hashes, len(samples), native, target)
        messages = _events(data['pending-events.json'], samples, current, data['pending.json']['added'],
                           device_keys, sibling, case, target)
        mirrors = sum(d == sibling for d in samples.values())
        result = dict(scope='mixed_backlog_reconciliation_only',
                      case=case, target=target, samples=len(samples), sources=dict(Counter(samples.values())),
                      pending_before=len(waiting), incoming=len(samples) - mirrors, mirrors=mirrors,
                      previously_verified=2 * len(samples), input_sha256=hashes,
                      pending_ids_sha256=hashlib.sha256(
                          json.dumps(sorted(waiting), separators=(',', ':')).encode()).hexdigest(),
                      formal_case_passed=False, timing_available=False,
                      signature_source='pinned_replica_audits', signatures_reverified=False)
        if final:
            _recovered(data, hashes, prior, current, waiting, messages)
            visible = sum(row['type'] == 'visible' and row['text'] in samples
                          for row in data['events.json'][target])
            result.update(newly_verified=len(waiting), pending_after=0,
                          target_visible_events=visible, target_missing_visible=len(waiting) - visible)
        return result
    except (AttributeError, IndexError, KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
        raise ValueError('invalid mixed backlog evidence') from None


def verify_pending(batch, case, target, *, expected_sha256, device_keys):
    """Validate PENDING_FILES before release. This does not resume a client."""
    return _check(batch, case, target, expected_sha256, device_keys, False)


def analyze(batch, case, target, *, expected_sha256, device_keys):
    """Validate FINAL_FILES with the original pre-release pins and two new digests."""
    return _check(batch, case, target, expected_sha256, device_keys, True)
