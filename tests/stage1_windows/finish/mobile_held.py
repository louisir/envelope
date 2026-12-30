"""Repeat the 30-minute full exit trial on the exact frozen v12 build."""
from retained import retained
import os
import rounds
from capacity_clean import ManagedWorker
from guard_round import Batch, HERE, Path, sys, s, write_new, require


def main():
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    require('--vm' in sys.argv and '--probe' not in sys.argv,'real business run only')
    s.live.assert_slot(3000)
    case='retained'
    fn=retained
    base=s.run.ROOT/'artifacts/acceptance/Continue-20261230-0838'
    old=s.lab.read(base/'v11/freeze.json')
    files,previous,etcd=s.bundle(work,release_relay=True)
    relay,=(work/'cap').glob('ha_runtime-*.exe')
    require(out.parent==base/'v12' and not out.exists() and files==old['files'] and
        s.sha(previous)==s.lab.read(base/'v10/freeze.json')['relay'] and s.sha(relay)==old['relay'] and
        s.sha(etcd)==old['etcd'],'bundle')
    changed={Path(k) for k,v in old['source'].items() if s.sha(s.run.ROOT/k)!=v}
    require(changed=={Path('apps/envelope_app/lib/device_files.dart')} and
            all(s.sha(base/'before-v12'/k)==old['source'][str(k)] and s.sha(work/'phone/lib'/k.name)==
                s.sha(s.run.ROOT/k) for k in changed),'source change')
    def manifest(p,data):
        if p.name=='candidate.json':
            generated={q.name:s.sha(q) for q in [
                work/'guard-runner/History.cs',work/'guard-runner/Sync.cs',
                *(work/'phone/lib'/n for n in ['history.dart','sync.dart','android_db_store.dart','main.dart',
                                               'android_secure_store.dart','android_relay_ha_client.dart','net01.dart'])]}
            prior=s.lab.read(base/'v11/preflight2/candidate.json')['generated']
            require({n for n in prior if generated[n]!=prior[n]}=={'sync.dart'},'instrumentation')
            if data['vm']:
                require(data['frozen']['apk']!=old['apk'],'mobile change')
                profile=s.lab.read(s.lab.PROFILE)
                data['platforms']={}
                for label in s.live.PHONES:
                    info=s.live.guard_phone(profile,label,180)
                    data['platforms'][label]={k:info[k] for k in ('manufacturer','model','android','api')}
            extra=[HERE/q for q in (case+'.py',case+'_review.py','mobile_held.py','catchup.py','retained.py','review.py',
                 'capacity_pages.py','../sync/check/verify.py','session_1230.py','lagged.py')]
            data=dict(data,scenario=case,generated=generated,extra={
                str(q.resolve().relative_to(s.run.ROOT)):s.sha(q) for q in extra})
        write_new(p,data)
    s.bundle=lambda *args,**kwargs:(files,relay,etcd)
    s.write_new=manifest
    rounds.Worker=ManagedWorker
    os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    class Run(Batch):
        def scenario(self):fn(self)
    s.main(Run,[s.run.ROOT/k for k in old['source']]+[HERE/'mobile_prepare.py',HERE/'mobile_run.py'],security=True)


if __name__=='__main__':main()
