"""Control the isolated Envelope four-client lab. No personal account data.

Lab VMs use pinned SSH, experimental Android packages use run-as over USB,
and the local Windows worker has no window, tray or shell integration.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
import zipfile

if __package__:
    from . import acceptance_lab as lab, acceptance_replica_audit as replica
    from .acceptance_evidence import read, sha, write_new
    from .acceptance_live_space import SpaceGuard
    from .acceptance_live_report import compare_runs, save_report, startup_backlog
else:
    import acceptance_lab as lab
    import acceptance_replica_audit as replica
    from acceptance_evidence import read, sha, write_new
    from acceptance_live_space import SpaceGuard
    from acceptance_live_report import compare_runs, save_report, startup_backlog

BASE = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'EnvelopeAcceptance'
LAB_PACKAGES = {
    'live01': 'com.iamlouis.envelope.lab',
    'live02': 'com.iamlouis.envelope.lab2',
    'live03': 'com.iamlouis.envelope.lab3',
    'live04': 'com.iamlouis.envelope.lab4',
    'live05': 'com.iamlouis.envelope.lab5',
    'live06': 'com.iamlouis.envelope.lab6',
    'live07': 'com.iamlouis.envelope.lab7',
    'live08': 'com.iamlouis.envelope.lab8',
    'live09': 'com.iamlouis.envelope.lab9',
}
# Must match the split client runs in start-acceptance-cluster.ps1.
SPLIT_CLIENT_RUNS = frozenset(('live05', 'live06', 'live07', 'live08', 'live09', 'live90'))
APP = LAB_PACKAGES['live01']
ACTIVITY = APP + '/com.iamlouis.envelope.MainActivity'
EXE = 'Envelope.Windows.Acceptance.exe'
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
PHONES = ('U-A','V-A')
LABELS = ('U-W','V-W','U-A','V-A')


def b64(raw):
    return base64.b64encode(raw).decode('ascii')


def encode(data):
    return json.dumps(data, ensure_ascii=True, separators=(',', ':')).encode('ascii')


def call(command, data=None, timeout=20):
    p = subprocess.run(command, input=data, capture_output=True, timeout=timeout, creationflags=FLAGS)
    if p.returncode:
        raise RuntimeError(f'{Path(command[0]).stem} exit {p.returncode}: ' +
                           p.stderr.decode(errors='replace')[:160])
    return p.stdout


HOST = '192.168.30.26'
VM_HOST = '192.168.30.27'
PHONE_ROUTES = {'U-A': '192.168.20.60', 'V-A': '192.168.20.35'}
PHONE_IPS = set(PHONE_ROUTES.values())


def vm_package(root, binary):
    """Build the test-only VM archive. Never overlay a bundled relay with a legacy one."""
    files = {f.relative_to(binary).as_posix(): f for f in binary.rglob('*')
             if f.is_file() and f.suffix != '.pdb'}
    if not any(name.startswith('Envelope.Windows.LabRelay.') for name in files):
        files.update({f.name: f for f in (BASE/'windows-relay').glob('Envelope.Windows.LabRelay.*')
                      if f.is_file() and f.suffix != '.pdb'})
    required = {EXE, 'Envelope.Windows.Acceptance.dll', 'Envelope.Windows.Core.dll',
                'Envelope.Windows.dll', 'envelope_ffi.dll', 'Envelope.Windows.LabRelay.exe',
                'Envelope.Windows.LabRelay.dll'}
    excluded = {'config.json', 'fixture.json', 'envelope-ha.json', 'envelope.windows.exe'}
    if not required.issubset(files) or any(path.name.lower() in excluded or path.is_symlink()
            or path.resolve() != path.absolute() or path.suffix.lower() in ('.pem', '.key', '.pfx')
            for path in files.values()):
        raise ValueError('incomplete or unsafe VM deployment')
    table = {k: sha(files[k]) for k in sorted(files)}
    digest = hashlib.sha256(encode(table)).hexdigest()
    archive = root/('bin-' + digest[:16] + '.zip')
    if not archive.exists():
        with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for k, path in files.items():
                z.write(path, k)
    # The filename binds a content manifest, not the bytes of an existing ZIP.
    with zipfile.ZipFile(archive) as z:
        if sorted(z.namelist()) != list(table) or any(
                hashlib.sha256(z.read(k)).hexdigest() != v for k, v in table.items()):
            raise RuntimeError('VM deployment archive mismatch')
    return archive, table


class VM:
    """The VM disallows SSH forwarding. SFTP carries commands, never app traffic."""
    def __init__(self, profile, run):
        import paramiko
        v = profile['V-W']
        user, host = v['target'].split('@')
        if host != VM_HOST or not re.fullmatch('live[0-9]+', run):
            raise ValueError('unexpected VM or run')
        self.root = 'AppData/Local/EnvelopeAcceptance/' + run + '/'
        self.run = run
        self.client = paramiko.SSHClient()
        self.client.load_host_keys(str(Path.home()/'.ssh/known_hosts'))
        self.client.connect(host, username=user, key_filename=str(Path(v['identity']).expanduser()),
                            allow_agent=False, look_for_keys=False, timeout=8, auth_timeout=10, banner_timeout=10)
        self.client.get_transport().set_keepalive(15)
        self.sftp = self.client.open_sftp()
        self.sftp.get_channel().settimeout(30)
        if self.ps('[Environment]::MachineName').strip() != v['machine']:
            self.close()
            raise RuntimeError('wrong VM')

    def close(self):
        self.sftp.close()
        self.client.close()

    def ps(self, code, wait=True, *, timeout=90):
        script = ("$ProgressPreference='SilentlyContinue';$ErrorActionPreference='Stop';"
                  "$root=Join-Path $env:LOCALAPPDATA 'EnvelopeAcceptance\\" + self.run + "';" + code)
        stdin, stdout, stderr = self.client.exec_command(
            'powershell.exe -NoProfile -NonInteractive -EncodedCommand ' + b64(script.encode('utf-16-le')),
            timeout=timeout)
        stdin.channel.shutdown_write()
        if not wait:
            self.channel = (stdin, stdout, stderr)
            return
        data = stdout.read()
        if stdout.channel.recv_exit_status():
            raise RuntimeError('VM task failed')
        return data.decode('utf-8', errors='replace')

    def get(self, path):
        with self.sftp.open(self.root+path, 'rb') as f:
            return f.read()

    def post(self, name, data):
        dest = self.root+'state/in/'+name
        with self.sftp.open(dest+'.tmp', 'wb') as f:
            f.write(data)
        self.sftp.rename(dest+'.tmp', dest)

    def deploy(self, root, binary):
        if not re.fullmatch('windows-live-v[0-9]+', binary.name):
            raise ValueError('unexpected Windows build')
        archive, table = vm_package(root, binary)
        digest = sha(archive)
        self.bin = archive.stem
        # Keep the private fixture outside the ZIP. Never replace an identity.
        state = self.ps(r"""
