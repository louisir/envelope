"""SSH transport for the isolated four-Windows replay of the local outage.

The two spare slots belong to new identities in live90. They are unrelated
to the Android accounts in the normal four-device fixture. No ADB is used.
"""
import base64
import hashlib
import json
from pathlib import Path
import re
import select
import socket
import threading
import time
import uuid
import zipfile

if __package__:
    from . import acceptance_live as live, acceptance_simulation_probe as sim
    from .acceptance_live_space import GIB, vm_reading
else:
    import acceptance_live as live
    import acceptance_simulation_probe as sim
    from acceptance_live_space import GIB, vm_reading


RUN = 'live90'
SIMS = {'U-A': ('sim31', '192.168.30.31'), 'V-A': ('sim32', '192.168.21.32')}
_archive_lock = threading.Lock()
PASSIVE = ('U-A','V-W')
MIRROR_DLL = (live.lab.ROOT / '.build/acceptance-candidates/windows-win90-clock/mono/apps/envelope_windows'
              / 'Envelope.Windows.Core/bin/Release/net8.0/Envelope.Windows.Core.dll')
MIRROR_HASH = '0229c9374cc491ff7a19d6979c0ac8e7c47679fcc3751998a1563a4a78c304cd'

_IDLE = r"""
$ports = @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
    Where-Object { $_.Port -in 38443,38444 })
$workers = [Diagnostics.Process]::GetProcessesByName('Envelope.Windows.Acceptance').Length +
           [Diagnostics.Process]::GetProcessesByName('Envelope.Windows.LabRelay').Length
$queue = Join-Path $root 'state\in'
$pending = $false
foreach ($dir in @((Split-Path -Parent $root), $root, "$root\state", $queue, "$root\state\out")) {
    if (Test-Path -LiteralPath $dir) {
        $item=Get-Item -LiteralPath $dir -Force
        if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'directory'}
    }
}
if (Test-Path -LiteralPath $queue) {
    $pending = [bool](Get-ChildItem -LiteralPath $queue -Force | Select-Object -First 1)
}
$idle = ($ports.Count -eq 0 -and $workers -eq 0 -and !$pending)
"""

_PREFLIGHT = _IDLE + r"""
if (![Environment]::Is64BitOperatingSystem -or ![Environment]::Is64BitProcess -or
    $env:LOCALAPPDATA -ne "$env:USERPROFILE\AppData\Local") {throw 'profile'}
$shared = Join-Path $env:ProgramFiles 'dotnet\shared'
$runtime = @(Get-ChildItem -Path "$shared\Microsoft.NETCore.App\8.0.*\coreclr.dll" -File -ErrorAction SilentlyContinue)
$desktop = @(Get-ChildItem -Path "$shared\Microsoft.WindowsDesktop.App\8.0.*\PresentationFramework.dll" -File -ErrorAction SilentlyContinue)
$simulation = [Diagnostics.Process]::GetProcessesByName('ToplabSimulation-Win64-Shipping').Length +
              [Diagnostics.Process]::GetProcessesByName('VirtualMachine.MotionHost.V2').Length
[pscustomobject]@{idle=$idle;ports_free=($ports.Count -eq 0);workers=$workers;queue_empty=(!$pending)
    desktop8=($desktop.Count -gt 0 -and $runtime.Count -gt 0);simulation_active=($simulation -gt 0)
    existing=(Test-Path -LiteralPath $root)} | ConvertTo-Json -Compress
"""


def _validate_root(role, root):
    if role not in (*SIMS, 'V-W') or Path(root) != live.BASE / RUN:
        raise ValueError('unexpected Windows lab slot or run')


