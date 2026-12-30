"""Only the temporary test server changes its certificate. No system settings change."""
import json
import ssl
from receipt_run import run
from guard_round import require, ROOTS, LABELS, s


def untrust(b):
    b.start()
    with b.sessions('baseline'):
        for d in ROOTS:b.talk(d)
        baseline={d:b.call(d,'rows',snapshot=True,detail=True) for d in LABELS}
    alternate,pin=s.run.tls(b.out)
    require(pin!=b.pin,'same certificate')
    for d in ROOTS:
        blocked=[]
        def serve(sock):
            try:
                with alternate.wrap_socket(sock,server_side=True) as client:
                    first=client.recv(1)
                    blocked.append('application-data' if first else 'closed')
            except ssl.SSLError as e:
                blocked.append(e.reason)
            except ConnectionResetError:
                blocked.append('reset')
        current=b.urls[d]
        rejected=None
        try:
            with s.endpoint(s.live.HOST,b.ips.get(d,s.live.HOST),serve) as port:
                b.urls[d]='https://'+s.live.HOST+':'+str(port)+'/'
                try:
                    with b.sessions('untrusted-'+d,[d]):
                        b.call(d,'state')
                        job=b.workers[d]
                        b.log('certificate',dict(actor=d,expected=b.pin,actual=pin))
                        job.send(json.dumps({'op':'pull'}))
                        try:job.until('reply')
                        except RuntimeError:
                            errors=[e['error'] for e in job.events if 'error' in e]
                            if len(errors)==1:rejected=errors[0]
                            raise
                except RuntimeError as exc:
                    require(str(exc) in ('worker error: '+d,'android error '+d) and rejected,
                            'unexpected interruption')
        finally:b.urls[d]=current
        require(blocked and 'application-data' not in blocked and rejected,'application accepted untrusted TLS')
        b.log('tls_refusal',dict(actor=d,closed=blocked,kind=rejected))
    with b.sessions('healthy'):
        for d in LABELS:
            r=b.call(d,'rows',snapshot=True,detail=True)
            require(all(baseline[d][k]==r[k] for k in ('rows','contacts','roster','received','sent')),'mutation')
        for d in LABELS:b.talk(d)
    b.finish()


if __name__=='__main__':run(untrust)
