"""Refuse the first signed store before forwarding. No shared capacity changes."""
import base64
import contextlib
import http.client
import http.server
import json
import threading
import time


import hashlib
from guard_round import require, uuid, s, LABELS, PAIR, OTHER


class TransientStore:
    def __init__(self,b,d,mode):
        self.mode=mode
        self.b,self.d=b,d
        self.first=None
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
                item=None
                if self.path=='/v2/envelopes':
                    signed=json.loads(raw)
                    key=json.loads(base64.urlsafe_b64decode(signed['body_b64']+'==='))['binding']['envelope_id']
                    with fixture.mutex:
                        now=time.monotonic()
                        if fixture.first is None:
                            fixture.first=key
                            fixture.begun=now
                        if key==fixture.first:
                            item=dict(id=key,ms=round((now-fixture.begun)*1000),
                                      operation=signed['auth']['operation_id'],
                                      digest=hashlib.sha256(signed['body_b64'].encode()).hexdigest(),
                                      nonce_hash=hashlib.sha256(signed['auth']['nonce'].encode()).hexdigest())
                            fixture.seen.append(item)
                            reject=len(fixture.seen)==1
                if item and reject and fixture.mode in ('limited','busy'):
                    time.sleep(.25)
                    code=429 if fixture.mode=='limited' else 503
                    kind='application/json'
                    payload=b'{"protocol_version":2,"code":"RATE_LIMITED","reason":"SERVER_BUSY"}'
                    item['delay']=round((time.monotonic()-fixture.begun)*1000)
                else:
                    with contextlib.closing(http.client.HTTPConnection(
                        '127.0.0.1',fixture.b.relay_port,timeout=12)) as conn:
                        conn.request(self.command,self.path,raw,{'Content-Type':'application/json'})
                        answer=conn.getresponse()
                        payload=answer.read()
                        kind=answer.getheader('Content-Type','application/json')
                        code=answer.status
                    if item:
                        item['upstream']=code
                        if reject and code==200:
                            code=503
                            item['delay']=round((time.monotonic()-fixture.begun)*1000)
                            if fixture.mode=='disconnect':
                                item['status']='closed'
                                self.close_connection=True
                                return
                if code==503:
                    payload=b'{"protocol_version":2,"code":"REPLICA_UNAVAILABLE"}'
                if item:item['status']=code
                self.send_response(code)
                if code in (429,503):self.send_header('Retry-After','1')
                self.send_header('Content-Type',kind)
                self.send_header('Content-Length',str(len(payload)))
                self.send_header('Connection','close')
                self.end_headers()
                self.wfile.write(payload)
            do_GET=do_POST
        with (self.b.ctx.wrap_socket(sock,server_side=True) if self.secure
              else contextlib.nullcontext(sock)) as stream:
            Handler(stream,None,None)





def resilience(b):
    mode=b.out.name.split('_')[0]
    require(mode in ('busy','limited','after','disconnect'),'scenario')
    b.start()
    original=dict(b.urls)
    gates={d:TransientStore(b,d,mode) for d in LABELS}
    try:
        with contextlib.ExitStack() as stack:
            for d,gate in gates.items():
                host,peer=(s.live.HOST,b.ips[d]) if gate.secure else ('127.0.0.1','127.0.0.1')
                port=stack.enter_context(s.endpoint(host,peer,gate.respond))
                b.urls[d]=('https' if gate.secure else 'http')+'://'+host+':'+str(port)+'/'
            with b.sessions('continuous'):
                for i,order in enumerate((LABELS,list(reversed(LABELS)))):
                    for d in order:
                        peers=[t for t in LABELS if t!=d]
                        marker=uuid.uuid4().hex
                        try:
                            b.exchange(d,'text',peers,key=b.key_for(OTHER[d]),texts=[marker])
                        finally:
                            b.log('recovery',dict(actor=d,turn=i,mode=mode,attempts=gates[d].seen))
    finally:b.urls.update(original)
    b.finish()
