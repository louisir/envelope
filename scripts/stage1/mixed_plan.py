"""Single-use MD-15 / automatic MD-18 orchestration. No device driver.

The controller owns the exclusive device lease, operator
actions, signed audits, storage/schedule checks and cleanup on every exit.
It prepares a fresh batch with only the plan and baseline pinned externally.
Never retry a failed dispatch or wake a stopped device to read its events.
Polling cannot prove continuous isolation: guard must also check the external
watchdog for intervening failures. No callback result grants formal acceptance.
"""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Protocol
from uuid import UUID

from . import mixed_backlog as backlog


HOLD_MS = 1_800_000
MAX_GAP_MS = 75_000
JOURNAL = 'mixed-actions.jsonl'


# Only allow in-tree paths from the imported code. Never format exceptions,
# read source lines, record command arguments, or serialize traceback locals.
_HERE = Path(__file__).parent
_TRUSTED = {*(_HERE / f for f in ('mixed_plan.py', 'mixed_live.py', 'mixed_session.py',
             'mixed_delivery.py', 'mixed_backlog.py', 'mixed_capture.py')),
            *(_HERE.parent / f for f in ('acceptance_live.py', 'acceptance_lab.py',
             'acceptance_live_space.py', 'acceptance_live_outage.py', 'acceptance_live_clock_bridge.py',
             'acceptance_live_stalls.py', 'acceptance_replica_audit.py'))}
_ERROR_NAMES = frozenset(('ValueError TypeError RuntimeError KeyError IndexError AssertionError '
                          'TimeoutError TimeoutExpired CalledProcessError PermissionError FileNotFoundError '
                          'ConnectionResetError ConnectionError SSHException EOFError OSError '
                          'Blocked VmClockDrift JSONDecodeError').split())


def failure_detail(exc):
    """Bounded, best-effort metadata only. Do not touch a device or probe a clock."""
    try:
        name = type(exc).__name__
        sites = []
        tb = exc.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            path = Path(frame.f_code.co_filename)
            if path in _TRUSTED and frame.f_globals.get('__file__') == frame.f_code.co_filename:
                sites.append(dict(file=path.name, line=tb.tb_lineno))
            tb = tb.tb_next
        return dict(error=name if name in _ERROR_NAMES else 'Exception', sites=sites[-10:])
    except Exception:
        return dict(error='Exception', sites=[])


def _require(ok):
    if not ok:
        raise ValueError('invalid mixed batch')


def _record(stream, action, **fields):
    """An intent without a confirmed result must be reconciled by original ID."""
    row = json.dumps(dict(action=action, **fields), separators=(',', ':'), allow_nan=False)
    stream.write(row + '\n')
    stream.flush()
    os.fsync(stream.fileno())


def ordered_samples(case, target, tag):
    """Return marker -> source in dispatch order, independent of JSON key order."""
    _require(case in ('MD-15', 'MD-18') and target in backlog.ROLES)
    _require(isinstance(tag, str) and re.fullmatch('[A-Z0-9]{2,16}', tag))
    sibling, = (d for d in backlog.ROLES if d != target and d[0] == target[0])
    peers = sorted(backlog.ROLES - {target, sibling})
    if case == 'MD-15':
        reply, = (d for d in peers if d[-1] == target[-1])
        steps = ((i, d) for i in range(110) for d in (sibling, reply))
    else:
        steps = ((i, d) for d in [*peers, sibling] for i in range(20 if d == sibling else 50))
    return {f'LAB{tag}-{i:03d}-{d}': d for i, d in steps}


@dataclass(frozen=True)
class Running:
    pid: int
    mono_session: str
    key_id: str  # Contact.key_id, not device_id


@dataclass(frozen=True)
class Stopped:
    process_gone: bool
    network_gone: bool


