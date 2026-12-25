"""Read-only, single-batch Windows restart diagnostics for MD-15 and MD-18.

Alongside mixed_backlog.FINAL_FILES pin four files in the batch directory:
<role>-launch.json (host_mono_ms just before dispatch, previous_pid and
previous_mono_session), <role>-ready.json and <role>-inspect.json from the
new process, then <role>-probe.json from its monotonic clock. Inspect must
run before that process exits. Never reconstruct missing events or derive a
commit time from a later restart, UI, controller receipt or replica timestamp.

The caller supplies independently recorded file hashes and device contact keys.
This module reads the existing signature verdicts. It does not verify a deployed
build, a physical stop, an offline interval, or award any acceptance credit.
"""
import re

from . import mixed_backlog as backlog

if __package__ == 'scripts.stage1':
    from .. import acceptance_live_monotonic as mono
    from ..acceptance_live_report import distribution
else:
    import acceptance_live_monotonic as mono
    from acceptance_live_report import distribution

archive, history, require = backlog.archive, backlog.history, backlog.require


def files(target):
    require(target in archive.PC)
    return backlog.FINAL_FILES + tuple(f'{target}-{s}.json' for s in ('launch', 'ready', 'inspect', 'probe'))


def _verified_messages(data, pins, samples, native, keys, sibling, case, target):
    # The planned sends precede recovery. Pin all three recipients, including
    # the two that were already confirmed while the Windows client was down.
    prior, current, waiting = backlog._pending(data, pins, len(samples), native, target)
    messages = backlog._events(data['pending-events.json'], samples, current, data['pending.json']['added'],
                               keys, sibling, case, target)
    require({messages[m][2][target] for m in samples} == waiting)
    pending, after = data['pending.json'], data['after.json']
    final = archive.delta(data['before.json'], after, prior, pins['before.json'], len(samples) * 3)
    head, binding = backlog._audit_details(after, final)
    require(head > pending['replicas']['S1']['applied_index'])
    require(binding == pending['replicas']['S1']['binding_set_sha256'])
    require(after['observed_at_ms'] >= pending['observed_at_ms'])
    require(after['observed_deliveries_verified'] is True and final.keys() == current.keys())
    for eid, old in current.items():
        if eid in waiting:
            require(old['sha256'] != final[eid]['sha256'])
            old = dict(old, state='delivered', verified_delivered=True, sha256=final[eid]['sha256'])
        require(archive.equal(old, final[eid]))
    events = data['events.json']
    require(isinstance(events, dict) and set(events) == backlog.ROLES)
    for role, rows in events.items():
        prefix = data['pending-events.json'][role]
        require(isinstance(rows, list) and archive.equal(rows[:len(prefix)], prefix))
        require(all(r['type'] != 'send' for r in rows[len(prefix):]))
        if role != target:
            history._observations(role, rows, messages)
    return messages


def _session(launch, ready, snapshot, probe, key):
    require(ready['ok'] is True and ready['device_key_id'] == key and ready['local_n3'] is False)
    require(ready['surface'] == 'wpf_offscreen' and snapshot['ok'] is True)
    for pid in (launch['previous_pid'], ready['pid']):
        require(type(pid) is int and pid > 0)
    require(ready['pid'] != launch['previous_pid'])
    previous, session = launch['previous_mono_session'], ready['mono_session']
    require(all(re.fullmatch('[a-f0-9]{32}', s) for s in (previous, session)) and session != previous)
    require(session == ready['session_id'] == snapshot['session_id'] == probe['mono_session'])
    require(all(mono.valid_time(probe[k]) for k in ('host_send_ms', 'host_receive_ms', 'device_ms')))
    start = launch['host_mono_ms']
    require(mono.valid_time(start) and start <= probe['host_send_ms'] <= probe['host_receive_ms'])
    return session, start


