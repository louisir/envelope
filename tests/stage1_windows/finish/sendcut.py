"""One maximum-size sender, separate receiving sessions to avoid idle timeouts."""
from rounds import OTHER, Local, require, uuid, s
import json
from pathlib import Path
import psutil
import datetime
import time


from reverse_round import sender_tls


from rounds import APP
from barrier import Boundary


def plan(folder):
    return {'waSend':'U-W','awSend':'V-A'}[folder.name.split('_',1)[0]]


def interrupted_send(b,sender,size,seed):
    """Cut before 382. A separate recording relay checks the exact retry IDs."""
    mobile=sender in b.phones
    host,peer=(s.live.HOST,b.ips[sender]) if mobile else ('127.0.0.1','127.0.0.1')
    old=b.urls[sender]
    gate=Boundary(b,sender,'/envelopes',382,False)
    audit=Boundary(b,sender,'/envelopes',385,True)
    prefix=('https' if mobile else 'http')+'://'+host+':'
    try:
        with s.endpoint(host,peer,gate.serve) as port:
            b.urls[sender]=prefix+str(port)+'/'
            with b.sessions('stage',[sender]):
                job=b.workers[sender]
                b.call(sender,'state')
                q=dict(op='file',key=b.key_for(OTHER[sender]),size=size,seed=seed)
                b.log('command',dict(actor=sender,**q))
                job.events.clear()
                job.send(json.dumps(q))
                try:
                    if mobile:
                        end=time.monotonic()+900
                        while not gate.hit.wait(.9):
                            require(job.proc.poll() is None and time.monotonic()<end,'sender stopped early')
                            job.read()
                            require(not any('reply' in r for r in job.events),'ended before boundary')
                        s.live.guard_phone(b.profile,sender,120)
                        require(s.live.APP==APP,'package')
                        s.live.adb(b.profile,sender,'shell','am','force-stop',APP,timeout=10)
                    else:
                        require(isinstance(job,Local) and job.local,'local sender only')
                        seen=0
                        while seen<381:
                            event=job.until('http')
                            if event['http'].endswith('/envelopes'):
                                require(event['status']==200,'store')
                                seen+=1
                        require(gate.hit.wait(24) and job.proc.poll() is None,'boundary')
                        job.proc.kill()
                        job.proc.wait(timeout=12)
                    job.interrupted=True
                    b.log('staged',dict(actor=sender,posts=list(gate.posts)))
                finally:
                    gate.release.set()
        b.guard('sender-restart')
        require(not gate.failed and [x['status'] for x in gate.posts]==[200]*381+[None],'stored prefix')
        b.ctx,b.pin=sender_tls(b.local)
        with s.endpoint(host,peer,audit.serve) as port:
            b.urls[sender]=prefix+str(port)+'/'
            with b.sessions('restart',[sender]):
                before=b.call(sender,'state')
                require(len(before['messages'])==1,'one outgoing file')
                ids=b.capture(sender,before,n=128)
                require(all(v[2]!='delivered' for v in ids.values()),'early delivery')
                b.flush(sender,ids)
        b.log('retried',dict(actor=sender,posts=audit.posts))
        stored={x['id'] for x in gate.posts[:-1]}
        require(len(stored)==381 and stored<ids.keys() and gate.posts[-1]['id'] in ids.keys()-stored
                and len(audit.posts)==3 and all(x['status']==200 for x in audit.posts) and
                {x['id'] for x in audit.posts}==ids.keys()-stored,'retry changed identity')
        return ids
    finally:
        b.urls[sender]=old


