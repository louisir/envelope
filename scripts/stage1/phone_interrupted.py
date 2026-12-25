"""Offline reconciliation of an interrupted phone outage and a send-free cold drain.

Use python -B -m scripts.stage1.phone_interrupted. The three sibling directories
must be retired captures. This verifies recorded audit results, not new signatures,
foreground continuity, rendered UI, or N3 recovery latency.
"""
import argparse
from collections import Counter
import hashlib
from pathlib import Path
import re

from .. import acceptance_live_archive as archive, acceptance_live_history as history
from ..acceptance_evidence import loads, write_new
from ..acceptance_live_offline import ERRORS, verify_pending
from ..acceptance_live_outage import SENDER
from ..acceptance_live_report import startup_backlog
from ..acceptance_live_stalls import require, local, source
from .mixed_backlog import _audit_details


def transition(pending, final, target):
    require(target in archive.PHONES and pending.keys() == final.keys())
    changed = set()
    for eid, old in pending.items():
        new = final[eid]
        if old['verified_delivered']:
            require(archive.equal(old, new))
            continue
        require(old['state'] == 'pending' and old['recipient'] == target)
        require(old['sha256'] != new['sha256'] and archive.equal(
            new, dict(old, state='delivered', verified_delivered=True, sha256=new['sha256'])))
        changed.add(eid)
    require(len(changed) == 100)
    return changed


def appended(original, events, target, expected):
    """The target is the only device allowed to append events during the drain."""
    require(target in archive.PHONES and len(expected) == 100)
    require(set(original) == set(events) == set(archive.ALL))
    for d, rows in original.items():
        require(isinstance(rows, list) and isinstance(events[d], list))
        require(archive.equal(events[d][:len(rows)], rows))
        require(d == target or len(events[d]) == len(rows))
    old = original[target]
    require(all(row['text'] not in expected and row.get('envelope_id') not in expected.values() for row in old))
    added = events[target][len(old):]
    sessions = {r['mono_session'] for r in added}
    require(len(sessions) == 1 and re.fullmatch('[0-9a-f]{32}', next(iter(sessions))))
    require(sessions.isdisjoint(r.get('mono_session') for r in old))
    seen, stamps = Counter(), {}
    for row in added:
        kind, text = row['type'], row['text']
        require(kind in ('stored', 'ack', 'visible', 'receive') and text in expected)
        require(row['envelope_id'] == expected[text])
        seen[text, kind] += 1
        require(seen[text, kind] == 1)
        stamp = row['stored_ms'], row['stored_mono_ms']
        require(all(type(t) is int and t >= 0 for t in stamp))
        require(stamps.setdefault(text, stamp) == stamp)
        if kind == 'ack':
            require(seen[text, 'stored'] == 1 and type(row['ack_mono_ms']) is int
                    and row['ack_mono_ms'] >= stamp[1] and type(row['ack_ms']) is int)
    require(all(seen[m, k] == 1 for m in expected for k in ('stored', 'ack')))
    return sum(seen[m, 'visible'] for m in expected)


