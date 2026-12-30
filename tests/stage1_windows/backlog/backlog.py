"""D4 independent delivery on the isolated D3 clients. No user profiles."""
import argparse
import contextlib
import datetime as dt
import json
import msvcrt
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import uuid
import zipfile
from collections import Counter
import psutil

HERE=Path(__file__).resolve().parent
SYNC=HERE.parent/'sync'
sys.path.insert(0,str(SYNC))
from sync import (SyncBatch, ROOTS, LINKS, OTHER, LABELS, NET, BASE, bundle,
                  live, lab, run, sha, digest, require, write_new, space)


class BacklogBatch(SyncBatch):
    def wait_recovery_capacity(self):
        # The client, relay and three etcd processes share this host. Leave
        # headroom for quorum writes, without changing their RPC deadline.
        until=time.monotonic()+120
        consecutive=0
        while consecutive<3:
            live.assert_slot(600)
            for d in self.phones:
                if d=='U-A':
                    live.check_phone(self.profile,d,600)
                lab.check_shared(d,self.profile[d],self.profile)
            if time.monotonic()+5>until:
                raise run.CpuLoad('no sustained capacity before recovery')
            cpu=psutil.cpu_percent(5)
            consecutive=consecutive+1 if cpu<55 else 0
            self.log('recovery_cpu',dict(cpu=cpu,consecutive=consecutive,
                                        at=dt.datetime.now(lab.CHINA).isoformat()))

    def guard_hold(self, offline_at):
        # All clients have exited. Only the isolated relay is alive. Do not
        # contact devices while yielding. Repeat the entire guard on return.
        until=min(time.monotonic()+180,offline_at+1980)
        while True:
            try:
                return self.guard('hold')
            except run.CpuLoad:
                while True:
                    if time.monotonic()+5>until:
                        raise
                    live.assert_slot(600)
                    for d in self.phones:
                        lab.check_shared(d,self.profile[d],self.profile)
                    cpu=psutil.cpu_percent(5)
                    self.log('idle_cpu',dict(cpu=cpu,at=dt.datetime.now(lab.CHINA).isoformat()))
                    if cpu<85:
                        break

    def call(self,d,op,**data):
        if d=='V-W' and self.vm:
            self.workers[d].proc.settimeout(170)
        r=super().call(d,op,**data)
        stats=r.get('sync',{})
        require(not any(stats.get(k) for k in ('duplicates','quarantined','deferred_remaining',
                                                'Quarantined','YieldedForSend')),'incomplete sync '+d)
        return r

    def check_sync_result(self,d,op,r):
        if not getattr(self,'draining',False):
            return super().check_sync_result(d,op,r)
        stats=r['sync']
        # A Windows mailbox may redeliver already committed ciphertext until
        # its result batch reaches the relay. Never accept a second import.
        require(op=='pull' and stats['Imported']==0 and
                stats['Pulled']==stats['Duplicates']==self.outstanding and
                0<stats['Acknowledged']<=self.outstanding,'unexpected redelivery '+d)

    def finish_receipts(self,d,r):
        if 'Acknowledged' in r.get('sync',{}):
            previous=r
            while self.outstanding:
                time.sleep(.2)
                self.draining=True
                try:r=self.call(d,'pull')
                finally:self.draining=False
                self.checkpoint(d,r)
                require(r['messages']==previous['messages'] and r['received']==previous['received'],
                        'redelivery mutated local state')
                self.outstanding-=r['sync']['Acknowledged']
                self.log('receipts',dict(actor=d,remaining=self.outstanding,sync=r['sync']))
        final=self.call(d,'pull')
        self.checkpoint(d,final)
        stats=final['sync']
        require(stats.get('Pulled',stats.get('pulled'))==0,'mailbox not empty')

    def checkpoint(self,d,reply,complete=True):
        actual=[m[:2] for m in reply['messages']]
        require(len(actual)==len({m[0] for m in actual}),d+' duplicate text')
        expected=self.history[d]
        require(all(m in expected for m in actual),d+' direction or foreign text')
        arrived=reply['received']
        require(len(arrived)==len(set(arrived)) and set(arrived)<=self.inbox[d],d+' unexpected inbox')
        if complete:
            require(sorted(actual)==sorted(expected),d+' incomplete history '+str(len(actual)))
            require(set(arrived)==self.inbox[d],d+' missing receipt')
        return len(actual)

    def send_batch(self,d,n,online):
        print(self.case,d,'send',n,flush=True)
        texts=['D4-'+uuid.uuid4().hex for i in range(n)]
        r=self.call(d,'text',key=self.contacts[OTHER[d]]['key_id'],texts=texts)
        new={k:v for k,v in r['sent'].items() if k not in self.known}
        self.ids.extend(new)
        self.known.update(new)
        require(Counter(v[0] for v in new.values())==Counter({self.active[x]['key']:n for x in LABELS if x!=d}),'target count')
        require(all(v[1]=='replicated' for v in new.values()),'relay persistence')
        for x in LABELS:
            self.inbox[x].update(k for k,v in new.items() if v[0]==self.active[x]['key'])
            self.history[x].extend([[t,'outgoing' if x[0]==d[0] else 'incoming'] for t in texts])
        self.log('dispatch',dict(actor=d,ids=list(new),texts=texts,online=list(online)))
        self.checkpoint(d,r)
        for x in online:
            if x!=d:self.checkpoint(x,self.call(x,'pull'))

    def restore(self,d):
        timer=None
        seen=None
        self.outstanding=len(self.history[d])-4
        for phase in (['pause-','restore-'] if self.restart else ['restore-']):
            with self.sessions(phase+d,[d]):
                r=self.call(d,'state')
                start=self.checkpoint(d,r,False)
                if seen is None:
                    require(start==4,d+' offline leakage')
                else:
                    require(r['messages']==seen['messages'] and set(r['received'])==set(seen['received']),
                            d+' lost restart checkpoint')
                baseline=set(r['received'])
                for n in range(12):
                    if timer is None:timer=time.monotonic()
                    op='manual' if self.manual else 'pull'
                    if phase=='pause-' and d.endswith('W'):op='pause'
                    r=self.call(d,op,measure=n==0)
                    total=self.checkpoint(d,r,False)
                    got=set(r['received'])
                    require(got>=baseline and total-4==len(got)-3,'receipt rollback or missing result')
                    self.log('page',dict(actor=d,index=n,received=len(got-baseline),
                        cumulative=total-4,elapsed_ms=round(1000*(time.monotonic()-timer)),sync=r.get('sync')))
                    baseline=got
                    self.outstanding-=r.get('sync',{}).get('Acknowledged',0)
                    require(self.outstanding>=0,'too many acknowledgements')
                    if phase=='pause-':
                        require(4<total<len(self.history[d]) and (op!='pause' or r.get('paused')),'partial import')
                        seen=r
                        break
                    if total==len(self.history[d]):
                        self.checkpoint(d,r)
                        break
                else:raise RuntimeError('missing backlog '+d)
                if phase=='restore-':self.finish_receipts(d,r)

    def accumulate(self,online):
        target,=self.absent
        senders=sorted(online,key=lambda d:d[0]==target[0])
        with self.sessions('accumulate',online):
            for d in senders:
                for _ in range(2 if d[0]==target[0] else 5):
                    self.send_batch(d,10,online)
            for d in online:
                self.checkpoint(d,self.call(d,'state'))

    def independent(self,online):
        # If only one device is down, its peer on the other account stays online
        # and acknowledges every fanout without becoming an extra sender.
        senders=[d for d in online if d[-1]!=self.absent[0][-1]]
        require(len(senders)==2 and senders[0][0]!=senders[1][0],'independent accounts')
        for case,size in [('independent',self.count),('restarted',self.extra)]:
            with self.sessions(case,online):
                for d in online:self.checkpoint(d,self.call(d,'state'))
                if self.vm and 'V-W' in senders:self.sample_vm_clock(case)
                for pos in range(0,size,10):
                    for d in senders:self.send_batch(d,min(10,size-pos),online)
                for d in online:self.checkpoint(d,self.call(d,'state'))

    def sample_vm_clock(self,phase):
        for i in range(7):
            live.assert_slot(230)
            for phone in live.PHONES:live.check_phone(self.profile,phone,180)
            before=time.time_ns()//10**6
            remote=int(self.vm.ps('[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()').strip())
            after=time.time_ns()//10**6
            self.log('sample',dict(actor='V-W',phase=phase,index=i,before=before,after=after,remote=remote))
            require(0<=after-before<5000 and before-30000<remote<after+30000,'VM clock')

    def save_backlog(self):
        for d in self.absent:
            unseen=self.inbox[d]-set(self.active[d]['received'])
            expected=self.history[d][4:]
            require(len(unseen)==len(expected),'backlog mismatch')
            write_new(self.out/('expected-'+d+'.json'),dict(actor=d,key=self.active[d]['key'],
                pending=sorted(unseen),messages=expected))

    def scenario(self):
        self.known=set()
        self.inbox={d:set() for d in LABELS}
        with self.sessions('accounts'):
            for d in ROOTS:
                r=self.call(d,'root',detail=True)
                self.enroll(d,r)
                self.contacts[d]=r['roster']['root_contact']
                self.roster(d,r,1,1)
            for d in ROOTS:
                self.call(d,'add',contact=self.contacts[OTHER[d]],remark='D4-'+d)
                self.link(d,2)
        with self.sessions('baseline'):
            self.check(detail=True)
            for d in LABELS:self.send_batch(d,1,LABELS)
            for d in LABELS:
                r=self.call(d,'poll')
                require(all(v[2]=='delivered' for v in r['sent'].values()),'initial ACKs')
        self.guard('offline')
        online=tuple(d for d in LABELS if d not in self.absent)
        offline_at=time.monotonic()
        self.log('offline',dict(devices=self.absent,at=dt.datetime.now(lab.CHINA).isoformat()))
        if self.md18:
            self.accumulate(online)
            self.save_backlog()
            while self.vm and time.monotonic()-offline_at<1800:
                self.guard_hold(offline_at)
                time.sleep(max(0,min(1800-(time.monotonic()-offline_at),45)))
        else:
            self.independent(online)
            self.save_backlog()
        if self.vm:
            self.wait_recovery_capacity()
        self.guard('recovery')
        self.log('recover',dict(devices=self.absent,at=dt.datetime.now(lab.CHINA).isoformat()))
        for d in self.absent:self.restore(d)
        with self.sessions('settle',online):
            for i in range(12):
                pending=0
                for d in online:
                    r=self.call(d,'poll')
                    self.checkpoint(d,r)
                    pending+=sum(v[2]!='delivered' for v in r['sent'].values())
                print('remaining results',pending,flush=True)
                if not pending:break
            require(not pending,'unconfirmed recipients')
        with self.sessions('reread'):
            for d in LABELS:
                r=self.call(d,'state',detail=True)
                self.checkpoint(d,r)
                require(all(v[2]=='delivered' for v in r['sent'].values()),'persistent result')
            self.verify_inventory(self.active)
        print('complete',len(self.ids),flush=True)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('work',type=Path)
    parser.add_argument('out',type=Path)
    where=parser.add_mutually_exclusive_group(required=True)
    where.add_argument('--host',action='store_true')
    where.add_argument('--vm',type=int)
    parser.add_argument('--probe',action='store_true')
    parser.add_argument('--previous')
    parser.add_argument('--offline',choices=['W','A',*LABELS],default='W')
    parser.add_argument('--md18',choices=['automatic','manual','restart'])
    args=parser.parse_args()
    require(not args.md18 or args.offline in LABELS,'MD-18 needs a single offline device')
    budget=3000 if args.md18 else 1800
    out=args.out.resolve()
    work=args.work.resolve(strict=True)
    require(out.is_relative_to(BASE) and not out.exists(),'fresh evidence')
    require(work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') and work.name.startswith('Envelope-D4-'),'isolated workspace')
    files,binary,etcd=bundle(work,release_relay=True)
    apk=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
    checksum=sha(apk) if args.vm else None
    if args.vm:
        live.assert_slot(budget)
        with zipfile.ZipFile(apk) as z:
            require(digest(z.read('lib/arm64-v8a/libenvelope_ffi.so'))==sha(work/'stripped.so'),'APK native library')
        for d in live.PHONES:live.guard_phone(lab.read(lab.PROFILE),d,budget)
    require(all(space.local_reading(d)['margin_bytes']>1024**3 for d in [work,BASE]),'space')
    out.mkdir()
    with contextlib.ExitStack() as cleanup:
        lock=cleanup.enter_context((Path.home()/'AppData/Local/EnvelopeAcceptance/execution.lock').open('rb'))
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        local=work/('batch-'+uuid.uuid4().hex)
        local.mkdir()
        for k,v in files.items():
            shutil.copyfile(work/'win/worker'/k,local/k)
            require(sha(local/k)==v,'worker copy')
        batch=BacklogBatch(out,local,lab.read(lab.PROFILE),LABELS if args.vm else [],checksum)
        batch.absent=[d for d in LABELS if d.endswith(args.offline)]
        batch.md18=args.md18
        batch.restart=args.md18=='restart'
        batch.manual=args.md18=='manual'
        batch.count=100 if args.vm else 2
        batch.extra=10 if args.vm else 1
        batch.lifecycle_only=False
        if args.vm:
            batch.vm=live.VM(batch.profile,'live'+str(args.vm))
            cleanup.callback(batch.vm.close)
            batch.host,batch.peer=live.HOST,live.VM_HOST
            batch.ips['V-W']=live.VM_HOST
        sources=[*HERE.glob('*.py'),*SYNC.glob('*.py'),*HERE.glob('*.cs'),*HERE.glob('*.dart'),HERE.parent/'groups/groups.py',
                 *[NET/name for name in ['run.py','mixed.py','four.py','Program.cs','android/prepare.py','android/net01.dart']],
                 run.ROOT/'scripts/acceptance_lab.py',run.ROOT/'scripts/acceptance_live.py']
        sources.extend([SYNC/'Sync.cs',SYNC/'sync.dart',HERE/'check/verify.py',
                        run.ROOT/'apps/envelope-server/tests/support/tcp_interop.rs'])
        frozen=dict(files=files,apk=checksum,relay=sha(binary),relay_profile='release',etcd=sha(etcd),
            source={str(t.relative_to(run.ROOT)):sha(t) for t in sources})
        if args.vm and not args.probe:
            require(frozen==lab.read(out.parent/'freeze.json'),'candidate changed')
        write_new(out/'candidate.json',dict(frozen=frozen,vm=args.vm,manifest=True,offline=batch.absent,md18=args.md18,at=dt.datetime.now(lab.CHINA).isoformat(),probe=args.probe))
        try:
            if args.vm:
                run.deploy(batch,files)
                if args.probe:batch.install(apk,args.previous)
            batch.guard('zero')
            batch.init()
            batch.guard('begin')
            if not args.probe:
                os.environ['ENVELOPE_GROUP_LAB']='four'
                os.environ['ENVELOPE_D4_AUDIT']='1'
                os.environ.pop('ENVELOPE_D4_BACKLOG',None)
                if batch.md18:os.environ['ENVELOPE_D4_BACKLOG']='120'
                folder=Path(tempfile.mkdtemp(prefix='read-interop-',dir=work))
                try:
                    run.serve(batch,binary,etcd,folder,['D4'])
                finally:
                    if (folder/'guard-times.json').is_file():
                        write_new(out/'guard-times.json',lab.read(folder/'guard-times.json'))
        finally:
            if args.vm:
                live.require_idle_windows(out,batch.vm)
                require(batch.vm.ps("""@(Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" |
                  Where-Object {$_.CommandLine -like '*Envelope.Windows.Acceptance.dll*'}).Count""").strip()=='0','VM idle')
            batch.guard('end')
            write_new(out/'retired.json',dict(at=dt.datetime.now(lab.CHINA).isoformat(),phones=batch.phones,vm=bool(batch.vm)))
        if args.vm and args.probe:write_new(out.parent/'freeze.json',frozen)


if __name__=='__main__':main()