class Hooks(Protocol):
    """All operations are synchronous, bounded and supplied by the controller.

    claim must reserve this unused batch once, verify prior four-way normal
    traffic and seal the target's log. Observe must not start a client. Guard
    must reserve time for remaining hold, work and cleanup, also while waiting.
    send_and_confirm returns the raw send event and the two online confirmed
    recipients. Capture supplies only the two NEW independently pinned files.
    start handles the prescribed unlock/sync path, never sending a probe.
    """
    def now_ms(self) -> int: ...
    def wait_ms(self, delay: int) -> None: ...
    def guard(self, phase: str, remaining_hold_ms: int) -> bool: ...
    def claim(self, batch: Path, case: str, target: str) -> bool: ...
    def observe(self) -> dict[str, Running | Stopped]: ...
    def stop(self, role: str) -> bool: ...
    def start(self, role: str) -> bool: ...
    def send_and_confirm(self, role: str, marker: str) -> tuple[dict, set[str]]: ...
    def capture(self, phase: str) -> dict[str, str]: ...


def _preflight(batch, case, target, pins, keys):
    tag, data, _ = backlog._capture(batch, pins, backlog.PENDING_FILES[:2])
    _require(not any((batch / n).exists() for n in backlog.FINAL_FILES[2:]))
    samples = ordered_samples(case, target, tag)
    actual, sibling, native = backlog._plan(data['plan.json'], tag, case, target)
    _require(actual == samples and set(keys) == backlog.ROLES and len(set(keys.values())) == 4)
    _require(all(re.fullmatch('[0-9a-f]{32}', k) for k in keys.values()))
    before = data['before.json']
    prior = backlog.archive.audit_inventory(before)
    backlog._audit_details(before, prior)
    backlog.archive.hash_value(before['ready_sha256'])
    _require(before['native_sha256'] == native and before['baseline_sha256'] is None)
    _require(before['expected_count'] is None and before['added'] == sorted(prior))
    _require(before['changed'] == before['removed'] == before['regressions'] == [])
    _require(before['observed_deliveries_verified'] is bool(prior))
    _require(not before['replicas']['S1']['unresolved'])
    return samples, sibling, set(prior)


