"""Private, one-shot per-peer lab relay interruption. No host network settings."""
import os
import re
import subprocess
import time
from contextlib import contextmanager

if __package__:
    from .acceptance_evidence import read, write_new
else:
    from acceptance_evidence import read, write_new


SENDER = {'U-A': 'V-W', 'V-A': 'U-W', 'V-W': 'U-A', 'U-W': 'V-A'}
MIN_OFFLINE = 1_800_100


def mono():
    return time.monotonic_ns() // 1_000_000


def check(condition):
    if not condition:
        raise ValueError('invalid lab outage evidence')


def evidence_ports(obj):
    # Historic two-replica batches carry exactly the two legacy counters.
    ports = obj.get('ports', [38443, 38444])
    check(type(ports) is list and 2 <= len(ports) <= 102
          and all(type(p) is int and (p in (38443, 38444) or 38447 <= p <= 38546) for p in ports)
          and ports == sorted(set(ports)))
    fields = {f'rejected_{p}' for p in ports}
    check({k for k in obj if k.startswith('rejected_')} == fields)
    check(all(type(obj[k]) is int and obj[k] >= 0 for k in fields | {'rejected'}))
    check(obj['rejected'] == sum(obj[k] for k in fields))
    return tuple(ports)


def response(path, action, bridge, guard, session=None):
    file = path / ('n3-ready.json' if action == 'ready' else 'n3-'+action+'-ack.json')
    deadline = mono()+10000
    while True:
        guard()
        check(bridge.poll() is None and mono() < deadline)
        if file.is_file():
            break
        time.sleep(.05)
    obj = read(file)
    check(obj['action'] == action and re.fullmatch('[a-f0-9]{32}', obj['session_id'])
          and (session is None or obj['session_id'] == session))
    check(all(type(obj[k]) is int and obj[k] >= 0 for k in ('wall_ms', 'mono_ms', 'aborted')))
    evidence_ports(obj)
    # The relay announces readiness before the four applications launch.
    horizon = 600000 if action == 'ready' else 15000
    check(0 <= mono()-obj['mono_ms'] <= horizon and abs(time.time_ns()//1_000_000-obj['wall_ms']) <= horizon)
    return obj


def command(path, session, action, bridge, guard):
    guard()
    check(action in ('cut','resume') and os.name == 'nt' and bridge.poll() is None)
    tmp = path / ('outage-'+action+'.tmp')
    target = path / ('n3-'+action+'.json')
    check(not target.exists() and not (path / ('n3-'+action+'-ack.json')).exists())
    write_new(tmp, dict(session_id=session, action=action))
    # Windows rename fails if a stale command is already present.
    began = mono()
    tmp.rename(target)
    reply = response(path, action, bridge, guard, session)
    check(reply['mono_ms'] >= began)
    return reply


@contextmanager
def _watch_probe(phone, probe, on_timeout, on_error=None):
    started = mono()
    try:
        yield
    except subprocess.TimeoutExpired:
        # Never persist the command, its output, or the USB identifier.
        if on_timeout is not None:
            on_timeout(phone, probe, started)
        raise
    except RuntimeError as exc:
        # live.call may include private device names and stderr. Keep only
        # the numeric ADB exit status, never the command or error string.
        if on_error is not None:
            status = re.match(r'^adb exit ([0-9]{1,3}):', str(exc))
            code = int(status[1]) if status and int(status[1]) <= 255 else None
            reason = 'adb_exit' if code is not None else 'runtime_error'
            if probe == 'foreground' and str(exc).strip() == 'adb exit 2:':
                reason = 'resumed_record_unavailable'
            on_error(phone, probe, started, reason, code)
        raise


def foreground(live, profile, phones, *, on_loss=None, on_timeout=None, on_error=None):
    # Reduce activity information to one boolean on each device. The bridge
    # intentionally cannot complete a TLS handshake for the disconnected peer.
    for device in phones:
        # A normal grep miss used to exit 1. The ADB wrapper raised on that
        # exit before the controller could record which role lost focus.
        # Keep raw activity names inside the device shell.
        cmd = ('focus=$(dumpsys activity activities | grep -E "mResumedActivity|topResumedActivity") '
               '|| exit 2; case "$focus" in *"' + live.APP + '/"*) echo resumed ;; '
               '*) echo background ;; esac')
        with _watch_probe(device, 'foreground_guard', on_timeout, on_error):
            live.guard_phone(profile, device, 150)
        with _watch_probe(device, 'foreground', on_timeout, on_error):
            state = live.adb(profile, device, 'shell', cmd, timeout=8).strip()
        if state != b'resumed':
            if state == b'background' and on_loss is not None:
                on_loss(device)
            elif state != b'background' and on_error is not None:
                on_error(device, 'foreground', None, 'unexpected_status', None)
            raise RuntimeError('lab activity no longer in foreground')


class Outage:
    def __init__(self, live, profile, root, path, bridge, target, guard, routes, *, space=None):
        self.live, self.profile, self.root, self.path = live, profile, root, path
        self.bridge, self.target, self.guard = bridge, target, guard
        self.routes = routes
        self.space = space
        self.observations = []

    def _record_failure(self, name, phone, **details):
        cut = getattr(self, 'cut', None)
        record = dict(offline=self.target if self.target in SENDER else None,
                      phone=phone if phone in ('U-A', 'V-A') else None,
                      since_cut_ms=mono()-cut['mono_ms'] if cut else None,
                      foreground_checks=len(self.observations),
                      formal_case_passed=False, **details)
        try:
            write_new(self.path/name, record)
        except OSError:
            # Preserve prior evidence and propagate the original failure.
            pass

    def _record_foreground_loss(self, phone):
        self._record_failure('foreground-failure.json', phone)

    def _record_timeout(self, phone, probe, started):
        self._record_failure('probe-timeout.json', phone, probe=probe, elapsed_ms=mono()-started)

    def _record_error(self, phone, probe, started, reason, code):
        self._record_failure('probe-error.json', phone, probe=probe, reason=reason,
                             adb_exit=code, elapsed_ms=mono()-started if started is not None else None)

    def check_peer(self):
        self.guard()
        check(self.bridge.poll() is None)
        foreground(self.live, self.profile, self.live.PHONES, on_loss=self._record_foreground_loss,
                   on_timeout=self._record_timeout, on_error=self._record_error)
        for phone in self.live.PHONES:
            with _watch_probe(phone, 'route_check', self._record_timeout, self._record_error):
                check(self.live.check_network(self.profile, phone, 150) == self.routes[phone])
        self.observations.append(mono())

    def start(self):
        self.check_peer()
        hello = response(self.path, 'ready', self.bridge, self.guard)
        self.session = hello['session_id']
        self.cut = command(self.path, self.session, 'cut', self.bridge, self.guard)
        check(self.cut['mono_ms'] >= hello['mono_ms'] and self.cut.get('ports') == hello.get('ports'))

    def watch(self):
        self.guard()
        check(self.bridge.poll() is None)
        if self.space is not None:
            self.space.check('outage')
        if mono()-self.observations[-1] >= 30000:
            self.check_peer()

    def recover(self, before, plan):
        if __package__:
            from .acceptance_live_offline import verify_pending
        else:
            from acceptance_live_offline import verify_pending
        deadline = self.cut['mono_ms'] + MIN_OFFLINE
        while mono() < deadline:
            self.watch()
            time.sleep(min(1, max(0, deadline-mono()) / 1000))
        # Read capacity before the final evidence snapshot and never during
        # the 32-second quiet window following the resume acknowledgement.
        if self.space is not None:
            self.space.check('resume', force=True)
        self.check_peer()
        snapshot = self.live.audit(self.root, self.path/'pending.json', self.path/'before.json', 300)
        proof = verify_pending(before, snapshot, plan, self.target)
        checked = time.time_ns() // 1_000_000
        check(proof['pending'] == 100 and proof['verified'] == 200)
        write_new(self.path/'pending-verified.json', proof)
        self.check_peer()
        result = command(self.path, self.session, 'resume', self.bridge, self.guard)
        check(self.cut.get('ports') == result.get('ports'))
        record = dict(offline=self.target, offline_ms=self.cut['wall_ms'], online_ms=result['wall_ms'],
                      offline_mono_ms=self.cut['mono_ms'], online_mono_ms=result['mono_ms'],
                      elapsed_ms=result['mono_ms']-self.cut['mono_ms'], pending_checked_ms=checked,
                      denied=result['rejected'], foreground_checks=len(self.observations),
                      max_check_gap_ms=max(y-x for x,y in zip(self.observations,self.observations[1:])))
        write_new(self.path/'outage.json', record)
        check(record['elapsed_ms'] >= 1800000 and record['denied'] > self.cut['rejected']
              and record['offline_ms'] <= checked <= record['online_ms'])
        # No clock, sync, UI, or snapshot workload in the first ten seconds.
        # A late recovery is retained, even if all signatures eventually arrive.
        while mono() < result['mono_ms']+32000:
            self.guard()
            time.sleep(.5)
        self.check_peer()
        # Keep outage.json as originally captured at resume. Include the
        # subsequent successful foreground observation only after the quiet window.
        write_new(self.path/'foreground.json',
                  dict(offline=self.target, checks_mono_ms=list(self.observations)))

    def wait_receipts(self, plan):
        for i in range(15):
            self.watch()
            state = self.live.audit(self.root, self.path/f'outage-receipts-{i}.json',
                                    self.path/'before.json', len(plan)*3, interim=True)
            if state['aligned'] and state['observed_deliveries_verified']:
                return
            time.sleep(3)
        raise RuntimeError('outage recovery still pending')
