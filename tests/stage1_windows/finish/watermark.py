"""Check anti-rollback at the authorized lab directory, not in system networking."""
import contextlib
import copy
import http.client
import http.server
import json
import threading

from guard_round import run, require, LABELS, ROOTS, OTHER, PAIR, uuid, rejected, s, alter


class LabDirectory:
    def __init__(self,b,d,v1,v2):
        self.b,self.d,self.v1,self.v2=b,d,v1,v2
        self.mode=None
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
                    if self.path=='/v2/accounts/devices/lookup' and code==200 and fixture.mode:
                        doc=json.loads(payload)
                        if doc['roster']==fixture.v2:
                            doc['roster']=fixture.changed()
                            fixture.seen.append(fixture.mode)
                            payload=json.dumps(doc,separators=(',',':')).encode()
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

    def changed(self):
        if self.mode=='rollback':return self.v1
        r=copy.deepcopy(self.v2)
        if self.mode=='root':r['root_contact']=self.b.contacts['U-A']
        elif self.mode=='certificate':
            cert=r['devices'][0]
            cert['signature']=alter(cert['signature'])
        elif self.mode=='duplicate':r['devices'].append(r['devices'][0])
        elif self.mode=='signature':r['signature']=alter(r['signature'])
        else:raise ValueError('unknown case')
        return r


CASES=('rollback','certificate','root','duplicate','signature')


def watermark(b):
    with b.sessions('enroll'):
        for d in ROOTS:
            r=b.call(d,'root',history=True,detail=True)
            b.enroll(d,r)
            b.contacts[d]=r['roster']['root_contact']
            b.roster(d,r,1,1)
        v1=b.active['V-W']['roster']
        for d in ROOTS:
            b.call(d,'add',contact=b.contacts[OTHER[d]],remark='original-'+d)
            b.link(d,2)
        v2=b.active['V-W']['roster']
        for d in ('U-A','U-W'):b.talk(d)
    for d in ('U-A','U-W'):
        proxy=LabDirectory(b,d,v1,v2)
        host,peer=(s.live.HOST,b.ips[d]) if d in b.phones else ('127.0.0.1','127.0.0.1')
        old=b.urls[d]
        try:
            with s.endpoint(host,peer,proxy.respond) as port:
                b.urls[d]=('https' if d in b.phones else 'http')+'://'+host+':'+str(port)+'/'
                with b.sessions('stale-'+d,[d]):
                    initial=b.call(d,'state',detail=True)
                    for case in CASES:
                        proxy.mode=case
                        n=len(proxy.seen)
                        r=rejected(b,d,'text',key=b.key_for('V-W'),texts=[uuid.uuid4().hex],detail=True,variant=case)
                        proxy.mode=None
                        require(proxy.seen[n:]==[case] and all(r[k]==initial[k] for k in
                            ('sent','received','messages','roster','contacts')),'state changed '+case)
                        b.log('refused',dict(actor=d,variant=case,actual=v2['roster_version'],
                                            served=1 if case=='rollback' else 2))
        finally:b.urls[d]=old
    with b.sessions('healthy'):
        for d in LABELS:b.talk(d)
    b.finish()


if __name__=='__main__':run(watermark)