def run(batch, case, target, *, expected_sha256, device_keys, hooks: Hooks, failure_notes=None):
    """Run one isolated batch. Supply only plan.json and before.json pins.

    On any failure stop dispatching; the outer controller retains responsibility
    for evidence, reconciliation and safe teardown. Never retry this batch.
    """
    phase = 'preflight'
    step = dispatch_index = None
    confirmed_count = 0
    journal = None
    try:
        batch, pins, keys = Path(batch), expected_sha256.copy(), device_keys.copy()
        samples, sibling, envelopes = _preflight(batch, case, target, pins, keys)
        offline = set()
        running = {}
        last = began = checked = None
        hold = HOLD_MS if case == 'MD-18' else 0

        def clock():
            nonlocal last
            now = hooks.now_ms()
            _require(type(now) is int and now >= 0)
            _require(last is None or 0 <= now - last <= MAX_GAP_MS)
            last = now
            return now

        def checkpoint(restarted=None):
            nonlocal checked, step
            step = 'checkpoint-entry-clock'
            now = clock()
            remaining = hold if began is None else max(0, began + hold - now)
            step = 'checkpoint-guard'
            _require(hooks.guard(phase, remaining) is True)
            step = 'checkpoint-observe'
            states = hooks.observe()
            step = 'checkpoint-validate'
            _require(set(states) == backlog.ROLES)
            for d, state in states.items():
                if d in offline:
                    _require(isinstance(state, Stopped) and state.process_gone is True
                             and state.network_gone is True)
                    continue
                _require(isinstance(state, Running) and state.key_id == keys[d])
                _require(type(state.pid) is int and state.pid > 0
                         and re.fullmatch('[0-9a-f]{32}', state.mono_session))
                if d == restarted:
                    _require(state.pid != running[d].pid and state.mono_session != running[d].mono_session)
                elif d in running:
                    _require(state == running[d])
                running[d] = state
            _require(len({v.mono_session for v in running.values()}) == 4)
            step = 'checkpoint-exit-clock'
            at = clock()
            step = 'checkpoint-gap'
            _require(checked is None or at - checked <= MAX_GAP_MS)
            checked = at
            step = None
            return at

        checkpoint()
        # Always exclude prior attempts, even after a crash before the first
        # pending snapshot. Never reopen a journal in append or truncate mode.
        journal = (batch / JOURNAL).open('x', encoding='ascii', newline='\n')
        _record(journal, 'reserve', case=case, target=target, inputs=pins)
        _require(hooks.claim(batch, case, target) is True)
        checkpoint()
        phase = 'stop-target'
        _record(journal, phase, role=target)
        _require(hooks.stop(target) is True)
        offline.add(target)
        began = checkpoint()
        sent, logical = {}, set()
        for index, (marker, source) in enumerate(samples.items()):
            if case == 'MD-15' and index == 200:
                phase = 'stop-sibling'
                _record(journal, phase, role=sibling)
                _require(hooks.stop(sibling) is True)
                offline.add(sibling)
                checkpoint()
                phase = 'restart-sibling'
                _record(journal, phase, role=sibling)
                _require(hooks.start(sibling) is True)
                offline.remove(sibling)
                checkpoint(sibling)
            phase = 'dispatch'
            dispatch_index = index
            step = 'journal-intent'
            _record(journal, 'intent', index=index, source=source, marker=marker)
            step = 'send-and-confirm'
            row, confirmed = hooks.send_and_confirm(source, marker)
            step = 'validate-confirmation'
            _require(confirmed == backlog.ROLES - {source, target})
            _require(row['type'] == 'send' and row['text'] == marker and row.get('ok', True) is True)
            _require(row['mono_session'] == running[source].mono_session
                     and row.get('direction', 'outgoing') == 'outgoing')
            click, queued = row['click_mono_ms'], row['queued_mono_ms']
            _require(type(click) is int and type(queued) is int and 0 <= click <= queued)
            lid, ids = row['logical_message_id'], row['envelope_ids']
            _require(re.fullmatch('[0-9a-f]{32}', lid) and lid not in logical)
            _require(set(ids) == set(keys.values()) - {keys[source]})
            for eid in ids.values():
                _require(str(UUID(eid)) == eid and eid not in envelopes)
                envelopes.add(eid)
            logical.add(lid)
            sent[marker] = deepcopy(row)
            digest = hashlib.sha256(('\n'.join([lid, *sorted(ids.values())])).encode('ascii')).hexdigest()
            step = 'journal-confirmation'
            _record(journal, 'online-confirmed', index=index, ids_sha256=digest)
            confirmed_count += 1
            checkpoint()

        phase = 'hold'
        while checked - began < hold:
            previous = checked
            hooks.wait_ms(min(30_000, began + hold - previous))
            _require(checkpoint() > previous)
        phase = 'pending'
        captured = hooks.capture(phase)
        _require(set(captured) == set(backlog.PENDING_FILES[2:]))
        pins.update(captured)
        pending = backlog.verify_pending(batch, case, target, expected_sha256=pins, device_keys=keys)
        name = 'pending-events.json'
        _, data, _ = backlog._capture(batch, {name: pins[name]}, (name,))
        logged = {r['text']: r for rows in data[name].values() for r in rows
                  if r['type'] == 'send' and r['text'] in samples}
        _require(backlog.archive.equal(logged, sent))
        _require(not any((batch / n).exists() for n in backlog.FINAL_FILES[-2:]))
        elapsed = checkpoint() - began

        phase = 'recover-target'
        _record(journal, phase, role=target, elapsed_ms=elapsed, pending=pending['pending_ids_sha256'])
        _require(hooks.start(target) is True)
        offline.remove(target)
        checkpoint(target)
        phase = 'after'
        captured = hooks.capture(phase)
        _require(set(captured) == set(backlog.FINAL_FILES[-2:]))
        pins.update(captured)
        final = backlog.analyze(batch, case, target, expected_sha256=pins, device_keys=keys)
        _require(final['pending_ids_sha256'] == pending['pending_ids_sha256'])
        checkpoint()
        _record(journal, 'reconciled', inputs=pins, messages=len(sent), formal_case_passed=False)
        return dict(final, controller_hold_ms=elapsed)
    except Exception as exc:
        if type(failure_notes) is dict:
            failure_notes['plan_failure'] = dict(
                phase=phase, step=step or phase, online_confirmed=confirmed_count,
                dispatch_index=dispatch_index if phase == 'dispatch' else None, **failure_detail(exc))
        raise ValueError(f'mixed batch halted at {phase}') from None
    finally:
        if journal is not None:
            journal.close()
