"""Read-only N3 probe rehearsal with the experimental clients stopped.

Run from the repository root with python -B -m scripts.stage1.outage_probe.
This never unlocks a phone, changes focus, installs a package, or opens a
relay. An inactive, locked phone can have no resumed activity. Never reuse
that result as a foreground observation of a running client.
"""
import argparse
from datetime import datetime
from pathlib import Path
import subprocess
import time

from scripts import acceptance_live as live
from scripts import acceptance_live_outage as outage
from scripts import acceptance_live_space as space


def _time(row, step, operation):
    row['step'] = step
    start = time.monotonic_ns()
    try:
        return operation()
    finally:
        row['elapsed_ms'][step] = (time.monotonic_ns() - start + 999999) // 1000000


def _inactive_focus(profile, role):
    lost = []
    try:
        outage.foreground(live, profile, [role], on_loss=lost.append)
    except RuntimeError as exc:
        if lost == [role] and str(exc) == 'lab activity no longer in foreground':
            return 'background'
        # The phone shell exits 2 if grep did not return a resumed activity.
        # No stderr or command is copied to the evidence. This is *unknown*,
        # even when the same phone was observed to be locked earlier.
        if not lost and str(exc).strip() == 'adb exit 2:':
            return 'unknown'
        raise
    raise live.lab.Blocked('unexpected_lab_foreground')


def _check_phone(profile, role, row):
    def measure(step, operation):
        return _time(row, step, operation)

    live.assert_slot(180)
    measure('identity', lambda: live.guard_phone(profile, role, 180))
    free = measure('space', lambda: space.phone_reading(
        live.adb(profile, role, 'shell', 'df -k /data', timeout=8), role))
    row['space'] = free
    if free['status'] != 'ok':
        raise live.lab.Blocked('storage_low_or_unknown')
    # Match all isolated Envelope packages, including secondary processes.
    # Keep process names on the phone and refuse an unavailable process list.
    command = ("p=$(ps -A -o NAME) || exit 2; test -n \"$p\" || exit 2; "
               "echo \"$p\" | grep -Eq '^com[.]iamlouis[.]envelope[.]lab[0-9]*(:.*)?$'; "
               'case $? in 0) echo busy ;; 1) echo idle ;; *) exit 2 ;; esac')
    state = measure('idle', lambda: live.adb(profile, role, 'shell', command, timeout=8))
    if state.strip() != b'idle':
        raise live.lab.Blocked('lab_not_idle')
    row['inactive_focus'] = measure('foreground', lambda: _inactive_focus(profile, role))
    route = measure('route', lambda: live.check_network(profile, role, 150))
    row['step'] = 'complete'
    return route


def sample(profile, report):
    """Probe each USB device once. No new application command is issued."""
    live.assert_slot(360)
    for role in live.PHONES:
        live.lab.check_shared(role, profile[role], profile)
    routes = set()
    start = live.host_cpu_sample(0)
    try:
        for role in live.PHONES:
            row = report['phones'][role] = dict(elapsed_ms={})
            routes.add(_check_phone(profile, role, row))
        if len(routes) != len(live.PHONES):
            raise live.lab.Blocked('ambiguous_phone_network')
        report['routes_distinct'] = True
        report['inactive_focus_observed'] = all(
            r['inactive_focus'] == 'background' for r in report['phones'].values())
    finally:
        report['host'] = live.host_cpu_intervals([start, live.host_cpu_sample(1)])['intervals'][0]


def execute(run, report):
    import msvcrt
    root = live.BASE / run
    with (live.BASE / 'execution.lock').open('r+b') as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        live.assert_slot(540)
        live.require_fixture_lifetime(root, 540)
        live.check_cluster(root)
        profile = live.read(live.lab.PROFILE)
        vm = live.VM(profile, run)
        try:
            live.require_idle_windows(root, vm)
            report['vm_space'] = space.vm_reading(vm)
            if report['vm_space']['status'] != 'ok':
                raise live.lab.Blocked('storage_low_or_unknown')
        finally:
            vm.close()
        sample(profile, report)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', choices=sorted(live.LAB_PACKAGES))
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    path = args.out.absolute()
    if path.exists() or not path.parent.is_dir():
        parser.error('use an unused report path in an existing directory')
    live.APP = live.LAB_PACKAGES[args.run]
    report = dict(run=args.run, at=datetime.now(live.lab.CHINA).isoformat(),
                  scope='stopped_clients_only', formal_case_passed=False,
                  active_foreground_verified=False, phones={}, checks_completed=False)
    report['local_space'] = [space.local_reading(p) for p in (live.BASE, path.parent)]
    if any(v['status'] != 'ok' for v in report['local_space']):
        return 1
    try:
        execute(args.run, report)
        report['checks_completed'] = True
    except Exception as error:
        report['failure'] = 'timeout' if isinstance(error, subprocess.TimeoutExpired) else type(error).__name__
    report['finished'] = datetime.now(live.lab.CHINA).isoformat()
    live.write_new(path, report)
    return 0 if report['checks_completed'] and report['inactive_focus_observed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
