"""Check an interrupted 100-message Windows outage after a send-free restart.

The original batch is immutable. The separate recovery directory contains a
fresh signed audit against the original before.json, and cumulative events.
The only allowed additions to those events are on the disconnected PC.
This offline check cannot produce any recovery timing or acceptance verdict.
"""
import argparse
import hashlib
from pathlib import Path
import re

if __package__:
    from . import acceptance_live_archive as archive, acceptance_live_history as history
    from .acceptance_live_offline import verify_pending, ERRORS
    from .acceptance_live_outage import evidence_ports, SENDER
    from .acceptance_evidence import loads, write_new
    from .acceptance_live_stalls import local, source, require
else:
    import acceptance_live_archive as archive
    import acceptance_live_history as history
    from acceptance_live_offline import verify_pending, ERRORS
    from acceptance_live_outage import evidence_ports, SENDER
    from acceptance_evidence import loads, write_new
    from acceptance_live_stalls import local, source, require


def transition(pending, final, target):
    # sha256 covers the entire row including its state and receipt. Its value
    # must change on delivery, but all previously signed rows must be identical.
    require(target in archive.PC and pending.keys() == final.keys())
    changes = set()
    for eid, row in pending.items():
        now = final[eid]
        if row['verified_delivered']:
            require(row == now)
            continue
        require(row['state'] == 'pending' and row['recipient'] == target)
        require(now['sha256'] != row['sha256'] and now == dict(
            row, state='delivered', verified_delivered=True, sha256=now['sha256']))
        changes.add(eid)
    require(len(changes) == 100)
    return changes


def appended_events(original, recovered, target, ids, samples):
    require(set(original) == set(recovered) == set(archive.ALL))
    for device, old in original.items():
        rows = recovered[device]
        require(isinstance(old, list) and isinstance(rows, list))
        require(archive.equal(old, rows[:len(old)]))
        if device != target:
            require(len(rows) == len(old))
            continue
        appended = rows[len(old):]
        require(all(e['type'] in ('receive', 'visible') and e['text'] in samples
                    and e['envelope_id'] in ids for e in appended))
        received = [e['envelope_id'] for e in appended if e['type'] == 'receive']
        require(len(received) == len(ids) and set(received) == ids)


def _watchdog(batch, capture, read, hashes, plan, before, target):
    # A reservation can stop the controller before the normal final snapshot.
    # A sibling capture is never a replacement for existing driver evidence.
    require(re.fullmatch(r'batch-[A-Z0-9]{2,16}', batch.name))
    tag = batch.name[6:]
    require(capture == batch.parent/('capture-'+tag))
    excluded = {'after.json', 'events.json', 'failure.json', 'outage.json',
                'outage-resume.tmp', 'n3-resume.json', 'n3-resume-ack.json'}
    require(not any(p.name.lower() in excluded for p in batch.iterdir()))
    cut = read(batch, 'n3-cut-ack.json')
    require(cut['action'] == 'cut' and re.fullmatch('[0-9a-f]{32}', cut['session_id']))
    require(all(type(cut[k]) is int and cut[k] >= 0 for k in ('mono_ms','wall_ms','aborted')))
    evidence_ports(cut)
    sender = SENDER[target]
    require(plan['samples'] == {f'LAB{tag}-{i:03d}-{sender}':sender for i in range(100)})
    require(archive.build_hashes(plan)['envelope_ffi.dll'] == before['native_sha256'])
    archive.hash_value(plan['apk_sha256'])
    archive.hash_value(before['ready_sha256'])
    require(before['baseline_sha256'] is None and before['expected_count'] is None)
    prior = archive.audit_inventory(before)
    require(all(row['verified_delivered'] for row in prior.values()))
    start = read(batch, 'start-events.json')
    previous = history._messages(start, prior)
    require(previous.keys().isdisjoint(plan['samples']))
    reason = read(capture, 'reason.json')
    require(reason == dict(device='U-A', error='device_busy_or_lock_unavailable'))
    interrupted, events = read(capture, 'after.json'), read(capture, 'events.json')
    require(read(capture,'binding.json') == dict(
        batch=tag, plan_sha256=hashes['original/plan.json'], before_sha256=hashes['original/before.json'],
        cut_sha256=hashes['original/n3-cut-ack.json'], reason_sha256=hashes['capture/reason.json'],
        after_sha256=hashes['capture/after.json'], events_sha256=hashes['capture/events.json']))
    require(isinstance(events, dict) and set(events) == set(archive.ALL))
    for device, rows in start.items():
        require(isinstance(events[device], list) and archive.equal(rows, events[device][:len(rows)]))
        require(all(e['text'] in plan['samples'] for e in events[device][len(rows):]))
    return interrupted, events