def _package(root, binary, *, mirror=False):
    # The acceptance worker and relay are self-contained win-x64 publishes.
    # Keep both the per-role private key and the trust input out of the ZIP.
    if binary != live.BASE / 'windows-live-v26' or root != live.BASE / RUN:
        raise ValueError('unexpected deployment source')
    files = {f.relative_to(binary).as_posix(): f for f in binary.rglob('*')
             if f.is_file() and f.suffix != '.pdb'}
    files.update({f.name: f for f in (live.BASE/'windows-relay').glob('Envelope.Windows.LabRelay.*')
                  if f.is_file() and f.suffix != '.pdb'})
    expected = {live.EXE, 'Envelope.Windows.Acceptance.dll', 'Envelope.Windows.Core.dll',
                'Envelope.Windows.dll', 'envelope_ffi.dll', 'Envelope.Windows.LabRelay.exe',
                'Envelope.Windows.LabRelay.dll', 'coreclr.dll', 'hostpolicy.dll',
                'hostfxr.dll', 'PresentationFramework.dll'}
    if (not expected.issubset(files) or 'Envelope.Windows.exe' in files or
            {'config.json', 'fixture.json', 'envelope-ha.json'}.intersection(files)):
        raise ValueError('incomplete private Windows package')
    if any(f.is_symlink() or not re.fullmatch(r'[A-Za-z0-9_+ .\-/]+', name)
           for name, f in files.items()):
        raise ValueError('unexpected private package member')
    table = {k: live.sha(files[k]) for k in sorted(files)}
    if table['Envelope.Windows.Core.dll'] != '96212ecfc92f48989da52d3db9dcf21cc2cd1b9747930584f6a94390aa7ce175':
        raise ValueError('wrong private Windows core')
    if mirror:
        if MIRROR_DLL.resolve(strict=True) != MIRROR_DLL or live.sha(MIRROR_DLL) != MIRROR_HASH:
            raise ValueError('wrong observer core')
        files['Envelope.Windows.Core.dll'] = MIRROR_DLL
        table['Envelope.Windows.Core.dll'] = MIRROR_HASH
    name = 'win4-' + hashlib.sha256(live.encode(table)).hexdigest()[:16]
    archive = root/(name+'.zip')
    with _archive_lock:
        if not archive.exists():
            with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                for k in table:
                    z.write(files[k], k)
        else:
            with zipfile.ZipFile(archive, 'r') as z:
                if (z.namelist() != list(table) or
                        any(hashlib.sha256(z.read(k)).hexdigest() != v for k, v in table.items())):
                    raise RuntimeError('wrong deployment archive')
    return archive, table, sum(f.stat().st_size for f in files.values())


_PRIVATE_ROOT = r"""
$me=[Security.Principal.WindowsIdentity]::GetCurrent().User
$fresh=!(Test-Path -LiteralPath $root)
if ($fresh) {
    $null=New-Item -ItemType Directory -Path $root
    $acl=Get-Acl -LiteralPath $root
    $acl.SetAccessRuleProtection($true,$false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
    Set-Acl -LiteralPath $root -AclObject $acl
}
$acl=Get-Acl -LiteralPath $root
$rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $me.Value -or
    $rules[0].AccessControlType -ne 'Allow' -or $rules[0].FileSystemRights -ne 'FullControl') {throw 'acl'}
if ($fresh) { $null=New-Item -ItemType Directory -Path "$root\state"; 'fresh' }
else { 'existing' }
"""

_EXTRACT = r"""
[Diagnostics.Process]::GetCurrentProcess().PriorityClass='BelowNormal'
$bin="$root\BINNAME"
if ((Get-FileHash -LiteralPath "$bin.zip").Hash -ne 'DIGEST') {throw 'archive'}
if (!(Test-Path -LiteralPath $bin)) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory("$bin.zip",$bin)
}
if ((Get-Item -LiteralPath $bin).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'directory' }
$items=@(Get-ChildItem -LiteralPath $bin -Recurse -Force)
if ($items | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }) {throw 'redirect'}
$hash=[Security.Cryptography.SHA256]::Create()
try {
    foreach ($file in $items) {
        if ($file.PSIsContainer) { continue }
        $stream=$file.OpenRead()
        try { $hex=[BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') }
        finally { $stream.Dispose() }
        $hex+' '+$file.FullName.Substring($bin.Length+1).Replace('\','/')
    }
} finally { $hash.Dispose() }
"""

_START_HEAD = r"""
$env:DOTNET_DISABLE_GUI_ERRORS='1'
$env:DOTNET_PROCESSOR_COUNT='2'
$env:DOTNET_CLI_TELEMETRY_OPTOUT='1'
Remove-Item Env:ENVELOPE_LAB_LOCAL_N3 -ErrorAction SilentlyContinue
[Diagnostics.Process]::GetCurrentProcess().PriorityClass='BelowNormal'
$bin="$root\BINNAME"
$relay="$root\relay-RUNID"
$abort="$root\abort-RUNID"
$state="$root\state"
if (Test-Path -LiteralPath $relay) {throw 'reused launch'}
if (Test-Path -LiteralPath "$state\out\ready.json") {
    Rename-Item -LiteralPath "$state\out\ready.json" -NewName 'ready-RUNID.json'
}
function Start-EnvelopeLabProcess($program,$folder) {
    $p=Start-Process -FilePath "$bin\$program" -ArgumentList ('"'+$folder+'"') -WindowStyle Hidden -PassThru -WorkingDirectory $bin
    try { $p.PriorityClass='BelowNormal'; return $p }
    catch { if (!$p.HasExited) {$p.Kill()}; throw }
}
"""

