"""One automatic U-W restart in a pending MD-15 or MD-18 batch.

No transport or process implementation lives here. The caller owns the
exclusive lease, independent watchdog, fixture, queue checks and teardown on
every exit. Retain the returned hashes externally before capturing after.json
and events.json. Only windows_persistence.analyze can join all ten files.
"""
from copy import deepcopy
from pathlib import Path
import re
from typing import Protocol

from . import mixed_backlog as backlog, mixed_capture as seal, mixed_plan as plan
from . import windows_persistence as persistence


require = backlog.require
NS_PER_MS = 1_000_000
LIMIT_MS = persistence.mono.MAX_PROBE_AGE_MS


class Hooks(Protocol):
    """Bounded operations on the reserved local lab worker only.

    Before launch, stopped checks the original exit, connections and command
    queue. observer_verified checks the deployment against an independently
    pinned build containing the persistence observer. launch starts the
    offscreen worker once and returns its PID without waiting for startup
    sync. alive checks the original process handle as well as the PID.
    ready returns None only while awaiting the new ready file. inspect and
    clock each post ONE read-only command, validate the corresponding reply
    ID and return the full response. No callback may dispatch a business
    message or perform a manual sync.
    """
    def guard(self, remaining_ms: int, *, quiet: bool) -> None | bool: ...
    def observer_verified(self, build: str, hashes: dict) -> bool: ...
    def stopped(self) -> plan.Stopped: ...
    def launch(self) -> int: ...
    def alive(self, pid: int) -> bool: ...
    def ready(self) -> dict | None: ...
    def inspect(self) -> dict: ...
    def clock(self) -> dict: ...
    def monotonic_ns(self) -> int: ...
    def sleep(self, seconds: float) -> None: ...


class _Window:
    def __init__(self, hooks):
        self.hooks = hooks
        self.last = self.start = self.pid = None

    def now(self):
        tick = self.hooks.monotonic_ns()
        require(type(tick) is int and tick >= 0 and (self.last is None or tick >= self.last))
        if self.start is not None:
            require(tick - self.start <= LIMIT_MS * NS_PER_MS)
        self.last = tick
        return tick

    def guard(self, *, quiet=False):
        now = self.now()
        elapsed_ms = 0 if self.start is None else (now - self.start) // NS_PER_MS
        result = self.hooks.guard(LIMIT_MS - elapsed_ms, quiet=quiet)
        require(result is None or result is True)
        if self.pid is not None:
            require(self.hooks.alive(self.pid) is True)
        return self.now()

    def pause(self, wake_ns, *, quiet):
        now = self.guard(quiet=quiet)
        deadline = self.start + LIMIT_MS * NS_PER_MS
        require(now < deadline)
        wake_ns = min(wake_ns, deadline)
        if now < wake_ns:
            self.hooks.sleep(min(.5, (wake_ns - now) / 1_000_000_000))
            require(self.now() > now)

    def before_command(self):
        require(self.guard() - self.start < LIMIT_MS * NS_PER_MS)


def _verify_files(batch, pins):
    for name, digest in pins.items():
        require(seal.sha(seal._file(batch, name)) == digest)


def _pending(batch, case, target, pins, keys, previous, hooks):
    require(isinstance(previous, plan.Running) and previous.key_id == keys[target])
    require(type(previous.pid) is int and previous.pid > 0)
    require(re.fullmatch('[a-f0-9]{32}', previous.mono_session))
    tag, data, hashes = backlog._capture(batch, pins, backlog.PENDING_FILES)
    spec = data['plan.json']
    samples, sibling, native = backlog._plan(spec, tag, case, target)
    _, current, waiting = backlog._pending(data, hashes, len(samples), native, target)
    messages = backlog._events(data['pending-events.json'], samples, current, data['pending.json']['added'],
                               keys, sibling, case, target)
    require({messages[m][2][target] for m in samples} == waiting)
    # The pinned v28 inspector cannot report per-message persistence times.
    require(int(spec['build'].removeprefix('windows-live-v')) > 28)
    require(hooks.observer_verified(spec['build'], backlog.archive.build_hashes(spec)) is True)
    return messages, samples


