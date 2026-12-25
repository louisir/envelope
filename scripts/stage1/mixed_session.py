"""Single-owner lifecycle for phone-target MD-15 and MD-18 lab batches.

No installation, account creation, desktop, keyguard operation or host network
change. Reuse only the deployment corresponding to a settled Windows restart
check. Existing four-device timing runs retain their own controller.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

import psutil

from .. import acceptance_lab as lab, acceptance_live as live
from .. import acceptance_live_archive as archive
from ..acceptance_evidence import loads, read, sha, write_new
from ..acceptance_live_space import SpaceGuard, local_reading
from ..acceptance_live_stalls import require
from . import mixed_plan as plan
from .mixed_live import PhoneRun, fixture_keys


RESERVE = 4160
BUDGET = 3980


def exclusive(stack):
    import msvcrt
    mutex = stack.enter_context((live.BASE/'execution.lock').open('r+b'))
    msvcrt.locking(mutex.fileno(), msvcrt.LK_NBLCK, 1)


def verified_inventory(root, prior, report):
    """Bind to an existing independently sealed, drained restart check."""
    require(prior.parent == root and prior.resolve(strict=True) == prior)
    require(re.fullmatch(r'post-CHECK[0-9]+\.json', prior.name))
    require(sha(prior) == report['sha256'] and report['queues_idle'] is True and report['pending'] == 0)
    before = read(prior)
    inv = archive.audit_inventory(before)
    require(inv and len(inv) == report['verified'] and len(inv) % 3 == 0)
    require(all(item['verified_delivered'] is True for item in inv.values()))
    require(all(r['applied_index'] == report['head'] for r in before['replicas'].values()))
    require(before['expected_count'] == 0 and not any(before[k] for k in
            ('added', 'changed', 'removed', 'regressions')))
    for role in ('U-W', 'V-W'):
        require(report['stores'][role] == [len(inv)//3, len(inv)//3, 0, 0])
    require(len(report['checks']) == 7)
    return inv


def verify_deployment(vm, folder, table, archive_hash):
    """Verify the existing remote deployment, user DPAPI and clock. Read-only."""
    require(re.fullmatch(r'bin-[0-9a-f]{16}', folder))
    result = loads(vm.ps(r"""
