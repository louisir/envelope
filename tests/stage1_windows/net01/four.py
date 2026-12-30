"""One fresh 2+2 roster, one logical text, three independently audited children."""
import argparse
import contextlib
import datetime as dt
import json
import msvcrt
from pathlib import Path
import shutil
import tempfile
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor

import run
from mixed import APP, Mixed, Phone
from run import ROOT, Worker, live, lab, space, require, write_new, sha, digest, endpoint

LABELS=('U-W','V-W','U-A','V-A')
DIRECTIONS=('W-W','W-A','A-W','A-A')


def normalized(binding):
    keys=('sender_key_id','recipient_key_id','operation_id','envelope_id','envelope_sha256','not_after')
    return {k:binding[k] if k in binding else binding[''.join(s.capitalize() for s in k.split('_'))] for k in keys}


def children(snapshot):
    items=snapshot['children']
    require(len(items)==3 and not snapshot['acks'],'unexpected sender state')
    indexed={normalized(row['binding'])['recipient_key_id']:row for row in items}
    require(len(indexed)==3,'duplicate device')
    return indexed


class Four(Mixed):
    accounts=True
    concurrent_receipts=True

    def launch(self,d,label,/,**cfg):
        if d in self.phones:
            return Phone(self,d,label,**cfg)
        return Worker(self,self.vm if d=='V-W' else None,label,**cfg)

    def run_case(self,case):
        self.case=case
        self.traces[case]=[]
        src,main='V-'+self.direction[0],'U-'+self.direction[-1]
        targets=[main]+[x for x in LABELS if x not in (main,src)]
        records={d:lab.read(self.members/(d+'.json')) for d in LABELS}
        names={d:uuid.uuid4().hex for d in LABELS}
        public={d:{'device':r['certificate']['device_contact'],'owner':r['root_contact']['key_id'],
                   'other':r['peer_contact']['key_id'],'roster':r['roster']} for d,r in records.items()}
        keys={d:v['device']['key_id'] for d,v in public.items()}
        require(len(set(keys.values()))==4,'distinct devices')
        for d,r in records.items():
            require(r['certificate']['device_id']==d and r['certificate'] in r['roster']['devices']
                    and sorted(x['device_id'] for x in r['roster']['devices'])==[d[0]+'-A',d[0]+'-W']
                    and r['peer_roster']==records['V-W' if d.startswith('U') else 'U-W']['roster'],
                    'unexpected membership')
        text='D1-'+names[src]
        write_new(self.out/'intent.json',dict(direction=self.direction,case=case,source=src,primary=main,
            targets=targets,body=digest(text.encode()),public=public,real_devices=bool(self.vm)))
        with contextlib.ExitStack() as gates:
            urls={d:self.local_url for d in LABELS}
            if self.vm:
                urls['V-W']=self.source_url
            for d in self.phones:
                port=gates.enter_context(endpoint(live.HOST,self.ips[d],self.bridge))
                urls[d]='https://'+live.HOST+':'+str(port)+'/'
            cfg={d:dict(name=names[d],label=d,cluster=self.cluster,url=urls[d],admin=self.admin,pin=self.pin,
                        primary=keys[main],case=case,local_ip=self.ips[d],peer=self.ips[main if d==src else src],
                        host=self.ips[main]) for d in LABELS}
            if main not in self.phones:
                for via in ('direct','route'):
                    cfg[main][via]=gates.enter_context(endpoint(self.ips[main],self.ips[src],
                        lambda s,kind=via:self.gate(kind,s)))
            with contextlib.ExitStack() as listeners:
                receivers={}
                for d in targets:
                    worker=listeners.enter_context(self.launch(d,d,mode='listen',member=records[d],**cfg[d]))
                    receivers[d]=worker
                    ready=worker.until('listening')
                    if d==main:
                        self.receiver=ready['listening']
                        require(self.receiver>0 and ready.get('cached'),'primary endpoint')
                        cfg[src].update(cached=ready['cached'],text=text)
                for d in self.phones:
                    live.guard_phone(self.profile,d,145)
                def finish(tx,snapshot):
                    items=children(snapshot)
                    for d in targets:
                        item=items[keys[d]]
                        tcp=d==main and case in ('direct','route')
                        if tcp:
                            require(item['delivery'].lower()=='delivered' and item['result'] and
                                    item['storage'].lower().replace('_','')=='localpending','direct result')
                        else:
                            require(item['storage'].lower()=='replicated' and item['delivery'].lower()=='pending'
                                    and item['retained'] and not item['result'],'mailbox not pending '+d)
                            self.ids.append(normalized(item['binding'])['envelope_id'])
                    # All recipients are live. Release their independent commands
                    # before observing any final state. The test relay measures
                    # actual overlap of the signed HTTP requests.
                    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
                        jobs=[pool.submit(receivers[d].send,
                              'stop' if d==main and case in ('direct','route') else 'pull')
                              for d in targets]
                        for job in jobs:
                            job.result()
                    for d in targets:
                        states[d]=receivers[d].until('multi')['multi']
                    tx.send('poll')
                    states[src]=tx.until('multi')['multi']
                states={}
                with self.launch(src,src,mode='send',member=records[src],**cfg[src]) as tx:
                    frozen=tx.until('frozen')
                    require(len(frozen['frozen'])==3 and
                        {normalized(b)['recipient_key_id'] for b in frozen['frozen']}=={keys[d] for d in targets},
                        'fanout mismatch')
                    sent=tx.until('sentState')['sentState']
                    if case=='recovery':
                        missing=children(sent)[keys[main]]
                        require(missing['retained'] and missing['delivery'].lower()=='pending' and not missing['result']
                                and any(e.get('blocked') for e in tx.events),'outage')
                        tx.send('stop')
                    else:
                        finish(tx,sent)
                if case=='recovery':
                    with self.launch(src,src,mode='resume',original=frozen['logical'],**cfg[src]) as retry:
                        require(retry.until('prior')['prior']==sent,'retry state changed')
                        finish(retry,retry.until('sentState')['sentState'])
        for d in LABELS:
            with self.launch(d,d+'-check',mode='check',render=d!=src,**cfg[d]) as worker:
                current=worker.until('multi')['multi']
                require(current==states[d],d+' changed on restart')
                if d in self.phones and d!=src:
                    image=worker.until('offscreen')
            if d!=src and d not in self.phones:
                with self.launch(d,d+'-render',mode='render',name=names[d]) as renderer:
                    image=renderer.until('offscreen')
            if d!=src:
                require(image['body']==current['body'] and image['total']==image['offscreen']==1,'display')
        print(self.direction,case,'all devices reopened',flush=True)