_START = _START_HEAD + r"""
$proxy=Start-EnvelopeLabProcess 'Envelope.Windows.LabRelay.exe' $relay
$worker=$null
try {
    foreach($i in 1..60) {
        if ($proxy.HasExited -or (Test-Path -LiteralPath $abort)) {throw 'cancelled'}
        if (Test-Path -LiteralPath "$relay\ready.json") {break}
        Start-Sleep -Milliseconds 250
    }
    $status=Get-Content -LiteralPath "$relay\ready.json" -Raw | ConvertFrom-Json
    if (!$status.ok -or $status.host -ne 'LABHOST' -or $status.pid -ne $proxy.Id) {throw 'relay'}
    $worker=Start-EnvelopeLabProcess 'Envelope.Windows.Acceptance.exe' $state
    [IO.File]::WriteAllText("$relay\worker.tmp",$worker.Id.ToString())
    [IO.File]::Move("$relay\worker.tmp","$relay\worker.pid")
    $limit=[Diagnostics.Stopwatch]::StartNew()
    while (!$worker.WaitForExit(1000)) {
        if ($proxy.HasExited -or $limit.Elapsed.TotalMinutes -gt 75 -or (Test-Path -LiteralPath $abort)) {
            throw 'lab launch aborted'
        }
    }
    if ($worker.ExitCode -ne 0) {throw 'worker failed'}
} finally {
    if ($worker -and !$worker.HasExited) {$worker.Kill(); $null=$worker.WaitForExit(5000)}
    if (!$proxy.HasExited) {
        [IO.File]::WriteAllText("$relay\stop",'')
        if (!$proxy.WaitForExit(5000)) {$proxy.Kill(); $null=$proxy.WaitForExit(5000)}
    }
}
"""

_START_SSH = _START_HEAD + r"""
$null=New-Item -ItemType Directory -Path $relay
if (Test-Path -LiteralPath $abort) {throw 'cancelled'}
$worker=Start-EnvelopeLabProcess 'Envelope.Windows.Acceptance.exe' $state
try {
    [IO.File]::WriteAllText("$relay\worker.tmp",$worker.Id.ToString())
    [IO.File]::Move("$relay\worker.tmp","$relay\worker.pid")
    $limit=[Diagnostics.Stopwatch]::StartNew()
    while (!$worker.WaitForExit(1000)) {
        if ($limit.Elapsed.TotalMinutes -gt 75 -or (Test-Path -LiteralPath $abort)) {
            throw 'lab launch aborted'
        }
    }
    if ($worker.ExitCode -ne 0) {throw 'worker failed'}
} finally {
    if (!$worker.HasExited) {$worker.Kill(); $null=$worker.WaitForExit(5000)}
}
"""

_LISTENERS = r"""
$ports = @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
    Where-Object { $_.Port -in 38443,38444 })
foreach ($port in $ports) {
    if (![Net.IPAddress]::IsLoopback($port.Address)) {throw 'unexpected listener'}
}
foreach ($n in 38443,38444) {
    if (!($ports | Where-Object { $_.Port -eq $n -and $_.Address.ToString() -eq '127.0.0.1' })) {
        throw 'missing listener'
    }
}
'loopback'
"""