if (Test-Path $root) {
    if ((Get-Item $root).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'reparse' }
    if (!(Get-Acl $root).AreAccessRulesProtected) { throw 'acl' }
    'existing'
} else {
    $null=New-Item -ItemType Directory -Path $root
    $acl=Get-Acl $root
    $acl.SetAccessRuleProtection($true,$false)
    $me=[Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
    Set-Acl $root $acl
    $null=New-Item -ItemType Directory -Path "$root\state"
    'fresh'
}
""").strip()
        for filename, source in [('config.json', root/'config.json'), ('fixture.json', root/'cluster/V-W.json')]:
            if state == 'fresh':
                self.sftp.put(str(source), self.root+'state/'+filename)
            if hashlib.sha256(self.get('state/'+filename)).hexdigest() != sha(source):
                raise RuntimeError('VM identity mismatch')
        try:
            self.sftp.stat(self.root+archive.name)
        except FileNotFoundError:
            # Pre-positioned packages contain no credentials. A fresh test
            # run still gets its own directory, ACL, identities and state.
            cached = self.ps(r"""
$cache=Join-Path (Split-Path $root) 'BUILDNAME\ARCHIVE'
if ((Test-Path -LiteralPath $cache -PathType Leaf) -and
    (Get-FileHash -LiteralPath $cache).Hash -eq 'DIGEST') {
    [IO.File]::Copy($cache, "$root\ARCHIVE", $false)
    'copied'
}
""".replace('BUILDNAME', binary.name).replace('ARCHIVE', archive.name).replace('DIGEST', digest))
            if cached.strip() != 'copied':
                self.sftp.put(str(archive), self.root+archive.name+'.tmp')
                self.sftp.rename(self.root+archive.name+'.tmp', self.root+archive.name)
        self.ps(r"""
$bin="$root\BINNAME"
if ((Get-FileHash "$bin.zip").Hash -ne 'DIGEST') { throw 'archive' }
if (!(Test-Path $bin)) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory("$bin.zip",$bin)
}
""".replace('BINNAME', self.bin).replace('DIGEST', digest) +
            ''.join(f"if ((Get-FileHash \"$bin\\{name}\").Hash -ne '{table[name]}') {{throw 'binary'}};"
                    for name in (EXE, 'Envelope.Windows.Acceptance.dll', 'Envelope.Windows.Core.dll',
                                 'Envelope.Windows.dll', 'Envelope.Windows.LabRelay.exe',
                                 'Envelope.Windows.LabRelay.dll', 'envelope_ffi.dll')))

    def start(self):
        self.launch_id = uuid.uuid4().hex
        self.ps(r"""
$env:DOTNET_DISABLE_GUI_ERRORS='1'
$bin="$root\BINNAME"
$relay="$root\relay-RUNID"
$state="$root\state"
if(Get-Process -Name Envelope.Windows.Acceptance,Envelope.Windows.LabRelay -ErrorAction SilentlyContinue){throw 'busy'}
if(Test-Path "$state\out\ready.json"){Rename-Item -LiteralPath "$state\out\ready.json" -NewName 'ready-RUNID.json'}
$proxy=Start-Process -FilePath "$bin\Envelope.Windows.LabRelay.exe" -ArgumentList ('"'+$relay+'"') -WindowStyle Hidden -PassThru -WorkingDirectory $bin
try {
    foreach($i in 1..60) { if(Test-Path "$relay\ready.json"){break}; Start-Sleep -Milliseconds 250 }
    $status=Get-Content "$relay\ready.json" -Raw|ConvertFrom-Json
    if(!$status.ok -or $status.host -ne 'LABHOST' -or $status.pid -ne $proxy.Id){throw 'relay'}
    $worker=Start-Process -FilePath "$bin\Envelope.Windows.Acceptance.exe" -ArgumentList ('"'+$state+'"') -WindowStyle Hidden -PassThru -WorkingDirectory $bin
    [IO.File]::WriteAllText("$relay\worker.tmp",$worker.Id.ToString())
    [IO.File]::Move("$relay\worker.tmp","$relay\worker.pid")
    $worker.WaitForExit()
} finally {
    $null=New-Item -ItemType File -Path "$relay\stop" -Force
    $null=$proxy.WaitForExit(5000)
}
""".replace('BINNAME', self.bin).replace('RUNID', self.launch_id).replace('LABHOST', HOST), wait=False)


def guard_phone(profile, label, seconds=60):
    if label not in PHONES or not lab.allowed(label,datetime.now(lab.CHINA),seconds):
        raise lab.Blocked('protected_window')
    for attempt in range(4):
        check_phone(profile, label, seconds)
        try:
            return lab.probe_phone(label, profile, seconds)
        except lab.Blocked as err:
            if str(err)!='device_busy_or_lock_unavailable' or attempt==3:
                raise
            time.sleep(2)


def adb(profile, label, *args, **kw):
    if label not in PHONES or not lab.allowed(label, datetime.now(lab.CHINA), kw.get('timeout', 20)+2):
        raise lab.Blocked('protected_window')
    if args[:3] != ('shell', 'am', 'force-stop') and not (
            len(args) == 2 and args[0] == 'shell' and args[1] == 'pidof '+APP+' || true'):
        check_phone(profile, label, kw.get('timeout',20)+10)
    return call(['adb','-s',profile[label], *args], **kw)


def android_install(profile, label, apk):
    guard_phone(profile,label,180)
    aapt = Path(os.environ['LOCALAPPDATA'])/'Android/sdk/build-tools/37.0.0/aapt.exe'
    info = call([str(aapt),'dump','badging',str(apk)]).decode(errors='replace')
    if not info.startswith("package: name='"+APP+"'") or 'application-debuggable' not in info:
        raise RuntimeError('only the separate lab APK may be installed')
    installed = adb(profile,label,'install','-r','-t',str(apk),timeout=150).decode(errors='replace')
    if 'Success' not in installed:
        raise RuntimeError('lab install failed')
    print(label, 'installed', sha(apk), flush=True)


def private(profile,label,cmd,**kw):
    if "'" in cmd:
        raise ValueError('unsafe device command')
    return adb(profile,label,'shell','-T',f"run-as {APP} sh -c '{cmd}'", **kw)


def local_state(root):
    if root.name not in SPLIT_CLIENT_RUNS:
        return root/'state'
    # An independent, empty lab on the second physical disk. Neither the
    # client nor its state is copied from another run. Fail closed on loss.
    state = lab.ROOT/'.local-secrets'/('windows-' + root.name)
    if (root != BASE/root.name or (root/'state').exists() or state.resolve(strict=True) != state
            or root.resolve(strict=True) != root):
        raise RuntimeError('unexpected private lab path')
    markers = (root/'client.binding', state/'client.binding')
    if any(path.resolve(strict=True) != path for path in markers):
        raise RuntimeError('unexpected private binding path')
    marker = markers[0].read_bytes()
    if not re.fullmatch(b'[a-f0-9]{32}', marker) or markers[1].read_bytes() != marker:
        raise RuntimeError('private lab binding mismatch')
    return state


def worker_env(local_n3):
    env = dict(os.environ)
    env['DOTNET_DISABLE_GUI_ERRORS'] = '1'
    env.pop('ENVELOPE_LAB_LOCAL_N3', None)
    if local_n3:
        env['ENVELOPE_LAB_LOCAL_N3'] = '1'
    return env


def windows_local(root,binary, *, local_n3=False):
    state = local_state(root)
    if root.name not in SPLIT_CLIENT_RUNS:
        state.mkdir(exist_ok=True)
    for name, origin in [('fixture.json','cluster/U-W.json'),('config.json','config.json')]:
        dest = state/name
        if not dest.exists():
            dest.write_bytes((root/origin).read_bytes())
        elif sha(dest) != sha(root/origin):
            raise RuntimeError('changed lab fixture')
    proc = subprocess.Popen([str(binary/EXE), str(state)], cwd=binary, env=worker_env(local_n3),
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=FLAGS)
    return proc


def require_idle_windows(root, vm):
    """Block even a partial command. Neither worker may drain stale input."""
    import psutil
    for proc in psutil.process_iter(['name']):
        if (proc.info.get('name') or '').casefold() in (EXE.casefold(), 'envelope.windows.labrelay.exe'):
            raise RuntimeError('busy local worker')
    local = local_state(root)/'in'
    if local.is_symlink() or (local.exists() and any(local.iterdir())):
        raise RuntimeError('unreconciled local commands')
    # The initial deployment creates state but no in/ directory. Do the
    # check on the VM so access errors cannot be confused with an empty list.
    if vm.ps(r"""
