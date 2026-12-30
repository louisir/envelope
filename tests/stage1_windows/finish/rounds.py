"""D7 follow-up. Only the previously frozen ab07 instrumentation and test relay."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid

from barrier import Boundary
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'history'))
from account_groups import GroupHistoryBatch
from history import LABELS, ROOTS, OTHER, PAIR, require, s, write_new
from groups import Worker
APP='com.iamlouis.envelope.ab07'
s.APP=s.live.APP=s.mixed.APP=APP
s.mixed.COMPONENT=APP+'/com.iamlouis.envelope.Net01'


class Local(Worker):
    interrupted=False
    def send(self,cmd):
        if not self.interrupted:
            super().send(cmd)
    def close(self):
        if not self.interrupted:
            return super().close()
        code=self.proc.wait(timeout=20)
        require(code!=0,'expected worker interruption')
        self.batch.log(self.label,dict(aborted=True,stopped=True))


class Phone(s.GroupPhone):
    interrupted=False
    def send(self,cmd):
        if not self.interrupted:
            super().send(cmd)
    def __exit__(self,kind,*args):
        if not self.interrupted:
            return super().__exit__(kind,*args)
        self.proc.communicate(timeout=20)
        for _ in range(40):
            if not s.live.adb(self.batch.profile,self.device,'shell','pidof '+APP+' || true').strip():
                self.batch.log(self.device,dict(aborted=True,stopped=True))
                return
            time.sleep(.1)
        raise RuntimeError('lab package remained active')


class Batch(GroupHistoryBatch):
    def launch(self,d,label,/,**cfg):
        if d in self.phones:
            return Phone(self,d,label,**cfg)
        if self.vm and d=='V-W':
            return Worker(self,self.vm,label,**cfg)
        return Local(self,None,label,**cfg)

    def check_sync_result(self,d,op,r):
        sync=r.get('sync',{})
        repeats=sync.get('Duplicates',sync.get('duplicates',0))
        if repeats:
            require(self.case in ('m0-recover','m1-recover') and d==self.resume_rx and
                    op=='pull' and repeats==1 and sync.get('Imported',sync.get('imported'))==0 and
                    r['messages']==self.saved_messages and set(r['received'])==self.saved_receipts,
                    'unexpected duplicate or mutated durable state')
            self.log('redelivery',dict(actor=d,repeated=repeats,imported=0))
        require(not sync.get('Quarantined',sync.get('quarantined',0)),'quarantine')

    def start(self):
        with self.sessions('enroll'):
            for d in ROOTS:
                r=self.call(d,'root',detail=True,history=True)
                self.enroll(d,r)
                self.contacts[d]=r['roster']['root_contact']
                self.roster(d,r,1,1)
            for d in ROOTS:
                self.call(d,'add',contact=self.contacts[OTHER[d]],remark='original-'+d)
                self.link(d,2)

    def cut(self,phase,d,op,*,nth=1,commit=False,**params):
        require(not self.vm or d!='V-W','no external process control')
        old=self.urls[d]
        suffix='/results' if op=='pull' else '/envelopes'
        barrier=Boundary(self,d,suffix,nth,commit)
        mobile=d in self.phones
        host,peer=(s.live.HOST,self.ips[d]) if mobile else ('127.0.0.1','127.0.0.1')
        try:
            with s.endpoint(host,peer,barrier.serve) as port:
                self.urls[d]=('https' if mobile else 'http')+'://'+host+':'+str(port)+'/'
                with self.sessions(phase,[d]):
                    self.call(d,'state')
                    job=self.workers[d]
                    req=dict(op=op,**params)
                    self.log('interrupt',dict(actor=d,request=req,nth=nth,commit=commit))
                    job.send(json.dumps(req))
                    try:
                        require(barrier.hit.wait(24),'missing boundary '+phase)
                        if mobile:
                            require(s.live.APP==APP,'lab id')
                            s.live.guard_phone(self.profile,d,180)
                            s.live.adb(self.profile,d,'shell','am','force-stop',APP,timeout=10)
                        else:
                            require(job.local and job.proc.poll() is None,'worker not running')
                            job.proc.kill()
                            job.proc.wait(timeout=10)
                        job.interrupted=True
                        self.log('boundary',dict(actor=d,suffix=suffix,posts=barrier.posts))
                        require([x['status'] for x in barrier.posts]==[200]*(nth-1)+[200 if commit else None],
                                'boundary response')
                    finally:
                        barrier.release.set()
        finally:
            self.urls[d]=old
        require(not barrier.failed,'late release')
        return barrier.posts

    def capture(self,d,r,devices=LABELS,n=1):
        fresh={k:v for k,v in r['sent'].items() if k not in self.ids}
        targets=[t for t in devices if t!=d]
        keys=[self.active[t]['key'] for t in targets]
        require(sorted(v[0] for v in fresh.values())==sorted(keys*n),'fanout '+d+' '+str(len(fresh)))
        self.ids.extend(fresh)
        self.log('exchange',dict(actor=d,keys=keys,targets=targets,source=r['key'],ids=list(fresh),parts=n))
        return fresh

    def flush(self,d,ids):
        for _ in range(5):
            r=self.call(d,'poll')
            if all(r['sent'][i][1]=='replicated' for i in ids):
                return r
            time.sleep(1)
        raise RuntimeError('replay '+d)

    def delivered(self,d,ids):
        for _ in range(6):
            r=self.call(d,'poll')
            if all(r['sent'][i][2]=='delivered' for i in ids):
                return
            time.sleep(1)
        raise RuntimeError('missing terminal '+d)

    def finish(self,devices=LABELS):
        with self.sessions('reopen',devices):
            self.seq.update(dict.fromkeys(devices,0))
            for d in devices:
                self.call(d,'rows',snapshot=True,detail=True)
        print('complete',len(self.ids),flush=True)


def messages(b):
    b.start()
    for i,(d,rx) in enumerate([('U-W','V-A'),('U-A','U-W'),('V-A','U-A'),('U-W','V-A')]):
        phase='m'+str(i)
        text=uuid.uuid4().hex
        posts=b.cut(phase+'-send',d,'text',commit=bool(i%2),key=b.key_for(OTHER[d]),texts=[text])
        with b.sessions(phase+'-resume',[d]):
            r=b.call(d,'state')
            ids=b.capture(d,r)
            require(posts[0]['id'] in ids and not any(v[2]=='delivered' for v in ids.values()),'durable outbox')
            b.flush(d,ids)
        posts=b.cut(phase+'-receive',rx,'pull',commit=i>=2)
        require(posts[0]['id'] in ids,'ack id')
        with b.sessions(phase+'-recover'):
            r=b.call(rx,'state')
            require(posts[0]['id'] in r['received'] and sum(m[0]==text for m in r['messages'])==1,'durable receipt')
            b.resume_rx,b.saved_messages,b.saved_receipts=rx,r['messages'],set(r['received'])
            for t in LABELS:
                if t!=d:
                    b.call(t,'pull')
            b.delivered(d,ids)
            for t in LABELS:
                r=b.call(t,'state')
                require(len(r['messages'])==i+1,'once '+t)
    b.finish()


def main(scenario):
    out=Path(sys.argv[2]).resolve()
    frozen=s.lab.read(out.parent/'freeze.json')
    sources=[s.run.ROOT/k for k in frozen['source']]
    require(all(p.is_file() and p.resolve().is_relative_to(s.run.ROOT)
                and s.sha(p)==frozen['source'][str(p.relative_to(s.run.ROOT))] for p in sources),'source changed')
    def manifest(path,data):
        if path.name=='candidate.json':
            files=[HERE/'barrier.py',HERE/'rounds.py',Path(sys.argv[0]).resolve(),
                   HERE/'review.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario=scenario.__name__,extra={str(p.relative_to(s.run.ROOT)):s.sha(p) for p in files})
        write_new(path,data)
    class Run(Batch):
        def scenario(self):
            scenario(self)
    s.write_new=manifest
    os.environ.pop('ENVELOPE_D7_TEST',None)
    s.main(Run,sources,security=True)


if __name__=='__main__':
    main(messages)

