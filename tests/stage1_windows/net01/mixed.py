"""NET-01: single-device mixed-platform diagnostics, dedicated instrumentation only."""
import argparse
import contextlib
import datetime as dt
import json
import msvcrt
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid
import zipfile

import run
from run import Batch, Worker, ROOT, live, lab, space, sha, write_new, require, endpoint, digest
from scripts.acceptance_cases import check_delivery

APP='com.iamlouis.envelope.net01'
COMPONENT=APP+'/com.iamlouis.envelope.Net01'
PAIRS={'W-A':('U-W','U-A'),'A-W':('U-A','U-W'),'A-A':('U-A','V-A')}
MOBILE=set(live.PHONES)


def pascal(b):
    return {''.join(p.capitalize() for p in k.split('_')):v for k,v in b.items()}


class Phone:
    def __init__(self,batch,device_label,role,**cfg):
        self.batch,self.device,self.role=batch,device_label,role
        self.events=[]
        self.index=self.command=0
        self.session=uuid.uuid4().hex
        self.cfg=dict(cfg,session=self.session)
        if 'local_ip' in self.cfg:
            self.cfg['self']=self.cfg.pop('local_ip')
        self.path='files/'+self.session

    def private(self,cmd,data=None):
        return live.private(self.batch.profile,self.device,cmd,data=data,timeout=10)

    def __enter__(self):
        profile=self.batch.profile
        d=self.device
        live.guard_phone(profile,d,140)
        require(not live.adb(profile,d,'shell','pidof '+APP+' || true').strip(),'active worker')
        self.private('mkdir -p files && test ! -e files/next && test ! -e '+self.path+
                     ' && cat > '+self.path+'.tmp && mv '+self.path+'.tmp files/next',
                     json.dumps(self.cfg).encode())
        self.proc=subprocess.Popen(['adb','-s',profile[d],'shell','am','instrument','-w',COMPONENT],
            creationflags=live.FLAGS,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        self.started=time.monotonic()
        self.batch.log(self.role,dict(session=self.session,mode=self.cfg['mode'],device=d))
        return self

    def send(self,cmd):
        require(cmd in ('pull','poll','stop'),'unexpected operation')
        if cmd!='stop':
            live.guard_phone(self.batch.profile,self.device,100)
        path=self.path+'/cmd'+str(self.command)
        self.private('test ! -e '+path+' && echo '+cmd+' > '+path+'.tmp && mv '+path+'.tmp '+path)
        self.command+=1

    def read(self):
        raw=self.private('if test -f '+self.path+'/events; then cat '+self.path+'/events; fi')
        lines=raw.splitlines(keepends=True)
        for line in lines[self.index:]:
            if not line.endswith(b'\n'):
                break
            self.index+=1
            original=json.loads(line)
            event=dict(original)
            if 'ack' in event:
                self.batch.log('ack',event['ack'])
            if 'wire' in event:
                self.batch.traces[self.batch.case].append(event['wire'])
                self.batch.log('wire',event['wire'])
            if 'staged' in event:
                event['staged']=pascal(event['staged'])
                event['body']=digest(self.cfg['text'].encode())
            for field in ('after','reopened','end','final','check'):
                if isinstance(event.get(field),dict) and event[field].get('binding'):
                    event[field]['binding']=pascal(event[field]['binding'])
            self.batch.log(self.role,event)
            self.events.append(event)
            require('error' not in event,'instrumentation error '+self.role)

    def until(self,field):
        while time.monotonic()-self.started < 99:
            ended=self.proc.poll() is not None
            self.read()
            for event in self.events:
                if field in event:
                    return event
            if ended:
                break
            time.sleep(.14)
        raise RuntimeError('missing instrumentation result '+field)

    def __exit__(self,kind,*args):
        if kind and self.proc.poll() is None:
            with contextlib.suppress(Exception):
                self.send('stop')
        output=self.proc.communicate(timeout=115)[0]
        ok=self.proc.returncode==0 and b'net01=complete' in output
        self.batch.log(self.role,dict(exit=0 if ok else 1,completed=ok,output_hash=digest(output)))
        if not kind:
            self.read()
            require(ok and any('complete' in e for e in self.events),'instrumentation did not finish')
        for _ in range(20):
            if not live.adb(self.batch.profile,self.device,'shell','pidof '+APP+' || true').strip():
                return
            time.sleep(.1)
        raise RuntimeError('instrumentation remained active')


class Mixed(Batch):
    def __init__(self,out,work,profile,devices,apk):
        super().__init__(out,work,None)
        self.devices=devices
        self.profile=profile
        self.approved={}
        self.apk=apk
        self.phones=sorted(set(devices)&MOBILE)
        self.ips={'U-W':live.HOST}

    def guard(self,phase):
        require(super().guard(phase) is True,'windows guard')
        for device in self.phones:
            ip=live.check_network(self.profile,device,180 if phase!='end' else 40)
            require(ip==self.ips.setdefault(device,ip) and len(set(self.ips.values()))==len(self.ips),'network changed')
            counts=space.phone_reading(live.adb(self.profile,device,'shell','df -k /data'),device)
            self.log('capacity',dict(device=device,phase=phase,counts=counts,at=dt.datetime.now(lab.CHINA).isoformat()))
            require(counts['margin_bytes']>256*1024**2,'mobile capacity')
            require(b'com.iamlouis.envelope.lab' not in live.adb(self.profile,device,'shell','ps -A -o NAME'),'old lab active')
            require(not live.adb(self.profile,device,'shell','pidof '+APP+' || true').strip(),'lab busy')
            if phase!='deploy':
                require(self.installed(device)==self.apk,'installed APK differs')
                live.private(self.profile,device,'test ! -e files/next')
        return True

    def installed(self,device):
        live.guard_phone(self.profile,device,45)
        listed=live.adb(self.profile,device,'shell','pm list packages '+APP).decode().splitlines()
        if not listed:
            return None
        require(listed==['package:'+APP],'ambiguous package')
        path=live.adb(self.profile,device,'shell','pm path '+APP).decode().strip()
        require(re.fullmatch(r'package:/data/app/[a-zA-Z0-9=_~./+-]+/base.apk',path) and APP in path and '..' not in path,
                'unexpected package')
        return live.adb(self.profile,device,'shell','sha256sum '+path[8:]).decode().split()[0]

    def install(self,apk,previous):
        require(self.guard('deploy') is True,'install guard')
        for device in self.phones:
            current=self.installed(device)
            if current and previous and current==previous:
                live.private(self.profile,device,'test ! -e files/next')
                self.log('upgrade',dict(device=device,previous=current))
            if current is None or (current==previous and current!=self.apk):
                live.android_install(self.profile,device,apk)
            require(self.installed(device)==self.apk,'refuse overlay')
            self.log('package',dict(device=device,sha256=self.apk))
        require(self.guard('zero') is True,'zero state')
        for device in self.phones:
            name=uuid.uuid4().hex
            with Phone(self,device,'fixture',mode='init',name=name,fixture=True) as worker:
                require(worker.until('empty')['empty'],'zero messages')
                sample=worker.until('offscreen')
                require(sample['id']==name and sample['offscreen']==sample['total']==1
                        and sample['body']==digest(('fixture-'+name).encode())
                        and len(sample['rgba_sha256'])==64,'offline render fixture')
            print(device,'isolated cold start and offline render OK',flush=True)

    def launch(self,d,label,**cfg):
        if d in MOBILE:
            return Phone(self,d,label,**cfg)
        return Worker(self,None,label,**cfg)

    def start(self,d,label,name):
        with self.launch(d,label,mode='init',name=name) as process:
            return process.until('empty')

    def recheck(self,d,label,cfg,render):
        if d in MOBILE:
            with Phone(self,d,label+'-check',mode='check',render=render,**cfg) as p:
                state=p.until('check')['check']
                self.log(label+'-reopen',state)
                image=p.until('offscreen') if render else None
                if image:
                    self.log('target-render',image)
                return state,image
        state=self.once(None,label+'-reopen','check',cfg['name'],'count')
        return state,self.once(None,'target-render','render',cfg['name'],'offscreen') if render else None

    def run_case(self,case):
        self.case=case
        self.traces[case]=[]
        src,dst=self.devices
        require(self.guard('begin') is True,'start')
        a,b=uuid.uuid4().hex,uuid.uuid4().hex
        sender=self.start(src,'source',a)
        recipient=self.start(dst,'target',b)
        require(sender['empty'] and recipient['empty'] and sender['KeyId']!=recipient['KeyId'],'pair')
        text='D1-'+a
        body=digest(text.encode())
        write_new(self.out/(case+'-intent.json'),dict(source=sender['KeyId'],target=recipient['KeyId'],
            source_device=sender['DeviceId'],target_device=recipient['DeviceId'],case=case,body=body,
            scope='single',excluded='all other identities',network='private LAN',roles=self.devices))
        with contextlib.ExitStack() as ports:
            urls={'U-W':self.local_url}
            for d in self.phones:
                port=ports.enter_context(endpoint(live.HOST,self.ips[d],self.bridge))
                urls[d]='https://'+live.HOST+':'+str(port)+'/'
            cfg=dict(case=case,cluster=self.cluster,admin=self.admin,pin=self.pin)
            def setup(d,other,name,peer):
                return dict(**cfg,name=name,contact=peer['contact'],device=peer['DeviceId'],url=urls[d],
                            host=self.ips[dst],local_ip=self.ips[d],peer=self.ips[other])
            rx_cfg=setup(dst,src,b,sender)
            if dst=='U-W':
                for kind in ('direct','route'):
                    rx_cfg[kind]=ports.enter_context(endpoint(live.HOST,self.ips[src],
                                        lambda s,k=kind:self.gate(k,s)))
            with self.launch(dst,'target',mode='listen',**rx_cfg) as rx:
                ready=rx.until('listening')
                require(ready['empty'],'fresh receiver')
                self.receiver=ready['listening']
                tx_cfg=dict(setup(src,dst,a,recipient),text=text,
                            direct=rx_cfg.get('direct',self.receiver),route=rx_cfg.get('route',ready.get('route')))
                for d in self.phones:
                    live.guard_phone(self.profile,d,125)
                with self.launch(src,'source',mode='send',**tx_cfg) as tx:
                    frozen=tx.until('staged')
                    binding=frozen['staged']
                    eid=binding['EnvelopeId']
                    require(binding['RecipientKeyId']==recipient['KeyId'] and binding['SenderKeyId']==sender['KeyId']
                            and frozen['logical']==eid and frozen['body']==body,'frozen identity')
                    sent=tx.until('end')['end']
                    require(sent['binding']==binding,'changed after send')
                    if case=='recovery':
                        require(sent['pending']=='Pending' and sent['retained'] and not sent['verified']
                                and any('blocked' in e for e in tx.events),'outage')
                        tx.send('stop')
                    else:
                        self.finish(tx,rx,binding,sent)
                if case=='recovery':
                    with self.launch(src,'source',mode='resume',original=eid,**tx_cfg) as retry:
                        require(retry.until('reopened')['reopened']==sent,'pending changed')
                        self.finish(retry,rx,binding,retry.until('end')['end'])
                rx.send('stop')
                original=rx.until('end')['end']
        left,_=self.recheck(src,'source',tx_cfg,False)
        right,image=self.recheck(dst,'target',rx_cfg,True)
        require(original==right and left['binding']==binding and left['verified'] and left['delivery']=='Delivered'
                and left['result'] and json.loads(left['result'])==json.loads(right['ack'])
                and right['ackId']==eid and right['ackHash']==binding['EnvelopeSha256'] and right['outcome']=='Delivered'
                and right['count']==left['count']==1 and left['id']==right['id']==eid and left['body']==right['body']==body
                and left['direction']=='Outgoing' and right['direction']=='Incoming' and not right['hidden']
                and left['self']==right['peer']==sender['KeyId'] and right['self']==left['peer']==recipient['KeyId'],
                'reopened delivery mismatch')
        require(image['offscreen']==image['total']==1 and image['id']==eid and image['body']==body,'render')
        wire=self.traces[case]
        require([w['via'] for w in wire]==(['direct'] if case=='direct' else ['direct','route'])
                and all(w['hash']==binding['EnvelopeSha256'] for w in wire),'wire')
        if case!='direct':
            require(any(e.get('http','').startswith('/v2/routes/') and e['status']==200 for e in tx.events),'discovery')
        attempts=[dict(envelope_id=eid,via=w['via'],result='confirmed' if w['result']=='returned' else w['result']) for w in wire]
        if case=='recovery':
            attempts.append(dict(envelope_id=eid,via='mailbox',result='failed'))
        if eid in self.ids:
            attempts.append(dict(envelope_id=eid,via='mailbox',result='confirmed'))
        proof=dict(sent=[dict(source=src,platform=src[-1],logical_id=eid,body_sha256=body,
                    targets=[dict(device=dst,platform=dst[-1],role='peer',envelope_id=eid)])],
            received=[dict(logical_id=eid,device=dst,envelope_id=eid,body_sha256=body,verified=True,
                reopened=True,ack_verified=left['verified'],stored=right['count'],displayed=image['offscreen'],
                false_success=False,attempts=attempts,pending_after_restart=case=='recovery')],
            real_devices=True,surface='flutter_offscreen' if dst in MOBILE else 'wpf_offscreen',formal_case_passed=False)
        check_delivery('NET-01_'+src[-1]+'-'+dst[-1]+'_single_'+case,proof)
        write_new(self.out/(case+'-delivery.json'),proof)
        print(src,dst,case,'checked',flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('build',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('direction',choices=[*PAIRS,'install','install-lg','install-moto'])
    parser.add_argument('cases',nargs='*')
    parser.add_argument('--previous-hash')
    args=parser.parse_args()
    install=args.direction.startswith('install')
    require(args.previous_hash is None or (install and re.fullmatch('[a-f0-9]{64}',args.previous_hash)),
            'previous hash is only valid for an upgrade')
    require((install and not args.cases) or (not install and args.cases and set(args.cases)<=set(run.CASES)
            and len(set(args.cases))==len(args.cases)),'cases')
    devices=PAIRS.get(args.direction,{'install-lg':['U-A'],'install-moto':['V-A']}.get(args.direction,sorted(MOBILE)))
    build=args.build.resolve(strict=True)
    root=build/'win'
    apk=build/'phone/build/app/outputs/flutter-apk/app-profile.apk'
    files={name:sha(root/'worker'/name) for name in run.FILES}
    binary,=(root/'rust/debug/deps').glob('ha_runtime-*.exe')
    etcd=ROOT/'target/tools/etcd-v3.6.14-windows-amd64/etcd.exe'
    with zipfile.ZipFile(apk) as z:
        require(digest(z.read('lib/arm64-v8a/libenvelope_ffi.so'))==sha(build/'stripped.so'),'apk native mismatch')
    out=args.out.resolve()
    require(out.is_relative_to(ROOT/'artifacts/acceptance') and not out.exists(),'new evidence')
    for path in [ROOT,build,Path(run.os.environ['TEMP'])]:
        require(space.local_reading(path)['margin_bytes']>512*1024**2,'capacity')
    live.APP=APP
    out.mkdir()
    with (Path.home()/'AppData/Local/EnvelopeAcceptance/execution.lock').open('rb') as lock:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        work=build/('batch-'+uuid.uuid4().hex)
        work.mkdir()
        for name in run.FILES:
            shutil.copyfile(root/'worker'/name,work/name)
            require(sha(work/name)==files[name],'local hash')
        batch=Mixed(out,work,lab.read(lab.PROFILE),devices,sha(apk))
        write_new(out/'candidate.json',dict(at=dt.datetime.now(lab.CHINA).isoformat(),cases=args.cases,
            vm_run=None,direction=args.direction,worker=files,apk=sha(apk),relay=sha(binary),etcd=sha(etcd),
            script=sha(Path(__file__)),controller=sha(Path(run.__file__)),source=sha(Path(__file__).with_name('Program.cs'))))
        try:
            if install:
                batch.install(apk,args.previous_hash)
            else:
                require(batch.guard('zero') is True,'initial')
                folder=Path(run.tempfile.mkdtemp(prefix='read-interop-',dir=build))
                run.serve(batch,binary,etcd,folder,args.cases)
        finally:
            if all(batch.installed(d)==batch.apk for d in batch.phones):
                require(batch.guard('end') is True,'end')
                write_new(out/'retired.json',dict(at=dt.datetime.now(lab.CHINA).isoformat(),idle=batch.phones,
                         pending_commands=0 if install or (out/'audit.json').exists() else None))


if __name__ == '__main__':
    main()