class _SimulationLink:
    """Fixed loopback TLS pairs for sim31, over the pinned SSH session only."""
    ports = (38443, 38444)
    host = '127.0.0.1'

    def __init__(self, transport):
        self.transport = transport
        self.allocated = []
        self.closed = threading.Event()
        self.slots = threading.BoundedSemaphore(32)

    def open(self):
        # Paramiko uses one callback per Transport, even for multiple ports.
        callback = self.accept
        try:
            for port in self.ports:
                actual = self.transport.request_port_forward(self.host, port, handler=callback)
                if actual != port:
                    raise RuntimeError('wrong loopback port')
                self.allocated.append(port)
        except Exception:
            self.close()
            raise RuntimeError('simulation loopback unavailable') from None

    def close(self):
        self.closed.set()
        while self.allocated:
            port = self.allocated.pop()
            try:
                self.transport.cancel_port_forward(self.host, port)
            except Exception:
                # A transport failure must not leave either listener usable.
                self.transport.close()
                self.allocated.clear()
                raise RuntimeError('simulation link cleanup failed') from None

    def accept(self, channel, origin, destination):
        # Invoked by Paramiko's transport thread. Never wait on local TCP here.
        threading.Thread(target=self._serve, args=(channel, origin, destination), daemon=True).start()

    def _serve(self, channel, origin, destination):
        acquired = False
        try:
            if (self.closed.is_set() or not isinstance(origin, tuple) or len(origin) != 2 or
                    origin[0] not in (self.host, '::1') or not isinstance(destination, tuple) or
                    len(destination) != 2 or destination[0] != self.host or
                    destination[1] not in self.ports or destination[1] not in self.allocated):
                return
            acquired = self.slots.acquire(blocking=False)
            if not acquired:
                return
            with socket.create_connection((self.host, destination[1]), timeout=4) as upstream:
                upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                upstream.settimeout(15)
                channel.settimeout(15)
                while not self.closed.is_set():
                    readable, _, _ = select.select([upstream, channel], [], [], 1)
                    for src in readable:
                        data = src.recv(65536)
                        if not data:
                            return
                        (upstream if src is channel else channel).sendall(data)
        except (EOFError, OSError, ValueError):
            pass
        finally:
            if acquired:
                self.slots.release()
            channel.close()


