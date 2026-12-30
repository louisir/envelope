"""D2. Four single-account clients, fresh stores, LAN and isolated HA mailbox."""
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

HERE=Path(__file__).resolve().parent
NET=HERE.parent/'net01'
sys.path.insert(0,str(NET))
import mixed
from four import LABELS, Four, bundle, run, live, lab, space, sha, digest, require, write_new, endpoint, normalized
from mixed import Phone, Worker

APP='com.iamlouis.envelope.grp02'
mixed.APP=live.APP=APP
mixed.COMPONENT=APP+'/com.iamlouis.envelope.Net01'
BASE=run.ROOT/'artifacts/acceptance'
MOBILE=set(live.PHONES)


class GroupPhone(Phone):
    # Only private files in the freshly allocated instrumentation session.
    def send(self,cmd):
        dest=self.path+'/cmd'+str(self.command)
        self.private('test ! -e '+dest+' && cat > '+dest+'.tmp && mv '+dest+'.tmp '+dest,cmd.encode())
        self.command+=1

    def read(self):
        offset=getattr(self,'offset',0)
        path=self.path+'/events'
        # Android toybox versions disagree on the start index of tail -c +N.
        # Slice bytes on the controller and never consume an incomplete line.
        data=self.private(f'if test -f {path}; then cat {path}; fi')
        require(len(data)>=offset,'event log truncated')
        raw=data[offset:]
        for line in raw.splitlines(keepends=True):
            if not line.endswith(b'\n'):
                break
            self.offset=getattr(self,'offset',0)+len(line)
            event=json.loads(line)
            self.batch.log(self.role,event)
            self.events.append(event)
            require('error' not in event,'android error '+self.role)

    def until(self,field):
        self.events.clear()
        start=time.monotonic()
        while time.monotonic()-start<85:
            self.read()
            for event in self.events:
                if field in event:return event
            if self.proc.poll() is not None:break
            time.sleep(.12)
        raise RuntimeError('no '+field+' from '+self.role)

