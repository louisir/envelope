"""One maximum-size sender, separate receiving sessions to avoid idle timeouts."""
from rounds import OTHER, Local, require, uuid, s
import json
from pathlib import Path
import psutil
import datetime
import time


from reverse_round import sender_tls


def plan(folder):
    tag=folder.name.split('_',1)[0]
    return {'awCut':('V-A','U-W',0),'waSmall':('U-W',None,-1),
            'awSmall':('V-A',None,-1)}[tag]


def maximum(b):
    sender,cut,delta=plan(b.out)
    size=64*1024**2+delta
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
    with b.sessions('stage',[sender]):
        r=b.call(sender,'file',key=b.key_for(OTHER[sender]),size=size,seed=seed)
        ids=b.capture(sender,r,n=128)
        require(len(ids)==384,'segments')
        if not all(v[1]=='replicated' for v in ids.values()):
            b.flush(sender,ids)
    b.guard('large-sent')
    for t in (d for d in ('U-W','V-A','U-A','V-W') if d!=sender):
        if b.vm:
            # The previous workers have exited. Each new session pins a new
            # short-lived test certificate before opening any connection.
            b.ctx,b.pin=s.run.tls(b.local)
        acked=0
        if t==cut:
            with b.sessions('partial',[t]):
                # The next page cannot be requested until the previous
                # page and cursor are durable. Interrupt this local worker
                # before it can consume all pages or send a signature.
                job=b.workers[t]
                require(t=='U-W' and isinstance(job,Local) and job.local,'not local')
                job.send(json.dumps({'op':'pull','to':[]}))
                pages=0
                while pages<2:
                    evt=job.until('http')
                    require(not evt['http'].endswith('/results'),'already acknowledging')
                    if evt['http'].endswith('/pull'):
                        require(evt['status']==200,'failed page')
                        pages+=1
                require(job.proc.poll() is None,'worker lost')
                job.proc.kill()
                job.proc.wait(timeout=12)
                job.interrupted=True
                b.log('boundary',dict(pages=pages,actor=t,stopped=True))
            b.guard('partial-restart')
        with b.sessions('receive-'+t,[t]):
            b.remaining=None
            if t==cut:
                saved=b.call(t,'state')
                require(not saved['messages'] and 0<len(saved['received'])<128 and
                        set(saved['received'])<={i for i,v in ids.items() if v[0]==saved['key']},
                        'partial state not durable')
                b.resume=saved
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
            files=[HERE/'reverse_round.py',HERE/'matrix.py',HERE/'matrix_review.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario=out.name.split('_',1)[0],extra={str(p.relative_to(s.run.ROOT)):s.sha(p) for p in files})
        write_new(path,data)
    class LargePhone(Phone):
        def until(self,field):
            if field!='reply':
                return super().until(field)
            self.events.clear()
            deadline=time.monotonic()+(1080 if self.role=='V-A' and self.batch.case=='stage' else 540)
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
        resume=None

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
            if self.resume is not None:
                saved,self.resume=self.resume,None
                stats=r['sync']
                require(d=='U-W' and op=='pull' and stats['Quarantined']==0 and
                        0<=stats['Duplicates']<=len(saved['received']) and
                        stats['Imported']==128-len(saved['received']) and
                        stats['Pulled']==stats['Imported']+stats['Duplicates'] and
                        set(saved['received'])<set(r['received']) and
                        len(set(r['received']))==128 and len(r['messages'])==1,'resume changed file')
                return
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