def _inspect(snapshot, messages, samples, target, session, probe, start):
    rows = snapshot['messages']
    require(isinstance(rows, list) and len(rows) == len(messages))
    for field, expected in (('message_count', len(rows)), ('preexisting_count', len(rows) - len(samples)),
                            ('duplicate_envelopes', 0), ('duplicate_logical_messages', 0)):
        require(archive.equal(snapshot[field], expected))
    observed, commits, upper = set(), {}, {}
    for row in rows:
        marker = row['text']
        require(marker not in observed)
        observed.add(marker)
        history._binding(messages, target, row, inspect=True)
        timing = row['persistence']
        if marker not in samples:
            require(row['preexisting'] is True and timing is None)
            continue
        require(row['preexisting'] is False and row['ack_replicated'] is True)
        require(timing['mono_session'] == session)
        require(all(mono.valid_time(timing[k]) for k in ('stored_ms', 'ack_ms', 'stored_mono_ms', 'ack_mono_ms')))
        tick = timing['stored_mono_ms']
        require(tick <= timing['ack_mono_ms'] <= probe['device_ms'])
        low, high = mono.interval([probe], session, tick)
        require(low > start)
        commits[marker] = timing
        upper[marker] = high - start
    require(observed == messages.keys() and commits.keys() == samples.keys())
    return commits, upper


def _visibility(rows, target, messages, commits, session):
    # Only explicit rendering events count. A receipt, even with a visibility
    # timestamp, cannot fill a gap in the WPF event stream.
    seen, rendered, displayed_at = set(), set(), {}
    for row in rows:
        marker, kind = row['text'], row['type']
        require(marker in commits and kind in ('visible', 'receive') and (marker, kind) not in seen)
        seen.add((marker, kind))
        history._binding(messages, target, row)
        require(row['session_id'] == row['mono_session'] == session and row['surface'] == 'wpf_offscreen')
        timing = commits[marker]
        fields = ('stored_ms', 'stored_mono_ms') + (('ack_ms', 'ack_mono_ms') if kind == 'receive' else ())
        require(all(archive.equal(row[k], timing[k]) for k in fields))
        shown = row['visible_ms'], row['visible_mono_ms']
        require(all(mono.valid_time(v) for v in shown) and shown[1] >= timing['stored_mono_ms'])
        require(displayed_at.setdefault(marker, shown) == shown)
        if kind == 'visible':
            rendered.add(marker)
    return len(rendered)


def analyze(batch, case, target, *, expected_sha256, device_keys):
    """Return aggregate evidence only. Never write, send, reconnect or retry."""
    try:
        tag, data, pins = backlog._capture(batch, expected_sha256, files(target))
        samples, sibling, native = backlog._plan(data['plan.json'], tag, case, target)
        messages = _verified_messages(data, pins, samples, native, device_keys, sibling, case, target)
        launch, ready, snapshot, probe = (data[n] for n in files(target)[-4:])
        session, start = _session(launch, ready, snapshot, probe, device_keys[target])
        prefix = data['pending-events.json'][target]
        require(all(r.get('mono_session') != session for rows in data['pending-events.json'].values() for r in rows))
        commits, upper = _inspect(snapshot, messages, samples, target, session, probe, start)
        visible = _visibility(data['events.json'][target][len(prefix):], target, messages, commits, session)
        ordered = sorted(upper.values())
        incoming = [upper[m] for m, source in samples.items() if source != sibling]
        mirrors = [upper[m] for m, source in samples.items() if source == sibling]
        return dict(scope='windows_restart_snapshot_only', case=case, target=target,
                    formal_case_passed=False, deployment_verified=False, signatures_reverified=False,
                    signature_source='pinned_replica_audits', input_sha256=pins,
                    stored=len(commits), confirmed=len(commits), incoming=len(incoming), mirrors=len(mirrors),
                    target_visible_events=visible, target_missing_visible=len(commits)-visible,
                    first_100_last_upper_ms=ordered[99], first_100_within_10s=ordered[99] <= 10000,
                    upper_ms=distribution(ordered), incoming_upper_ms=distribution(incoming),
                    mirrors_upper_ms=distribution(mirrors))
    except (AttributeError, IndexError, KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
        raise ValueError('invalid Windows persistence evidence') from None
