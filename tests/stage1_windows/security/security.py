"""D7 four-device isolation, storage limits and interrupted commits."""
from pathlib import Path
import json
import sys
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'sync'))
import sync as s
from groups import Worker
from sync import require, live, LABELS, ROOTS, LINKS, PAIR

APP='com.iamlouis.envelope.sec07'
s.mixed.APP=live.APP=APP
s.mixed.COMPONENT=APP+'/com.iamlouis.envelope.Net01'


class InterruptPC(Worker):
    interrupted=False

    def send(self,command):
        if not self.interrupted:
            super().send(command)

    def close(self):
        if not self.interrupted:
            return super().close()
        code=self.proc.wait(timeout=20) if self.local else self.proc.recv_exit_status()
        require(code==71,'expected test worker termination')
        self.batch.log(self.label,dict(aborted=True,exit=code))


class InterruptPhone(s.GroupPhone):
    interrupted=False

    def send(self,command):
        if not self.interrupted:
            super().send(command)

    def __exit__(self,kind,*args):
        if not self.interrupted:
            return super().__exit__(kind,*args)
        self.proc.communicate(timeout=20)
        for _ in range(40):
            if not live.adb(self.batch.profile,self.device,'shell','pidof '+APP+' || true').strip():
                self.batch.log(self.device,dict(aborted=True,stopped=True))
                return
            time.sleep(.1)
        raise RuntimeError('lab package remained active')


class SecurityBatch(s.SyncBatch):
    def launch(self,d,label,/,**cfg):
        if d in self.phones:
            return InterruptPhone(self,d,label,**cfg)
        return InterruptPC(self,self.vm if d=='V-W' else None,label,**cfg)

    def call(self,d,op,**data):
        r=super().call(d,op,**data)
        if op=='request':
            self.requests[d]=r['request']
        return r

    def interrupt(self,d):
        if self.vm:
            for phone in self.phones:
                live.guard_phone(self.profile,phone,180)
        job=self.workers[d]
        job.send(json.dumps(dict(op='abortWrite')))
        event=job.until('barrier')
        require(event['seq']==self.seq[d] and event['rows']==len(self.history[d]),'abort scope')
        if d in self.phones:
            require(event['barrier']=='transaction' and live.APP==APP,'transaction marker')
            live.guard_phone(self.profile,d,150)
            live.adb(self.profile,d,'shell','am','force-stop',APP,timeout=10)
        else:
            require(event['barrier']=='before_replace','vault marker')
        job.interrupted=True

    def scenario(self):
        self.requests={}
        with self.sessions('bind'):
            for d in ROOTS:
                r=self.call(d,'root',detail=True)
                self.enroll(d,r)
                self.contacts[d]=r['roster']['root_contact']
                self.roster(d,r,1,1)
            for d in ROOTS:
                self.call(d,'add',contact=self.contacts[s.OTHER[d]],remark='snapshot-'+d)
                self.link(d,2)
            for d in LINKS:
                req=self.requests[LINKS[1-LINKS.index(d)]]
                r=self.call(d,'denyApproval',request=req,challenge=req['challenge'],detail=True)
                require(r['not_primary'] and r['version']==2,'secondary approval')
            self.check(detail=True)
        with self.sessions('baseline'):
            for d in LABELS:self.talk(d)
            self.check(detail=True)
            for d in LABELS:
                print(d,'security',flush=True)
                proof=self.call(d,'security')['proof']
                require(not proof['marker_hits'] and proof['scanned']>0,'marker')
                print(d,'capacity',flush=True)
                cap=self.call(d,'capacity')['proof']
                require(cap['full'] and cap['restored'],'storage failure')
            self.check(detail=True)
        with self.sessions('space_recovery'):
            self.check(detail=True)
            for d in LABELS:self.talk(d)
            self.check(detail=True)
            for d in LABELS:self.interrupt(d)
        with self.sessions('after_interrupt'):
            self.check(detail=True)
            for d in LABELS:
                self.call(d,'security')
                self.talk(d)
        with self.sessions('final'):
            for d in LABELS:
                self.call(d,'pull')
                require(self.call(d,'diagnostics')['safe_export'],'diagnostic export')
            self.check(detail=True)
            s.write_new(self.out/'final.json',self.active)


if __name__=='__main__':
    apps=HERE.parents[2]/'apps'
    core=apps/'envelope_windows/Envelope.Windows.Core'
    sources=[f for f in HERE.iterdir() if f.suffix in ('.py','.cs','.dart')]
    sources.extend([core/'Diagnostics/DiagnosticLogService.cs',core/'Security/WindowsSecureStore.cs',
                    apps/'envelope_app/lib/diagnostic_log.dart'])
    s.main(SecurityBatch,sources,security=True)

