"""Observe the identical client-created deadline before and after a lost storage response."""
import base64
import contextlib
import hashlib
import http.client
import http.server
import json
from receipt_run import run
from guard_round import require, LABELS, OTHER, s, uuid


def deadline(b):
    b.start()
    for d in ('U-A','U-W'):
        original=b.relay_port
        seen=[]
        class Observe(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass

            def do_POST(self):
                require(self.path.startswith('/v2/') and not self.headers.get('Transfer-Encoding'),'route')
                n=int(self.headers.get('Content-Length','0'))
                require(0<=n<=1024**2,'lab size')
                body=self.rfile.read(n)
                with contextlib.closing(http.client.HTTPConnection('127.0.0.1',original,timeout=10)) as target:
                    target.request(self.command,self.path,body,{'Content-Type':'application/json'})
                    reply=target.getresponse()
                    payload=reply.read()
                    status=reply.status
                    mime=reply.getheader('Content-Type','application/json')
                if self.path.endswith('/envelopes'):
                    request=json.loads(base64.urlsafe_b64decode(json.loads(body)['body_b64']+'==='))
                    binding=request['binding']
                    item=dict(actor=d,id=binding['envelope_id'],start=int(request['created_at']),
                              expiry=int(binding['not_after']),status=status,
                              body=hashlib.sha256(json.dumps(request,sort_keys=True,separators=(',',':')).encode()).hexdigest())
                    seen.append(item)
                    b.log('deadline',item)
                self.send_response(status)
                self.send_header('Content-Type',mime)
                self.send_header('Content-Length',str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            do_GET=do_POST
        try:
            with s.endpoint('127.0.0.1','127.0.0.1',lambda sock:Observe(sock,None,None)) as port:
                b.relay_port=port
                first=b.cut('lost-'+d,d,'text',commit=True,key=b.key_for(OTHER[d]),texts=[uuid.uuid4().hex])
                require(len(seen)==1 and seen[0]['id']==first[0]['id'],'first submit')
                require(seen[0]['status']==200 and seen[0]['expiry']-seen[0]['start']==604800000,'deadline')
        finally:b.relay_port=original
        with b.sessions('resume-'+d):
            ids=b.capture(d,b.call(d,'state'))
            require(all(x['id'] in ids for x in seen),'retry ID')
            require(ids[seen[0]['id']][1]!='replicated','lost response not reproduced')
            b.flush(d,ids)
            for t in LABELS:
                if d!=t:b.call(t,'pull')
            b.delivered(d,ids)
    b.finish()


if __name__=='__main__':run(deadline)
