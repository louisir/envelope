"""Strict offline audit of a drained four-device mailbox batch with read_sync.

Inputs are the immutable plan, two signed replica audit reports and per-role
event deltas. This never opens a device, client state file or relay database.
"""
import argparse
from collections import Counter
from pathlib import Path
import re
import sys
import uuid

if __package__:
    from .acceptance_evidence import loads, read, sha, write_new
else:
    from acceptance_evidence import loads, read, sha, write_new


ROLES = {'U-W', 'U-A', 'V-W', 'V-A'}
FIELDS = {'type', 'envelope_id', 'logical_message_id', 'read_count', 'read_set_sha256'}


def require(value, message):
    if not value:
        raise ValueError(message)


def inventory(audit, *, waiting_for=None):
    a, b = (audit['replicas'][name] for name in ('S1', 'S2'))
    require(audit['aligned'] is True and a['inventory'] == b['inventory']
            and a['applied_index'] == b['applied_index']
            and a['binding_set_sha256'] == b['binding_set_sha256']
            and a['unresolved'] == b['unresolved'], 'replica_mismatch_or_pending')
    if waiting_for is None:
        require(not a['unresolved'], 'replica_mismatch_or_pending')
    else:
        require(waiting_for in ROLES and a['unresolved']
                and all(row['recipient'] == waiting_for and row['state'] == 'pending'
                        for row in a['unresolved']), 'unexpected_pending_target')
    return a['inventory']


def reconcile(plan, events, controls, before, after, *, waiting_for=None, device_keys=None):
    require(plan and set(events) == set(controls) == ROLES and set(plan.values()) <= ROLES,
            'incomplete_scope')
    prior, current = inventory(before), inventory(after, waiting_for=waiting_for)
    if device_keys is not None:
        require(set(device_keys) == ROLES and len(set(device_keys.values())) == 4
                and all(re.fullmatch('[0-9a-f]{32}', k) for k in device_keys.values()), 'bad_device_keys')
    require(waiting_for not in plan.values(), 'offline_sender')
    require(before['ready_sha256'] == after['ready_sha256']
            and before['native_sha256'] == after['native_sha256']
            and after['observed_deliveries_verified'] is (waiting_for is None)
            and not after['removed'] and not after['changed'] and not after['regressions']
            and all(current.get(k) == v for k, v in prior.items()), 'baseline_changed')
    added = current.keys() - prior.keys()
    require(sorted(added) == sorted(after['added']), 'incorrect_delta')
    pending = set()
    for eid in added:
        row = current[eid]
        require(str(uuid.UUID(eid)) == eid, 'bad_envelope_id')
        if waiting_for is not None and row['recipient'] == waiting_for:
            require(row['state'] == 'pending' and row['verified_delivered'] is False,
                    'unexpected_early_delivery')
            pending.add(eid)
        else:
            require(row['verified_delivered'] is True and row['state'] == 'delivered',
                    'unverified_delivery')
    if waiting_for is not None:
        unresolved = after['replicas']['S1']['unresolved']
        require(len(unresolved) == len(pending)
                and {r['envelope_id'] for r in unresolved} == pending, 'pending_set_mismatch')

    business, logical, samples = set(), set(), set()
    for source, rows in events.items():
        for row in rows:
            if row['type'] != 'send':
                continue
            sample = row['text']
            require(plan.get(sample) == source and sample not in samples, 'unexpected_or_duplicate_send')
            samples.add(sample)
            key = source[0], row['logical_message_id']
            require(re.fullmatch('[0-9a-f]{32}', key[1]) and key not in logical, 'bad_business_id')
            logical.add(key)
            ids = list(row['envelope_ids'].values())
            require(len(ids) == 3 and set(ids) <= added and not business.intersection(ids)
                    and all(current[i]['sender'] == source for i in ids)
                    and {current[i]['recipient'] for i in ids} == ROLES - {source}, 'bad_business_fanout')
            if device_keys is not None:
                require(all(key == device_keys[current[eid]['recipient']]
                            for key, eid in row['envelope_ids'].items()), 'wrong_device_binding')
            business.update(ids)
    require(samples == set(plan), 'missing_planned_send')
    sent, applied = {}, {}
    for role, rows in controls.items():
        for row in rows:
            require(set(row) == FIELDS and row['type'] in ('read_sent', 'read_applied')
                    and type(row['read_count']) is int and 1 <= row['read_count'] <= 128
                    and re.fullmatch('[0-9a-f]{64}', row['read_set_sha256'])
                    and re.fullmatch('[0-9a-f]{32}', row['logical_message_id']), 'bad_control')
            eid = row['envelope_id']
            require(eid in added and eid not in business, 'foreign_or_reused_envelope')
            sender, recipient = current[eid]['sender'], current[eid]['recipient']
            require({sender, recipient} == {role[0] + '-A', role[0] + '-W'}, 'foreign_read_target')
            if row['type'] == 'read_sent':
                key = sender[0], row['logical_message_id']
                require(role == sender and eid not in sent and key not in logical, 'bad_read_sender')
                logical.add(key)
                side = sent
            else:
                require(role == recipient and eid not in applied, 'bad_read_recipient')
                side = applied
            side[eid] = row['logical_message_id'], row['read_count'], row['read_set_sha256']
    require((sent or waiting_for is not None)
            and {eid: item for eid, item in sent.items() if eid not in pending} == applied,
            'missing_or_mismatched_control')
    require(added == business | sent.keys(), 'unexplained_envelope')
    return dict(business_messages=len(plan), business_envelopes=len(business),
                phase='pending' if waiting_for is not None else 'closed',
                pending_business=len(business & pending), pending_read=len(sent.keys() & pending),
                read_envelopes=len(sent), read_references=sum(r[1] for r in sent.values()),
                read_by_sender=dict(Counter(current[eid]['sender'] for eid in sent)),
                observed_envelopes=len(added), formal_case_passed=False)


def audit(root):
    paths = ['plan.json', 'events.json', 'before.json', 'after.json']
    paths.extend(f'{role}/read-sync.jsonl' for role in sorted(ROLES))
    hashes = {name: sha(root/name) for name in paths}
    before, after = read(root/'before.json'), read(root/'after.json')
    require(after['baseline_sha256'] == hashes['before.json'], 'unbound_baseline')
    controls = {role: [loads(line) for line in (root/role/'read-sync.jsonl').read_text(
        encoding='utf-8-sig').splitlines() if line.strip()] for role in ROLES}
    result = reconcile(read(root/'plan.json')['samples'], read(root/'events.json'), controls,
                       before, after)
    require(all(sha(root/k) == v for k, v in hashes.items()), 'input_changed')
    return dict(result, sources_sha256=hashes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        write_new(args.out, audit(args.batch))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print('read ledger failed:', type(exc).__name__, file=sys.stderr)
        sys.exit(1)