class GroupBatch(Four):
    accounts=False
    def launch(self,d,label,/,**cfg):
        if d in self.phones:return GroupPhone(self,d,label,**cfg)
        return Worker(self,self.vm if d=='V-W' else None,label,**cfg)

    def init(self):
        self.card={}
        self.direct=set()
        self.direct_bindings={}
        self.names={d:uuid.uuid4().hex for d in LABELS}
        for d in LABELS:
            with self.launch(d,d,mode='init',name=self.names[d]) as c:
                card=c.until('empty')
                require(card['empty'] and card['KeyId']==json.loads(card['contact'])['key_id'],'identity')
                self.card[d]=card
        self.key={d:c['KeyId'] for d,c in self.card.items()}
        require(len(set(self.key.values()))==4,'independent identities')
        write_new(self.out/'devices.json',dict(keys=self.key,real=bool(self.vm),stores=self.names))

    @contextlib.contextmanager
    def opened(self,devices=LABELS):
        self.workers={}
        self.seq=dict.fromkeys(LABELS,0)
        with contextlib.ExitStack() as stack:
            try:
                for d in devices:
                    job=stack.enter_context(self.launch(d,d,mode='groups',name=self.names[d],
                        url=self.urls[d],pin=self.pin,case='groups',cluster=self.cluster,admin=self.admin,
                        local_ip=self.ips.get(d,live.HOST),peer=live.HOST,
                        contacts=[c for other,c in self.card.items() if other!=d]))
                    self.workers[d]=job
                    require(job.until('ready')['ready']==self.key[d],'reopen identity')
                yield
            finally:
                for job in self.workers.values():
                    with contextlib.suppress(Exception):job.send('stop')

    def command(self,d,op,*,to=(),negative=False,**data):
        if self.vm:
            live.assert_slot(230)
            for u in live.PHONES:live.check_phone(self.profile,u,180)
            if time.monotonic() >= getattr(self,'sample_at',0):
                readings={'host':space.local_reading(self.local),'work':space.local_reading(self.out),
                          'vm':space.vm_reading(self.vm)}
                for u in live.PHONES:
                    # check_network also calls guard_phone. It waits for the
                    # short shared USB maintenance lock and checks reservations
                    # and foreground jobs again before touching the device.
                    require(live.check_network(self.profile,u,200)==self.ips[u],'network changed')
                    readings[u]=space.phone_reading(live.adb(self.profile,u,'shell','df -k /data'),u)
                self.log('capacity',dict(readings=readings,at=dt.datetime.now(lab.CHINA).isoformat()))
                require(all(v['margin_bytes']>256*1024**2 for v in readings.values()),'space')
                self.sample_at=time.monotonic()+30
        req=dict(op=op,to=[self.key[t] for t in to],**data)
        self.log('command',dict(actor=d,negative=negative,**req))
        job=self.workers[d]
        job.send(json.dumps(req))
        r=job.until('reply')['reply']
        require(r['seq']==self.seq[d], 'out of order')
        self.seq[d]+=1
        require(('denied' in r)==negative, f'{d} {op} refusal: {r.get("denied","unexpected success")}')
        require(not any(r.get(k) for k in ['skipped','duplicates','quarantined','deferred_remaining']), 'inbox rejected')
        self.check_sync_result(d,op,r)
        return r

    def check_sync_result(self,d,op,r):
        require(not r.get('sync',{}).get('Duplicates'), 'duplicate message')

    def turn(self,actor,op,*,targets=(),**kwargs):
        print(self.case,actor,op,flush=True)
        answer=self.command(actor,op,inventory=True,**kwargs)
        current=answer['sent']
        fresh={k:v for k,v in current.items() if k not in self.ids and k not in self.direct}
        direct={k for k,v in fresh.items() if v[1].replace('_','')=='localpending' and v[2]=='delivered'}
        self.direct.update(direct)
        for item in answer.get('direct',[]):
            binding=normalized(item['binding'])
            eid=binding['envelope_id']
            if eid in direct:self.direct_bindings[eid]=binding
        require(set(self.direct_bindings)==self.direct,'missing direct source binding')
        self.ids.extend(k for k in fresh if k not in direct)
        actual=sorted(v[0] for v in fresh.values())
        expected=sorted(self.key[t] for t in targets)*(2 if op=='file' else 1)
        require(actual==sorted(expected) and all(k in direct or v[1]=='replicated' for k,v in fresh.items()),
                f'{actor}: {op} wrong targets/count {len(fresh)} expected {len(expected)}')
        gid=answer.get('id') or kwargs['id']
        results={actor:answer}
        for t in targets:
            results[t]=self.command(t,'pull',id=gid,inventory=True)
            got={k for k in results[t]['received'] if k in fresh}
            require(got=={k for k,v in fresh.items() if v[0]==self.key[t]},'wrong inbox '+t)
        poll=self.command(actor,'poll',id=gid)
        require(all(poll['sent'][k][2]=='delivered' for k in fresh),'result not delivered')
        self.log('turn',dict(actor=actor,action=op,id=gid,targets=targets,ids=list(fresh),direct=sorted(direct)))
        return gid,results

    def verify_roster(self,results,expected,active=True):
        for d,r in results.items():
            g=r.get('group')
            require(g is not None, 'missing group '+d)
            statuses={k:v[0] for k,v in g['members'].items()}
            require(statuses=={self.key[t]:s for t,s in expected.items()}, f'{d} status {list(statuses.values())} expected {list(expected.values())}')
            require(g['active']==active, 'activity mismatch '+d)
        require(len({r['group']['epoch'] for r in results.values()})==1,'epoch divergence')

    def run_case(self,case):
        self.case=case
        self.urls={d:self.local_url for d in LABELS}
        self.urls['V-W']=self.source_url
        with contextlib.ExitStack() as gates:
            for d in self.phones:
                port=gates.enter_context(endpoint(live.HOST,self.ips[d],self.bridge))
                self.urls[d]=f'https://{live.HOST}:{port}/'
            if self.lifecycle_only:
                self.lifecycle()
            else:
                self.scenario()

    def lifecycle(self):
        """Separate group IDs for decline and owner departure. No text matrix replay."""
        a,b,c,d=self.roles
        rest=[b,c,d]
        ids={}
        with self.opened():
            for policy in ('normal','verified','consensus'):
                gid,s=self.turn(a,'create',name='decline-'+policy,policy=policy,to=rest,targets=rest)
                self.verify_roster(s,{a:'active',b:'pending',c:'pending',d:'pending'})
                _,s=self.turn(d,'decline',id=gid,targets=[a,b,c])
                self.verify_roster(s,{a:'active',b:'pending',c:'pending',d:'left'})
                self.command(d,'text',id=gid,text='D2-declined',negative=True)
                _,s=self.turn(b,'accept',id=gid,targets=[a,c])
                self.verify_roster(s,{a:'active',b:'active',c:'pending',d:'left'})
                self.command(b,'avatar',id=gid,name='not-owner',negative=True)
                _,s=self.turn(a,'rename',id=gid,name='renamed-'+policy,targets=[b,c])
                require(all(v['group']['name']=='renamed-'+policy for v in s.values()),'rename')
                _,s=self.turn(a,'avatar',id=gid,name='avatar-'+policy,targets=[b,c])
                require(all(v['group']['avatar']=='avatar-'+policy for v in s.values()),'avatar')
                ids[gid]=('decline',policy)
                gid,s=self.turn(a,'create',name='owner-'+policy,policy=policy,to=rest,targets=rest)
                self.verify_roster(s,{a:'active',b:'pending',c:'pending',d:'pending'})
                _,s=self.turn(a,'leave',id=gid,targets=rest)
                self.verify_roster(s,{a:'left',b:'pending',c:'pending',d:'pending'},False)
                ids[gid]=('owner',policy)
        with self.opened():
            for gid,(kind,policy) in ids.items():
                final={t:self.command(t,'state',id=gid,inventory=True) for t in self.roles}
                if kind=='owner':
                    self.verify_roster(final,{a:'left',b:'pending',c:'pending',d:'pending'},False)
                else:
                    self.verify_roster({t:final[t] for t in [a,b,c]},{a:'active',b:'active',c:'pending',d:'left'})
                    require(final[d]['group']['members'][self.key[d]][0]=='left','decline persisted')
                    require(all(final[t]['group']['name']=='renamed-'+policy and
                                final[t]['group']['avatar']=='avatar-'+policy for t in [a,b,c]),'metadata')
            self.verify_inventory(final)
        print('completed lifecycle',self.roles[0],len(self.ids),flush=True)

    def scenario(self):
        a,b,c,d=self.roles
        one=[a,b,c]
        group=[a,b,c,d]
        policy=self.policy
        title='lab-'+policy
        with self.opened():
            self.command(a,'create',name=title,policy=policy,to=[b],negative=True)
            gid,s=self.turn(a,'create',name=title,policy=policy,to=[b,c],targets=[b,c])
            self.verify_roster(s,{a:'active',b:'pending',c:'pending'})
            self.command(c,'text',id=gid,text='D2-pending',negative=True)
            _,s=self.turn(b,'accept',id=gid,targets=[a,c])
            self.verify_roster(s,{a:'active',b:'active',c:'pending'})
            self.command(b,'rename',id=gid,name='denied',negative=True)
            self.command(b,'remove',id=gid,to=[c],negative=True)
            _,s=self.turn(c,'accept',id=gid,targets=[a,b])
            self.verify_roster(s,dict.fromkeys(one,'active'))
            _,s=self.turn(a,'invite',id=gid,targets=[b,c,d],to=[d])
            self.verify_roster(s,{a:'active',b:'active',c:'active',d:'pending'})
            _,s=self.turn(d,'accept',id=gid,targets=one)
            if policy=='consensus':
                self.verify_roster(s,{a:'active',b:'active',c:'active',d:'accepted'})
                self.command(d,'text',id=gid,text='D2-notadmitted',negative=True)
                _,s=self.turn(b,'endorse',id=gid,to=[d],targets=[a,c,d])
            self.verify_roster(s,dict.fromkeys(group,'active'))
            if policy=='verified':
                for t in group:
                    for u in group:
                        if u!=t:self.command(t,'untrust',id=gid,to=[u])
                    self.command(t,'text',id=gid,text='D2-nobody',negative=True)
        with self.opened():
            states={t:self.command(t,'state',id=gid) for t in group}
            self.verify_roster(states,dict.fromkeys(group,'active'))
            if policy=='verified':
                for t in group:
                    members=states[t]['group']['members']
                    require(all(members[self.key[u]][1]=='unverified' for u in group if t!=u),'trust restart')
                    self.command(t,'text',id=gid,text='D2-nobody',negative=True)
                    states[t]=self.command(t,'trust',id=gid,to=[group[group.index(t)^1]])
            for sender in group:
                targets=[t for t in group if sender!=t]
                if policy=='verified':
                    members=states[sender]['group']['members']
                    targets=[t for t in targets if members[self.key[t]][1]=='verified']
                    require(len(targets)==1,'local trust')
                text='D2-'+uuid.uuid4().hex
                self.turn(sender,'text',id=gid,text=text,targets=targets)
                for t in group:
                    r=self.command(t,'state',id=gid)
                    hits=[row for row in r['group']['texts'] if row[0]==text]
                    require(len(hits)==int(t==sender or t in targets) and
                        (not hits or hits[0][1]==('outgoing' if t==sender else 'incoming')),t+' text count')
            _,s=self.turn(a,'remove',id=gid,to=[d],targets=[b,c,d])
            self.verify_roster(s,{a:'active',b:'active',c:'active',d:'removed'})
            self.command(d,'text',id=gid,text='D2-removed',negative=True)
            self.turn(a,'text',id=gid,text='D2-after-remove',targets=[b] if policy=='verified' else [b,c])
            _,s=self.turn(c,'leave',id=gid,targets=[a,b])
            self.verify_roster(s,{a:'active',b:'active',c:'left',d:'removed'},False)
        with self.opened():
            final={t:self.command(t,'state',id=gid,inventory=True) for t in group}
            self.verify_roster({t:final[t] for t in one},{a:'active',b:'active',c:'left',d:'removed'},False)
            require(final[d]['group']['members'][self.key[d]][0]=='removed','removed persisted')
            self.verify_inventory(final)
        print('completed',self.case,len(self.ids),flush=True)

    def verify_inventory(self,final):
        expected=sorted([*self.ids,*self.direct])
        require(sorted(k for r in final.values() for k in r['received'])==expected,'receipt inventory')
        require(sorted(k for r in final.values() for k,v in r['sent'].items() if v[2]=='delivered')==expected,'sent inventory')

