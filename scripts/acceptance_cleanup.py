"""Post-retirement housekeeping. Never start an acceptance run or scan other runs."""
import contextlib
import ctypes
from ctypes import wintypes as win
import os
from pathlib import Path
import re
import shutil
import stat

if __package__:
    from .acceptance_evidence import read, sha, write_new
else:
    from acceptance_evidence import read, sha, write_new

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'artifacts/acceptance'
WORKER = ('Envelope.Windows.Acceptance.dll', 'Envelope.Windows.Acceptance.runtimeconfig.json',
          'Envelope.Windows.Acceptance.deps.json', 'Envelope.Windows.Core.dll',
          'Envelope.Windows.dll', 'QRCoder.dll', 'zxing.dll', 'envelope_ffi.dll')
HEX = r'[a-f0-9]{64}'
STORE = r'[a-f0-9]{32}'


class Skip(Exception):
    """Only constant reason codes are safe in the report."""


def need(ok, reason):
    if not ok:
        raise Skip(reason)


def plain(path, directory=False):
    need(path.is_absolute() and path.resolve(strict=True) == path, 'redirect')
    info = path.lstat()
    need(not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
         'redirect')
    need(stat.S_ISDIR(info.st_mode) if directory else
         stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'unexpected_entry')
    return path


def checked(path, digest, size=None):
    plain(path)
    need(re.fullmatch(HEX, digest) and (size is None or path.stat().st_size == size)
         and sha(path) == digest, 'hash_mismatch')
    return path


def attempt(callback):
    try:
        return dict(status='ok', **callback())
    except Skip as exc:
        return dict(status='skipped', reason=str(exc))
    except Exception as exc:
        # Exception messages can contain device identifiers or private paths.
        return dict(status='skipped', reason=type(exc).__name__)


@contextlib.contextmanager
def exclusive():
    import msvcrt
    lock = Path.home() / 'AppData/Local/EnvelopeAcceptance/execution.lock'
    with plain(lock).open('rb') as f:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Skip('execution_busy') from None
        yield  # Closing the handle releases the byte lock, including on errors.


def compress_file(path):
    """FSCTL_SET_COMPRESSION on an existing, exclusively opened file, never a directory."""
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    create = k.CreateFileW
    create.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID,
                       win.DWORD, win.DWORD, win.HANDLE]
    create.restype = win.HANDLE
    ctl = k.DeviceIoControl
    ctl.argtypes = [win.HANDLE, win.DWORD, win.LPVOID, win.DWORD,
                    win.LPVOID, win.DWORD, win.LPVOID, win.LPVOID]
    k.CloseHandle.argtypes = [win.HANDLE]
    size = k.GetCompressedFileSizeW
    size.argtypes = [win.LPCWSTR, win.LPVOID]
    size.restype = win.DWORD
    before = size(str(path), None)
    need(before != 0xffffffff, 'unknown_size')
    handle = create(str(path), 0xc0000000, 0, None, 3, 0x00200000, None)
    if handle == win.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not ctl(handle, 0x9c040, ctypes.byref(ctypes.c_ushort(1)), 2,
                   None, 0, ctypes.byref(win.DWORD()), None):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k.CloseHandle(handle)
    after = size(str(path), None)
    need(after != 0xffffffff and path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED,
         'compression_unconfirmed')
    return before - after