def maximum(b):
    sender=plan(b.out)
    size=64*1024**2
    require(psutil.virtual_memory().available>12*1024**3,'host memory')
    if b.vm:
        require(s.space.vm_reading(b.vm)['margin_bytes']>512*1024**2,'receiver space')
    # Also check the guard while a single long transfer produces HTTP events.
    previous=b.log
    checked=time.monotonic()
    def sample(role,data):
        nonlocal checked
        previous(role,data)
        if 'http' not in data or time.monotonic()-checked<50:
            return
        checked=time.monotonic()
        readings={'host':s.space.local_reading(b.local),'work':s.space.local_reading(b.out)}
        if b.vm:
            readings['vm']=s.space.vm_reading(b.vm)
            for u in b.phones:
                s.live.guard_phone(b.profile,u,180)
                readings[u]=s.space.phone_reading(s.live.adb(b.profile,u,'shell','df -k /data'),u)
        previous('capacity',dict(readings=readings,at=datetime.datetime.now(s.lab.CHINA).isoformat()))
        require(all(v['margin_bytes']>256*1024**2 for v in readings.values()),'large space')
    b.log=sample
    b.start()
    b.ctx,b.pin=sender_tls(b.local)
    seed=uuid.uuid4().hex
    b.log('source',dict(actor=sender,seed=seed,size=size))
    ids=interrupted_send(b,sender,size,seed)
    b.guard('large-sent')
    for t in (d for d in ('U-W','V-A','U-A','V-W') if d!=sender):
        if b.vm:
            # The previous workers have exited. Each new session pins a new
            # short-lived test certificate before opening any connection.
            b.ctx,b.pin=s.run.tls(b.local)
        acked=0
        with b.sessions('receive-'+t,[t]):
            b.remaining=None
            for _ in range(40):
                r=b.call(t,'pull')
                stats=r['sync']
                acked+=stats.get('Acknowledged',stats.get('acked',0))
                require(0<=acked<=128,'ack count')
                if len(r['received'])==128 and len(r['messages'])==1:
                    if 'Acknowledged' in stats and acked<128:
                        b.remaining=128-acked
                        b.before=r
                        time.sleep(.2)
                        continue
                    break
            require(acked==128 and len(r['received'])==128 and len(r['messages'])==1,'file '+t)
            b.remaining=None
            final=b.call(t,'pull')
            require(final['sync'].get('Pulled',final['sync'].get('pulled'))==0 and
                    r['messages']==final['messages'],'empty after receipts')
        b.guard('large-'+t)
    b.ctx,b.pin=s.run.tls(b.local)
    with b.sessions('receipts',[sender]):
        b.delivered(sender,ids)
    if b.vm:
        b.ctx,b.pin=s.run.tls(b.local)
    b.finish()


if __name__=='__main__':
    import sys
    from rounds import Batch, HERE, Phone, write_new
    out=Path(sys.argv[2]).resolve()
    frozen=s.lab.read(out.parent/'freeze.json')
    sources=[s.run.ROOT/k for k in frozen['source']]
    require('--vm' in sys.argv and '--probe' not in sys.argv and
            all(s.sha(p)==frozen['source'][str(p.relative_to(s.run.ROOT))] for p in sources),'candidate')
    def manifest(path,data):
        if path.name=='candidate.json':
            files=[HERE/'reverse_round.py',HERE/'sendcut.py',HERE/'sendcut_review.py',HERE/'barrier.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario=out.name.split('_',1)[0],extra={str(p.relative_to(s.run.ROOT)):s.sha(p) for p in files})
        write_new(path,data)
    class LargePhone(Phone):
        def until(self,field):
            if field!='reply':
                return super().until(field)
            self.events.clear()
            deadline=time.monotonic()+(1080 if self.role=='V-A' and self.batch.case in ('stage','restart') else 540)
            while time.monotonic()<deadline:
                self.read()
                for event in self.events:
                    if field in event:
                        return event
                if self.proc.poll() is not None:
                    break
                time.sleep(.8)
            raise RuntimeError('no reply from '+self.role)

    class Large(Batch):
        remaining=None

        def launch(self,d,label,/,**cfg):
            if d in self.phones:
                return LargePhone(self,d,label,**cfg)
            worker=super().launch(d,label,**cfg)
            if self.vm and d=='V-W':
                worker.proc.settimeout(300)
            return worker

        def delivered(self,d,ids):
            for _ in range(16):
                r=self.call(d,'poll')
                if all(r['sent'][i][2]=='delivered' for i in ids):
                    return
                time.sleep(1)
            raise RuntimeError('missing terminal '+d)

        def check_sync_result(self,d,op,r):
            if self.remaining is None:
                return super().check_sync_result(d,op,r)
            stats=r['sync']
            require(op=='pull' and stats['Imported']==stats['Quarantined']==0 and
                    stats['Pulled']==stats['Duplicates']==self.remaining and
                    0<stats['Acknowledged']<=self.remaining and
                    r['messages']==self.before['messages'] and r['received']==self.before['received'],
                    'changed under redelivery')

        def scenario(self):
            maximum(self)
    s.write_new=manifest
    s.main(Large,sources,security=True)