if (Get-Process -Name Envelope.Windows.Acceptance,Envelope.Windows.LabRelay -ErrorAction SilentlyContinue) {
    throw 'busy worker'
}
$queue=Join-Path $root 'state\in'
if (Test-Path -LiteralPath $queue) {
    $item=Get-Item -Force -LiteralPath $queue
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        (Get-ChildItem -LiteralPath $queue -Force | Select-Object -First 1)) {throw 'pending commands'}
}
'idle'
""").strip() != 'idle':
        raise RuntimeError('unconfirmed VM queue')


def parallel(fn, labels):
    with ThreadPoolExecutor(len(labels)) as pool:
        return dict(zip(labels, pool.map(fn, labels)))


def assert_slot(seconds):
    if not all(lab.allowed(d, datetime.now(lab.CHINA), seconds) for d in PHONES):
        raise lab.Blocked('protected_window')


def check_phone(profile, label, seconds):
    if label not in PHONES or not re.fullmatch(r'[A-Za-z0-9_-]{6,64}', profile[label]):
        raise lab.Blocked('wrong_device')
    # Short LG dual-ADB maintenance acquires this lock every minute.
    # Issue no commands during contention. Recheck the foreground jobs
    # after release. A reservation or a persistent lock aborts the run.
    limit = time.monotonic() + 30
    retry = False
    while True:
        assert_slot(seconds)
        try:
            if retry:
                lab.check_shared(label, profile[label], profile)
            else:
                lab.check_reservations(label, profile[label], profile)
            return
        except lab.Blocked as error:
            if (label != 'U-A' or str(error) != 'device_busy_or_lock_unavailable'
                    or time.monotonic() >= limit):
                raise
            retry = True
            time.sleep(.25)


def stop_phones(profile):
    def stop(d):
        if not lab.allowed(d, datetime.now(lab.CHINA), 25):
            raise lab.Blocked('cleanup_deadline_missed')
        adb(profile, d, 'shell', 'am', 'force-stop', APP, timeout=10)
        if adb(profile, d, 'shell', 'pidof '+APP+' || true', timeout=6).strip():
            raise RuntimeError('lab phone worker still running')
        return True
    return parallel(stop, PHONES)


def watchdog(root, profile, token, seconds):
    marker = root/('watch-'+token)
    deadline = time.monotonic()+seconds
    marker.with_suffix('.ready').touch(exist_ok=False)
    while time.monotonic() < deadline:
        if marker.with_suffix('.closed').exists():
            return
        try:
            assert_slot(130)
            for d in PHONES:
                check_phone(profile, d, 130)
        except (OSError, ValueError, KeyError, lab.Blocked) as error:
            write_new(marker.with_suffix('.reason.json'), dict(device=d if 'd' in locals() else None,
                                                               error=str(error) if isinstance(error,lab.Blocked)
                                                               else type(error).__name__))
            break
        time.sleep(1)
    marker.with_suffix('.expired').touch()
    write_new(marker.with_suffix('.stop.json'), stop_phones(profile))


def worker(profile, root, vm, device, op, text=None, offset=0):
    phone = device in PHONES
    ident = 't'+uuid.uuid4().hex
    command = dict(id=ident, op=op)
    if op in ('load', 'send'):
        fixture = read(root/'cluster'/(device+'.json'))
        if op == 'load':
            trust = read(root/'config.json')
            trust['tls_der_sha256'] = trust.pop('tls_sha256')
            trust.update(lan_host=HOST, clock_offset_ms=-offset)
            command.update(bootstrap=trust, fixture=fixture)
        else:
            if not re.fullmatch(r'LAB[A-Z0-9_-]{2,80}', text):
                raise ValueError('only test samples')
            command.update(text=text, recipient_key_id=fixture['peer_contact']['key_id'])
    data = encode(command)
    name = ident+'.json'
    clock_reply = None
    if phone:
        check_phone(profile, device, 130)
        post = 'cd files/lab && test ! -f cmd.json && cat >cmd.tmp && mv cmd.tmp cmd.json'
        if op == 'clock':
            # The private lab publishes its response by atomic rename. Avoid
            # round trips per poll. Bound the on-device loop and never repost.
            clock_reply = private(profile, device, post + ' || exit 1\n'
                'n=0; while [ "$n" -lt 20 ]; do '
                f'if test -f {name}; then cat {name}; exit; fi; '
                'sleep 0.01 || break; n=$((n+1)); done', data=data, timeout=5)
        else:
            private(profile, device, post, data=data)
    elif device == 'U-W':
        q = local_state(root)/'in'/name
        q.with_suffix('.tmp').write_bytes(data)
        q.with_suffix('.tmp').rename(q)
    elif device == 'V-W':
        vm.post(name, data)
    else:
        raise ValueError('unknown worker')
    # An existing phone may drain a pending page before accepting load.
    # Keep that time in the cold-start measurement and the watchdog budget.
    limit = time.monotonic() + (115 if op == 'load' else 40)
    while time.monotonic() < limit:
        try:
            if clock_reply:
                raw, clock_reply = clock_reply, None
            elif phone:
                raw = private(profile, device, 'cd files/lab && if test -f '+name+'; then cat '+name+'; fi')
            elif device == 'U-W':
                raw = (local_state(root)/'out'/name).read_bytes()
            else:
                raw = vm.get('state/out/'+name)
            if raw:
                msg = json.loads(raw)
                if msg.get('id') != ident or msg.get('ok') is not True:
                    raise RuntimeError(device+' rejected '+op)
                if phone and (not msg.get('active') or msg.get('transport_host') != HOST
                              or not msg.get('chat_open') or msg.get('tls') != 'pinned'):
                    raise RuntimeError('phone foreground or transport unverified')
                return msg
        except OSError as error:
            # On Windows OpenSSH the reader can observe a sharing violation
            # during atomic publication. Re-read the same reply, never post
            # another send. Only poll this command's new result file.
            transient = (isinstance(error, FileNotFoundError) or
                         (device == 'V-W' and error.args == ('Failure',)) or
                         (device == 'U-W' and (isinstance(error, PermissionError)
                                               or getattr(error, 'winerror', None) == 32)))
            if phone or not transient:
                raise
        time.sleep(.08 if phone else (.003 if op == 'clock' else .015))
    raise RuntimeError(device+' timeout '+op)


def measure(profile, root, vm, d):
    def now():
        return time.time_ns()//1_000_000
    probes = []
    timeouts = 0
    while len(probes) < 7:
        start = now()
        if d in PHONES:
            try:
                value = int(adb(profile, d, 'shell', 'date +%s%3N'))
            except subprocess.TimeoutExpired:
                # Only repeat a read-only clock probe. Recheck the whole
                # device reservation first and start a new RTT interval.
                if timeouts:
                    raise
                timeouts += 1
                print(d, 'clock probe timed out; checking device reservation', flush=True)
                guard_phone(profile, d, 180)
                continue
        else:
            value = worker(profile, root, vm, d, 'ping')['now_ms']
        end = now()
        probes.append([end-start, value-(start+end)//2])
    rtt, offset = min(probes)
    if rtt < 0 or rtt > 500 or abs(offset) > 30000:
        raise RuntimeError('unusable clock probe')
    return dict(offset=offset, min_rtt=rtt, probes=probes, **({'clock_timeouts': timeouts} if timeouts else {}))


class VmClockDrift(RuntimeError):
    """VM wall time no longer supports this batch's cross-device timestamps."""


def check_vm_wall(reference, start_ms, end_ms, elapsed_ms, vm_ms):
    """Use the entire ping interval. Never correct a clock or an observation."""
    if (any(type(n) is not int for n in (start_ms, end_ms, elapsed_ms, vm_ms))
            or not 0 <= end_ms - start_ms <= 500 or elapsed_ms < 0
            or abs(end_ms - start_ms - elapsed_ms) > 20):
        raise VmClockDrift('uncertain clock interval')
    # The initial offset is a midpoint estimate. Include its full error
    # bound and clock quantization before flagging >100 ms of proven drift.
    offset, rtt = reference['offset'], reference['min_rtt']
    margin = 101 + (rtt + 1) // 2
    low, high = vm_ms - end_ms, vm_ms - start_ms
    if low > 500 or high < -500 or low > offset + margin or high < offset - margin:
        raise VmClockDrift('unstable VM time')
    return [low, high, elapsed_ms]


