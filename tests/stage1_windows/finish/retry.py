"""Test-only unavailable sender lookup, while unrelated routes still use the real service."""
import base64
import contextlib
import http.client
import http.server
import json
import threading

from receipt_run import run
from guard_round import require, uuid, s, LABELS


class DirectoryOutage:
    def __init__(self,b,d):
        self.b,self.d=b,d
        self.device=None
        self.seen=[]
        self.mutex=threading.Lock()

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
                            fixture.seen.append(dict(actor=fixture.d,device=fixture.device,original=code,served=503))
                            code=503
                            payload=b'{"protocol_version":2,"code":"REPLICA_UNAVAILABLE"}'
                self.send_response(code)
                self.send_header('Content-Type',kind)
                self.send_header('Content-Length',str(len(payload)))
                self.send_header('Connection','close')
                self.end_headers()
                self.wfile.write(payload)
            do_GET=do_POST
        with (self.b.ctx.wrap_socket(sock,server_side=True) if self.d in self.b.phones
              else contextlib.nullcontext(sock)) as stream:
            Handler(stream,None,None)



def retry(b):
    b.start()
    pair=('U-A','U-W')
    with b.sessions('queue'):
        sent=b.call('V-W','text',key=b.key_for('U-A'),texts=[uuid.uuid4().hex])
        ids=b.capture('V-W',sent)
        b.call('V-A','pull')
    failed={}
    for d in pair:
        gate=DirectoryOutage(b,d)
        gate.device=b.active['V-W']['key']
        mid,=[i for i,v in ids.items() if v[0]==b.active[d]['key']]
        failed[d]=mid
        saved=b.urls[d]
        phone=d in b.phones
        host,peer=(s.live.HOST,b.ips[d]) if phone else ('127.0.0.1','127.0.0.1')
        try:
            with s.endpoint(host,peer,gate.respond) as port:
                b.urls[d]=('https' if phone else 'http')+'://'+host+':'+str(port)+'/'
                with b.sessions('outage-'+d,[d]):
                    r=b.call(d,'pull',gap=True)
                    require(gate.seen and r['queued']==[mid] and not r['messages'],'lost item')
                    for x in gate.seen:b.log('fixture_503',x)
        finally:b.urls[d]=saved
    with b.sessions('recover'):
        r=b.call('V-W','poll')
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
            restored=b.call(d,'pull')
            require(len(restored['messages'])==1 and restored['received']==[mid],'not retried')
            b.check_sync_result=check
        b.delivered('V-W',ids)
        for d in pair:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for('V-W'),texts=[uuid.uuid4().hex])
    b.finish()


if __name__=='__main__':run(retry)
