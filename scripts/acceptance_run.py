"""One immutable engineering cycle. No UI, deployment, production or device actions.

Use --probe to add the guarded, read-only four-device preflight. Each repair
gets a new run ID, retaining failed tests, source snapshots and previous logs.
"""
import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import acceptance_live_space as space
import acceptance_cleanup as cleanup
import subprocess
import sys
import time

import acceptance_cases
from acceptance_evidence import read, sha, write_new
import acceptance_lab as lab
import acceptance_latency
import acceptance_source as source

ROOT = lab.ROOT
ARTIFACTS = ROOT / 'artifacts' / 'acceptance'
GROUPS = ('tools', 'server', 'windows', 'android', 'ha')


def stamp():
    return datetime.now(lab.CHINA).isoformat()


def verified_revocation(log, guard, prior):
    matches = re.findall(r'Multi-device runtime evidence: ([^\r\n]+)$', log, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError('missing or ambiguous revocation record')
    folder = Path(matches[0])
    path = folder / 'multi-device-verified.json'
    if (not folder.is_absolute() or folder.parent != guard or not folder.name.isdecimal()
            or folder.name in prior or path.resolve(strict=True) != path or path.stat().st_nlink != 1):
        raise ValueError('unexpected revocation evidence path')
    proof = read(path)
    required = ('independent_device_mailboxes', 'mailbox_without_route',
                'android_ack_preserves_windows_delivery', 'self_mirror_logical_id',
                'windows_sends_with_only_own_key', 'revocation_denied', 'revocation_replicated',
                'unknown_sender_is_explicitly_rejected', 'queued_revoked_sender_and_recipient_forbidden',
                'queued_active_sibling_replicated', 'route_certificate_bound',
                'route_refresh_after_roster_change')
    if (proof['app_device_acceptance'] is not False or type(proof['both_applied_head']) is not int
            or proof['both_applied_head'] <= 0 or not all(proof[k] is True for k in required)):
        raise ValueError('invalid revocation record')
    return proof


def run_step(out, name, command, cwd, env, timeout):
    # Commands are fixed below. Profiles, manifests, result files and logs
    # cannot supply executable paths, shell fragments or deployment arguments.
    log = out / (name + '.log')
    start = time.monotonic()
    result = dict(name=name, start=stamp(), log=log.name)
    if name == 'ha-runtime':
        guard = (Path(env['CARGO_TARGET_DIR']) / 'ha-runtime-test').resolve()
        prior = {p.name for p in guard.iterdir()} if guard.is_dir() else set()
    with log.open('xb') as stream:
        try:
            run = subprocess.run(command, cwd=cwd, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                                 stdout=stream, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            result.update(exit_code=run.returncode, status='passed' if not run.returncode else 'failed')
        except subprocess.TimeoutExpired:
            result.update(status='timeout')
        except OSError:
            result.update(status='blocked')
    result.update(elapsed_seconds=round(time.monotonic() - start, 3), sha256=sha(log))
    if name == 'ha-runtime' and result['status'] == 'passed':
        # Require real raw samples, not just an exit code (e.g. a test filter
        # that silently selected zero tests). Keep only public timings here.
        try:
            match = re.search(r'Loopback 100 verified messages .*?; (.+wake-latency\.json)$',
                              log.read_text(encoding='utf-8'), re.MULTILINE)
            if not match:
                raise ValueError('missing timing record')
            path = Path(match[1]).resolve(strict=True)
            guard = (Path(env['CARGO_TARGET_DIR']) / 'ha-runtime-test').resolve()
            if (path.parent.parent != guard or not path.parent.name.isdecimal()
                    or path.name != 'wake-latency.json'):
                raise ValueError('unexpected evidence path')
            evidence = read(path)
            if (len(evidence['samples']) != 100 or evidence['app_device_acceptance'] is not False
                    or evidence['scope'] != 'loopback_single_destination'):
                raise ValueError('incorrect timing record')
            proof = verified_revocation(log.read_text(encoding='utf-8'), guard, prior)
            target = out / 'multi-device-verified.json'
            write_new(target, proof)
            result['revocation_sha256'] = sha(target)
            write_new(out / 'wake-latency.json', evidence)
            result.update(loopback_p95_ms=evidence['p95_ms'], evidence_sha256=sha(out / 'wake-latency.json'))
            # Only the newly observed, successfully verified HA run is eligible.
            result['cleanup'] = cleanup.attempt(lambda: cleanup.engineering_relay(path.parent, prior))
        except (OSError, KeyError, TypeError, ValueError):
            result.update(status='blocked', reason='missing_or_invalid_loopback_evidence')
    write_new(out / (name + '.json'), result)
    print(name, result['status'], flush=True)
    return result


def commands(cache, groups):
    env = os.environ.copy()
    # The paired test receives a fresh per-run path from its own launcher.
    env.pop('ENVELOPE_READ_INTEROP', None)
    env.update(CI='true', PYTHONDONTWRITEBYTECODE='1', DOTNET_CLI_TELEMETRY_OPTOUT='1',
               DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE='1', FLUTTER_SUPPRESS_ANALYTICS='true',
               CARGO_TARGET_DIR=str(cache / 'cargo'), CARGO_PROFILE_RELEASE_OPT_LEVEL='2',
               CARGO_PROFILE_TEST_DEBUG='0', CARGO_PROFILE_DEV_DEBUG='0', CARGO_BUILD_JOBS='4')
    if os.name == 'nt':
        env['TEMP'] = env['TMP'] = str(Path(env['LOCALAPPDATA']) / 'Temp')
    for var, location in [('PROTOC','protoc/bin/protoc.exe'),
                          ('ETCD_BIN','etcd-v3.6.14-windows-amd64/etcd.exe')]:
        if var not in env:
            env[var] = str(ROOT / 'target/tools' / location)
    cargo = ['-p', 'envelope-server', '--locked', '--offline']
    if 'windows' in groups or 'android' in groups:
        # Keep the archived device candidate intact. Both host clients must
        # use the verifier built with this cycle's Rust sources and lockfile.
        yield 'client-ffi', ['cargo', 'build', '--release', '--offline', '--locked',
                             '-p', 'envelope-ffi'], ROOT, env.copy(), 1200
        dll = Path(env['CARGO_TARGET_DIR']) / 'release/envelope_ffi.dll'
        env['ENVELOPE_FFI_PATH'] = env['ENVELOPE_HA_FFI_LIBRARY'] = str(dll)
    if 'tools' in groups:
        yield 'offline-tools', [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests',
                                '-p', 'test_acceptance*.py', '-v'], ROOT, env, 180
        yield 'parity', ['pwsh', '-NoProfile', '-NonInteractive', '-File',
                         str(ROOT / 'scripts/verify-client-parity.ps1')], ROOT, env, 120
    if 'server' in groups:
        yield 'server-lint', ['cargo', 'clippy', *cargo, '--all-targets', '--', '-D', 'warnings'], ROOT, env, 1800
        # Mailbox replay and index binding have regressions in both targets.
        yield 'server-unit', ['cargo', 'test', *cargo, '--lib', '--bin', 'envelope-server',
                              '--no-fail-fast', '--', '--test-threads=1'], ROOT, env, 1800
    if 'windows' in groups:
        win = ROOT / 'apps/envelope_windows'
        build = cache / 'windows'
        yield 'windows-build', ['dotnet', 'build', 'Envelope.Windows.sln', '-c', 'Release',
            '--artifacts-path', str(build), '-warnaserror', '-p:NuGetAudit=false',
            '--ignore-failed-sources', '-v:minimal'], win, env, 900
        console = build / 'bin/Envelope.Windows.Tests/release/Envelope.Windows.Tests.dll'
        yield 'windows-tests', ['dotnet', str(console)], win, env, 300
    if 'android' in groups:
        app = ROOT / 'apps/envelope_app'
        flutter = ROOT / '.build/toolchains/flutter'
        mobile = dict(env, FLUTTER_ROOT=str(flutter))
        if os.name == 'nt':
            # os.environ normalizes Windows keys to uppercase. Its copy is a
            # case-sensitive dict, including inside nested acceptance runs.
            system = Path(env['SYSTEMROOT'])
            programs = Path(env['PROGRAMFILES'])
            mobile['PATH'] = os.pathsep.join(map(str, [system / 'System32', system,
                programs / 'Git/cmd', programs / 'PowerShell/7',
                flutter / 'bin/cache/dart-sdk/bin']))
        cli = [str(flutter / 'bin/flutter.bat'), '--no-version-check']
        if 'windows' in groups:
            yield 'read-interop', [sys.executable, '-B', '-I', '-S',
                str(ROOT / 'scripts/acceptance_read_interop.py'), '--console', str(console),
                '--app', str(app)], ROOT, dict(env, FLUTTER_ROOT=str(flutter)), 160
        yield 'flutter-analysis', [*cli, 'analyze', '--no-pub'], app, mobile, 600
        yield 'flutter-test', [*cli, 'test', '--no-pub', '--reporter', 'expanded', '--concurrency=3'], app, mobile, 900
    if 'ha' in groups:
        # The isolated fixture must never inherit a proxy or a cluster override.
        env = {k: v for k, v in env.items() if not k.upper().endswith('PROXY')
               and (not k.upper().startswith('ETCD_') or k.upper() == 'ETCD_BIN')}
        env['NO_PROXY'] = '*'
        if not Path(env['ETCD_BIN']).is_file():
            raise ValueError('isolated HA needs ETCD_BIN')
        # The harness binds ephemeral 127.0.0.1 endpoints and owns its processes.
        yield 'ha-runtime', ['cargo', 'test', *cargo, '--release', '--test', 'ha_runtime',
                             '--', '--ignored', '--nocapture', '--test-threads=1'], ROOT, env, 2400


def check_build_space(cache, result, stage):
    locations = dict(workspace=ROOT, artifacts=ARTIFACTS, cache=cache if cache.exists() else cache.parent)
    if os.name == 'nt':
        locations['system'] = Path(os.environ['SYSTEMROOT'])
    volumes = {}
    for role, folder in locations.items():
        try:
            volumes[role] = space.local_reading(folder)
        except (OSError, ValueError):
            volumes[role] = dict(status='unknown')
    result.setdefault('space', []).append(dict(stage=stage, checked=stamp(), volumes=volumes))
    if any(v['status'] != 'ok' for v in volumes.values()):
        raise ValueError('insufficient or unknown space for acceptance build')


def cycle(args):
    out = ARTIFACTS / args.run_id
    out.mkdir(parents=True, exist_ok=False)
    groups = args.group or list(GROUPS)
    result = dict(run_id=args.run_id, started=stamp(), groups=groups, steps=[],
                  formal_case_passed=False, device_tests_performed=False)
    code = 2
    try:
        cache = Path(os.environ.get('LOCALAPPDATA', str(ROOT / 'target'))) / 'EnvelopeAcceptance'
        check_build_space(cache, result, 'preflight')
        if args.previous:
            prior = ARTIFACTS / args.previous / 'cycle.json'
            if read(prior)['run_id'] != args.previous:
                raise ValueError('wrong predecessor')
            result.update(previous=args.previous, previous_sha256=sha(prior))
        manifest = source.create(ROOT, out / 'source', args.run_id)
        result['source_sha256'] = manifest['archive_sha256']
        latency = acceptance_latency.make_plan(args.run_id, stage1=args.stage1)
        write_new(out / 'latency-plan.json', latency)
        if args.stage1:
            result.update(latency_stage=1, deferred_networks=latency['deferred_networks'])
        # A source digest alone cannot identify an actual release package.
        write_new(out / 'cases.json', acceptance_cases.make_plan(None, None))
        if args.probe:
            profile = read(args.profile)
            report = lab.probe(profile)
            # A short ADB maintenance pass can coincide with a preflight. Let
            # it finish first. Never retry across a protected time window.
            for attempt in range(2):
                if not any(d.get('reason') == 'device_busy_or_lock_unavailable'
                           for d in report['devices'].values()):
                    break
                write_new(out / f'preflight-busy-{attempt+1}.json', report)
                time.sleep(5)
                report = lab.probe(profile)
            write_new(out / 'preflight.json', report)
            result['all_reachable'] = report['all_reachable']
        if not args.plan_only:
            cache.mkdir(parents=True, exist_ok=True)
            dll = cache / 'cargo/release/envelope_ffi.dll'
            for step in commands(cache, groups):
                if 'ffi_sha256' in result and sha(dll) != result['ffi_sha256']:
                    raise ValueError('FFI changed before ' + step[0])
                check_build_space(cache, result, step[0])
                record = run_step(out, *step)
                result['steps'].append(record)
                check_build_space(cache, result, 'after-'+step[0])
                if record['status'] != 'passed':
                    result['repair_required'] = record['name']
                    break
                if step[0] == 'client-ffi':
                    if not dll.is_file() or dll.resolve(strict=True) != dll:
                        raise ValueError('missing or redirected FFI DLL')
                    result['ffi_sha256'] = sha(dll)
            if 'ffi_sha256' in result and sha(dll) != result['ffi_sha256']:
                raise ValueError('FFI changed during the run')
        # Detect modified, added or removed Git-visible inputs during the run.
        names = set(source.git(ROOT, 'ls-files', '-c', '-o', '--exclude-standard', '-z').decode().split('\0')) - {''}
        expected = set(manifest['files'])
        if (names != expected | set(manifest['deleted_source_paths']) or
                any((ROOT / f).exists() for f in manifest['deleted_source_paths']) or
                any(sha(ROOT / f) != manifest['files'][f]['sha256'] for f in expected)):
            raise ValueError('source changed during the run')
        result['status'] = ('failed' if 'repair_required' in result else
                            'blocked' if not result.get('all_reachable', True) else
                            'planned' if args.plan_only else 'selected_checks_passed')
        code = 0 if result['status'] in ('planned', 'selected_checks_passed') else 1
    except (OSError, ValueError, subprocess.SubprocessError, KeyError) as error:
        result['status'] = 'blocked'
        result['error'] = str(error) if type(error) is ValueError else type(error).__name__
    finally:
        result['ended'] = stamp()
        write_new(out / 'cycle.json', result)
        print(out / 'cycle.json', result.get('status'), flush=True)
    return code


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--run-id', required=True)
    cli.add_argument('--previous', help='preserve the prior cycle and link its SHA-256')
    cli.add_argument('--plan-only', action='store_true')
    cli.add_argument('--stage1', action='store_true', help='plan N1 and N3 latency, retain full release catalog')
    cli.add_argument('--group', action='append', choices=GROUPS)
    cli.add_argument('--probe', action='store_true', help='read-only shared lab preflight')
    cli.add_argument('--profile', type=Path, default=lab.PROFILE)
    args = cli.parse_args()
    for label in (args.run_id, args.previous):
        if label is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', label):
            cli.error('invalid run id')
    try:
        return cycle(args)
    except FileExistsError:
        cli.error('each run needs a new id')


if __name__ == '__main__':
    sys.exit(main())
