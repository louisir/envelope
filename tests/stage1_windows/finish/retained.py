"""Four sources, 100 numbered texts each. Only the lab relay stays up for the 30-minute hold."""
import datetime as dt
import os
import sys
import time
import psutil
import rounds
import capacity_relay
from guard_round import HERE, LABELS, OTHER, require, uuid, s, write_new
from capacity_clean import ManagedWorker
from capacity_pages import metrics
from session_1230 import completed


def wait_for_restart(b):
    b.case='hold'
    b.guard('offline')
    since=time.monotonic()
    b.log('offline',dict(start=dt.datetime.now(s.lab.CHINA).isoformat()))
    if b.vm:
        while time.monotonic()-since<1800:
            remaining=1800-(time.monotonic()-since)
            s.live.assert_slot(int(remaining)+620)
            for t in b.phones:
                s.live.guard_phone(b.profile,t,int(remaining)+620)
            if psutil.cpu_percent(1)<85:
                b.guard('hold')
            time.sleep(max(0,min(40,1800-(time.monotonic()-since))))
        deadline=time.monotonic()+120
        good=0
        while good<3:
            require(time.monotonic()<deadline,'recovery capacity')
            for t in b.phones:s.live.check_phone(b.profile,t,600)
            cpu=psutil.cpu_percent(5)
            good=good+1 if cpu<55 else 0
            b.log('recovery_cpu',dict(cpu=cpu,consecutive=good))
    b.guard('recovery')
    b.log('elapsed',dict(ms=int(1000*(time.monotonic()-since)),end=dt.datetime.now(s.lab.CHINA).isoformat()))


def retained(b):
    start=time.monotonic()
    b.start()
    def timeout(d):
        if b.vm and d=='V-W':b.workers[d].proc.settimeout(170)
    pending={}
    for d in LABELS:
        with b.sessions('send-'+d,[d]):
            timeout(d)
            pending[d]={}
            for block in range(4):
                texts=[f'{d}-{i:03d}-'+uuid.uuid4().hex for i in range(25*block,25*(block+1))]
                r=b.call(d,'text',key=b.key_for(OTHER[d]),texts=texts)
                new=b.capture(d,r,n=25)
                require(len(r['messages'])==len(pending[d])//3+25 and not r['received'] and
                        all(v[1]=='replicated' and v[2]=='pending' for v in new.values()),'staged '+d)
                pending[d].update(new)
    require(time.monotonic()-start<390,'insufficient relay lifetime')
    wait_for_restart(b)
    for d in LABELS:
        # The initial ten-minute test certificate expired during the hold.
        # Rotate it between processes, before passing each new client its pin.
        if b.vm:b.ctx,b.pin=s.run.tls(b.local)
        with b.sessions('resume-'+d,[d]):
            timeout(d)
            base=b.call(d,'state')
            require(set(base['sent'])==set(pending[d]) and len(base['messages'])==100
                    and not base['received'],'cold start')
            begun=time.monotonic()
            previous=b.check_sync_result
            known=set()
            left=0
            def check(actor,op,r):
                nonlocal left,known
                n,added,acked,duplicates,bad=metrics(r)
                ids=set(r['received'])
                require(actor==d and op=='pull' and not bad and not r['sync'].get('deferred_remaining')
                        and ids>=known and len(ids)-len(known)==added and n==added+duplicates and
                        duplicates<=left and len(r['messages'])==100+len(ids),'sync progress')
                require(0<=acked<=left+added,'excess ACK')
                left+=added-acked
                known=ids
                b.log('drain',dict(actor=d,remaining=left,count=len(ids),duplicates=duplicates,
                                   ms=round((time.monotonic()-begun)*1000)))
            b.check_sync_result=check
            try:
                for i in range(75):
                    r=b.call(d,'pull')
                    if len(known)==300 and not left:break
                else:raise RuntimeError('undrained '+d)
                r=b.call(d,'pull')
                require(not metrics(r)[0],'final pull')
            finally:b.check_sync_result=previous
    if b.vm:b.ctx,b.pin=s.run.tls(b.local)
    with b.sessions('confirmed'):
        for d in LABELS:
            timeout(d)
            b.delivered(d,pending[d])
    b.finish()


def main():
    if '--vm' in sys.argv:
        for module in {s.lab,s.live.lab}:completed(module)
        s.live.assert_slot(3000)
    rounds.Worker=ManagedWorker
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    def manifest(p,doc):
        if p.name=='candidate.json':
            doc['scenario']='retained'
            for name in ('retained.py','retained_review.py','session_1230.py','capacity_clean.py'):
                path=HERE/name
                doc['extra'][str(path.relative_to(s.run.ROOT))]=s.sha(path)
        write_new(p,doc)
    capacity_relay.write_new=manifest
    capacity_relay.main(retained)


if __name__=='__main__':main()

