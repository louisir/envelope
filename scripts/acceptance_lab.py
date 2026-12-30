"""Non-interactive, fail-closed preflight for the shared four-device lab.

No input injection, app launch, installation, power or connectivity changes.
Identifiers exist only in the local inventory. Reports use logical device IDs.
"""
import argparse
import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

if __package__:
    from .acceptance_evidence import read, write_new
else:
    from acceptance_evidence import read, write_new

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / '.local-secrets' / 'acceptance-lab.json'
CHINA = timezone(timedelta(hours=8))
# Include both ends of the job. LG uses the local attendance calendar.
EXCLUSIONS = {'U-A': ((465, 555), (1065, 1215)),   # 07:45-09:15, 17:45-20:15
              'V-A': ()}  # Queue admission and live reservation checks still apply.
MOTOROLA_QUEUE_SINCE = datetime(2026, 12, 28, 23, 0, tzinfo=CHINA)
LABELS = ('U-A', 'V-A', 'U-W', 'V-W')


class Blocked(Exception):
    pass


# Snapshot of the attendance project's offline_workday calendar. No network,
# external executable or ADB access during time checks. Keep historical
# reservations unchanged before the workday policy took effect.
_LG_HOLIDAYS_2027 = {
    date(2027, month, day)
    for month, first, last in ((1, 1, 3), (2, 5, 13), (4, 3, 5), (5, 1, 5),
                               (6, 9, 9), (9, 15, 15), (10, 1, 7))
    for day in range(first, last + 1)
}
_LG_MAKEUP_2027 = {date(2027, m, d) for m, d in ((1, 31), (2, 14), (5, 8), (9, 26), (10, 9))}


def lg_workday(day):
    if day < date(2026, 12, 26):
        return True
    if day.year == 2026:
        return day.weekday() < 5
    if day.year == 2027:
        return day in _LG_MAKEUP_2027 or (day.weekday() < 5 and day not in _LG_HOLIDAYS_2027)
    # Keep the time slot reserved if the next year's schedule is unavailable.
    try:
        from chinese_calendar import is_workday
        return is_workday(day) is not False
    except (ImportError, NotImplementedError):
        return True


def allowed(device, now, seconds):
    if now.tzinfo is None or type(seconds) is not int or seconds <= 0:
        raise ValueError('a timezone and positive integer duration are required')
    start = now.astimezone(CHINA)
    end = start + timedelta(seconds=seconds)
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    # One evening only, Beijing time. The owner cancelled LG attendance on
    # Dec 20 and reserved both phones from 22:00. No lock or job is waived.
    cutoff = midnight.replace(year=2026, month=12, day=20, hour=22)
    if start < cutoff + timedelta(hours=2) and end > cutoff:
        return False
    windows = EXCLUSIONS[device]
    if device == 'V-A' and start < MOTOROLA_QUEUE_SINCE:
        # Preserve results of schedule checks on historical evidence.
        windows = ((1410, 600),)
        end = min(end, MOTOROLA_QUEUE_SINCE)
    for left, right in windows:
        for day in range(-1, (end.date() - start.date()).days + 1):
            lo = midnight + timedelta(days=day, minutes=left)
            hi = midnight + timedelta(days=day + (right <= left), minutes=right)
            if device == 'U-A' and (left, right) == (1065, 1215) and lo.date() == cutoff.date():
                continue
            if start < hi and end > lo:
                if device == 'U-A' and not lg_workday(lo.date()):
                    continue
                return False
    return True


def execute(argv, timeout=12):
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, check=True,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return proc.stdout.decode('utf-8', errors='strict').strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        # Never include a command line, identity file or raw device data in a report.
        raise Blocked('probe_failed') from None


def check_lock(path):
    # Both owners use Windows byte-range locks at offset zero. A read from
    # another handle is denied while they own it. Never hold a competing lock.
    if os.name != 'nt':
        raise Blocked('windows_lock_probe_unavailable')
    try:
        with path.open('rb', buffering=0) as stream:
            if not stream.read(1):
                raise Blocked('unknown_lock_state')
    except OSError:
        raise Blocked('device_busy_or_lock_unavailable') from None


