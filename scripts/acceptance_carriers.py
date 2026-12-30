"""Retire only verified USB transport copies in a completed D5 stream test."""
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from .acceptance_cleanup import HEX, STORE, checked, need, plain, read, remove_copies
else:
    from acceptance_cleanup import HEX, STORE, checked, need, plain, read, remove_copies

APP = 'com.iamlouis.envelope.fil05'
PHONES = ('U-A', 'V-A')
QUEUE = Path(r'D:\local-pc\moto-queue\moto.py')


def ticket():
    status = json.loads(subprocess.check_output(
        [sys.executable, '-B', str(QUEUE), 'status'], timeout=8,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))
    active = [r for r in status['queue'] if r['phase'] == 'active']
    need(len(active) == 1 and active[0]['role'] == 'envelope' and
         status['local_gate'] == 'clear' and type(active[0]['ticket']) is int, 'queue_unavailable')
    return active[0]['ticket']


def stream_plan(out, folder):
    devices = read(plain(out/'devices.json'))
    stores = devices['stores']
    need(devices['real'] is True and set(stores) == {'U-W', 'V-W', *PHONES} and
         len(set(stores.values())) == 4 and all(re.fullmatch(STORE, x) for x in stores.values()),
         'store_binding')
    host = plain(folder/stores['U-W'], True)
    routes = {}
    for sender in ('U-W', *PHONES):
        path = out / (sender + '-stream.json')
        if not path.exists():
            continue
        pair = read(plain(path))
        seal, opened = pair['seal'], pair['opened']
        n = pair['mib']
        need(pair['sender'] == sender and type(n) is int and n in (64, 256, 1024) and
             all(seal[k] == opened[k] for k in ('id', 'bytes', 'wireBytes', 'contentSha', 'wireSha'))
             and seal['id'] and seal['bytes'] == n*1024**2 and
             seal['bytes'] < seal['wireBytes'] < 3*seal['bytes'] and
             all(re.fullmatch(HEX, seal[k]) for k in ('contentSha', 'wireSha')), 'stream_mismatch')
        if sender == 'U-W':
            phone = pair['target']
            leaf = f'incoming-{n}.envelope'
            # Keep the original sealed envelope referenced by the sender's store.
            sealed = plain(host/'profile/Downloads/Envelope/sealed', True)
            originals = [p for p in sealed.glob('envelope-*.envelope')
                         if p.stat().st_size == seal['wireBytes']]
            need(len(originals) == 1, 'ambiguous_original')
            keep, digest, length = originals[0], seal['wireSha'], seal['wireBytes']
            copy = checked(host/f'outgoing-{n}.envelope', digest, length)
        else:
            need(pair['target'] == 'U-W', 'unexpected_route')
            phone = sender
            leaf = f'sample-{n}.bin'
            # The original on the phone is synthetic input, not its linked sealed output.
            keep = host/'profile/Downloads/Envelope/received'/leaf
            digest, length = seal['contentSha'], seal['bytes']
            copy = checked(host/f'incoming-{n}.envelope', seal['wireSha'], seal['wireBytes'])
        need(phone in PHONES and phone not in routes, 'unexpected_phone')
        checked(keep, digest, length)
        routes[phone] = dict(store=stores[phone], leaf=leaf, digest=digest, length=length,
                             retained=keep, copy=copy, mib=n)
    need(set(routes) == set(PHONES) and len({r['mib'] for r in routes.values()}) == 1,
         'incomplete_stream')
    return routes


def local_transport(routes):
    # Incoming USB media is the only local sealed copy from Android; keep it.
    upload, = [r for r in routes.values() if r['leaf'].startswith('incoming-')]
    checked(upload['retained'], upload['digest'], upload['length'])
    return remove_copies([checked(upload['copy'], upload['digest'], upload['length'])])


