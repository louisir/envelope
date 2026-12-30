"""Measure immediate cold catch-up with a paginated test audit. No timed hold."""
import os

import retained
import rounds
from capacity_clean import ManagedWorker
from guard_round import Batch, HERE, Path, sys, s, write_new, require


def restart(b):
    b.case='cold'
    b.guard('offline')
    b.log('cold',dict(all_closed=True))


def catchup(b):
    retained.wait_for_restart=restart
    retained.retained(b)


def main(fn=catchup):
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    base=s.run.ROOT/'artifacts/acceptance/Continue-20261230-0838'
    old=s.lab.read(base/'v10/freeze.json')
    capacity=s.lab.read(base.parent/'P0-20261230-0403/v9/capacity/freeze.json')
    files,previous,etcd=s.bundle(work,release_relay=True)
    relay,=(work/'cap').glob('ha_runtime-*.exe')
    require(out.parent==base/'v11' and not out.exists() and files.keys()==old['files'].keys()
        and {k for k,v in files.items() if old['files'][k]!=v}=={
            'Envelope.Windows.Acceptance.dll','Envelope.Windows.Core.dll','Envelope.Windows.dll'}
        and s.sha(previous)==old['relay'] and s.sha(relay)==capacity['relay']
        and s.sha(etcd)==old['etcd'] and s.sha(work/'testsbin/Envelope.Windows.Core.dll')==
        files['Envelope.Windows.Core.dll'],'bundle')
    if '--probe' in sys.argv:
        require('--previous' in sys.argv and sys.argv[sys.argv.index('--previous')+1]==old['apk'],'APK')
    changed={Path(k) for k,v in old['source'].items() if s.sha(s.run.ROOT/k)!=v}
    require(changed=={Path('apps/envelope_windows/Envelope.Windows.Core/Application/EnvelopeClientEngine.Ha.cs')}
            and all(s.sha(base/'before-v11'/k)==old['source'][str(k)] for k in changed),'delta')
    def manifest(p,data):
        if p.name=='candidate.json':
            generated={q.name:s.sha(q) for q in [
                work/'guard-runner/History.cs',work/'guard-runner/Sync.cs',
                *(work/'phone/lib'/n for n in ['history.dart','sync.dart','android_db_store.dart','main.dart'])]}
            require(generated==s.lab.read(base/'v10/preflight2/candidate.json')['generated'],'instrumentation')
            if data['vm']:
                require(data['frozen']['apk']!=old['apk'] and
                    s.sha(work/'phone/lib/android_relay_ha_client.dart')==
                    s.sha(s.run.ROOT/'apps/envelope_app/lib/android_relay_ha_client.dart'),'mobile change')
                profile=s.lab.read(s.lab.PROFILE)
                data['platforms']={}
                for label in s.live.PHONES:
                    info=s.live.guard_phone(profile,label,180)
                    data['platforms'][label]={k:info[k] for k in ('manufacturer','model','android','api')}
            extra=[HERE/q for q in ('catchup.py','catchup_review.py','retained.py','review.py',
                                    'capacity_pages.py','../sync/check/verify.py','session_1230.py')]
            if fn!=catchup:extra.extend([HERE/(fn.__name__+'.py'),HERE/(fn.__name__+'_review.py'),HERE/'lagged.py'])
            data=dict(data,scenario=fn.__name__,generated=generated,extra={
                str(q.resolve().relative_to(s.run.ROOT)):s.sha(q) for q in extra})
        write_new(p,data)
    s.bundle=lambda *args,**kwargs:(files,relay,etcd)
    s.write_new=manifest
    rounds.Worker=ManagedWorker
    os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    class Run(Batch):
        def scenario(self):fn(self)
    s.main(Run,[s.run.ROOT/k for k in old['source']]+[HERE/'capacity_prepare.py',
        s.run.ROOT/'apps/envelope-server/tests/ha_runtime.rs',
        s.run.ROOT/'apps/envelope_windows/Envelope.Windows.Core/Networking/EnvelopeHaServerClient.cs',s.run.ROOT/'apps/envelope_app/lib/android_relay_ha_client.dart'],security=True)


if __name__=='__main__':main()

