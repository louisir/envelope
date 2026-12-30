"""Run a stage-one batch and automatically reclaim verified copies after success.

python -B scripts/acceptance_batch.py confirmed_streams.py WORK OUT W normal --vm NUMBER
The remaining arguments belong to the original runner. Queue admission is external.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if __package__:
    from . import acceptance_cleanup as clean, acceptance_carriers as carriers
    from . import acceptance_live as live, acceptance_live_space as space
else:
    import acceptance_cleanup as clean
    import acceptance_carriers as carriers
    import acceptance_live as live
    import acceptance_live_space as space

STAGE = clean.ROOT/'tests/stage1_windows'
STREAMS = {'stream/streams.py', 'confirmed_streams.py'}
RUNNERS = STREAMS | {
    'net01/four.py', 'groups/groups.py', 'sync/sync.py', 'backlog/backlog.py',
    'files/files.py', 'files/backup.py', 'history/history.py', 'history/account_groups.py',
    'security/security.py', 'automatic/auto.py', 'introductions/introductions.py',
}
BATCH = r'batch-[0-9a-f]{32}'


def controller(name):
    name = name.replace('\\', '/').removeprefix('tests/stage1_windows/')
    # D7 uses one controller per scenario. Exclude preparation and offline readers.
    clean.need(name in RUNNERS or (
        re.fullmatch(r'finish/[a-z][a-z0-9_]*\.py', name)
        and not re.search(r'prepare|review|ledger|recheck|rollup|local_|session_|marker_', name)),
        'unknown_controller')
    return clean.plain(STAGE/name)


def capture(work, out):
    clean.need(work.parent == Path(os.environ['LOCALAPPDATA'])/'Temp'
               and re.fullmatch(r'Envelope-D[1-7]-[a-zA-Z0-9_-]+', work.name),
               'work_scope')
    clean.plain(work, True)
    clean.need(out.is_relative_to(clean.OUTPUT) and out != clean.OUTPUT and
               out.resolve() == out and not os.path.lexists(out), 'fresh_output')
    return {p.name for p in work.iterdir() if re.fullmatch(BATCH, p.name)}


def new_folder(work, prior):
    found = [p for p in work.iterdir() if re.fullmatch(BATCH, p.name) and p.name not in prior]
    clean.need(len(found) == 1, 'ambiguous_batch')
    return clean.plain(found[0], True)


def relay(out):
    guard = clean.plain(out/'private/ha-runtime-test', True)
    runs = list(guard.iterdir())
    clean.need(len(runs) == 1, 'ambiguous_relay')
    return clean.compress_relay(runs[0])


def finish(work, out, prior, number, stream, first_ticket):
    with clean.exclusive():
        candidate = clean.successful(out, number)
        folder = new_folder(work, prior)
        results = {}
        if number:
            profile = live.lab.read(live.lab.PROFILE)
            if stream:
                # Bind to the actual U-W store, not just a matching directory name.
                routes = carriers.stream_plan(out, folder)
                apk = candidate['frozen']['apk']
                old = live.APP
                try:
                    live.APP = carriers.APP
                    for role in carriers.PHONES:
                        results[role] = clean.attempt(lambda: carriers.phone_copy(
                            live, space, profile, role, routes[role], out, apk, first_ticket))
                finally:
                    live.APP = old
                results['transport'] = clean.attempt(lambda: carriers.local_transport(routes))
            else:
                for role in carriers.PHONES:
                    results[role] = dict(status='not_applicable', reason='no_staged_stream')
            results['V-W'] = clean.attempt(lambda: clean.vm_copies(
                live, space, profile, number, out, work, candidate))
        results['U-W'] = clean.attempt(lambda: clean.local_copies(work, folder, candidate))
        results['relay'] = clean.attempt(lambda: relay(out))
        return dict(actions=results)


def launch(runner, work, out, args):
    stream = runner.relative_to(STAGE).as_posix() in STREAMS
    flag = '--vm-run' if runner.name == 'four.py' else '--vm'
    number = int(args[args.index(flag)+1]) if flag in args else None
    clean.need(number is None or number > 0, 'vm_id')
    clean.need(not any(a.startswith('--vm') and a != flag for a in args)
               and args.count(flag) <= 1, 'ambiguous_vm')
    prior = capture(work, out)
    hashes = {p.name: clean.sha(p) for p in
              [Path(__file__), Path(clean.__file__), Path(carriers.__file__)]}
    first = None
    if stream and number and '--probe' not in args:
        first = clean.attempt(lambda: dict(ticket=carriers.ticket())).get('ticket')
    code = subprocess.run([sys.executable, '-B', str(runner), str(work), str(out), *args],
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).returncode
    # retired.json is also written from finally on failure. A zero exit and the
    # actual relay audit are both required. No post-processing on a failed run.
    if code or '--probe' in args:
        return code
    report = clean.attempt(lambda: finish(work, out, prior, number, stream, first))
    if any(a['status'] == 'skipped' or a.get('skipped') for a in report.get('actions', {}).values()):
        report['status'] = 'partial'
    report.update(scripts=hashes, finished_ns=time.time_ns())
    try:
        clean.write_new(clean.plain(out, True)/'cleanup.json', report)
    except Exception:
        print('cleanup: report unavailable', file=sys.stderr)
    for role, action in report.get('actions', {'batch': report}).items():
        print('cleanup', role, action['status'], action.get('reason', ''), flush=True)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runner', help='relative to tests/stage1_windows')
    parser.add_argument('work', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('args', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    return launch(controller(args.runner), args.work.absolute(), args.out.absolute(), args.args)


if __name__ == '__main__':
    sys.exit(main())
