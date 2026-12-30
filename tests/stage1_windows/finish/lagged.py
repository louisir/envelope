"""Timed 503 on the lab sender lookup only. Other endpoints remain live."""
import base64
import contextlib
import http.client
import http.server
import json
import threading
import time

from store_run import run
from guard_round import require, uuid, s, LABELS, PAIR, OTHER


class DirectoryOutage:
    def __init__(self,b,d):
        self.b,self.d=b,d
        self.device=None
        self.seen=[]
        self.mutex=threading.Lock()
        self.secure=b.urls[d].startswith('https://')
        self.begun=None

    def respond(self,sock):
        fixture=self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass

            def body(self):
                limit=16*1024**2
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
                    '127.0.0.1',fixture.b.relay_port,timeout=12)) as conn:
                    conn.request(self.command,self.path,raw,{'Content-Type':'application/json'})
                    answer=conn.getresponse()
                    payload=answer.read()
                    kind=answer.getheader('Content-Type','application/json')
                    code=answer.status
                with fixture.mutex:
                    if self.path=='/v2/accounts/devices/lookup' and code==200:
                        request=json.loads(base64.urlsafe_b64decode(json.loads(raw)['body_b64']+'==='))
                        if request.get('device_key_id')==fixture.device:
                            at=time.monotonic()
                            if fixture.begun is None:fixture.begun=at
                            time.sleep(.2)
                            fixture.seen.append(dict(actor=fixture.d,original=code,served=503,retry=2,
                                ms=round(1000*(at-fixture.begun)),delay=round(1000*(time.monotonic()-at))))
                            code=503
                            payload=b'{"protocol_version":2,"code":"REPLICA_UNAVAILABLE"}'
                self.send_response(code)
                if code==503:self.send_header('Retry-After','2')
                self.send_header('Content-Type',kind)
                self.send_header('Content-Length',str(len(payload)))
                self.send_header('Connection','close')
                self.end_headers()
                self.wfile.write(payload)
            do_GET=do_POST
        with (self.b.ctx.wrap_socket(sock,server_side=True) if self.secure
              else contextlib.nullcontext(sock)) as stream:
            Handler(stream,None,None)



def lagged(b):
    b.start()
    writer='U-A' if 'fromphone' in b.out.name else 'V-W'
    pair=(OTHER[writer],PAIR[OTHER[writer]])
    with b.sessions('queue'):
        sent=b.call(writer,'text',key=b.key_for(OTHER[writer]),texts=[uuid.uuid4().hex])
        ids=b.capture(writer,sent)
        b.call(PAIR[writer],'pull')
    failed={}
    for d in pair:
        gate=DirectoryOutage(b,d)
        gate.device=b.active[writer]['key']
        mid,=[i for i,v in ids.items() if v[0]==b.active[d]['key']]
        failed[d]=mid
        saved=b.urls[d]
        host,peer=(s.live.HOST,b.ips[d]) if gate.secure else ('127.0.0.1','127.0.0.1')
        try:
            with s.endpoint(host,peer,gate.respond) as port:
                b.urls[d]=('https' if gate.secure else 'http')+'://'+host+':'+str(port)+'/'
                with b.sessions('outage-'+d,[d]):
                    r=b.call(d,'pull',gap=True)
                    require(gate.seen and r['queued']==[mid] and not r['messages'],'lost item')
                    time.sleep(max(0,10-(time.monotonic()-gate.begun)))
                    r=b.call(d,'state',gap=True)
                    require(r['queued']==[mid] and not r['messages'],'premature completion')
                    b.log('fault_window',dict(actor=d,ms=int((time.monotonic()-gate.begun)*1000)))
                    for x in gate.seen:b.log('fixture_503',x)
        finally:b.urls[d]=saved
    with b.sessions('recover'):
        r=b.call(writer,'poll')
        for d in pair:
            mid=failed[d]
            require(r['sent'][mid][2] in ('pending','deferred'),'false terminal')
            saved=b.call(d,'state',gap=True)
            require(saved['queued']==[mid] and not saved['messages'],'durability')
            check=b.check_sync_result
            def resume(actor,op,result):
                stats=result.get('sync',{})
                if actor==d and op=='pull' and stats.get('Duplicates')==1:
                    require(not stats['Quarantined'] and len(result['messages'])==1 and
                            result['received']==[mid],'deferred duplicate')
                else:check(actor,op,result)
            b.check_sync_result=resume
            try:restored=b.call(d,'pull')
            finally:b.check_sync_result=check
            require(len(restored['messages'])==1 and restored['received']==[mid],'not retried')
        b.delivered(writer,ids)
        for d in pair:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for(writer),texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':run(lagged)

