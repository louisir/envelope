"""Free-space guards for the isolated lab, sampled outside timing windows.

The four U-W labels are write locations, not additive capacities. They may
refer to the same volume. No path, address, command output or user identifier
is exported. Never delete or compact a store to satisfy a guard.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import time


GIB = 1024**3
INTERVAL_S = 75
VM_QUERY = r"""
$drive=[IO.DriveInfo]::new([IO.Path]::GetPathRoot($root))
if (!$drive.IsReady -or $drive.DriveType -ne [IO.DriveType]::Fixed) { throw 'storage unavailable' }
"$($drive.TotalSize) $($drive.AvailableFreeSpace)"
"""


def reading(total, free, *, mobile=False):
    if (type(total) is not int or type(free) is not int or
            not 0 < total < 2**63 or not 0 <= free <= total):
        raise ValueError('invalid volume counts')
    minimum = max((3 if mobile else 10)*GIB, (total+19)//20)
    return dict(total_bytes=total, free_bytes=free, required_bytes=minimum,
                margin_bytes=free-minimum, status='ok' if free >= minimum else 'low')


# Android df can report a different bind mount of the same data volume.
# Accept the observed labels only for the corresponding device.
DATA_MOUNTS = {'U-A': '/data/user/0', 'V-A': '/storage/emulated/0/Android/obb'}


def phone_reading(raw, device=None):
    # df -k reports 1024 byte units. Reserved blocks need not be available.
    lines = raw.decode('ascii').strip().splitlines()
    if len(lines) != 2 or not re.fullmatch(
            r'Filesystem\s+(?:1[Kk]|1024)-blocks\s+Used\s+Available\s+Use%\s+Mounted on', lines[0]):
        raise ValueError('unknown df units')
    row = re.fullmatch(r'\S+\s+([0-9]+)\s+([0-9]+)\s+([0-9]+)\s+([0-9]+)%\s+(\S+)', lines[1])
    aliases = DATA_MOUNTS.values() if device is None else (DATA_MOUNTS[device],)
    if not row or (row[5] != '/data' and row[5] not in aliases):
        raise ValueError('unknown data volume')
    total, used, free, percent = map(int, row.groups()[:4])
    if used + free > total or percent > 100:
        raise ValueError('inconsistent data counts')
    return reading(total*1024, free*1024, mobile=True)


def vm_reading(vm):
    # The existing pinned SSH connection owns this read-only, noninteractive
    # probe. The VM run directory may not have been created on first deploy.
    match = re.fullmatch(r'([0-9]+) ([0-9]+)', vm.ps(VM_QUERY, timeout=12).strip())
    if not match:
        raise ValueError('unknown VM volume')
    return reading(*map(int, match.groups()))


def local_reading(path):
    if not path.is_absolute() or str(path).startswith(('\\\\', '//')):
        raise ValueError('unexpected volume path')
    usage = shutil.disk_usage(path)
    return reading(usage.total, usage.free)


def _probe(callback):
    try:
        return callback()
    except Exception:
        # A blocked guard, malformed result or inaccessible volume may
        # include private text. Emit only a fixed failure category.
        return dict(status='unknown')


class SpaceGuard:
    def __init__(self, live, profile, root, path, vm, four):
        self.live, self.profile, self.root, self.path = live, profile, root, path
        self.vm, self.four = vm, four
        self.due = 0
        self.index = 0
        self.stopped = False

    def _client(self):
        state = self.live.local_state(self.root)
        # Non-split runs create state under the run directory at first launch.
        if state == self.root/'state' and not state.exists():
            state = self.root
        return local_reading(state)

    def _replicas(self):
        ready = self.live.read(self.root/'cluster/ready.json')
        self.live.check_split_database(self.root, ready)
        return local_reading(Path(ready['db_root']))

    def _phone(self, device, seconds):
        self.live.assert_slot(seconds)
        self.live.guard_phone(self.profile, device, seconds)
        return phone_reading(self.live.adb(self.profile, device, 'shell', 'df -k /data', timeout=8), device)

    def _sample(self, seconds):
        # Resolve each write location independently, including mounted volumes.
        counts = {
            'U-W.system': _probe(lambda: local_reading(Path(os.environ['SystemRoot']))),
            'U-W.batch': _probe(lambda: local_reading(self.root)),
            'U-W.client': _probe(self._client),
            'U-W.replica': _probe(self._replicas),
        }
        with ThreadPoolExecutor(max_workers=3) as pool:
            tasks = {'V-W': pool.submit(_probe, lambda: vm_reading(self.vm))}
            if self.four:
                for device in self.live.PHONES:
                    tasks[device] = pool.submit(_probe, lambda d=device: self._phone(d, seconds))
            counts.update({d: task.result() for d, task in tasks.items()})
        return counts

    def check(self, phase, *, seconds=180, force=False):
        if self.stopped:
            raise self.live.lab.Blocked('storage_guard_stopped')
        if phase not in ('preflight', 'install', 'recovery', 'send', 'outage', 'resume', 'finish'):
            raise ValueError('unknown storage phase')
        started = time.monotonic_ns()
        if not force and started < self.due:
            return
        counts = self._sample(seconds)
        ended = time.monotonic_ns()
        ok = all(v['status'] == 'ok' for v in counts.values())
        row = dict(phase=phase, mono_ms=started//1_000_000, elapsed_ms=(ended-started+999999)//1_000_000,
                   ok=ok, readings=counts)
        try:
            self.live.write_new(self.path/f'space-{self.index:04}.json', row)
        except Exception:
            self.stopped = True
            raise self.live.lab.Blocked('storage_evidence_unavailable') from None
        self.index += 1
        self.due = started + INTERVAL_S*1_000_000_000
        if not ok:
            self.stopped = True
            raise self.live.lab.Blocked('storage_low_or_unknown')
        return row