def compress_relay(run):
    plain(run, True)
    need(run.name.isdecimal() and run.parent.name == 'ha-runtime-test', 'relay_scope')
    before = shutil.disk_usage(run).free
    targets = []
    for member in range(3):
        wal = plain(run / f'etcd-{member}/data/member/wal', True)
        for path in wal.iterdir():
            plain(path)
            need(re.fullmatch(r'(?:[0-9a-f]{16}-[0-9a-f]{16}\.wal|[01]\.tmp)', path.name),
                 'unknown_wal_file')
            if not getattr(path.stat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_COMPRESSED:
                targets.append(path)
    saved = count = 0
    errors = []
    for path in targets:
        result = attempt(lambda: dict(saved=compress_file(plain(path))))
        if result['status'] == 'ok':
            saved += result['saved']
            count += 1
        else:
            errors.append(result['reason'])
    return dict(files=count, reclaimed_bytes=saved, before=before, after=shutil.disk_usage(run).free,
                skipped=len(errors), reasons=sorted(set(errors)))


def engineering_relay(directory, prior):
    expected = Path(os.environ['LOCALAPPDATA']) / 'EnvelopeAcceptance/cargo/ha-runtime-test'
    need(directory.parent == expected and directory.name not in prior, 'not_new')
    with exclusive():
        return compress_relay(directory)


def successful(out, vm_number):
    need(out.is_relative_to(OUTPUT) and out != OUTPUT, 'evidence_scope')
    plain(out, True)
    def record(name):
        return read(plain(out / (name + '.json')))
    candidate = record('candidate')
    retired = record('retired')
    audit = record('audit')
    need(candidate.get('probe', False) is False and
         candidate.get('vm', candidate.get('vm_run')) == vm_number and
         retired['vm'] is bool(vm_number) and retired.get('complete', True) is True and
         sorted(retired['phones']) == (['U-A', 'V-A'] if vm_number else []), 'not_retired')
    ids = audit['ids'] + audit.get('direct_ids', [])
    need(audit['verified'] is True and audit == record('host-inventory') and
         len(set(ids)) == len(ids) == audit['result_guards_verified'], 'incomplete_audit')
    if 'frozen' in candidate and vm_number:
        need(candidate['frozen'] == read(plain(out.parent/'freeze.json')), 'freeze_mismatch')
    return candidate


def worker_manifest(work, candidate):
    table = candidate['frozen']['files'] if 'frozen' in candidate else candidate['worker']
    need(set(table) == set(WORKER), 'worker_manifest')
    for name in WORKER:
        checked(work/'win/worker'/name, table[name])
    return table


def worker_copy(folder, table):
    # UUID subdirectories contain the clients' private stores; never descend into them.
    for child in folder.iterdir():
        if child.name not in WORKER:
            need(re.fullmatch(STORE, child.name), 'unknown_worker_entry')
            plain(child, True)
    paths = [checked(folder/name, table[name]) for name in WORKER]
    return paths


def remove_copies(paths):
    before = shutil.disk_usage(paths[0].parent).free
    total = 0
    for path in paths:
        info = plain(path).stat()
        path.unlink()
        total += info.st_size
    return dict(files=len(paths), logical_bytes=total, before=before,
                after=shutil.disk_usage(paths[0].parent).free)


def local_copies(work, folder, candidate):
    import psutil
    for proc in psutil.process_iter(['name']):
        name = (proc.info['name'] or '').lower()
        need(name not in ('envelope.windows.acceptance.exe', 'envelope.windows.labrelay.exe'),
             'worker_busy')
        if name == 'dotnet.exe':
            try:
                need(not any(WORKER[0].lower() in a.lower() for a in proc.cmdline()), 'worker_busy')
            except psutil.NoSuchProcess:
                pass
    return remove_copies(worker_copy(folder, worker_manifest(work, candidate)))


# No paths from JSON are interpolated. Only fixed filenames and verified hex digests.
VM_COPIES = r"""
if ($root -cne (Join-Path $env:LOCALAPPDATA 'EnvelopeAcceptance\RUN_NAME')) {throw 'scope'}
foreach ($p in @((Split-Path $root),$root)){
  $i=Get-Item -LiteralPath $p -Force
  if (!$i.PSIsContainer -or $i.FullName -cne $p -or ($i.Attributes -band 1024)){throw 'redirect'}
}
if (Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" |
  Where-Object {!$_.CommandLine -or $_.CommandLine -like '*Envelope.Windows.Acceptance.dll*'}){throw 'busy'}
$table=@{MANIFEST}
$files=@()
$total=0L
foreach($i in (Get-ChildItem -LiteralPath $root -Force)){
  if($i.Attributes -band 1024){throw 'redirect'}
  if($i.PSIsContainer -and $i.Name -cmatch '^[a-f0-9]{32}$'){continue}
  if($i.PSIsContainer -or $i.Name -cnotin $table.Keys -or $i.LinkType){throw 'identity'}
  $sha=[Security.Cryptography.SHA256]::Create()
  $stream=$i.OpenRead()
  try{$digest=[BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','')}
  finally{$stream.Dispose();$sha.Dispose()}
  if($digest -ne $table[$i.Name]){throw 'hash'}
  $files+=$i.FullName
  $total+=$i.Length
}
if($files.Count -ne $table.Count){throw 'incomplete'}
foreach($p in $files){Remove-Item -LiteralPath $p -ErrorAction Stop}
foreach($p in $files){if(Test-Path -LiteralPath $p){throw 'remaining'}}
"verified $total"
"""


def vm_copies(live, space, profile, number, out, work, candidate):
    need(type(number) is int and number > 0, 'vm_id')
    table = worker_manifest(work, candidate)
    need(read(plain(out/'vm-hashes.json')) == table, 'vm_deployment')
    expected_bytes = sum((work/'win/worker'/name).stat().st_size for name in WORKER)
    manifest = ';'.join(f"'{name}'='{table[name]}'" for name in WORKER)
    run = 'live' + str(number)
    with contextlib.closing(live.VM(profile, run)) as vm:
        before = space.vm_reading(vm)['free_bytes']
        live.require_idle_windows(out, vm)
        reply = vm.ps(VM_COPIES.replace('RUN_NAME', run).replace('MANIFEST', manifest),
                      timeout=25).strip()
        need(reply == f'verified {expected_bytes}', 'unconfirmed_vm')
        return dict(files=len(table), logical_bytes=expected_bytes, before=before,
                    after=space.vm_reading(vm)['free_bytes'])
