"""Read-only U-W MD-15 / automatic MD-18 observation join.

Pin the original ten windows_persistence inputs plus the sealed pre-stop
events, initial clocks, final mixed probes and closed action journal. Keep
all hashes independently. The future Windows driver must finalize the six
mixed files with the same-process persistence snapshot before recording
reconciled. A WPF receive depends on rendering and cannot cover a long queue.

This join checks reported checkpoints, not continuous isolation, deployment,
the external watchdog or a physical screen. The separate zero-send restart
and windows_history reconciliation remain necessary. V-W is the clock gate
and must stay online. No controller, client or transport is started here.
"""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re

from ..acceptance_live import check_vm_wall
from . import mixed_backlog as backlog, mixed_capture as capture, mixed_delivery as delivery
from . import mixed_plan as plan, windows_persistence as persistence


require, equal = backlog.require, backlog.archive.equal
TARGET, SIBLING = 'U-W', 'U-A'
PROBES = 'mixed-probes.json'
EXTRA = (capture.PRESTOP, 'clocks.json', PROBES)
FAILURES = ('mixed-failure.json', 'failure.json', 'vm-wall-failure.json', 'probe-timeout.json')


def files(target):
    require(target == TARGET)
    return persistence.files(target) + EXTRA + (plan.JOURNAL,)


def _checks(data, case, count):
    report = data[PROBES]
    require(set(report) == {'attempted', 'checks', 'vm', 'formal_case_passed'})
    require(report['formal_case_passed'] is False and equal(report['attempted'], count))
    checks, vm = report['checks'], report['vm']
    require(isinstance(vm, list) and len(vm) == count and isinstance(checks, list))
    require(len(checks) == count + 8 if case == 'MD-15' else len(checks) >= count + 6)
    reference = backlog.archive.clock_data(data['clocks.json'], backlog.ROLES - {TARGET})['V-W']
    for low, high, elapsed in vm:
        require(all(type(t) is int for t in (low, high, elapsed)))
        # Rebase the retained [VM-end, VM-start, elapsed] interval to start=0.
        check_vm_wall(reference, 0, high-low, elapsed, high)

    running, sessions = {}, set()
    gaps = []
    for i, check in enumerate(checks):
        at, active = check['at'], check['active']
        require(set(check) == {'at', 'active', 'stopped'} and isinstance(active, dict))
        require(persistence.mono.valid_time(at))
        if i:
            gap = at - checks[i-1]['at']
            require(0 <= gap <= plan.MAX_GAP_MS)
            gaps.append(gap)
        stopped = {TARGET} if 2 <= i < len(checks)-2 else set()
        restart = TARGET if i == len(checks)-2 else None
        if case == 'MD-15':
            # First 200 post-dispatch observations occupy indices 3..202.
            if i == 203:
                stopped.add(SIBLING)
            if i == 204:
                restart = SIBLING
        require(check['stopped'] == sorted(stopped) and set(active) == backlog.ROLES - stopped)
        for role, state in active.items():
            require(set(state) == {'pid', 'mono_session'})
            pid, session = state['pid'], state['mono_session']
            require(type(pid) is int and pid > 0 and re.fullmatch('[0-9a-f]{32}', session))
            if i == 0 or role == restart:
                require(session not in sessions and (i == 0 or pid != running[role]['pid']))
                sessions.add(session)
                running[role] = state
            else:
                require(equal(running[role], state))

    launch, ready, inspect, probe = (data[n] for n in persistence.files(TARGET)[-4:])
    old, new = checks[0]['active'][TARGET], checks[-2]['active'][TARGET]
    require((launch['previous_pid'], launch['previous_mono_session']) == (old['pid'], old['mono_session']))
    require((ready['pid'], ready['mono_session']) == (new['pid'], new['mono_session']))
    require(re.fullmatch('t[a-f0-9]{32}', inspect['id']))
    start = launch['host_mono_ms']
    require(checks[-3]['at'] <= start and start + 10_000 <= probe['host_send_ms'])
    # Probe end rounds up, while checkpoint and launch times round down.
    require(probe['host_receive_ms'] <= min(start + persistence.mono.MAX_PROBE_AGE_MS, checks[-2]['at']) + 1)
    return checks, max(gaps)


def _online(data, samples):
    prior, pending = data[capture.PRESTOP], data['pending-events.json']
    # Check the historical ID set without inferring receive events for an
    # earlier Windows recovery. Its original snapshot belongs to windows_history.
    backlog.history._messages(prior, backlog.archive.audit_inventory(data['before.json']))
    grouped = defaultdict(lambda: defaultdict(list))
    for role, prefix in prior.items():
        rows = pending[role]
        require(equal(rows[:len(prefix)], prefix))
        require(all(r['text'] not in samples for r in prefix))
        if role == TARGET:
            require(len(rows) == len(prefix))
        for row in rows[len(prefix):]:
            if row['text'] in samples:
                grouped[row['text']][role].append(row)
    return grouped


