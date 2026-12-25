"""Read-only preflight for the two optional shared simulation hosts.

Never enroll either as a lab identity or alter the original four-device plan.
Only aggregate telemetry and validation booleans can enter the public report.
"""
import argparse
import base64
from datetime import datetime
import ipaddress
from pathlib import Path
import re

if __package__:
    from . import acceptance_lab as lab
    from .acceptance_evidence import loads, read, write_new
    from .acceptance_live_space import GIB, local_reading, reading
else:
    import acceptance_lab as lab
    from acceptance_evidence import loads, read, write_new
    from acceptance_live_space import GIB, local_reading, reading


PROFILE = lab.PROFILE.with_name('acceptance-simulation.json')
HOSTS = ('sim31', 'sim32')
# Fixed script, no remote paths or caller-controlled arguments.
QUERY = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$volumes=@([IO.DriveInfo]::GetDrives() | Where-Object {
    $_.IsReady -and $_.DriveType -eq [IO.DriveType]::Fixed -and $_.Name -match '^[CD]:'
} | ForEach-Object {
    [pscustomobject]@{name=$_.Name.Substring(0,1);free=$_.AvailableFreeSpace;total=$_.TotalSize}
})
$workers = [Diagnostics.Process]::GetProcessesByName('Envelope.Windows.Acceptance').Length +
           [Diagnostics.Process]::GetProcessesByName('Envelope.Windows.LabRelay').Length
$simulation = [Diagnostics.Process]::GetProcessesByName('ToplabSimulation-Win64-Shipping').Length +
              [Diagnostics.Process]::GetProcessesByName('VirtualMachine.MotionHost.V2').Length
[pscustomobject]@{host=$env:COMPUTERNAME;os=[Environment]::OSVersion.Version.ToString()
    x64=[Environment]::Is64BitOperatingSystem;volumes=$volumes;workers=$workers;simulation=$simulation
} | ConvertTo-Json -Compress
"""


def validate(profile):
    if set(profile) != set(HOSTS):
        raise ValueError('unexpected simulation profiles')
    for field in ('host', 'machine', 'host_ed25519'):
        if len({profile[name][field].casefold() for name in HOSTS}) != len(HOSTS):
            raise ValueError('duplicate simulation profile')
    for cfg in profile.values():
        host = ipaddress.IPv4Address(cfg['host'])
        if (host not in ipaddress.IPv4Network('192.168.0.0/16') or
                not re.fullmatch(r'[\w.-]+', cfg['user'], re.ASCII) or
                not re.fullmatch(r'[A-Za-z0-9-]{1,15}', cfg['machine'])):
            raise ValueError('invalid simulation target')


def summarize(raw, machine):
    data = loads(raw)
    if (data['host'].casefold() != machine.casefold() or data['x64'] is not True or
            not re.fullmatch(r'10\.0\.\d{4,6}\.\d+', data['os']) or
            any(type(data.get(k)) is not int or data[k] < 0 for k in ('workers', 'simulation'))):
        raise ValueError('unexpected simulation host')
    volumes = {row['name']: reading(row['total'], row['free']) for row in data['volumes']}
    if len(data['volumes']) != 2 or set(volumes) != {'C', 'D'}:
        raise ValueError('unavailable simulation volumes')
    return dict(ssh_verified=True, machine_verified=True, windows=data['os'], x64=True,
                workers=data['workers'], volumes=volumes, simulation_active=data['simulation'] > 0,
                checks_ok=not data['workers'] and all(v['status'] == 'ok' for v in volumes.values()))


def inspect(cfg):
    import paramiko
    keyfile = Path(cfg['identity'])
    if not keyfile.is_absolute() or not keyfile.is_file():
        raise ValueError('missing identity')
    pin = paramiko.Ed25519Key(data=base64.b64decode(cfg['host_ed25519'], validate=True))
    encoded = base64.b64encode(QUERY.encode('utf-16-le')).decode('ascii')
    with paramiko.SSHClient() as client:
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.get_host_keys().add(cfg['host'], pin.get_name(), pin)
        client.connect(cfg['host'], username=cfg['user'],
                       pkey=paramiko.Ed25519Key.from_private_key_file(str(keyfile)),
                       allow_agent=False, look_for_keys=False, timeout=6, auth_timeout=8, banner_timeout=8)
        _, out, _ = client.exec_command(
            'powershell.exe -NoProfile -NonInteractive -EncodedCommand ' + encoded, timeout=12)
        raw = out.read(8193)
        if len(raw) > 8192 or out.channel.recv_exit_status() != 0:
            raise RuntimeError('incomplete simulation probe')
        return summarize(raw.decode('utf-8-sig'), cfg['machine'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        dst = args.out.resolve()
        root = (lab.ROOT/'artifacts/acceptance').resolve()
        if (not dst.is_relative_to(root) or dst.suffix != '.json' or dst.exists() or
                local_reading(root)['margin_bytes'] < GIB):
            return 2
        profile = read(PROFILE)
        validate(profile)
        observations = {}
        for role in HOSTS:
            try:
                observations[role] = inspect(profile[role])
            except Exception:
                observations[role] = dict(checks_ok=False, status='unknown')
        # A running renderer is a contention signal. Absence cannot establish
        # an idle window or rule out streaming, training and reservations.
        write_new(dst, dict(at=datetime.now(lab.CHINA).isoformat(), read_only=True,
                            deployed=False, workload_checked=False, formal_case_passed=False,
                            devices=observations))
        return int(not all(row['checks_ok'] for row in observations.values()))
    except Exception:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