def analyze(batch, recovery, check, target):
    hashes = {}

    def read(folder, name):
        path = source(folder, name)
        require(path == folder/name)
        raw = path.read_bytes()
        hashes[labels[folder]+'/'+name] = hashlib.sha256(raw).hexdigest()
        return loads(raw)

    try:
        batch, recovery, check = (local(Path(p)) for p in (batch, recovery, check))
        labels = {batch: 'original', recovery: 'recovery', check: 'check'}
        require(len(labels) == 3 and target in archive.PHONES and batch.parent == recovery.parent == check.parent)
        require(re.fullmatch('batch-[A-Z0-9]{2,16}', batch.name))
        tag = batch.name[6:]
        plan = read(batch, 'plan.json')
        sender = SENDER[target]
        samples = plan['samples']
        require(samples == {f'LAB{tag}-{i:03d}-{sender}': sender for i in range(100)})
        require(read(batch, 'failure.json')['step'] == 'outage')
        require(not any((batch/n).exists() for n in ('outage.json','n3-resume.json','n3-resume-ack.json')))
        for folder in (batch, recovery):
            require(archive.equal(read(folder, 'phones-stopped.json'), dict.fromkeys(archive.PHONES, True)))
        audits = [read(folder, name) for folder in labels for name in ('before.json', 'after.json')]
        before, cut, starting, drained, restarted, last = audits
        require(archive.build_hashes(plan)['envelope_ffi.dll'] == before['native_sha256'])
        require(cut['baseline_sha256'] == hashes['original/before.json'])
        proof = verify_pending(before, cut, plan, target)
        require(read(recovery, 'plan.json') == dict(samples={}, target=target, recovery_only=True,
                                                    original_sha256=hashes['original/after.json']))
        views = [archive.audit_inventory(a) for a in audits]
        meta = [_audit_details(a, v) for a, v in zip(audits, views)]
        require(len({binding for _, binding in meta[1:]}) == 1)
        require(all(x['observed_at_ms'] <= y['observed_at_ms'] for x, y in zip(audits, audits[1:])))
        require(all(a['ready_sha256'] == before['ready_sha256'] and a['native_sha256'] == before['native_sha256']
                    for a in audits))
        inventory = archive.delta(cut, starting, views[1], hashes['original/after.json'], 0)
        require(archive.equal(inventory, views[1]))
        final = archive.delta(starting, drained, inventory, hashes['recovery/before.json'], 0)
        ids = transition(inventory, final, target)
        require(set(drained['changed']) == ids and meta[3][0] > meta[2][0])
        require(archive.equal(final, views[4]) and meta[4][0] >= meta[3][0])
        require(archive.equal(final, archive.delta(restarted, last, views[4], hashes['check/before.json'], 0)))
        orig, events = read(batch, 'events.json'), read(recovery, 'events.json')
        messages = history._messages(events, final)
        require(all(messages[m][0] == sender for m in samples))
        require({eid for m in samples for eid in messages[m][2].values()} == set(cut['added']))
        expected = {m: messages[m][2][target] for m in samples}
        require(set(expected.values()) == ids)
        count = appended(orig, events, target, expected)
        launch = read(recovery, target+'-launch.json')['host_ms']
        clocks = read(recovery, 'recovery-clocks.json')
        require(starting['observed_at_ms'] <= launch <= drained['observed_at_ms'])
        backlog = startup_backlog(starting, drained, events, {target: launch}, clocks)
        backlog.update(automatic_only=True, original=tag, n3_qualified=False)
        require(backlog['devices'][target]['complete'] and archive.equal(read(recovery, 'backlog.json'), backlog))
        restart = history.analyze(recovery, check)
        for name in ('events.json', 'after.json'):
            require(restart['input_sha256']['batch/'+name] == hashes['recovery/'+name])
        require(restart['input_sha256']['check/after.json'] == hashes['check/after.json'])
        return dict(formal_case_passed=False, n3_qualified=False, timing_available=False, target=target,
                    signatures_reverified=False, new_sends=0, pending_before=proof['pending'],
                    previously_verified=proof['verified'], pending_ids_sha256=proof['digest'],
                    newly_verified=len(ids), pending_after=0, visible_events=count,
                    missing_visible=len(ids)-count, history=restart, input_sha256=hashes)
    except ERRORS + (IndexError, OverflowError):
        raise ValueError('inconsistent interrupted phone evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('batch', 'recovery', 'check', 'out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--target', choices=archive.PHONES, required=True)
    args = parser.parse_args(argv)
    try:
        dest = local(args.out)
        require(not any(dest.is_relative_to(local(p)) for p in (args.batch, args.recovery, args.check)))
        write_new(dest, analyze(args.batch, args.recovery, args.check, args.target))
    except ERRORS:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