def _sent(rows, source, active, keys):
    require(set(rows) == set(active))
    send, = rows[source]
    require(send['type'] == 'send' and send['mono_session'] == active[source]['mono_session'])
    feedback = send['feedback_mono_ms']
    require(persistence.mono.valid_time(feedback) and feedback >= send['click_mono_ms'])
    for role, events in rows.items():
        session = active[role]['mono_session']
        if role in backlog.archive.PC:
            require(all(r['session_id'] == session and r['surface'] == 'wpf_offscreen' for r in events))
        if role == source:
            continue
        kinds = {'stored', 'ack'} if role in backlog.archive.PHONES else {'receive'}
        require(kinds <= {r['type'] for r in events})
        required = [r for r in events if r['type'] in kinds]
        for row in required:
            delivery.receipt(role, source, row, send, keys, session)
        require(len({r['stored_mono_ms'] for r in required}) == 1)
    return send


def _journal(batch, case, pins, keys, samples, data, checks):
    raw = capture._file(batch, plan.JOURNAL).read_bytes()
    require(raw.endswith(b'\n') and hashlib.sha256(raw).hexdigest() == pins[plan.JOURNAL])
    lines = iter(raw[:-1].split(b'\n'))

    def expect(action, **fields):
        require(equal(backlog.loads(next(lines)), dict(action=action, **fields)))

    expect('reserve', case=case, target=TARGET, inputs={k: pins[k] for k in backlog.FINAL_FILES[:2]})
    expect('stop-target', role=TARGET)
    grouped = _online(data, samples)
    pending = []
    position = 2
    for i, (marker, source) in enumerate(samples.items()):
        if case == 'MD-15' and i == 200:
            expect('stop-sibling', role=SIBLING)
            expect('restart-sibling', role=SIBLING)
            position += 2
        expect('intent', index=i, source=source, marker=marker)
        send = _sent(grouped[marker], source, checks[position]['active'], keys)
        ids = send['envelope_ids']
        pending.append(ids[keys[TARGET]])
        token = '\n'.join([send['logical_message_id'], *sorted(ids.values())]).encode('ascii')
        expect('online-confirmed', index=i, ids_sha256=hashlib.sha256(token).hexdigest())
        position += 1
    digest = hashlib.sha256(json.dumps(sorted(pending), separators=(',', ':')).encode()).hexdigest()
    recover = backlog.loads(next(lines))
    elapsed = recover['elapsed_ms']
    require(equal(recover, dict(action='recover-target', role=TARGET, elapsed_ms=elapsed, pending=digest)))
    # observe() records at just before the post-observation guard. Bound the
    # controller's own elapsed time by the enclosing stop and launch probes.
    start = data[TARGET+'-launch.json']['host_mono_ms']
    require(type(elapsed) is int and 0 < elapsed <= start - checks[2]['at'])
    require(elapsed >= checks[-3]['at'] - checks[3]['at'])
    if case == 'MD-18':
        require(elapsed >= plan.HOLD_MS)
    expect('reconciled', inputs={k: pins[k] for k in backlog.FINAL_FILES},
           messages=len(samples), formal_case_passed=False)
    require(next(lines, None) is None)
    return elapsed


def analyze(batch, case, target, *, expected_sha256, device_keys):
    """Join independently pinned observations. Return aggregate diagnostics only."""
    try:
        names = files(target)
        require(isinstance(expected_sha256, dict) and set(expected_sha256) == set(names))
        pins, keys = expected_sha256.copy(), device_keys.copy()
        root = Path(batch).absolute()
        originals = persistence.files(target)
        subset = ('plan.json', 'before.json', 'pending-events.json') + originals[-4:] + EXTRA
        tag, data, _ = backlog._capture(root, {k: pins[k] for k in subset}, subset)
        require(not any((root/name).exists() or (root/name).is_symlink() for name in FAILURES))
        samples = plan.ordered_samples(case, target, tag)
        spec = data['plan.json']
        require(spec['samples'] == samples and int(spec['build'].removeprefix('windows-live-v')) > 28)
        checks, gap = _checks(data, case, len(samples))
        elapsed = _journal(root, case, pins, keys, samples, data, checks)
        proof = persistence.analyze(root, case, target, device_keys=keys,
                                    expected_sha256={k: pins[k] for k in originals})
        return dict(proof, scope='windows_mixed_observations_only', input_sha256=pins,
                    checkpoints=len(checks), max_checkpoint_gap_ms=gap, controller_hold_ms=elapsed,
                    online_confirmed=len(samples), online_receipts=2*len(samples),
                    physical_stop_verified=False, real_screen_verified=False)
    except (AttributeError, IndexError, KeyError, OSError, OverflowError, RuntimeError,
            StopIteration, TypeError, ValueError):
        raise ValueError('invalid Windows mixed observation') from None