def check_reservations(label, serial, profile):
    if label == 'U-A':
        directory = Path(profile['attendance']) / 'adb' / '.dual-adb'
        check_lock(directory / 'priority/session.lock')
        check_lock(directory / 'session.lock')
    else:
        directory = Path(profile['training'])
        check_lock(directory / 'ap_hym/logs/.locks' / (serial + '.lock'))
        audit = directory / 'logs/audit'
        check_lock(audit / 'ap-hym-delivery' / (serial + '.lock'))
        release = read(audit / 'night-training-latest.json')['shared_release']
        folder = Path(release['handoff']).resolve().parent
        terminal = Path(release['motorola_terminal']).resolve()
        if (not folder.is_relative_to(audit.resolve()) or terminal.parent != folder
                or not folder.is_dir() or not re.fullmatch('[0-9a-f]{64}', release['release_sha256'])):
            raise Blocked('unknown_training_state')
        if any(folder.glob('motorola-*.reservation')) and not terminal.is_file():
            raise Blocked('motorola_reserved')


def _separate_training_phone(proc, args, profile):
    """Recognize only the dedicated, explicitly USB-pinned Samsung job.

    Do not infer ownership from a different serial alone (TCP aliases exist).
    Unrecognized invocations, inventory ambiguity and lookup errors stay busy.
    """
    if (not profile or len(args) != 10 or list(args[1:4]) != ['-S', '-B', '-u']
            or args[5] != '--serial' or list(args[7:9]) != ['--execute', '--expect-version']
            or not re.fullmatch('[a-zA-Z0-9_.-]+', args[9])
            or not re.fullmatch('[a-zA-Z0-9_-]{6,64}', args[6])):
        return False
    try:
        root = Path(profile['training']).resolve(strict=True)
        script = root/'gui_agent/scripts/ap_hym_local_full.py'
        if ((Path(proc.cwd())/args[4]).resolve(strict=True) != script
                or script.resolve(strict=True) != script
                or args[6] in (profile['V-A'], profile['U-A'])):
            return False
        lines = [line.split() for line in execute(['adb','devices','-l'],timeout=4).splitlines()]

        def matches(serial, model):
            rows = [r for r in lines if r and r[0] == serial]
            return (len(rows) == 1 and rows[0][1:2] == ['device'] and
                    [v for v in rows[0] if v.startswith('model:')] == ['model:'+model])
        return matches(args[6], 'SM_G998N') and matches(profile['V-A'], 'XT2175_2')
    except (Blocked, KeyError, OSError, ValueError, TypeError, RuntimeError):
        return False


def _python_job_running(pattern, processes, exited, *, fresh=False, incomplete=Blocked,
                        training_profile=None):
    """Inspect only Python launch arguments. Never persist them or cache a decision."""
    gap = None
    seen = False
    for proc in processes:
        try:
            name = proc.name() if fresh else proc.info['name']
            if not isinstance(name, str):
                # The first pass uses an explicit psutil access-denied marker.
                raise Blocked('unknown_process_state:unreadable_name')
            if not name.strip():
                gap = 'empty_name'
                continue
            seen = True
            if not re.fullmatch(r'python(w|3)?[.]exe', name, re.IGNORECASE):
                continue
            args = proc.cmdline()
            if not isinstance(args, (tuple, list)) or not all(isinstance(a, str) for a in args):
                raise Blocked('unknown_process_state:unreadable_args')
            command = ' '.join(args)
            if re.search(pattern, command, re.IGNORECASE):
                if _separate_training_phone(proc, args, training_profile):
                    continue
                return True
            if not args or not args[0].strip():
                gap = 'empty_args'
        except exited:
            # Only the queried process is known to be gone. An exception
            # raised by the iterator itself must never truncate the scan.
            continue
        except OSError as error:
            if isinstance(error, PermissionError):
                raise
            if isinstance(error, (InterruptedError, BlockingIOError)):
                gap = 'interrupted_read'
            elif getattr(error, 'winerror', None) == 299:  # ERROR_PARTIAL_COPY
                gap = 'partial_copy'
            else:
                raise
    # Finish looking for a positive match even after a transient gap.
    if gap or not seen:
        raise incomplete('unknown_process_state:' + (gap or 'empty_snapshot'))
    return False