def analyze(batch, recovery, check, target, *, watchdog_capture=None):
    hashes = {}

    def read(root, name):
        path = source(root, name)
        require(path == root/name)
        raw = path.read_bytes()
        hashes[prefix[root]+'/'+name] = hashlib.sha256(raw).hexdigest()
        return loads(raw)

    try:
        batch, recovery, check = (local(Path(p)) for p in (batch, recovery, check))
        require(target in archive.PC and len({batch, recovery, check}) == 3)
        prefix = {batch:'original', recovery:'recovery'}
        plan = read(batch, 'plan.json')
        samples = plan['samples']
        before = read(batch, 'before.json')
        if watchdog_capture is None:
            require(read(batch, 'failure.json')['step'] == 'outage' and not (batch/'outage.json').exists())
            interrupted, original = read(batch, 'after.json'), read(batch, 'events.json')
        else:
            capture = local(Path(watchdog_capture))
            require(capture not in (batch, recovery, check))
            prefix[capture] = 'capture'
            interrupted, original = _watchdog(batch, capture, read, hashes, plan, before, target)
        baseline = hashes['original/before.json']
        require(interrupted['baseline_sha256'] == baseline)
        proof = verify_pending(before, interrupted, plan, target)
        resumed = read(recovery, 'after.json')
        final = archive.delta(before, resumed, archive.audit_inventory(before), baseline, 300)
        require(resumed['observed_deliveries_verified'] is True)
        ids = transition(archive.audit_inventory(interrupted), final, target)
        events = read(recovery, 'events.json')
        appended_events(original, events, target, ids, samples)
        messages = history._messages(events, final)
        require(all(messages[key][0] == sender for key, sender in samples.items()))
        require({eid for key in samples for eid in messages[key][2].values()} == set(resumed['added']))
        # Re-read both recovery files through the independent restart verifier.
        result = history.analyze(recovery, check)
        for name in ('after.json', 'events.json'):
            require(result['input_sha256']['batch/'+name] == hashes['recovery/'+name])
        return dict(formal_case_passed=False, timing_available=False, target=target,
                    **({'watchdog_capture':True} if watchdog_capture is not None else {}),
                    pending_before=proof['pending'], previously_verified=proof['verified'],
                    newly_verified=len(ids), pending_after=0, history=result, input_sha256=hashes)
    except ERRORS:
        raise ValueError('inconsistent interrupted batch evidence') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('batch', 'recovery', 'check', 'out'):
        parser.add_argument('--'+name, required=True, type=Path)
    parser.add_argument('--target', choices=archive.PC, required=True)
    parser.add_argument('--watchdog-capture', type=Path,
                        help='explicit sibling capture for a reservation interruption before resume')
    a = parser.parse_args(argv)
    try:
        dst = local(a.out)
        roots = (a.batch, a.recovery, a.check, a.watchdog_capture)
        require(not any(dst.is_relative_to(local(root)) for root in roots if root is not None))
        write_new(dst, analyze(a.batch, a.recovery, a.check, a.target, watchdog_capture=a.watchdog_capture))
        return 0
    except ERRORS:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
