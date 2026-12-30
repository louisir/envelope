"""D3. Only fresh stores and the private stage-one relay, never a desktop session."""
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
import uuid
import zipfile

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'groups'))
from groups import (GroupBatch, GroupPhone, LABELS, NET, BASE, bundle, mixed, live, lab,
                    run, sha, digest, require, write_new, endpoint, space)

APP='com.iamlouis.envelope.syn03'
mixed.APP=live.APP=APP
mixed.COMPONENT=APP+'/com.iamlouis.envelope.Net01'
ROOTS=('U-A','V-W')
LINKS=('U-W','V-A')
PAIR=dict(zip(ROOTS,LINKS))|dict(zip(LINKS,ROOTS))
OTHER={'U-A':'V-W','V-W':'U-A','U-W':'V-W','V-A':'U-A'}


class SyncBatch(GroupBatch):
    def init(self):
        super().init()
        self.fresh=set()
        self.active={}
        self.contacts={}
        self.history={d:[] for d in LABELS}
        self.old={}
        self.allkeys=set()
        self.allids=set()
        self.next_store(LABELS,initial=True)

    def next_store(self,devices,initial=False):
        for d in devices:
            if d in self.phones:
                if not initial:
                    self.names[d]=uuid.uuid4().hex
                    with self.launch(d,d,mode='init',name=self.names[d]) as worker:
                        require(worker.until('empty')['empty'],'fresh phone')
            else:
                self.names[d]=uuid.uuid4().hex
            self.fresh.add(d)
            self.history[d]=[]

    @contextlib.contextmanager
    def sessions(self,phase,devices=LABELS):
        print(phase,flush=True)
        self.case=phase
        self.workers={}
        self.seq=dict.fromkeys(LABELS,0)
        with contextlib.ExitStack() as stack:
            try:
                for d in devices:
                    fresh=d in self.fresh
                    self.log('start',dict(actor=d,store=self.names[d],fresh=fresh))
                    job=stack.enter_context(self.launch(d,d,mode='sync',name=self.names[d],fresh=fresh,
                        url=self.urls[d],pin=self.pin,case='sync',cluster=self.cluster,admin=self.admin,
                        local_ip=self.ips.get(d,live.HOST),peer=live.HOST))
                    self.workers[d]=job
                    ready=job.until('ready')
                    require(ready['ready'] and ready['bound']!=fresh,'binding persisted '+d)
                    self.fresh.discard(d)
                yield
            finally:
                for job in self.workers.values():
                    with contextlib.suppress(Exception):job.send('stop')

    def call(self,d,op,**data):
        r=self.command(d,op,**data)
        if 'key' in r:
            require(r.get('primary')==(d in ROOTS),'privilege '+d)
        if d in self.active:
            old=self.active[d]
            require(all(old[k]==r[k] for k in ('account','device','key','primary','bound')),'identity drift '+d)
            self.active[d]=r
        return r

    def enroll(self,d,r):
        require(r['bound'] and not r['messages'] and r['key'] not in self.allkeys and
                r['device'] not in self.allids and r['key']!=r['account'],'new identity '+d)
        self.allkeys.add(r['key'])
        self.allids.add(r['device'])
        self.active[d]=r

    def roster(self,d,r,version,count):
        ro=r['roster']
        require(ro['roster_version']==version and len(ro['devices'])==count and
            ro['root_contact']==self.contacts[d] and ro['root_contact']['key_id']==r['account'],'roster '+d)
        require({c['device_contact']['key_id'] for c in ro['devices']}==
                {self.active[x]['key'] for x in (d,PAIR[d]) if x in self.active},'members '+d)
        require(ro['revoked_device_ids']==([self.old[PAIR[d]]['device']] if version>=3 else []),'revocation set')

    def link(self,d,version):
        mate=PAIR[d]
        req=self.call(mate,'request')['request']
        print('bind',d,version,flush=True)
        require(req['device_id'] not in self.allids and req['device_contact']['key_id'] not in self.allkeys
                and req['challenge'],'fresh request')
        done=self.call(d,'approve',request=req,challenge=req['challenge'],detail=True)
        package=done['approval']
        require(package['pairing_request']==req and package['certificate']['device_contact']==req['device_contact']
            and package['contacts_envelope_b64'] and package['roster']==done['roster'],'public approval')
        r=self.call(mate,'complete',approval=package,detail=True)
        self.enroll(mate,r)
        require(r['device']==req['device_id'] and r['key']==req['device_contact']['key_id']
                and r['roster']==done['roster'] and r['contacts']==done['contacts'],'contact snapshot')
        for item in (done,r):self.roster(d,item,version,2)
        self.log('link',dict(actor=d,version=version,mate=mate,key=r['key'],device=r['device'],account=r['account']))

    def exchange(self,d,op,targets,**kwargs):
        print(d,op,'x',len(kwargs.get('texts',[0])),flush=True)
        issued=self.call(d,op,**kwargs)
        fresh={k:v for k,v in issued['sent'].items() if k not in self.ids}
        self.ids.extend(fresh)
        expected=[self.active[x]['key'] for x in targets]*len(kwargs.get('texts',[0]))
        require(sorted(v[0] for v in fresh.values())==sorted(expected),'fanout '+op+' '+str(len(fresh)))
        for target in targets:
            r=self.call(target,'pull')
            received=set(r['received'])&set(fresh)
            require(received=={k for k,v in fresh.items() if v[0]==r['key']},'inbox '+target)
        poll=self.call(d,'poll')
        require(all(poll['sent'][k][2].lower()=='delivered' for k in fresh),'delivery '+d)
        self.log('exchange',dict(actor=d,action=op,targets=targets,ids=list(fresh),source=issued['key'],
            keys=[self.active[x]['key'] for x in targets],texts=kwargs.get('texts',[])))
        return issued

    def check(self,devices=LABELS,detail=False):
        for d in devices:
            r=self.call(d,'state',detail=detail)
            actual=sorted([m[:2] for m in r['messages']])
            require(actual==sorted(self.history[d]),'history '+d+' '+str(len(actual)))
        if detail:
            for d in devices:
                r=self.active[d]
                require(r['contacts']==self.active[PAIR[d]]['contacts'],'contact persistence '+d)
                require(r['roster']==self.active[PAIR[d]]['roster'],'roster persistence '+d)

    def talk(self,d,count=1):
        peer=self.contacts[OTHER[d]]['key_id']
        texts=['D3-'+uuid.uuid4().hex for _ in range(count)]
        targets=[x for x in self.active if x!=d]
        self.exchange(d,'text',targets,key=peer,texts=texts)
        for x in self.active:
            direction='outgoing' if d[0]==x[0] else 'incoming'
            self.history[x].extend([[text,direction] for text in texts])
        self.check(list(self.active))

    def mark(self,d):
        peer=self.contacts[OTHER[d]]['key_id']
        unread=lambda x:sorted(m[0] for m in self.active[x]['messages'] if m[1]=='incoming' and not m[2])
        expected=unread(d)
        require(expected and expected==unread(PAIR[d]),'unread before '+d)
        marked=self.exchange(d,'read',[PAIR[d]],key=peer)
        require(marked['changed']==len(expected) and not unread(d) and not unread(PAIR[d]),'read propagation '+d)
        self.log('read',dict(actor=d,ids=expected))

    def change(self,d,op,remark=None):
        peer=self.contacts[OTHER[d]]
        args=dict(contact=peer) if op=='add' else dict(key=peer['key_id'])
        if remark:args['remark']=remark
        self.exchange(d,op,[PAIR[d]],**args)
        want={peer['key_id']:remark} if op!='delete' else {}
        require(all(self.active[x]['contacts']==want for x in (d,PAIR[d])),'contact '+d)

    def denied(self,d):
        # A fresh request signed with the retired credential, against the current live relay.
        r=self.command(d,'blocked',negative=True)
        require(r.get('denied')=='AUTH_FAILED' and r['key']==self.old[d]['key'] and
                r['messages']==self.old[d]['messages'] and r['received']==self.old[d]['received'],'old device '+d)
        self.log('refusal',dict(actor=d,code=r['denied'],reason=r.get('reason'),key=r['key']))

    def scenario(self):
        with self.sessions('first'):
            for d in ROOTS:
                r=self.call(d,'root',detail=True)
                self.enroll(d,r)
                self.contacts[d]=r['roster']['root_contact']
                self.roster(d,r,1,1)
            for d in ROOTS:
                peer=self.contacts[OTHER[d]]
                self.call(d,'add',contact=peer,remark='snapshot-'+d)
                self.link(d,2)
        with self.sessions('restart'):
            self.check(detail=True)
            for d in ROOTS:
                self.change(PAIR[d],'edit','linked-'+d)
                self.change(d,'delete')
                self.change(PAIR[d],'add','restored-'+d)
                self.change(d,'edit','final-'+d)
        with self.sessions('chat'):
            self.check(detail=True)
            for d in LABELS:
                self.talk(d)
                self.mark(OTHER[d] if d in ROOTS else PAIR[OTHER[d]])
        with self.sessions('persist'):
            self.check(detail=True)
            for d in LABELS:
                require(all(m[2] for m in self.active[d]['messages'] if m[1]=='incoming'),'read restart')
            self.old={d:self.active.pop(d) for d in LINKS}
            retired_names={d:self.names[d] for d in LINKS}
        with self.sessions('revoked',ROOTS):
            for d in ROOTS:
                r=self.call(d,'revoke',device=self.old[PAIR[d]]['device'],detail=True)
                self.roster(d,r,3,1)
            for d in ROOTS:
                for start in range(0,self.count,5):
                    self.talk(d,min(5,self.count-start))
        with self.sessions('old',LINKS):
            for d in LINKS:self.denied(d)
        self.next_store(LINKS)
        with self.sessions('rebind'):
            for d in ROOTS:self.link(d,4)
        with self.sessions('after'):
            self.check(detail=True)
            for d in LINKS:self.talk(d)
            self.check(detail=True)
        self.names.update(retired_names)
        with self.sessions('final-old',LINKS):
            for d in LINKS:self.denied(d)
        print('complete',len(self.ids),flush=True)

