"""Windows-only U-W recovery test with a separate four-identity fixture.

U-A and V-A are wire slots in this fixture, never Android identities.
This controller has no ADB path. No GUI or system network settings are used.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
from contextlib import ExitStack

if __package__:
    from . import acceptance_live as live, acceptance_live_archive as archive
    from . import acceptance_live_outage as outage, acceptance_live_monotonic as timeline
    from . import acceptance_win4_remote as remote, acceptance_live_space as capacity
else:
    import acceptance_live as live, acceptance_live_archive as archive
    import acceptance_live_outage as outage, acceptance_live_monotonic as timeline
    import acceptance_win4_remote as remote, acceptance_live_space as capacity

ALL = live.LABELS
REMOTE = ALL[1:]
SOURCE, TARGET = 'V-A', 'U-W'
ROOT = live.BASE / 'live90'
BINARY = live.BASE / 'windows-live-v26'
PEERS = [live.VM_HOST, remote.SIMS[SOURCE][1]]
read, write = live.read, live.write_new


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def elapsed_ms():
    return time.monotonic_ns() // 1_000_000


def wall_ms():
    return time.time_ns() // 1_000_000


def measure(ping, role):
    rows = []
    for _ in range(7):
        start = wall_ms()
        stamp = ping()['now_ms']
        end = wall_ms()
        check(type(stamp) is int and start <= end, 'clock error')
        rows.append([end-start, stamp-(start+end)//2])
    rtt, offset = min(rows)
    # The auxiliary mirror may only supply monotonic durations if its
    # wall clock is outside the existing diagnostic range.
    check(rtt <= 500 and abs(offset) <= (60000 if role in remote.PASSIVE else 30000), 'clock outside bounds')
    return dict(min_rtt=rtt, offset=offset, probes=rows)


def read_queue_file(vm, name, limit):
    while time.monotonic() < limit:
        try:
            value = vm.get('state/out/' + name)
            if value:
                return json.loads(value)
        except OSError as error:
            if not isinstance(error, FileNotFoundError) and error.args != ('Failure',):
                raise
        time.sleep(.01)
    raise RuntimeError('command response deadline')


class Controller:
    def __init__(self, tag, send):
        self.tag = tag
        self.send = send
        self.path = ROOT / ('batch-' + tag)
        self.profile = live.read(live.lab.PROFILE)
        self.remotes = {}
        self.process = self.bridge = None
        self.session = {}
        self.clocks = {}
        self.groups = []
        self.walls = []
        self.space_due = self.probe_due = 0
        self.space_count = 0
        self.started = time.monotonic()
        self.step = 'preflight'
        self.sent = 0
        self.current = None
        self.plan = {f'LAB{tag}-{i:03d}-{SOURCE}': SOURCE for i in range(100)} if send else {}

    def guard(self):
        check(time.monotonic()-self.started < 3800, 'run timeout')
        check(self.bridge.poll() is None and self.process.poll() is None, 'local stopped')
        for label, vm in self.remotes.items():
            check(not vm.channel[1].channel.exit_status_ready(), 'remote stopped ' + label)
            if label == 'U-A' and hasattr(vm, 'check_tunnel'):
                vm.check_tunnel()

    def space(self, phase, force=False):
        if not force and time.monotonic() < self.space_due:
            return
        start = elapsed_ms()
        readings = {key: capacity.local_reading(value) for key, value in (
            ('batch', self.path), ('client', live.local_state(ROOT)),
            ('db', Path(read(ROOT/'cluster/ready.json')['db_root'])), ('workspace', live.lab.ROOT))}
        readings.update(live.parallel(lambda label: self.remotes[label].storage(), REMOTE))
        ok = all(v['status'] == 'ok' and v['margin_bytes'] > capacity.GIB for v in readings.values())
        write(self.path/f'space-{self.space_count:04d}.json',
              dict(phase=phase, mono_ms=start, elapsed_ms=elapsed_ms()-start, ok=ok, readings=readings))
        self.space_due = start/1000 + 69
        self.space_count += 1
        check(ok, 'low disk')

    def command(self, role, op, message=None):
        check(role in ALL and op in ('ping', 'clock', 'inspect', 'send', 'stop'), 'command')
        if op == 'send':
            check(self.send and role == SOURCE and message == self.current and
                  self.plan.get(message) == role, 'unexpected source')
        if role == TARGET:
            reply = live.worker(self.profile, ROOT, None, TARGET, op)
        else:
            vm = self.remotes[role]
            ident = 'w' + uuid.uuid4().hex
            data = dict(id=ident, op=op)
            if op == 'send':
                peer = read(ROOT/'cluster'/(role+'.json'))['peer_contact']['key_id']
                data.update(text=message, recipient_key_id=peer)
            name = ident + '.json'
            vm.post(name, live.encode(data))
            reply = read_queue_file(vm, name, time.monotonic() + (40 if op == 'send' else 20))
            check(reply.get('id') == ident and reply.get('ok') is True, role+' rejected '+op)
        if op != 'stop':
            check(reply['session_id'] == self.session[role], 'session change '+role)
        return reply

    def ready(self, role):
        if role == TARGET:
            pid = self.process.pid
            ready = live.local_state(ROOT)/'out/ready.json'
        else:
            vm = self.remotes[role]
            ready = 'state/out/ready.json'
        end = time.monotonic()+110
        while time.monotonic() < end:
            try:
                if role == TARGET:
                    record = read(ready)
                else:
                    pid = int(vm.get('relay-'+vm.launch_id+'/worker.pid'))
                    record = json.loads(vm.get(ready))
                check(record.get('ok') is True and record['surface']=='wpf_offscreen'
                      and record['local_n3'] == (self.send and role == TARGET)
                      and record['pid']==pid, 'startup '+role)
                fx = read(ROOT/'cluster'/(role+'.json'))
                check(record['device_key_id']==fx['certificate']['device_contact']['key_id']
                      and record['peer_key_id']==fx['peer_contact']['key_id'], 'unexpected identity')
                self.session[role] = record['session_id']
                return record
            except FileNotFoundError:
                pass
            if role == TARGET:
                check(self.process.poll() is None,'local startup stopped')
            else:
                check(not vm.channel[1].channel.exit_status_ready(), 'startup stopped '+role)
            time.sleep(.2)
        raise RuntimeError('startup timeout '+role)

    def wall_diagnostic(self):
        # VM is neither origin nor target in this experiment. Never use its
        # wall time to decide restoration latency, even when in range.
        start, mono = wall_ms(), elapsed_ms()
        stamp = self.command('V-W','ping')['now_ms']
        end, elapsed = wall_ms(), elapsed_ms()-mono
        check(type(stamp) is int and abs(end-start-elapsed) <= 20, 'controller wall changed')
        try:
            live.check_vm_wall(self.clocks['V-W'],start,end,elapsed,stamp)
            valid = True
        except live.VmClockDrift:
            valid = False
        self.walls.append(dict(start_ms=start, end_ms=end, stamp_ms=stamp,
                               elapsed_ms=elapsed, wall_guard=valid))

    def probe(self):
        self.guard()
        group = live.parallel(lambda role: timeline.probe(lambda: self.command(role, 'clock')), ALL)
        write(self.path/f'mono-probe-{len(self.groups):04}.json', group)
        timeline.validate_group(group, self.groups[-1] if self.groups else None)
        self.groups.append(group)
        self.probe_due = time.monotonic()+27
        self.guard()

    def shutdown(self):
        errors = []
        def stop(k):
            vm = self.remotes.get(k)
            try:
                if k in self.session:
                    self.command(k, 'stop')
                if k == TARGET and self.process is not None:
                    check(self.process.wait(timeout=15)==0, 'local exit')
                if vm and hasattr(vm, 'channel'):
                    limit = time.monotonic()+17
                    while not vm.channel[1].channel.exit_status_ready() and time.monotonic()<limit:
                        time.sleep(.25)
                    check(vm.channel[1].channel.exit_status_ready() and
                          vm.channel[1].channel.recv_exit_status()==0, 'remote exit')
            except Exception:
                errors.append(k)
            finally:
                if vm and hasattr(vm, 'channel') and not vm.channel[1].channel.exit_status_ready():
                    try:
                        vm.abort()
                    except Exception:
                        errors.append('abort '+k)
                if vm and hasattr(vm,'channel') and vm.channel[1].channel.exit_status_ready():
                    stderr = vm.channel[2].read(12000)
                    if stderr:
                        (self.path/(k+'-launch.private')).write_bytes(stderr)
                if k == TARGET and self.process and self.process.poll() is None:
                    self.process.terminate()
                    self.process.wait(timeout=12)
        try:
            live.parallel(stop, ALL)
        finally:
            if self.bridge:
                live.stop_link(ROOT, self.bridge)
        write(self.path/'shutdown.json', dict(errors=errors, local_stopped=self.process is None or
                                           self.process.poll() is not None, stopped_ms=wall_ms()))
        if self.send and TARGET in self.session:
            local = live.local_state(ROOT)
            phases = live.phases_for_session((local/'phases.jsonl').read_bytes(), self.session[TARGET])
            write(self.path/'U-W-phases.json', phases)
            if (local/'vault.jsonl').exists():
                write(self.path/'U-W-vault.json', live.vault_for_session((local/'vault.jsonl').read_bytes(), phases))
        check(not errors, 'shutdown errors')

    def collect(self):
        def rows(role):
            try:
                data = ((live.local_state(ROOT)/'events.jsonl').read_bytes() if role == TARGET
                        else self.remotes[role].get('state/events.jsonl'))
            except FileNotFoundError:
                return []
            values = [json.loads(line) for line in data.splitlines() if line.strip()]
            check(all(v.get('text','').startswith('LAB') for v in values), 'non-lab event')
            return values
        events = live.parallel(rows, ALL)
        write(self.path/'events.json',events)
        final = live.audit(ROOT,self.path/'after.json',self.path/'before.json',3*len(self.plan))
        def store(role):
            info = self.command(role,'inspect')
            write(self.path/(role+'-inspect.json'),info)
            return [info[k] for k in ('message_count','preexisting_count','duplicate_logical_messages','duplicate_envelopes')]
        counters = live.parallel(store,ALL)
        print('store counts, previous, duplicate logical IDs, duplicate envelopes',counters,flush=True)
        inv = archive.audit_inventory(final)
        check(not final['replicas']['S1']['unresolved'] and not any(final[k] for k in
              ('changed','removed','regressions')) and len(final['added']) == 3*len(self.plan), 'audit')
        check(all(v == [len(inv)//3,len(inv)//3-len(self.plan),0,0] for v in counters.values()), 'store mismatch')
        print('verified',len(inv),'pending 0',flush=True)

    def run_batch(self, reference):
        self.step='startup'
        self.bridge=live.start_link(ROOT, PEERS, local_outage=self.tag if self.send else None)
        latest=live.local_state(ROOT)/'out/ready.json'
        if latest.exists():
            latest.rename(live.local_state(ROOT)/('prior-ready-'+self.tag+'.json'))
        self.process=live.windows_local(ROOT,BINARY,local_n3=self.send)
        live.parallel(lambda k:self.remotes[k].start(),REMOTE)
        records=live.parallel(self.ready,ALL)
        write(self.path/'workers.json', records)
        check(len(set(self.session.values()))==4, 'nonunique sessions')
        print('four offscreen workers ready',flush=True)
        self.step='clocks'
        self.clocks=live.parallel(lambda k: measure(lambda:self.command(k,'ping'),k),REMOTE)
        self.clocks[TARGET]=dict(offset=0,min_rtt=0)
        write(self.path/'clocks.json',self.clocks)
        print('offsets', {k:(v['offset'],v['min_rtt'])for k,v in self.clocks.items()},flush=True)
        self.probe()
        before=live.audit(ROOT,self.path/'before.json')
        inventory=archive.audit_inventory(before)
        check(inventory==archive.audit_inventory(reference) and all(v['verified_delivered']
               for v in inventory.values()), 'inventory differs from prior snapshot')
        if not self.send:
            self.step='inspect'
            for i in range(7):
                self.wall_diagnostic()
            self.collect()
            return
        self.space('send',True)
        gate=WindowsCut(self)
        self.step='isolate'
        gate.start()
        print('U-W isolated',gate.cut['wall_ms'],flush=True)
        self.step='send'
        for i, text in enumerate(self.plan):
            gate.watch()
            self.wall_diagnostic()
            self.current=text
            reply=self.command(SOURCE,'send',text)
            check(reply['text']==text and reply['surface']=='wpf_offscreen','send correlation')
            self.sent += 1
            self.current=None
            if self.sent == 1 or self.sent%10 == 0:
                print('queued',self.sent,flush=True)
            time.sleep(1.4)
        self.step='outage'
        time.sleep(8)
        self.space('outage')
        for i in range(10):
            gate.watch()
            snap=live.audit(ROOT,self.path/f'early-{i:02}.json',self.path/'before.json',300,interim=True)
            if snap['aligned'] and len(snap['replicas']['S1']['unresolved'])==100:
                if __package__:
                    from .acceptance_live_offline import verify_pending
                else:
                    from acceptance_live_offline import verify_pending
                proof=verify_pending(before,snap,self.plan,TARGET)
                write(self.path/'early-pending.json',proof)
                print('early receipts',proof['verified'],'pending',proof['pending'],flush=True)
                break
            time.sleep(3)
        else:
            raise RuntimeError('unexpected pending set')
        gate.recover(before,self.plan)
        print('restored and quiet window complete',flush=True)
        self.step='receipts'
        gate.wait_receipts(self.plan)
        self.collect()

    def run(self, previous):
        import msvcrt
        with ExitStack() as cleanup:
            lock=cleanup.enter_context((live.BASE/'execution.lock').open('r+b'))
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            live.check_cluster(ROOT)
            live.require_fixture_lifetime(ROOT,4000 if self.send else 600)
            live.lab.probe_windows(TARGET,self.profile)
            past=sorted(ROOT.glob('batch-*'),key=lambda b:b.stat().st_mtime)
            prior=ROOT/('batch-'+previous)
            if previous=='INITIAL':
                check(not self.send and not past,'fresh inspection required')
                ref=ROOT/'original.json'
            elif not self.send and past and past[-1]==prior and (prior/'failure.json').is_file():
                check(not any(read(path/'plan.json')['samples'] or (path/'submission-state.json').exists()
                              for path in past) and read(prior/'failure.json')['sent']==0,
                      'inspect-only recovery requires empty history')
                ref=ROOT/'original.json'
                check(not archive.audit_inventory(read(ref)),'unexpected initial inventory')
            else:
                check(past and past[-1]==prior and (prior/'closed.json').is_file()
                      and not (prior/'failure.json').exists(),'check latest batch first')
                ref=prior/'after.json'
                check(read(prior/'closed.json')['audit']==live.sha(ref),'prior evidence changed')
                if self.send:
                    check(not read(prior/'plan.json')['samples'] and not archive.audit_inventory(read(ref)),
                          'this dedicated run permits one batch only')
            reference=read(ref)
            check(not reference['replicas']['S1']['unresolved'],'prior pending')
            hashes={f.name:live.sha(f) for f in BINARY.glob('Envelope*.dll')}
            check(hashes==read(live.lab.ROOT/'artifacts/acceptance/WIN4-20261222-AM/deployment.json')['windows_sha256']
                  and hashes['envelope_ffi.dll']==live.sha(live.lab.ROOT/'target/release/envelope_ffi.dll'),'build')
            for k in REMOTE:
                vm=remote.Remote(k,self.profile,ROOT)
                self.remotes[k]=vm
                cleanup.callback(vm.close)
            live.require_idle_windows(ROOT,self.remotes['V-W'])
            live.parallel(lambda k:self.remotes[k].ensure_idle(),REMOTE)
            self.path.mkdir()
            write(self.path/'plan.json',dict(build=BINARY.name,hashes=hashes,apk_sha256=None,
                  passive_cores={k:remote.MIRROR_HASH for k in remote.PASSIVE},
                  samples=self.plan,windows_only=True))
            try:
                self.space('preflight',True)
                check(archive.audit_inventory(live.audit(ROOT,self.path/'prelaunch.json'))==
                      archive.audit_inventory(reference),'unreconciled history')
                self.step='verify-deployment'
                live.parallel(lambda k:self.remotes[k].deploy(ROOT,BINARY),REMOTE)
                self.space('install',True)
                anchors=live.parallel(lambda k:self.remotes[k].anchor(),remote.PASSIVE)
                write(self.path/'anchors.json',anchors)
                try:
                    self.run_batch(reference)
                except Exception as error:
                    import traceback
                    write(self.path/'first-failure.json',dict(step=self.step,kind=type(error).__name__,
                          sites=[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(error.__traceback__)[-6:]]))
                    if self.sent or self.current:
                        write(self.path/'submission-state.json',dict(confirmed=self.sent,pending=self.current))
                        try:
                            live.audit(ROOT,self.path/'interrupted.json',self.path/'before.json',interim=True)
                        except Exception:
                            pass
                    raise
                finally:
                    write(self.path/'vm-wall-checks.json',self.walls)
                    self.shutdown()
                self.remotes['U-A'].close_forwards()
                self.step='postflight'
                live.parallel(lambda k:self.remotes[k].ensure_idle(),REMOTE)
                live.require_idle_windows(ROOT,self.remotes['V-W'])
                self.space('finish',True)
                live.check_cluster(ROOT)
                write(self.path/'closed.json',dict(at=wall_ms(),audit=live.sha(self.path/'after.json'),
                      sent=self.sent,queues_empty=True,stopped=True,windows_only=True))
            except Exception as error:
                write(self.path/'failure.json',dict(step=self.step,error=type(error).__name__,sent=self.sent))
                try:
                    self.space('failure',True)
                except Exception:
                    pass
                raise


class WindowsCut(outage.Outage):
    """Preserve the existing gate, signed audit and 32 s quiet recovery."""
    def __init__(self, controller):
        self.ctrl=controller
        super().__init__(live,controller.profile,ROOT,controller.path,controller.bridge,TARGET,
                         controller.guard,{},space=self)

    def check(self, phase, force=False):
        self.ctrl.space(phase,force)

    def check_peer(self):
        self.ctrl.guard()
        self.ctrl.probe()
        self.observations.append(elapsed_ms())

    def watch(self):
        self.ctrl.guard()
        self.ctrl.space('outage')
        if time.monotonic() >= self.ctrl.probe_due:
            self.check_peer()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag',required=True)
    parser.add_argument('--previous',required=True)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--inspect',action='store_true')
    mode.add_argument('--outage',action='store_true')
    args=parser.parse_args()
    if not all(re.fullmatch('[A-Z0-9]{2,16}',k) for k in (args.tag,args.previous)):
        parser.error('fresh uppercase alphanumeric tags required')
    controller=Controller(args.tag,args.outage)
    try:
        controller.run(args.previous)
        return 0
    except Exception as exc:
        import traceback
        print('stopped',controller.step,type(exc).__name__,controller.sent,
              [(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(exc.__traceback__)[-5:]])
        return 1


if __name__=='__main__':
    sys.exit(main())
