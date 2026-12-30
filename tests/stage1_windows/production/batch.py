"""Explicit production QA only. Never uses a personal profile or a local relay."""
from pathlib import Path
import contextlib,sys,uuid,shutil,os,msvcrt,json,zipfile,time
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent/'sync'))
import sync as s
from sync import (LABELS,ROOTS,LINKS,OTHER,PAIR,require,live,mixed,lab,run,sha,write_new,space,BASE)
from datetime import datetime
s.APP=live.APP=mixed.APP='com.iamlouis.envelope.pr3101'
mixed.COMPONENT=s.APP+'/com.iamlouis.envelope.Net01'
class Production(s.SyncBatch):
    def scenario(self):
        with self.sessions('register'):
            for d in ROOTS:
                r=self.call(d,'root',detail=True)
                self.enroll(d,r)
                self.contacts[d]=r['roster']['root_contact']
                self.roster(d,r,1,1)
            for d in ROOTS:
                self.call(d,'add',contact=self.contacts[OTHER[d]],remark='QA-'+d)
                self.link(d,2)
        with self.sessions('exchange'):
            self.check(detail=True)
            for d in LABELS:self.talk(d)
        # Stop three receivers, submit once, verify each independently after reopening.
        d='U-A'
        text='QA-'+uuid.uuid4().hex
        targets=[x for x in LABELS if x!=d]
        with self.sessions('offline-send',[d]):
            issued=self.call(d,'text',key=self.contacts[OTHER[d]]['key_id'],texts=[text])
            fresh={k:v for k,v in issued['sent'].items() if k not in self.ids}
            require(len(fresh)==3 and sorted(v[0] for v in fresh.values())==sorted(self.active[t]['key'] for t in targets),'offline fanout')
            self.ids.extend(fresh)
        with self.sessions('catchup'):
            for t in targets:
                r=self.call(t,'pull')
                require(set(r['received'])&set(fresh)=={k for k,v in fresh.items() if v[0]==r['key']},'catchup')
            r=self.call(d,'poll')
            require(all(r['sent'][k][2].lower()=='delivered' for k in fresh),'delivered')
            self.log('exchange',dict(actor=d,action='catchup',targets=targets,ids=list(fresh),source=issued['key'],keys=[self.active[t]['key'] for t in targets],texts=[text]))
            for t in LABELS:self.history[t].append([text,'outgoing' if t[0]==d[0] else 'incoming'])
            self.check(detail=True)
            self.talk('V-A')
        with self.sessions('persist'):
            self.check(detail=True)
        require(len(set(self.ids))==len(self.ids)==18,'signed count')
        write_new(self.out/'business.json',dict(ids=self.ids,rows={d:len(self.history[d]) for d in LABELS}))
        print('delivered',len(self.ids),flush=True)
def main():
    scenario,work,out,flag,vmno=sys.argv[1:6]
    require(scenario=='production' and flag=='--vm' and 310150<=int(vmno)<=310299,'explicit live operation')
    probe=sys.argv[6:]==['--probe']
    work=Path(work).resolve(strict=True)
    out=Path(out).resolve()
    require(work.parent==Path(os.environ['LOCALAPPDATA'])/'Temp' and work.name.startswith('Envelope-D5-') and out.is_relative_to(BASE) and not out.exists(),'paths')
    live.assert_slot(1800)
    apk=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
    trust=json.loads((work/'trust.json').read_bytes())
    require(trust['cluster_id']=='envelope-managed-20260920' and len(trust['bootstrap_urls'])==3,'trust')
    files={name:sha(work/'win/worker'/name) for name in run.FILES}
    for p in (work/'portable').glob('*.dll'):require(files[p.name]==sha(p),'retail DLL')
    for d in live.PHONES:live.guard_phone(lab.read(lab.PROFILE),d,1800)
    out.mkdir()
    with contextlib.ExitStack() as cleanup:
        lock=cleanup.enter_context((live.BASE/'execution.lock').open('rb'))
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        local=work/('batch-'+uuid.uuid4().hex)
        local.mkdir()
        for k,v in files.items():
            shutil.copyfile(work/'win/worker'/k,local/k)
            require(sha(local/k)==v,'worker copy')
        batch=Production(out,local,lab.read(lab.PROFILE),LABELS,sha(apk))
        batch.lifecycle_only=False
        batch.vm=live.VM(batch.profile,'live'+vmno)
        cleanup.callback(batch.vm.close)
        batch.host,batch.peer=live.HOST,live.VM_HOST
        batch.ips['V-W']=live.VM_HOST
        batch.cluster=trust['cluster_id']
        batch.admin=trust['admin_public']
        batch.urls=dict.fromkeys(LABELS,trust['bootstrap_urls'][0]+'/')
        batch.pin=None
        frozen=dict(files=files,apk=sha(apk),trust=sha(work/'trust.json'),runner=sha(Path(__file__)))
        if not probe:require(frozen==lab.read(out.parent/'freeze.json'),'changed')
        write_new(out/'candidate.json',dict(frozen=frozen,vm=int(vmno),probe=probe,at=datetime.now(lab.CHINA).isoformat()))
        try:
            run.deploy(batch,files)
            if probe:batch.install(apk,None)
            batch.guard('zero')
            batch.init()
            # Recheck the complete guard on load spikes before the first write.
            for attempt in range(6):
                try:
                    batch.guard('begin')
                    break
                except run.CpuLoad:
                    if attempt==5:raise
                    live.assert_slot(360)
                    time.sleep(2)
            if not probe:batch.scenario()
        finally:
            live.require_idle_windows(out,batch.vm)
            require(batch.vm.ps("""@(Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" |
                  Where-Object {$_.CommandLine -like '*Envelope.Windows.Acceptance.dll*'}).Count""").strip()=='0','VM active')
            batch.guard('end')
            write_new(out/'retired.json',dict(at=datetime.now(lab.CHINA).isoformat(),phones=batch.phones,vm=True))
        if probe:write_new(out.parent/'freeze.json',frozen)
if __name__=='__main__':main()
