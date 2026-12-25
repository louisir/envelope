"""MD-15/18 hooks for an already reserved, isolated four-client session.

The owner holds execution.lock, monitors the watchdog, owns both Windows
workers, and must close the relay and reconcile on every exit. No event
observed here authorizes a retry. This adapter supports stopping a phone.
"""
import os
import re
import time

import psutil

from .. import acceptance_live as live, acceptance_live_outage as outage
from ..acceptance_evidence import loads, read, sha, write_new
from ..acceptance_live_clock_bridge import phone_probe
from ..acceptance_live_stalls import require
from . import mixed_delivery as delivery
from . import mixed_plan as plan
from .mixed_capture import MixedCapture


def _package():
    if live.APP not in live.LAB_PACKAGES.values() or not re.fullmatch(
            r'com\.iamlouis\.envelope\.lab[0-9]*', live.APP):
        raise ValueError('unknown lab application')
    return live.APP


def phone_stopped(profile, role, address):
    """Require Android force-stop, no package process and no relay stream."""
    name = _package()
    live.guard_phone(profile, role, 180)
    user = live.adb(profile, role, 'shell', 'am get-current-user', timeout=8).strip()
    # The lab was deployed to its primary profile. Never target another user.
    require(user == b'0')
    cmd = (f'pkg=$(dumpsys package {name} | grep -E "^ *User 0:") || exit 2; '
           'case " $pkg " in *" stopped=true "*) ;; *) exit 3 ;; esac; '
           'p=$(ps -A -o NAME) || exit 2; test -n "$p" || exit 2; '
           'echo "$p" | grep -Eq "^' + name.replace('.', '[.]') + '(:.*)?$"; '
           'test "$?" = 1 && echo stopped')
    require(live.adb(profile, role, 'shell', cmd, timeout=8).strip() == b'stopped')
    return not any(c.status == 'ESTABLISHED' and c.raddr and c.raddr.ip == address
                   and c.laddr.ip == live.HOST and c.laddr.port in (38443, 38444)
                   for c in psutil.net_connections('tcp'))


def _tail(profile, root, vm, role):
    if role in live.PHONES:
        raw = live.private(profile, role, 'cd files/lab && if test -f events.jsonl; '
                           'then tail -n 32 events.jsonl; fi', timeout=8)
        return delivery.read_tail(raw)
    require(role in ('U-W', 'V-W'))
    file = ((live.local_state(root) / 'events.jsonl').open('rb') if role == 'U-W'
            else vm.sftp.open(vm.root + 'state/events.jsonl', 'rb'))
    with file:
        file.seek(0, os.SEEK_END)
        first = max(0, file.tell() - 65536)
        file.seek(first)
        return delivery.read_tail(file.read(65536), truncated=first > 0)


def fixture_keys(root):
    keys = {d: read(root/'cluster'/(d+'.json'))['certificate']['device_contact']['key_id']
            for d in live.LABELS}
    require(len(set(keys.values())) == 4 and all(re.fullmatch('[0-9a-f]{32}', k) for k in keys.values()))
    return keys


