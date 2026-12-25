"""Read-only S1/S2 audit for the local four-client acceptance fixture.

Use --baseline prior.json to measure the delta. --expected-count refers to
new envelopes since that baseline, or the entire inventory without one.
The fixture's four credential files are never opened.
"""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import uuid

if __package__:
    from . import acceptance_evidence as ev
else:
    import acceptance_evidence as ev


ROLES = {'U-A', 'U-W', 'V-A', 'V-W'}


def require(ok):
    if not ok:
        raise ValueError('unexpected fixture scope or evidence')


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def snapshot(root, name, tmp):
    src = (root / f'{name}.sqlite3').resolve(strict=True)
    require(src.parent == root)
    target = tmp / f'{name}.sqlite3'
    with closing(sqlite3.connect(src.as_uri() + '?mode=ro', uri=True, timeout=3)) as live:
        live.execute('PRAGMA query_only=ON')
        with closing(sqlite3.connect(target)) as copy:
            live.backup(copy)
            copy.execute('PRAGMA journal_mode=DELETE')
    return target


def members(database):
    _, db = ev.db_read(database)
    roles = {}
    owners = {}
    with closing(db):
        for row in db.execute("SELECT value FROM ha_objects WHERE kind='device_member'"):
            member = ev.loads(row[0])
            cert = member['certificate']
            device = cert['device_id']
            key = cert['device_contact']['key_id']
            require(device in ROLES and key not in roles and member['active'] is True)
            roles[key] = device
            require(owners.setdefault(device[0], member['owner_key_id']) == member['owner_key_id'])
    require(len(roles) == 4 and set(roles.values()) == ROLES and len(set(owners.values())) == 2)
    return roles


def verify(name, data, roles, native, *, retain_binding=False):
    inventory = {}
    bindings = {}
    totals = Counter()
    per_device = {r: dict(sent=0, incoming=0, mirrors=0, received=Counter(), verified_delivered=0)
                  for r in sorted(ROLES)}
    unresolved = []
    for row in data['records']:
        binding = ev.binding(row['binding'])
        sender = roles[binding['sender_key_id']]
        recipient = roles[binding['recipient_key_id']]
        envelope = str(uuid.UUID(binding['envelope_id']))
        require(envelope == binding['envelope_id'] and envelope not in inventory and sender != recipient)
        state = row['observed_state']
        require(state in ('delivered', 'pending', 'expired', 'rejected', 'deferred'))
        totals[state] += 1
        per_device[sender]['sent'] += 1
        per_device[recipient]['received'][state] += 1
        per_device[recipient]['mirrors' if sender[0] == recipient[0] else 'incoming'] += 1
        valid = False
        reason = 'missing_result_or_contact'
        if row['result'] and row['contact']:
            try:
                result = native.call(op='verify_result', result=row['result'], contact=row['contact'],
                                     binding=binding)
                valid = (row['terminal'] and result['outcome'] == state == 'delivered'
                         and int(result['received_at']) < int(binding['not_after']))
                reason = 'not_terminal_delivered_before_expiry'
            except ValueError:
                reason = 'invalid_recipient_signature_or_binding'
        if valid:
            per_device[recipient]['verified_delivered'] += 1
        else:
            unresolved.append(dict(sender=sender, recipient=recipient, envelope_id=envelope,
                                   state=state, reason=reason))
        bindings[envelope] = binding
        inventory[envelope] = dict(sender=sender, recipient=recipient, state=state,
                                   sha256=fingerprint(row), verified_delivered=valid)
        if retain_binding:
            # A successful receipt changes the row digest. The original sender,
            # target, operation, ciphertext digest and deadline must not change.
            inventory[envelope]['binding_sha256'] = fingerprint(binding)
    return dict(node=name, applied_index=int(data['scope']['applied_index']),
                binding_set_sha256=fingerprint(bindings), snapshot_sha256=data['source_sha256'], envelopes=len(inventory), states=totals,
                verified_delivered=len(inventory) - len(unresolved), unresolved=unresolved,
                devices=per_device, inventory=inventory)