def main(files_batch=None,extra_sources=()):
    parser=argparse.ArgumentParser()
    parser.add_argument('work',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('owner',choices=('W','A'))
    parser.add_argument('policy',choices=('normal','verified','consensus'))
    where=parser.add_mutually_exclusive_group(required=True)
    where.add_argument('--host',action='store_true')
    where.add_argument('--vm',type=int)
    parser.add_argument('--probe',action='store_true')
    parser.add_argument('--lifecycle',action='store_true',help='all three policies, decline and owner leave only')
    parser.add_argument('--previous')
    args=parser.parse_args()
    out=args.out.resolve()
    work=args.work.resolve(strict=True)
    require(out.is_relative_to(BASE) and not out.exists(),'fresh evidence')
    prefix='Envelope-D5-' if files_batch else 'Envelope-D2-'
    require(work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') and work.name.startswith(prefix),'isolated workspace')
    if files_batch:
        require(not args.lifecycle and args.owner=='W' and args.policy=='normal','file fixture')
    files,binary,etcd=bundle(work,release_relay=bool(files_batch))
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
        batch=(files_batch or GroupBatch)(out,local,lab.read(lab.PROFILE),LABELS if args.vm else [],checksum)
        batch.policy=args.policy
        batch.lifecycle_only=args.lifecycle
        batch.roles=['U-W','V-A','V-W','U-A'] if args.owner=='W' else ['U-A','V-W','V-A','U-W']
        if args.vm:
            batch.vm=live.VM(batch.profile,'live'+str(args.vm))
            cleanup.callback(batch.vm.close)
            batch.host,batch.peer=live.HOST,live.VM_HOST
            batch.ips['V-W']=live.VM_HOST
        frozen=dict(files=files,apk=checksum,relay=sha(binary),etcd=sha(etcd),
            source={str(t.relative_to(run.ROOT)):sha(t) for t in [*HERE.glob('*.py'),*HERE.glob('*.cs'),*HERE.glob('*.dart'),NET/'run.py',NET/'mixed.py',*extra_sources]})
        if args.vm and not args.probe:
            prior=lab.read(out.parent/'freeze.json')
            require(frozen==prior,'candidate changed')
        write_new(out/'candidate.json',dict(frozen=frozen,vm=args.vm,at=dt.datetime.now(lab.CHINA).isoformat(),policy='lifecycle' if args.lifecycle else batch.policy,roles=batch.roles,probe=args.probe))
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
                run.serve(batch,binary,etcd,folder,[args.owner+'-'+args.policy])
        finally:
            if args.vm:
                live.require_idle_windows(out,batch.vm)
                require(batch.vm.ps("""@(Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" |
                  Where-Object {$_.CommandLine -like '*Envelope.Windows.Acceptance.dll*'}).Count""").strip()=='0','VM idle')
            batch.guard('end')
            write_new(out/'retired.json',dict(at=dt.datetime.now(lab.CHINA).isoformat(),phones=batch.phones,vm=bool(batch.vm)))
        if args.vm and args.probe:write_new(out.parent/'freeze.json',frozen)

if __name__=='__main__':main()
