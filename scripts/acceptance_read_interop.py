"""Exchange encrypted messages between isolated Flutter and .NET test hosts."""
import argparse
from contextlib import contextmanager
import json
import time
import os
from pathlib import Path
import subprocess
import sys
import tempfile


@contextmanager
def private_relay(binary, folder, env, flags, evidence):
    """Own only a fresh, exact loopback test. Let the Rust guard reap etcd."""
    env.pop('ENVELOPE_TCP_INTEROP', None)
    if not binary:
        yield
        return
    binary = binary.resolve(strict=True)
    if not (binary.name.startswith('ha_runtime-') and binary.parent.name == 'deps'
            and binary.parent.parent.name in ('debug', 'release')):
        raise ValueError('unexpected HA test executable')
    root = Path(folder)
    for key in list(env):
        if key.upper().endswith('PROXY'):
            env.pop(key)
    env.update(ENVELOPE_TCP_INTEROP=folder, NO_PROXY='127.0.0.1,localhost,::1')
    private = {k: v for k, v in env.items() if not k.upper().startswith('ETCD_')
               and not k.upper().endswith('PROXY')}
    target = root.with_name('private-ha-' + root.name)
    target.mkdir(exist_ok=False)
    private.update(ETCD_BIN=str(Path(env['ETCD_BIN']).resolve(strict=True)), NO_PROXY='*',
                   CARGO_TARGET_DIR=str(target))
    start = time.monotonic()
    with subprocess.Popen([str(binary), 'tcp_interop::host', '--exact', '--ignored',
                           '--nocapture', '--test-threads=1'], cwd=folder, env=private,
                          creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as relay:
        try:
            while not (root/'relay.json').is_file():
                if relay.poll() is not None or time.monotonic() - start > 42:
                    raise RuntimeError('private relay failed to start')
                time.sleep(.1)
            yield
        finally:
            if not (root/'stop.json').exists() and relay.poll() is None:
                # A non-empty cluster fails this cleanup probe deliberately.
                draft = root/'abort.partial'
                draft.write_text('{"ids":[]}', encoding='ascii')
                draft.rename(root/'stop.json')
            output = relay.communicate(timeout=170)[0].decode('utf8', 'replace')
            print(output.replace(folder, '[fixture]'), flush=True)
            if relay.returncode or '1 passed; 0 failed;' not in output:
                raise RuntimeError('private relay audit failed')
    read = lambda name: json.loads((root/name).read_text(encoding='utf8'))
    proof = read('relay-done.json')
    if not proof.get('ids'):
        raise RuntimeError('private interop stopped before a confirmed mailbox delivery')
    forward = [read(f'plan{i}.json') for i in range(2)]
    reverse = []
    for i in range(2):
        plan = read(f'reverse-plan{i}.json')
        if (read(f'reverse-done{i}.json')['id'] != plan['id']
                or plan['id'] != plan['binding']['envelope_id']
                or plan['sha256'] != plan['binding']['envelope_sha256']):
            raise ValueError('reverse interop identity mismatch')
        reverse.append(dict(logical=plan['logical'], binding=plan['binding'], mirror_id=plan['mirror']['id']))
    plans = forward + reverse
    ids = [row['binding']['envelope_id'] for row in plans]
    logical = [row['logical'] for row in plans]
    mirrors = [row['mirror_id'] for row in plans]
    sender, target = forward[0]['binding']['sender_key_id'], forward[0]['binding']['recipient_key_id']
    routes = [(row['binding']['sender_key_id'], row['binding']['recipient_key_id']) for row in plans]
    if (proof.get('verified') is not True or proof['ids'] != ids[1::2] or proof['head'] <= 0
            or type(proof.get('result_guards_verified')) is not int or proof['result_guards_verified'] != 2
            or sender == target or routes != [(sender, target)] * 2 + [(target, sender)] * 2
            or any(read(prefix+stage+'.json')['id'] != expected
                   for prefix, expected in zip(('', 'reverse-'), ids[1::2])
                   for stage in ('lost', 'stored', 'recovered'))
            or len(set(logical)) != 4 or len(set(ids + mirrors)) != 8
            or not all(isinstance(item, str) and item for item in logical + ids + mirrors)):
        raise ValueError('incorrect interop identity chain')
    if evidence:
        # Never export pairing data, keys, HTTP credentials or chat ciphertext.
        with evidence.open('x', encoding='utf8') as log:
            json.dump(dict(replica=proof, forward=forward, reverse=reverse,
                actual_devices=False, formal_case_passed=False), log, indent=2)


def main():
    sys.stdout.reconfigure(encoding='utf8', errors='replace')
    sys.stderr.reconfigure(encoding='utf8', errors='replace')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--console', type=Path, required=True)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--relay', type=Path)
    parser.add_argument('--evidence', type=Path)
    args = parser.parse_args()
    if args.evidence and (not args.relay or args.evidence.exists()):
        parser.error('a fresh evidence destination and private relay are required')
    flutter = Path(os.environ['FLUTTER_ROOT']).resolve(strict=True)
    sdk = flutter / 'bin/cache'
    dll = Path(os.environ['ENVELOPE_FFI_PATH']).resolve(strict=True)
    if dll != Path(os.environ['ENVELOPE_HA_FFI_LIBRARY']).resolve(strict=True):
        raise ValueError('both clients must load the same native build')
    flags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0) |
             getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0))
    with tempfile.TemporaryDirectory(prefix='read-interop-') as folder:
        env = dict(os.environ, ENVELOPE_READ_INTEROP=folder, DART_SUPPRESS_ANALYTICS='true',
                   DOTNET_DISABLE_GUI_ERRORS='1')
        windows = ['dotnet', str(args.console.resolve(strict=True)), '--verify-read-interop']
        android = [str(sdk / 'dart-sdk/bin/dart.exe'), str(sdk / 'flutter_tools.snapshot'),
                   '--no-version-check', 'test', '--no-pub', '--reporter', 'expanded', '-j', '1',
                   'test/android_multi_device_native_test.dart', '--plain-name',
                   'paired Windows encrypted read interop']
        with private_relay(args.relay, folder, env, flags, args.evidence), subprocess.Popen(
                windows, env=env, creationflags=flags, cwd=folder,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as host:
            collected = False
            try:
                mobile = subprocess.run(android, env=env, creationflags=flags, cwd=args.app,
                                        capture_output=True, timeout=110)
                output = (mobile.stdout + mobile.stderr).decode('utf8', 'replace')
                print(output, flush=True)
                if mobile.returncode or '+1: All tests passed!' not in output:
                    return 1
                data, _ = host.communicate(timeout=15)
                collected = True
                log = data.decode('utf8', 'replace')
                print(log, flush=True)
                return int(host.returncode != 0 or '[PASS] Dart to Windows:' not in log
                           or '[PASS] Windows to Dart:' not in log
                           or bool(args.relay and ('[PASS] TCP both directions' not in log
                               or '[PASS] Flutter TCP' not in output)))
            finally:
                if host.poll() is None:
                    try:
                        host.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        host.kill()
                if not collected:
                    remainder, _ = host.communicate()
                    if host.returncode and remainder:
                        print(remainder.decode('utf8', 'replace'), file=sys.stderr)


if __name__ == '__main__':
    sys.exit(main())