def host_cpu_sample(index):
    """Read aggregate counters between sends. Never enumerate other workloads."""
    import psutil
    stamp = time.monotonic_ns()//1_000_000
    try:
        cpu = psutil.cpu_times()
        counts = [round(value*1000) for value in (cpu.user, cpu.system, cpu.idle)]
        if any(v < 0 for v in counts):
            raise ValueError('bad CPU counter')
    except (OSError, OverflowError, ValueError, psutil.Error):
        counts = None
    return dict(next_index=index, mono_ms=stamp, cpu_ms=counts)


def host_cpu_intervals(samples):
    """The first sample is a baseline. A gap stays missing, never extrapolated."""
    rows = []
    for before, after in zip(samples, samples[1:]):
        index = before['next_index']
        duration = after['mono_ms']-before['mono_ms']
        first, last = before['cpu_ms'], after['cpu_ms']
        busy = None
        if (first is not None and last is not None and duration > 0 and
                after['next_index'] == index+1):
            user, system, idle = [b-a for a, b in zip(first, last)]
            total = user + system + idle
            if min(user, system, idle) >= 0 and total > 0:
                busy = round((user + system)*100 / total, 2)
        rows.append(dict(index=index, interval_ms=duration, cpu_percent=busy))
    return dict(formal_case_passed=False, scope='host_between_dispatch_checks',
                temporal_association_only=True, samples=samples, intervals=rows)