def check_shared(label, serial, profile):
    check_reservations(label, serial, profile)
    # Detect overlap even when another task has launched but has not yet
    # acquired its lock. Repeated PowerShell/CIM startup during measurement
    # competes for CPU with both replicas. Use the local process table if
    # available, with the same filters and a fresh snapshot on every probe.
    pattern = (r'checkin(?:_morning|_evening)?\.py\b' if label == 'U-A'
               else r'(?:ap_hym|daily_sheep|botdroid|night-training|run_daily_tasks)')
    try:
        import psutil
    except ImportError:
        pass
    else:
        class IncompleteSnapshot(Blocked):
            pass

        def fresh_processes():
            # Do not reuse process_iter's Windows name cache or clear it
            # underneath other threads. Include PID 0 and system processes.
            for pid in psutil.pids():
                try:
                    yield psutil.Process(pid)
                except psutil.NoSuchProcess:
                    continue

        for retry in (False, True):
            try:
                processes = fresh_processes() if retry else psutil.process_iter(['name'], ad_value=object())
                busy = _python_job_running(pattern, processes, psutil.NoSuchProcess,
                                           fresh=retry, incomplete=IncompleteSnapshot,
                                           training_profile=profile if label == 'V-A' else None)
            except IncompleteSnapshot:
                if retry:
                    raise
            except (psutil.AccessDenied, PermissionError):
                raise Blocked('unknown_process_state:access_denied') from None
            except (psutil.NoSuchProcess, InterruptedError, BlockingIOError):
                if retry:
                    raise Blocked('unknown_process_state:interrupted_snapshot') from None
            except OSError as error:
                # Name prefetch may itself fail before yielding a process.
                if getattr(error, 'winerror', None) != 299:
                    raise Blocked('unknown_process_state:enumeration_failed') from None
                if retry:
                    raise Blocked('unknown_process_state:partial_copy') from None
            except (psutil.Error, KeyError, TypeError, ValueError, AttributeError, RuntimeError):
                raise Blocked('unknown_process_state:enumeration_failed') from None
            else:
                if busy:
                    raise Blocked('other_job_running')
                check_reservations(label, serial, profile)
                return
            # No device access or partial result between attempts.
            check_reservations(label, serial, profile)
            time.sleep(.1)
            check_reservations(label, serial, profile)
    script = ("$ErrorActionPreference='Stop'; $all=@(Get-CimInstance Win32_Process); "
              "$unknown=$all.Count -eq 0; foreach($p in $all){"
              "if([string]::IsNullOrWhiteSpace($p.Name)){$unknown=$true; continue}; "
              "if($p.Name -notmatch '^python(w|3)?[.]exe$'){continue}; "
              "if([string]::IsNullOrWhiteSpace($p.CommandLine)){$unknown=$true; continue}; "
              f"if($p.CommandLine -match '{pattern}'){{'busy'; return}} }}; "
              "if($unknown){'unknown'}else{'idle'}")
    result = execute(['pwsh', '-NoProfile', '-NonInteractive', '-Command', script])
    if result == 'busy':
        raise Blocked('other_job_running')
    if result != 'idle':
        raise Blocked('unknown_process_state:cim_incomplete')
    check_reservations(label, serial, profile)


def probe_phone(label, profile, seconds):
    serial = profile[label]
    if not re.fullmatch(r'[A-Za-z0-9_-]{6,64}', serial) or profile['U-A'] == profile['V-A']:
        raise Blocked('ambiguous_device')
    check_shared(label, serial, profile)
    if not allowed(label, datetime.now(CHINA), seconds):
        raise Blocked('protected_window')
    # Pin USB serial. A TCP transport for the same hardware is not another phone.
    commands = ['getprop ' + name for name in ('ro.serialno', 'ro.product.manufacturer',
                'ro.product.model', 'ro.build.version.release', 'ro.build.version.sdk',
                'ro.product.cpu.abi', 'sys.boot_completed')]
    fields = execute(['adb', '-s', serial, 'shell', '; '.join(commands)]).splitlines()
    if len(fields) != 7 or fields[0] != serial or fields[6] != '1':
        raise Blocked('device_mismatch_or_not_booted')
    if fields[1].lower() != {'U-A': 'lge', 'V-A': 'motorola'}[label] or fields[5] != 'arm64-v8a':
        raise Blocked('wrong_phone_or_abi')
    return dict(manufacturer=fields[1], model=fields[2], android=fields[3], api=int(fields[4]),
                abi=fields[5], hardware_sha256=hashlib.sha256(serial.encode()).hexdigest())