def main(history_batch=None,extra_sources=(),*,security=False):
    parser=argparse.ArgumentParser()
    parser.add_argument('work',type=Path)
    parser.add_argument('out',type=Path)
    where=parser.add_mutually_exclusive_group(required=True)
    where.add_argument('--host',action='store_true')
    where.add_argument('--vm',type=int)
    parser.add_argument('--probe',action='store_true')
    parser.add_argument('--previous')
    args=parser.parse_args()
    out=args.out.resolve()
    work=args.work.resolve(strict=True)
    require(out.is_relative_to(BASE) and not out.exists(),'fresh evidence')
    require(work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') and work.name.startswith('Envelope-D7-' if security else 'Envelope-D5-' if history_batch else 'Envelope-D3-'),'isolated workspace')
    files,binary,etcd=bundle(work,release_relay=bool(history_batch))
    apk=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
    checksum=sha(apk) if args.vm else None
    if args.vm:
        live.assert_slot(1800)
        with zipfile.ZipFile(apk) as z:
            require(digest(z.read('lib/arm64-v8a/libenvelope_ffi.so'))==sha(work/'stripped.so'),'APK native library')
        for d in live.PHONES:live.guard_phone(lab.read(lab.PROFILE),d,1800)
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
        batch=(history_batch or SyncBatch)(out,local,lab.read(lab.PROFILE),LABELS if args.vm else [],checksum)
        batch.count=20 if args.vm else 2
        batch.lifecycle_only=False
        if args.vm:
            batch.vm=live.VM(batch.profile,'live'+str(args.vm))
            cleanup.callback(batch.vm.close)
            batch.host,batch.peer=live.HOST,live.VM_HOST
            batch.ips['V-W']=live.VM_HOST
        sources=[*HERE.glob('*.py'),*HERE.glob('*.cs'),*HERE.glob('*.dart'),HERE.parent/'groups/groups.py',
                 *[NET/name for name in ['run.py','mixed.py','four.py','Program.cs','android/prepare.py','android/net01.dart']],
                 run.ROOT/'scripts/acceptance_lab.py',run.ROOT/'scripts/acceptance_live.py',*extra_sources]
        frozen=dict(files=files,apk=checksum,relay=sha(binary),etcd=sha(etcd),
            source={str(t.relative_to(run.ROOT)):sha(t) for t in sources})
        if args.vm and not args.probe:
            require(frozen==lab.read(out.parent/'freeze.json'),'candidate changed')
        write_new(out/'candidate.json',dict(frozen=frozen,vm=args.vm,at=dt.datetime.now(lab.CHINA).isoformat(),probe=args.probe))
        try:
            if args.vm:
                run.deploy(batch,files)
                if args.probe:batch.install(apk,args.previous)
            batch.guard('zero')
            batch.init()
            batch.guard('begin')
            if not args.probe:
                os.environ['ENVELOPE_GROUP_LAB']='four'
                folder=Path(tempfile.mkdtemp(prefix='read-interop-',dir=work))
                # Long D5 sessions can outlast the five-minute request window.
                # Timestamp exact guard bytes on the server while they are fresh.
                if history_batch:
                    os.environ['ENVELOPE_D4_AUDIT']='1'
                try:
                    run.serve(batch,binary,etcd,folder,['D7' if security else 'D5' if history_batch else 'D3'])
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