class PhoneRun:
    def __init__(self, owner, batch, target, pins):
        require(target in live.PHONES and batch.parent == owner.root)
        self.owner, self.batch, self.target = owner, batch, target
        self.profile, self.vm, self.root = owner.profile, owner.vm, owner.root
        self.keys = fixture_keys(self.root)
        self.pins = dict(pins)
        self.addresses = dict(owner.routes)
        self.off = set()
        self.states = {}
        self.command_log = {}
        self.checks = []
        self.wall_checks = []
        self.automatic_pins = {}
        self.initial_digest = {r: sha(self.root/'cluster'/(r+'.json')) for r in live.LABELS}
        self.collector = MixedCapture(batch, expected_sha256=self.pins, device_keys=self.keys,
                                      identity=self.identity, events=self.events, audit=self.audit)

    @staticmethod
    def now_ms():
        return time.monotonic_ns() // 1_000_000

    def identity(self):
        require(all(sha(self.root/'cluster'/(r+'.json')) == h for r, h in self.initial_digest.items()))
        require(set(self.states) == set(live.LABELS))
        for role, state in self.states.items():
            if role not in self.off:
                require(isinstance(state, plan.Running) and state.key_id == self.keys[role])
        return fixture_keys(self.root)

    def guard(self, phase, remaining_hold_ms):
        self.owner.guard(remaining_hold_ms)
        return True

    def wait_ms(self, delay):
        end = self.now_ms() + delay
        while self.now_ms() < end:
            self.owner.guard(max(0, end - self.now_ms()))
            time.sleep(min(1, max(0, end - self.now_ms()) / 1000))

    def _state(self, role):
        try:
            return self._read_state(role)
        except Exception as exc:
            notes = getattr(self.owner, 'failure_notes', None)
            if type(notes) is dict and role in ('U-A', 'V-A', 'U-W', 'V-W'):
                # Independent USB probes may both fail. Never overwrite one with the other.
                notes['observation_' + role] = dict(stopped=role in self.off, **plan.failure_detail(exc))
            raise

    def _read_state(self, role):
        if role not in live.PHONES:
            return self.owner.windows_state(role, role in self.off)
        if role in self.off:
            require(phone_stopped(self.profile, role, self.addresses[role]))
            return plan.Stopped(True, True)
        outage.foreground(live, self.profile, [role])
        pid = live.adb(self.profile, role, 'shell', 'pidof ' + _package(), timeout=6).strip()
        require(re.fullmatch(b'[1-9][0-9]*', pid))
        reply = live.worker(self.profile, self.root, self.vm, role, 'clock')
        require(reply['device_key_id'] == self.keys[role])
        return plan.Running(int(pid), reply['mono_session'], reply['device_key_id'])

    def observe(self):
        self.owner.guard(0)
        # Only independent USB transports are concurrent. Keep the SFTP
        # channel single-owner, even while reading ready and event files.
        state = live.parallel(self._state, live.PHONES)
        for role in ('U-W', 'V-W'):
            state[role] = self._state(role)
        self.states = state
        self.checks.append(dict(at=self.now_ms(), stopped=sorted(self.off),
                                active={r: dict(pid=v.pid, mono_session=v.mono_session)
                                        for r, v in state.items() if isinstance(v, plan.Running)}))
        self.owner.guard(0)
        return state

    def events(self, roles):
        require(not self.off.intersection(roles))
        self.owner.guard(0)
        return live.events(self.profile, self.root, self.vm, roles)

    def audit(self, path, prior, count):
        self.owner.guard(0)
        return live.audit(self.root, path, prior, count)

    def claim(self, batch, case, target):
        require(target == self.target)
        self.samples = read(batch/'plan.json')['samples']
        return self.collector.claim(batch, case, target)

    def capture(self, phase):
        self.owner.guard(0)
        if phase == 'after':
            self._check_recovery()
        pins = self.collector.capture(phase)
        if phase == 'after':
            self._check_recovery()
            frozen = read(self.batch/'automatic/before-chat.json')
            final = read(self.batch/'events.json')[self.target]
            require(delivery.equal(frozen, final[:len(frozen)]))
            write_new(self.collector.seal_dir/'recovery.json', dict(
                target=self.target, inputs={p.name: h for p, h in self.automatic_pins.items()},
                final=pins, formal_case_passed=False))
        return pins

    def _check_recovery(self):
        require(self.automatic_pins and all(sha(p) == h for p, h in self.automatic_pins.items()))
        expected = read(self.batch/'automatic/probe.json')['mono_session']
        require(self.states[self.target].mono_session == expected)

    def stop(self, role):
        self.owner.guard(0)
        require(role not in self.off)
        if role == self.target:
            outage.foreground(live, self.profile, [role])
            live.check_bootstrap(self.profile, self.root, role)
            require(live.adb(self.profile, role, 'shell', 'am get-current-user', timeout=8).strip() == b'0')
            live.adb(self.profile, role, 'shell', 'am', 'force-stop', '--user', '0', _package(), timeout=10)
        else:
            require(role == self.target[0]+'-W' and self.off == {self.target})
            self.owner.stop_windows(role)
        self.off.add(role)
        return True

    def _drain(self, role):
        # Do not invoke load, open the chat, or send anything to induce a pull.
        # Observe the first ten seconds without taking fresh DB snapshots.
        path = self.batch/'automatic'
        path.mkdir()
        self.owner.require_idle_phone(role)
        live.check_bootstrap(self.profile, self.root, role)
        require(phone_stopped(self.profile, role, self.addresses[role]))
        live.launch_phone(self.profile, role, path)
        launch = read(path/(role+'-launch.json'))['host_mono_ms']
        live.wait_for_cold_observation(lambda: self.owner.guard(0, quiet=True))
        for i in range(14):
            self.owner.guard(0)
            current = live.audit(self.root, path/f'progress-{i}.json', self.batch/'pending.json', 0, interim=True)
            require(not any(current[k] for k in ('added', 'removed', 'regressions')))
            if current['aligned'] and all(not x['unresolved'] for x in current['replicas'].values()):
                break
            if self.now_ms() - launch > 50000:
                raise RuntimeError('recovery incomplete')
            time.sleep(3)
        else:
            raise RuntimeError('recovery incomplete')
        # A signed delivery may reach the replicas before its local ACK line
        # is flushed. Only reread the log during this interval. Never open a
        # conversation to complete a missing receipt.
        pending = read(self.batch/'pending-events.json')[role]
        for attempt in range(4):
            self.owner.guard(0)
            rows = live.events(self.profile, self.root, self.vm, [role])[role]
            require(delivery.equal(rows[:len(pending)], pending))
            acked = {r['text'] for r in rows[len(pending):] if r['type'] == 'ack'}
            if set(self.samples) <= acked:
                break
            if attempt < 3:
                time.sleep(.5)
        write_new(path/'before-chat.json', rows)
        require(set(self.samples) <= acked)
        delivery.automatic_rows(role, self.samples, self.command_log, rows, self.keys)
        frozen = (path/(role+'-launch.json'), path/'before-chat.json')
        self.automatic_pins = {p: sha(p) for p in frozen}
        seal = self.collector.seal_dir/'automatic-start.json'
        write_new(seal, dict(target=role, pending_events=sha(self.batch/'pending-events.json'),
                             inputs={p.name: h for p, h in self.automatic_pins.items()},
                             formal_case_passed=False))
        self.automatic_pins[seal] = sha(seal)
        self.owner.guard(0)
        outage.foreground(live, self.profile, [role])
        # The clock bridge requires chat_open. Calibrate only after freezing
        # all stores and acknowledgements; never reread the log for timing.
        live.open_chat(self.profile, self.root, role, self.owner.clocks[role]['offset'])
        probe = phone_probe(live, self.profile, role)
        write_new(path/'probe.json', probe)
        report = delivery.recovery(role, self.samples, self.command_log, rows, self.keys, launch, probe)
        write_new(path/'timing.json', report)
        for file in (path/'probe.json', path/'timing.json'):
            self.automatic_pins[file] = sha(file)

    def start(self, role):
        self.owner.guard(0)
        require(role in self.off)
        if role == self.target:
            require(self.off == {role})
            self._drain(role)
        else:
            require(role == self.target[0]+'-W')
            self.owner.start_windows(role)
        self.off.remove(role)
        return True

    def send_and_confirm(self, source, marker):
        require(self.off == {self.target} and self.samples[marker] == source and marker not in self.command_log)
        self.owner.guard(0)
        sessions = {d: s.mono_session for d, s in self.states.items() if d not in self.off}
        def before_clock_recheck():
            self.owner.guard(0)
            for role in live.PHONES:
                live.check_phone(self.profile, role, 180)
                live.lab.check_shared(role, self.profile[role], self.profile)
            self.owner.guard(0)
        self.wall_checks.append(live.guard_send_clock(self.profile, self.root, self.vm,
                                 self.owner.clocks['V-W'], self.batch, len(self.wall_checks),
                                 before_recheck=before_clock_recheck))
        self.owner.guard(0)
        if source in live.PHONES:
            live.guard_phone(self.profile, source, 150)
            outage.foreground(live, self.profile, [source])
        require(not self.owner.space.stopped)
        self.command_log[marker] = None
        response = live.worker(self.profile, self.root, self.vm, source, 'send', text=marker)
        limit = self.now_ms() + 20000
        while self.now_ms() < limit:
            self.owner.guard(0)
            tails = {d: _tail(self.profile, self.root, self.vm, d) for d in sessions}
            result = delivery.confirm(source, self.target, marker, response, tails, self.keys, sessions)
            if result is not None:
                self.command_log[marker] = result[0]
                return result
            time.sleep(.25)
        raise TimeoutError('online receipts missing')

    def run(self, case):
        try:
            return plan.run(self.batch, case, self.target, expected_sha256=self.pins,
                            device_keys=self.keys, hooks=self,
                            failure_notes=getattr(self.owner, 'failure_notes', None))
        finally:
            record = dict(checks=self.checks, vm=self.wall_checks,
                          attempted=len(self.command_log), formal_case_passed=False)
            notes = getattr(self.owner, 'failure_notes', None)
            if type(notes) is dict and 'plan_failure' in notes:
                record['plan_failure'] = notes['plan_failure']
            write_new(self.batch/'mixed-probes.json', record)