def probe_windows(label, profile):
    if label == 'U-W':
        if (platform.system() != 'Windows' or platform.machine().upper() != 'AMD64'
                or platform.node().casefold() != profile[label].casefold()):
            raise Blocked('unexpected_local_host')
        return dict(os=platform.version(), arch='x64')
    vm = profile[label]
    target = vm['target']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+@[A-Za-z0-9][A-Za-z0-9.-]+', target):
        raise Blocked('invalid_ssh_destination')
    key = Path(vm['identity']).expanduser()
    if not key.is_file():
        raise Blocked('ssh_key_unavailable')
    script = """$ErrorActionPreference='Stop'
    [pscustomobject]@{machine=[Environment]::MachineName;os=[Environment]::OSVersion.Version.ToString()
    arch=$env:PROCESSOR_ARCHITECTURE;dotnet=[bool](Get-Command dotnet -ErrorAction SilentlyContinue)
    free=[IO.DriveInfo]::new($env:SystemDrive).AvailableFreeSpace} | ConvertTo-Json -Compress"""
    encoded = base64.b64encode(script.encode('utf-16-le')).decode()
    result = json.loads(execute(['ssh', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
        '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=5', '-o', 'ConnectionAttempts=1',
        '-i', str(key), target, 'powershell.exe -NoProfile -NonInteractive -EncodedCommand ' + encoded]))
    if (result.pop('machine').casefold() != vm['machine'].casefold() or result['arch'] != 'AMD64'
            or vm['machine'].casefold() == profile['U-W'].casefold()):
        raise Blocked('unexpected_remote_host')
    return result


def probe(profile, seconds=120, labels=LABELS):
    if not 30 <= seconds <= 86400:
        raise ValueError('budget must be 30..86400 seconds')
    rows = {}
    for label in labels:
        try:
            if label in EXCLUSIONS:
                if not allowed(label, datetime.now(CHINA), seconds):
                    raise Blocked('protected_window')
                info = probe_phone(label, profile, seconds)
            else:
                info = probe_windows(label, profile)
            rows[label] = dict(status='reachable', **info)
        except Blocked as error:
            rows[label] = dict(status='blocked', reason=str(error))
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            rows[label] = dict(status='blocked', reason='incomplete_profile_or_state')
    now = datetime.now(CHINA)
    for label in rows.keys() & EXCLUSIONS.keys():
        if not allowed(label, now, seconds):
            rows[label] = dict(status='blocked', reason='protected_window')
    return dict(checked_at=now.isoformat(), budget_seconds=seconds, devices=rows,
                all_reachable=set(rows)==set(LABELS) and all(x['status']=='reachable' for x in rows.values()),
                formal_case_passed=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path, default=PROFILE)
    parser.add_argument('--budget-seconds', type=int, default=120)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--observe-minutes', type=int, default=0,
                        help='record one preflight per minute (read-only availability, not a soak test)')
    args = parser.parse_args()
    if not 0 <= args.observe_minutes <= 7*24*60 or (args.observe_minutes and not args.out):
        parser.error('observation requires --out and at most seven days')
    try:
        if args.observe_minutes:
            args.out.mkdir(parents=True, exist_ok=False)
        ok = True
        origin = time.monotonic()
        for i in range(args.observe_minutes or 1):
            time.sleep(max(0, origin + 60*i - time.monotonic()))
            report = probe(read(args.profile), args.budget_seconds)
            if args.out:
                write_new(args.out / f'{i:05d}.json' if args.observe_minutes else args.out, report)
            print(json.dumps(report), flush=True)
            ok &= report['all_reachable']
        return 0 if ok else 1
    except (ValueError, OSError):
        print('missing or invalid lab profile, duration or output', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
