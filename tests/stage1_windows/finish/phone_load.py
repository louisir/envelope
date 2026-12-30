"""Sample the dedicated Android worker during the existing 64 MiB transfer."""
import time
import re
from rounds import APP, Phone, s, require
from catchup import main
from guard_round import OTHER, uuid
import psutil
import datetime
import base64
import contextlib
import http.client
import http.server
import json
import threading

class ReceiptTap:
    def __init__(self,b,d):
        self.b,self.d=b,d
        self.seen=[]
        self.mutex=threading.Lock()
        self.secure=b.urls[d].startswith('https://')

    def respond(self,sock):
        fixture=self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass

            def body(self):
                limit=30*1024**2
                if self.headers.get('Transfer-Encoding','').lower()!='chunked':
                    n=int(self.headers.get('Content-Length','0'))
                    require(0<=n<=limit,'body')
                    return self.rfile.read(n)
                data=bytearray()
                while True:
                    n=int(self.rfile.readline(128).strip(),16)
                    require(0<=n<=limit-len(data),'chunk')
                    data.extend(self.rfile.read(n))
                    require(self.rfile.read(2)==b'\r\n','framing')
                    if not n:return bytes(data)

            def do_POST(self):
                require(self.path.startswith('/v2/'),'lab routes only')
                raw=self.body()
                with contextlib.closing(http.client.HTTPConnection(
                    '127.0.0.1',fixture.b.relay_port,timeout=60)) as conn:
                    conn.request(self.command,self.path,raw,{'Content-Type':'application/json'})
                    answer=conn.getresponse()
                    payload=answer.read()
                    kind=answer.getheader('Content-Type','application/json')
                    code=answer.status
                if self.path.endswith('/results'):
                    result=json.loads(base64.urlsafe_b64decode(json.loads(raw)['body_b64']+'==='))['result']
                    with fixture.mutex:
                        fixture.seen.append(dict(id=result['envelope_id'],outcome=result['outcome'],
                                                 rid=result['result_id'],status=code))
                self.send_response(code)
                self.send_header('Content-Type',kind)
                self.send_header('Content-Length',str(len(payload)))
                self.send_header('Connection','close')
                self.end_headers()
                self.wfile.write(payload)
            do_GET=do_POST
        with (self.b.ctx.wrap_socket(sock,server_side=True) if self.secure
              else contextlib.nullcontext(sock)) as stream:
            Handler(stream,None,None)





@contextlib.contextmanager
def tap(b,d):
    gate=ReceiptTap(b,d)
    saved=b.urls[d]
    host,peer=(s.live.HOST,b.ips[d]) if gate.secure else ('127.0.0.1','127.0.0.1')
    try:
        with s.endpoint(host,peer,gate.respond) as port:
            b.urls[d]=('https' if gate.secure else 'http')+'://'+host+':'+str(port)+'/'
            yield gate
    finally:b.urls[d]=saved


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
        with tap(b,t) as observer,b.sessions('receive-'+t,[t]):
            b.remaining=None
            acked=0
            for _ in range(40):
                r=b.call(t,'pull')
                stats=r['sync']
                acked+=stats.get('Acknowledged',stats.get('acked',0))
                require(acked==len(observer.seen),'ack count')
                delivered={x['id'] for x in observer.seen if x['outcome']=='delivered'}
                require(len(delivered)<=128 and (not delivered or len(r['messages'])==1),'premature final')
                if len(r['received'])==128 and len(r['messages'])==1:
                    b.before=r
                    if 'Acknowledged' in stats and len(delivered)<128:
                        b.remaining=128-len(delivered)
                        time.sleep(.2)
                        continue
                    if len(delivered)==128:break
            require(len(delivered)==128 and len(r['received'])==128 and len(r['messages'])==1,'file '+t)
            b.remaining=None
            final=b.call(t,'pull')
            require(final['sync'].get('Pulled',final['sync'].get('pulled'))==0 and
                    r['messages']==final['messages'],'empty after receipts')
            b.log('observed_results',dict(actor=t,items=observer.seen))
        b.guard('large-'+t)
    with b.sessions('receipts',[sender]):
        b.delivered(sender,ids)
    if b.vm:
        b.ctx,b.pin=s.run.tls(b.local)
    b.finish()


def sample(b,d,started):
    s.live.guard_phone(b.profile,d,180)
    def shell(cmd):
        return s.live.adb(b.profile,d,'shell',cmd,timeout=8)
    pid=shell('pidof '+APP+' || true').strip().decode('ascii')
    require(pid.isdigit(),'worker pid')
    fields=shell('ps -p '+pid+' -o PID,RSS,TIME').decode('ascii').splitlines()
    require(len(fields)==2,'one worker')
    key,rss,cpu=fields[1].split()
    require(key==pid==shell('pidof '+APP+' || true').strip().decode('ascii') and rss.isdigit() and
            re.fullmatch(r'\d+:\d\d(?::\d\d)?',cpu),'lab process metrics')
    disk=s.space.phone_reading(shell('df -k /data'),d)
    parts=list(map(int,cpu.split(':')))
    secs=sum(v*(60**i) for i,v in enumerate(reversed(parts)))
    b.log('usage',dict(actor=d,elapsed=round((time.monotonic()-started)*1000),cpu_s=secs,
                       rss_kib=int(rss),disk=disk))
    require(disk['margin_bytes']>256*1024**2,'capacity')


class Measured(Phone):
    def until(self,field):
        if field!='reply' or not self.batch.case.startswith('receive-'):
            return super().until(field)
        self.events.clear()
        started=last=time.monotonic()
        while time.monotonic()-started<300:
            self.read()
            for event in self.events:
                if field in event:return event
            if self.proc.poll() is not None:break
            if time.monotonic()-last>6:
                last=time.monotonic()
                sample(self.batch,self.role,self.epoch)
            time.sleep(.45)
        raise RuntimeError('no reply from '+self.role)


def phone_load(b):
    original=b.launch
    def launch(d,label,/,**cfg):
        if d in b.phones:
            instance=Measured(b,d,label,**cfg)
            instance.epoch=time.monotonic()
            return instance
        worker=original(d,label,**cfg)
        if b.vm and d=='V-W':worker.proc.settimeout(300)
        return worker
    b.launch=launch
    check=b.check_sync_result
    b.remaining=None
    def checked(d,op,r):
        if d in b.phones and r.get('sync',{}).get('duplicates'):
            z=r['sync']
            require(op=='pull' and not z['quarantined'] and not z['imported'] and
                    z['pulled']==z['duplicates'] and len(r['received'])==128 and
                    r['messages']==b.before['messages'] and r['received']==b.before['received'],
                    'duplicate under final receipts')
            return
        if b.remaining is None:return check(d,op,r)
        z=r['sync']
        require(op=='pull' and z['Imported']==z['Quarantined']==0 and
                z['Pulled']==z['Duplicates'] and z['Pulled'] in (0,b.remaining) and
                0<z['Acknowledged']<=b.remaining and
                r['messages']==b.before['messages'] and r['received']==b.before['received'],'redelivery')
    b.check_sync_result=checked
    call=b.call
    def measure(d,op,**kw):
        monitor=d in b.phones and op=='pull' and b.case=='receive-'+d
        if monitor:sample(b,d,b.workers[d].epoch)
        result=call(d,op,**kw)
        if monitor:sample(b,d,b.workers[d].epoch)
        return result
    b.call=measure
    maximum(b)


if __name__=='__main__':main(phone_load)
