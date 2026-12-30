"""One maximum-size sender, separate receiving sessions to avoid idle timeouts."""
from rounds import LABELS, OTHER, main, require, uuid, s
from pathlib import Path
import psutil
import datetime
import time


def maximum(b):
    size=64*1024**2
    require(psutil.virtual_memory().available>12*1024**3,'host memory')
    if b.vm:
        require(s.space.vm_reading(b.vm)['margin_bytes']>768*1024**2,'receiver space')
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
    sender='U-W'
    seed=uuid.uuid4().hex
    b.log('source',dict(actor=sender,seed=seed,size=size))
    with b.sessions('stage',[sender]):
        r=b.call(sender,'file',key=b.key_for(OTHER[sender]),size=size,seed=seed)
        ids=b.capture(sender,r,n=128)
        require(len(ids)==384,'segments')
        if not all(v[1]=='replicated' for v in ids.values()):
            b.flush(sender,ids)
    b.guard('large-sent')
    for t in ('V-W','U-A','V-A'):
        if b.vm:
            # The previous workers have exited. Each new session pins a new
            # short-lived test certificate before opening any connection.
            b.ctx,b.pin=s.run.tls(b.local)
        with b.sessions('receive-'+t,[t]):
            b.remaining=None
            acked=0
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
    with b.sessions('receipts',[sender]):
        b.delivered(sender,ids)
    if b.vm:
        b.ctx,b.pin=s.run.tls(b.local)
    b.finish()


if __name__=='__main__':
    import sys
    from rounds import Batch, HERE, Phone, write_new
    out=Path(sys.argv[2]).resolve()
    last=s.lab.read(out.parent.parent/'v2/freeze.json')
    work=Path(sys.argv[1]).resolve(strict=True)
    files,relay,etcd=s.bundle(work,release_relay=True)
    require(s.sha(relay)==last['relay'] and s.sha(etcd)==last['etcd'] and
            files['envelope_ffi.dll']==last['files']['envelope_ffi.dll'],'native inputs')
    if '--probe' in sys.argv:
        require('--previous' in sys.argv and sys.argv[sys.argv.index('--previous')+1]==last['apk'],'origin')
    sources=[s.run.ROOT/p for p in last['source']]
    for p in sources:
        if p.name not in ('EnvelopeClientEngine.MultiDevice.cs','android_db_store.dart'):
            require(s.sha(p)==last['source'][str(p.relative_to(s.run.ROOT))],'baseline')
    core=s.run.ROOT/'apps/envelope_windows/Envelope.Windows.Core'
    sources.extend([HERE/'large_round.py',HERE/'large_review.py',HERE/'rounds.py',HERE/'barrier.py',
                    core/'Security/VaultBuffer.cs',core/'Security/WindowsSecureStore.cs',core/'Domain/HaDeliveryState.cs',
                    core/'Application/EnvelopeClientEngine.Ha.cs'])
    def manifest(path,data):
        if path.name=='candidate.json':
            data=dict(data,scenario='maximum',extra={})
        write_new(path,data)
    class LargePhone(Phone):
        def until(self,field):
            if field!='reply':
                return super().until(field)
            self.events.clear()
            deadline=time.monotonic()+300
            while time.monotonic()<deadline:
                self.read()
                for event in self.events:
                    if field in event:
                        return event
                if self.proc.poll() is not None:
                    break
                time.sleep(.45)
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

