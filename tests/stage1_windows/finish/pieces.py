"""Pass through only the authentic tail, its redelivery, then the missing part."""
import contextlib
import http.client
import http.server
import json
import threading

from receipt_run import run
from guard_round import require, uuid, s


class PartPage:
    def __init__(self,b,d):
        self.b,self.d=b,d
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
                    if self.path.endswith('/pull') and code==200:
                        doc=json.loads(payload)
                        items=sorted(doc['items'],key=lambda i:len(i['envelope_b64']))
                        require(len(items)==2 and not doc.get('next_cursor') and
                                len(items[0]['envelope_b64'])<100000<len(items[1]['envelope_b64']),'parts')
                        selected=items[fixture.mode=='fill']
                        doc['items']=[selected]
                        fixture.seen.append(dict(actor=fixture.d,mode=fixture.mode,
                            ids=[x['binding']['envelope_id'] for x in items],
                            sizes=[len(x['envelope_b64']) for x in items],
                            shown=selected['binding']['envelope_id']))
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


def pieces(b):
    b.start()
    seed=uuid.uuid4().hex
    sender='V-W'
    pair=('U-A','U-W')
    size=524289
    with b.sessions('source'):
        r=b.call(sender,'file',key=b.key_for('U-A'),seed=seed,size=size)
        ids=b.capture(sender,r,n=2)
        require(all(v[1]=='replicated' for v in ids.values()),'not sent')
        b.call('V-A','pull')
    saved={d:b.urls[d] for d in pair}
    pages={d:PartPage(b,d) for d in pair}
    check=b.check_sync_result
    def sync(d,op,r):
        if op!='pull' or b.case!='repeat':return check(d,op,r)
        x=r['sync']
        require(not x.get('Quarantined',x.get('quarantined')) and not x.get('Imported',x.get('imported')) and
                x.get('Duplicates',x.get('duplicates',0)) in (0,1),'repeat')
    b.check_sync_result=sync
    try:
        with contextlib.ExitStack() as stack:
            for d,page in pages.items():
                mobile=d in b.phones
                host,peer=(s.live.HOST,b.ips[d]) if mobile else ('127.0.0.1','127.0.0.1')
                port=stack.enter_context(s.endpoint(host,peer,page.respond))
                b.urls[d]=('https' if mobile else 'http')+'://'+host+':'+str(port)+'/'
            for mode in ('tail','repeat','fill'):
                with b.sessions(mode,(*pair,sender)):
                    for d,page in pages.items():
                        page.mode=mode
                        n=len(page.seen)
                        r=b.call(d,'pull')
                        require(len(page.seen)==n+1,'page count')
                        item=page.seen[-1]
                        b.log('fragment',item)
                        require(item['ids']==page.seen[0]['ids'] and
                                all(ids[i][0]==r['key'] for i in item['ids']),'part recipient')
                        require(len(r['messages'])==int(mode=='fill') and
                                set(r['received'])==set(item['ids'][:2 if mode=='fill' else 1]),'partial '+d)
                    if mode=='fill':b.delivered(sender,ids)
                    else:
                        r=b.call(sender,'poll')
                        for page in pages.values():
                            tail,head=page.seen[0]['ids']
                            require(r['sent'][tail][2]=='deferred' and r['sent'][head][2]=='pending','premature')
    finally:
        b.urls.update(saved)
        b.check_sync_result=check
    b.finish()


if __name__=='__main__':run(pieces)
