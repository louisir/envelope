"""Continue an interrupted live QA using the original stores. No registration or replay."""
from batch import *
from batch import Production
class Resume(Production):
    def recover(self,original):
        rows=[json.loads(line) for line in (original/'trace.jsonl').read_text('utf8').splitlines()]
        self.names={e['data']['actor']:e['data']['store'] for e in rows if e['role']=='start' and e['case']=='catchup'}
        require(set(self.names)==set(LABELS),'original stores')
        self.key=lab.read(original/'devices.json')['keys']
        self.fresh=set()
        self.active={}
        for e in rows:
            if e['role'] in LABELS and e['data'].get('reply',{}).get('key'):
                self.active[e['role']]=e['data']['reply']
        require(len(self.active)==4,'accounts')
        self.contacts={e['role']:e['data']['reply']['roster']['root_contact'] for e in rows
            if e['role'] in ROOTS and 'roster' in e['data'].get('reply',{})}
        self.history={d:[m[:2] for m in r['messages']] for d,r in self.active.items()}
        require(all(len(v)==5 for v in self.history.values()),'unexpected history')
        prior=[e['data'] for e in rows if e['role']=='exchange']
        require(len(prior)==4 and {p['actor'] for p in prior}==set(LABELS),'first four exchanges')
        self.ids=[i for e in prior for i in e['ids']]
        old=self.active['U-A']
        fresh={k:v for k,v in old['sent'].items() if k not in self.ids}
        require(len(fresh)==3 and len(self.ids)==12,'original pending set')
        for d,r in self.active.items():
            if d!='U-A':require(set(r['received'])&set(fresh)=={k for k,v in fresh.items() if v[0]==r['key']},'received')
        self.ids.extend(fresh)
        write_new(self.out/'continuation.json',dict(original=original.name,trace=sha(original/'trace.jsonl'),offline=list(fresh)))
        with self.sessions('confirm'):
            self.check(detail=True)
            for _ in range(3):
                r=self.call('U-A','poll')
                if all(r['sent'][k][2].lower()=='delivered' for k in fresh):break
                time.sleep(3)
            require(all(r['sent'][k][2].lower()=='delivered' for k in fresh),'catchup')
            self.log('exchange',dict(actor='U-A',action='catchup',ids=list(fresh),source=old['key']))
            print('confirmed 15',flush=True)
            self.talk('V-A')
        with self.sessions('persist'):
            self.check(detail=True)
        require(len(set(self.ids))==len(self.ids)==18,'count')
        write_new(self.out/'business.json',dict(ids=self.ids,rows={d:len(self.history[d]) for d in LABELS}))
        print('delivered',len(self.ids),flush=True)
def resume():
    scenario,work,out,flag,vmno,origin,storage=sys.argv[1:]
    require(scenario=='resume' and flag=='--vm' and 310170<=int(vmno)<=310299,'scope')
    work=Path(work).resolve(strict=True)
    out=Path(out).resolve()
    original=out.parent/origin
    require(out.is_relative_to(BASE) and not out.exists() and origin=='run310169' and storage=='batch-8569163f81fc434c90ed5174a809d55e','production stores')
    require('released 243' in (out.parent/'gate310169.log').read_text('utf8'),'queue')
    local=(work/storage).resolve(strict=True)
    frozen=lab.read(out.parent/'freeze.json')
    require(frozen==lab.read(original/'candidate.json')['frozen'] and sha(here/'batch.py')==frozen['runner'],'evidence')
    require(sha(work/'trust.json')==frozen['trust'],'trust')
    trust=lab.read(work/'trust.json')
    live.assert_slot(1800)
    out.mkdir()
    with contextlib.ExitStack() as cleanup:
        lock=cleanup.enter_context((live.BASE/'execution.lock').open('rb'))
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        batch=Resume(out,local,lab.read(lab.PROFILE),LABELS,frozen['apk'])
        batch.vm=live.VM(batch.profile,'live310169')
        cleanup.callback(batch.vm.close)
        live.require_idle_windows(out,batch.vm)
        for k,v in frozen['files'].items():require(sha(local/k)==v==s.digest(batch.vm.get(k)),'worker hash')
        write_new(out/'vm-hashes.json',frozen['files'])
        batch.host,batch.peer=live.HOST,live.VM_HOST
        batch.ips['V-W']=live.VM_HOST
        batch.cluster=trust['cluster_id']
        batch.admin=trust['admin_public']
        batch.urls=dict.fromkeys(LABELS,trust['bootstrap_urls'][0]+'/')
        batch.pin=None
        write_new(out/'candidate.json',dict(frozen=frozen,vm=310169,continuation=sha(Path(__file__)),at=datetime.now(lab.CHINA).isoformat()))
        try:
            batch.guard('zero')
            batch.recover(original)
        finally:
            live.require_idle_windows(out,batch.vm)
            require(batch.vm.ps("""@(Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" |
                  Where-Object {$_.CommandLine -like '*Envelope.Windows.Acceptance.dll*'}).Count""").strip()=='0','VM active')
            batch.guard('end')
            write_new(out/'retired.json',dict(at=datetime.now(lab.CHINA).isoformat(),phones=batch.phones,vm=True))
if __name__=='__main__':resume()