def _calibrate(window, hooks, ready, snapshot):
    # Match the outward rounding of acceptance_live_monotonic.probe. Exclude
    # the guard, ready-file reads and disk writes from the probe interval.
    start = window.now()
    reply = hooks.clock()
    end = window.now()
    require(reply['ok'] is True and reply['surface'] == 'wpf_offscreen')
    require(type(reply['pid']) is int and reply['pid'] == window.pid)
    require(reply['session_id'] == reply['mono_session'] == ready['mono_session'])
    require(re.fullmatch('t[a-f0-9]{32}', reply['id']) and reply['id'] != snapshot['id'])
    require(persistence.mono.valid_time(reply['mono_ms']))
    return dict(host_send_ms=start // NS_PER_MS, host_receive_ms=(end + NS_PER_MS - 1) // NS_PER_MS,
                device_ms=reply['mono_ms'], mono_session=reply['mono_session'])


def capture(batch, case, target, *, previous, expected_sha256, device_keys, hooks: Hooks):
    """Return four new pins. Keep partial evidence and never retry an uncertain launch."""
    # V-W still supplies the ordinary VM clock gate. Do not post to a
    # stopped VM or silently substitute an alternative time source.
    require(target == 'U-W')
    batch, keys, pins = Path(batch), device_keys.copy(), expected_sha256.copy()
    names = persistence.files(target)[-4:]
    window = _Window(hooks)
    window.guard()
    messages, samples = _pending(batch, case, target, pins, keys, previous, hooks)
    for name in backlog.FINAL_FILES[-2:] + names:
        path = batch/name
        require(not path.exists() and not path.is_symlink())
    window.guard()
    off = hooks.stopped()
    require(isinstance(off, plan.Stopped) and off.process_gone is True and off.network_gone is True)
    _verify_files(batch, pins)
    window.guard(quiet=True)
    # Exclusive create and flush first. The upper bound deliberately includes
    # this write. An exception from launch must leave a durable reservation.
    window.start = window.now()
    launch = dict(host_mono_ms=window.start // NS_PER_MS, previous_pid=previous.pid,
                  previous_mono_session=previous.mono_session)
    result = {names[0]: seal._save(batch, names[0], launch)}
    require(window.guard(quiet=True) - window.start < (LIMIT_MS - 10_000) * NS_PER_MS)
    window.pid = hooks.launch()
    require(type(window.pid) is int and window.pid > 0 and window.pid != previous.pid)
    quiet_end = window.now() + 10_000 * NS_PER_MS
    while window.now() < quiet_end:
        window.pause(quiet_end, quiet=True)

    while True:
        window.before_command()
        ready = deepcopy(hooks.ready())
        if ready is not None:
            break
        window.pause(window.now() + 250 * NS_PER_MS, quiet=False)
    window.guard()
    require(ready['ok'] is True and ready['surface'] == 'wpf_offscreen' and ready['local_n3'] is False)
    require(type(ready['pid']) is int and ready['pid'] == window.pid and ready['device_key_id'] == keys[target])
    session = ready['mono_session']
    require(re.fullmatch('[a-f0-9]{32}', session) and session == ready['session_id'] != previous.mono_session)
    result[names[1]] = seal._save(batch, names[1], ready)
    window.before_command()
    snapshot = deepcopy(hooks.inspect())
    window.guard()
    require(snapshot['ok'] is True and snapshot['session_id'] == session)
    require(re.fullmatch('t[a-f0-9]{32}', snapshot['id']))
    result[names[2]] = seal._save(batch, names[2], snapshot)
    window.before_command()
    probe = _calibrate(window, hooks, ready, snapshot)
    window.guard()
    result[names[3]] = seal._save(batch, names[3], probe)

    session, start = persistence._session(launch, ready, snapshot, probe, keys[target])
    persistence._inspect(snapshot, messages, samples, target, session, probe, start)
    window.guard()
    require(backlog.archive.equal(ready, hooks.ready()))
    _verify_files(batch, {**pins, **result})
    window.guard()
    return result
