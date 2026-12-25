"""Reconcile an entire captured four-client history against a later read-only check.

Uses the two previously signed-result-verified replica audits. This offline
join neither re-verifies signatures nor infers missing UI or timing evidence.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
from pathlib import Path

if __package__:
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_archive import ALL, PC, PHONES, audit_inventory, equal, hash_value
    from .acceptance_live_monotonic import destinations
    from .acceptance_live_stalls import local, require, source
else:
    from acceptance_evidence import loads, write_new
    from acceptance_live_archive import ALL, PC, PHONES, audit_inventory, equal, hash_value
    from acceptance_live_monotonic import destinations
    from acceptance_live_stalls import local, require, source


def _audit(first, last):
    inventory = audit_inventory(first)
    require(inventory and equal(inventory, audit_inventory(last)))
    for field in ('ready_sha256', 'native_sha256'):
        require(hash_value(first[field]) == last[field])
    require(first['replicas']['S1']['applied_index'] <= last['replicas']['S1']['applied_index'])
    # The auditor reports observed_deliveries_verified only for nonempty deltas.
    require(equal(last['expected_count'], 0) and last['observed_deliveries_verified'] is False)
    require(all(last[key] == [] for key in ('added', 'changed', 'removed', 'regressions')))
    return inventory


def _messages(events, inventory):
    require(isinstance(events, dict) and set(events) == set(ALL))
    messages, used, logical_ids = {}, set(), set()
    for sender, rows in events.items():
        require(isinstance(rows, list))
        for row in rows:
            marker, logical = row['text'], row['logical_message_id']
            require(isinstance(marker, str) and marker.startswith('LAB'))
            require(isinstance(logical, str) and logical.strip())
            if row['type'] != 'send':
                continue
            require(marker not in messages and logical not in logical_ids)
            logical_ids.add(logical)
            targets = destinations(sender, row['envelope_ids'], inventory)
            require(used.isdisjoint(targets.values()))
            used.update(targets.values())
            messages[marker] = (sender, logical, targets)
    require(used == inventory.keys())
    return messages


def _binding(messages, device, row, *, inspect=False):
    sender, logical, targets = messages[row['text']]
    direction = 'outgoing' if sender[0] == device[0] else 'incoming'
    require(row['logical_message_id'] == logical and row['direction'] == direction)
    if sender == device:
        # A Windows sender persists one of the three outbound envelopes.
        require(inspect and row['envelope_id'] in targets.values())
    else:
        require(row['envelope_id'] == targets[device])


def _observations(device, rows, messages):
    phone = device in PHONES
    kinds = ('stored', 'ack', 'visible', 'receive') if phone else ('receive', 'visible')
    seen = defaultdict(set)
    totals = Counter()
    for row in rows:
        kind, marker = row['type'], row['text']
        if kind == 'send':
            continue
        _binding(messages, device, row)
        require(kind in kinds and kind not in seen[marker])
        seen[marker].add(kind)
        totals[kind] += 1
    for marker, (sender, _, _) in messages.items():
        if sender == device:
            totals['sent'] += 1
            continue
        required = {'stored', 'ack'} if phone else {'receive'}
        require(required <= seen[marker])
        totals['mirrors' if sender[0] == device[0] else 'incoming'] += 1
    # Only count explicit visible events. In particular, a background cold
    # delivery can have both stored and ack without ever building its tile.
    totals['without_visible'] = len(messages) - totals['sent'] - totals['visible']
    return {key: totals[key] for key in ('sent', 'incoming', 'mirrors', *kinds, 'without_visible')}


def _persisted(device, data, messages):
    rows = data['messages']
    require(data['ok'] is True and isinstance(rows, list) and len(rows) == len(messages))
    for key in ('message_count', 'preexisting_count'):
        require(equal(data[key], len(rows)))
    for key in ('duplicate_envelopes', 'duplicate_logical_messages'):
        require(equal(data[key], 0))
    seen = set()
    for row in rows:
        require(row['preexisting'] is True and row['text'] not in seen)
        _binding(messages, device, row, inspect=True)
        seen.add(row['text'])
    require(seen == messages.keys())
    return len(rows)


def analyze(batch, check):
    hashes = {}

    def read(directory, prefix, name):
        path = source(directory, name)
        require(path == directory / name)
        raw = path.read_bytes()
        hashes[prefix + '/' + name] = hashlib.sha256(raw).hexdigest()
        return loads(raw)

    try:
        batch, check = local(Path(batch)), local(Path(check))
        require(batch != check and read(check, 'check', 'plan.json')['samples'] == {})
        inventory = _audit(read(batch, 'batch', 'after.json'), read(check, 'check', 'after.json'))
        events = read(batch, 'batch', 'events.json')
        messages = _messages(events, inventory)
        devices = {d: _observations(d, events[d], messages) for d in ALL}
        for d in PC:
            data = read(check, 'check', d + '-inspect.json')
            devices[d]['preexisting'] = _persisted(d, data, messages)
        return dict(formal_case_passed=False, samples=len(messages), verified=len(inventory),
                    devices=devices, input_sha256=hashes)
    except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
        # Never let malformed JSON keys, IDs or input paths escape as diagnostics.
        raise ValueError('invalid history evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('batch', 'check', 'out'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        out = local(args.out)
        require(not any(out.is_relative_to(local(root)) for root in (args.batch, args.check)))
        write_new(args.out, analyze(args.batch, args.check))
        return 0
    except (OSError, ValueError, RuntimeError):
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
