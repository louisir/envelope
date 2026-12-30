"""One maximum-size sender, separate receiving sessions to avoid idle timeouts."""
from rounds import LABELS, OTHER, main, require, uuid, s
from pathlib import Path
import psutil
import datetime
import time


def sender_tls(folder):
    # This single mobile command can outlive the 10 minute test leaf.
    # Keep an ephemeral key and pin for this session only.
    import ssl
    import tempfile
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,'NET01 disposable')])
    now=datetime.datetime.now(datetime.timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now-datetime.timedelta(minutes=2))
          .not_valid_after(now+datetime.timedelta(minutes=19)).sign(key,hashes.SHA256()))
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory(dir=folder) as private:
        pem=Path(private)/'temporary.pem'
        with pem.open('xb') as stream:
            stream.write(cert.public_bytes(serialization.Encoding.PEM))
            stream.write(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
        ctx.load_cert_chain(str(pem))
    return ctx,cert.fingerprint(hashes.SHA256()).hex().upper()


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
    sender='V-A'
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
    for t in ('U-A','V-W','U-W'):
        if b.vm:
            # The previous workers have exited. Each new session pins a new
            # short-lived test certificate before opening any connection.
            b.ctx,b.pin=s.run.tls(b.local)
        acked=0
        if t=='U-A':
            with b.sessions('partial',[t]):
                partial=b.call(t,'pull')
                acked=partial['sync']['acked']
                require(0<acked<128 and len(partial['received'])==acked and
                        not partial['messages'],'partial file visible')
                job=b.workers[t]
                require(s.live.APP==APP and job.proc.poll() is None,'package')
                s.live.guard_phone(b.profile,t,180)
                s.live.adb(b.profile,t,'shell','am','force-stop',APP,timeout=10)
                job.interrupted=True
            b.guard('partial-restart')
        with b.sessions('receive-'+t,[t]):
            b.remaining=None
            if t=='U-A':
                saved=b.call(t,'state')
                require(not saved['messages'] and set(saved['received'])==set(partial['received']),
                        'partial state not durable')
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
    from rounds import APP
    frozen=s.lab.read(out.parent/'freeze.json')
    sources=[s.run.ROOT/k for k in frozen['source']]
    require('--vm' in sys.argv and '--probe' not in sys.argv and
            all(s.sha(p)==frozen['source'][str(p.relative_to(s.run.ROOT))] for p in sources),'candidate')
    def manifest(path,data):
        if path.name=='candidate.json':
            files=[HERE/'reverse_round.py',HERE/'reverse_review.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario='reverse',extra={str(p.relative_to(s.run.ROOT)):s.sha(p) for p in files})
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