class Remote(live.VM):
    """SFTP inbox and response files use the same contract as the VM."""

    def __init__(self, role, profile, root):
        _validate_root(role, root)
        self.role = role
        if role == 'V-W':
            super().__init__(profile, RUN)
            return
        import paramiko
        profiles = sim.read(sim.PROFILE)
        sim.validate(profiles)
        name, address = SIMS[role]
        cfg = profiles[name]
        key = Path(cfg['identity'])
        if cfg['host'] != address or not key.is_absolute() or not key.is_file():
            raise ValueError('unexpected simulation profile')
        pin = paramiko.Ed25519Key(data=base64.b64decode(cfg['host_ed25519'], validate=True))
        self.run = RUN
        self.root = 'AppData/Local/EnvelopeAcceptance/' + RUN + '/'
        self.client = paramiko.SSHClient()
        try:
            self.client.set_missing_host_key_policy(paramiko.RejectPolicy())
            self.client.get_host_keys().add(address, pin.get_name(), pin)
            self.client.connect(address, username=cfg['user'],
                                pkey=paramiko.Ed25519Key.from_private_key_file(str(key)),
                                allow_agent=False, look_for_keys=False, timeout=8, auth_timeout=10, banner_timeout=10)
            self.client.get_transport().set_keepalive(15)
            self.sftp = self.client.open_sftp()
            self.sftp.get_channel().settimeout(30)
            if self.ps('[Environment]::MachineName').strip().casefold() != cfg['machine'].casefold():
                raise RuntimeError('unexpected simulation machine')
        except Exception:
            self.client.close()
            raise RuntimeError('simulation identity or connection failed') from None

    def storage(self):
        return vm_reading(self)

    def preflight(self):
        row = json.loads(self.ps(_PREFLIGHT, timeout=18))
        flags = ('idle', 'ports_free', 'queue_empty', 'desktop8', 'simulation_active', 'existing')
        if (any(type(row.get(key)) is not bool for key in flags) or
                type(row.get('workers')) is not int or row['workers'] < 0 or
                row['idle'] != (not row['workers'] and row['ports_free'] and row['queue_empty'])):
            raise RuntimeError('unknown remote readiness')
        return dict({key: row[key] for key in flags}, workers=row['workers'], storage=self.storage())

    def ensure_idle(self):
        if self.ps(_IDLE + "if (!$idle) {throw 'busy'}; 'ready'").strip() != 'ready':
            raise RuntimeError('unconfirmed Windows queue')

    def deploy(self, root, binary):
        _validate_root(self.role, root)
        self.ensure_idle()
        archive, table, byte_count = _package(Path(root), Path(binary), mirror=self.role in PASSIVE)
        if self.storage()['margin_bytes'] < archive.stat().st_size + byte_count + GIB:
            raise RuntimeError('insufficient remote headroom')
        state = self.ps(_PRIVATE_ROOT).strip()
        if state not in ('fresh', 'existing'):
            raise RuntimeError('unconfirmed ACL')
        for key, source in [('config.json', root/'config.json'),
                            ('fixture.json', root/'cluster'/(self.role+'.json'))]:
            if state == 'fresh':
                # An exclusive create avoids replacing even a partially installed identity.
                with self.sftp.open(self.root+'state/'+key, 'wx') as f:
                    f.write(source.read_bytes())
            if hashlib.sha256(self.get('state/'+key)).hexdigest() != live.sha(source):
                raise RuntimeError('remote Windows identity mismatch')
        dst = self.root + archive.name
        try:
            self.sftp.stat(dst)
        except FileNotFoundError:
            temp = dst + '.' + uuid.uuid4().hex + '.tmp'
            self.sftp.put(str(archive), temp)
            self.sftp.rename(temp, dst)
        values = self.ps(_EXTRACT.replace('BINNAME', archive.stem).replace('DIGEST', live.sha(archive)))
        pairs = [line.split(' ', 1) for line in values.splitlines()]
        if len(pairs) != len(table) or {k: digest.lower() for digest, k in pairs} != table:
            raise RuntimeError('remote file manifest mismatch')
        self.bin = archive.stem
        self.core = table['Envelope.Windows.Core.dll']

    def anchor(self):
        # The raw process clock is retained in all probe and event records.
        # Only the two passive clients use the controller's UTC for HA.
        if self.role not in PASSIVE or self.core != MIRROR_HASH:
            raise ValueError('not an observer')
        rows = []
        for _ in range(4):
            start = time.time_ns()//1_000_000
            output = self.ps('[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds();'
                             '[long]([Diagnostics.Stopwatch]::GetTimestamp()/[Diagnostics.Stopwatch]::Frequency*1000)')
            end = time.time_ns()//1_000_000
            wall, mono = map(int,output.split())
            rows.append([end-start, (start+end)//2-mono, wall-mono])
        rtt, epoch, raw = min(rows)
        if (not 0 < rtt <= 900 or abs(raw-epoch) > 59_000 or
                any(not 0 < span or abs(est-epoch) > (span+rtt)/2+10 for span,est,_ in rows)):
            raise RuntimeError('uncertain passive client calibration')
        self.epoch = epoch
        return dict(epoch_ms=epoch, raw_offset_ms=raw-epoch, rtt_ms=rtt, probes=rows)

    def post(self, name, data):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}\.json', name):
            raise ValueError('unexpected command name')
        super().post(name, data)

    def start(self):
        if not re.fullmatch(r'win4-[a-f0-9]{16}', getattr(self, 'bin', '')):
            raise RuntimeError('unverified remote deployment')
        self.ensure_idle()
        self.launch_id = uuid.uuid4().hex
        script = _START
        try:
            if self.role == 'U-A':
                self._link = _SimulationLink(self.client.get_transport())
                self._link.open()
                if self.ps(_LISTENERS, timeout=15).strip() != 'loopback':
                    raise RuntimeError('unconfirmed simulation link')
                script = "$env:ENVELOPE_WIN4_MONO_EPOCH_MS='%d';" % self.epoch + _START_SSH
            if self.role == 'V-W':
                if __package__:
                    from . import acceptance_win4_service as service
                else:
                    import acceptance_win4_service as service
                script = service.launcher(_START)
            script = script.replace('BINNAME', self.bin).replace('RUNID', self.launch_id).replace('LABHOST', live.HOST)
            if self.role == 'V-W':
                script = service.upload(self,script.replace('EPOCHVALUE',str(self.epoch)))
            self.ps(script,wait=False)
        except Exception:
            self.close_forwards()
            raise

    def close_forwards(self):
        link = getattr(self, '_link', None)
        if link is not None:
            self._link = None
            link.close()

    def close(self):
        try:
            self.close_forwards()
        finally:
            try:
                self.sftp.close()
            finally:
                self.client.close()

    def abort(self):
        # The remote launcher holds the original process objects. Never look
        # up a numeric PID or signal another process on these shared hosts.
        if not hasattr(self, 'channel') or self.channel[1].channel.exit_status_ready():
            return
        if not re.fullmatch('[a-f0-9]{32}', self.launch_id):
            raise RuntimeError('invalid launch id')
        with self.sftp.open(self.root+'abort-'+self.launch_id, 'wx') as f:
            f.write(b'stop')
        end = time.monotonic()+18
        while not self.channel[1].channel.exit_status_ready() and time.monotonic() < end:
            time.sleep(.25)
        if not self.channel[1].channel.exit_status_ready():
            raise RuntimeError('remote cleanup unconfirmed')