def audit(ready_path, native_path, baseline=None, expected_count=None, *, device_keys=None):
    ready_path = ready_path.resolve(strict=True)
    require(ready_path.name == 'ready.json' and (expected_count is None or expected_count >= 0))
    raw_ready = ready_path.read_bytes()
    ready_hash = hashlib.sha256(raw_ready).hexdigest()
    ready = ev.loads(raw_ready.decode('utf-8-sig'))
    root = Path(ready['db_root']).resolve(strict=True)
    require(root.parent.name == 'ha-runtime-test' and root.name.isdecimal())
    config = ready['config']
    require(ready['cluster_id'] == config['cluster_id'] and ready['cluster_id'].startswith('lab-'))
    native = ev.NativeVerifier(native_path)
    native.call(op='verify_config', config=config, admin_public=ready['admin_public'],
                now=str(time.time_ns() // 1_000_000))
    incarnations = {n['node_id']: n['node_incarnation'] for n in config['business_nodes']}
    require(set(incarnations) == {'S1', 'S2'})
    # SQLite's backup API takes a consistent image including committed WAL
    # frames. Keep snapshots transient and inside the ACL-restricted lab.
    for attempt in range(8):
        with tempfile.TemporaryDirectory(dir=ready_path.parent) as tmp:
            snaps = {n: snapshot(root, n, Path(tmp)) for n in ('S1', 'S2')}
            roles = members(snaps['S1'])
            require(members(snaps['S2']) == roles)
            if device_keys is not None:
                require(device_keys == {role: key for key, role in roles.items()})
            data = {n: ev.collect('server', path, n, ready['cluster_id'], 'live-audit')
                    for n, path in snaps.items()}
        for n, dataset in data.items():
            scope = dataset['scope']
            require(scope['cluster_id'] == ready['cluster_id'] and scope['node_id'] == n
                    and scope['control_generation'] == config['control_generation']
                    and scope['node_incarnation'] == incarnations[n])
        if data['S1']['scope']['applied_index'] == data['S2']['scope']['applied_index']:
            break
        if attempt < 7:
            time.sleep(0.25)
    nodes = {n: verify(n, ds, roles, native, retain_binding=device_keys is not None)
             for n, ds in data.items()}
    first, second = nodes['S1'], nodes['S2']
    current = first['inventory']
    other = second['inventory']
    aligned = (first['applied_index'] == second['applied_index'] and current == other
               and first['binding_set_sha256'] == second['binding_set_sha256'])
    differences = dict(missing_on_s1=sorted(other.keys() - current.keys()),
                       missing_on_s2=sorted(current.keys() - other.keys()),
                       mismatch=sorted(k for k in current.keys() & other.keys() if current[k] != other[k]))
    previous = {}
    baseline_hash = None
    if baseline:
        baseline = baseline.resolve(strict=True)
        require(baseline.stem.upper() not in ROLES and baseline.suffix.lower() == '.json')
        raw_baseline = baseline.read_bytes()
        baseline_hash = hashlib.sha256(raw_baseline).hexdigest()
        prior = ev.loads(raw_baseline.decode('utf-8-sig'))
        require(prior['ready_sha256'] == ready_hash and prior['aligned'] is True
                and prior['replicas']['S1']['applied_index'] <= first['applied_index'])
        previous = prior['replicas']['S1']['inventory']
        require(previous == prior['replicas']['S2']['inventory']
                and all(str(uuid.UUID(k)) == k for k in previous))
    added = sorted(current.keys() - previous.keys())
    changed = sorted(k for k in current.keys() & previous.keys() if current[k] != previous[k])
    removed = sorted(previous.keys() - current.keys())
    regressions = [k for k in changed if previous[k]['verified_delivered']]
    verified = bool(added and aligned and not removed and not regressions
                    and all(not n['unresolved'] for n in nodes.values())
                    and (expected_count is None or expected_count == len(added)))
    return dict(schema_version=1, ready_sha256=ready_hash, native_sha256=native.sha256,
                baseline_sha256=baseline_hash, differences=differences,
                observed_at_ms=time.time_ns() // 1_000_000, aligned=aligned,
                observed_deliveries_verified=verified, formal_case_passed=False,
                expected_count=expected_count, added=added, changed=changed, removed=removed,
                regressions=regressions, replicas=nodes,
                limitations=['Only observed local mailbox rows, no proof of missing sends or UI timing.',
                             'A valid result proves the recipient signature, not physical storage.'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('ready', 'native', 'out'):
        parser.add_argument('--' + flag, type=Path, required=True)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--expected-count', type=int)
    args = parser.parse_args()
    try:
        result = audit(args.ready, args.native, args.baseline, args.expected_count)
        ev.write_new(args.out, result)
        print(json.dumps(dict(aligned=result['aligned'], new=len(result['added']),
                              verified=result['observed_deliveries_verified'],
                              nodes={n: {k: node[k] for k in ('applied_index', 'envelopes', 'verified_delivered')}
                                     for n, node in result['replicas'].items()})))
        return 0 if result['observed_deliveries_verified'] else 1
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        print('Replica audit failed: ' + type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
