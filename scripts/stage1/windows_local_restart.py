"""Local transport for windows_restart.capture, inside an existing reserved session.

No CLI or deployment. The session retains the process handle and must clean up on
all exits. The observer DLL digest comes from a separate verified build, never
from the target machine, batch, or a version number. The v28 lab cannot use it.
"""
from pathlib import Path
import re
import time

import psutil

from .. import acceptance_live as live, acceptance_live_archive as archive
from ..acceptance_evidence import read, sha
from ..acceptance_live_stalls import require
from . import mixed_plan as plan


_DLL = 'Envelope.Windows.Acceptance.dll'
_OLD_V28 = 'ae8a07352ec83f52b0ad7def55076b7e96502adf23688cbfc130f9faf1e28754'


class LocalRestart:
    monotonic_ns = staticmethod(time.monotonic_ns)
    sleep = staticmethod(time.sleep)

    def __init__(self, owner, previous, *, observer_sha256):
        self.owner, self.previous = owner, previous
        require(owner.target == 'U-W' and isinstance(previous, plan.Running))
        require(previous.pid == owner.local.pid and previous.key_id == owner.keys['U-W'])
        require(('U-W', previous.pid) in owner.stop_intents)
        require(owner.root == live.BASE / owner.manifest['run'] and owner.root.name in live.LAB_PACKAGES)
        require(owner.batch.parent == owner.root and owner.batch.resolve(strict=True) == owner.batch)
        require(re.fullmatch(r'batch-[A-Z0-9]{2,16}', owner.batch.name))
        self.observer = archive.hash_value(observer_sha256)
        require(self.observer.lower() != _OLD_V28)
        self.state = live.local_state(owner.root)
        self.old, self.new = owner.local, None
        self.verified = self.stopped_checked = self.attempted = False
        self.next_command = None

    def guard(self, remaining_ms, *, quiet):
        require(type(remaining_ms) is int and remaining_ms >= 0)
        return self.owner.guard(remaining_ms, quiet=quiet)

    def observer_verified(self, build, hashes):
        require(not self.attempted and not self.verified)
        live_manifest = self.owner.manifest
        expected = live_manifest['windows_sha256']
        require(build == live_manifest['windows'])
        archive.build_hashes(dict(build=build, hashes=hashes))
        require(int(build.removeprefix('windows-live-v')) > 28)
        directory = self.owner.binary
        require(directory == live.BASE / build and directory.resolve(strict=True) == directory)
        require(hashes[_DLL] == self.observer and all(expected[n] == h for n, h in hashes.items()))
        for name in (*hashes, live.EXE):
            path = directory / name
            require(path.resolve(strict=True) == path and sha(path) == expected[name])
        self.inputs = {directory/name: expected[name] for name in (*hashes, live.EXE)}
        self.binary = directory
        self.verified = True
        return True

    def _file(self, folder, name):
        path = self.state / folder / name
        require(path.resolve() == path and not path.is_symlink())
        return path

    def _idle(self):
        inbox = self.state / 'in'
        require(inbox.resolve(strict=True) == inbox and not any(inbox.iterdir()))

    def stopped(self):
        require(self.verified and not self.attempted)
        require(self.owner.local is self.old and self.old.poll() == 0)
        off = self.owner.windows_state('U-W', stopped=True)
        require(isinstance(off, plan.Stopped) and off.process_gone is True and off.network_gone is True)
        require(not any(c.pid == self.previous.pid for c in psutil.net_connections(kind='tcp')))
        self._idle()
        old = read(self._file('out', 'ready.json'))
        require(old['pid'] == self.previous.pid and old['device_key_id'] == self.previous.key_id)
        require(old['session_id'] == old['mono_session'] == self.previous.mono_session)
        require(old['ok'] is True and old['surface'] == 'wpf_offscreen' and old['local_n3'] is False)
        self.stopped_checked = True
        return off

    def launch(self):
        require(self.stopped_checked and not self.attempted and self.owner.local is self.old)
        self.attempted = True
        self._idle()
        path = self.owner.batch/'U-W-launch.json'
        require(path.resolve(strict=True) == path)
        reservation = read(path)
        require(reservation['previous_pid'] == self.previous.pid)
        require(reservation['previous_mono_session'] == self.previous.mono_session)
        require(self.owner.binary == self.binary and self.old.poll() == 0)
        require(all(p.resolve(strict=True) == p and sha(p) == h for p, h in self.inputs.items()))
        self.owner._launch_local()
        self.new = self.owner.local
        require(self.new is not self.old and self.new.pid != self.previous.pid)
        require(self.alive(self.new.pid))
        require(Path(psutil.Process(self.new.pid).exe()) == self.owner.binary/live.EXE)
        self.next_command = 'inspect'
        return self.new.pid

    def alive(self, pid):
        return (self.new is not None and self.owner.local is self.new
                and self.new.pid == pid and self.new.poll() is None)

    def ready(self):
        require(self.new is not None and self.alive(self.new.pid))
        try:
            return read(self._file('out', 'ready.json'))
        except FileNotFoundError:
            return None

    def _command(self, name):
        require(name in ('inspect', 'clock') and name == self.next_command)
        self.next_command = None
        require(self.new is not None and self.alive(self.new.pid))
        # worker publishes one unique command and polls only that response.
        # It checks both the reply ID and success bit before returning.
        reply = live.worker(self.owner.profile, self.owner.root, self.owner.vm, 'U-W', name)
        require(self.alive(self.new.pid))
        if name == 'inspect':
            self.next_command = 'clock'
        return reply

    def inspect(self):
        return self._command('inspect')

    def clock(self):
        return self._command('clock')