Add-Type -AssemblyName System.Security
$data=New-Object byte[] 48
$rng=[Security.Cryptography.RandomNumberGenerator]::Create()
try { $rng.GetBytes($data) } finally { $rng.Dispose() }
$scope=[Security.Cryptography.DataProtectionScope]::CurrentUser
$protected=[Security.Cryptography.ProtectedData]::Protect($data,$null,$scope)
$round=[Security.Cryptography.ProtectedData]::Unprotect($protected,$null,$scope)
if ([Convert]::ToBase64String($data) -cne [Convert]::ToBase64String($round)) {throw 'DPAPI'}
if (Get-ScheduledTask | Where-Object {$_.TaskName -match 'Envelope' -and $_.State -eq 'Running'}) {throw 'occupied'}
if (Get-NetTCPConnection -State Listen | Where-Object {$_.LocalPort -in 38443,38444,38445,38446}) {throw 'ports'}
$bin=Join-Path $root 'FOLDER'
foreach ($item in @($root,$bin,"$bin.zip","$root\state")) {
    if ((Get-Item -LiteralPath $item -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'unexpected link'}
}
if (!(Get-Acl -LiteralPath $root).AreAccessRulesProtected) {throw 'acl'}
$paths=Get-ChildItem -LiteralPath $bin -Force -Recurse
if ($paths | Where-Object {$_.Attributes -band [IO.FileAttributes]::ReparsePoint}) {throw 'unexpected link'}
$files=@{}
foreach ($item in $paths) {
    if (!$item.PSIsContainer) {
        $key=$item.FullName.Substring($bin.Length+1).Replace('\','/')
        $files[$key]=(Get-FileHash -LiteralPath $item.FullName).Hash.ToLowerInvariant()
    }
}
[pscustomobject]@{archive=(Get-FileHash -LiteralPath "$bin.zip").Hash.ToLowerInvariant(); files=$files} |
    ConvertTo-Json -Depth 3 -Compress
""".replace('FOLDER', folder), timeout=60))
    require(result['archive'] == archive_hash and result['files'] == table)
    spans = []
    for _ in range(4):
        start = time.time_ns()//1000000
        vm_time = int(vm.ps('[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()', timeout=8))
        low, high = vm_time-time.time_ns()//1000000, vm_time-start
        require(-2500 < low <= high < 2500)
        spans.append([low, high])
    return dict(files=len(table), dpapi=True, offsets=spans)


def verify_local(root, manifest, package):
    require(root.name in live.LAB_PACKAGES and root == live.BASE/root.name and root.resolve() == root)
    require(root.name == manifest['run'] and manifest['verified_apk_v2'] is True)
    require(live.LAB_PACKAGES[root.name] == manifest['application_id'])
    require(re.fullmatch(r'windows-live-v[0-9]+', manifest['windows']))
    require(re.fullmatch(r'bin-[0-9a-f]{16}\.zip', package) and (root/package).is_file())
    require((root/package).resolve() == root/package)
    binary = live.BASE/manifest['windows']
    apk = live.BASE/manifest['android']
    require(apk.resolve().is_relative_to(live.BASE.resolve()) and sha(apk) == manifest['apk_sha256'])
    require(sha(binary/'envelope_ffi.dll') == sha(lab.ROOT/'target/release/envelope_ffi.dll'))
    require(all(sha(binary/key) == digest for key, digest in manifest['windows_sha256'].items()))
    require(sha(root/package) == manifest['windows_archive_sha256'])
    # Do not allow vm_package to create an archive if the staged files changed.
    table = {f.relative_to(binary).as_posix(): sha(f) for f in sorted(binary.rglob('*'))
             if f.is_file() and f.suffix != '.pdb'}
    serial = {k: table[k] for k in sorted(table)}
    require('bin-'+hashlib.sha256(live.encode(serial)).hexdigest()[:16]+'.zip' == package)
    bundle, pinned = live.vm_package(root, binary)
    require(bundle.name == package and table == pinned)
    ready = read(root/'cluster/ready.json')
    require(sha(Path(psutil.Process(ready['pid']).exe())) == manifest['server_sha256'])
    live.check_cluster(root)
    return binary, table


class Session:
    def __init__(self, profile, root, manifest, batch, target):
        self.profile, self.root, self.manifest = profile, root, manifest
        self.batch, self.target = batch, target
        self.keys = fixture_keys(root)
        self.routes, self.clocks = {}, {}
        self.local = self.vm = self.bridge = self.watcher = self.marker = None
        self.phones_started = False
        self.failure_notes = {}
        self.stop_intents = set()
        self.next_routes = 0
        self.end = 0

    def guard(self, hold_ms, *, quiet=False):
        reserve = 180 + (hold_ms + 999)//1000
        live.assert_slot(reserve)
        live.require_fixture_lifetime(self.root, reserve)
        require(self.bridge.poll() is None and self.watcher.poll() is None)
        require(not self.marker.with_suffix('.expired').exists())
        require(self.end - time.monotonic() >= 120 + hold_ms/1000)
        if quiet:
            return
        for role in live.PHONES:
            live.check_phone(self.profile, role, reserve)
        self.space.check('send', seconds=reserve)
        if time.monotonic() >= self.next_routes:
            require(self.routes == live.parallel(lambda role: live.check_network(self.profile, role, 180),
                                                 live.PHONES))
            self.next_routes = time.monotonic() + 30

    def require_idle_phone(self, role):
        live.guard_phone(self.profile, role, 240)
        def shell(cmd):
            return live.adb(self.profile, role, 'shell', cmd, timeout=10).strip()
        require(shell('am get-current-user') == b'0')
        require(not shell('pidof ' + live.APP + ' || true'))
        path = shell('pm path ' + live.APP).decode('ascii')
        require(re.fullmatch(r'package:/data/app/[A-Za-z0-9_./=~+-]+/base\.apk', path))
        require(shell('sha256sum ' + path[8:]).split()[0].decode() == self.manifest['apk_sha256'])
        # Never echo the actual current application or change screen state.
        state = shell('dumpsys power | grep -i wakefulness | head -n 1')
        if b'Asleep' in state or b'Dozing' in state:
            return
        require(b'Awake' in state)
        if b'showing=true' in shell("dumpsys window policy | grep -i 'showing=' | head -n 2").lower():
            return
        home = shell('cmd package resolve-activity --brief -a android.intent.action.MAIN '
                     '-c android.intent.category.HOME | tail -n 1').split(b'/')[0]
        require(re.fullmatch(rb'[A-Za-z0-9_.]+', home))
        focus = shell("dumpsys window windows | grep 'mCurrentFocus=' | head -n 1")
        require(home+b'/' in focus)

    def windows_state(self, role, stopped=False):
        require(role in ('U-W', 'V-W'))
        if role == 'U-W':
            if stopped:
                require(self.local.poll() == 0)
                require(not any((p.info.get('name') or '').casefold() == live.EXE.casefold()
                                for p in psutil.process_iter(['name'])))
                return plan.Stopped(True, True)
            require(self.local.poll() is None)
            ready = read(live.local_state(self.root)/'out/ready.json')
            require(ready['pid'] == self.local.pid)
        else:
            channel = self.vm.channel[1].channel
            if stopped:
                require(channel.exit_status_ready() and channel.recv_exit_status() == 0)
                require(self.vm.ps("if(Get-Process -Name Envelope.Windows.Acceptance,Envelope.Windows.LabRelay "
                                   "-ErrorAction SilentlyContinue){throw 'busy'}; 'idle'", timeout=8).strip() == 'idle')
                return plan.Stopped(True, True)
            require(not channel.exit_status_ready())
            ready = loads(self.vm.get('state/out/ready.json'))
            require(ready['pid'] == int(self.vm.get('relay-'+self.vm.launch_id+'/worker.pid')))
        require(ready['ok'] is True and ready['surface'] == 'wpf_offscreen' and not ready.get('local_n3'))
        require(ready['device_key_id'] == self.keys[role] and ready['session_id'] == ready['mono_session'])
        return plan.Running(ready['pid'], ready['mono_session'], ready['device_key_id'])

    def _launch_local(self):
        state = live.local_state(self.root)
        require(not any((state/'in').iterdir()))
        latest = state/'out/ready.json'
        if latest.exists():
            latest.rename(state/('previous-ready-'+uuid4().hex+'.json'))
        self.local = live.windows_local(self.root, self.binary)

    def stop_windows(self, role):
        self.windows_state(role)
        launch = (role, self.local.pid if role == 'U-W' else self.vm.launch_id)
        require(launch not in self.stop_intents)
        self.stop_intents.add(launch)
        live.worker(self.profile, self.root, self.vm, role, 'stop')
        if role == 'U-W':
            self.local.wait(timeout=12)
        else:
            deadline = time.monotonic()+18
            while not self.vm.channel[1].channel.exit_status_ready() and time.monotonic() < deadline:
                time.sleep(.2)
        self.windows_state(role, True)

    def start_windows(self, role):
        self.windows_state(role, True)
        if role == 'U-W':
            self._launch_local()
        else:
            require(self.vm.ps("if(Get-ChildItem -Force -LiteralPath (Join-Path $root 'state\\in'))"
                               "{throw 'pending'}; 'idle'", timeout=8).strip() == 'idle')
            self.vm.start()
        live.wait_for_windows(self.root, self.vm, self.local)
        self.windows_state(role)
        if role == 'V-W':
            self.clocks[role] = live.measure(self.profile, self.root, self.vm, role)

    def _vm_ready_for_stop(self):
        # A local startup error can race the remote worker's startup sync.
        # Keep its bridge alive while awaiting the original ready file.
        # Never use a bare PID or a name-based kill as proof of ownership.
        token = self.vm.launch_id
        require(re.fullmatch('[a-f0-9]{32}', token))
        channel = self.vm.channel[1].channel
        deadline = time.monotonic() + 110
        while not channel.exit_status_ready():
            require(time.monotonic() < deadline and self.vm.launch_id == token)
            try:
                # The relay directory is unique to this VM launch. Check it
                # first because the previous ready file may not yet be moved.
                pid = int(self.vm.get('relay-'+token+'/worker.pid'))
                ready = loads(self.vm.get('state/out/ready.json'))
            except FileNotFoundError:
                time.sleep(.3)
                continue
            require(pid > 0 and ready['pid'] == pid)
            self.windows_state('V-W')
            return True
        return False

    def _close_pc(self):
        failed = []
        for role in ('U-W', 'V-W'):
            try:
                if role == 'U-W' and (self.local is None or self.local.poll() is not None):
                    continue
                if role == 'V-W' and (not hasattr(self.vm, 'channel') or
                                      self.vm.channel[1].channel.exit_status_ready() or
                                      not self._vm_ready_for_stop()):
                    continue
                self.stop_windows(role)
            except Exception:
                failed.append(role)
                if role == 'U-W' and self.local.poll() is None:
                    self.local.terminate()
                    self.local.wait(timeout=12)
        # Exit of the SSH shell does not prove its child and relay exited.
        # Leave uncertain processes and input queues untouched for audit.
        try:
            live.require_idle_windows(self.root, self.vm)
        except Exception:
            self.failure_notes['windows_cleanup_unverified'] = True
            launch = getattr(self.vm, 'launch_id', None)
            if isinstance(launch, str) and re.fullmatch('[a-f0-9]{32}', launch):
                self.failure_notes['vm_launch_id'] = launch
            raise
        require(not failed)

    def _reap_watchdog(self):
        try:
            self.marker.with_suffix('.closed').touch(exist_ok=True)
            require(self.watcher.wait(timeout=25) == 0)
        finally:
            if self.watcher.poll() is None:
                self.watcher.terminate()
                self.watcher.wait(timeout=10)

    def _close_phones(self):
        try:
            if not self.marker.with_suffix('.expired').exists():
                try:
                    stopped = live.stop_phones(self.profile) if self.phones_started else {}
                except Exception:
                    self.failure_notes['phone_cleanup'] = {
                        role: self._check_failed_stop(role) for role in live.PHONES
                    }
                    raise
                write_new(self.batch/'phones-stopped.json', stopped)
        finally:
            self._reap_watchdog()
        require(not self.marker.with_suffix('.expired').exists())
        if self.phones_started:
            for role in live.PHONES:
                live.guard_phone(self.profile, role, 130)
                live.check_bootstrap(self.profile, self.root, role)

    def _check_failed_stop(self, role):
        """Recheck ownership and liveness before any further stop request."""
        try:
            require(self.phones_started and not self.marker.with_suffix('.expired').exists())
            require(live.APP == live.LAB_PACKAGES[self.root.name] == self.manifest['application_id'])
            live.guard_phone(self.profile, role, 90)
            query = ('shell', 'pidof '+live.APP+' || true')
            pid = live.adb(self.profile, role, *query, timeout=6).strip()
            if not pid:
                return 'stopped'
            require(re.fullmatch(b'[1-9][0-9]*', pid))
            require(live.adb(self.profile, role, 'shell', 'am get-current-user', timeout=6).strip() == b'0')
            live.guard_phone(self.profile, role, 60)
            require(not self.marker.with_suffix('.expired').exists())
            require(live.adb(self.profile, role, *query, timeout=6).strip() == pid)
            live.adb(self.profile, role, 'shell', 'am', 'force-stop', '--user', '0', live.APP, timeout=10)
            return 'still_running' if live.adb(self.profile, role, *query, timeout=6).strip() else 'stopped_late'
        except Exception:
            return 'unverified'

    def interrupted(self):
        # No app command or change of network state on this path. Only
        # capture what was already committed, even if a worker timed out.
        for role in live.LABELS:
            try:
                if self.space.stopped:
                    break
                if role in live.PHONES:
                    live.guard_phone(self.profile, role, 180)
                rows = live.events(self.profile, self.root, self.vm, (role,))[role]
                write_new(self.batch/(role+'-interrupted.json'), rows)
                self.failure_notes[role] = 'captured'
            except Exception:
                self.failure_notes[role] = 'unavailable'

    def reconcile(self):
        # Run after cleanup to include late responses. A report is never a
        # license to reissue an unconfirmed intent, even when the delta is 0.
        try:
            if (self.batch/'before.json').is_file() and local_reading(self.root)['margin_bytes'] > 64*2**20:
                audit = live.audit(self.root, self.batch/'interrupted-inventory.json',
                                   self.batch/'before.json', interim=True)
                self.failure_notes.update(aligned=audit['aligned'], added=len(audit['added']),
                    unresolved={k: len(v['unresolved']) for k, v in audit['replicas'].items()})
        except Exception:
            self.failure_notes['inventory'] = 'unavailable'
        return self.failure_notes

    def _start_watchdog(self, stack):
        token = uuid4().hex
        self.marker = self.root/('watch-'+token)
        self.end = time.monotonic() + BUDGET
        self.watcher = subprocess.Popen([sys.executable, '-B', str(Path(live.__file__).resolve()),
            self.root.name, '--watchdog', token, '--seconds', str(BUDGET)], creationflags=live.FLAGS,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic()+15
        while not self.marker.with_suffix('.ready').exists():
            if self.watcher.poll() is not None or time.monotonic() >= deadline:
                self._reap_watchdog()
                raise RuntimeError('missing watchdog')
            time.sleep(.1)
        stack.callback(self._close_phones)

    def launch(self, stack, binary, folder, table, prior):
        """Called only with an owned lock and unused private batch directory."""
        self.binary = binary
        self.vm = live.VM(self.profile, self.root.name)
        stack.callback(self.vm.close)
        live.require_idle_windows(self.root, self.vm)
        self.space = SpaceGuard(live, self.profile, self.root, self.batch, self.vm, True)
        self.space.check('preflight', seconds=RESERVE)
        stack.callback(self.space.check, 'finish', force=True)
        check = verify_deployment(self.vm, folder, table, self.manifest['windows_archive_sha256'])
        write_new(self.batch/'deployment.json', check)
        self.space.check('install', seconds=RESERVE)
        self.vm.bin = folder
        for leaf, src in [('config.json', self.root/'config.json'), ('fixture.json', self.root/'cluster/V-W.json')]:
            require(hashlib.sha256(self.vm.get('state/'+leaf)).hexdigest() == sha(src))
        for role in live.PHONES:
            self.require_idle_phone(role)
            live.check_bootstrap(self.profile, self.root, role)
            self.routes[role] = live.check_network(self.profile, role, RESERVE)
        require(len(set(self.routes.values())) == 2)
        live.assert_slot(RESERVE)
        live.require_fixture_lifetime(self.root, RESERVE)
        before = live.audit(self.root, self.batch/'before.json')
        require(archive.equal(archive.audit_inventory(before), prior))
        self.space.check('install', seconds=RESERVE)
        self.bridge = live.start_link(self.root, [live.VM_HOST, *self.routes.values()])
        stack.callback(live.stop_link, self.root, self.bridge)
        stack.callback(self._close_pc)
        self._launch_local()
        self.vm.start()
        live.wait_for_windows(self.root, self.vm, self.local)
        self.space.check('install')
        self.clocks['V-W'] = live.measure(self.profile, self.root, self.vm, 'V-W')
        self._start_watchdog(stack)
        self.guard(0)
        self.clocks.update(live.parallel(lambda r: live.measure(self.profile, self.root, self.vm, r),
                                         live.PHONES))
        write_new(self.batch/'clocks.json', self.clocks)
        live.parallel(self.require_idle_phone, live.PHONES)
        self.guard(0)
        self.phones_started = True
        live.parallel(lambda r: live.launch_phone(self.profile, r, self.batch), live.PHONES)
        self.guard(0)
        live.parallel(lambda r: live.open_chat(self.profile, self.root, r, self.clocks[r]['offset']), live.PHONES)
        self.guard(0)


def _dispatch_review(baseline, baseline_sha, revision):
    """Bind a reviewed controller-only change to the original tested client."""
    require(revision['passed'] is True and revision['prior'] == baseline_sha)
    require(revision['formal_case_passed'] is False)
    for group in ('shell', 'manifest', 'tools'):
        require(revision[group] == baseline[group])
    updated = revision['extra_tools']
    expected = {'scripts/stage1/mixed_' + k + '.py' for k in ('live', 'plan', 'session')}
    require({k for k, v in baseline['extra_tools'].items() if updated.get(k) != v} == expected)
    require(expected <= updated.keys())
    for name in ('live', 'plan', 'session', 'delivery', 'backlog', 'capture'):
        relative = 'scripts/stage1/mixed_' + name + '.py'
        require(updated[relative] == sha(lab.ROOT / relative))
    return revision


def candidate():
    base = lab.ROOT/'artifacts/acceptance'
    spec = base/'PARALLEL-20261222-PM/candidate-inbox9a-v2.json'
    deployment = read(base/'CLIENTS-20261222-DYNAMIC/v28-verified.json')
    original = base/'FOUR-20261222-PM/tool-review-post-CHECK87.json'
    pin = read(original)
    require(pin['passed'] is True and pin['manifest'] == sha(spec))
    review = base/'FOUR-20261222-PM/tool-review-post-CHECK89.json'
    if review.exists():
        update = read(review)
        require(update['passed'] is True and update['prior'] == sha(original))
        require(update['manifest'] == pin['manifest'] and update['shell'] == pin['shell'])
        require(update['tools'].keys() == pin['tools'].keys())
        require({k for k in pin['tools'] if pin['tools'][k] != update['tools'][k]}
                == {'acceptance_live_outage.py'})
        dispatch = base/'FOUR-20261222-PM/tool-review-dispatch.json'
        pin = _dispatch_review(update, sha(review), read(dispatch))
        require(pin['extra_tools']['scripts/stage1/mixed_session.py'] == sha(Path(__file__)))
    else:
        raise ValueError('missing reviewed controller baseline')
    require(all(sha(lab.ROOT/'scripts'/f) == v for f, v in pin['tools'].items()))
    manifest = read(spec)
    require(manifest['run'] == 'live09' and manifest['windows'] == 'windows-live-v28')
    for group, directory in [(manifest['files_sha256'], lab.ROOT/'apps/envelope_app'),
                             (manifest['lab_files_sha256'], lab.ROOT),
                             (deployment['compiled_input_hashes'], lab.ROOT)]:
        require(all(sha(directory/key) == value for key, value in group.items()))
    sources = sorted(p for tree in ('crates', 'apps/envelope-server') for p in (lab.ROOT/tree).rglob('*')
                     if p.is_file() and p.suffix in ('.rs', '.toml') and 'target' not in p.relative_to(lab.ROOT).parts)
    sources += [lab.ROOT/p for p in ('Cargo.toml', 'Cargo.lock', '.cargo/config.toml')]
    hashes = {f.relative_to(lab.ROOT).as_posix(): sha(f) for f in sources}
    require(hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
            == manifest['server_source_sha256'])
    # The candidate was written before installation. Its counts only describe
    # the subset hashed during packaging. Pin the full tree to the verified
    # archive and the actual readback at PREP09.
    prepared = read(base/'FOUR-20261222-PM/final-PREP09.json')
    require(prepared['apk_sha256'] == manifest['apk_sha256'])
    require(deployment['archive_sha256'] == manifest['windows_archive_sha256'])
    require(deployment['local_files_verified'] == deployment['vm_files_verified']
            == prepared['vm_and_local_verified'] > 0)
    return manifest, deployment['vm_archive'], prepared['vm_and_local_verified']


def _failure_record(exc, step, owner):
    record = dict(formal_case_passed=False, reconcile_before_retry=True, step=step,
                  **plan.failure_detail(exc))
    if owner is not None:
        record['observed'] = owner.reconcile()
        origin = record['observed'].get('plan_failure')
        if origin:
            record['phase'] = origin['phase']
    return record


def run(case, target, tag, check_file, *, execute=False):
    """Check-only mode never connects to a phone, VM, or new process."""
    samples = plan.ordered_samples(case, target, tag)
    require(target in live.PHONES)
    check_file = Path(check_file).resolve(strict=True)
    match = re.fullmatch(r'final-(CHECK[0-9]+)\.json', check_file.name)
    require(match and check_file.is_relative_to((lab.ROOT/'artifacts/acceptance').resolve()))
    started = datetime.now(lab.CHINA)
    if execute:
        live.assert_slot(RESERVE)
    with ExitStack() as lease:
        exclusive(lease)
        require(all(local_reading(p)['margin_bytes'] > 2**30 for p in (live.BASE, lab.ROOT)))
        manifest, package, expected_files = candidate()
        root = live.BASE/manifest['run']
        require(not any((r/('batch-'+tag)).exists() for r in live.BASE.glob('live*') if r.is_dir()))
        batch = root/('batch-'+tag)
        require(not (root/('sealed-'+batch.name)).exists())
        check = read(check_file)
        require(check['server_sha256'] == manifest['server_sha256'])
        prior = verified_inventory(root, root/('post-'+match[1]+'.json'), check)
        require((root/('batch-'+match[1])).is_dir())
        require(max(root.glob('batch-*'), key=lambda p: p.stat().st_mtime_ns).name == 'batch-'+match[1])
        binary, table = verify_local(root, manifest, package)
        require(len(table) == expected_files)
        result = dict(formal_case_passed=False, at=started.isoformat(), run=root.name, case=case, target=target,
                      planned=len(samples), prior_verified=len(prior), check_sha256=sha(check_file),
                      deployment_files=len(table), execute=execute,
                      window_available=all(lab.allowed(role, datetime.now(lab.CHINA), RESERVE) for role in live.PHONES))
        if not execute:
            return result
        live.assert_slot(RESERVE)
        live.require_fixture_lifetime(root, RESERVE)
        profile = read(lab.PROFILE)
        lab.probe_windows('U-W', profile)
        for role in live.PHONES:
            lab.check_shared(role, profile[role], profile)
        live.APP = live.LAB_PACKAGES[root.name]
        live.ACTIVITY = live.APP + '/com.iamlouis.envelope.MainActivity'
        batch.mkdir()
        owner = None
        step = 'prepare'
        try:
            write_new(batch/'plan.json', dict(samples=samples, build=binary.name, apk_sha256=manifest['apk_sha256'],
                      hashes={f.name: sha(f) for f in binary.glob('Envelope*.dll')}))
            owner = Session(profile, root, manifest, batch, target)
            with ExitStack() as stack:
                step = 'launch'
                owner.launch(stack, binary, Path(package).stem, table, prior)
                pins = {n: sha(batch/n) for n in ('plan.json', 'before.json')}
                step = 'driver'
                driver = PhoneRun(owner, batch, target, pins)
                try:
                    report = driver.run(case)
                except Exception:
                    step = 'driver-failure'
                    owner.interrupted()
                    raise
                step = 'timing'
                timing = read(batch/'automatic/timing.json')
                result.update(checked=report['newly_verified'], unresolved=report['pending_after'],
                              missing_visible=report['target_missing_visible'], hold_ms=report['controller_hold_ms'],
                              first_100_upper_ms=timing['first_100_last_upper_ms'],
                              last_upper_ms=timing['upper_ms']['max_ms'],
                              feedback_max_ms=max(r['feedback_mono_ms']-r['click_mono_ms']
                                                  for r in driver.command_log.values()))
                step = 'cleanup'
            step = 'summary'
            result.update(clients_closed=True, finished=datetime.now(lab.CHINA).isoformat())
            write_new(batch/'mixed-summary.json', result)
            return result
        except Exception as exc:
            record = _failure_record(exc, step, owner)
            write_new(batch/'mixed-failure.json', record)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', required=True, choices=('MD-15', 'MD-18'))
    parser.add_argument('--target', required=True, choices=live.PHONES)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--check', type=Path, required=True, help='Latest independently recorded final-CHECK file')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check-only', action='store_true')
    mode.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = run(args.case, args.target, args.tag, args.check, execute=args.execute)
        print(json.dumps(report))
        if args.execute and (report['feedback_max_ms'] > 100 or report['unresolved'] or
                             (args.case == 'MD-18' and report['first_100_upper_ms'] > 10000)):
            return 1
        return 0
    except Exception as exc:
        print('mixed session halted', plan.failure_detail(exc)['error'], file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