def sessions(out, role):
    result = []
    pending = set()
    with plain(out/'trace.jsonl').open(encoding='utf8') as trace:
        for line in trace:
            event = json.loads(line)
            data = event['data']
            if data.get('device') == role and 'session' in data:
                need(re.fullmatch(STORE, data['session']) and event['role'] not in pending,
                     'session_binding')
                pending.add(event['role'])
                result.append(data['session'])
            elif event['role'] in pending and 'exit' in data:
                need(data['exit'] == 0 and data['completed'] is True, 'worker_failed')
                pending.remove(event['role'])
    need(not pending and 0 < len(result) <= 40 and len(set(result)) == len(result),
         'unconfirmed_sessions')
    return result


def phone_command(route, ids):
    store, leaf, digest = route['store'], route['leaf'], route['digest']
    need(re.fullmatch(STORE, store) and re.fullmatch(HEX, digest) and
         re.fullmatch(r'(?:sample-(?:64|256|1024)\.bin|incoming-(?:64|256|1024)\.envelope)', leaf)
         and ids and all(re.fullmatch(STORE, i) for i in ids), 'unsafe_input')
    n = int(leaf.split('-')[1].split('.')[0])
    length = route['length']
    need(type(length) is int and (length == n*1024**2 if leaf.startswith('sample-')
                                  else n*1024**2 < length < 3*n*1024**2), 'length')
    # All variables below are fixed literals, integers or validated lowercase hex.
    # Never traverse a device-provided path or remove session inputs/events/used commands.
    return f"""set -e
test ! -L files && test -d files || exit 1
cd files
test ! -e next && test ! -L next || exit 1
for d in {' '.join(ids)}; do
  test -d "$d" && test ! -L "$d" && test -f "$d/events" || exit 1
  for c in "$d"/cmd*; do
    case "$c" in *.used) continue;; esac
    test ! -e "$c" && test ! -L "$c" || exit 1
  done
done
test ! -L {store}.data && test -d {store}.data || exit 1
cd {store}.data
test -f {leaf} && test ! -L {leaf} || exit 1
test "$(stat -c %h {leaf})" = 1
test "$(wc -c < {leaf})" -eq {length}
hash=$(sha256sum {leaf})
test "${{hash%% *}}" = "{digest}"
test ! -e ../next && test ! -L ../next || exit 1
rm {leaf}
test ! -e {leaf}
echo verified"""


def phone_copy(live, space, profile, role, route, out, apk, initial_ticket):
    need(role in PHONES and live.APP == APP and re.fullmatch(HEX, apk), 'wrong_package')
    need(initial_ticket and ticket() == initial_ticket, 'ticket_changed')
    checked(route['retained'], route['digest'], route['length'])
    command = phone_command(route, sessions(out, role))
    live.assert_slot(210)
    live.guard_phone(profile, role, 210)

    def shell(cmd):
        return live.adb(profile, role, 'shell', cmd, timeout=12)

    apk_path = shell('pm path ' + APP).decode('ascii').strip()
    need(re.fullmatch(r'package:/data/app/[a-zA-Z0-9_=~./+-]+/base.apk', apk_path)
         and '..' not in apk_path and APP in apk_path, 'apk_path')
    need(shell('sha256sum ' + apk_path[8:]).decode('ascii').split()[0] == apk, 'apk_changed')
    before = space.phone_reading(shell('df -k /data'), role)
    need(ticket() == initial_ticket, 'ticket_changed')
    live.guard_phone(profile, role, 180)
    need(not shell('pidof ' + APP + ' || true').strip(), 'phone_busy')
    processes = shell('ps -A -o NAME').decode('utf8').splitlines()
    need(len(processes) > 1 and processes[0].strip() == 'NAME' and
         not any(name.strip().split(':')[0] == APP for name in processes), 'phone_busy')
    result = live.private(profile, role, command, timeout=150)
    need(result.strip() == b'verified', 'unconfirmed_device')
    after = space.phone_reading(shell('df -k /data'), role)
    return dict(files=1, logical_bytes=route['length'], before=before['free_bytes'],
                after=after['free_bytes'])
