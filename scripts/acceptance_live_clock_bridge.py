"""One USB handshake per Android application clock reading. No send interface."""
from concurrent.futures import ThreadPoolExecutor
import re
import subprocess
import uuid

if __package__:
    from . import acceptance_live_monotonic as timeline
    from .acceptance_evidence import loads
else:
    import acceptance_live_monotonic as timeline
    from acceptance_evidence import loads


def _script(ident):
    if not re.fullmatch('t[0-9a-f]{32}', ident):
        raise ValueError('invalid clock id')
    # The phone receives only a one-shot trigger on stdin. No command file
    # exists until the controller has received READY and started the timer.
    # Preserve stale files for reconciliation, even on publication failure.
    return r'''
set -C
cd files/lab || exit 1
idle() {
    test -f bootstrap.json && test ! -L bootstrap.json || return 1
    for file in cmd.tmp cmd.json processing.json ID.json.tmp; do
        test ! -e "$file" && test ! -L "$file" || return 1
    done
}
idle && test ! -e ID.json && test ! -L ID.json || exit 1
echo READY-ID
read -r -t 5 token && test "$token" = "GO-ID" || exit 1
idle && test ! -e ID.json && test ! -L ID.json || exit 1
printf "{\"id\":\"ID\",\"op\":\"clock\"}" >cmd.tmp || exit 1
mv -n cmd.tmp cmd.json && test ! -e cmd.tmp || exit 1
n=0
while [ "$n" -lt 150 ]; do
    if test -f ID.json; then
        idle && test ! -L ID.json && cat ID.json && echo || exit 1
        exit 0
    fi
    sleep 0.01 || exit 1
    n=$((n+1))
done
exit 1
'''.replace('ID', ident)


def phone_probe(live, profile, device):
    """Measure an actual clock response, keeping adb setup outside the RTT."""
    if (device not in live.PHONES or device not in ('U-A', 'V-A')
            or not re.fullmatch('[A-Za-z0-9_-]{6,64}', profile[device])
            or live.APP not in live.LAB_PACKAGES.values()
            or not re.fullmatch(r'com\.iamlouis\.envelope\.lab[0-9]*', live.APP)):
        raise ValueError('not an isolated Android device')
    ident = 't' + uuid.uuid4().hex
    shell = f"run-as {live.APP} sh -c '{_script(ident)}'"
    live.guard_phone(profile, device, 150)
    live.check_phone(profile, device, 130)
    with ThreadPoolExecutor(max_workers=1) as reader, subprocess.Popen(
            ['adb', '-s', profile[device], 'shell', '-T', shell],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=live.FLAGS) as child:
        def line():
            raw = reader.submit(child.stdout.readline, 4097).result(timeout=5)
            if len(raw) > 4096 or not raw.endswith(b'\n'):
                raise RuntimeError('incomplete clock response')
            return raw

        def sample():
            child.stdin.write(f'GO-{ident}\n'.encode('ascii'))
            child.stdin.flush()
            result = loads(line())
            if (not isinstance(result, dict) or result.get('id') != ident
                    or result.get('ok') is not True or result.get('active') is not True
                    or result.get('chat_open') is not True or result.get('tls') != 'pinned'
                    or result.get('transport_host') != live.HOST):
                raise RuntimeError('unverified phone clock response')
            return result

        try:
            # Both USB devices emit CRLF with the Windows adb client.
            if line() not in (f'READY-{ident}\n'.encode('ascii'), f'READY-{ident}\r\n'.encode('ascii')):
                raise RuntimeError('invalid clock handshake')
            live.check_phone(profile, device, 130)
            clock = timeline.probe(sample)
            if child.wait(timeout=3) != 0 or child.stdout.read(1):
                raise RuntimeError('unclean clock bridge exit')
            return clock
        finally:
            # A timeout may leave a blocked reader. Reap our local adb child
            # before joining that thread. Never restart adb or replay a probe.
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