def bundle(work, *, release_relay=False):
    win=work/'win'
    worker={name:sha(win/'worker'/name) for name in run.FILES}
    require(worker['envelope_ffi.dll']==sha(win/'rust/release/envelope_ffi.dll'),'native library')
    profile='release' if release_relay else 'debug'
    binary,=(win/'rust'/profile/'deps').glob('ha_runtime-*.exe')
    etcd=ROOT/'target/tools/etcd-v3.6.14-windows-amd64/etcd.exe'
    return worker,binary,etcd


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('work',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('direction',choices=DIRECTIONS)
    parser.add_argument('case',choices=run.CASES)
    parser.add_argument('--vm-run',type=int)
    parser.add_argument('--local-only',action='store_true')
    args=parser.parse_args()
    require(bool(args.vm_run)!=args.local_only,'explicit inventory')
    work=args.work.resolve(strict=True)
    out=args.out.resolve()
    require(out.is_relative_to(ROOT/'artifacts/acceptance') and not out.exists(),'fresh output')
    files,binary,etcd=bundle(work)
    apk=None
    if args.vm_run:
        live.assert_slot(300)
        package=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
        apk=sha(package)
        with zipfile.ZipFile(package) as z:
            require(digest(z.read('lib/arm64-v8a/libenvelope_ffi.so'))==sha(work/'stripped.so'),'android ffi')
        frozen=lab.read(out.parent/'client-pair.json')
        require(frozen['worker']==files and frozen['apk']==apk and frozen['etcd']==sha(etcd)
                and frozen['relay']==sha(binary),'candidate mismatch')
        for name,value in frozen['instrumentation'].items():
            require(sha(Path(__file__).parent/name)==value,'controller changed')
    for path in [work,ROOT,Path(run.os.environ['TEMP'])]:
        require(space.local_reading(path)['margin_bytes']>1024**3,'space')
    live.APP=APP
    out.mkdir()
    with contextlib.ExitStack() as cleanup:
        lock=cleanup.enter_context((Path.home()/'AppData/Local/EnvelopeAcceptance/execution.lock').open('rb'))
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        profile=lab.read(lab.PROFILE)
        local=work/('batch-'+uuid.uuid4().hex)
        local.mkdir()
        for file,value in files.items():
            shutil.copyfile(work/'win/worker'/file,local/file)
            require(sha(local/file)==value,'copy')
        batch=Four(out,local,profile,LABELS if args.vm_run else [],apk)
        batch.direction=args.direction
        if args.vm_run:
            batch.vm=live.VM(profile,'live'+str(args.vm_run))
            cleanup.callback(batch.vm.close)
            batch.host,batch.peer=live.HOST,live.VM_HOST
            batch.ips['V-W']=live.VM_HOST
        else:
            batch.ips={k:live.HOST for k in LABELS}
        write_new(out/'candidate.json',dict(direction=args.direction,cases=[args.case],vm_run=args.vm_run,
            at=dt.datetime.now(lab.CHINA).isoformat(),worker=files,apk=apk,relay=sha(binary),etcd=sha(etcd),
            controller=sha(Path(__file__)),concurrent_receipts=batch.concurrent_receipts))
        try:
            if batch.vm:
                run.deploy(batch,files)
            batch.guard('zero')
            batch.guard('begin')
            folder=Path(tempfile.mkdtemp(prefix='read-interop-',dir=work))
            run.serve(batch,binary,etcd,folder,[args.case])
        finally:
            if batch.vm:
                live.require_idle_windows(out,batch.vm)
                require(batch.vm.ps("""@(Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" |
                    Where-Object {$_.CommandLine -like '*Envelope.Windows.Acceptance.dll*'}).Count""").strip()=='0','VM idle')
            batch.guard('end')
            write_new(out/'retired.json',dict(at=dt.datetime.now(lab.CHINA).isoformat(),
                phones=batch.phones,vm=bool(batch.vm),complete=(out/'audit.json').exists()))


if __name__=='__main__':
    main()