class _OutagePing:
    """Measure a single N3 ping without retaining commands, paths or response data."""

    def __init__(self, vm):
        self.vm = vm
        self.post_ns = None
        self.read_ns = self.last_read_ns = self.reads = 0

    def post(self, name, data):
        if self.post_ns is not None:
            raise RuntimeError('duplicate outage ping')
        start = time.monotonic_ns()
        try:
            return self.vm.post(name, data)
        finally:
            self.post_ns = time.monotonic_ns() - start

    def get(self, name):
        start = time.monotonic_ns()
        try:
            return self.vm.get(name)
        finally:
            self.last_read_ns = time.monotonic_ns() - start
            self.read_ns += self.last_read_ns
            self.reads += 1

    def summary(self, total_ns):
        # The remainder includes polling sleeps and scheduling, not just VM work.
        return dict(post_us=self.post_ns // 1000, reads=self.reads,
                    earlier_reads_us=(self.read_ns - self.last_read_ns) // 1000,
                    final_read_us=self.last_read_ns // 1000,
                    other_us=(total_ns - self.post_ns - self.read_ns) // 1000)


def guard_send_clock(profile, root, vm, reference, path, index, *, before_recheck=None):
    if isinstance(vm, _OutagePing) and before_recheck is not None:
        raise ValueError('no clock retry during outage')
    for attempt in range(2):
        start_ms = time.time_ns()//1_000_000
        started = time.monotonic_ns()
        reply = worker(profile, root, vm, 'V-W', 'ping')
        total_ns = time.monotonic_ns()-started
        elapsed = total_ns//1_000_000
        end_ms = time.time_ns()//1_000_000
        vm_ms = reply.get('now_ms')
        try:
            return check_vm_wall(reference, start_ms, end_ms, elapsed, vm_ms)
        except VmClockDrift:
            span = end_ms-start_ms
            trace = dict(index=index, sent=False, elapsed_ms=elapsed, host_delta_ms=span,
                         reference_offset=reference['offset'],
                         vm_delta_ms=vm_ms-start_ms if type(vm_ms) is int else None)
            if isinstance(vm, _OutagePing):
                trace['ping'] = vm.summary(total_ns)
            # One *completed* read may be inconclusive solely due to RTT.
            # Never repeat a pending command, a clock step, proven drift, or
            # any business operation. Keep the failed interval separately.
            if (attempt == 0 and before_recheck is not None and 500 < span <= 2000
                    and abs(span-elapsed) <= 20 and type(vm_ms) is int
                    and abs(reference['offset']) <= 500
                    and start_ms + reference['offset'] <= vm_ms <= end_ms + reference['offset']):
                write_new(path/f'vm-slow-probe-{index:04}.json', trace)
                before_recheck()
                continue
            write_new(path/'vm-wall-failure.json', trace)
            raise


def probe_group(profile, root, vm, path, index, prior, ensure_slot):
    if __package__:
        from . import acceptance_live_monotonic as timeline
        from .acceptance_live_clock_bridge import phone_probe
    else:
        import acceptance_live_monotonic as timeline
        from acceptance_live_clock_bridge import phone_probe
    def measure_one(device):
        if device in PHONES:
            return phone_probe(sys.modules[__name__], profile, device)
        return timeline.probe(lambda: worker(profile, root, vm, device, 'clock'))
    ensure_slot()
    group = parallel(measure_one, LABELS)
    write_new(path/f'mono-probe-{index:04}.json', group)
    timeline.validate_group(group, prior)
    ensure_slot()
    return group


def events(profile, root, vm, devices):
    result = {}
    for d in devices:
        if d in PHONES:
            raw = private(profile, d, 'cd files/lab && if test -f events.jsonl; then cat events.jsonl; fi')
        else:
            try:
                raw = (local_state(root)/'events.jsonl').read_bytes() if d == 'U-W' else vm.get('state/events.jsonl')
            except FileNotFoundError:
                raw = b''
        items = [json.loads(line) for line in raw.splitlines() if line.strip()]
        if not all(item.get('text','').startswith('LAB') for item in items):
            raise RuntimeError('non-lab events')
        result[d] = items
    return result


def require_backlog(before, reference, count=100):
    """Bind this run to both original inventories, before either phone wakes."""
    if before['ready_sha256'] != reference['ready_sha256']:
        raise ValueError('wrong recovery cluster')
    initial = reference['replicas']['S1']['inventory']
    for snapshot in (before, reference):
        if not snapshot['aligned'] or any(snapshot['replicas'][n]['inventory'] != initial for n in ('S1','S2')):
            raise ValueError('changed recovery inventory')
    pending = {d: set() for d in PHONES}
    for envelope, item in initial.items():
        if item['state'] == 'pending' and item['recipient'] in pending:
            pending[item['recipient']].add(envelope)
        elif not item['verified_delivered']:
            raise ValueError('unexpected pending or invalid delivery')
    if any(len(ids) != count for ids in pending.values()):
        raise ValueError('wrong pending count per phone')
    return {d: hashlib.sha256(encode(sorted(ids))).hexdigest() for d, ids in pending.items()}


def check_partial(before, initial):
    """An interruption may have committed a subset. Never resend those IDs."""
    current = before['replicas']['S1']['inventory']
    original = initial['replicas']['S1']['inventory']
    if (before['ready_sha256'] != initial['ready_sha256'] or not before['aligned']
            or current != before['replicas']['S2']['inventory'] or current.keys() != original.keys()):
        raise ValueError('different recovery inventory')
    for key, old in original.items():
        new = current[key]
        if old != new and not (old['state'] == 'pending' and new['state'] == 'delivered'
                               and new['verified_delivered'] and old['sender'] == new['sender']
                               and old['recipient'] == new['recipient']):
            raise ValueError('recovery regression')


def check_bootstrap(profile, root, d):
    check_phone(profile, d, 180)
    # A stale command could restart sync or send as soon as the Activity starts.
    saved = json.loads(private(profile, d, 'cd files/lab && test ! -e cmd.json && '
                               'test ! -e processing.json && cat bootstrap.json'))
    config = read(root/'config.json')
    if (any(saved.get(k) != config[k] for k in ('cluster_id','admin_public','bootstrap_urls'))
            or saved.get('lan_host') != HOST or saved.get('tls_der_sha256') != config['tls_sha256']):
        raise RuntimeError('prior isolated session not available')


def launch_phone(profile, d, batch):
    guard_phone(profile, d, 240)
    if adb(profile, d, 'shell', 'pidof '+APP+' || true').strip():
        raise lab.Blocked('lab_already_running')
    adb(profile, d, 'shell', 'input', 'keyevent', 'KEYCODE_WAKEUP')
    # Round down before dispatch, so the measured upper bound also includes
    # command and launch overhead. Cold recovery never needs an extra UI call.
    started = time.monotonic_ns() // 1_000_000
    write_new(batch/(d+'-launch.json'), dict(host_ms=time.time_ns()//1_000_000, host_mono_ms=started))
    response = adb(profile, d, 'shell', 'am', 'start', '-W', '-n', ACTIVITY, timeout=25)
    if b'Error' in response:
        raise RuntimeError('activity failed')
    for _ in range(45):
        if private(profile, d, 'if test -d files/lab; then echo ready; fi').strip() == b'ready':
            return True
        time.sleep(.3)
    raise RuntimeError('Android lab unavailable')


def open_chat(profile, root, d, offset):
    result = worker(profile, root, None, d, 'load', offset=offset)
    if result['device_key_id'] != read(root/'cluster'/(d+'.json'))['certificate']['device_contact']['key_id']:
        raise RuntimeError('unexpected Android identity')
    return True


def check_network(profile, d, seconds):
    check_phone(profile, d, seconds)
    guard_phone(profile, d, seconds)
    route = adb(profile, d, 'shell', 'ip route get '+HOST).decode()
    ip = re.search(r'\bsrc\s+(\d+\.\d+\.\d+\.\d+)', route)
    if not ip or 'dev wlan' not in route or ip[1] != PHONE_ROUTES.get(d):
        raise lab.Blocked('unexpected_phone_network')
    return ip[1]


def phases_for_session(raw, session):
    """Only retain timing markers from the worker launched for this batch."""
    if not isinstance(session, str) or not re.fullmatch('[a-f0-9]{32}', session):
        raise ValueError('invalid worker session')
    result = []
    for line in raw.splitlines():
        row = json.loads(line)
        if row['session_id'] != session:
            continue
        if (set(row) != {'session_id', 'at_ms', 'elapsed_us', 'stage', 'request', 'status'}
                or not re.fullmatch('[a-z0-9_]{1,64}', row['stage'])
                or any(type(row[key]) is not int for key in ('at_ms','elapsed_us','request','status'))):
            raise ValueError('unexpected phase record')
        result.append(row)
    if not result:
        raise ValueError('missing worker timing')
    return result


VAULT_STEPS = ('prepare_us','serialize_us','encrypt_us','encode_us','open_us','write_us',
               'drain_us','flush_us','close_us','replace_us','cleanup_us')


def vault_for_session(raw, phases):
    """Use local save boundaries only. No ordering assumptions across clocks."""
    starts = [event['at_ms'] for event in phases if event['stage'] == 'save_start']
    ends = [event['at_ms'] for event in phases if event['stage'] == 'save_done']
    if not starts or not ends:
        return []
    first, last = min(starts), max(ends)
    fields = {'start_ms','at_ms','plaintext_bytes','ciphertext_bytes','file_bytes','total_us',*VAULT_STEPS}
    result = []
    for line in raw.splitlines():
        row = json.loads(line)
        if set(row) != fields or any(type(value) is not int or value < 0 for value in row.values()):
            raise ValueError('unexpected vault record')
        if first <= row['start_ms'] <= row['at_ms'] <= last:
            result.append(row)
    return result


def wait_for_windows(root, vm, local):
    ready = {}
    deadline = time.monotonic()+110
    while time.monotonic() < deadline:
        if local.poll() is not None or vm.channel[1].channel.exit_status_ready():
            raise RuntimeError('Windows launch failed')
        try:
            expected = {'U-W':local.pid, 'V-W':int(vm.get('relay-'+vm.launch_id+'/worker.pid'))}
            for d in LABELS[:2]:
                msg = read(local_state(root)/'out/ready.json') if d=='U-W' else json.loads(vm.get('state/out/ready.json'))
                if not msg.get('ok') or msg['surface'] != 'wpf_offscreen':
                    raise RuntimeError('Windows unready')
                if msg['pid'] != expected[d] or msg['device_key_id'] != read(
                        root/'cluster'/(d+'.json'))['certificate']['device_contact']['key_id']:
                    raise RuntimeError('unexpected Windows worker')
                ready[d] = msg['pid']
            return ready
        except FileNotFoundError:
            time.sleep(.3)
    raise RuntimeError('startup timeout')


def check_split_database(root, ready):
    if root.name not in SPLIT_CLIENT_RUNS:
        return
    # Reject a stale or redirected ready file before probing or reading a DB.
    parent = lab.ROOT/'target'/('private-acceptance-' + root.name)/'ha-runtime-test'
    db = Path(ready['db_root'])
    if (root != BASE/root.name or db.parent != parent or not re.fullmatch('[0-9]+', db.name)
            or db.resolve(strict=True) != db or not db.is_dir()):
        raise RuntimeError('unexpected split fixture database')


def audit(root, path, prior=None, expected=None, *, interim=False):
    ready = root/'cluster/ready.json'
    if root.name in SPLIT_CLIENT_RUNS:
        check_split_database(root, read(ready))
    result = replica.audit(ready, lab.ROOT/'target/release/envelope_ffi.dll', prior, expected)
    write_new(path, result)
    if not result['aligned'] and not interim:
        raise RuntimeError('replica mismatch')
    return result


def wait_for_cold_observation(ensure_slot):
    # Both mass signature verification and DB snapshots run on the same
    # host as the replicas. Keep them out of the 10 s launch interval.
    # Clients record their own commits. Never move their launch baseline,
    # change the watchdog timeout, or substitute this wait for evidence.
    end = time.monotonic() + 10
    while True:
        ensure_slot()
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(.5, remaining))


def check_node(conn, cluster_id, node, pin=None):
    try:
        if pin is not None:
            conn.connect()
            if hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() != pin:
                raise RuntimeError('wrong loopback certificate')
        conn.request('GET', '/v2/cluster/status?nonce='+uuid.uuid4().hex)
        response = conn.getresponse()
        status = json.loads(response.read())
        if (response.status != 200 or status['node_id'] != node
                or status['cluster_id'] != cluster_id or status['applied_index'] != status['commit_index']):
            raise RuntimeError('cluster not ready')
    finally:
        conn.close()


def require_fixture_lifetime(root, seconds):
    # The fixture begins shutdown ten seconds before not_after. Reserve the
    # whole cold-recovery and four-device run before preparing its backlog.
    deadline = read(root/'cluster/ready.json')['config']['not_after']
    if (not isinstance(deadline, str) or not re.fullmatch('[1-9][0-9]{12}', deadline)
            or type(seconds) is not int or seconds <= 0
            or int(deadline) <= time.time_ns()//1_000_000 + (seconds + 10)*1000):
        raise lab.Blocked('fixture_lifetime_insufficient')


def check_cluster(root):
    import ssl
    from http.client import HTTPConnection, HTTPSConnection
    if __package__:
        from .acceptance_tls import verified_routes
    else:
        from acceptance_tls import verified_routes
    ready = read(root/'cluster/ready.json')
    check_split_database(root, ready)
    trust = read(root/'config.json')
    if (root/'cluster/stop').exists() or (root/'cluster/stopped.json').exists():
        raise RuntimeError('expired or mismatched fixture')
    try:
        routes = verified_routes(ready, trust)
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise RuntimeError('expired or mismatched fixture') from error
    # Keep all trust local to this probe. A stale listener on a reused port
    # must fail before any desktop process or phone can consume a command.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(root/'lab.pem'))
    for node, port, upstream in routes:
        check_node(HTTPConnection('127.0.0.1', upstream, timeout=5), ready['cluster_id'], node)
        check_node(HTTPSConnection('127.0.0.1', port, context=ctx, timeout=5),
                   ready['cluster_id'], node, trust['tls_sha256'])


def start_link(root, peers, *, outage=None, local_outage=None):
    if local_outage and outage:
        raise ValueError('only one isolated target allowed')
    stop = root/('stop-'+HOST)
    if stop.exists():
        stop.rename(root/('archived-'+uuid.uuid4().hex))
    extra = ['--n3', *outage] if outage else []
    if local_outage:
        extra = ['--n3-local', local_outage]
    proc = subprocess.Popen([sys.executable, '-B', str(lab.ROOT/'scripts/acceptance_tls.py'),
                             str(root), HOST, *peers, *extra], creationflags=FLAGS,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    time.sleep(2)
    if proc.poll() is not None:
        raise RuntimeError('lab LAN link did not start')
    return proc


def stop_link(root, bridge):
    """Reap only our per-batch LAN relay, never the fixture or loopback."""
    try:
        (root/('stop-'+HOST)).touch()
        if bridge.wait(timeout=15) != 0:
            raise RuntimeError('lab LAN relay exited abnormally')
    finally:
        if bridge.poll() is None:
            bridge.kill()
            bridge.wait(timeout=5)


def run(args, profile, root, binary):
    from contextlib import ExitStack
    import msvcrt
    devices = LABELS if args.four else LABELS[:2]
    offline = vars(args).get('outage')
    outage = None
    if offline:
        if __package__:
            from .acceptance_live_outage import Outage, SENDER
        else:
            from acceptance_live_outage import Outage, SENDER
        sources = (SENDER[offline],)
    else:
        sources = devices
    plan = {f'LAB{args.tag}-{index:03d}-{d}': d for index in range(args.count) for d in sources}
    if args.inspect or args.prepare or args.probe_clocks:
        plan.clear()
    if args.extra_vm:
        plan[f'LAB{args.tag}-{args.count:03d}-V-W'] = 'V-W'
    budget = 480 + 35*args.count
    peers = [VM_HOST]
    if args.four:
        assert_slot(budget+180)
        if not args.apk or not args.sha256 or sha(args.apk) != args.sha256.lower():
            raise ValueError('missing or wrong private APK')
    if not (binary/EXE).is_file() or sha(binary/'envelope_ffi.dll') != sha(lab.ROOT/'target/release/envelope_ffi.dll'):
        raise ValueError('wrong Windows build or native library')
    with ExitStack() as cleanup:
        mutex = cleanup.enter_context((BASE/'execution.lock').open('a+b'))
        mutex.seek(0)
        msvcrt.locking(mutex.fileno(), msvcrt.LK_NBLCK, 1)
        required = budget + 180
        if args.windows:
            required += 480 + 35*100 + 180
            assert_slot(required)
            for phone in PHONES:
                check_phone(profile, phone, required)
                lab.check_shared(phone, profile[phone], profile)
        require_fixture_lifetime(root, required)
        path = root/('batch-'+args.tag)
        path.mkdir()
        write_new(path/'plan.json', dict(samples=plan, build=binary.name, apk_sha256=args.sha256,
                                        hashes={f.name:sha(f) for f in binary.glob('Envelope*.dll')}))
        check_cluster(root)
        lab.probe_windows('U-W', profile)
        vm = VM(profile, root.name)
        cleanup.callback(vm.close)
        require_idle_windows(root, vm)
        space = SpaceGuard(sys.modules[__name__], profile, root, path, vm, args.four)
        space.check('preflight', seconds=budget+180)
        print('deploying offscreen workers', flush=True)
        vm.deploy(root, binary)
        if args.four:
            routes = parallel(lambda d: check_network(profile, d, budget+180), PHONES)
            if len(set(routes.values())) != 2:
                raise lab.Blocked('ambiguous_phone_network')
            for d in PHONES:
                if adb(profile, d, 'shell', 'pidof '+APP+' || true').strip():
                    raise lab.Blocked('lab_already_running')
            peers.extend(routes.values())
        if offline == 'U-W':
            bridge = start_link(root, peers, local_outage=args.tag)
        elif offline:
            target_ip = VM_HOST if offline == 'V-W' else routes[offline]
            if len(set(peers)) != 3 or peers.count(target_ip) != 1:
                raise lab.Blocked('ambiguous_offline_peer')
            bridge = start_link(root, peers, outage=(args.tag, target_ip))
        else:
            bridge = start_link(root, peers)

        cleanup.callback(stop_link, root, bridge)
        check_cluster(root)
        write_new(path/'before-startup.json', dict(connected=True, host_ms=time.time_ns()//1_000_000))
        latest = local_state(root)/'out/ready.json'
        if latest.exists():
            # Keep the rotation atomic when the controller and client use
            # different volumes. Never move a previous run's evidence.
            prior = (local_state(root)/('previous-ready-'+args.tag+'.json')
                     if root.name in SPLIT_CLIENT_RUNS else path/'previous-ready.json')
            if prior.exists():
                raise RuntimeError('previous ready already archived')
            latest.rename(prior)
        local = windows_local(root, binary, local_n3=offline == 'U-W')

        sessions = {}

        def finish_windows():
            errors = []
            for d in LABELS[:2]:
                try:
                    if d == 'U-W' and local.poll() is not None:
                        continue
                    if d == 'V-W' and (not hasattr(vm, 'channel') or vm.channel[1].channel.exit_status_ready()):
                        continue
                    worker(profile, root, vm, d, 'stop')
                except Exception:
                    errors.append(d)
            try:
                local.wait(timeout=12)
            finally:
                if local.poll() is None:
                    local.terminate()
            if hasattr(vm, 'channel'):
                end = time.monotonic()+15
                while not vm.channel[1].channel.exit_status_ready() and time.monotonic()<end:
                    time.sleep(.2)
                if not vm.channel[1].channel.exit_status_ready():
                    errors.append('VM exit')
            if errors:
                raise RuntimeError('check workers '+str(errors))
            # Both workers flush diagnostic records on exit. These logs are
            # append-only across restarts and never count as delivery proof.
            for d, session in sessions.items():
                raw = ((local_state(root)/'phases.jsonl').read_bytes() if d == 'U-W'
                       else vm.get('state/phases.jsonl'))
                phases = phases_for_session(raw, session)
                write_new(path/(d+'-phases.json'), phases)
                if args.vault:
                    data = ((local_state(root)/'vault.jsonl').read_bytes() if d == 'U-W'
                            else vm.get('state/vault.jsonl'))
                    write_new(path/(d+'-vault.json'), vault_for_session(data, phases))
        cleanup.callback(finish_windows)
        vm.start()
        try:
            ready_workers = wait_for_windows(root, vm, local)
            if offline == 'U-W' and read(latest).get('local_n3') is not True:
                raise RuntimeError('missing local relay mode')
            if offline != 'U-W' and read(latest).get('local_n3', False) is not False:
                raise RuntimeError('unexpected local relay mode')
        except Exception as error:
            try:
                check_cluster(root)
                connected = True
            except Exception:
                connected = False
            write_new(path/'startup-failure.json', dict(connected=connected,
                      error=type(error).__name__, host_ms=time.time_ns()//1_000_000))
            raise
        print('offscreen', ready_workers, flush=True)
        if args.phases:
            sessions = {d: msg['session_id'] for d, msg in (
                ('U-W',read(latest)), ('V-W',json.loads(vm.get('state/out/ready.json'))))}
        clocks = {'U-W':dict(offset=0, min_rtt=0), 'V-W':measure(profile, root, vm, 'V-W')}
        before = audit(root, path/'before.json')
        if offline and (not before['observed_deliveries_verified'] or before['replicas']['S1']['unresolved']):
            raise RuntimeError('outage requires a verified, previously drained fixture')
        if args.prepare and before['replicas']['S1']['inventory']:
            raise RuntimeError('nonempty preparation inventory')
        if args.probe_clocks and (before['replicas']['S1']['unresolved'] or
                                  (before['replicas']['S1']['inventory'] and not before['observed_deliveries_verified'])):
            raise RuntimeError('clock-only checks require a previously drained fixture')
        if args.recover_from:
            reference = root/('batch-'+args.recover_from)/'after.json'
            original = before
            if args.resume_partial:
                previous = root/('batch-'+args.resume_partial)
                original = read(previous/'before.json')
                check_partial(before, original)
            digests = require_backlog(original, read(reference))
            write_new(path/'pending-baseline.json', dict(source=args.recover_from,
                      sha256=sha(reference), per_phone=100, envelope_set_sha256=digests))
        if args.inspect:
            consistent = True
            for d in LABELS[:2]:
                data = worker(profile, root, vm, d, 'inspect')
                write_new(path/(d+'-inspect.json'), data)
                count = data['message_count']
                print(d, 'store', count, 'preexisting', data['preexisting_count'], flush=True)
                consistent &= (not data['duplicate_logical_messages'] and not data['duplicate_envelopes']
                               and count == data['preexisting_count'])
            check = audit(root, path/'after.json', path/'before.json', 0)
            same = not any(check[key] for key in ('added', 'removed', 'changed'))
            print('unchanged', same, 'consistent', consistent, flush=True)
            checks = [guard_send_clock(profile, root, vm, clocks['V-W'], path, i) for i in range(7)]
            write_new(path/'vm-wall-checks.json', checks)
            space.check('finish', force=True)
            return 0 if same and consistent else 1
        recovery_errors = []
        if args.four:
            assert_slot(budget+180)
            token = uuid.uuid4().hex
            marker = root/('watch-'+token)
            watcher = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), root.name,
                                        '--watchdog', token, '--seconds', str(budget)], creationflags=FLAGS,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(80):
                if marker.with_suffix('.ready').exists():
                    break
                time.sleep(.1)
            if not marker.with_suffix('.ready').exists():
                raise RuntimeError('no phone watchdog')

            def ensure_slot():
                assert_slot(180)
                if watcher.poll() is not None or marker.with_suffix('.expired').exists():
                    raise lab.Blocked('watchdog_expired')

            def release():
                if not marker.with_suffix('.expired').exists():
                    write_new(path/'phones-stopped.json', stop_phones(profile))
                    marker.with_suffix('.closed').touch()
                watcher.wait(timeout=25)
            cleanup.callback(release)
            ensure_slot()
            space.check('install')
            parallel(lambda d: android_install(profile, d, args.apk), PHONES)
            ensure_slot()
            clocks.update(parallel(lambda d: measure(profile, root, vm, d), PHONES))
            ensure_slot()
            write_new(path/'recovery-clocks.json', clocks)
            if args.recover_from or args.probe_clocks or offline:
                parallel(lambda d: check_bootstrap(profile, root, d), PHONES)
                ensure_slot()
            try:
                parallel(lambda d: launch_phone(profile, d, path), PHONES)
                if not args.recover_from:
                    parallel(lambda d: open_chat(profile, root, d, clocks[d]['offset']), PHONES)
                launches = {d: read(path/(d+'-launch.json'))['host_ms'] for d in PHONES}
                if args.recover_from and not args.resume_partial:
                    wait_for_cold_observation(ensure_slot)
                for i in range(45):
                    ensure_slot()
                    if i and args.recover_from and not args.resume_partial:
                        # The launch interval has elapsed, but the automatic
                        # receipt drain could continue for several minutes.
                        space.check('recovery')
                    current = audit(root, path/f'recovery-{i}.json', path/'before.json', interim=True)
                    if current['aligned'] and not current['replicas']['S1']['unresolved']:
                        break
                    time.sleep(3)
                ensure_slot()
                observed = events(profile, root, vm, PHONES)
                write_new(path/'recovery-events.json', observed)
            except lab.Blocked:
                raise
            except Exception:
                # Archive partial evidence without waking, reloading or resending.
                for d in PHONES:
                    try:
                        ensure_slot()
                        check_phone(profile, d, 130)
                        write_new(path/(d+'-partial.json'), events(profile, root, vm, [d])[d])
                    except Exception:
                        continue
                raise
            if args.resume_partial:
                launches = {d: read(previous/(d+'-launch.json'))['host_ms'] for d in PHONES}
                summary = startup_backlog(original, current, observed, launches, read(previous/'recovery-clocks.json'))
                summary.update(interrupted=True, original_batch=args.resume_partial,
                               timing='elapsed_including_interruption_not_benchmark')
            else:
                summary = startup_backlog(before, current, observed, launches, clocks)
            summary['automatic_only'] = bool(args.recover_from)
            write_new(path/'backlog.json', summary)
            print('cold start', summary['devices'], flush=True)
            recovery_errors = [d for d, x in summary['devices'].items()
                               if x['pending'] and (not x['complete'] or x['last_store_ms'] > 10000)]
            if current['replicas']['S1']['unresolved']:
                raise RuntimeError('pending messages not recovered')
            if current['added'] or current['removed'] or current['regressions']:
                raise RuntimeError('recovery inventory changed unexpectedly')
            if args.prepare:
                ensure_slot()
                space.check('finish', force=True)
                print('four isolated identities ready, zero sends', flush=True)
                return 0
            if args.probe_clocks:
                prior = None
                for index in range(7):
                    prior = probe_group(profile, root, vm, path, index, prior, ensure_slot)
                check = audit(root, path/'after.json', path/'before.json', 0)
                if any(check[k] for k in ('added', 'removed', 'changed', 'regressions')):
                    raise RuntimeError('inventory changed during clock probes')
                ensure_slot()
                space.check('finish', force=True)
                print('seven clock groups, zero sends, inventory unchanged', flush=True)
                return 0
            if args.recover_from:
                if not all(summary['devices'][d]['complete'] and summary['devices'][d]['pending'] == 100
                           for d in PHONES):
                    raise RuntimeError('automatic recovery incomplete, no new sends')
                # Loading the chat stops and restarts the Android sync loop.
                # Only do this after freezing all cold-start evidence.
                ensure_slot()
                parallel(lambda d: open_chat(profile, root, d, clocks[d]['offset']), PHONES)
                clocks.update(parallel(lambda d: measure(profile, root, vm, d), PHONES))
                clocks['V-W'] = measure(profile, root, vm, 'V-W')
        write_new(path/'clocks.json', clocks)
        write_new(path/'start-events.json', events(profile, root, vm, devices))
        print('initial signed deliveries', before['replicas']['S1']['verified_delivered'], flush=True)
        failure = None
        next_probe = 0
        probe_index = 0
        prior_group = None
        step = 'send'
        cpu_samples = []

        def before_clock_recheck():
            if args.four:
                ensure_slot()
            for phone in PHONES:
                check_phone(profile, phone, 180)
                lab.check_shared(phone, profile[phone], profile)
            if args.four:
                ensure_slot()

        vm_checks = []
        if offline:
            outage = Outage(sys.modules[__name__], profile, root, path, bridge, offline, ensure_slot,
                            routes, space=space)
            prior_group = probe_group(profile, root, vm, path, 0, None, ensure_slot)
            probe_index = 1
            outage.start()
            print('lab peer disconnected', offline, flush=True)
        try:
            for index, (sample, d) in enumerate(plan.items()):
                if args.four:
                    ensure_slot()
                if not outage:
                    space.check('send')
                if args.four:
                    if outage:
                        outage.watch()
                    elif args.monotonic and time.monotonic() >= next_probe:
                        step = 'clock'
                        prior_group = probe_group(profile, root, vm, path, probe_index, prior_group, ensure_slot)
                        next_probe = time.monotonic()+30
                        probe_index += 1
                        step = 'send'
                    if d in PHONES:
                        guard_phone(profile, d, 150)
                    for phone in PHONES:
                        check_phone(profile, phone, 130)
                # A VM can slew by seconds while its monotonic clock is stable.
                # Stop before dispatch. Never replay the uncertain command.
                step = 'clock'
                if args.four and not outage:
                    cpu_samples.append(host_cpu_sample(index))
                vm_checks.append(guard_send_clock(
                    profile, root, _OutagePing(vm) if outage else vm, clocks['V-W'], path, index,
                    before_recheck=before_clock_recheck if not outage else None))
                step = 'send'
                response = worker(profile, root, vm, d, 'send', text=sample)
                if response.get('text', sample) != sample:
                    raise RuntimeError('command correlation failure')
                print(sample, 'queued', flush=True)
                time.sleep(1.4)
            if cpu_samples:
                cpu_samples.append(host_cpu_sample(len(plan)))
            time.sleep(8)
            if outage:
                step = 'outage'
                outage.recover(before, plan)
            if args.four and args.monotonic:
                step = 'clock'
                probe_group(profile, root, vm, path, probe_index, prior_group, ensure_slot)
            if outage:
                step = 'receipts'
                outage.wait_receipts(plan)
        except lab.Blocked:
            raise
        except Exception as error:
            failure = dict(sample=sample, step=step, error=type(error).__name__)
            write_new(path/'failure.json', failure)
            if args.four:
                ensure_slot()
            time.sleep(5)
        finally:
            if args.four:
                ensure_slot()
            write_new(path/'events.json', events(profile, root, vm, devices))
            audit(root, path/'after.json', path/'before.json', 3*len(plan))
            write_new(path/'vm-wall-checks.json', vm_checks)
            if cpu_samples:
                write_new(path/'host-cpu.json', host_cpu_intervals(cpu_samples))
        duplicate = False
        for d in LABELS[:2]:
            data = worker(profile, root, vm, d, 'inspect')
            write_new(path/(d+'-inspect.json'), data)
            duplicate |= bool(data['duplicate_logical_messages'] or data['duplicate_envelopes'])
            print(d, 'stored', data['message_count'], 'duplicates',
                  data['duplicate_logical_messages'], data['duplicate_envelopes'], flush=True)
        offsets = {k:v['offset'] for k,v in clocks.items()}
        report = save_report(path/'events.json', plan, path/'after.json', offsets, path/'report.json')
        if vars(args).get('ui_source'):
            if __package__:
                from .acceptance_live_offline import collect_projection
            else:
                from acceptance_live_offline import collect_projection
            ensure_slot()
            guard_phone(profile, offline, 150)
            raw = private(profile, offline,
                          'cd files/lab && if test -f ui_source.jsonl; then cat ui_source.jsonl; fi')
            write_new(path/'ui-source.json', collect_projection(raw, offline))
        if args.compare_to:
            compare_runs(args.compare_to, path/'report.json', path/'comparison.json')
        print(json.dumps({k:v for k,v in report.items() if k not in ('rows','issues')}), flush=True)
        after = read(path/'after.json')
        measured = {eid for d in devices for row in read(path/'events.json')[d]
                    if row.get('type') == 'send' and plan.get(row.get('text')) == d
                    for eid in row['envelope_ids'].values()}
        if args.four:
            ensure_slot()
        space.check('finish', force=True)
        if (failure or duplicate or recovery_errors or not after['observed_deliveries_verified']
                or len(after['added']) != report['expected'] or measured != set(after['added'])):
            return 1
        return 1 if report['issues'] else 0


def main():
    global APP, ACTIVITY
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_id')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--four', action='store_true')
    mode.add_argument('--windows', action='store_true')
    mode.add_argument('--inspect', action='store_true', help='restart both Windows workers and verify stores without a send')
    mode.add_argument('--watchdog', help=argparse.SUPPRESS)
    parser.add_argument('--seconds', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--tag')
    parser.add_argument('--count', type=int, default=1)
    parser.add_argument('--extra-vm', action='store_true', help='one additional VM send for an odd offline backlog')
    parser.add_argument('--prepare', action='store_true', help='initialize an empty four-device lab without sending')
    parser.add_argument('--phases', action='store_true', help='collect Windows v9 per-process timings after shutdown')
    parser.add_argument('--vault', action='store_true', help='collect Windows v13 numeric storage timings after exit')
    parser.add_argument('--monotonic', action='store_true', help='capture separate session-bound online clock probes')
    parser.add_argument('--probe-clocks', action='store_true', help='check four active application clocks with zero sends')
    parser.add_argument('--recover-from', metavar='TAG', help='verify the two original 100-message backlogs before sending')
    parser.add_argument('--resume-partial', metavar='TAG', help='reconcile an interrupted automatic backlog without re-sending')
    parser.add_argument('--compare-to', type=Path, help='prior four-device report on the same network')
    parser.add_argument('--binary', default='windows-live-v28')
    parser.add_argument('--apk', type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--ui-source', action='store_true',
                        help='record Android list projection separately for a phone outage')
    parser.add_argument('--outage', choices=LABELS,
                        help='one lab network peer offline for 30 minutes, 100 sends from the opposite platform')
    args = parser.parse_args()
    if args.ui_source and args.outage not in PHONES:
        parser.error('--ui-source requires a phone outage')
    if args.outage and (not args.four or args.count != 100 or not args.monotonic or args.prepare or
                        args.recover_from or args.compare_to or args.extra_vm or args.probe_clocks):
        parser.error('use --outage with --four --count 100 --monotonic in a drained fixture')
    if args.probe_clocks and (not args.four or args.prepare or args.monotonic or args.recover_from or
                              args.compare_to or args.count != 1):
        parser.error('use --probe-clocks with --four alone on a drained fixture')
    if args.monotonic and (not args.four or args.prepare):
        parser.error('monotonic probes require four online clients')
    if args.vault:
        args.phases = True
    if args.resume_partial is not None and (not args.recover_from or not re.fullmatch('[A-Z0-9]{2,16}', args.resume_partial)):
        parser.error('partial recovery requires original source and interrupted batch tags')
    if args.four or args.watchdog:
        if args.run_id not in LAB_PACKAGES:
            parser.error('no isolated Android package allocated to this run')
        APP = LAB_PACKAGES[args.run_id]
        ACTIVITY = APP + '/com.iamlouis.envelope.MainActivity'
    if args.prepare and (not args.four or args.recover_from):
        parser.error('prepare requires --four without recovery')
    if args.recover_from is not None and (not args.four or not re.fullmatch('[A-Z0-9]{2,16}', args.recover_from)):
        parser.error('recovery requires --four and a prior batch tag')
    if args.compare_to and (not args.four or not args.compare_to.is_file()):
        parser.error('comparison requires --four and an existing report')
    if not re.fullmatch('live[0-9]+', args.run_id):
        parser.error('expected liveNN')
    profile = read(lab.PROFILE)
    root = BASE/args.run_id
    if args.watchdog:
        if not re.fullmatch('[0-9a-f]{32}', args.watchdog) or not 1 <= args.seconds <= 4100:
            parser.error('invalid watchdog')
        watchdog(root, profile, args.watchdog, args.seconds)
        return 0
    if ((args.extra_vm and not args.windows) or not re.fullmatch('[A-Z0-9]{2,16}', args.tag or '') or not 1 <= args.count <= 100
            or not re.fullmatch('windows-live-v[0-9]+', args.binary)):
        parser.error('supply a fresh --tag, a Windows lab build and 1-100 messages per source')
    return run(args, profile, root, BASE/args.binary)


if __name__ == '__main__':
    sys.exit(main())
